import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from catalogo.aggiorna_coreano import catalogo_coreano
from catalogo.aggiorna_italiano import integra_stampe
from catalogo.correzioni import opzioni_completamento
from catalogo.locale import CatalogoLocale
from catalogo.schema import COLONNE

from . import fotocamera_android as android
from .area import area_pixel, leggi_area, salva_area
from .ocr import MotoreOCRNonDisponibile, OCRDaVerificare, Riconoscitore, dati_stampati


class InterruzioneFotoTest(TestCase):
    def test_lo_scatto_interrotto_rilascia_la_fotocamera_android(self):
        with patch.object(android, "which", return_value="adb"), \
                patch.object(android, "_adb", side_effect=[b"device", b"", b"Status: ok", RuntimeError("cedi"), b"", b""]) as adb:
            with self.assertRaisesRegex(RuntimeError, "cedi"):
                android.fotografa(Mock())
        arresto, pulizia = (chiamata.args[1] for chiamata in adb.call_args_list[-2:])
        self.assertEqual(arresto, ["shell", "am", "force-stop", android.PACCHETTO])
        self.assertEqual(pulizia[3:5], ["rm", "-f"])


class RiconoscimentoTest(TestCase):
    def test_il_guasto_directml_riprova_su_cpu_e_disabilita_la_gpu_per_entrambi_i_modelli(self):
        from rapidocr_onnxruntime.utils.infer_engine import ONNXRuntimeError

        gpu_latino = Mock(return_value=(["lettura latina"], None))
        gpu_coreano = Mock(side_effect=ONNXRuntimeError("GPU sospesa"))
        cpu_coreano = Mock(return_value=(["lettura coreana"], None))
        cpu_latino = Mock(return_value=(["lettura latina"], None))
        with patch.dict("os.environ", {"CATALOGATORE_OCR": ""}), \
                patch("onnxruntime.get_available_providers", return_value=["DmlExecutionProvider"]), \
                patch("rapidocr_onnxruntime.RapidOCR", side_effect=[gpu_latino, gpu_coreano, cpu_coreano, cpu_latino]) as motori:
            lettore = Riconoscitore([])
            self.assertEqual(lettore.ocr("foto"), (["lettura latina"], None))
            self.assertEqual(lettore.ocr_coreano("foto", use_cls=True), (["lettura coreana"], None))
            self.assertEqual(lettore.ocr("altra foto"), (["lettura latina"], None))
            self.assertEqual(lettore.ocr_coreano("altra foto"), (["lettura coreana"], None))

        self.assertEqual([chiamata.kwargs["rec_use_dml"] for chiamata in motori.call_args_list], [True, True, False, False])
        gpu_coreano.assert_called_once_with("foto", use_cls=True)
        self.assertEqual(cpu_coreano.call_args_list[0].kwargs, {"use_cls": True})
        self.assertEqual(motori.call_args_list[1].kwargs["rec_model_path"], motori.call_args_list[2].kwargs["rec_model_path"])

    def test_se_fallisce_anche_la_cpu_conserva_la_causa_per_la_diagnostica(self):
        from rapidocr_onnxruntime.utils.infer_engine import ONNXRuntimeError

        guasto = ONNXRuntimeError("traceback del motore")
        with patch.dict("os.environ", {"CATALOGATORE_OCR": "cpu"}), \
                patch("rapidocr_onnxruntime.RapidOCR", return_value=Mock(side_effect=guasto)) as motori:
            lettore = Riconoscitore([])
            with self.assertRaisesRegex(MotoreOCRNonDisponibile, "resta in coda") as errore:
                lettore.ocr("foto")
        self.assertIs(errore.exception.__cause__, guasto)
        motori.assert_called_once()
        self.assertFalse(motori.call_args.kwargs["rec_use_dml"])

    def test_il_titolo_coreano_conferma_la_stampa_e_salva_originale_e_traduzione(self):
        percorso = Path(self.enterContext(TemporaryDirectory()))
        inglese = {"id": 89631139, "name": "Blue-Eyes White Dragon"}
        carta = {"id": "drago", "passwords": ["89631139"], "externalIDs": {}, "text": {
            "en": {"name": inglese["name"]}, "ko": {"name": "푸른 눈의 백룡", "effect": "전설의 드래곤"},
            "it": {"name": "Drago Bianco Occhi Blu", "effect": "Un drago leggendario."},
        }}
        prodotto = {"name": {"en": "Legend of Blue Eyes", "ko": "푸른 눈의 백룡의 전설"},
                    "locales": {"kr": {"prefix": "LOB-K"}}, "contents": [
                        {"locales": ["kr"], "cards": [{"card": "drago", "suffix": "001", "rarity": "ultra"}]},
                    ]}
        cataloghi = [percorso / nome for nome in ("cardinfo.json", "cardinfo-ko.json")]
        for file, carte in zip(cataloghi, ([inglese], catalogo_coreano([inglese], [carta], [prodotto])), strict=True):
            file.write_text(json.dumps({"data": carte}, ensure_ascii=False), encoding="utf-8")
        lettore = Riconoscitore(cataloghi)
        modello = percorso / "coreano.onnx"
        modello.touch()
        punti_titolo = [(10, 23), (220, 23), (220, 47), (10, 47)]
        punti_set = [(110, 255), (230, 255), (230, 274), (110, 274)]
        lettore.ocr = Mock(return_value=([(punti_set, "LOB-K001", .98)], None))
        lettore.ocr_coreano = Mock(return_value=([(punti_titolo, "푸른 눈의 백룡", .99)], None))

        with patch("acquisizione.ocr.MODELLO_COREANO", modello):
            dati = lettore.riconosci([lettore.leggi_fotogramma(Image.new("RGB", (300, 400)), 60)])
        locale = CatalogoLocale(percorso / "catalogo.csv")
        locale.registra(dati | {"ID scansione": "000001"})
        riga = dict(zip(COLONNE, locale.leggi()[1]["000001"]))

        self.assertEqual((riga["Lingua"], riga["Codice set"], riga["Nome carta"], riga["Testo carta"]),
                         ("KR", "LOB-K001", "푸른 눈의 백룡", "전설의 드래곤"))
        self.assertEqual((riga["Nome catalogo IT"], riga["Testo catalogo IT"]),
                         ("Drago Bianco Occhi Blu", "Un drago leggendario."))
        lettore.ocr_coreano.assert_called_once()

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

    def test_edizione_limitata_nelle_lingue_tcg_e_con_errori_ocr(self):
        for testo in ("EDIZIONE LIMITATA", "Limited Edition", "ÉDITION LIMITÉE", "Limitierte Auflage",
                      "EDICIÓN LIMITADA", "EDIÇÃO LIMITADA", "00123456L1M1TED ED1T10N"):
            with self.subTest(testo=testo):
                dati = dati_stampati([(testo, .9456)], [("LIMITED EDITION", .72)])
                self.assertEqual(dati["Edizione"], "Edizione limitata")
                self.assertEqual(dati["Edizione OCR"], testo)
                self.assertEqual(dati["Confidenza edizione OCR"], .946)
                self.assertEqual(dati["Passcode"], "00123456" if testo.startswith("00123456") else "")
        for testo, score in (("Unlimited Edition", .99), ("Scegli una carta edizione limitata", .99),
                             ("LIMITED EDITION", .72)):
            with self.subTest(testo=testo):
                self.assertEqual(dati_stampati([], [(testo, score)])["Edizione"], "")

    def test_senza_abbinamento_conserva_lettura_dal_fotogramma_intero(self):
        lettore = Riconoscitore([])
        lettore.nomi, lettore.stampe, lettore.carte = {}, {}, {}
        punti = [(10, 1450), (140, 1450), (140, 1460), (10, 1460)]
        lettore.ocr = Mock(return_value=([(punti, "01234567 1° Edizione", .92)], None))
        foto = Image.new("RGB", (1920, 1080))
        letture = [lettore.leggi_fotogramma(foto, angolo) for angolo in (40, 60)]
        with self.assertRaises(OCRDaVerificare) as errore:
            lettore.riconosci(letture)
        self.assertEqual([lettura["angolo"] for lettura in letture], [40, 60])
        self.assertTrue(all(c.args[0].shape == (1920, 1080, 3) for c in lettore.ocr.call_args_list))
        self.assertEqual(errore.exception.dati["Passcode"], "")
        self.assertEqual(errore.exception.dati["Passcode OCR"], "01234567")
        self.assertEqual(errore.exception.dati["Edizione"], "Prima edizione")

    def test_orienta_dalle_coordinate_anche_con_un_solo_indizio(self):
        lettore = Riconoscitore([])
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

        lettore.ocr = Mock(return_value=([(basso, "Kuriboh", .99), (alto, "12345678", .94)], None))
        lettura = lettore.leggi_fotogramma(foto, 60, orientata=True)
        self.assertEqual((lettura["rotazione"], lettura["titoli"]), (180, [("Kuriboh", .99)]))
        lettore.ocr.assert_called_once()

    def test_ocr_ridimensiona_il_fotogramma_e_conserva_le_coordinate(self):
        lettore = Riconoscitore([])
        lettore.nomi, lettore.stampe = {}, {}
        punti = [(10, 1670), (140, 1670), (140, 1690), (10, 1690)]
        punti_testo = [(10, 1270), (450, 1270), (450, 1290), (10, 1290)]
        descrizione = "Return one card they control to the hand."
        lettore.ocr = Mock(return_value=([(punti, "01234567", .92), (punti_testo, descrizione, .90)], None))

        lettura = lettore.leggi_fotogramma(Image.new("RGB", (1800, 3200)), 60)

        lettore.ocr.assert_called_once()
        self.assertEqual(lettore.ocr.call_args.args[0].shape, (2048, 1152, 3))
        self.assertEqual(lettura["fondo"], [("01234567", .92)])
        self.assertAlmostEqual(lettura["coordinate"][0][2], 1680 / 2048)
        self.assertIn((descrizione, .90), lettura["descrizione"])

    def test_rilettura_ruota_i_pixel_se_il_contrasto_rivela_il_fronte_capovolto(self):
        lettore = Riconoscitore([])
        lettore.leggi_fotogramma = Mock(side_effect=[{"rotazione": 180}, {"rotazione": 0}])
        foto = Image.new("RGB", (100, 150), "black")
        foto.paste("white", (0, 0, 100, 50))

        lettura = lettore.rileggi_fotogramma(foto, 60, 0)

        self.assertEqual(lettura["rotazione"], 180)
        prima, seconda = [c.args[0] for c in lettore.leggi_fotogramma.call_args_list]
        self.assertEqual(seconda.getpixel((0, 0)), prima.getpixel((99, 149)))
        self.assertNotEqual(seconda.getpixel((0, 0)), prima.getpixel((0, 0)))

    def test_rilettura_a_risoluzione_nativa_ritrova_il_set_nel_tassello_inferiore(self):
        lettore = Riconoscitore([])
        punti = [(920, 600), (1070, 600), (1070, 625), (920, 625)]
        lettore.ocr = Mock(side_effect=[(None, None), ([(punti, "ORCS-IT022", .99)], None)])

        lettura = lettore.rileggi_fotogramma(Image.new("RGB", (1800, 3200)), 60, 0)

        self.assertEqual([c.args[0].shape for c in lettore.ocr.call_args_list],
                         [(2048, 1800, 3), (1664, 1800, 3)])
        self.assertAlmostEqual(lettura["coordinate"][0][2], (1536 + 612.5) / 3200)

    def test_descrizione_bilingue_aiuta_a_identificare_senza_assegnare_la_stampa(self):
        inglese = ("When your opponent activates a monster effect,",
                   "return one card they control to the hand.")
        italiano = ("Quando il tuo avversario attiva un effetto,",
                    "fai ritornare una carta che controlla nella mano.")
        carta = {"id": 12345678, "name": "Kuriboh", "desc": " ".join(inglese),
                 "card_sets": [{"set_code": "PROVA-EN001", "set_name": "Prova", "set_rarity": "Comune"},
                               {"set_code": "PROVA-IT001", "set_name": "Prova", "set_rarity": "Comune"}]}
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
                lingua, nome = ("IT", "Kuriboh IT") if frammenti == italiano else ("EN", "Kuriboh")
                self.assertEqual((dati["Lingua"], dati["Nome carta"], dati["Testo carta"]),
                                 (lingua, nome, " ".join(frammenti)))
                self.assertEqual(dati["Fonte riconoscimento"], "OCR + descrizione")
                self.assertEqual([dati[campo] for campo in ("Codice set", "Set", "Rarità")], [""] * 3)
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
        lettore = Riconoscitore([])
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
        lettore = Riconoscitore([])
        lettore.nomi = {"KURIBOH": {12345678}, "MAGONERO": {87654321}}
        lettore.stampe, lettore.carte = {}, {}
        letture = [{"angolo": angolo, "righe": [(nome, score)], "titoli": [(nome, score)], "fondo": []}
                   for angolo, nome, score in ((40, "Kuriboh", .92), (60, "Mago Nero", .89))]
        with self.assertRaisesRegex(OCRDaVerificare, "confidenze troppo vicine"):
            lettore.riconosci(letture)

    def test_tre_angoli_completano_passcode_nome_e_codice_set_con_letture_parziali(self):
        lettore = Riconoscitore([])
        lettore.italiano, lettore.inglese = {}, {}
        lettore.nomi = {"KURIBOH": {12345678}, "MAGONERO": {87654321}}
        lettore.carte = {12345678: {"name": "Kuriboh"}, 87654321: {"name": "Mago Nero"}}
        lettore.stampe = {"PROVAEN001": [(12345678, {"set_code": "PROVA-EN001"})],
                         "PROVAIT001": [(12345678, {"set_code": "PROVA-IT001"})]}
        prima = {"angolo": 40, "righe": [("12345678", .94)], "titoli": [], "fondo": [("12345678", .94)]}
        seconda = {"angolo": 60, "righe": [("Mago Nero", .89)], "titoli": [("Mago Nero", .89)], "fondo": []}
        terza = {"angolo": 80, "righe": [("PROVA-EN001", .90), ("12345678", .79)],
                 "titoli": [], "fondo": [("12345678", .79)]}

        self.assertEqual(lettore.riconosci([prima])["Codice set"], "")
        with self.assertRaises(OCRDaVerificare) as errore:
            lettore.riconosci([prima, seconda])
        self.assertEqual(errore.exception.dati["Passcode"], "")
        self.assertEqual(errore.exception.dati["Passcode OCR"], "12345678")
        dati = lettore.riconosci([prima, seconda, terza])
        self.assertEqual((dati["Nome carta"], dati["Codice set"], dati["Passcode"]),
                         ("Kuriboh", "PROVA-EN001", "12345678"))
        self.assertEqual(dati["Confidenza passcode OCR"], .94)

    def test_il_titolo_della_foto_archiviata_esclude_la_carta_letta_da_altri_angoli(self):
        lettore = Riconoscitore([])
        lettore.italiano, lettore.inglese = {}, {}
        lettore.nomi = {"BLUEEYESTWINBURSTDRAGON": {2129638}, "MAJESTICREDDRAGON": {67030233}}
        lettore.carte = {2129638: {"name": "Blue-Eyes Twin Burst Dragon"},
                         67030233: {"name": "Majestic Red Dragon"}}
        lettore.stampe = {"LC5DEN071": [(67030233, {"set_code": "LC5D-EN071"})]}
        titolo = [("Blue-Eyes Twin Burst Dragon", .98)]
        altro = [("67030233 1Edition", .97), ("LC5D-EN071", .96)]
        letture = [{"angolo": 40, "righe": altro, "titoli": [], "fondo": altro[:1]},
                   {"angolo": 60, "righe": titolo, "titoli": titolo, "fondo": []}]
        dati = lettore.riconosci(letture)
        self.assertEqual((dati["Nome carta"], dati["Codice set"], dati["Passcode"]),
                         ("Blue-Eyes Twin Burst Dragon", "", "02129638"))

    def test_stampa_simile_accetta_un_errore_ocr_senza_inventare_un_altra_stampa(self):
        lettore = Riconoscitore([])
        stampa = {"set_code": "DUNE-EN038"}
        self.assertEqual(lettore._stampa_probabile([stampa], [("DUNE-ENO38", .95)]), [stampa])
        self.assertEqual(lettore._stampa_probabile([stampa], [("DUNE-ENSP1", .99)]), [])

    def test_importa_e_riconosce_le_stampe_italiane_con_i_loro_codici(self):
        carta = {"id": 46986414, "name": "Dark Magician", "desc": "English text",
                 "card_sets": [{"set_code": "LOB-EN005"}]}
        tradotta = dict(carta, name="Mago Nero", desc="Testo italiano")
        carte = [{"id": "mago", "passwords": ["46986414"], "externalIDs": {"ygoprodeck": {"id": 46986420}},
                  "text": {"en": {"name": "Dark Magician"}, "it": {"name": "Mago Nero"}}}]
        set_ = {"name": {"en": "Legend of Blue Eyes White Dragon", "it": "La Leggenda del Drago Bianco Occhi Blu"},
                "locales": {"it": {"prefix": "LDD-I"}}, "contents": [
                    {"locales": ["en"], "cards": [{"card": "mago", "suffix": "005", "rarity": "ultra"}]},
                    {"locales": ["it"], "cards": [{"card": "mago", "suffix": "003", "rarity": "ultra"}]},
                ]}
        italiane, codici = integra_stampe([carta], [tradotta], carte, [set_])
        self.assertEqual(codici, 1)
        cartella = Path(self.enterContext(TemporaryDirectory()))
        percorsi = [cartella / nome for nome in ("cardinfo.json", "cardinfo-it.json")]
        for percorso, dati in zip(percorsi, ([carta], italiane)):
            percorso.write_text(json.dumps({"data": dati}), encoding="utf-8")
        lettore = Riconoscitore(percorsi)
        self.assertNotIn("LDDI005", lettore.stampe)
        for codice, lingua, nome, testo in (("LDD-I003", "IT", "Mago Nero", "Testo italiano"),
                                           ("LOB-EN005", "EN", "Dark Magician", "English text")):
            with self.subTest(codice=codice):
                lettura = {"righe": [(codice, .99)], "titoli": [], "fondo": []}
                with self.assertRaisesRegex(OCRDaVerificare, "richiede conferma") as errore:
                    lettore.riconosci([lettura])
                self.assertEqual(errore.exception.dati["Codice set OCR"], codice)
                dati = lettore.riconosci([dict(lettura, titoli=[(nome, .99)])])
                self.assertEqual((dati["Codice set"], dati["Lingua"], dati["Nome carta"], dati["Testo carta"]),
                                 (codice, lingua, nome, testo))
                opzioni = opzioni_completamento(lettore, {"Codice set": codice})
                self.assertEqual(opzioni["46986414", codice]["Nome carta"], nome)

        for nome, lingua, incompatibile in (("Mago Nero", "IT", "LOB-EN005"),
                                           ("Dark Magician", "EN", "LDD-I003")):
            with self.subTest(nome=nome):
                titoli = [(nome, .99)]
                righe = [*titoli, (incompatibile, .99)]
                dati = lettore.riconosci([{"righe": righe, "titoli": titoli, "fondo": []}])
                self.assertEqual((dati["Nome carta"], dati["Lingua"], dati["Codice set"], dati["Codice set OCR"]),
                                 (nome, lingua, "", incompatibile))
                opzioni = opzioni_completamento(lettore, dati | {"Codice univoco carta": "46986414"})
                self.assertNotIn(("46986414", incompatibile), opzioni)

    def test_il_testo_distingue_la_lingua_quando_il_titolo_coincide(self):
        cartella = Path(self.enterContext(TemporaryDirectory()))
        percorsi = [cartella / nome for nome in ("cardinfo.json", "cardinfo-it.json")]
        descrizioni = ("Destroy all monsters your opponent controls.",
                       "Distruggi tutti i mostri controllati dal tuo avversario.")
        for percorso, descrizione in zip(percorsi, descrizioni):
            percorso.write_text(json.dumps({"data": [{"id": 12580477, "name": "Raigeki", "desc": descrizione}]}),
                                encoding="utf-8")
        lettore = Riconoscitore(percorsi)
        titoli = [("Raigeki", .99)]
        self.enterContext(patch("catalogo.locale.RESET_IN_CORSO", cartella / "reset.json"))
        csv = CatalogoLocale(cartella / "catalogo.csv")
        for id_, (lingua, descrizione) in enumerate(zip(("EN", "IT"), descrizioni), start=1):
            with self.subTest(lingua=lingua):
                testo = [(descrizione, .98)] if lingua == "EN" else [
                    ("Distruggi tutti i mostri", .98), ("controllati dal tuo avversario.", .97)]
                dati = lettore.riconosci([{"righe": titoli + testo, "titoli": titoli, "fondo": [], "descrizione": testo}])
                csv.registra(dati | {"ID scansione": id_})
                salvata = dict(zip(COLONNE, csv.leggi()[1][f"{id_:06d}"]))
                self.assertEqual((salvata["Nome carta"], salvata["Lingua"], salvata["Testo carta"]),
                                 ("Raigeki", lingua, descrizione))
        dati = lettore.riconosci([{"righe": titoli, "titoli": titoli, "fondo": []}])
        self.assertEqual((dati["Nome carta"], dati["Lingua"], dati["Testo carta"]), ("Raigeki", "", ""))

    def test_la_stampa_unica_richiede_la_lettura_del_codice_completo(self):
        carta = {"id": 12345678, "name": "Kuriboh", "card_sets": [
            {"set_code": "PROVA-IT014", "set_rarity": "Comune"},
            {"set_code": "PROVA-IT014", "set_rarity": "Rara"},
        ]}
        cartella = Path(self.enterContext(TemporaryDirectory()))
        inglese, italiano = (cartella / nome for nome in ("cardinfo.json", "cardinfo-it.json"))
        inglese.write_text(json.dumps({"data": [carta]}), encoding="utf-8")
        italiano.write_text(json.dumps({"data": [dict(carta, card_sets=[{"set_code": "PROVA-EN114"}])]}),
                            encoding="utf-8")
        lettore = Riconoscitore([inglese])

        def riconosci(righe):
            return lettore.riconosci([{"righe": righe, "titoli": [("Kuriboh", .99)], "fondo": [("12345678", .99)]}])

        for righe in ([], [("PROVA", .99)], [("PROVA-IT01", .99)], [("PROVA-EN014", .99)],
                      [("PROVA-IT019", .99)], [("PROVA-IT014", .99), ("PROVA-IT099", .98)]):
            with self.subTest(righe=righe):
                self.assertEqual(riconosci(righe)["Codice set"], "")

        for codice in ("PROVA-IT014", "PROVA-ITO14", "PR0VA-II014"):
            with self.subTest(codice=codice):
                dati = riconosci([(codice, .94)])
                self.assertEqual((dati["Codice set"], dati["Codice set OCR"]), ("PROVA-IT014", codice))
                self.assertEqual((dati["Rarità"], dati["Rarità possibili"]), ("", "Comune, Rara"))
        self.assertEqual(riconosci([("PROVA-IT014", .96), ("PROVA-II014", .93)])["Codice set"], "PROVA-IT014")

        lettore = Riconoscitore([inglese, italiano])
        self.assertEqual(riconosci([("PROVA-IT01", .94)])["Codice set"], "")

    def test_il_codice_sopra_la_meta_della_foto_non_conferma_una_stampa(self):
        lettore = Riconoscitore([])
        lettore.nomi["KURIBOH"] = {12345678}
        lettore.carte[12345678] = {"name": "Kuriboh"}
        lettore.stampe["PROVAEN001"] = [(12345678, {"set_code": "PROVA-EN001"})]
        lettura = {"angolo": 60, "righe": [("PROVA-EN001", .99)], "titoli": [("Kuriboh", .99)], "fondo": []}
        for y, atteso in ((.22, ""), (.65, "PROVA-EN001"), (.91, "PROVA-EN001")):
            with self.subTest(y=y):
                dati = lettore.riconosci([dict(lettura, coordinate=[("PROVA-EN001", .6, y)])])
                self.assertEqual(dati["Codice set"], atteso)

    def test_set_unico_della_carta_identificata_conserva_il_codice_ocr_estraneo(self):
        lettore = Riconoscitore([])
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
        originale = jpeg(foto)
        scatti = [b"device", b"", b"Status: ok", b"JPEG incompleto", b"Status: ok", jpeg(buia),
                  b"Status: ok", originale]
        segnala = Mock()
        with patch.object(android, "which", return_value="adb"), patch.object(android, "_adb", side_effect=scatti):
            catturata = android.fotografa(Mock(), segnala)
        self.assertEqual(catturata.size, foto.size)
        self.assertEqual(catturata.info["jpeg_originale"], originale)
        self.assertEqual(segnala.call_count, 2)
