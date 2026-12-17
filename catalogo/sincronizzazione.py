"""Allineamento del CSV locale con Google Sheets per ID scansione."""

from collections import Counter
from contextlib import suppress
import sys

from acquisizione.ocr import lingua_stampa
from archivio.file_locali import apri_lettura_condivisa, scrivi_atomico
from archivio.stato import COUNT_SHEETS, registra_errore, scrivi_json

from .correzioni import CAMPI_DERIVATI, CAMPI_EDITABILI, CAMPI_OCR, MANUALE, carica_catalogo, correggi, dati_stampa_mancanti
from .google_sheets import CatalogoGoogle, errore_sheets_temporaneo
from .formati import uscita
from .locale import CSVLocaleOccupato, FILE_CATALOGO, RESET_IN_CORSO, CatalogoLocale, CatalogoOccupato
from .schema import (
    CAMPI_GESTIONE_COPIA, CAMPI_RICONOSCIMENTO, CAMPI_USCITA, CODICE_CARTA, COLONNA_EDIZIONE, COLONNE, COLONNE_VALORE,
    DA_COMPLETARE, DA_RIGUARDARE, ESCLUSA, ESITO, I_STATO_COPIA, METADATI_SCANSIONE, campi_mancanti, riga_da_dati,
    scatola_corrente, segnaposto_revisione, verifica_uguaglianza,
)

CORREGGIBILI = (*CAMPI_EDITABILI, *CAMPI_DERIVATI, *CAMPI_OCR, *COLONNE_VALORE, COLONNA_EDIZIONE)
I_EDITABILI = tuple(COLONNE.index(campo) for campo in CAMPI_EDITABILI)
I_FONTE = COLONNE.index("Fonte riconoscimento")
I_ESITO = COLONNE.index(ESITO)
I_LINGUA = COLONNE.index("Lingua")
I_CODICE_SET = COLONNE.index("Codice set")
I_TRADUZIONE = tuple(COLONNE.index(campo) for campo in ("Nome catalogo IT", "Testo catalogo IT"))
I_RICONOSCIMENTO = {campo: COLONNE.index(campo) for campo in (*CAMPI_RICONOSCIMENTO, ESITO, "Tipo")}
I_GESTIONE_COPIA = tuple(COLONNE.index(campo) for campo in CAMPI_GESTIONE_COPIA)
I_USCITA = tuple(COLONNE.index(campo) for campo in CAMPI_USCITA)
I_DATI_USCITA = tuple(COLONNE.index(campo) for campo in (CODICE_CARTA, "ID YGOPRODeck", "Tipo", "Set"))
FASE_SINCRONIZZAZIONE = "sincronizzazione Google Sheets"
INTERVALLO_SYNC = 20
ATTESE_RETE = (INTERVALLO_SYNC, 40, 80, 120)


def stampa_coreana(riga):
    return riga[I_LINGUA].upper() in ("KR", "KO") or lingua_stampa(riga[I_CODICE_SET]) == "KR"


def salva_conteggi_sheets(percorso, righe):
    riconosciute = Counter(scatola_corrente(riga) for riga in righe.values()
                           if riga[I_STATO_COPIA] != ESCLUSA and riga[I_ESITO] != DA_RIGUARDARE
                           and not campi_mancanti({c: riga[i] for c, i in I_RICONOSCIMENTO.items()}))
    scrivi_json(percorso, riconosciute)


def ultima_sincronizzazione(percorso):
    try:
        return percorso.with_suffix(".sincronizzato").stat().st_mtime_ns
    except FileNotFoundError:
        return 0


