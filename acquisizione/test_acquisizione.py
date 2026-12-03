from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

from . import fotocamera_windows as webcam
from .area import area_pixel, leggi_area, salva_area
from .ocr import OCRDaVerificare, Riconoscitore, dati_stampati
from .prospettiva import raddrizza


class RiconoscimentoTest(TestCase):
    def test_isola_e_raddrizza_una_carta_in_prospettiva(self):
        scena = np.zeros((480, 640, 3), np.uint8)
        cv2.fillConvexPoly(scena, np.int32([(218, 66), (451, 90), (479, 420), (195, 412)]), (210, 150, 70))
        carta = raddrizza(scena)
        self.assertEqual(carta.shape, (860, 590, 3))
        self.assertTrue(np.all(carta[12, 12] == (210, 150, 70)))
        self.assertTrue(np.all(carta[-13, -13] == (210, 150, 70)))
        self.assertIsNone(raddrizza(np.zeros_like(scena)))

    def test_passcode_numerico_e_prima_edizione_nelle_due_zone(self):
        for fondo, fascia in (
                ([("00123456 1ª Edizione", .92)], [("EDIZIONE LIMITATA", .94)]),
                ([("001234561Edition", .92)], []),
                ([("00123456", .90)], [("1st Edition", .95), ("87654321", .99)])):
            with self.subTest(fondo=fondo):
                dati = dati_stampati(fondo, fascia)
                self.assertEqual(dati["Passcode OCR"], "00123456")
                self.assertEqual(dati["Edizione"], "Prima edizione")
        self.assertEqual(dati_stampati([("00123451Edition", .92)], [])["Edizione"], "")

    def test_conserva_la_cornice_scura_attorno_all_artwork(self):
        scena = np.full((480, 640, 3), 13, np.uint8)
        cv2.rectangle(scena, (160, 45), (470, 430), (31, 31, 31), -1)
        cv2.rectangle(scena, (177, 62), (453, 413), (205, 140, 75), -1)
        carta = raddrizza(scena)
        self.assertTrue(np.all(carta[430, 20] == (31, 31, 31)))
        self.assertTrue(np.all(carta[430, 295] == (205, 140, 75)))

    def test_senza_abbinamento_conserva_lettura_dal_fotogramma_intero(self):
        lettore = Riconoscitore.__new__(Riconoscitore)
        lettore.nomi, lettore.stampe, lettore.carte = {}, {}, {}
        punti = [(10, 1450), (140, 1450), (140, 1460), (10, 1460)]
        lettore.ocr = Mock(return_value=([(punti, "01234567 1° Edizione", .92)], None))
        foto = Image.new("RGB", (1920, 1080))
        letture = [lettore.leggi_fotogramma(foto, angolo) for angolo in (40, 60)]
        with self.assertRaises(OCRDaVerificare) as errore:
            lettore.riconosci(letture)
        self.assertEqual([lettura["angolo"] for lettura in letture], [40, 60])
        self.assertTrue(all(c.args[0].shape == (1920, 1080, 3) for c in lettore.ocr.call_args_list))
        self.assertEqual(errore.exception.dati["Passcode"], "01234567")
        self.assertEqual(errore.exception.dati["Edizione"], "Prima edizione")

    def test_unisce_nome_e_codice_set_confermati_su_scatto_diverso(self):
        lettore = Riconoscitore.__new__(Riconoscitore)
        lettore.italiano, lettore.inglese = {}, {}
        lettore.nomi = {"KURIBOH": {12345678}, "MAGONERO": {87654321}}
        lettore.carte = {12345678: {"name": "Kuriboh"}, 87654321: {"name": "Mago Nero"}}
        lettore.stampe = {"PROVAEN001": [(12345678, {"set_code": "PROVA-EN001"})]}
        prima = {"angolo": 40, "righe": [("Mago Nero", .78), ("12345678", .96)],
                 "titoli": [("Mago Nero", .78)], "fondo": [("12345678", .96)]}
        seconda = {"angolo": 60, "righe": [("PROVA-EN001", .93), ("87654321", .77)],
                   "titoli": [], "fondo": [("87654321", .77)]}
        dati = lettore.riconosci([prima, seconda])
        self.assertEqual((dati["Nome carta"], dati["Codice set"], dati["Passcode"]),
                         ("Kuriboh", "PROVA-EN001", "12345678"))
        self.assertEqual(dati["Confidenza passcode OCR"], .96)

    def test_due_identita_con_confidenze_vicine_restano_in_verifica(self):
        lettore = Riconoscitore.__new__(Riconoscitore)
        lettore.nomi = {"KURIBOH": {12345678}, "MAGONERO": {87654321}}
        lettore.stampe, lettore.carte = {}, {}
        letture = [{"angolo": angolo, "righe": [(nome, score)], "titoli": [(nome, score)], "fondo": []}
                   for angolo, nome, score in ((40, "Kuriboh", .92), (60, "Mago Nero", .89))]
        with self.assertRaisesRegex(OCRDaVerificare, "confidenze troppo vicine"):
            lettore.riconosci(letture)

    def test_tre_angoli_completano_passcode_nome_e_codice_set_con_letture_parziali(self):
        lettore = Riconoscitore.__new__(Riconoscitore)
        lettore.italiano, lettore.inglese = {}, {}
        lettore.nomi = {"KURIBOH": {12345678}, "MAGONERO": {87654321}}
        lettore.carte = {12345678: {"name": "Kuriboh"}, 87654321: {"name": "Mago Nero"}}
        lettore.stampe = {"PROVAEN001": [(12345678, {"set_code": "PROVA-EN001"})]}
        prima = {"angolo": 40, "righe": [("12345678", .94)], "titoli": [], "fondo": [("12345678", .94)]}
        seconda = {"angolo": 60, "righe": [("Mago Nero", .89)], "titoli": [("Mago Nero", .89)], "fondo": []}
        terza = {"angolo": 80, "righe": [("PROVA-EN001", .90), ("12345678", .79)],
                 "titoli": [], "fondo": [("12345678", .79)]}

        self.assertEqual(lettore.riconosci([prima])["Codice set"], "")
        with self.assertRaises(OCRDaVerificare):
            lettore.riconosci([prima, seconda])
        dati = lettore.riconosci([prima, seconda, terza])
        self.assertEqual((dati["Nome carta"], dati["Codice set"], dati["Passcode"]),
                         ("Kuriboh", "PROVA-EN001", "12345678"))
        self.assertEqual(dati["Confidenza passcode OCR"], .94)

    def test_prefisso_stampa_utilizzato_solo_se_univoco_e_identita_confermata(self):
        lettore = Riconoscitore.__new__(Riconoscitore)
        stampa = {"set_code": "MAGO-EN001"}
        lettura = [("MAGO-LNGON", .80)]
        self.assertEqual(lettore._stampa_probabile({"card_sets": [stampa]}, lettura, True), [stampa])
        self.assertEqual(lettore._stampa_probabile({"card_sets": [stampa]}, lettura, False), [])
        due_stampe = {"card_sets": [stampa, {"set_code": "MAGO-EN002"}]}
        self.assertEqual(lettore._stampa_probabile(due_stampe, lettura, True), [])

    def test_non_stima_una_stampa_se_il_codice_esatto_indica_un_altra_carta(self):
        lettore = Riconoscitore.__new__(Riconoscitore)
        lettore.italiano, lettore.inglese = {}, {}
        lettore.nomi = {"KURIBOH": {12345678}}
        stampa, estranea = {"set_code": "PROVA-EN001"}, {"set_code": "PROVA-EN011"}
        lettore.carte = {12345678: {"name": "Kuriboh", "card_sets": [stampa]},
                         87654321: {"name": "Mago Nero", "card_sets": [estranea]}}
        lettore.stampe = {"PROVAEN001": [(12345678, stampa)], "PROVAEN011": [(87654321, estranea)]}
        letture = [{"angolo": 40, "righe": [("PROVA-EN011", .98)],
                    "titoli": [("Kuriboh", .99)], "fondo": [("12345678", .99)]}]

        dati = lettore.riconosci(letture)

        self.assertEqual((dati["Nome carta"], dati["Codice set OCR"], dati["Codice set"]),
                         ("Kuriboh", "PROVA-EN011", ""))

    def test_area_riutilizzabile_su_risoluzioni_diverse(self):
        with TemporaryDirectory() as cartella:
            percorso = Path(cartella) / "area.json"
            self.assertIsNone(leggi_area(percorso))
            salva_area((.25, .25, .75, .875), percorso)
            with self.assertRaises(ValueError):
                salva_area((.5, .5, .51, .51), percorso)
            selezione = leggi_area(percorso)
            self.assertEqual(area_pixel(selezione, (1280, 720)), (320, 180, 960, 630))
            self.assertEqual(area_pixel(selezione, (1920, 1080)), (480, 270, 1440, 945))


class WebcamTest(TestCase):
    def test_riprova_avvio_fallito_png_corrotto_e_fotogramma_buio(self):
        with TemporaryDirectory() as cartella:
            camera = webcam.Fotocamera(0, (128, 96), Path(cartella))
            corrotta, valida = Mock(), Mock()
            corrotta.stdin.flush.side_effect = lambda: camera.percorso.write_bytes(b"PNG incompleto")
            valida.poll.return_value = None
            foto = Image.new("RGB", (128, 96))
            foto.paste("white", (32, 24, 96, 72))

            def acquisizione():
                frame = Image.new("RGB", (128, 96)) if valida.stdin.flush.call_count == 1 else foto
                frame.save(camera.percorso)

            valida.stdin.flush.side_effect = acquisizione
            segnala = Mock()
            try:
                with patch.object(webcam.subprocess, "Popen", side_effect=[OSError("Webcam occupata"), corrotta, valida]):
                    foto = camera.fotografa(Mock(), segnala)
            finally:
                camera.chiudi()
            self.assertEqual(foto.size, (128, 96))
            self.assertEqual(segnala.call_count, 3)
