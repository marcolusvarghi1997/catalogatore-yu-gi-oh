"""Prima uscita TCG e primo formato di riferimento per data, senza banlist."""

from datetime import date
from functools import cache
import json

from archivio.file_locali import DATI


FORMATI = (
    ("2005-08-16", "GOAT"),
    ("2010-04-24", "Edison"),
    ("2011-09-17", "Tengu Plant"),
    ("2014-07-11", "HAT"),
    ("2015-06-27", "Nekroz"),
    ("2019-11-30", "TOSS"),
)


def formato(data):
    return next((nome for limite, nome in FORMATI if data <= limite), "Post-TOSS")


def data_valida(testo):
    try:
        giorno = date.fromisoformat(testo or "")
    except (TypeError, ValueError):
        return ""
    # Esclude le date segnaposto e le copie dimostrative anteriori al TCG.
    return giorno.isoformat() if giorno >= date(2002, 3, 8) else ""


@cache
def date_catalogo():
    try:
        set_ = json.loads((DATI / "cardsets.json").read_bytes())
        carte = json.loads((DATI / "cardinfo-misc.json").read_bytes())["data"]
    except FileNotFoundError:
        return {}, {}
    espansioni = {s["set_name"]: data_valida(s.get("tcg_date")) for s in set_}
    # Token Pack Version 2.0 (TKN3) manca nel catalogo delle espansioni.
    espansioni["Token Pack 3"] = "2008-09-23"
    date_carte = {}
    for carta in carte:
        info = carta["misc_info"][0]
        data = data_valida(info.get("tcg_date"))
        if not data:
            data = min((espansioni[s["set_name"]] for s in carta.get("card_sets", ())
                        if espansioni.get(s["set_name"])), default="")
        if data:
            # YGOPRODeck può usare come ID principale quello di un'altra illustrazione.
            for immagine in carta.get("card_images", ()):
                date_carte[str(immagine["id"])] = data
            date_carte[str(carta["id"])] = data
    return date_carte, espansioni


def uscita(codice, id_catalogo, tipo, espansione):
    carte, set_ = date_catalogo()
    if tipo == "Token":
        return set_.get(espansione, ""), "Token"
    data = carte.get(str(codice or id_catalogo).lstrip("0"), "")
    if tipo == "Skill Card":
        return data, "Speed Duel"
    return data, formato(data) if data else ""
