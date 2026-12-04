import asyncio
import hmac
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from urllib.parse import urlencode

from aiohttp import ClientConnectionError
from aiohttp.test_utils import TestClient, TestServer

from telegram import calibrazione


def dati_telegram(utente, data):
    dati = {"auth_date": str(data), "user": json.dumps({"id": utente})}
    chiave = hmac.digest(b"WebAppData", b"token-test", "sha256")
    testo = "\n".join(f"{k}={v}" for k, v in sorted(dati.items()))
    dati["hash"] = hmac.digest(chiave, testo.encode(), "sha256").hex()
    return {"X-Telegram-Init-Data": urlencode(dati)}


class CalibrazioneTest(IsolatedAsyncioTestCase):
    async def test_tunnel_attende_che_la_pagina_pubblica_risponda(self):
        url = "https://crop.trycloudflare.com"
        processo = Mock()
        processo.poll.return_value = None
        non_raggiungibile, gateway, pronta = (MagicMock() for _ in range(3))
        non_raggiungibile.__aenter__.side_effect = ClientConnectionError()
        gateway.__aenter__.return_value = Mock(status=502)
        pronta.__aenter__.return_value = Mock(status=200, read=AsyncMock(return_value=calibrazione.PAGINA.read_bytes()))
        sessione = MagicMock()
        get = Mock(side_effect=[non_raggiungibile, gateway, pronta])
        sessione.__aenter__.return_value.get = get
        with TemporaryDirectory() as directory:
            log = Path(directory) / "cloudflared.log"
            log.write_text(f"{url}\nRegistered tunnel connection", encoding="utf-8")
            with patch.object(calibrazione, "ClientSession", return_value=sessione), \
                    patch.object(asyncio, "sleep", new_callable=AsyncMock):
                self.assertEqual(await calibrazione.attendi_tunnel(processo, log, lambda: False), url)
        self.assertEqual(get.call_count, 3)
        get.assert_called_with(url, allow_redirects=False)

    async def test_foto_privata_crop_valido_e_un_solo_salvataggio(self):
        area = asyncio.get_running_loop().create_future()
        jpeg = b"anteprima-test"
        precedente = (.1, .2, .9, .8)
        app = calibrazione.app_calibrazione(jpeg, "token-test", 42, area, precedente)
        with patch.object(calibrazione, "time", return_value=1000):
            async with TestClient(TestServer(app)) as client:
                for headers in ({}, dati_telegram(43, 1000), dati_telegram(42, 600)):
                    async with client.get("/foto", headers=headers) as risposta:
                        self.assertEqual(risposta.status, 403)
                    async with client.post("/area", headers=headers, json=precedente) as risposta:
                        self.assertEqual(risposta.status, 403)
                headers = dati_telegram(42, 1000)
                async with client.get("/foto", headers=headers) as risposta:
                    self.assertEqual(await risposta.read(), jpeg)
                    self.assertEqual(json.loads(risposta.headers["X-Area"]), list(precedente))
                    self.assertEqual(risposta.headers["Cache-Control"], "no-store")
                async with client.post("/area", headers=headers, json=[0, 0, .01, .01]) as risposta:
                    self.assertEqual(risposta.status, 400)
                    self.assertFalse(area.done())
                async with client.post("/area", headers=headers, json=precedente) as risposta:
                    self.assertEqual(await risposta.json(), {"ok": True})
                    self.assertEqual(area.result(), precedente)
                async with client.post("/area", headers=headers, json=[0, 0, 1, 1]) as risposta:
                    self.assertEqual(risposta.status, 409)
