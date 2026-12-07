import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

import requests

from .cardmarket import GUIDA, LINK_PRODOTTO, quotazioni_euro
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
            {"idProduct": 101, "low": 1.1, "low-foil": 0.45},
            {"idProduct": 102, "low": 0.75, "low-foil": 0},
            {"idProduct": 201, "low": 0.01},
        ]}
        sessione = Mock()
        sessione.get.side_effect = [
            Mock(status_code=200, headers={}, content=json.dumps(righe).encode(), **{"json.return_value": righe})
            for righe in (prodotti, prezzi)
        ]
        chiavi = [("SET1-EN001", "Set Uno"), ("SET1-EN002", ""), ("SET2-EN003", "Set Uno")]
        self.assertEqual(quotazioni_euro(sessione, chiavi, catalogo=catalogo, cache=dati),
                         {chiavi[0]: ("", "", ""), chiavi[1]: ("", "", f"{LINK_PRODOTTO}103"),
                          chiavi[2]: ("", "", "")})
        self.assertEqual(sessione.get.call_count, 2)
        sessione.get.side_effect = None
        sessione.get.return_value = Mock(status_code=304)

        con_rarita = [("SET1-EN001", "Set Uno", "Rare"), ("SET1-EN001", "Set Uno", "Ultra Rare")]
        self.assertEqual(quotazioni_euro(sessione, con_rarita, catalogo=catalogo, cache=dati),
                         dict.fromkeys(con_rarita, ("", "", "")))
        solo_prodotto = {**prodotti, "products": [p for p in prodotti["products"] if p["idProduct"] != 102]}
        (dati / "products_singles_3.json").write_text(json.dumps(solo_prodotto), encoding="utf-8")
        self.assertEqual(quotazioni_euro(sessione, con_rarita, catalogo=catalogo, cache=dati),
                         {con_rarita[0]: ("1.1", "", f"{LINK_PRODOTTO}101"), con_rarita[1]: ("", "", "")})

        prodotti["products"].append({"idExpansion": 2, "idProduct": 202, "name": "Mago"})
        (dati / "products_singles_3.json").write_text(json.dumps(prodotti), encoding="utf-8")
        self.assertEqual(quotazioni_euro(sessione, chiavi, catalogo=catalogo, cache=dati),
                         dict.fromkeys(chiavi, ("", "", "")))
