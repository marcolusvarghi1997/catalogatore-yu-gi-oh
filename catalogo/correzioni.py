"""Correzioni delle righe e opzioni di completamento dal catalogo."""

from itertools import chain

from acquisizione.ocr import CODICE_GREZZO, Riconoscitore, cataloghi_predefiniti, chiave

from .schema import CAMPI_RICONOSCIMENTO, CODICE_CARTA, COLONNE, COLONNE_VALORE, riga_da_dati


MANUALE = "Modifica manuale"
CAMPI_OCR = tuple(campo for campo in COLONNE if "OCR" in campo) + ("Fonte riconoscimento",)
CAMPI_EDITABILI = CAMPI_RICONOSCIMENTO + ("Rarità",)
CAMPI_DERIVATI = tuple(campo for campo in COLONNE if campo not in (
    "ID scansione", "Data e ora", "Scatola", "Edizione", "Durata (s)", "File foto",
    *CAMPI_EDITABILI, *CAMPI_OCR, *COLONNE_VALORE,
))


def carica_catalogo():
    return Riconoscitore(cataloghi_predefiniti())


def opzioni_completamento(catalogo, riga):
    nome, codice, univoco = (riga.get(campo, "").strip() for campo in CAMPI_RICONOSCIMENTO)
    if not (nome or codice or univoco):
        return {}
    candidati = []
    if nome:
        candidati.append(catalogo.nomi.get(chiave(nome), set()))
    if univoco:
        candidati.append({int(univoco)} if len(univoco) == 8 and univoco.isascii() and univoco.isdecimal() else set())
    identita = set.intersection(*candidati) if candidati else None
    if candidati and not identita:
        return {}
    riferimenti = catalogo.stampe.get(chiave(codice), ()) if codice else chain.from_iterable(catalogo.stampe.values())
    opzioni = {}
    for carta, stampa in riferimenti:
        if identita is not None and carta not in identita:
            continue
        codice_set = stampa["set_code"].upper()
        if not (0 < carta < 100_000_000 and CODICE_GREZZO.fullmatch(codice_set)):
            continue
        passcode = f"{carta:08d}"
        opzioni[passcode, codice_set] = dict(zip(CAMPI_RICONOSCIMENTO, (
            catalogo.carte[carta]["name"], codice_set, passcode,
        )))
        if len(opzioni) > 3:
            return {}
    return opzioni


def correggi(catalogo, prima, dopo):
    dati = dict(zip(COLONNE, dopo))
    precedenti = dict(zip(COLONNE, prima))
    cambiati = {campo for campo in CAMPI_RICONOSCIMENTO if prima[COLONNE.index(campo)] != dati[campo]}
    nome, codice, univoco = (dati[campo].strip() for campo in CAMPI_RICONOSCIMENTO)
    riferimenti = catalogo.stampe.get(chiave(codice), ())
    # Le celle cambiate prevalgono sugli altri indizi, che possono ancora riferirsi al vecchio OCR.
    indizi = {
        "Nome carta": set(catalogo.nomi.get(chiave(nome), ())),
        "Codice set": {id_ for id_, _ in riferimenti},
        CODICE_CARTA: {int(univoco)} if univoco.isascii() and univoco.isdecimal()
        and len(univoco) <= 8 and int(univoco) in catalogo.carte else set(),
    }
    validi = [indizi[campo] for campo in cambiati if dati[campo].strip()]
    if not validi:
        validi = [indizi[campo] for campo in CAMPI_RICONOSCIMENTO if dati[campo].strip()]
    candidati = set.intersection(*validi) if validi else set()
    id_precedente = dati["ID YGOPRODeck"]
    if not cambiati and id_precedente.isdecimal() and int(id_precedente) in catalogo.carte:
        candidati = {int(id_precedente)}
    for campo in CAMPI_RICONOSCIMENTO:
        if len(candidati) > 1 and campo not in cambiati and candidati & indizi[campo]:
            candidati &= indizi[campo]
    derivati = {}
    stampe = []
    if len(candidati) == 1:
        identita, = candidati
        stampe = [stampa for id_, stampa in riferimenti if id_ == identita]
        if cambiati and "Codice set" not in cambiati and not stampe:
            disponibili = catalogo.carte[identita].get("card_sets", [])
            if len({stampa["set_code"] for stampa in disponibili}) == 1:
                stampe = disponibili
        derivati = catalogo.dati_catalogo(identita, stampe)
        if cambiati:
            if "Nome carta" not in cambiati and identita not in indizi["Nome carta"]:
                dati["Nome carta"] = derivati.get("Nome carta", "")
            if CODICE_CARTA not in cambiati and identita not in indizi[CODICE_CARTA]:
                dati[CODICE_CARTA] = derivati.get("Passcode", "")
            if "Codice set" not in cambiati and identita not in indizi["Codice set"]:
                dati["Codice set"] = derivati.get("Codice set", "")
    stampa_cambiata = precedenti["Codice set"] != dati["Codice set"] or (
        precedenti["ID YGOPRODeck"] and precedenti["ID YGOPRODeck"] != str(derivati.get("ID YGOPRODeck", ""))
    )
    if cambiati and stampa_cambiata:
        if precedenti["Rarità"] == dati["Rarità"]:
            dati["Rarità"] = derivati.get("Rarità", "")
        if precedenti["Edizione"] == dati["Edizione"]:
            dati["Edizione"] = ""
    rarita = chiave(dati["Rarità"])
    codici = {stampa.get("set_rarity_code", "") for stampa in stampe
              if rarita and chiave(stampa.get("set_rarity", "")) == rarita}
    derivati["Codice rarità"] = next(iter(codici)) if len(codici) == 1 else ""
    if cambiati:
        dati.update({campo: derivati.get(campo, "") for campo in CAMPI_DERIVATI})
        dati.update(dict.fromkeys(CAMPI_OCR, MANUALE))
        dati["Esito riconoscimento"] = MANUALE
    else:
        dati["Codice rarità"] = derivati.get("Codice rarità", "")
    dati.update(dict.fromkeys(COLONNE_VALORE, ""))
    return riga_da_dati(dati)
