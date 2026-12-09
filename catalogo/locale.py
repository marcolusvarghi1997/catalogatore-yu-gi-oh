"""Lettura e scrittura del catalogo CSV locale."""

import csv
from contextlib import contextmanager, suppress
from io import StringIO
import json
from shutil import copyfileobj
from zipfile import BadZipFile

from archivio.file_locali import DATI, apri_lettura_condivisa, riprova_permesso, scrivi_atomico
from archivio.foto import NOME_FOTO, bozze_foto, leggi_progressivo, valida_scatola
from archivio.stato import PENDENTE, blocco_esclusivo, lavori_pronti, metadati_lavoro, scrivi_json

from .schema import (
    COLONNE, COLONNE_VALORE, DA_RIGUARDARE, ESCLUSA, ESITO, I_SCATOLA, I_SCATOLA_DESTINAZIONE, I_STATO_COPIA,
    campi_mancanti, leggi_catalogo, riga_da_dati, scatola_corrente, verifica_uguaglianza,
)


RESET_IN_CORSO = DATI / "azzera_catalogo.json"
FILE_CATALOGO = DATI / "catalogo_locale.csv"


class CatalogoOccupato(OSError):
    pass


class CSVLocaleOccupato(OSError):
    pass


def leggi_azzeramento(percorso):
    try:
        azzeramento = json.loads(percorso.read_bytes())
    except FileNotFoundError:
        return None
    if not isinstance(azzeramento, dict):
        raise ValueError("Registro dell’azzeramento non valido.")
    return azzeramento


def scarichi_in_attesa(lavori):
    pendenti = {}
    for lavoro in lavori:
        with suppress(FileNotFoundError, BadZipFile, ValueError, KeyError):
            pendenti[lavoro.stem] = metadati_lavoro(lavoro)["scatola"]
    for bozza in bozze_foto():
        if trovato := NOME_FOTO.fullmatch(bozza.stem):
            pendenti[trovato[3]] = trovato[1]
    return pendenti


