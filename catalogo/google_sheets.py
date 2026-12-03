"""Accesso alla scheda Carte tramite l'API di Google Sheets."""

import os
from pathlib import Path
from urllib.parse import quote

from archivio.file_locali import DATI

from .schema import (
    COLONNA_CARDMARKET, COLONNE, COLONNE_NUMERICHE, COLONNE_VALORE, NUMERO,
    leggi_catalogo, riga_catalogo, testo_cella,
    verifica_uguaglianza,
)


SCHEDA = "'Carte'"
FILE_ID_FOGLIO = DATI / "foglio-id.txt"


def id_foglio_configurato():
    id_foglio = os.environ.get("CATALOGATORE_FOGLIO_ID")
    if id_foglio is None:
        try:
            id_foglio = FILE_ID_FOGLIO.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            id_foglio = ""
    id_foglio = id_foglio.strip()
    if not id_foglio:
        raise ValueError("Salva l’ID in dati/foglio-id.txt o imposta CATALOGATORE_FOGLIO_ID.")
    return id_foglio


def colonna_a1(numero):
    lettere = ""
    while numero:
        numero, resto = divmod(numero - 1, 26)
        lettere = chr(ord("A") + resto) + lettere
    return lettere


def valore_google(valore, colonna):
    if colonna in COLONNE_NUMERICHE and NUMERO.fullmatch(valore):
        numero = float(valore)
        if testo_cella(numero, colonna) == valore:
            return numero
    return valore