def esegui_sincronizzazione(stop, *, prezzi=None):
    catalogo = None
    ultimo_errore = None
    errori_rete = 0
    while not stop.is_set():
        attesa = INTERVALLO_SYNC
        allineato = False
        if not RESET_IN_CORSO.exists():
            try:
                if catalogo is None:
                    catalogo = CatalogoSincronizzato(CatalogoLocale(FILE_CATALOGO), CatalogoGoogle.da_ambiente())
                totale = catalogo.sincronizza(conteggi=COUNT_SHEETS, attesa=0)
                print(f"Google Sheets allineato · {totale} scansioni", flush=True)
                allineato = True
                ultimo_errore = None
                errori_rete = 0
            except CatalogoOccupato:
                pass
            except Exception as errore:
                if isinstance(errore, CSVLocaleOccupato):
                    attesa = 1
                messaggio = f"{type(errore).__name__}: {errore}"
                if errore_sheets_temporaneo(errore):
                    attesa = ATTESE_RETE[min(errori_rete, len(ATTESE_RETE) - 1)]
                    errori_rete += 1
                    print(f"Google Sheets · {messaggio} · nuovo tentativo tra {attesa} s", file=sys.stderr, flush=True)
                    registra_errore(FASE_SINCRONIZZAZIONE, messaggio, inoltra_telegram=errori_rete == 3)
                elif messaggio != ultimo_errore:
                    print(f"Google Sheets · {messaggio}", file=sys.stderr, flush=True)
                    registra_errore(FASE_SINCRONIZZAZIONE, messaggio)
                    ultimo_errore = messaggio
        if prezzi is not None:
            try:
                if prezzi.poll():
                    proposte = prezzi.recv()
                    prezzi.send(_esito_prezzi(catalogo if allineato else None, proposte))
            except (BrokenPipeError, EOFError):
                prezzi = None
        stop.wait(attesa)


def _esito_prezzi(catalogo, proposte):
    if catalogo is None:
        return None, "Attendi il prossimo allineamento con Google Sheets."
    if proposte is None:
        return 0, None
    from .manutenzione import pubblica_valori

    try:
        return pubblica_valori(catalogo.locale, proposte, google=catalogo.google), None
    except Exception as errore:
        print(f"Google Sheets · pubblicazione prezzi · {type(errore).__name__}", file=sys.stderr, flush=True)
        dettaglio = str(errore) if isinstance(errore, ValueError) else "Controlla il terminale e riprova."
        return None, dettaglio


