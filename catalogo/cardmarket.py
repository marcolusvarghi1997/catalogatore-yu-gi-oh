"""Minimo e media dalla guida ufficiale Cardmarket per la stessa stampa."""

from collections import Counter, defaultdict
from decimal import Decimal
from email.utils import formatdate, parsedate_to_datetime
import json
from os import utime
import re
from time import time

from archivio.file_locali import DATI, scrivi_atomico

from .schema import COLONNA_CARDMARKET_AVG, COLONNA_CARDMARKET_LOW, SUFFISSO_STIMA_CARDMARKET, chiave_set, testo_cella
from .stampe_prezzi import CATALOGO_EN, Stampa, equivalenti_inglesi, leggi_carte


FEED = "https://downloads.s3.cardmarket.com/productCatalog"
GUIDA = "priceGuide/price_guide_3.json"
SIGILLATI = "productList/products_nonsingles_3.json"
LINK_PRODOTTO = "https://www.cardmarket.com/en/YuGiOh/Products?idProduct="
NOMI_SIGILLATI = {
    ("Dark Revelation Volume 1", "DR1"): "Dark Revelation 1",
    ("Dark Revelation Volume 2", "DR2"): "Dark Revelation 2",
    ("Dark Revelation Volume 3", "DR3"): "Dark Revelation 3",
    ("Dark Revelation Volume 4", "DR04"): "Dark Revelation 4",
    ("Duelist Pack: Yusei", "DP08"): "Duelist Pack: Yusei Fudo",
    ("Duelist Pack: Yusei 2", "DP09"): "Duelist Pack: Yusei Fudo 2",
    ("Duelist Pack: Yusei 3", "DP10"): "Duelist Pack: Yusei Fudo 3",
    ("Starter Deck 2006", "YSD"): "GX Starter Deck 2006",
    ("Starter Deck: Yu-Gi-Oh! 5D's 2009", "5DS2"): "5D's Starter Deck 2009",
    ("Movie Pack", "MOV"): "Yu-Gi-Oh! The Movie",
}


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


def _prezzo(quotazione, campo):
    valore = quotazione.get(campo)
    if type(valore) in (float, int):
        numero = Decimal(str(valore))
        if numero.is_finite() and numero > 0:
            return numero


def _criterio_stima(prodotto, prezzi):
    low, avg = prezzi.get(prodotto, (None, None))
    infinito = Decimal("Infinity")
    return low is None, low or avg or infinito, avg or infinito, prodotto


def _nome_cardmarket(nome, tipo):
    nome = chiave_set(nome)
    if tipo == "Skill Card":
        return nome.removesuffix("skillcard").removesuffix("skill") + "skill"
    return "falchionβ" if nome == "falchionbeta" else nome


def _rarita_cardmarket(rarita):
    rarita = chiave_set(rarita)
    return "common" if rarita == "shortprint" else rarita


def _espansioni_sigillate(sessione, cache, espansioni):
    per_nome = defaultdict(set)
    for prodotto in _feed(sessione, cache, SIGILLATI, "products"):
        espansione = prodotto["idExpansion"]
        if espansione in espansioni:
            nome = re.sub(r" (?:Booster(?: Box)?|Card Pack)$", "", prodotto["name"], flags=re.I)
            per_nome[chiave_set(nome)].add(espansione)
    return per_nome


def _espansione_per_prefisso(stampa, gruppo, sigillati):
    richiesta = Stampa(*stampa)
    if richiesta.lingua in {"JP", "KR", "SC", "TC"}:
        return None
    nome, prefisso_inglese = gruppo
    nome = NOMI_SIGILLATI.get(gruppo, nome)
    if nome.endswith(" Structure Deck"):
        nome = "Structure Deck: " + nome.removesuffix(" Structure Deck")
    prefisso = richiesta.codice.partition("-")[0].upper()
    if prefisso != prefisso_inglese:
        # Cardmarket separa espansioni storiche come LDD e MIK dalle edizioni inglesi.
        nome = f"{nome} ({prefisso})"
    espansioni = sigillati.get(chiave_set(nome), ())
    return next(iter(espansioni)) if len(espansioni) == 1 else None


def _stampe_locali(chiavi, italiane):
    codici = {chiave[0] for chiave in chiavi}
    per_codice = defaultdict(set)
    for carta in italiane:
        nome_inglese = carta.get("name_en") or ""
        nome = chiave_set(nome_inglese)
        nome_cm = _nome_cardmarket(nome_inglese, carta.get("type"))
        for stampa in carta.get("card_sets", ()):
            codice = stampa["set_code"].upper()
            if codice in codici and nome and stampa.get("set_name_en"):
                per_codice[codice].add((nome, nome_cm, stampa["set_name_en"], chiave_set(stampa["set_name"]),
                                        _rarita_cardmarket(stampa.get("set_rarity", ""))))
    esito = {}
    for chiave in chiavi:
        richiesta = Stampa(*chiave)
        candidati = {((inglese, ""), nome_cm) for nome, nome_cm, inglese, locale, rarita in per_codice[richiesta.codice]
                     if (not richiesta.nome_en or chiave_set(richiesta.nome_en) == nome)
                     and (not richiesta.set or chiave_set(richiesta.set) in (locale, chiave_set(inglese)))
                     and (not richiesta.rarita or _rarita_cardmarket(richiesta.rarita) == rarita)}
        if len(candidati) == 1:
            esito[chiave] = candidati.pop()
    return esito


