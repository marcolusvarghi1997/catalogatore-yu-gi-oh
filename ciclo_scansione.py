"""Ciclo del catalogatore, richiamabile da Python."""

from contextlib import ExitStack, nullcontext, suppress
from datetime import datetime
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from accesso_scanner import accesso_scansione, foto_in_attesa
from acquisizione.area import AREA_60, area_pixel, leggi_area, ruota_area, salva_area
from acquisizione.fotocamera_android import FOTO_60_FLASH, fotografa, leggi_jpeg
from acquisizione.orientamento import rotazione_riferimenti, ruota_foto
from acquisizione.retro import piattaforma_vuota
from archivio.file_locali import apri_lettura_condivisa, riprova_permesso, scrivi_atomico
from archivio.foto import LIMITE_SCANSIONI, salva_progressivo, valida_scatola
from archivio.stato import (
    BLOCCO_SCANNER, COUNT_FILE as CONTEGGIO, FOTO_DOPO_RECUPERO, PENDENTE, RICHIESTA_ARRESTO, RICHIESTA_PAUSA,
    aggiorna_tempi_scansione, lavori_pronti, pubblica_stato, registra_errore,
    registra_evento, salva_lavoro, scrivi_json,
)
from catalogo.google_sheets import CatalogoGoogle
from catalogo.locale import FILE_CATALOGO, CatalogoLocale, CatalogoOccupato, scarichi_in_attesa
from catalogo.sincronizzazione import CatalogoSincronizzato
from esp32 import protocollo
from esp32.windows import arresta, porta_esp32


class RecuperoIREsaurito(protocollo.ErroreESP32):
    pass


def valida_parametri(totale):
    if totale is not None and totale < 1:
        raise ValueError("--totale deve essere positivo.")


def avvia_scansione(scatola, *, port=None, catalogo=None,
                    ir_active=protocollo.IR_ATTIVO, once=False, totale=None, locale=False, segnala=print,
                    arresto_richiesto=lambda: False, pronto=None, all_avvio=None,
                    avviso_recupero=None, seleziona_crop, conserva_calibrazione=False, revisione_telegram=False,
                    totale_sessione=False, sincronizzazione_in_background=False):
    """Esegue una sessione in modo sincrono e passa i messaggi a segnala.

    La scatola può essere un codice o una funzione che lo restituisce.
    Restituisce 1 se once è attivo e non viene rilevata alcuna carta, altrimenti 0.
    Controlla arresto e pausa prima di iniziare ogni carta.
    Chiama all_avvio con il blocco acquisito, prima dei controlli sulla sessione.
    Calibra il ritaglio con la prima carta e chiama pronto prima delle scansioni successive.
    Con totale_sessione, il totale indica le nuove carte da scaricare in questa sessione.
    Gli errori della sessione vengono propagati al chiamante.
    """
    sessione = None
    with ExitStack() as risorse:
        try:
            valida_parametri(totale)
            if not callable(seleziona_crop):
                raise ValueError("La scansione richiede la calibrazione del ritaglio.")
            if ir_active not in (0, 1):
                raise ValueError("Il livello attivo del sensore IR deve essere 0 o 1.")
            cedi_per_foto = risorse.enter_context(accesso_scansione(BLOCCO_SCANNER, arresto_richiesto))
            if cedi_per_foto is None:
                return 0
            if all_avvio is not None:
                all_avvio()
            if PENDENTE.exists():
                raise OSError("C’è una carta da verificare. Usa --pendente e segui il README.")
            codice = valida_scatola(scatola() if callable(scatola) else scatola)
            sessione = Sessione(codice, totale, revisione_telegram=revisione_telegram, totale_sessione=totale_sessione)
            sessione.aggiorna(fase="avvio", ir_active=ir_active)
            with suppress(OSError):
                registra_evento("avvio scansione", f"{codice} · sessione {sessione.dati['sessione']}")
            porta = porta_esp32(port)
            esito = esegui(porta, sessione, catalogo=catalogo,
                           ir_active=ir_active, once=once, locale=locale, segnala=segnala,
                           arresto_richiesto=lambda: arresto_richiesto() or sessione.arresto_richiesto(),
                           pausa_richiesta=sessione.pausa_richiesta,
                           pronto=pronto, avviso_recupero=avviso_recupero, seleziona_crop=seleziona_crop,
                           conserva_calibrazione=conserva_calibrazione, cedi_per_foto=cedi_per_foto,
                           sincronizzazione_in_background=sincronizzazione_in_background)
            sessione.concludi(sessione.dati.get("motivo_fine", "arresto_richiesto"))
            return esito
        except (KeyboardInterrupt, EOFError):
            if sessione:
                with suppress(OSError):
                    sessione.concludi("arresto_terminale")
            raise
        except Exception as errore:
            fase = sessione.dati["fase"] if sessione else "avvio"
            messaggio = f"{type(errore).__name__}: {errore}"
            with suppress(OSError):
                registra_errore(fase, messaggio, inoltra_telegram=not (
                    avviso_recupero and isinstance(errore, RecuperoIREsaurito)))
                if sessione:
                    sessione.concludi("errore", ultimo_errore=messaggio)
            raise


