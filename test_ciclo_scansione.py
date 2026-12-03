import json
import unittest
from functools import partial
from io import BytesIO
from pathlib import Path
from queue import SimpleQueue
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, call, patch
from zipfile import ZipFile

from PIL import Image

import ciclo_scansione as ciclo
import elabora_scansioni as elaborazione
from acquisizione import elaborazione as riconoscimento
from archivio.stato import lavori_ocr


class ArrestoScansioneTest(unittest.TestCase):
    def setUp(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(ciclo, "PENDENTE", dati / "pendente.json"))
        self.enterContext(patch.object(ciclo, "leggi_area", return_value=None))
        self.enterContext(patch.object(ciclo, "cataloghi_predefiniti", return_value=["catalogo.json"]))

    def test_tentativi_ir_al_caricamento_segnalano_un_solo_avvio(self):
        avviso = Mock()
        collegamento = ciclo.CollegamentoWindows(Mock(), Mock(), avviso)
        eventi = ["RECOVERING 1", "RECOVERING 2", "IR_CLEAR", "CAPTURE"]
        with patch.object(ciclo, "FOTO_DOPO_RECUPERO") as foto, \
                patch.object(ciclo.protocollo.Collegamento, "verifica_collegamento", side_effect=eventi):
            for evento in eventi:
                self.assertEqual(collegamento.verifica_collegamento(), evento)
        self.assertEqual(avviso.call_args_list, [call(False), call(True)])
        foto.touch.assert_called_once()

    def test_conferma_ir_richiede_una_sequenza_libera_stabile(self):
        collegamento = Mock()
        collegamento.stato.side_effect = [("IDLE", ir) for ir in (1, 0, 1, 1, 1)]
        with patch.object(ciclo.protocollo, "monotonic", side_effect=[0, 0, .1, .2, .3, .5]), \
                patch.object(ciclo.protocollo, "sleep"):
            ciclo.protocollo.conferma_ir_libero(collegamento, 0)
        self.assertEqual(collegamento.stato.call_count, 5)

    def test_errore_file_del_display_resta_facoltativo(self):
        with patch.object(ciclo, "scrivi_atomico", side_effect=PermissionError), \
                patch.object(ciclo, "registra_errore") as registra:
            ciclo.Sessione("BOX7A", 1).lcd()
        registra.assert_called_once()

    def test_se_un_controllo_di_avvio_fallisce_non_inizia_alcuna_carta(self):
        sessione = Mock()
        sessione.dati = {"scatola": "SCT01", "totale_previsto": None}
        with patch.object(ciclo, "CatalogoLocale") as locale, patch.object(ciclo, "Riconoscitore"), \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "fotografa"), patch.object(ciclo, "CollegamentoWindows") as collegamento, \
                patch.object(ciclo, "scansione") as scansione, patch.object(ciclo, "arresta") as arresta:
            collegamento.return_value.stato.return_value = ("IDLE", 1)
            locale.return_value.stato_scatola.return_value = 0, 0
            with self.assertRaisesRegex(OSError, "Display scollegato"):
                ciclo.esegui("COM1", sessione, catalogo=["catalogo.json"],
                             ir_active=0, once=False, locale=True, segnala=Mock(), arresto_richiesto=lambda: False,
                             pronto=Mock(side_effect=OSError("Display scollegato")))
        scansione.assert_not_called()
        arresta.assert_called_once_with(collegamento.return_value)

    def test_arresto_dopo_una_carta(self):
        sessione = Mock()
        sessione.dati = {"scatola": "SCT01", "carte": 1, "totale_previsto": None}
        with patch.object(ciclo, "CatalogoLocale") as locale, patch.object(ciclo, "Riconoscitore"), \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "fotografa") as fotografa, \
                patch.object(ciclo, "CollegamentoWindows") as collegamento, \
                patch.object(ciclo, "scansione", return_value=True) as scansione, patch.object(ciclo, "arresta") as arresta:
            collegamento.return_value.stato.return_value = ("IDLE", 1)
            locale.return_value.stato_scatola.return_value = 0, 0
            esito = ciclo.esegui("COM1", sessione, catalogo=["catalogo.json"],
                                ir_active=0, once=False, locale=True, segnala=Mock(),
                                arresto_richiesto=Mock(side_effect=[False, False, True]))
        self.assertEqual(esito, 0)
        scansione.assert_called_once()
        fotografa.assert_called_once()
        arresta.assert_called_once_with(collegamento.return_value)

    def test_il_conteggio_della_scatola_riprende_e_si_ferma_al_totale(self):
        sessione = ciclo.Sessione("SCT01", 101)

        def una_carta(_collegamento, _sessione, coda, _foglio, **_kwargs):
            self.assertEqual(sessione.dati["carte"], 100)
            self.assertEqual(sessione.prossimo_id(), "000201")
            coda.put("lavoro")
            return True

        riga = {"ID scansione": "000201", "Nome carta": "Kuriboh", "File foto": "foto.jpg"}
        with patch.object(ciclo, "CatalogoLocale") as locale, patch.object(ciclo, "Riconoscitore"), \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "fotografa") as camera, patch.object(ciclo, "arresta"), \
                patch.object(elaborazione, "elabora_scansione", return_value=(riga, 60)), \
                patch.object(ciclo, "CollegamentoWindows") as collegamento, patch.object(ciclo, "pubblica_stato"), \
                patch.object(ciclo.Sessione, "lcd") as lcd, patch.object(ciclo, "scansione", side_effect=una_carta) as scan:
            locale.return_value.stato_scatola.return_value = 100, 200
            collegamento.return_value.stato.return_value = ("IDLE", 1)
            opzioni = dict(catalogo=[], ir_active=0, once=False,
                           locale=True, segnala=Mock(), arresto_richiesto=lambda: False)
            self.assertEqual(ciclo.esegui("COM1", sessione, **opzioni), 0)
            self.assertEqual((sessione.dati["carte"], sessione.dati["motivo_fine"]), (101, "totale_raggiunto"))
            self.assertEqual(lcd.call_count, 2)
            scan.assert_called_once()
            camera.reset_mock()
            self.assertEqual(ciclo.esegui("COM1", ciclo.Sessione("SCT01", 100), **opzioni), 0)
            camera.assert_not_called()

    def test_once_si_ferma_dopo_la_prima_carta_o_segnala_attesa_scaduta(self):
        for acquisita, esito in ((True, 0), (False, 1)):
            with self.subTest(acquisita=acquisita), \
                    patch.object(ciclo, "CatalogoLocale") as locale, patch.object(ciclo, "Riconoscitore"), \
                    patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                    patch.object(ciclo, "fotografa"), patch.object(ciclo, "CollegamentoWindows") as collegamento, \
                    patch.object(ciclo, "scansione", return_value=acquisita) as scansione, patch.object(ciclo, "arresta"):
                collegamento.return_value.stato.return_value = ("IDLE", 1)
                locale.return_value.stato_scatola.return_value = 0, 0
                self.assertEqual(ciclo.esegui("COM1", Mock(dati={"scatola": "SCT01", "carte": 0, "totale_previsto": None}),
                                             catalogo=[], ir_active=0, once=True, locale=True, segnala=Mock(),
                                             arresto_richiesto=lambda: False), esito)
                scansione.assert_called_once()

    def test_progressivo_a_sei_cifre_fino_al_limite(self):
        sessione = ciclo.Sessione("SCT01", None)
        with patch.object(ciclo, "salva_progressivo") as salva:
            self.assertEqual(sessione.prossimo_id(), "000001")
            sessione.riserva_id()
            self.assertEqual(sessione.prossimo_id(), "000002")
            sessione.progressivo = 99999
            self.assertEqual(sessione.prossimo_id(), "100000")
            sessione.riserva_id()
            with self.assertRaisesRegex(ValueError, "100000"):
                sessione.prossimo_id()
        self.assertEqual(salva.call_args_list, [call(1), call(100000)])


