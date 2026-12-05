"""Prezzi in euro dal listino giornaliero ufficiale di Cardmarket."""

from collections import Counter, defaultdict
from decimal import Decimal
import json
from time import time

from archivio.file_locali import DATI, scrivi_atomico

from .schema import COLONNA_CARDMARKET, chiave_set, testo_cella


FEED = "https://downloads.s3.cardmarket.com/productCatalog"


def _feed(sessione, cache, percorso, campo):
    file = cache / percorso.rsplit("/", 1)[-1]
    try:
        if time() - file.stat().st_mtime < 12 * 60 * 60:
            righe = json.loads(file.read_bytes())[campo]
            if righe and isinstance(righe, list):
                return righe
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass
    risposta = sessione.get(f"{FEED}/{percorso}", timeout=(5, 25))
    risposta.raise_for_status()
    righe = risposta.json()[campo]
    if not isinstance(righe, list) or not righe:
        raise ValueError(f"Feed Cardmarket incompleto ({campo}).")
    scrivi_atomico(file, lambda aperto: aperto.write(risposta.content))
    return righe


def quotazioni_euro(sessione, chiavi, *, catalogo=DATI / "cardinfo.json", cache=DATI / "prezzi_cardmarket"):
    carte = json.loads(catalogo.read_bytes())["data"]
    codici, liste_set, rarita_catalogo = defaultdict(set), defaultdict(set), defaultdict(set)
    richiesti = {chiave[0] for chiave in chiavi}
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
        codice, nome_set, *rarita = chiave
        candidati = codici[codice]
        if nome_set:
            candidati = {(gruppo, nome) for gruppo, nome in candidati
                         if chiave_set(gruppo[0]) == chiave_set(nome_set)}
        if len(candidati) != 1:
            continue
        gruppo, nome = next(iter(candidati))
        if rarita and rarita[0] and rarita_catalogo[gruppo, nome] != {chiave_set(rarita[0])}:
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
        # Il feed non espone la rarità: serve una corrispondenza univoca tra stampa e prodotto.
        if not (rarita and rarita[0]) or len(riferimenti) == 1:
            ids_per_carta[chiave] = riferimenti

    ids = {id_ for riferimenti in ids_per_carta.values() for id_ in riferimenti}
    prezzi = {}
    if ids:
        for quotazione in _feed(sessione, cache, "priceGuide/price_guide_3.json", "priceGuides"):
            id_ = quotazione["idProduct"]
            if id_ not in ids:
                continue
            for campo in ("low", "low-foil"):
                if isinstance(quotazione.get(campo), (float, int)):
                    prezzo = Decimal(str(quotazione[campo]))
                    if prezzo.is_finite() and prezzo > 0:
                        prezzi[id_, campo] = prezzo
    esito = {}
    for chiave in chiavi:
        campi = ("low",) if len(chiave) > 2 and chiave[2] else ("low", "low-foil")
        minimo = min(((prezzi[id_, campo], id_) for id_ in ids_per_carta.get(chiave, ())
                      for campo in campi if (id_, campo) in prezzi), default=None)
        if minimo is None:
            esito[chiave] = "", ""
        else:
            prezzo, prodotto = minimo
            esito[chiave] = (testo_cella(prezzo, COLONNA_CARDMARKET),
                            f"https://www.cardmarket.com/en/YuGiOh/Products?idProduct={prodotto}")
    return esito