class Sessione:
    def __init__(self, scatola, totale, *, revisione_telegram=False, totale_sessione=False):
        self.inizio = monotonic()
        self.aggiornamento = 0
        self.stato_occupato = False
        self.carte_misurate = 0
        self.secondi_misurati = 0.0
        self.progressivo = 0
        self.revisione_telegram = revisione_telegram
        self.dati = {"sessione": uuid4().hex, "scatola": scatola,
                    "totale_previsto": None if totale_sessione else totale, "carte": 0, "fase": "avvio"}
        if totale_sessione and totale is not None:
            self.dati["totale_sessione"] = totale

    def prossimo_id(self):
        if self.progressivo >= LIMITE_SCANSIONI:
            raise ValueError("Raggiunto l’ultimo ID scansione disponibile (100000).")
        return f"{self.progressivo + 1:06d}"

    def riserva_id(self):
        salva_progressivo(self.progressivo + 1)
        self.progressivo += 1

    def arresto_richiesto(self):
        return self.richiesta(RICHIESTA_ARRESTO)

    def pausa_richiesta(self):
        return self.richiesta(RICHIESTA_PAUSA)

    def richiesta(self, percorso):
        try:
            with apri_lettura_condivisa(percorso) as file:
                return file.read() == self.dati["sessione"].encode("ascii")
        except FileNotFoundError:
            return False

    def aggiorna(self, *, forza=False, **dati):
        self.dati.update(dati)
        ora = monotonic()
        if forza or (dati and not self.stato_occupato) or ora - self.aggiornamento >= 3:
            self.dati["secondi"] = ora - self.inizio
            self.aggiornamento = ora
            try:
                pubblica_stato(self.dati)
            except OSError as errore:
                if not self.stato_occupato:
                    with suppress(OSError):
                        registra_errore("stato scanner", errore)
                self.stato_occupato = True
            else:
                self.stato_occupato = False

    def misura_carta(self, inizio):
        self.carte_misurate += 1
        self.secondi_misurati += monotonic() - inizio

    def concludi(self, motivo, **dati):
        self.aggiorna(forza=True, fase="errore" if motivo == "errore" else "fermo", motivo_fine=motivo, **dati)
        if self.carte_misurate:
            try:
                aggiorna_tempi_scansione(self.carte_misurate, self.secondi_misurati)
            except OSError as errore:
                with suppress(OSError):
                    registra_errore("tempi scansione", errore)
        with suppress(OSError):
            registra_evento("fine scansione",
                            f"{self.dati['scatola']} · sessione {self.dati['sessione']} · "
                            f"{self.dati['carte']} scaricate · {self.dati.get('coda_ocr', 0)} in coda OCR · "
                            f"{motivo} · {dati.get('ultimo_errore', '')}".rstrip(" ·"))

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
        self.aggiorna_coda = None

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
        if self.aggiorna_coda:
            self.aggiorna_coda()
        if riga.startswith("RECOVERING "):
            self.avvia_recupero()
        elif riga in {"IR_CLEAR", "CAPTURE"}:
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
        esito = collegamento.attendi(("DONE", "CAPTURE"), durata + 3)
    except protocollo.ErroreESP32 as errore:
        if str(errore) != "IR_BLOCKED":
            raise
        FOTO_DOPO_RECUPERO.touch()
        if not collegamento.recupero:
            raise protocollo.ErroreESP32("IR ancora occupato dopo lo scarico. Carica il nuovo catalogatore.ino "
                                        "per il recupero automatico senza riaprire la piattaforma. "
                                        "Usa /piattaforma per controllare lo scarico.") from errore
        raise RecuperoIREsaurito("IR ancora occupato dopo il recupero automatico. "
                                 "Usa /ciclorecupero per un nuovo ciclo.") from errore
    if esito == "CAPTURE":
        FOTO_DOPO_RECUPERO.touch()
        return False
    protocollo.conferma_ir_libero(collegamento, ir_active)
    collegamento.concluso_recupero()
    return True


