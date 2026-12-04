import json
from functools import partial
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

import elabora_scansioni as elabora
from acquisizione import elaborazione
from archivio.foto import salva_foto
from archivio.stato import lavori_ocr, salva_lavoro, scrivi_json
from catalogo import locale
import servizio_ocr as servizio


def esegui_worker_di_prova(cartella, chiudi, svuota):
    riconoscitore = Mock()
    riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo: {"angolo": angolo}
    riconoscitore.riconosci.return_value = {"Nome carta": "Kuriboh", "Codice set": "PROVA-IT001", "Passcode": "01234567"}
    with patch.multiple(servizio, BLOCCO_OCR=cartella / "ocr.lock", PENDENTE=cartella / "scansione_pendente.json",
                        RESET_IN_CORSO=cartella / "azzeramento.json", FILE_CATALOGO=cartella / "catalogo.csv"), \
            patch.object(servizio, "Riconoscitore", return_value=riconoscitore), \
            patch.object(servizio, "registra_errore"), patch.object(elaborazione, "is_retro_tcg", return_value=False), \
            patch.object(locale, "RESET_IN_CORSO", cartella / "azzeramento.json"), \
            patch.object(elabora, "salva_foto", partial(salva_foto, cartella=cartella / "foto")):
        servizio.esegui_ocr(chiudi, svuota)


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
        return salva_lavoro(self.pendente, dati, self.fotogrammi)

    def test_archivia_solo_il_jpeg_a_60_orientato_e_passano_tre_fotogrammi_all_ocr(self):
        lavoro = self.accoda()
        dati, angolo = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, None)

        self.assertEqual(angolo, 60)
        foto, = (self.foto / "BOX01").glob("*.jpg")
        self.assertEqual(foto.name, dati["File foto"])
        with Image.open(foto) as jpeg:
            self.assertEqual(jpeg.size, (60, 100))
            self.assertEqual(jpeg.getpixel((20, 20)), (60, 60, 60))
        chiamate = self.riconoscitore.leggi_fotogramma.call_args_list
        self.assertEqual([(c.args[1], c.args[0].size) for c in chiamate],
                         [(40, (40, 100)), (60, (100, 60)), (80, (80, 100))])
        self.riconoscitore.riconosci.assert_called_once_with([{"angolo": angolo} for angolo in (40, 60, 80)])
        self.assertEqual(lavori_ocr(self.pendente), [])
        self.assertFalse(lavoro.with_suffix(".json").exists())

    def test_riprende_dopo_la_scrittura_csv_senza_ripetere_ocr_o_riga_locale(self):
        lavoro = self.accoda(id_foglio="foglio-1")
        registra = self.csv.registra

        def interrompi(dati, **opzioni):
            registra(dati, **opzioni)
            raise OSError("Processo interrotto dopo la scrittura")

        with patch.object(self.csv, "registra", side_effect=interrompi):
            with self.assertRaisesRegex(OSError, "dopo la scrittura"):
                elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, None, id_foglio="foglio-1")

        self.assertTrue(lavoro.exists())
        registro = lavoro.with_suffix(".json")
        self.assertEqual(json.loads(registro.read_bytes())["riga"]["Nome carta"], "Kuriboh")
        intestazioni, righe = self.csv.leggi()
        self.assertEqual(list(righe), ["000001"])

        dati, _ = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, None, id_foglio="foglio-1")

        self.assertEqual(dati["ID scansione"], "000001")
        self.assertEqual(self.csv.leggi(), (intestazioni, righe))
        self.assertEqual(self.riconoscitore.leggi_fotogramma.call_count, 3)
        self.riconoscitore.riconosci.assert_called_once()
        self.assertFalse(lavoro.exists())
        self.assertFalse(registro.exists())

    def test_processo_ocr_raccoglie_nuovi_zip_senza_scansione_e_non_si_blocca_su_un_guasto(self):
        bloccato = self.accoda("000003")
        scrivi_json(self.pendente, {"id": "000003"})
        guasto = bloccato.with_name("000001.zip")
        guasto.write_bytes(b"ZIP danneggiato")
        self.accoda("000002")
        contesto = get_context("spawn")
        chiudi, svuota = contesto.Event(), contesto.Event()
        processo = contesto.Process(target=esegui_worker_di_prova, args=(self.cartella, chiudi, svuota))
        processo.start()
        try:
            scadenza = monotonic() + 8
            while "000002" not in self.csv.leggi()[1] and monotonic() < scadenza:
                sleep(.05)
            self.assertEqual(list(self.csv.leggi()[1]), ["000002"])
            self.assertTrue(bloccato.exists())
            self.pendente.unlink()
            self.accoda("000004")
            svuota.set()
            processo.join(8)
            self.assertEqual(processo.exitcode, 0)
            self.assertEqual(list(self.csv.leggi()[1]), ["000002", "000003", "000004"])
            self.assertEqual(lavori_ocr(self.pendente), [guasto])
        finally:
            chiudi.set()
            processo.join(3)
            if processo.is_alive():
                processo.terminate()
                processo.join()
            processo.close()

    def test_crop_e_rotazione_ocr_di_fallback_del_jpeg(self):
        lavoro = self.accoda()
        self.riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo: {
            "angolo": angolo, "rotazione": 0 if angolo == 40 else None,
        }
        dati, _ = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, (.1, .2, .8, .7), None)
        with Image.open(self.foto / "BOX01" / dati["File foto"]) as jpeg:
            self.assertEqual(jpeg.size, (70, 30))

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
        bytes_originali = lavoro.read_bytes()
        for id_foglio in (None, "foglio-2"):
            with self.subTest(id_foglio=id_foglio):
                with self.assertRaisesRegex(ValueError, "appartiene a un altro catalogo"):
                    elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, None, id_foglio=id_foglio)

        self.assertEqual(lavoro.read_bytes(), bytes_originali)
        self.assertFalse(lavoro.with_suffix(".json").exists())
        self.assertFalse(self.foto.exists())
        self.assertFalse(self.csv.percorso.exists())
        self.riconoscitore.leggi_fotogramma.assert_not_called()
