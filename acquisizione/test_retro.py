import unittest
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image, ImageDraw

from . import retro


FOTO_LOCALE = Path(__file__).with_name("testdata") / "retro_webcam.jpg"


class RetroSuFotoLocaleTest(unittest.TestCase):
    @unittest.skipUnless(FOTO_LOCALE.is_file() and retro.RIFERIMENTO.is_file(), "Riferimenti locali assenti.")
    def test_riconosce_il_retro_fotografato_dallo_scanner(self):
        with Image.open(FOTO_LOCALE) as foto:
            self.assertTrue(retro.is_retro_tcg(foto))


class RetroTest(unittest.TestCase):
    def setUp(self):
        cartella = Path(self.enterContext(TemporaryDirectory()))
        self.riferimento = cartella / "retro.jpg"
        self.enterContext(patch.object(retro, "RIFERIMENTO", self.riferimento))
        retro.punti_riferimento.cache_clear()
        self.addCleanup(retro.punti_riferimento.cache_clear)
        immagine = Image.new("RGB", (1000, 1000), "white")
        disegno = ImageDraw.Draw(immagine)
        disegno.rectangle((155, 0, 844, 999), fill="#263346")
        casuale = Random(23)
        for _ in range(195):
            x, y = casuale.randint(180, 799), casuale.randint(18, 945)
            larghezza, altezza = casuale.randint(11, 42), casuale.randint(8, 39)
            colore = casuale.choice(("#ffaa58", "#90eef0", "#6bac74", "#e7d3b0", "#f97979"))
            disegno.ellipse((x, y, x + larghezza, y + altezza), fill=colore)
        immagine.save(self.riferimento, quality=95)

    def test_riconosce_il_riferimento_sintetico(self):
        with Image.open(self.riferimento) as foto:
            self.assertTrue(retro.is_retro_tcg(foto))

    def test_retro_rotato_ridotto_e_in_prospettiva(self):
        with Image.open(self.riferimento) as foto:
            carta = foto.crop((155, 0, 845, 1000)).rotate(90, expand=True)
        origine = np.float32([[0, 0], [999, 0], [999, 689], [0, 689]])
        angoli = np.float32([[85, 142], [545, 87], [590, 322], [40, 399]])
        matrice = cv2.getPerspectiveTransform(origine, angoli)
        frame = cv2.warpPerspective(np.asarray(carta), matrice, (650, 470), borderValue=(112, 111, 103))
        self.assertTrue(retro.is_retro_tcg(Image.fromarray(frame)))

    def test_sfondo_e_dettaglio_isolato_non_bastano(self):
        self.assertFalse(retro.is_retro_tcg(Image.new("RGB", (850, 550), "black")))
        with Image.open(self.riferimento) as foto:
            angolo = foto.crop((570, 830, 840, 990))
        self.assertFalse(retro.is_retro_tcg(angolo))
