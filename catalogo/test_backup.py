import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import BadZipFile, ZipFile

from archivio.foto import MOTIVO_FOTO_RECUPERO
from archivio.stato import BLOCCO_SCANNER, blocco_esclusivo
from catalogo.backup import crea_backup, ripristina_backup


class TestBackup(unittest.TestCase):
    def setUp(self):
        temporanea = TemporaryDirectory()
        self.addCleanup(temporanea.cleanup)
        self.radice = Path(temporanea.name)
        self.dati = self.radice / "dati"
        self.cartella_backup = self.radice / "backup"
        self.ripristino = self.radice / "ripristino"
        self.dati.mkdir()

    @unittest.skipUnless(os.name == "nt", "Usa i lock del catalogatore Windows")
    def test_backup_e_ripristino_della_collezione(self):
        collezione = {
            "catalogo_locale.csv": b"ID scansione;File foto\n000001;ABCDE_000001.jpg\n",
            "progressivo_scansioni.json": b"4",
            "azzeramenti_scatole.json": b'{"ABCDE": 0}',
            "foto/ABCDE/ABCDE_000001.jpg": b"jpeg collezione",
            "telegram_foto/ABCDE_000002.jpg.jpeg": b"jpeg della bozza",
            "telegram_foto/ABCDE_000002.jpg.bozza": b"{}",
            "telegram_foto/ABCDE_20261206-100000_RETRO_000005.jpg.inviata": MOTIVO_FOTO_RECUPERO.encode("utf-8"),
            "scansione_pendente.json": b'{"id": "000004"}',
            "scansione_pendente.000003.json": b"{}",
            "ocr_pendente/000004.zip": b"archivio OCR",
            "ocr_pendente/000004.json": b"checkpoint OCR",
        }
        esclusi = ("telegram-token.txt", "catalogatore.log", "extra.csv", "telegram_foto/ABCDE_000002.jpg.inviata")
        for nome, contenuto in collezione.items():
            file = self.dati / nome
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(contenuto)
        for nome in esclusi:
            (self.dati / nome).write_bytes(b"dati di servizio")

        archivio = crea_backup(self.cartella_backup, dati=self.dati)
        self.assertEqual(archivio.parent, self.cartella_backup)
        self.assertEqual(ripristina_backup(archivio, self.ripristino, dati=self.dati), self.ripristino)
        self.assertEqual(
            {file.relative_to(self.ripristino).as_posix(): file.read_bytes()
             for file in self.ripristino.rglob("*") if file.is_file()},
            collezione,
        )
        with self.assertRaises(FileExistsError):
            ripristina_backup(archivio, self.ripristino, dati=self.dati)
        with self.assertRaises(ValueError):
            ripristina_backup(archivio, self.dati / "nuova", dati=self.dati)

    @unittest.skipUnless(os.name == "nt", "Usa i lock del catalogatore Windows")
    def test_backup_con_scanner_occupato(self):
        with blocco_esclusivo(self.dati / BLOCCO_SCANNER.name) as attivo:
            self.assertTrue(attivo)
            with self.assertRaisesRegex(OSError, "Ferma lo scanner"):
                crea_backup(self.cartella_backup, dati=self.dati)
        self.assertEqual(list(self.cartella_backup.iterdir()), [])

    def test_ripristino_rifiuta_voci_estranee_e_duplicate(self):
        for nomi in (("catalogo_locale.csv", "../fuori.csv"), ("foto/ABCDE/CARTA.JPG", "foto/ABCDE/carta.jpg"),
                     ("telegram-token.txt",), ("foto/ABCDE/NUL.jpg",)):
            with self.subTest(nomi=nomi):
                archivio = self.radice / "dati.zip"
                with ZipFile(archivio, "w") as file:
                    for nome in nomi:
                        file.writestr(nome, b"dati")
                with self.assertRaises(BadZipFile):
                    ripristina_backup(archivio, self.ripristino, dati=self.dati)
                self.assertFalse(self.ripristino.exists())

    def test_un_archivio_danneggiato_non_pubblica_il_ripristino(self):
        archivio = self.radice / "dati.zip"
        with ZipFile(archivio, "w") as file:
            file.writestr("catalogo_locale.csv", b"CSV-INTEGRO")
            file.writestr("progressivo_scansioni.json", b"CRC-INTEGRO")
        archivio.write_bytes(archivio.read_bytes().replace(b"CRC-INTEGRO", b"CRC-ALTERAT"))
        with self.assertRaises(BadZipFile):
            ripristina_backup(archivio, self.ripristino, dati=self.dati)
        self.assertFalse(self.ripristino.exists())
        self.assertEqual(set(self.radice.iterdir()), {archivio, self.dati})
