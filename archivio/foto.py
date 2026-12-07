"""Validazione della scatola e salvataggio delle foto."""

from contextlib import suppress
import json
import re
from zoneinfo import ZoneInfo

from .file_locali import DATI, scrivi_atomico
from .stato import scrivi_json


CODICE_SCATOLA = r"[A-Z0-9]{5}"
LIMITE_SCANSIONI = 100_000
ID_SCANSIONE = r"(?:[0-9]{6}|[0-9a-f]{12})"
PROGRESSIVO_SCANSIONI = DATI / "progressivo_scansioni.json"
NOME_FOTO = re.compile(rf"({CODICE_SCATOLA})_(?:[0-9]{{8}}-[0-9]{{6}}_([A-Z0-9-]{{1,16}})_)?({ID_SCANSIONE})\.jpg")
CARTELLA_CODA_FOTO = DATI / "telegram_foto"
MOTIVO_FOTO_RECUPERO = "Prima carta dopo lo sblocco del sensore IR."
TITOLO_PROBLEMI_FOTO = "Problemi nella foto"
FUSO_ROMA = ZoneInfo("Europe/Rome")


def ora_di_roma(istante):
    if istante.tzinfo is None:
        return istante.replace(tzinfo=FUSO_ROMA)
    return istante.astimezone(FUSO_ROMA)


def motivo_foto_senza_recupero(motivo):
    prima, _, resto = motivo.partition("\n")
    return resto if prima == MOTIVO_FOTO_RECUPERO else motivo


def normalizza_id_scansione(valore):
    testo = str(valore).strip().lower()
    if re.fullmatch(r"[0-9]{1,6}", testo) and 1 <= int(testo) <= LIMITE_SCANSIONI:
        return testo.zfill(6)
    if re.fullmatch(r"[0-9a-f]{12}", testo):
        return testo
    raise ValueError("Indica un ID scansione da 1 a 100000 oppure un vecchio ID di 12 caratteri esadecimali.")


def leggi_progressivo():
    try:
        numero = json.loads(PROGRESSIVO_SCANSIONI.read_bytes())
    except FileNotFoundError:
        return 0
    if type(numero) is not int or not 0 <= numero <= LIMITE_SCANSIONI:
        raise ValueError("Progressivo delle scansioni non valido.")
    return numero


def salva_progressivo(numero):
    scrivi_json(PROGRESSIVO_SCANSIONI, numero)


def accoda_foto(nome, motivo=""):
    if not NOME_FOTO.fullmatch(nome):
        raise ValueError("Nome della foto da inviare non valido.")
    richiesta = CARTELLA_CODA_FOTO / f"{nome}.da_inviare"
    if any(richiesta.with_suffix(suffisso).exists() for suffisso in (".inviata", ".invio_fallito")):
        return
    richiesta.parent.mkdir(parents=True, exist_ok=True)
    if motivo:
        scrivi_atomico(richiesta, lambda file: file.write(motivo.encode("utf-8")))
    else:
        with suppress(FileExistsError):
            richiesta.touch(exist_ok=False)


def bozza_foto(nome):
    if not NOME_FOTO.fullmatch(nome):
        raise ValueError("Nome della foto in attesa non valido.")
    return CARTELLA_CODA_FOTO / f"{nome}.bozza"


def bozze_foto(identificativo="*"):
    return sorted(CARTELLA_CODA_FOTO.glob(f"*_{identificativo}.jpg.bozza"))


def indice_foto(cartella=DATI / "foto"):
    foto = {}
    for percorso in sorted(cartella.glob("*/*.jpg")):
        trovato = NOME_FOTO.fullmatch(percorso.name)
        if trovato and trovato[1] == percorso.parent.name:
            foto[trovato[3]] = percorso
    return foto


def foto_scansione(identificativo, cartella=DATI / "foto"):
    identificativo = normalizza_id_scansione(identificativo)
    cartella = cartella.resolve()
    trovate = []
    for percorso in cartella.glob(f"*/*_{identificativo}.jpg"):
        nome = NOME_FOTO.fullmatch(percorso.name)
        if (nome and nome[1] == percorso.parent.name and percorso.is_file()
                and percorso.resolve().is_relative_to(cartella)):
            trovate.append(percorso)
    if len(trovate) > 1:
        raise ValueError("Più JPEG hanno lo stesso ID scansione.")
    return trovate[0] if trovate else None


def valida_scatola(valore):
    testo = valore.strip()
    if not testo.isascii() or not re.fullmatch(CODICE_SCATOLA, testo.upper()):
        raise ValueError("Usa cinque lettere o cifre per il codice della scatola.")
    return testo.upper()


def chiedi_scatola():
    while True:
        try:
            return valida_scatola(input("Scatola (5 lettere o cifre): "))
        except ValueError as errore:
            print(errore)


def salva_foto(jpeg, scatola, id_scansione, cartella=DATI / "foto", *, precedente=None):
    scatola = valida_scatola(scatola)
    id_scansione = normalizza_id_scansione(id_scansione)
    nome = f"{scatola}_{id_scansione}.jpg"
    if precedente:
        vecchio = NOME_FOTO.fullmatch(precedente)
        if vecchio and (vecchio[1], vecchio[3]) == (scatola, id_scansione):
            percorso = cartella / scatola / precedente
            if percorso.is_file():
                return percorso
    destinazione = cartella / scatola / nome
    scrivi_atomico(destinazione, lambda file: file.write(jpeg))
    return destinazione
