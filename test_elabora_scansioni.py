import json
from functools import partial
from io import BytesIO
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

import elabora_scansioni as elabora
from acquisizione import elaborazione
from archivio.foto import salva_foto
from archivio.stato import lavori_ocr
from catalogo import locale
from catalogo.schema import COLONNE
from catalogo.sincronizzazione import CatalogoSincronizzato


class ElaboraScansioniTest(TestCase):
    def setUp(self):
        self.cartella = Path(self.enterContext(TemporaryDirectory()))
        self.pendente = self.cartella / "scansione_pendente.json"
        self.foto = self.cartella / "foto"
        self.csv = locale.CatalogoLocale(self.cartella / "catalogo.csv")
        self.enterContext(patch.object(locale, "RESET_IN_CORSO", self.cartella / "azzeramento.json"))
        self.enterContext(patch.object(elabora, "salva_foto", partial(salva_foto, cartella=self.foto)))
        self.enterContext(patch.object(elaborazione, "is_retro_tcg", return_value=False))
        self.riconoscitore = Mock()
        self.riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo: {"angolo": angolo}
        self.riconoscitore.riconosci.side_effect = lambda letture: {
            "Nome carta": "Kuriboh", "Codice set": "PROVA-IT001", "Passcode": "01234567",
        }
        self.fotogrammi = {}
        for angolo in (40, 60, 80):
            immagine = Image.new("RGB", (angolo, 100), (angolo, angolo, angolo))
            exif = Image.Exif()
            if angolo == 60:
                exif[274] = 6
            with BytesIO() as buffer:
                immagine.save(buffer, "JPEG", quality=87, exif=exif)
                self.fotogrammi[angolo] = buffer.getvalue()

    def accoda(self, identificativo="000001", *, id_foglio=None):
        dati = {"id": identificativo, "data": "2026-12-03T22:00:00", "scatola": "BOX01", "angolo_foto": 60,
                "durata": 1.25, "destinazione": "locale" if id_foglio is None else "google", "id_foglio": id_foglio}
        return elabora.salva_lavoro(self.pendente, dati, self.fotogrammi)

    def test_archivia_il_jpeg_originale_e_passano_tre_fotogrammi_all_ocr(self):
        lavoro = self.accoda()
        dati, angolo = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, None)

        self.assertEqual(angolo, 60)
        self.assertEqual((self.foto / "BOX01" / dati["File foto"]).read_bytes(), self.fotogrammi[60])
        chiamate = self.riconoscitore.leggi_fotogramma.call_args_list
        self.assertEqual([(c.args[1], c.args[0].size) for c in chiamate],
                         [(40, (40, 100)), (60, (100, 60)), (80, (80, 100))])
        self.riconoscitore.riconosci.assert_called_once_with([{"angolo": angolo} for angolo in (40, 60, 80)])
        self.assertEqual(lavori_ocr(self.pendente), [])
        self.assertFalse(lavoro.with_suffix(".json").exists())

    def test_riprende_dopo_la_scrittura_csv_senza_ripetere_ocr_o_riga_locale(self):
        lavoro = self.accoda(id_foglio="foglio-1")
        google = Mock(id_foglio="foglio-1")
        google.registra.side_effect = OSError("Google Sheets non raggiungibile")
        google.leggi.return_value = COLONNE, {}
        foglio = CatalogoSincronizzato(self.csv, google)
        with self.assertRaisesRegex(OSError, "Google Sheets non raggiungibile"):
            elabora.elabora_scansione(lavoro, self.riconoscitore, foglio, None, None)

        self.assertTrue(lavoro.exists())
        registro = lavoro.with_suffix(".json")
        self.assertEqual(json.loads(registro.read_bytes())["riga"]["Nome carta"], "Kuriboh")
        intestazioni, righe = self.csv.leggi()
        self.assertEqual(list(righe), ["000001"])

        dati, _ = elabora.elabora_scansione(lavoro, self.riconoscitore, foglio, None, None)

        self.assertEqual(dati["ID scansione"], "000001")
        self.assertEqual(self.csv.leggi(), (intestazioni, righe))
        google.registra.assert_called_once()
        google.scrivi.assert_called_once_with(2, [righe["000001"]])
        self.assertEqual(self.riconoscitore.leggi_fotogramma.call_count, 3)
        self.riconoscitore.riconosci.assert_called_once()
        self.assertFalse(lavoro.exists())
        self.assertFalse(registro.exists())

    def test_coda_riprende_i_lavori_in_ordine_di_id_e_li_restituisce_in_fifo(self):
        for identificativo in ("000003", "000001", "000002"):
            self.accoda(identificativo)
        coda, risultati = Queue(), Queue()
        for lavoro in lavori_ocr(self.pendente):
            coda.put(lavoro)
        coda.put(None)

        elabora.elabora_coda(coda, risultati, self.riconoscitore, self.csv, None, None)

        attesi = ["000001", "000002", "000003"]
        self.assertEqual([risultati.get_nowait()[0]["ID scansione"] for _ in attesi], attesi)
        self.assertEqual(list(self.csv.leggi()[1]), attesi)
        self.assertTrue(risultati.empty())
        self.assertEqual(lavori_ocr(self.pendente), [])

    def test_riprova_la_segnalazione_senza_ripetere_ocr_o_catalogazione(self):
        lavoro = self.accoda()
        self.riconoscitore.riconosci.side_effect = None
        self.riconoscitore.riconosci.return_value = {"Nome carta": "Kuriboh"}
        avvisa = Mock(side_effect=[PermissionError("Coda foto occupata"), None])
        with patch.object(self.csv, "registra", wraps=self.csv.registra) as registra:
            with self.assertRaises(PermissionError):
                elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, avvisa)
            self.assertTrue(lavoro.is_file())
            dati, _ = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, avvisa)
            registra.assert_called_once()
        self.riconoscitore.riconosci.assert_called_once()
        self.assertEqual(avvisa.call_count, 2)
        self.assertEqual(dati["ID scansione"], "000001")
        self.assertFalse(lavoro.exists())

    def test_rifiuta_una_destinazione_diversa_e_conserva_il_lavoro(self):
        lavoro = self.accoda(id_foglio="foglio-1")
        google = Mock(id_foglio="foglio-2")
        bytes_originali = lavoro.read_bytes()
        for foglio in (self.csv, CatalogoSincronizzato(self.csv, google)):
            with self.subTest(foglio=type(foglio).__name__):
                with self.assertRaisesRegex(ValueError, "appartiene a un altro catalogo"):
                    elabora.elabora_scansione(lavoro, self.riconoscitore, foglio, None, None)

        self.assertEqual(lavoro.read_bytes(), bytes_originali)
        self.assertFalse(lavoro.with_suffix(".json").exists())
        self.assertFalse(self.foto.exists())
        self.assertFalse(self.csv.percorso.exists())
        self.riconoscitore.leggi_fotogramma.assert_not_called()
        self.assertEqual(google.mock_calls, [])