def nuova_carta(sessione, foglio, ir_active, locale):
    istante = datetime.now().astimezone()
    pendente = {"id": sessione.prossimo_id(), "scatola": sessione.dati["scatola"],
                "data": istante.isoformat(), "ir_active": ir_active,
                "destinazione": "locale" if locale else "CSV e Google Sheets", "fase": "attesa carta"}
    if isinstance(foglio, CatalogoSincronizzato):
        pendente["id_foglio"] = foglio.google.id_foglio
    if sessione.revisione_telegram:
        pendente["revisione_telegram"] = True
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
            tipo = RecuperoIREsaurito if collegamento.recupero else protocollo.ErroreESP32
            raise tipo("IR ancora occupato dopo il recupero automatico. "
                       "Usa /ciclorecupero per un nuovo ciclo.") from errore
        raise

    pendente["fase"] = "carta sulla piattaforma"
    return True


def attendi_assestamento(collegamento, secondi):
    fine = monotonic() + secondi
    while (resto := fine - monotonic()) > 0:
        collegamento.verifica_collegamento()
        sleep(min(.05, resto))


def acquisisci_fotogrammi(collegamento, sessione, segnala, area_60):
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
            attendi_assestamento(collegamento, protocollo.PAUSA_TRA_FOTO)
        sessione.aggiorna(fase=f"fotografia a {angolo}°", angolo=angolo)
        con_flash = angolo == 60
        immagine = fotografa(collegamento.verifica_collegamento, segnala_tentativo, con_flash=con_flash)
        if tentativi_falliti:
            registra_errore("fotocamera ripresa", "\n".join(tentativi_falliti))
            tentativi_falliti.clear()
        if con_flash and area_60 is not None:
            ritaglio = immagine.crop(area_pixel(area_60, immagine.size))
            if piattaforma_vuota(ritaglio):
                return {}
        fotogrammi[angolo] = immagine.info["jpeg_originale"]
        if con_flash:
            fotogrammi[FOTO_60_FLASH] = immagine.info["jpeg_flash"]
    return fotogrammi


def scansione(collegamento, sessione, foglio, *, ir_active, locale, segnala, area_60=None, catalogo=None):
    inizio = monotonic()
    pendente = nuova_carta(sessione, foglio, ir_active, locale)
    scrivi_json(PENDENTE, pendente)
    if not carica_carta(collegamento, sessione, pendente):
        riprova_permesso(PENDENTE.unlink)
        return False
    scrivi_json(PENDENTE, pendente)
    if catalogo:
        pendente["cataloghi"] = [str(Path(percorso).resolve()) for percorso in catalogo]
    while True:
        fotogrammi = acquisisci_fotogrammi(collegamento, sessione, segnala, area_60)
        if fotogrammi:
            dopo_foto = monotonic() + protocollo.PAUSA_FOTO
            pendente.update(fase="scarico della carta", angolo_foto=protocollo.ANGOLI_SCATTO[1], area_60=area_60,
                            dopo_recupero=FOTO_DOPO_RECUPERO.exists(), durata=round(monotonic() - inizio, 2))
            lavoro = salva_lavoro(PENDENTE, pendente, fotogrammi)
            if "lavoro_ocr" not in pendente:
                sessione.riserva_id()
                pendente["lavoro_ocr"] = lavoro.name
            scrivi_json(PENDENTE, pendente)
            sessione.aggiorna(fase="scarico della carta")
            while monotonic() < dopo_foto:
                collegamento.verifica_collegamento()
        else:
            sessione.aggiorna(fase="scarico a vuoto")
        if scarica_carta(collegamento, ir_active):
            break
        segnala("IR liberato. Riparto dalle foto prima di alimentare un’altra carta.")
    riprova_permesso(PENDENTE.unlink)
    if "lavoro_ocr" in pendente:
        FOTO_DOPO_RECUPERO.unlink(missing_ok=True)
        return True
    segnala("Piattaforma vuota a 60°. Riprendo la ricerca della carta.")
    return None


