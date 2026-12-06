"""Console Windows per i processi di lavoro del bot."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from threading import Lock
from traceback import print_exc


CARTELLA_TERMINALI = "CATALOGATORE_CARTELLA_TERMINALI"
PRINCIPALI = ("Telegram", "OCR", "Google Sheets", "Display Turing")


class FlussoConData:
    def __init__(self, flusso):
        self.flusso = flusso
        self.inizio_riga = True
        self.blocco = Lock()

    def write(self, testo):
        with self.blocco:
            for riga in testo.splitlines(keepends=True):
                if self.inizio_riga and riga.strip():
                    riga = f"[{datetime.now():%d/%m/%Y %H:%M:%S}] {riga}"
                    self.inizio_riga = False
                self.flusso.write(riga)
                if riga.endswith(("\r", "\n")):
                    self.inizio_riga = True
        return len(testo)

    def flush(self):
        with self.blocco:
            self.flusso.flush()

    def __getattr__(self, nome):
        return getattr(self.flusso, nome)


def ultima_riga(percorso):
    try:
        with percorso.open("rb") as file:
            posizione = file.seek(0, os.SEEK_END)
            blocchi = []
            while posizione:
                dimensione = min(posizione, 8192)
                posizione -= dimensione
                file.seek(posizione)
                blocco = file.read(dimensione)
                if not blocchi:
                    blocco = blocco.rstrip(b" \t\r\n")
                    if not blocco:
                        continue
                separatore = max(blocco.rfind(b"\n"), blocco.rfind(b"\r"))
                blocchi.append(blocco[separatore + 1:])
                if separatore >= 0:
                    break
    except FileNotFoundError:
        return ""
    except OSError:
        return "Registro non disponibile."
    return b"".join(reversed(blocchi)).decode("utf-8-sig", errors="replace")


def ultime_righe_terminali():
    if not (cartella := os.environ.get(CARTELLA_TERMINALI)):
        return {}
    directory = Path(cartella)
    titoli = (*PRINCIPALI, *(percorso.stem for percorso in sorted(directory.glob("*.log"))
                            if percorso.stem not in PRINCIPALI and percorso.is_file()))
    return {titolo: ultima_riga(directory / f"{titolo}.log") or "Nessuna riga."
            for titolo in titoli}


@contextmanager
def processi_legati_al_bot(*, includi_processo_corrente=False):
    if os.name != "nt":
        yield lambda processo: None
        return

    from ctypes import (
        POINTER, Structure, WinDLL, WinError, byref, c_int, c_longlong, c_size_t, c_ulonglong, get_last_error, sizeof,
    )
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID

    class Limiti(Structure):
        _fields_ = [
            ("tempo_processo", c_longlong), ("tempo_gruppo", c_longlong), ("flag", DWORD),
            ("memoria_minima", c_size_t), ("memoria_massima", c_size_t), ("processi", DWORD),
            ("affinita", c_size_t), ("priorita", DWORD), ("pianificazione", DWORD),
        ]

    class LimitiEstesi(Structure):
        _fields_ = [("base", Limiti), ("contatori_io", c_ulonglong * 6), ("memoria", c_size_t * 4)]

    kernel = WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (LPVOID, LPCWSTR)
    kernel.CreateJobObjectW.restype = HANDLE
    kernel.SetInformationJobObject.argtypes = (HANDLE, c_int, POINTER(LimitiEstesi), DWORD)
    kernel.SetInformationJobObject.restype = BOOL
    kernel.AssignProcessToJobObject.argtypes = (HANDLE, HANDLE)
    kernel.AssignProcessToJobObject.restype = BOOL
    kernel.GetCurrentProcess.restype = HANDLE
    kernel.CloseHandle.argtypes = (HANDLE,)
    kernel.CloseHandle.restype = BOOL

    gruppo = kernel.CreateJobObjectW(None, None)
    if not gruppo:
        raise WinError(get_last_error())
    chiudi_all_uscita_del_processo = False
    try:
        limiti = LimitiEstesi()
        limiti.base.flag = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(gruppo, 9, byref(limiti), sizeof(limiti)):
            raise WinError(get_last_error())

        def assegna(handle):
            if not kernel.AssignProcessToJobObject(gruppo, handle):
                raise WinError(get_last_error())

        if includi_processo_corrente:
            assegna(kernel.GetCurrentProcess())
            chiudi_all_uscita_del_processo = True

        yield lambda processo: assegna(int(processo._handle))
    finally:
        # Windows chiude l'handle quando esce il bot. Chiuderlo qui terminerebbe anche il chiamante.
        if not chiudi_all_uscita_del_processo:
            kernel.CloseHandle(gruppo)


def esegui_in_terminale(titolo, funzione, args=(), kwargs=None):
    if cartella := os.environ.get(CARTELLA_TERMINALI):
        percorso = Path(cartella) / f"{titolo}.log"
        with percorso.open("a", encoding="utf-8", buffering=1, errors="replace") as log:
            registro = FlussoConData(log)
            with redirect_stdout(registro), redirect_stderr(registro):
                print(f"Avvio · {titolo}", flush=True)
                try:
                    return funzione(*args, **(kwargs or {}))
                except Exception:
                    print_exc()
                    raise
    if os.name == "nt":
        from ctypes import windll

        console = windll.kernel32
        console.FreeConsole()
        if console.AllocConsole():
            console.SetConsoleTitleW(f"Catalogatore Yu-Gi-Oh! - {titolo}")
            sys.stdout = FlussoConData(open("CONOUT$", "w", encoding="utf-8", buffering=1, errors="replace"))
            sys.stderr = sys.stdout
        else:
            print(f"Console separata non disponibile · {titolo}", file=sys.stderr, flush=True)
    print(f"Avvio · {titolo}", flush=True)
    return funzione(*args, **(kwargs or {}))


def mostra_log(titolo, percorso):
    if os.name != "nt":
        return None
    ambiente = dict(os.environ, CATALOGATORE_TITOLO_LOG=titolo, CATALOGATORE_FILE_LOG=str(percorso))
    cartella = os.environ.get(CARTELLA_TERMINALI)
    avvio = ("[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); " if cartella else
             "$Host.UI.RawUI.WindowTitle = 'Catalogatore Yu-Gi-Oh! - ' + $env:CATALOGATORE_TITOLO_LOG; ")
    comando = ["powershell.exe", "-NoProfile", "-Command", avvio +
               "function Scrivi-Riga($riga) { "
               "  if ([string]::IsNullOrWhiteSpace($riga)) { Write-Output $riga } else { "
               "    $data = [datetime]::Now.ToString('dd/MM/yyyy HH:mm:ss', [Globalization.CultureInfo]::InvariantCulture); "
               "    '[{0}] {1}' -f $data, $riga "
               "  } "
               "}; "
               "Scrivi-Riga ('Avvio · ' + $env:CATALOGATORE_TITOLO_LOG); "
               "Get-Content -LiteralPath $env:CATALOGATORE_FILE_LOG -Encoding UTF8 -Wait 2>&1 | "
               "ForEach-Object { Scrivi-Riga ([string]$_) }"]
    try:
        if cartella:
            with (Path(cartella) / f"{titolo}.log").open("ab") as log:
                return subprocess.Popen(comando, env=ambiente, creationflags=subprocess.CREATE_NO_WINDOW,
                                        stdout=log, stderr=subprocess.STDOUT)
        return subprocess.Popen(comando, env=ambiente, creationflags=subprocess.CREATE_NEW_CONSOLE)
    except OSError as errore:
        print(f"Console separata non disponibile · {titolo}: {errore}", file=sys.stderr, flush=True)
        return None
