"""Installa il catalogo coreano YGOJSON e il modello coreano di RapidOCR."""

from collections import defaultdict
from hashlib import sha256
import json

import requests

from acquisizione.ocr import CODICE_GREZZO, MODELLO_COREANO
from archivio.file_locali import DATI, scrivi_atomico

from .aggiorna_italiano import RARITA, YGOJSON, leggi_ygojson


MODELLO_URL = ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/"
               "onnx/PP-OCRv4/rec/korean_PP-OCRv4_rec_mobile.onnx")
MODELLO_SHA256 = "ab151ba9065eccd98f884cf4d927db091be86137276392072edd4f9d43ad7426"


def catalogo_coreano(inglesi, carte, set_):
    inglesi = {carta["id"]: carta for carta in inglesi}
    stampe = defaultdict(set)
    for prodotto in set_:
        locale = prodotto.get("locales", {}).get("kr", {})
        prefisso = locale.get("prefix", "")
        nomi = prodotto["name"]
        for contenuto in prodotto["contents"]:
            if not prefisso or "kr" not in contenuto.get("locales", ()):
                continue
            for stampa in contenuto["cards"]:
                codice = prefisso + stampa.get("suffix", "")
                if not CODICE_GREZZO.fullmatch(codice):
                    continue
                rarita = stampa.get("rarity", "")
                nome_rarita, sigla = RARITA.get(rarita, (rarita.replace("-", " ").title(), ""))
                stampe[stampa["card"]].add((codice, nomi.get("ko") or nomi.get("en", ""), nomi.get("en", ""),
                                           nome_rarita, f"({sigla})" if sigla else "", "KR"))

    risultati = {}
    for carta in carte:
        testi = carta["text"]
        coreano = testi.get("ko", {})
        if not coreano.get("name"):
            continue
        esterni = carta["externalIDs"]
        id_ygoprodeck = esterni.get("ygoprodeck", {}).get("id")
        password = {int(p) for p in carta.get("passwords", ()) if p.isascii() and p.isdecimal()}
        candidati = password | {id_ygoprodeck, esterni.get("yamlyugiID")}
        nome_en = testi.get("en", {}).get("name", "")
        noti = candidati & inglesi.keys()
        esatti = {id_ for id_ in noti if inglesi[id_]["name"] == nome_en}
        compatibili = esatti or noti or password
        if id_ygoprodeck in esatti or (not esatti and id_ygoprodeck in password):
            identita = id_ygoprodeck
        elif len(compatibili) == 1:
            identita, = compatibili
        else:
            continue
        italiano = testi.get("it", {})
        riferimenti = [dict(zip(("set_code", "set_name", "set_name_en", "set_rarity", "set_rarity_code", "lingua"), stampa))
                       for stampa in sorted(stampe[carta["id"]])]
        risultati[identita] = dict(inglesi.get(identita, {}), id=identita, name=coreano["name"],
                                  desc=coreano.get("effect", ""), name_en=nome_en,
                                  name_it=italiano.get("name", ""), desc_it=italiano.get("effect", ""),
                                  pend_desc=coreano.get("pendulumEffect", ""), monster_desc=coreano.get("effect", ""),
                                  card_sets=riferimenti)
    return list(risultati.values())


def main():
    inglesi = json.loads((DATI / "cardinfo.json").read_bytes())["data"]
    carte, set_, data_stampe = leggi_ygojson()
    dati = catalogo_coreano(inglesi, carte, set_)
    codici = {stampa["set_code"] for carta in dati for stampa in carta["card_sets"]}
    if not codici:
        raise ValueError("Il catalogo coreano non contiene stampe.")
    if not MODELLO_COREANO.is_file() or sha256(MODELLO_COREANO.read_bytes()).hexdigest() != MODELLO_SHA256:
        risposta = requests.get(MODELLO_URL, timeout=(10, 60))
        risposta.raise_for_status()
        if sha256(risposta.content).hexdigest() != MODELLO_SHA256:
            raise ValueError("Checksum del modello OCR coreano non valido.")
        scrivi_atomico(MODELLO_COREANO, lambda file: file.write(risposta.content))
    percorso = DATI / "cardinfo-ko.json"
    catalogo = {"data": dati, "fonte_stampe": YGOJSON, "data_stampe": data_stampe}
    scrivi_atomico(percorso, lambda file: file.write(json.dumps(
        catalogo, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
    print(f"{percorso.name} · {len(dati)} carte · {len(codici)} codici stampa coreani · fonte del {data_stampe}")


if __name__ == "__main__":
    main()
