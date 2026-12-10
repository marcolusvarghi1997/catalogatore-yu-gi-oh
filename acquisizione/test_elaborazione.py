from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from . import elaborazione
from .ocr import OCRDaVerificare
from .orientamento import rotazione_riferimenti, ruota_foto


class ElaborazioneTest(TestCase):
    def setUp(self):
        self.fotogrammi = {angolo: Image.new("RGB", (200, 300)) for angolo in (40, 60, 80)}
        self.area = (.25, .25, .75, .75)
        self.riconoscitore = Mock()
        self.riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo, **opzioni: {
            "angolo": angolo, "zona": "foto intera", "descrizione": [("Testo della carta", .95)],
        }
        self.riconoscitore.rileggi_fotogramma.return_value = {"angolo": 60, "zona": "contrasto"}
        self.dati = {"Nome carta": "Kuriboh", "Codice set": "PROVA-IT001", "Passcode": "01234567"}
        self.riconoscitore.riconosci.return_value = self.dati
        self.retro = self.enterContext(patch.object(elaborazione, "is_retro_tcg", return_value=False))

    def test_fronte_usa_insieme_i_tre_scatti_e_ritaglia_solo_quello_a_60(self):
        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)

        self.assertEqual((dati, motivo, retro), (self.dati, "", False))
        self.assertEqual([lettura["angolo"] for lettura in letture], [40, 60, 80])
        self.assertEqual([lettura["zona"] for lettura in letture], ["foto intera", "ritaglio fisso", "foto intera"])
        self.riconoscitore.riconosci.assert_called_once_with(letture)
        self.riconoscitore.rileggi_fotogramma.assert_not_called()
        foto_ocr = [c.args[0] for c in self.riconoscitore.leggi_fotogramma.call_args_list]
        self.assertIs(foto_ocr[0], self.fotogrammi[40])
        self.assertIs(foto_ocr[2], self.fotogrammi[80])
        self.assertEqual(foto_ocr[1].size, (100, 150))
        self.assertEqual(self.fotogrammi[60].size, (200, 300))

    def test_retro_visivo_salta_ocr(self):
        self.retro.side_effect = [False, True, True]

        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)

        self.assertEqual((letture, motivo, retro), ([], "", True))
        self.assertEqual(dati["Esito riconoscimento"], "Carta capovolta")
        self.riconoscitore.leggi_fotogramma.assert_not_called()
        self.riconoscitore.riconosci.assert_not_called()

    def test_un_solo_scatto_laterale_non_basta_per_riconoscere_il_retro(self):
        self.retro.side_effect = [False, False, True]
        dati, _, _, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)
        self.assertFalse(retro)
        self.assertEqual(dati, self.dati)
        self.riconoscitore.riconosci.assert_called_once()

    def test_orienta_dai_quattro_riferimenti_prima_del_riconoscimento(self):
        foto = Image.new("RGB", (800, 600), "gray")
        for alto, basso, colore in ((220, 267, "white"), (269, 313, "orange"),
                                    (315, 358, "orange"), (360, 400, "black")):
            foto.paste(colore, (26, alto + 18, 53, basso + 18))

        for gradi in (0, 90, 180, 270):
            with self.subTest(gradi=gradi):
                self.assertEqual(rotazione_riferimenti(ruota_foto(foto, gradi)), (90 - gradi) % 360)

        scatti = {40: foto, 60: ruota_foto(foto, 180), 80: ruota_foto(foto, 90)}
        _, letture, _, _ = elaborazione.riconosci_carta(self.riconoscitore, scatti, self.area)
        attese = [ruota_foto(foto, 90), ruota_foto(foto.crop((200, 150, 600, 450)), 90), ruota_foto(foto, 90)]
        self.assertEqual([c.args[0] for c in self.retro.call_args_list], [attese[1], attese[0], attese[2]])
        chiamate = self.riconoscitore.leggi_fotogramma.call_args_list
        self.assertEqual([c.args[0] for c in chiamate], attese)
        self.assertTrue(all(c.kwargs == {"orientata": True} for c in chiamate))
        self.assertEqual([(r["rotazione"], r["zona"]) for r in letture],
                         [(90, "foto intera"), (270, "ritaglio fisso"), (0, "foto intera")])
        foto.paste("black", (26, 333, 53, 376))
        self.assertIsNone(rotazione_riferimenti(foto))

    def test_la_rotazione_ocr_viene_riportata_ai_riferimenti_della_foto_a_60(self):
        letture = [
            {"angolo": 60, "rotazione": 270, "rotazione_riferimenti": 270, "orientamento_ocr": False},
            {"angolo": "60-flash", "rotazione": 270, "rotazione_riferimenti": 90, "orientamento_ocr": True},
        ]
        self.assertEqual(elaborazione.rotazione_condivisa(letture), 90)

    def test_la_rilettura_non_aggiunge_un_voto_alla_stessa_foto(self):
        letture = [{"angolo": angolo, "rotazione": rotazione}
                   for angolo, rotazione in ((40, 90), (80, 90), ("60-flash", 270), ("60-flash", 270))]
        self.assertEqual(elaborazione.rotazione_condivisa(letture), 90)

    def test_lo_scatto_archiviato_prevale_e_le_rotazioni_laterali_sono_ignorate(self):
        foto = Image.new("RGB", (300, 200))
        scatti = dict.fromkeys((40, 60, 80), foto)
        letture = [{"angolo": 40, "rotazione": 90}, {"angolo": 60, "rotazione": 270},
                   {"angolo": 80, "rotazione": 90}]
        self.assertEqual(elaborazione.rotazione_condivisa(letture, scatti), 270)
        letture[1]["rotazione"] = 180
        self.assertEqual(elaborazione.rotazione_condivisa(letture, scatti), 90)

    def test_ocr_incompleto_mantiene_il_ritaglio_e_segnala_i_dati_da_verificare(self):
        incompleti = {"Nome carta": "Mago Nero", "Passcode": "01234567", "Codice set OCR": "PR0VA-IT001"}
        self.riconoscitore.riconosci.return_value = incompleti

        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)

        self.assertEqual(dati, incompleti)
        self.assertEqual([lettura["angolo"] for lettura in letture], [40, 60, 80, 60])
        self.assertEqual([c.args[0].size for c in self.riconoscitore.leggi_fotogramma.call_args_list],
                         [(200, 300), (100, 150), (200, 300)])
        self.riconoscitore.riconosci.assert_called_with(letture)
        self.assertEqual(self.riconoscitore.rileggi_fotogramma.call_args.args[0].size, (100, 150))
        self.assertIn("Campi mancanti · Codice set", motivo)
        self.assertIn("Nome riconosciuto · Mago Nero", motivo)
        self.assertIn("Codice letto dalla fotocamera · PR0VA-IT001", motivo)
        self.assertFalse(retro)

    def test_ocr_da_verificare_senza_ritaglio_conserva_evidenza_errore_e_letture(self):
        incompleti = {"Passcode": "01234567"}
        self.riconoscitore.riconosci.side_effect = OCRDaVerificare("Riflesso", [], incompleti)

        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, None)

        self.assertEqual((dati, motivo, retro), (incompleti, "Campi mancanti · Nome carta, Codice set\nRiflesso", False))
        self.assertEqual(len(letture), 4)
        self.riconoscitore.riconosci.assert_called_with(letture)

    def test_rilettura_recupera_una_stampa_mancante(self):
        self.riconoscitore.riconosci.side_effect = [dict(self.dati, **{"Codice set": ""}), self.dati]
        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)
        self.assertEqual((dati, motivo, retro), (self.dati, "", False))
        self.assertEqual(len(letture), 4)

    def test_rilettura_conserva_edizione_anche_se_la_carta_resta_incompleta(self):
        prima = {"Nome carta": "Kuriboh", "Passcode": "01234567"}
        edizione = {"Edizione": "Edizione limitata", "Edizione OCR": "LIMITED EDITION", "Confidenza edizione OCR": .95}
        self.riconoscitore.riconosci.side_effect = [prima, prima | edizione]

        dati, _, motivo, _ = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)

        self.assertEqual(dati, prima | edizione)
        self.assertIn("Campi mancanti · Codice set", motivo)

    def test_rilettura_conferma_un_nome_diverso_anche_se_il_set_resta_mancante(self):
        prima = {"Nome carta": "Majestic Red Dragon", "Passcode": "67030233"}
        riletta = {"Nome carta": "Blue-Eyes Twin Burst Dragon", "Passcode": "02129638",
                   "Nome OCR": "BLUE-EYES TWIN BURST DRAGON"}
        self.riconoscitore.riconosci.side_effect = [prima, riletta]
        self.riconoscitore.rileggi_fotogramma.return_value["titoli"] = [(riletta["Nome OCR"], .98)]

        dati, _, motivo, _ = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)

        self.assertEqual(dati, riletta)
        self.assertIn("Nome riconosciuto · Blue-Eyes Twin Burst Dragon", motivo)
