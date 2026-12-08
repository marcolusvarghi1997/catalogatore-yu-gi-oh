"""Correzioni delle righe e opzioni di completamento dal catalogo."""

from itertools import chain

from acquisizione.ocr import CODICE_GREZZO, Riconoscitore, cataloghi_predefiniti, chiave, lingua_della_stampa

from .schema import (
    CAMPI_RICONOSCIMENTO, CODICE_CARTA, COLONNA_EDIZIONE, COLONNE, COLONNE_VALORE,
    campi_mancanti, riga_da_dati, testo_cella,
)


MANUALE = "Modifica manuale"
CAMPI_OCR = tuple(campo for campo in COLONNE if "OCR" in campo) + ("Fonte riconoscimento",)
CAMPI_EDITABILI = CAMPI_RICONOSCIMENTO + ("Rarità",)
CAMPI_DERIVATI = tuple(campo for campo in COLONNE if campo not in (
    "ID scansione", "Data e ora", "Scatola", COLONNA_EDIZIONE, "Durata (s)", "File foto",
    *CAMPI_EDITABILI, *CAMPI_OCR, *COLONNE_VALORE,
))


def carica_catalogo():
    return Riconoscitore(cataloghi_predefiniti())


def dati_stampa_mancanti(catalogo, riga):
    codice, univoco = riga["Codice set"], riga[CODICE_CARTA]
    if len(univoco) != 8 or not univoco.isascii() or not univoco.isdecimal():
        return {}
    identita = int(univoco)
    identita_del_nome = catalogo.nomi.get(chiave(riga["Nome carta"]))
    if identita_del_nome and identita not in identita_del_nome:
        return {}
    stampe = [stampa for id_, stampa in catalogo.stampe.get(chiave(codice), ()) if id_ == identita]
    if not stampe:
        return {}
    dati = catalogo.dati_catalogo(identita, stampe)
    return {campo: testo_cella(valore, campo) for campo, valore in dati.items()
            if campo in (*CAMPI_DERIVATI, "Rarità") and not riga[campo] and valore not in ("", None)}


def opzioni_completamento(catalogo, riga, identita_foto=(), *, scelta=None):
    nome, codice, univoco = (riga.get(campo, "").strip() for campo in CAMPI_RICONOSCIMENTO)
    lingua_ocr = riga.get("Lingua", "")
    mancanti = campi_mancanti(riga)
    candidati = []
    if identita_foto:
        candidati.append(set(identita_foto))
    if nome:
        candidati.append(catalogo.nomi.get(chiave(nome), set()))
    if univoco:
        candidati.append({int(univoco)} if len(univoco) == 8 and univoco.isascii() and univoco.isdecimal() else set())
    codice_ricerca = codice
    if scelta is not None:
        id_scelto, codice_scelto = scelta
        candidati.append({int(id_scelto)})
        if codice_scelto != "-":
            if codice and chiave(codice) != chiave(codice_scelto):
                return {}
            codice_ricerca = codice_scelto
    identita = set.intersection(*candidati) if candidati else None
    if candidati and not identita:
        return {}
    riferimenti = (catalogo.stampe.get(chiave(codice_ricerca), ()) if codice_ricerca
                   else chain.from_iterable(catalogo.stampe.values()))
    opzioni = {}
    stampate = set()

    def aggiungi(carta, codice_set, lingua):
        id_catalogo = f"{carta:08d}"
        passcode = id_catalogo if carta < 100_000_000 else ""
        nome = catalogo.carta_localizzata(carta, lingua or lingua_ocr)["name"]
        dati = dict(zip(CAMPI_RICONOSCIMENTO, (nome, codice_set, passcode)))
        if not mancanti or any(dati[campo] for campo in mancanti):
            opzioni[id_catalogo, codice_set or "-"] = dati

    for carta, stampa in riferimenti:
        if identita is None or carta in identita:
            codice_set = stampa["set_code"].upper()
            lingua = lingua_della_stampa(stampa)
            if not codice and lingua_ocr and lingua not in ("", lingua_ocr):
                continue
            if CODICE_GREZZO.fullmatch(codice_set):
                stampate.add(carta)
                aggiungi(carta, codice_set, lingua)
    if not codice_ricerca:
        for carta in (set(catalogo.carte) if identita is None else identita & catalogo.carte.keys()) - stampate:
            aggiungi(carta, "", "")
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
        derivati = catalogo.dati_catalogo(identita, stampe, lingua_ocr=dati["Lingua"] if not stampe else "")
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
        if precedenti[COLONNA_EDIZIONE] == dati[COLONNA_EDIZIONE]:
            dati[COLONNA_EDIZIONE] = ""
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