class TentativiFotoTest(unittest.TestCase):
    def setUp(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        self.pendente = dati / "pendente.json"
        self.foto_dopo_ir = dati / "foto_dopo_ir"
        self.cartella_foto = dati / "foto"
        self.enterContext(patch.object(ciclo, "PENDENTE", self.pendente))
        self.enterContext(patch.object(ciclo, "FOTO_DOPO_RECUPERO", self.foto_dopo_ir))
        self.enterContext(patch.object(ciclo, "salva_progressivo"))
        self.enterContext(patch.object(ciclo, "pubblica_stato"))
        self.enterContext(patch.object(ciclo.Sessione, "lcd"))
        self.enterContext(patch.object(ciclo.protocollo, "PAUSA_FOTO", 0))
        self.conferma_ir = self.enterContext(patch.object(ciclo.protocollo, "conferma_ir_libero"))
        self.vuota = self.enterContext(patch.object(ciclo, "piattaforma_vuota", return_value=False))
        self.fotografa = self.enterContext(patch.object(ciclo, "fotografa"))
        self.sessione = ciclo.Sessione("SCT01", None)
        self.collegamento = Mock(recupero=False)
        self.collegamento.stato.return_value = ("IDLE", 1)
        self.foglio = Mock()
        self.coda = SimpleQueue()
        self.scatti = dict(zip((40, 60, 80), map(self.foto, ("red", "blue", "green"))))
        self.fotografa.side_effect = self.scatti.values()

    @staticmethod
    def foto(colore):
        immagine = Image.new("RGB", (100, 80), colore)
        dati = BytesIO()
        immagine.save(dati, "JPEG", quality=100)
        immagine.info["jpeg_originale"] = dati.getvalue()
        return immagine

    def scansione(self, area_60=(.25, .25, .75, .75)):
        return ciclo.scansione(self.collegamento, self.sessione, self.coda, self.foglio,
                               ir_active=0, locale=True, segnala=Mock(), area_60=area_60)

    def test_pausa_e_zip_originali_prima_dello_scarico_e_coda_solo_dopo_eject(self):
        def invia(comando):
            if comando == "EJECT":
                self.assertEqual(self.fotografa.call_count, 3)
                self.assertTrue(self.coda.empty())
                self.collegamento.verifica_collegamento.assert_called()
                lavoro, = lavori_ocr(self.pendente)
                with ZipFile(lavoro) as archivio:
                    self.assertEqual(set(archivio.namelist()), {"scansione.json", "40.jpg", "60.jpg", "80.jpg"})
                    for angolo, immagine in self.scatti.items():
                        self.assertEqual(archivio.read(f"{angolo}.jpg"), immagine.info["jpeg_originale"])
                    metadati = json.loads(archivio.read("scansione.json"))
                    self.assertEqual((metadati["id"], metadati["angolo_foto"]), ("000001", 60))

        def attendi(evento, _durata):
            if evento == "DONE":
                self.assertFalse(self.coda.empty())

        self.collegamento.invia.side_effect = invia
        self.collegamento.attendi.side_effect = attendi
        with patch.object(ciclo.protocollo, "PAUSA_FOTO", 1), \
                patch.object(ciclo, "monotonic", side_effect=[0, 3, 3, 3, 4]):
            self.sessione.aggiorna = Mock()
            self.assertTrue(self.scansione())
        self.assertEqual(self.collegamento.invia.call_args_list,
                         [call("BEGIN"), call("RETAKE 60"), call("RETAKE 80"), call("EJECT")])
        self.assertEqual(self.coda.get_nowait().name, "000001.zip")
        self.vuota.assert_called_once_with(self.scatti[60].crop((25, 20, 75, 60)))
        self.conferma_ir.assert_called_once_with(self.collegamento, 0)
        self.foglio.registra.assert_not_called()
        self.assertFalse(self.pendente.exists())

    def test_piattaforma_vuota_si_scarica_e_si_riprova_senza_catalogare(self):
        self.vuota.return_value = True
        self.assertIsNone(self.scansione())
        self.assertEqual(self.fotografa.call_count, 2)
        self.collegamento.invia.assert_called_with("EJECT")
        self.assertEqual(self.sessione.progressivo, 0)
        self.assertEqual(lavori_ocr(self.pendente), [])
        self.assertTrue(self.coda.empty())
        self.assertFalse(self.pendente.exists())

    def test_timeout_caricamento_non_lascia_una_carta_pendente(self):
        self.collegamento.attendi.side_effect = ciclo.protocollo.ErroreESP32("DETECT_TIMEOUT")
        self.assertFalse(self.scansione())
        self.fotografa.assert_not_called()
        self.assertFalse(self.pendente.exists())

    def test_prima_carta_dopo_recupero_ir_marcata_una_sola_volta(self):
        def recupero(evento, _durata):
            if evento == "DONE":
                self.foto_dopo_ir.touch()

        self.collegamento.attendi.side_effect = recupero
        self.assertTrue(self.scansione())
        evento, durata = self.collegamento.attendi.call_args.args
        self.assertEqual(evento, "DONE")
        self.assertGreater(durata, ciclo.protocollo.tempo_massimo_recupero())
        self.collegamento.concluso_recupero.assert_called_once()
        self.assertTrue(self.foto_dopo_ir.exists())

        self.collegamento.attendi.side_effect = None
        self.fotografa.side_effect = self.scatti.values()
        self.assertTrue(self.scansione())
        for recuperata in (False, True):
            with ZipFile(self.coda.get_nowait()) as archivio:
                metadati = json.loads(archivio.read("scansione.json"))
                self.assertEqual(metadati["dopo_recupero"], recuperata)
        self.assertFalse(self.foto_dopo_ir.exists())

    def test_recupero_ir_esaurito_conserva_lo_stato_pendente(self):
        self.collegamento.recupero = True
        guasto = ciclo.protocollo.ErroreESP32("IR_BLOCKED")
        self.collegamento.attendi.side_effect = [None, None, None, guasto]

        with self.assertRaisesRegex(ciclo.protocollo.ErroreESP32, "dopo il recupero automatico"):
            self.scansione()

        self.collegamento.invia.assert_called_with("EJECT")
        self.collegamento.concluso_recupero.assert_not_called()
        self.assertEqual(json.loads(self.pendente.read_bytes())["id"], "000001")
        self.assertTrue(self.foto_dopo_ir.exists())

    def test_errore_inclinazione_o_fotocamera_conserva_la_carta_sulla_piattaforma(self):
        guasto_inclinazione = ciclo.protocollo.ErroreESP32("SERVO_PWM")
        guasto_camera = OSError("Android USB scollegato")
        for guasto in (guasto_inclinazione, guasto_camera):
            with self.subTest(guasto=guasto):
                self.collegamento.invia.reset_mock()
                self.collegamento.attendi.side_effect = [None, guasto] if guasto is guasto_inclinazione else None
                self.fotografa.side_effect = [self.scatti[40], guasto]
                with self.assertRaisesRegex(type(guasto), str(guasto)):
                    self.scansione()
                self.assertEqual(self.collegamento.invia.call_args_list, [call("BEGIN"), call("RETAKE 60")])
                self.assertEqual(json.loads(self.pendente.read_bytes())["fase"], "carta sulla piattaforma")
                self.assertEqual(lavori_ocr(self.pendente), [])
                self.assertTrue(self.coda.empty())

    def test_la_seconda_carta_viene_fotografata_mentre_la_prima_attende_ocr(self):
        primo_ocr = Event()
        seconda_fotografata = Event()
        secondo_batch = tuple(map(self.foto, ("yellow", "white", "black")))
        scatti = iter((self.scatti[40], *self.scatti.values(), *secondo_batch))
        riconoscitore = Mock()
        riconoscitore.riconosci.return_value = {"Nome carta": "Kuriboh", "Codice set": "LOB-EN001", "Passcode": "04000200"}

        def leggi(_foto, angolo):
            if not primo_ocr.is_set():
                primo_ocr.set()
                self.assertTrue(seconda_fotografata.wait(5))
            return {"angolo": angolo}

        def fotografa(*_args):
            foto = next(scatti)
            if foto is secondo_batch[-1]:
                self.assertTrue(primo_ocr.wait(5))
                self.foglio.registra.assert_not_called()
                seconda_fotografata.set()
            return foto

        riconoscitore.leggi_fotogramma.side_effect = leggi
        self.fotografa.side_effect = fotografa
        self.foglio.stato_scatola.return_value = (0, 0)
        self.sessione.dati["totale_previsto"] = 2
        salva_foto = partial(elaborazione.salva_foto, cartella=self.cartella_foto)
        with patch.object(ciclo, "CatalogoLocale", return_value=self.foglio), \
                patch.object(ciclo, "Riconoscitore", return_value=riconoscitore), \
                patch.object(ciclo, "leggi_area", return_value=None), \
                patch.object(ciclo, "CollegamentoWindows", return_value=self.collegamento), \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "arresta"), patch.object(riconoscimento, "is_retro_tcg", return_value=False), \
                patch.object(elaborazione, "salva_foto", side_effect=salva_foto):
            self.assertEqual(ciclo.esegui("COM1", self.sessione, catalogo=["catalogo.json"],
                                         ir_active=0, once=False, locale=True, segnala=Mock(),
                                         arresto_richiesto=lambda: False), 0)

        righe = [registrazione.args[0] for registrazione in self.foglio.registra.call_args_list]
        self.assertEqual([riga["ID scansione"] for riga in righe], ["000001", "000002"])
        for riga, foto in zip(righe, (self.scatti[60], secondo_batch[1])):
            jpeg = self.cartella_foto / "SCT01" / riga["File foto"]
            self.assertEqual(jpeg.read_bytes(), foto.info["jpeg_originale"])
        self.assertEqual(riconoscitore.leggi_fotogramma.call_count, 6)
        self.assertEqual(self.sessione.dati["carte"], 2)
        self.assertEqual(lavori_ocr(self.pendente), [])
