"""Collega la stampa della collezione alla carta e al set inglesi dei listini."""

from collections import defaultdict
from contextlib import suppress
import json
import re
from typing import NamedTuple

from archivio.file_locali import DATI, apri_lettura_condivisa

from .schema import chiave_set


CATALOGO_EN = DATI / "cardinfo.json"
CATALOGO_IT = DATI / "cardinfo-it.json"


class Stampa(NamedTuple):
    codice: str
    set: str
    rarita: str = ""
    lingua: str = ""
    nome_en: str = ""


class StampaInglese(NamedTuple):
    codice: str
    set: str
    nome: str


def leggi_carte(percorso):
    with suppress(FileNotFoundError), apri_lettura_condivisa(percorso) as file:
        return json.load(file)["data"]
    return []


def equivalenti_inglesi(chiavi, inglesi, italiane):
    richiesti = {chiave[0] for chiave in chiavi}
    indice = defaultdict(list)
    inglese_per_id = {c["id"]: c for c in inglesi if "id" in c}
    inglese_per_nome = defaultdict(list)
    for carta in inglesi:
        inglese_per_nome[chiave_set(carta["name"])].append(carta)
        for stampa in carta.get("card_sets", ()):
            if stampa["set_code"].upper() in richiesti:
                indice[stampa["set_code"].upper()].append((stampa, carta, False))
    for carta in italiane:
        for stampa in carta.get("card_sets", ()):
            codice = stampa["set_code"].upper()
            if codice in richiesti:
                indice[codice].append((stampa, carta, True))

    esito = {}
    for chiave in chiavi:
        richiesta = Stampa(*chiave)
        nome_atteso = chiave_set(richiesta.nome_en)
        set_atteso = chiave_set(richiesta.set)
        candidati = set()
        for stampa, carta, localizzata in indice[richiesta.codice]:
            nome_en = carta.get("name_en") or carta["name"]
            if nome_atteso and chiave_set(nome_en) != nome_atteso:
                continue
            if set_atteso and set_atteso not in {chiave_set(stampa["set_name"]), chiave_set(stampa.get("set_name_en", ""))}:
                continue
            if not localizzata:
                candidati.add(StampaInglese(richiesta.codice, stampa["set_name"], nome_en))
                continue
            originale = inglese_per_id.get(carta.get("id"))
            omonime = inglese_per_nome[chiave_set(nome_en)]
            if originale is None and len(omonime) == 1:
                originale = omonime[0]
            if originale is None:
                continue
            prefisso = richiesta.codice.partition("-")[0]
            codice_en = re.sub(r"-I(?:T)?(?=[A-Z]{0,2}\d+$)", "-EN", richiesta.codice)
            set_en = chiave_set(stampa.get("set_name_en", ""))
            equivalenti = {StampaInglese(s["set_code"].upper(), s["set_name"], originale["name"])
                            for s in originale.get("card_sets", ()) if (
                                s["set_code"].partition("-")[0] == prefisso
                                or (set_en and chiave_set(s["set_name"]) == set_en))}
            esatti = {s for s in equivalenti if s.codice == codice_en}
            finale = codice_en.partition("-")[2].removeprefix("EN")
            per_numero = {s for s in equivalenti if re.sub(r"^(?:EN|E)", "", s.codice.partition("-")[2]) == finale}
            compatibili = esatti or per_numero or equivalenti
            if len(compatibili) == 1:
                candidati.update(compatibili)
        if len(candidati) == 1:
            esito[chiave] = candidati.pop()
    return esito
