import argparse
import json
import sys
from array import array
from contextlib import suppress
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from struct import pack
from threading import Event
from time import monotonic

import serial
from PIL import Image, ImageChops, ImageDraw, ImageFont
from serial.tools.list_ports import comports

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from accesso_scanner import scansione_prenotata
from archivio.file_locali import apri_lettura_condivisa
from archivio.stato import BLOCCO_SCANNER, COUNT_FILE, COUNT_SHEETS, FILE_STATO, blocco_esclusivo, leggi_json
from catalogo.locale import FILE_CATALOGO, CatalogoLocale
from porte_usb import display_turing

WIDTH, HEIGHT = 480, 320
MIN_DIGITS = 5
BLOCCO_DISPLAY = COUNT_FILE.with_name("minimonitor.lock")
BACKGROUND = (0, 0, 0)
GAP = 8
FLIP_STEPS = (-0.74, -0.43, -0.18, 0.0, 0.30, 0.63, 1.0)
COLORI = (("#ffffff", "#ededea"), ("#78e4d7", "#52bbaf"))


def parse_count(text):
    text = text.strip()
    if not (1 <= len(text) <= 12 and text.isascii() and text.isdecimal()):
        raise ValueError("Il conteggio deve avere da 1 a 12 cifre decimali")
    return int(text)


def read_count(path, previous):
    try:
        with apri_lettura_condivisa(path) as source:
            text = source.read(33).decode("ascii")
            if len(text) <= 32:
                return parse_count(text)
    except (OSError, ValueError):
        pass
    return previous


def scatola_in_scansione(stato):
    scatola = stato.get("scatola")
    if not isinstance(scatola, str) or not scatola or stato.get("fase") in (None, "fermo", "errore"):
        return None
    with suppress(ValueError, TypeError):
        aggiornato = datetime.fromisoformat(stato.get("aggiornato"))
        if datetime.now().astimezone() - aggiornato > timedelta(seconds=45):
            with blocco_esclusivo(BLOCCO_SCANNER) as libero:
                if libero and not scansione_prenotata(BLOCCO_SCANNER):
                    return None
    return scatola


def leggi_contatori(file_stato, file_sheets, file_catalogo, precedenti=(None, None, None), *, aggiorna_totale=True):
    try:
        stato = leggi_json(file_stato)
        scatola = scatola_in_scansione(stato)
    except (OSError, ValueError):
        return precedenti
    _, scaricate, riconosciute = precedenti if scatola == precedenti[0] else (None, None, None)
    if scatola is not None:
        carte = stato.get("carte")
        if type(carte) is int and carte >= 0:
            scaricate = carte
    elif aggiorna_totale or precedenti[0] is not None:
        with suppress(OSError, ValueError):
            scaricate = CatalogoLocale(file_catalogo).scaricate_totali()
    try:
        with apri_lettura_condivisa(file_sheets) as source:
            conteggi = json.load(source)
        if isinstance(conteggi, dict):
            totale = sum(conteggi.values()) if scatola is None else conteggi.get(scatola, 0)
            if type(totale) is int and totale >= 0:
                riconosciute = totale
    except (OSError, TypeError, ValueError):
        pass
    return scatola, scaricate, riconosciute


