"""Scoperta e acquisizione della webcam DirectShow dedicata al video."""

import json
import re
from shutil import which
import subprocess

from archivio.file_locali import DATI, RADICE

CONFIG = DATI / "webcam.json"
SILENZIOSO = getattr(subprocess, "CREATE_NO_WINDOW", 0)
FILTRO_ORIENTAMENTO = "hflip,vflip"


def eseguibile(nome, *alternativi):
    for candidato in (nome, *alternativi):
        if trovato := which(candidato):
            return trovato
        trovati = sorted((RADICE / "build" / "live-tools").rglob(candidato + ".exe"))
        if trovati:
            return str(trovati[0])
    raise OSError(f"{nome} non trovato. Vedi la sezione Webcam USB del README.")


def errore_webcam(dettagli):
    if "could not run graph" in dettagli.lower():
        return "Windows non riesce ad aprire la webcam USB. Verifica che sia libera."
    return None


def ffmpeg_esegui(argomenti, timeout=8, verifica=True):
    try:
        risultato = subprocess.run(argomenti, capture_output=True, timeout=timeout, creationflags=SILENZIOSO)
    except subprocess.TimeoutExpired as errore:
        raise OSError("La webcam non ha risposto entro il tempo previsto.") from errore
    if verifica and risultato.returncode:
        dettagli = risultato.stderr.decode(errors="replace").strip()
        raise OSError(errore_webcam(dettagli) or "Acquisizione webcam fallita. " +
                      " ".join(dettagli.splitlines()[-3:])[:400])
    return risultato


def webcam_usb(ffmpeg):
    uscita = ffmpeg_esegui([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                          verifica=False).stderr.decode("utf-8", errors="replace")
    dispositivi = re.findall(r'"([^"\r\n]+)" \(video\)\r?\n[^\r\n]*Alternative name "([^"\r\n]+)"', uscita)
    return [(nome, percorso) for nome, percorso in dispositivi if "\\usb#" in percorso.lower()]


def ingresso_webcam(ffmpeg):
    try:
        config = json.loads(CONFIG.read_bytes())
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("webcam.json deve contenere un oggetto JSON.")
    nome = config.get("dispositivo")
    fps = config.get("fps", 30)
    risoluzione = config.get("risoluzione", "1920x1080")
    if (nome is not None and not isinstance(nome, str) or type(fps) is not int or not 1 <= fps <= 60
            or not isinstance(risoluzione, str) or not re.fullmatch(r"[1-9]\d{2,3}x[1-9]\d{2,3}", risoluzione)):
        raise ValueError("Verifica dispositivo, risoluzione e fps in dati/webcam.json.")
    webcam = webcam_usb(ffmpeg)
    if not webcam:
        raise OSError("Nessuna webcam USB rilevata da Windows.")
    compatibili = [(n, p) for n, p in webcam if nome is None or nome in (n, p)]
    if len(compatibili) != 1:
        disponibili = ", ".join(f"{n} ({p})" for n, p in webcam)
        raise ValueError(f"Scegli il dispositivo in dati/webcam.json. Webcam rilevate: {disponibili}")
    nome, percorso = compatibili[0]
    ingresso = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "dshow", "-rtbufsize", "32M",
                "-video_size", risoluzione, "-framerate", str(fps), "-i", f"video={percorso}"]
    return ingresso, nome, risoluzione, fps


def snapshot(rtsp=None):
    ffmpeg = eseguibile("ffmpeg")
    if rtsp:
        ingresso = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                    "-rtsp_transport", "tcp", "-i", rtsp]
    else:
        ingresso, _, _, _ = ingresso_webcam(ffmpeg)
        ingresso = ingresso + ["-vf", FILTRO_ORIENTAMENTO]
    uscita = ffmpeg_esegui(ingresso + ["-an", "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2",
                                     "-f", "image2pipe", "pipe:1"]).stdout
    if not uscita.startswith(b"\xff\xd8"):
        raise OSError("La webcam non ha fornito un JPEG.")
    return uscita
