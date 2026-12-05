import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

import requests

from .cardmarket import quotazioni_euro
from .stampe_prezzi import Stampa, StampaInglese, equivalenti_inglesi


class TestCardmarket(TestCase):
    def test_prezzi_e_link_filtrati_della_stessa_stampa_inglese(self):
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
        base = "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Photon-Hypernova/Cassimolar"
        link_it, link_en = f"{base}?language=5", f"{base}?language=1"
        offerte = """<div class="article-row"><i class="icon" title="Italian"></i>
            <div class="price-container"><span>1,27 €</span></div></div>
            <div class="article-row"><i class="icon" aria-label="English"></i>
            <div class="price-container"><span>0,15 €</span></div></div>
            <aside>0,01 €</aside>"""
        sessione = Mock()
        sessione.get.side_effect = lambda url, **_: Mock(url=url, text=offerte)
        self.assertEqual(quotazioni_euro(sessione, [it, en], cache=dati, inglesi=[inglese], equivalenti=stampe),
                         {it: ("1.27", link_it), en: ("0.15", link_en)})
        self.assertEqual([chiamata.args[0] for chiamata in sessione.get.call_args_list], [link_it, link_en])

        sessione.reset_mock()
        sessione.get.side_effect = lambda url, **_: Mock(url=url, text=offerte if url == link_en else "")
        self.assertEqual(quotazioni_euro(sessione, [it, en], cache=dati, inglesi=[inglese], equivalenti=stampe),
                         {it: ("0.15", link_en), en: ("0.15", link_en)})
        self.assertEqual([chiamata.args[0] for chiamata in sessione.get.call_args_list], [link_it, link_en])

        sessione.reset_mock()
        blocco = requests.Response()
        blocco.status_code = 403
        listino = {"priceGuides": [{"idProduct": 695357, "low": 0.32}]}

        def sito_bloccato(url, **_):
            if url == link_it:
                raise requests.HTTPError(response=blocco)
            self.assertTrue(url.endswith("/priceGuide/price_guide_3.json"))
            return Mock(content=json.dumps(listino).encode(), **{"json.return_value": listino})

        sessione.get.side_effect = sito_bloccato
        self.assertEqual(quotazioni_euro(sessione, [it, en], cache=dati, inglesi=[inglese], equivalenti=stampe),
                         {it: ("0.32", base), en: ("0.32", base)})
        self.assertEqual(sessione.get.call_count, 2)

        sessione.reset_mock()
        (dati / "price_guide_3.json").unlink()
        sessione.get.side_effect = requests.HTTPError(response=blocco)
        self.assertEqual(quotazioni_euro(sessione, [it, en], cache=dati, inglesi=[inglese], equivalenti=stampe),
                         {it: (None, link_it), en: (None, link_en)})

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
                         dict(zip(con_rarita, (("1.1", "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Set-Uno/Drago"),
                                               ("", "")))))

        prodotti["products"].append({"idExpansion": 2, "idProduct": 202, "name": "Mago"})
        (dati / "products_singles_3.json").write_text(json.dumps(prodotti), encoding="utf-8")
        self.assertEqual(quotazioni_euro(sessione, chiavi, catalogo=catalogo, cache=dati),
                         dict.fromkeys(chiavi, ("", "")))
