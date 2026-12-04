from decimal import Decimal
import unittest
from unittest.mock import Mock

import requests

from .trading_card_mint import PRODOTTI, TradingCardMint, offerte_usd


class TradingCardMintTest(unittest.TestCase):
    def test_accetta_sku_esatti_con_tutte_le_rarita_e_solo_prodotti_disponibili(self):
        sessione = Mock()
        codice = "DUNE-EN058"

        def prodotto(sku, centesimi, slug, disponibile=True, nome=""):
            return {
                "sku": sku, "is_in_stock": disponibile, "is_purchasable": True,
                "name": nome,
                "permalink": f"https://www.tradingcardmint.com/product/{slug}/",
                "prices": {"currency_code": "USD", "currency_minor_unit": 2, "price": centesimi},
            }

        sessione.get.return_value.json.return_value = [
            prodotto(codice, "24", "emergency"),
            prodotto(codice + "-COMMON", "10", "emergency-common"),
            prodotto(codice + "1", "3", "altro-codice"),
            prodotto("DUNE-IT058", "2", "altra-lingua"),
            prodotto(codice + "-RARE", "1", "esaurito", disponibile=False),
            prodotto(codice + "-CEN-COMMON", "10", "emergency-common-2",
                     nome="DUNE-EN058 EMERGENCY! &ndash; COMMON"),
        ]
        offerte = offerte_usd(sessione, codice.lower())
        self.assertEqual([prezzo for prezzo, _ in offerte], [Decimal("0.24"), Decimal("0.10"), Decimal("0.10")])
        self.assertEqual(offerte[1][1], "https://www.tradingcardmint.com/product/emergency-common/")
        self.assertEqual(offerte_usd(sessione, codice, "Common"), offerte[1:])
        self.assertEqual(offerte_usd(sessione, codice, "Ultra Rare"), [])
        self.assertEqual(sessione.get.call_args.args, (PRODOTTI,))
        self.assertEqual(sessione.get.call_args.kwargs["params"]["search"], codice)

    def test_ritenta_una_volta_e_sospende_solo_fino_al_prossimo_aggiornamento(self):
        sessione = Mock()
        risposta = Mock()
        risposta.json.return_value = []
        sessione.get.side_effect = [requests.ReadTimeout, risposta, requests.ReadTimeout,
                                    requests.ConnectionError, risposta]
        mint = TradingCardMint(sessione)
        self.assertEqual(mint.offerte_usd("LDS2-EN019"), [])
        self.assertIsNone(mint.offerte_usd("LDS2-EN018"))
        self.assertIsNone(mint.offerte_usd("LDS2-EN020"))
        self.assertEqual(sessione.get.call_count, 4)
        self.assertEqual(TradingCardMint(sessione).offerte_usd("LDS2-EN020"), [])
