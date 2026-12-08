"""Azzeramento del catalogo e aggiornamento prezzi in background."""

from contextlib import suppress
from decimal import Decimal, ROUND_HALF_UP
import json
import re
from shutil import rmtree
from xml.etree import ElementTree

import requests

from acquisizione.ocr import lingua_stampa
from archivio.file_locali import apri_lettura_condivisa, riprova_permesso, scrivi_atomico
from archivio.foto import CARTELLA_CODA_FOTO, ID_SCANSIONE, NOME_FOTO, PROGRESSIVO_SCANSIONI, valida_scatola
from archivio.stato import (
    BLOCCO_OCR, CARTELLA_OCR, CODA_ARCHIVIAZIONI, CODA_FINE_SCANSIONI, COUNT_FILE, COUNT_SHEETS, FILE_STATO,
    PENDENTE, REGISTRO_CARTE_CHAT, RICHIESTA_ARRESTO, blocco_esclusivo, lavori_ocr,
    scrivi_json,
)

from .cardmarket import quotazioni_euro
from .correzioni import carica_catalogo, dati_stampa_mancanti
from .google_sheets import CatalogoGoogle
from .locale import FILE_CATALOGO, RESET_IN_CORSO, CatalogoLocale, leggi_azzeramento
from .schema import (
    CELLE_VALORE, CODICE_CARTA, COLONNE, COLONNE_VALORE, DA_RIGUARDARE, ESCLUSA, ESITO, I_SCATOLA, I_STATO_COPIA, NUMERO,
    scatola_corrente, testo_cella,
)
from .sincronizzazione import CatalogoSincronizzato, I_EDITABILI, I_FONTE, MANUALE, salva_conteggi_sheets
from .stampe_prezzi import CATALOGO_EN, CATALOGO_IT, Stampa, StampaInglese, equivalenti_inglesi, leggi_carte
from .tcgplayer import TCGPlayer


BCE = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
BLOCCO_PUBBLICAZIONE = FILE_CATALOGO.with_name("prezzi.lock")
I_CODICE = COLONNE.index("Codice set")
I_SET = COLONNE.index("Set")
I_FOTO = COLONNE.index("File foto")
I_RARITA = COLONNE.index("Rarità")
I_RARITA_POSSIBILI = COLONNE.index("Rarità possibili")
I_LINGUA = COLONNE.index("Lingua")
I_NOME_EN = COLONNE.index("Nome catalogo EN")


def reset_catalogo(scatola=None):
    if scatola is not None:
        scatola = valida_scatola(scatola)
    with blocco_esclusivo(FILE_CATALOGO.with_name(BLOCCO_OCR.name)) as ocr_libero:
        if not ocr_libero:
            raise OSError("Elaborazione OCR in corso. Riprova l’azzeramento tra poco.")
        with blocco_esclusivo(BLOCCO_PUBBLICAZIONE) as prezzi_liberi:
            if not prezzi_liberi:
                raise OSError("Pubblicazione prezzi in corso. Riprova l’azzeramento tra poco.")
            locale = CatalogoLocale(FILE_CATALOGO)
            with locale.allineamento():
                return _reset_catalogo(locale, scatola)


def reset_catalogo_google():
    """Svuota le righe della scheda Carte, conservando statistiche e intestazioni."""
    locale = CatalogoLocale(FILE_CATALOGO)
    with locale.allineamento():
        google = CatalogoGoogle.da_ambiente()
        intestazioni, online = google.leggi()
        google.migra(intestazioni)
        google.azzera(len(online) + 1)
        salva_conteggi_sheets(locale.percorso.with_name(COUNT_SHEETS.name), {})
        return len(online)


