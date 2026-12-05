"""Percorso dei dati e scrittura atomica dei file locali."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep


RADICE = Path(__file__).resolve().parents[1]
DATI = RADICE / "dati"


def apri_lettura_condivisa(percorso):
    if os.name != "nt":
        return percorso.open("rb")

    import _winapi
    import msvcrt

    # FILE_SHARE_DELETE lascia sostituire il file mentre il lettore usa la versione precedente.
    condivisione = 0x1 | 0x2 | 0x4
    handle = _winapi.CreateFile(str(percorso), _winapi.GENERIC_READ, condivisione, 0,
                                _winapi.OPEN_EXISTING, 0x80, 0)
    try:
        descrittore = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    return os.fdopen(descrittore, "rb")


def riprova_permesso(operazione, *args, **kwargs):
    # Su Windows anche una lettura breve può bloccare la sostituzione o la rimozione.
    for tentativo in range(5):
        try:
            return operazione(*args, **kwargs)
        except PermissionError:
            if tentativo == 4:
                raise
            sleep(0.02)


def sostituisci_file(temporaneo, destinazione):
    try:
        temporaneo.replace(destinazione)
    except PermissionError as errore:
        if os.name != "nt":
            raise
        try:
            _sostituisci_windows(temporaneo, destinazione)
        except OSError:
            raise errore


def _sostituisci_windows(temporaneo, destinazione):
    import _winapi
    from ctypes import Structure, WinDLL, WinError, byref, c_wchar, get_last_error, memmove, sizeof
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPVOID

    nome = str(destinazione.absolute()).encode("utf-16-le")

    class InformazioniRinomina(Structure):
        _fields_ = [("flags", DWORD), ("radice", HANDLE), ("lunghezza", DWORD),
                    ("nome", c_wchar * (len(nome) // 2 + 1))]

    aggiorna = WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    aggiorna.argtypes = [HANDLE, DWORD, LPVOID, DWORD]
    aggiorna.restype = BOOL
    # FileRenameInfoEx con REPLACE_IF_EXISTS e POSIX_SEMANTICS conserva i lettori già aperti.
    dati = InformazioniRinomina(0x1 | 0x2, None, len(nome))
    memmove(byref(dati, InformazioniRinomina.nome.offset), nome, len(nome))
    handle = _winapi.CreateFile(str(temporaneo), 0x10000, 0x7, 0, _winapi.OPEN_EXISTING, 0x80, 0)
    try:
        if not aggiorna(handle, 22, byref(dati), sizeof(dati)):
            raise WinError(get_last_error())
    finally:
        _winapi.CloseHandle(handle)


def scrivi_atomico(destinazione, scrivi):
    destinazione.parent.mkdir(parents=True, exist_ok=True)
    temporaneo = None
    try:
        with NamedTemporaryFile(dir=destinazione.parent, delete=False) as file:
            temporaneo = Path(file.name)
            scrivi(file)
        riprova_permesso(sostituisci_file, temporaneo, destinazione)
    finally:
        if temporaneo is not None:
            temporaneo.unlink(missing_ok=True)
