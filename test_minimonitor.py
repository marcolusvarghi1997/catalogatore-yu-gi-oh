import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, call, patch

from PIL import ImageChops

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
            conteggio.write_text("31\n", encoding="ascii")
            sheets = Path(cartella) / "conteggio_sheets.txt"
            sheets.write_text("7\n", encoding="ascii")

            def ricollega(_secondi):
                if seconda.__enter__.called:
                    conteggio.write_text("34\n", encoding="ascii")
                    sheets.write_text("invalido\n", encoding="ascii")
                    stop.set()
                elif prima.__exit__.called:
                    conteggio.write_text("33\n", encoding="ascii")
                elif prima.__enter__.called:
                    conteggio.write_text("32\n", encoding="ascii")
                    sheets.write_text("9\n", encoding="ascii")

            with patch.object(counter, "comports", side_effect=[[], [com3], [com6]]), \
                    patch.object(counter.serial, "Serial", side_effect=[prima, seconda]) as apri, \
                    patch.object(counter, "BLOCCO_DISPLAY", Path(cartella) / "minimonitor.lock"), \
                    patch.multiple(counter, COUNT_FILE=conteggio, COUNT_SHEETS=sheets), \
                    patch.object(counter, "initialize") as inizializza, \
                    patch.object(counter, "show_count") as mostra, \
                    patch.object(counter, "print"), patch.object(stop, "wait", side_effect=ricollega):
                counter.run(conteggio, stop=stop)

        self.assertEqual([tentativo.args[0] for tentativo in apri.call_args_list], ["COM3", "COM6"])
        self.assertEqual(inizializza.call_args_list, [call(prima), call(seconda)])
        self.assertEqual(mostra.call_args_list, [
            call(prima, (31, 7), None), call(prima, (32, 9), (31, 7)),
            call(seconda, (33, 9), None), call(seconda, (34, 9), (33, 9)),
        ])
        seconda.__exit__.assert_called_once()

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
