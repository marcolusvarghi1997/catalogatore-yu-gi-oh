"""Avvia il bot Telegram del catalogatore."""

import sys

from telegram.bot import main
from telegram.terminali import processi_legati_al_bot


def avvia_bot():
    with processi_legati_al_bot(includi_processo_corrente=True):
        return main()


if __name__ == "__main__":
    sys.exit(avvia_bot())
