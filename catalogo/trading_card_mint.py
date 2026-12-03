"""Prezzi a disponibilità immediata dalla Store API di Trading Card Mint."""

from decimal import Decimal
import re
from urllib.parse import urlsplit

import requests


STORE = "https://www.tradingcardmint.com"
PRODOTTI = STORE + "/wp-json/wc/store/v1/products"


class TradingCardMint:
    def __init__(self, sessione):
        self.sessione = sessione
        self.sospeso = False

    def offerte_usd(self, codice):
        if self.sospeso:
            return None
        try:
            try:
                return offerte_usd(self.sessione, codice)
            except (TimeoutError, ConnectionError, requests.Timeout, requests.ConnectionError):
                return offerte_usd(self.sessione, codice)
        except (OSError, ValueError, KeyError) as errore:
            self.sospeso = True
            risposta = getattr(errore, "response", None)
            dettaglio = type(errore).__name__ if risposta is None else f"HTTP {risposta.status_code}"
            print(f"Trading Card Mint non disponibile per questo aggiornamento · {codice} · {dettaglio}")
            return None


def offerte_usd(sessione, codice):
    codice = codice.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]+-[A-Z0-9]+", codice):
        return []
    risposta = sessione.get(
        PRODOTTI, params={"search": codice, "per_page": 100},
        headers={"User-Agent": "Catalogatore-YuGiOh/1.0"}, timeout=(5, 10),
    )
    risposta.raise_for_status()
    prodotti = risposta.json()
    if not isinstance(prodotti, list):
        raise ValueError("Trading Card Mint non ha restituito un elenco di prodotti.")

    offerte = []
    for prodotto in prodotti:
        sku = str(prodotto.get("sku") or "").strip().upper()
        if ((sku != codice and not sku.startswith(codice + "-"))
                or not prodotto.get("is_in_stock") or not prodotto.get("is_purchasable")):
            continue
        prezzi = prodotto.get("prices") or {}
        valore = str(prezzi.get("price", ""))
        link = prodotto.get("permalink", "")
        url = urlsplit(link)
        if (prezzi.get("currency_code") == "USD" and prezzi.get("currency_minor_unit") == 2
                and re.fullmatch(r"[0-9]+", valore) and int(valore) > 0
                and url.scheme == "https" and url.netloc == "www.tradingcardmint.com"
                and url.path.startswith("/product/")):
            offerte.append((Decimal(valore).scaleb(-2), link))
    return offerte
