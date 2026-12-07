"""Scatta dalla fotocamera posteriore di Android tramite ADB USB."""

from contextlib import suppress
from io import BytesIO
from shutil import which
import subprocess
from time import monotonic
from uuid import uuid4

from PIL import Image, ImageOps

PACCHETTO = "it.catalogatore.fotocamera"
TENTATIVI = 3
FOTO_60_FLASH = "60-flash"


def _adb(adb, argomenti, timeout, verifica_collegamento):
    scadenza = monotonic() + timeout
    with subprocess.Popen([adb, "-d", *argomenti], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as processo:
        try:
            while True:
                verifica_collegamento()
                residuo = scadenza - monotonic()
                if residuo <= 0:
                    raise OSError("Tempo di scatto USB scaduto.")
                try:
                    uscita, errori = processo.communicate(timeout=min(.1, residuo))
                except subprocess.TimeoutExpired:
                    continue
                if processo.returncode:
                    raise OSError((errori or uscita).decode(errors="replace").strip() or "ADB non disponibile.")
                return uscita
        finally:
            if processo.poll() is None:
                processo.kill()
                processo.communicate()


def leggi_jpeg(dati):
    if dati.startswith(b"ERRORE: "):
        raise OSError(dati[8:].decode(errors="replace"))
    with Image.open(BytesIO(dati)) as immagine:
        if immagine.format != "JPEG":
            raise OSError("Lo scatto Android non è un JPEG.")
        foto = ImageOps.exif_transpose(immagine).convert("RGB")
    minimo, massimo = foto.resize((64, 48), Image.Resampling.BOX).convert("L").getextrema()
    if massimo - minimo < 8:
        raise OSError("Scatto buio o uniforme.")
    foto.info["jpeg_originale"] = dati
    return foto


def _scarica_jpeg(adb, percorso, verifica_collegamento):
    comando = (f"run-as {PACCHETTO} sh -c '"
               f"trap \"rm -f {percorso} {percorso}.tmp\" EXIT; "
               "i=0; while [ \"$i\" -lt 125 ]; do "
               f"if [ -f {percorso} ]; then cat {percorso}; exit; fi; "
               "i=$((i + 1)); sleep .12; done; "
               "printf \"ERRORE: Android non ha restituito la foto. Verifica l’app e il permesso Fotocamera.\"'")
    return leggi_jpeg(_adb(adb, ["exec-out", comando], 17, verifica_collegamento))


def fotografa(verifica_collegamento, segnala=print, *, con_flash=False):
    adb = which("adb")
    if adb is None:
        raise OSError("ADB non trovato. Installa Android Platform Tools e aggiungi adb al PATH.")
    _adb(adb, ["get-state"], 5, verifica_collegamento)
    try:
        _adb(adb, ["shell", "run-as", PACCHETTO, "true"], 5, verifica_collegamento)
    except OSError as errore:
        raise OSError(f"Verifica l’installazione dell’app Fotocamera Catalogatore. {errore}") from errore

    for tentativo in range(1, TENTATIVI + 1):
        id_scatto = uuid4().hex
        percorso = f"cache/{id_scatto}"
        try:
            argomenti = ["shell", "am", "start", "-W", "-n", f"{PACCHETTO}/.Scatto", "--es", "scatto", id_scatto]
            if con_flash:
                argomenti += ["--ez", "flash", "true"]
            stato = _adb(adb, argomenti, 6, verifica_collegamento)
            if b"Status: ok" not in stato:
                raise OSError(stato.decode(errors="replace").strip())
            foto = _scarica_jpeg(adb, percorso, verifica_collegamento)
            if con_flash:
                flash = _scarica_jpeg(adb, percorso + ".flash", verifica_collegamento)
                foto.info["jpeg_flash"] = flash.info["jpeg_originale"]
            return foto
        except (RuntimeError, TimeoutError, KeyboardInterrupt):
            # Lo scatto Android continua anche dopo la chiusura del processo ADB sul PC.
            with suppress(OSError):
                _adb(adb, ["shell", "am", "force-stop", PACCHETTO], 2, lambda: None)
                _adb(adb, ["shell", "run-as", PACCHETTO, "rm", "-f", percorso, percorso + ".tmp",
                           percorso + ".flash", percorso + ".flash.tmp"], 2, lambda: None)
            raise
        except (OSError, ValueError) as errore:
            if con_flash:
                try:
                    _adb(adb, ["shell", "run-as", PACCHETTO, "rm", "-f", percorso + ".flash",
                               percorso + ".flash.tmp"], 5, verifica_collegamento)
                except OSError:
                    pass
            verifica_collegamento()
            if tentativo == TENTATIVI:
                raise OSError(f"Scatto Android fallito dopo {TENTATIVI} tentativi. {errore}") from errore
            segnala(f"Fotocamera Android, tentativo {tentativo}/{TENTATIVI}: {errore}")
