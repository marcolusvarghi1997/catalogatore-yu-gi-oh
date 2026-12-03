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