def calibra_crop(collegamento, sessione, foglio, *, ir_active, locale, seleziona,
                 conserva, area_precedente, catalogo, segnala=print, cedi_per_foto=nullcontext):
    inizio = monotonic()
    dati = nuova_carta(sessione, foglio, ir_active, locale)
    scrivi_json(PENDENTE, dati)
    if not carica_carta(collegamento, sessione, dati):
        riprova_permesso(PENDENTE.unlink)
        return None
    scrivi_json(PENDENTE, dati)
    if conserva and catalogo:
        dati["cataloghi"] = [str(Path(percorso).resolve()) for percorso in catalogo]
    while True:
        if conserva:
            fotogrammi = acquisisci_fotogrammi(collegamento, sessione, segnala, None)
            foto = leggi_jpeg(fotogrammi[60])
            dati.update(angolo_foto=60, area_60=area_precedente, durata=round(monotonic() - inizio, 2),
                        dopo_recupero=FOTO_DOPO_RECUPERO.exists())
            lavoro = salva_lavoro(PENDENTE, dati, fotogrammi)
            if "lavoro_ocr" not in dati:
                sessione.riserva_id()
                dati["lavoro_ocr"] = lavoro.name
            scrivi_json(PENDENTE, dati)
        else:
            collegamento.invia("RETAKE 60")
            collegamento.attendi("RETAKE_READY", protocollo.TEMPO_SERVO + 2)
            attendi_assestamento(collegamento, protocollo.PAUSA_TRA_FOTO)
            foto = fotografa(collegamento.verifica_collegamento)
        attendi_assestamento(collegamento, protocollo.PAUSA_FOTO)
        if scarica_carta(collegamento, ir_active):
            break
    if conserva:
        FOTO_DOPO_RECUPERO.unlink(missing_ok=True)
        sessione.misura_carta(inizio)
    try:
        dati["fase"] = "scarico confermato, ritaglio in attesa"
        scrivi_json(PENDENTE, dati)
        if conserva:
            sessione.aggiorna(carte=sessione.dati["carte"] + 1)
            sessione.lcd()
        sessione.aggiorna(fase="attesa ritaglio a 60°", angolo=60)
        rotazione = rotazione_riferimenti(foto) or 0
        with cedi_per_foto():
            selezione = seleziona(ruota_foto(foto, rotazione), ruota_area(area_precedente, rotazione))
        area = ruota_area(selezione, -rotazione % 360)
        salva_area(area, AREA_60)
        if conserva:
            salva_lavoro(PENDENTE, dict(dati, area_60=area), fotogrammi)
        return area
    finally:
        riprova_permesso(PENDENTE.unlink, missing_ok=True)


