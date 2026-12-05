"""Lettura e scrittura del catalogo CSV locale."""

import csv
from contextlib import contextmanager
from io import StringIO
import json

from archivio.file_locali import DATI, scrivi_atomico
from archivio.foto import leggi_progressivo
from archivio.stato import blocco_esclusivo, scrivi_json

from .schema import (
    COLONNE, COLONNE_VALORE, DA_RIGUARDARE, ESITO, campi_mancanti, leggi_catalogo, riga_da_dati, verifica_uguaglianza,
)


RESET_IN_CORSO = DATI / "azzera_catalogo.json"
FILE_CATALOGO = DATI / "catalogo_locale.csv"


def leggi_azzeramento(percorso):
    try:
        azzeramento = json.loads(percorso.read_bytes())
    except FileNotFoundError:
        return None
    if not isinstance(azzeramento, dict):
        raise ValueError("Registro dell’azzeramento non valido.")
    return azzeramento


class CatalogoLocale:
    def __init__(self, percorso):
        self.percorso = percorso
        self.azzeramenti_scatole = percorso.with_name("azzeramenti_scatole.json")

    @contextmanager
    def allineamento(self, *, attesa=2):
        with blocco_esclusivo(self.percorso.with_suffix(".allineamento.lock"), attesa=attesa) as libero:
            if not libero:
                raise OSError("Catalogo in sincronizzazione. Riprova tra poco.")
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
        indice = COLONNE.index("Scatola")
        for id_, riga in righe.items():
            if riga[indice].strip().upper() == scatola and CatalogoLocale._oltre_azzeramento(id_, dopo):
                yield riga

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
                raise OSError("CSV locale occupato.")
            yield

    def leggi(self, *, durante_azzeramento=False):
        if not durante_azzeramento and (azzeramento := leggi_azzeramento(RESET_IN_CORSO)) is not None:
            scatola = azzeramento.get("scatola")
            comando = f"/azzerascatola {scatola}" if scatola else "/azzeracatalogo"
            raise ValueError(f"Azzeramento in sospeso. Ripeti {comando} e conferma.")
        try:
            contenuto = self.percorso.read_bytes().decode("utf-8-sig")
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

    def registra(self, dati, *, consenti_esistente=False):
        riga = riga_da_dati(dati)
        with self.transazione():
            _, catalogo = self.leggi()
            if riga[0] in catalogo:
                if consenti_esistente:
                    verifica_uguaglianza(riga, catalogo[riga[0]], consenti_completamento=True, ignora=COLONNE_VALORE)
                    return list(catalogo).index(riga[0]) + 2, catalogo[riga[0]]
                raise ValueError("Scansione già registrata nel CSV locale.")
            catalogo[riga[0]] = riga
            self.scrivi(catalogo)
        return len(catalogo) + 1, riga
