import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import ANY, Mock, patch

from accesso_scanner import PrecedenzaScansione
from archivio.stato import blocco_esclusivo, scrivi_json
from catalogo.locale import CatalogoLocale
from esp32 import windows
import operazioni_scanner as operazioni


class RipresaTest(TestCase):
    def setUp(self):
        cartella = self.enterContext(TemporaryDirectory())
        self.pendente = Path(cartella) / "pendente.json"
        self.blocco = Path(cartella) / "scanner.lock"
        self.csv = Path(cartella) / "catalogo_locale.csv"
        self.id = "ebc47002b3e4"
        scrivi_json(self.pendente, {"id": self.id, "fase": "carta sulla piattaforma"})
        self.enterContext(patch.multiple(operazioni, PENDENTE=self.pendente, BLOCCO_SCANNER=self.blocco,
                                         FILE_CATALOGO=self.csv))
        self.enterContext(patch("archivio.foto.PROGRESSIVO_SCANSIONI", Path(cartella) / "progressivo.json"))
        self.esp32 = self.enterContext(patch.object(operazioni, "diagnostica_esp32",
                                                   return_value=("IDLE", 1 - operazioni.protocollo.IR_ATTIVO)))

    def test_manutenzione_isola_i_comandi_e_verifica_ir_solo_per_il_recupero(self):
        protocollo = operazioni.protocollo
        for comando in ("STEPPER_PULSE", "DC_PULSE", "RECOVER", protocollo.CICLO_RECUPERO_IR):
            with self.subTest(comando=comando):
                collegamento = Mock()
                with patch.object(protocollo, "conferma_ir_libero") as conferma:
                    protocollo.ciclo_manutenzione(collegamento, 1, comando)
                collegamento.invia.assert_called_once_with(comando)
                self.assertEqual(collegamento.attendi.call_args.args[0], "DONE")
                if comando in ("RECOVER", protocollo.CICLO_RECUPERO_IR):
                    conferma.assert_called_once_with(collegamento, 1)
                else:
                    conferma.assert_not_called()
                if comando == protocollo.CICLO_RECUPERO_IR:
                    self.assertGreater(collegamento.attendi.call_args.args[1], protocollo.tempo_massimo_recupero())
        collegamento = protocollo.Collegamento(Mock())
        self.assertEqual(collegamento.leggi_stato("STATUS 5 IDLE 1"), ("IDLE", 1))
        self.assertEqual(collegamento.leggi_stato("STATUS 6 MANUAL_DC 0"), ("MANUAL_DC", 0))
        self.assertEqual(collegamento.leggi_stato("STATUS 7 RECOVERY_PAUSE 1"), ("RECOVERY_PAUSE", 1))
        self.assertEqual(collegamento.leggi_stato("STATUS 8 RECOVERY_DC 0"), ("RECOVERY_DC", 0))
        self.assertEqual(collegamento.leggi_stato("STATUS 9 RECOVERY_FEED 0"), ("RECOVERY_FEED", 0))
        self.assertEqual(collegamento.leggi_stato("STATUS 10 CAPTURE 1"), ("CAPTURE", 1))
        self.assertEqual(collegamento.leggi_stato("STATUS 11 MANUAL_STEPPER 1"), ("MANUAL_STEPPER", 1))
        self.assertEqual(collegamento.versione, protocollo.VERSIONE_PROTOCOLLO)

    def test_configurazione_recupero_limita_i_tentativi_con_stepper(self):
        protocollo = operazioni.protocollo
        collegamento = Mock()
        protocollo.configura_esp32(collegamento, 0)
        comando, *parametri = collegamento.invia.call_args.args[0].split()
        self.assertEqual(comando, "CONFIG")
        self.assertEqual(len(parametri), 20)
        self.assertEqual(parametri[11], "20")
        self.assertAlmostEqual(protocollo.tempo_massimo_recupero(), 110)

    def test_stepper_richiede_firmware_11_prima_di_inviare_comandi_di_movimento(self):
        with patch.object(windows, "porta_esp32", return_value="COM4"), \
                patch.object(windows.protocollo, "apri_porta"), \
                patch.object(windows.protocollo, "Collegamento") as collegamento:
            seriale = collegamento.return_value
            seriale.stato.return_value = ("IDLE", 1)
            seriale.versione = "10"
            with self.assertRaisesRegex(windows.protocollo.ErroreESP32, "protocollo 11"):
                windows.diagnostica_esp32("COM4", 0, ciclo="STEPPER_PULSE")
            seriale.invia.assert_not_called()

    def test_il_ciclo_manuale_conferma_stop_prima_di_cedere_la_seriale(self):
        seriale = Mock()
        seriale.write.side_effect = len
        seriale.read.side_effect = [b"STATUS 10 IDLE 1\n", b"CONFIGURED\n", b"STOPPED\n"]
        seriale.in_waiting = 256
        priorita = Mock(side_effect=[None, None, PrecedenzaScansione])
        with patch.object(windows, "porta_esp32", return_value="COM4"), \
                patch.object(windows.protocollo, "apri_porta") as porta:
            porta.return_value.__enter__.return_value = seriale
            with self.assertRaises(PrecedenzaScansione):
                windows.diagnostica_esp32("COM4", 0, ciclo="DC_PULSE", verifica_priorita=priorita)
        comandi = [chiamata.args[0] for chiamata in seriale.write.call_args_list]
        self.assertIn(b"DC_PULSE\n", comandi)
        self.assertEqual(comandi[-1], b"STOP\n")
        self.assertEqual(seriale.read.call_count, 3)

    def test_archivia_quando_trova_la_stessa_carta_e_ir_libero(self):
        prima = self.pendente.read_bytes()
        archivio = operazioni.archivia_pendente(self.id, "COM4")
        self.assertEqual(archivio.name, f"pendente.{self.id}.json")
        self.assertEqual(archivio.read_bytes(), prima)
        self.assertFalse(self.pendente.exists())

    def test_conserva_la_carta_se_ir_occupato_o_scanner_bloccato(self):
        self.esp32.return_value = ("IDLE", operazioni.protocollo.IR_ATTIVO)
        with self.assertRaisesRegex(OSError, "Piattaforma occupata"):
            operazioni.archivia_pendente(self.id, "COM4")
        self.esp32.reset_mock()
        with blocco_esclusivo(self.blocco):
            with self.assertRaisesRegex(OSError, "Un’altra operazione"):
                operazioni.archivia_pendente(self.id, "COM4")
        self.esp32.assert_not_called()
        self.assertTrue(self.pendente.exists())

    def test_richiede_sincronizzazione_prima_di_archiviare_un_salvataggio_online_incerto(self):
        scrivi_json(self.pendente, {"id": self.id, "riga": {"ID scansione": self.id},
                                    "destinazione": "CSV e Google Sheets"})
        with self.assertRaisesRegex(ValueError, "/sincronizza"):
            operazioni.archivia_pendente(self.id, "COM4")
        self.esp32.assert_not_called()
        self.assertTrue(self.pendente.exists())

    def test_ripete_salvataggio_offline_prima_di_archiviare(self):
        scrivi_json(self.pendente, {"id": self.id, "riga": {"ID scansione": self.id, "Nome carta": "Kuriboh"},
                                    "destinazione": "locale", "fase": "salvataggio in corso"})
        with patch.object(CatalogoLocale, "scrivi", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                operazioni.archivia_pendente(self.id, "COM4")
        self.assertTrue(self.pendente.exists())

        self.assertTrue(operazioni.archivia_pendente(self.id, "COM4").is_file())
        self.assertEqual(CatalogoLocale(self.csv).leggi()[1][self.id][1], "Kuriboh")
        self.assertFalse(self.pendente.exists())

    def test_recupero_e_archiviazione_usano_la_polarita_della_scansione(self):
        scrivi_json(self.pendente, {"id": self.id, "ir_active": 1})
        operazioni.controlla_esp32("COM4", recupera=True)
        self.esp32.assert_called_once_with("COM4", 1, ciclo="RECOVER", segnala=print, telemetria=None,
                                           verifica_priorita=ANY)
        self.esp32.return_value = ("IDLE", 1)
        with self.assertRaisesRegex(OSError, "Piattaforma occupata"):
            operazioni.archivia_pendente(self.id, "COM4")
        self.assertTrue(self.pendente.exists())
        self.esp32.return_value = ("IDLE", 0)
        self.assertTrue(operazioni.archivia_pendente(self.id, "COM4").is_file())

    def test_archivio_accoda_il_retro_salvato_prima_di_un_guasto_allo_scarico(self):
        foto = f"SCT01_20261202-100000_RETRO_{self.id}.jpg"
        scrivi_json(self.pendente, {"id": self.id, "foto": foto,
                                    "riga": {"ID scansione": self.id, "Esito riconoscimento": "Carta capovolta"},
                                    "fase": "salvataggio confermato, scarico in attesa"})
        with patch.object(operazioni, "accoda_foto") as accoda:
            self.assertTrue(operazioni.archivia_pendente(self.id, "COM4").is_file())
        accoda.assert_called_once_with(foto, "")

    def test_recupero_salva_la_polarita_esplicita_su_una_vecchia_sospensione(self):
        operazioni.controlla_esp32("COM4", 1, recupera=True)
        self.esp32.assert_called_once_with("COM4", 1, ciclo="RECOVER", segnala=print, telemetria=None,
                                           verifica_priorita=ANY)
        self.assertEqual(json.loads(self.pendente.read_bytes())["ir_active"], 1)

    def test_archivio_progressivo_riserva_l_id_anche_se_la_carta_non_e_stata_salvata(self):
        scrivi_json(self.pendente, {"id": "000123", "fase": "attesa carta"})
        archivio = operazioni.archivia_pendente("123", "COM4")
        self.assertEqual(archivio.name, "pendente.000123.json")
        self.assertEqual(operazioni.leggi_progressivo(), 123)
