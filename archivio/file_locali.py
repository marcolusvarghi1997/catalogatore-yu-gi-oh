"""Percorso dei dati e scrittura atomica dei file locali."""

from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep


RADICE = Path(__file__).resolve().parents[1]
DATI = RADICE / "dati"


def scrivi_atomico(destinazione, scrivi):
    destinazione.parent.mkdir(parents=True, exist_ok=True)
    temporaneo = None
    try:
        with NamedTemporaryFile(dir=destinazione.parent, delete=False) as file:
            temporaneo = Path(file.name)
            scrivi(file)
        for tentativo in range(5):
            try:
                temporaneo.replace(destinazione)
                break
            except PermissionError:
                if tentativo == 4:
                    raise
                sleep(0.02)
    finally:
        if temporaneo is not None:
            temporaneo.unlink(missing_ok=True)