def _reset_catalogo(locale, scatola):
    dati = locale.percorso.parent
    foto, coda = dati / "foto", dati / CARTELLA_CODA_FOTO.name
    ocr = dati / CARTELLA_OCR
    bersaglio_foto = foto / scatola if scatola is not None else foto
    code_telegram = tuple(dati / coda.name for coda in (CODA_ARCHIVIAZIONI, CODA_FINE_SCANSIONI, REGISTRO_CARTE_CHAT))
    cartelle = (foto, coda, ocr, *code_telegram) if scatola is None else ()
    if any(cartella.resolve() != cartella for cartella in (foto, coda, bersaglio_foto, *cartelle)):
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
    intestazioni, online = google.leggi()
    locali = {}
    if scatola is not None or azzeramento is None:
        _, locali = locale.leggi(durante_azzeramento=True)
    if scatola is None:
        da_csv, da_sheets = locali.keys(), online.keys()
    else:
        da_csv = {id_ for id_, riga in locali.items() if scatola_corrente(riga) == scatola}
        da_sheets = {id_ for id_, riga in online.items() if scatola_corrente(riga) == scatola}
        if (da_csv ^ da_sheets) & (locali.keys() & online.keys()):
            raise ValueError("Scatole diverse per la stessa scansione in CSV e Google Sheets. Verifica i dati.")
        if azzeramento is None or "scansioni" not in azzeramento:
            scansioni = da_csv | da_sheets
            nomi_foto = set()
            for id_ in scansioni:
                riga = locali.get(id_) or online[id_]
                nome = riga[I_FOTO]
                trovato = NOME_FOTO.fullmatch(nome)
                if trovato and (trovato[1], trovato[3]) == (riga[I_SCATOLA].strip().upper(), id_):
                    nomi_foto.add(nome)
        else:
            scansioni = set(azzeramento["scansioni"])
            nomi_foto = set(azzeramento["foto"])
            if scansioni & ((locali.keys() - da_csv) | (online.keys() - da_sheets)):
                raise ValueError("Scatola modificata durante l’azzeramento. Verifica i dati.")
            da_csv &= scansioni
            da_sheets &= scansioni
        da_conservare = (locali.keys() | online.keys()) - scansioni
    nuovo_azzeramento = azzeramento is None
    if nuovo_azzeramento:
        azzeramento = {"id_foglio": google.id_foglio, "scatola": scatola, "righe": len(da_csv | da_sheets)}
    if scatola is not None and "scansioni" not in azzeramento:
        azzeramento.update(scansioni=sorted(scansioni), foto=sorted(nomi_foto))
        scrivi_json(RESET_IN_CORSO, azzeramento)
    elif nuovo_azzeramento:
        scrivi_json(RESET_IN_CORSO, azzeramento)

    if scatola is None:
        google.migra(intestazioni)
        google.azzera(len(online) + 1)
        online = {}
    elif da_sheets:
        google.elimina_righe([numero for numero, id_ in enumerate(online, 2) if id_ in da_sheets])
        _, rimaste = google.leggi()
        if list(rimaste) != [id_ for id_ in online if id_ not in da_sheets]:
            raise RuntimeError("Google Sheets non ha confermato la cancellazione delle righe della scatola.")
        online = rimaste
    salva_conteggi_sheets(dati / COUNT_SHEETS.name, online)

    with locale.transazione():
        if scatola is None:
            riprova_permesso(locale.percorso.unlink, missing_ok=True)
            locale.percorso.with_suffix(".sincronizzato").unlink(missing_ok=True)
            locale.azzeramenti_scatole.unlink(missing_ok=True)
            for file in (PROGRESSIVO_SCANSIONI, FILE_STATO, RICHIESTA_ARRESTO, PENDENTE):
                (dati / file.name).unlink(missing_ok=True)
            scrivi_atomico(dati / COUNT_FILE.name, lambda file: file.write(b"0\n"))
        else:
            if da_csv:
                locale.scrivi({id_: riga for id_, riga in locali.items() if id_ not in da_csv})
            locale.cancella_azzeramento_scatola(scatola)
            stato = dati / FILE_STATO.name
            with suppress(FileNotFoundError):
                with apri_lettura_condivisa(stato) as file:
                    scatola_attiva = json.load(file).get("scatola")
                if scatola_attiva == scatola:
                    scrivi_atomico(dati / COUNT_FILE.name, lambda file: file.write(b"0\n"))
                    riprova_permesso(stato.unlink)
        for cartella in cartelle:
            with suppress(FileNotFoundError):
                rmtree(cartella)
        if scatola is not None:
            _cancella_foto_scatola(foto, coda, scatola, nomi_foto, da_conservare)
        for archivio in dati.glob(f"{PENDENTE.stem}.*{PENDENTE.suffix}"):
            id_ = archivio.stem.removeprefix(PENDENTE.stem + ".")
            if not re.fullmatch(ID_SCANSIONE, id_):
                continue
            if scatola is not None:
                if id_ in da_conservare:
                    continue
                try:
                    sospesa = json.loads(archivio.read_bytes())
                except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
                    continue
                if not isinstance(sospesa, dict) or (sospesa.get("scatola") != scatola and id_ not in scansioni):
                    continue
            archivio.unlink(missing_ok=True)
    RESET_IN_CORSO.unlink()
    return azzeramento["righe"]


