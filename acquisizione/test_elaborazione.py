from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

from . import elaborazione
from .ocr import OCRDaVerificare


class ElaborazioneTest(TestCase):
    def setUp(self):
        self.fotogrammi = {angolo: Image.new("RGB", (200, 300)) for angolo in (40, 60, 80)}
        self.area = (.25, .25, .75, .75)
        self.riconoscitore = Mock()
        self.riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo: {
            "angolo": angolo, "zona": "foto intera", "descrizione": [("Testo della carta", .95)],
        }
        self.dati = {"Nome carta": "Kuriboh", "Codice set": "PROVA-IT001", "Passcode": "01234567"}
        self.riconoscitore.riconosci.return_value = self.dati
        self.retro = self.enterContext(patch.object(elaborazione, "is_retro_tcg", return_value=False))

    def test_fronte_usa_insieme_i_tre_scatti_e_ritaglia_solo_quello_a_60(self):
        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)

        self.assertEqual((dati, motivo, retro), (self.dati, "", False))
        self.assertEqual([lettura["angolo"] for lettura in letture], [40, 60, 80])
        self.assertEqual([lettura["zona"] for lettura in letture], ["foto intera", "ritaglio fisso", "foto intera"])
        self.riconoscitore.riconosci.assert_called_once_with(letture)
        foto_ocr = [c.args[0] for c in self.riconoscitore.leggi_fotogramma.call_args_list]
        self.assertIs(foto_ocr[0], self.fotogrammi[40])
        self.assertIs(foto_ocr[2], self.fotogrammi[80])
        self.assertEqual(foto_ocr[1].size, (100, 150))
        self.assertEqual(self.fotogrammi[60].size, (200, 300))

    def test_retro_visivo_salta_ocr(self):
        self.retro.side_effect = [False, False, True]

        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)

        self.assertEqual((letture, motivo, retro), ([], "", True))
        self.assertEqual(dati["Esito riconoscimento"], "Carta capovolta")
        self.riconoscitore.leggi_fotogramma.assert_not_called()
        self.riconoscitore.riconosci.assert_not_called()

    def test_fallback_usa_lo_scatto_intero_a_60_e_completa_i_dati(self):
        incompleti = dict(self.dati, **{"Codice set": ""})
        self.riconoscitore.riconosci.side_effect = [incompleti, self.dati]

        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)

        self.assertEqual((dati, motivo, retro), (self.dati, "", False))
        self.riconoscitore.leggi_fotogramma.assert_called_with(self.fotogrammi[60], 60)
        self.assertEqual([c.args[0] for c in self.riconoscitore.riconosci.call_args_list], [letture[:3], letture])

    def test_fallback_in_conflitto_conserva_i_dati_e_il_motivo_di_verifica(self):
        incompleti = {"Nome carta": "Mago Nero", "Passcode": "01234567", "Codice set OCR": "PR0VA-IT001"}
        self.riconoscitore.riconosci.side_effect = [incompleti, self.dati]

        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, self.area)

        self.assertEqual(dati, incompleti)
        self.assertEqual(len(letture), 4)
        self.assertIn("Campi mancanti · Codice set", motivo)
        self.assertIn("Nome riconosciuto · Mago Nero", motivo)
        self.assertIn("Codice letto dalla fotocamera · PR0VA-IT001", motivo)
        self.assertFalse(retro)

    def test_ocr_da_verificare_senza_ritaglio_conserva_evidenza_errore_e_letture(self):
        incompleti = {"Passcode": "01234567"}
        self.riconoscitore.riconosci.side_effect = OCRDaVerificare("Riflesso", [], incompleti)

        dati, letture, motivo, retro = elaborazione.riconosci_carta(self.riconoscitore, self.fotogrammi, None)

        self.assertEqual((dati, motivo, retro), (incompleti, "Campi mancanti · Nome carta, Codice set\nRiflesso", False))
        self.assertEqual(len(letture), 3)
        self.riconoscitore.riconosci.assert_called_once_with(letture)