def quotazioni_euro(sessione, chiavi, *, catalogo=CATALOGO_EN, cache=DATI / "prezzi_cardmarket",
                   inglesi=None, italiane=None, equivalenti=None):
    carte = leggi_carte(catalogo) if inglesi is None else inglesi
    if equivalenti is None:
        if italiane is None:
            italiane = leggi_carte(catalogo.with_name("cardinfo-it.json"))
        equivalenti = equivalenti_inglesi(chiavi, carte, italiane)
    locali = [chiave for chiave in chiavi if chiave not in equivalenti and Stampa(*chiave).lingua == "IT"]
    stampe = (_stampe_locali(locali, leggi_carte(catalogo.with_name("cardinfo-it.json"))
                            if italiane is None else italiane) if locali else {})
    codici, liste_set, rarita_catalogo = defaultdict(set), defaultdict(set), defaultdict(set)
    richiesti = {stampa.codice for stampa in equivalenti.values()}
    if not richiesti and not stampe:
        return dict.fromkeys(chiavi, ("", "", ""))
    for carta in carte:
        nome = chiave_set(carta["name"])
        nome_cm = _nome_cardmarket(carta["name"], carta.get("type"))
        for stampa in carta.get("card_sets", ()):
            codice = stampa["set_code"].strip().upper()
            gruppo = (stampa["set_name"], codice.split("-")[0])
            liste_set[gruppo].add(nome_cm)
            rarita_catalogo[gruppo, nome_cm].add(_rarita_cardmarket(stampa.get("set_rarity", "")))
            if codice in richiesti:
                codici[codice].add((gruppo, nome, nome_cm))

    prodotti = defaultdict(list)
    espansioni, espansioni_per_nome = defaultdict(set), defaultdict(set)
    for prodotto in _feed(sessione, cache, "productList/products_singles_3.json", "products"):
        espansione, nome = prodotto["idExpansion"], chiave_set(prodotto["name"])
        espansioni[espansione].add(nome)
        espansioni_per_nome[nome].add(espansione)
        prodotti[espansione, nome].append(prodotto["idProduct"])

    abbinate = dict.fromkeys(gruppo for gruppo, _ in stampe.values())
    rarita_incerta = set()
    for chiave in chiavi:
        equivalente = equivalenti.get(chiave)
        if equivalente is None:
            continue
        richiesta = Stampa(*chiave)
        candidati = {(gruppo, nome_cm) for gruppo, nome, nome_cm in codici[equivalente.codice]
                     if gruppo[0] == equivalente.set and nome == chiave_set(equivalente.nome)}
        if len(candidati) != 1:
            continue
        gruppo, nome = next(iter(candidati))
        rarita = rarita_catalogo[gruppo, nome]
        if richiesta.rarita and _rarita_cardmarket(richiesta.rarita) not in rarita:
            continue
        if len(rarita) > 1:
            rarita_incerta.add(chiave)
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
        stampe[chiave] = gruppo, nome

    esito = dict.fromkeys(chiavi, ("", "", ""))
    sigillati = {}
    if None in abbinate.values():
        try:
            sigillati = _espansioni_sigillate(sessione, cache, espansioni)
        except (OSError, ValueError, KeyError, TypeError) as errore:
            print(f"Catalogo dei sigillati Cardmarket non disponibile · {type(errore).__name__}")
            sigillati = None
    ids_per_carta = {}
    for chiave, (gruppo, nome) in stampe.items():
        espansione = abbinate[gruppo]
        if espansione is None:
            if sigillati is None:
                esito[chiave] = None, None, None
                continue
            espansione = _espansione_per_prefisso(chiave, gruppo, sigillati)
        riferimenti = prodotti.get((espansione, nome), ())
        if riferimenti:
            ids_per_carta[chiave] = riferimenti

    if not ids_per_carta:
        return esito
    listino = _feed(sessione, cache, GUIDA, "priceGuides")
    ids = {id_ for riferimenti in ids_per_carta.values() for id_ in riferimenti}
    prezzi = {riga["idProduct"]: (_prezzo(riga, "low"), _prezzo(riga, "avg"))
              for riga in listino if riga["idProduct"] in ids}
    for chiave, riferimenti in ids_per_carta.items():
        stima = len(riferimenti) > 1 or chiave in rarita_incerta
        prodotto = min(riferimenti, key=lambda id_: _criterio_stima(id_, prezzi)) if stima else riferimenti[0]
        low, avg = prezzi.get(prodotto, (None, None))
        if stima and low is None and avg is None:
            continue
        esito[chiave] = (
            testo_cella(low, COLONNA_CARDMARKET_LOW),
            testo_cella(avg, COLONNA_CARDMARKET_AVG),
            f"{LINK_PRODOTTO}{prodotto}" + (SUFFISSO_STIMA_CARDMARKET if stima else ""),
        )
    return esito
