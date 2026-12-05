"""Prezzi TCGplayer delle singole stampe, dal feed giornaliero TCGCSV."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import re
from time import sleep

from archivio.file_locali import DATI, scrivi_atomico

from .schema import chiave_set


FEED = "https://tcgcsv.com/tcgplayer/2"


class TCGPlayer:
    def __init__(self, sessione, cache=DATI / "prezzi_tcgplayer"):
        self.sessione = sessione
        self.cache = cache
        self.giorno = (datetime.now(timezone.utc) - timedelta(hours=20)).date().isoformat()
        self.dati = {}

    def _dati_feed(self, percorso):
        if percorso not in self.dati:
            file = self.cache / (percorso.replace("/", "-") + ".json")
            try:
                locale = json.loads(file.read_bytes())
            except (FileNotFoundError, ValueError):
                locale = {}
            if (not isinstance(locale, dict) or locale.get("giorno") != self.giorno
                    or not isinstance(locale.get("results"), list)):
                sleep(.15)
                risposta = self.sessione.get(
                    f"{FEED}/{percorso}", headers={"User-Agent": "Catalogatore-YuGiOh/1.0"}, timeout=10,
                )
                risposta.raise_for_status()
                dati = risposta.json()
                if not dati.get("success") or not isinstance(dati.get("results"), list):
                    raise ValueError(f"Feed TCGplayer incompleto per {percorso}.")
                locale = {"giorno": self.giorno, "results": dati["results"]}
                scrivi_atomico(file, lambda aperto: aperto.write(json.dumps(locale).encode("utf-8")))
            self.dati[percorso] = locale["results"]
        return self.dati[percorso]

    def offerte_usd(self, codice, nome_set="", rarita="", *, nome_carta=""):
        codice = codice.strip().upper()
        if not re.fullmatch(r"[A-Z0-9]+-[A-Z0-9]+", codice):
            return []
        prefisso = codice.split("-", 1)[0]
        nome = chiave_set(nome_set)
        nome_carta = chiave_set(nome_carta)
        rarita = chiave_set(rarita)
        offerte = []
        gruppi = self._dati_feed("groups")
        selezionati = [gruppo for gruppo in gruppi if nome and chiave_set(gruppo["name"]) == nome]
        for gruppo in selezionati or [g for g in gruppi if str(g.get("abbreviation")).upper() == prefisso]:
            id_gruppo = int(gruppo["groupId"])
            prodotti = {
                prodotto["productId"] for prodotto in self._dati_feed(f"{id_gruppo}/products")
                if (not nome_carta or nome_carta in {chiave_set(prodotto.get("name") or ""),
                                                     chiave_set(prodotto.get("cleanName") or "")})
                and any(campo.get("name") == "Number" and str(campo.get("value")).strip().upper() == codice
                       for campo in prodotto.get("extendedData") or [])
                and (not rarita or any(campo.get("name") == "Rarity" and chiave_set(str(campo.get("value"))) == rarita
                                      for campo in prodotto.get("extendedData") or []))
            }
            if not prodotti:
                continue
            for quotazione in self._dati_feed(f"{id_gruppo}/prices"):
                id_prodotto = quotazione["productId"]
                if id_prodotto not in prodotti:
                    continue
                try:
                    prezzo = Decimal(str(quotazione.get("lowPrice")))
                except InvalidOperation:
                    continue
                if prezzo.is_finite() and prezzo > 0:
                    offerte.append((prezzo, f"https://www.tcgplayer.com/product/{id_prodotto}"))
        return offerte
