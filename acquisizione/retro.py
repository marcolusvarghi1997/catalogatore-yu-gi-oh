"""Riconoscimento visivo del retro TCG e della piattaforma dello scanner."""

from functools import lru_cache

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageStat

from archivio.file_locali import RADICE


RIFERIMENTO = RADICE / "risorse" / "retro-tcg.jpg"
RIFERIMENTO_PIATTAFORMA = RADICE / "risorse" / "piattaforma-vuota-android.png"


@lru_cache(maxsize=1)
def riferimento_piattaforma():
    percorso = RIFERIMENTO_PIATTAFORMA
    if not percorso.is_file():
        percorso = percorso.with_name("piattaforma-vuota.png")
    with Image.open(percorso) as immagine:
        return immagine.convert("RGB")


def piattaforma_vuota(ritaglio):
    try:
        riferimento = riferimento_piattaforma()
    except FileNotFoundError:
        return False
    larghezza, altezza = ritaglio.size
    centro = ritaglio.crop((int(larghezza * .18), int(altezza * .18),
                           int(larghezza * .82), int(altezza * .82)))
    miniatura = centro.resize((32, 32), Image.Resampling.BOX).convert("RGB")
    # shortcut: riferimento a 60° di questa piattaforma, aggiornarlo se cambia l'inquadratura.
    return any(sum(ImageStat.Stat(ImageChops.difference(miniatura.rotate(gradi), riferimento)).mean) / 3 < 34
               for gradi in (0, 90, 180, 270))


def punti_visivi(immagine):
    grigio = np.asarray(immagine.convert("L"))
    scala = min(1.0, 960 / max(grigio.shape))
    if scala < 1:
        grigio = cv2.resize(grigio, None, fx=scala, fy=scala, interpolation=cv2.INTER_AREA)
    if min(grigio.shape) < 40:
        return [], None, grigio.shape
    contrasto = cv2.createCLAHE(clipLimit=1.6, tileGridSize=(8, 8)).apply(grigio)
    punti, descrittori = cv2.SIFT_create(nfeatures=1600).detectAndCompute(contrasto, None)
    return punti, descrittori, contrasto.shape


@lru_cache(maxsize=1)
def punti_riferimento():
    with Image.open(RIFERIMENTO) as immagine:
        larghezza, altezza = immagine.size
        # La foto di riferimento ha due fasce bianche esterne ai bordi stampati.
        return punti_visivi(immagine.crop((round(.155 * larghezza), 0, round(.845 * larghezza), altezza)))


def is_retro_tcg(immagine):
    riferimenti, descrittori, (altezza, larghezza) = punti_riferimento()
    if descrittori is None or len(descrittori) < 2:
        return False
    punti, osservati, forma = punti_visivi(immagine)
    if osservati is None or len(osservati) < 2:
        return False
    # Riflessi e sfondo aggiungono alternative nella foto, quindi confrontiamo verso il riferimento pulito.
    coppie = cv2.BFMatcher(cv2.NORM_L2).knnMatch(osservati, descrittori, k=2)
    buoni = [m for m, n in coppie if m.distance < .77 * n.distance]
    if len(buoni) < 12:
        return False
    fonte = np.float32([riferimenti[m.trainIdx].pt for m in buoni])
    immagine_punti = np.float32([punti[m.queryIdx].pt for m in buoni])
    matrice, consenso = cv2.findHomography(fonte, immagine_punti, cv2.RANSAC, 4)
    if matrice is None or consenso is None:
        return False
    concordi = consenso.ravel() == 1
    if concordi.sum() < max(12, .48 * len(buoni)):
        return False
    coerenti = fonte[concordi]
    if (np.ptp(coerenti[:, 0]) < .33 * larghezza or np.ptp(coerenti[:, 1]) < .50 * altezza
            or cv2.contourArea(cv2.convexHull(coerenti)) < .07 * larghezza * altezza):
        return False
    angoli = np.float32([[[0, 0], [larghezza, 0], [larghezza, altezza], [0, altezza]]])
    proiettati = cv2.perspectiveTransform(angoli, matrice)[0]
    area = cv2.contourArea(proiettati)
    return bool(cv2.isContourConvex(proiettati) and .015 * forma[0] * forma[1] < area < 1.3 * forma[0] * forma[1])
