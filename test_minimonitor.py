import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, call, patch

from PIL import ImageChops

from archivio.stato import PENDENTE, blocco_esclusivo, salva_lavoro, scrivi_json
from catalogo.locale import CatalogoLocale
from minimonitor import counter


class MinimonitorTest(unittest.TestCase):
    def test_guida_stampabile_su_cp1252(self):
        esito = subprocess.run(
            [sys.executable, "-B", counter.__file__, "--help"],
            env=dict(os.environ, PYTHONIOENCODING="cp1252"), capture_output=True, timeout=10,
        )
        self.assertEqual(esito.returncode, 0, esito.stderr.decode("cp1252", errors="replace"))
        self.assertIn(b"--count-file", esito.stdout)

    def test_collegamento_e_riconnessione_rileggono_il_conteggio(self):
        stop = Event()
        prima, seconda = MagicMock(), MagicMock()
        prima.__enter__.return_value = prima
        seconda.__enter__.return_value = seconda
        type(prima).in_waiting = PropertyMock(side_effect=[0, 0, OSError("USB scollegata")])
        com3 = SimpleNamespace(device="COM3", serial_number="USB35INCHIPSV2", vid=None, pid=None)
        com6 = SimpleNamespace(device="COM6", serial_number=None, vid=0x1A86, pid=0x5722)

        with TemporaryDirectory() as cartella:
            conteggio = Path(cartella) / "conteggio.txt"
            conteggio.write_text("99\n", encoding="ascii")
            stato = Path(cartella) / "stato_scanner.json"
            sheets = Path(cartella) / "conteggi_sheets.json"
            scrivi_json(stato, {"scatola": "BOX01", "carte": 31, "fase": "fotografia"})
            scrivi_json(sheets, {"BOX01": 7, "BOX02": 3})

            def ricollega(_secondi):
                if seconda.__enter__.called:
                    scrivi_json(stato, {"scatola": "BOX02", "carte": 5, "fase": "fotografia"})
                    sheets.write_text("invalido\n", encoding="ascii")
                    stop.set()
                elif prima.__exit__.called:
                    scrivi_json(stato, {"scatola": "BOX02", "carte": 4, "fase": "fotografia"})
                elif prima.__enter__.called:
                    scrivi_json(stato, {"scatola": "BOX01", "carte": 32, "fase": "fotografia"})
                    scrivi_json(sheets, {"BOX01": 9, "BOX02": 3})

            with patch.object(counter, "comports", side_effect=[[], [com3], [com6]]), \
                    patch.object(counter.serial, "Serial", side_effect=[prima, seconda]) as apri, \
                    patch.object(counter, "BLOCCO_DISPLAY", Path(cartella) / "minimonitor.lock"), \
                    patch.multiple(counter, COUNT_FILE=conteggio, COUNT_SHEETS=sheets, FILE_STATO=stato), \
                    patch.object(counter, "initialize") as inizializza, \
                    patch.object(counter, "show_count") as mostra, \
                    patch.object(counter, "print"), patch.object(stop, "wait", side_effect=ricollega):
                counter.run(conteggio, stop=stop)

        self.assertEqual([tentativo.args[0] for tentativo in apri.call_args_list], ["COM3", "COM6"])
        self.assertEqual(inizializza.call_args_list, [call(prima), call(seconda)])
        self.assertEqual(mostra.call_args_list, [
            call(prima, (31, 7), None), call(prima, (32, 9), (31, 7)),
            call(seconda, (4, 3), None), call(seconda, (5, 3), (4, 3)),
        ])
        seconda.__exit__.assert_called_once()

    def test_cambio_scatola_senza_conteggio_non_riusa_quello_della_precedente(self):
        with TemporaryDirectory() as cartella:
            stato = Path(cartella) / "stato_scanner.json"
            sheets = Path(cartella) / "conteggi_sheets.json"
            catalogo = Path(cartella) / "catalogo.csv"
            scrivi_json(stato, {"scatola": "BOX01", "carte": 4, "fase": "fotografia"})
            scrivi_json(sheets, {"BOX01": 3})
            prima = counter.leggi_contatori(stato, sheets, catalogo)
            self.assertEqual(prima, ("BOX01", 4, 3))
            scrivi_json(stato, {"scatola": "BOX02", "carte": 1, "fase": "fotografia"})
            self.assertEqual(counter.leggi_contatori(stato, sheets, catalogo, prima), ("BOX02", 1, 0))
            sheets.write_text("42\n", encoding="ascii")
            self.assertEqual(counter.leggi_contatori(stato, sheets, catalogo, prima), ("BOX02", 1, None))

    def test_lo_scanner_fermo_mostra_i_totali_locali_e_di_sheets(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        coda = dati / "telegram_foto"
        stato, sheets, blocco = (dati / nome for nome in ("stato.json", "sheets.json", "scanner.lock"))
        catalogo = CatalogoLocale(dati / "catalogo.csv")
        pendente = dati / PENDENTE.name
        for id_, scatola in enumerate(("BOX01", "BOX01", "BOX02"), 1):
            catalogo.registra({"ID scansione": id_, "Scatola": scatola})
        scrivi_json(catalogo.azzeramenti_scatole, {"BOX01": 1})
        for id_, scatola in (("000003", "BOX02"), ("000004", "BOX01"), ("000006", "BOX02")):
            salva_lavoro(pendente, {"id": id_, "scatola": scatola}, {})
        scrivi_json(pendente, {"id": "000006"})
        scrivi_json(coda / "BOX02_000005.jpg.bozza", {})
        scrivi_json(sheets, {"BOX01": 1, "BOX02": 2})
        vecchio = (datetime.now().astimezone() - timedelta(minutes=2)).isoformat()

        def leggi():
            return counter.leggi_contatori(stato, sheets, catalogo.percorso)

        with patch("archivio.foto.CARTELLA_CODA_FOTO", coda), patch.object(counter, "BLOCCO_SCANNER", blocco):
            self.assertEqual(leggi(), (None, 4, 3))
            scrivi_json(stato, {"scatola": "BOX01", "carte": 2, "fase": "fotografia", "aggiornato": vecchio})
            with blocco_esclusivo(blocco):
                self.assertEqual(leggi(), ("BOX01", 2, 1))
            self.assertEqual(leggi(), (None, 4, 3))
            scrivi_json(stato, {"scatola": "BOX01", "carte": 2, "fase": "fermo"})
            with catalogo.transazione():
                self.assertEqual(leggi(), (None, 4, 3))

    def test_i_due_contatori_hanno_colori_diversi_e_si_aggiornano_indipendentemente(self):
        precedente = counter.render(99999, 270)
        atteso = counter.render(100000, 271)
        self.assertNotEqual(precedente.getpixel((40, 25)), precedente.getpixel((40, 185)))
        for riga, valori in enumerate(((99999, 100000), (270, 271))):
            for x, y, parte in counter.flip_frames(*valori, riga):
                precedente.paste(parte, (x, y))
        self.assertIsNone(ImageChops.difference(precedente, atteso).getbbox())

if __name__ == "__main__":
    unittest.main()
