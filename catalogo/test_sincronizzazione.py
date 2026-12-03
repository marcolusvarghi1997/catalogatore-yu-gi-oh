from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from .google_sheets import CatalogoGoogle
from .locale import CatalogoLocale
from .schema import CELLE_VALORE, CODICE_CARTA, COLONNE, COLONNE_ORIGINALI, COLONNE_PRECEDENTI, riga_catalogo
from .sincronizzazione import CatalogoSincronizzato


class TestSincronizzazione(TestCase):
    def setUp(self):
        cartella = Path(self.enterContext(TemporaryDirectory()))
        self.locale = CatalogoLocale(cartella / "catalogo.csv")
        self.google = Mock(spec=CatalogoGoogle)
        self.catalogo = CatalogoSincronizzato(self.locale, self.google)
        self.id_scansione = "012345abcdef"
        self.riga = riga_catalogo([self.id_scansione, "Mago Nero"])
        self.locale.scrivi({self.id_scansione: self.riga})

    def test_importa_campi_aggiunti_a_una_riga_gia_compilata_in_parte(self):
        aggiornata = self.riga.copy()
        aggiornata[COLONNE.index(CODICE_CARTA)] = "04674609"
        self.google.leggi.return_value = COLONNE, {self.id_scansione: aggiornata}

        self.assertEqual(self.catalogo.sincronizza(), 1)
        self.assertEqual(self.locale.leggi()[1], {self.id_scansione: aggiornata})
        self.google.scrivi.assert_not_called()

    def test_segnala_le_modifiche_o_cancellazioni_di_valori_presenti(self):
        for nome in ("Drago Bianco", ""):
            with self.subTest(nome=nome):
                aggiornata = self.riga.copy()
                aggiornata[COLONNE.index("Nome carta")] = nome
                self.google.leggi.return_value = COLONNE, {self.id_scansione: aggiornata}

                with self.assertRaisesRegex(ValueError, "Conflitto.*Nome carta"):
                    self.catalogo.sincronizza()
                self.assertEqual(self.locale.leggi()[1], {self.id_scansione: self.riga})
                self.google.scrivi.assert_not_called()

    def test_sincronizzazione_conserva_prezzo_pubblicato_dopo_lo_snapshot(self):
        prezzo = ["0.02", "0.14", "https://example.test/prezzo"]

        def leggi_google():
            con_prezzo = self.riga.copy()
            con_prezzo[CELLE_VALORE] = prezzo
            with self.locale.transazione():
                self.locale.scrivi({self.id_scansione: con_prezzo})
            riga = self.riga.copy()
            riga[COLONNE.index(CODICE_CARTA)] = "04674609"
            return COLONNE, {self.id_scansione: riga}

        self.google.leggi.side_effect = leggi_google
        self.assertEqual(self.catalogo.sincronizza(), 1)
        riga, = self.locale.leggi()[1].values()
        self.assertEqual(riga[CELLE_VALORE], prezzo)
        self.assertEqual(riga[COLONNE.index(CODICE_CARTA)], "04674609")

    def test_riscrive_le_righe_legacy_con_le_intestazioni_riordinate(self):
        riga_legacy = [self.id_scansione, "2026-12-03", "SCT02", "Mago Nero", "LOB-EN001", "04674609"]
        canonica = riga_catalogo(riga_legacy, COLONNE_ORIGINALI)
        self.locale.scrivi({self.id_scansione: canonica})
        self.google.leggi.return_value = COLONNE_ORIGINALI, {self.id_scansione: canonica}
        self.assertEqual(self.catalogo.sincronizza(), 1)
        self.google.scrivi.assert_called_once_with(1, [list(COLONNE), canonica])
        self.assertEqual(canonica[:4], [self.id_scansione, "Mago Nero", "LOB-EN001", "04674609"])
        self.assertEqual(canonica[COLONNE.index("Scatola")], "SCT02")

    def test_migra_catalogo_con_prezzi_senza_riscrivere_righe_esistenti(self):
        riga_vecchia = [self.id_scansione, "Mago Nero", "", "", "1.25", "https://example.test/prezzo", "Esito"]
        canonica = riga_catalogo(riga_vecchia, COLONNE_PRECEDENTI)
        self.google.leggi.return_value = COLONNE_PRECEDENTI, {self.id_scansione: canonica}
        self.locale.percorso.write_text(
            ";".join(COLONNE_PRECEDENTI) + "\n" + ";".join(riga_vecchia) + "\n", encoding="utf-8-sig",
        )
        self.assertEqual(self.catalogo.sincronizza(), 1)
        self.google.aggiungi_cardmarket.assert_called_once_with()
        self.google.scrivi.assert_not_called()
        self.assertEqual(self.locale.leggi(), (COLONNE, {self.id_scansione: canonica}))
        self.assertEqual(canonica[CELLE_VALORE], ["1.25", "", "https://example.test/prezzo"])

    def test_completamento_si_puo_riprovare_dopo_un_errore_di_scrittura_csv(self):
        id_ = self.id_scansione
        online = self.riga.copy()
        self.google.leggi.return_value = COLONNE_ORIGINALI, {id_: online}

        def salva(numero, celle):
            self.assertEqual((numero, celle), (2, {6: "04674609"}))
            online[COLONNE.index(CODICE_CARTA)] = celle[6]

        self.google.completa.side_effect = salva
        campi = {CODICE_CARTA: "04674609"}
        with patch.object(self.locale, "scrivi", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.catalogo.completa(id_, lambda _: campi)
        self.assertEqual(self.locale.leggi()[1][id_], self.riga)

        self.assertEqual(self.catalogo.completa(id_, lambda _: campi), (campi, True))
        self.google.completa.assert_called_once()
        self.assertEqual(self.locale.leggi()[1][id_], online)

    def test_completamento_rispetta_un_campo_gia_compilato_su_sheets(self):
        id_ = self.id_scansione
        online = self.riga.copy()
        online[COLONNE.index("Codice set")] = "LOB-EN001"
        self.google.leggi.return_value = COLONNE, {id_: online}
        with self.assertRaisesRegex(ValueError, "altro valore su Google Sheets"):
            self.catalogo.completa(id_, lambda _: {CODICE_CARTA: "04674609", "Codice set": "LOB-EN005"})
        self.google.completa.assert_not_called()
        self.assertEqual(self.locale.leggi()[1][id_], self.riga)
