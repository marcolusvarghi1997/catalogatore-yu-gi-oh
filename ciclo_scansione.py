"""Ciclo del catalogatore, richiamabile da Python."""

from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack, suppress
from datetime import datetime
from queue import SimpleQueue
from time import monotonic
from uuid import uuid4

from acquisizione.area import AREA_60, area_pixel, leggi_area
from acquisizione.fotocamera_android import fotografa
from acquisizione.ocr import Riconoscitore, cataloghi_predefiniti
from acquisizione.retro import piattaforma_vuota
from archivio.file_locali import scrivi_atomico
from archivio.foto import LIMITE_SCANSIONI, salva_progressivo, valida_scatola
from archivio.stato import (
    BLOCCO_SCANNER, COUNT_FILE as CONTEGGIO, FOTO_DOPO_RECUPERO, PENDENTE, RICHIESTA_ARRESTO,
    blocco_esclusivo, lavori_ocr, pubblica_stato, registra_errore, scrivi_json,
)
from catalogo.google_sheets import CatalogoGoogle
from catalogo.locale import FILE_CATALOGO, CatalogoLocale
from catalogo.sincronizzazione import CatalogoSincronizzato
from elabora_scansioni import elabora_coda, elabora_scansione, salva_lavoro
from esp32 import protocollo
from esp32.windows import arresta, porta_esp32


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


def scarica_carta(collegamento, ir_active, avviato=None):
    collegamento.invia("EJECT")
    if avviato is not None:
        avviato()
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


def scansione(collegamento, sessione, coda, foglio, *, ir_active, locale, segnala, area_60=None):
    inizio = monotonic()
    pendente = nuova_carta(sessione, foglio, ir_active, locale)
    scrivi_json(PENDENTE, pendente)
    if not carica_carta(collegamento, sessione, pendente):
        PENDENTE.unlink()
        return False
    scrivi_json(PENDENTE, pendente)
    dopo_recupero = FOTO_DOPO_RECUPERO.exists()
    angolo_foto = protocollo.ANGOLI_SCATTO[1]
    fotogrammi = {}
    tentativi_falliti = []

    def segnala_tentativo(messaggio):
        segnala(messaggio)
        tentativi_falliti.append(messaggio)

    for angolo in protocollo.ANGOLI_SCATTO:
        if angolo != protocollo.ANGOLO_MIN:
            sessione.aggiorna(fase=f"inclinazione a {angolo}°", angolo=angolo)
            segnala(f"Nuova foto a {angolo}°.")
            collegamento.invia(f"RETAKE {angolo}")
            collegamento.attendi("RETAKE_READY", protocollo.TEMPO_SERVO + 2)
        sessione.aggiorna(fase=f"fotografia a {angolo}°", angolo=angolo)
        immagine = fotografa(collegamento.verifica_collegamento, segnala_tentativo)
        if tentativi_falliti:
            registra_errore("fotocamera ripresa", "\n".join(tentativi_falliti))
            tentativi_falliti.clear()
        if angolo == angolo_foto and area_60 is not None:
            ritaglio = immagine.crop(area_pixel(area_60, immagine.size))
            if piattaforma_vuota(ritaglio):
                sessione.aggiorna(fase="scarico a vuoto")
                scarica_carta(collegamento, ir_active)
                PENDENTE.unlink()
                segnala("Piattaforma vuota a 60°. Riprendo la ricerca della carta.")
                return None
        fotogrammi[angolo] = immagine.info["jpeg_originale"]

    dopo_foto = monotonic() + protocollo.PAUSA_FOTO
    pendente.update(fase="scarico della carta", angolo_foto=angolo_foto, dopo_recupero=dopo_recupero,
                    durata=round(monotonic() - inizio, 2))
    lavoro = salva_lavoro(PENDENTE, pendente, fotogrammi)
    sessione.riserva_id()
    pendente["lavoro_ocr"] = lavoro.name
    scrivi_json(PENDENTE, pendente)
    if dopo_recupero:
        FOTO_DOPO_RECUPERO.unlink(missing_ok=True)
    sessione.aggiorna(fase="scarico della carta")
    while monotonic() < dopo_foto:
        collegamento.verifica_collegamento()
    scarica_carta(collegamento, ir_active, avviato=lambda: coda.put(lavoro))
    PENDENTE.unlink()
    return True


