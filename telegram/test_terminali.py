import os
import subprocess
import sys
from unittest import TestCase, skipUnless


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