def _cancella_foto_scatola(foto, coda, scatola, nomi_foto, da_conservare):
    bersaglio = foto / scatola
    foto_scatola = [(percorso, nome) for percorso in bersaglio.glob("*.jpg")
                    if (nome := NOME_FOTO.fullmatch(percorso.name))]
    if any(nome[3] in da_conservare for _, nome in foto_scatola):
        for percorso, nome in foto_scatola:
            if nome[1] == scatola and nome[3] not in da_conservare:
                percorso.unlink(missing_ok=True)
    else:
        with suppress(FileNotFoundError):
            rmtree(bersaglio)
    for nome in nomi_foto:
        trovato = NOME_FOTO.fullmatch(nome)
        if trovato and trovato[1] != scatola and trovato[3] not in da_conservare:
            percorso = foto / trovato[1] / nome
            if percorso.resolve() != percorso:
                raise ValueError("L’archivio foto contiene un percorso reindirizzato.")
            percorso.unlink(missing_ok=True)
    for richiesta in coda.glob("*"):
        nome = NOME_FOTO.fullmatch(richiesta.stem)
        if (richiesta.suffix in {".da_inviare", ".inviata", ".invio_fallito", ".bozza", ".jpeg"}
                and nome and nome[3] not in da_conservare
                and (nome[1] == scatola or richiesta.stem in nomi_foto)):
            richiesta.unlink(missing_ok=True)


def cambio_usd(sessione):
    risposta = sessione.get(BCE, timeout=10)
    risposta.raise_for_status()
    for nodo in ElementTree.fromstring(risposta.content).iter():
        if nodo.get("currency") == "USD":
            cambio = Decimal(nodo.get("rate"))
            if cambio.is_finite() and cambio > 0:
                return cambio
    raise ValueError("La BCE non ha restituito un cambio USD/EUR valido.")


def minimo_euro(tcgplayer, codice, nome_set, cambio, rarita="", nome_carta=""):
    try:
        offerte = tcgplayer.offerte_usd(codice, nome_set, rarita, nome_carta=nome_carta)
    except (OSError, ValueError, KeyError) as errore:
        print(f"TCGplayer · {codice} · {type(errore).__name__}")
        return None, None
    if not offerte:
        return (None, None) if offerte is None else ("", "")
    prezzo, link = min(offerte)
    euro = (prezzo / cambio).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return testo_cella(max(Decimal("0.01"), euro), COLONNE_VALORE[0]), link


def _prezzi_diversi(riga, valori):
    return any(nuovo is not None and nuovo != attuale
               for nuovo, attuale in zip(valori, riga[CELLE_VALORE]))


def _prezzi_da_scrivere(riga, proposta):
    tcg, low, avg, link_tcg, link_cm = proposta
    attuale, _, _, link_attuale, _ = riga[CELLE_VALORE]
    if tcg is None or (NUMERO.fullmatch(attuale) and not link_attuale):
        tcg = link_tcg = None
    return tcg, low, avg, link_tcg, link_cm


