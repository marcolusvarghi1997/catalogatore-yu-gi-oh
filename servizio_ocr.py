"""Processo OCR indipendente, alimentato dai lavori persistiti su disco."""

from multiprocessing import get_context
from pathlib import Path
import sys
from time import monotonic
from traceback import print_exception

from acquisizione.area import AREA_60, leggi_area
from acquisizione.ocr import MotoreOCRNonDisponibile, Riconoscitore, cataloghi_predefiniti
from archivio.foto import accoda_foto
from archivio.stato import BLOCCO_OCR, PENDENTE, blocco_esclusivo, lavori_pronti, metadati_lavoro, registra_errore
from catalogo.google_sheets import id_foglio_configurato
from catalogo.locale import CSVLocaleOccupato, FILE_CATALOGO, RESET_IN_CORSO, CatalogoLocale
from elabora_scansioni import elabora_scansione


def esegui_ocr(chiudi, svuota):
    try:
        _esegui_ocr(chiudi, svuota)
    except KeyboardInterrupt:
        return


def _esegui_ocr(chiudi, svuota):
    riconoscitore = chiave_catalogo = None
    locale = CatalogoLocale(FILE_CATALOGO)
    ritentativi = {}
    with blocco_esclusivo(BLOCCO_OCR.with_suffix(".servizio.lock")) as attivo:
        if not attivo:
            return
        while not chiudi.is_set():
            lavoro = None
            with blocco_esclusivo(BLOCCO_OCR) as libero:
                if libero and not RESET_IN_CORSO.exists():
                    pronti = lavori_pronti(PENDENTE)
                    ritentativi = {l: ora for l, ora in ritentativi.items() if l in pronti}
                    lavoro = next((l for l in pronti if monotonic() >= ritentativi.get(l, (0, ""))[0]), None)
                if lavoro is not None:
                    try:
                        dati = metadati_lavoro(lavoro)
                        print(f"Lettura OCR · {dati['id']}", flush=True)
                        percorsi = tuple(map(Path, dati.get("cataloghi") or cataloghi_predefiniti()))
                        if chiave_catalogo != percorsi:
                            riconoscitore = Riconoscitore(percorsi)
                            chiave_catalogo = percorsi
                        id_foglio = None if dati["destinazione"] == "locale" else id_foglio_configurato()
                        area = dati["area_60"] if "area_60" in dati else leggi_area(AREA_60)
                        riga, _ = elabora_scansione(lavoro, riconoscitore, locale, area, accoda_foto, id_foglio=id_foglio)
                        print(f"OCR concluso · {dati['id']} · {riga.get('Nome carta') or 'nome da compilare'} · "
                              f"{riga.get('Codice set') or 'set da compilare'}", flush=True)
                    except Exception as errore:
                        fase = f"OCR scansione {lavoro.stem}"
                        guasto_motore = isinstance(errore, MotoreOCRNonDisponibile)
                        messaggio = str(errore) if guasto_motore else f"{type(errore).__name__}: {errore}"
                        _, precedente = ritentativi.get(lavoro, (0, ""))
                        attesa = 1 if isinstance(errore, CSVLocaleOccupato) else 15
                        ritentativi[lavoro] = monotonic() + attesa, messaggio
                        if messaggio != precedente:
                            print(f"{fase} · {messaggio}", file=sys.stderr, flush=True)
                            if guasto_motore:
                                print_exception(errore.__cause__, file=sys.stderr)
                            registra_errore(fase, messaggio)
            if lavoro is None:
                if svuota.is_set():
                    return
                chiudi.wait(.25)


class ProcessoOCR:
    def __init__(self, *, terminale=False):
        self.contesto = get_context("spawn")
        self.chiudi = self.contesto.Event()
        self.svuota = self.contesto.Event()
        self.processo = None
        self.terminale = terminale

    def avvia(self):
        funzione, args = esegui_ocr, (self.chiudi, self.svuota)
        if self.terminale:
            from telegram.terminali import esegui_in_terminale

            funzione, args = esegui_in_terminale, ("OCR", funzione, args)
        self.processo = self.contesto.Process(target=funzione, args=args,
                                              name="catalogatore-ocr", daemon=True)
        self.processo.start()

    def verifica(self):
        if self.processo.exitcode is not None:
            codice = self.processo.exitcode
            self.processo.close()
            if codice:
                registra_errore("processo OCR", f"Terminato con codice {codice}. Riavvio in corso.")
            self.avvia()

    def termina(self, *, svuota=False):
        (self.svuota if svuota else self.chiudi).set()
        self.processo.join()
        self.processo.close()
