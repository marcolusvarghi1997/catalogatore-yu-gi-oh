"""Scarica il catalogo italiano con le stampe localizzate di YGOJSON."""

from collections import defaultdict
from shutil import copyfileobj
from tempfile import TemporaryFile
from zipfile import ZipFile
import json

import requests

from acquisizione.ocr import CODICE_GREZZO, lingua_stampa
from archivio.file_locali import DATI, scrivi_atomico


YGOPRODECK = "https://db.ygoprodeck.com/api/v7/cardinfo.php?language=it"
YGOJSON = "https://github.com/iconmaster5326/YGOJSON/releases/download/v1/aggregate.zip"
RARITA = {
    "common": ("Common", "C"), "rare": ("Rare", "R"), "super": ("Super Rare", "SR"),
    "ultra": ("Ultra Rare", "UR"), "ultimate": ("Ultimate Rare", "UtR"), "secret": ("Secret Rare", "ScR"),
    "prismaticsecret": ("Prismatic Secret Rare", "PScR"), "25thsecret": ("Quarter Century Secret Rare", ""),
    "platinumsecret": ("Platinum Secret Rare", "PS"), "platinum": ("Platinum Rare", "PIR"),
    "collectors": ("Collector's Rare", "CR"), "starlight": ("Starlight Rare", "StR"),
    "starfoil": ("Starfoil Rare", "SFR"), "shatterfoil": ("Shatterfoil Rare", "SHR"), "mosaic": ("Mosaic Rare", "MSR"),
    "gold": ("Gold Rare", "GUR"), "premiumgold": ("Premium Gold Rare", "PG"), "goldsecret": ("Gold Secret Rare", "GScR"),
    "ghost": ("Ghost Rare", "GR"), "goldghost": ("Ghost/Gold Rare", "GGR"), "shortprint": ("Short Print", "SP"),
    "dtpc": ("Duel Terminal Normal Parallel Rare", "DNPR"), "dtupr": ("Duel Terminal Ultra Parallel Rare", "DUPR"),
    "ultraparallel": ("Ultra Parallel Rare", "UPR"), "pharaohs": ("Ultra Rare (Pharaoh's Rare)", ""),
    "10000secret": ("10000 Secret Rare", "10000ScR"),
}


def integra_stampe(inglesi, italiane, carte_ygojson, set_ygojson):
    inglese = {carta["id"]: carta for carta in inglesi}
    italiano = {carta["id"]: dict(carta, card_sets=[]) for carta in italiane}
    id_disponibili = inglese.keys() | italiano.keys()
    riferimenti = {}
    for carta in carte_ygojson:
        esterni = carta["externalIDs"]
        id_ygoprodeck = esterni.get("ygoprodeck", {}).get("id")
        password = {int(p) for p in carta.get("passwords", ()) if p.isascii() and p.isdecimal()}
        candidati = (password | {id_ygoprodeck, esterni.get("yamlyugiID")}) & id_disponibili
        testo_it = carta["text"].get("it", {})
        nome_en = carta["text"]["en"]["name"]
        nomi_esatti = {id_ for id_ in candidati if inglese.get(id_, {}).get("name") == nome_en
                      or (testo_it and italiano.get(id_, {}).get("name") == testo_it["name"])}
        compatibili = nomi_esatti or candidati
        if len(compatibili) == 1:
            riferimenti[carta["id"]] = (compatibili.pop(), testo_it)
        elif id_ygoprodeck in nomi_esatti:
            riferimenti[carta["id"]] = (id_ygoprodeck, testo_it)

    stampe = defaultdict(set)
    for set_ in set_ygojson:
        prefisso = set_.get("locales", {}).get("it", {}).get("prefix")
        if not prefisso:
            continue
        nomi = set_["name"]
        nome_set = nomi.get("it") or nomi.get("en", "")
        for contenuto in set_["contents"]:
            if "it" not in contenuto.get("locales", ()):
                continue
            for stampa in contenuto["cards"]:
                riferimento = riferimenti.get(stampa["card"])
                codice = prefisso + stampa.get("suffix", "")
                if riferimento is None or not CODICE_GREZZO.fullmatch(codice) or lingua_stampa(codice) != "IT":
                    continue
                id_, testo_it = riferimento
                if id_ not in italiano:
                    if not testo_it:
                        continue
                    originale = inglese[id_]
                    italiano[id_] = dict(originale, name_en=originale["name"], name=testo_it["name"],
                                         desc=testo_it.get("effect", ""), card_sets=[])
                rarita = stampa.get("rarity", "")
                nome_rarita, sigla = RARITA.get(rarita, (rarita.replace("-", " ").title(), ""))
                stampe[id_].add((codice, nome_set, nomi.get("en", ""), nome_rarita, f"({sigla})" if sigla else ""))

    for id_, riferimenti in stampe.items():
        italiano[id_]["card_sets"] = [dict(zip(("set_code", "set_name", "set_name_en", "set_rarity", "set_rarity_code"), stampa))
                                     for stampa in sorted(riferimenti)]
    return list(italiano.values()), len({stampa[0] for riferimenti in stampe.values() for stampa in riferimenti})


def leggi_ygojson():
    with TemporaryFile() as scaricato:
        with requests.get(YGOJSON, stream=True, timeout=(10, 60)) as risposta:
            risposta.raise_for_status()
            copyfileobj(risposta.raw, scaricato)
        with ZipFile(scaricato) as archivio:
            with archivio.open("cards.json") as carte, archivio.open("sets.json") as set_:
                return json.load(carte), json.load(set_), json.loads(archivio.read("meta.json"))["lastYugipediaRead"][:10]


def main():
    inglesi = json.loads((DATI / "cardinfo.json").read_bytes())["data"]
    risposta = requests.get(YGOPRODECK, timeout=(10, 60))
    risposta.raise_for_status()
    italiane = risposta.json()["data"]
    carte, set_, data_stampe = leggi_ygojson()
    dati, codici = integra_stampe(inglesi, italiane, carte, set_)
    if not italiane or not codici:
        raise ValueError("Catalogo italiano o elenco delle stampe vuoto.")
    catalogo = {"data": dati, "fonte_stampe": YGOJSON, "data_stampe": data_stampe}
    percorso = DATI / "cardinfo-it.json"
    scrivi_atomico(percorso, lambda file: file.write(json.dumps(
        catalogo, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
    print(f"{percorso.name} · {len(dati)} carte · {codici} codici stampa italiani · fonte del {data_stampe}")


if __name__ == "__main__":
    main()
