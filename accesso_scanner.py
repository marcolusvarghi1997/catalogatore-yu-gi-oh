"""Arbitra l’accesso allo scanner tra processi."""

from contextlib import ExitStack, contextmanager, nullcontext
from functools import partial

from archivio.stato import blocco_esclusivo


class PrecedenzaScansione(RuntimeError):
    pass


def scansione_prenotata(percorso):
    with blocco_esclusivo(percorso.with_suffix(".scansione.lock"), attesa=.02) as libero:
        return not libero


def foto_in_attesa(percorso):
    with blocco_esclusivo(percorso.with_suffix(".foto.lock")) as libero:
        return not libero


@contextmanager
def accesso_scansione(percorso, arresto_richiesto):
    blocco_priorita = percorso.with_suffix(".scansione.lock")
    with blocco_esclusivo(blocco_priorita, attesa=.05) as libero, ExitStack() as hardware:
        if not libero:
            raise OSError("Un’altra sessione dello scanner è già aperta.")

        def acquisisci(annullato):
            while not annullato():
                with ExitStack() as tentativo:
                    if tentativo.enter_context(blocco_esclusivo(percorso, attesa=.1)):
                        hardware.enter_context(tentativo.pop_all())
                        return True
            return False

        @contextmanager
        def cedi_per_foto():
            hardware.close()
            try:
                yield
            finally:
                acquisisci(lambda: False)

        yield cedi_per_foto if acquisisci(arresto_richiesto) else None


@contextmanager
def _accesso_foto_in_scansione(percorso):
    while True:
        with blocco_esclusivo(percorso, attesa=.1) as libero:
            if libero:
                yield lambda: None
                return


@contextmanager
def richiesta_foto(percorso):
    """Mantiene la pausa fino alla fine della richiesta, anche dopo aver rilasciato la fotocamera."""
    if scansione_prenotata(percorso):
        with blocco_esclusivo(percorso.with_suffix(".foto.lock"), attesa=.05) as libero:
            yield _accesso_foto_in_scansione(percorso) if libero else nullcontext()
    else:
        yield accesso_secondario(percorso)


def cedi_alla_scansione(percorso):
    if scansione_prenotata(percorso):
        raise PrecedenzaScansione("La scansione ha la precedenza.")


@contextmanager
def accesso_secondario(percorso):
    with blocco_esclusivo(percorso) as libero:
        if libero and not scansione_prenotata(percorso):
            yield partial(cedi_alla_scansione, percorso)
            return
    yield None
