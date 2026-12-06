from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from archivio.foto import MOTIVO_FOTO_RECUPERO, bozza_foto
from archivio.stato import scrivi_json
from catalogo.locale import CatalogoLocale
from catalogo.schema import CODICE_CARTA, DA_RIGUARDARE, ESCLUSA, ESITO, STATO_COPIA, riga_da_dati
from telegram.revisione import carte_da_rivedere


class RevisioneTest(TestCase):
    def setUp(self):
        self.cartella = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("archivio.foto.CARTELLA_CODA_FOTO", self.cartella))
        self.enterContext(patch("catalogo.locale.RESET_IN_CORSO", self.cartella / "reset.json"))
        self.locale = CatalogoLocale(self.cartella / "catalogo.csv")

    def riga(self, id_, data="2026-12-05T19:00:00+01:00", **campi):
        return {
            "ID scansione": id_, "Data e ora": data, "Scatola": "ABC00",
            "File foto": f"ABC00_{id_}.jpg", **campi,
        }

    def scrivi_catalogo(self, *righe):
        self.locale.scrivi({riga["ID scansione"]: riga_da_dati(riga) for riga in righe})

    def scrivi_bozza(self, riga, *, jpeg=True):
        bozza = bozza_foto(riga["File foto"])
        scrivi_json(bozza, riga)
        if jpeg:
            bozza.with_suffix(".jpeg").touch()
        return bozza

    def test_unisce_csv_e_bozze_in_ordine_cronologico_dando_precedenza_al_csv(self):
        completa = {"Nome carta": "Carta", "Codice set": "LOB-EN001", CODICE_CARTA: "12345678"}
        self.scrivi_catalogo(
            self.riga("000001", **{"Nome carta": "Valore CSV"}),
            self.riga("000002", **completa),
            self.riga("000003", **completa, **{ESITO: DA_RIGUARDARE}),
            self.riga("000004", **{STATO_COPIA: ESCLUSA}),
        )
        self.scrivi_bozza(self.riga("000001", **{"Nome carta": "Valore bozza"}))
        self.scrivi_bozza(self.riga("000002"))
        self.scrivi_bozza(self.riga("000004"))
        self.scrivi_bozza(self.riga("000005", "2026-12-05T17:30:00-01:00"))

        selezione = carte_da_rivedere(self.locale)

        self.assertEqual([riga["ID scansione"] for riga in selezione], ["000005", "000003", "000001"])
        self.assertEqual(selezione[-1]["Nome carta"], "Valore CSV")

    def test_include_solo_capovolte_riapribili_e_salta_le_bozze_obsolete(self):
        retro = {ESITO: "Carta capovolta"}
        recuperata = self.riga("000002", **retro)
        self.scrivi_catalogo(self.riga("000001", **retro), recuperata)
        bozza_foto(recuperata["File foto"]).with_suffix(".inviata").write_text(
            MOTIVO_FOTO_RECUPERO, encoding="utf-8")
        self.scrivi_bozza(self.riga("000003"), jpeg=False)
        corrotta = self.scrivi_bozza(self.riga("000004"))
        corrotta.write_text("{", encoding="utf-8")
        self.scrivi_bozza(self.riga("000005", **{"File foto": "ABC00_000006.jpg"}))

        self.assertEqual([riga["ID scansione"] for riga in carte_da_rivedere(self.locale)], ["000002"])
