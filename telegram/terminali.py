"""Console Windows per i processi di lavoro del bot."""

import os
import subprocess
import sys


def esegui_in_terminale(titolo, funzione, args=(), kwargs=None):
    if os.name == "nt":
        from ctypes import windll

        console = windll.kernel32
        console.FreeConsole()
        if console.AllocConsole():
            console.SetConsoleTitleW(f"Catalogatore Yu-Gi-Oh! - {titolo}")
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1, errors="replace")
            sys.stderr = sys.stdout
        else:
            print(f"Console separata non disponibile · {titolo}", file=sys.stderr, flush=True)
    print(f"Avvio · {titolo}", flush=True)
    return funzione(*args, **(kwargs or {}))


def mostra_log(titolo, percorso):
    if os.name != "nt":
        return None
    ambiente = dict(os.environ, CATALOGATORE_TITOLO_LOG=titolo, CATALOGATORE_FILE_LOG=str(percorso))
    try:
        return subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-Command",
             "$Host.UI.RawUI.WindowTitle = 'Catalogatore Yu-Gi-Oh! - ' + $env:CATALOGATORE_TITOLO_LOG; "
             "Write-Host ('Avvio · ' + $env:CATALOGATORE_TITOLO_LOG); "
             "Get-Content -LiteralPath $env:CATALOGATORE_FILE_LOG -Encoding UTF8 -Wait"],
            env=ambiente, creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
    except OSError as errore:
        print(f"Console separata non disponibile · {titolo}: {errore}", file=sys.stderr, flush=True)
        return None
