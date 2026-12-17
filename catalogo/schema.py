"""Intestazioni, normalizzazione e validazione delle righe di catalogo."""

from decimal import Decimal
import re
import unicodedata

from archivio.foto import NOME_FOTO, normalizza_id_scansione
from .formati import uscita


COLONNE_ORIGINALI = (
    "ID scansione", "Data e ora", "Scatola", "Nome carta", "Codice set",
    "Passcode", "Lingua", "Rarità", "Edizione", "Set", "Tipo", "Sottotipo",
    "Attributo", "Razza", "Archetipo", "Livello / rango / link", "ATK", "DEF",
    "Scala Pendulum", "Frecce Link", "Testo carta", "Fonte riconoscimento",
    "Confidenza OCR", "Durata (s)", "File foto",
)
COLONNE_LEGACY = COLONNE_ORIGINALI + (
    "Nome OCR", "Confidenza nome OCR", "Codice set OCR", "Confidenza codice set OCR",
    "Passcode OCR", "Confidenza passcode OCR", "Edizione OCR", "Confidenza edizione OCR",
    "ATK OCR", "Confidenza ATK OCR", "DEF OCR", "Confidenza DEF OCR",
    "Testo OCR", "Dettaglio OCR (JSON)", "ID YGOPRODeck", "Nome catalogo IT",
    "Nome catalogo EN", "Testo catalogo IT", "Testo catalogo EN", "Frame",
    "Tipi stampati", "Livello", "Rango", "Valore Link", "Testo Pendulum",
    "Testo mostro Pendulum", "Codice rarità", "Rarità possibili", "URL YGOPRODeck",
    "URL immagine catalogo", "Banlist TCG (catalogo)", "Banlist OCG (catalogo)",
    "Banlist Goat (catalogo)",
)
CODICE_CARTA = "Codice univoco carta"
COLONNA_EDIZIONE = "Edizione"
TITOLO_ESTESO_EDIZIONE = "1ª edizione / edizione limitata"
CAMPI_RICONOSCIMENTO = ("Nome carta", "Codice set", CODICE_CARTA)
ESITO = "Esito riconoscimento"
DA_RIGUARDARE = "DA RIGUARDARE"
DA_COMPLETARE = "Da completare"
SENZA_PASSCODE = "Verificata senza passcode"
STATO_COPIA = "Stato copia"
ESCLUSA = "Esclusa"
SCATOLA_DESTINAZIONE = "Spostata in scatola"
CAMPI_GESTIONE_COPIA = (STATO_COPIA, SCATOLA_DESTINAZIONE)
METADATI_SCANSIONE = ("ID scansione", "Data e ora", "Scatola", "Durata (s)", "File foto")
VECCHIO_CARDMARKET = "Prezzo Cardmarket (€)"
COLONNA_CARDMARKET_LOW = "Prezzo Cardmarket Low (€)"
COLONNA_CARDMARKET_AVG = "Prezzo Cardmarket Avg (€)"
COLONNA_TCGPLAYER = "Prezzo TCGplayer (€)"
LINK_TCGPLAYER = "Link TCGplayer"
LINK_CARDMARKET = "Link Cardmarket"
SUFFISSO_STIMA_CARDMARKET = "#stima-cardmarket"
COLONNE_PREZZO = (COLONNA_TCGPLAYER, COLONNA_CARDMARKET_LOW, COLONNA_CARDMARKET_AVG)
COLONNE_VALORE = (*COLONNE_PREZZO, LINK_TCGPLAYER, LINK_CARDMARKET)
PRIME_COLONNE = ("ID scansione", "Nome carta", "Codice set", CODICE_CARTA)
VECCHIO_PREZZO = "Valore carta (€)"
VECCHIO_LINK = "Link riferimento valore"
COLONNE_CON_CARDMARKET = PRIME_COLONNE + (VECCHIO_PREZZO, VECCHIO_CARDMARKET, VECCHIO_LINK, ESITO) + tuple(
    colonna for colonna in COLONNE_LEGACY if colonna not in PRIME_COLONNE and colonna != "Passcode"
)
COLONNE_PRECEDENTI = tuple(colonna for colonna in COLONNE_CON_CARDMARKET if colonna != VECCHIO_CARDMARKET)
COLONNE_RARITA = ("Rarità", "Rarità possibili")
COLONNE_LEGACY_RARITA = PRIME_COLONNE + COLONNE_RARITA + tuple(
    colonna for colonna in COLONNE_CON_CARDMARKET[len(PRIME_COLONNE):] if colonna not in COLONNE_RARITA
)
RINOMINA_COLONNE = {
    "Passcode": CODICE_CARTA, VECCHIO_PREZZO: COLONNA_TCGPLAYER, VECCHIO_LINK: LINK_TCGPLAYER,
    TITOLO_ESTESO_EDIZIONE: COLONNA_EDIZIONE, VECCHIO_CARDMARKET: COLONNA_CARDMARKET_LOW,
}
COLONNE_PRIMA_DELLA_GUIDA = PRIME_COLONNE + COLONNE_RARITA + (
    COLONNA_TCGPLAYER, VECCHIO_CARDMARKET, LINK_TCGPLAYER, LINK_CARDMARKET,
) + tuple(
    colonna for colonna in COLONNE_LEGACY_RARITA
    if colonna not in (*PRIME_COLONNE, *COLONNE_RARITA, VECCHIO_PREZZO, VECCHIO_CARDMARKET, VECCHIO_LINK)
)
COLONNE_CON_EDIZIONE_ESTESA = tuple(
    TITOLO_ESTESO_EDIZIONE if colonna == COLONNA_EDIZIONE else colonna for colonna in COLONNE_PRIMA_DELLA_GUIDA
)
COLONNE_SENZA_GESTIONE = tuple(
    colonna for precedente in COLONNE_PRIMA_DELLA_GUIDA
    for colonna in ((COLONNA_CARDMARKET_LOW, COLONNA_CARDMARKET_AVG)
                    if precedente == VECCHIO_CARDMARKET else (precedente,))
)
COLONNE_SENZA_USCITA = COLONNE_SENZA_GESTIONE + CAMPI_GESTIONE_COPIA
CAMPI_USCITA = ("Data di uscita TCG", "Formato di riferimento")
COLONNE = COLONNE_SENZA_USCITA + CAMPI_USCITA
SCHEMI_CATALOGO = (COLONNE_ORIGINALI, COLONNE_LEGACY, COLONNE_PRECEDENTI, COLONNE_CON_CARDMARKET,
                  COLONNE_LEGACY_RARITA, COLONNE_CON_EDIZIONE_ESTESA, COLONNE_PRIMA_DELLA_GUIDA,
                  COLONNE_PRIMA_DELLA_GUIDA + CAMPI_GESTIONE_COPIA, COLONNE_SENZA_GESTIONE,
                  COLONNE_SENZA_USCITA, COLONNE)