def layout(length, riga=0):
    width = min(100, (WIDTH - 36 - GAP * (length - 1)) // length)
    height = min(128, 2 * round(width * 0.78))
    left = (WIDTH - length * (width + GAP) + GAP) // 2
    return left, riga * (HEIGHT // 2) + (HEIGHT // 2 - height) // 2, width, height


@lru_cache(maxsize=12)
def digit_font(height):
    size = int(height * 0.79)
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf", size)
    except OSError:
        return ImageFont.truetype("arialbd.ttf", size)


@lru_cache(maxsize=12)
def tile_face(width, height, riga):
    tile = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(tile)
    radius = max(3, width // 18)
    middle = height // 2
    sopra, sotto = COLORI[riga]
    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius, fill=sopra, outline=sotto)
    draw.rounded_rectangle((1, middle - radius, width - 2, height - 2), radius, fill=sotto)
    return tile


@lru_cache(maxsize=100)
def digit_ink(digit, width, height):
    ink = Image.new("L", (width, height))
    font = digit_font(height)
    x0, y0, x1, y1 = font.getbbox(digit)
    glyph = Image.new("L", (x1 - x0, y1 - y0))
    ImageDraw.Draw(glyph).text((-x0, -y0), digit, font=font, fill=255)
    glyph = glyph.resize((round(glyph.width * 0.85), glyph.height), Image.Resampling.BILINEAR)
    ink.paste(glyph, ((width - glyph.width) // 2, (height - glyph.height) // 2))
    return ink


def digit_tile(ink, riga):
    width, height = ink.size
    middle = height // 2
    tile = tile_face(width, height, riga).copy()
    tile.paste((0, 0, 0), (0, 0, width, height), ink)
    draw = ImageDraw.Draw(tile)
    draw.line((0, middle - 1, width - 1, middle - 1), fill="#333333")
    draw.line((0, middle, width - 1, middle), fill="#ffffff")
    hinge = max(1, width // 22)
    draw.rectangle((0, middle - 3, hinge, middle + 2), fill=BACKGROUND)
    draw.rectangle((width - hinge - 1, middle - 3, width - 1, middle + 2), fill=BACKGROUND)
    return tile


def flip_tile(old, new, step):
    if step == 1:
        return new
    width, height = new.size
    middle = height // 2
    ink = new.copy()
    ink.paste(old.crop((0, middle, width, height)), (0, middle))
    flap_height = max(1, round(middle * abs(step)))
    # La metà superiore del vecchio numero si chiude, poi si apre quella inferiore del nuovo.
    if step < 0:
        flap = old.crop((0, 0, width, middle))
        top = middle - flap_height
    else:
        flap = new.crop((0, middle, width, height))
        top = middle
    ink.paste(flap.resize((width, flap_height), Image.Resampling.BILINEAR), (0, top))
    return ink


def render(count, catalogate=0):
    image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    for riga, valore in enumerate((count, catalogate)):
        digits = f"{valore:0{MIN_DIGITS}d}"
        left, top, width, height = layout(len(digits), riga)
        for index, digit in enumerate(digits):
            image.paste(digit_tile(digit_ink(digit, width, height), riga), (left + index * (width + GAP), top))
    return image


def flip_frames(previous, count, riga):
    old, new = f"{previous:0{MIN_DIGITS}d}", f"{count:0{MIN_DIGITS}d}"
    if len(old) != len(new):
        top = riga * (HEIGHT // 2)
        image = render(count, count)
        yield 0, top, image.crop((0, top, WIDTH, top + HEIGHT // 2))
        return
    left, top, width, height = layout(len(new), riga)
    pitch = width + GAP
    changed = [index for index in reversed(range(len(new))) if old[index] != new[index]]
    if not changed:
        return
    shown = {index: digit_tile(digit_ink(old[index], width, height), riga) for index in changed}
    for step in FLIP_STEPS:
        # Le cifre del riporto arrivano insieme all'ultimo fotogramma del flip.
        for index in (changed if step == 1.0 else changed[:1]):
            old_ink = digit_ink(old[index], width, height)
            new_ink = digit_ink(new[index], width, height)
            tile = digit_tile(flip_tile(old_ink, new_ink, step), riga)
            dirty = ImageChops.difference(shown[index], tile).getbbox()
            if dirty:
                yield left + index * pitch + dirty[0], top + dirty[1], tile.crop(dirty)
                shown[index] = tile


def command(code, *, x=0, y=0, end_x=0, end_y=0):
    # Rev A packs four 10-bit coordinates before the command byte.
    bounds = (x << 30) | (y << 20) | (end_x << 10) | end_y
    return bounds.to_bytes(5, "big") + bytes((code,))


def initialize(port):
    port.reset_input_buffer()
    port.write(b"E" * 6)  # HELLO
    response = port.read(6)
    if response not in (b"", b"\x01" * 6):
        raise OSError(f"Risposta inattesa del minimonitor: {response.hex()}")
    port.write(command(121) + pack(">BHH5x", 102, WIDTH, HEIGHT))  # Orizzontale, ruotato di 180° rispetto a 103
    port.write(command(109))  # Accensione
    port.write(command(110, x=89))  # Luminosità al 65%


def send_bitmap(port, x, y, image):
    pixels = image.tobytes()
    packed = array("H", ((r >> 3) << 11 | (g >> 2) << 5 | (b >> 3)
                         for r, g, b in zip(pixels[::3], pixels[1::3], pixels[2::3])))
    if sys.byteorder == "big":
        packed.byteswap()
    frame = packed.tobytes()
    port.write(command(197, x=x, y=y, end_x=x + image.width - 1, end_y=y + image.height - 1))
    block_size = WIDTH * 8
    for offset in range(0, len(frame), block_size):
        port.write(frame[offset:offset + block_size])


def show_count(port, count, previous=None):
    if previous is None:
        send_bitmap(port, 0, 0, render(*count))
        return
    for riga, (prima, valore) in enumerate(zip(previous, count)):
        for x, y, image in flip_frames(prima, valore, riga):
            send_bitmap(port, x, y, image)


def porta_display():
    return next((p.device for p in comports() if display_turing(p)), None)


def run(count_file=COUNT_FILE, value=None, porta=None, *, stop=None):
    stop = stop if stop is not None else Event()
    count = 0 if value is None else value
    catalogate = 0
    contatori = (None, None, None)
    prossimo_totale = 0
    last_error = None
    while not stop.is_set():
        try:
            with blocco_esclusivo(BLOCCO_DISPLAY) as libero:
                if not libero:
                    raise OSError("Display già in uso.")
                device = porta or porta_display()
                if device is None:
                    raise OSError("Minimonitor Turing 3,5 pollici USB in attesa di connessione")
                with serial.Serial(device, 115200, timeout=1, write_timeout=2, rtscts=True, exclusive=True) as port:
                    initialize(port)
                    print(f"Minimonitor connesso su {device}", flush=True)
                    last_error = None
                    shown = None
                    while True:
                        ultimo = stop.is_set()
                        # Anche a conteggio fermo, un accesso alla porta rileva lo scollegamento.
                        port.in_waiting
                        if value is None:
                            if count_file == COUNT_FILE:
                                ora = monotonic()
                                aggiorna_totale = contatori[0] is not None or ora >= prossimo_totale
                                contatori = leggi_contatori(FILE_STATO, COUNT_SHEETS, FILE_CATALOGO, contatori,
                                                            aggiorna_totale=aggiorna_totale)
                                scatola, scaricate, riconosciute = contatori
                                if scatola is None and aggiorna_totale:
                                    prossimo_totale = ora + 5
                                count, catalogate = scaricate or 0, riconosciute or 0
                            else:
                                count = read_count(count_file, count)
                        valori = count, catalogate
                        if valori != shown:
                            show_count(port, valori, shown)
                            shown = valori
                            print(f"Display aggiornato · {count} scaricate · {catalogate} riconosciute su Google Sheets", flush=True)
                        if value is not None or ultimo:
                            port.flush()
                            return
                        stop.wait(0.10)
        except OSError as error:
            if value is not None:
                raise
            if str(error) != last_error:
                print(error, file=sys.stderr, flush=True)
                last_error = str(error)
            stop.wait(0.5)


def main():
    parser = argparse.ArgumentParser(description="Contatore split-flap per Turing Smart Screen 3,5 pollici")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--count-file", type=Path, default=COUNT_FILE)
    source.add_argument("--value", help="Numero fisso per una prova")
    parser.add_argument("--port", help="Porta COM del display")
    parser.add_argument("--preview", type=Path, help="Salva un PNG di anteprima")
    args = parser.parse_args()
    try:
        value = parse_count(args.value) if args.value is not None else None
        if args.preview:
            if value is None and args.count_file == COUNT_FILE:
                _, count, catalogate = leggi_contatori(FILE_STATO, COUNT_SHEETS, FILE_CATALOGO)
            else:
                count, catalogate = read_count(args.count_file, 0) if value is None else value, 0
            render(count or 0, catalogate or 0).save(args.preview)
        else:
            run(args.count_file, value, args.port)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
