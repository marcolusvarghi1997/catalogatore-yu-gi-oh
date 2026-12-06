from contextlib import ExitStack
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch

from telegram import terminali


@skipUnless(os.name == "nt", "Richiede le finestre Windows del catalogatore.")
class FinestraTerminaliTest(TestCase):
    def test_la_finestra_usa_l_icona_originale_e_un_identita_windows_propria(self):
        prova = '''
from contextlib import nullcontext
from ctypes import byref, c_ssize_t, c_wchar_p, windll, wintypes
from unittest.mock import patch

from telegram import finestra

def controlla(radice):
    app_id = c_wchar_p()
    try:
        assert windll.shell32.GetCurrentProcessExplicitAppUserModelID(byref(app_id)) == 0
        assert app_id.value == "Catalogatore.YuGiOh", app_id.value
        radice.update_idletasks()
        leggi_icona = windll.user32.SendMessageW
        leggi_icona.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        leggi_icona.restype = c_ssize_t
        wm_geticon = 0x7f
        assert leggi_icona(int(radice.wm_frame(), 16), wm_geticon, 0, 0), "Icona della finestra assente"
    finally:
        windll.ole32.CoTaskMemFree(app_id)
        radice.destroy()

with (patch.object(finestra, "processi_legati_al_bot", return_value=nullcontext()),
      patch.object(finestra, "get_context"), patch.object(finestra.tk.Tk, "mainloop", controlla)):
    finestra.main()
'''
        esito = subprocess.run([sys.executable, "-B", "-c", prova], capture_output=True, text=True, timeout=10)
        self.assertEqual(esito.returncode, 0, esito.stderr)

    def test_quattro_riquadri_uguali_e_scheda_per_un_processo_successivo(self):
        import tkinter as tk

        from telegram.finestra import FinestraTerminali, PRINCIPALI

        radice = tk.Tk()
        self.addCleanup(radice.destroy)
        radice.attributes("-alpha", 0)
        radice.geometry("800x600")
        cartella = Path(self.enterContext(TemporaryDirectory()))
        file_aperti = self.enterContext(ExitStack())
        self.enterContext(patch.dict(os.environ, {terminali.CARTELLA_TERMINALI: str(cartella)}))
        finestra = FinestraTerminali(radice, cartella, file_aperti)
        radice.update()
        riquadri = [finestra.pannelli[titolo].master for titolo in PRINCIPALI]
        self.assertEqual(len({(p.winfo_width(), p.winfo_height()) for p in riquadri}), 1)
        x, y = riquadri[0].winfo_x(), riquadri[0].winfo_y()
        destra, basso = riquadri[3].winfo_x(), riquadri[3].winfo_y()
        self.assertGreater(destra, x)
        self.assertGreater(basso, y)
        self.assertEqual([(p.winfo_x(), p.winfo_y()) for p in riquadri],
                         [(x, y), (destra, y), (x, basso), (destra, basso)])
        self.assertEqual(len(finestra.schede.tabs()), 1)

        with patch.object(terminali, "datetime", wraps=datetime) as orologio:
            orologio.now.return_value = datetime(2026, 12, 6, 13, 43, 2)
            for titolo in PRINCIPALI:
                terminali.esegui_in_terminale(titolo, print, (f"Riga di {titolo}",))
        finestra.aggiorna()
        for titolo in PRINCIPALI:
            self.assertIn(f"[06/12/2026 13:43:02] Riga di {titolo}", finestra.pannelli[titolo].get("1.0", "end"))
        terminali.esegui_in_terminale("Acquisizione", print, ("Prima carta",))
        finestra.aggiorna()
        terminali.esegui_in_terminale("Acquisizione", print, ("Seconda carta",))
        finestra.aggiorna()
        self.assertEqual([finestra.schede.tab(tab, "text") for tab in finestra.schede.tabs()],
                         ["Console", "Acquisizione"])
        testo = finestra.pannelli["Acquisizione"].get("1.0", "end")
        self.assertRegex(testo, r"(?m)^\[\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}\] Prima carta$")
        self.assertRegex(testo, r"(?m)^\[\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}\] Seconda carta$")
        self.assertEqual({pannello.cget("foreground") for pannello in finestra.pannelli.values()}, {"#ffffff"})

    def test_log_di_uno_strumento_esterno_arriva_nella_finestra(self):
        cartella = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {terminali.CARTELLA_TERMINALI: str(cartella)}))
        sorgente = cartella / "origine.txt"
        sorgente.write_text("Diretta avviata · qualità alta\n", encoding="utf-8")
        processo = terminali.mostra_log("Webcam - go2rtc", sorgente)
        self.assertIsNotNone(processo)
        with processo:
            try:
                destinazione = cartella / "Webcam - go2rtc.log"
                scadenza = monotonic() + 8
                while monotonic() < scadenza:
                    testo = destinazione.read_text(encoding="utf-8")
                    if "Diretta avviata · qualità alta" in testo:
                        break
                    sleep(0.1)
                self.assertRegex(testo, r"(?m)^\[\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}\] Diretta avviata · qualità alta$")
            finally:
                processo.terminate()


class RegistroTerminaleTest(TestCase):
    def test_data_e_ora_compaiono_una_volta_per_riga_su_stdout_e_stderr(self):
        cartella = Path(self.enterContext(TemporaryDirectory()))

        def emetti():
            print("Prima", "riga", flush=True)
            sys.stderr.write("Errore\n\nRipresa\rCompletato\n")

        with patch.dict(os.environ, {terminali.CARTELLA_TERMINALI: str(cartella)}), \
                patch.object(terminali, "datetime", wraps=datetime) as orologio:
            orologio.now.side_effect = [datetime(2026, 12, 6, 13, 43, secondi) for secondi in range(2, 7)]
            terminali.esegui_in_terminale("Prezzi", emetti)
        log = cartella / "Prezzi.log"
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), [
            "[06/12/2026 13:43:02] Avvio · Prezzi", "[06/12/2026 13:43:03] Prima riga",
            "[06/12/2026 13:43:04] Errore", "", "[06/12/2026 13:43:05] Ripresa",
            "[06/12/2026 13:43:06] Completato",
        ])
        self.assertEqual(terminali.ultima_riga(log), "[06/12/2026 13:43:06] Completato")


class ChiusuraBotTest(TestCase):
    @skipUnless(os.name == "nt", "Richiede i Job Object di Windows.")
    def test_uscita_del_bot_termina_anche_una_console_figlia(self):
        from ctypes import WinDLL, get_last_error, wintypes

        prova = '''
import runpy
import subprocess
import sys
from unittest.mock import patch

def avvia_servizio():
    servizio = subprocess.Popen([sys._base_executable, "-c", "import time; time.sleep(20)"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=subprocess.STARTUPINFO(dwFlags=1))
    print(servizio.pid, flush=True)
    assert servizio.poll() is None
    return 17

with patch("telegram.bot.main", avvia_servizio):
    runpy.run_module("telegram_scanner", run_name="__main__")
'''
        esito = subprocess.run([sys.executable, "-B", "-c", prova], capture_output=True, text=True, timeout=10)
        self.assertEqual(esito.returncode, 17, esito.stderr)

        kernel = WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x00100000, False, int(esito.stdout))  # SYNCHRONIZE
        if handle:
            try:
                self.assertEqual(kernel.WaitForSingleObject(handle, 4000), 0)
            finally:
                kernel.CloseHandle(handle)
        else:
            self.assertEqual(get_last_error(), 87)  # Il PID è già stato rilasciato.