I_SCATOLA = COLONNE.index("Scatola")
I_STATO_COPIA = COLONNE.index(STATO_COPIA)
I_SCATOLA_DESTINAZIONE = COLONNE.index(SCATOLA_DESTINAZIONE)
CELLE_VALORE = slice(COLONNE.index(COLONNE_VALORE[0]), COLONNE.index(COLONNE_VALORE[-1]) + 1)
COLONNE_NUMERICHE = {
    "Livello / rango / link", "ATK", "DEF", "Scala Pendulum", "Confidenza OCR",
    "Durata (s)", "Confidenza nome OCR", "Confidenza codice set OCR", "Confidenza passcode OCR",
    "Confidenza edizione OCR", "Confidenza ATK OCR", "Confidenza DEF OCR",
    "ID YGOPRODeck", "Livello", "Rango", "Valore Link", *COLONNE_PREZZO,
}
NUMERO = re.compile(r"-?\d{1,12}(?:\.\d{1,8})?(?:[eE]-0?[1-8])?")


def segnaposto_revisione(identificativo):
    return dict(zip(CAMPI_RICONOSCIMENTO, (
        f"DA RIGUARDARE {identificativo}", f"SET-DA-RIGUARDARE-{identificativo}",
        f"ID-DA-RIGUARDARE-{identificativo}",
    )))


def campi_mancanti(riga):
    segnaposto = segnaposto_revisione(riga.get("ID scansione")) if riga.get(ESITO) == DA_RIGUARDARE else {}
    valori = riga.get("Nome carta"), riga.get("Codice set"), riga.get(CODICE_CARTA) or riga.get("Passcode")
    return [campo for campo, valore in zip(CAMPI_RICONOSCIMENTO, valori)
            if (not valore or valore == segnaposto.get(campo))
            and not (campo == CODICE_CARTA and riga.get(ESITO) == SENZA_PASSCODE
                     and riga.get("Tipo") in ("Token", "Skill Card"))]


