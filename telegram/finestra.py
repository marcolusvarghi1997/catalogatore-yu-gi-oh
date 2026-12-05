"""Finestra Windows con i registri del bot e dei suoi servizi."""

from contextlib import ExitStack
import ctypes
from multiprocessing import get_context
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import ttk

from telegram.terminali import CARTELLA_TERMINALI, esegui_in_terminale, processi_legati_al_bot


PRINCIPALI = ("Telegram", "OCR", "Google Sheets", "Display Turing")


def esegui_bot(cartella):
    from telegram_scanner import avvia_bot

    os.environ[CARTELLA_TERMINALI] = str(cartella)
    raise SystemExit(esegui_in_terminale("Telegram", avvia_bot))


class FinestraTerminali:
    def __init__(self, radice, cartella, file_aperti):
        self.cartella = cartella
        self.file_aperti = file_aperti
        self.registri = {}
        self.pannelli = {}
        self.schede = ttk.Notebook(radice)
        self.schede.pack(fill="both", expand=True)
        principali = ttk.Frame(self.schede, padding=4)
        self.schede.add(principali, text="Console")
        principali.rowconfigure((0, 1), weight=1, uniform="console")
        principali.columnconfigure((0, 1), weight=1, uniform="console")
        for indice, titolo in enumerate(PRINCIPALI):
            pannello = self.crea_pannello(principali, titolo)
            pannello.grid(row=indice // 2, column=indice % 2, padx=4, pady=4, sticky="nsew")

    def crea_pannello(self, genitore, titolo):
        pannello = ttk.Frame(genitore)
        ttk.Label(pannello, text=titolo, padding=(4, 3)).pack(anchor="w")
        barra = ttk.Scrollbar(pannello)
        barra.pack(side="right", fill="y")
        testo = tk.Text(pannello, state="disabled", width=1, height=1, wrap="word", font=("Consolas", 11),
                        bg="#151b22", fg="#67e8f9" if titolo == "Telegram" else "#e2e8f0", padx=8, pady=6,
                        yscrollcommand=barra.set)
        barra.configure(command=testo.yview)
        testo.pack(fill="both", expand=True)
        self.pannelli[titolo] = testo
        return pannello

    def aggiorna(self):
        for percorso in sorted(self.cartella.glob("*.log")):
            titolo = percorso.stem
            if titolo not in self.pannelli:
                pannello = self.crea_pannello(self.schede, titolo)
                self.schede.add(pannello, text=titolo)
            if titolo not in self.registri:
                self.registri[titolo] = self.file_aperti.enter_context(percorso.open(encoding="utf-8", errors="replace"))
            if contenuto := self.registri[titolo].read(65536):
                testo = self.pannelli[titolo]
                in_fondo = testo.yview()[1] == 1.0
                testo.configure(state="normal")
                testo.insert("end", contenuto)
                testo.delete("1.0", "end - 1500 lines linestart")
                testo.configure(state="disabled")
                if in_fondo:
                    testo.see("end")


def main():
    if os.name == "nt":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Catalogatore.YuGiOh")
    with (processi_legati_al_bot(includi_processo_corrente=True),
          TemporaryDirectory(prefix="catalogatore-terminali-", ignore_cleanup_errors=True) as directory,
          ExitStack() as file_aperti):
        radice = tk.Tk()
        radice.title("Catalogatore Yu-Gi-Oh!")
        radice.iconbitmap(str(Path(__file__).with_name("bot-telegram.ico")))
        radice.minsize(480, 300)
        radice.geometry("1000x640")
        radice.state("zoomed")
        cartella = Path(directory)
        finestra = FinestraTerminali(radice, cartella, file_aperti)
        bot = get_context("spawn").Process(target=esegui_bot, args=(cartella,))
        bot.start()

        def aggiorna():
            radice.after(200, aggiorna)
            finestra.aggiorna()

        try:
            aggiorna()
            radice.mainloop()
        finally:
            if bot.is_alive():
                bot.terminate()
            bot.join()
            bot.close()


if __name__ == "__main__":
    main()
