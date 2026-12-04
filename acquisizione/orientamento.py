"""Orientamento dello scatto a 60° dai riferimenti della piattaforma."""

from PIL import Image


ROTAZIONI = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_270}


def ruota_foto(immagine, gradi):
    return immagine.transpose(ROTAZIONI[gradi]) if gradi else immagine


def rotazione_riferimenti(foto):
    import numpy as np

    # shortcut: posizioni misurate a 60° con il telefono montato, ricalibrarle se cambia l'inquadratura.
    dimensioni = (800, 600) if foto.width > foto.height else (600, 800)
    anteprima = foto.resize(dimensioni, Image.Resampling.BOX).convert("RGB")
    posizioni = (0, 180, 90, 270) if foto.width > foto.height else (90, 270, 0, 180)
    for gradi in posizioni:
        orizzontale = ruota_foto(anteprima, gradi)
        striscia = orizzontale.crop((39, 220, 78, 400))
        r, g, b = np.asarray(striscia, dtype=np.int16).transpose(2, 0, 1)
        bianco = (r > 180) & (g > 170) & (b > 135) & (r - b < 100)
        arancione = (r > 145) & (g > 75) & (r - g > 30) & (g - b > 50)
        nero = (r < 120) & (g < 105) & (b < 100)
        if (bianco[:47].mean() >= .28 and arancione[49:93].mean() >= .30
                and arancione[95:138].mean() >= .30 and nero[140:].mean() >= .28):
            return (gradi + 90) % 360
    return None
