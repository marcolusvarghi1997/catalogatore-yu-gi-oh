from concurrent.futures import ThreadPoolExecutor
import csv
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from . import manutenzione
from .locale import CatalogoLocale
from .schema import (
    CELLE_VALORE, CODICE_CARTA, COLONNE, COLONNE_PRECEDENTI, ESCLUSA, SCATOLA_DESTINAZIONE, STATO_COPIA,
    riga_catalogo, riga_da_dati,
)
from .sincronizzazione import CatalogoSincronizzato


class AzzeramentoScatolaTest(unittest.TestCase):
    def setUp(self):
        self.dati = Path(self.enterContext(TemporaryDirectory()))
        self.marker = self.dati / "azzera_catalogo.json"
        self.locale = CatalogoLocale(self.dati / "catalogo_locale.csv")
        self.progressivo = self.dati / "progressivo.json"
        manutenzione.scrivi_json(self.progressivo, 6)
        self.righe = {f"{numero:06}": riga_da_dati({"ID scansione": numero, "Scatola": scatola})
                      for numero, scatola in enumerate(("SCT02", "BOX7A", "BOX7A", "SCT02", "BOX7A", "BOX7A"), 1)}
        self.locali = {id_: riga for id_, riga in self.righe.items() if id_ != "000006"}
        self.online = {id_: riga for id_, riga in self.righe.items() if id_ != "000005"}
        self.locale.scrivi(self.locali)
        manutenzione.scrivi_json(self.locale.azzeramenti_scatole, {"BOX7A": 1, "SCT02": 1})
        self.google = Mock(id_foglio="foglio-test")
        self.google.leggi.side_effect = lambda: (COLONNE, self.online.copy())
        self.enterContext(patch.multiple(manutenzione, FILE_CATALOGO=self.locale.percorso, RESET_IN_CORSO=self.marker,
                                         BLOCCO_PUBBLICAZIONE=self.dati / "prezzi.lock"))
        self.enterContext(patch("catalogo.locale.RESET_IN_CORSO", self.marker))
        self.enterContext(patch("archivio.foto.PROGRESSIVO_SCANSIONI", self.progressivo))
        self.enterContext(patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=self.google))
        self.coda = self.dati / manutenzione.CARTELLA_CODA_FOTO.name
        self.coda.mkdir()
        self.da_eliminare = self.crea_archivi("BOX7A", "000002") + self.crea_archivi("BOX7A", "000009")
        self.da_conservare = self.crea_archivi("SCT02", "000001")

    def crea_archivi(self, scatola, id_):
        foto = self.dati / "foto" / scatola / f"{scatola}_20261203-120000_ND_{id_}.jpg"
        foto.parent.mkdir(parents=True, exist_ok=True)
        foto.touch()
        sospesa = self.dati / f"{manutenzione.PENDENTE.stem}.{id_}.json"
        manutenzione.scrivi_json(sospesa, {"scatola": scatola, "id": id_})
        marcatori = [self.coda / f"{foto.name}.{stato}" for stato in ("da_inviare", "inviata", "invio_fallito")]
        for marca in marcatori:
            marca.touch()
        return [foto, sospesa, *marcatori]

    def elimina_da_sheets(self, numeri):
        righe = tuple(self.online)
        for numero in numeri:
            del self.online[righe[numero - 2]]

    def test_cancella_csv_sheets_foto_e_coda_soltanto_della_scatola(self):
        completa = {"Nome carta": "Mago Nero", "Codice set": "LOB-EN001", CODICE_CARTA: "04674609"}
        for id_, scatola in (("000002", "BOX7A"), ("000004", "SCT02")):
            self.righe[id_][:] = riga_da_dati(completa | {"ID scansione": id_, "Scatola": scatola})
        self.locale.scrivi(self.locali)
        self.google.elimina_righe.side_effect = self.elimina_da_sheets
        stato = self.dati / manutenzione.FILE_STATO.name
        conteggio = self.dati / manutenzione.COUNT_FILE.name
        manutenzione.scrivi_json(stato, {"scatola": "BOX7A", "carte": 4})
        conteggio.write_bytes(b"4\n")

        self.assertEqual(manutenzione.reset_catalogo("box7a"), 4)

        self.google.elimina_righe.assert_called_once_with([3, 4, 6])
        self.google.azzera.assert_not_called()
        self.assertEqual(self.locale.leggi(), (COLONNE, self.online))
        self.assertEqual(list(self.online), ["000001", "000004"])
        self.assertTrue(all(not percorso.exists() for percorso in self.da_eliminare))
        self.assertTrue(all(percorso.is_file() for percorso in self.da_conservare))
        self.assertFalse((self.dati / "foto" / "BOX7A").exists())
        self.assertEqual(self.locale._leggi_azzeramenti_scatole(), {"SCT02": 1})
        self.assertEqual(self.locale.stato_scatola("BOX7A"), (0, 6))
        self.assertFalse(stato.exists())
        self.assertEqual(conteggio.read_bytes(), b"0\n")
        self.assertEqual((self.dati / manutenzione.COUNT_SHEETS.name).read_text(encoding="utf-8"), '{"SCT02": 1}')
        self.assertFalse(self.marker.exists())

    def test_riprova_la_stessa_scatola_dopo_una_risposta_persa_e_un_errore_locale(self):
        def risposta_persa(numeri):
            self.elimina_da_sheets(numeri)
            raise TimeoutError

        self.google.elimina_righe.side_effect = risposta_persa
        with self.assertRaises(TimeoutError):
            manutenzione.reset_catalogo("BOX7A")
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.locale.leggi(durante_azzeramento=True)[1], self.locali)
        with self.assertRaisesRegex(ValueError, "/azzerascatola BOX7A"):
            self.locale.leggi()
        for scatola in (None, "SCT02"):
            with self.subTest(scatola=scatola), self.assertRaisesRegex(ValueError, "/azzerascatola BOX7A"):
                manutenzione.reset_catalogo(scatola)
        with patch.object(manutenzione, "rmtree", side_effect=PermissionError), self.assertRaises(PermissionError):
            manutenzione.reset_catalogo("BOX7A")
        self.assertTrue(self.marker.exists())

        self.assertEqual(manutenzione.reset_catalogo("BOX7A"), 4)
        self.google.elimina_righe.assert_called_once()
        self.assertFalse(self.marker.exists())
        self.assertTrue(all(not percorso.exists() for percorso in self.da_eliminare))
        self.assertTrue(all(percorso.is_file() for percorso in self.da_conservare))
        self.assertEqual(self.locale.leggi()[1], self.online)

    def test_ferma_la_cancellazione_se_la_stessa_scansione_appartiene_a_due_scatole(self):
        riga = self.online["000002"].copy()
        riga[COLONNE.index(SCATOLA_DESTINAZIONE)] = "SCT02"
        self.online["000002"] = riga

        with self.assertRaisesRegex(ValueError, "Scatole diverse"):
            manutenzione.reset_catalogo("BOX7A")

        self.google.elimina_righe.assert_not_called()
        self.assertEqual(self.locale.leggi()[1], self.locali)
        self.assertTrue(all(percorso.is_file() for percorso in self.da_eliminare))
        self.assertFalse(self.marker.exists())

    def test_reset_ripreso_elimina_la_foto_spostata_in_entrata_e_conserva_quella_in_uscita(self):
        spostata_in = self.crea_archivi("SCT02", "000004")
        spostata_fuori = self.da_eliminare[:5]
        duplicato = self.dati / "foto" / "SCT02" / "SCT02_000004.jpg"
        duplicato.touch()
        for id_, origine, destinazione, foto in (
            ("000002", "BOX7A", "SCT02", spostata_fuori[0]),
            ("000004", "SCT02", "BOX7A", spostata_in[0]),
        ):
            self.righe[id_][:] = riga_da_dati({"ID scansione": id_, "Scatola": origine, "File foto": foto.name,
                                               SCATOLA_DESTINAZIONE: destinazione})
        self.locale.scrivi(self.locali)
        self.google.elimina_righe.side_effect = self.elimina_da_sheets

        with patch.object(manutenzione, "_cancella_foto_scatola", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                manutenzione.reset_catalogo("BOX7A")
        self.assertNotIn("000004", self.locale.leggi(durante_azzeramento=True)[1])
        self.assertNotIn("000004", self.online)

        self.assertEqual(manutenzione.reset_catalogo("BOX7A"), 4)
        self.assertEqual(list(self.online), ["000001", "000002"])
        self.assertEqual(self.locale.leggi()[1], self.online)
        self.assertTrue(all(not percorso.exists() for percorso in [*spostata_in, *self.da_eliminare[5:]]))
        self.assertTrue(all(percorso.is_file() for percorso in [*spostata_fuori, *self.da_conservare, duplicato]))


class ManutenzioneTest(unittest.TestCase):
    def test_aggiornamento_prezzi_salta_le_copie_escluse(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        locale.registra({"ID scansione": "1", "Codice set": "LOB-EN001", STATO_COPIA: ESCLUSA})
        google = Mock(id_foglio="foglio-test")
        google.leggi.side_effect = locale.leggi
        with patch.object(manutenzione, "FILE_CATALOGO", locale.percorso), \
                patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(manutenzione, "leggi_carte") as leggi_carte:
            self.assertEqual(manutenzione.aggiorna_valori(), (0, 0))
        leggi_carte.assert_not_called()
        google.scrivi_valori.assert_not_called()

    def test_contatori_scatola_deduplicano_zip_e_csv_e_rispettano_l_azzeramento(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        locale.registra({"ID scansione": 2, "Scatola": "BOX01", "Nome carta": "Kuriboh"})
        locale.registra({"ID scansione": 3, "Scatola": "BOX01", "Nome carta": "Drago Bianco",
                         "Codice set": "LOB-EN001", "Codice univoco carta": "89631139"})
        manutenzione.scrivi_json(locale.azzeramenti_scatole, {"BOX01": 1})
        with patch("catalogo.locale.leggi_progressivo", return_value=3):
            self.assertEqual(locale.stato_scatola("BOX01", pendenti=("000001", "000003", "000004")), (3, 4))
        self.assertEqual(locale.catalogate_scatola("BOX01"), 1)

    def test_reset_interrotto_blocca_la_risincronizzazione_e_si_puo_ripetere(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        marker = dati / "azzera_catalogo.json"
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        identificativo = "aa1234aa1234"
        riga = riga_catalogo([identificativo, "Mago Nero"])
        locale.scrivi({identificativo: riga})
        foto = dati / "foto" / "SCT02" / f"SCT02_20261203-120000_ND_{identificativo}.jpg"
        coda = dati / "telegram_foto"
        code_telegram = [dati / cartella.name for cartella in (
            manutenzione.CODA_ARCHIVIAZIONI, manutenzione.CODA_FINE_SCANSIONI, manutenzione.REGISTRO_CARTE_CHAT,
        )]
        sincronizzato = locale.percorso.with_suffix(".sincronizzato")
        sospesa = dati / f"scansione_pendente.{identificativo}.json"
        calibrazione = dati / "area_android_60.json"
        cursore = dati / "telegram_cursore.json"
        stato = [dati / file.name for file in (
            manutenzione.PROGRESSIVO_SCANSIONI, manutenzione.FILE_STATO, manutenzione.PENDENTE,
            manutenzione.RICHIESTA_ARRESTO,
        )]
        foto.parent.mkdir(parents=True)
        coda.mkdir()
        for cartella in code_telegram:
            cartella.mkdir()
        for file in (foto, coda / f"{foto.name}.da_inviare", coda / f"{foto.name}.inviata",
                     *(cartella / "registro.json" for cartella in code_telegram), sincronizzato,
                     sospesa, calibrazione, cursore, *stato):
            file.touch()
        conteggio = dati / manutenzione.COUNT_FILE.name
        conteggio.write_text("7\n", encoding="utf-8")
        google = Mock(id_foglio="foglio-test")
        google.leggi.return_value = COLONNE, {identificativo: riga}
        google.azzera.side_effect = TimeoutError
        with patch.multiple(manutenzione, FILE_CATALOGO=locale.percorso, RESET_IN_CORSO=marker,
                            BLOCCO_PUBBLICAZIONE=dati / "prezzi.lock"), \
                patch("catalogo.locale.RESET_IN_CORSO", marker), \
                patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=google):
            with self.assertRaises(TimeoutError):
                manutenzione.reset_catalogo()
            self.assertTrue(marker.exists())
            self.assertTrue(foto.is_file())
            with self.assertRaisesRegex(ValueError, "Azzeramento in sospeso"):
                locale.leggi()
            google.azzera.side_effect = None
            google.leggi.return_value = COLONNE, {}
            with patch.object(manutenzione, "rmtree", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    manutenzione.reset_catalogo()
            self.assertTrue(marker.exists())
            self.assertFalse(locale.percorso.exists())
            self.assertFalse(sincronizzato.exists())
            self.assertTrue(foto.is_file())
            self.assertTrue(all(cartella.is_dir() for cartella in code_telegram))
            self.assertEqual(manutenzione.reset_catalogo(), 1)
        self.assertFalse(marker.exists())
        self.assertEqual(locale.leggi(), ((), {}))
        self.assertFalse((dati / "foto").exists())
        self.assertFalse(coda.exists())
        self.assertTrue(all(not cartella.exists() for cartella in code_telegram))
        self.assertFalse(sincronizzato.exists())
        self.assertFalse(sospesa.exists())
        self.assertTrue(all(not file.exists() for file in stato))
        self.assertEqual(conteggio.read_text(encoding="utf-8").strip(), "0")
        self.assertTrue(calibrazione.is_file())
        self.assertTrue(cursore.is_file())

    def test_sceglie_prezzo_minimo_e_link_della_stessa_offerta(self):
        tcgplayer = Mock()
        tcgplayer.offerte_usd.return_value = [(Decimal("0.04"), "https://example.test/tcg")]
        link = "https://example.test/tcg"
        self.assertEqual(manutenzione.minimo_euro(tcgplayer, "DUNE-EN058", "Duelist Nexus",
                                                  Decimal("1.1")), ("0.04", link))
        tcgplayer.offerte_usd.side_effect = TimeoutError
        self.assertEqual(manutenzione.minimo_euro(tcgplayer, "DUNE-EN058", "Duelist Nexus",
                                                  Decimal("1.1")), (None, None))

    def test_scansione_scrive_durante_ricerca_e_pubblicazione_dei_prezzi(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        prezzo = ("0.02", "0.15", "0.24", "https://example.test/tcg", "https://example.test/cm")
        primo, secondo = "aaaaaaaaaaaa", "bbbbbbbbbbbb"
        locale.registra({"ID scansione": primo, "Codice set": "LOB-EN001"})
        locale.registra({"ID scansione": secondo})
        _, iniziali = locale.leggi()
        google = Mock(id_foglio="foglio-test")
        online = {secondo: iniziali[secondo], primo: iniziali[primo]}
        google.leggi.side_effect = lambda: (COLONNE, online.copy())
        google.registra.side_effect = lambda _, riga: online.update({riga[0]: riga})
        catalogo = CatalogoSincronizzato(locale, google)
        ricerca, riprendi_ricerca = Event(), Event()
        pubblicazione, riprendi_pubblicazione = Event(), Event()

        def preventivo(*_args):
            ricerca.set()
            self.assertTrue(riprendi_ricerca.wait(5))
            return prezzo[0], prezzo[3]

        def pubblica(_aggiornamenti):
            pubblicazione.set()
            self.assertTrue(riprendi_pubblicazione.wait(5))

        google.scrivi_valori.side_effect = pubblica
        scanner = dati / "scanner.lock"
        self.enterContext(patch.multiple(manutenzione, FILE_CATALOGO=locale.percorso,
                                         BLOCCO_PUBBLICAZIONE=dati / "prezzi.lock"))
        with patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(manutenzione, "cambio_usd", return_value=Decimal("1")), \
                patch.object(manutenzione, "minimo_euro", side_effect=preventivo), \
                patch.object(manutenzione, "quotazioni_euro", return_value={manutenzione._chiave_stampa(iniziali[primo]):
                                                                            ("0.15", "0.24", prezzo[4])}), \
                manutenzione.blocco_esclusivo(scanner), ThreadPoolExecutor(max_workers=2) as esecutore:
            lavoro = esecutore.submit(manutenzione.aggiorna_valori)
            try:
                self.assertTrue(ricerca.wait(3))
                catalogo.registra({"ID scansione": "cccccccccccc"})
                riprendi_ricerca.set()
                self.assertTrue(pubblicazione.wait(3))
                with self.assertRaisesRegex(OSError, "Pubblicazione prezzi in corso"):
                    manutenzione.reset_catalogo()
                altra_scansione = esecutore.submit(catalogo.registra, {"ID scansione": "dddddddddddd"})
            finally:
                riprendi_ricerca.set()
                riprendi_pubblicazione.set()
            self.assertEqual(lavoro.result(timeout=3), (1, 1))
            altra_scansione.result(timeout=3)

        google.scrivi_valori.assert_called_once_with({3: prezzo})
        _, righe = locale.leggi()
        self.assertEqual(list(righe), [secondo, primo, "cccccccccccc", "dddddddddddd"])
        self.assertEqual(righe[primo][CELLE_VALORE], list(prezzo))
        self.assertEqual(righe[secondo][CELLE_VALORE], ["", "", "", "", ""])

    def test_offerte_ritirate_svuotano_prezzo_e_link_solo_con_risposte_complete(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        identificativo, codice, nome_set = "aaaaaaaaaaaa", "DUNE-EN058", "Duelist Nexus"
        locale.registra({"ID scansione": identificativo, "Codice set": codice, "Set": nome_set,
                         "Prezzo TCGplayer (€)": "1.25", "Link TCGplayer": "https://example.test/tcg",
                         "Prezzo Cardmarket Low (€)": "2.25", "Prezzo Cardmarket Avg (€)": "2.5", "Link Cardmarket": "https://example.test/cm"})
        tcgplayer = Mock()
        tcgplayer.offerte_usd.return_value = []
        self.assertEqual(manutenzione.minimo_euro(tcgplayer, codice, nome_set, Decimal("1")), ("", ""))
        tcgplayer.offerte_usd.side_effect = TimeoutError
        self.assertEqual(manutenzione.minimo_euro(tcgplayer, codice, nome_set, Decimal("1")), (None, None))
        riga = locale.leggi()[1][identificativo]
        chiave = manutenzione._chiave_stampa(riga)
        self.assertTrue(manutenzione._prezzi_diversi(riga, (None, "", "", None, "")))
        self.assertTrue(manutenzione._prezzi_diversi(riga, ("", None, None, "", None)))

        pubblica = Mock(return_value=1)
        with patch.object(manutenzione, "FILE_CATALOGO", locale.percorso), \
                patch.object(manutenzione.CatalogoGoogle, "da_ambiente") as connetti, \
                patch.object(manutenzione, "quotazioni_euro", return_value={chiave: ("", "", "")}), \
                patch.object(manutenzione, "cambio_usd", return_value=Decimal("1")), \
                patch.object(manutenzione, "minimo_euro", return_value=("", "")):
            self.assertEqual(manutenzione.aggiorna_valori({chiave: ("", "", "", "", "")}, pubblica=pubblica), (1, 1))
        connetti.assert_not_called()
        pubblica.assert_called_once()
        proposta, valori = pubblica.call_args.args[0][identificativo]
        self.assertEqual(proposta[:2], (codice, nome_set))
        self.assertEqual(valori, ("", "", "", "", ""))

    def test_pubblicazione_cancella_solo_la_coppia_della_fonte_disponibile(self):
        identificativo = "aaaaaaaaaaaa"
        proposte = ((None, "", "", None, ""), ("", None, None, "", None))
        attesi = (("1.25", "", "", "https://example.test/tcg", ""),
                  ("", "2.25", "2.5", "", "https://example.test/cm"))

        for valori, celle_attese in zip(proposte, attesi, strict=True):
            with self.subTest(valori=valori):
                dati = Path(self.enterContext(TemporaryDirectory()))
                locale = CatalogoLocale(dati / "catalogo_locale.csv")
                _, riga = locale.registra({
                    "ID scansione": identificativo, "Codice set": "DUNE-EN058", "Set": "Duelist Nexus",
                    "Prezzo TCGplayer (€)": "1.25", "Link TCGplayer": "https://example.test/tcg",
                    "Prezzo Cardmarket Low (€)": "2.25", "Prezzo Cardmarket Avg (€)": "2.5", "Link Cardmarket": "https://example.test/cm",
                })
                online = {identificativo: riga.copy()}
                google = Mock(id_foglio="foglio-test")
                google.leggi.side_effect = lambda: (COLONNE, {id_: card.copy() for id_, card in online.items()})

                def scrivi(aggiornamenti):
                    for numero, proposta in aggiornamenti.items():
                        online[identificativo][CELLE_VALORE] = [
                            vecchio if nuovo is None else nuovo
                            for nuovo, vecchio in zip(proposta, online[identificativo][CELLE_VALORE], strict=True)
                        ]

                google.scrivi_valori.side_effect = scrivi
                proposta = (manutenzione._edizione(riga), valori)
                self.assertEqual(manutenzione._pubblica_valori(locale, google, {identificativo: proposta}), 1)
                self.assertEqual(locale.leggi()[1][identificativo][CELLE_VALORE], list(celle_attese))
                self.assertEqual(online[identificativo][CELLE_VALORE], list(celle_attese))

    def test_pubblicazione_rispetta_un_prezzo_manuale_anche_se_trova_un_preventivo(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        _, riga = locale.registra({"ID scansione": "1", "Codice set": "DUNE-EN058",
                                   "Prezzo TCGplayer (€)": "2.50"})
        id_ = riga[0]
        google = Mock(id_foglio="foglio-test")
        google.leggi.side_effect = locale.leggi
        edizione = manutenzione._edizione(riga)
        link = "https://example.test/prezzo"
        proposta = ("", None, None, "", None)
        self.assertEqual(manutenzione._pubblica_valori(locale, google, {id_: (edizione, proposta)}), 0)
        google.scrivi_valori.assert_not_called()

        proposta = ("1.25", "0.6", "0.8", link, link)
        self.assertEqual(manutenzione._pubblica_valori(locale, google, {id_: (edizione, proposta)}), 1)
        google.scrivi_valori.assert_called_once_with({2: (None, "0.6", "0.8", None, link)})
        self.assertEqual(locale.leggi()[1][id_][CELLE_VALORE], ["2.5", "0.6", "0.8", "", link])

    def test_riga_manuale_con_codice_e_passcode_riscontrati_aggiorna_solo_cardmarket(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        campi = {"Codice set": "BACH-IT071", "Nome carta": "Guscio Dinomorfia",
                 "Fonte riconoscimento": "Modifica manuale", "Prezzo TCGplayer (€)": "2.5"}
        _, riga = locale.registra({"ID scansione": "1", CODICE_CARTA: "25419323", **campi})
        locale.registra({"ID scansione": "2", CODICE_CARTA: "47247413", **campi})
        catalogo = Mock(nomi={"GUSCIODINOMORFIA": {25419323}}, stampe={"BACHEN071": [(25419323, {})]})
        catalogo.dati_catalogo.return_value = {
            "Set": "Battle of Chaos", "Rarità": "Common", "Nome catalogo EN": "Dinomorphia Shell",
        }
        chiave = manutenzione.Stampa("BACH-EN071", "Battle of Chaos", "Common", "IT", "Dinomorphia Shell")
        link = "https://www.cardmarket.com/en/YuGiOh/Products?idProduct=101"
        pubblica = Mock(return_value=1)
        with patch.object(manutenzione, "FILE_CATALOGO", locale.percorso), \
                patch.object(manutenzione, "carica_catalogo", return_value=catalogo), \
                patch.object(manutenzione, "leggi_carte", return_value=[]), \
                patch.object(manutenzione, "quotazioni_euro", return_value={chiave: ("0.12", "0.31", link)}), \
                patch.object(manutenzione, "minimo_euro") as tcg:
            self.assertEqual(manutenzione.aggiorna_valori(pubblica=pubblica), (1, 1))
        tcg.assert_not_called()
        pubblica.assert_called_once_with({riga[0]: (manutenzione._edizione(riga),
                                                     (None, "0.12", "0.31", None, link))})

    def test_migra_e_aggiorna_cardmarket_anche_con_bce_irraggiungibile(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        identificativo, codice, nome_set = "aaaaaaaaaaaa", "DUNE-EN058", "Duelist Nexus"
        link = "https://www.tcgplayer.com/product/123456"
        valori = dict(zip(COLONNE_PRECEDENTI[:6], (identificativo, "Emergency!", codice, "", "1.25", link)))
        valori["Set"] = nome_set
        with locale.percorso.open("w", encoding="utf-8-sig", newline="") as file:
            scrittore = csv.DictWriter(file, COLONNE_PRECEDENTI, delimiter=";")
            scrittore.writeheader()
            scrittore.writerow(valori)
        google = Mock(id_foglio="foglio-test")
        _, righe = locale.leggi()
        chiave = manutenzione._chiave_stampa(righe[identificativo])
        google.leggi.return_value = COLONNE_PRECEDENTI, righe

        def migra(intestazioni):
            if intestazioni == COLONNE_PRECEDENTI:
                google.leggi.return_value = COLONNE, righe
                return True
            return False

        google.migra.side_effect = migra
        preventivi = {}

        with patch.multiple(manutenzione, FILE_CATALOGO=locale.percorso,
                            BLOCCO_PUBBLICAZIONE=dati / "prezzi.lock"), \
                patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(manutenzione, "cambio_usd", side_effect=TimeoutError), \
                patch.object(manutenzione, "quotazioni_euro", return_value={chiave: ("0.15", "0.24", "https://www.cardmarket.com/en/YuGiOh/Products?idProduct=101")}):
            self.assertEqual(manutenzione.aggiorna_valori(preventivi), (1, 1))

        google.migra.assert_called_once_with(COLONNE_PRECEDENTI)
        cm_link = "https://www.cardmarket.com/en/YuGiOh/Products?idProduct=101"
        google.scrivi_valori.assert_called_once_with({2: (None, "0.15", "0.24", None, cm_link)})
        self.assertEqual(preventivi, {chiave: (None, "0.15", "0.24", None, cm_link)})
        intestazioni, righe = locale.leggi()
        self.assertEqual(intestazioni, COLONNE)
        self.assertEqual(righe[identificativo][CELLE_VALORE], ["1.25", "0.15", "0.24", link, cm_link])

        with patch.multiple(manutenzione, FILE_CATALOGO=locale.percorso,
                            BLOCCO_PUBBLICAZIONE=dati / "prezzi.lock"), \
                patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(manutenzione, "cambio_usd", return_value=Decimal("1")), \
                patch.object(manutenzione, "minimo_euro", return_value=("1", link)), \
                patch.object(manutenzione, "quotazioni_euro") as cardmarket:
            google.leggi.return_value = locale.leggi()
            self.assertEqual(manutenzione.aggiorna_valori(preventivi), (1, 1))
        cardmarket.assert_not_called()
        self.assertEqual(locale.leggi()[1][identificativo][CELLE_VALORE], ["1", "0.15", "0.24", link, cm_link])

    def test_preventivo_precedente_non_fa_scalare_le_celle_della_riga(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        codice, link = "LDS2-EN019", "https://example.test/prezzo"
        _, riga = locale.registra({"ID scansione": "1", "Codice set": codice, "Scatola": "BOX01"})
        google = Mock(id_foglio="foglio-test")
        google.leggi.return_value = locale.leggi()
        preventivi = {manutenzione._chiave_stampa(riga): ("0.46", None, None, link, None)}
        with patch.multiple(manutenzione, FILE_CATALOGO=locale.percorso,
                            BLOCCO_PUBBLICAZIONE=dati / "prezzi.lock"), \
                patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(manutenzione, "quotazioni_euro", side_effect=TimeoutError), \
                patch.object(manutenzione, "cambio_usd") as cambio:
            self.assertEqual(manutenzione.aggiorna_valori(preventivi), (1, 1))
        google.scrivi_valori.assert_called_once_with({2: ("0.46", None, None, link, None)})
        cambio.assert_not_called()
        aggiornata = locale.leggi()[1][riga[0]]
        self.assertEqual(len(aggiornata), len(COLONNE))
        self.assertEqual(aggiornata[COLONNE.index("Scatola")], "BOX01")
        self.assertEqual(aggiornata[CELLE_VALORE], ["0.46", "", "", link, ""])

    def test_valuta_una_stampa_italiana_con_il_nome_inglese_e_sostituisce_il_prezzo_filtrato(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo.csv")
        inglese = {"id": 12527118, "name": "Cassimolar", "card_sets": [
            {"set_code": "PHHY-EN093", "set_name": "Photon Hypernova"}]}
        italiano = {"id": 12527118, "name": "Cassimolare", "name_en": "Cassimolar", "card_sets": [
            {"set_code": "PHHY-IT093", "set_name": "Ipernova Fotonica"}]}
        base = "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Photon-Hypernova/Cassimolar"
        link_en = f"{base}?language=1"
        _, riga = locale.registra({"ID scansione": "1", "Codice set": "PHHY-IT093",
                                   "Set": "Ipernova Fotonica", "Rarità": "Common", "Lingua": "IT",
                                   "Prezzo Cardmarket Low (€)": "0.15", "Link Cardmarket": link_en})
        google = Mock(id_foglio="foglio-test")
        google.leggi.return_value = locale.leggi()
        tcg_link = "https://www.tcgplayer.com/product/480389"
        provider = Mock()
        provider.offerte_usd.return_value = [(Decimal("0.10"), tcg_link)]
        chiave = manutenzione._chiave_stampa(riga)
        with patch.multiple(manutenzione, FILE_CATALOGO=locale.percorso, BLOCCO_PUBBLICAZIONE=dati / "prezzi.lock"), \
                patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(manutenzione, "leggi_carte", side_effect=([inglese], [italiano])), \
                patch.object(manutenzione, "cambio_usd", return_value=Decimal("1")), \
                patch.object(manutenzione, "TCGPlayer", return_value=provider), \
                patch.object(manutenzione, "quotazioni_euro", return_value={chiave: ("0.12", "0.21", base)}):
            self.assertEqual(manutenzione.aggiorna_valori(), (1, 1))
        provider.offerte_usd.assert_called_once_with("PHHY-EN093", "Photon Hypernova", "Common", nome_carta="Cassimolar")
        self.assertEqual(locale.leggi()[1][riga[0]][CELLE_VALORE], ["0.1", "0.12", "0.21", tcg_link, base])

    def test_azzeramento_durante_la_ricerca_non_riapplica_vecchi_prezzi(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        marker = dati / "azzera_catalogo.json"
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        vecchio, nuovo = "aaaaaaaaaaaa", "bbbbbbbbbbbb"
        locale.registra({"ID scansione": vecchio, "Codice set": "LOB-EN001"})
        google = Mock(id_foglio="foglio-test")
        google.leggi.return_value = locale.leggi()

        def azzera_durante_ricerca(*_args):
            self.assertEqual(manutenzione.reset_catalogo(), 1)
            locale.registra({"ID scansione": nuovo, "Codice set": "LOB-EN001"})
            google.leggi.return_value = locale.leggi()
            return "0.02", "https://example.test/prezzo"

        with patch.multiple(manutenzione, FILE_CATALOGO=locale.percorso, RESET_IN_CORSO=marker,
                            BLOCCO_PUBBLICAZIONE=dati / "prezzi.lock"), \
                patch("catalogo.locale.RESET_IN_CORSO", marker), \
                patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(manutenzione, "cambio_usd", return_value=Decimal("1")), \
                patch.object(manutenzione, "minimo_euro", side_effect=azzera_durante_ricerca), \
                patch.object(manutenzione, "quotazioni_euro", return_value={}):
            self.assertEqual(manutenzione.aggiorna_valori(), (0, 1))

        google.scrivi_valori.assert_not_called()
        _, righe = locale.leggi()
        self.assertEqual(list(righe), [nuovo])
        self.assertEqual(righe[nuovo][CELLE_VALORE], ["", "", "", "", ""])

    def test_rarita_modificata_durante_la_pubblicazione_invalida_i_prezzi_in_entrambi_i_cataloghi(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        locale = CatalogoLocale(dati / "catalogo_locale.csv")
        id_, codice, set_ = "000001", "LOB-EN001", "Legend of Blue Eyes White Dragon"
        _, riga = locale.registra({"ID scansione": id_, "Codice set": codice, "Set": set_, "Rarità": "Rare"})
        online = riga.copy()
        google = Mock(id_foglio="foglio-test")
        google.leggi.side_effect = lambda: (COLONNE, {id_: online.copy()})
        vecchio = ("1", "2", "3", "https://example.test/rare-tcg", "https://example.test/rare-cm")
        nuovo = ("3", "4", "5", "https://example.test/ultra-tcg", "https://example.test/ultra-cm")
        chiave = manutenzione._chiave_stampa(riga)
        preventivi = {chiave: vecchio, chiave._replace(rarita="Ultra Rare"): nuovo}

        def pubblica(aggiornamenti):
            online[CELLE_VALORE] = aggiornamenti[2]
            online[COLONNE.index("Rarità")] = "Ultra Rare"

        def correggi(aggiornamenti, *, attesi):
            self.assertEqual(online, attesi[id_])
            for colonna, valore in aggiornamenti[2].items():
                online[colonna - 1] = valore

        google.scrivi_valori.side_effect = pubblica
        google.scrivi_celle.side_effect = correggi
        catalogo = Mock(stampe={}, nomi={}, carte={})
        with patch.multiple(manutenzione, FILE_CATALOGO=locale.percorso, BLOCCO_PUBBLICAZIONE=dati / "prezzi.lock"), \
                patch.object(manutenzione.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch("catalogo.sincronizzazione.carica_catalogo", return_value=catalogo):
            self.assertEqual(manutenzione.aggiorna_valori(preventivi), (0, 1))
            self.assertEqual(locale.leggi()[1][id_], online)
            self.assertEqual(online[CELLE_VALORE], ["", "", "", "", ""])
            self.assertEqual(manutenzione.aggiorna_valori(preventivi), (1, 1))
        self.assertEqual(locale.leggi()[1][id_][CELLE_VALORE], list(nuovo))
        self.assertEqual(online[CELLE_VALORE], list(nuovo))
