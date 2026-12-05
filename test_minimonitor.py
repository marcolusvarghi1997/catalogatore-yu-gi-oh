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

from archivio.stato import scrivi_json
from catalogo.locale import CatalogoLocale
from catalogo.schema import DA_RIGUARDARE, ESITO, riga_da_dati, segnaposto_revisione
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
            call(prima, (31, 0), None), call(prima, (32, 0), (31, 0)),
            call(seconda, (33, 0), None), call(seconda, (34, 0), (33, 0)),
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

    def test_il_display_conta_la_carta_da_riguardare_una_volta_nella_scatola_attiva(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        stato = dati / "stato.json"
        catalogo = CatalogoLocale(dati / "catalogo.csv")
        scrivi_json(stato, {"scatola": "BOX01"})
        completa = {"Nome carta": "Kuriboh", "Codice set": "LOB-EN001", "Codice univoco carta": "01234567"}
        catalogo.registra({"ID scansione": "000001", "Scatola": "BOX01", "Nome carta": "Kuriboh"})
        catalogo.registra({"ID scansione": "000002", "Scatola": "BOX02", **completa})
        prima = counter.leggi_catalogate(stato, catalogo, (None, 0))
        self.assertEqual(prima[1], 0)
        scansione = {"ID scansione": "000001", "Scatola": "BOX01"}
        da_riguardare = scansione | segnaposto_revisione("000001") | {ESITO: DA_RIGUARDARE}
        with catalogo.transazione():
            _, righe = catalogo.leggi()
            righe["000001"] = riga_da_dati(da_riguardare)
            catalogo.scrivi(righe)
        rinviata = counter.leggi_catalogate(stato, catalogo, prima)
        self.assertEqual(rinviata[1], 1)

        with catalogo.transazione():
            _, righe = catalogo.leggi()
            righe["000001"] = riga_da_dati(scansione | completa)
            catalogo.scrivi(righe)
        compilata = counter.leggi_catalogate(stato, catalogo, rinviata)
        self.assertEqual(compilata[1], 1)
        scrivi_json(catalogo.azzeramenti_scatole, {"BOX01": 1})
        self.assertEqual(counter.leggi_catalogate(stato, catalogo, compilata)[1], 0)


if __name__ == "__main__":
    unittest.main()
