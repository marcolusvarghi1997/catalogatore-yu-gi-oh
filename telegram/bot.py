"""Risponde ai comandi Telegram e inoltra foto da verificare ed errori del catalogatore."""

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache, partial
from hashlib import blake2s
from html import escape
from io import BytesIO
import json
from multiprocessing import get_context
import os
import re
from secrets import token_hex
from shutil import copyfile
import sys
from threading import Lock, Thread
from time import monotonic, sleep, time, time_ns
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

import requests
from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

from accesso_scanner import PrecedenzaScansione, accesso_secondario, richiesta_foto, scansione_prenotata
from acquisizione.area import AREA_60, area_pixel, leggi_area, valida_area
from acquisizione.fotocamera_android import fotografa
from acquisizione.ocr import CODICE_GREZZO, MINIMO_TITOLO_FOTO, Riconoscitore, cataloghi_predefiniti
from acquisizione.orientamento import rotazione_riferimenti, ruota_foto
from archivio.file_locali import DATI, apri_lettura_condivisa, riprova_permesso, scrivi_atomico
from archivio.foto import (
    CARTELLA_CODA_FOTO, FUSO_ROMA, ID_SCANSIONE, NOME_FOTO, TITOLO_PROBLEMI_FOTO,
    accoda_foto, bozza_foto, bozze_foto, foto_scansione, motivo_foto_senza_recupero, normalizza_id_scansione,
    ora_di_roma, salva_foto, valida_scatola,
)
from archivio.stato import (
    BLOCCO_SCANNER, CODA_ARCHIVIAZIONI, CODA_FINE_SCANSIONI, COUNT_FILE, COUNT_SHEETS, FILE_ERRORI, FILE_STATO, PENDENTE,
    REGISTRO_CARTE_CHAT, RICHIESTA_ARRESTO, RICHIESTA_PAUSA, blocco_esclusivo, lavori_ocr, leggi_json,
    registra_errore, registra_evento, scrivi_json, tempi_scansione,
)

from catalogo.correzioni import opzioni_completamento
from catalogo.google_sheets import CatalogoGoogle, id_foglio_configurato
from catalogo.locale import FILE_CATALOGO, RESET_IN_CORSO, CatalogoLocale, CatalogoOccupato
from catalogo.schema import (
    CAMPI_RICONOSCIMENTO, CODICE_CARTA, COLONNE, COLONNE_PREZZO, DA_RIGUARDARE, ESCLUSA,
    ESITO, I_STATO_COPIA, LINK_CARDMARKET, NUMERO, SCATOLA_DESTINAZIONE, STATO_COPIA, SUFFISSO_STIMA_CARDMARKET,
    campi_mancanti, carta_capovolta, scatola_corrente,
)
from catalogo.sincronizzazione import (
    FASE_SINCRONIZZAZIONE, CatalogoSincronizzato, errore_sheets_temporaneo, esegui_sincronizzazione,
    ultima_sincronizzazione,
)
from esp32 import protocollo
from esp32.windows import diagnostica_esp32, porta_esp32
from servizio_ocr import ProcessoOCR
from telegram.diretta import Diretta
from telegram.menu import CATEGORIE, COMANDI, DESCRIZIONE_BOT, categoria_comando, tastiera
from telegram.revisione import carte_da_rivedere, foto_recuperata
from telegram.terminali import esegui_in_terminale, ultime_righe_terminali


CURSORE = DATI / "telegram_cursore.json"
CONFIG = DATI / "telegram.json"
BLOCCO_BOT = DATI / "telegram.lock"
BLOCCO_CARTE_CHAT = Lock()
CICLI_MANUTENZIONE = {
    "stepper": protocollo.CICLO_STEPPER, "motore": "DC_PULSE", "piattaforma": "RECOVER",
    "ciclorecupero": protocollo.CICLO_RECUPERO_IR,
}
INTERVALLO_VALORI = 12 * 60 * 60
INTERVALLO_NUOVE_CARTE = 60
DURATA_AGGIORNAMENTI_TELEGRAM = 24 * 60 * 60
LIMITE_CANCELLAZIONE_TELEGRAM = 48 * 60 * 60
PARAMETRI_COMANDI = {
    "startscan": "Indica il codice della scatola e quante carte vuoi scansionare.",
    "fotocarta": "Rispondi con l’ID scansione, per esempio 000123 o 123.",
    "spostacarta": "Rispondi con ID e scatola di destinazione, per esempio 123 BOX02.",
    "archiviapendente": "Rispondi con l’ID scansione mostrato da /pendente.",
    "azzeraconferma": "Rispondi con il codice ricevuto da /azzerascatola o /azzeracatalogo.",
    "azzerascatola": "Rispondi con il codice della scatola, per esempio SCT02.",
    "azzeracontatore": "Rispondi con il codice della scatola, per esempio SCT02.",
}
ISTRUZIONI_CORREZIONE = (
    "Rispondi alla foto con il valore oppure usa nome:, set: e id: su righe separate."
)
CAMPI_COMPILAZIONE = dict(zip(("nome", "set", "id"), CAMPI_RICONOSCIMENTO))
CAMPI_OCR = dict(zip(CAMPI_RICONOSCIMENTO, ("Nome OCR", "Codice set OCR", "Passcode OCR")))
OPZIONI_PER_PAGINA = 12
MOTIVI_FINE = {
    "totale_raggiunto": ("Scansione completata", "Totale previsto raggiunto."),
    "timeout_carta": ("Scansione terminata per timeout",
                      f"Nessun’altra carta rilevata entro {protocollo.TIMEOUT} s."),
    "arresto_richiesto": ("Scansione fermata", "Arresto richiesto."),
    "arresto_terminale": ("Scansione fermata", "Arresto da terminale."),
    "errore": ("Scansione interrotta", "Errore durante la scansione."),
}


def carica_cursore():
    try:
        cursore = leggi_json(CURSORE)
    except ValueError:
        cursore = {}
        danneggiati = {"update", "errori", "registro_errori"}
    else:
        danneggiati = {
            chiave for chiave in ("update", "update_salvato_il", "errori")
            if chiave in cursore and (type(cursore[chiave]) is not int or cursore[chiave] < 0)
        }
        if "registro_errori" in cursore:
            registro = cursore["registro_errori"]
            if (not isinstance(registro, list) or len(registro) != 2
                    or any(type(valore) is not int or valore < 0 for valore in registro)):
                danneggiati.add("registro_errori")
        errori_sync = cursore.get("errori_sync", [])
        if not isinstance(errori_sync, list) or any(
            not isinstance(voce, list) or len(voce) != 3 or any(type(valore) is not int or valore < 0 for valore in voce)
            for voce in errori_sync
        ):
            danneggiati.add("errori_sync")
        avviso_ir = cursore.get("avviso_ir")
        if avviso_ir is not None and (not isinstance(avviso_ir, list) or len(avviso_ir) != 3
                                      or any(type(valore) is not int for valore in avviso_ir)):
            danneggiati.add("avviso_ir")
    if "update" in cursore and "update_salvato_il" not in cursore:
        cursore["update_salvato_il"] = int(CURSORE.stat().st_mtime)
    if not danneggiati:
        return cursore

    for chiave in danneggiati:
        cursore.pop(chiave, None)
    if danneggiati & {"errori", "registro_errori"}:
        cursore.pop("errori", None)
        cursore.pop("registro_errori", None)
        try:
            with FILE_ERRORI.open("rb") as file:
                info = os.fstat(file.fileno())
                cursore.update(errori=0, registro_errori=[info.st_dev, info.st_ino])
                # Riparti dall'ultima riga completa: lo scanner può stare scrivendo la successiva.
                for riga in file:
                    fine_riga = cursore["errori"] + len(riga)
                    if fine_riga > info.st_size or not riga.endswith(b"\n"):
                        break
                    cursore["errori"] = fine_riga
        except FileNotFoundError:
            pass
    istante = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    copia = CURSORE.with_name(f"{CURSORE.stem}.{istante}.corrotto.json")
    copyfile(CURSORE, copia)
    scrivi_json(CURSORE, cursore)
    print(f"Cursore Telegram ripristinato. Copia originale in {copia.name}.", file=sys.stderr)
    return cursore


def limita_testo(testo, limite):
    codificato = testo.encode("utf-16-le", errors="replace")
    if len(codificato) > limite * 2:
        return codificato[:(limite - 1) * 2].decode("utf-16-le", errors="ignore").rstrip() + "…"
    return codificato.decode("utf-16-le")


def messaggio(titolo, *blocchi, limite=4096):
    corpo = "\n\n".join(blocco for blocco in blocchi if blocco)
    corpo = limita_testo(corpo, limite - len(titolo) - 2)
    return f"<b>{escape(titolo, quote=False)}</b>\n\n{escape(corpo, quote=False)}"