def _chiave_stampa(riga):
    codice = riga[I_CODICE].strip().upper()
    lingua = riga[I_LINGUA].strip().upper() or lingua_stampa(codice)
    return Stampa(codice, riga[I_SET], riga[I_RARITA].strip(), lingua, riga[I_NOME_EN])


def _edizione(riga):
    return (*_chiave_stampa(riga), *(riga[indice] for indice in I_EDITABILI),
            riga[COLONNE.index("Data e ora")], riga[I_STATO_COPIA])


def _valutabile(riga):
    if riga[I_STATO_COPIA] == ESCLUSA or riga[COLONNE.index(ESITO)] == DA_RIGUARDARE or not riga[I_CODICE].strip():
        return False
    if riga[I_FONTE] == MANUALE and not riga[I_SET]:
        return False
    rarita = riga[I_RARITA].strip().casefold()
    opzioni = riga[I_RARITA_POSSIBILI]
    return not rarita or not opzioni or rarita in {opzione.strip().casefold() for opzione in opzioni.split(",")}


def _stampe_manuali_cardmarket(righe):
    manuali = (dict(zip(COLONNE, riga)) for riga in righe
               if riga[I_FONTE] == MANUALE and not riga[I_SET] and riga[I_CODICE]
               and riga[I_STATO_COPIA] != ESCLUSA and riga[COLONNE.index(ESITO)] != DA_RIGUARDARE)
    candidati = [riga for riga in manuali if riga[CODICE_CARTA]]
    if not candidati:
        return {}
    catalogo = carica_catalogo()
    stampe = {}
    for riga in candidati:
        codice = riga["Codice set"].strip().upper()
        lingua = riga["Lingua"].strip().upper() or lingua_stampa(codice)
        riscontro = dati_stampa_mancanti(catalogo, riga)
        if not riscontro.get("Set") and lingua in {"IT", "FR", "DE", "ES", "PT"}:
            inglese = re.sub(rf"-{lingua}(?=[A-Z]{{0,2}}[0-9]+$)", "-EN", codice)
            if inglese != codice:
                riscontro = dati_stampa_mancanti(catalogo, riga | {"Codice set": inglese})
                codice = inglese
        if riscontro.get("Set"):
            dati = riga | riscontro
            stampe[riga["ID scansione"]] = Stampa(codice, dati["Set"], dati["Rarità"].strip(),
                                                lingua, dati["Nome catalogo EN"])
    return stampe


