"""Minimo e media dalla guida ufficiale Cardmarket per la stessa stampa."""

from collections import Counter, defaultdict
from decimal import Decimal
from email.utils import formatdate, parsedate_to_datetime
import json
from os import utime
import re
from time import time

from archivio.file_locali import DATI, scrivi_atomico

from .schema import COLONNA_CARDMARKET_AVG, COLONNA_CARDMARKET_LOW, chiave_set, testo_cella
from .stampe_prezzi import CATALOGO_EN, Stampa, equivalenti_inglesi, leggi_carte


FEED = "https://downloads.s3.cardmarket.com/productCatalog"
GUIDA = "priceGuide/price_guide_3.json"
LINK_PRODOTTO = "https://www.cardmarket.com/en/YuGiOh/Products?idProduct="


def _feed(sessione, cache, percorso, campo):
    file = cache / percorso.rsplit("/", 1)[-1]
    righe_salvate = None
    headers = {}
    try:
        salvato = file.stat().st_mtime
        if percorso == GUIDA or time() - salvato < 12 * 60 * 60:
            righe = json.loads(file.read_bytes())[campo]
            if righe and isinstance(righe, list):
                if percorso != GUIDA:
                    return righe
                righe_salvate = righe
                headers["If-Modified-Since"] = formatdate(salvato, usegmt=True)
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass
    inizio = time()
    risposta = sessione.get(f"{FEED}/{percorso}", headers=headers, timeout=(5, 25))
    if risposta.status_code == 304 and righe_salvate is not None:
        return righe_salvate
    risposta.raise_for_status()
    righe = risposta.json()[campo]
    if not isinstance(righe, list) or not righe:
        raise ValueError(f"Feed Cardmarket incompleto ({campo}).")
    scrivi_atomico(file, lambda aperto: aperto.write(risposta.content))
    if percorso == GUIDA:
        ultima_modifica = risposta.headers.get("Last-Modified")
        istante = parsedate_to_datetime(ultima_modifica).timestamp() if ultima_modifica else inizio
        utime(file, (istante, istante))
    return righe


def _prezzo(quotazione, campo, colonna):
    valore = quotazione.get(campo)
    if type(valore) in (float, int):
        numero = Decimal(str(valore))
        if numero.is_finite() and numero > 0:
            return testo_cella(numero, colonna)
    return ""


def quotazioni_euro(sessione, chiavi, *, catalogo=CATALOGO_EN, cache=DATI / "prezzi_cardmarket",
                   inglesi=None, equivalenti=None):
    carte = leggi_carte(catalogo) if inglesi is None else inglesi
    if equivalenti is None:
        equivalenti = equivalenti_inglesi(chiavi, carte, leggi_carte(catalogo.with_name("cardinfo-it.json")))
    codici, liste_set, rarita_catalogo = defaultdict(set), defaultdict(set), defaultdict(set)
    richiesti = {stampa.codice for stampa in equivalenti.values()}
    if not richiesti:
        return dict.fromkeys(chiavi, ("", "", ""))
    for carta in carte:
        nome = chiave_set(carta["name"])
        for stampa in carta.get("card_sets", ()):
            codice = stampa["set_code"].strip().upper()
            gruppo = (stampa["set_name"], codice.split("-")[0])
            liste_set[gruppo].add(nome)
            rarita_catalogo[gruppo, nome].add(chiave_set(stampa.get("set_rarity", "")))
            if codice in richiesti:
                codici[codice].add((gruppo, nome))

    prodotti = defaultdict(list)
    espansioni, espansioni_per_nome = defaultdict(set), defaultdict(set)
    for prodotto in _feed(sessione, cache, "productList/products_singles_3.json", "products"):
        espansione, nome = prodotto["idExpansion"], chiave_set(prodotto["name"])
        espansioni[espansione].add(nome)
        espansioni_per_nome[nome].add(espansione)
        prodotti[espansione, nome].append(prodotto["idProduct"])

    abbinate = {}
    ids_per_carta = {}
    for chiave in chiavi:
        equivalente = equivalenti.get(chiave)
        if equivalente is None:
            continue
        richiesta = Stampa(*chiave)
        candidati = {(gruppo, nome) for gruppo, nome in codici[equivalente.codice]
                     if gruppo[0] == equivalente.set and nome == chiave_set(equivalente.nome)}
        if len(candidati) != 1:
            continue
        gruppo, nome = next(iter(candidati))
        if richiesta.rarita and rarita_catalogo[gruppo, nome] != {chiave_set(richiesta.rarita)}:
            continue
        if gruppo not in abbinate:
            nomi = liste_set[gruppo]
            comuni = Counter(espansione for carta in nomi for espansione in espansioni_per_nome[carta])
            punteggi = sorted(
                ((totale / len(nomi | espansioni[espansione]), espansione)
                 for espansione, totale in comuni.items()),
                reverse=True,
            )
            # Il feed Yu-Gi-Oh! omette il codice stampa. Abbina solo liste di carte nettamente simili.
            migliore, espansione = punteggi[0] if punteggi else (0, None)
            secondo = punteggi[1][0] if len(punteggi) > 1 else 0
            abbinate[gruppo] = espansione if migliore >= .8 and migliore - secondo >= .1 else None
        riferimenti = prodotti.get((abbinate[gruppo], nome), ())
        if len(riferimenti) == 1:
            ids_per_carta[chiave] = riferimenti[0]

    esito = dict.fromkeys(chiavi, ("", "", ""))
    if not ids_per_carta:
        return esito
    listino = _feed(sessione, cache, GUIDA, "priceGuides")
    ids = set(ids_per_carta.values())
    prezzi = {riga["idProduct"]: riga for riga in listino if riga["idProduct"] in ids}
    for chiave, prodotto in ids_per_carta.items():
        quotazione = prezzi.get(prodotto, {})
        esito[chiave] = (
            _prezzo(quotazione, "low", COLONNA_CARDMARKET_LOW),
            _prezzo(quotazione, "avg", COLONNA_CARDMARKET_AVG),
            f"{LINK_PRODOTTO}{prodotto}",
        )
    return esito
