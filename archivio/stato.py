"""Stato locale del catalogatore e registro degli errori."""

from contextlib import contextmanager
from datetime import datetime
import json
from math import isfinite
from time import monotonic, sleep
from zipfile import ZipFile

from .file_locali import DATI, apri_lettura_condivisa, scrivi_atomico


FILE_STATO = DATI / "stato_scanner.json"
FILE_TEMPI_SCANSIONE = DATI / "tempi_scansione.json"
FILE_ERRORI = DATI / "errori_scanner.jsonl"
FILE_LOG = DATI / "catalogatore.log"
BLOCCO_SCANNER = DATI / "scanner.lock"
BLOCCO_OCR = DATI / "ocr.lock"
RICHIESTA_ARRESTO = DATI / "arresto_scanner.txt"
RICHIESTA_PAUSA = DATI / "pausa_scanner.txt"
PENDENTE = DATI / "scansione_pendente.json"
CARTELLA_OCR = "ocr_pendente"
COUNT_FILE = DATI / "conteggio.txt"
COUNT_SHEETS = DATI / "conteggi_sheets.json"
FOTO_DOPO_RECUPERO = DATI / "foto_dopo_recupero_ir"
CODA_FINE_SCANSIONI = DATI / "telegram_fine_scansioni"
CODA_ARCHIVIAZIONI = DATI / "telegram_archiviazioni"
REGISTRO_CARTE_CHAT = DATI / "telegram_carte_chat"


def lavori_ocr(pendente):
    return sorted(pendente.with_name(CARTELLA_OCR).glob("*.zip"))


def lavori_pronti(pendente):
    # La lista precede la lettura del pendente: BEGIN scrive il pendente prima dello ZIP.
    lavori = lavori_ocr(pendente)
    if not lavori:
        return []
    try:
        with apri_lettura_condivisa(pendente) as file:
            id_pendente = json.load(file)["id"]
    except FileNotFoundError:
        id_pendente = None
    return [lavoro for lavoro in lavori if lavoro.stem != id_pendente]


def metadati_lavoro(lavoro):
    with ZipFile(lavoro) as archivio:
        return json.loads(archivio.read("scansione.json"))


def salva_lavoro(pendente, dati, fotogrammi):
    percorso = pendente.with_name(CARTELLA_OCR) / f"{dati['id']}.zip"

    def scrivi(file):
        with ZipFile(file, "w") as archivio:
            archivio.writestr("scansione.json", json.dumps(dati, ensure_ascii=False))
            for angolo, jpeg in fotogrammi.items():
                archivio.writestr(f"{angolo}.jpg", jpeg)

    scrivi_atomico(percorso, scrivi)
    return percorso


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


def leggi_json(percorso):
    try:
        with apri_lettura_condivisa(percorso) as file:
            dati = json.load(file)
    except FileNotFoundError:
        return {}
    if not isinstance(dati, dict):
        raise ValueError(f"Contenuto non valido in {percorso.name}.")
    return dati


def scrivi_json(percorso, dati):
    contenuto = json.dumps(dati, ensure_ascii=False).encode("utf-8")
    scrivi_atomico(percorso, lambda file: file.write(contenuto))


def pubblica_stato(stato, percorso=FILE_STATO):
    dati = dict(stato, aggiornato=datetime.now().astimezone().isoformat(timespec="seconds"))
    scrivi_json(percorso, dati)


def tempi_scansione():
    try:
        with apri_lettura_condivisa(FILE_TEMPI_SCANSIONE) as file:
            dati = json.load(file)
        carte, secondi = dati["carte"], dati["secondi"]
        if type(carte) is int and carte > 0 and type(secondi) in (int, float) and secondi > 0 and isfinite(secondi):
            return carte, secondi
    except (FileNotFoundError, ValueError, TypeError, KeyError, OverflowError):
        pass
    return 0, 0


def aggiorna_tempi_scansione(carte, secondi):
    carte_precedenti, secondi_precedenti = tempi_scansione()
    scrivi_json(FILE_TEMPI_SCANSIONE, {"carte": carte_precedenti + carte, "secondi": secondi_precedenti + secondi})


def registra_evento(fase, messaggio, percorso=None):
    percorso = FILE_LOG if percorso is None else percorso
    data = datetime.now().astimezone().isoformat(timespec="seconds")
    dettaglio = " ".join(str(messaggio).splitlines())
    percorso.parent.mkdir(parents=True, exist_ok=True)
    with percorso.open("a", encoding="utf-8") as file:
        file.write(f"{data} [{fase}] {dettaglio}\n")


def registra_errore(fase, messaggio, percorso=FILE_ERRORI, *, inoltra_telegram=True):
    evento = {
        "data": datetime.now().astimezone().isoformat(timespec="microseconds"),
        "fase": fase, "messaggio": str(messaggio),
    }
    if not inoltra_telegram:
        evento["inoltra_telegram"] = False
    percorso.parent.mkdir(parents=True, exist_ok=True)
    with percorso.open("a", encoding="utf-8") as file:
        file.write(json.dumps(evento, ensure_ascii=False) + "\n")
