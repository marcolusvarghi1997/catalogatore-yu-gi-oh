"""Percorso dei dati e scrittura atomica dei file locali."""

from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep


RADICE = Path(__file__).resolve().parents[1]
DATI = RADICE / "dati"


def riprova_permesso(operazione, *args, **kwargs):
    # Su Windows anche una lettura breve può bloccare la sostituzione o la rimozione.
    for tentativo in range(5):
        try:
            return operazione(*args, **kwargs)
        except PermissionError:
            if tentativo == 4:
                raise
            sleep(0.02)


def scrivi_atomico(destinazione, scrivi):
    destinazione.parent.mkdir(parents=True, exist_ok=True)
    temporaneo = None
    try:
        with NamedTemporaryFile(dir=destinazione.parent, delete=False) as file:
            temporaneo = Path(file.name)
            scrivi(file)
        riprova_permesso(temporaneo.replace, destinazione)
    finally:
        if temporaneo is not None:
            temporaneo.unlink(missing_ok=True)
