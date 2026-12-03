"""Ciclo del catalogatore, richiamabile da Python."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from datetime import datetime
from time import monotonic
from uuid import uuid4

from acquisizione.area import AREA_60, area_pixel, leggi_area
from acquisizione.fotocamera_android import fotografa
from acquisizione.ocr import OCRDaVerificare, Riconoscitore, cataloghi_predefiniti, ruota_foto
from acquisizione.prospettiva import ritaglia_carta
from acquisizione.riferimenti import allinea_riferimenti, leggi_riferimenti
from archivio.file_locali import scrivi_atomico
from archivio.foto import (
    LIMITE_SCANSIONI, MOTIVO_FOTO_RECUPERO, salva_foto, salva_progressivo, valida_scatola,
)
from archivio.stato import (
    BLOCCO_SCANNER, COUNT_FILE as CONTEGGIO, FOTO_DOPO_RECUPERO, PENDENTE, RICHIESTA_ARRESTO,
    blocco_esclusivo, pubblica_stato, registra_errore, scrivi_json,
)
from catalogo.google_sheets import CatalogoGoogle
from catalogo.locale import FILE_CATALOGO, CatalogoLocale
from catalogo.schema import campi_mancanti, da_verificare
from catalogo.sincronizzazione import CatalogoSincronizzato
from esp32 import protocollo
from esp32.windows import arresta, porta_esp32
from acquisizione.retro import is_retro_tcg, piattaforma_vuota


def valida_parametri(totale):
    if totale is not None and totale < 1:
        raise ValueError("--totale deve essere positivo.")


def avvia_scansione(scatola, *, port=None, catalogo=None,
                    ir_active=protocollo.IR_ATTIVO, once=False, totale=None, locale=False, segnala=print,
                    arresto_richiesto=lambda: False, pronto=None, all_avvio=None, foto_da_verificare=None,
                    avviso_recupero=None):
    """Esegue una sessione in modo sincrono e passa i messaggi a segnala.

    La scatola può essere un codice o una funzione che lo restituisce.
    Restituisce 1 se once è attivo e non viene rilevata alcuna carta, altrimenti 0.
    Controlla arresto_richiesto prima di iniziare ogni carta.
    Chiama all_avvio con il blocco acquisito, prima dei controlli sulla sessione.
    Chiama pronto dopo i controlli di avvio, prima di alimentare la prima carta.
    Passa nome e motivo a foto_da_verificare per una carta incompleta, capovolta o dopo il recupero IR.
    Gli errori della sessione vengono propagati al chiamante.
    """
    sessione = None
    with ExitStack() as risorse:
        try:
            valida_parametri(totale)
            if ir_active not in (0, 1):
                raise ValueError("Il livello attivo del sensore IR deve essere 0 o 1.")
            if not risorse.enter_context(blocco_esclusivo(BLOCCO_SCANNER)):
                raise OSError("Un'altra sessione dello scanner è già aperta.")
            if all_avvio is not None:
                all_avvio()
            if PENDENTE.exists():
                raise OSError("C’è una carta da verificare. Usa --pendente e segui il README.")
            codice = valida_scatola(scatola() if callable(scatola) else scatola)
            sessione = Sessione(codice, totale)
            sessione.aggiorna(fase="avvio", ir_active=ir_active)
            porta = porta_esp32(port)
            esito = esegui(porta, sessione, catalogo=catalogo,
                           ir_active=ir_active, once=once, locale=locale, segnala=segnala,
                           arresto_richiesto=lambda: arresto_richiesto() or sessione.arresto_richiesto(),
                           pronto=pronto, foto_da_verificare=foto_da_verificare, avviso_recupero=avviso_recupero)
            sessione.aggiorna(fase="fermo")
            return esito
        except (KeyboardInterrupt, EOFError):
            if sessione:
                with suppress(OSError):
                    sessione.aggiorna(fase="fermo")
            raise
        except Exception as errore:
            fase = sessione.dati["fase"] if sessione else "avvio"
            messaggio = f"{type(errore).__name__}: {errore}"
            with suppress(OSError):
                registra_errore(fase, messaggio)
                if sessione:
                    sessione.aggiorna(fase="errore", ultimo_errore=messaggio)
            raise


class Sessione:
    def __init__(self, scatola, totale):
        self.inizio = monotonic()
        self.aggiornamento = 0
        self.progressivo = 0
        self.dati = {"sessione": uuid4().hex, "scatola": scatola, "totale_previsto": totale, "carte": 0, "fase": "avvio"}

    def prossimo_id(self):
        if self.progressivo >= LIMITE_SCANSIONI:
            raise ValueError("Raggiunto l’ultimo ID scansione disponibile (100000).")
        return f"{self.progressivo + 1:06d}"

    def riserva_id(self):
        salva_progressivo(self.progressivo + 1)
        self.progressivo += 1

    def arresto_richiesto(self):
        try:
            return RICHIESTA_ARRESTO.read_text(encoding="ascii") == self.dati["sessione"]
        except FileNotFoundError:
            return False

    def aggiorna(self, **dati):
        self.dati.update(dati)
        ora = monotonic()
        if dati or ora - self.aggiornamento >= 3:
            self.dati["secondi"] = ora - self.inizio
            pubblica_stato(self.dati)
            self.aggiornamento = ora

    def lcd(self):
        try:
            scrivi_atomico(CONTEGGIO, lambda file: file.write(f"{self.dati['carte']}\n".encode("ascii")))
        except OSError as errore:
            with suppress(OSError):
                registra_errore("contatore display", errore)


class CollegamentoWindows(protocollo.Collegamento):
    def __init__(self, porta, sessione, avviso_recupero=None):
        super().__init__(porta, self.salva_stato)
        self.sessione = sessione
        self.avviso_recupero = avviso_recupero
        self.recupero = False

    def salva_stato(self, stato):
        stato = list(stato)
        if self.sessione.dati.get("esp32") != stato:
            self.sessione.aggiorna(esp32=stato)

    def avvia_recupero(self):
        if not self.recupero:
            FOTO_DOPO_RECUPERO.touch()
            self.recupero = True
            self.sessione.aggiorna(fase="recupero automatico IR")
            if self.avviso_recupero:
                self.avviso_recupero(False)

    def concluso_recupero(self):
        if self.recupero:
            self.recupero = False
            if self.avviso_recupero:
                self.avviso_recupero(True)

    def verifica_collegamento(self):
        riga = super().verifica_collegamento()
        if riga.startswith("RECOVERING "):
            self.avvia_recupero()
        elif riga == "CAPTURE":
            self.concluso_recupero()
        fasi = {"FEEDING": "motori in movimento", "DETECTED": "carta rilevata", "CAPTURE": "fotografia",
                "DONE": "scarico completato"}
        if riga in fasi:
            self.sessione.aggiorna(fase=fasi[riga])
        else:
            self.sessione.aggiorna()
        return riga


def scarica_carta(collegamento, ir_active):
    collegamento.invia("EJECT")
    try:
        durata = 2 * protocollo.TEMPO_SERVO + protocollo.TEMPO_APERTURA + protocollo.tempo_massimo_recupero()
        collegamento.attendi("DONE", durata + 3)
    except protocollo.ErroreESP32 as errore:
        if str(errore) != "IR_BLOCKED":
            raise
        FOTO_DOPO_RECUPERO.touch()
        if not collegamento.recupero:
            raise protocollo.ErroreESP32("IR ancora occupato dopo lo scarico. Carica il nuovo catalogatore.ino "
                                        "per il recupero automatico senza riaprire la piattaforma. "
                                        "Usa /recupera per sbloccare lo scanner.") from errore
        raise protocollo.ErroreESP32("IR ancora occupato dopo il recupero automatico. "
                                    "Usa /recupera per un nuovo ciclo.") from errore
    protocollo.conferma_ir_libero(collegamento, ir_active)
    collegamento.concluso_recupero()


def attendi_lavoro(esecutore, collegamento, scadenza, funzione, *argomenti):
    if monotonic() >= scadenza:
        raise TimeoutError("Tempo scaduto durante foto, OCR o catalogazione.")
    return attendi_risultato(esecutore.submit(funzione, *argomenti), collegamento, scadenza)


def attendi_risultato(risultato, collegamento, scadenza):
    while not risultato.done():
        if monotonic() >= scadenza:
            raise TimeoutError("Tempo scaduto durante foto, OCR o catalogazione.")
        collegamento.verifica_collegamento()
    if monotonic() >= scadenza:
        raise TimeoutError("Tempo scaduto durante foto, OCR o catalogazione.")
    collegamento.verifica_collegamento()
    return risultato.result()


def nuova_carta(sessione, foglio, ir_active, locale):
    istante = datetime.now().astimezone()
    pendente = {"id": sessione.prossimo_id(), "scatola": sessione.dati["scatola"],
                "data": istante.isoformat(), "ir_active": ir_active,
                "destinazione": "locale" if locale else "CSV e Google Sheets", "fase": "attesa carta"}
    if isinstance(foglio, CatalogoSincronizzato):
        pendente["id_foglio"] = foglio.google.id_foglio
    return pendente


def carica_carta(collegamento, sessione, pendente):
    sessione.aggiorna(fase="attesa carta", angolo=None)
    collegamento.invia("BEGIN")
    normale = protocollo.PAUSA_AVVIO_DC + protocollo.TIMEOUT + protocollo.RITARDO_STEPPER + protocollo.RITARDO_DC
    try:
        collegamento.attendi("CAPTURE", protocollo.TEMPO_SERVO + max(normale, protocollo.tempo_massimo_recupero()) + 3)
    except protocollo.ErroreESP32 as errore:
        if str(errore) == "DETECT_TIMEOUT":
            pendente["fase"] = "nessuna carta"
            return False
        if str(errore) == "IR_BLOCKED":
            FOTO_DOPO_RECUPERO.touch()
            raise protocollo.ErroreESP32("IR ancora occupato dopo il recupero automatico. "
                                        "Usa /recupera per un nuovo ciclo.") from errore
        raise

    pendente["fase"] = "carta sulla piattaforma"
    return True


def scansione(collegamento, sessione, esecutore, riconoscitore, foglio, *,
              ir_active, locale, segnala, area_60=None, riferimento=None, foto_da_verificare=None,
              pendente_caricato=None, anticipa=None):
    inizio = monotonic()
    pendente = pendente_caricato
    if pendente is None:
        pendente = nuova_carta(sessione, foglio, ir_active, locale)
        scrivi_json(PENDENTE, pendente)
        if not carica_carta(collegamento, sessione, pendente):
            PENDENTE.unlink()
            return False
    scrivi_json(PENDENTE, pendente)
    recupero = None
    with suppress(FileNotFoundError):
        recupero = FOTO_DOPO_RECUPERO.stat().st_mtime_ns
    identificativo = pendente["id"]
    scatola = pendente["scatola"]
    istante = datetime.fromisoformat(pendente["data"])

    def lavoro(funzione, *argomenti):
        return attendi_lavoro(esecutore, collegamento, scadenza, funzione, *argomenti)

    tentativi_falliti = []

    def segnala_tentativo(messaggio):
        segnala(messaggio)
        tentativi_falliti.append(messaggio)

    letture = []
    foto_scelta = None
    foto_carta = None
    bordo = None
    retro = False
    scaricata = False
    errore_movimento = None
    successiva = None
    foto_recupero = None
    motivo_ocr = ""
    angolo_foto = protocollo.ANGOLI_SCATTO[1]

    def foto_orientata():
        foto = foto_carta if foto_carta is not None else foto_scelta
        if bordo is not None:
            return ruota_foto(foto, 90)
        if retro:
            return foto
        rotazioni = {lettura["rotazione"] for lettura in letture if lettura.get("rotazione") is not None}
        a_60 = [lettura["rotazione"] for lettura in letture if lettura["angolo"] == angolo_foto
                and lettura.get("rotazione") is not None]
        if a_60:
            return ruota_foto(foto, a_60[-1])
        return ruota_foto(foto, rotazioni.pop()) if len(rotazioni) == 1 else foto

    for angolo in protocollo.ANGOLI_SCATTO:
        if angolo != protocollo.ANGOLO_MIN:
            sessione.aggiorna(fase=f"inclinazione a {angolo}°", angolo=angolo)
            segnala(f"Nuova foto a {angolo}°.")
            collegamento.invia(f"RETAKE {angolo}")
            collegamento.attendi("RETAKE_READY", protocollo.TEMPO_SERVO + 2)
        scadenza = monotonic() + protocollo.TIMEOUT_ACQUISIZIONE_E_SALVATAGGIO
        sessione.aggiorna(fase=f"fotografia a {angolo}°", angolo=angolo)
        immagine = fotografa(collegamento.verifica_collegamento, segnala_tentativo)
        if angolo == angolo_foto:
            allineata, bordo = lavoro(allinea_riferimenti, immagine, riferimento)
            area = area_pixel(area_60, allineata.size) if area_60 is not None else None
            foto_scelta = allineata.crop(area) if area is not None else allineata
            if area_60 is not None and piattaforma_vuota(foto_scelta):
                sessione.aggiorna(fase="scarico a vuoto")
                scarica_carta(collegamento, ir_active)
                PENDENTE.unlink()
                segnala("Piattaforma vuota a 60°. Riprendo la ricerca della carta.")
                return None
            sessione.aggiorna(fase="rilevamento bordi a 60°")
            if bordo is not None and area is not None:
                bordo = bordo - area[:2]
            foto_carta = lavoro(ritaglia_carta, foto_scelta, area is not None, bordo)
        dopo_foto = monotonic() + protocollo.PAUSA_FOTO
        if tentativi_falliti:
            registra_errore("fotocamera ripresa", "\n".join(tentativi_falliti))
            tentativi_falliti.clear()
        sessione.aggiorna(fase=f"verifica visiva del retro a {angolo}°")
        ritaglio = foto_scelta if angolo == angolo_foto else immagine
        retro = retro or lavoro(is_retro_tcg, ritaglio)
        if retro:
            if foto_scelta is None:
                continue
            dati = {
                "Esito riconoscimento": "Carta capovolta",
                "Fonte riconoscimento": "Riconoscimento visivo del retro",
            }
            break
        sessione.aggiorna(fase=f"riconoscimento OCR a {angolo}°")
        lettura_in_corso = None
        if angolo == protocollo.ANGOLI_SCATTO[-1] and anticipa is not None and anticipa():
            lettura_in_corso = esecutore.submit(riconoscitore.leggi_fotogramma, immagine, angolo)
            foto_recupero = PENDENTE.with_name(f"foto_recupero_{identificativo}.jpg")
            scrivi_atomico(foto_recupero, lambda file: foto_orientata().save(file, format="JPEG", quality=90))
            pendente["foto_recupero"] = foto_recupero.name
            scrivi_json(PENDENTE, pendente)
            sessione.riserva_id()
            try:
                sessione.aggiorna(fase="scarico della carta")
                while monotonic() < dopo_foto:
                    collegamento.verifica_collegamento()
                scarica_carta(collegamento, ir_active)
                scaricata = True
                pendente["fase"] = "carta scaricata, OCR in corso"
                if anticipa():
                    successiva = nuova_carta(sessione, foglio, ir_active, locale)
                    pendente["successiva"] = successiva
                    scrivi_json(PENDENTE, pendente)
                    carica_carta(collegamento, sessione, successiva)
                scrivi_json(PENDENTE, pendente)
            except (OSError, protocollo.ErroreESP32) as errore:
                errore_movimento = errore
            scadenza = monotonic() + protocollo.TIMEOUT_ACQUISIZIONE_E_SALVATAGGIO
            sessione.aggiorna(fase=f"riconoscimento OCR a {angolo}°")
        try:
            lettura = (attendi_risultato(lettura_in_corso, collegamento, scadenza) if lettura_in_corso is not None
                       else lavoro(riconoscitore.leggi_fotogramma, immagine, angolo))
            letture.append(lettura)
            dati = lavoro(riconoscitore.riconosci, letture.copy())
            motivo_ocr = ""
        except OCRDaVerificare as errore:
            dati = errore.dati
            motivo_ocr = str(errore)
        except ValueError as errore:
            if foto_scelta is not None and foto_recupero is None:
                sessione.riserva_id()
                foto = lavoro(salva_foto, foto_orientata(), scatola, istante, "ND", identificativo)
                pendente["foto"] = foto.name
            scrivi_json(PENDENTE, dict(pendente, fase="riconoscimento da verificare", ocr=letture))
            raise
    if not retro and (da_verificare(dati) or (bordo is None and foto_carta is not None and not any(
            lettura["angolo"] == angolo_foto and lettura.get("rotazione") is not None for lettura in letture))):
        ritaglio = foto_carta if foto_carta is not None else foto_scelta if area_60 is not None else None
    else:
        ritaglio = None
    if ritaglio is not None:
        lettura = lavoro(riconoscitore.leggi_fotogramma, ritaglio, angolo_foto)
        letture.append(dict(lettura, zona="bordi carta" if foto_carta is not None else "ritaglio calibrato"))
        with suppress(OCRDaVerificare):
            verifica = lavoro(riconoscitore.riconosci, letture)
            if (len(campi_mancanti(verifica)) < len(campi_mancanti(dati))
                    and all(not dati.get(campo) or dati[campo] == verifica.get(campo)
                            for campo in ("Nome carta", "Codice set", "Passcode"))):
                dati = verifica
                motivo_ocr = ""
    dati = dati.copy()
    da_compilare = not retro and da_verificare(dati)
    if da_compilare:
        mancanti = campi_mancanti(dati)
        dettagli = [f"Campi mancanti · {', '.join(mancanti)}"]
        if motivo_ocr:
            dettagli.append(motivo_ocr)
        elif dati.get("Nome carta") and not dati.get("Codice set"):
            dettagli.append(f"Nome riconosciuto · {dati['Nome carta']}")
            if dati.get("Codice set OCR"):
                dettagli.append("Il codice letto non corrisponde con certezza a una stampa.")
            else:
                dettagli.append("L’OCR non ha letto un codice set utilizzabile.")
        if dati.get("Codice set OCR") and not dati.get("Codice set"):
            dettagli.append(f"Codice letto dalla fotocamera · {dati['Codice set OCR']}")
        motivo_ocr = "\n".join(dettagli)
        pendente["motivo_verifica"] = motivo_ocr
        pendente["ocr"] = letture
    codice_foto = "RETRO" if retro else "ND" if da_compilare else dati["Codice set"]
    if foto_recupero is None:
        sessione.riserva_id()
    foto = lavoro(salva_foto, foto_orientata(), scatola, istante, codice_foto, identificativo)
    if recupero is not None:
        motivo_ocr = "\n".join(filter(None, (MOTIVO_FOTO_RECUPERO, motivo_ocr)))
        pendente["motivo_foto"] = motivo_ocr
    dati["ID scansione"] = identificativo
    dati.update({"Data e ora": istante.isoformat(timespec="seconds"), "Scatola": scatola,
                 "File foto": foto.name, "Durata (s)": round(monotonic() - inizio, 2)})
    pendente.update(foto=foto.name, riga=dati, fase="salvataggio in corso")
    pendente.pop("foto_recupero", None)
    scrivi_json(PENDENTE, pendente)
    if foto_recupero is not None:
        with suppress(OSError):
            foto_recupero.unlink()
    sessione.aggiorna(fase=f"salvataggio {pendente['destinazione']}")
    lavoro(foglio.registra, dati)
    scrivi_json(PENDENTE, dict(pendente, fase="salvataggio e scarico confermati" if scaricata
                              else "salvataggio confermato, scarico in attesa"))

    def accoda():
        try:
            foto_da_verificare(foto.name, motivo_ocr)
            return True
        except Exception as errore:
            with suppress(OSError):
                registra_errore("coda foto", f"{foto.name}: {type(errore).__name__}: {errore}")
            return False

    if recupero is not None and foto_da_verificare is not None and accoda():
        with suppress(FileNotFoundError):
            if FOTO_DOPO_RECUPERO.stat().st_mtime_ns == recupero:
                FOTO_DOPO_RECUPERO.unlink()
    if errore_movimento is not None:
        raise errore_movimento
    if not scaricata:
        sessione.aggiorna(fase="scarico della carta")
        while monotonic() < dopo_foto:
            collegamento.verifica_collegamento()
        collegamento.verifica_collegamento()
        scarica_carta(collegamento, ir_active)
    ultima = dati.get("Nome carta") or f"{dati.get('Esito riconoscimento', 'Da compilare')} ({identificativo})"
    sessione.aggiorna(carte=sessione.dati["carte"] + 1, ultima_carta=ultima,
                      ultima_foto=foto.name, ultimo_id=identificativo, angolo_foto=angolo_foto)
    sessione.lcd()
    if recupero is None and (da_compilare or retro) and foto_da_verificare is not None:
        accoda()
    if successiva is not None and successiva["fase"] != "nessuna carta":
        scrivi_json(PENDENTE, successiva)
    else:
        PENDENTE.unlink()
    esito = "da compilare · " if da_compilare and dati.get("Nome carta") else ""
    segnala(f"{scatola} · {ultima} · foto salvata a {angolo_foto}° · {esito}{sessione.dati['carte']} scaricate")
    return successiva if successiva is not None else True


def esegui(porta_seriale, sessione, *, catalogo, ir_active, once, locale, segnala,
           arresto_richiesto, pronto=None, foto_da_verificare=None, avviso_recupero=None):
    area_60 = leggi_area(AREA_60)
    riferimento = leggi_riferimenti()
    catalogo_locale = CatalogoLocale(FILE_CATALOGO)
    if locale:
        catalogo_locale.verifica_intestazioni()
        foglio = catalogo_locale
        sessione.aggiorna(foglio="scansione locale")
    else:
        foglio = CatalogoSincronizzato(catalogo_locale, CatalogoGoogle.da_ambiente())
        sessione.aggiorna(fase="sincronizzazione catalogo")
        foglio.sincronizza()
        sessione.aggiorna(foglio="sincronizzato all’avvio")
    iniziali, sessione.progressivo = catalogo_locale.stato_scatola(sessione.dati["scatola"])
    sessione.aggiorna(carte=iniziali, carte_iniziali=iniziali)
    sessione.lcd()
    totale = sessione.dati["totale_previsto"]
    if totale is not None and iniziali >= totale:
        sessione.aggiorna(motivo_fine="totale_raggiunto")
        return 0
    riconoscitore = Riconoscitore(catalogo or cataloghi_predefiniti())
    sessione.aggiorna(ocr="caricato")
    with ThreadPoolExecutor(max_workers=1) as esecutore, protocollo.apri_porta(porta_seriale) as porta:
        porta.reset_input_buffer()
        collegamento = CollegamentoWindows(porta, sessione, avviso_recupero)
        stato, ir = collegamento.stato()
        sessione.aggiorna(esp32=[stato, ir], porta_esp32=porta_seriale)
        if stato != "IDLE":
            raise protocollo.ErroreESP32(f"ESP32 in stato {stato}. Verifica il ciclo in corso.")
        try:
            if arresto_richiesto():
                return 0
            sessione.aggiorna(fase="avvio fotocamera", fotocamera="verifica in corso")
            prova = fotografa(collegamento.verifica_collegamento, segnala)
            sessione.aggiorna(fotocamera=f"Android USB verificato · {prova.width}×{prova.height}")
            del prova
            protocollo.configura_esp32(collegamento, ir_active)
            if pronto is not None and not arresto_richiesto():
                pronto()
            vuote = 0
            caricata = None
            while caricata is not None or not arresto_richiesto():
                altre = not once and (totale is None or sessione.dati["carte"] + 1 < totale)
                esito = scansione(collegamento, sessione, esecutore, riconoscitore, foglio,
                                  ir_active=ir_active, locale=locale, segnala=segnala, area_60=area_60,
                                  riferimento=riferimento,
                                  foto_da_verificare=foto_da_verificare, pendente_caricato=caricata,
                                  anticipa=(lambda: not arresto_richiesto() and sessione.progressivo < LIMITE_SCANSIONI)
                                  if altre else None)
                caricata = esito if isinstance(esito, dict) else None
                if esito is None:
                    vuote += 1
                    if vuote >= 3:
                        raise protocollo.ErroreESP32("Tre rilevamenti IR consecutivi con piattaforma vuota.")
                    continue
                vuote = 0
                if not esito or (caricata is not None and caricata["fase"] == "nessuna carta"):
                    segnala("Nessuna altra carta rilevata.")
                    sessione.aggiorna(motivo_fine="timeout_carta")
                    return int(once)
                if once or (totale is not None and sessione.dati["carte"] >= totale):
                    sessione.aggiorna(motivo_fine="totale_raggiunto")
                    return 0
            return 0
        finally:
            arresta(collegamento)
