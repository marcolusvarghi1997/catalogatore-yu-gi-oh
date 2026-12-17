"""Mini App temporanea per impostare il ritaglio Android a 60°."""

import asyncio
from contextlib import suppress
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from time import time

from aiohttp import ClientError, ClientSession, ClientTimeout, web

from acquisizione.area import valida_area
from acquisizione.webcam_windows import SILENZIOSO, eseguibile
from telegram.diretta import convalida_accesso, termina, vivo
from telegram.terminali import mostra_log


PAGINA = Path(__file__).with_name("calibrazione.html")
INTESTAZIONI = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def app_calibrazione(foto, token, chat_id, area_scelta, conferma_ricevuta, area_precedente=None):
    def autorizza(richiesta):
        dati = richiesta.headers.get("X-Telegram-Init-Data", "")
        if not convalida_accesso(dati, token, chat_id, int(time())):
            raise web.HTTPForbidden()

    async def pagina(_):
        return web.FileResponse(PAGINA, headers=INTESTAZIONI | {"X-Calibrazione": "60"})

    async def immagine(richiesta):
        autorizza(richiesta)
        return web.Response(body=foto, content_type="image/jpeg",
                            headers=INTESTAZIONI | {"X-Area": json.dumps(area_precedente)})

    async def salva(richiesta):
        autorizza(richiesta)
        try:
            area = valida_area(await richiesta.json())
        except ValueError as errore:
            raise web.HTTPBadRequest(text=str(errore)) from errore
        if area_scelta.done():
            if area_scelta.result() != area:
                raise web.HTTPConflict(text="Calibrazione già conclusa.")
        else:
            area_scelta.set_result(area)
        return web.json_response({"ok": True}, headers=INTESTAZIONI)

    async def conferma(richiesta):
        autorizza(richiesta)
        if not area_scelta.done():
            raise web.HTTPConflict(text="Nessun ritaglio da confermare.")
        conferma_ricevuta.set()
        return web.Response(status=204, headers=INTESTAZIONI)

    app = web.Application(client_max_size=1024)
    app.add_routes([web.get("/", pagina), web.get("/foto", immagine), web.post("/area", salva),
                    web.post("/conferma", conferma)])
    return app


def seleziona_area(foto, token, chat_id, annuncia, *, area_precedente=None, arresto_richiesto=lambda: False):
    anteprima = foto.copy()
    anteprima.thumbnail((1600, 1600))
    with BytesIO() as file:
        anteprima.save(file, "JPEG", quality=90)
        return asyncio.run(servi(file.getvalue(), token, chat_id, annuncia, area_precedente, arresto_richiesto))


async def attendi_tunnel(processo, log, arresto_richiesto):
    url = None
    try:
        async with asyncio.timeout(45), ClientSession(timeout=ClientTimeout(total=3)) as client:
            while True:
                if arresto_richiesto():
                    raise OSError("Calibrazione interrotta da /stopscan.")
                vivo((processo, log))
                if url is None:
                    uscita = log.read_bytes()
                    trovato = re.search(rb"https://[a-z0-9-]+\.trycloudflare\.com", uscita)
                    if trovato:
                        url = trovato[0].decode("ascii")
                if url:
                    try:
                        async with client.get(url, allow_redirects=False) as risposta:
                            if (risposta.status == 200 and risposta.headers.get("X-Calibrazione") == "60"
                                    and await risposta.read()):
                                return url
                    except (ClientError, TimeoutError):
                        pass
                await asyncio.sleep(.5)
    except TimeoutError:
        return None


async def servi(foto, token, chat_id, annuncia, area_precedente, arresto_richiesto):
    area = asyncio.get_running_loop().create_future()
    conferma_ricevuta = asyncio.Event()
    runner = web.AppRunner(app_calibrazione(foto, token, chat_id, area, conferma_ricevuta, area_precedente),
                           access_log=None, shutdown_timeout=2)
    cloudflared = eseguibile("cloudflared")
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        locale = f"http://127.0.0.1:{runner.addresses[0][1]}"
        with TemporaryDirectory(prefix="catalogatore-calibrazione-") as directory:
            log = Path(directory) / "cloudflared.log"
            with log.open("wb") as file:
                proc = subprocess.Popen([cloudflared, "tunnel", "--no-autoupdate", "--protocol", "http2",
                                         "--url", locale], stdin=subprocess.DEVNULL, stdout=file, stderr=file,
                                        creationflags=SILENZIOSO, cwd=directory)
            terminale = mostra_log("Calibrazione - cloudflared", log)
            try:
                url = await attendi_tunnel(proc, log, arresto_richiesto)
                if url is None:
                    return None
                await asyncio.to_thread(annuncia, url)
                async with asyncio.timeout(300):
                    while True:
                        if arresto_richiesto():
                            raise OSError("Calibrazione interrotta da /stopscan.")
                        vivo((proc, log))
                        esiti, _ = await asyncio.wait((area,), timeout=.5)
                        if esiti:
                            break
            except TimeoutError as errore:
                raise OSError("Tempo della calibrazione scaduto.") from errore
            else:
                # Il tunnel deve restare aperto finché il browser riceve la risposta al salvataggio.
                with suppress(TimeoutError):
                    await asyncio.wait_for(conferma_ricevuta.wait(), timeout=5)
                return area.result()
            finally:
                termina(proc)
                if terminale is not None:
                    termina(terminale)
    finally:
        await runner.cleanup()
