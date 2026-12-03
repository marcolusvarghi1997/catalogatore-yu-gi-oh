"""Azzeramento del catalogo e aggiornamento prezzi in background."""

from contextlib import suppress
from decimal import Decimal, ROUND_HALF_UP
import json
import re
from shutil import rmtree
from xml.etree import ElementTree

import requests

from archivio.foto import CARTELLA_CODA_FOTO, ID_SCANSIONE, NOME_FOTO, valida_scatola
from archivio.stato import CARTELLA_OCR, PENDENTE, blocco_esclusivo, lavori_ocr, scrivi_json

from .cardmarket import quotazioni_euro
from .google_sheets import CatalogoGoogle
from .locale import FILE_CATALOGO, RESET_IN_CORSO, CatalogoLocale, leggi_azzeramento
from .schema import CELLE_VALORE, COLONNE, COLONNE_PRECEDENTI, COLONNE_VALORE, testo_cella
from .tcgplayer import TCGPlayer
from .trading_card_mint import TradingCardMint


BCE = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
BLOCCO_PUBBLICAZIONE = FILE_CATALOGO.with_name("prezzi.lock")
I_CODICE = COLONNE.index("Codice set")
I_SET = COLONNE.index("Set")
I_SCATOLA = COLONNE.index("Scatola")


def reset_catalogo(scatola=None):
    if scatola is not None:
        scatola = valida_scatola(scatola)
    with blocco_esclusivo(BLOCCO_PUBBLICAZIONE) as libero:
        if not libero:
            raise OSError("Pubblicazione prezzi in corso. Riprova l’azzeramento tra poco.")
        locale = CatalogoLocale(FILE_CATALOGO)
        with locale.allineamento():
            return _reset_catalogo(locale, scatola)


def _reset_catalogo(locale, scatola):
    dati = locale.percorso.parent
    foto, coda = dati / "foto", dati / CARTELLA_CODA_FOTO.name
    ocr = dati / CARTELLA_OCR
    bersaglio_foto = foto / scatola if scatola is not None else foto
    if any(cartella.resolve() != cartella for cartella in (foto, coda, ocr, bersaglio_foto)):
        raise ValueError("L’archivio foto contiene un percorso reindirizzato.")
    if scatola is not None and lavori_ocr(dati / PENDENTE.name):
        raise ValueError("Ci sono scansioni in attesa di OCR. Riprendile prima di azzerare una scatola.")
    azzeramento = leggi_azzeramento(RESET_IN_CORSO)
    if azzeramento is not None and azzeramento.get("scatola") != scatola:
        precedente = azzeramento.get("scatola")
        comando = f"/azzerascatola {precedente}" if precedente else "/azzeracatalogo"
        raise ValueError(f"C’è un altro azzeramento in sospeso. Ripeti {comando} e conferma.")
    google = CatalogoGoogle.da_ambiente()
    if azzeramento is not None and azzeramento["id_foglio"] != google.id_foglio:
        raise ValueError("L’azzeramento in sospeso appartiene a un altro foglio.")
    _, online = google.leggi()
    locali = {}
    if scatola is not None or azzeramento is None:
        _, locali = locale.leggi(durante_azzeramento=True)
    if scatola is None:
        da_csv, da_sheets = locali.keys(), online.keys()
    else:
        da_csv = {id_ for id_, riga in locali.items() if riga[I_SCATOLA].strip().upper() == scatola}
        da_sheets = {id_ for id_, riga in online.items() if riga[I_SCATOLA].strip().upper() == scatola}
        if (da_csv ^ da_sheets) & (locali.keys() & online.keys()):
            raise ValueError("Scatole diverse per la stessa scansione in CSV e Google Sheets. Verifica i dati.")
    if azzeramento is None:
        azzeramento = {"id_foglio": google.id_foglio, "scatola": scatola, "righe": len(da_csv | da_sheets)}
        scrivi_json(RESET_IN_CORSO, azzeramento)

    if scatola is None:
        google.azzera(len(online) + 1)
    elif da_sheets:
        google.elimina_righe([numero for numero, id_ in enumerate(online, 2) if id_ in da_sheets])
        _, rimaste = google.leggi()
        if list(rimaste) != [id_ for id_ in online if id_ not in da_sheets]:
            raise RuntimeError("Google Sheets non ha confermato la cancellazione delle righe della scatola.")

    with locale.transazione():
        if scatola is None:
            locale.scrivi({})
            locale.azzeramenti_scatole.unlink(missing_ok=True)
        else:
            if da_csv:
                locale.scrivi({id_: riga for id_, riga in locali.items() if id_ not in da_csv})
            locale.cancella_azzeramento_scatola(scatola)
        cartelle = (foto, coda, ocr) if scatola is None else (bersaglio_foto,)
        for cartella in cartelle:
            with suppress(FileNotFoundError):
                rmtree(cartella)
        if scatola is not None:
            for richiesta in coda.glob(f"{scatola}_*"):
                if (richiesta.suffix in {".da_inviare", ".inviata", ".invio_fallito"}
                        and NOME_FOTO.fullmatch(richiesta.stem)):
                    richiesta.unlink(missing_ok=True)
        for archivio in dati.glob(f"{PENDENTE.stem}.*{PENDENTE.suffix}"):
            if not re.fullmatch(ID_SCANSIONE, archivio.stem.removeprefix(PENDENTE.stem + ".")):
                continue
            if scatola is not None:
                try:
                    sospesa = json.loads(archivio.read_bytes())
                except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
                    continue
                if not isinstance(sospesa, dict) or sospesa.get("scatola") != scatola:
                    continue
            archivio.unlink(missing_ok=True)
    RESET_IN_CORSO.unlink()
    return azzeramento["righe"]


