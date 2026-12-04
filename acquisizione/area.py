"""Area della fotocamera salvata come frazione dello scatto."""

import json
from math import ceil, floor

from archivio.file_locali import DATI, scrivi_atomico


FILE_AREA = DATI / "area_android.json"
AREA_60 = DATI / "area_android_60.json"


def valida_area(area):
    if (not isinstance(area, (tuple, list)) or len(area) != 4
            or any(type(valore) not in (int, float) or not 0 <= valore <= 1 for valore in area)
            or area[2] - area[0] < .08 or area[3] - area[1] < .08):
        raise ValueError("Seleziona un rettangolo che contenga la carta intera.")
    return tuple(area)


def leggi_area(percorso=FILE_AREA):
    try:
        return valida_area(json.loads(percorso.read_bytes()))
    except FileNotFoundError:
        return None
    except ValueError as errore:
        raise ValueError(f"Ritaglio non valido. Controlla il file {percorso.name}.") from errore


def salva_area(area, percorso=FILE_AREA):
    contenuto = json.dumps(valida_area(area)).encode("ascii")
    scrivi_atomico(percorso, lambda file: file.write(contenuto))


def area_pixel(area, dimensioni):
    sinistra, alto, destra, basso = area
    larghezza, altezza = dimensioni
    return (floor(sinistra * larghezza), floor(alto * altezza),
            ceil(destra * larghezza), ceil(basso * altezza))


def ruota_area(area, gradi):
    if area is None or gradi == 0:
        return area
    sinistra, alto, destra, basso = area
    if gradi == 90:
        return alto, 1 - destra, basso, 1 - sinistra
    if gradi == 180:
        return 1 - destra, 1 - basso, 1 - sinistra, 1 - alto
    return 1 - basso, sinistra, 1 - alto, destra


def seleziona_locale(foto, precedente):
    """Selezione su Windows per le scansioni avviate da terminale."""
    import tkinter as tk

    from PIL import ImageTk

    finestra = tk.Tk()
    finestra.title("Ritaglio della carta a 60°")
    anteprima = foto.copy()
    anteprima.thumbnail((int(finestra.winfo_screenwidth() * .85), int(finestra.winfo_screenheight() * .75)))
    immagine = ImageTk.PhotoImage(anteprima)
    larghezza, altezza = anteprima.size
    campo = tk.Canvas(finestra, width=larghezza, height=altezza, highlightthickness=0)
    campo.pack()
    campo.create_image(0, 0, image=immagine, anchor="nw")
    rettangolo = campo.create_rectangle(0, 0, 0, 0, outline="white", width=3)
    inizio = risultato = None

    def coord(evento):
        return min(larghezza, max(0, evento.x)), min(altezza, max(0, evento.y))

    def comincia(evento):
        nonlocal inizio
        inizio = coord(evento)
        muovi(evento)

    def muovi(evento):
        if inizio is not None:
            x, y = coord(evento)
            xi, yi = inizio
            campo.coords(rettangolo, min(x, xi), min(y, yi), max(x, xi), max(y, yi))

    def conferma():
        nonlocal risultato
        x1, y1, x2, y2 = campo.coords(rettangolo)
        try:
            risultato = valida_area((x1 / larghezza, y1 / altezza, x2 / larghezza, y2 / altezza))
        except ValueError as errore:
            stato.config(text=str(errore))
            return
        finestra.destroy()

    if precedente:
        campo.coords(rettangolo, *area_pixel(precedente, anteprima.size))
    campo.bind("<Button-1>", comincia)
    campo.bind("<B1-Motion>", muovi)
    campo.bind("<ButtonRelease-1>", muovi)
    stato = tk.Label(finestra, text="Trascina un rettangolo intorno a tutta la carta.")
    stato.pack()
    tk.Button(finestra, text="Salva ritaglio", command=conferma).pack()
    finestra.bind("<Escape>", lambda _: finestra.destroy())
    finestra.mainloop()
    if risultato is None:
        raise OSError("Calibrazione annullata.")
    return risultato