def carta_capovolta(riga):
    foto = NOME_FOTO.fullmatch(riga.get("File foto") or "")
    return riga.get("Esito riconoscimento") == "Carta capovolta" or (foto is not None and foto[2] == "RETRO")


def da_verificare(riga):
    return not carta_capovolta(riga) and bool(campi_mancanti(riga))


def scatola_corrente(riga):
    return (riga[I_SCATOLA_DESTINAZIONE] or riga[I_SCATOLA]).strip().upper()


def chiave_set(nome):
    return "".join(carattere for carattere in unicodedata.normalize("NFKD", nome.casefold())
                   if carattere.isalnum())


def testo_cella(valore, colonna):
    valore = "" if valore is None else str(valore)
    if colonna in COLONNE_NUMERICHE and NUMERO.fullmatch(valore):
        numero = Decimal(valore)
        return format(numero.normalize(), "f") if numero else "0"
    return valore


def codice_carta_testo(valore):
    if type(valore) in (int, float) and 0 <= valore < 100_000_000 and int(valore) == valore:
        return f"{int(valore):08d}"
    if isinstance(valore, str) and re.fullmatch(r"[0-9]{1,7}", valore):
        return valore.zfill(8)
    return "" if valore is None else str(valore)


def riga_catalogo(valori, intestazioni=COLONNE):
    if not valori:
        raise ValueError("ID scansione non valido.")
    if len(valori) > len(intestazioni):
        raise ValueError(f"Troppe colonne per la scansione {valori[0]}.")
    return riga_da_dati(dict(zip(intestazioni, valori)), integra_uscita=False)


def riga_da_dati(dati, *, integra_uscita=True):
    identificativo = normalizza_id_scansione(dati.get(PRIME_COLONNE[0], ""))
    codice = codice_carta_testo(dati.get(CODICE_CARTA, dati.get("Passcode")))
    if integra_uscita:
        valori = uscita(codice, dati.get("ID YGOPRODeck"), dati.get("Tipo"), dati.get("Set"))
        if valori != ("", ""):
            dati = dati | dict(zip(CAMPI_USCITA, valori))
    dati = dati | {CODICE_CARTA: codice,
                   COLONNA_EDIZIONE: dati.get(COLONNA_EDIZIONE, dati.get(TITOLO_ESTESO_EDIZIONE))}
    if VECCHIO_PREZZO in dati:
        link = str(dati.get(VECCHIO_LINK) or "")
        if link.startswith(("https://www.tcgplayer.com/", "https://tcgplayer.com/")):
            dati.update({COLONNA_TCGPLAYER: dati[VECCHIO_PREZZO], LINK_TCGPLAYER: link})
    if not dati.get(ESITO):
        if carta_capovolta(dati):
            dati[ESITO] = "Carta capovolta"
        elif dati.get("Fonte riconoscimento") == "Modifica manuale":
            dati[ESITO] = "Modifica manuale"
        else:
            dati[ESITO] = DA_COMPLETARE if campi_mancanti(dati) else "Riconosciuta"
    return [identificativo] + [testo_cella(dati.get(colonna), colonna)
                             for colonna in COLONNE[1:]]


def leggi_catalogo(righe, origine):
    if not righe or tuple(righe[0]) not in SCHEMI_CATALOGO:
        raise ValueError(f"Le intestazioni di {origine} non corrispondono al catalogatore.")
    catalogo = {}
    for numero, valori in enumerate(righe[1:], 2):
        try:
            riga = riga_catalogo(valori, righe[0])
            if riga[0] in catalogo:
                raise ValueError(f"ID scansione duplicato: {riga[0]}.")
            catalogo[riga[0]] = riga
        except ValueError as errore:
            raise ValueError(f"{origine}, riga {numero}: {errore}") from errore
    return catalogo


def verifica_uguaglianza(prima, seconda, *, consenti_completamento=False, ignora=()):
    diverse = [colonna for colonna, a, b in zip(COLONNE, prima, seconda)
               if colonna not in ignora and a != b and (a or not consenti_completamento)]
    if diverse:
        raise ValueError(f"Conflitto per la scansione {prima[0]} nelle colonne {', '.join(diverse)}.")
