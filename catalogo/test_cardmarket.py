import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

import requests

from .cardmarket import GUIDA, LINK_PRODOTTO, SIGILLATI, quotazioni_euro
from .schema import SUFFISSO_STIMA_CARDMARKET
from .stampe_prezzi import Stampa, StampaInglese, equivalenti_inglesi


class TestCardmarket(TestCase):
    def test_low_e_avg_della_stessa_stampa_senza_filtri_per_lingua(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        inglese = {"id": 12527118, "name": "Cassimolar", "card_sets": [
            {"set_code": "PHHY-EN093", "set_name": "Photon Hypernova", "set_rarity": "Common"}]}
        italiano = {"id": 12527118, "name": "Cassimolare", "name_en": "Cassimolar", "card_sets": [
            {"set_code": "PHHY-IT093", "set_name": "Ipernova Fotonica", "set_name_en": "Photon Hypernova"}]}
        prodotti = {"products": [{"idExpansion": 1, "idProduct": 695357, "name": "Cassimolar"}]}
        (dati / "products_singles_3.json").write_text(json.dumps(prodotti), encoding="utf-8")
        it = Stampa("PHHY-IT093", "Ipernova Fotonica", "Common", "IT")
        en = Stampa("PHHY-EN093", "Photon Hypernova", "Common", "EN")
        stampe = equivalenti_inglesi([it, en], [inglese], [italiano])
        self.assertEqual(stampe, dict.fromkeys((it, en), StampaInglese("PHHY-EN093", "Photon Hypernova", "Cassimolar")))
        esempio = {"idProduct": 695357, "low": 0.02, "avg": 0.22, "trend": 0.24,
                   "avg30": 0.20, "low-foil": 0.01}
        listino = {"priceGuides": [esempio]}
        sessione = Mock()
        sessione.get.return_value = Mock(status_code=200, headers={}, content=json.dumps(listino).encode(),
                                         **{"json.return_value": listino})
        attesi = dict.fromkeys((it, en), ("0.02", "0.22", f"{LINK_PRODOTTO}695357"))
        self.assertEqual(quotazioni_euro(sessione, [it, en], cache=dati, inglesi=[inglese], equivalenti=stampe),
                         attesi)
        self.assertTrue(sessione.get.call_args.args[0].endswith(GUIDA))
        self.assertEqual(sessione.get.call_args.kwargs["headers"], {})

        sessione.get.return_value = Mock(status_code=304)
        self.assertEqual(quotazioni_euro(sessione, [it, en], cache=dati, inglesi=[inglese], equivalenti=stampe),
                         attesi)
        self.assertIn("If-Modified-Since", sessione.get.call_args.kwargs["headers"])

        listino = {"priceGuides": [esempio | {"low": 0.04, "avg": None}]}
        sessione.get.return_value = Mock(status_code=200, headers={}, content=json.dumps(listino).encode(),
                                         **{"json.return_value": listino})
        self.assertEqual(quotazioni_euro(sessione, [it, en], cache=dati, inglesi=[inglese], equivalenti=stampe),
                         dict.fromkeys((it, en), ("0.04", "", f"{LINK_PRODOTTO}695357")))

        sessione.get.side_effect = requests.Timeout
        with self.assertRaises(requests.Timeout):
            quotazioni_euro(sessione, [it, en], cache=dati, inglesi=[inglese], equivalenti=stampe)

    def test_minimo_in_euro_del_set_corretto_e_riuso_dei_feed(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        catalogo = dati / "cardinfo.json"
        catalogo.write_text(json.dumps({"data": [
            {"name": "Drago", "card_sets": [
                {"set_code": "SET1-EN001", "set_name": "Set Uno", "set_rarity": "Rare"},
                {"set_code": "SET2-EN003", "set_name": "Set Due"},
            ]},
            {"name": "Mago", "card_sets": [{"set_code": "SET1-EN002", "set_name": "Set Uno"}]},
            {"name": "Guerriero", "card_sets": [{"set_code": "SET2-EN002", "set_name": "Set Due"}]},
        ]}), encoding="utf-8")
        prodotti = {"products": [
            {"idExpansion": 1, "idProduct": 101, "name": "Drago"},
            {"idExpansion": 1, "idProduct": 102, "name": "Drago"},
            {"idExpansion": 1, "idProduct": 103, "name": "Mago"},
            {"idExpansion": 2, "idProduct": 201, "name": "Drago"},
        ]}
        prezzi = {"priceGuides": [
            {"idProduct": 101, "low": 1.1, "avg": 0.3, "low-foil": 0.45},
            {"idProduct": 102, "low": 0.75, "avg": 0.9, "low-foil": 0},
            {"idProduct": 201, "low": 0.01},
        ]}
        sessione = Mock()
        sessione.get.side_effect = [
            Mock(status_code=200, headers={}, content=json.dumps(righe).encode(), **{"json.return_value": righe})
            for righe in (prodotti, prezzi)
        ]
        chiavi = [("SET1-EN001", "Set Uno"), ("SET1-EN002", ""), ("SET2-EN003", "Set Uno")]
        stima = ("0.75", "0.9", f"{LINK_PRODOTTO}102{SUFFISSO_STIMA_CARDMARKET}")
        self.assertEqual(quotazioni_euro(sessione, chiavi, catalogo=catalogo, cache=dati),
                         {chiavi[0]: stima, chiavi[1]: ("", "", f"{LINK_PRODOTTO}103"),
                          chiavi[2]: ("", "", "")})
        self.assertEqual(sessione.get.call_count, 2)
        sessione.get.side_effect = None
        sessione.get.return_value = Mock(status_code=304)

        con_rarita = [("SET1-EN001", "Set Uno", "Rare"), ("SET1-EN001", "Set Uno", "Ultra Rare")]
        self.assertEqual(quotazioni_euro(sessione, con_rarita, catalogo=catalogo, cache=dati),
                         {con_rarita[0]: stima, con_rarita[1]: ("", "", "")})
        solo_prodotto = {**prodotti, "products": [p for p in prodotti["products"] if p["idProduct"] != 102]}
        (dati / "products_singles_3.json").write_text(json.dumps(solo_prodotto), encoding="utf-8")
        self.assertEqual(quotazioni_euro(sessione, con_rarita, catalogo=catalogo, cache=dati),
                         {con_rarita[0]: ("1.1", "0.3", f"{LINK_PRODOTTO}101"), con_rarita[1]: ("", "", "")})

        prodotti["products"].append({"idExpansion": 2, "idProduct": 202, "name": "Mago"})
        (dati / "products_singles_3.json").write_text(json.dumps(prodotti), encoding="utf-8")
        (dati / "products_nonsingles_3.json").write_text(json.dumps({"products": [
            {"idExpansion": 1, "name": "Set Uno Booster"},
            {"idExpansion": 2, "name": "Set Uno Booster"},
        ]}), encoding="utf-8")
        self.assertEqual(quotazioni_euro(sessione, chiavi, catalogo=catalogo, cache=dati),
                         dict.fromkeys(chiavi, ("", "", "")))

    def test_il_prefisso_locale_e_il_catalogo_sigillati_distinguono_espansioni_identiche(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        nome_set = "Starter Deck: Kaiba"
        inglesi = [{"name": "Nemico", "card_sets": [{
            "set_code": "SDK-001", "set_name": nome_set, "set_rarity": "Common",
        }]}]
        en = Stampa("SDK-001", nome_set, "Common", "EN")
        it = Stampa("MIK-I001", nome_set, "Common", "IT")
        jp = Stampa("SDK-JP001", nome_set, "Common", "JP")
        ignota = Stampa("MIJ-I001", nome_set, "Common", "IT")
        stampe = [en, it, jp, ignota]
        equivalenti = dict.fromkeys(stampe, StampaInglese("SDK-001", nome_set, "Nemico"))
        espansioni = {
            1: nome_set,
            2: f"{nome_set} (Japanese)",
            3: f"{nome_set} (MIK)",
        }
        singole = [{"idExpansion": i, "idProduct": 100 + i, "name": "Nemico"} for i in espansioni]
        sigillati = [{"idExpansion": i, "name": nome} for i, nome in espansioni.items()]
        guida = [{"idProduct": 100 + i, "low": i, "avg": i + .5} for i in espansioni]
        for file, campo, righe in (("products_singles_3.json", "products", singole),
                                   ("products_nonsingles_3.json", "products", sigillati),
                                   ("price_guide_3.json", "priceGuides", guida)):
            (dati / file).write_text(json.dumps({campo: righe}), encoding="utf-8")
        sessione = Mock()
        sessione.get.return_value = Mock(status_code=304)
        self.assertEqual(quotazioni_euro(sessione, stampe, cache=dati, inglesi=inglesi, equivalenti=equivalenti),
                         {en: ("1", "1.5", f"{LINK_PRODOTTO}101"),
                          it: ("3", "3.5", f"{LINK_PRODOTTO}103"),
                          jp: ("", "", ""), ignota: ("", "", "")})
        sessione.get.assert_called_once()

        (dati / "products_nonsingles_3.json").unlink()
        sessione.get.reset_mock()
        sessione.get.side_effect = requests.Timeout
        self.assertEqual(quotazioni_euro(sessione, stampe, cache=dati, inglesi=inglesi, equivalenti=equivalenti),
                         dict.fromkeys(stampe, (None, None, None)))
        self.assertTrue(sessione.get.call_args.args[0].endswith(SIGILLATI))

    def test_il_codice_italiano_storico_non_richiede_una_sola_variante_inglese(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        italiano = {"id": 913, "name": "Giocoliere Devastante", "name_en": "Blast Juggler", "card_sets": [{
            "set_code": "PMT-I034", "set_name": "Predoni Metallici", "set_name_en": "Metal Raiders",
            "set_rarity": "Common",
        }]}
        inglese = {"id": 913, "name": "Blast Juggler", "card_sets": [
            {"set_code": codice, "set_name": "Metal Raiders", "set_rarity": "Common"}
            for codice in ("MRD-034", "MRD-E034", "MRD-EN034")
        ]}
        it = Stampa("PMT-I034", "Predoni Metallici", "Common", "IT", "Blast Juggler")
        errata = it._replace(nome_en="Time Wizard")
        singole = [{"idExpansion": i, "idProduct": 100 + i, "name": "Blast Juggler"} for i in (1, 2)]
        sigillati = [{"idExpansion": 1, "name": "Metal Raiders Booster"},
                     {"idExpansion": 2, "name": "Metal Raiders (PMT) Booster"}]
        prezzi = [{"idProduct": 101, "low": .15, "avg": .25}, {"idProduct": 102, "low": .3, "avg": .6}]
        for file, campo, righe in (("products_singles_3.json", "products", singole),
                                   ("products_nonsingles_3.json", "products", sigillati),
                                   ("price_guide_3.json", "priceGuides", prezzi)):
            (dati / file).write_text(json.dumps({campo: righe}), encoding="utf-8")
        sessione = Mock()
        sessione.get.return_value = Mock(status_code=304)
        self.assertEqual(equivalenti_inglesi([it, errata], [inglese], [italiano]), {})
        self.assertEqual(quotazioni_euro(sessione, [it, errata], cache=dati, inglesi=[inglese], italiane=[italiano]),
                         {it: ("0.3", "0.6", f"{LINK_PRODOTTO}102"), errata: ("", "", "")})

    def test_riconosce_i_nomi_skill_e_greci_e_la_rarita_short_print(self):
        dati = Path(self.enterContext(TemporaryDirectory()))
        casi = [
            ("Prescience", "Skill Card", "Prescience (Skill)", "Common"),
            ("Mind Scan (Skill Card)", "Skill Card", "Mind Scan (Skill)", "Common"),
            ("Falchion Beta", "Effect Monster", "Falchionβ", "Common"),
            ("Night Assailant", "Effect Monster", "Night Assailant", "Short Print"),
        ]
        inglesi, singole, prezzi, attesi = [], [], [], {}
        for id_, (nome, tipo, nome_cm, rarita) in enumerate(casi, 1):
            codice = f"SET-EN{id_:03}"
            inglesi.append({"name": nome, "type": tipo, "card_sets": [{
                "set_code": codice, "set_name": "Set Uno", "set_rarity": rarita,
            }]})
            singole.append({"idExpansion": 1, "idProduct": id_, "name": nome_cm})
            prezzi.append({"idProduct": id_, "low": .02, "avg": .1})
            attesi[Stampa(codice, "Set Uno", "Common", "EN", nome)] = ("0.02", "0.1", f"{LINK_PRODOTTO}{id_}")
        (dati / "products_singles_3.json").write_text(json.dumps({"products": singole}), encoding="utf-8")
        (dati / "price_guide_3.json").write_text(json.dumps({"priceGuides": prezzi}), encoding="utf-8")
        sessione = Mock()
        sessione.get.return_value = Mock(status_code=304)
        self.assertEqual(quotazioni_euro(sessione, list(attesi), cache=dati, inglesi=inglesi, italiane=[]), attesi)
