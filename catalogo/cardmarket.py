"""Prezzi Cardmarket e link alle offerte nella lingua della carta."""

from collections import Counter, defaultdict
from decimal import Decimal
from html.parser import HTMLParser
import json
import re
from time import time
from unicodedata import normalize
from urllib.parse import urlencode, urlsplit

from archivio.file_locali import DATI, scrivi_atomico

from .schema import COLONNA_CARDMARKET, chiave_set, testo_cella
from .stampe_prezzi import CATALOGO_EN, Stampa, equivalenti_inglesi, leggi_carte


FEED = "https://downloads.s3.cardmarket.com/productCatalog"
SINGOLE = "https://www.cardmarket.com/en/YuGiOh/Products/Singles"
LINGUE = {
    "EN": (1, "English"), "FR": (2, "French"), "DE": (3, "German"), "ES": (4, "Spanish"), "IT": (5, "Italian"),
    "SC": (6, "Simplified Chinese"), "JP": (7, "Japanese"), "PT": (8, "Portuguese"), "RU": (9, "Russian"),
    "KR": (10, "Korean"), "TC": (11, "Traditional Chinese"),
}


def _slug(testo):
    ascii_ = normalize("NFKD", testo).encode("ascii", errors="ignore").decode()
    return re.sub(r"[\s-]+", "-", re.sub(r"[^A-Za-z0-9\s-]", "", ascii_)).strip("-")


def _link(nome_set, nome, lingua):
    url = f"{SINGOLE}/{_slug(nome_set)}/{_slug(nome)}"
    return f"{url}?{urlencode({'language': LINGUE[lingua][0]})}" if lingua in LINGUE else url


class _Offerte(HTMLParser):
    def __init__(self, lingua):
        super().__init__()
        self.lingua = lingua.casefold()
        self.profondita = 0
        self.riga = self.prezzo = None
        self.in_lingua = False
        self.testo = []
        self.prezzi = []

    def handle_starttag(self, tag, attributi):
        attributi = dict(attributi)
        classi = (attributi.get("class") or "").split()
        if tag == "div":
            self.profondita += 1
            if "article-row" in classi:
                self.riga = self.profondita
                self.in_lingua = False
                self.testo = []
            elif self.riga is not None and "price-container" in classi:
                self.prezzo = self.profondita
        if self.riga is not None and "icon" in classi:
            self.in_lingua |= any((attributi.get(campo) or "").strip().casefold() == self.lingua
                                  for campo in ("aria-label", "title", "data-original-title", "data-bs-original-title"))

    def handle_data(self, dati):
        if self.prezzo is not None:
            self.testo.append(dati)

    def handle_endtag(self, tag):
        if tag != "div":
            return
        if self.profondita == self.prezzo:
            self.prezzo = None
        if self.profondita == self.riga:
            if self.in_lingua:
                for valore in re.findall(r"(?<![\d.])(\d+(?:\.\d{3})*,\d{2})\s*€", "".join(self.testo)):
                    prezzo = Decimal(valore.replace(".", "").replace(",", "."))
                    if prezzo > 0:
                        self.prezzi.append(prezzo)
            self.riga = None
        self.profondita -= 1


def _prezzo_in_lingua(sessione, link, lingua):
    risposta = sessione.get(link, timeout=(4, 8))
    risposta.raise_for_status()
    if urlsplit(risposta.url).netloc != "www.cardmarket.com":
        return None
    offerte = _Offerte(LINGUE[lingua][1])
    offerte.feed(risposta.text)
    offerte.close()
    return min(offerte.prezzi, default=None)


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


def quotazioni_euro(sessione, chiavi, *, catalogo=CATALOGO_EN, cache=DATI / "prezzi_cardmarket",
                   inglesi=None, equivalenti=None):
    carte = leggi_carte(catalogo) if inglesi is None else inglesi
    if equivalenti is None:
        equivalenti = equivalenti_inglesi(chiavi, carte, leggi_carte(catalogo.with_name("cardinfo-it.json")))
    codici, liste_set, rarita_catalogo = defaultdict(set), defaultdict(set), defaultdict(set)
    richiesti = {stampa.codice for stampa in equivalenti.values()}
    if not richiesti:
        return {chiave: (None, None) if Stampa(*chiave).lingua else ("", "") for chiave in chiavi}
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
    ids_per_carta, collegamenti = {}, {}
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
            collegamenti[chiave] = (equivalente.set, equivalente.nome)
        if riferimenti and (len(riferimenti) == 1 or not (richiesta.lingua or richiesta.rarita)):
            ids_per_carta[chiave] = riferimenti

    esito = {}
    offerte_sospese = False
    prezzi_filtrati = {}
    for chiave in chiavi:
        richiesta = Stampa(*chiave)
        if not richiesta.lingua:
            esito[chiave] = "", ""
            continue
        prodotto = collegamenti.get(chiave)
        esito[chiave] = (None, _link(*prodotto, richiesta.lingua)) if prodotto else (None, None)
        if not prodotto:
            continue
        for lingua in dict.fromkeys((richiesta.lingua, "EN")):
            if lingua not in LINGUE:
                continue
            link = _link(*prodotto, lingua)
            if link not in prezzi_filtrati and not offerte_sospese:
                try:
                    prezzi_filtrati[link] = _prezzo_in_lingua(sessione, link, lingua)
                except OSError as errore:
                    risposta = getattr(errore, "response", None)
                    if risposta is None or risposta.status_code in {401, 403, 429, 503}:
                        offerte_sospese = True
                    print(f"Offerte Cardmarket non disponibili · {lingua} · {type(errore).__name__}")
            prezzo = prezzi_filtrati.get(link)
            if prezzo is not None:
                esito[chiave] = testo_cella(prezzo, COLONNA_CARDMARKET), link
                break

    da_listino = {chiave: riferimenti for chiave, riferimenti in ids_per_carta.items() if not esito[chiave][0]}
    if not da_listino:
        return esito
    try:
        listino = _feed(sessione, cache, "priceGuide/price_guide_3.json", "priceGuides")
    except (OSError, ValueError, KeyError, TypeError) as errore:
        print(f"Listino Cardmarket non disponibile · {type(errore).__name__}")
        return {chiave: (None, link or None) if chiave in da_listino else (prezzo, link)
                for chiave, (prezzo, link) in esito.items()}
    ids = {id_ for riferimenti in da_listino.values() for id_ in riferimenti}
    prezzi = {}
    for quotazione in listino:
        id_ = quotazione["idProduct"]
        if id_ not in ids:
            continue
        for campo in ("low", "low-foil"):
            if isinstance(quotazione.get(campo), (float, int)):
                prezzo = Decimal(str(quotazione[campo]))
                if prezzo.is_finite() and prezzo > 0:
                    prezzi[id_, campo] = prezzo
    for chiave, riferimenti in da_listino.items():
        richiesta = Stampa(*chiave)
        campi = ("low",) if richiesta.rarita else ("low", "low-foil")
        minimo = min(((prezzi[id_, campo], id_) for id_ in riferimenti
                      for campo in campi if (id_, campo) in prezzi), default=None)
        if minimo is not None:
            prezzo, prodotto = minimo
            nome = collegamenti.get(chiave)
            # Il listino base non espone la lingua delle offerte.
            link = _link(*nome, "") if nome else f"https://www.cardmarket.com/en/YuGiOh/Products?idProduct={prodotto}"
            esito[chiave] = (testo_cella(prezzo, COLONNA_CARDMARKET), link)
    return esito