def cambio_usd(sessione):
    risposta = sessione.get(BCE, timeout=10)
    risposta.raise_for_status()
    for nodo in ElementTree.fromstring(risposta.content).iter():
        if nodo.get("currency") == "USD":
            cambio = Decimal(nodo.get("rate"))
            if cambio.is_finite() and cambio > 0:
                return cambio
    raise ValueError("La BCE non ha restituito un cambio USD/EUR valido.")


def minimo_euro(tcgplayer, mint, codice, nome_set, cambio):
    try:
        offerte_tcg = tcgplayer.offerte_usd(codice, nome_set)
    except (OSError, ValueError, KeyError) as errore:
        print(f"TCGplayer · {codice} · {type(errore).__name__}")
        offerte_tcg = None
    offerte_mint = mint.offerte_usd(codice)
    offerte = (offerte_tcg or []) + (offerte_mint or [])
    if not offerte:
        return (None, None) if offerte_tcg is None or offerte_mint is None else ("", "")
    prezzo, link = min(offerte)
    euro = (prezzo / cambio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return testo_cella(max(Decimal("0.01"), euro), COLONNE_VALORE[0]), link


def _prezzi_diversi(riga, valori):
    return any(nuovo is not None and nuovo != attuale
               for nuovo, attuale in zip(valori, riga[CELLE_VALORE]))


def aggiorna_valori(preventivi=None):
    locale = CatalogoLocale(FILE_CATALOGO)
    with locale.transazione():
        intestazioni, righe = locale.leggi()
    da_valutare = {identificativo: (riga[I_CODICE].strip().upper(), riga[I_SET])
                   for identificativo, riga in righe.items() if riga[I_CODICE].strip()}
    preventivi = {} if preventivi is None else preventivi
    for chiave, valori in preventivi.items():
        if len(valori) == 2:
            valore, link = valori
            preventivi[chiave] = valore, None, link
    da_cercare = (None, None, None)
    mancanti = dict.fromkeys(chiave for chiave in da_valutare.values()
                             if None in preventivi.get(chiave, da_cercare))
    if mancanti:
        with requests.Session() as sessione:
            tcgplayer, mint = TCGPlayer(sessione), TradingCardMint(sessione)
            cm_da_cercare = [chiave for chiave in mancanti if preventivi.get(chiave, da_cercare)[1] is None]
            cardmarket = {}
            if cm_da_cercare:
                try:
                    cardmarket = quotazioni_euro(sessione, cm_da_cercare)
                except (OSError, ValueError, KeyError, TypeError) as errore:
                    print(f"Cardmarket non disponibile per questo aggiornamento · {type(errore).__name__}")
            cambio = None
            if any(preventivi.get(chiave, da_cercare)[0] is None for chiave in mancanti):
                try:
                    cambio = cambio_usd(sessione)
                except (OSError, ValueError, ArithmeticError, ElementTree.ParseError) as errore:
                    print(f"Cambio BCE non disponibile per questo aggiornamento · {type(errore).__name__}")
            for chiave in mancanti:
                valore, cm, link = preventivi.get(chiave, da_cercare)
                if valore is None and cambio is not None:
                    valore, link = minimo_euro(tcgplayer, mint, *chiave, cambio)
                preventivi[chiave] = valore, cardmarket.get(chiave, cm), link
    proposte = {}
    for identificativo, chiave in da_valutare.items():
        prezzo = preventivi.get(chiave)
        if prezzo is not None and _prezzi_diversi(righe[identificativo], prezzo):
            proposte[identificativo] = (chiave[0], prezzo)
    if not proposte and intestazioni != COLONNE_PRECEDENTI:
        return 0, len(da_valutare)
    return pubblica_valori(locale, proposte), len(da_valutare)


def pubblica_valori(locale, proposte):
    with blocco_esclusivo(BLOCCO_PUBBLICAZIONE, attesa=2) as libero:
        if not libero or RESET_IN_CORSO.exists():
            raise OSError("Catalogo in manutenzione. Riprova l’aggiornamento prezzi tra poco.")
        google = CatalogoGoogle.da_ambiente()
        intestazioni, online = google.leggi()
        if intestazioni == COLONNE_PRECEDENTI:
            with locale.allineamento():
                intestazioni, online = google.leggi()
                if intestazioni == COLONNE_PRECEDENTI:
                    google.aggiungi_cardmarket()
                    intestazioni = COLONNE
        # Con le intestazioni correnti scansione e sincronizzazione aggiungono soltanto righe.
        if intestazioni != COLONNE:
            return 0
        aggiornamenti = {}
        confermate = {}
        for numero, (identificativo, riga) in enumerate(online.items(), 2):
            proposta = proposte.get(identificativo)
            if proposta and proposta[0] == riga[I_CODICE].strip().upper():
                confermate[identificativo] = proposta
                if _prezzi_diversi(riga, proposta[1]):
                    aggiornamenti[numero] = proposta[1]
        if aggiornamenti:
            google.scrivi_valori(aggiornamenti)
        with locale.transazione():
            intestazioni_locali, correnti = locale.leggi()
            modificate = 0
            for identificativo, (codice, prezzo) in confermate.items():
                riga = correnti.get(identificativo)
                if (riga and riga[I_CODICE].strip().upper() == codice
                        and _prezzi_diversi(riga, prezzo)):
                    riga[CELLE_VALORE] = [attuale if nuovo is None else nuovo
                                         for nuovo, attuale in zip(prezzo, riga[CELLE_VALORE], strict=True)]
                    modificate += 1
            if modificate or intestazioni_locali == COLONNE_PRECEDENTI:
                locale.scrivi(correnti)
        return modificate
