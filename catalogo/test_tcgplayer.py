from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from .tcgplayer import FEED, TCGPlayer


class TCGPlayerTest(unittest.TestCase):
    @patch("catalogo.tcgplayer.sleep")
    def test_codice_esatto_minimo_tra_rarita_e_cache(self, _sleep):
        gruppi = [{"groupId": 10, "name": "Duelist Nexus", "abbreviation": "DUNE"}]
        prodotti = [
            {"productId": id_, "name": nome, "extendedData": [{"name": "Number", "value": codice},
                                               {"name": "Rarity", "value": rarita}]}
            for id_, codice, rarita, nome in [
                (1, "DUNE-EN058", "Ultra Rare", "Fusion Reinforcement"),
                (2, "DUNE-EN058", "Common", "Fusion Reinforcement"),
                (3, "DUNE-IT058", "Ultra Rare", "Fusion Reinforcement"),
            ]
        ]
        prezzi = [
            {"productId": 1, "lowPrice": 1.50},
            {"productId": 2, "lowPrice": 0.10},
            {"productId": 3, "lowPrice": 0.01},
            {"productId": 2, "lowPrice": None},
        ]
        sessione = Mock()
        risposte = {
            f"{FEED}/{percorso}": Mock(**{"json.return_value": {"success": True, "results": dati}})
            for percorso, dati in [("groups", gruppi), ("10/products", prodotti), ("10/prices", prezzi)]
        }
        sessione.get.side_effect = lambda url, **_: risposte[url]
        with TemporaryDirectory() as cartella:
            provider = TCGPlayer(sessione, Path(cartella))
            offerte = provider.offerte_usd("DUNE-EN058")
            self.assertEqual(min(offerte), (Decimal("0.10"), "https://www.tcgplayer.com/product/2"))
            self.assertEqual(provider.offerte_usd("DUNE-EN058", rarita="Ultra Rare"),
                             [(Decimal("1.50"), "https://www.tcgplayer.com/product/1")])
            self.assertEqual(provider.offerte_usd("DUNE-EN058", "Duelist Nexus", nome_carta="Fusion Reinforcement"), offerte)
            self.assertEqual(provider.offerte_usd("DUNE-EN058", "Duelist Nexus", nome_carta="Different Name"), [])
            self.assertEqual(sessione.get.call_count, 3)
            sessione.reset_mock()
            provider = TCGPlayer(sessione, Path(cartella))
            self.assertEqual(provider.offerte_usd("DUNE-EN058"), offerte)
            sessione.get.assert_not_called()
