import json
from functools import partial
from io import BytesIO
from itertools import count
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import ExifTags, Image

import elabora_scansioni as elabora
from acquisizione import elaborazione
from acquisizione.ocr import Riconoscitore
from archivio.foto import salva_foto
from archivio.stato import lavori_ocr, salva_lavoro, scrivi_json
from catalogo import locale
from catalogo.schema import CAMPI_RICONOSCIMENTO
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
            patch.object(elabora, "registra_evento"), \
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
        self.enterContext(patch.object(elabora, "registra_evento"))
        self.enterContext(patch.object(elaborazione, "is_retro_tcg", return_value=False))
        self.riconoscitore = Mock()
        self.riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo: {"angolo": angolo}
        self.riconoscitore.rileggi_fotogramma.return_value = {"angolo": 60}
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

    def test_archivia_il_jpeg_a_60_in_verticale_anche_senza_indizi_e_legge_tre_fotogrammi(self):
        lavoro = self.accoda()
        dati, angolo = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, None)

        self.assertEqual(angolo, 60)
        self.assertEqual(dati["Data e ora"], "2026-12-03T22:00:00+01:00")
        foto, = (self.foto / "BOX01").glob("*.jpg")
        self.assertEqual(foto.name, "BOX01_000001.jpg")
        self.assertEqual(foto.name, dati["File foto"])
        with Image.open(foto) as jpeg:
            self.assertEqual(jpeg.size, (60, 100))
        chiamate = self.riconoscitore.leggi_fotogramma.call_args_list
        self.assertEqual([(c.args[1], c.args[0].size) for c in chiamate],
                         [(40, (40, 100)), (60, (100, 60)), (80, (80, 100))])
        self.riconoscitore.riconosci.assert_called_once_with([{"angolo": angolo} for angolo in (40, 60, 80)])
        self.assertEqual(lavori_ocr(self.pendente), [])
        self.assertFalse(lavoro.with_suffix(".json").exists())

    def test_il_jpeg_flash_arriva_all_ocr_con_lo_stesso_ritaglio_della_foto_normale(self):
        self.fotogrammi = {40: self.fotogrammi[40], 60: self.fotogrammi[60],
                          "60-flash": self.fotogrammi[80], 80: self.fotogrammi[80]}
        lavoro = self.accoda()
        elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, (.25, .25, .75, .75), None)

        chiamate = self.riconoscitore.leggi_fotogramma.call_args_list
        self.assertEqual([(c.args[1], c.args[0].size) for c in chiamate],
                         [(40, (40, 100)), (60, (50, 30)), ("60-flash", (40, 50)), (80, (80, 100))])
        letture, = self.riconoscitore.riconosci.call_args.args
        self.assertEqual([lettura["angolo"] for lettura in letture], [40, 60, "60-flash", 80])
        self.assertEqual(letture[2]["zona"], "ritaglio fisso")

    def test_il_ridimensionamento_ocr_non_riduce_il_jpeg_archiviato(self):
        foto = Image.new("RGB", (4000, 3000), "blue")
        foto.paste("red", (0, 0, 2000, 1500))
        with BytesIO() as file:
            foto.save(file, "JPEG")
            jpeg = file.getvalue()
        self.fotogrammi = {60: jpeg}
        lettore = Riconoscitore([])
        lettore.ocr = Mock(return_value=(None, None))
        lettore.riconosci = self.riconoscitore.riconosci
        with patch.object(elaborazione, "rotazione_riferimenti", return_value=90):
            dati, _ = elabora.elabora_scansione(self.accoda(), lettore, self.csv, (.1, .1, .9, .9), None)

        lettore.ocr.assert_called_once()
        self.assertEqual(lettore.ocr.call_args.args[0].shape, (2048, 1536, 3))
        salvato = self.foto / "BOX01" / dati["File foto"]
        with Image.open(BytesIO(jpeg)) as originale, BytesIO() as atteso:
            ritaglio = originale.crop((400, 300, 3600, 2700)).transpose(Image.Transpose.ROTATE_90)
            ritaglio.save(atteso, "JPEG", quality=95)
            self.assertEqual(salvato.read_bytes(), atteso.getvalue())

    def test_ripresa_di_un_lavoro_precedente_conserva_il_jpeg_e_la_riga_esistenti(self):
        lavoro = self.accoda()
        nome = "BOX01_20261203-220000_PROVA-IT001_000001.jpg"
        jpeg = self.foto / "BOX01" / nome
        jpeg.parent.mkdir(parents=True)
        jpeg.write_bytes(self.fotogrammi[60])
        dati = {"ID scansione": "000001", "Scatola": "BOX01", "Codice set": "PROVA-IT001"}
        self.csv.registra(dati | {"File foto": nome})
        scrivi_json(lavoro.with_suffix(".json"),
                    {"riga": dati, "codice": "PROVA-IT001", "avvisa": False, "motivo": ""})

        riga, _ = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, None)

        self.assertEqual(riga["File foto"], nome)
        self.assertEqual(list(jpeg.parent.glob("*.jpg")), [jpeg])
        self.riconoscitore.riconosci.assert_not_called()
        self.assertFalse(lavoro.exists())

    def test_il_retro_e_catalogato_subito_con_i_campi_della_carta_vuoti(self):
        lavoro = self.accoda()
        avvisa = Mock()
        with patch.object(elaborazione, "is_retro_tcg", return_value=True):
            dati, _ = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, avvisa)

        intestazioni, righe = self.csv.leggi()
        riga = dict(zip(intestazioni, righe["000001"]))
        self.assertEqual([riga[campo] for campo in CAMPI_RICONOSCIMENTO], ["", "", ""])
        self.assertEqual(riga["Esito riconoscimento"], "Carta capovolta")
        self.assertTrue((self.foto / "BOX01" / riga["File foto"]).is_file())
        self.assertFalse(lavoro.exists())
        self.riconoscitore.riconosci.assert_not_called()
        nome, motivo = avvisa.call_args.args
        self.assertEqual(nome, dati["File foto"])
        self.assertIn("60° · si vede il retro della carta", motivo)

    def test_due_carte_nella_foto_lasciano_una_bozza_anche_con_ocr_completo(self):
        avvisa = Mock()
        lavoro = salva_lavoro(self.pendente, {
            "id": "000001", "data": "2026-12-03T22:00:00", "scatola": "BOX01",
            "durata": 1, "destinazione": "locale", "revisione_telegram": True,
        }, self.fotogrammi)
        bozza = self.cartella / "BOX01_000001.jpg.bozza"
        self.riconoscitore.riconosci.side_effect = None
        self.riconoscitore.riconosci.return_value = {
            "Nome carta": "Kuriboh", "Codice set": "PROVA-IT001", "Passcode": "01234567", "Nome OCR": "Kuriboh",
        }
        with patch.object(elabora, "analizza_foto_60", return_value=[elabora.PIU_CARTE]), \
                patch.object(elabora, "bozza_foto", return_value=bozza):
            dati, _ = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, avvisa)
        self.assertEqual(self.csv.leggi()[1], {})
        self.assertFalse(any(dati.get(campo) for campo in CAMPI_RICONOSCIMENTO))
        self.assertEqual(dati["Nome OCR"], "Kuriboh")
        self.assertTrue(bozza.is_file())
        self.assertTrue(bozza.with_suffix(".jpeg").is_file())
        avvisa.assert_called_once_with(dati["File foto"], f"Problemi nella foto\n60° · {elabora.PIU_CARTE}")

    def test_il_solo_recupero_ir_non_accoda_una_foto(self):
        dati = {"id": "000001", "data": "2026-12-03T22:00:00", "scatola": "BOX01", "durata": 1,
                "destinazione": "locale", "dopo_recupero": True}
        lavoro = salva_lavoro(self.pendente, dati, self.fotogrammi)
        avvisa = Mock()
        with patch.object(elabora, "analizza_foto_60", return_value=[]):
            elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, avvisa)
        avvisa.assert_not_called()

    def test_riprende_dopo_la_scrittura_csv_senza_ripetere_ocr_o_riga_locale(self):
        lavoro = self.accoda(id_foglio="foglio-1")
        registra = self.csv.registra

        def interrompi(dati, **opzioni):
            registra(dati, **opzioni)
            raise OSError("Processo interrotto dopo la scrittura")

        with patch.object(self.csv, "registra", side_effect=interrompi), \
                patch.object(elabora, "analizza_foto_60", return_value=["titolo non confermato nella foto a 60°"]):
            with self.assertRaisesRegex(OSError, "dopo la scrittura"):
                elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, None, id_foglio="foglio-1")

        self.assertTrue(lavoro.exists())
        registro = lavoro.with_suffix(".json")
        self.assertEqual(json.loads(registro.read_bytes())["riga"]["Nome carta"], "Kuriboh")
        intestazioni, righe = self.csv.leggi()
        self.assertEqual(list(righe), ["000001"])

        avvisa = Mock()
        dati, _ = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, avvisa, id_foglio="foglio-1")

        self.assertEqual(dati["ID scansione"], "000001")
        self.assertEqual(self.csv.leggi(), (intestazioni, righe))
        self.assertEqual(self.riconoscitore.leggi_fotogramma.call_count, 3)
        self.riconoscitore.riconosci.assert_called_once()
        avvisa.assert_not_called()
        self.assertFalse(lavoro.exists())
        self.assertFalse(registro.exists())

    def test_il_csv_resta_intatto_se_la_copia_per_la_nuova_riga_si_interrompe(self):
        precedente = {"ID scansione": "000001", "Nome carta": "Kuriboh",
                      "Testo OCR": 'Riga "uno";\nriga due'}
        nuova = {"ID scansione": "000002", "Nome carta": "Drago Bianco"}
        self.csv.registra(precedente)
        originale = self.csv.percorso.read_bytes()

        def interrompi(origine, destinazione, *, length):
            destinazione.write(origine.read(80))
            raise OSError("Scrittura interrotta")

        with patch.object(locale, "copyfileobj", side_effect=interrompi):
            with self.assertRaisesRegex(OSError, "Scrittura interrotta"):
                self.csv.registra(nuova)

        self.assertEqual(self.csv.percorso.read_bytes(), originale)
        numero, riga = self.csv.registra(nuova)
        self.assertEqual(numero, 3)
        self.assertTrue(self.csv.percorso.read_bytes().startswith(originale))
        self.assertEqual(self.csv.leggi()[1]["000002"], riga)

    def test_il_worker_riprova_un_guasto_senza_accodare_lo_stesso_avviso(self):
        lavoro = self.accoda("000001")
        chiudi = Mock()
        chiudi.is_set.side_effect = [False, False, False, True]
        with patch.multiple(servizio, BLOCCO_OCR=self.cartella / "ocr.lock", PENDENTE=self.pendente,
                            RESET_IN_CORSO=self.cartella / "azzeramento.json", FILE_CATALOGO=self.csv.percorso), \
                patch.object(servizio, "Riconoscitore"), patch.object(servizio, "registra_errore") as avviso, \
                patch.object(servizio, "id_foglio_configurato", return_value="foglio-1"), \
                patch.object(servizio, "leggi_area", return_value=None), \
                patch.object(servizio, "monotonic", side_effect=count(step=20)), \
                patch.object(servizio, "elabora_scansione",
                             side_effect=[OSError("guasto"), OSError("guasto"), OSError("altro guasto")]) as elabora_lavoro:
            servizio.esegui_ocr(chiudi, Mock())
        self.assertEqual(elabora_lavoro.call_count, 3)
        self.assertEqual([chiamata.args for chiamata in avviso.call_args_list], [
            ("OCR scansione 000001", "OSError: guasto"), ("OCR scansione 000001", "OSError: altro guasto"),
        ])
        self.assertTrue(lavoro.is_file())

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
        casi = ((None, (30, 70)), (0, (30, 70)), (90, (30, 70)))
        for numero, (rotazione, dimensioni) in enumerate(casi, 1):
            with self.subTest(rotazione=rotazione):
                self.riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo: {
                    "angolo": angolo, "rotazione": rotazione if angolo == 60 else 90,
                }
                dati, _ = elabora.elabora_scansione(self.accoda(f"{numero:06d}"), self.riconoscitore, self.csv,
                                                   (.1, .2, .8, .7), None)
                with Image.open(self.foto / "BOX01" / dati["File foto"]) as jpeg:
                    self.assertEqual(jpeg.size, dimensioni)

    def test_il_jpeg_archiviato_usa_la_rotazione_da_ognuno_dei_quattro_scatti(self):
        angoli = (40, 60, "60-flash", 80)
        self.fotogrammi = dict.fromkeys(angoli, self.fotogrammi[60])
        for numero, sorgente in enumerate(angoli, 1):
            with self.subTest(sorgente=sorgente):
                self.riconoscitore.leggi_fotogramma.side_effect = lambda foto, angolo: {
                    "angolo": angolo, "rotazione": 90 if angolo == sorgente else None,
                }
                dati, _ = elabora.elabora_scansione(self.accoda(f"{numero:06d}"), self.riconoscitore, self.csv,
                                                   (.1, .2, .8, .7), None)
                with Image.open(self.foto / "BOX01" / dati["File foto"]) as jpeg:
                    self.assertEqual(jpeg.size, (30, 70))

    def test_l_ocr_corregge_un_fronte_capovolto_anche_con_riferimento_e_ritaglio(self):
        foto = Image.new("RGB", (800, 600), "gray")
        for alto, basso, colore in ((220, 267, "white"), (269, 313, "orange"),
                                    (315, 358, "orange"), (360, 400, "black")):
            foto.paste(colore, (39, alto, 78, basso))
        foto.paste("blue", (200, 200, 400, 400))
        with BytesIO() as file:
            foto.save(file, "JPEG")
            jpeg = file.getvalue()
        for rotazione, angolo_blu in ((None, (120, 310)), (270, (179, 89))):
            with Image.open(BytesIO(elabora.foto_archivio(jpeg, (.25, .25, .75, .75), rotazione))) as risultato:
                self.assertEqual(risultato.size, (300, 400))
                r, g, b = risultato.getpixel(angolo_blu)
                self.assertGreater(b, max(r, g) + 100)

    def test_riprova_la_segnalazione_senza_ripetere_ocr_o_catalogazione(self):
        exif = Image.Exif()
        exif[ExifTags.IFD.Exif] = {
            ExifTags.Base.DateTimeOriginal: "2026:12:03 21:00:12", ExifTags.Base.OffsetTimeOriginal: "+00:00",
        }
        with BytesIO() as file:
            Image.new("RGB", (60, 100)).save(file, "JPEG", exif=exif)
            self.fotogrammi[60] = file.getvalue()
        lavoro = self.accoda()
        self.riconoscitore.riconosci.side_effect = None
        self.riconoscitore.riconosci.return_value = {"Nome carta": "Kuriboh"}
        avvisa = Mock(side_effect=[PermissionError("Coda foto occupata"), None])
        with patch.object(self.csv, "registra", wraps=self.csv.registra) as registra, \
                patch.object(elabora, "analizza_foto_60", return_value=["foto sfocata"]) as qualita:
            with self.assertRaises(PermissionError):
                elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, avvisa)
            self.assertTrue(lavoro.is_file())
            dati, _ = elabora.elabora_scansione(lavoro, self.riconoscitore, self.csv, None, avvisa)
            registra.assert_called_once()
            qualita.assert_called_once()
        self.assertEqual(self.riconoscitore.riconosci.call_count, 2)
        self.assertEqual(avvisa.call_count, 2)
        self.assertEqual(avvisa.call_args.args[1], "Problemi nella foto\n60° · foto sfocata")
        self.assertEqual(dati["ID scansione"], "000001")
        self.assertEqual(dati["Data e ora"], "2026-12-03T22:00:12+01:00")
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
