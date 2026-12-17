import asyncio
import hmac
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from urllib.parse import urlencode

from aiohttp import ClientConnectionError, ClientConnectorDNSError, ClientSession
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
        estranea = MagicMock()
        estranea.__aenter__.return_value = Mock(status=200, headers={})
        pronta.__aenter__.return_value = Mock(status=200, headers={"X-Calibrazione": "60"},
                                             read=AsyncMock(return_value=calibrazione.PAGINA.read_bytes() + b"\n"))
        sessione = MagicMock()
        get = Mock(side_effect=[non_raggiungibile, gateway, estranea, pronta])
        sessione.__aenter__.return_value.get = get
        with TemporaryDirectory() as directory:
            log = Path(directory) / "cloudflared.log"
            log.write_text(url, encoding="utf-8")
            with patch.object(calibrazione, "ClientSession", return_value=sessione), \
                    patch.object(asyncio, "sleep", new_callable=AsyncMock):
                self.assertEqual(await calibrazione.attendi_tunnel(processo, log, lambda: False), url)
        self.assertEqual(get.call_count, 4)
        get.assert_called_with(url, allow_redirects=False)

    async def test_dns_inesistente_non_pubblica_neanche_un_tunnel_registrato(self):
        url = "https://crop.trycloudflare.com"
        processo = Mock()
        processo.poll.return_value = None
        with TemporaryDirectory() as directory:
            log = Path(directory) / "cloudflared.log"
            log.write_text(url + "\nRegistered tunnel connection")
            with patch.object(ClientSession, "get", side_effect=ClientConnectorDNSError(Mock(), OSError("DNS"))) as get, \
                    patch.object(asyncio, "sleep", side_effect=TimeoutError):
                self.assertIsNone(await calibrazione.attendi_tunnel(processo, log, lambda: False))
            get.assert_called_once_with(url, allow_redirects=False)

    async def test_foto_privata_crop_valido_e_un_solo_salvataggio(self):
        area = asyncio.get_running_loop().create_future()
        conferma = asyncio.Event()
        jpeg = b"anteprima-test"
        precedente = (.1, .2, .9, .8)
        app = calibrazione.app_calibrazione(jpeg, "token-test", 42, area, conferma, precedente)
        with patch.object(calibrazione, "time", return_value=1000):
            async with TestClient(TestServer(app)) as client:
                async with client.get("/") as risposta:
                    self.assertEqual(risposta.headers["X-Calibrazione"], "60")
                    self.assertEqual(await risposta.read(), calibrazione.PAGINA.read_bytes())
                for headers in ({}, dati_telegram(43, 1000), dati_telegram(42, 600)):
                    async with client.get("/foto", headers=headers) as risposta:
                        self.assertEqual(risposta.status, 403)
                    async with client.post("/area", headers=headers, json=precedente) as risposta:
                        self.assertEqual(risposta.status, 403)
                    async with client.post("/conferma", headers=headers) as risposta:
                        self.assertEqual(risposta.status, 403)
                headers = dati_telegram(42, 1000)
                async with client.post("/conferma", headers=headers) as risposta:
                    self.assertEqual(risposta.status, 409)
                async with client.get("/foto", headers=headers) as risposta:
                    self.assertEqual(await risposta.read(), jpeg)
                    self.assertEqual(json.loads(risposta.headers["X-Area"]), list(precedente))
                    self.assertEqual(risposta.headers["Cache-Control"], "no-store")
                async with client.post("/area", headers=headers, json=[0, 0, .01, .01]) as risposta:
                    self.assertEqual(risposta.status, 400)
                    self.assertFalse(area.done())
                for _ in range(2):
                    async with client.post("/area", headers=headers, json=precedente) as risposta:
                        self.assertEqual(await risposta.json(), {"ok": True})
                        self.assertEqual(area.result(), precedente)
                async with client.post("/area", headers=headers, json=[0, 0, 1, 1]) as risposta:
                    self.assertEqual(risposta.status, 409)
                self.assertFalse(conferma.is_set())
                async with client.post("/conferma", headers=headers) as risposta:
                    self.assertEqual(risposta.status, 204)
                self.assertTrue(conferma.is_set())

    async def test_il_tunnel_si_chiude_dopo_la_conferma_del_browser(self):
        loop = asyncio.get_running_loop()
        annunciato = loop.create_future()
        processo = Mock()
        processo.poll.return_value = None
        area = (.1, .2, .9, .8)
        headers = dati_telegram(42, 1000)

        def annuncia(url):
            loop.call_soon_threadsafe(annunciato.set_result, url)

        with patch.object(calibrazione, "time", return_value=1000), \
                patch.object(calibrazione, "eseguibile", return_value="cloudflared"), \
                patch.object(calibrazione.subprocess, "Popen", return_value=processo) as popen, \
                patch.object(calibrazione, "mostra_log", return_value=None), \
                patch.object(calibrazione, "attendi_tunnel") as attendi:
            attendi.side_effect = lambda *_: popen.call_args.args[0][-1]
            servizio = asyncio.create_task(calibrazione.servi(b"foto", "token-test", 42, annuncia, None, lambda: False))
            try:
                url = await asyncio.wait_for(annunciato, timeout=2)
                async with ClientSession() as client:
                    async with client.post(f"{url}/area", headers=headers, json=area) as risposta:
                        self.assertEqual(await risposta.json(), {"ok": True})
                    conclusi, _ = await asyncio.wait((servizio,), timeout=.05)
                    self.assertFalse(conclusi)
                    processo.terminate.assert_not_called()
                    async with client.post(f"{url}/conferma", headers=headers) as risposta:
                        self.assertEqual(risposta.status, 204)
                self.assertEqual(await asyncio.wait_for(servizio, timeout=2), area)
                processo.terminate.assert_called_once_with()
            finally:
                servizio.cancel()
                await asyncio.gather(servizio, return_exceptions=True)
