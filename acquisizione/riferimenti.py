"""Riconosce la sequenza bianco–arancione–arancione–nero della piattaforma."""

import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from acquisizione.ocr import ruota_foto
from archivio.file_locali import RADICE

LARGHEZZA_MODELLO = 800
RIFERIMENTI = RADICE / "risorse" / "riferimenti-60.jpg"


def leggi_riferimenti(percorso=RIFERIMENTI):
    try:
        with Image.open(percorso) as immagine:
            modello = np.asarray(immagine.convert("RGB"))
        linea = json.loads(percorso.with_suffix(".json").read_bytes())["bordo"]
        punti = np.asarray(linea, dtype=float)
        if (min(modello.shape[:2]) < 12 or punti.shape != (2, 2) or not np.isfinite(punti).all()
                or not 0 <= punti[0, 1] < punti[1, 1] < modello.shape[0]
                or not (0 <= punti[:, 0]).all() or not (punti[:, 0] < modello.shape[1] * 1.5).all()):
            raise ValueError("Coordinate del bordo non valide.")
        return modello, punti
    except FileNotFoundError:
        if not Path(percorso).is_file():
            return None
        raise ValueError("Manca il file JSON accanto a riferimenti-60.jpg.") from None
    except (KeyError, OSError, TypeError, ValueError) as errore:
        raise ValueError(f"Riferimenti a 60° non validi: {errore}") from errore


def allinea_riferimenti(immagine, riferimento):
    if riferimento is None:
        return immagine, None

    modello, bordo = riferimento
    candidati = []
    for gradi in (0, 90, 180, 270):
        larghezza, altezza = immagine.size
        if gradi in (90, 270):
            larghezza, altezza = altezza, larghezza
        if larghezza < altezza:
            continue
        scala = LARGHEZZA_MODELLO / larghezza
        vista = ruota_foto(immagine, gradi)
        zona = vista.crop((0, 0, larghezza // 3, altezza))
        ridotta = cv2.resize(np.asarray(zona), (LARGHEZZA_MODELLO // 3, round(altezza * scala)),
                             interpolation=cv2.INTER_AREA)
        if any(a < b for a, b in zip(ridotta.shape[:2], modello.shape[:2])):
            continue
        mappa = cv2.matchTemplate(ridotta, modello, cv2.TM_CCOEFF_NORMED)
        _, fiducia, _, (x, y) = cv2.minMaxLoc(mappa)
        candidati.append((fiducia, gradi, (bordo + (x, y)) / scala))

    candidati.sort(key=lambda trovato: trovato[0], reverse=True)
    if candidati and candidati[0][0] >= .82 and (len(candidati) == 1 or candidati[0][0] - candidati[1][0] >= .08):
        _, gradi, bordo = candidati[0]
        return ruota_foto(immagine, gradi), bordo
    return immagine, None
