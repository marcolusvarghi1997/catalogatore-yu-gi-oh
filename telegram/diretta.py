"""Diretta H.264 della webcam Windows, accessibile dalla Mini App Telegram."""

import asyncio
from contextlib import ExitStack, suppress
import hmac
import json
from pathlib import Path
import re
from secrets import token_urlsafe
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, time
from urllib.parse import parse_qsl

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, web

from acquisizione.webcam_windows import (
    FILTRO_ORIENTAMENTO, SILENZIOSO, errore_webcam, eseguibile, ingresso_webcam, snapshot,
)
from telegram.terminali import mostra_log, processi_legati_al_bot

SITO = Path(__file__).with_name("live.html")
INATTIVITA = 60


def convalida_accesso(dati, token, utente, adesso):
    try:
        coppie = parse_qsl(dati, strict_parsing=True, max_num_fields=20)
        parametri = dict(coppie)
        if len(parametri) != len(coppie):
            return False
        firma = parametri.pop("hash")
        testo = "\n".join(f"{k}={v}" for k, v in sorted(parametri.items()))
        chiave = hmac.digest(b"WebAppData", token.encode(), "sha256")
        attesa = hmac.digest(chiave, testo.encode(), "sha256").hex()
        if not re.fullmatch(r"[a-f0-9]{64}", firma) or not hmac.compare_digest(attesa, firma):
            return False
        return (0 <= adesso - int(parametri["auth_date"]) <= 300
                and json.loads(parametri["user"])["id"] == utente)
    except (ValueError, KeyError, TypeError):
        return False


