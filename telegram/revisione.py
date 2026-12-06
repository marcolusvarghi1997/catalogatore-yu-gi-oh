"""Selezione delle scansioni da rivedere in Telegram."""

from contextlib import suppress
from datetime import datetime

from archivio.foto import MOTIVO_FOTO_RECUPERO, NOME_FOTO, bozza_foto, bozze_foto
from archivio.stato import leggi_json
from catalogo.schema import (
    COLONNE, DA_RIGUARDARE, ESCLUSA, ESITO, STATO_COPIA, campi_mancanti, carta_capovolta,
)


def foto_recuperata(nome):
    if not NOME_FOTO.fullmatch(nome):
        return False
    for suffisso in (".da_inviare", ".inviata"):
        with suppress(FileNotFoundError):
            return bozza_foto(nome).with_suffix(suffisso).read_text(
                encoding="utf-8").startswith(MOTIVO_FOTO_RECUPERO)
    return False


def _da_rivedere(riga):
    if riga.get(STATO_COPIA) == ESCLUSA:
        return False
    mancanti = campi_mancanti(riga)
    if carta_capovolta(riga):
        return bool(mancanti and foto_recuperata(riga.get("File foto") or ""))
    return bool(mancanti or riga.get(ESITO) == DA_RIGUARDARE)


def _ordine_riga(riga):
    try:
        istante = datetime.fromisoformat(riga.get("Data e ora") or "").timestamp()
    except (ValueError, TypeError, OSError, OverflowError):
        istante = float("-inf")
    return istante, riga["ID scansione"]


def carte_da_rivedere(locale):
    _, archiviate = locale.leggi()
    righe = [dict(zip(COLONNE, valori)) for valori in archiviate.values()]
    for percorso in bozze_foto():
        nome = percorso.stem
        foto = NOME_FOTO.fullmatch(nome)
        if not foto or foto[3] in archiviate or not percorso.with_suffix(".jpeg").is_file():
            continue
        try:
            riga = leggi_json(percorso)
        except (OSError, ValueError):
            continue
        if riga.get("File foto") == nome and riga.get("ID scansione") == foto[3]:
            righe.append(riga)

    selezionate = {}
    for riga in sorted(filter(_da_rivedere, righe), key=_ordine_riga, reverse=True):
        selezionate.setdefault(riga["ID scansione"], riga)
    return list(selezionate.values())
