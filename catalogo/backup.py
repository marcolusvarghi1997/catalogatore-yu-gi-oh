"""Crea e ripristina una copia locale dei dati della collezione."""

import argparse
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path, PureWindowsPath
import re
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile
from zlib import error as ErroreCompressione

from accesso_scanner import accesso_secondario
from archivio.file_locali import DATI, scrivi_atomico
from archivio.foto import CARTELLA_CODA_FOTO, ID_SCANSIONE, MOTIVO_FOTO_RECUPERO, NOME_FOTO, PROGRESSIVO_SCANSIONI
from archivio.stato import BLOCCO_OCR, BLOCCO_SCANNER, CARTELLA_OCR, PENDENTE, blocco_esclusivo

from .locale import FILE_CATALOGO, RESET_IN_CORSO, CatalogoLocale


CARTELLA_BACKUP = Path.home() / "Backup catalogatore Yu-Gi-Oh!"
MARCATORI_RECUPERO = {".da_inviare", ".inviata"}


def _file_collezione(nome):
    parti = nome.split("/")
    if any(not parte or parte.endswith((" ", ".")) or PureWindowsPath(parte).is_reserved()
           or re.search(r'[<>:"\\|?*\x00-\x1f]', parte) for parte in parti):
        return False
    file = Path(parti[-1])
    if len(parti) == 1:
        return (
            file.name == FILE_CATALOGO.name
            or file.name in {PROGRESSIVO_SCANSIONI.name, "azzeramenti_scatole.json", PENDENTE.name}
            or re.fullmatch(rf"{PENDENTE.stem}\.{ID_SCANSIONE}\.json", file.name) is not None
        )
    if parti[0] == "foto" and len(parti) in (2, 3):
        return file.suffix.lower() in {".jpg", ".jpeg"}
    if len(parti) == 2:
        if parti[0] == CARTELLA_CODA_FOTO.name:
            return (file.suffix in {".bozza", ".jpeg", *MARCATORI_RECUPERO}
                    and NOME_FOTO.fullmatch(file.stem) is not None)
        if parti[0] == CARTELLA_OCR:
            return file.suffix in {".zip", ".json"} and re.fullmatch(ID_SCANSIONE, file.stem) is not None
    return False


def _fuori_dai_dati(cartella, dati):
    percorso = cartella.resolve()
    if percorso.is_relative_to(dati):
        raise ValueError("Scegli una cartella fuori dai dati di lavoro del catalogatore.")
    return percorso


def crea_backup(cartella=CARTELLA_BACKUP, *, dati=DATI):
    dati = dati.resolve(strict=True)
    cartella = _fuori_dai_dati(cartella, dati)
    destinazione = cartella / f"collezione-{datetime.now():%Y%m%d-%H%M%S-%f}.zip"
    locale = CatalogoLocale(dati / FILE_CATALOGO.name)

    def scrivi(file):
        with ExitStack() as blocchi:
            verifica_priorita = blocchi.enter_context(accesso_secondario(dati / BLOCCO_SCANNER.name))
            if verifica_priorita is None:
                raise OSError("Ferma lo scanner prima di creare il backup.")
            if not blocchi.enter_context(blocco_esclusivo(dati / BLOCCO_OCR.name)):
                raise OSError("Elaborazione OCR in corso. Riprova il backup tra poco.")
            blocchi.enter_context(locale.allineamento(attesa=0))
            blocchi.enter_context(locale.transazione())
            if (dati / RESET_IN_CORSO.name).exists():
                raise ValueError("Completa l’azzeramento in corso prima di creare il backup.")
            candidati = [
                *dati.iterdir(),
                *(dati / "foto").glob("*/*"),
                *(dati / "foto").glob("*"),
                *(dati / CARTELLA_CODA_FOTO.name).glob("*"),
                *(dati / CARTELLA_OCR).glob("*"),
            ]
            with ZipFile(file, "w", ZIP_DEFLATED, compresslevel=1, strict_timestamps=False) as zip_file:
                for origine in sorted(candidati):
                    verifica_priorita()
                    nome = origine.relative_to(dati).as_posix()
                    if _file_collezione(nome) and origine.is_file():
                        if origine.resolve() != origine:
                            raise ValueError(f"Percorso reindirizzato nei dati della collezione: {nome}")
                        if origine.parent.name == CARTELLA_CODA_FOTO.name and origine.suffix in MARCATORI_RECUPERO:
                            try:
                                contenuto = origine.read_bytes()
                            except FileNotFoundError:
                                continue
                            if contenuto.startswith(MOTIVO_FOTO_RECUPERO.encode("utf-8")):
                                zip_file.writestr(nome, contenuto)
                        else:
                            zip_file.write(origine, nome)
                if not zip_file.namelist():
                    raise ValueError("Nessun dato della collezione disponibile per il backup.")
        with ZipFile(file) as zip_file:
            if danneggiato := zip_file.testzip():
                raise BadZipFile(f"File danneggiato nel backup: {danneggiato}")

    scrivi_atomico(destinazione, scrivi)
    return destinazione


def ripristina_backup(archivio, cartella, *, dati=DATI):
    if cartella.exists() or cartella.is_symlink():
        raise FileExistsError("Scegli una nuova cartella per il ripristino.")
    cartella = _fuori_dai_dati(cartella, dati.resolve())
    with ZipFile(archivio) as zip_file:
        nomi = set()
        for voce in zip_file.infolist():
            nome = voce.orig_filename
            if not _file_collezione(nome) or nome.casefold() in nomi:
                raise BadZipFile(f"Voce non valida o duplicata nel backup: {nome!r}")
            nomi.add(nome.casefold())
        if not nomi:
            raise BadZipFile("Il backup è vuoto.")
        cartella.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=cartella.parent) as temporanea:
            estratti = Path(temporanea) / "collezione"
            zip_file.extractall(estratti)
            if cartella.exists() or cartella.is_symlink():
                raise FileExistsError("La cartella scelta per il ripristino esiste già.")
            estratti.rename(cartella)
    return cartella


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    comandi = parser.add_subparsers(dest="comando", required=True)
    crea = comandi.add_parser("crea", help="salva uno ZIP locale della collezione")
    crea.add_argument("--cartella", type=Path, default=CARTELLA_BACKUP)
    ripristina = comandi.add_parser("ripristina", help="estrae il backup in una nuova cartella")
    ripristina.add_argument("archivio", type=Path)
    ripristina.add_argument("cartella", type=Path)
    argomenti = parser.parse_args(argv)
    try:
        percorso = (crea_backup(argomenti.cartella) if argomenti.comando == "crea"
                    else ripristina_backup(argomenti.archivio, argomenti.cartella))
    except (OSError, ValueError, BadZipFile, RuntimeError, ErroreCompressione) as errore:
        parser.exit(1, f"Backup collezione · {errore}\n")
    print(percorso)


if __name__ == "__main__":
    main()
