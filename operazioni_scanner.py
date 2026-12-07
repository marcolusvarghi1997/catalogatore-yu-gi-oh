"""Diagnostica, sincronizzazione e ripresa condivise da Telegram e terminale."""

from contextlib import ExitStack, contextmanager
import json

from serial.tools.list_ports import comports

from accesso_scanner import PrecedenzaScansione, accesso_secondario
from acquisizione.fotocamera_android import fotografa
from archivio.file_locali import apri_lettura_condivisa, riprova_permesso, scrivi_atomico
from archivio.foto import accoda_foto, leggi_progressivo, normalizza_id_scansione, salva_progressivo
from archivio.stato import BLOCCO_SCANNER, FOTO_DOPO_RECUPERO, PENDENTE, scrivi_json
from catalogo.google_sheets import CatalogoGoogle
from catalogo.locale import FILE_CATALOGO, CatalogoLocale
from catalogo.schema import COLONNE_VALORE, riga_da_dati, verifica_uguaglianza
from catalogo.sincronizzazione import CatalogoSincronizzato
from esp32 import protocollo
from esp32.windows import diagnostica_esp32, tipo_porta


@contextmanager
def scanner_esclusivo():
    with accesso_secondario(BLOCCO_SCANNER) as verifica_priorita:
        if verifica_priorita is None:
            raise OSError("Un’altra operazione sta usando lo scanner. Attendi che finisca.")
        yield verifica_priorita


def elenca_dispositivi(*, segnala=print):
    for porta in comports():
        segnala(f"{porta.device}: {tipo_porta(porta)}")


def prova_foto(percorso, *, segnala=print):
    with scanner_esclusivo() as verifica_priorita:
        immagine = fotografa(verifica_priorita, segnala)
        scrivi_atomico(percorso, lambda file: immagine.save(file, format="PNG"))
    segnala(f"PNG salvato: {percorso.resolve()}")


def leggi_pendente():
    try:
        with apri_lettura_condivisa(PENDENTE) as file:
            pendente = json.load(file)
    except FileNotFoundError:
        return {}
    if not isinstance(pendente, dict):
        raise ValueError("Dati della scansione pendente non validi.")
    return pendente


def polarita_pendente(pendente, predefinita=protocollo.IR_ATTIVO):
    polarita = pendente.get("ir_active", predefinita)
    if type(polarita) is not int or polarita not in (0, 1):
        raise ValueError("Polarità IR della scansione pendente non valida.")
    return polarita


def controlla_esp32(porta, polarita=None, *, recupera=False, ciclo=None, segnala=print, telemetria=None):
    with scanner_esclusivo() as verifica_priorita:
        predefinita = protocollo.IR_ATTIVO if polarita is None else polarita
        pendente = leggi_pendente()
        attiva = polarita_pendente(pendente, predefinita)
        if recupera and polarita is not None and pendente and "ir_active" not in pendente:
            scrivi_json(PENDENTE, dict(pendente, ir_active=attiva))
        try:
            _, ir = diagnostica_esp32(porta, attiva, ciclo="RECOVER" if recupera else ciclo,
                                      segnala=segnala, telemetria=telemetria, verifica_priorita=verifica_priorita)
        except PrecedenzaScansione:
            if recupera or ciclo == protocollo.CICLO_RECUPERO_IR:
                FOTO_DOPO_RECUPERO.touch()
            raise
        if recupera or (ciclo == protocollo.CICLO_RECUPERO_IR and ir == attiva):
            FOTO_DOPO_RECUPERO.touch()


def verifica_foglio(*, segnala=print):
    CatalogoGoogle.da_ambiente().verifica_intestazioni()
    segnala("Scheda Carte accessibile e intestazioni valide.")


def accoda_foto_pendente(pendente, invia):
    if ("ocr" in pendente or pendente.get("motivo_foto")
            or pendente["riga"].get("Esito riconoscimento") == "Carta capovolta"):
        invia(pendente["foto"], pendente.get("motivo_foto") or pendente.get("motivo_verifica", ""))


def sincronizza_catalogo(*, foto_da_verificare=None, segnala=print):
    with ExitStack() as risorse:
        pendente = leggi_pendente()
        if pendente.get("riga") is not None:
            risorse.enter_context(scanner_esclusivo())
            pendente = leggi_pendente()
        google = CatalogoGoogle.da_ambiente()
        riga = pendente.get("riga")
        if riga is not None:
            if pendente.get("id_foglio", google.id_foglio) != google.id_foglio:
                raise ValueError("La scansione pendente appartiene a un altro foglio Google.")
            if not isinstance(riga, dict) or riga.get("ID scansione") != pendente.get("id"):
                raise ValueError("L’ID della riga non coincide con la scansione pendente.")
        catalogo = CatalogoSincronizzato(CatalogoLocale(FILE_CATALOGO), google)
        totale = catalogo.sincronizza(riga)
        if riga is not None:
            scrivi_json(PENDENTE, dict(pendente, catalogo="confermato in CSV e Google Sheets"))
            if foto_da_verificare is not None:
                accoda_foto_pendente(pendente, foto_da_verificare)
    segnala(f"CSV e Google Sheets allineati: {totale} scansioni.")


def archivia_pendente(identificativo, porta, *, segnala=print):
    with scanner_esclusivo() as verifica_priorita:
        pendente = leggi_pendente()
        if not pendente:
            raise ValueError("La scansione in sospeso è già stata risolta.")
        identificativo = normalizza_id_scansione(identificativo)
        if pendente.get("id") != identificativo:
            raise ValueError("La scansione in sospeso è cambiata. Riapri i dettagli e riprova.")
        riga = pendente.get("riga")
        locale = pendente.get("destinazione") == "locale"
        if riga is not None and (not isinstance(riga, dict) or riga.get("ID scansione") != identificativo):
            raise ValueError("L’ID della riga non coincide con la scansione pendente.")
        if (riga is not None and not locale
                and pendente.get("catalogo") != "confermato in CSV e Google Sheets"
                and pendente.get("fase") not in {
                    "salvataggio confermato, scarico in attesa", "salvataggio e scarico confermati",
                }):
            raise ValueError("Usa /sincronizza prima di archiviare questa carta.")
        polarita = polarita_pendente(pendente)
        stato, ir = diagnostica_esp32(porta, polarita, segnala=segnala, verifica_priorita=verifica_priorita)
        if stato != "IDLE" or ir == polarita:
            raise OSError("Piattaforma occupata. Usa /piattaforma e ricontrolla la posizione della carta.")
        archivio = PENDENTE.with_name(f"{PENDENTE.stem}.{identificativo}{PENDENTE.suffix}")
        if archivio.exists():
            raise FileExistsError(f"Esiste già {archivio.name}. Controlla i due file prima di riprovare.")
        if riga is not None and locale:
            catalogo = CatalogoLocale(FILE_CATALOGO)
            with catalogo.transazione():
                _, righe = catalogo.leggi()
                attesa = riga_da_dati(riga)
                if identificativo in righe:
                    verifica_uguaglianza(attesa, righe[identificativo], consenti_completamento=True,
                                         ignora=COLONNE_VALORE)
                else:
                    righe[identificativo] = attesa
                    catalogo.scrivi(righe)
        if riga is not None:
            accoda_foto_pendente(pendente, accoda_foto)
        if len(identificativo) == 6 and int(identificativo) > leggi_progressivo():
            salva_progressivo(int(identificativo))
        return riprova_permesso(PENDENTE.rename, archivio)
