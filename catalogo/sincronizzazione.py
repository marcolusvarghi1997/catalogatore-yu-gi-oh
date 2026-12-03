"""Allineamento del CSV locale con Google Sheets per ID scansione."""

from .schema import (
    CELLE_VALORE, CODICE_CARTA, COLONNE, COLONNE_PRECEDENTI, COLONNE_VALORE, riga_da_dati, verifica_uguaglianza,
)


class CatalogoSincronizzato:
    def __init__(self, locale, google):
        self.locale = locale
        self.google = google

    def sincronizza(self, pendente=None):
        with self.locale.allineamento():
            return self._sincronizza(pendente)

    def _sincronizza(self, pendente):
        with self.locale.transazione():
            _, locali = self.locale.leggi()
        intestazioni_google, online = self.google.leggi()
        unione = online.copy()
        da_sincronizzare = list(locali.values())
        if pendente is not None:
            da_sincronizzare.append(riga_da_dati(pendente))
        for riga in da_sincronizzare:
            if riga[0] not in unione:
                unione[riga[0]] = riga
            else:
                verifica_uguaglianza(riga, unione[riga[0]], consenti_completamento=True, ignora=COLONNE_VALORE)
        if intestazioni_google == COLONNE_PRECEDENTI:
            self.google.aggiungi_cardmarket()
            intestazioni_google = COLONNE
        if intestazioni_google != COLONNE:
            self.google.scrivi(1, [list(COLONNE), *unione.values()])
            mancanti = []
        else:
            mancanti = list(unione.values())[len(online):]
        for inizio in range(0, len(mancanti), 100):
            self.google.scrivi(len(online) + inizio + 2, mancanti[inizio:inizio + 100])
        with self.locale.transazione():
            intestazioni_locali, correnti = self.locale.leggi()
            if correnti.keys() != locali.keys():
                raise ValueError("Il CSV è cambiato durante la sincronizzazione. Riprova.")
            # L'aggiornamento prezzi può aver modificato il CSV dopo la lettura di Sheets.
            for identificativo, riga in correnti.items():
                if riga[CELLE_VALORE] != locali[identificativo][CELLE_VALORE]:
                    aggiornata = unione[identificativo].copy()
                    aggiornata[CELLE_VALORE] = riga[CELLE_VALORE]
                    unione[identificativo] = aggiornata
            if intestazioni_locali != COLONNE or list(correnti.items()) != list(unione.items()):
                self.locale.scrivi(unione)
        return len(unione)

    def completa(self, identificativo, campi_da_aggiungere):
        with self.locale.allineamento():
            _, locali = self.locale.leggi()
            if identificativo not in locali:
                raise ValueError("La scansione non è nel CSV. Se è su Google Sheets, usa /sincronizza.")
            riga = dict(zip(COLONNE, locali[identificativo]))
            campi = campi_da_aggiungere(riga)
            intestazioni, online = self.google.leggi()
            if identificativo in online:
                aggiornamenti = {}
                for campo, valore in campi.items():
                    presente = online[identificativo][COLONNE.index(campo)]
                    if presente and presente != valore:
                        raise ValueError(f"Il campo {campo} ha già un altro valore su Google Sheets. Usa /sincronizza.")
                    if not presente:
                        colonna = "Passcode" if campo == CODICE_CARTA and campo not in intestazioni else campo
                        aggiornamenti[intestazioni.index(colonna) + 1] = valore
                if aggiornamenti:
                    numero = list(online).index(identificativo) + 2
                    self.google.completa(numero, aggiornamenti)
            with self.locale.transazione():
                _, correnti = self.locale.leggi()
                for campo, valore in campi.items():
                    correnti[identificativo][COLONNE.index(campo)] = valore
                self.locale.scrivi(correnti)
        return campi, identificativo in online

    def registra(self, dati):
        numero, riga = self.locale.registra(dati)
        self.google.registra(numero, riga)