def configurazione():
    token = os.environ.get("CATALOGATORE_TELEGRAM_TOKEN", "").strip()
    chat_id = os.environ.get("CATALOGATORE_TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        dati = leggi_json(CONFIG)
        if not token and dati.get("file_token"):
            if not isinstance(dati["file_token"], str):
                raise ValueError("Percorso del token Telegram non valido.")
            token = (CONFIG.parent / dati["file_token"]).read_text(encoding="utf-8-sig").strip()
        chat_id = chat_id or str(dati.get("chat_id", ""))
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not re.fullmatch(r"[1-9][0-9]*", chat_id):
        return None
    return token, int(chat_id)


@lru_cache(maxsize=1)
def catalogo_pulsanti(file_cataloghi):
    return Riconoscitore([percorso for percorso, _ in file_cataloghi])


def catalogo_foto():
    file_cataloghi = tuple((percorso, percorso.stat().st_mtime_ns) for percorso in cataloghi_predefiniti())
    return catalogo_pulsanti(file_cataloghi)


def riga_verifica(riga, catalogo):
    passcode = riga.get(CODICE_CARTA, "")
    codice_ocr_ambiguo = (not riga.get("Nome carta") and not riga.get("Fonte riconoscimento")
                          and re.fullmatch(r"[0-9]{8}", passcode) and passcode == riga.get("Passcode OCR")
                          and int(passcode) in catalogo.carte)
    try:
        letture = json.loads(riga.get("Dettaglio OCR (JSON)") or "[]")
        if codice_ocr_ambiguo or not any(riga.get(campo) for campo in CAMPI_RICONOSCIMENTO):
            identita = catalogo.nomi_foto(letture)
        else:
            identita = catalogo.nomi_foto(letture, minimo=MINIMO_TITOLO_FOTO)
    except (ValueError, TypeError, AttributeError):
        identita = set()
    if codice_ocr_ambiguo and int(passcode) not in identita:
        # Le vecchie scansioni ambigue promuovevano il codice OCR a dato riconosciuto.
        riga = dict(riga, **{CODICE_CARTA: ""})
    return riga, identita


def impronta_foto(nome, data=""):
    contenuto = f"{nome}/{data}" if data else nome
    return blake2s(contenuto.encode("utf-8"), digest_size=5).hexdigest()


def impronta_carta(riga):
    nome = riga.get("File foto", "")
    trovato = NOME_FOTO.fullmatch(nome)
    return impronta_foto(nome, riga.get("Data e ora", "") if trovato and trovato[2] is None else "")


def foto_obsoleta(riga, impronta, data_foto=0):
    if impronta is not None:
        return impronta_carta(riga) != impronta
    data = riga.get("Data e ora")
    return bool(data_foto and data and data_foto < int(datetime.fromisoformat(data).timestamp()))


def tastiera_elimina(tastiera=None):
    return {"inline_keyboard": [
        *(tastiera or {}).get("inline_keyboard", ()),
        [{"text": "❌", "callback_data": "elimina"}],
    ]}


def pulsante_presente(messaggio, dato):
    return any(pulsante.get("callback_data") == dato
               for riga in messaggio.get("reply_markup", {}).get("inline_keyboard", ()) for pulsante in riga)


def registro_carta(chat_id, riga):
    if riga and re.fullmatch(ID_SCANSIONE, riga["ID scansione"]):
        return REGISTRO_CARTE_CHAT / f"{chat_id}-{riga['ID scansione']}-{impronta_carta(riga)}.json"
    return None


def memorizza_messaggi(registro, *messaggi):
    nuovi = {str(voce["message_id"]): voce.get("date", 0) for voce in messaggi
             if isinstance(voce, dict) and type(voce.get("message_id")) is int}
    if registro is not None and nuovi:
        with BLOCCO_CARTE_CHAT:
            scrivi_json(registro, leggi_json(registro) | nuovi)


def accoda_messaggi_da_eliminare(chat_id, messaggi):
    messaggi = [m for m in messaggi if isinstance(m, dict) and type(m.get("message_id")) is int]
    if messaggi:
        percorso = CODA_ARCHIVIAZIONI / f"{chat_id}-{messaggi[-1]['message_id']:020d}.comando"
        try:
            memorizza_messaggi(percorso, *messaggi)
        except (OSError, ValueError) as errore:
            registra_problema("Cancellazione dei messaggi non accodata", errore)


def pulisci_messaggi(token, chat_id, percorso):
    pendenti = {}
    for id_, data in leggi_json(percorso).items():
        try:
            elimina_messaggio(token, {"chat_id": chat_id, "message_id": int(id_)}, data)
        except (OSError, ValueError) as errore:
            registra_problema("Rimozione dei messaggi in attesa", errore)
            pendenti[id_] = data
    if pendenti:
        scrivi_json(percorso, pendenti)
    else:
        percorso.unlink(missing_ok=True)


def riga_foto(identificativo, nome=None):
    _, righe = CatalogoLocale(FILE_CATALOGO).leggi()
    riga = dict(zip(COLONNE, righe.get(identificativo, ())))
    if not riga and re.fullmatch(ID_SCANSIONE, identificativo):
        for bozza in bozze_foto(identificativo):
            if nome is None or bozza.stem == nome:
                return leggi_json(bozza)
    return riga if nome is None or riga.get("File foto") == nome else {}


def compilabile(riga):
    return bool(riga and riga.get(STATO_COPIA) != ESCLUSA and campi_mancanti(riga)
                and (not carta_capovolta(riga) or foto_recuperata(riga.get("File foto", ""))))


def lettura_ocr(riga, campo):
    valore = (riga.get(CAMPI_OCR[campo]) or "").strip()
    if not valore and campo == "Nome carta":
        # shortcut: cerca il titolo nel quarto superiore, usare un ritaglio del titolo se entrano righe estranee.
        with suppress(ValueError, TypeError, AttributeError):
            titoli = []
            for lettura in json.loads(riga.get("Dettaglio OCR (JSON)") or "[]"):
                leggibili = {testo for testo, score in lettura.get("righe", ()) if score >= .80}
                titoli.extend((lettura.get("angolo") != 60, y, testo) for testo, _, y in lettura.get("coordinate", ())
                              if 0 <= y < .25 and testo in leggibili and any(c.isalpha() for c in testo)
                              and not CODICE_GREZZO.fullmatch(testo.strip().upper()))
            if titoli:
                valore = min(titoli)[2].strip()
    return valore if len(valore.splitlines()) == 1 else ""


def verifica_foto(identificativo, nome, pagina=0, *, riga=None, gestione=False):
    if riga is None:
        riga = riga_foto(identificativo, nome)
    tasti_gestione = []
    if gestione and riga:
        azione = "ripristina" if riga.get(STATO_COPIA) == ESCLUSA else "escludi"
        dato = f"copia:{identificativo}:{azione}:{impronta_carta(riga)}"
        tasti_gestione.append([{"text": azione.capitalize(), "callback_data": dato}])
    if not compilabile(riga):
        return riga, {"tastiera": tastiera_elimina({"inline_keyboard": tasti_gestione})} if tasti_gestione else {}

    opzioni = {}
    revisione = riga.get(ESITO) == DA_RIGUARDARE
    if not carta_capovolta(riga) and not revisione:
        try:
            catalogo = catalogo_foto()
            riga, identita = riga_verifica(riga, catalogo)
            if identita or any(riga.get(campo) for campo in CAMPI_RICONOSCIMENTO):
                opzioni = opzioni_completamento(catalogo, riga, identita)
        except (OSError, ValueError, KeyError) as errore:
            registra_problema("Opzioni di catalogazione temporaneamente non disponibili", errore)

    mancanti = campi_mancanti(riga)
    impronta = impronta_carta(riga)
    ordinate = sorted(opzioni, key=lambda scelta: tuple(opzioni[scelta][campo].casefold() for campo in mancanti))
    inizio = pagina * OPZIONI_PER_PAGINA
    if pagina and inizio >= len(ordinate):
        raise ValueError("Pagina non disponibile. Riapri la foto con /fotocarta.")
    tasti = [[{"text": limita_testo(" · ".join(opzioni[id_, codice][campo] for campo in mancanti
                                                if opzioni[id_, codice][campo]), 80),
               "callback_data": f"archivia:{identificativo}:{id_}:{codice}:{impronta}"}]
             for id_, codice in ordinate[inizio:inizio + OPZIONI_PER_PAGINA]]
    navigazione = []
    if pagina:
        navigazione.append({"text": "‹ Indietro", "callback_data": f"sfoglia:{identificativo}:{pagina - 1}:{impronta}"})
    if inizio + OPZIONI_PER_PAGINA < len(ordinate):
        navigazione.append({"text": "Avanti ›", "callback_data": f"sfoglia:{identificativo}:{pagina + 1}:{impronta}"})
    if navigazione:
        tasti.append(navigazione)
    tasti.append([{"text": "Compila a mano", "callback_data": f"compila:{identificativo}:{impronta}"}])
    tasti.append([{"text": "📥 Archivia con dato mancante",
                   "callback_data": f"archivia:{identificativo}:-:-:{impronta}"}])
    if not revisione and not carta_capovolta(riga):
        tasti.append([{"text": "🟨 Da riguardare",
                       "callback_data": f"archivia:{identificativo}:rivedi:-:{impronta}"}])
    if NOME_FOTO.fullmatch(nome) and bozza_foto(nome).is_file():
        tasti.append([{"text": "🗑 Scarta scansione",
                       "callback_data": f"archivia:{identificativo}:scarta:-:{impronta}"}])
    tasti.extend(tasti_gestione)
    for etichetta, campo in CAMPI_COMPILAZIONE.items():
        if campo in mancanti and (valore := lettura_ocr(riga, campo)):
            with suppress(ValueError):
                campi_risposta(f"{etichetta}: {valore}", riga)
                tasti.append([{"text": limita_testo(f"OCR · {campo} · {valore}", 80),
                               "callback_data": f"ocr:{identificativo}:{etichetta}:{impronta}:{impronta_foto(valore)}"}])
    return riga, {"tastiera": {"inline_keyboard": tasti}}


def data_foto(riga):
    with suppress(TypeError, ValueError):
        istante = ora_di_roma(datetime.fromisoformat(riga.get("Data e ora")))
        return f"Scatto · {istante:%d/%m/%Y %H:%M:%S}"
    return ""


def titolo_foto(riga):
    if carta_capovolta(riga):
        return "Carta capovolta"
    if riga.get(ESITO) == DA_RIGUARDARE:
        return "Carta da riguardare"
    return "Carta da verificare" if compilabile(riga) else "Carta archiviata"


def didascalia_foto(titolo, identificativo, riga, opzioni, *, problema=""):
    mancanti = campi_mancanti(riga)
    trovati = [f"{campo} · {riga[campo]}" for campo in CAMPI_RICONOSCIMENTO
               if campo not in mancanti and riga.get(campo)]
    if riga.get(SCATOLA_DESTINAZIONE):
        trovati.append(f"Scatola · {riga[SCATOLA_DESTINAZIONE]}")
    if riga.get(STATO_COPIA) == ESCLUSA:
        trovati.append(f"Stato copia · {ESCLUSA}")
    if riga.get("Lingua"):
        trovati.append(f"Lingua · {riga['Lingua']}")
    etichette = dict(zip(CAMPI_RICONOSCIMENTO, ("nome", "set", "codice carta")))
    invita = ""
    if opzioni and compilabile(riga):
        tasti = opzioni["tastiera"]["inline_keyboard"]
        ha_scelte = (tasti[0][0]["callback_data"].startswith("archivia:")
                     or tasti[-1][0]["callback_data"].startswith("ocr:"))
        invita = ("Scegli · " if ha_scelte else "Manca · ") + ", ".join(etichette[c] for c in mancanti)
    scatto = data_foto(riga) if mancanti or carta_capovolta(riga) or problema else ""
    dettagli = [f"ID scansione · {identificativo}", scatto, *trovati]
    return messaggio(titolo, "\n".join(filter(None, dettagli)), problema, invita, limite=1024)


def invia_foto(token, chat_id, nome, file, didascalia, *, tastiera=None, come_documento=False, modifica=None):
    grande = come_documento or file.seek(0, 2) > 10_000_000
    file.seek(0)
    if not grande:
        try:
            with Image.open(file) as foto:
                grande = sum(foto.size) > 10_000 or max(foto.size) > 20 * min(foto.size)
        except UnidentifiedImageError:
            pass
        file.seek(0)
    metodo, campo = ("sendDocument", "document") if grande else ("sendPhoto", "photo")
    dati = {"chat_id": chat_id, "caption": didascalia, "parse_mode": "HTML",
            "reply_markup": json.dumps(tastiera or tastiera_elimina(), ensure_ascii=False)}
    if modifica is not None:
        metodo = "editMessageMedia"
        dati = {"chat_id": chat_id, "message_id": modifica, "reply_markup": dati["reply_markup"],
                "media": json.dumps({"type": "photo", "media": "attach://photo", "caption": didascalia})}
    return requests.post(
        f"https://api.telegram.org/bot{token}/{metodo}",
        data=dati,
        files={campo: (nome, file, "image/jpeg")}, timeout=15,
    )


def invia_anteprima_archiviata(token, chat_id, nome, file, didascalia, **opzioni):
    with Image.open(file) as foto, BytesIO() as anteprima:
        orientata = ImageOps.exif_transpose(foto).convert("RGB")
        orientata.save(anteprima, format="JPEG", quality=90)
        anteprima.seek(0)
        risposta = invia_foto(token, chat_id, nome, anteprima, didascalia, **opzioni)
        if risposta.status_code == 400:
            try:
                dati = risposta.json()
            except ValueError:
                return risposta
            descrizione = str(dati.get("description", "")).upper() if isinstance(dati, dict) else ""
            if any(errore in descrizione for errore in ("PHOTO_INVALID_DIMENSIONS", "IMAGE_PROCESS_FAILED")):
                anteprima.seek(0)
                return invia_foto(token, chat_id, nome, anteprima, didascalia, come_documento=True, **opzioni)
        if risposta.status_code == 413:
            orientata.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            anteprima.seek(0)
            anteprima.truncate()
            orientata.save(anteprima, format="JPEG", quality=82)
            anteprima.seek(0)
            return invia_foto(token, chat_id, nome, anteprima, didascalia, **opzioni)
        return risposta


def invia_foto_carta(token, chat_id, identificativo, *, gestione=False):
    try:
        identificativo = normalizza_id_scansione(identificativo or "")
        foto = foto_scansione(identificativo)
        bozze = bozze_foto(identificativo) if foto is None else []
    except ValueError as errore:
        return messaggio("Foto carta", str(errore), "Usa /fotocarta seguito dall’ID scansione.")
    if foto is None and not bozze:
        return messaggio("Foto carta", f"Nessun JPEG trovato per l’ID {identificativo}.")
    percorso, nome = (foto, foto.name) if foto else (bozze[0].with_suffix(".jpeg"), bozze[0].stem)
    riga, opzioni = verifica_foto(identificativo, nome, gestione=gestione)
    didascalia = didascalia_foto(titolo_foto(riga), identificativo, riga, opzioni)
    with percorso.open("rb") as file:
        risposta = invia_anteprima_archiviata(token, chat_id, nome, file, didascalia, **opzioni)
    risposta.raise_for_status()
    dati = risposta.json()
    if not dati.get("ok"):
        raise OSError("Telegram ha rifiutato la foto.")
    memorizza_messaggi(registro_carta(chat_id, riga), dati.get("result"))
    return None


def gestisci_copia_foto(token, chat_id, foto, scelta):
    identificativo, azione, impronta = scelta.split(":", 2)
    riga = riga_foto(identificativo)
    if azione not in {"escludi", "ripristina"} or not riga or foto_obsoleta(riga, impronta):
        return "Questa scelta non è più disponibile. Riapri la foto con /fotocarta."
    nome = riga.get("File foto", "")
    if NOME_FOTO.fullmatch(nome) and bozza_foto(nome).is_file():
        risolvi_bozza(nome, impronta, conserva=True)
    riga = CatalogoLocale(FILE_CATALOGO).gestisci_copia(identificativo, esclusa=azione == "escludi")
    riga, opzioni = verifica_foto(identificativo, nome, riga=riga, gestione=True)
    titolo = "Copia esclusa" if azione == "escludi" else "Copia ripristinata"
    api_telegram(token, "editMessageCaption", {
        "chat_id": chat_id, "message_id": foto["message_id"],
        "caption": didascalia_foto(titolo, identificativo, riga, opzioni), "parse_mode": "HTML",
        "reply_markup": opzioni["tastiera"],
    })
    return ""


def pagina_revisione(pagina=0):
    righe = carte_da_rivedere(CatalogoLocale(FILE_CATALOGO))
    ultima = max(0, (len(righe) - 1) // OPZIONI_PER_PAGINA)
    pagina = min(pagina, ultima)
    inizio = pagina * OPZIONI_PER_PAGINA
    pulsanti = []
    for riga in righe[inizio:inizio + OPZIONI_PER_PAGINA]:
        identificativo = riga["ID scansione"]
        scatola = riga.get(SCATOLA_DESTINAZIONE) or riga.get("Scatola", "")
        nome = riga.get("Nome carta", "") if "Nome carta" not in campi_mancanti(riga) else ""
        testo = limita_testo(" · ".join(filter(None, (identificativo, scatola, nome))), 80)
        pulsanti.append([{"text": testo, "callback_data": f"apririvedi:{identificativo}"}])
    navigazione = [{"text": "Aggiorna", "callback_data": f"rivedipagina:{pagina}"}]
    if pagina:
        navigazione.insert(0, {"text": "‹ Indietro", "callback_data": f"rivedipagina:{pagina - 1}"})
    if pagina < ultima:
        navigazione.append({"text": "Avanti ›", "callback_data": f"rivedipagina:{pagina + 1}"})
    pulsanti.append(navigazione)
    dettaglio = (f"Scansioni da verificare · {len(righe)}\nPagina {pagina + 1} di {ultima + 1}"
                 if righe else "Nessuna scansione da verificare.")
    return messaggio("Carte da rivedere", dettaglio), {"inline_keyboard": pulsanti}


def pagina_scatole(pagina=0):
    _, righe = CatalogoLocale(FILE_CATALOGO).leggi()
    scatole = defaultdict(list)
    for riga in righe.values():
        if riga[I_STATO_COPIA] != ESCLUSA and (scatola := scatola_corrente(riga)):
            scatole[scatola].append(riga)

    ultima = max(0, (len(scatole) - 1) // OPZIONI_PER_PAGINA)
    pagina = min(pagina, ultima)
    inizio = pagina * OPZIONI_PER_PAGINA
    dettaglio = [f"Scatole catalogate · {len(scatole)}" if scatole else "Nessuna scatola con copie attive."]
    if ultima:
        dettaglio[0] += f"\nPagina {pagina + 1} di {ultima + 1}"
    fonti = tuple(zip(("TCGplayer", "Cardmarket Low", "Cardmarket Avg"),
                      (COLONNE.index(colonna) for colonna in COLONNE_PREZZO), strict=True))
    indice_link_cm = COLONNE.index(LINK_CARDMARKET)
    for scatola in sorted(scatole)[inizio:inizio + OPZIONI_PER_PAGINA]:
        copie = scatole[scatola]
        riconosciute = sum(dati[ESITO] != DA_RIGUARDARE and not campi_mancanti(dati)
                          for dati in (dict(zip(COLONNE, riga)) for riga in copie))
        blocco = [f"{scatola} · Copie {len(copie)} · Riconosciute {riconosciute}"]
        for fonte, indice in fonti:
            quotate = [riga for riga in copie if NUMERO.fullmatch(riga[indice])]
            prezzi = [Decimal(riga[indice]) for riga in quotate]
            stime = sum(riga[indice_link_cm].endswith(SUFFISSO_STIMA_CARDMARKET) for riga in quotate
                        if fonte != "TCGplayer")
            dettaglio_stime = f", stime {stime}" if stime else ""
            valore = f"{sum(prezzi):.2f}".replace(".", ",") if prezzi else None
            blocco.append(f"{fonte} · {valore} € ({len(prezzi)}/{len(copie)} con prezzo{dettaglio_stime})"
                          if prezzi else f"{fonte} · Nessun prezzo")
        dettaglio.append("\n".join(blocco))

    navigazione = []
    if pagina:
        navigazione.append({"text": "‹ Indietro", "callback_data": f"scatolepagina:{pagina - 1}"})
    if pagina < ultima:
        navigazione.append({"text": "Avanti ›", "callback_data": f"scatolepagina:{pagina + 1}"})
    pulsanti = [navigazione] if navigazione else []
    pulsanti.append([{"text": "← Statistiche", "callback_data": "menu:statistiche"}])
    return messaggio("Scatole del catalogo locale", *dettaglio), {"inline_keyboard": pulsanti}


def invia_catalogo_csv(token, chat_id):
    try:
        contenuto = FILE_CATALOGO.read_bytes()
    except FileNotFoundError:
        return messaggio("Catalogo CSV", "Il file del catalogo locale non è ancora disponibile.")
    risposta = requests.post(
        f"https://api.telegram.org/bot{token}/sendDocument",
        data={"chat_id": chat_id, "reply_markup": json.dumps(tastiera_elimina(), ensure_ascii=False)},
        files={"document": (FILE_CATALOGO.name, contenuto, "text/csv")}, timeout=15,
    )
    risposta.raise_for_status()
    if not risposta.json().get("ok"):
        raise OSError("Telegram ha rifiutato il catalogo CSV.")
    return None


def inoltra_foto(token, chat_id):
    for richiesta in sorted(CARTELLA_CODA_FOTO.glob("*.da_inviare")):
        nome = richiesta.stem
        trovato = NOME_FOTO.fullmatch(nome)
        if not trovato:
            continue
        if any(richiesta.with_suffix(suffisso).exists() for suffisso in (".inviata", ".invio_fallito")):
            richiesta.unlink(missing_ok=True)
            continue
        try:
            motivo_originale = richiesta.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        motivo = motivo_foto_senza_recupero(motivo_originale)
        if not motivo and motivo_originale:
            richiesta.unlink(missing_ok=True)
            continue
        if motivo != motivo_originale:
            scrivi_atomico(richiesta, lambda file: file.write(motivo.encode("utf-8")))
        scatola, _, identificativo = trovato.groups()
        bozza = bozza_foto(nome)
        foto = bozza.with_suffix(".jpeg") if bozza.is_file() else DATI / "foto" / scatola / nome
        riga, opzioni = verifica_foto(identificativo, nome)
        if not riga:
            continue
        titolo = titolo_foto(riga)
        problema = ""
        if motivo.startswith(TITOLO_PROBLEMI_FOTO + "\n"):
            problema = motivo.partition("\n")[2]
            if titolo == "Carta archiviata" or carta_capovolta(riga):
                titolo = TITOLO_PROBLEMI_FOTO
        didascalia = didascalia_foto(titolo, identificativo, riga, opzioni, problema=problema)
        try:
            with foto.open("rb") as file:
                risposta = invia_anteprima_archiviata(token, chat_id, nome, file, didascalia, **opzioni)
        except requests.RequestException:
            raise
        except OSError as errore:
            registra_problema(f"Foto in coda non accessibile · {nome}", errore)
            continue
        if risposta.status_code in {400, 413}:
            try:
                dati = risposta.json()
            except ValueError:
                dati = {}
            dati = dati if isinstance(dati, dict) else {}
            descrizione = str(dati.get("description", "")).lower()
            # Un problema di chat o di formattazione riguarda tutta la coda.
            problema_generale = any(parola in descrizione for parola in ("chat", "bot", "caption", "entities", "button"))
            if not problema_generale and (risposta.status_code == 413 or dati.get("ok") is False):
                richiesta.replace(richiesta.with_suffix(".invio_fallito"))
                print(f"Foto rifiutata · {nome} (HTTP {risposta.status_code}).", file=sys.stderr)
                continue
        risposta.raise_for_status()
        dati = risposta.json()
        if not dati.get("ok"):
            raise OSError("Telegram ha rifiutato la foto.")
        memorizza_messaggi(registro_carta(chat_id, riga), dati.get("result"))
        richiesta.replace(richiesta.with_suffix(".inviata"))
        return


def progresso_scansione(stato):
    carte = stato.get("carte", 0)
    richieste = stato.get("totale_sessione")
    if richieste is not None:
        iniziali = stato.get("carte_iniziali")
        progresso = f"Carte scaricate nella sessione · {max(0, carte - (iniziali or 0))}/{richieste}"
        return f"{progresso}\nConteggio scatola · {carte}" if iniziali is not None else progresso
    totale = stato.get("totale_previsto")
    return f"Carte scaricate · {carte}/{totale}" if totale else f"Carte scaricate · {carte}"


def formatta_stato(stato, riepilogo=False, componenti=""):
    titolo = "Riepilogo sessione" if riepilogo else "Stato scansione"
    fase = stato.get("fase")
    if riepilogo and fase is None:
        return messaggio(titolo, "Nessuna sessione di scansione registrata.")
    _, causa = MOTIVI_FINE.get(stato.get("motivo_fine"), ("", ""))
    fine = f"Motivo fine · {causa}" if causa else ""
    errore = ""
    if stato.get("ultimo_errore"):
        data_errore = ""
        if stato.get("aggiornato"):
            data_errore = ora_di_roma(datetime.fromisoformat(stato["aggiornato"])).strftime(" · %d/%m/%Y %H:%M:%S")
        errore = f"Ultimo errore registrato{data_errore}\n{stato['ultimo_errore']}"
    if not riepilogo and fase in {None, "fermo", "errore"}:
        return messaggio(titolo, "Nessuna scansione attiva.", fine, componenti, errore)
    if not riepilogo:
        aggiornato = datetime.fromisoformat(stato["aggiornato"])
        if datetime.now().astimezone() - aggiornato > timedelta(seconds=45):
            fase = f"Aggiornamenti interrotti · ultima fase {fase}"
    carte = stato.get("carte", 0)
    carte_sessione = carte - stato.get("carte_iniziali", 0)
    totale = stato.get("totale_previsto")
    secondi = max(0, int(stato.get("secondi", 0)))
    etichetta = "Ultima fase" if riepilogo else "Fase"
    contesto = f"Scatola · {stato.get('scatola', '—')}\n{etichetta} · {fase}"
    righe = [progresso_scansione(stato), f"Tempo trascorso · {timedelta(seconds=secondi)}"]
    if riepilogo and stato.get("scatola"):
        in_coda = len(lavori_ocr(PENDENTE))
    else:
        in_coda = stato.get("coda_ocr")
    if in_coda:
        righe.insert(1, f"Carte in coda OCR · {in_coda}")
    attivi = max(0, secondi - stato.get("secondi_pausa", 0))
    if carte_sessione and attivi:
        righe.append(f"Media · {attivi / carte_sessione:.1f} s/carta · {60 * carte_sessione / attivi:.1f} carte/min")
        if not riepilogo and totale:
            restanti = max(0, totale - carte)
            righe.append(f"Tempo rimanente stimato · {timedelta(seconds=round(restanti * attivi / carte_sessione))}")
    ultima = f"Ultima carta\n{stato['ultima_carta']}" if stato.get("ultima_carta") else ""
    return messaggio(titolo, contesto, "\n".join(righe), fine, ultima, componenti, errore)


def stato_corrente(recupero=None):
    from acquisizione.ocr import cataloghi_predefiniti
    from minimonitor.counter import BLOCCO_DISPLAY, porta_display

    p_display = porta_display()
    display = "USB non rilevato"
    if p_display:
        with blocco_esclusivo(BLOCCO_DISPLAY) as libero_display:
            display = f"{p_display} · {'USB rilevato' if libero_display else 'contatore attivo'}"
    with accesso_secondario(BLOCCO_SCANNER) as verifica_priorita:
        libero = verifica_priorita is not None
        stato = leggi_json(FILE_STATO)
        attiva = stato.get("fase") not in {None, "fermo", "errore"}
        fase = ir = None
        polarita = protocollo.IR_ATTIVO
        esp32 = "in uso · telemetria in attesa"
        fotocamera = "in uso o in attesa di verifica"
        if libero:
            try:
                polarita = leggi_json(PENDENTE).get("ir_active", polarita)
                porta = porta_esp32(None)
                fase, ir = diagnostica_esp32(porta, polarita, segnala=lambda _: None,
                                              verifica_priorita=verifica_priorita)
                esp32 = f"{porta} · {fase}"
            except PrecedenzaScansione:
                return formatta_stato(leggi_json(FILE_STATO))
            except (OSError, ValueError, protocollo.ErroreESP32) as errore:
                esp32 = f"non disponibile · {errore}"
            scadenza = monotonic() + 20

            def verifica_tempo():
                verifica_priorita()
                if monotonic() >= scadenza:
                    raise TimeoutError("Nessuno scatto Android valido entro 20 s.")

            try:
                foto = fotografa(verifica_tempo, lambda _: None)
                fotocamera = f"Android USB verificato · {foto.width}×{foto.height}"
            except PrecedenzaScansione:
                return formatta_stato(leggi_json(FILE_STATO))
            except (OSError, ValueError) as errore:
                fotocamera = f"non disponibile · {errore}"
        elif recupero and monotonic() - recupero[0] <= 5:
            _, porta, fase, ir, polarita = recupero
            esp32 = f"{porta} · {fase} · recupero manuale"
            fotocamera = "a riposo durante il recupero"
        elif attiva:
            fotocamera = stato.get("fotocamera", fotocamera)
            aggiornato = datetime.fromisoformat(stato["aggiornato"])
            if datetime.now().astimezone() - aggiornato <= timedelta(seconds=5) and "esp32" in stato:
                fase, ir = stato["esp32"]
                polarita = stato.get("ir_active", polarita)
                esp32 = f"{stato.get('porta_esp32', 'online')} · {fase}"

    ir_stato = "lettura non disponibile"
    if ir is not None:
        ir_stato = f"{'occupato' if ir == polarita else 'libero'} · D0={ir}, attivo={polarita}"

    def motore(fasi):
        return ("in movimento comandato" if fase in fasi else "fermo secondo ESP32") if fase else "stato non disponibile"

    servo_attivo = {"HOMING", "RETAKE_POSITION", "RETAKE_CAPTURE", "EJECT_OPEN", "EJECT_HOME"}
    servo = ("comandato" if fase in servo_attivo else "fermo secondo ESP32") if fase else "stato non disponibile"
    if fase in {"RETAKE_POSITION", "RETAKE_CAPTURE"} and not recupero and stato.get("angolo") is not None:
        servo += f" · {stato['angolo']}°"
    elif fase == "EJECT_OPEN":
        servo += f" · {protocollo.ANGOLO_MAX}°"
    elif fase in {"HOMING", "EJECT_HOME"}:
        servo += f" · {protocollo.ANGOLO_MIN}°"
    ocr = "cataloghi locali presenti" if all(x.is_file() for x in cataloghi_predefiniti()) else "cataloghi locali mancanti"
    foglio = "configurato"
    try:
        id_foglio_configurato()
    except ValueError:
        foglio = "configurazione non valida"
    if not libero and attiva:
        ocr = stato.get("ocr", ocr)
        foglio = stato.get("foglio", foglio)
    componenti = "\n".join((
        "Componenti", f"ESP32 · {esp32}", f"IR · {ir_stato}",
        f"Motore DC · {motore({'FEED', 'STEPPER_OVERRUN', 'DC_OVERRUN', 'RECOVERY_DC', 'RECOVERY_FEED', 'MANUAL_DC'})}",
        f"Motore passo-passo · {motore({'FEED', 'STEPPER_OVERRUN', 'RECOVERY_FEED', 'MANUAL_STEPPER'})}",
        f"Servo piattaforma · {servo}", f"Fotocamera · {fotocamera}", f"Display Turing · {display}",
        f"CSV · {'presente' if FILE_CATALOGO.is_file() else 'assente'}",
        f"OCR · {ocr}", f"Google Sheets · {foglio}",
        "Scansione pendente · " + ("presente" if PENDENTE.exists() else "nessuna"),
    ))
    if libero and attiva:
        stato = {}
    return formatta_stato(stato, componenti=componenti)


def chat_autorizzata(messaggio, chat_id):
    chat = messaggio.get("chat", {})
    return chat.get("id") == chat_id and chat.get("type") == "private"


def comando_autorizzato(messaggio, chat_id):
    if not chat_autorizzata(messaggio, chat_id):
        return None
    testo = messaggio.get("text", "").strip()
    trovato = re.fullmatch(r"/([a-z0-9_]+)(?:@[A-Za-z0-9_]+)?(?:[ \t]+([^\r\n]+))?", testo)
    if trovato:
        nome = trovato[1].replace("_", "")
        if nome in {"recupera", "recuperapiattaforma"}:
            nome = "piattaforma"
        if nome == "ciclo" and trovato[2] == "recupero":
            return "ciclorecupero", None
        if nome in (COMANDI.keys() | CATEGORIE.keys()) and (trovato[2] is None or nome in PARAMETRI_COMANDI
                                or (nome == "start" and re.fullmatch(r"[A-Za-z0-9_.,-]+", trovato[2]))):
            return nome, trovato[2]
    return None


def parametri_avvio(testo, scatola):
    campi = testo.split()
    if scatola is None:
        if len(campi) != 2:
            raise ValueError("Indica il codice della scatola seguito dal numero di carte da scansionare o da auto.")
        scatola = valida_scatola(campi.pop(0))
    if len(campi) == 1:
        valore = campi[0].lower()
        if valore == "auto":
            return scatola, None
        if valore.isdecimal() and (totale := int(valore)) > 0:
            return scatola, totale
    raise ValueError("Indica quante carte vuoi scansionare con un numero intero positivo oppure scrivi auto.")


def id_foto_risposta(ricevuto, token):
    foto = ricevuto.get("reply_to_message", {})
    autore = foto.get("from", {})
    jpeg = foto.get("photo") or foto.get("document", {}).get("mime_type") == "image/jpeg"
    if (jpeg and not foto.get("forward_origin") and autore.get("is_bot")
            and str(autore.get("id")) == token.partition(":")[0]):
        trovato = re.search(rf"^ID scansione · ({ID_SCANSIONE})$", foto.get("caption", ""), re.MULTILINE)
        if trovato:
            return trovato[1]
    return None


def dati_risposta_compilazione(ricevuto, token):
    richiesta = ricevuto.get("reply_to_message", {})
    autore = richiesta.get("from", {})
    if (richiesta.get("forward_origin") or not autore.get("is_bot")
            or str(autore.get("id")) != token.partition(":")[0]):
        return None, None
    trovato = re.search(rf"^ID scansione · ({ID_SCANSIONE}) / ([0-9a-f]{{10}})$",
                        richiesta.get("text", ""), re.MULTILINE)
    return trovato.groups() if trovato else (None, None)


def campi_risposta(testo, riga):
    if riga.get(STATO_COPIA) == ESCLUSA:
        raise ValueError("Ripristina la copia prima di correggerla.")
    if carta_capovolta(riga) and not foto_recuperata(riga.get("File foto", "")):
        raise ValueError("Carta capovolta già archiviata.")
    mancanti = campi_mancanti(riga)
    if not mancanti:
        raise ValueError("I campi nome, set e identificativo sono già compilati.")
    righe = testo.strip().splitlines()
    if not righe:
        raise ValueError(ISTRUZIONI_CORREZIONE)
    campi = {}
    for riga_testo in righe:
        chiave, _, valore = riga_testo.partition(":")
        campo = CAMPI_COMPILAZIONE.get(chiave.strip().lower())
        if campo is None and len(mancanti) == len(righe) == 1:
            campo, valore = mancanti[0], riga_testo
        if campo is None:
            raise ValueError(f"Campi mancanti · {', '.join(mancanti)}.\n\n{ISTRUZIONI_CORREZIONE}")
        if campo not in mancanti or campo in campi:
            raise ValueError(f"Indica una sola volta ciascun campo mancante. Mancano · {', '.join(mancanti)}.")
        valore = valore.strip()
        if not valore:
            raise ValueError(f"Inserisci un valore per {campo}.")
        if campo == "Codice set":
            valore = valore.upper()
            if not re.fullmatch(r"[A-Z0-9]{2,9}-[A-Z0-9]{2,7}", valore):
                raise ValueError("Scrivi il codice set stampato sulla carta, per esempio LOB-EN005.")
        if campo == CODICE_CARTA and not re.fullmatch(r"[0-9]{8}", valore):
            raise ValueError("Scrivi l’identificativo della carta con 8 cifre, inclusi gli zeri iniziali.")
        campi[campo] = valore
    return campi


def completa_foto(identificativo, testo="", *, impronta=None, data_foto=0, scelta_ocr=None):
    completa = False

    def da_salvare(riga):
        nonlocal completa
        if foto_obsoleta(riga, impronta, data_foto):
            raise ValueError("Questa foto non corrisponde più alla scansione nel catalogo.")
        risposta = testo
        if scelta_ocr is not None:
            etichetta, firma = scelta_ocr
            campo = CAMPI_COMPILAZIONE[etichetta]
            valore = lettura_ocr(riga, campo)
            if not valore or impronta_foto(valore) != firma:
                raise ValueError("La lettura OCR è cambiata. Riapri la foto con /fotocarta.")
            if riga.get(campo) == (valore.upper() if campo == "Codice set" else valore):
                completa = not campi_mancanti(riga)
                return {}
            risposta = f"{etichetta}: {valore}"
        campi = campi_risposta(risposta, riga)
        completa = not campi_mancanti(riga | campi)
        return campi

    try:
        catalogo = CatalogoSincronizzato(CatalogoLocale(FILE_CATALOGO), CatalogoGoogle.da_ambiente())
        riga = riga_foto(identificativo)
        nome = riga.get("File foto", "")
        if NOME_FOTO.fullmatch(nome) and bozza_foto(nome).is_file():
            da_salvare(riga)
            risolvi_bozza(nome, impronta_carta(riga), conserva=True)
        catalogo.completa(identificativo, da_salvare)
    except ValueError as errore:
        return messaggio("Verifica i campi", str(errore)), False
    except Exception as errore:
        if scelta_ocr is not None and (isinstance(errore, CatalogoOccupato) or errore_sheets_temporaneo(errore)):
            raise
        registra_problema("Correzione della carta interrotta", errore)
        riprova = ("Tocca di nuovo il pulsante OCR." if scelta_ocr is not None
                   else "Rispondi di nuovo alla foto con gli stessi valori.")
        return messaggio("Salvataggio da riprovare", riprova), False
    return None, completa


def pulsante_della_foto(token, foto, identificativo, dato):
    return (id_foto_risposta({"reply_to_message": foto}, token) == identificativo
            and pulsante_presente(foto, dato))


def chiedi_compilazione_foto(token, chat_id, foto, scelta):
    identificativo, _, impronta = scelta.partition(":")
    riga = riga_foto(identificativo)
    if not compilabile(riga) or impronta_carta(riga) != impronta:
        return "Questa foto non ha più campi da compilare."
    campi = ", ".join(campi_mancanti(riga))
    inviato = api_telegram(token, "sendMessage", {
        "chat_id": chat_id, "text": messaggio("Compila i dati della carta",
                                             f"ID scansione · {identificativo} / {impronta}",
                                             f"Campi mancanti · {campi}",
                                             "Rispondi a questo messaggio con il valore oppure usa nome:, set: e id: su righe separate."),
        "parse_mode": "HTML", "reply_parameters": {"message_id": foto["message_id"]},
        "reply_markup": {"force_reply": True},
    })
    memorizza_messaggi(registro_carta(chat_id, riga), foto, inviato)
    return ""


def compila_foto_da_ocr(token, chat_id, foto, scelta):
    parti = scelta.split(":")
    if len(parti) != 4:
        return "Lettura OCR non disponibile per questa foto."
    identificativo, etichetta, impronta, firma = parti
    if etichetta not in CAMPI_COMPILAZIONE or not re.fullmatch(r"[0-9a-f]{10}:[0-9a-f]{10}", f"{impronta}:{firma}"):
        return "Lettura OCR non disponibile per questa foto."
    if not pulsante_della_foto(token, foto, identificativo, f"ocr:{scelta}"):
        return "Opzione non disponibile per questa foto."
    percorso = CODA_ARCHIVIAZIONI / f"{chat_id}-{foto['message_id']:020d}-{etichetta}-{firma}.json"
    if not percorso.exists():
        scrivi_json(percorso, {"id": identificativo, "impronta": impronta, "scelta_ocr": [etichetta, firma],
                             "messaggio": foto["message_id"], "fase": "ocr",
                             "gestione": pulsante_presente(foto, f"copia:{identificativo}:escludi:{impronta}")})
    return ""


def inoltra_compilazione_ocr(token, chat_id, percorso, dati):
    identificativo, impronta = dati["id"], dati["impronta"]
    riga = riga_foto(identificativo)
    if not riga or foto_obsoleta(riga, impronta):
        percorso.unlink()
        return
    try:
        errore, _ = completa_foto(identificativo, impronta=impronta, scelta_ocr=dati["scelta_ocr"])
    except Exception as errore:
        if not (isinstance(errore, CatalogoOccupato) or errore_sheets_temporaneo(errore)):
            raise
        scrivi_json(percorso, dict(dati, ritenta_dopo_sync=time_ns()))
        return
    riga = riga_foto(identificativo)
    if errore:
        inviato = api_telegram(token, "sendMessage", {
            "chat_id": chat_id, "text": errore, "parse_mode": "HTML",
            "reply_parameters": {"message_id": dati["messaggio"], "allow_sending_without_reply": True},
        })
        memorizza_messaggi(registro_carta(chat_id, riga), inviato)
    else:
        riga, opzioni = verifica_foto(identificativo, riga.get("File foto", ""), riga=riga, gestione=dati["gestione"])
        api_telegram(token, "editMessageCaption", {
            "chat_id": chat_id, "message_id": dati["messaggio"],
            "caption": didascalia_foto(titolo_foto(riga), identificativo, riga, opzioni), "parse_mode": "HTML",
            "reply_markup": opzioni.get("tastiera") or tastiera_elimina(),
        }, ignora_messaggio_assente=True)
    percorso.unlink()


def sfoglia_foto(token, chat_id, foto, scelta):
    identificativo, _, resto = scelta.partition(":")
    pagina, _, impronta = resto.partition(":")
    if not re.fullmatch(r"[0-9]{1,6}", pagina) or not pulsante_della_foto(token, foto, identificativo, f"sfoglia:{scelta}"):
        return "Pagina non disponibile per questa foto."
    riga = riga_foto(identificativo)
    nome = riga.get("File foto", "")
    if not nome or impronta_carta(riga) != impronta:
        return "Questa foto non corrisponde più alla scansione nel catalogo."
    gestione = pulsante_presente(foto, f"copia:{identificativo}:escludi:{impronta}")
    _, opzioni = verifica_foto(identificativo, nome, int(pagina), riga=riga, gestione=gestione)
    api_telegram(token, "editMessageReplyMarkup", {"chat_id": chat_id, "message_id": foto["message_id"],
                                                  "reply_markup": opzioni.get("tastiera") or tastiera_elimina()})
    return ""


def archivia_foto_con_pulsante(token, chat_id, foto, scelta):
    identificativo, _, resto = scelta.partition(":")
    passcode, _, resto = resto.partition(":")
    codice, _, impronta = resto.partition(":")
    incompleta = passcode == codice == "-"
    revisione = passcode == "rivedi" and codice == "-"
    scarto = passcode == "scarta" and codice == "-"
    if (not pulsante_della_foto(token, foto, identificativo, f"archivia:{scelta}")
            or not re.fullmatch(r"[0-9a-f]{10}", impronta)
            or (not (incompleta or revisione or scarto) and (not re.fullmatch(r"[0-9]{8,10}", passcode)
                                   or not (codice == "-" or CODICE_GREZZO.fullmatch(codice))))):
        return "Opzione non disponibile per questa foto."

    percorso = CODA_ARCHIVIAZIONI / f"{chat_id}-{foto['message_id']:020d}.json"
    iniziale = percorso.with_suffix(".da_rimuovere")
    if percorso.exists() or percorso.with_suffix(".conclusa").exists():
        return None
    riga = riga_foto(identificativo)
    nome = riga.get("File foto", "")
    trovato = NOME_FOTO.fullmatch(nome)
    if not trovato or trovato[3] != identificativo or impronta_carta(riga) != impronta:
        return "Questa foto non corrisponde più alla scansione nel catalogo."
    if riga.get(STATO_COPIA) == ESCLUSA:
        return "Ripristina la copia prima di correggerla."
    if carta_capovolta(riga) and not (incompleta and foto_recuperata(nome)):
        return "Carta capovolta già archiviata."
    if scarto and not bozza_foto(nome).is_file():
        return "La scansione è già uscita dalla revisione."

    dati = {"id": identificativo, "nome": nome, "impronta": impronta, "scelta": [passcode, codice],
            "messaggio": foto["message_id"], "data": foto.get("date", 0), "fase": "scarta" if scarto else "rimuovi"}
    if not iniziale.exists():
        scrivi_json(iniziale, dati)
    else:
        dati = leggi_json(iniziale)
    try:
        if dati["fase"] == "rimuovi":
            rimuovi_foto_da_archiviare(token, chat_id, iniziale, dati)
    except (OSError, ValueError) as errore:
        registra_problema("Rimozione della foto in attesa, riprovo", errore)
    iniziale.replace(percorso)
    return None


def rimuovi_foto_da_archiviare(token, chat_id, percorso, dati):
    destinazione = {"chat_id": chat_id, "message_id": dati["messaggio"]}
    rimossa = elimina_messaggio(token, destinazione, dati["data"])
    avanzati = dict(dati, fase="salva", rimossa=rimossa)
    scrivi_json(percorso, avanzati)
    dati.update(avanzati)


def risolvi_bozza(nome, impronta, *, conserva):
    percorso = bozza_foto(nome)
    jpeg = percorso.with_suffix(".jpeg")
    if conserva and not percorso.is_file():
        return
    locale = CatalogoLocale(FILE_CATALOGO)
    with locale.allineamento(attesa=10):
        riga = leggi_json(percorso)
        if not riga:
            return True
        if riga.get("File foto") != nome or impronta_carta(riga) != impronta:
            if not conserva:
                return False
            raise ValueError("La foto in attesa è cambiata.")
        if conserva:
            originale = jpeg.read_bytes()
            locale.registra(riga, consenti_esistente=True)
            salva_foto(originale, riga["Scatola"], riga["ID scansione"], cartella=DATI / "foto")
        else:
            identificativo = NOME_FOTO.fullmatch(nome)[3]
            if identificativo in locale.leggi()[1]:
                return False
            for suffisso in ("da_inviare", "inviata", "invio_fallito"):
                riprova_permesso((CARTELLA_CODA_FOTO / f"{nome}.{suffisso}").unlink, missing_ok=True)
        for file in ((percorso, jpeg) if conserva else (jpeg, percorso)):
            riprova_permesso(file.unlink, missing_ok=True)
    return True


def salva_scelta_foto(dati):
    def campi(riga):
        if riga.get("File foto") != dati["nome"] or carta_capovolta(riga) or riga.get(STATO_COPIA) == ESCLUSA:
            raise ValueError("La scansione nel catalogo è cambiata.")
        catalogo = catalogo_foto()
        riga, identita = riga_verifica(riga, catalogo)
        scelta = tuple(dati["scelta"])
        opzione = opzioni_completamento(catalogo, riga, identita, scelta=scelta).get(scelta)
        if opzione is None:
            raise ValueError("Questa opzione non è più compatibile con la carta.")
        return {campo: opzione[campo] for campo in campi_mancanti(riga) if opzione[campo]}

    catalogo = CatalogoSincronizzato(CatalogoLocale(FILE_CATALOGO), CatalogoGoogle.da_ambiente())
    if dati["scelta"] == ["rivedi", "-"]:
        catalogo.segna_da_riguardare(dati["id"], dati["nome"])
    else:
        catalogo.completa(dati["id"], campi, attesa=10, pubblica=True)


def inoltra_archiviazioni(token, chat_id):
    for percorso in REGISTRO_CARTE_CHAT.glob(f"{chat_id}-*.pulizia"):
        try:
            pulisci_messaggi(token, chat_id, percorso)
        except (OSError, ValueError) as errore:
            registra_problema("Coda di pulizia della carta in attesa", errore)
    for percorso in sorted(CODA_ARCHIVIAZIONI.glob(f"{chat_id}-*.json")):
        try:
            dati = leggi_json(percorso)
            dopo = dati.get("ritenta_dopo_sync")
            if dopo is not None and ultima_sincronizzazione(FILE_CATALOGO) <= dopo:
                continue
            if dati["fase"] == "ocr":
                inoltra_compilazione_ocr(token, chat_id, percorso, dati)
                continue
            if dati["fase"] == "scarta":
                if not risolvi_bozza(dati["nome"], dati["impronta"], conserva=False):
                    percorso.unlink()
                    continue
                dati["fase"] = "scartata"
                scrivi_json(percorso, dati)
            if dati["fase"] == "scartata":
                destinazione = {"chat_id": chat_id, "message_id": dati["messaggio"]}
                if not elimina_messaggio(token, destinazione, dati["data"]):
                    api_telegram(token, "editMessageCaption", dict(
                        destinazione, caption="Scansione scartata", reply_markup=tastiera_elimina(),
                    ))
                with BLOCCO_CARTE_CHAT:
                    registro = REGISTRO_CARTE_CHAT / f"{chat_id}-{dati['id']}-{dati['impronta']}.json"
                    if registro.exists():
                        registro.replace(registro.with_suffix(".pulizia"))
                percorso.unlink()
                continue
            if dati["fase"] == "rimuovi":
                rimuovi_foto_da_archiviare(token, chat_id, percorso, dati)
            identificativo, nome = dati["id"], dati["nome"]
            riga = riga_foto(identificativo, nome)
            if (not riga or dati.get("impronta", impronta_carta(riga)) != impronta_carta(riga)
                    or (carta_capovolta(riga) and not foto_recuperata(nome))):
                percorso.replace(percorso.with_suffix(".conclusa"))
                continue
            incompleta = dati["scelta"] == ["-", "-"]
            destinazione = {"chat_id": chat_id, "message_id": dati["messaggio"]}
            if dati["fase"] == "salva":
                dati.pop("ritenta_dopo_sync", None)
                try:
                    risolvi_bozza(nome, dati.get("impronta"), conserva=True)
                    if not incompleta:
                        salva_scelta_foto(dati)
                except Exception as errore:
                    registra_problema("Catalogazione tramite pulsante interrotta", errore)
                    if isinstance(errore, CatalogoOccupato) or errore_sheets_temporaneo(errore):
                        if not incompleta:
                            dati["ritenta_dopo_sync"] = time_ns()
                            scrivi_json(percorso, dati)
                        continue
                    dati["fase"] = "riproponi"
                else:
                    dati["fase"] = "archiviata"
                scrivi_json(percorso, dati)
            if dati["fase"] == "riproponi":
                riga, opzioni = verifica_foto(identificativo, nome)
                if not opzioni:
                    percorso.replace(percorso.with_suffix(".conclusa"))
                    continue
                didascalia = didascalia_foto("Carta ancora da aggiornare", identificativo, riga, opzioni)
                if not dati["rimossa"]:
                    api_telegram(token, "editMessageCaption", dict(
                        destinazione, caption=didascalia, parse_mode="HTML",
                        reply_markup=opzioni["tastiera"],
                    ))
                    percorso.unlink()
                    continue
                trovato = NOME_FOTO.fullmatch(nome)
                bozza = bozza_foto(nome)
                foto = bozza.with_suffix(".jpeg") if bozza.is_file() else DATI / "foto" / trovato[1] / nome
                with foto.open("rb") as file:
                    risposta = invia_anteprima_archiviata(token, chat_id, nome, file, didascalia, **opzioni)
                risposta.raise_for_status()
                dati_invio = risposta.json()
                if not dati_invio.get("ok"):
                    raise OSError("Telegram ha rifiutato la foto da riproporre.")
                memorizza_messaggi(registro_carta(chat_id, riga), dati_invio.get("result"))
            elif not dati["rimossa"]:
                titolo = ("Carta da riguardare" if dati["scelta"] == ["rivedi", "-"] else
                          "Carta archiviata con dato mancante" if incompleta else "Carta archiviata")
                api_telegram(token, "editMessageCaption", dict(
                    destinazione, caption=f"{titolo}\n\nID scansione · {identificativo}", reply_markup=tastiera_elimina(),
                ))
            percorso.replace(percorso.with_suffix(".conclusa"))
        except (OSError, ValueError, KeyError) as errore:
            registra_problema("Archiviazione della foto in attesa, riprovo", errore)


def elimina_messaggio(token, destinazione, data):
    if data and time() - data >= LIMITE_CANCELLAZIONE_TELEGRAM:
        return False
    try:
        api_telegram(token, "deleteMessage", destinazione)
    except HTTPError as errore:
        if errore.code != 400:
            raise
        with errore:
            dettaglio = json.load(errore).get("description", "").lower()
        if "message can't be deleted" in dettaglio:
            return False
        if "message to delete not found" not in dettaglio:
            raise
    return True


def evento_errore(riga):
    try:
        evento = json.loads(riga)
    except ValueError:
        return None
    if isinstance(evento, dict) and all(isinstance(evento.get(campo), str) for campo in ("data", "fase", "messaggio")):
        return evento


def testo_errore(evento):
    data = evento["data"]
    with suppress(ValueError):
        data = ora_di_roma(datetime.fromisoformat(data)).strftime("%d/%m/%Y · %H:%M:%S")
    dettaglio = evento["messaggio"]
    if evento["fase"].startswith("OCR scansione ") and dettaglio.startswith("ONNXRuntimeError: Traceback"):
        dettaglio = "Il motore OCR ha interrotto l’elaborazione. La scansione è stata conservata in coda."
    return f"{data}\nFase · {evento['fase']}\n{dettaglio}"


def errori_recenti():
    ultimi = deque(maxlen=3)
    try:
        with FILE_ERRORI.open("rb") as file:
            for riga in file:
                if riga.endswith(b"\n") and (evento := evento_errore(riga)):
                    ultimi.append(limita_testo(testo_errore(evento), 1200))
    except FileNotFoundError:
        pass
    if not ultimi:
        return messaggio("Errori recenti", "Nessun errore registrato.")
    return messaggio("Errori recenti", *reversed(ultimi))


def terminali_recenti(token):
    titolo = "Terminali"
    righe = [f"{nome} · {riga.replace(token, '[token omesso]')}"
             for nome, riga in ultime_righe_terminali().items()]
    if not righe:
        return messaggio(titolo, "Avvia l’app con Avvia catalogatore.cmd per leggere i terminali.")
    limite_righe = 4096 - len(titolo) - 2 * len(righe)
    if sum(len(riga.encode("utf-16-le")) for riga in righe) > limite_righe * 2:
        per_riga = limite_righe // len(righe)
        righe = [limita_testo(riga, per_riga) for riga in righe]
    return messaggio(titolo, *righe)


def risposta_comando(comando):
    if comando == "catalogo":
        id_foglio = quote(id_foglio_configurato(), safe="")
        return messaggio("Catalogo su Google Sheets", f"https://docs.google.com/spreadsheets/d/{id_foglio}/edit")
    if comando == "status":
        return stato_corrente()
    if comando == "riepilogo":
        return formatta_stato(leggi_json(FILE_STATO), riepilogo=True)
    if comando == "codaocr":
        return messaggio("Coda OCR", f"Carte in coda · {len(lavori_ocr(PENDENTE))}")
    if comando == "turing":
        from minimonitor.counter import MIN_DIGITS, leggi_contatori

        scatola, scaricate, riconosciute = leggi_contatori(FILE_STATO, COUNT_SHEETS, FILE_CATALOGO)
        righe = [f"Scatola · {scatola}" if scatola else "Tutte le scatole"]
        for etichetta, numero in (("Carte scaricate", scaricate), ("Riconosciute su Google Sheets", riconosciute)):
            valore = "Non disponibile" if numero is None else f"{numero:0{MIN_DIGITS}d}"
            righe.append(f"{etichetta} · {valore}")
        return messaggio("Display Turing", "\n".join(righe))
    if comando == "ultima":
        _, righe = CatalogoLocale(FILE_CATALOGO).leggi()
        if not righe:
            return messaggio("Ultima carta", "Nessuna carta catalogata.")
        indice_data = COLONNE.index("Data e ora")
        ultima = max(reversed(righe.values()), key=lambda riga: riga[indice_data])
        riga = dict(zip(COLONNE, ultima))
        riga["Scatola"] = riga[SCATOLA_DESTINAZIONE] or riga["Scatola"]
        campi = ("Nome carta", "Codice set", CODICE_CARTA, "ID scansione", "Scatola")
        dettagli = [f"{campo} · {riga[campo] or '—'}" for campo in campi]
        if riga["Set"]:
            dettagli.insert(2, f"Set · {riga['Set']}")
        if riga["Esito riconoscimento"]:
            dettagli.append(riga["Esito riconoscimento"])
        return messaggio("Ultima carta", "\n".join(dettagli))
    if comando == "pendente":
        dati = leggi_json(PENDENTE)
        in_coda = lavori_ocr(PENDENTE)
        if not dati and not in_coda:
            return messaggio("Scansione pendente", "Nessuna scansione pendente.")
        campi = {"id": "ID scansione", "scatola": "Scatola", "fase": "Fase", "destinazione": "Destinazione",
                 "foto": "Foto", "motivo_verifica": "Verifica OCR"}
        dettagli = [f"{nome} · {dati[campo]}" for campo, nome in campi.items() if dati.get(campo)]
        if (successiva := dati.get("successiva")) and successiva.get("fase") != "nessuna carta":
            dettagli.append(f"Carta successiva · {successiva['fase']}. Controlla la piattaforma prima di ripartire.")
        if in_coda:
            dettagli.append(f"Carte in coda OCR · {len(in_coda)}. Il bot le elabora anche a scanner fermo.")
        return messaggio("Scansione pendente", "\n".join(dettagli) or "Dettagli della scansione non disponibili.")
    if comando == "errori":
        return errori_recenti()


def esegui_aggiornamento_prezzi(invio, preventivi, prezzi=None, automatica=False):
    def pubblica(proposte):
        prezzi.send(proposte)
        aggiornate, dettaglio = prezzi.recv()
        if aggiornate is None:
            raise ValueError(dettaglio)
        return aggiornate

    with invio:
        dettaglio = None
        try:
            from catalogo.manutenzione import aggiorna_valori

            if prezzi is not None and not automatica:
                # Attendi il giro ordinario prima di leggere le correzioni manuali nel CSV.
                pubblica(None)
            risultato = aggiorna_valori(preventivi, pubblica=pubblica if prezzi is not None else None)
            aggiornate, esaminate = risultato
            print(f"Prezzi aggiornati · {aggiornate} su {esaminate} righe.", flush=True)
        except Exception as errore:
            registra_problema("Operazione aggiorna_valori interrotta", errore)
            risultato = None
            dettaglio = str(errore) if isinstance(errore, ValueError) else "Controlla il terminale e riprova."
        invio.send((preventivi, risultato, dettaglio))


def accoda_fine_scansione(testo):
    richiesta = CODA_FINE_SCANSIONI / f"{time_ns()}-{token_hex(4)}.json"
    scrivi_json(richiesta, {"testo": testo})


def inoltra_fine_scansioni(invia):
    richiesta = min(CODA_FINE_SCANSIONI.glob("*.json"), default=None)
    if richiesta is not None:
        invia(leggi_json(richiesta)["testo"])
        richiesta.unlink()


def ritaglio_chat(foto, precedente, token, chat_id, arresto, invio):
    base = foto.convert("RGB")
    base.thumbnail((1280, 1280))
    area = precedente or (0, 0, 1, 1)
    passo = .01
    mess = None
    scadenza = monotonic() + 300
    try:
        while monotonic() < scadenza and not arresto.is_set():
            versione = token_hex(4)

            def tasto(testo, comando):
                return {"text": testo, "callback_data": f"crop:{versione}:{comando}"}

            righe = [[tasto(f"{nome} {meno}", f"{i}-"), tasto(f"{nome} {piu}", f"{i}+")]
                     for i, (nome, meno, piu) in enumerate((
                         ("Sinistra", "←", "→"), ("Alto", "↑", "↓"),
                         ("Destra", "←", "→"), ("Basso", "↑", "↓")))]
            righe.append([tasto("Passo 5%" if passo == .01 else "Passo 1%", "passo"),
                          tasto("Ripristina", "reset")])
            righe.append([tasto("✅ Salva ritaglio", "salva")])
            anteprima = base.copy()
            disegno = ImageDraw.Draw(anteprima)
            x, y, dx, dy = area_pixel(area, base.size)
            bordo = (x, y, dx - 1, dy - 1)
            disegno.rectangle(bordo, outline="black", width=6)
            disegno.rectangle(bordo, outline="lime", width=4)
            testo = (f"Ritaglio a 60° · passo {passo:.0%}\n"
                     "Sposta i bordi verdi fino a includere tutta la carta. Salva entro 5 minuti o usa /stopscan.")
            with BytesIO() as file:
                anteprima.save(file, "JPEG", quality=90)
                risposta = invia_foto(token, chat_id, "ritaglio.jpg", file, testo,
                                      tastiera={"inline_keyboard": righe},
                                      modifica=mess["message_id"] if mess else None)
            if not risposta.ok or not (messaggio_foto := risposta.json().get("result")):
                raise OSError("Telegram non ha aggiornato il ritaglio.")
            mess = messaggio_foto
            invio.send(("crop", mess["message_id"], versione))
            while monotonic() < scadenza and not arresto.is_set():
                if not invio.poll(.3):
                    continue
                revisione, comando = invio.recv()
                if revisione != versione:
                    continue
                if comando == "salva":
                    return valida_area(area)
                if comando == "passo":
                    passo = .05 if passo == .01 else .01
                elif comando == "reset":
                    area = precedente or (0, 0, 1, 1)
                elif re.fullmatch(r"[0-3][+-]", comando):
                    i = int(comando[0])
                    nuova = list(area)
                    nuova[i] = min(1, max(0, area[i] + (passo if comando[1] == "+" else -passo)))
                    with suppress(ValueError):
                        area = valida_area(nuova)
                break
        raise OSError("Calibrazione interrotta da /stopscan." if arresto.is_set() else "Tempo della calibrazione scaduto.")
    finally:
        if mess:
            invio.send(mess)


def esegui_acquisizione(scatola, totale, arresto, invio, calibrazione):
    from ciclo_scansione import RecuperoIREsaurito, avvia_scansione
    from telegram.calibrazione import seleziona_area

    token, chat_id, conserva = calibrazione[:3]

    def ritaglio(foto, area_precedente):
        if conserva is None:
            if area_precedente is None:
                raise ValueError("Ritaglio assente. Ripeti la calibrazione.")
            return area_precedente
        if calibrazione[3:] == ("chat",):
            return ritaglio_chat(foto, area_precedente, token, chat_id, arresto, invio)
        inviato = None

        def annuncia(url):
            nonlocal inviato
            inviato = api_telegram(token, "sendMessage", {
                "chat_id": chat_id, "text": "Seleziona il ritaglio a 60° per avviare la scansione.",
                "reply_markup": {"inline_keyboard": [[{"text": "Apri calibrazione", "web_app": {"url": url}}]]},
            })
        try:
            area = seleziona_area(foto, token, chat_id, annuncia, area_precedente=area_precedente,
                                  arresto_richiesto=arresto.is_set)
            if area is not None:
                return area
            if arresto.is_set():
                raise OSError("Calibrazione interrotta da /stopscan.")
            return ritaglio_chat(foto, area_precedente, token, chat_id, arresto, invio)
        finally:
            if inviato is not None:
                invio.send(inviato)

    avviata = False

    def pronto():
        nonlocal avviata
        avviata = True
        invio.send(True)
        stima = ""
        if totale is not None:
            scaricate = 0
            media = 20
            with suppress(OSError, ValueError):
                stato = leggi_json(FILE_STATO)
                scaricate = max(0, stato.get("carte", 0) - stato.get("carte_iniziali", 0))
            with suppress(OSError):
                carte_misurate, secondi_misurati = tempi_scansione()
                if carte_misurate:
                    media = secondi_misurati / carte_misurate
            restanti = max(0, totale - scaricate)
            with suppress(OverflowError, OSError, ValueError):
                durata = round(restanti * media)
                ore, secondi = divmod(durata, 3600)
                minuti, secondi = divmod(secondi, 60)
                fine = datetime.fromtimestamp(time() + durata, FUSO_ROMA)
                stima = (f"Tempo previsto · {ore}:{minuti:02d}:{secondi:02d} "
                         f"({restanti} da scansionare × {round(media, 1):g} s)\n"
                         f"Fine prevista · {fine:%d/%m/%Y %H:%M:%S}")
        obiettivo = f"Carte previste per la sessione · {totale}" if totale is not None else ""
        invio.send(messaggio("Scansione avviata", f"Scatola · {scatola}", obiettivo, stima))

    def recupero(riuscito):
        testo = None if riuscito else messaggio(
            "Sensore IR occupato",
            f"Il recupero automatico prova fino a {protocollo.RECUPERO_SOLO_DC_MAX} volte con solo DC, "
            f"poi fino a {protocollo.RECUPERO_MAX} con DC e stepper.",
            "Se l’IR resta occupato a scanner fermo, usa /ciclorecupero.",
        )
        invio.send(("recupero_ir", testo))

    with invio:
        precedente = None
        errore = None
        recupero_esaurito = False
        try:
            precedente = leggi_json(FILE_STATO).get("sessione")
            avvia_scansione(scatola, totale=totale, arresto_richiesto=arresto.is_set,
                            pronto=pronto, avviso_recupero=recupero, seleziona_crop=ritaglio,
                            conserva_calibrazione=conserva is not False, revisione_telegram=True, totale_sessione=True,
                            sincronizzazione_in_background=True)
        except Exception as eccezione:
            errore = str(eccezione)
            recupero_esaurito = isinstance(eccezione, RecuperoIREsaurito)
            registra_problema("Sessione avviata da Telegram terminata con errore", eccezione)
        try:
            stato = leggi_json(FILE_STATO)
        except (OSError, ValueError):
            stato = {}
        if stato.get("sessione") == precedente or stato.get("scatola", scatola) != scatola:
            stato = {}
        motivo = stato.get("motivo_fine") or ("errore" if errore is not None else "arresto_richiesto")
        if motivo == "totale_raggiunto" and not avviata:
            invio.send(True)
        titolo, causa = MOTIVI_FINE.get(motivo, MOTIVI_FINE["errore"])
        fine = (ora_di_roma(datetime.fromisoformat(stato["aggiornato"])) if stato.get("aggiornato")
                else datetime.now(FUSO_ROMA))
        riepilogo = [f"Scatola · {scatola}", f"Fine · {fine:%d/%m/%Y %H:%M:%S}"]
        if "carte" in stato:
            riepilogo.append(progresso_scansione(stato))
        if stato.get("coda_ocr"):
            riepilogo.append(f"Carte in coda OCR alla fine · {stato['coda_ocr']}")
        dettaglio = causa if recupero_esaurito else stato.get("ultimo_errore") or errore or causa
        testo = messaggio(titolo, "\n".join(riepilogo), dettaglio)
        try:
            accoda_fine_scansione(testo)
        except OSError as eccezione:
            registra_problema("Salvataggio dell’avviso di fine scansione non riuscito", eccezione)
            invio.send(testo)


class ControlloScansione:
    def __init__(self, *, prezzi=None):
        self.lavoro = None
        self.lavoro_foto = None
        self.lavoro_stato = None
        self.lavoro_catalogo = None
        self.lavoro_prezzi = None
        self.stato_recupero = None
        ora = monotonic()
        self.prossimo_aggiornamento = ora + INTERVALLO_VALORI
        self.prossime_nuove_carte = ora + INTERVALLO_NUOVE_CARTE
        self.preventivi = {}
        self.prezzi = prezzi
        self.arresto = get_context("spawn").Event()
        self.ritaglio_attivo = None
        self.avvisi = deque()
        self.arresti_in_attesa = []

    def avvia(self, scatola, totale, calibrazione, *, eseguito=None):
        if (self.lavoro is not None and self.lavoro.is_alive()) or scansione_prenotata(BLOCCO_SCANNER):
            return messaggio("Scansione già attiva", "Usa /status per vedere la sessione.")
        with blocco_esclusivo(BLOCCO_SCANNER) as libero:
            if libero and PENDENTE.exists():
                return messaggio("Avvio bloccato", "C’è una carta in sospeso. Usa /pendente.")
        self.arresto.clear()
        self.lavoro = Thread(target=self.esegui, args=(scatola, totale, calibrazione),
                             kwargs={"eseguito": eseguito})
        self.lavoro.start()
        if not libero:
            return messaggio("Scansione richiesta", "Parte automaticamente appena lo scanner è pronto.")

    def imposta_pausa(self, sospendi, *, eseguito=None):
        stato = leggi_json(FILE_STATO)
        sessione = stato.get("sessione")
        if (not sessione or stato.get("fase") in {None, "fermo", "errore"}
                or not scansione_prenotata(BLOCCO_SCANNER)):
            return messaggio("Scanner", "Nessuna scansione attiva.")
        scrivi_atomico(RICHIESTA_PAUSA, lambda file: file.write(sessione.encode("ascii") if sospendi else b""))
        if eseguito is not None:
            eseguito()
        if sospendi:
            return messaggio("Pausa richiesta", "La sessione va in pausa a fine carta. Usa /resumescan per continuare.")
        return messaggio("Ripresa richiesta", "La sessione continua dallo stesso punto.")

    def ferma(self, *, eseguito=None):
        lavoro = self.lavoro if self.lavoro is not None and self.lavoro.is_alive() else None
        sessione = None
        if lavoro is not None:
            self.arresto.set()
        with blocco_esclusivo(BLOCCO_SCANNER) as libero:
            if not libero or scansione_prenotata(BLOCCO_SCANNER):
                stato = leggi_json(FILE_STATO)
                if stato.get("fase") not in {None, "fermo", "errore"} and (sessione := stato.get("sessione")):
                    scrivi_atomico(RICHIESTA_ARRESTO, lambda file: file.write(sessione.encode("ascii")))
        if lavoro is not None or sessione:
            if eseguito is not None:
                self.arresti_in_attesa.append((lavoro, sessione, eseguito))
            return messaggio("Arresto richiesto", "Lo scanner si ferma al termine del ciclo in corso.")
        if eseguito is not None:
            eseguito()
        return messaggio("Scanner", "Nessuna scansione attiva.")

    def verifica_arresti(self):
        if not self.arresti_in_attesa:
            return
        stato = leggi_json(FILE_STATO)
        attiva = stato.get("sessione") if stato.get("fase") not in {None, "fermo", "errore"} else None
        if attiva:
            with blocco_esclusivo(BLOCCO_SCANNER) as libero:
                if libero and not scansione_prenotata(BLOCCO_SCANNER):
                    attiva = None
        pendenti = []
        for lavoro, sessione, eseguito in self.arresti_in_attesa:
            if (lavoro is not None and lavoro.is_alive()) or (sessione and sessione == attiva):
                pendenti.append((lavoro, sessione, eseguito))
            else:
                eseguito()
        self.arresti_in_attesa = pendenti

    def azzera_contatore(self, scatola, *, eseguito=None):
        with accesso_secondario(BLOCCO_SCANNER) as verifica_priorita:
            if verifica_priorita is None or (self.lavoro is not None and self.lavoro.is_alive()):
                return messaggio("Scanner occupato", "Ferma la scansione prima di azzerare il contatore.")
            if leggi_json(PENDENTE).get("scatola") == scatola:
                return messaggio("Scansione in sospeso", "Risolvi la scansione con /pendente prima di azzerare.")
            CatalogoLocale(FILE_CATALOGO).stato_scatola(scatola, azzera=True)
            stato = leggi_json(FILE_STATO)
            if stato.get("scatola") == scatola:
                scrivi_json(FILE_STATO, dict(stato, carte=0, carte_iniziali=0, secondi=0))
                scrivi_atomico(COUNT_FILE, lambda file: file.write(b"0\n"))
        if eseguito is not None:
            eseguito()
        return messaggio("Contatore azzerato", f"Scatola · {scatola}\nCarte scaricate · 0")

    def richiedi_foto(self, token, chat_id, *, eseguito=None):
        if self.lavoro_foto is not None and self.lavoro_foto.is_alive():
            return messaggio("Foto in corso", "Attendi l’esito dello scatto già richiesto.")
        self.lavoro_foto = Thread(target=self.scatta_foto, args=(token, chat_id), kwargs={"eseguito": eseguito})
        self.lavoro_foto.start()
        if scansione_prenotata(BLOCCO_SCANNER):
            return messaggio("Foto richiesta", "Lo scanner farà lo scatto a fine carta e riprenderà dopo l’invio.")

    def richiedi_stato(self, *, eseguito=None):
        if self.lavoro_stato is not None and self.lavoro_stato.is_alive():
            return messaggio("Verifica dello scanner in corso")

        def verifica():
            try:
                self.avvisi.append(stato_corrente(self.stato_recupero))
            except (OSError, ValueError) as errore:
                registra_problema("Verifica dello scanner non riuscita", errore)
                self.avvisi.append(messaggio("Dati temporaneamente non disponibili", "Riprova tra poco con /status."))
            else:
                if eseguito is not None:
                    eseguito()

        self.lavoro_stato = Thread(target=verifica)
        self.lavoro_stato.start()

    def avvia_manutenzione(self, comando, argomento=None, *, automatica=False, eseguito=None):
        if comando == "aggiornavalori":
            if self.lavoro_prezzi is not None and self.lavoro_prezzi.is_alive():
                return messaggio("Ricerca prezzi già in corso")
            ora = monotonic()
            if not automatica or ora >= self.prossimo_aggiornamento:
                self.preventivi.clear()
                self.prossimo_aggiornamento = ora + INTERVALLO_VALORI
            self.prossime_nuove_carte = ora + INTERVALLO_NUOVE_CARTE
            self.lavoro_prezzi = Thread(target=self.manutenzione, args=(comando, argomento, automatica),
                                       kwargs={"eseguito": eseguito}, daemon=True)
            self.lavoro_prezzi.start()
            return
        if self.lavoro_catalogo is not None and self.lavoro_catalogo.is_alive():
            return messaggio("Catalogatore occupato", "Riprova al termine dell’operazione in corso.")
        if comando != "sincronizza":
            with accesso_secondario(BLOCCO_SCANNER) as verifica_priorita:
                if verifica_priorita is None or (self.lavoro is not None and self.lavoro.is_alive()):
                    return messaggio("Catalogatore occupato", "Riprova al termine dell’operazione in corso.")
        self.lavoro_catalogo = Thread(target=self.manutenzione, args=(comando, argomento, automatica),
                                     kwargs={"eseguito": eseguito})
        self.lavoro_catalogo.start()

    def verifica_aggiornamento(self):
        if monotonic() >= min(self.prossime_nuove_carte, self.prossimo_aggiornamento):
            self.avvia_manutenzione("aggiornavalori", automatica=True)

    def manutenzione(self, comando, argomento, automatica, *, eseguito=None):
        if not automatica:
            print(f"Avvio operazione · {comando}")
        try:
            if comando == "aggiornavalori":
                contesto = get_context("spawn")
                ricezione, invio = contesto.Pipe(duplex=False)
                with ricezione, invio:
                    processo = contesto.Process(target=esegui_in_terminale,
                                               args=("Prezzi", esegui_aggiornamento_prezzi,
                                                     (invio, self.preventivi, self.prezzi, automatica)),
                                               name="catalogatore-prezzi", daemon=True)
                    processo.start()
                    try:
                        invio.close()
                        self.preventivi, risultato, dettaglio = ricezione.recv()
                    finally:
                        processo.join()
                        processo.close()
                if risultato is None:
                    if not automatica:
                        self.avvisi.append(messaggio("Operazione interrotta", COMANDI[comando], dettaglio))
                    return
                aggiornate, esaminate = risultato
                esito = f"Prezzi aggiornati · {aggiornate} su {esaminate} righe."
                if automatica and aggiornate:
                    print(esito)
            elif comando == "sincronizza":
                from operazioni_scanner import sincronizza_catalogo

                sincronizza_catalogo(foto_da_verificare=accoda_foto)
                esito = "CSV e Google Sheets allineati."
            elif comando == "backup":
                from catalogo.backup import crea_backup

                esito = f"Backup salvato sul PC · {crea_backup()}"
            elif comando in CICLI_MANUTENZIONE:
                from operazioni_scanner import controlla_esp32

                def aggiorna(*stato):
                    self.stato_recupero = monotonic(), *stato

                try:
                    controlla_esp32(None, recupera=comando == "piattaforma",
                                    ciclo=CICLI_MANUTENZIONE[comando], telemetria=aggiorna)
                finally:
                    self.stato_recupero = None
                if comando in {"piattaforma", "ciclorecupero"}:
                    self.avvisi.append(("recupero_ir", None))
                esito = {
                    "piattaforma": "Piattaforma richiusa. Il sensore IR è libero.",
                    "stepper": "Prova del motore passo-passo completata.",
                    "motore": "Motore DC fermo dopo il ciclo al 60% PWM per 0,5 s.",
                    "ciclorecupero": "Sensore IR libero. Motore DC e stepper fermi.",
                }[comando]
                if comando in {"piattaforma", "ciclorecupero"} and (pendente := leggi_json(PENDENTE)):
                    esito += f"\nScansione sospesa · {pendente['id']}. Usa /pendente per i dettagli."
            elif comando == "archiviapendente":
                from operazioni_scanner import archivia_pendente

                archivia_pendente(argomento or "", None)
                esito = "Scansione pendente archiviata."
            elif comando in {"azzerascatola", "azzeracatalogo"}:
                scatola = valida_scatola(argomento or "") if comando == "azzerascatola" else None
                with accesso_secondario(BLOCCO_SCANNER) as verifica_priorita:
                    if verifica_priorita is None:
                        raise OSError("Scanner occupato. Riprova quando è libero.")
                    if PENDENTE.exists() and scatola is not None and leggi_json(PENDENTE).get("scatola") in {None, scatola}:
                        raise ValueError("C’è una carta in sospeso. Usa /pendente.")
                    from catalogo.manutenzione import reset_catalogo

                    righe = reset_catalogo(scatola)
                    if scatola is None:
                        self.preventivi.clear()
                        esito = (f"CSV, foto e code eliminati. Google Sheets e contatori azzerati. Righe rimosse · {righe}")
                    else:
                        esito = (f"Scatola · {scatola}\nScansioni rimosse · {righe}\n"
                                 "Cancellata dal CSV, da Google Sheets e dall’archivio foto. Contatore a zero.")
            else:
                raise ValueError("Operazione non disponibile.")
            if not automatica:
                print(esito)
                self.avvisi.append(messaggio("Operazione conclusa", esito))
        except PrecedenzaScansione as errore:
            if not automatica:
                self.avvisi.append(messaggio("Operazione sospesa", str(errore)))
        except Exception as errore:
            registra_problema(f"Operazione {comando} interrotta", errore)
            if not automatica:
                if comando == "sincronizza":
                    registra_errore(FASE_SINCRONIZZAZIONE, f"{type(errore).__name__}: {errore}", FILE_ERRORI)
                    return
                if comando == "piattaforma" and str(errore) == "IR_BLOCKED":
                    dettaglio = "IR ancora occupato dopo l’apertura e chiusura della piattaforma."
                elif comando == "ciclorecupero" and str(errore) == "IR_BLOCKED":
                    dettaglio = (f"IR ancora occupato dopo {protocollo.RECUPERO_SOLO_DC_MAX + protocollo.RECUPERO_MAX} "
                                 "tentativi. Motori fermi.")
                elif comando in {"azzerascatola", "azzeracatalogo"} and not isinstance(errore, ValueError):
                    istruzione = f"/{comando} {argomento}" if argomento else f"/{comando}"
                    dettaglio = f"Per riprovare, invia {istruzione} e conferma con il nuovo codice."
                elif comando == "backup" and isinstance(errore, OSError):
                    dettaglio = errore.strerror or str(errore)
                else:
                    dettaglio = str(errore) if isinstance(errore, (ValueError, protocollo.ErroreESP32)) else "Controlla il terminale e riprova."
                self.avvisi.append(messaggio("Operazione interrotta", COMANDI[comando], dettaglio))
        else:
            if eseguito is not None:
                eseguito()

    def scatta_foto(self, token, chat_id, *, eseguito=None):
        with richiesta_foto(BLOCCO_SCANNER) as hardware:
            try:
                with hardware as verifica_priorita:
                    if verifica_priorita is None:
                        self.avvisi.append(messaggio("Scanner occupato", "Controlla /status e riprova con /foto."))
                        return
                    scadenza = monotonic() + 20

                    def verifica_tempo():
                        verifica_priorita()
                        if monotonic() >= scadenza:
                            raise TimeoutError("Android USB non ha fornito una foto in tempo.")

                    immagine = fotografa(verifica_tempo)
                    istante = datetime.now(FUSO_ROMA).strftime("%d/%m/%Y · %H:%M:%S")
            except PrecedenzaScansione as errore:
                self.avvisi.append(messaggio("Foto interrotta", str(errore)))
                return
            except (OSError, ValueError) as errore:
                registra_problema("Scatto Android USB non riuscito", errore)
                self.avvisi.append(messaggio("Foto non disponibile", str(errore)))
                return

            try:
                with BytesIO() as file:
                    ruota_foto(immagine, rotazione_riferimenti(immagine)).save(file, format="JPEG", quality=90)
                    file.seek(0)
                    didascalia = messaggio("Fotocamera Android USB", f"Scatto · {istante}", limite=1024)
                    risposta = invia_foto(token, chat_id, "scanner.jpg", file, didascalia)
                risposta.raise_for_status()
                dati = risposta.json()
                if not isinstance(dati, dict) or not dati.get("ok"):
                    raise OSError("Telegram ha rifiutato la foto.")
            except (OSError, ValueError) as errore:
                registra_problema("Invio della foto dello scanner non riuscito", errore)
                self.avvisi.append(messaggio("Foto non inviata", "Riprova tra poco con /foto."))
                return
        if eseguito is not None:
            eseguito()

    def esegui(self, scatola, totale, calibrazione, *, eseguito=None):
        contesto = get_context("spawn")
        ricezione, invio = contesto.Pipe()
        with ricezione, invio:
            processo = contesto.Process(target=esegui_in_terminale, name="catalogatore-acquisizione",
                                        args=("Acquisizione", esegui_acquisizione,
                                              (scatola, totale, self.arresto, invio, calibrazione)))
            processo.start()
            invio.close()
            try:
                while True:
                    avviso = ricezione.recv()
                    if avviso is True:
                        if eseguito is not None:
                            eseguito()
                    elif isinstance(avviso, tuple) and avviso[0] == "crop":
                        self.ritaglio_attivo = (avviso[1], avviso[2], ricezione)
                    elif isinstance(avviso, dict):
                        self.ritaglio_attivo = None
                        accoda_messaggi_da_eliminare(calibrazione[1], (avviso,))
                    else:
                        self.avvisi.append(avviso)
            except EOFError:
                pass
            finally:
                self.ritaglio_attivo = None
                processo.join()
                if processo.exitcode:
                    registra_problema("Processo di acquisizione terminato", processo.exitcode)
                    testo = messaggio("Scansione interrotta", f"Scatola · {scatola}",
                                     f"Il processo di acquisizione è terminato con codice {processo.exitcode}.")
                    try:
                        accoda_fine_scansione(testo)
                    except OSError:
                        self.avvisi.append(testo)
                    with suppress(OSError):
                        registra_evento("fine scansione", f"{scatola} · processo terminato ({processo.exitcode})")
                processo.close()


def inoltra_avvisi(invia, avvisi, cursore, conferma, *, token, chat_id):
    while avvisi:
        avviso = avvisi[0]
        if isinstance(avviso, tuple) and avviso[0] == "recupero_ir":
            recupero = avviso[1]
            attivo = cursore.get("avviso_ir")
            if not attivo or attivo[0] != chat_id:
                attivo = None
            if recupero is None:
                if attivo:
                    _, id_, data = attivo
                    elimina_messaggio(token, {"chat_id": chat_id, "message_id": id_}, data)
                    conferma(avviso_ir=None)
            elif isinstance(recupero, list):
                conferma(avviso_ir=recupero)
            elif not attivo:
                inviato = invia(recupero)
                ricevuta = [chat_id, inviato["message_id"], inviato["date"]]
                avvisi[0] = ("recupero_ir", ricevuta)
                conferma(avviso_ir=ricevuta)
        else:
            invia(avviso)
        avvisi.popleft()


def inoltra_errori(invia, cursore, conferma, rimuovi):
    sincronizzato = ultima_sincronizzazione(FILE_CATALOGO)
    tracciati = cursore.get("errori_sync", [])
    attivi = []
    for messaggio_id, istante, data in tracciati:
        if time() - data >= LIMITE_CANCELLAZIONE_TELEGRAM:
            continue
        if istante < sincronizzato:
            try:
                rimuovi(messaggio_id, data)
            except (OSError, ValueError) as errore:
                registra_problema("Cancellazione dell’avviso di sincronizzazione in attesa", errore)
            else:
                continue
        attivi.append([messaggio_id, istante, data])
    if attivi != tracciati:
        conferma(errori_sync=attivi)

    try:
        file = FILE_ERRORI.open("rb")
    except FileNotFoundError:
        return
    with file:
        info = os.fstat(file.fileno())
        registro = [info.st_dev, info.st_ino]
        posizione = cursore.get("errori", 0)
        if posizione > info.st_size or cursore.get("registro_errori", registro) != registro:
            posizione = 0
        if posizione != cursore.get("errori", 0) or cursore.get("registro_errori") != registro:
            conferma(errori=posizione, registro_errori=registro)

        file.seek(posizione)
        for _ in range(10):
            riga = file.readline()
            if not riga.endswith(b"\n"):
                break
            if evento := evento_errore(riga):
                istante = None
                if evento["fase"] == FASE_SINCRONIZZAZIONE:
                    try:
                        istante = int(datetime.fromisoformat(evento["data"]).timestamp() * 1_000_000_000)
                    except (ValueError, OverflowError, OSError):
                        istante = time_ns()
                if (evento["messaggio"] not in {"OSError: CSV locale occupato.", "CSVLocaleOccupato: CSV locale occupato."}
                        and evento.get("inoltra_telegram") is not False
                        and (istante is None or istante >= sincronizzato)):
                    inviato = invia(messaggio("Errore del catalogatore", testo_errore(evento)))
                    if istante is not None:
                        attivi = [*attivi, [inviato["message_id"], istante, inviato["date"]]]
            else:
                print(f"Riga non valida nel registro errori al byte {posizione}.", file=sys.stderr)
            posizione = file.tell()
            conferma(errori=posizione, registro_errori=registro, errori_sync=attivi)


def main():
    if sys.argv[1:] == ["--help"]:
        print(__doc__, "\nConfigura dati/telegram.json oppure imposta CATALOGATORE_TELEGRAM_TOKEN "
              "e CATALOGATORE_TELEGRAM_CHAT_ID.")
        return 0
    try:
        credenziali = configurazione()
    except (OSError, ValueError):
        credenziali = None
    if credenziali is None:
        print("Configura il token del bot e l’ID della chat privata.", file=sys.stderr)
        return 2
    with blocco_esclusivo(BLOCCO_BOT) as acquisito:
        if acquisito:
            from minimonitor.counter import run

            contesto = get_context("spawn")
            stop_servizi = contesto.Event()
            with ExitStack() as servizi:
                prezzi_bot, prezzi_sheets = contesto.Pipe()
                servizi.enter_context(prezzi_bot)
                servizi.enter_context(prezzi_sheets)
                ocr = ProcessoOCR(terminale=True)
                ocr.avvia()
                servizi.callback(ocr.termina)
                try:
                    for nome, titolo, funzione, opzioni in (
                        ("display", "Display Turing", run, {}),
                        ("sheets", "Google Sheets", esegui_sincronizzazione, {"prezzi": prezzi_sheets}),
                    ):
                        processo = contesto.Process(target=esegui_in_terminale, daemon=True,
                                                    args=(titolo, funzione, (), {"stop": stop_servizi, **opzioni}),
                                                    name=f"catalogatore-{nome}")
                        processo.start()
                        servizi.callback(processo.close)
                        servizi.callback(processo.join)
                    prezzi_sheets.close()
                    return ascolta(*credenziali, verifica_ocr=ocr.verifica, prezzi=prezzi_bot)
                finally:
                    stop_servizi.set()
    return 0


def api_telegram(token, metodo, payload, *, sessione=None, ignora_messaggio_assente=False):
    url = f"https://api.telegram.org/bot{token}/{metodo}"
    if sessione is not None:
        risposta = sessione.post(url, json=payload, timeout=(5, payload.get("timeout", 5) + 10))
        risposta.raise_for_status()
        dati = risposta.json()
    else:
        richiesta = Request(url, data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json"})
        try:
            with urlopen(richiesta, timeout=3 if metodo == "answerCallbackQuery" else 15) as risposta:
                dati = json.load(risposta)
        except HTTPError as errore:
            if metodo in {"editMessageText", "editMessageCaption", "editMessageReplyMarkup"} and errore.code == 400:
                with suppress(ValueError, OSError):
                    descrizione = json.load(errore).get("description", "").lower()
                    if ("message is not modified" in descrizione
                            or (ignora_messaggio_assente and "message to edit not found" in descrizione)):
                        return None
            raise
    if not dati.get("ok"):
        raise OSError("Telegram ha rifiutato la richiesta.")
    return dati["result"]


def pulisci_chat(token, chat_id, ultimo_id):
    if type(ultimo_id) is not int or ultimo_id < 1:
        raise ValueError("ID del messaggio Telegram non valido.")
    scadenza = monotonic() + 15

    def cancella(identificativi):
        if monotonic() >= scadenza:
            raise TimeoutError
        try:
            api_telegram(token, "deleteMessages", {"chat_id": chat_id, "message_ids": identificativi})
        except HTTPError as errore:
            if errore.code != 400:
                raise
            with errore:
                descrizione = json.load(errore).get("description", "").lower()
            if not descrizione.startswith("bad request: message can't be deleted"):
                raise
            # Un messaggio non cancellabile fa fallire l'intero lotto.
            if len(identificativi) > 1:
                meta = len(identificativi) // 2
                cancella(identificativi[meta:])
                cancella(identificativi[:meta])

    # shortcut: la Bot API non espone la cronologia, registra gli ID se servono più di 500 posizioni.
    limite = max(0, ultimo_id - 500)
    try:
        for fine in range(ultimo_id, limite, -100):
            cancella(list(range(max(limite, fine - 100) + 1, fine + 1)))
    except TimeoutError:
        return messaggio("Pulizia interrotta", "Parte dei messaggi può essere ancora presente.")


def registra_problema(contesto, errore):
    # Le eccezioni HTTP possono contenere l'URL completo, incluso il token.
    dettaglio = type(errore).__name__
    if isinstance(errore, HTTPError):
        dettaglio = f"Telegram HTTP {errore.code}"
    elif isinstance(errore, requests.HTTPError) and errore.response is not None:
        dettaglio = f"HTTP {errore.response.status_code}"
    elif isinstance(errore, URLError):
        dettaglio += f" · {type(errore.reason).__name__}"
    print(f"{contesto} ({dettaglio}).", file=sys.stderr)


def aggiorna_presentazione(token, chat_id):
    comandi = [{"command": "start", "description": COMANDI["start"]}]
    comandi.extend({"command": nome, "description": titolo} for nome, (titolo, _) in CATEGORIE.items())
    for metodo, dati in (
        ("setMyDescription", {"description": DESCRIZIONE_BOT}),
        ("setMyCommands", {"scope": {"type": "chat", "chat_id": chat_id}, "commands": comandi}),
    ):
        try:
            api_telegram(token, metodo, dati)
        except (OSError, ValueError) as errore:
            registra_problema(f"Aggiornamento della presentazione Telegram non riuscito ({metodo})", errore)


def ascolta(token, chat_id, *, verifica_ocr=lambda: None, prezzi=None):
    avvio = int(time())
    scansione = ControlloScansione(prezzi=prezzi)
    diretta = Diretta(token, chat_id)
    richiesta_parametri = None
    richiesta_reset = None
    manutenzioni = {"aggiornavalori", "sincronizza", "backup"} | CICLI_MANUTENZIONE.keys()
    comandi_diretti = manutenzioni | PARAMETRI_COMANDI.keys() | {
        "foto", "pausescan", "resumescan", "catalogocsv", "azzeracatalogo", "puliscichat", "live", "stoplive", "snapshot",
    }

    accoda_cancellazione = partial(accoda_messaggi_da_eliminare, chat_id)

    def invia(testo, *, menu=None, modifica=None, risponde_a=None, reply_markup=None):
        payload = {"chat_id": chat_id, "text": testo, "parse_mode": "HTML",
                   "reply_markup": tastiera_elimina(menu) if reply_markup is None else reply_markup}
        if risponde_a is not None:
            payload["reply_parameters"] = {"message_id": risponde_a}
        if modifica is None:
            return api_telegram(token, "sendMessage", payload)
        payload["message_id"] = modifica
        return api_telegram(token, "editMessageText", payload)

    def mostra_menu(categoria=None, modifica=None):
        if categoria is None:
            testo = messaggio("Catalogatore Yu-Gi-Oh!", "Scegli una categoria.")
        else:
            titolo, comandi = CATEGORIE[categoria]
            testo = messaggio(titolo, "\n".join(f"/{nome} · {COMANDI[nome]}" for nome in comandi))
        invia(testo, menu=tastiera(categoria), modifica=modifica)

    def diretto_e_recente(ricevuto):
        return not ricevuto.get("forward_origin") and ricevuto.get("date", 0) >= max(avvio, int(time()) - 60)

    def chiedi_parametri(comando, messaggi, scatola=None, errore=None):
        nonlocal richiesta_parametri
        if comando == "startscan":
            if scatola is None:
                istruzioni = "Rispondi con il codice scatola e quante carte vuoi scansionare."
                esempio = "Esempi · SCT02 120 oppure BOX7A auto"
            else:
                istruzioni = f"Scatola · {scatola}\nRispondi con quante carte vuoi scansionare."
                esempio = "Esempi · 120 oppure auto"
            testo = messaggio("Parametri scansione", errore, istruzioni,
                              "Il numero vale per questa sessione. Usa auto per continuare fino a esaurimento.",
                              esempio)
        else:
            testo = messaggio(f"Parametri /{comando}", errore, PARAMETRI_COMANDI[comando])
        inviato = invia(testo, reply_markup={"force_reply": True})
        richiesta_parametri = inviato, comando, scatola, monotonic() + 300, messaggi

    def chiedi_carta_calibrazione(scatola, totale, messaggi):
        nonlocal richiesta_parametri
        conteggio = totale if totale is not None else "automatico"
        testo = messaggio("Prima carta per calibrare il ritaglio",
                          f"Scatola · {scatola}\nCarte previste per la sessione · {conteggio}",
                          "Vuoi catalogare anche la prima carta? Con No viene usata solo per calibrare.",
                          "Riusa il ritaglio solo se l’inquadratura è invariata.")
        menu = {"inline_keyboard": [
            [{"text": "Sì · in chat", "callback_data": "calibrazione:chat_si"},
             {"text": "No · in chat", "callback_data": "calibrazione:chat_no"}],
            [{"text": "Sì · Mini App", "callback_data": "calibrazione:si"},
             {"text": "No · Mini App", "callback_data": "calibrazione:no"}]]}
        with suppress(OSError, ValueError):
            if leggi_area(AREA_60) is not None:
                menu["inline_keyboard"].append([{"text": "Sì, riusa ritaglio salvato", "callback_data": "calibrazione:riusa"}])
        inviato = invia(testo, reply_markup=menu)
        richiesta_parametri = (inviato, "salva_calibrazione", (scatola, totale),
                               monotonic() + 300, messaggi)

    def chiedi_conferma_azzeramento(messaggi, scatola=None):
        nonlocal richiesta_reset
        codice = token_hex(3)
        if scatola is None:
            dettaglio = ("Saranno eliminati il file CSV, tutte le righe della scheda Carte in Google Sheets, "
                         "le foto, le code di scansione e le carte sospese. Contatori e ID ripartiranno da zero.")
        else:
            dettaglio = (f"Scatola · {scatola}\nSaranno eliminate tutte le sue righe dal CSV e dalla scheda Carte "
                         "in Google Sheets, le foto archiviate, i relativi invii in coda e le sospensioni archiviate.")
        inviato = invia(messaggio("Conferma azzeramento", dettaglio, "Usa /backup per salvare una copia sul PC.",
                                  f"Per procedere entro 5 minuti invia /azzeraconferma {codice}."))
        richiesta_reset = codice, monotonic() + 300, scatola, messaggi, inviato

    def gestisci_parametri(comando, argomento, risposta, messaggi, eseguito):
        nonlocal richiesta_parametri, richiesta_reset
        richiesta_parametri = None
        scatola = None
        if risposta:
            _, _, scatola, scadenza, _ = risposta
            if monotonic() >= scadenza:
                return messaggio("Richiesta scaduta", f"Invia di nuovo /{comando}.")
        if not argomento:
            chiedi_parametri(comando, messaggi)
            return None
        try:
            if comando == "startscan":
                if scatola is None and len(argomento.split()) == 1:
                    scatola = valida_scatola(argomento)
                    chiedi_parametri(comando, messaggi, scatola)
                    return None
                scatola, totale = parametri_avvio(argomento, scatola)
            elif comando in {"fotocarta", "archiviapendente"}:
                argomento = normalizza_id_scansione(argomento)
            elif comando == "spostacarta":
                parti = argomento.split()
                if len(parti) != 2:
                    raise ValueError("Indica l’ID della scansione e la scatola di destinazione.")
                identificativo, destinazione = normalizza_id_scansione(parti[0]), valida_scatola(parti[1])
            elif comando in {"azzerascatola", "azzeracontatore"}:
                argomento = valida_scatola(argomento)
        except ValueError as errore:
            chiedi_parametri(comando, messaggi, scatola, str(errore))
            return None
        if comando == "startscan":
            chiedi_carta_calibrazione(scatola, totale, messaggi)
            return None
        if comando == "fotocarta":
            testo = invia_foto_carta(token, chat_id, argomento, gestione=True)
            if testo is None:
                eseguito()
            return testo
        if comando == "spostacarta":
            try:
                CatalogoLocale(FILE_CATALOGO).gestisci_copia(identificativo, scatola=destinazione)
            except ValueError as errore:
                return messaggio("Sposta carta", str(errore))
            eseguito()
            return messaggio("Carta spostata", f"ID scansione · {identificativo}", f"Scatola · {destinazione}")
        if comando == "archiviapendente":
            return scansione.avvia_manutenzione(comando, argomento, eseguito=eseguito)
        if comando == "azzerascatola":
            return chiedi_conferma_azzeramento(messaggi, argomento)
        if comando == "azzeracontatore":
            return scansione.azzera_contatore(argomento, eseguito=eseguito)
        if richiesta_reset is not None and monotonic() >= richiesta_reset[1]:
            richiesta_reset = None
        if richiesta_reset is not None and argomento == richiesta_reset[0]:
            _, _, scatola, iniziatori, _ = richiesta_reset
            richiesta_reset = None
            eseguito = partial(accoda_cancellazione, (*iniziatori, *messaggi))
            if consegna_foto is not None:
                consegna_foto.result()
            if consegna_archiviazioni is not None:
                consegna_archiviazioni.result()
            if scatola is not None:
                return scansione.avvia_manutenzione("azzerascatola", scatola, eseguito=eseguito)
            return scansione.avvia_manutenzione("azzeracatalogo", eseguito=eseguito)
        return messaggio("Conferma non valida", "Usa /azzerascatola o /azzeracatalogo per un nuovo codice.")

    def esegui_comando(comando, argomento, risposta, ricevuto, modifica=None, *, da_pulsante=False):
        nonlocal richiesta_parametri
        parametri_precedenti, reset_precedente = richiesta_parametri, richiesta_reset
        messaggi = risposta[4] if risposta else ()
        if modifica is None and not da_pulsante and not ricevuto.get("forward_origin"):
            messaggi = (*messaggi, ricevuto)
        eseguito = partial(accoda_cancellazione, messaggi)
        if comando in CATEGORIE or comando in {"help", "start"}:
            mostra_menu(comando if comando in CATEGORIE else None, modifica)
            eseguito()
            return
        menu = tastiera(categoria_comando(comando)) if modifica is not None else None
        riuscito = False
        try:
            if comando == "stopscan":
                if richiesta_parametri and richiesta_parametri[1] in {"startscan", "salva_calibrazione"}:
                    richiesta_parametri = None
                testo = scansione.ferma(eseguito=eseguito)
            elif ((comando in comandi_diretti or risposta) and modifica is None and not da_pulsante
                  and not diretto_e_recente(ricevuto)):
                testo = messaggio("Serve un nuovo comando", f"Invia /{comando} direttamente nella chat.")
            elif risposta and comando == "salva_calibrazione":
                richiesta_parametri = None
                scatola, totale = risposta[2]
                scelta = argomento.strip().casefold()
                if monotonic() >= risposta[3]:
                    testo = messaggio("Richiesta scaduta", "Invia di nuovo /startscan.")
                elif scelta not in {"si", "sì", "no", "riusa", "chat_si", "chat_no"}:
                    chiedi_carta_calibrazione(scatola, totale, messaggi)
                    testo = None
                else:
                    conserva = None if scelta == "riusa" else scelta not in {"no", "chat_no"}
                    opzioni = (token, chat_id, conserva)
                    if scelta.startswith("chat_"):
                        opzioni += ("chat",)
                    testo = scansione.avvia(scatola, totale, opzioni, eseguito=eseguito)
            elif comando in PARAMETRI_COMANDI:
                testo = gestisci_parametri(comando, argomento, risposta, messaggi, eseguito)
            elif comando in {"pausescan", "resumescan"}:
                testo = scansione.imposta_pausa(comando == "pausescan", eseguito=eseguito)
            elif comando == "foto":
                testo = scansione.richiedi_foto(token, chat_id, eseguito=eseguito)
            elif comando == "catalogocsv":
                testo = invia_catalogo_csv(token, chat_id)
                riuscito = testo is None
            elif comando == "rivedi":
                testo, menu = pagina_revisione()
                riuscito = True
            elif comando == "scatole":
                testo, menu = pagina_scatole()
                riuscito = True
            elif comando == "puliscichat":
                testo = pulisci_chat(token, chat_id, ricevuto["message_id"])
                modifica = None
            elif comando == "azzeracatalogo":
                testo = chiedi_conferma_azzeramento(messaggi)
            elif comando in manutenzioni:
                testo = scansione.avvia_manutenzione(comando, argomento, eseguito=eseguito)
            elif comando == "status":
                testo = scansione.richiedi_stato(eseguito=eseguito)
            elif comando == "terminali":
                testo = terminali_recenti(token)
                riuscito = True
            elif comando == "live":
                url = diretta.avvia()
                menu = tastiera("webcam")
                menu["inline_keyboard"].insert(0, [{"text": "▶ Apri la diretta", "web_app": {"url": url}}])
                testo = messaggio("Webcam in diretta", diretta.stato())
                riuscito = True
            elif comando == "stoplive":
                diretta.ferma()
                testo = messaggio("Webcam", "Diretta interrotta.")
                riuscito = True
            elif comando == "livestatus":
                testo = messaggio("Stato della webcam", diretta.stato())
                riuscito = True
            elif comando == "snapshot":
                with BytesIO(diretta.snapshot()) as file:
                    inviata = invia_foto(token, chat_id, "webcam.jpg", file, messaggio("Webcam USB"))
                inviata.raise_for_status()
                if not inviata.json().get("ok"):
                    raise OSError("Telegram ha rifiutato la fotografia della webcam.")
                testo = None
                riuscito = True
            else:
                testo = risposta_comando(comando)
                riuscito = testo is not None
        except (OSError, ValueError, KeyError, TypeError) as errore:
            registra_problema(f"Elaborazione di /{comando} non riuscita", errore)
            if comando in {"live", "snapshot"}:
                testo = messaggio("Webcam non disponibile", str(errore))
            else:
                testo = messaggio("Dati temporaneamente non disponibili", f"Riprova tra poco con /{comando}.")
        if testo is not None:
            invia(testo, menu=menu, modifica=modifica)
        if parametri_precedenti is not None and parametri_precedenti is not richiesta_parametri:
            accoda_cancellazione((parametri_precedenti[0],))
        if reset_precedente is not None and reset_precedente is not richiesta_reset:
            accoda_cancellazione((reset_precedente[4],))
        if riuscito:
            eseguito()

    def pulsante(callback):
        origine = callback.get("message", {})
        if (callback.get("from", {}).get("id") != chat_id or not chat_autorizzata(origine, chat_id)
                or type(origine.get("message_id")) is not int):
            return
        azione, _, voce = callback.get("data", "").partition(":")
        id_messaggio = origine["message_id"]
        if azione == "crop":
            versione, _, comando = voce.partition(":")
            attivo = scansione.ritaglio_attivo
            risposta = {"callback_query_id": callback["id"], "text": "Attendi la foto aggiornata."}
            if (attivo and attivo[:2] == (id_messaggio, versione)
                    and str(origine.get("from", {}).get("id")) == token.partition(":")[0]
                    and pulsante_presente(origine, callback["data"])):
                scansione.ritaglio_attivo = None
                with suppress(OSError):
                    attivo[2].send((versione, comando))
                    risposta.pop("text")
            with suppress(OSError, ValueError):
                api_telegram(token, "answerCallbackQuery", risposta)
            return
        if azione == "calibrazione":
            attesa = richiesta_parametri
            valida = (voce in {"si", "no", "riusa", "chat_si", "chat_no"}
                      and attesa is not None and attesa[1] == "salva_calibrazione"
                      and attesa[0]["message_id"] == id_messaggio and monotonic() < attesa[3]
                      and str(origine.get("from", {}).get("id")) == token.partition(":")[0]
                      and pulsante_presente(origine, callback["data"]))
            risposta = {"callback_query_id": callback["id"]}
            if not valida:
                risposta["text"] = "Scelta non più disponibile. Usa /startscan per ripartire."
            with suppress(OSError, ValueError):
                api_telegram(token, "answerCallbackQuery", risposta)
            if valida:
                esegui_comando("salva_calibrazione", voce, attesa, origine, da_pulsante=True)
            return
        if azione == "elimina":
            if (str(origine.get("from", {}).get("id")) != token.partition(":")[0]
                    or not pulsante_presente(origine, callback["data"])):
                return
            risposta = {"callback_query_id": callback["id"]}
            try:
                destinazione = {"chat_id": chat_id, "message_id": id_messaggio}
                if not elimina_messaggio(token, destinazione, origine.get("date", 0)):
                    risposta["text"] = "Telegram non consente di eliminare questo messaggio ora."
            except (OSError, ValueError):
                risposta["text"] = "Cancellazione non riuscita. Riprova tra poco."
            with suppress(OSError, ValueError):
                api_telegram(token, "answerCallbackQuery", risposta)
            return
        if azione in {"archivia", "sfoglia", "compila", "ocr", "copia"}:
            identificativo = voce.partition(":")[0]
            valido = pulsante_della_foto(token, origine, identificativo, callback["data"])
            risposta = {"callback_query_id": callback["id"]}
            if not valido:
                risposta["text"] = "Opzione non disponibile per questa foto."
            elif azione == "archivia":
                risposta["text"] = ("Scarto in corso…" if voce.partition(":")[2].startswith("scarta:-:")
                                    else "Archiviazione in corso…")
            elif azione == "ocr":
                risposta["text"] = "Lettura OCR in salvataggio…"
            with suppress(OSError, ValueError):
                api_telegram(token, "answerCallbackQuery", risposta)
            if not valido:
                return
            try:
                funzione = {"archivia": archivia_foto_con_pulsante, "sfoglia": sfoglia_foto,
                            "compila": chiedi_compilazione_foto, "ocr": compila_foto_da_ocr,
                            "copia": gestisci_copia_foto}[azione]
                esito = funzione(token, chat_id, origine, voce)
            except ValueError as errore:
                esito = str(errore)
            except OSError as errore:
                registra_problema("Aggiornamento delle opzioni foto interrotto", errore)
                esito = "Riprova tra poco."
            if esito:
                riga = riga_foto(identificativo) if valido else {}
                registro = registro_carta(chat_id, riga)
                riferimento = f" / {impronta_carta(riga)}" if registro else ""
                inviato = invia(messaggio("Verifica carta", f"ID scansione · {identificativo}{riferimento}", esito))
                memorizza_messaggi(registro, origine, inviato)
            return
        try:
            api_telegram(token, "answerCallbackQuery", {"callback_query_id": callback["id"]})
        except (OSError, ValueError):
            return
        if azione == "menu" and (not voce or voce in CATEGORIE):
            mostra_menu(voce or None, id_messaggio)
        elif azione in {"rivedipagina", "scatolepagina", "apririvedi"}:
            if (str(origine.get("from", {}).get("id")) != token.partition(":")[0]
                    or not pulsante_presente(origine, callback["data"])):
                return
            if azione == "rivedipagina" and re.fullmatch(r"[0-9]{1,6}", voce):
                testo, menu = pagina_revisione(int(voce))
                invia(testo, menu=menu, modifica=id_messaggio)
            elif azione == "scatolepagina" and re.fullmatch(r"[0-9]{1,6}", voce):
                try:
                    testo, menu = pagina_scatole(int(voce))
                except (OSError, ValueError) as errore:
                    registra_problema("Elaborazione di /scatole non riuscita", errore)
                    invia(messaggio("Dati temporaneamente non disponibili", "Riprova tra poco con /scatole."))
                else:
                    invia(testo, menu=menu, modifica=id_messaggio)
            elif azione == "apririvedi" and re.fullmatch(ID_SCANSIONE, voce):
                esito = invia_foto_carta(token, chat_id, voce, gestione=True)
                if esito:
                    riga = riga_foto(voce)
                    if compilabile(riga):
                        scelta = f"{voce}:{impronta_carta(riga)}"
                        esito_compilazione = chiedi_compilazione_foto(token, chat_id, origine, scelta)
                        if esito_compilazione:
                            invia(messaggio("Verifica carta", esito_compilazione))
                    else:
                        invia(esito)
        elif azione == "esegui":
            comando = "piattaforma" if voce == "recupera" else voce
            if categoria_comando(comando) is not None:
                esegui_comando(comando, None, None, origine, id_messaggio)

    def salva_cursore(**avanzamento):
        scrivi_json(CURSORE, cursore | avanzamento)
        cursore.update(avanzamento)

    def invia_foto_in_attesa():
        try:
            inoltra_foto(token, chat_id)
        except (OSError, ValueError) as errore:
            registra_problema("Inoltro delle foto sospeso, riprovo", errore)

    sessione_polling = requests.Session()
    invii_foto = ThreadPoolExecutor(max_workers=1, thread_name_prefix="telegram-foto")
    archiviazioni = ThreadPoolExecutor(max_workers=1, thread_name_prefix="telegram-archiviazione")
    consegna_foto = None
    consegna_archiviazioni = None
    attesa_polling = 0
    try:
        aggiorna_presentazione(token, chat_id)
        while True:
            try:
                cursore = carica_cursore()
                break
            except OSError as errore:
                registra_problema("Cursore Telegram non accessibile, riprovo", errore)
                sleep(5)
        for registro in REGISTRO_CARTE_CHAT.glob(f"{chat_id}-*.json"):
            with suppress(OSError):
                if time() - registro.stat().st_mtime >= LIMITE_CANCELLAZIONE_TELEGRAM:
                    registro.unlink()
        print("Bot del catalogatore in ascolto.")
        while True:
            try:
                for iniziale in CODA_ARCHIVIAZIONI.glob(f"{chat_id}-*.da_rimuovere"):
                    iniziale.replace(iniziale.with_suffix(".json"))
            except OSError as errore:
                registra_problema("Coda di archiviazione non accessibile, riprovo", errore)
            if consegna_archiviazioni is None or consegna_archiviazioni.done():
                if consegna_archiviazioni is not None:
                    consegna_archiviazioni.result()
                lavoro_catalogo = scansione.lavoro_catalogo
                if (not RESET_IN_CORSO.exists() and (lavoro_catalogo is None or not lavoro_catalogo.is_alive())
                        and (next(CODA_ARCHIVIAZIONI.glob(f"{chat_id}-*.json"), None) is not None
                             or next(REGISTRO_CARTE_CHAT.glob(f"{chat_id}-*.pulizia"), None) is not None)):
                    consegna_archiviazioni = archiviazioni.submit(inoltra_archiviazioni, token, chat_id)
            verifica_ocr()
            scansione.verifica_aggiornamento()
            try:
                scansione.verifica_arresti()
                for percorso in CODA_ARCHIVIAZIONI.glob(f"{chat_id}-*.comando"):
                    pulisci_messaggi(token, chat_id, percorso)
            except (OSError, ValueError) as errore:
                registra_problema("Cancellazione dei comandi in attesa, riprovo", errore)
            try:
                inoltra_fine_scansioni(invia)
            except (OSError, ValueError, KeyError) as errore:
                registra_problema("Avviso di fine scansione in attesa, riprovo", errore)
            if consegna_foto is None or consegna_foto.done():
                if consegna_foto is not None:
                    consegna_foto.result()
                lavoro_catalogo = scansione.lavoro_catalogo
                if not RESET_IN_CORSO.exists() and (lavoro_catalogo is None or not lavoro_catalogo.is_alive()):
                    consegna_foto = invii_foto.submit(invia_foto_in_attesa)
            try:
                inoltra_avvisi(invia, scansione.avvisi, cursore, salva_cursore, token=token, chat_id=chat_id)
            except (OSError, ValueError) as errore:
                registra_problema("Invio avvisi sospeso, riprovo", errore)
            try:
                try:
                    inoltra_errori(invia, cursore, salva_cursore, lambda id_, data: elimina_messaggio(
                        token, {"chat_id": chat_id, "message_id": id_}, data,
                    ))
                except (OSError, ValueError) as errore:
                    registra_problema("Inoltro degli errori sospeso, riprovo", errore)
                # Dopo la conservazione sul server non serve un offset che può superare i nuovi ID.
                if cursore.get("update") and int(time()) - cursore.get("update_salvato_il", 0) >= DURATA_AGGIORNAMENTI_TELEGRAM:
                    salva_cursore(update=0)
                try:
                    aggiornamenti = api_telegram(token, "getUpdates", {
                        "timeout": 5, "offset": cursore.get("update", 0), "allowed_updates": ["message", "callback_query"],
                    }, sessione=sessione_polling)
                except (OSError, ValueError) as errore:
                    if not attesa_polling:
                        registra_problema("Connessione a Telegram interrotta, riconnessione in corso", errore)
                    attesa_polling = min(30, attesa_polling * 2 or 2)
                    sleep(attesa_polling)
                    continue
                if attesa_polling:
                    print("Connessione a Telegram ripristinata.")
                    attesa_polling = 0
                for aggiornamento in aggiornamenti:
                    offset = aggiornamento["update_id"] + 1
                    if callback := aggiornamento.get("callback_query"):
                        if callback.get("data", "").partition(":")[0] in {"archivia", "sfoglia", "ocr", "copia"}:
                            pulsante(callback)
                            salva_cursore(update=offset, update_salvato_il=int(time()))
                        else:
                            salva_cursore(update=offset, update_salvato_il=int(time()))
                            pulsante(callback)
                        continue
                    ricevuto = aggiornamento.get("message", {})
                    if not chat_autorizzata(ricevuto, chat_id) or type(ricevuto.get("message_id")) is not int:
                        salva_cursore(update=offset, update_salvato_il=int(time()))
                        continue
                    richiesta = comando_autorizzato(ricevuto, chat_id)
                    testo_ricevuto = ricevuto.get("text", "").strip()
                    precedente = ricevuto.get("reply_to_message", {})
                    risposta = None
                    if (not richiesta and testo_ricevuto and richiesta_parametri is not None
                            and precedente.get("message_id") == richiesta_parametri[0]["message_id"]):
                        risposta = richiesta_parametri
                    if richiesta or risposta:
                        comando, argomento = richiesta or (risposta[1], testo_ricevuto)
                        # La lettura non deve sovrascrivere l'ultimo evento nel riquadro Telegram.
                        if comando != "terminali":
                            print(f"Comando Telegram · /{comando}")
                        if comando in comandi_diretti or comando in {"stopscan", "salva_calibrazione"}:
                            # Una risposta persa non deve rieseguire un comando con effetti.
                            salva_cursore(update=offset, update_salvato_il=int(time()))
                        esegui_comando(comando, argomento, risposta, ricevuto)
                        if cursore.get("update", 0) < offset:
                            salva_cursore(update=offset, update_salvato_il=int(time()))
                        continue

                    id_diretto = id_foto_risposta(ricevuto, token)
                    identificativo, impronta = ((id_diretto, None) if id_diretto else
                                                dati_risposta_compilazione(ricevuto, token))
                    riga = riga_foto(identificativo) if identificativo else {}
                    data_foto = precedente.get("date", 0) if id_diretto else 0
                    registro = None if foto_obsoleta(riga, impronta, data_foto) else registro_carta(chat_id, riga)
                    memorizza_messaggi(registro, ricevuto, precedente)

                    if identificativo and testo_ricevuto and diretto_e_recente(ricevuto):
                        salva_cursore(update=offset, update_salvato_il=int(time()))
                        for lavoro in (consegna_foto, consegna_archiviazioni):
                            if lavoro is not None:
                                lavoro.result()
                        errore, completa = completa_foto(identificativo, testo_ricevuto, impronta=impronta,
                                                         data_foto=data_foto)
                        if completa and registro is not None:
                            pulizia = registro.with_suffix(".pulizia")
                            registro.replace(pulizia)
                            nome_foto = riga.get("File foto", "")
                            if NOME_FOTO.fullmatch(nome_foto):
                                richiesta_foto = CARTELLA_CODA_FOTO / f"{nome_foto}.da_inviare"
                                with suppress(FileNotFoundError):
                                    richiesta_foto.replace(richiesta_foto.with_suffix(".inviata"))
                            pulisci_messaggi(token, chat_id, pulizia)
                            continue
                        if errore:
                            if registro is not None:
                                errore += f"\n\nID scansione · {identificativo} / {impronta_carta(riga)}"
                            inviato = invia(errore, risponde_a=ricevuto["message_id"])
                            memorizza_messaggi(registro, inviato)
                            continue

                    if cursore.get("update", 0) < offset:
                        salva_cursore(update=offset, update_salvato_il=int(time()))
            except (OSError, ValueError) as errore:
                registra_problema("Elaborazione dei comandi sospesa, riprovo", errore)
                sleep(5)
    except KeyboardInterrupt:
        return 0
    finally:
        sessione_polling.close()
        invii_foto.shutdown(cancel_futures=True)
        archiviazioni.shutdown()
        diretta.ferma()
        if scansione.lavoro is not None:
            scansione.arresto.set()
            scansione.lavoro.join()
        if scansione.lavoro_foto is not None:
            scansione.lavoro_foto.join()
        if scansione.lavoro_stato is not None:
            scansione.lavoro_stato.join()
        if scansione.lavoro_catalogo is not None:
            scansione.lavoro_catalogo.join()
