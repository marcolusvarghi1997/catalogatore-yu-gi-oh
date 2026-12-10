"""Orientamento dei fotogrammi dai riferimenti della piattaforma."""

from PIL import Image


ROTAZIONI = {90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_270}


def ruota_foto(immagine, gradi):
    return immagine.transpose(ROTAZIONI[gradi]) if gradi else immagine


def rotazione_riferimenti(foto):
    import numpy as np

    # shortcut: il riferimento si muove vicino al bordo, adeguare la finestra se cambia il montaggio.
    dimensioni = (800, 600) if foto.width > foto.height else (600, 800)
    anteprima = foto.resize(dimensioni, Image.Resampling.BOX).convert("RGB")
    migliore, rotazione = 1, None
    for gradi in ((0, 180) if foto.width > foto.height else (90, 270)):
        lato = ruota_foto(anteprima, gradi)
        if lato.size != (800, 600):
            lato = lato.resize((800, 600), Image.Resampling.BOX)
        striscia = lato.crop((18, 188, 94, 433))
        r, g, b = np.asarray(striscia, dtype=np.int16).transpose(2, 0, 1)
        bianco = (r > 180) & (g > 170) & (b > 135) & (r - b < 100)
        arancione = (r > 145) & (g > 75) & (r - g > 30) & (g - b > 50)
        nero = (r < 120) & (g < 105) & (b < 100)
        for x in range(0, 49, 8):
            colonne = slice(x, x + 28)
            for y in range(0, 66, 5):
                punteggio = min(bianco[y:y + 47, colonne].mean() / .28,
                                arancione[y + 49:y + 93, colonne].mean() / .30,
                                arancione[y + 95:y + 138, colonne].mean() / .30,
                                nero[y + 140:y + 180, colonne].mean() / .28)
                righe_arancioni = arancione[y + 49:y + 138, colonne].mean(axis=1) >= .26
                if punteggio > migliore and righe_arancioni.sum() >= 50:
                    migliore, rotazione = punteggio, (gradi + 90) % 360
    return rotazione
