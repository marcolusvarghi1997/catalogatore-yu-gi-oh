import unittest
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch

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

    def test_retro_rotato_e_ridotto_sullo_sfondo(self):
        with Image.open(self.riferimento) as foto:
            carta = foto.crop((155, 0, 845, 1000)).rotate(90, expand=True)
        carta.thumbnail((500, 300))
        carta = carta.convert("RGBA").rotate(8, resample=Image.Resampling.BICUBIC, expand=True)
        fotogramma = Image.new("RGB", (650, 470), (112, 111, 103))
        fotogramma.paste(carta, (50, 45), carta)
        self.assertTrue(retro.is_retro_tcg(fotogramma))

    def test_sfondo_e_dettaglio_isolato_non_bastano(self):
        self.assertFalse(retro.is_retro_tcg(Image.new("RGB", (850, 550), "black")))
        with Image.open(self.riferimento) as foto:
            angolo = foto.crop((570, 830, 840, 990))
        self.assertFalse(retro.is_retro_tcg(angolo))

    def test_piattaforma_vuota_usa_il_riferimento_precedente_anche_se_ruotata(self):
        foto = Image.new("RGB", (100, 100), "#dc3510")
        foto.paste("#202020", (18, 30, 82, 45))
        vecchio = self.riferimento.with_name("piattaforma-vuota.png")
        foto.crop((18, 18, 82, 82)).resize((32, 32)).save(vecchio)
        retro.riferimento_piattaforma.cache_clear()
        self.addCleanup(retro.riferimento_piattaforma.cache_clear)
        with patch.object(retro, "RIFERIMENTO_PIATTAFORMA", vecchio.with_name("piattaforma-vuota-android.png")):
            self.assertTrue(retro.piattaforma_vuota(foto.rotate(90)))
            self.assertFalse(retro.piattaforma_vuota(Image.new("RGB", foto.size, "white")))

    def test_riferimento_con_un_solo_descrittore_lascia_proseguire_l_ocr(self):
        riferimento = ([None], np.zeros((1, 128), dtype=np.float32), (100, 100))
        osservati = ([None] * 4, np.ones((4, 128), dtype=np.float32), (100, 100))
        with patch.object(retro, "punti_riferimento", return_value=riferimento), \
                patch.object(retro, "punti_visivi", return_value=osservati):
            self.assertFalse(retro.is_retro_tcg(Image.new("RGB", (100, 100))))