def esegui(porta_seriale, sessione, *, catalogo, ir_active, once, locale, segnala,
           arresto_richiesto, pronto=None, avviso_recupero=None, seleziona_crop=None,
           conserva_calibrazione=False, pausa_richiesta=lambda: False, cedi_per_foto=None,
           sincronizzazione_in_background=False):
    try:
        area_60 = leggi_area(AREA_60)
    except ValueError:
        if seleziona_crop is None:
            raise
        area_60 = None
    catalogo_locale = CatalogoLocale(FILE_CATALOGO)
    if locale:
        catalogo_locale.verifica_intestazioni()
        foglio = catalogo_locale
        sessione.aggiorna(foglio="scansione locale")
    else:
        foglio = CatalogoSincronizzato(catalogo_locale, CatalogoGoogle.da_ambiente())
        while not (sincronizzazione_in_background and foglio.allineato_con_foglio()):
            sessione.aggiorna(fase="sincronizzazione catalogo")
            try:
                foglio.sincronizza()
            except CatalogoOccupato:
                if arresto_richiesto():
                    return 0
            else:
                break
        sessione.aggiorna(foglio="sincronizzazione in background" if sincronizzazione_in_background else "sincronizzato all’avvio")
    lavori = lavori_pronti(PENDENTE)
    scatola = sessione.dati["scatola"]
    pendenti = [id_ for id_, codice in scarichi_in_attesa(lavori).items() if codice == scatola]
    iniziali, sessione.progressivo = catalogo_locale.stato_scatola(scatola, pendenti=pendenti)
    ultimo_zip = max((int(l.stem) for l in lavori if l.stem.isdigit() and len(l.stem) == 6), default=0)
    sessione.progressivo = max(sessione.progressivo, ultimo_zip)
    richieste = sessione.dati.get("totale_sessione")
    totale = iniziali + richieste if richieste is not None else sessione.dati["totale_previsto"]
    sessione.aggiorna(carte=iniziali, carte_iniziali=iniziali, totale_previsto=totale, ocr="processo indipendente")
    sessione.lcd()
    if totale is not None and iniziali >= totale:
        sessione.aggiorna(motivo_fine="totale_raggiunto")
        return 0
    prossima_verifica = 0

    def aggiorna_coda():
        nonlocal prossima_verifica
        ora = monotonic()
        if ora >= prossima_verifica:
            prossima_verifica = ora + .5
            in_coda = len(lavori_pronti(PENDENTE))
            if in_coda != sessione.dati.get("coda_ocr"):
                sessione.aggiorna(coda_ocr=in_coda)

    with protocollo.apri_porta(porta_seriale) as porta:
        porta.reset_input_buffer()
        collegamento = CollegamentoWindows(porta, sessione, avviso_recupero)
        collegamento.aggiorna_coda = aggiorna_coda
        stato, ir = collegamento.stato()
        sessione.aggiorna(esp32=[stato, ir], porta_esp32=porta_seriale)
        if collegamento.versione != protocollo.VERSIONE_PROTOCOLLO:
            raise protocollo.ErroreESP32(f"Carica il firmware ESP32 con protocollo {protocollo.VERSIONE_PROTOCOLLO}.")
        if stato != "IDLE":
            raise protocollo.ErroreESP32(f"ESP32 in stato {stato}. Verifica il ciclo in corso.")

        def attendi_via():
            def foto_pendente():
                return cedi_per_foto is not None and foto_in_attesa(BLOCCO_SCANNER)

            secondi = sessione.dati.get("secondi_pausa", 0)
            inizio_pausa = monotonic()
            fase_pausa = None

            def aggiorna_pausa(fase):
                nonlocal fase_pausa
                if fase != fase_pausa:
                    sessione.aggiorna(forza=True, fase=fase, angolo=None)
                    fase_pausa = fase

            def attendi():
                sessione.dati["secondi_pausa"] = secondi + monotonic() - inizio_pausa
                collegamento.verifica_collegamento()
                sleep(.1)

            while not arresto_richiesto():
                if foto_pendente():
                    aggiorna_pausa("in pausa per foto")
                    with cedi_per_foto():
                        while foto_pendente():
                            attendi()
                elif pausa_richiesta():
                    aggiorna_pausa("in pausa")
                    attendi()
                else:
                    return True
            return False

        esito = 0
        try:
            if arresto_richiesto():
                return 0
            sessione.aggiorna(fase="avvio fotocamera", fotocamera="verifica in corso")
            prova = fotografa(collegamento.verifica_collegamento, segnala, con_flash=True)
            sessione.aggiorna(fotocamera=f"Android USB e flash verificati · {prova.width}×{prova.height}")
            del prova
            protocollo.configura_esp32(collegamento, ir_active)
            if seleziona_crop is not None:
                if not attendi_via():
                    return 0
                area_60 = calibra_crop(collegamento, sessione, foglio, ir_active=ir_active, locale=locale,
                                       seleziona=seleziona_crop, conserva=conserva_calibrazione,
                                       area_precedente=area_60, catalogo=catalogo, segnala=segnala,
                                       cedi_per_foto=cedi_per_foto or nullcontext)
                if area_60 is None:
                    sessione.aggiorna(motivo_fine="timeout_carta")
                    return int(once)
                if conserva_calibrazione and (once or (totale is not None and sessione.dati["carte"] >= totale)):
                    sessione.aggiorna(motivo_fine="totale_raggiunto", coda_ocr=len(lavori_pronti(PENDENTE)))
                    return 0
            if pronto is not None and not arresto_richiesto():
                pronto()
            vuote = 0
            while attendi_via():
                inizio_carta = monotonic()
                acquisita = scansione(collegamento, sessione, foglio, ir_active=ir_active,
                                      locale=locale, segnala=segnala, area_60=area_60, catalogo=catalogo)
                if acquisita is None:
                    vuote += 1
                    if vuote >= 3:
                        raise protocollo.ErroreESP32("Tre rilevamenti IR consecutivi con piattaforma vuota.")
                    continue
                vuote = 0
                if not acquisita:
                    if pausa_richiesta():
                        continue
                    segnala("Nessuna altra carta rilevata.")
                    sessione.aggiorna(motivo_fine="timeout_carta")
                    esito = int(once)
                    break
                sessione.misura_carta(inizio_carta)
                carte = sessione.dati["carte"] + 1
                sessione.aggiorna(carte=carte, coda_ocr=len(lavori_pronti(PENDENTE)))
                sessione.lcd()
                segnala(f"{sessione.dati['scatola']} · {carte} carte scaricate")
                if once or (totale is not None and carte >= totale):
                    sessione.aggiorna(motivo_fine="totale_raggiunto")
                    break
        finally:
            arresta(collegamento)
        return esito
