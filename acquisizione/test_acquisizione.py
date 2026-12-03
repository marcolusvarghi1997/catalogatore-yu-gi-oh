import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

from . import fotocamera_android as android
from .area import area_pixel, leggi_area, salva_area
from .ocr import OCRDaVerificare, Riconoscitore, dati_stampati
from .prospettiva import applica_riferimento, raddrizza, ritaglia_carta
from .riferimenti import allinea_riferimenti


class RiconoscimentoTest(TestCase):
    def test_riferimenti_orientano_le_quattro_posizioni_e_rifiutano_una_scena_uniforme(self):
        scena = np.full((600, 800, 3), 70, np.uint8)
        colori = [(252, 240, 218), (255, 143, 5), (255, 143, 5), (14, 14, 18)]
        for alto, colore in zip((168, 201, 234, 267), colori):
            cv2.rectangle(scena, (60, alto), (102, alto + 24), colore, -1)
        scena[235:245, 60:71] = (120, 25, 16)
        immagine = Image.fromarray(scena)
        atteso = np.float32(((110, 169), (108, 291)))
        riferimento = scena[156:305, 52:107].copy(), atteso - (52, 156)
        for gradi in (0, 90, 180, 270):
            con_posa = immagine.rotate(gradi, expand=True)
            allineata, bordo = allinea_riferimenti(con_posa, riferimento)
            np.testing.assert_array_equal(allineata, immagine)
            np.testing.assert_allclose(bordo, atteso, atol=1)
        uniforme = Image.new("RGB", (800, 600), "gray")
        self.assertEqual(allinea_riferimenti(uniforme, riferimento), (uniforme, None))

    def test_il_bordo_inclinato_dei_riferimenti_corregge_solo_i_vertici_a_sinistra(self):
        angoli = np.float32(((180, 100), (600, 105), (590, 395), (174, 390)))
        bordo = np.float32(((165, 100), (157, 390)))
        nuovi = applica_riferimento(angoli, bordo)
        np.testing.assert_allclose(nuovi[[0, 3]], bordo, atol=1)
        np.testing.assert_allclose(nuovi[[1, 2]], angoli[[1, 2]], atol=1)
        self.assertIsNone(applica_riferimento(angoli, bordo + (700, 0)))
        scena = np.full((1800, 2400, 3), 22, np.uint8)
        cv2.fillConvexPoly(scena, np.int32(angoli * 3), (190, 133, 57))
        carta = ritaglia_carta(Image.fromarray(scena), True, bordo * 3)
        self.assertIsNotNone(carta)
        self.assertGreater(carta.width, 1200)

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

    def test_orienta_dalle_coordinate_anche_con_un_solo_indizio(self):
        lettore = Riconoscitore.__new__(Riconoscitore)
        lettore.nomi, lettore.stampe = {"KURIBOH": {12345678}}, {}
        foto = Image.new("RGB", (300, 400))
        alto = [(10, 23), (120, 23), (120, 47), (10, 47)]
        basso = [(10, 345), (120, 345), (120, 370), (10, 370)]
        for risultati, rotazione in (
                ([(basso, "Kuriboh", .99), (alto, "12345678", .94)], 180),
                ([(basso, "Kuriboh", .99)], 180),
                ([(alto, "EX01-IT123", .94)], 180),
                ([(basso, "12345678", .94)], 0),
                ([(alto, "effetto della carta", .99)], None)):
            with self.subTest(risultati=risultati):
                lettore.ocr = Mock(return_value=(risultati, None))
                lettura = lettore.leggi_fotogramma(foto, 60)
                self.assertEqual(lettura["rotazione"], rotazione)
        lettore.ocr = Mock(side_effect=[(None, None), ([(alto, "Kuriboh", .99)], None)])
        self.assertEqual(lettore.leggi_fotogramma(foto, 60)["rotazione"], 90)

    def test_ocr_a_tasselli_conserva_pixel_e_coordinate_del_fotogramma(self):
        lettore = Riconoscitore.__new__(Riconoscitore)
        lettore.nomi, lettore.stampe = {}, {}
        punti = [(10, 1080), (140, 1080), (140, 1100), (10, 1100)]
        punti_testo = [(10, 460), (450, 460), (450, 480), (10, 480)]
        descrizione = "Return one card they control to the hand."
        lettore.ocr = Mock(side_effect=[(None, None), ([(punti, "01234567", .92),
                                                       (punti_testo, descrizione, .90)], None)])

        lettura = lettore.leggi_fotogramma(Image.new("RGB", (1800, 3200)), 60)

        self.assertEqual([c.args[0].shape for c in lettore.ocr.call_args_list],
                         [(2048, 1800, 3), (1664, 1800, 3)])
        self.assertEqual(lettura["fondo"], [("01234567", .92)])
        self.assertAlmostEqual(lettura["coordinate"][0][2], (1536 + 1090) / 3200)
        self.assertIn((descrizione, .90), lettura["descrizione"])

    def test_descrizione_bilingue_aiuta_a_identificare_senza_assegnare_la_stampa(self):
        inglese = ("When your opponent activates a monster effect,",
                   "return one card they control to the hand.")
        italiano = ("Quando il tuo avversario attiva un effetto,",
                    "fai ritornare una carta che controlla nella mano.")
        carta = {"id": 12345678, "name": "Kuriboh", "desc": " ".join(inglese),
                 "card_sets": [{"set_code": "PROVA-EN001", "set_name": "Prova", "set_rarity": "Comune"}]}
        diversa = {"id": 87654321, "name": "Dark Magician", "desc": inglese[0] + " draw one card."}
        tradotta = dict(carta, name="Kuriboh IT", desc=" ".join(italiano))
        with TemporaryDirectory() as cartella, patch("rapidocr_onnxruntime.RapidOCR"):
            percorsi = [Path(cartella) / nome for nome in ("cardinfo.json", "cardinfo-it.json")]
            for percorso, carte in zip(percorsi, ([carta, diversa], [tradotta])):
                percorso.write_text(json.dumps({"data": carte}), encoding="utf-8")
            lettore = Riconoscitore(percorsi)

        for frammenti in (inglese, italiano):
            with self.subTest(frammenti=frammenti):
                leggibili = [(frammento, .92) for frammento in frammenti]
                lettura = {"angolo": 60, "righe": leggibili, "titoli": [], "fondo": [], "descrizione": leggibili}
                dati = lettore.riconosci([lettura])
                self.assertEqual(dati["Nome carta"], "Kuriboh")
                self.assertEqual(dati["Fonte riconoscimento"], "OCR + descrizione")
                self.assertEqual([dati[campo] for campo in ("Codice set", "Lingua", "Set", "Rarità")], [""] * 4)
                self.assertEqual(json.loads(dati["Dettaglio OCR (JSON)"])[0]["descrizione"][0], list(leggibili[0]))
                titoli = [("Kuriboh", .91), ("Dark Magician", .92)]
                dati = lettore.riconosci([dict(lettura, titoli=titoli)])
                self.assertEqual(dati["Fonte riconoscimento"], "OCR + nome + descrizione")
                self.assertEqual(lettore.riconosci([dict(lettura, titoli=titoli[1:])])["Nome carta"], "Dark Magician")
                with self.assertRaises(OCRDaVerificare):
                    lettore.riconosci([dict(lettura, descrizione=leggibili[:1])] * 3)

        lettore.descrizioni[87654321] = lettore.descrizioni[12345678]
        with self.assertRaises(OCRDaVerificare):
            lettore.riconosci([lettura])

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


class AndroidTest(TestCase):
    def test_riprova_scatto_incompleto_e_scatto_buio_alla_risoluzione_nativa(self):
        def jpeg(foto):
            dati = BytesIO()
            foto.save(dati, "JPEG", quality=100)
            return dati.getvalue()

        buia = Image.new("RGB", (3200, 2400))
        foto = buia.copy()
        foto.paste("white", (1000, 600, 2100, 1800))
        scatti = [b"device", b"", b"Status: ok", b"JPEG incompleto", b"Status: ok", jpeg(buia),
                  b"Status: ok", jpeg(foto)]
        segnala = Mock()
        with patch.object(android, "which", return_value="adb"), patch.object(android, "_adb", side_effect=scatti):
            catturata = android.fotografa(Mock(), segnala)
        self.assertEqual(catturata.size, foto.size)
        self.assertEqual(segnala.call_count, 2)