def aggiorna_valori(preventivi=None, *, pubblica=None):
    locale = CatalogoLocale(FILE_CATALOGO)
    if pubblica is None:
        CatalogoSincronizzato(locale, CatalogoGoogle.da_ambiente()).sincronizza()
    with locale.transazione():
        _, righe = locale.leggi()
    da_valutare = {identificativo: _chiave_stampa(riga)
                   for identificativo, riga in righe.items() if _valutabile(riga)}
    solo_cardmarket = _stampe_manuali_cardmarket(righe.values())
    preventivi = {} if preventivi is None else preventivi
    da_cercare = (None,) * len(COLONNE_VALORE)
    tcg_da_cercare = {chiave for chiave in da_valutare.values() if preventivi.get(chiave, da_cercare)[0] is None}
    da_valutare.update(solo_cardmarket)
    cm_da_cercare = {chiave for chiave in da_valutare.values() if None in preventivi.get(chiave, da_cercare)[1:3]}
    mancanti = tcg_da_cercare | cm_da_cercare
    if mancanti:
        inglesi = leggi_carte(CATALOGO_EN)
        italiane = leggi_carte(CATALOGO_IT)
        equivalenti = equivalenti_inglesi(mancanti, inglesi, italiane)
        with requests.Session() as sessione:
            tcgplayer = TCGPlayer(sessione)
            cardmarket = {}
            if cm_da_cercare:
                try:
                    cardmarket = quotazioni_euro(sessione, cm_da_cercare, inglesi=inglesi, italiane=italiane,
                                                 equivalenti=equivalenti)
                except (OSError, ValueError, KeyError, TypeError) as errore:
                    print(f"Cardmarket non disponibile per questo aggiornamento · {type(errore).__name__}")
            cambio = None
            if tcg_da_cercare:
                try:
                    cambio = cambio_usd(sessione)
                except (OSError, ValueError, ArithmeticError, ElementTree.ParseError) as errore:
                    print(f"Cambio BCE non disponibile per questo aggiornamento · {type(errore).__name__}")
            for chiave in mancanti:
                valore, low, avg, link, link_cm = preventivi.get(chiave, da_cercare)
                stampa = equivalenti.get(chiave)
                if stampa is None and chiave.lingua in ("", "EN"):
                    stampa = StampaInglese(chiave.codice, chiave.set, chiave.nome_en)
                if chiave in tcg_da_cercare and cambio is not None and stampa is not None:
                    valore, link = minimo_euro(tcgplayer, stampa.codice, stampa.set, cambio, chiave.rarita, stampa.nome)
                low, avg, link_cm = cardmarket.get(chiave, (low, avg, link_cm))
                preventivi[chiave] = valore, low, avg, link, link_cm
    proposte = {}
    for identificativo, chiave in da_valutare.items():
        prezzo = preventivi.get(chiave)
        if prezzo is None:
            continue
        if identificativo in solo_cardmarket:
            prezzo = (None, *prezzo[1:3], None, prezzo[4])
        riga = righe[identificativo]
        prezzo = _prezzi_da_scrivere(riga, prezzo)
        if _prezzi_diversi(riga, prezzo):
            proposte[identificativo] = (_edizione(riga), prezzo)
    if not proposte:
        return 0, len(da_valutare)
    aggiornate = pubblica_valori(locale, proposte) if pubblica is None else pubblica(proposte)
    return aggiornate, len(da_valutare)


def pubblica_valori(locale, proposte, *, google=None):
    with blocco_esclusivo(BLOCCO_PUBBLICAZIONE, attesa=2) as libero:
        if not libero or RESET_IN_CORSO.exists():
            raise OSError("Catalogo in manutenzione. Riprova l’aggiornamento prezzi tra poco.")
        if google is None:
            google = CatalogoGoogle.da_ambiente()
        with locale.allineamento():
            return _pubblica_valori(locale, google, proposte)


def _pubblica_valori(locale, google, proposte):
    catalogo = CatalogoSincronizzato(locale, google)
    intestazioni, online = google.leggi()
    if intestazioni != COLONNE:
        return 0
    _, righe = locale.leggi()
    if any(id_ in online and _edizione(riga) != _edizione(online[id_]) for id_, riga in righe.items()):
        catalogo._sincronizza(None)
        intestazioni, online = google.leggi()
    aggiornamenti = {}
    confermate = {}
    for numero, (identificativo, riga) in enumerate(online.items(), 2):
        proposta = proposte.get(identificativo)
        if proposta and riga[I_STATO_COPIA] != ESCLUSA and proposta[0] == _edizione(riga):
            prezzo = _prezzi_da_scrivere(riga, proposta[1])
            confermate[identificativo] = (proposta[0], prezzo)
            if _prezzi_diversi(riga, prezzo):
                aggiornamenti[numero] = prezzo
    if aggiornamenti:
        google.scrivi_valori(aggiornamenti)
        _, conferma = google.leggi()
        if [(id_, _edizione(riga)) for id_, riga in conferma.items()] != [
            (id_, _edizione(riga)) for id_, riga in online.items()
        ]:
            catalogo._sincronizza(None)
            return 0
    with locale.transazione():
        _, correnti = locale.leggi()
        modificate = 0
        for identificativo, (edizione, prezzo) in confermate.items():
            riga = correnti.get(identificativo)
            if riga and _edizione(riga) == edizione and _prezzi_diversi(riga, prezzo):
                riga[CELLE_VALORE] = [attuale if nuovo is None else nuovo
                                     for nuovo, attuale in zip(prezzo, riga[CELLE_VALORE], strict=True)]
                modificate += 1
        if modificate:
            locale.scrivi(correnti)
    return modificate
