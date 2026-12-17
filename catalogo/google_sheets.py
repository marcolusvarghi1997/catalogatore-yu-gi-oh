"""Accesso alla scheda Carte tramite l'API di Google Sheets."""

from functools import wraps
import os
from pathlib import Path
import sys
from urllib.parse import quote

import requests

from archivio.file_locali import DATI

from .schema import (
    CODICE_CARTA, COLONNA_CARDMARKET_LOW, COLONNA_TCGPLAYER, COLONNE, COLONNE_NUMERICHE, COLONNE_PREZZO, COLONNE_VALORE,
    COLONNE_SENZA_USCITA, DA_RIGUARDARE, ESCLUSA, ESITO, SENZA_PASSCODE,
    LINK_CARDMARKET, LINK_TCGPLAYER,
    I_STATO_COPIA, NUMERO, RINOMINA_COLONNE, SUFFISSO_STIMA_CARDMARKET, VECCHIO_CARDMARKET, VECCHIO_LINK, VECCHIO_PREZZO,
    codice_carta_testo, leggi_catalogo, riga_catalogo, testo_cella,
    verifica_uguaglianza,
)


SCHEDA = "'Carte'"
SCHEDA_COREANE = "Carte coreane"
INTESTAZIONI_COREANE = ("Nome in italiano", *COLONNE)
ETICHETTA_STATISTICHE = "Scansioni"
FILE_ID_FOGLIO = DATI / "foglio-id.txt"
LARGHEZZE_EDITABILI = (280, 170, 160, 170)


def errore_sheets_temporaneo(errore):
    return isinstance(errore, (requests.Timeout, requests.ConnectionError, TimeoutError)) or (
        isinstance(errore, requests.HTTPError) and errore.response is not None
        and (errore.response.status_code == 429 or 500 <= errore.response.status_code < 600)
    )


def _formattazione_facoltativa(operazione):
    @wraps(operazione)
    def esegui(*args, **kwargs):
        try:
            return operazione(*args, **kwargs)
        except (requests.RequestException, TimeoutError) as errore:
            if not errore_sheets_temporaneo(errore):
                raise
            print(f"Google Sheets · formattazione saltata ({operazione.__name__}) · {type(errore).__name__}",
                  file=sys.stderr, flush=True)

    return esegui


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


COLONNA_ESITO_A1 = colonna_a1(COLONNE.index(ESITO) + 1)
TIPO = colonna_a1(COLONNE.index("Tipo") + 1)
COLONNA_COPIA_A1 = colonna_a1(I_STATO_COPIA + 1)
I_CODICE_CARTA = COLONNE.index(CODICE_CARTA)
FORMATO_CODICE_CARTA = {"numberFormat": {"type": "TEXT", "pattern": "@"}}
COPIE_ATTIVE = f'({COLONNA_COPIA_A1}3:{COLONNA_COPIA_A1}<>"{ESCLUSA}")'
INDICI_PREZZO = tuple(COLONNE.index(colonna) for colonna in COLONNE_PREZZO)
I_LINK_TCG = COLONNE.index(LINK_TCGPLAYER)
I_LINK_CM = COLONNE.index(LINK_CARDMARKET)
COLORI_TOTALI = (
    {"red": .83, "green": .92, "blue": .99},
    {"red": 1, "green": .96, "blue": .77},
    {"red": .85, "green": .95, "blue": .83},
)
STATISTICHE = (
    ETICHETTA_STATISTICHE, f'=SUMPRODUCT((A3:A<>"")*{COPIE_ATTIVE})', "", "Carte riconosciute",
    f'=SUMPRODUCT((A3:A<>"")*(B3:B<>"")*(C3:C<>"")*'
    f'(((D3:D<>"")+({COLONNA_ESITO_A1}3:{COLONNA_ESITO_A1}="{SENZA_PASSCODE}")*'
    f'(({TIPO}3:{TIPO}="Token")+({TIPO}3:{TIPO}="Skill Card")))>0)*'
    f'({COLONNA_ESITO_A1}3:{COLONNA_ESITO_A1}<>"{DA_RIGUARDARE}")*{COPIE_ATTIVE})',
    "Valore Stimato Collezione (TCG - Low,CM - Avg,CM)",
) + tuple(
    f'=SUMPRODUCT(N({lettera}3:{lettera})*{COPIE_ATTIVE})'
    for lettera in (colonna_a1(indice + 1) for indice in INDICI_PREZZO)
)