def esegui(porta_seriale, sessione, *, catalogo, ir_active, once, locale, segnala,
           arresto_richiesto, pronto=None, foto_da_verificare=None, avviso_recupero=None):
    area_60 = leggi_area(AREA_60)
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
    riconoscitore = None
    sospese = lavori_ocr(PENDENTE)
    if sospese:
        sessione.aggiorna(fase="ripresa OCR", coda_ocr=len(sospese))
        riconoscitore = Riconoscitore(catalogo or cataloghi_predefiniti())
        for numero, lavoro in enumerate(sospese, 1):
            dati, _ = elabora_scansione(lavoro, riconoscitore, foglio, area_60, foto_da_verificare)
            sessione.aggiorna(coda_ocr=len(sospese) - numero)
            segnala(f"Scansione {dati['ID scansione']} recuperata dall’OCR in coda.")
    iniziali, sessione.progressivo = catalogo_locale.stato_scatola(sessione.dati["scatola"])
    sessione.aggiorna(carte=iniziali, carte_iniziali=iniziali)
    sessione.lcd()
    totale = sessione.dati["totale_previsto"]
    if totale is not None and iniziali >= totale:
        sessione.aggiorna(motivo_fine="totale_raggiunto")
        return 0
    if riconoscitore is None:
        riconoscitore = Riconoscitore(catalogo or cataloghi_predefiniti())
    sessione.aggiorna(ocr="caricato", coda_ocr=0)
    coda = SimpleQueue()
    risultati = SimpleQueue()
    scaricate = iniziali

    def pubblica_risultati():
        while not risultati.empty():
            dati, angolo = risultati.get_nowait()
            id_ = dati["ID scansione"]
            ultima = dati.get("Nome carta") or f"{dati.get('Esito riconoscimento', 'Da compilare')} ({id_})"
            carte = sessione.dati["carte"] + 1
            sessione.aggiorna(carte=carte, coda_ocr=max(0, scaricate - carte), ultima_carta=ultima,
                              ultima_foto=dati["File foto"], ultimo_id=id_, angolo_foto=angolo)
            sessione.lcd()
            segnala(f"{sessione.dati['scatola']} · {ultima} · foto salvata a {angolo}° · {carte} catalogate")

    with ThreadPoolExecutor(max_workers=1) as esecutore, protocollo.apri_porta(porta_seriale) as porta:
        porta.reset_input_buffer()
        collegamento = CollegamentoWindows(porta, sessione, avviso_recupero)
        stato, ir = collegamento.stato()
        sessione.aggiorna(esp32=[stato, ir], porta_esp32=porta_seriale)
        if stato != "IDLE":
            raise protocollo.ErroreESP32(f"ESP32 in stato {stato}. Verifica il ciclo in corso.")
        esito = 0
        ocr = None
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
            ocr = esecutore.submit(elabora_coda, coda, risultati, riconoscitore, foglio, area_60, foto_da_verificare)
            vuote = 0
            while not arresto_richiesto():
                pubblica_risultati()
                if ocr.done():
                    ocr.result()
                acquisita = scansione(collegamento, sessione, coda, foglio, ir_active=ir_active,
                                      locale=locale, segnala=segnala, area_60=area_60)
                if acquisita is None:
                    vuote += 1
                    if vuote >= 3:
                        raise protocollo.ErroreESP32("Tre rilevamenti IR consecutivi con piattaforma vuota.")
                    continue
                vuote = 0
                if not acquisita:
                    segnala("Nessuna altra carta rilevata.")
                    sessione.aggiorna(motivo_fine="timeout_carta")
                    esito = int(once)
                    break
                scaricate += 1
                sessione.aggiorna(coda_ocr=scaricate - sessione.dati["carte"])
                if once or (totale is not None and scaricate >= totale):
                    sessione.aggiorna(motivo_fine="totale_raggiunto")
                    break
        finally:
            arresta(collegamento)
            coda.put(None)
        if ocr is not None:
            sessione.aggiorna(fase="completamento OCR")
            while not ocr.done():
                wait((ocr,), timeout=.25)
                pubblica_risultati()
                sessione.aggiorna()
            pubblica_risultati()
            ocr.result()
        return esito
