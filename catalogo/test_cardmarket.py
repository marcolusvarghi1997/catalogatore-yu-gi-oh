import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from .cardmarket import quotazioni_euro


class TestCardmarket(TestCase):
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
            Mock(content=json.dumps(righe).encode(), **{"json.return_value": righe})
            for righe in (prodotti, prezzi)
        ]
        chiavi = [("SET1-EN001", "Set Uno"), ("SET1-EN002", ""), ("SET2-EN003", "Set Uno")]
        attesi = {
            chiavi[0]: ("0.45", "https://www.cardmarket.com/en/YuGiOh/Products?idProduct=101"),
            chiavi[1]: ("", ""),
            chiavi[2]: ("", ""),
        }
        for _ in range(2):
            self.assertEqual(quotazioni_euro(sessione, chiavi, catalogo=catalogo, cache=dati), attesi)
        self.assertEqual(sessione.get.call_count, 2)

        con_rarita = [("SET1-EN001", "Set Uno", "Rare"), ("SET1-EN001", "Set Uno", "Ultra Rare")]
        self.assertEqual(quotazioni_euro(sessione, con_rarita, catalogo=catalogo, cache=dati),
                         dict.fromkeys(con_rarita, ("", "")))
        solo_prodotto = {**prodotti, "products": [p for p in prodotti["products"] if p["idProduct"] != 102]}
        (dati / "products_singles_3.json").write_text(json.dumps(solo_prodotto), encoding="utf-8")
        self.assertEqual(quotazioni_euro(sessione, con_rarita, catalogo=catalogo, cache=dati),
                         dict(zip(con_rarita, (("1.1", "https://www.cardmarket.com/en/YuGiOh/Products?idProduct=101"),
                                               ("", "")))))

        prodotti["products"].append({"idExpansion": 2, "idProduct": 202, "name": "Mago"})
        (dati / "products_singles_3.json").write_text(json.dumps(prodotti), encoding="utf-8")
        self.assertEqual(quotazioni_euro(sessione, chiavi, catalogo=catalogo, cache=dati),
                         dict.fromkeys(chiavi, ("", "")))