def valore_google(valore, colonna):
    if colonna == CODICE_CARTA:
        return codice_carta_testo(valore)
    if colonna in COLONNE_NUMERICHE and NUMERO.fullmatch(valore):
        numero = float(valore)
        if testo_cella(numero, colonna) == valore:
            return numero
    return valore


def formato_testo_codici(foglio, prima_riga=2):
    return {"repeatCell": {
        "range": {"sheetId": foglio, "startRowIndex": prima_riga, "startColumnIndex": I_CODICE_CARTA,
                  "endColumnIndex": I_CODICE_CARTA + 1},
        "cell": {"userEnteredFormat": FORMATO_CODICE_CARTA},
        "fields": "userEnteredFormat.numberFormat",
    }}


class CatalogoGoogle:
    def __init__(self, sessione, id_foglio):
        self.sessione = sessione
        self.id_foglio = id_foglio
        self.base = f"https://sheets.googleapis.com/v4/spreadsheets/{quote(id_foglio, safe='')}"
        self.griglia = None
        self.preambolo = 0
        self.statistiche_valide = False
        self.celle_migrazione = []
        self.righe_scheda_coreane = 0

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

    def _valori(self, intervallo, *, modo="UNFORMATTED_VALUE"):
        risposta = self.sessione.get(
            self._url_valori(intervallo), params={"valueRenderOption": modo}, timeout=15,
        )
        risposta.raise_for_status()
        return risposta.json().get("values", [])

    def totale_riconosciute(self):
        righe = self._valori(f"{SCHEDA}!E1")
        valore = righe[0][0] if righe and righe[0] else None
        if type(valore) is not int or valore < 0:
            raise RuntimeError("Google Sheets non ha restituito il totale delle carte riconosciute.")
        return valore

    def prepara_coreane(self, numero_carte):
        if self.righe_scheda_coreane > numero_carte:
            return
        risposta = self.sessione.get(self.base, timeout=15, params={"fields": (
            "properties(locale),sheets(properties(title,sheetId,gridProperties(rowCount,columnCount)))"
        )})
        risposta.raise_for_status()
        documento = risposta.json()
        scheda = next((s["properties"] for s in documento["sheets"]
                       if s["properties"]["title"] == SCHEDA_COREANE), None)
        colonne = len(INTESTAZIONI_COREANE)
        righe = numero_carte + 100
        intervallo = f"'{SCHEDA_COREANE}'!1:2"
        if scheda is None:
            risposta = self.sessione.post(self.base + ":batchUpdate", timeout=15, json={"requests": [
                {"addSheet": {"properties": {"title": SCHEDA_COREANE, "gridProperties": {
                    "rowCount": righe, "columnCount": colonne, "frozenRowCount": 1,
                }}}},
            ]})
            risposta.raise_for_status()
            scheda = risposta.json()["replies"][0]["addSheet"]["properties"]
            attuali = []
        else:
            attuali = self._valori(intervallo, modo="FORMULA")
            if attuali and tuple(attuali[0]) not in (INTESTAZIONI_COREANE, ("Nome in italiano", *COLONNE_SENZA_USCITA)):
                raise ValueError(f"La scheda {SCHEDA_COREANE} contiene intestazioni diverse da quelle del catalogatore.")
        foglio = scheda["sheetId"]
        griglia = scheda["gridProperties"]
        modifiche = {}
        if griglia["rowCount"] <= numero_carte:
            modifiche["rowCount"] = righe
        if griglia["columnCount"] < colonne:
            modifiche["columnCount"] = colonne

        locale = documento.get("properties", {}).get("locale", "en_US").split("_")[0]
        separatore = ";" if locale in {"it", "de", "es", "fr", "pt", "ru"} else ","
        nome_it = colonna_a1(COLONNE.index("Nome catalogo IT") + 1)
        lingua = colonna_a1(COLONNE.index("Lingua") + 1)
        ultima = colonna_a1(len(COLONNE))
        formula = (f'=IFNA(FILTER(HSTACK({SCHEDA}!{nome_it}3:{nome_it}{separatore}{SCHEDA}!A3:{ultima})'
                   f'{separatore}(REGEXMATCH(UPPER({SCHEDA}!{lingua}3:{lingua}){separatore}"^(KR|KO)$")'
                   f'+REGEXMATCH(UPPER({SCHEDA}!C3:C){separatore}"-K(R|O)?[A-Z]{{0,2}}[0-9]+$"))>0){separatore}"")')
        richieste = []
        if modifiche:
            richieste.append({"updateSheetProperties": {
                "properties": {"sheetId": foglio, "gridProperties": modifiche},
                "fields": ",".join("gridProperties." + chiave for chiave in modifiche),
            }})
        if len(attuali) < 2 or tuple(attuali[0]) != INTESTAZIONI_COREANE or attuali[1][:1] != [formula]:
            richieste.append({"updateCells": {
                "start": {"sheetId": foglio, "rowIndex": 0, "columnIndex": 0},
                "rows": [
                    {"values": [{"userEnteredValue": {"stringValue": colonna}} for colonna in INTESTAZIONI_COREANE]},
                    {"values": [{"userEnteredValue": {"formulaValue": formula}}]},
                ],
                "fields": "userEnteredValue",
            }})
        if richieste:
            risposta = self.sessione.post(self.base + ":batchUpdate", timeout=15, json={"requests": richieste})
            risposta.raise_for_status()
        self.righe_scheda_coreane = modifiche.get("rowCount", griglia["rowCount"])

    def leggi(self):
        righe = self._valori(SCHEDA)
        self.preambolo = int(bool(righe and righe[0] and righe[0][0] == ETICHETTA_STATISTICHE))
        self.statistiche_valide = bool(self.preambolo and len(righe[0]) >= len(STATISTICHE) and all(
            type(valore) in (int, float) if atteso.startswith("=") else valore == atteso
            for valore, atteso in zip(righe[0], STATISTICHE)
        ))
        righe = righe[self.preambolo:]
        self.celle_migrazione = []
        if not righe:
            return (), {}
        intestazioni = tuple(righe[0])
        catalogo = leggi_catalogo(righe, "Google Sheets")
        colonna_codice = CODICE_CARTA if CODICE_CARTA in intestazioni else "Passcode"
        codici_da_verificare = {}
        for numero, (valori, riga) in enumerate(zip(righe[1:], catalogo.values(), strict=True), 2):
            originali = dict(zip(intestazioni, valori))
            originale, codice = originali.get(colonna_codice), riga[I_CODICE_CARTA]
            if originale != codice and len(codice) == 8 and codice.isascii() and codice.isdecimal():
                codici_da_verificare[numero] = originale, codice
            for vecchio, colonna in ((ESITO, ESITO), (VECCHIO_PREZZO, COLONNA_TCGPLAYER),
                                     (VECCHIO_LINK, LINK_TCGPLAYER)):
                indice = COLONNE.index(colonna)
                prima = testo_cella(originali.get(vecchio), colonna)
                if prima != riga[indice] and (colonna == ESITO or vecchio in originali):
                    self.celle_migrazione.append((numero, indice, riga[indice]))
        if codici_da_verificare:
            # La lettura non formattata restituisce anche il valore calcolato dalle formule.
            colonna = colonna_a1(intestazioni.index(colonna_codice) + 1)
            prima, ultima = min(codici_da_verificare), max(codici_da_verificare)
            valori = self._valori(f"{SCHEDA}!{colonna}{prima + self.preambolo}:{colonna}{ultima + self.preambolo}",
                                  modo="FORMULA")
            for numero, valore in enumerate(valori, prima):
                if valore and numero in codici_da_verificare:
                    originale, codice = codici_da_verificare[numero]
                    if valore[0] == originale:
                        self.celle_migrazione.append((numero, I_CODICE_CARTA, codice))
        return intestazioni, catalogo

    def verifica_intestazioni(self):
        righe = self._valori(f"{SCHEDA}!1:2")
        if righe and righe[0] and righe[0][0] == ETICHETTA_STATISTICHE:
            righe = righe[1:]
        leggi_catalogo(righe[:1], "Google Sheets")

    def migra(self, intestazioni):
        aggiorna_struttura = intestazioni != COLONNE or not self.statistiche_valide
        if not aggiorna_struttura and not self.celle_migrazione:
            return False
        self._riserva(2)
        foglio = self.griglia["sheetId"]
        richieste = self._migrazione_struttura(foglio, intestazioni) if aggiorna_struttura else []
        if aggiorna_struttura or any(indice == I_CODICE_CARTA for _, indice, _ in self.celle_migrazione):
            richieste.append(formato_testo_codici(foglio))
        for numero, indice, valore in self.celle_migrazione:
            cella = {"userEnteredValue": {"stringValue": valore}} if valore else {}
            campi = "userEnteredValue"
            if indice == I_CODICE_CARTA:
                cella["userEnteredFormat"] = FORMATO_CODICE_CARTA
                campi += ",userEnteredFormat.numberFormat"
            richieste.append({"updateCells": {
                "start": {"sheetId": foglio, "rowIndex": numero, "columnIndex": indice},
                "rows": [{"values": [cella]}], "fields": campi,
            }})
        risposta = self.sessione.post(self.base + ":batchUpdate", timeout=15, json={"requests": richieste})
        risposta.raise_for_status()
        self.griglia = None
        self.preambolo = 1
        self.statistiche_valide = True
        self.celle_migrazione = []
        return True

    def _migrazione_struttura(self, foglio, intestazioni):
        ordine = [RINOMINA_COLONNE.get(colonna, colonna) for colonna in intestazioni]
        ordine.extend(colonna for colonna in COLONNE if colonna not in ordine)
        richieste = []
        for destinazione, colonna in enumerate(COLONNE):
            origine = ordine.index(colonna, destinazione)
            if origine == destinazione:
                continue
            richieste.append({"moveDimension": {
                "source": {"sheetId": foglio, "dimension": "COLUMNS",
                           "startIndex": origine, "endIndex": origine + 1},
                "destinationIndex": destinazione,
            }})
            ordine.insert(destinazione, ordine.pop(origine))
        if not self.preambolo and intestazioni:
            richieste.append({"insertDimension": {
                "range": {"sheetId": foglio, "dimension": "ROWS", "startIndex": 0, "endIndex": 1},
            }})
        if VECCHIO_CARDMARKET in intestazioni:
            indice = COLONNE.index(COLONNA_CARDMARKET_LOW)
            richieste.append({"updateCells": {
                "range": {"sheetId": foglio, "startRowIndex": 2,
                          "startColumnIndex": indice, "endColumnIndex": indice + 1},
                "fields": "userEnteredValue",
            }})
        righe = [{"values": [{"userEnteredValue": {
            "formulaValue" if valore.startswith("=") else "stringValue": valore,
        }} if valore else {} for valore in riga]} for riga in (STATISTICHE, COLONNE)]
        richieste.extend([
            {"updateCells": {
                "start": {"sheetId": foglio, "rowIndex": 0, "columnIndex": 0},
                "rows": righe, "fields": "userEnteredValue",
            }},
            {"repeatCell": {"range": {"sheetId": foglio}, "cell": {"userEnteredFormat": {
                "textFormat": {"fontFamily": "Arial", "fontSize": 10},
            }}, "fields": "userEnteredFormat.textFormat(fontFamily,fontSize)"}},
            {"repeatCell": {"range": {"sheetId": foglio, "startColumnIndex": I_LINK_TCG,
                                      "endColumnIndex": I_LINK_CM + 1},
                            "cell": {"userEnteredFormat": {"wrapStrategy": "CLIP"}},
                            "fields": "userEnteredFormat.wrapStrategy"}},
        ])
        for indice, colore in zip(INDICI_PREZZO, COLORI_TOTALI, strict=True):
            richieste.append({"repeatCell": {
                "range": {"sheetId": foglio, "startRowIndex": 0, "endRowIndex": 1,
                          "startColumnIndex": indice, "endColumnIndex": indice + 1},
                "cell": {"userEnteredFormat": {
                    "numberFormat": {"type": "CURRENCY", "pattern": '#,##0.00 "€"'},
                    "backgroundColorStyle": {"rgbColor": colore},
                }},
                "fields": "userEnteredFormat(numberFormat,backgroundColorStyle)",
            }})
        richieste.extend(self._richieste_larghezze(inizializza=not intestazioni))
        return richieste

    @_formattazione_facoltativa
    def evidenzia_revisioni(self):
        risposta = self.sessione.get(
            self.base, params={"ranges": SCHEDA, "fields": (
                "properties(locale),sheets(properties(sheetId,gridProperties(rowCount,frozenColumnCount)),conditionalFormats)"
            )},
            timeout=15,
        )
        risposta.raise_for_status()
        documento = risposta.json()
        scheda = documento["sheets"][0]
        foglio = scheda["properties"]["sheetId"]
        dimensioni = scheda["properties"]["gridProperties"]
        righe = dimensioni["rowCount"]
        regione = {"sheetId": foglio, "startRowIndex": 2, "endColumnIndex": len(COLONNE)}
        nuove, aggiornamenti = [], []
        if dimensioni.get("frozenColumnCount") != 3:
            aggiornamenti.append({"updateSheetProperties": {
                "properties": {"sheetId": foglio, "gridProperties": {"frozenColumnCount": 3}},
                "fields": "gridProperties.frozenColumnCount",
            }})
        regole = [
            (f'=${COLONNA_ESITO_A1}3="{DA_RIGUARDARE}"', regione,
             {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": 0.94, "blue": 0.55}}}),
            (f'=${COLONNA_ESITO_A1}3="Carta capovolta"', regione,
             {"backgroundColorStyle": {"rgbColor": {"red": 0.90, "green": 0.78, "blue": 0.66}},
              "textFormat": {"foregroundColorStyle": {"rgbColor": {"red": 0.22, "green": 0.13, "blue": 0.08}}}}),
        ]
        locale = documento.get("properties", {}).get("locale", "en_US").split("_")[0]
        separatore = ";" if locale in {"it", "de", "es", "fr", "pt", "ru"} else ","
        indice_tcg = COLONNE.index(COLONNA_TCGPLAYER)
        prezzo_tcg, link_tcg = (f'${colonna_a1(indice + 1)}3' for indice in (indice_tcg, I_LINK_TCG))
        formula_manuale = f'=AND(ISNUMBER({prezzo_tcg}){separatore}{link_tcg}="")'
        regione_tcg = regione | {"startColumnIndex": indice_tcg, "endColumnIndex": indice_tcg + 1}
        regole.insert(0, (formula_manuale, regione_tcg,
                         {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": .973, "blue": .839}}}))
        lingua = f'${colonna_a1(COLONNE.index("Lingua") + 1)}3'
        non_inglese = (
            f'IF({lingua}<>""{separatore}UPPER({lingua})<>"EN"{separatore}'
            f'REGEXMATCH(UPPER($C3){separatore}"-(IT|I|FR|DE|ES|PT|JP|KR|RU|SC|TC)[A-Z]{{0,2}}[0-9]+$"))'
        )
        arancione = {"backgroundColorStyle": {"rgbColor": {"red": 1, "green": .945, "blue": .89}}}
        regole.append((f"=AND(ISNUMBER({prezzo_tcg}){separatore}{non_inglese})", regione_tcg, arancione))
        link_cm = colonna_a1(I_LINK_CM + 1)
        formula_stima = f'=RIGHT(${link_cm}3{separatore}{len(SUFFISSO_STIMA_CARDMARKET)})="{SUFFISSO_STIMA_CARDMARKET}"'
        regione_cm = regione | {"startColumnIndex": INDICI_PREZZO[1], "endColumnIndex": I_LINK_TCG}
        lilla = {"backgroundColorStyle": {"rgbColor": {"red": .94, "green": .89, "blue": .98}}}
        regole.append((formula_stima, regione_cm, lilla))

        esistenti, obsolete = [], []
        vecchie_manuali = {f'=AND(ISNUMBER(G3){sep}{link}3="")' for sep in (",", ";") for link in ("I", "J")}
        for indice, regola in enumerate(scheda.get("conditionalFormats", [])):
            valori = regola.get("booleanRule", {}).get("condition", {}).get("values", [])
            formula = (valori[0].get("userEnteredValue") or "") if valori else ""
            if formula in vecchie_manuali or (
                formula.startswith("=AND(ISNUMBER($H3)") and 'language=([2-9]|10|11)(&|$)' in formula
            ):
                obsolete.append({"deleteConditionalFormatRule": {"sheetId": foglio, "index": indice}})
            else:
                esistenti.append(regola)

        indice_nuove = 0
        for formula, destinazione, formato in regole:
            condizione = {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": formula}]}
            regola = {"ranges": [destinazione], "booleanRule": {"condition": condizione, "format": formato}}
            for indice, esistente in enumerate(esistenti):
                intervalli = esistente.get("ranges", [])
                if esistente.get("booleanRule", {}).get("condition") != condizione or len(intervalli) != 1:
                    continue
                intervallo = intervalli[0]
                if {"startColumnIndex": 0} | intervallo | {"endRowIndex": righe} != (
                    {"startColumnIndex": 0} | destinazione | {"endRowIndex": righe}
                ):
                    continue
                if intervallo.get("endRowIndex", righe) < righe:
                    aggiornamenti.append({"updateConditionalFormatRule": {
                        "index": indice, "sheetId": foglio, "rule": regola,
                    }})
                if formula == formula_manuale:
                    indice_nuove = indice + 1
                break
            else:
                nuove.append({"addConditionalFormatRule": {"index": indice_nuove, "rule": regola}})
                if formula == formula_manuale:
                    indice_nuove = 1
        richieste = obsolete[::-1] + aggiornamenti + nuove
        if richieste:
            risposta = self.sessione.post(self.base + ":batchUpdate", timeout=15, json={"requests": richieste})
            risposta.raise_for_status()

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
        ultima_riga += self.preambolo
        self._carica_griglia()
        dimensioni = self.griglia["gridProperties"]
        modifiche = {}
        if dimensioni["columnCount"] < len(COLONNE):
            modifiche["columnCount"] = len(COLONNE)
        if dimensioni["rowCount"] < ultima_riga:
            modifiche["rowCount"] = ultima_riga + 99
        if modifiche:
            foglio = self.griglia["sheetId"]
            richieste = [{"updateSheetProperties": {
                "properties": {"sheetId": foglio, "gridProperties": modifiche},
                "fields": ",".join("gridProperties." + chiave for chiave in modifiche),
            }}]
            if "rowCount" in modifiche:
                richieste.append(formato_testo_codici(foglio, max(2, dimensioni["rowCount"])))
            risposta = self.sessione.post(
                self.base + ":batchUpdate",
                json={"requests": richieste}, timeout=15,
            )
            risposta.raise_for_status()
            dimensioni.update(modifiche)

    def _intervallo(self, prima, ultima):
        return f"{SCHEDA}!A{prima + self.preambolo}:{colonna_a1(len(COLONNE))}{ultima + self.preambolo}"

    @_formattazione_facoltativa
    def _mantieni_altezze(self, prima, ultima):
        prima, ultima = prima + self.preambolo, ultima + self.preambolo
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

    def _richieste_larghezze(self, *, inizializza=False):
        colonne = {"sheetId": self.griglia["sheetId"], "dimension": "COLUMNS"}
        fisse = [(0, 1, 120), (5, 6, 355), (INDICI_PREZZO[0], I_LINK_TCG, 205),
                 (I_LINK_TCG, I_LINK_CM + 1, 340), (I_LINK_CM + 1, I_LINK_CM + 2, 180)]
        if inizializza:
            fisse.extend((indice, indice + 1, minimo) for indice, minimo in enumerate(LARGHEZZE_EDITABILI, 1))
        return [{"updateDimensionProperties": {
            "range": colonne | {"startIndex": inizio, "endIndex": fine},
            "properties": {"pixelSize": larghezza}, "fields": "pixelSize",
        }} for inizio, fine, larghezza in fisse]

    @_formattazione_facoltativa
    def adatta_colonne_editabili(self):
        self._carica_griglia()
        colonne = {"sheetId": self.griglia["sheetId"], "dimension": "COLUMNS"}
        risposta = self.sessione.post(self.base + ":batchUpdate", timeout=15, params={
            "fields": "updatedSpreadsheet(sheets(data(startColumn,columnMetadata(pixelSize))))",
        }, json={
            "requests": [{"autoResizeDimensions": {"dimensions": colonne | {"startIndex": 1, "endIndex": 5}}}],
            "includeSpreadsheetInResponse": True, "responseRanges": [f"{SCHEDA}!B2:E2"],
        })
        risposta.raise_for_status()
        dati = risposta.json()["updatedSpreadsheet"]["sheets"][0]["data"][0]
        larghezze = dati["columnMetadata"]
        if dati.get("startColumn") != 1 or len(larghezze) != len(LARGHEZZE_EDITABILI):
            raise RuntimeError("Google Sheets non ha restituito le larghezze delle colonne modificabili.")
        richieste = [{"updateDimensionProperties": {
            "range": colonne | {"startIndex": indice, "endIndex": indice + 1},
            "properties": {"pixelSize": minimo}, "fields": "pixelSize",
        }} for indice, (larghezza, minimo) in enumerate(zip(larghezze, LARGHEZZE_EDITABILI), 1)
            if larghezza["pixelSize"] < minimo]
        if richieste:
            risposta = self.sessione.post(self.base + ":batchUpdate", timeout=15, json={"requests": richieste})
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

    def completa(self, numero, aggiornamenti):
        self.scrivi_celle({numero: aggiornamenti})

    def scrivi_celle(self, aggiornamenti, *, attesi=None):
        self._riserva(max(aggiornamenti))
        self._mantieni_altezze(min(aggiornamenti), max(aggiornamenti))
        preambolo = self.preambolo
        dati = [{"range": f"{SCHEDA}!{colonna_a1(colonna)}{numero + self.preambolo}",
                 "values": [[valore_google(valore, COLONNE[colonna - 1])]]}
                for numero, celle in aggiornamenti.items() for colonna, valore in celle.items()]
        if attesi is not None:
            intestazioni, correnti = self.leggi()
            if (self.preambolo != preambolo or intestazioni != COLONNE
                    or list(correnti.items()) != list(attesi.items())):
                return False
        risposta = self.sessione.post(self.base + "/values:batchUpdate", timeout=15,
                                     json={"valueInputOption": "RAW", "data": dati})
        risposta.raise_for_status()
        if risposta.json().get("totalUpdatedCells") != len(dati):
            raise RuntimeError("Google Sheets non ha confermato tutti i campi inviati.")
        return True

    def azzera(self, ultima_riga):
        self._riserva(ultima_riga)
        if ultima_riga <= 1:
            return
        rettangolo = {"sheetId": self.griglia["sheetId"], "startRowIndex": 1 + self.preambolo,
                      "endRowIndex": ultima_riga + self.preambolo,
                      "startColumnIndex": 0, "endColumnIndex": self.griglia["gridProperties"]["columnCount"]}
        risposta = self.sessione.post(
            self.base + ":batchUpdate",
            json={"requests": [{"updateCells": {"range": rettangolo, "rows": [],
                                               "fields": "userEnteredValue"}}]},
            timeout=15,
        )
        risposta.raise_for_status()
        if self.leggi() != (COLONNE, {}):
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
            indice = numero - 1 + self.preambolo
            if intervalli and indice + 1 == intervalli[-1]["startIndex"]:
                intervalli[-1]["startIndex"] = indice
            else:
                intervalli.append({"sheetId": self.griglia["sheetId"], "dimension": "ROWS",
                                    "startIndex": indice, "endIndex": indice + 1})
        risposta = self.sessione.post(self.base + ":batchUpdate", timeout=60, json={
            "requests": [{"deleteDimension": {"range": intervallo}} for intervallo in intervalli],
        })
        risposta.raise_for_status()
        self.griglia = None

    def scrivi_valori(self, aggiornamenti):
        prima, ultima = min(aggiornamenti), max(aggiornamenti)
        self._riserva(ultima)
        self._mantieni_altezze(prima, ultima)
        inizio, fine = (colonna_a1(COLONNE.index(colonna) + 1)
                        for colonna in (COLONNE_VALORE[0], COLONNE_VALORE[-1]))
        dati = [{"range": f"{SCHEDA}!{inizio}{numero + self.preambolo}:{fine}{numero + self.preambolo}",
                 "values": [[None if valore is None else valore_google(valore, colonna)
                             for valore, colonna in zip(valori, COLONNE_VALORE, strict=True)]]}
                for numero, valori in aggiornamenti.items()]
        risposta = self.sessione.post(self.base + "/values:batchUpdate",
                                     json={"valueInputOption": "RAW", "data": dati}, timeout=15)
        risposta.raise_for_status()
        if len(risposta.json().get("responses", [])) != len(aggiornamenti):
            raise RuntimeError("Google Sheets non ha confermato tutti i prezzi.")
