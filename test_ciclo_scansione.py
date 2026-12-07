import json
import os
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch
from zipfile import ZipFile

from PIL import Image

import ciclo_scansione as ciclo
from archivio import stato
from archivio.file_locali import apri_lettura_condivisa
from archivio.stato import lavori_ocr, lavori_pronti, metadati_lavoro


class ArrestoScansioneTest(unittest.TestCase):
    def setUp(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(ciclo, "PENDENTE", dati / "pendente.json"))
        self.enterContext(patch.object(ciclo, "leggi_area", return_value=None))

    def test_tentativi_ir_al_caricamento_segnalano_un_solo_avvio(self):
        avviso = Mock()
        collegamento = ciclo.CollegamentoWindows(Mock(), Mock(), avviso)
        eventi = ["RECOVERING 1", "RECOVERING 2", "IR_CLEAR", "CAPTURE"]
        with patch.object(ciclo, "FOTO_DOPO_RECUPERO") as foto, \
                patch.object(ciclo.protocollo.Collegamento, "verifica_collegamento", side_effect=eventi):
            for evento in eventi[:-1]:
                self.assertEqual(collegamento.verifica_collegamento(), evento)
            self.assertEqual(avviso.call_args_list, [call(False), call(True)])
            self.assertEqual(collegamento.verifica_collegamento(), "CAPTURE")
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

    def test_fine_scansione_salva_motivo_e_scrive_un_log_con_i_secondi(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        sessione = ciclo.Sessione("BOX7A", None)
        from archivio.stato import registra_evento

        with patch.object(ciclo, "pubblica_stato") as pubblica, \
                patch.object(ciclo, "registra_evento", wraps=lambda fase, testo: registra_evento(fase, testo, dati / "log")):
            sessione.concludi("timeout_carta")
            self.assertEqual(pubblica.call_args.args[0]["motivo_fine"], "timeout_carta")
        testo = (dati / "log").read_text(encoding="utf-8")
        self.assertRegex(testo, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2} \[fine scansione\]")
        self.assertIn("timeout_carta", testo)

    @unittest.skipUnless(os.name == "nt", "Riproduce il blocco di condivisione Windows.")
    def test_lo_stato_si_sostituisce_con_un_lettore_aperto_e_un_blocco_esterno_non_ferma_la_scansione(self):
        percorso = Path(self.enterContext(TemporaryDirectory())) / "stato.json"
        sessione = ciclo.Sessione("BOX01", 2)
        with patch.object(ciclo, "pubblica_stato", side_effect=lambda dati: stato.pubblica_stato(dati, percorso)), \
                patch.object(ciclo, "registra_errore") as registro:
            sessione.aggiorna(fase="avvio")
            with apri_lettura_condivisa(percorso) as lettore:
                sessione.aggiorna(fase="motori in movimento")
                self.assertEqual(json.load(lettore)["fase"], "avvio")
                self.assertEqual(json.loads(percorso.read_bytes())["fase"], "motori in movimento")
            with percorso.open("rb"):
                sessione.aggiorna(fase="fotografia")
                sessione.aggiorna(carte=1)
                self.assertEqual(sessione.dati["carte"], 1)
                self.assertTrue(sessione.stato_occupato)
            sessione.aggiorna(forza=True, fase="scarico completato")
            self.assertEqual(json.loads(percorso.read_bytes())["carte"], 1)
            self.assertFalse(sessione.stato_occupato)
        registro.assert_called_once()
        self.assertIsInstance(registro.call_args.args[1], PermissionError)

    def test_le_sessioni_sommano_i_secondi_delle_singole_carte_anche_in_auto(self):
        percorso = Path(self.enterContext(TemporaryDirectory())) / "tempi.json"
        with patch.object(stato, "FILE_TEMPI_SCANSIONE", percorso), patch.object(ciclo, "pubblica_stato"), \
                patch.object(ciclo, "registra_evento"), patch.object(ciclo, "monotonic", return_value=100):
            prima = ciclo.Sessione("BOX01", 1)
            prima.misura_carta(80)
            prima.concludi("totale_raggiunto")
            self.assertEqual(stato.tempi_scansione(), (1, 20))
            seconda = ciclo.Sessione("BOX02", None)
            seconda.misura_carta(70)
            seconda.misura_carta(60)
            seconda.concludi("timeout_carta")
            self.assertEqual(stato.tempi_scansione(), (3, 90))

    def test_se_un_controllo_di_avvio_fallisce_non_inizia_alcuna_carta(self):
        sessione = Mock()
        sessione.dati = {"scatola": "SCT01", "totale_previsto": None}
        with patch.object(ciclo, "CatalogoLocale") as locale, \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "fotografa") as fotografa, patch.object(ciclo, "CollegamentoWindows") as collegamento, \
                patch.object(ciclo, "scansione") as scansione, patch.object(ciclo, "arresta") as arresta:
            collegamento.return_value.stato.return_value = ("IDLE", 1)
            locale.return_value.stato_scatola.return_value = 0, 0
            collegamento.return_value.versione = "9"
            with self.assertRaisesRegex(ciclo.protocollo.ErroreESP32, "protocollo 10"):
                ciclo.esegui("COM1", sessione, catalogo=["catalogo.json"],
                             ir_active=0, once=False, locale=True, segnala=Mock(), arresto_richiesto=lambda: False)
            fotografa.assert_not_called()
            collegamento.return_value.versione = ciclo.protocollo.VERSIONE_PROTOCOLLO
            with self.assertRaisesRegex(OSError, "Display scollegato"):
                ciclo.esegui("COM1", sessione, catalogo=["catalogo.json"],
                             ir_active=0, once=False, locale=True, segnala=Mock(), arresto_richiesto=lambda: False,
                             pronto=Mock(side_effect=OSError("Display scollegato")))
        scansione.assert_not_called()
        arresta.assert_called_once_with(collegamento.return_value)

    def test_arresto_dopo_una_carta(self):
        sessione = Mock()
        sessione.dati = {"scatola": "SCT01", "carte": 1, "totale_previsto": None}
        with patch.object(ciclo, "CatalogoLocale") as locale, \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "fotografa") as fotografa, \
                patch.object(ciclo, "CollegamentoWindows") as collegamento, \
                patch.object(ciclo, "scansione", return_value=True) as scansione, patch.object(ciclo, "arresta") as arresta:
            collegamento.return_value.stato.return_value = ("IDLE", 1)
            collegamento.return_value.versione = ciclo.protocollo.VERSIONE_PROTOCOLLO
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

        def una_carta(_collegamento, _sessione, _foglio, **_kwargs):
            self.assertEqual(sessione.dati["carte"], 100)
            self.assertEqual(sessione.prossimo_id(), "000201")
            return True

        with patch.object(ciclo, "CatalogoLocale") as locale, \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "fotografa") as camera, patch.object(ciclo, "arresta"), \
                patch.object(ciclo, "CollegamentoWindows") as collegamento, patch.object(ciclo, "pubblica_stato"), \
                patch.object(ciclo.Sessione, "lcd") as lcd, patch.object(ciclo, "scansione", side_effect=una_carta) as scan:
            locale.return_value.stato_scatola.return_value = 100, 200
            collegamento.return_value.stato.return_value = ("IDLE", 1)
            collegamento.return_value.versione = ciclo.protocollo.VERSIONE_PROTOCOLLO
            opzioni = dict(catalogo=[], ir_active=0, once=False,
                           locale=True, segnala=Mock(), arresto_richiesto=lambda: False)
            self.assertEqual(ciclo.esegui("COM1", sessione, **opzioni), 0)
            self.assertEqual((sessione.dati["carte"], sessione.dati["motivo_fine"]), (101, "totale_raggiunto"))
            self.assertEqual(sessione.carte_misurate, 1)
            self.assertEqual(lcd.call_count, 2)
            scan.assert_called_once()
            camera.reset_mock()
            self.assertEqual(ciclo.esegui("COM1", ciclo.Sessione("SCT01", 100), **opzioni), 0)
            camera.assert_not_called()

    def test_con_un_catalogo_gia_allineato_l_avvio_di_telegram_usa_il_csv(self):
        sessione = ciclo.Sessione("SCT01", 1)
        with patch.object(ciclo, "CatalogoLocale") as locale, patch.object(ciclo, "CatalogoGoogle"), \
                patch.object(ciclo, "CatalogoSincronizzato") as foglio, \
                patch.object(ciclo, "pubblica_stato"), patch.object(ciclo.Sessione, "lcd"):
            foglio.return_value.allineato_con_foglio.return_value = True
            locale.return_value.stato_scatola.return_value = 1, 200
            esito = ciclo.esegui("COM1", sessione, catalogo=[], ir_active=0, once=False, locale=False,
                                 segnala=Mock(), arresto_richiesto=lambda: False, sincronizzazione_in_background=True)
        self.assertEqual(esito, 0)
        self.assertEqual(sessione.prossimo_id(), "000201")
        foglio.return_value.sincronizza.assert_not_called()

    def test_il_totale_della_sessione_conta_solo_le_nuove_carte(self):
        for richieste, conserva in ((2, False), (2, True), (1, True)):
            with self.subTest(richieste=richieste, conserva=conserva):
                sessione = ciclo.Sessione("BOX01", richieste, totale_sessione=True)
                pronto = Mock()
                da_scansionare = richieste - int(conserva)

                def calibra(*_args, **_kwargs):
                    if conserva:
                        sessione.aggiorna(carte=sessione.dati["carte"] + 1)
                    return (.1, .2, .8, .9)

                with patch.object(ciclo, "CatalogoLocale") as locale, \
                        patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                        patch.object(ciclo, "fotografa"), patch.object(ciclo, "arresta"), \
                        patch.object(ciclo, "CollegamentoWindows") as collegamento, patch.object(ciclo, "pubblica_stato"), \
                        patch.object(ciclo.Sessione, "lcd"), patch.object(ciclo, "calibra_crop", side_effect=calibra), \
                        patch.object(ciclo, "scansione", side_effect=[True] * da_scansionare) as scansione:
                    locale.return_value.stato_scatola.return_value = (77, 200)
                    collegamento.return_value.stato.return_value = ("IDLE", 1)
                    collegamento.return_value.versione = ciclo.protocollo.VERSIONE_PROTOCOLLO
                    self.assertEqual(ciclo.esegui("COM1", sessione, catalogo=[], ir_active=0, once=False,
                                                 locale=True, segnala=Mock(), arresto_richiesto=lambda: False,
                                                 pronto=pronto, seleziona_crop=Mock(), conserva_calibrazione=conserva), 0)

                self.assertEqual(sessione.dati["carte_iniziali"], 77)
                self.assertEqual(sessione.dati["carte"], 77 + richieste)
                self.assertEqual(sessione.dati["totale_previsto"], 77 + richieste)
                self.assertEqual(sessione.dati["motivo_fine"], "totale_raggiunto")
                self.assertEqual(scansione.call_count, da_scansionare)
                self.assertEqual(pronto.call_count, int(da_scansionare > 0))

    def test_once_si_ferma_dopo_la_prima_carta_o_segnala_attesa_scaduta(self):
        for acquisita, esito in ((True, 0), (False, 1)):
            with self.subTest(acquisita=acquisita), \
                    patch.object(ciclo, "CatalogoLocale") as locale, \
                    patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                    patch.object(ciclo, "fotografa"), patch.object(ciclo, "CollegamentoWindows") as collegamento, \
                    patch.object(ciclo, "scansione", return_value=acquisita) as scansione, patch.object(ciclo, "arresta"):
                collegamento.return_value.stato.return_value = ("IDLE", 1)
                collegamento.return_value.versione = ciclo.protocollo.VERSIONE_PROTOCOLLO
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
        self.pausa_foto = ciclo.protocollo.PAUSA_FOTO
        self.enterContext(patch.object(ciclo.protocollo, "PAUSA_FOTO", 0))
        self.assestamento = self.enterContext(patch.object(ciclo, "attendi_assestamento"))
        self.conferma_ir = self.enterContext(patch.object(ciclo.protocollo, "conferma_ir_libero"))
        self.vuota = self.enterContext(patch.object(ciclo, "piattaforma_vuota", return_value=False))
        self.fotografa = self.enterContext(patch.object(ciclo, "fotografa"))
        self.sessione = ciclo.Sessione("SCT01", None)
        self.collegamento = Mock(recupero=False, versione=ciclo.protocollo.VERSIONE_PROTOCOLLO)
        self.collegamento.stato.return_value = ("IDLE", 1)
        self.foglio = Mock()
        self.scatti = dict(zip((40, 60, 80), map(self.foto, ("red", "blue", "green"))))
        self.scatti[60].info["jpeg_flash"] = self.foto("white").info["jpeg_originale"]
        self.fotografa.side_effect = self.scatti.values()

    @staticmethod
    def foto(colore):
        immagine = Image.new("RGB", (100, 80), colore)
        immagine.paste((50, 50, 50), (30, 25, 70, 55))
        dati = BytesIO()
        immagine.save(dati, "JPEG", quality=100)
        immagine.info["jpeg_originale"] = dati.getvalue()
        return immagine

    def scansione(self, area_60=(.25, .25, .75, .75)):
        return ciclo.scansione(self.collegamento, self.sessione, self.foglio,
                               ir_active=0, locale=True, segnala=Mock(), area_60=area_60)

    def test_assestamento_e_zip_originali_prima_dello_scarico_ocr_dopo_conferma(self):
        def invia(comando):
            if comando == "EJECT":
                self.assertEqual(self.fotografa.call_count, 3)
                self.assertEqual(lavori_pronti(self.pendente), [])
                self.assertEqual(self.collegamento.verifica_collegamento.call_count, 2)
                lavoro, = lavori_ocr(self.pendente)
                with ZipFile(lavoro) as archivio:
                    self.assertEqual(archivio.namelist(), ["scansione.json", "40.jpg", "60.jpg", "60-flash.jpg", "80.jpg"])
                    for angolo, immagine in self.scatti.items():
                        self.assertEqual(archivio.read(f"{angolo}.jpg"), immagine.info["jpeg_originale"])
                    self.assertEqual(archivio.read("60-flash.jpg"), self.scatti[60].info["jpeg_flash"])
                    metadati = json.loads(archivio.read("scansione.json"))
                    self.assertEqual((metadati["id"], metadati["angolo_foto"]), ("000001", 60))

        def attendi(evento, _durata):
            if evento == ("DONE", "CAPTURE"):
                self.assertEqual(lavori_pronti(self.pendente), [])

        self.collegamento.invia.side_effect = invia
        self.collegamento.attendi.side_effect = attendi
        with patch.object(ciclo.protocollo, "PAUSA_FOTO", self.pausa_foto), \
                patch.object(ciclo, "monotonic", side_effect=[0, 3, 3, 4, 4.49, 4.5]):
            self.sessione.aggiorna = Mock()
            self.assertTrue(self.scansione())
        self.assertEqual(self.collegamento.invia.call_args_list,
                         [call("BEGIN"), call("RETAKE 60"), call("RETAKE 80"), call("EJECT")])
        self.assertEqual([c.kwargs["con_flash"] for c in self.fotografa.call_args_list], [False, True, False])
        self.assertEqual([l.name for l in lavori_pronti(self.pendente)], ["000001.zip"])
        self.assertEqual(self.assestamento.call_args_list, [call(self.collegamento, 1.5)] * 2)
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
        self.assertEqual(lavori_pronti(self.pendente), [])
        self.assertFalse(self.pendente.exists())

    def test_timeout_caricamento_non_lascia_una_carta_pendente(self):
        self.collegamento.attendi.side_effect = ciclo.protocollo.ErroreESP32("DETECT_TIMEOUT")
        self.assertFalse(self.scansione())
        self.fotografa.assert_not_called()
        self.assertFalse(self.pendente.exists())

    def test_lo_scarico_sblocca_l_ocr_anche_con_una_lettura_concorrente(self):
        rimuovi = Path.unlink
        bloccato = True

        def rimuovi_dopo_lettura(percorso, *args, **kwargs):
            nonlocal bloccato
            if percorso == self.pendente and bloccato:
                bloccato = False
                raise PermissionError("Il processo OCR sta leggendo il file.")
            return rimuovi(percorso, *args, **kwargs)

        with patch.object(Path, "unlink", rimuovi_dopo_lettura):
            self.assertTrue(self.scansione())
        self.assertFalse(bloccato)
        self.assertFalse(self.pendente.exists())
        self.assertEqual([lavoro.stem for lavoro in lavori_pronti(self.pendente)], ["000001"])

    def test_prima_carta_calibra_a_60_e_viene_salvata_solo_se_scelto(self):
        area = (.1, .2, .8, .9)
        percorso = self.pendente.with_name("area_60.json")
        for conserva in (False, True):
            with self.subTest(conserva=conserva), patch.object(ciclo, "AREA_60", percorso):
                self.collegamento.invia.reset_mock()
                self.fotografa.side_effect = iter(self.scatti.values()) if conserva else [self.scatti[60]]

                def seleziona(foto, precedente):
                    self.collegamento.invia.assert_called_with("EJECT")
                    self.assertEqual(foto.info["jpeg_originale"], self.scatti[60].info["jpeg_originale"])
                    self.assertIsNone(precedente)
                    self.assertEqual(lavori_pronti(self.pendente), [])
                    return area

                self.assertEqual(ciclo.calibra_crop(
                    self.collegamento, self.sessione, self.foglio, locale=True, ir_active=0,
                    seleziona=seleziona, conserva=conserva, area_precedente=None, catalogo=None), area)
                self.assertEqual(json.loads(percorso.read_bytes()), list(area))
                self.assertEqual(self.sessione.dati["carte"], int(conserva))
                self.assertFalse(self.pendente.exists())
        lavoro, = lavori_pronti(self.pendente)
        with ZipFile(lavoro) as archivio:
            self.assertEqual(archivio.namelist(), ["scansione.json", "40.jpg", "60.jpg", "60-flash.jpg", "80.jpg"])
            self.assertEqual(json.loads(archivio.read("scansione.json"))["area_60"], list(area))

    def test_anteprima_ruotata_salva_il_ritaglio_nelle_coordinate_del_jpeg(self):
        self.fotografa.side_effect = iter(self.scatti.values())
        seleziona = Mock(return_value=(.125, .125, .625, .75))
        percorso = self.pendente.with_name("area_60.json")
        precedente = (.125, .25, .75, .875)
        with patch.object(ciclo, "AREA_60", percorso), patch.object(ciclo, "rotazione_riferimenti", return_value=90):
            area = ciclo.calibra_crop(self.collegamento, self.sessione, self.foglio, locale=True, ir_active=0,
                                    seleziona=seleziona, conserva=True, area_precedente=precedente, catalogo=None)
        foto, selezione_precedente = seleziona.call_args.args
        self.assertEqual((foto.size, selezione_precedente), ((80, 100), (.25, .25, .875, .875)))
        self.assertEqual(area, (.25, .125, .875, .625))
        self.assertEqual(json.loads(percorso.read_bytes()), list(area))
        lavoro, = lavori_pronti(self.pendente)
        self.assertEqual(metadati_lavoro(lavoro)["area_60"], list(area))

    def test_rifiuto_del_crop_sblocca_l_ocr_della_prima_carta_gia_scaricata(self):
        self.fotografa.side_effect = iter(self.scatti.values())
        precedente = (.2, .3, .7, .8)
        with self.assertRaisesRegex(OSError, "annullata"):
            ciclo.calibra_crop(self.collegamento, self.sessione, self.foglio, locale=True, ir_active=0,
                               seleziona=Mock(side_effect=OSError("Calibrazione annullata.")),
                               conserva=True, area_precedente=precedente, catalogo=None)
        lavoro, = lavori_pronti(self.pendente)
        self.assertEqual(metadati_lavoro(lavoro)["area_60"], list(precedente))
        self.assertFalse(self.pendente.exists())

    def test_recupero_durante_lo_scarico_rifotografa_prima_del_prossimo_begin(self):
        recuperate = tuple(map(self.foto, ("yellow", "white", "black")))
        recuperate[1].info["jpeg_flash"] = self.foto("black").info["jpeg_originale"]
        for vuota in (False, True):
            with self.subTest(piattaforma_vuota_dopo_recupero=vuota):
                self.collegamento.reset_mock()
                self.conferma_ir.reset_mock()
                self.vuota.side_effect = [False, vuota]
                self.collegamento.attendi.side_effect = [None, None, None, "CAPTURE", None,
                                                         "DONE"] if vuota else [
                                                             None, None, None, "CAPTURE", None, None, "DONE"]
                sequenza = iter((*self.scatti.values(), *recuperate))

                def fotografa(*_args, **_kwargs):
                    self.assertEqual(lavori_pronti(self.pendente), [])
                    return next(sequenza)

                self.fotografa.side_effect = fotografa
                self.assertTrue(self.scansione())
                comandi = ["BEGIN", "RETAKE 60", "RETAKE 80", "EJECT", "RETAKE 60"]
                if not vuota:
                    comandi.append("RETAKE 80")
                self.assertEqual(self.collegamento.invia.call_args_list, [call(c) for c in (*comandi, "EJECT")])
                self.conferma_ir.assert_called_once_with(self.collegamento, 0)
                lavoro, = lavori_pronti(self.pendente)
                with ZipFile(lavoro) as archivio:
                    self.assertEqual(json.loads(archivio.read("scansione.json"))["dopo_recupero"], not vuota)
                    attesa = self.scatti[60] if vuota else recuperate[1]
                    self.assertEqual(archivio.read("60.jpg"), attesa.info["jpeg_originale"])
                lavoro.unlink()
                self.assertFalse(self.foto_dopo_ir.exists())
        self.assertEqual(self.sessione.progressivo, 2)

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
                self.assertEqual(lavori_pronti(self.pendente), [])

    def test_la_seconda_carta_viene_fotografata_mentre_la_prima_attende_ocr(self):
        secondo_batch = tuple(map(self.foto, ("yellow", "white", "black")))
        secondo_batch[1].info["jpeg_flash"] = self.foto("black").info["jpeg_originale"]
        scatti = iter((self.scatti[40], *self.scatti.values(), *secondo_batch))
        def fotografa(*_args, **_kwargs):
            foto = next(scatti)
            if foto is secondo_batch[-1]:
                self.assertEqual([l.stem for l in lavori_pronti(self.pendente)], ["000001"])
            return foto

        self.fotografa.side_effect = fotografa
        self.foglio.stato_scatola.return_value = (0, 0)
        self.sessione.dati["totale_previsto"] = 2
        with patch.object(ciclo, "CatalogoLocale", return_value=self.foglio), \
                patch.object(ciclo, "leggi_area", return_value=None), \
                patch.object(ciclo, "CollegamentoWindows", return_value=self.collegamento), \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "arresta"):
            self.assertEqual(ciclo.esegui("COM1", self.sessione, catalogo=["catalogo.json"],
                                         ir_active=0, once=False, locale=True, segnala=Mock(),
                                         arresto_richiesto=lambda: False), 0)

        self.foglio.registra.assert_not_called()
        self.assertEqual(self.sessione.dati["carte"], 2)
        self.assertTrue(self.fotografa.call_args_list[0].kwargs["con_flash"])
        self.assertEqual([l.stem for l in lavori_pronti(self.pendente)], ["000001", "000002"])