def porta_locale():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Diretta:
    def __init__(self, token, utente):
        self.token = token
        self.utente = utente
        self.lavoro = None
        self.fine = Event()
        self.pronto = Event()
        self.url = None
        self.rtsp = None
        self.errore = ""
        self.profilo = ""
        self.spettatori = 0

    def avvia(self):
        if self.lavoro is None or not self.lavoro.is_alive():
            self.errore = ""
            self.pronto.clear()
            self.fine.clear()
            self.lavoro = Thread(target=self._esegui, name="webcam-live", daemon=True)
            self.lavoro.start()
        self.pronto.wait(40)
        if not self.url:
            errore = self.errore
            self.ferma()
            raise OSError(errore or self.errore or "Il collegamento HTTPS della webcam non è pronto.")
        return self.url

    def ferma(self):
        self.fine.set()
        if self.lavoro is not None:
            self.lavoro.join(5)

    def stato(self):
        if self.url:
            return f"In diretta · {self.profilo}\nSpettatori · {self.spettatori}"
        if self.lavoro and self.lavoro.is_alive():
            return "Avvio in corso."
        return self.errore or "Diretta spenta."

    def snapshot(self):
        return snapshot(self.rtsp)

    def _esegui(self):
        try:
            asyncio.run(self._servi())
        except (OSError, ValueError, TimeoutError, ClientError) as errore:
            self.errore = str(errore) or "Avvio o connessione webcam scaduti."
        finally:
            self.rtsp = self.url = None
            self.pronto.set()

    async def _servi(self):
        ingresso, nome, risoluzione, fps = ingresso_webcam(eseguibile("ffmpeg"))
        go2rtc = eseguibile("go2rtc", "go2rtc_windows_amd64")
        cloudflared = eseguibile("cloudflared")
        self.profilo = f"{nome} · {risoluzione} a {fps} FPS"
        self.spettatori = 0
        ultima_visita = monotonic()
        sessione = token_urlsafe(32)
        scadenza_sessione = 0
        connessioni = 0
        porta_api, porta_rtsp = porta_locale(), porta_locale()
        while porta_rtsp == porta_api:
            porta_rtsp = porta_locale()
        api = f"http://127.0.0.1:{porta_api}"
        rtsp = f"rtsp://127.0.0.1:{porta_rtsp}/usb"

        async with ClientSession(timeout=ClientTimeout(total=5)) as client:
            async def pagina(_):
                return web.FileResponse(SITO, headers={"Cache-Control": "no-store",
                                                       "Referrer-Policy": "no-referrer"})

            async def login(richiesta):
                nonlocal scadenza_sessione
                if not convalida_accesso(await richiesta.text(), self.token, self.utente, int(time())):
                    raise web.HTTPForbidden()
                scadenza_sessione = monotonic() + 3600
                return web.json_response({"accesso": sessione}, headers={"Cache-Control": "no-store"})

            async def lettore(_):
                async with client.get(api + "/video-rtc.js") as risposta:
                    risposta.raise_for_status()
                    return web.Response(body=await risposta.read(), content_type="application/javascript",
                                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

            async def video(richiesta):
                nonlocal ultima_visita, connessioni
                if connessioni >= 8:
                    raise web.HTTPServiceUnavailable()
                pubblico = web.WebSocketResponse(heartbeat=10, max_msg_size=4096)
                connessioni += 1
                autorizzato = False
                try:
                    await pubblico.prepare(richiesta)
                    negoziazione = await asyncio.wait_for(pubblico.receive_json(), timeout=5)
                    accesso = negoziazione.get("accesso") if isinstance(negoziazione, dict) else None
                    if (not isinstance(accesso, str) or monotonic() >= scadenza_sessione
                            or not hmac.compare_digest(accesso.encode(), sessione.encode())
                            or negoziazione.get("type") != "mse" or self.spettatori >= 4):
                        await pubblico.close(code=1008)
                        return pubblico
                    autorizzato = True
                    self.spettatori += 1
                    async with client.ws_connect(api + "/api/ws?src=usb", max_msg_size=4194304) as interno:
                        await interno.send_json({"type": "mse"})

                        async def inoltra():
                            async for evento in interno:
                                if evento.type == WSMsgType.BINARY:
                                    await asyncio.wait_for(pubblico.send_bytes(evento.data), timeout=5)
                                elif evento.type == WSMsgType.TEXT:
                                    await pubblico.send_str(evento.data)

                        async def attendi_chiusura():
                            async for _ in pubblico:
                                pass

                        operazioni = [asyncio.create_task(inoltra()), asyncio.create_task(attendi_chiusura())]
                        try:
                            await asyncio.wait(operazioni, return_when=asyncio.FIRST_COMPLETED)
                        finally:
                            for operazione in operazioni:
                                operazione.cancel()
                            await asyncio.gather(*operazioni, return_exceptions=True)
                except (ClientError, OSError, TypeError, ValueError, TimeoutError):
                    pass
                finally:
                    connessioni -= 1
                    if autorizzato:
                        self.spettatori -= 1
                        ultima_visita = monotonic()
                    if pubblico.prepared:
                        await pubblico.close()
                return pubblico

            app = web.Application(client_max_size=4096)
            app.add_routes([web.get("/", pagina), web.post("/sessione", login),
                            web.get("/video-rtc.js", lettore), web.get("/video", video)])
            runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
            await runner.setup()
            try:
                await web.TCPSite(runner, "127.0.0.1", 0).start()
                locale = f"http://127.0.0.1:{runner.addresses[0][1]}"
                with (TemporaryDirectory(prefix="catalogatore-live-") as directory,
                      processi_legati_al_bot() as collega, ExitStack() as processi):
                    cartella = Path(directory)
                    config = cartella / "go2rtc.json"
                    config.write_text(json.dumps({
                        "api": {"listen": f"127.0.0.1:{porta_api}"},
                        "rtsp": {"listen": f"127.0.0.1:{porta_rtsp}"},
                        "webrtc": {"listen": ""}, "srtp": {"listen": ""}, "rtmp": {"listen": ""},
                        "streams": {"usb": []},
                    }), encoding="utf-8")

                    def avvia_processo(comando, nome):
                        log = cartella / (nome + ".log")
                        with log.open("wb") as file:
                            proc = subprocess.Popen(comando, stdin=subprocess.DEVNULL, stdout=file, stderr=file,
                                                    creationflags=SILENZIOSO, cwd=cartella)
                        processi.callback(termina, proc)
                        collega(proc)
                        if terminale := mostra_log(f"Webcam - {nome}", log):
                            processi.callback(termina, terminale)
                            collega(terminale)
                        return proc, log

                    async def attendi(condizione, secondi):
                        scadenza = monotonic() + secondi
                        while not self.fine.is_set() and monotonic() < scadenza:
                            if risultato := await condizione():
                                return risultato
                            await asyncio.sleep(.2)
                        raise OSError("Avvio della diretta interrotto o scaduto.")

                    server = avvia_processo([go2rtc, "-config", str(config)], "go2rtc")

                    async def rete_locale():
                        vivo(server)
                        try:
                            async with client.get(api + "/api/streams") as risposta:
                                return risposta.ok
                        except ClientError:
                            return False

                    await attendi(rete_locale, 5)
                    progresso = cartella / "progresso"
                    encoder = avvia_processo(ingresso + [
                        "-loglevel", "info", "-stats_period", "2",
                        "-an", "-vf", FILTRO_ORIENTAMENTO, "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast",
                        "-tune", "zerolatency",
                        "-pix_fmt", "yuv420p", "-g", str(max(1, fps // 2)), "-b:v", "3500k", "-maxrate", "5000k",
                        "-bufsize", "1500k", "-progress", str(progresso), "-f", "rtsp", "-rtsp_transport", "tcp", rtsp,
                    ], "ffmpeg")

                    async def video_disponibile():
                        vivo(encoder)
                        return progresso.is_file() and progresso.stat().st_size > 0

                    await attendi(video_disponibile, 6)
                    tunnel = avvia_processo([cloudflared, "tunnel", "--no-autoupdate", "--protocol", "http2",
                                             "--url", locale], "cloudflared")

                    async def url_tunnel():
                        vivo(tunnel)
                        log = tunnel[1].read_bytes()
                        trovato = re.search(rb"https://[a-z0-9-]+\.trycloudflare\.com", log)
                        if trovato and b"Registered tunnel connection" in log:
                            url = trovato[0].decode()
                            try:
                                async with client.get(url + "/", timeout=ClientTimeout(total=2)) as risposta:
                                    if risposta.ok:
                                        return url
                            except (ClientError, TimeoutError):
                                pass
                        return None

                    self.url = await attendi(url_tunnel, 20)
                    self.rtsp = rtsp
                    self.pronto.set()
                    ultima_visita = monotonic()
                    ultimo_fotogramma = ultima_visita
                    dimensione = progresso.stat().st_size
                    while not self.fine.is_set():
                        for processo in (server, encoder, tunnel):
                            vivo(processo)
                        aggiornata = progresso.stat().st_size
                        if aggiornata > dimensione:
                            dimensione = aggiornata
                            ultimo_fotogramma = monotonic()
                        if monotonic() - ultimo_fotogramma > 12:
                            raise OSError("La webcam ha smesso di inviare fotogrammi.")
                        if self.spettatori == 0 and monotonic() - ultima_visita >= INATTIVITA:
                            self.errore = "Diretta terminata per inattività."
                            break
                        await asyncio.sleep(.2)
            finally:
                await runner.cleanup()


def termina(processo):
    if processo.poll() is None:
        with suppress(ProcessLookupError):
            processo.terminate()
        try:
            processo.wait(timeout=1)
        except subprocess.TimeoutExpired:
            processo.kill()
            processo.wait(timeout=2)


def vivo(processo):
    proc, log = processo
    if proc.poll() is not None:
        dettagli = log.read_bytes()[-1024:].decode(errors="replace").strip()
        errore = errore_webcam(dettagli) if log.stem == "ffmpeg" else None
        raise OSError(errore or f"{log.stem} si è arrestato. {dettagli[-500:]}")
