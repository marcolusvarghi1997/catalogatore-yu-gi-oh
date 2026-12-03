import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import ANY, DEFAULT, Mock, call, patch

import numpy as np
from PIL import Image

import ciclo_scansione as ciclo
from archivio.stato import scrivi_json


class ArrestoScansioneTest(unittest.TestCase):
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

        def una_carta(*_args, **_kwargs):
            self.assertEqual(sessione.dati["carte"], 100)
            self.assertEqual(sessione.prossimo_id(), "000201")
            sessione.aggiorna(carte=101)
            return True

        with patch.object(ciclo, "CatalogoLocale") as locale, patch.object(ciclo, "Riconoscitore"), \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "fotografa") as camera, patch.object(ciclo, "arresta"), \
                patch.object(ciclo, "CollegamentoWindows") as collegamento, patch.object(ciclo, "pubblica_stato"), \
                patch.object(ciclo.Sessione, "lcd") as lcd, patch.object(ciclo, "scansione", side_effect=una_carta) as scan:
            locale.return_value.stato_scatola.return_value = 100, 200
            collegamento.return_value.stato.return_value = ("IDLE", 1)
            opzioni = dict(catalogo=[], ir_active=0, once=False,
                           locale=True, segnala=Mock(), arresto_richiesto=lambda: False)
            self.assertEqual(ciclo.esegui("COM1", sessione, **opzioni), 0)
            self.assertEqual((sessione.dati["carte"], sessione.dati["motivo_fine"]), (101, "totale_raggiunto"))
            lcd.assert_called_once()
            scan.assert_called_once()
            camera.reset_mock()
            self.assertEqual(ciclo.esegui("COM1", ciclo.Sessione("SCT01", 100), **opzioni), 0)
            camera.assert_not_called()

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
        patcher = patch.multiple(ciclo, PENDENTE=DEFAULT, scrivi_json=DEFAULT,
                                 salva_foto=DEFAULT, attendi_lavoro=DEFAULT)
        self.mock = patcher.start()
        self.addCleanup(patcher.stop)
        percorso_ir = Path(self.enterContext(TemporaryDirectory())) / "foto_dopo_ir"
        self.foto_dopo_ir = self.enterContext(patch.object(ciclo, "FOTO_DOPO_RECUPERO", percorso_ir))
        self.accoda_foto = Mock()
        pausa = patch.object(ciclo.protocollo, "PAUSA_FOTO", 0)
        pausa.start()
        self.addCleanup(pausa.stop)
        retro = patch.object(ciclo, "is_retro_tcg", return_value=False)
        self.retro = retro.start()
        self.addCleanup(retro.stop)
        self.vuota = self.enterContext(patch.object(ciclo, "piattaforma_vuota", return_value=False))
        self.enterContext(patch.object(ciclo.protocollo, "conferma_ir_libero"))
        self.mock["attendi_lavoro"].side_effect = (
            lambda _esecutore, _collegamento, _scadenza, funzione, *argomenti: funzione(*argomenti)
        )
        self.mock["salva_foto"].return_value = Path("foto.jpg")
        self.sessione = Mock()
        self.sessione.prossimo_id.return_value = "000001"
        self.sessione.dati = {"scatola": "SCT01", "carte": 0}
        self.collegamento = Mock()
        self.collegamento.stato.return_value = ("IDLE", 1)
        self.fotografa = self.enterContext(patch.object(ciclo, "fotografa"))
        self.prima = Image.new("RGB", (100, 80), "red")
        self.seconda = Image.new("RGB", (100, 80), "blue")
        self.terza = Image.new("RGB", (100, 80), "green")
        self.fotografa.side_effect = [self.prima, self.seconda, self.terza]
        self.riconoscitore = Mock()
        self.riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo: {"angolo": angolo}
        self.foglio = Mock()
        self.eventi = Mock()
        self.eventi.attach_mock(self.collegamento.invia, "invia")
        self.eventi.attach_mock(self.collegamento.attendi, "attendi")
        self.eventi.attach_mock(self.fotografa, "fotografa")
        self.eventi.attach_mock(self.riconoscitore.leggi_fotogramma, "leggi_fotogramma")
        self.eventi.attach_mock(self.foglio.registra, "registra")
        self.eventi.attach_mock(self.accoda_foto, "accoda_foto")
        self.ocr_incerto = ciclo.OCRDaVerificare("Riflesso", [], {})
        self.carta_completa = {"Nome carta": "Kuriboh", "Codice set": "LOB-EN001", "Passcode": "04000200"}

    def scansione(self):
        return ciclo.scansione(self.collegamento, self.sessione, Mock(), self.riconoscitore, self.foglio,
                               ir_active=0, locale=True, segnala=Mock(),
                               area_60=(.25, .25, .75, .75), foto_da_verificare=self.accoda_foto)

    def verifica_foto_a_60(self, codice):
        foto, scatola, _, codice_salvato, _ = self.mock["salva_foto"].call_args.args
        self.assertEqual((foto.size, foto.getpixel((0, 0)), scatola, codice_salvato),
                         ((50, 40), (0, 0, 255), "SCT01", codice))

    def test_ocr_su_tutti_gli_originali_e_jpeg_dal_crop_a_60(self):
        self.riconoscitore.riconosci.return_value = self.carta_completa

        self.assertTrue(self.scansione())

        self.assertEqual(self.collegamento.invia.call_args_list,
                         [call("BEGIN"), call("RETAKE 60"), call("RETAKE 80"), call("EJECT")])
        self.assertEqual(self.fotografa.call_count, 3)
        self.assertEqual(self.riconoscitore.leggi_fotogramma.call_args_list,
                         [call(self.prima, 40), call(self.seconda, 60), call(self.terza, 80)])
        letture = [{"angolo": angolo} for angolo in (40, 60, 80)]
        self.assertEqual(self.riconoscitore.riconosci.call_args_list, [call(letture[:i]) for i in (1, 2, 3)])
        self.verifica_foto_a_60("LOB-EN001")
        self.accoda_foto.assert_not_called()

    def test_secondo_ocr_riuscito(self):
        self.riconoscitore.riconosci.return_value = self.carta_completa

        self.assertTrue(self.scansione())

        riga, = self.foglio.registra.call_args.args
        self.assertEqual(riga["Nome carta"], "Kuriboh")
        self.foglio.registra.assert_called_once()
        self.eventi.assert_has_calls([
            call.leggi_fotogramma(self.prima, 40), call.invia("RETAKE 60"), call.attendi("RETAKE_READY", ANY),
            call.fotografa(ANY, ANY), call.leggi_fotogramma(self.seconda, 60), call.invia("RETAKE 80"),
            call.attendi("RETAKE_READY", ANY), call.fotografa(ANY, ANY), call.leggi_fotogramma(self.terza, 80),
            call.registra(riga), call.invia("EJECT"),
        ])
        self.verifica_foto_a_60("LOB-EN001")
        self.accoda_foto.assert_not_called()

    def test_ruota_lo_scatto_a_60_dalle_coordinate_disponibili_a_80(self):
        self.riconoscitore.riconosci.return_value = self.carta_completa
        self.riconoscitore.leggi_fotogramma.side_effect = [
            {"angolo": 40, "rotazione": None}, {"angolo": 60, "rotazione": None}, {"angolo": 80, "rotazione": 90},
        ]
        self.seconda.paste("white", (25, 20, 35, 30))

        self.assertTrue(self.scansione())

        foto = self.mock["salva_foto"].call_args.args[0]
        self.assertEqual(foto.size, (40, 50))
        self.assertEqual(foto.getpixel((0, 0)), (0, 0, 255))
        self.assertEqual(foto.getpixel((0, 49)), (255, 255, 255))

    def test_il_riferimento_ha_priorita_sull_ocr_e_il_jpeg_usa_solo_i_bordi_a_60(self):
        self.riconoscitore.riconosci.return_value = self.carta_completa
        self.riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo: {"angolo": angolo, "rotazione": 180}
        bordo = np.float32(((30, 30), (32, 50)))
        carta = Image.new("RGB", (44, 30), "blue")
        carta.paste("white", (40, 0, 44, 4))
        with patch.object(ciclo, "allinea_riferimenti", return_value=(self.seconda, bordo)) as allinea, \
                patch.object(ciclo, "ritaglia_carta", return_value=carta) as ritaglia:
            self.assertTrue(self.scansione())
        allinea.assert_called_once_with(self.seconda, None)
        _, calibrata, linea = ritaglia.call_args.args
        self.assertTrue(calibrata)
        np.testing.assert_array_equal(linea, bordo - (25, 20))
        foto = self.mock["salva_foto"].call_args.args[0]
        self.assertEqual(foto.size, (30, 44))
        self.assertEqual(foto.getpixel((0, 0)), (255, 255, 255))

    def test_retro_visivo_salva_esito_e_foto_senza_ocr(self):
        self.retro.return_value = True
        self.assertTrue(self.scansione())
        self.riconoscitore.leggi_fotogramma.assert_not_called()
        self.riconoscitore.riconosci.assert_not_called()
        riga, = self.foglio.registra.call_args.args
        self.assertEqual(riga["Esito riconoscimento"], "Carta capovolta")
        self.assertEqual(riga["Fonte riconoscimento"], "Riconoscimento visivo del retro")
        self.eventi.assert_has_calls([call.registra(riga), call.invia("EJECT")])
        self.verifica_foto_a_60("RETRO")
        self.accoda_foto.assert_called_once_with("foto.jpg", "")

    def test_set_mancante_riprova_fino_a_80_gradi_e_salva_foto_e_nome(self):
        self.riconoscitore.riconosci.return_value = {"Nome carta": "Kuriboh", "Passcode": "04000200"}

        self.assertTrue(self.scansione())

        riga, = self.foglio.registra.call_args.args
        self.assertEqual(riga["Nome carta"], "Kuriboh")
        self.assertEqual(riga["Scatola"], "SCT01")
        self.assertEqual(riga["File foto"], "foto.jpg")
        self.assertEqual(self.fotografa.call_count, 3)
        self.assertEqual(self.collegamento.invia.call_args_list,
                         [call("BEGIN"), call("RETAKE 60"), call("RETAKE 80"), call("EJECT")])
        self.verifica_foto_a_60("ND")
        self.eventi.assert_has_calls([
            call.registra(riga), call.invia("EJECT"), call.attendi("DONE", ANY), call.accoda_foto("foto.jpg", ANY),
        ])
        self.assertIn("Campi mancanti · Codice set", self.accoda_foto.call_args.args[1])

    def test_errore_di_coda_non_ferma_lo_scarico(self):
        self.riconoscitore.riconosci.return_value = {"Nome carta": "Kuriboh", "Passcode": "04000200"}
        self.accoda_foto.side_effect = PermissionError("Coda non scrivibile")
        with patch.object(ciclo, "registra_errore") as registra:
            self.assertTrue(self.scansione())
        self.eventi.assert_has_calls([call.invia("EJECT"), call.attendi("DONE", ANY), call.accoda_foto("foto.jpg", ANY)])
        self.assertEqual(self.mock["scrivi_json"].call_args_list[0].args[1]["ir_active"], 0)
        registra.assert_called_once()

    def test_ocr_senza_abbinamento_conserva_ritaglio_e_passcode(self):
        sconosciuta = ciclo.OCRDaVerificare("Carta sconosciuta", [], {"Passcode OCR": "00123456"})
        self.riconoscitore.riconosci.side_effect = [self.ocr_incerto, sconosciuta, sconosciuta, sconosciuta]
        self.assertTrue(self.scansione())
        riga, = self.foglio.registra.call_args.args
        self.assertEqual(riga["Passcode OCR"], "00123456")
        self.assertEqual(riga["File foto"], "foto.jpg")
        self.verifica_foto_a_60("ND")
        self.accoda_foto.assert_called_once_with("foto.jpg", ANY)
        self.assertIn("Carta sconosciuta", self.accoda_foto.call_args.args[1])

    def test_il_ritaglio_calibrato_completa_un_abbinamento_incompleto(self):
        incompleta = {"Nome carta": "Kuriboh", "Passcode": "04000200"}
        self.riconoscitore.riconosci.side_effect = [incompleta] * 3 + [self.carta_completa]

        self.assertTrue(self.scansione())

        self.assertEqual(self.foglio.registra.call_args.args[0]["Codice set"], "LOB-EN001")
        self.assertEqual(self.riconoscitore.riconosci.call_args.args[0][-1]["zona"], "ritaglio calibrato")
        self.accoda_foto.assert_not_called()

    def test_piattaforma_vuota_si_scarica_e_si_riprova_senza_catalogare(self):
        self.vuota.return_value = True

        self.assertIsNone(self.scansione())

        self.collegamento.invia.assert_called_with("EJECT")
        self.foglio.registra.assert_not_called()
        self.mock["PENDENTE"].unlink.assert_called_once()
        self.sessione.riserva_id.assert_not_called()
        self.accoda_foto.assert_not_called()

    def test_recupero_automatico_dopo_scarico_riesce_senza_duplicare_la_riga(self):
        self.riconoscitore.riconosci.return_value = self.carta_completa

        def recupero(evento, _durata):
            if evento == "DONE":
                self.foto_dopo_ir.touch()

        self.collegamento.attendi.side_effect = recupero

        self.assertTrue(self.scansione())

        self.foglio.registra.assert_called_once()
        self.assertEqual(self.collegamento.invia.call_args_list,
                         [call("BEGIN"), call("RETAKE 60"), call("RETAKE 80"), call("EJECT")])
        evento, durata = self.collegamento.attendi.call_args.args
        self.assertEqual(evento, "DONE")
        self.assertGreater(durata, ciclo.protocollo.tempo_massimo_recupero())
        self.collegamento.concluso_recupero.assert_called_once()
        self.mock["PENDENTE"].unlink.assert_called_once()
        self.accoda_foto.assert_not_called()
        self.assertTrue(self.foto_dopo_ir.exists())

        self.collegamento.attendi.side_effect = None
        self.fotografa.side_effect = [self.prima, self.seconda, self.terza]
        self.sessione.prossimo_id.return_value = "000002"
        self.assertTrue(self.scansione())
        self.accoda_foto.assert_called_once_with("foto.jpg", ciclo.MOTIVO_FOTO_RECUPERO)
        self.assertEqual(self.foglio.registra.call_args.args[0]["ID scansione"], "000002")
        self.assertFalse(self.foto_dopo_ir.exists())

    def test_recupero_automatico_esaurito_conserva_la_riga_pendente(self):
        self.riconoscitore.riconosci.return_value = self.carta_completa
        self.collegamento.recupero = True
        guasto = ciclo.protocollo.ErroreESP32("IR_BLOCKED")
        self.collegamento.attendi.side_effect = [None, None, None, guasto]

        with self.assertRaisesRegex(ciclo.protocollo.ErroreESP32, "dopo il recupero automatico"):
            self.scansione()

        self.foglio.registra.assert_called_once()
        self.collegamento.invia.assert_has_calls([call("BEGIN"), call("RETAKE 60"), call("RETAKE 80"), call("EJECT")])
        self.collegamento.concluso_recupero.assert_not_called()
        self.mock["PENDENTE"].unlink.assert_not_called()
        self.assertTrue(self.foto_dopo_ir.exists())

    def test_a_80_si_aggiunge_la_lettura_intera_e_si_tiene_la_foto_a_60(self):
        self.riconoscitore.riconosci.side_effect = [self.ocr_incerto, {"Nome carta": "Kuriboh"}, self.carta_completa]
        self.assertTrue(self.scansione())
        self.assertEqual(self.collegamento.invia.call_args_list,
                         [call("BEGIN"), call("RETAKE 60"), call("RETAKE 80"), call("EJECT")])
        self.riconoscitore.leggi_fotogramma.assert_called_with(self.terza, 80)
        self.riconoscitore.riconosci.assert_called_with([{"angolo": 40}, {"angolo": 60}, {"angolo": 80}])
        self.verifica_foto_a_60("LOB-EN001")
        self.accoda_foto.assert_not_called()

    def test_il_caricamento_successivo_parte_mentre_l_ultima_lettura_ocr_e_in_corso(self):
        ocr_iniziato = Event()
        successiva_caricata = Event()
        pendente = Path(self.enterContext(TemporaryDirectory())) / "pendente.json"
        self.sessione.prossimo_id.side_effect = ["000001", "000002"]
        self.riconoscitore.riconosci.return_value = self.carta_completa

        def leggi(_foto, angolo):
            if angolo == 80:
                ocr_iniziato.set()
                self.assertTrue(successiva_caricata.wait(2))
            return {"angolo": angolo}

        def attendi(evento, _durata):
            if evento == "DONE":
                self.assertTrue(ocr_iniziato.wait(2))
                self.assertTrue((pendente.parent / "foto_recupero_000001.jpg").is_file())
            if evento == "CAPTURE" and ocr_iniziato.is_set():
                stato = json.loads(pendente.read_bytes())
                self.assertEqual(stato["successiva"]["id"], "000002")
                self.foglio.registra.assert_not_called()
                successiva_caricata.set()

        self.riconoscitore.leggi_fotogramma.side_effect = leggi
        self.collegamento.attendi.side_effect = attendi
        with patch.object(ciclo, "PENDENTE", pendente), patch.object(ciclo, "scrivi_json", scrivi_json), \
                ThreadPoolExecutor(max_workers=1) as esecutore:
            esito = ciclo.scansione(self.collegamento, self.sessione, esecutore, self.riconoscitore, self.foglio,
                                    ir_active=0, locale=True, segnala=Mock(), anticipa=lambda: True)
        self.assertEqual(esito["fase"], "carta sulla piattaforma")
        self.assertEqual(json.loads(pendente.read_bytes()), esito)
        self.assertFalse((pendente.parent / "foto_recupero_000001.jpg").exists())
        self.foglio.registra.assert_called_once()
        self.assertEqual(self.collegamento.invia.call_args_list,
                         [call("BEGIN"), call("RETAKE 60"), call("RETAKE 80"), call("EJECT"), call("BEGIN")])

    def test_il_caricamento_successivo_fallito_conserva_il_salvataggio_della_prima_carta(self):
        pendente = Path(self.enterContext(TemporaryDirectory())) / "pendente.json"
        self.sessione.prossimo_id.side_effect = ["000001", "000002"]
        self.riconoscitore.riconosci.return_value = self.carta_completa
        self.collegamento.attendi.side_effect = [None] * 4 + [ciclo.protocollo.ErroreESP32("DC_PWM")]
        with patch.object(ciclo, "PENDENTE", pendente), patch.object(ciclo, "scrivi_json", scrivi_json), \
                ThreadPoolExecutor(max_workers=1) as esecutore:
            with self.assertRaisesRegex(ciclo.protocollo.ErroreESP32, "DC_PWM"):
                ciclo.scansione(self.collegamento, self.sessione, esecutore, self.riconoscitore, self.foglio,
                                ir_active=0, locale=True, segnala=Mock(), anticipa=lambda: True)
        stato = json.loads(pendente.read_bytes())
        self.assertEqual(stato["fase"], "salvataggio e scarico confermati")
        self.assertEqual(stato["riga"]["ID scansione"], "000001")
        self.assertEqual(stato["successiva"]["id"], "000002")
        self.foglio.registra.assert_called_once()

    def test_inclinazione_fallita_ferma_la_scansione(self):
        self.riconoscitore.riconosci.side_effect = self.ocr_incerto
        self.collegamento.attendi.side_effect = [None, ciclo.protocollo.ErroreESP32("SERVO_PWM")]

        with self.assertRaisesRegex(ciclo.protocollo.ErroreESP32, "SERVO_PWM"):
            self.scansione()

        self.assertEqual(self.collegamento.invia.call_args_list, [call("BEGIN"), call("RETAKE 60")])
        self.fotografa.assert_called_once()
        self.foglio.registra.assert_not_called()
        self.accoda_foto.assert_not_called()
        self.mock["PENDENTE"].unlink.assert_not_called()

    def test_seconda_foto_fallita_ferma_la_scansione(self):
        self.riconoscitore.riconosci.side_effect = self.ocr_incerto
        self.fotografa.side_effect = [self.prima, OSError("Android USB scollegato")]

        with self.assertRaisesRegex(OSError, "Android USB scollegato"):
            self.scansione()

        self.assertEqual(self.collegamento.invia.call_args_list, [call("BEGIN"), call("RETAKE 60")])
        self.riconoscitore.leggi_fotogramma.assert_called_once_with(self.prima, 40)
        self.foglio.registra.assert_not_called()
        self.accoda_foto.assert_not_called()
        self.mock["PENDENTE"].unlink.assert_not_called()
