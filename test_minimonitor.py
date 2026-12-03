import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, call, patch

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

            def ricollega(_secondi):
                if seconda.__enter__.called:
                    conteggio.write_text("34\n", encoding="ascii")
                    stop.set()
                elif prima.__exit__.called:
                    conteggio.write_text("33\n", encoding="ascii")
                elif prima.__enter__.called:
                    conteggio.write_text("32\n", encoding="ascii")

            with patch.object(counter, "comports", side_effect=[[], [com3], [com6]]), \
                    patch.object(counter.serial, "Serial", side_effect=[prima, seconda]) as apri, \
                    patch.object(counter, "BLOCCO_DISPLAY", Path(cartella) / "minimonitor.lock"), \
                    patch.object(counter, "initialize") as inizializza, \
                    patch.object(counter, "show_count") as mostra, \
                    patch.object(counter, "print"), patch.object(stop, "wait", side_effect=ricollega):
                counter.run(conteggio, stop=stop)

        self.assertEqual([tentativo.args[0] for tentativo in apri.call_args_list], ["COM3", "COM6"])
        self.assertEqual(inizializza.call_args_list, [call(prima), call(seconda)])
        self.assertEqual(mostra.call_args_list, [
            call(prima, 31, None), call(prima, 32, 31), call(seconda, 33, None), call(seconda, 34, 33),
        ])
        seconda.__exit__.assert_called_once()


if __name__ == "__main__":
    unittest.main()