class CatalogoLocale:
    def __init__(self, percorso):
        self.percorso = percorso
        self.azzeramenti_scatole = percorso.with_name("azzeramenti_scatole.json")

    @contextmanager
    def allineamento(self, *, attesa=2):
        with blocco_esclusivo(self.percorso.with_suffix(".allineamento.lock"), attesa=attesa) as libero:
            if not libero:
                raise CatalogoOccupato("Catalogo in sincronizzazione. Riprova tra poco.")
            yield

    def stato_scatola(self, scatola, *, azzera=False, pendenti=()):
        with self.transazione():
            _, righe = self.leggi()
            pendenti = set(pendenti) - righe.keys()
            ultimo_id = max((int(id_) for id_ in righe.keys() | pendenti if len(id_) == 6), default=0)
            progressivo = max(ultimo_id, leggi_progressivo())
            azzeramenti = self._leggi_azzeramenti_scatole()
            if azzera:
                azzeramenti[scatola] = progressivo
                scrivi_json(self.azzeramenti_scatole, azzeramenti)
                return 0, progressivo
            dopo = azzeramenti.get(scatola)
            totale = sum(1 for _ in self._righe_scatola(righe, scatola, dopo))
            return totale + sum(self._oltre_azzeramento(id_, dopo) for id_ in pendenti), progressivo

    @staticmethod
    def _oltre_azzeramento(identificativo, dopo):
        return dopo is None or (len(identificativo) == 6 and int(identificativo) > dopo)

    @staticmethod
    def _righe_scatola(righe, scatola, dopo):
        for id_, riga in righe.items():
            if (riga[I_STATO_COPIA] != ESCLUSA and scatola_corrente(riga) == scatola
                    and CatalogoLocale._oltre_azzeramento(id_, dopo)):
                yield riga

    def scaricate_totali(self):
        # La lettura condivisa del CSV atomico lascia scrivere OCR e Sheets mentre il display conta.
        pendenti = scarichi_in_attesa(lavori_pronti(self.percorso.with_name(PENDENTE.name)))
        _, righe = self.leggi()
        azzeramenti = self._leggi_azzeramenti_scatole()
        for id_, riga in righe.items():
            if riga[I_STATO_COPIA] == ESCLUSA:
                pendenti.pop(id_, None)
            else:
                pendenti[id_] = scatola_corrente(riga)
        return sum(self._oltre_azzeramento(id_, azzeramenti.get(scatola)) for id_, scatola in pendenti.items())

    def catalogate_scatola(self, scatola):
        with self.transazione():
            _, righe = self.leggi()
            dopo = self._leggi_azzeramenti_scatole().get(scatola)
            esito = COLONNE.index(ESITO)
            return sum(riga[esito] == DA_RIGUARDARE or not campi_mancanti(dict(zip(COLONNE, riga)))
                       for riga in self._righe_scatola(righe, scatola, dopo))

    def _leggi_azzeramenti_scatole(self):
        try:
            return json.loads(self.azzeramenti_scatole.read_bytes())
        except FileNotFoundError:
            return {}

    def cancella_azzeramento_scatola(self, scatola):
        azzeramenti = self._leggi_azzeramenti_scatole()
        if scatola in azzeramenti:
            del azzeramenti[scatola]
            scrivi_json(self.azzeramenti_scatole, azzeramenti)

    @contextmanager
    def transazione(self):
        with blocco_esclusivo(self.percorso.with_suffix(".lock"), attesa=2) as libero:
            if not libero:
                raise CSVLocaleOccupato("CSV locale occupato.")
            yield

    def leggi(self, *, durante_azzeramento=False):
        if not durante_azzeramento and (azzeramento := leggi_azzeramento(RESET_IN_CORSO)) is not None:
            scatola = azzeramento.get("scatola")
            comando = f"/azzerascatola {scatola}" if scatola else "/azzeracatalogo"
            raise ValueError(f"Azzeramento in sospeso. Ripeti {comando} e conferma.")
        try:
            with riprova_permesso(apri_lettura_condivisa, self.percorso) as file:
                contenuto = file.read().decode("utf-8-sig")
        except FileNotFoundError:
            return (), {}
        righe = list(csv.reader(StringIO(contenuto, newline=""), delimiter=";"))
        return tuple(righe[0]) if righe else (), leggi_catalogo(righe, "CSV locale")

    def verifica_intestazioni(self):
        with self.transazione():
            self.leggi()

    def scrivi(self, catalogo):
        testo = StringIO(newline="")
        scrittore = csv.writer(testo, delimiter=";")
        scrittore.writerow(COLONNE)
        scrittore.writerows(catalogo.values())
        scrivi_atomico(self.percorso, lambda file: file.write(testo.getvalue().encode("utf-8-sig")))

    def gestisci_copia(self, identificativo, *, esclusa=None, scatola=None):
        destinazione = valida_scatola(scatola) if scatola is not None else None
        with self.allineamento(), self.transazione():
            _, righe = self.leggi()
            if identificativo not in righe:
                raise ValueError("Scansione non presente nel catalogo.")
            riga = righe[identificativo]
            prima = riga.copy()
            if esclusa is not None:
                riga[I_STATO_COPIA] = ESCLUSA if esclusa else ""
            if destinazione is not None:
                riga[I_SCATOLA_DESTINAZIONE] = "" if destinazione == riga[I_SCATOLA].strip().upper() else destinazione
            if riga != prima:
                self.scrivi(righe)
            return dict(zip(COLONNE, riga))

    def registra(self, dati, *, consenti_esistente=False):
        riga = riga_da_dati(dati)
        with self.transazione():
            intestazioni, catalogo = self.leggi()
            if riga[0] in catalogo:
                if consenti_esistente:
                    verifica_uguaglianza(riga, catalogo[riga[0]], consenti_completamento=True, ignora=COLONNE_VALORE)
                    return list(catalogo).index(riga[0]) + 2, catalogo[riga[0]]
                raise ValueError("Scansione già registrata nel CSV locale.")
            if intestazioni == COLONNE:
                # Mantiene la sostituzione atomica senza serializzare di nuovo le righe già salvate.
                with riprova_permesso(apri_lettura_condivisa, self.percorso) as origine:
                    origine.seek(-1, 2)
                    terminata = origine.read(1) == b"\n"
                    if terminata:
                        origine.seek(0)
                        testo = StringIO(newline="")
                        csv.writer(testo, delimiter=";").writerow(riga)

                        def aggiungi(file):
                            copyfileobj(origine, file, length=1024 * 1024)
                            file.write(testo.getvalue().encode("utf-8"))

                        scrivi_atomico(self.percorso, aggiungi)
                        return len(catalogo) + 2, riga
            catalogo[riga[0]] = riga
            self.scrivi(catalogo)
            return len(catalogo) + 1, riga
