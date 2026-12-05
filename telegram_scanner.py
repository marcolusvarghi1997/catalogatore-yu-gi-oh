"""Avvia il bot Telegram del catalogatore."""

import sys

from telegram.bot import main
from telegram.terminali import processi_legati_al_bot


if __name__ == "__main__":
    with processi_legati_al_bot(includi_processo_corrente=True):
        sys.exit(main())
