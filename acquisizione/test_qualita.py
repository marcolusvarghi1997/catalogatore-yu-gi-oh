from unittest import TestCase

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from .qualita import analizza_foto_60


def foto_di_carta():
    foto = Image.new("RGB", (240, 320), (36, 30, 25))
    disegno = ImageDraw.Draw(foto)
    disegno.rectangle((32, 24, 204, 290), fill=(204, 171, 120), outline=(238, 224, 187), width=3)
    disegno.rectangle((43, 62, 192, 193), fill=(58, 114, 139), outline=(114, 79, 45), width=3)
    disegno.ellipse((64, 80, 175, 169), fill=(226, 138, 72))
    disegno.text((44, 38), "KURIBOH", fill=(46, 28, 17))
    for y in range(207, 265, 5):
        disegno.line((45, y, 186, y), fill=(81, 41, 28), width=1)
    return foto


class QualitaFotoTest(TestCase):
    def controlla(self, foto, letture=(), rotazione=0, nomi=None):
        return analizza_foto_60(foto, letture, None, rotazione, nomi or {}, ["Kuriboh"])

    def test_scarta_falsi_indizi_dagli_altri_angoli(self):
        letture = [{"angolo": a, "retro": True} for a in (40, "60-flash", 80)]
        self.assertEqual(self.controlla(foto_di_carta(), letture), [])

    def test_segnala_ritaglio_inclinazione_e_carta_laterale(self):
        foto = foto_di_carta()
        tagliata = Image.new("RGB", foto.size, (35, 29, 24))
        tagliata.paste(foto, (0, 49))
        self.assertIn("carta tagliata dal bordo", self.controlla(tagliata))
        ritaglio = analizza_foto_60(foto, [], (0, 0, 1, .80), 0, {}, ["Kuriboh"])
        self.assertIn("carta tagliata dal bordo", ritaglio)
        inclinata = foto.rotate(17, fillcolor=(35, 29, 24))
        self.assertIn("carta molto inclinata nel fotogramma", self.controlla(inclinata))
        ImageDraw.Draw(foto).rectangle((220, 32, 239, 286), fill=(177, 115, 177))
        self.assertIn("seconda carta visibile", self.controlla(foto))

    def test_distingue_la_piattaforma_da_una_carta_sovrapposta(self):
        piattaforma = foto_di_carta()
        disegno = ImageDraw.Draw(piattaforma)
        disegno.rectangle((32, 290, 204, 319), fill=(234, 207, 166))
        for x in (43, 83, 123, 163):
            disegno.rectangle((x, 293, x + 8, 319), fill=(235, 90, 16))

        sovrapposta = foto_di_carta()
        disegno = ImageDraw.Draw(sovrapposta)
        disegno.rectangle((26, 291, 198, 319), fill=(177, 115, 177), outline=(201, 202, 181), width=2)
        disegno.rectangle((37, 295, 187, 319), fill=(93, 135, 179))

        for orientamento in (None, Image.Transpose.ROTATE_180):
            with self.subTest(orientamento=orientamento):
                normale = piattaforma if orientamento is None else piattaforma.transpose(orientamento)
                doppia = sovrapposta if orientamento is None else sovrapposta.transpose(orientamento)
                self.assertNotIn("seconda carta visibile", self.controlla(normale))
                self.assertIn("seconda carta visibile", self.controlla(doppia))
                for foto in (normale, doppia):
                    self.assertNotIn("carta tagliata dal bordo", self.controlla(foto))

    def test_vede_una_seconda_carta_laterale_anche_lontano_dal_bordo(self):
        foto = foto_di_carta()
        ImageDraw.Draw(foto).rectangle((214, 55, 231, 262), fill=(177, 115, 177))
        self.assertIn("seconda carta visibile", self.controlla(foto))

    def test_la_guida_appena_visibile_al_bordo_non_e_un_taglio(self):
        foto = Image.new("RGB", (240, 320), (36, 30, 25))
        foto.paste(foto_di_carta(), (0, 24))
        disegno = ImageDraw.Draw(foto)
        disegno.rectangle((32, 315, 204, 319), fill=(234, 207, 166))
        disegno.rectangle((74, 316, 111, 319), fill=(235, 32, 16))
        for orientamento in (None, Image.Transpose.ROTATE_180):
            with self.subTest(orientamento=orientamento):
                scatto = foto if orientamento is None else foto.transpose(orientamento)
                self.assertEqual(self.controlla(scatto), [])

    def test_vede_la_fascia_laterale_anche_con_una_parte_scura(self):
        foto = foto_di_carta()
        disegno = ImageDraw.Draw(foto)
        disegno.rectangle((231, 40, 239, 265), fill=(177, 115, 177))
        disegno.rectangle((231, 130, 239, 196), fill=(55, 37, 61))
        self.assertIn("seconda carta visibile", self.controlla(foto))

    def test_la_guida_laterale_colorata_ma_scura_non_e_una_carta(self):
        foto = foto_di_carta()
        ImageDraw.Draw(foto).rectangle((0, 40, 8, 265), fill=(117, 76, 64))
        self.assertNotIn("seconda carta visibile", self.controlla(foto))

    def test_invia_anche_un_inquadratura_con_il_contorno_incerto(self):
        foto = Image.new("RGB", (240, 320), (36, 30, 25))
        disegno = ImageDraw.Draw(foto)
        disegno.rectangle((35, 40, 206, 228), fill=(203, 170, 135))
        disegno.rectangle((35, 270, 206, 318), fill=(130, 145, 95))
        problemi = self.controlla(foto)
        self.assertIn("inquadratura da verificare", problemi)
        self.assertNotIn("seconda carta visibile", problemi)

    def test_segnala_sovraesposizione_sfocatura_e_assenza_della_carta(self):
        foto = foto_di_carta()
        buia = ImageEnhance.Brightness(foto).enhance(.2)
        self.assertIn("carta non visibile o inquadratura molto scura", self.controlla(buia))
        self.assertIn("foto sfocata", self.controlla(foto.filter(ImageFilter.GaussianBlur(6))))
        ImageDraw.Draw(foto).rectangle((59, 32, 172, 142), fill="white")
        problemi = self.controlla(foto)
        self.assertIn("forte riflesso o sovraesposizione", problemi)
        self.assertIn("titolo poco leggibile", problemi)

    def test_segnala_solo_evidenza_ocr_della_foto_a_60(self):
        foto = foto_di_carta()
        lettura = {"angolo": 60, "rotazione": 180, "orientamento_ocr": True,
                   "titoli": [("Kuriboh", .99), ("Mago Nero", .97)]}
        problemi = self.controlla(foto, [lettura], nomi={"KURIBOH": {123}, "MAGONERO": {456}})
        self.assertIn("carta a testa in giù", problemi)
        self.assertIn("più carte leggibili nello stesso scatto", problemi)
        self.assertNotIn("carta a testa in giù", self.controlla(foto, [lettura], rotazione=180))
        self.assertIn("si vede il retro della carta", self.controlla(foto, [{"angolo": 60, "retro": True}]))

    def test_non_segnala_un_titolo_letto_solo_negli_altri_scatti(self):
        conferma = {"titoli": [("Kuriboh", .99)]}
        letture = [{"angolo": 60, "titoli": []}, {"angolo": 40, **conferma}, {"angolo": 80, **conferma}]
        self.assertEqual(self.controlla(foto_di_carta(), letture, nomi={"KURIBOH": {123}}), [])

    def test_confronta_anche_i_titoli_ricostruiti_dalle_coordinate_salvate(self):
        letture = [{"angolo": 60, "righe": [("Mago Nero", .99)], "coordinate": [("Mago Nero", .4, .2)]},
                   {"angolo": 40, "titoli": [("Kuriboh", .99)]}]
        problemi = self.controlla(foto_di_carta(), letture, nomi={"KURIBOH": {123}, "MAGONERO": {456}})
        self.assertIn("titolo diverso da quello letto negli altri scatti", problemi)

    def test_non_conta_un_frammento_del_titolo_come_seconda_carta(self):
        lettura = {"angolo": 60, "titoli": [("Ritorno", .99), ("Ritorno Duplice Avatar", .95)]}
        nomi = {"RITORNO": {123}, "RITORNODUPLICEAVATAR": {456}}
        problemi = analizza_foto_60(foto_di_carta(), [lettura], None, 0, nomi, ["Ritorno Duplice Avatar"])
        self.assertNotIn("più carte leggibili nello stesso scatto", problemi)

    def test_individua_la_seconda_carta_anche_quando_si_vedono_solo_i_due_piedi(self):
        primo, secondo = "09553721 1st Edition", "00675319 1st Edition"
        copyright = "©1996 KAZUKI TAKAHASHI"
        foto = foto_di_carta()
        motivo = "più carte leggibili nello stesso scatto"
        for righe in ([(primo, .23, .85), (secondo, .23, .92)],
                      [(copyright, .65, .85), (copyright, .65, .92)]):
            lettura = {"angolo": 60, "righe": [(testo, .99) for testo, _, _ in righe], "coordinate": righe}
            self.assertIn(motivo, self.controlla(foto, [lettura]))
            self.assertNotIn(motivo, self.controlla(foto, [lettura | {"angolo": 80}]))
            self.assertNotIn(motivo, self.controlla(foto, [lettura | {"coordinate": [righe[0]]},
                                                          lettura | {"coordinate": [righe[1]]}]))

    def test_il_passcode_e_il_copyright_in_alto_rivelano_una_carta_capovolta(self):
        lettura = {"angolo": 60, "rotazione": 0, "righe": [("24096499 1ª Edizione", .98), ("KAZUKI TAKAHASHI", .96)],
                   "coordinate": [("24096499 1ª Edizione", .4, .12), ("KAZUKI TAKAHASHI", .4, .14)]}
        foto = foto_di_carta()
        self.assertIn("carta a testa in giù", self.controlla(foto, [lettura]))
        self.assertNotIn("carta a testa in giù", self.controlla(foto, [lettura], rotazione=180))