class CatalogoGoogle:
    def __init__(self, sessione, id_foglio):
        self.sessione = sessione
        self.id_foglio = id_foglio
        self.base = f"https://sheets.googleapis.com/v4/spreadsheets/{quote(id_foglio, safe='')}"
        self.griglia = None

    @classmethod
    def da_ambiente(cls):
        import google.auth
        from google.auth.exceptions import DefaultCredentialsError
        from google.auth.transport.requests import AuthorizedSession

        id_foglio = id_foglio_configurato()
        ambiti = ["https://www.googleapis.com/auth/spreadsheets"]
        configurazione_esplicita = "GOOGLE_APPLICATION_CREDENTIALS" in os.environ
        appdata = os.environ.get("LOCALAPPDATA")
        file_locale = Path(appdata or "%LOCALAPPDATA%") / "CatalogatoreYuGiOh" / "google-sheets.json"
        if not configurazione_esplicita and appdata and file_locale.is_file():
            credenziali, _ = google.auth.load_credentials_from_file(str(file_locale), scopes=ambiti)
        else:
            try:
                credenziali, _ = google.auth.default(scopes=ambiti)
            except DefaultCredentialsError as errore:
                if configurazione_esplicita:
                    raise
                raise DefaultCredentialsError(
                    f"Credenziali Google non disponibili. Salva il JSON in {file_locale} "
                    "oppure imposta GOOGLE_APPLICATION_CREDENTIALS con il percorso del file."
                ) from errore
        return cls(AuthorizedSession(credenziali), id_foglio)

    def _url_valori(self, intervallo):
        return self.base + "/values/" + quote(intervallo, safe="")

    def _valori(self, intervallo):
        risposta = self.sessione.get(
            self._url_valori(intervallo), params={"valueRenderOption": "UNFORMATTED_VALUE"}, timeout=15,
        )
        risposta.raise_for_status()
        return risposta.json().get("values", [])

    def leggi(self):
        righe = self._valori(SCHEDA)
        if not righe:
            return (), {}
        return tuple(righe[0]), leggi_catalogo(righe, "Google Sheets")

    def verifica_intestazioni(self):
        leggi_catalogo(self._valori(f"{SCHEDA}!1:1"), "Google Sheets")

    def aggiungi_cardmarket(self):
        self._carica_griglia()
        foglio = self.griglia["sheetId"]
        indice = COLONNE.index(COLONNA_CARDMARKET)
        risposta = self.sessione.post(self.base + ":batchUpdate", timeout=15, json={"requests": [
            {"insertDimension": {
                "range": {"sheetId": foglio, "dimension": "COLUMNS",
                          "startIndex": indice, "endIndex": indice + 1},
                "inheritFromBefore": True,
            }},
            {"updateCells": {
                "start": {"sheetId": foglio, "rowIndex": 0, "columnIndex": indice},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": COLONNA_CARDMARKET}}]}],
                "fields": "userEnteredValue",
            }},
            self._richiesta_larghezze(),
        ]})
        risposta.raise_for_status()
        self.griglia = None

    def _carica_griglia(self):
        if self.griglia is None:
            risposta = self.sessione.get(
                self.base,
                params={"ranges": SCHEDA, "fields": "sheets(properties(sheetId,gridProperties))"},
                timeout=15,
            )
            risposta.raise_for_status()
            self.griglia = risposta.json()["sheets"][0]["properties"]

    def _riserva(self, ultima_riga):
        self._carica_griglia()
        dimensioni = self.griglia["gridProperties"]
        modifiche = {}
        if dimensioni["columnCount"] < len(COLONNE):
            modifiche["columnCount"] = len(COLONNE)
        if dimensioni["rowCount"] < ultima_riga:
            modifiche["rowCount"] = ultima_riga + 99
        if modifiche:
            risposta = self.sessione.post(
                self.base + ":batchUpdate",
                json={"requests": [{"updateSheetProperties": {
                    "properties": {"sheetId": self.griglia["sheetId"], "gridProperties": modifiche},
                    "fields": ",".join("gridProperties." + chiave for chiave in modifiche),
                }}]},
                timeout=15,
            )
            risposta.raise_for_status()
            dimensioni.update(modifiche)

    def _intervallo(self, prima, ultima):
        return f"{SCHEDA}!A{prima}:{colonna_a1(len(COLONNE))}{ultima}"

    def _mantieni_altezze(self, prima, ultima):
        risposta = self.sessione.get(
            self.base,
            params={"ranges": f"{SCHEDA}!A{prima}:A{ultima}",
                    "fields": "sheets(data(startRow,rowMetadata(pixelSize)))"},
            timeout=15,
        )
        risposta.raise_for_status()
        dati = risposta.json()["sheets"][0]["data"][0]
        metadati = dati.get("rowMetadata", [])
        if dati.get("startRow", 0) != prima - 1 or len(metadati) != ultima - prima + 1:
            raise RuntimeError("Google Sheets non ha restituito l’altezza di tutte le righe da scrivere.")
        richieste = [
            {"updateDimensionProperties": {
                "range": {"sheetId": self.griglia["sheetId"], "dimension": "ROWS",
                          "startIndex": indice, "endIndex": indice + 1},
                "properties": {"pixelSize": riga["pixelSize"]},
                "fields": "pixelSize",
            }}
            for indice, riga in enumerate(metadati, prima - 1)
        ]
        risposta = self.sessione.post(
            self.base + ":batchUpdate", json={"requests": richieste}, timeout=15,
        )
        risposta.raise_for_status()

    def _richiesta_larghezze(self):
        return {"autoResizeDimensions": {"dimensions": {
            "sheetId": self.griglia["sheetId"], "dimension": "COLUMNS",
            "startIndex": 0, "endIndex": len(COLONNE),
        }}}

    def _adatta_larghezze(self):
        risposta = self.sessione.post(
            self.base + ":batchUpdate", json={"requests": [self._richiesta_larghezze()]}, timeout=15,
        )
        risposta.raise_for_status()

    def scrivi(self, prima, righe):
        ultima = prima + len(righe) - 1
        self._riserva(ultima)
        valori = [[valore_google(valore, colonna) for colonna, valore in zip(COLONNE, riga)] for riga in righe]
        # Fissa le altezze prima che i nuovi valori possano far crescere le righe.
        self._mantieni_altezze(prima, ultima)
        risposta = self.sessione.put(
            self._url_valori(self._intervallo(prima, ultima)),
            params={"valueInputOption": "RAW", "includeValuesInResponse": "true",
                    "responseValueRenderOption": "UNFORMATTED_VALUE"},
            json={"values": valori}, timeout=15,
        )
        risposta.raise_for_status()
        esito = risposta.json()
        confermate = esito.get("updatedData", {}).get("values", [])
        da_normalizzare = 1 if prima == 1 else 0
        confermate = confermate[:da_normalizzare] + [riga_catalogo(riga) for riga in confermate[da_normalizzare:]]
        if esito.get("updatedRows") != len(righe) or confermate != righe:
            raise RuntimeError("Google Sheets non ha confermato tutti i valori inviati.")
        self._adatta_larghezze()

    def registra(self, numero, riga):
        self._riserva(numero)
        presenti = self._valori(self._intervallo(numero, numero))
        if not presenti:
            self.scrivi(numero, [riga])
        else:
            presente = riga_catalogo(presenti[0])
            if presente[0] != riga[0]:
                raise ValueError(f"Google Sheets, riga {numero} occupata. Usa --sincronizza.")
            verifica_uguaglianza(riga, presente, ignora=COLONNE_VALORE)
            self._adatta_larghezze()

    def completa(self, numero, aggiornamenti):
        self._riserva(numero)
        self._mantieni_altezze(numero, numero)
        dati = [{"range": f"{SCHEDA}!{colonna_a1(colonna)}{numero}", "values": [[valore]]}
                for colonna, valore in aggiornamenti.items()]
        risposta = self.sessione.post(self.base + "/values:batchUpdate", timeout=15,
                                     json={"valueInputOption": "RAW", "data": dati})
        risposta.raise_for_status()
        if risposta.json().get("totalUpdatedCells") != len(aggiornamenti):
            raise RuntimeError("Google Sheets non ha confermato tutti i campi inviati.")
        self._adatta_larghezze()

    def azzera(self, ultima_riga):
        self._riserva(ultima_riga)
        self._mantieni_altezze(1, ultima_riga)
        rettangolo = {"sheetId": self.griglia["sheetId"], "startRowIndex": 0, "endRowIndex": ultima_riga,
                      "startColumnIndex": 0, "endColumnIndex": self.griglia["gridProperties"]["columnCount"]}
        intestazioni = [{"userEnteredValue": {"stringValue": colonna}} for colonna in COLONNE]
        risposta = self.sessione.post(
            self.base + ":batchUpdate",
            json={"requests": [{"updateCells": {"range": rettangolo, "rows": [{"values": intestazioni}],
                                               "fields": "userEnteredValue"}},
                               self._richiesta_larghezze()]},
            timeout=15,
        )
        risposta.raise_for_status()
        if self._valori(SCHEDA) != [list(COLONNE)]:
            raise RuntimeError("Google Sheets non ha confermato l’azzeramento.")

    def elimina_righe(self, numeri):
        numeri = sorted(set(numeri))
        if not numeri:
            return
        if numeri[0] < 2:
            raise ValueError("La riga delle intestazioni va conservata.")
        self._carica_griglia()
        intervalli = []
        for numero in reversed(numeri):
            indice = numero - 1
            if intervalli and indice + 1 == intervalli[-1]["startIndex"]:
                intervalli[-1]["startIndex"] = indice
            else:
                intervalli.append({"sheetId": self.griglia["sheetId"], "dimension": "ROWS",
                                    "startIndex": indice, "endIndex": indice + 1})
        risposta = self.sessione.post(self.base + ":batchUpdate", timeout=60, json={
            "requests": [{"deleteDimension": {"range": intervallo}} for intervallo in intervalli]
            + [self._richiesta_larghezze()],
        })
        risposta.raise_for_status()
        self.griglia = None

    def scrivi_valori(self, aggiornamenti):
        prima, ultima = min(aggiornamenti), max(aggiornamenti)
        self._riserva(ultima)
        self._mantieni_altezze(prima, ultima)
        inizio, fine = (colonna_a1(COLONNE.index(colonna) + 1)
                        for colonna in (COLONNE_VALORE[0], COLONNE_VALORE[-1]))
        dati = [{"range": f"{SCHEDA}!{inizio}{numero}:{fine}{numero}",
                 "values": [[None if valore is None else valore_google(valore, colonna)
                             for valore, colonna in zip(valori, COLONNE_VALORE, strict=True)]]}
                for numero, valori in aggiornamenti.items()]
        risposta = self.sessione.post(self.base + "/values:batchUpdate",
                                     json={"valueInputOption": "RAW", "data": dati}, timeout=15)
        risposta.raise_for_status()
        if len(risposta.json().get("responses", [])) != len(aggiornamenti):
            raise RuntimeError("Google Sheets non ha confermato tutti i prezzi.")
        self._adatta_larghezze()