class CatalogoSincronizzato:
    def __init__(self, locale, google):
        self.locale = locale
        self.google = google

    def allineato_con_foglio(self):
        try:
            with apri_lettura_condivisa(self.locale.percorso.with_suffix(".sincronizzato")) as file:
                return file.read() == self.google.id_foglio.encode()
        except FileNotFoundError:
            return False

    def sincronizza(self, pendente=None, *, conteggi=None, attesa=2):
        with self.locale.allineamento(attesa=attesa):
            online = self._sincronizza(pendente)
            if conteggi is not None:
                salva_conteggi_sheets(conteggi, online)
            self.google.prepara_coreane(sum(map(stampa_coreana, online.values())))
            return len(online)

    def _sincronizza(self, pendente, tentativi=3):
        _, locali = self.locale.leggi()
        intestazioni_google, online = self.google.leggi()
        if self.google.migra(intestazioni_google) is True:
            intestazioni_google, online = self.google.leggi()
            if intestazioni_google != COLONNE:
                raise RuntimeError("Google Sheets non ha confermato le intestazioni del catalogo.")
        finali = self._unisci(locali, online, pendente)
        if finali is None:
            if tentativi > 1:
                return self._sincronizza(pendente, tentativi - 1)
            raise ValueError("Google Sheets è cambiato durante la sincronizzazione. Riprova.")
        self.google.evidenzia_revisioni()
        with self.locale.transazione():
            intestazioni_locali, correnti = self.locale.leggi()
            if any(riga != correnti.get(identificativo) for identificativo, riga in locali.items()):
                raise ValueError("Il CSV è cambiato durante la sincronizzazione. Riprova.")
            aggiunte = {}
            for identificativo, riga in correnti.items():
                if identificativo in locali:
                    continue
                if identificativo in finali:
                    verifica_uguaglianza(riga, finali[identificativo], consenti_completamento=True,
                                         ignora=COLONNE_VALORE)
                else:
                    aggiunte[identificativo] = riga
            da_salvare = finali | aggiunte if aggiunte else finali
            if (da_salvare or intestazioni_locali) and (
                intestazioni_locali != COLONNE or list(correnti.items()) != list(da_salvare.items())
            ):
                self.locale.scrivi(da_salvare)
        with suppress(OSError):
            indicatore = self.locale.percorso.with_suffix(".sincronizzato")
            scrivi_atomico(indicatore, lambda file: file.write(self.google.id_foglio.encode()))
        return finali

    def _unisci(self, locali, online, pendente):
        unione = online.copy()
        riga_pendente = riga_da_dati(pendente) if pendente is not None else None
        if riga_pendente is not None and riga_pendente[0] in locali:
            presente = locali[riga_pendente[0]]
            verifica_uguaglianza(riga_pendente, presente, consenti_completamento=True,
                                 ignora=(*CAMPI_GESTIONE_COPIA,
                                         *(CORREGGIBILI if presente[I_FONTE] == MANUALE else COLONNE_VALORE)))
        da_sincronizzare = locali.copy()
        if pendente is not None:
            da_sincronizzare.setdefault(riga_pendente[0], riga_pendente)
        correzioni = {}
        catalogo = None
        ridimensiona = False

        def integra_metadati(riga):
            nonlocal catalogo
            celle = {}
            if riga[I_ESITO] == DA_RIGUARDARE:
                return celle
            if any(not riga[i] for i in I_USCITA):
                valori = uscita(*(riga[i] for i in I_DATI_USCITA))
                celle = {i + 1: v for i, v in zip(I_USCITA, valori) if v and not riga[i]}
            da_compilare = [i for i in I_TRADUZIONE if not riga[i]]
            if not da_compilare or not stampa_coreana(riga):
                return celle
            if catalogo is None:
                try:
                    catalogo = carica_catalogo()
                except FileNotFoundError:
                    return celle
            dati = dati_stampa_mancanti(catalogo, dict(zip(COLONNE, riga)))
            return celle | {i + 1: dati[COLONNE[i]] for i in da_compilare if dati.get(COLONNE[i])}

        for numero, (identificativo, riga_online) in enumerate(online.items(), 2):
            precedente = da_sincronizzare.get(identificativo)
            if precedente is None:
                continue
            cambiata = any(precedente[indice] != riga_online[indice] for indice in I_EDITABILI)
            ridimensiona |= cambiata
            if DA_RIGUARDARE in (precedente[I_ESITO], riga_online[I_ESITO]):
                verifica_uguaglianza(precedente, riga_online,
                                     ignora=set(COLONNE) - set(METADATI_SCANSIONE))
                if riga_online[I_ESITO] == DA_RIGUARDARE and not campi_mancanti(dict(zip(COLONNE, riga_online))):
                    aggiornata = riga_online.copy()
                    aggiornata[I_ESITO] = aggiornata[I_FONTE] = MANUALE
                    correzioni[numero] = {I_ESITO + 1: MANUALE, I_FONTE + 1: MANUALE}
                    unione[identificativo] = aggiornata
                continue
            manuale = riga_online[I_FONTE] == MANUALE
            verifica_uguaglianza(precedente, riga_online, consenti_completamento=True,
                                 ignora=(*CAMPI_GESTIONE_COPIA,
                                         *(CORREGGIBILI if cambiata or manuale else COLONNE_VALORE)))
            if cambiata:
                if catalogo is None:
                    catalogo = carica_catalogo()
                aggiornata = correggi(catalogo, precedente, riga_online)
                celle = {indice: nuovo for indice, (vecchio, nuovo) in
                         enumerate(zip(riga_online, aggiornata, strict=True), 1) if vecchio != nuovo}
                if celle:
                    correzioni[numero] = celle
                unione[identificativo] = aggiornata
        for numero, (identificativo, riga_online) in enumerate(online.items(), 2):
            precedente = da_sincronizzare.get(identificativo)
            aggiornata = unione[identificativo]
            celle = integra_metadati(aggiornata)
            if precedente is not None:
                celle.update({i + 1: precedente[i] for i in I_GESTIONE_COPIA if riga_online[i] != precedente[i]})
            if celle:
                aggiornata = aggiornata.copy()
                for colonna, valore in celle.items():
                    aggiornata[colonna - 1] = valore
                unione[identificativo] = aggiornata
                correzioni.setdefault(numero, {}).update(celle)
        if correzioni:
            if self.google.scrivi_celle(correzioni, attesi=online) is False:
                return None
            if list(self.google.leggi()[1].items()) != list(unione.items()):
                return None
        mancanti = []
        for id_, riga in da_sincronizzare.items():
            if id_ in online:
                continue
            celle = integra_metadati(riga)
            if celle:
                riga = riga.copy()
                for colonna, valore in celle.items():
                    riga[colonna - 1] = valore
            mancanti.append(riga)
        for inizio in range(0, len(mancanti), 100):
            self.google.scrivi(len(online) + inizio + 2, mancanti[inizio:inizio + 100])
        if ridimensiona:
            self.google.adatta_colonne_editabili()
        unione.update((riga[0], riga) for riga in mancanti)
        return unione

    def completa(self, identificativo, campi_da_aggiungere, *, attesa=2, pubblica=False):
        with self.locale.allineamento(attesa=attesa):
            _, locali = self.locale.leggi()
            if identificativo not in locali:
                raise ValueError("La scansione non è nel CSV. Se è su Google Sheets, usa /sincronizza.")
            riga = dict(zip(COLONNE, locali[identificativo]))
            campi = campi_da_aggiungere(riga)
            if not campi and not pubblica:
                return campi, False
            intestazioni, online = self.google.leggi()
            if pubblica and identificativo not in online:
                self._sincronizza(None)
                intestazioni, online = self.google.leggi()
                if identificativo not in online:
                    raise OSError("Google Sheets non ha confermato la scansione.")
                _, locali = self.locale.leggi()
                riga = dict(zip(COLONNE, locali[identificativo]))
                campi = campi_da_aggiungere(riga)
            compilata = riga | campi
            if campi:
                valori = uscita(*(compilata[COLONNE[i]] for i in I_DATI_USCITA))
                campi = campi | {k: v for k, v in zip(CAMPI_USCITA, valori)
                                 if v and not compilata[k] and (identificativo not in online or k in intestazioni)}
            if campi and not campi_mancanti(compilata):
                derivati = {}
                with suppress(FileNotFoundError):
                    derivati = dati_stampa_mancanti(carica_catalogo(), compilata)
                presente = dict(zip(COLONNE, online.get(identificativo, ())))
                campi = campi | {campo: valore for campo, valore in derivati.items()
                                 if (identificativo not in online or campo in intestazioni)
                                 and presente.get(campo, "") in ("", valore)}
                if riga[ESITO] in {DA_RIGUARDARE, DA_COMPLETARE}:
                    campi |= {ESITO: MANUALE, "Fonte riconoscimento": MANUALE}
            if identificativo in online:
                aggiornamenti = {}
                for campo, valore in campi.items():
                    presente = online[identificativo][COLONNE.index(campo)]
                    if presente and presente not in (valore, riga[campo]):
                        raise ValueError(f"Il campo {campo} ha già un altro valore su Google Sheets. Usa /sincronizza.")
                    if presente != valore:
                        colonna = "Passcode" if campo == CODICE_CARTA and campo not in intestazioni else campo
                        aggiornamenti[intestazioni.index(colonna) + 1] = valore
                if aggiornamenti:
                    numero = list(online).index(identificativo) + 2
                    self.google.completa(numero, aggiornamenti)
                if any(campo in campi for campo in CAMPI_EDITABILI):
                    self.google.adatta_colonne_editabili()
            if campi:
                with self.locale.transazione():
                    _, correnti = self.locale.leggi()
                    for campo, valore in campi.items():
                        correnti[identificativo][COLONNE.index(campo)] = valore
                    self.locale.scrivi(correnti)
        return campi, identificativo in online

    def segna_da_riguardare(self, identificativo, nome):
        with self.locale.allineamento(attesa=10):
            _, locali = self.locale.leggi()
            prima = locali.get(identificativo)
            riga = dict(zip(COLONNE, prima or ()))
            if not nome or riga.get("File foto") != nome or not campi_mancanti(riga):
                raise ValueError("La scansione nel catalogo è cambiata.")
            if riga[ESITO] == DA_RIGUARDARE:
                return
            intestazioni, online = self.google.leggi()
            if intestazioni != COLONNE or identificativo not in online or not self.google.preambolo:
                self._sincronizza(None)
                intestazioni, online = self.google.leggi()
                _, locali = self.locale.leggi()
                if locali.get(identificativo) != prima:
                    raise ValueError("La scansione è cambiata durante l’allineamento.")
            else:
                self.google.evidenzia_revisioni()
            dopo = riga_da_dati({campo: riga[campo] for campo in METADATI_SCANSIONE}
                               | segnaposto_revisione(identificativo) | {ESITO: DA_RIGUARDARE})
            presente = online[identificativo]
            if presente != dopo:
                verifica_uguaglianza(prima, presente, ignora=COLONNE_VALORE)
                numero = list(online).index(identificativo) + 2
                celle = {i: valore for i, valore in enumerate(dopo, 1) if presente[i - 1] != valore}
                if not self.google.scrivi_celle({numero: celle}, attesi=online):
                    raise ValueError("Google Sheets è cambiato durante il salvataggio.")
            with self.locale.transazione():
                _, correnti = self.locale.leggi()
                correnti[identificativo] = dopo
                self.locale.scrivi(correnti)

    def registra(self, dati):
        with self.locale.allineamento():
            numero, riga = self.locale.registra(dati)
            self.google.registra(numero, riga)
