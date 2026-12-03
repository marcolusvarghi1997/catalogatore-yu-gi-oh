"""Acquisisce e verifica il PNG alla risoluzione nativa configurata."""

from argparse import ArgumentParser
from contextlib import contextmanager, suppress
from pathlib import Path
from struct import error as ErroreStruttura
import os
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic, sleep

from PIL import Image

RISOLUZIONE = (1920, 1080)
TIMEOUT_AVVIO = 12
TIMEOUT_SCATTO = 8
TENTATIVI = 10


class FotogrammaUniforme(OSError):
    pass


def _acquisisci(indice, larghezza, altezza, percorso, mjpeg):
    import cv2

    camera = cv2.VideoCapture(indice, cv2.CAP_DSHOW)
    try:
        if not camera.isOpened():
            raise OSError("Impossibile aprire la fotocamera DirectShow.")
        if mjpeg:
            camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        camera.set(cv2.CAP_PROP_FRAME_WIDTH, larghezza)
        camera.set(cv2.CAP_PROP_FRAME_HEIGHT, altezza)
        provvisorio = percorso.with_suffix(".tmp")
        for _ in sys.stdin:
            # DirectShow può non indicare gli FPS o consegnare subito un frame precedente alla richiesta.
            stabilizzato = monotonic() + 1
            fine = stabilizzato + 3
            while monotonic() < fine:
                riuscito, frame = camera.read()
                if riuscito and frame is not None and monotonic() >= stabilizzato:
                    break
                if not riuscito:
                    sleep(0.03)
            else:
                raise OSError("La fotocamera non ha restituito un fotogramma.")
            if frame.shape[:2] != (altezza, larghezza):
                raise OSError(f"Ricevuti {frame.shape[1]}×{frame.shape[0]} pixel, richiesti {larghezza}×{altezza}.")
            riuscito, png = cv2.imencode(".png", frame, [cv2.IMWRITE_PNG_COMPRESSION, 3])
            if not riuscito:
                raise OSError("Codifica PNG fallita.")
            provvisorio.write_bytes(png.tobytes())
            provvisorio.replace(percorso)
    finally:
        camera.release()


def _leggi_png(percorso, dimensioni):
    with Image.open(percorso) as immagine:
        if immagine.format != "PNG" or immagine.size != dimensioni:
            raise OSError("Il PNG ha formato o risoluzione non validi.")
        immagine.verify()
    with Image.open(percorso) as immagine:
        foto = immagine.convert("RGB")
    minimo, massimo = foto.resize((64, 36), Image.Resampling.BOX).convert("L").getextrema()
    if massimo - minimo < 8:
        raise FotogrammaUniforme("Fotogramma buio o uniforme.")
    return foto


@contextmanager
def apri_fotocamera(indice, dimensioni):
    with TemporaryDirectory(prefix="catalogatore-foto-") as cartella:
        camera = Fotocamera(indice, dimensioni, Path(cartella))
        try:
            yield camera
        finally:
            camera.chiudi()


class Fotocamera:
    def __init__(self, indice, dimensioni, cartella):
        self.dimensioni = dimensioni
        self.percorso = cartella / "foto.png"
        self.log = None
        self.comando = [sys._base_executable, "-B", "-X", "utf8", str(Path(__file__).resolve()),
                        str(indice), *(str(lato) for lato in dimensioni), str(self.percorso)]
        # Avvia direttamente l'interprete, così il timeout termina anche chi tiene aperta la webcam.
        self.ambiente = dict(os.environ, __PYVENV_LAUNCHER__=sys.executable)
        self.processo = None

    def chiudi(self):
        processo = self.processo
        self.processo = None
        log = self.log
        self.log = None
        try:
            if processo is not None:
                with suppress(OSError):
                    processo.stdin.close()
                try:
                    processo.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    processo.kill()
                    processo.wait()
        finally:
            if log is not None:
                log.close()

    def fotografa(self, verifica_collegamento, segnala=print):
        errori = []
        avviamenti = 0
        uniforme_precedente = False
        for tentativo in range(1, TENTATIVI + 1):
            mantieni_webcam = False
            self.percorso.unlink(missing_ok=True)
            timeout = TIMEOUT_SCATTO
            if self.processo is None:
                timeout = TIMEOUT_AVVIO
                avviamenti += 1
                comando = self.comando + (["--mjpeg"] if avviamenti % 2 else [])
                # Windows rilascia il log quando si chiude anche l'ultimo handle del processo figlio.
                self.log = TemporaryFile()
                try:
                    self.processo = subprocess.Popen(
                        comando, stdin=subprocess.PIPE, stdout=self.log, stderr=self.log, env=self.ambiente,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except OSError as errore:
                    self.chiudi()
                    errori.append(str(errore))
                    segnala(f"Fotocamera, tentativo {tentativo}/{TENTATIVI}: {errore}")
                    verifica_collegamento()
                    continue
            processo = self.processo
            with suppress(BrokenPipeError):
                processo.stdin.write(b"\n")
                processo.stdin.flush()
            scadenza = monotonic() + timeout
            while not self.percorso.exists() and processo.poll() is None and monotonic() < scadenza:
                verifica_collegamento()
                sleep(0.05)
            if self.percorso.exists():
                try:
                    return _leggi_png(self.percorso, self.dimensioni)
                except FotogrammaUniforme as errore:
                    errore_tentativo = str(errore)
                    mantieni_webcam = not uniforme_precedente and processo.poll() is None
                except (OSError, ValueError, SyntaxError, ErroreStruttura) as errore:
                    errore_tentativo = str(errore)
            elif processo.poll() is None:
                errore_tentativo = "Tempo di acquisizione scaduto."
            else:
                self.log.seek(0)
                dettagli = self.log.read().decode("utf-8", errors="replace").splitlines()
                errore_tentativo = dettagli[-1][:240] if dettagli else "Acquisizione fallita."
            if not mantieni_webcam:
                self.chiudi()
            uniforme_precedente = mantieni_webcam
            errori.append(errore_tentativo)
            segnala(f"Fotocamera, tentativo {tentativo}/{TENTATIVI}: {errore_tentativo}")
            verifica_collegamento()
        raise OSError(f"Fotocamera: nessun PNG valido dopo {TENTATIVI} tentativi. " + " | ".join(dict.fromkeys(errori)))


def fotografa(indice, dimensioni, verifica_collegamento, segnala=print):
    with apri_fotocamera(indice, dimensioni) as camera:
        return camera.fotografa(verifica_collegamento, segnala)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("indice", type=int)
    parser.add_argument("larghezza", type=int)
    parser.add_argument("altezza", type=int)
    parser.add_argument("percorso", type=Path)
    parser.add_argument("--mjpeg", action="store_true")
    args = parser.parse_args()
    try:
        _acquisisci(args.indice, args.larghezza, args.altezza, args.percorso, args.mjpeg)
    except Exception as errore:
        print(errore, file=sys.stderr)
        sys.exit(1)
