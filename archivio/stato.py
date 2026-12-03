"""Stato locale del catalogatore e registro degli errori."""

from contextlib import contextmanager
from datetime import datetime
import json
from time import monotonic, sleep

from .file_locali import DATI, scrivi_atomico


FILE_STATO = DATI / "stato_scanner.json"
FILE_ERRORI = DATI / "errori_scanner.jsonl"
BLOCCO_SCANNER = DATI / "scanner.lock"
RICHIESTA_ARRESTO = DATI / "arresto_scanner.txt"
PENDENTE = DATI / "scansione_pendente.json"
CARTELLA_OCR = "ocr_pendente"
COUNT_FILE = DATI / "conteggio.txt"
FOTO_DOPO_RECUPERO = DATI / "foto_dopo_recupero_ir"


def lavori_ocr(pendente):
    return sorted(pendente.with_name(CARTELLA_OCR).glob("*.zip"))


@contextmanager
def blocco_esclusivo(percorso, *, attesa=0):
    import msvcrt

    percorso.parent.mkdir(parents=True, exist_ok=True)
    with percorso.open("a+b") as file:
        file.seek(0)
        scadenza = monotonic() + attesa
        while True:
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except PermissionError:
                if monotonic() >= scadenza:
                    yield False
                    return
                sleep(0.01)
        try:
            yield True
        finally:
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)


def scrivi_json(percorso, dati):
    contenuto = json.dumps(dati, ensure_ascii=False).encode("utf-8")
    scrivi_atomico(percorso, lambda file: file.write(contenuto))


def pubblica_stato(stato, percorso=FILE_STATO):
    dati = dict(stato, aggiornato=datetime.now().astimezone().isoformat(timespec="seconds"))
    scrivi_json(percorso, dati)


def registra_errore(fase, messaggio, percorso=FILE_ERRORI):
    evento = {
        "data": datetime.now().astimezone().isoformat(timespec="seconds"),
        "fase": fase, "messaggio": str(messaggio),
    }
    percorso.parent.mkdir(parents=True, exist_ok=True)
    with percorso.open("a", encoding="utf-8") as file:
        file.write(json.dumps(evento, ensure_ascii=False) + "\n")
