import io
import json
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime
from functools import partial
import os
from html import unescape
from multiprocessing import get_context
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import ANY, MagicMock, Mock, call, patch
from urllib.error import HTTPError, URLError

import requests
from PIL import Image

import ciclo_scansione as ciclo
from accesso_scanner import PrecedenzaScansione, accesso_scansione, accesso_secondario, richiesta_foto
from acquisizione.test_qualita import foto_di_carta
from archivio.foto import MOTIVO_FOTO_RECUPERO, salva_foto
from archivio.stato import salva_lavoro
from ciclo_scansione import Sessione
from elabora_scansioni import elabora_scansione
from minimonitor import counter
from telegram import bot, terminali


def jpeg_di_prova():
    with io.BytesIO() as file:
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (40, 30), "green").save(file, format="JPEG", quality=100, exif=exif)
        return file.getvalue()


def ricerca_prezzi_lenta(avviata, riprendi, invio, preventivi, prezzi, automatica):
    def aggiorna_valori(cache, *, pubblica):
        cache["pid"] = os.getpid()
        avviata.set()
        if not riprendi.wait(15):
            raise TimeoutError("Il test non ha sbloccato la ricerca prezzi.")
        return pubblica({"000001": "preventivo"}), 1

    with patch("catalogo.manutenzione.aggiorna_valori", side_effect=aggiorna_valori):
        bot.esegui_aggiornamento_prezzi(invio, preventivi, prezzi, automatica)


def acquisizione_finta(_scatola, _totale, _arresto, invio, _calibrazione):
    with invio:
        invio.send({"message_id": 42, "date": 100})
        invio.send(True)
        invio.send(os.getpid())


class TestBot(TestCase):
    def setUp(self):
        self.dati = Path(self.enterContext(TemporaryDirectory()))
        self.coda = self.dati / "telegram_foto"
        self.cursore = self.dati / "telegram_cursore.json"
        self.errori = self.dati / "errori.jsonl"
        self.enterContext(patch.multiple(bot, DATI=self.dati, CARTELLA_CODA_FOTO=self.coda,
                                         CODA_FINE_SCANSIONI=self.dati / "fine_scansioni",
                                         CODA_ARCHIVIAZIONI=self.dati / "archiviazioni",
                                         REGISTRO_CARTE_CHAT=self.dati / "carte_chat",
                                         CURSORE=self.cursore, FILE_ERRORI=self.errori,
                                         RESET_IN_CORSO=self.dati / "azzera_catalogo.json",
                                         FILE_STATO=self.dati / "stato.json", COUNT_FILE=self.dati / "conteggio.txt",
                                         PENDENTE=self.dati / "pendente.json"))
        self.enterContext(patch.object(bot, "FILE_CATALOGO", self.dati / "catalogo.csv"))
        self.enterContext(patch("archivio.foto.CARTELLA_CODA_FOTO", self.coda))
        self.enterContext(patch("archivio.foto.PROGRESSIVO_SCANSIONI", self.dati / "progressivo.json"))
        self.enterContext(redirect_stderr(io.StringIO()))

    def prepara_pulsanti(self):
        dati_carte = self.dati / "cardinfo.json"
        bot.scrivi_json(dati_carte, {"data": [
            {"id": 12345678, "name": "Kuriboh",
             "card_sets": [{"set_code": codice} for codice in ("PRV-EN001", "PRV-EN001", "PRV-EN002")]},
            {"id": 87654321, "name": "Mago Nero",
             "card_sets": [{"set_code": f"ALT-EN00{i}"} for i in range(1, 5)]},
        ]})
        self.enterContext(patch.object(bot, "cataloghi_predefiniti", return_value=[dati_carte]))
        locale = bot.CatalogoLocale(self.dati / "catalogo.csv")
        self.enterContext(patch.object(bot, "FILE_CATALOGO", locale.percorso))
        return locale

    def registra_foto_per_pulsanti(self, locale, identificativo, **campi):
        nome = f"SCT01_20261202-100000_ND_{identificativo}.jpg"
        foto = self.dati / "foto" / "SCT01" / nome
        foto.parent.mkdir(parents=True, exist_ok=True)
        foto.write_bytes(jpeg_di_prova())
        locale.registra({"ID scansione": identificativo, "Scatola": "SCT01", "File foto": nome} | campi)
        return foto

    def test_inoltro_mostra_tutte_le_opzioni_distinte_e_la_scelta_incompleta(self):
        locale = self.prepara_pulsanti()
        casi = (
            ({"Nome carta": "Kuriboh", "Passcode": "12345678"}, ["PRV-EN001", "PRV-EN002"]),
            ({"Nome carta": "Mago Nero", "Passcode": "87654321"}, [f"ALT-EN00{i}" for i in range(1, 5)]),
            ({"Codice set": "PRV-EN001"}, ["Kuriboh · 12345678"]),
            ({"Nome carta": "Kuriboh", "Passcode": "87654321"}, []),
            ({}, []),
        )
        risposta = Mock(status_code=200)
        risposta.json.return_value = {"ok": True}
        with patch.object(bot.requests, "post", return_value=risposta) as invia:
            for i, (campi, attesi) in enumerate(casi, 1):
                with self.subTest(campi=campi):
                    identificativo = f"{i:06d}"
                    foto = self.registra_foto_per_pulsanti(locale, identificativo, **campi)
                    bot.accoda_foto(foto.name)
                    bot.inoltra_foto("99:token-finto", 123)
                    dati = invia.call_args.kwargs["data"]
                    tastiera = json.loads(dati.get("reply_markup", "{}")).get("inline_keyboard", [])
                    self.assertEqual([riga[0]["text"] for riga in tastiera],
                                     [*attesi, "Compila a mano", "📥 Archivia con dato mancante", "🟨 Da riguardare"])
                    self.assertIn("Scegli · " if attesi else "Manca · ", dati["caption"])
                    self.assertNotIn("Rispondi", dati["caption"])
                    self.assertTrue(all(len(riga[0]["callback_data"].encode()) <= 64 for riga in tastiera))
                    self.assertTrue((self.coda / f"{foto.name}.inviata").is_file())

    def test_pulsanti_ocr_compilano_la_bozza_anche_con_codice_set_fuori_catalogo(self):
        locale = self.prepara_pulsanti()
        identificativo = "000001"
        pendente = {"id": identificativo, "scatola": "SCT01", "destinazione": "locale",
                    "data": "2026-12-05T14:00:00+01:00", "durata": 1, "revisione_telegram": True}
        lavoro = salva_lavoro(bot.PENDENTE, pendente, {60: jpeg_di_prova()})
        letture = {"Codice set OCR": "FUORI-IT001", "Passcode OCR": "01234567",
                   "Dettaglio OCR (JSON)": json.dumps([{
                       "angolo": 60, "righe": [["KURIBOH", .93], ["Effetto", .99]],
                       "coordinate": [["KURIBOH", .19, .10], ["Effetto", .19, .67]],
                   }])}
        with patch("elabora_scansioni.riconosci_carta", return_value=(letture, [], "Carta da verificare", False)):
            riga, _ = elabora_scansione(lavoro, Mock(), locale, None, bot.accoda_foto)
        bozza = bot.bozza_foto(riga["File foto"])
        self.assertTrue(bozza.is_file())
        riga, opzioni = bot.verifica_foto(identificativo, riga["File foto"])
        tasti = opzioni["tastiera"]["inline_keyboard"]
        self.assertEqual([riga[0]["text"] for riga in tasti[-4:]], [
            "🗑 Scarta scansione", "OCR · Nome carta · KURIBOH",
            "OCR · Codice set · FUORI-IT001", "OCR · Codice univoco carta · 01234567",
        ])
        self.assertTrue(all(len(riga[0]["callback_data"].encode()) <= 64 for riga in tasti[-3:]))

        foto = {"chat": {"id": 123, "type": "private"}, "message_id": 81, "date": 100,
                "photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True},
                "caption": f"ID scansione · {identificativo}", "reply_markup": opzioni["tastiera"]}
        azioni = deque(riga[0]["callback_data"] for riga in tasti[-3:])
        didascalie = []
        modifiche = Queue()
        risposte = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                if risposte:
                    modifiche.get(timeout=8)
                if not azioni:
                    raise KeyboardInterrupt
                return [{"update_id": len(didascalie) + 1, "callback_query": {
                    "id": str(len(didascalie) + 1), "from": {"id": 123}, "data": azioni.popleft(), "message": dict(foto),
                }}]
            if metodo == "answerCallbackQuery":
                risposte.append(payload["text"])
            if metodo == "editMessageCaption":
                self.assertEqual(payload["message_id"], 81)
                foto.update(caption=payload["caption"], reply_markup=payload["reply_markup"])
                didascalie.append(payload["caption"])
                modifiche.put(None)

        google = Mock()
        google.leggi.return_value = bot.COLONNE, {}
        with patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "inoltra_foto"), \
                patch.object(bot.CatalogoGoogle, "da_ambiente", return_value=google):
            self.assertEqual(bot.ascolta("99:token-finto", 123), 0)
        self.assertFalse(bozza.exists())
        self.assertEqual(locale.leggi()[1][identificativo][1:4], ["KURIBOH", "FUORI-IT001", "01234567"])
        self.assertEqual(risposte, ["Lettura OCR in salvataggio…"] * 3)
        self.assertEqual(len(didascalie), 3)
        self.assertIn("Nome carta · KURIBOH", didascalie[0])
        self.assertIn("Codice set · FUORI-IT001", didascalie[1])
        self.assertIn("Carta archiviata", didascalie[2])
        self.assertEqual(foto["reply_markup"], bot.tastiera_elimina())

    def test_ocr_accodato_riprova_dopo_una_sincronizzazione_e_ignora_una_foto_obsoleta(self):
        locale = self.prepara_pulsanti()
        identificativo = "000001"
        jpeg = self.registra_foto_per_pulsanti(locale, identificativo, **{"Codice set OCR": "FUORI-IT001"})
        riga, opzioni = bot.verifica_foto(identificativo, jpeg.name)
        tasto = next(t["callback_data"] for r in opzioni["tastiera"]["inline_keyboard"] for t in r
                     if t["callback_data"].startswith("ocr:"))
        foto = {"message_id": 81, "photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True},
                "caption": f"ID scansione · {identificativo}", "reply_markup": opzioni["tastiera"]}
        with patch.object(bot, "completa_foto", side_effect=[bot.CatalogoOccupato(), (None, False)]) as completa, \
                patch.object(bot, "ultima_sincronizzazione", return_value=0) as ultima, \
                patch.object(bot, "api_telegram") as api:
            for _ in range(2):
                self.assertEqual(bot.compila_foto_da_ocr("99:token-finto", 123, foto, tasto[4:]), "")
            completa.assert_not_called()
            api.assert_not_called()
            percorso, = bot.CODA_ARCHIVIAZIONI.glob("*.json")
            bot.inoltra_archiviazioni("99:token-finto", 123)
            bot.inoltra_archiviazioni("99:token-finto", 123)
            completa.assert_called_once()
            ultima.return_value = bot.leggi_json(percorso)["ritenta_dopo_sync"] + 1
            bot.inoltra_archiviazioni("99:token-finto", 123)
            self.assertFalse(percorso.exists())
            self.assertEqual(completa.call_count, 2)
            self.assertEqual(api.call_args.args[1], "editMessageCaption")

            bot.compila_foto_da_ocr("99:token-finto", 123, foto, tasto[4:])
            with patch.object(bot, "riga_foto", return_value=dict(riga, **{"File foto": "ALTRO_000001.jpg"})):
                bot.inoltra_archiviazioni("99:token-finto", 123)
            self.assertEqual(completa.call_count, 2)
            self.assertFalse(percorso.exists())

    def test_ocr_accodato_si_conclude_se_la_foto_in_chat_e_stata_cancellata(self):
        locale = self.prepara_pulsanti()
        identificativo = "000001"
        jpeg = self.registra_foto_per_pulsanti(locale, identificativo, **{"Codice set OCR": "FUORI-IT001"})
        _, opzioni = bot.verifica_foto(identificativo, jpeg.name)
        tasto = next(t["callback_data"] for r in opzioni["tastiera"]["inline_keyboard"] for t in r
                     if t["callback_data"].startswith("ocr:"))
        foto = {"message_id": 81, "photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True},
                "caption": f"ID scansione · {identificativo}", "reply_markup": opzioni["tastiera"]}
        bot.compila_foto_da_ocr("99:token-finto", 123, foto, tasto[4:])
        percorso, = bot.CODA_ARCHIVIAZIONI.glob("*.json")
        google = Mock()
        google.leggi.return_value = bot.COLONNE, {}
        url = "https://example.com/editMessageCaption"
        assente = io.BytesIO(b'{"description": "Bad Request: message to edit not found"}')
        risposte = [HTTPError(url, 503, "Service Unavailable", {}, None),
                    HTTPError(url, 400, "Bad Request", {}, assente)]
        with patch.object(bot.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(bot, "urlopen", side_effect=risposte) as invia, patch.object(bot, "registra_problema") as errore:
            bot.inoltra_archiviazioni("99:token-finto", 123)
            self.assertTrue(percorso.is_file())
            self.assertEqual(bot.riga_foto(identificativo)["Codice set"], "FUORI-IT001")
            bot.inoltra_archiviazioni("99:token-finto", 123)
            self.assertFalse(percorso.exists())
            bot.inoltra_archiviazioni("99:token-finto", 123)
            self.assertEqual(invia.call_count, 2)
            errore.assert_called_once()

    def test_rivedi_riapre_la_foto_e_permette_di_escludere_e_ripristinare(self):
        locale = self.prepara_pulsanti()
        identificativo = "000001"
        jpeg = self.registra_foto_per_pulsanti(locale, identificativo, **{"Nome carta": "Kuriboh"})
        chat = {"id": 123, "type": "private"}
        autore = {"id": 99, "is_bot": True}
        lista = {"chat": chat, "from": autore, "message_id": 40}
        foto = {"chat": chat, "from": autore, "message_id": 41, "photo": [{"file_id": "foto"}],
                "caption": f"ID scansione · {identificativo}"}
        passaggi = deque(("comando", "apririvedi:", ":escludi:", ":ripristina:"))
        stati = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "sendMessage":
                lista.update(reply_markup=payload["reply_markup"])
                return lista
            if metodo == "editMessageCaption":
                foto.update(caption=payload["caption"], reply_markup=payload["reply_markup"])
                stati.append(locale.scaricate_totali())
            if metodo == "getUpdates":
                if not passaggi:
                    raise KeyboardInterrupt
                passo = passaggi.popleft()
                id_update = 4 - len(passaggi)
                if passo == "comando":
                    return [{"update_id": id_update, "message": {"chat": chat, "text": "/rivedi", "message_id": 50}}]
                origine = lista if passo == "apririvedi:" else foto
                dato = next(p["callback_data"] for r in origine["reply_markup"]["inline_keyboard"] for p in r
                            if passo in p["callback_data"])
                return [{"update_id": id_update, "callback_query": {
                    "id": str(id_update), "from": {"id": 123}, "data": dato, "message": dict(origine),
                }}]

        def anteprima(*_args, tastiera):
            foto["reply_markup"] = tastiera
            risposta = Mock()
            risposta.json.return_value = {"ok": True, "result": foto}
            return risposta

        with patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "foto_scansione", return_value=jpeg), \
                patch.object(bot, "invia_anteprima_archiviata", side_effect=anteprima):
            self.assertEqual(bot.ascolta("99:token-finto", 123), 0)
        self.assertEqual(stati, [0, 1])
        self.assertTrue(jpeg.is_file())
        self.assertIn("Copia ripristinata", foto["caption"])

    def test_scarta_o_archivia_solo_dopo_la_scelta_sulla_bozza_ocr(self):
        locale = self.prepara_pulsanti()
        for identificativo, scelta in (("000001", "scarta"), ("000002", "-")):
            with self.subTest(scelta=scelta):
                pendente = {"id": identificativo, "scatola": "SCT01", "destinazione": "locale",
                            "data": "2026-12-05T14:00:00+01:00", "durata": 1, "revisione_telegram": True}
                lavoro = salva_lavoro(bot.PENDENTE, pendente, {60: jpeg_di_prova()})
                with patch("elabora_scansioni.riconosci_carta", return_value=({}, [], "Carta sconosciuta", False)):
                    riga, _ = elabora_scansione(lavoro, Mock(), locale, None, bot.accoda_foto)
                self.assertNotIn(identificativo, locale.leggi()[1])
                nome = riga["File foto"]
                bozza = bot.bozza_foto(nome)
                jpeg = self.dati / "foto" / "SCT01" / nome
                self.assertTrue(bozza.is_file())
                self.assertTrue(bozza.with_suffix(".jpeg").is_file())
                self.assertFalse(jpeg.exists())
                self.assertFalse(lavoro.exists())

                con_anteprima = Mock(status_code=200)
                con_anteprima.json.return_value = {"ok": True}
                with patch.object(bot.requests, "post", return_value=con_anteprima) as invia:
                    bot.inoltra_foto("99:token-finto", 123)
                tastiera = json.loads(invia.call_args.kwargs["data"]["reply_markup"])
                azione = next(tasto["callback_data"] for riga in tastiera["inline_keyboard"] for tasto in riga
                              if f":{scelta}:-:" in tasto["callback_data"])
                foto = {"message_id": int(identificativo), "photo": [{"file_id": "foto"}],
                        "from": {"id": 99, "is_bot": True}, "caption": f"ID scansione · {identificativo}",
                        "reply_markup": tastiera}
                with patch.object(bot, "api_telegram") as api, patch.object(bot.CatalogoGoogle, "da_ambiente") as google:
                    self.assertIsNone(bot.archivia_foto_con_pulsante("99:token-finto", 123, foto,
                                                                      azione.partition(":")[2]))
                    bot.inoltra_archiviazioni("99:token-finto", 123)
                google.assert_not_called()
                api.assert_called_once_with("99:token-finto", "deleteMessage",
                                            {"chat_id": 123, "message_id": int(identificativo)})
                self.assertFalse(bozza.exists())
                self.assertFalse(bozza.with_suffix(".jpeg").exists())
                self.assertEqual(identificativo in locale.leggi()[1], scelta != "scarta")
                self.assertEqual(jpeg.exists(), scelta != "scarta")
                if scelta == "scarta":
                    self.assertFalse(list(self.coda.glob(f"{nome}.*")))
                    self.assertEqual(bot.riga_foto(identificativo), {})

    def test_elimina_solo_i_comandi_eseguiti_e_i_messaggi_del_bot_scelti(self):
        chat = {"id": 123, "type": "private"}
        comandi = [
            {"text": "testo"}, {"photo": [{"file_id": "a"}]}, {"text": "/help"}, {"text": "/live"},
            {"text": "/motore"}, {"text": "/stepper", "date": 98}, {"text": "/stepper", "chat": {"id": 456, "type": "private"}},
        ]
        aggiornamenti = [
            {"update_id": i, "message": {"chat": chat, "message_id": i, "date": 100, **comando}}
            for i, comando in enumerate(comandi, 1)
        ]
        locale = self.prepara_pulsanti()
        jpeg = self.registra_foto_per_pulsanti(locale, "000001", **{
            "Nome carta": "Kuriboh", "Codice set": "PRV-EN001", "Passcode": "12345678",
        })
        prima = locale.percorso.read_bytes()
        _, opzioni = bot.verifica_foto("000001", jpeg.name)
        with patch.object(bot.requests, "post") as invia, jpeg.open("rb") as file:
            bot.invia_foto("99:token-finto", 123, jpeg.name, file, "ID scansione · 000001", **opzioni)
        markup = json.loads(invia.call_args.kwargs["data"]["reply_markup"])
        self.assertEqual(markup["inline_keyboard"][0], [{"text": "❌", "callback_data": "elimina"}])
        bot_proprio = {"chat": chat, "from": {"id": 99, "is_bot": True}, "message_id": 400, "date": 100,
                       "photo": [{"file_id": "foto"}], "caption": "ID scansione · 000001", "reply_markup": markup}
        bot_precedente = dict(bot_proprio, message_id=401, reply_markup={"inline_keyboard": [
            [{"text": "❌", "style": "danger", "callback_data": "elimina:1"}],
        ]})
        for i, (utente, dato, origine) in enumerate(((456, "elimina", bot_proprio),
                (123, "elimina", bot_proprio), (123, "elimina:1", bot_precedente)), len(comandi) + 1):
            aggiornamenti.append({"update_id": i, "callback_query": {
                "id": str(i), "from": {"id": utente}, "data": dato, "message": origine,
            }})
        controllo = bot.ControlloScansione()
        avviato, termina = Event(), Event()
        cancellati, risposte = [], []

        def motore(*args, **kwargs):
            self.assertEqual(kwargs["ciclo"], "DC_PULSE")
            avviato.set()
            if not termina.wait(5):
                raise TimeoutError

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                if not payload["offset"]:
                    return aggiornamenti
                if not termina.is_set():
                    self.assertTrue(avviato.wait(5))
                    self.assertEqual(cancellati, [400, 401, 3])
                    termina.set()
                    controllo.lavoro_catalogo.join(5)
                    return []
                raise KeyboardInterrupt
            if metodo == "sendMessage":
                risposte.append(payload["text"])
                self.assertEqual(payload["reply_markup"]["inline_keyboard"][-1],
                                 [{"text": "❌", "callback_data": "elimina"}])
            if metodo == "deleteMessage":
                self.assertEqual(payload["chat_id"], 123)
                cancellati.append(payload["message_id"])

        with patch.multiple(bot, BLOCCO_SCANNER=self.dati / "scanner.lock"), \
                patch.object(bot, "ControlloScansione", return_value=controllo), \
                patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=100), \
                patch.object(bot, "Diretta") as diretta, patch("operazioni_scanner.controlla_esp32", side_effect=motore):
            diretta.return_value.avvia.side_effect = OSError("Webcam non disponibile")
            self.assertEqual(bot.ascolta("99:token-finto", 123), 0)

        self.assertEqual(cancellati, [400, 401, 3, 5])
        self.assertEqual(locale.percorso.read_bytes(), prima)
        self.assertTrue(jpeg.is_file())
        self.assertEqual(len(risposte), 4)
        self.assertTrue(any("Webcam non disponibile" in testo for testo in risposte))
        self.assertTrue(any("Operazione conclusa" in testo for testo in risposte))

    def test_pulsante_da_riguardare_ritenta_senza_riproporre_la_foto(self):
        locale = self.prepara_pulsanti()
        jpeg = self.registra_foto_per_pulsanti(locale, "000001", **{"Nome carta": "Kuriboh"})
        _, opzioni = bot.verifica_foto("000001", jpeg.name)
        tastiera = opzioni["tastiera"]
        dato = tastiera["inline_keyboard"][-1][0]["callback_data"]
        self.assertIn(":rivedi:", dato)
        foto = {"message_id": 81, "photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True},
                "caption": "ID scansione · 000001", "reply_markup": tastiera}

        with patch.object(bot, "CatalogoSincronizzato") as catalogo, \
                patch.object(bot.CatalogoGoogle, "da_ambiente"), patch.object(bot, "api_telegram") as api, \
                patch.object(bot, "invia_anteprima_archiviata") as reinvia:
            salva = catalogo.return_value.segna_da_riguardare
            salva.side_effect = [bot.CatalogoOccupato, requests.ReadTimeout, None]
            self.assertIsNone(bot.archivia_foto_con_pulsante("99:token-finto", 123, foto, dato.partition(":")[2]))
            bot.inoltra_archiviazioni("99:token-finto", 123)
            lavoro, = bot.CODA_ARCHIVIAZIONI.glob("*.json")
            for tentativi in (1, 2):
                dati = bot.leggi_json(lavoro)
                self.assertEqual(dati["fase"], "salva")
                bot.inoltra_archiviazioni("99:token-finto", 123)
                self.assertEqual(salva.call_count, tentativi)
                with patch.object(bot, "ultima_sincronizzazione", return_value=dati["ritenta_dopo_sync"] + 1):
                    bot.inoltra_archiviazioni("99:token-finto", 123)
            self.assertEqual(bot.leggi_json(lavoro.with_suffix(".conclusa"))["fase"], "archiviata")
        api.assert_called_once_with("99:token-finto", "deleteMessage", {"chat_id": 123, "message_id": 81})
        self.assertEqual(salva.call_args_list, [call("000001", jpeg.name)] * 3)
        reinvia.assert_not_called()
        self.assertTrue(jpeg.is_file())

    def test_vecchia_foto_blue_eyes_corregge_il_passcode_di_una_carta_estranea(self):
        locale = self.prepara_pulsanti()
        catalogo = bot.cataloghi_predefiniti()[0]
        bot.scrivi_json(catalogo, {"data": [
            {"id": 2129638, "name": "Blue-Eyes Twin Burst Dragon", "card_sets": [{"set_code": "LDS2-EN005"}]},
            {"id": 67030233, "name": "Majestic Red Dragon", "card_sets": [{"set_code": "LC5D-EN071"}]},
        ]})
        titolo = "BLUE-EYES TWIN BURST DRAGON"
        traccia = [{"angolo": 60, "righe": [[titolo, .98]], "coordinate": [[titolo, .4, .41]]}]
        jpeg = self.registra_foto_per_pulsanti(locale, "000139", **{
            "Passcode": "67030233", "Passcode OCR": "67030233", "Dettaglio OCR (JSON)": json.dumps(traccia),
        })
        riga, opzioni = bot.verifica_foto("000139", jpeg.name)
        self.assertFalse(riga[bot.CODICE_CARTA])
        tastiera = opzioni["tastiera"]
        scelta = tastiera["inline_keyboard"][0][0]
        self.assertEqual(scelta["text"], "Blue-Eyes Twin Burst Dragon · LDS2-EN005 · 02129638")
        foto = {"message_id": 81, "photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True},
                "caption": "ID scansione · 000139", "reply_markup": tastiera}
        google = Mock()
        google.leggi.return_value = bot.COLONNE, locale.leggi()[1]
        with patch.object(bot.CatalogoGoogle, "da_ambiente", return_value=google), patch.object(bot, "api_telegram") as api:
            esito = bot.archivia_foto_con_pulsante("99:token-finto", 123, foto, scelta["callback_data"].partition(":")[2])
            bot.inoltra_archiviazioni("99:token-finto", 123)
        self.assertIsNone(esito)
        esito = bot.COLONNE.index(bot.ESITO) + 1
        fonte = bot.COLONNE.index("Fonte riconoscimento") + 1
        google.completa.assert_called_once_with(2, {2: "Blue-Eyes Twin Burst Dragon", 3: "LDS2-EN005", 4: "02129638",
                                                  esito: "Modifica manuale", fonte: "Modifica manuale"})
        self.assertEqual(locale.leggi()[1]["000139"][1:4], ["Blue-Eyes Twin Burst Dragon", "LDS2-EN005", "02129638"])
        api.assert_called_once_with("99:token-finto", "deleteMessage", {"chat_id": 123, "message_id": 81})

    def test_pagine_sulla_stessa_foto_e_archiviazione_incompleta_senza_modificare_il_catalogo(self):
        locale = self.prepara_pulsanti()
        jpeg = self.registra_foto_per_pulsanti(locale, "000001", **{"Nome carta": "Mago Nero", "Passcode": "87654321"})
        prima = locale.percorso.read_bytes()
        with patch.object(bot, "OPZIONI_PER_PAGINA", 2), patch.object(bot, "api_telegram") as api, \
                patch.object(bot.CatalogoGoogle, "da_ambiente") as google:
            _, opzioni = bot.verifica_foto("000001", jpeg.name)
            tastiera = opzioni["tastiera"]
            avanti = next(tasto["callback_data"].partition(":")[2] for riga in tastiera["inline_keyboard"]
                          for tasto in riga if tasto["text"] == "Avanti ›")
            foto = {"message_id": 81, "photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True},
                    "caption": "ID scansione · 000001", "reply_markup": tastiera}
            self.assertEqual(bot.sfoglia_foto("99:token-finto", 123, foto, avanti), "")
            self.assertEqual(api.call_args.args[1], "editMessageReplyMarkup")
            payload = api.call_args.args[2]
            self.assertEqual(payload["message_id"], 81)
            tastiera = payload["reply_markup"]
            self.assertEqual([riga[0]["text"] for riga in tastiera["inline_keyboard"][:2]], ["ALT-EN003", "ALT-EN004"])
            self.assertFalse(bot.pulsante_presente(payload, "elimina"))
            mancante = tastiera["inline_keyboard"][-2][0]["callback_data"].partition(":")[2]
            esito = bot.archivia_foto_con_pulsante("99:token-finto", 123, dict(foto, reply_markup=tastiera), mancante)
            bot.inoltra_archiviazioni("99:token-finto", 123)
        self.assertIsNone(esito)
        self.assertEqual(api.call_args.args[1:], ("deleteMessage", {"chat_id": 123, "message_id": 81}))
        google.assert_not_called()
        self.assertEqual(locale.percorso.read_bytes(), prima)
        self.assertTrue(jpeg.is_file())

    def test_avanti_e_indietro_sulla_bozza_con_la_stessa_impronta(self):
        token, chat_id = "99:token-finto", 123
        locale = self.prepara_pulsanti()
        nome = "SCT01_000033.jpg"
        bozza = bot.bozza_foto(nome)
        riga = {"ID scansione": "000033", "File foto": nome, "Data e ora": "2026-12-05T15:48:49+01:00",
                "Nome carta": "Mago Nero", "Passcode": "87654321"}
        bot.scrivi_json(bozza, riga)

        with patch.object(bot, "OPZIONI_PER_PAGINA", 2), patch.object(bot, "api_telegram") as api:
            _, opzioni = bot.verifica_foto("000033", nome)
            prima = opzioni["tastiera"]
            foto = {"message_id": 81, "photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True},
                    "caption": "ID scansione · 000033", "reply_markup": prima}
            avanti = prima["inline_keyboard"][2][0]["callback_data"].partition(":")[2]
            self.assertEqual(bot.sfoglia_foto(token, chat_id, foto, avanti), "")
            payload = api.call_args.args[2]
            self.assertEqual(payload["message_id"], 81)
            seconda = payload["reply_markup"]
            self.assertEqual([riga[0]["text"] for riga in seconda["inline_keyboard"][:2]],
                             ["ALT-EN003", "ALT-EN004"])

            indietro = seconda["inline_keyboard"][2][0]["callback_data"].partition(":")[2]
            self.assertEqual(bot.sfoglia_foto(token, chat_id, dict(foto, reply_markup=seconda), indietro), "")
            self.assertEqual(api.call_args.args[2]["reply_markup"], prima)

            bot.scrivi_json(bozza, dict(riga, **{"Data e ora": "2026-12-05T16:00:00+01:00"}))
            self.assertIn("non corrisponde", bot.sfoglia_foto(token, chat_id, foto, avanti))
            self.assertEqual(api.call_count, 2)

        self.assertNotIn("000033", locale.leggi()[1])

    def test_pulsante_rimuove_solo_il_messaggio_della_foto_prima_di_salvarla(self):
        locale = self.prepara_pulsanti()
        jpeg = self.registra_foto_per_pulsanti(locale, "000001", **{"Codice set": "PRV-EN001"})
        _, opzioni = bot.verifica_foto("000001", jpeg.name)
        tastiera = opzioni["tastiera"]
        scelta = tastiera["inline_keyboard"][0][0]["callback_data"]
        _, online = locale.leggi()
        google = Mock()
        caricamento = Event()
        scelta_ricevuta = Event()
        lettura_sheets = Event()
        polling_proseguito = Event()

        def inoltro_lento(*_):
            caricamento.set()
            self.assertTrue(scelta_ricevuta.wait(4), "La scelta è rimasta in attesa dell’invio di una foto.")

        def leggi_google():
            self.assertTrue(scelta_ricevuta.is_set(), "Conferma Telegram da inviare prima di leggere Google Sheets.")
            self.assertIn("deleteMessage", [metodo for metodo, _ in chiamate])
            self.assertEqual(bot.leggi_json(self.cursore)["update"], 5)
            lettura_sheets.set()
            self.assertTrue(polling_proseguito.wait(4), "Il polling è rimasto fermo durante il salvataggio.")
            return bot.COLONNE, online

        google.leggi.side_effect = leggi_google

        def scrivi(numero, aggiornamenti):
            self.assertEqual(numero, 2)
            for indice, valore in aggiornamenti.items():
                online["000001"][indice - 1] = valore
            raise requests.Timeout("Risposta persa dopo il salvataggio su Sheets.")

        google.completa.side_effect = scrivi
        foto = {"chat": {"id": 123, "type": "private"}, "message_id": 81, "date": 100,
                "photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True},
                "caption": "Carta da verificare\n\nID scansione · 000001", "reply_markup": tastiera}
        azioni = [(456, scelta, foto), (123, scelta.replace("PRV-EN001", "PRV-EN002"), foto),
                  (123, scelta, dict(foto, caption="ID scansione · 000002")), (123, scelta, foto)]
        chiamate = []

        def api(_token, metodo, payload, **_kwargs):
            chiamate.append((metodo, payload))
            if metodo == "getUpdates":
                if payload["offset"] > len(azioni):
                    self.assertTrue(lettura_sheets.wait(4))
                    polling_proseguito.set()
                    raise KeyboardInterrupt
                return [{"update_id": i, "callback_query": {"id": str(i), "from": {"id": utente},
                                                              "data": dato, "message": messaggio}}
                        for i, (utente, dato, messaggio) in enumerate(azioni, 1)]
            if metodo == "answerCallbackQuery" and payload["callback_query_id"] == "4":
                self.assertEqual(payload["text"], "Archiviazione in corso…")
                self.assertTrue(caricamento.wait(4))
                scelta_ricevuta.set()
            if metodo == "deleteMessage":
                self.assertEqual(payload, {"chat_id": 123, "message_id": 81})
                finale = dict(zip(bot.COLONNE, locale.leggi()[1]["000001"]))
                self.assertTrue(bot.campi_mancanti(finale))
                self.assertTrue(list(bot.CODA_ARCHIVIAZIONI.glob("*.da_rimuovere")))
                self.assertTrue(jpeg.is_file())

        with patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=101), \
                patch.object(bot.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(bot, "inoltra_foto", side_effect=inoltro_lento):
            self.assertEqual(bot.ascolta("99:token-finto", 123), 0)
            lavoro, = bot.CODA_ARCHIVIAZIONI.glob("*.json")
            dati = bot.leggi_json(lavoro)
            self.assertEqual(dati["fase"], "salva")
            bot.inoltra_archiviazioni("99:token-finto", 123)
            self.assertEqual(google.leggi.call_count, 1)
            with patch.object(bot, "ultima_sincronizzazione", return_value=dati["ritenta_dopo_sync"] + 1):
                bot.inoltra_archiviazioni("99:token-finto", 123)
            self.assertEqual(bot.leggi_json(lavoro.with_suffix(".conclusa"))["fase"], "archiviata")
        esito = bot.COLONNE.index(bot.ESITO) + 1
        fonte = bot.COLONNE.index("Fonte riconoscimento") + 1
        google.completa.assert_called_once_with(2, {2: "Kuriboh", 4: "12345678",
                                                  esito: "Modifica manuale", fonte: "Modifica manuale"})
        self.assertEqual(google.leggi.call_count, 2)
        self.assertEqual(locale.leggi()[1], online)
        self.assertEqual([metodo for metodo, _ in chiamate].count("deleteMessage"), 1)
        self.assertNotIn("sendMessage", [metodo for metodo, _ in chiamate])

    def test_pulsante_ripropone_la_foto_se_la_scelta_richiede_intervento(self):
        locale = self.prepara_pulsanti()
        jpeg = self.registra_foto_per_pulsanti(locale, "000001", **{"Nome carta": "Kuriboh", "Passcode": "12345678"})
        _, opzioni = bot.verifica_foto("000001", jpeg.name)
        tastiera = opzioni["tastiera"]
        scelta = tastiera["inline_keyboard"][0][0]["callback_data"].partition(":")[2]
        foto = {"message_id": 20, "date": 100, "photo": [{"file_id": "foto"}],
                "from": {"id": 99, "is_bot": True}, "caption": "ID scansione · 000001", "reply_markup": tastiera}
        google = Mock()
        _, online = locale.leggi()
        google.leggi.side_effect = [OSError("Sheets non disponibile"), OSError("Sheets ancora non disponibile"),
                                    (bot.COLONNE, online)]
        reinvio = Mock()
        reinvio.json.return_value = {"ok": True}
        with patch.object(bot.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.object(bot, "api_telegram") as api, patch.object(bot, "time", return_value=101), \
                patch.object(bot, "invia_anteprima_archiviata", side_effect=[URLError("Telegram non disponibile"),
                                                                            reinvio, reinvio]) as riproponi:
            for messaggio_id in (20, 21, 22):
                nuovo = dict(foto, message_id=messaggio_id)
                self.assertIsNone(bot.archivia_foto_con_pulsante("99:token-finto", 123, nuovo, scelta))
                self.assertEqual(api.call_args.args[1], "deleteMessage")
                self.assertEqual(api.call_args.args[2]["message_id"], messaggio_id)
                bot.inoltra_archiviazioni("99:token-finto", 123)
                if messaggio_id == 20:
                    rinviata, = bot.CODA_ARCHIVIAZIONI.glob("*.json")
                    self.assertEqual(bot.leggi_json(rinviata)["fase"], "riproponi")
                    bot.inoltra_archiviazioni("99:token-finto", 123)
                    self.assertEqual(google.leggi.call_count, 1)
                if messaggio_id < 22:
                    self.assertIn("Carta ancora da aggiornare", riproponi.call_args.args[-1])
                    self.assertEqual(riproponi.call_args.kwargs["tastiera"], tastiera)
                self.assertIsNone(bot.archivia_foto_con_pulsante("99:token-finto", 123, nuovo, scelta))
        self.assertEqual(api.call_count, 3)
        self.assertEqual(riproponi.call_count, 3)
        self.assertEqual(locale.leggi()[1]["000001"][bot.COLONNE.index("Codice set")], "PRV-EN001")
        self.assertTrue(jpeg.is_file())
        self.assertFalse(list(bot.CODA_ARCHIVIAZIONI.glob("*.json")))

    def test_pulsante_riprende_dopo_l_interruzione_durante_la_rimozione(self):
        locale = self.prepara_pulsanti()
        jpeg = self.registra_foto_per_pulsanti(locale, "000001", **{"Codice set": "PRV-EN001"})
        _, opzioni = bot.verifica_foto("000001", jpeg.name)
        tastiera = opzioni["tastiera"]
        scelta = tastiera["inline_keyboard"][-2][0]["callback_data"].partition(":")[2]
        foto = {"message_id": 81, "photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True},
                "caption": "ID scansione · 000001", "reply_markup": tastiera}
        with patch.object(bot, "elimina_messaggio", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            bot.archivia_foto_con_pulsante("99:token-finto", 123, foto, scelta)
        self.assertEqual(len(list(bot.CODA_ARCHIVIAZIONI.glob("*.da_rimuovere"))), 1)

        def api(_token, metodo, _payload, **_opzioni):
            if metodo == "getUpdates":
                raise KeyboardInterrupt
            return True

        with patch.object(bot, "api_telegram", side_effect=api) as telegram:
            self.assertEqual(bot.ascolta("99:token-finto", 123), 0)
        self.assertIn("deleteMessage", [c.args[1] for c in telegram.call_args_list])
        self.assertFalse(list(bot.CODA_ARCHIVIAZIONI.glob("*.da_rimuovere")))
        self.assertEqual(len(list(bot.CODA_ARCHIVIAZIONI.glob("*.conclusa"))), 1)

    def test_pulsante_su_foto_scaduta_ripristina_le_scelte_sullo_stesso_messaggio(self):
        locale = self.prepara_pulsanti()
        jpeg = self.registra_foto_per_pulsanti(locale, "000001", **{"Codice set": "PRV-EN001"})
        _, opzioni = bot.verifica_foto("000001", jpeg.name)
        tastiera = opzioni["tastiera"]
        scelta = tastiera["inline_keyboard"][0][0]["callback_data"].partition(":")[2]
        foto = {"message_id": 81, "date": 1, "photo": [{"file_id": "foto"}],
                "from": {"id": 99, "is_bot": True}, "caption": "ID scansione · 000001", "reply_markup": tastiera}
        with patch.object(bot.CatalogoGoogle, "da_ambiente", side_effect=OSError), patch.object(bot, "api_telegram") as api:
            for _ in range(2):
                self.assertIsNone(bot.archivia_foto_con_pulsante("99:token-finto", 123, foto, scelta))
                bot.inoltra_archiviazioni("99:token-finto", 123)
        self.assertEqual([c.args[1] for c in api.call_args_list], ["editMessageCaption"] * 2)
        self.assertEqual(api.call_args.args[2]["reply_markup"], tastiera)

    def test_rifiuto_di_una_foto_non_blocca_la_successiva(self):
        locale = self.prepara_pulsanti()
        foto = self.dati / "foto" / "SCT01"
        foto.mkdir(parents=True)
        nomi = ("SCT01_20261202-100000_ND_aaaaaaaaaaaa.jpg", "SCT01_20261202-100001_ND_bbbbbbbbbbbb.jpg")
        for nome, identificativo in zip(nomi, ("aaaaaaaaaaaa", "bbbbbbbbbbbb")):
            (foto / nome).write_bytes(jpeg_di_prova())
            locale.registra({"ID scansione": identificativo, "File foto": nome, "Nome carta": "Kuriboh",
                             "Passcode": "12345678"})
            bot.accoda_foto(nome, "Campi mancanti · Codice set\nL’OCR non ha letto il codice.")
        rifiuto = requests.Response()
        rifiuto.status_code = 400
        rifiuto._content = b'{"ok":false,"description":"Bad Request: PHOTO_INVALID_DIMENSIONS"}'
        successo = requests.Response()
        successo.status_code = 200
        successo._content = b'{"ok":true}'
        with patch.object(bot.requests, "post", side_effect=[rifiuto, rifiuto, successo]) as invio:
            bot.inoltra_foto("token-finto", 123)
        self.assertEqual(invio.call_count, 3)
        self.assertTrue(invio.call_args_list[1].args[0].endswith("/sendDocument"))
        self.assertEqual(invio.call_args.kwargs["data"]["parse_mode"], "HTML")
        self.assertIn("<b>Carta da verificare</b>", invio.call_args.kwargs["data"]["caption"])
        self.assertIn("ID scansione · bbbbbbbbbbbb", invio.call_args.kwargs["data"]["caption"])
        self.assertTrue((self.coda / f"{nomi[0]}.invio_fallito").is_file())
        self.assertTrue((self.coda / f"{nomi[1]}.inviata").is_file())
        self.assertTrue((foto / nomi[0]).is_file())
        bot.accoda_foto(nomi[0])
        self.assertFalse((self.coda / f"{nomi[0]}.da_inviare").exists())
        duplicato = self.coda / f"{nomi[1]}.da_inviare"
        duplicato.touch()
        with patch.object(bot, "invia_foto") as invia:
            bot.inoltra_foto("token-finto", 123)
        invia.assert_not_called()
        self.assertFalse(duplicato.exists())

    def test_data_foto_mostra_ora_solare_e_legale_di_roma_senza_offset(self):
        for data, atteso in (
            ("2026-12-07T22:57:10Z", "07/12/2026 23:57:10"),
            ("2026-07-07T22:57:10Z", "08/07/2026 00:57:10"),
            ("2026-07-08T00:57:10", "08/07/2026 00:57:10"),
        ):
            with self.subTest(data=data):
                self.assertEqual(bot.data_foto({"Data e ora": data}), f"Scatto · {atteso}")

    def test_invia_un_avviso_rifiutato_come_documento_o_come_anteprima_piu_piccola(self):
        foto = self.dati / "foto" / "SCT01" / "SCT01_000012.jpg"
        foto.parent.mkdir(parents=True)
        Image.new("RGB", (1600, 2000)).save(foto)
        bot.CatalogoLocale(bot.FILE_CATALOGO).registra({"ID scansione": "000012", "File foto": foto.name,
                                                       "Nome carta": "Kuriboh", "Codice set": "LOB-EN001",
                                                       "Passcode": "12345678",
                                                       "Data e ora": "2026-12-07T22:57:10+00:00"})
        motivo = "Problemi nella foto\n60° · foto sfocata"
        successo = requests.Response()
        successo.status_code = 200
        successo._content = b'{"ok":true}'
        for codice, metodo, dimensioni in ((400, "sendDocument", (1600, 2000)), (413, "sendPhoto", (1024, 1280))):
            with self.subTest(codice=codice):
                bot.accoda_foto(foto.name, motivo)
                rifiuto = requests.Response()
                rifiuto.status_code = codice
                rifiuto._content = b'{"ok":false,"description":"Bad Request: PHOTO_INVALID_DIMENSIONS"}'
                tentativi = []

                def invia(url, *, data, files, timeout):
                    _, jpeg, _ = next(iter(files.values()))
                    with Image.open(jpeg) as immagine:
                        tentativi.append((url.rsplit("/", 1)[1], immagine.size, data["caption"]))
                    return rifiuto if len(tentativi) == 1 else successo

                with patch.object(bot.requests, "post", side_effect=invia):
                    bot.inoltra_foto("token-finto", 123)
                self.assertEqual([tentativo[:2] for tentativo in tentativi],
                                 [("sendPhoto", (1600, 2000)), (metodo, dimensioni)])
                for _, _, didascalia in tentativi:
                    self.assertIn("60° · foto sfocata", didascalia)
                    self.assertIn("Scatto · 07/12/2026 23:57:10", didascalia)
                    self.assertNotIn("+0100", didascalia)
                ricevuta = self.coda / f"{foto.name}.inviata"
                self.assertTrue(ricevuta.is_file())
                ricevuta.unlink()

    def test_menu_manutenzione_mostra_stepper_motore_e_piattaforma_in_ordine(self):
        self.assertTrue(all(nome.isascii() and nome.isalnum() for nome in bot.COMANDI))
        pulsanti = bot.tastiera("manutenzione")["inline_keyboard"]
        self.assertEqual([riga[0]["text"] for riga in pulsanti],
                         ["/stepper", "/motore", "/piattaforma", "/ciclorecupero", "← Categorie"])
        self.assertEqual(pulsanti[0][0]["callback_data"], "esegui:stepper")
        self.assertEqual(pulsanti[3][0]["callback_data"], "esegui:ciclorecupero")
        privato = {"chat": {"id": 123, "type": "private"}}
        self.assertEqual(bot.comando_autorizzato({**privato, "text": "/stepper"}, 123), ("stepper", None))
        self.assertIsNone(bot.comando_autorizzato({**privato, "text": "/servo"}, 123))
        for testo in ("/piattaforma", "/recupera", "/recupera_piattaforma"):
            self.assertEqual(bot.comando_autorizzato({**privato, "text": testo}, 123), ("piattaforma", None))
        for testo in ("/ciclorecupero", "/ciclo recupero", "/ciclo_recupero"):
            self.assertEqual(bot.comando_autorizzato({**privato, "text": testo}, 123), ("ciclorecupero", None))
        self.assertIsNone(bot.comando_autorizzato({**privato, "text": "/piattaforma altro"}, 123))
        self.assertIsNone(bot.comando_autorizzato({**privato, "text": "/ciclo altro"}, 123))

    def test_codaocr_conta_le_carte_in_coda_ed_e_nel_menu_diagnostica(self):
        pulsanti = bot.tastiera("diagnostica")["inline_keyboard"]
        self.assertIn([{"text": "/codaocr", "callback_data": "esegui:codaocr"}], pulsanti)
        comando = {"chat": {"id": 123, "type": "private"}, "text": "/codaocr"}
        self.assertEqual(bot.comando_autorizzato(comando, 123), ("codaocr", None))
        self.assertIn("Carte in coda · 0", bot.risposta_comando("codaocr"))

        for identificativo in ("000001", "000002"):
            salva_lavoro(bot.PENDENTE, {"id": identificativo}, {})
        (self.dati / "ocr_pendente" / "in_scrittura.tmp").touch()
        self.assertIn("Carte in coda · 2", bot.risposta_comando("codaocr"))

    def test_foto_retro_archiviata_senza_opzioni_anche_se_riaperta(self):
        foto = self.dati / "foto" / "SCT01" / "SCT01_20261202-100000_RETRO_aaaaaaaaaaaa.jpg"
        foto.parent.mkdir(parents=True)
        foto.write_bytes(jpeg_di_prova())
        # Le vecchie righe possono già avere un JPEG RETRO senza la colonna dell’esito.
        locale = self.prepara_pulsanti()
        locale.registra({"ID scansione": "aaaaaaaaaaaa", "File foto": foto.name})
        bot.accoda_foto(foto.name)

        with patch.object(bot, "invia_foto", return_value=Mock(status_code=200)) as invia, \
                patch.object(bot, "foto_scansione", return_value=foto), patch.object(bot, "catalogo_foto") as catalogo:
            bot.inoltra_foto("token-finto", 123)
            self.assertIsNone(bot.invia_foto_carta("token-finto", 123, "aaaaaaaaaaaa"))
        catalogo.assert_not_called()
        for invio in invia.call_args_list:
            self.assertIn("<b>Carta capovolta</b>", invio.args[-1])
            self.assertNotIn("Scegli", invio.args[-1])
            self.assertNotIn("tastiera", invio.kwargs)
        riga, _ = bot.verifica_foto("aaaaaaaaaaaa", foto.name)
        with self.assertRaisesRegex(ValueError, "Carta capovolta già archiviata"):
            bot.campi_risposta("nome: Kuriboh", riga)
        self.assertTrue((self.coda / f"{foto.name}.inviata").is_file())

    def test_elimina_il_prefisso_ir_da_un_avviso_con_un_problema_reale(self):
        archivio = self.dati / "foto"
        foto = salva_foto(jpeg_di_prova(), "SCT01", "12", archivio)
        bot.CatalogoLocale(bot.FILE_CATALOGO).registra({"ID scansione": "000012", "File foto": foto.name,
                                                       "Nome carta": "Kuriboh", "Codice set": "LOB-EN001",
                                                       "Passcode": "12345678"})
        motivo = "Problemi nella foto\n60° · foto sfocata"
        bot.accoda_foto(foto.name, f"{MOTIVO_FOTO_RECUPERO}\n{motivo}")
        self.assertEqual(foto.name, "SCT01_000012.jpg")
        self.assertEqual(bot.foto_scansione("12", archivio), foto)

        with patch.object(bot, "invia_foto", return_value=Mock(status_code=200)) as invia:
            bot.inoltra_foto("token-finto", 123)

        _, _, nome, _, didascalia = invia.call_args.args
        self.assertEqual(nome, foto.name)
        self.assertIn("ID scansione · 000012", didascalia)
        self.assertIn("60° · foto sfocata", didascalia)
        self.assertNotIn("sblocco", didascalia)
        self.assertEqual((self.coda / f"{foto.name}.inviata").read_text(encoding="utf-8"), motivo)
        self.assertNotIn("tastiera", invia.call_args.kwargs)

    def test_salta_un_avviso_pendente_dovuto_solo_al_recupero_ir(self):
        nome = "SCT01_000012.jpg"
        bot.accoda_foto(nome, MOTIVO_FOTO_RECUPERO)
        richiesta = self.coda / f"{nome}.da_inviare"
        self.assertTrue(richiesta.is_file())
        with patch.object(bot, "invia_foto") as invia:
            bot.inoltra_foto("token-finto", 123)
        invia.assert_not_called()
        self.assertFalse(richiesta.exists())

    def test_invia_il_jpeg_a_60_solo_se_quello_scatto_ha_un_problema(self):
        locale = self.prepara_pulsanti()
        foto = foto_di_carta()
        with io.BytesIO() as file:
            foto.save(file, "JPEG")
            buona = file.getvalue()
        with io.BytesIO() as file:
            foto.crop((0, 0, 240, 260)).save(file, "JPEG")
            tagliata = file.getvalue()
        dati_carta = {"Nome carta": "Kuriboh", "Codice set": "PRV-EN001", "Passcode": "12345678"}
        letture_senza_titolo_a_60 = [{"angolo": 60, "titoli": []},
                                    *({"angolo": angolo, "titoli": [("Kuriboh", .99)]} for angolo in (40, 80))]
        lettura = {"angolo": 60, "righe": [("12345678", .99), ("23456789", .99)],
                   "coordinate": [("12345678", .2, .84), ("23456789", .2, .92)]}
        ricevuti = []

        def invia(_token, _chat, nome, file, didascalia, **opzioni):
            with Image.open(file) as jpg:
                jpg.load()
                ricevuti.append((nome, jpg.size, didascalia))
            risposta = Mock(status_code=200)
            risposta.json.return_value = {"ok": True}
            return risposta

        with patch("elabora_scansioni.riconosci_carta", side_effect=[(dati_carta, letture_senza_titolo_a_60, "", False),
                                                                   (dati_carta, letture_senza_titolo_a_60, "", False),
                                                                   (dati_carta, [lettura], "", False)]), \
                patch("elabora_scansioni.registra_evento"), \
                patch("elabora_scansioni.salva_foto", partial(salva_foto, cartella=self.dati / "foto")), \
                patch.object(bot, "invia_foto", side_effect=invia):
            for id_, principale in (("000001", buona), ("000002", tagliata), ("000003", buona)):
                pendente = {"id": id_, "scatola": "SCT01", "destinazione": "locale",
                            "data": "2026-12-05T14:00:00+01:00", "durata": 1}
                lavoro = salva_lavoro(bot.PENDENTE, pendente, {40: tagliata, 60: principale,
                                                               "60-flash": tagliata, 80: tagliata})
                elabora_scansione(lavoro, Mock(), locale, None, bot.accoda_foto)
                bot.inoltra_foto("token-finto", 123)

        (nome, dimensioni, didascalia), (doppia, dimensioni_doppia, didascalia_doppia) = ricevuti
        self.assertEqual((nome, dimensioni), ("SCT01_000002.jpg", (240, 260)))
        self.assertIn("ID scansione · 000002", didascalia)
        self.assertIn("60° · carta tagliata dal bordo", didascalia)
        self.assertNotIn("sblocco IR", didascalia)
        self.assertEqual((doppia, dimensioni_doppia), ("SCT01_000003.jpg", (240, 320)))
        self.assertIn("60° · più carte leggibili nello stesso scatto", didascalia_doppia)
        self.assertFalse((self.coda / "SCT01_000001.jpg.da_inviare").exists())
        self.assertTrue((self.coda / "SCT01_000002.jpg.inviata").is_file())
        self.assertTrue((self.coda / "SCT01_000003.jpg.inviata").is_file())

    def test_una_vecchia_foto_di_recupero_si_puo_ancora_compilare_da_fotocarta(self):
        token, chat_id = "99:token-finto", 123
        locale = self.prepara_pulsanti()
        for identificativo, esito in (("000001", "ND"), ("000002", "RETRO")):
            with self.subTest(esito=esito):
                nome = f"SCT01_20261202-100000_{esito}_{identificativo}.jpg"
                foto = self.dati / "foto" / "SCT01" / nome
                foto.parent.mkdir(parents=True, exist_ok=True)
                foto.write_bytes(jpeg_di_prova())
                self.coda.mkdir(exist_ok=True)
                (self.coda / f"{nome}.inviata").write_text(MOTIVO_FOTO_RECUPERO, encoding="utf-8")
                locale.registra({"ID scansione": identificativo, "File foto": nome})
                with patch.object(bot, "invia_foto", return_value=Mock(status_code=200)) as invia, \
                        patch.object(bot, "foto_scansione", return_value=foto), \
                        patch.object(bot, "catalogo_foto", side_effect=OSError):
                    self.assertIsNone(bot.invia_foto_carta(token, chat_id, identificativo))
                tastiera = invia.call_args.kwargs["tastiera"]["inline_keyboard"]
                self.assertEqual([tasti[0]["text"] for tasti in tastiera],
                                 ["Compila a mano", "📥 Archivia con dato mancante"]
                                 + (["🟨 Da riguardare"] if esito == "ND" else []))
                scelta = tastiera[0][0]["callback_data"].partition(":")[2]
                with patch.object(bot, "api_telegram") as api:
                    self.assertEqual(bot.chiedi_compilazione_foto(token, chat_id, {"message_id": 81}, scelta), "")
                payload = api.call_args.args[2]
                self.assertEqual(payload["reply_markup"], {"force_reply": True})
                self.assertEqual(payload["reply_parameters"]["message_id"], 81)
                ricevuto = {"reply_to_message": {"from": {"id": 99, "is_bot": True},
                                                 "text": payload["text"]}}
                id_risposta, impronta = bot.dati_risposta_compilazione(ricevuto, token)
                self.assertEqual((id_risposta, impronta), (identificativo, bot.impronta_foto(nome)))
                google = Mock()
                google.leggi.return_value = bot.COLONNE, locale.leggi()[1]
                with patch.object(bot.CatalogoGoogle, "da_ambiente", return_value=google):
                    self.assertIn("non corrisponde", bot.completa_foto(identificativo, "set: PRV-EN001", impronta="vecchia")[0])
                    self.assertEqual(bot.completa_foto(id_risposta, "set: PRV-EN001", impronta=impronta), (None, False))
                self.assertEqual(locale.leggi()[1][identificativo][2], "PRV-EN001")

    def test_offset_scaduto_e_avviso_fallito_non_bloccano_il_polling(self):
        self.cursore.write_text('{"update": 400, "update_salvato_il": 100}', encoding="utf-8")
        controllo = bot.ControlloScansione()
        controllo.avvisi.append("Avviso rifiutato")
        offset_ricevuti = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "sendMessage":
                raise OSError("Invio sospeso")
            if metodo == "getUpdates":
                offset_ricevuti.append(payload["offset"])
                if len(offset_ricevuti) == 1:
                    return [{"update_id": 25}]
                raise KeyboardInterrupt

        with patch.object(bot, "api_telegram", side_effect=api), \
                patch.object(bot, "ControlloScansione", return_value=controllo), \
                patch.object(controllo, "verifica_aggiornamento"), \
                patch.object(bot, "time", return_value=100 + bot.DURATA_AGGIORNAMENTI_TELEGRAM):
            self.assertEqual(bot.ascolta("token-finto", 123), 0)

        self.assertEqual(offset_ricevuti, [0, 26])
        self.assertEqual(len(controllo.avvisi), 1)

    def test_polling_ritenta_con_attesa_progressiva_e_conserva_il_cursore(self):
        self.cursore.write_text('{"update": 31, "update_salvato_il": 100}', encoding="utf-8")
        problemi = [
            URLError(TimeoutError()), requests.ConnectionError(), requests.ReadTimeout(),
            requests.ReadTimeout(), requests.ReadTimeout(), [], requests.ConnectionError(), KeyboardInterrupt(),
        ]
        sessione = Mock()
        offset_ricevuti = []

        def api(_token, metodo, payload, **kwargs):
            if metodo == "getUpdates":
                self.assertIs(kwargs["sessione"], sessione)
                offset_ricevuti.append(payload["offset"])
                esito = problemi.pop(0)
                if isinstance(esito, BaseException):
                    raise esito
                return esito

        log, ripristino = io.StringIO(), io.StringIO()
        with patch.object(bot, "api_telegram", side_effect=api), \
                patch.object(bot.requests, "Session", return_value=sessione), \
                patch.object(bot.ControlloScansione, "verifica_aggiornamento"), \
                patch.object(bot, "sleep") as attendi, patch.object(bot, "time", return_value=100), \
                redirect_stderr(log), redirect_stdout(ripristino):
            self.assertEqual(bot.ascolta("token-finto", 123), 0)
        self.assertEqual(attendi.call_args_list, [call(n) for n in (2, 4, 8, 16, 30, 2)])
        self.assertEqual(offset_ricevuti, [31] * 8)
        self.assertEqual(log.getvalue().count("Connessione a Telegram interrotta"), 2)
        self.assertEqual(ripristino.getvalue().count("Connessione a Telegram ripristinata"), 1)
        sessione.close.assert_called_once_with()

    def test_status_riporta_i_componenti_a_riposo(self):
        with patch.multiple(bot, FILE_STATO=self.dati / "stato.json", PENDENTE=self.dati / "pendente.json",
                            BLOCCO_SCANNER=self.dati / "scanner.lock"), \
                patch.object(counter, "BLOCCO_DISPLAY", self.dati / "display.lock"), \
                patch.object(counter, "porta_display", return_value="COM3"), \
                patch.object(bot, "porta_esp32", return_value="COM4"), \
                patch.object(bot, "diagnostica_esp32", return_value=("IDLE", 1)), \
                patch.object(bot, "fotografa", return_value=Image.new("RGB", (1920, 1080))):
            risposta = bot.risposta_comando("status")
        for atteso in ("COM4 · IDLE", "IR · libero · D0=1", "Motore DC · fermo", "Motore passo-passo · fermo",
                       "Servo piattaforma · fermo", "1920×1080", "Display Turing · COM3", "OCR", "Google Sheets"):
            self.assertIn(atteso, risposta)

    def test_status_durante_scansione_usa_la_telemetria_senza_riaprire_le_periferiche(self):
        stato = self.dati / "stato.json"
        bot.scrivi_json(stato, {"fase": "attesa carta", "scatola": "BOX01", "carte": 6, "esp32": ["FEED", 0],
                              "fotocamera": "verificata", "aggiornato": datetime.now().astimezone().isoformat()})
        blocco = self.dati / "scanner.lock"
        with patch.multiple(bot, FILE_STATO=stato, PENDENTE=self.dati / "pendente.json", BLOCCO_SCANNER=blocco), \
                patch.object(counter, "porta_display", return_value=None), \
                patch.object(bot, "diagnostica_esp32") as seriale, patch.object(bot, "fotografa") as foto, \
                bot.blocco_esclusivo(blocco):
            risposta = bot.stato_corrente()
        self.assertIn("Carte scaricate · 6", risposta)
        self.assertIn("IR · occupato", risposta)
        self.assertIn("Motore DC · in movimento comandato", risposta)
        seriale.assert_not_called()
        foto.assert_not_called()

    def test_avvisi_di_recupero_e_timeout_carta(self):
        stato = self.dati / "stato.json"
        invio = MagicMock()

        def simula(_scatola, **opzioni):
            opzioni["avviso_recupero"](False)
            opzioni["avviso_recupero"](True)
            bot.scrivi_json(stato, {"sessione": "nuova", "carte": 2, "motivo_fine": "timeout_carta"})

        with patch.object(bot, "FILE_STATO", stato), patch("ciclo_scansione.avvia_scansione", side_effect=simula):
            bot.esegui_acquisizione("BOX01", None, Event(), invio, ("99:token", 123, True))
        avvisi = deque(chiamata.args[0] for chiamata in invio.send.call_args_list)
        data = int(bot.time())
        cursore = {}
        invia = Mock(return_value={"message_id": 81, "date": data})
        with patch.object(bot, "api_telegram") as api:
            bot.inoltra_avvisi(invia, avvisi, cursore, cursore.update, token="token", chat_id=123)
        invia.assert_called_once()
        self.assertIn("Sensore IR occupato", invia.call_args.args[0])
        api.assert_called_once_with("token", "deleteMessage", {"chat_id": 123, "message_id": 81})
        self.assertIsNone(cursore["avviso_ir"])
        consegna = Mock()
        bot.inoltra_fine_scansioni(consegna)
        fine = consegna.call_args.args[0]
        self.assertIn("Scansione terminata per timeout", fine)
        self.assertIn("Carte scaricate · 2", fine)

    def test_il_blocco_ir_restante_mantiene_un_avviso_fino_al_recupero_manuale(self):
        from ciclo_scansione import RecuperoIREsaurito

        invio = MagicMock()
        errore = "IR ancora occupato dopo il recupero automatico."

        def simula(_porta, _sessione, **opzioni):
            opzioni["avviso_recupero"](False)
            raise RecuperoIREsaurito(errore)

        with patch("ciclo_scansione.porta_esp32"), patch("ciclo_scansione.esegui", side_effect=simula), \
                patch("ciclo_scansione.registra_evento"), patch("ciclo_scansione.accesso_scansione") as blocco, \
                patch("ciclo_scansione.PENDENTE", bot.PENDENTE), \
                patch("ciclo_scansione.pubblica_stato", side_effect=partial(bot.scrivi_json, bot.FILE_STATO)), \
                patch("ciclo_scansione.registra_errore", side_effect=partial(bot.registra_errore, percorso=self.errori)):
            blocco.return_value.__enter__.return_value = True
            bot.esegui_acquisizione("BOX01", None, Event(), invio, ("token", 123, True))

        controllo = bot.ControlloScansione()
        controllo.avvisi.extend(chiamata.args[0] for chiamata in invio.send.call_args_list)
        cursore = {}
        data = int(bot.time())
        invia = Mock(return_value={"message_id": 81, "date": data})
        inoltra = partial(bot.inoltra_avvisi, invia, controllo.avvisi, token="token", chat_id=123)
        with self.assertRaises(PermissionError):
            inoltra(cursore, Mock(side_effect=PermissionError))
        inoltra(cursore, cursore.update)
        invia.assert_called_once()
        self.assertEqual(cursore["avviso_ir"], [123, 81, data])
        self.assertIn("/ciclorecupero", invia.call_args.args[0])
        bot.inoltra_errori(invia, cursore, cursore.update, Mock())
        invia.assert_called_once()
        self.assertIn(errore, bot.errori_recenti())
        fine = Mock()
        bot.inoltra_fine_scansioni(fine)
        self.assertIn("Scansione interrotta", fine.call_args.args[0])
        self.assertNotIn(errore, fine.call_args.args[0])

        bot.scrivi_json(self.cursore, cursore)
        cursore = bot.carica_cursore()
        with patch("operazioni_scanner.controlla_esp32") as controlla, patch.object(bot, "api_telegram") as api:
            controlla.side_effect = bot.protocollo.ErroreESP32("IR_BLOCKED")
            controllo.manutenzione("ciclorecupero", None, False)
            inoltra(cursore, cursore.update)
            api.assert_not_called()
            self.assertEqual(cursore["avviso_ir"], [123, 81, data])
            controlla.side_effect = None
            controllo.manutenzione("ciclorecupero", None, False)
            api.side_effect = [OSError("Telegram non disponibile"), True]
            with self.assertRaises(OSError):
                inoltra(cursore, cursore.update)
            self.assertEqual(cursore["avviso_ir"], [123, 81, data])
            inoltra(cursore, cursore.update)
        self.assertEqual(api.call_args_list, [call("token", "deleteMessage", {"chat_id": 123, "message_id": 81})] * 2)
        self.assertIsNone(cursore["avviso_ir"])
        self.assertEqual(invia.call_count, 3)
        self.assertIn("Operazione conclusa", invia.call_args.args[0])

    def test_riusa_ritaglio_senza_tunnel_e_cataloga_la_prima_carta(self):
        area = (.1, .2, .8, .9)
        with patch("telegram.calibrazione.seleziona_area") as seleziona, \
                patch("ciclo_scansione.avvia_scansione") as avvia, \
                patch.object(bot, "accoda_fine_scansione"):
            bot.esegui_acquisizione("BOX01", 2, Event(), MagicMock(), ("token", 123, None))
            opzioni = avvia.call_args.kwargs
            self.assertTrue(opzioni["conserva_calibrazione"])
            self.assertEqual(opzioni["seleziona_crop"](None, area), area)
            with self.assertRaises(ValueError):
                opzioni["seleziona_crop"](None, None)
            seleziona.assert_not_called()

    def test_solo_il_pulsante_corrente_della_chat_autorizzata_puo_salvare(self):
        controllo = bot.ControlloScansione()
        canale = Mock()
        controllo.ritaglio_attivo = (42, "nuova", canale)
        eventi = []
        for utente, versione in ((456, "nuova"), (123, "vecchia"), (123, "nuova"), (123, "nuova")):
            dato = f"crop:{versione}:salva"
            origine = {"message_id": 42, "from": {"id": 99}, "chat": {"id": 123, "type": "private"},
                       "reply_markup": {"inline_keyboard": [[{"callback_data": dato}]]}}
            indice = len(eventi) + 1
            eventi.append({"update_id": indice, "callback_query": {
                "id": str(indice), "message": origine, "from": {"id": utente}, "data": dato}})

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                if payload["offset"] > 4:
                    raise KeyboardInterrupt
                return eventi

        with patch.object(bot, "ControlloScansione", return_value=controllo), \
                patch.object(bot, "api_telegram", side_effect=api):
            self.assertEqual(bot.ascolta("99:token", 123), 0)
        canale.send.assert_called_once_with(("nuova", "salva"))

    def test_ritaglio_chat_aggiorna_la_foto_e_ignora_il_doppio_tocco(self):
        invio = MagicMock()
        invio.recv.side_effect = [("a", "0+"), ("a", "0+"), ("b", "passo"), ("c", "3-"), ("d", "salva")]
        mess = {"message_id": 42, "date": 100}
        with patch.object(bot, "token_hex", side_effect=list("abcd")), patch.object(requests, "post") as post:
            post.return_value.json.return_value = {"ok": True, "result": mess}
            area = bot.ritaglio_chat(Image.new("RGB", (800, 600)), None, "token", 123, Event(), invio)
        self.assertEqual(area, (.01, 0, 1, .95))
        self.assertEqual(post.call_count, 4)
        self.assertTrue(post.call_args_list[0].args[0].endswith("/sendPhoto"))
        for richiesta in post.call_args_list[1:]:
            self.assertTrue(richiesta.args[0].endswith("/editMessageMedia"))
            self.assertEqual(richiesta.kwargs["data"]["message_id"], 42)
            self.assertEqual(json.loads(richiesta.kwargs["data"]["media"])["media"], "attach://photo")
        invio.send.assert_called_with(mess)

    def test_pagina_irraggiungibile_apre_la_stessa_foto_in_chat(self):
        area = (.1, .2, .8, .9)
        foto = object()
        arresto = Event()
        with patch("telegram.calibrazione.seleziona_area", return_value=None), \
                patch("ciclo_scansione.avvia_scansione") as avvia, \
                patch.object(bot, "ritaglio_chat", return_value=area) as chat, \
                patch.object(bot, "accoda_fine_scansione"):
            invio = MagicMock()
            bot.esegui_acquisizione("BOX01", 2, arresto, invio, ("token", 123, True))
            ritaglio = avvia.call_args.kwargs["seleziona_crop"]
            self.assertEqual(ritaglio(foto, area), area)
            chat.assert_called_once_with(foto, area, "token", 123, arresto, invio)
            arresto.set()
            with self.assertRaisesRegex(OSError, "/stopscan"):
                ritaglio(foto, area)
            chat.assert_called_once()

    def test_il_link_calibrazione_viene_accodato_sia_al_salvataggio_sia_al_timeout(self):
        messaggio = {"message_id": 42, "date": 100}
        area = (.1, .2, .8, .9)
        for scaduta in (False, True):
            with self.subTest(scaduta=scaduta):
                invio = MagicMock()

                def seleziona(_foto, _token, _chat_id, annuncia, **_opzioni):
                    annuncia("https://calibrazione.example")
                    invio.send.assert_not_called()
                    if scaduta:
                        raise OSError("Tempo della calibrazione scaduto.")
                    return area

                def simula(_scatola, **opzioni):
                    self.assertEqual(opzioni["seleziona_crop"](None, None), area)
                    opzioni["pronto"]()

                with patch("telegram.calibrazione.seleziona_area", side_effect=seleziona), \
                        patch("ciclo_scansione.avvia_scansione", side_effect=simula), \
                        patch.object(bot, "api_telegram", return_value=messaggio) as api, \
                        patch.object(bot, "accoda_fine_scansione") as fine:
                    bot.esegui_acquisizione("BOX01", 2, Event(), invio, ("99:token", 123, True))

                api.assert_called_once_with("99:token", "sendMessage", ANY)
                self.assertEqual(api.call_args.args[2]["reply_markup"], {
                    "inline_keyboard": [[{"text": "Apri calibrazione",
                                          "web_app": {"url": "https://calibrazione.example"}}]],
                })
                self.assertEqual(invio.send.call_args_list[0], call(messaggio))
                if scaduta:
                    invio.send.assert_called_once()
                    self.assertIn("Tempo della calibrazione scaduto.", fine.call_args.args[0])
                else:
                    self.assertEqual(invio.send.call_args_list[1], call(True))

    def test_il_messaggio_di_avvio_stima_durata_e_orario_con_la_media_cumulativa(self):
        ora = datetime(2026, 12, 5, 23, 50).timestamp()
        casi = ((120, 0, (0, 0), "0:40:00", "20", "00:30:00"),
                (120, 20, (10, 255), "0:42:30", "25.5", "00:32:30"),
                (200, 1, (0, 0), "1:06:20", "20", "00:56:20"),
                (None, 20, (10, 255), None, None, None))
        for totale, scaricate, storico, stima, media, fine in casi:
            with self.subTest(totale=totale, scaricate=scaricate, storico=storico):
                invio = MagicMock()

                def simula(scatola, **opzioni):
                    self.assertTrue(opzioni["totale_sessione"])
                    stato = {"sessione": f"prova-{totale}-{scaricate}", "scatola": scatola,
                             "carte_iniziali": 77, "carte": 77 + scaricate}
                    if totale is not None:
                        stato.update(totale_sessione=totale, totale_previsto=77 + totale)
                    bot.scrivi_json(bot.FILE_STATO, stato)
                    opzioni["pronto"]()

                with patch.object(bot, "accoda_fine_scansione") as messaggio_fine, \
                        patch.object(bot, "time", return_value=ora), \
                        patch.object(bot, "tempi_scansione", return_value=storico) as tempi, \
                        patch("ciclo_scansione.avvia_scansione", side_effect=simula):
                    bot.esegui_acquisizione("BOX01", totale, Event(), invio, ("99:token", 123, True))

                conferma, messaggio = [chiamata.args[0] for chiamata in invio.send.call_args_list]
                self.assertIs(conferma, True)
                self.assertIn("Scansione avviata", messaggio)
                if stima is None:
                    self.assertNotIn("Tempo previsto", messaggio)
                    self.assertNotIn("Fine prevista", messaggio)
                    tempi.assert_not_called()
                else:
                    self.assertIn(f"Carte previste per la sessione · {totale}", messaggio)
                    self.assertIn(f"Tempo previsto · {stima} ({totale - scaricate} da scansionare × {media} s)", messaggio)
                    self.assertIn(f"Fine prevista · 06/12/2026 {fine}", messaggio)
                    riepilogo = messaggio_fine.call_args.args[0]
                    self.assertIn(f"Carte scaricate nella sessione · {scaricate}/{totale}", riepilogo)
                    self.assertIn(f"Conteggio scatola · {77 + scaricate}", riepilogo)

    def test_manutenzione_invia_il_ciclo_del_componente_scelto(self):
        controllo = bot.ControlloScansione()
        with patch.object(bot, "PENDENTE", self.dati / "pendente.json"), \
                patch("operazioni_scanner.controlla_esp32") as controlla:
            cicli = (("stepper", "STEPPER_PULSE"), ("motore", "DC_PULSE"), ("piattaforma", "RECOVER"),
                     ("ciclorecupero", "RECOVERY_CYCLE"))
            for comando, ciclo in cicli:
                with self.subTest(comando=comando):
                    controllo.manutenzione(comando, None, False)
                    self.assertEqual(controlla.call_args.kwargs["ciclo"], ciclo)
                    self.assertEqual(controlla.call_args.kwargs["recupera"], comando == "piattaforma")
                    self.assertIn("Operazione conclusa", controllo.avvisi[-1])
            avvisi = list(controllo.avvisi)
            self.assertIn("Motore DC e stepper fermi", avvisi[-1])
            self.assertIn("sensore IR è libero", avvisi[-3])
            self.assertEqual(avvisi[2::2], [("recupero_ir", None)] * 2)
            controlla.side_effect = bot.protocollo.ErroreESP32("IR_BLOCKED")
            controllo.manutenzione("piattaforma", None, False)
            controllo.manutenzione("ciclorecupero", None, False)
        self.assertIn("25 tentativi. Motori fermi", controllo.avvisi.pop())
        self.assertIn("IR ancora occupato dopo l’apertura", controllo.avvisi.pop())
        self.assertEqual(controlla.call_count, 6)

    def test_problemi_temporanei_o_di_chat_lasciano_la_foto_in_coda(self):
        foto = self.dati / "foto" / "SCT01"
        foto.mkdir(parents=True)
        nome = "SCT01_20261202-100000_ND_aaaaaaaaaaaa.jpg"
        (foto / nome).write_bytes(jpeg_di_prova())
        self.prepara_pulsanti().registra({"ID scansione": "aaaaaaaaaaaa", "File foto": nome,
                                         "Nome carta": "Kuriboh", "Passcode": "12345678"})
        bot.accoda_foto(nome)
        for codice, descrizione in ((429, "Too Many Requests"), (503, "Service Unavailable"), (400, "chat not found")):
            with self.subTest(codice=codice):
                risposta = requests.Response()
                risposta.status_code = codice
                risposta._content = json.dumps({"ok": False, "description": descrizione}).encode()
                with patch.object(bot.requests, "post", return_value=risposta), self.assertRaises(requests.HTTPError):
                    bot.inoltra_foto("token-finto", 123)
                self.assertTrue((self.coda / f"{nome}.da_inviare").is_file())

    def test_ripristina_cursore_senza_ripetere_gli_errori_precedenti(self):
        def riga(messaggio):
            return json.dumps({"data": "2026-12-02T18:20:00+01:00", "fase": "OCR", "messaggio": messaggio}).encode() + b"\n"

        vecchio = riga("Errore già registrato")
        nuovo = riga("Nuovo errore <OCR> & rete")
        self.errori.write_bytes(vecchio + nuovo[:10])
        self.cursore.write_bytes(b"{")
        cursore = bot.carica_cursore()
        self.assertEqual(cursore["errori"], len(vecchio))
        self.assertEqual(bot.carica_cursore(), cursore)
        copia, = self.dati.glob("*.corrotto.json")
        self.assertEqual(copia.read_bytes(), b"{")
        with self.errori.open("ab") as file:
            file.write(nuovo[10:])
        inviati = []
        bot.inoltra_errori(inviati.append, cursore, cursore.update, Mock())
        self.assertEqual(inviati, ["<b>Errore del catalogatore</b>\n\n02/12/2026 · 18:20:00\n"
                                  "Fase · OCR\nNuovo errore &lt;OCR&gt; &amp; rete"])
        self.assertEqual(cursore["errori"], len(vecchio + nuovo))

    def test_non_inoltra_il_csv_occupato_e_avanza_il_cursore(self):
        occupato = "OSError: CSV locale occupato."
        for fase in ("OCR scansione 000001", bot.FASE_SINCRONIZZAZIONE):
            bot.registra_errore(fase, occupato, self.errori)
        bot.registra_errore("OCR scansione 000001", "OSError: disco non accessibile", self.errori)
        cursore = {}
        invia = Mock(return_value={"message_id": 21, "date": int(bot.time())})
        rimuovi = Mock()

        for _ in range(2):
            bot.inoltra_errori(invia, cursore, cursore.update, rimuovi)

        invia.assert_called_once()
        self.assertIn("OSError: disco non accessibile", invia.call_args.args[0])
        self.assertEqual(cursore["errori"], self.errori.stat().st_size)
        self.assertEqual(cursore["errori_sync"], [])
        self.assertEqual(self.errori.read_text(encoding="utf-8").count(occupato), 2)
        rimuovi.assert_not_called()

    def test_gli_avvisi_ocr_storici_mostrano_l_esito_senza_traceback(self):
        bot.registra_errore("OCR scansione 000001", "ONNXRuntimeError: Traceback\n  File C:/dati/privato.py", self.errori)
        cursore = {}
        invia = Mock()
        bot.inoltra_errori(invia, cursore, cursore.update, Mock())
        for testo in (invia.call_args.args[0], bot.errori_recenti()):
            self.assertIn("OCR scansione 000001", testo)
            self.assertIn("conservata in coda", testo)
            self.assertNotIn("privato.py", testo)
        self.assertIn("privato.py", self.errori.read_text(encoding="utf-8"))

    def test_con_la_risincronizzazione_rimuove_solo_gli_avvisi_sheets_e_ritenta_la_cancellazione(self):
        fase = bot.FASE_SINCRONIZZAZIONE
        bot.registra_errore(fase, "ReadTimeout: prima sincronizzazione fallita", self.errori)
        bot.registra_errore(fase, "CatalogoOccupato: catalogo in sincronizzazione", self.errori)
        with self.errori.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"fase": fase, "data": "data non valida", "messaggio": "Errore HTTP"}) + "\n")
        bot.registra_errore("OCR", "Errore distinto", self.errori)
        invia = Mock(side_effect=[{"message_id": n, "date": int(bot.time())} for n in (21, 22, 23, 24)])
        rimuovi = Mock(side_effect=[OSError("Telegram non disponibile"), True, True, True])
        cursore = {}
        bot.inoltra_errori(invia, cursore, cursore.update, rimuovi)
        self.assertEqual(invia.call_count, 4)
        rimuovi.assert_not_called()
        self.assertEqual([voce[0] for voce in cursore["errori_sync"]], [21, 22, 23])
        self.cursore.write_text(json.dumps(cursore), encoding="utf-8")
        cursore = bot.carica_cursore()

        locale = bot.CatalogoLocale(bot.FILE_CATALOGO)
        google = Mock(id_foglio="foglio-test")
        google.leggi.return_value = bot.COLONNE, {}
        bot.CatalogoSincronizzato(locale, google).sincronizza()
        bot.inoltra_errori(invia, cursore, cursore.update, rimuovi)
        self.assertEqual([voce[0] for voce in cursore["errori_sync"]], [21])
        bot.inoltra_errori(invia, cursore, cursore.update, rimuovi)
        self.assertEqual([c.args[0] for c in rimuovi.call_args_list], [21, 22, 23, 21])
        self.assertEqual(cursore["errori_sync"], [])
        self.assertEqual(invia.call_count, 4)
        self.assertIn("prima sincronizzazione fallita", self.errori.read_text(encoding="utf-8"))

    def test_impaginazione_rispetta_il_limite_senza_spezzare_caratteri_o_entita(self):
        testo = bot.messaggio("Scansione", "<carta> & 🃏" * 1000, limite=1024)
        self.assertTrue(testo.startswith("<b>Scansione</b>\n\n&lt;carta&gt; &amp; 🃏"))
        self.assertTrue(testo.endswith("…"))
        visibile = unescape(testo.replace("<b>", "").replace("</b>", ""))
        self.assertLessEqual(len(visibile.encode("utf-16-le")) // 2, 1024)

    def test_comandi_scansione_solo_dalla_chat_privata_e_senza_ripetere_avvii(self):
        def aggiornamento(numero, testo, *, chat=123, data=100, **campi):
            return {"update_id": numero, "message": {
                "chat": {"id": chat, "type": "private"}, "text": testo, "date": data, "message_id": numero, **campi,
            }}

        risposta = {"reply_to_message": {"message_id": 42}}
        comandi = [
            aggiornamento(1, "/startscan", chat=456),
            aggiornamento(2, "/startscan", data=99),
            aggiornamento(3, "/start"),
            aggiornamento(4, "/startscan@Bot SCT02"),
            aggiornamento(5, "120"),
            aggiornamento(6, "120", chat=456, **risposta),
            aggiornamento(7, "120", forward_origin={"type": "user"}, **risposta),
            aggiornamento(8, "120", data=99, **risposta),
            aggiornamento(9, "120", **risposta),
            aggiornamento(10, "120", **risposta),
            aggiornamento(11, "no", reply_to_message={"message_id": 43}),
            aggiornamento(12, "no", reply_to_message={"message_id": 43}),
            aggiornamento(13, "/stopscan"),
        ]
        risposte = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "setMyCommands":
                self.assertEqual(payload["scope"], {"type": "chat", "chat_id": 123})
                self.assertEqual({voce["command"] for voce in payload["commands"]}, {"start", *bot.CATEGORIE})
                return True
            if metodo == "getUpdates":
                rimasti = [comando for comando in comandi if comando["update_id"] >= payload["offset"]]
                if not rimasti:
                    raise KeyboardInterrupt
                return rimasti
            if metodo != "sendMessage":
                return None
            risposte.append(payload["text"])
            if "Parametri scansione" in payload["text"] or "Prima carta" in payload["text"]:
                return {"message_id": 43 if "Prima carta" in payload["text"] else 42}
            if payload["text"] == "Avvio in corso":
                raise OSError("Risposta Telegram persa")

        with patch.object(bot, "ControlloScansione") as controllo, patch.object(bot, "api_telegram", side_effect=api), \
                patch.object(bot, "time", return_value=100), patch.object(bot, "sleep"):
            scansione = controllo.return_value
            scansione.avvisi = []
            scansione.lavoro = None
            scansione.avvia.return_value = "Avvio in corso"
            scansione.ferma.return_value = "Arresto richiesto"
            bot.ascolta("token-finto", 123)

        scansione.avvia.assert_called_once_with("SCT02", 120, ("token-finto", 123, False), eseguito=ANY)
        scansione.ferma.assert_called_once_with(eseguito=ANY)
        self.assertIn("Serve un nuovo comando", risposte[0])
        self.assertIn("Scegli una categoria", risposte[1])
        self.assertIn("Scatola · SCT02", risposte[2])
        self.assertIn("Serve un nuovo comando", risposte[3])
        self.assertIn("Serve un nuovo comando", risposte[4])
        self.assertIn("Prima carta", risposte[5])
        self.assertEqual(risposte[6:], ["Avvio in corso", "Arresto richiesto"])
        self.assertEqual(bot.leggi_json(self.cursore)["update"], 14)

    def test_catalogo_restituisce_il_link_configurato_a_ogni_richiesta_privata(self):
        richieste = iter([
            ("/catalogo", 456, "private"),
            ("/catalogo", 123, "group"),
            ("/help", 123, "private"),
            ("/catalogo", 123, "private"),
            ("/catalogo@Bot", 123, "private"),
        ])
        risposte = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "setMyCommands":
                comandi = {voce["command"] for voce in payload["commands"]}
                self.assertEqual(comandi, {"start", *bot.CATEGORIE})
            elif metodo == "getUpdates":
                richiesta = next(richieste, None)
                if richiesta is None:
                    raise KeyboardInterrupt
                testo, chat, tipo = richiesta
                return [{"update_id": payload["offset"], "message": {
                    "chat": {"id": chat, "type": tipo}, "message_id": payload["offset"] + 1, "text": testo,
                }}]
            elif metodo == "sendMessage":
                self.assertEqual(payload["chat_id"], 123)
                risposte.append(payload["text"])

        with patch.dict(os.environ, {"CATALOGATORE_FOGLIO_ID": "  foglio-prova_123  "}), \
                patch.object(bot, "api_telegram", side_effect=api):
            self.assertEqual(bot.ascolta("token-finto", 123), 0)

        guida, primo_link, secondo_link = risposte
        self.assertIn("Scegli una categoria", guida)
        self.assertIn("https://docs.google.com/spreadsheets/d/foglio-prova_123/edit", primo_link)
        self.assertEqual(primo_link, secondo_link)

    def test_sottomenu_naviga_nello_stesso_messaggio_e_usa_la_diretta_esistente(self):
        chat = {"id": 123, "type": "private"}
        aggiornamenti = [{"update_id": 1, "message": {"chat": chat, "text": "/start", "message_id": 1}}]
        for id_, azione, utente in ((2, "menu:webcam", 123), (3, "esegui:live", 456),
                                    (4, "esegui:live", 123), (5, "esegui:livestatus", 123),
                                    (6, "esegui:stoplive", 123), (7, "menu:", 123)):
            aggiornamenti.append({"update_id": id_, "callback_query": {
                "id": str(id_), "from": {"id": utente}, "data": azione,
                "message": {"chat": chat, "message_id": 81},
            }})
        api_chiamate = []

        def api(_token, metodo, payload, **_kwargs):
            api_chiamate.append((metodo, payload))
            if metodo == "getUpdates":
                self.assertIn("callback_query", payload["allowed_updates"])
                if payload["offset"] > 7:
                    raise KeyboardInterrupt
                return aggiornamenti

        with patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "Diretta") as diretta:
            diretta.return_value.avvia.return_value = "https://video.example.com"
            diretta.return_value.stato.return_value = "Webcam di test"
            self.assertEqual(bot.ascolta("token-finto", 123), 0)
        diretta.return_value.avvia.assert_called_once()
        self.assertEqual(diretta.return_value.ferma.call_count, 2)
        invii = [p for metodo, p in api_chiamate if metodo == "sendMessage"]
        self.assertEqual(len(invii), 1)
        categorie = ["📸 Scansione", "🎥 Webcam", "🃏 Carte", "🗂️ Archivio",
                     "📊 Statistiche", "🔎 Diagnostica", "🛠️ Manutenzione", "⚙️ Impostazioni"]
        descrizione, = [p["description"] for metodo, p in api_chiamate if metodo == "setMyDescription"]
        self.assertIn("/start", descrizione)
        self.assertNotIn("/status", descrizione)
        nativo, = [p for metodo, p in api_chiamate if metodo == "setMyCommands"]
        self.assertEqual([voce["command"] for voce in nativo["commands"]], ["start", *bot.CATEGORIE])
        self.assertEqual([voce["description"] for voce in nativo["commands"]],
                         ["Apri il menu del catalogatore", *categorie])
        tastiera = invii[0]["reply_markup"]["inline_keyboard"]
        self.assertEqual([len(riga) for riga in tastiera], [2, 2, 2, 2, 1])
        self.assertEqual([pulsante["text"] for riga in tastiera for pulsante in riga], [*categorie, "❌"])
        modifiche = [p for metodo, p in api_chiamate if metodo == "editMessageText"]
        self.assertEqual([p["message_id"] for p in modifiche], [81] * 5)
        self.assertIn("/snapshot", modifiche[0]["text"])
        self.assertEqual([riga[0]["text"] for riga in modifiche[0]["reply_markup"]["inline_keyboard"]],
                         ["/live", "/stoplive", "/snapshot", "/livestatus", "← Categorie", "❌"])
        self.assertEqual(modifiche[1]["reply_markup"]["inline_keyboard"][0][0]["web_app"],
                         {"url": "https://video.example.com"})
        self.assertIn("Scegli una categoria", modifiche[-1]["text"])
        self.assertCountEqual(set(bot.COMANDI) - {"help", "start"},
                              [nome for _, comandi in bot.CATEGORIE.values() for nome in comandi])

    def test_scatole_conta_le_copie_attive_nella_scatola_corrente_e_somma_i_prezzi_per_fonte(self):
        self.assertIn("Nessuna scatola con copie attive.", bot.pagina_scatole()[0])
        locale = bot.CatalogoLocale(bot.FILE_CATALOGO)
        carta = {"Nome carta": "Kuriboh", "Codice set": "ABC-IT001", bot.CODICE_CARTA: "12345678"}
        tcg, low, avg = bot.COLONNE_PREZZO
        copie = [
            carta | {"Scatola": "BOX01", low: "0.10", avg: "0.20", tcg: "1.25",
                     bot.LINK_CARDMARKET: f"https://example.test/1{bot.SUFFISSO_STIMA_CARDMARKET}"},
            carta | {"Scatola": "BOX02", bot.SCATOLA_DESTINAZIONE: "box01", low: "0.20", avg: "0.30", tcg: "n.d."},
            carta | {"Scatola": "BOX01", bot.ESITO: bot.DA_RIGUARDARE},
            {"Scatola": "BOX02", tcg: "0"},
            {"Scatola": "BOX01", bot.STATO_COPIA: bot.ESCLUSA, low: "99", avg: "99", tcg: "99"},
            {"Scatola": "BOX03", bot.STATO_COPIA: bot.ESCLUSA, low: "99", avg: "99", tcg: "99"},
        ]
        for identificativo, copia in enumerate(copie, 1):
            locale.registra({"ID scansione": str(identificativo), **copia})
        locale.stato_scatola("BOX01", azzera=True)

        testo, _ = bot.pagina_scatole()
        self.assertIn("Scatole catalogate · 2", testo)
        self.assertIn("BOX01 · Copie 3 · Riconosciute 2\nTCGplayer · 1,25 € (1/3 con prezzo)\n"
                      "Cardmarket Low · 0,30 € (2/3 con prezzo, stime 1)\n"
                      "Cardmarket Avg · 0,50 € (2/3 con prezzo, stime 1)", testo)
        self.assertIn("BOX02 · Copie 1 · Riconosciute 0\nTCGplayer · 0,00 € (1/1 con prezzo)\n"
                      "Cardmarket Low · Nessun prezzo\nCardmarket Avg · Nessun prezzo", testo)
        self.assertNotIn("BOX03", testo)

    def test_scatole_risponde_nella_chat_privata_da_comando_e_menu_e_sfoglia_le_pagine(self):
        locale = bot.CatalogoLocale(bot.FILE_CATALOGO)
        for numero in (3, 1, 2):
            locale.registra({"ID scansione": str(numero), "Scatola": f"BOX{numero:02d}"})
        chat = {"id": 123, "type": "private"}
        aggiornamenti = [{"update_id": id_, "message": {"chat": origine, "message_id": id_, "text": testo}}
                        for id_, (origine, testo) in enumerate(((chat | {"id": 456}, "/scatole"),
                                                               (chat | {"type": "group"}, "/scatole"),
                                                               (chat, "/scatole"), (chat, "/statistiche")), 1)]
        risposte = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                passo = payload["offset"]
                if passo == 0:
                    return aggiornamenti
                azioni = {5: ("esegui:scatole", 123), 6: ("scatolepagina:1", 456),
                          7: ("scatolepagina:1", 123), 8: ("scatolepagina:0", 123)}
                if passo not in azioni:
                    raise KeyboardInterrupt
                azione, utente = azioni[passo]
                return [{"update_id": passo, "callback_query": {
                    "id": str(passo), "from": {"id": utente}, "data": azione,
                    "message": {"chat": chat, "from": {"id": 99}, "message_id": 81,
                                "reply_markup": risposte[-1]["reply_markup"]},
                }}]
            if metodo in {"sendMessage", "editMessageText"}:
                risposte.append(payload)

        with patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "OPZIONI_PER_PAGINA", 2):
            self.assertEqual(bot.ascolta("99:token-finto", 123), 0)
        diretto, menu, prima, seconda, ritorno = risposte
        self.assertIn([{"text": "/scatole", "callback_data": "esegui:scatole"}],
                      menu["reply_markup"]["inline_keyboard"])
        self.assertEqual(diretto["text"], prima["text"])
        self.assertIn("Pagina 1 di 2", prima["text"])
        self.assertLess(prima["text"].index("BOX01"), prima["text"].index("BOX02"))
        self.assertNotIn("BOX03", prima["text"])
        self.assertIn("Pagina 2 di 2", seconda["text"])
        self.assertIn("BOX03", seconda["text"])
        self.assertEqual(ritorno["text"], prima["text"])
        self.assertEqual([risposta["message_id"] for risposta in (prima, seconda, ritorno)], [81] * 3)

    def test_terminali_risponde_in_privato_da_comando_e_menu_con_le_righe_correnti(self):
        chat = {"id": 123, "type": "private"}
        token = "99:token-finto"
        timbro = "[06/12/2026 13:43:02]"
        acquisizione = self.dati / "Acquisizione.log"
        acquisizione.write_bytes(f"Prima riga\r\n{timbro} Ritaglio <60°> & {token}\r\n\r\n".encode("utf-8"))
        (self.dati / "altro.txt").write_text("Estraneo", encoding="utf-8")
        aggiornamenti = [{"update_id": id_, "message": {
            "chat": origine, "message_id": id_, "text": "/terminali",
        }} for id_, origine in enumerate((chat | {"id": 456}, chat | {"type": "group"}, chat), 1)]
        for id_, azione, utente in ((4, "menu:diagnostica", 123), (5, "esegui:terminali", 456),
                                    (6, "esegui:terminali", 123)):
            aggiornamenti.append({"update_id": id_, "callback_query": {
                "id": str(id_), "from": {"id": utente}, "data": azione,
                "message": {"chat": chat, "message_id": 81},
            }})
        risposte = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                if payload["offset"] > 6:
                    raise KeyboardInterrupt
                return aggiornamenti
            if metodo in {"sendMessage", "editMessageText"}:
                risposte.append(payload)
            if metodo == "sendMessage":
                acquisizione.write_text(f"{timbro} Scatto successivo", encoding="utf-8")

        with patch.dict(os.environ, {terminali.CARTELLA_TERMINALI: str(self.dati)}), \
                patch.object(bot, "api_telegram", side_effect=api), \
                patch.object(terminali, "datetime", wraps=datetime) as orologio:
            orologio.now.return_value = datetime(2026, 12, 6, 13, 43, 2)
            self.assertEqual(terminali.esegui_in_terminale("Telegram", bot.ascolta, (token, 123)), 0)

        comando, menu, pulsante = risposte
        self.assertIn({"text": "/terminali", "callback_data": "esegui:terminali"},
                      [riga[0] for riga in menu["reply_markup"]["inline_keyboard"]])
        righe = [f"Telegram · {timbro} Bot del catalogatore in ascolto.", "OCR · Nessuna riga.",
                 "Google Sheets · Nessuna riga.", "Display Turing · Nessuna riga."]
        self.assertEqual(comando["text"].split("\n\n")[1:],
                         [*righe, f"Acquisizione · {timbro} Ritaglio &lt;60°&gt; &amp; [token omesso]"])
        self.assertEqual(pulsante["message_id"], 81)
        self.assertEqual(pulsante["text"].split("\n\n")[1:],
                         [*righe, f"Acquisizione · {timbro} Scatto successivo"])

    def test_terminali_mantiene_tutte_le_righe_entro_il_limite_di_telegram(self):
        timbro = "[06/12/2026 13:43:02]"
        riga_lunga = f"{timbro} " + "📸" * 5000
        for titolo in terminali.PRINCIPALI:
            (self.dati / f"{titolo}.log").write_text(f"Prima riga\n{riga_lunga}\n\n", encoding="utf-8")
        with patch.dict(os.environ, {terminali.CARTELLA_TERMINALI: str(self.dati)}):
            self.assertEqual(terminali.ultima_riga(self.dati / "Telegram.log"), riga_lunga)
            risposta = bot.terminali_recenti("99:token-finto")
        corpo = unescape(risposta.split("\n\n", 1)[1])
        self.assertLessEqual(len(corpo.encode("utf-16-le")) // 2, 4096 - len("Terminali\n\n"))
        righe = corpo.split("\n\n")
        self.assertEqual([riga.partition(" · ")[0] for riga in righe], list(terminali.PRINCIPALI))
        for titolo, riga in zip(terminali.PRINCIPALI, righe, strict=True):
            self.assertTrue(riga.startswith(f"{titolo} · {timbro}"))
            self.assertTrue(riga.endswith("…"))

    def test_terminali_indica_come_avviare_la_finestra_quando_mancano_i_registri(self):
        with patch.dict(os.environ, {terminali.CARTELLA_TERMINALI: ""}):
            self.assertIn("Avvia catalogatore.cmd", bot.terminali_recenti("99:token-finto"))

    def test_turing_risponde_con_i_due_conteggi_solo_nella_chat_autorizzata(self):
        conteggi = self.dati / "conteggi_sheets.json"
        bot.scrivi_json(bot.FILE_STATO, {"scatola": "BOX01", "carte": 41, "fase": "fotografia"})
        bot.scrivi_json(conteggi, {"BOX01": 39, "BOX02": 7})
        aggiornamenti = [{"update_id": id_, "message": {
            "chat": {"id": chat, "type": "private"}, "message_id": id_, "text": "/turing",
        }} for id_, chat in enumerate((456, 123), 1)]
        risposte = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                if payload["offset"] > 2:
                    raise KeyboardInterrupt
                return aggiornamenti
            if metodo == "sendMessage":
                risposte.append(payload["text"])

        with patch.object(bot, "api_telegram", side_effect=api), \
                patch.object(bot, "COUNT_SHEETS", conteggi):
            self.assertEqual(bot.ascolta("token-finto", 123), 0)
            bot.CatalogoLocale(bot.FILE_CATALOGO).registra({"ID scansione": 1, "Scatola": "BOX01"})
            bot.scrivi_json(bot.FILE_STATO, {"scatola": "BOX01", "carte": 41, "fase": "fermo"})
            totale = bot.risposta_comando("turing")
            self.assertIn("Tutte le scatole", totale)
            self.assertIn("Carte scaricate · 00001", totale)
            self.assertIn("Riconosciute su Google Sheets · 00046", totale)
            conteggi.write_text("corrotto", encoding="ascii")
            self.assertIn("Riconosciute su Google Sheets · Non disponibile", bot.risposta_comando("turing"))
        risposta, = risposte
        self.assertIn("Scatola · BOX01", risposta)
        self.assertIn("Carte scaricate · 00041", risposta)
        self.assertIn("Riconosciute su Google Sheets · 00039", risposta)

    def test_modifica_menu_identico_non_interrompe_il_bot(self):
        for descrizione in ("Bad Request: message is not modified", "Bad Request: BUTTON_URL_INVALID"):
            corpo = io.BytesIO(json.dumps({"description": descrizione}).encode())
            errore = HTTPError("https://example.com", 400, "Bad Request", {}, corpo)
            with patch.object(bot, "urlopen", side_effect=errore):
                if "not modified" in descrizione:
                    self.assertIsNone(bot.api_telegram("123:token", "editMessageText", {}))
                else:
                    with self.assertRaises(HTTPError):
                        bot.api_telegram("123:token", "editMessageText", {})

    def test_catalogo_csv_invia_il_file_corrente_solo_alla_chat_privata_autorizzata(self):
        catalogo = self.dati / "catalogo_locale.csv"
        primo = b"\xef\xbb\xbfNome carta;Codice set\r\nKuriboh;MRD-I071\r\n"
        secondo = primo + b"Exodia;LOB-I101\r\n"
        richieste = iter([
            (456, "private", None),
            (123, "group", None),
            (123, "private", None),
            (123, "private", primo),
            (123, "private", secondo),
        ])
        messaggi = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                richiesta = next(richieste, None)
                if richiesta is None:
                    raise KeyboardInterrupt
                chat, tipo, contenuto = richiesta
                if contenuto is not None:
                    catalogo.write_bytes(contenuto)
                return [{"update_id": payload["offset"], "message": {
                    "chat": {"id": chat, "type": tipo}, "message_id": payload["offset"] + 1, "text": "/catalogocsv", "date": 100,
                }}]
            if metodo == "sendMessage":
                messaggi.append(payload)

        with patch.object(bot, "FILE_CATALOGO", catalogo), patch.object(bot, "time", return_value=100), \
                patch.object(bot, "api_telegram", side_effect=api), patch.object(bot.requests, "post") as invio:
            invio.return_value.json.return_value = {"ok": True}
            self.assertEqual(bot.ascolta("token-finto", 123), 0)

        self.assertEqual(len(messaggi), 1)
        self.assertEqual(messaggi[0]["chat_id"], 123)
        self.assertIn("non è ancora disponibile", messaggi[0]["text"])
        self.assertEqual(invio.call_count, 2)
        for chiamata, contenuto in zip(invio.call_args_list, (primo, secondo)):
            self.assertTrue(chiamata.args[0].endswith("/sendDocument"))
            self.assertEqual(chiamata.kwargs["data"]["chat_id"], 123)
            self.assertEqual(json.loads(chiamata.kwargs["data"]["reply_markup"]), bot.tastiera_elimina())
            self.assertEqual(chiamata.kwargs["files"], {"document": (catalogo.name, contenuto, "text/csv")})

    def test_pulisci_chat_cancella_solo_i_messaggi_della_chat_privata_autorizzata(self):
        richieste = iter([
            {"chat": {"id": 456, "type": "private"}},
            {"chat": {"id": 123, "type": "group"}},
            {"date": 99},
            {"forward_origin": {"type": "user"}},
            {},
        ])
        cancellati = set()
        risposte = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "setMyCommands":
                self.assertEqual({voce["command"] for voce in payload["commands"]}, {"start", *bot.CATEGORIE})
            elif metodo == "getUpdates":
                richiesta = next(richieste, None)
                if richiesta is None:
                    raise KeyboardInterrupt
                return [{"update_id": payload["offset"], "message": {
                    "chat": {"id": 123, "type": "private"}, "text": "/puliscichat",
                    "date": 100, "message_id": 520, **richiesta,
                }}]
            elif metodo == "deleteMessages":
                self.assertEqual(payload["chat_id"], 123)
                self.assertEqual(bot.leggi_json(self.cursore)["update"], 5)
                identificativi = payload["message_ids"]
                self.assertLessEqual(len(identificativi), 100)
                if 518 in identificativi:
                    corpo = io.BytesIO(b'''{"description":"Bad Request: message can't be deleted for everyone"}''')
                    raise HTTPError("https://example.com", 400, "Bad Request", {}, corpo)
                self.assertTrue(cancellati.isdisjoint(identificativi))
                cancellati.update(identificativi)
                return True
            elif metodo == "sendMessage":
                risposte.append(payload["text"])

        with patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=100):
            self.assertEqual(bot.ascolta("token-finto", 123), 0)

        self.assertEqual(cancellati, set(range(21, 521)) - {518})
        self.assertEqual(len(risposte), 2)
        self.assertTrue(all("Serve un nuovo comando" in risposta for risposta in risposte))

    def test_start_scan_chiede_scatola_e_totale_e_permette_di_correggere_la_risposta(self):
        messaggi = [
            ("/startscan", None), ("SCT0 120", 31), ("SCT02 0", 32), ("box7a auto", 33),
            ("forse", 34), ("sì", 35),
        ]
        risposte, cancellati = [], []

        def scansione_pronta(*_args, eseguito):
            self.assertEqual(cancellati, [31, 32, 33, 34])
            eseguito()

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                if not messaggi:
                    raise KeyboardInterrupt
                testo, id_richiesta = messaggi.pop(0)
                ricevuto = {"chat": {"id": 123, "type": "private"}, "text": testo, "date": 100, "message_id": 7 - len(messaggi)}
                if id_richiesta is not None:
                    ricevuto["reply_to_message"] = {"message_id": id_richiesta}
                return [{"update_id": 6 - len(messaggi), "message": ricevuto}]
            if metodo == "sendMessage":
                risposte.append(payload)
                return {"message_id": 30 + len(risposte)}
            if metodo == "deleteMessage":
                cancellati.append(payload["message_id"])

        controllo = bot.ControlloScansione()
        with patch.object(bot, "ControlloScansione", return_value=controllo), \
                patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=100), \
                patch.multiple(bot, BLOCCO_SCANNER=self.dati / "scanner.lock", PENDENTE=self.dati / "pendente.json"), \
                patch.object(controllo, "avvia", side_effect=scansione_pronta) as avvia:
            self.assertEqual(bot.ascolta("token-finto", 123), 0)

        self.assertCountEqual(cancellati, [2, 3, 4, 5, 6, 7, 31, 32, 33, 34, 35])
        self.assertIn("SCT02 120", risposte[0]["text"])
        self.assertIn("Usa cinque lettere o cifre", risposte[1]["text"])
        self.assertIn("numero intero positivo", risposte[2]["text"])
        for risposta in risposte[:3]:
            self.assertEqual(risposta["reply_markup"], {"force_reply": True})
        self.assertIn("Scatola · BOX7A", risposte[3]["text"])
        self.assertIn("Carte previste per la sessione · automatico", risposte[3]["text"])
        self.assertIn("Prima carta", risposte[3]["text"])
        avvia.assert_called_once_with("BOX7A", None, ("token-finto", 123, True), eseguito=ANY)

    def test_i_pulsanti_della_calibrazione_avviano_una_sola_volta_con_la_scelta_toccata(self):
        for scelta, conserva in (("si", True), ("no", False), ("riusa", None), ("chat_si", True), ("chat_no", False)):
            with self.subTest(scelta=scelta):
                self.cursore.unlink(missing_ok=True)
                chat = {"id": 123, "type": "private"}
                richiesta = {"message_id": 9, "from": {"id": 99}, "chat": chat, "date": 100}
                comando = {"message": {"chat": chat, "date": 100, "text": "/startscan BOX01 12", "message_id": 3}}
                risposte = []

                def api(_token, metodo, payload, **_kwargs):
                    if metodo == "getUpdates":
                        indice = max(payload["offset"], 1)
                        if indice == 1:
                            return [{"update_id": 1, **comando}]
                        if indice in (2, 3, 4):
                            origine = richiesta if indice != 2 else richiesta | {"message_id": 8}
                            callback = {"id": str(indice), "message": origine, "from": {"id": 123},
                                        "data": f"calibrazione:{scelta}"}
                            return [{"update_id": indice, "callback_query": callback}]
                        raise KeyboardInterrupt
                    if metodo == "sendMessage":
                        richiesta["reply_markup"] = payload["reply_markup"]
                        return richiesta
                    if metodo == "answerCallbackQuery":
                        risposte.append(payload)

                controllo = bot.ControlloScansione()
                with patch.object(bot, "ControlloScansione", return_value=controllo), \
                        patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=100), \
                        patch.object(bot, "leggi_area", return_value=(0, 0, 1, 1)), \
                        patch.object(controllo, "avvia", return_value=None) as avvia:
                    self.assertEqual(bot.ascolta("99:token", 123), 0)
                self.assertEqual(richiesta["reply_markup"]["inline_keyboard"], [
                    [{"text": "Sì · in chat", "callback_data": "calibrazione:chat_si"},
                     {"text": "No · in chat", "callback_data": "calibrazione:chat_no"}],
                    [{"text": "Sì · Mini App", "callback_data": "calibrazione:si"},
                     {"text": "No · Mini App", "callback_data": "calibrazione:no"}],
                    [{"text": "Sì, riusa ritaglio salvato", "callback_data": "calibrazione:riusa"}],
                ])
                opzioni = ("99:token", 123, conserva) + (("chat",) if scelta.startswith("chat_") else ())
                avvia.assert_called_once_with("BOX01", 12, opzioni, eseguito=ANY)
                self.assertIn("text", risposte[0])
                self.assertNotIn("text", risposte[1])
                self.assertIn("text", risposte[2])

    def test_comandi_con_parametro_accettano_le_risposte_alle_rispettive_richieste(self):
        comandi = [
            ("/fotocarta", None), ("0", 31), ("123", 32),
            ("/archiviapendente", None), ("124", 33),
            ("/azzeracontatore", None), ("box7a", 34),
            ("/azzeracatalogo", None), ("/azzeraconferma", None), ("a0b1c2", 35),
            ("/startscan BOX7A 130", None), ("no", 36),
        ]
        moduli = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                indice = max(payload["offset"] - 1, 0)
                if indice == len(comandi):
                    raise KeyboardInterrupt
                testo, id_risposta = comandi[indice]
                ricevuto = {"chat": {"id": 123, "type": "private"}, "date": 100, "text": testo, "message_id": indice + 1}
                if id_risposta:
                    ricevuto["reply_to_message"] = {"message_id": id_risposta}
                return [{"update_id": indice + 1, "message": ricevuto}]
            if metodo == "sendMessage" and any(titolo in payload["text"] for titolo in ("Parametri", "Prima carta")):
                moduli.append(payload["text"])
                return {"message_id": 30 + len(moduli)}
            if metodo == "sendMessage":
                return {"message_id": 50}

        controllo = bot.ControlloScansione()
        with patch.object(bot, "ControlloScansione", return_value=controllo), \
                patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=100), \
                patch.object(bot, "token_hex", return_value="a0b1c2"), \
                patch.object(bot, "invia_foto_carta", return_value=None) as invia, \
                patch.object(controllo, "avvia_manutenzione", return_value=None) as manutenzione, \
                patch.object(controllo, "azzera_contatore", return_value=None) as azzera, \
                patch.object(controllo, "avvia", return_value=None) as avvia:
            self.assertEqual(bot.ascolta("99:token-finto", 123), 0)

        self.assertEqual(len(moduli), 6)
        self.assertIn("da 1 a 100000", moduli[1])
        invia.assert_called_once_with("99:token-finto", 123, "000123", gestione=True)
        self.assertEqual(manutenzione.call_args_list, [
            call("archiviapendente", "000124", eseguito=ANY), call("azzeracatalogo", eseguito=ANY),
        ])
        azzera.assert_called_once_with("BOX7A", eseguito=ANY)
        avvia.assert_called_once_with("BOX7A", 130, ("99:token-finto", 123, False), eseguito=ANY)

    def test_azzera_contatore_riprende_da_zero_conservando_righe_e_altre_scatole(self):
        locale = bot.CatalogoLocale(self.dati / "catalogo.csv")
        for id_, scatola in (("aaaaaaaaaaaa", "BOX7A"), ("000001", "BOX7A"), ("000002", "SCT01")):
            locale.registra({"ID scansione": id_, "Scatola": scatola})
        self.assertEqual(locale.stato_scatola("BOX7A"), (2, 2))
        blocco = self.dati / "scanner.lock"
        controllo = bot.ControlloScansione()
        with patch.multiple(bot, BLOCCO_SCANNER=blocco, FILE_CATALOGO=locale.percorso, PENDENTE=self.dati / "pendente"):
            with bot.blocco_esclusivo(blocco):
                self.assertIn("Scanner occupato", controllo.azzera_contatore("BOX7A"))
            self.assertIn("Contatore azzerato", controllo.azzera_contatore("BOX7A"))
        self.assertEqual(locale.stato_scatola("BOX7A"), (0, 2))
        locale.registra({"ID scansione": "000003", "Scatola": "BOX7A"})
        self.assertEqual(bot.CatalogoLocale(locale.percorso).stato_scatola("BOX7A"), (1, 3))
        self.assertEqual(locale.stato_scatola("SCT01"), (1, 3))
        self.assertEqual(len(locale.leggi()[1]), 4)

    def test_azzera_scatola_richiede_conferma_per_la_sola_scatola_indicata(self):
        comandi = iter([
            {"text": "/azzerascatola BOX7B"}, {"text": "/azzerascatola"},
            {"text": "box7a", "reply_to_message": {"message_id": 33}},
            {"text": "/azzeraconferma abbaba"}, {"text": "/azzeraconferma a0b1c2", "forward_origin": {"type": "user"}},
            {"text": "/azzeraconferma a0b1c2"}, {"text": "/azzeraconferma a0b1c2"},
        ])
        risposte = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                comando = next(comandi, None)
                if comando is None:
                    raise KeyboardInterrupt
                return [{"update_id": payload["offset"], "message": {
                    "chat": {"id": 123, "type": "private"}, "date": 100, "message_id": payload["offset"] + 1, **comando,
                }}]
            if metodo == "sendMessage":
                risposte.append(payload)
                return {"message_id": 33}

        controllo = bot.ControlloScansione()
        with patch.object(bot, "ControlloScansione", return_value=controllo), \
                patch.object(controllo, "avvia_manutenzione", return_value="Cancellazione avviata") as avvia, \
                patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=100), \
                patch.object(bot, "token_hex", side_effect=["abbaba", "a0b1c2"]):
            self.assertEqual(bot.ascolta("99:token-finto", 123), 0)

        avvia.assert_called_once_with("azzerascatola", "BOX7A", eseguito=ANY)
        self.assertIn("Scatola · BOX7B", risposte[0]["text"])
        self.assertEqual(risposte[1]["reply_markup"], {"force_reply": True})
        for testo in ("Scatola · BOX7A", "Google Sheets", "foto archiviate", "/azzeraconferma a0b1c2"):
            self.assertIn(testo, risposte[2]["text"])
        self.assertIn("Conferma non valida", risposte[3]["text"])
        self.assertIn("Serve un nuovo comando", risposte[4]["text"])
        self.assertIn("Conferma non valida", risposte[6]["text"])

    def test_cancellazione_scatola_richiede_lo_scanner_libero_e_salvaguarda_la_carta_in_sospeso(self):
        blocco, pendente = self.dati / "scanner.lock", self.dati / "pendente.json"
        controllo = bot.ControlloScansione()
        with patch.multiple(bot, BLOCCO_SCANNER=blocco, PENDENTE=pendente), \
                patch("catalogo.manutenzione.reset_catalogo", return_value=3) as reset:
            with bot.blocco_esclusivo(blocco):
                controllo.manutenzione("azzerascatola", "BOX7A", False)
                self.assertIn("Operazione interrotta", controllo.avvisi.pop())
            bot.scrivi_json(pendente, {"scatola": "BOX7A"})
            controllo.manutenzione("azzerascatola", "BOX7A", False)
            self.assertIn("carta in sospeso", controllo.avvisi.pop())
            reset.assert_not_called()

            bot.scrivi_json(pendente, {"scatola": "SCT01"})
            controllo.manutenzione("azzerascatola", "BOX7A", False)
            self.assertIn("Scansioni rimosse · 3", controllo.avvisi.pop())
            reset.assert_called_once_with("BOX7A")

    def test_risposte_alle_foto_aggiungono_campi_e_ultima_mostra_i_dati_aggiornati(self):
        locale = bot.CatalogoLocale(self.dati / "catalogo.csv")
        prima, ultima = "000001", "000002"
        locale.registra({"ID scansione": prima, "Nome carta": "Kuriboh", "Passcode": "04000200"})
        locale.registra({"ID scansione": ultima, "Codice set": "LOB-EN005", "Scatola": "SCT01"})
        stato = self.dati / "stato.json"
        bot.scrivi_json(stato, {"ultimo_id": prima})
        _, online = locale.leggi()
        google = Mock()
        google.leggi.return_value = bot.COLONNE, online

        def scrivi(numero, aggiornamenti):
            riga = list(online.values())[numero - 2]
            for colonna, valore in aggiornamenti.items():
                riga[colonna - 1] = valore

        google.completa.side_effect = scrivi
        foto = {"photo": [{"file_id": "foto"}], "from": {"id": 99, "is_bot": True}}
        comandi = [
            ("LOB-EN001", prima, 456, foto), ("LOB-EN001", prima, 123, {**foto, "from": {"id": 95, "is_bot": True}}),
            ("lob-en001", prima, 123, foto), ("Mago Nero", ultima, 123, foto),
            ("set: ALT-EN001\nid: 04674609", ultima, 123, foto),
            ("nome: Mago Nero\nid: 04674609", ultima, 123, foto), ("/ultima", ultima, 123, foto),
        ]
        risposte = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                if payload["offset"] > len(comandi):
                    raise KeyboardInterrupt
                return [{"update_id": i, "message": {
                    "chat": {"id": chat, "type": "private"}, "date": 100, "text": testo, "message_id": i,
                    "reply_to_message": {**originale, "message_id": 41 if id_ == prima else 42, "caption": f"Carta da verificare\n\nID scansione · {id_}"},
                }} for i, (testo, id_, chat, originale) in enumerate(comandi, 1)]
            if metodo == "sendMessage":
                risposte.append(payload["text"])
                return {"message_id": 50 + len(risposte), "date": 100}
            if metodo == "deleteMessage":
                rimossi.add(payload["message_id"])

        rimossi = set()
        with patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=100), \
                patch.object(bot.CatalogoGoogle, "da_ambiente", return_value=google), \
                patch.multiple(bot, FILE_CATALOGO=locale.percorso, FILE_STATO=stato):
            self.assertEqual(bot.ascolta("99:token-finto", 123), 0)

        self.assertEqual(len(risposte), 3)
        self.assertIn("su righe separate", risposte[0])
        self.assertIn("ciascun campo mancante", risposte[1])
        for dato in ("Nome carta · Mago Nero", "Codice set · LOB-EN005", "Codice univoco carta · 04674609",
                     "ID scansione · 000002", "Scatola · SCT01"):
            self.assertIn(dato, risposte[2])
        self.assertEqual(rimossi, {3, 4, 5, 6, 7, 41, 42, 51, 52})
        self.assertFalse(list(bot.REGISTRO_CARTE_CHAT.glob("*.pulizia")))
        esiti = {bot.COLONNE.index(campo) + 1: "Modifica manuale"
                 for campo in (bot.ESITO, "Fonte riconoscimento")}
        self.assertEqual(google.completa.call_args_list, [
            call(2, {3: "LOB-EN001"} | esiti), call(3, {2: "Mago Nero", 4: "04674609"} | esiti),
        ])
        self.assertEqual(locale.leggi()[1], online)

    def test_foto_invia_un_jpeg_solo_su_richiesta_diretta_della_chat_privata(self):
        comandi = [
            {"chat": {"id": 456, "type": "private"}, "date": 100},
            {"chat": {"id": 123, "type": "group"}, "date": 100},
            {"chat": {"id": 123, "type": "private"}, "date": 99},
            {"chat": {"id": 123, "type": "private"}, "date": 100, "forward_origin": {"type": "user"}},
            {"chat": {"id": 123, "type": "private"}, "date": 100},
        ]
        risposte = []
        invii = []

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "setMyCommands":
                self.assertEqual({voce["command"] for voce in payload["commands"]}, {"start", *bot.CATEGORIE})
            if metodo == "getUpdates":
                if payload["offset"] > len(comandi):
                    raise KeyboardInterrupt
                return [{"update_id": numero, "message": {"text": "/foto", "message_id": numero, **comando}}
                        for numero, comando in enumerate(comandi, 1)]
            if metodo == "sendMessage":
                risposte.append(payload["text"])

        def post(url, *, data, files, timeout):
            nome, file, formato = files["photo"]
            invii.append((url, data, nome, formato, file.read()))
            risposta = requests.Response()
            risposta.status_code = 200
            risposta._content = b'{"ok":true}'
            return risposta

        immagine = Image.new("RGB", (800, 600), "gray")
        for alto, basso, colore in ((220, 267, "white"), (269, 313, "orange"),
                                    (315, 358, "orange"), (360, 400, "black")):
            immagine.paste(colore, (39, alto, 78, basso))
        with patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=100), \
                patch.object(bot, "BLOCCO_SCANNER", self.dati / "scanner.lock"), \
                patch.object(bot, "fotografa", return_value=immagine) as scatto, \
                patch.object(bot.requests, "post", side_effect=post):
            self.assertEqual(bot.ascolta("token-finto", 123), 0)

        scatto.assert_called_once()
        self.assertTrue(callable(scatto.call_args.args[0]))
        self.assertEqual(len(risposte), 2)
        self.assertIn("Serve un nuovo comando", risposte[0])
        self.assertIn("Serve un nuovo comando", risposte[1])
        (url, data, nome, formato, jpeg), = invii
        self.assertTrue(url.endswith("/sendPhoto"))
        self.assertEqual(data["chat_id"], 123)
        self.assertIn("Fotocamera Android USB", data["caption"])
        self.assertEqual((nome, formato), ("scanner.jpg", "image/jpeg"))
        with Image.open(io.BytesIO(jpeg)) as ricevuta:
            self.assertEqual(ricevuta.format, "JPEG")
            self.assertEqual(ricevuta.size, (600, 800))

    def test_jpeg_grande_inviato_come_allegato_e_valido_per_la_correzione(self):
        file = io.BytesIO()
        Image.new("RGB", (9500, 600)).save(file, "JPEG")
        with patch.object(bot.requests, "post") as post:
            bot.invia_foto("123:token", 456, "grande.jpg", file, "ID scansione · 000001")
        self.assertTrue(post.call_args.args[0].endswith("/sendDocument"))
        self.assertIs(post.call_args.kwargs["files"]["document"][1], file)
        self.assertEqual(file.tell(), 0)
        risposta = {"reply_to_message": {"document": {"mime_type": "image/jpeg"},
                                          "from": {"id": 123, "is_bot": True},
                                          "caption": "ID scansione · 000001"}}
        self.assertEqual(bot.id_foto_risposta(risposta, "123:token"), "000001")

    def test_foto_avvisa_se_lo_scanner_e_occupato_o_lo_scatto_fallisce(self):
        blocco = self.dati / "scanner.lock"
        controllo = bot.ControlloScansione()
        with patch.object(bot, "BLOCCO_SCANNER", blocco), \
                patch.object(bot, "fotografa", side_effect=OSError("Android USB non disponibile.")) as scatto, \
                patch.object(bot, "invia_foto") as invio:
            with bot.blocco_esclusivo(blocco):
                controllo.scatta_foto("token-finto", 123)
            scatto.assert_not_called()
            self.assertIn("Scanner occupato", controllo.avvisi.popleft())
            controllo.scatta_foto("token-finto", 123)
            self.assertIn("Android USB non disponibile.", controllo.avvisi.popleft())
        invio.assert_not_called()

    def test_scansione_con_foto_attende_l_invio_e_rispetta_la_pausa_manuale(self):
        for pausa, errore_invio in ((False, False), (True, False), (False, True)):
            with self.subTest(pausa=pausa, errore_invio=errore_invio):
                self.verifica_foto_in_scansione(pausa, errore_invio)

    def verifica_foto_in_scansione(self, pausa, errore_invio):
        blocco, comando_pausa = self.dati / "scanner.lock", self.dati / "pausa.txt"
        controllo = bot.ControlloScansione()
        sessione = Sessione("BOX01", 2)
        in_corso, richiesta, invio, in_pausa = Event(), Event(), Event(), Event()
        termina_carta, termina_invio = Event(), Event()

        @contextmanager
        def ricevi_foto(percorso):
            with richiesta_foto(percorso) as hardware:
                richiesta.set()
                yield hardware

        def pubblica(dati):
            bot.scrivi_json(bot.FILE_STATO, dati)
            if dati["fase"] == "in pausa":
                in_pausa.set()

        def acquisisci(*_args, **_kwargs):
            if not in_corso.is_set():
                in_corso.set()
                self.assertTrue(termina_carta.wait(5))
            return True

        def invia(*_args):
            self.assertEqual(sessione.dati["carte"], 1)
            invio.set()
            self.assertTrue(termina_invio.wait(5))
            if errore_invio:
                raise OSError("Invio simulato interrotto")
            risposta = Mock()
            risposta.json.return_value = {"ok": True}
            return risposta

        def esegui():
            with accesso_scansione(blocco, controllo.arresto.is_set) as cedi:
                sessione.aggiorna(fase="avvio")
                return ciclo.esegui("COM1", sessione, catalogo=[], ir_active=0, once=False, locale=True,
                                    segnala=Mock(), arresto_richiesto=controllo.arresto.is_set,
                                    pausa_richiesta=sessione.pausa_richiesta, cedi_per_foto=cedi)

        with patch.multiple(bot, BLOCCO_SCANNER=blocco, RICHIESTA_PAUSA=comando_pausa), \
                patch.multiple(ciclo, BLOCCO_SCANNER=blocco, RICHIESTA_PAUSA=comando_pausa,
                               PENDENTE=bot.PENDENTE, FILE_CATALOGO=bot.FILE_CATALOGO, CONTEGGIO=bot.COUNT_FILE), \
                patch.object(ciclo, "pubblica_stato", side_effect=pubblica), patch.object(ciclo, "leggi_area"), \
                patch.object(ciclo, "fotografa"), patch.object(ciclo, "scansione", side_effect=acquisisci) as scan, \
                patch.object(ciclo.protocollo, "apri_porta"), patch.object(ciclo.protocollo, "configura_esp32"), \
                patch.object(ciclo, "CollegamentoWindows") as seriale, patch.object(ciclo, "arresta"), \
                patch.object(bot, "richiesta_foto", ricevi_foto), patch.object(bot, "invia_foto", side_effect=invia), \
                patch.object(bot, "fotografa", return_value=Image.new("RGB", (40, 30))) as scatto, \
                ThreadPoolExecutor(max_workers=1) as processi:
            seriale.return_value.stato.return_value = "IDLE", 1
            seriale.return_value.versione = ciclo.protocollo.VERSIONE_PROTOCOLLO
            lavoro = processi.submit(esegui)
            try:
                self.assertTrue(in_corso.wait(5))
                self.assertIn("Foto richiesta", controllo.richiedi_foto("token", 123))
                self.assertTrue(richiesta.wait(5))
                scatto.assert_not_called()
                if pausa:
                    self.assertIn("Pausa richiesta", controllo.imposta_pausa(True))
                termina_carta.set()
                self.assertTrue(invio.wait(5))
                scan.assert_called_once()
                termina_invio.set()
                controllo.lavoro_foto.join(5)
                self.assertFalse(controllo.lavoro_foto.is_alive())
                if pausa:
                    self.assertTrue(in_pausa.wait(5))
                    scan.assert_called_once()
                    self.assertIn("Ripresa richiesta", controllo.imposta_pausa(False))
                if errore_invio:
                    self.assertIn("Foto non inviata", controllo.avvisi.pop())
                self.assertEqual(lavoro.result(5), 0)
                self.assertEqual(sessione.dati["carte"], 2)
                self.assertEqual(sessione.dati["motivo_fine"], "totale_raggiunto")
                scatto.assert_called_once()
            finally:
                termina_carta.set()
                termina_invio.set()
                controllo.arresto.set()

    def test_avvio_prevale_anche_con_hardware_e_worker_accessori_occupati(self):
        blocco = self.dati / "scanner.lock"
        controllo = bot.ControlloScansione()
        controllo.lavoro_catalogo = Mock()
        acquisito = Event()

        def esegui(*_args, **_kwargs):
            with accesso_scansione(blocco, controllo.arresto.is_set) as cedi:
                if cedi:
                    acquisito.set()

        with patch.object(bot, "BLOCCO_SCANNER", blocco), patch.object(controllo, "esegui", esegui):
            try:
                with accesso_secondario(blocco) as verifica_priorita:
                    risposta = controllo.avvia("BOX01", 1, ("token", 123, False))
                    self.assertIn("Scansione richiesta", risposta)
                    scadenza = bot.monotonic() + 5
                    while not bot.scansione_prenotata(blocco) and bot.monotonic() < scadenza:
                        bot.sleep(.01)
                    with self.assertRaises(PrecedenzaScansione):
                        verifica_priorita()
                    self.assertFalse(acquisito.is_set())
                    self.assertIn("Scansione già attiva", controllo.avvia("BOX02", 1, ("token", 123, False)))
                self.assertTrue(acquisito.wait(5))
            finally:
                controllo.arresto.set()
                if controllo.lavoro is not None:
                    controllo.lavoro.join(5)

    def test_arresto_riguarda_solo_la_sessione_attiva_anche_se_avviata_in_locale(self):
        stato = self.dati / "stato.json"
        blocco = self.dati / "scanner.lock"
        arresto = self.dati / "arresto.txt"
        sessione = Sessione("SCT01", None)
        bot.scrivi_json(stato, sessione.dati)
        controllo = bot.ControlloScansione()
        with patch.multiple(bot, FILE_STATO=stato, BLOCCO_SCANNER=blocco, RICHIESTA_ARRESTO=arresto), \
                patch("ciclo_scansione.RICHIESTA_ARRESTO", arresto):
            self.assertIn("Nessuna scansione attiva", controllo.ferma())
            self.assertFalse(arresto.exists())
            with bot.blocco_esclusivo(blocco):
                eseguito = Mock()
                self.assertIn("Arresto richiesto", controllo.ferma(eseguito=eseguito))
                self.assertTrue(sessione.arresto_richiesto())
                self.assertFalse(Sessione("SCT01", None).arresto_richiesto())
                controllo.verifica_arresti()
                eseguito.assert_not_called()
            bot.scrivi_json(stato, dict(sessione.dati, fase="fermo"))
            controllo.verifica_arresti()
            controllo.verifica_arresti()
            eseguito.assert_called_once_with()

    def test_azzera_richiede_codice_corrispondente_e_utilizzabile_una_volta(self):
        richieste = iter([
            ("/azzeraconferma a0b1c2", 123), ("/azzeracatalogo", 123),
            ("/azzeraconferma a0b1c2", 456), ("/azzeraconferma sbagliato", 123),
            ("/azzeraconferma a0b1c2", 123), ("/azzeraconferma a0b1c2", 123),
        ])
        risposte, cancellazioni = [], []

        def azzeramento_eseguito(*_args, eseguito):
            self.assertEqual(cancellazioni, [])
            eseguito()
            return "Azzeramento avviato"

        def api(_token, metodo, payload, **_kwargs):
            if metodo == "getUpdates":
                richiesta = next(richieste, None)
                if richiesta is None:
                    raise KeyboardInterrupt
                testo, chat = richiesta
                return [{"update_id": payload["offset"], "message": {
                    "chat": {"id": chat, "type": "private"}, "text": testo, "date": 100, "message_id": payload["offset"] + 1,
                }}]
            if metodo == "sendMessage":
                risposte.append(payload["text"])
                return {"message_id": 50}
            if metodo == "deleteMessage":
                id_ = payload["message_id"]
                cancellazioni.append(id_)
                if cancellazioni == [2]:
                    raise URLError("Telegram temporaneamente non disponibile")

        controllo = bot.ControlloScansione()
        with patch.object(bot, "ControlloScansione", return_value=controllo), \
                patch.object(controllo, "avvia_manutenzione", side_effect=azzeramento_eseguito) as avvia, \
                patch.object(bot, "api_telegram", side_effect=api), patch.object(bot, "time", return_value=100), \
                patch.object(bot, "token_hex", return_value="a0b1c2"):
            self.assertEqual(bot.ascolta("token-finto", 123), 0)
        avvia.assert_called_once_with("azzeracatalogo", eseguito=ANY)
        self.assertEqual(cancellazioni[0], 2)
        self.assertCountEqual(cancellazioni, [2, 5, 50, 2])
        self.assertIn("/azzeraconferma a0b1c2", risposte[1])
        for elemento in ("file CSV", "le foto", "le code di scansione", "carte sospese", "Contatori e ID"):
            self.assertIn(elemento, risposte[1])
        self.assertEqual(sum("Conferma non valida" in risposta for risposta in risposte), 3)

    def test_invio_foto_archiviata_con_id_e_scatola_libera(self):
        from archivio.foto import foto_scansione, salva_foto

        identificativo = "abc123def456"
        originale = jpeg_di_prova()
        foto = salva_foto(originale, "boX7a", identificativo, self.dati)
        self.assertEqual(foto.parent.name, "BOX7A")
        self.assertEqual(foto_scansione(identificativo.upper(), self.dati), foto)
        self.assertIsNone(foto_scansione("123456789abc", self.dati))
        risposta = requests.Response()
        risposta.status_code = 200
        risposta._content = b'{"ok":true}'
        jpeg_inviati = []

        def invia(_token, chat, nome, file, didascalia):
            self.assertEqual((chat, nome), (123, foto.name))
            self.assertIn(identificativo, didascalia)
            jpeg_inviati.append(file.read())
            return risposta

        with patch.object(bot, "foto_scansione", side_effect=lambda id_: foto_scansione(id_, self.dati)), \
                patch.object(bot, "invia_foto", side_effect=invia):
            self.assertIsNone(bot.invia_foto_carta("token-finto", 123, identificativo))
            self.assertIn("Nessun JPEG", bot.invia_foto_carta("token-finto", 123, "123456789abc"))
            self.assertIn("12 caratteri", bot.invia_foto_carta("token-finto", 123, ".."))
        self.assertEqual(foto.read_bytes(), originale)
        self.assertEqual(len(jpeg_inviati), 1)
        with Image.open(io.BytesIO(jpeg_inviati[0])) as anteprima:
            self.assertEqual(anteprima.size, (30, 40))
            self.assertFalse(anteprima.getexif())

    def test_prezzi_incrementali_ogni_minuto_e_rinnovo_dopo_dodici_ore(self):
        with patch.object(bot, "monotonic", return_value=0) as ora, patch.object(bot, "Thread") as thread:
            controllo = bot.ControlloScansione()
            thread.return_value.is_alive.return_value = False
            controllo.preventivi["codice"] = "preventivo"
            ora.return_value = 59
            controllo.verifica_aggiornamento()
            thread.assert_not_called()
            ora.return_value = 60
            controllo.verifica_aggiornamento()
            thread.assert_called_once()
            self.assertIn("codice", controllo.preventivi)
            ora.return_value = 43200
            controllo.verifica_aggiornamento()
            self.assertEqual(thread.call_count, 2)
            self.assertEqual(controllo.preventivi, {})

    def test_ricerca_prezzi_e_scansione_possono_partire_in_parallelo(self):
        blocco = self.dati / "scanner.lock"
        contesto = get_context("spawn")
        prezzi, sheets = contesto.Pipe()
        self.enterContext(prezzi)
        self.enterContext(sheets)
        controllo = bot.ControlloScansione(prezzi=prezzi)
        ricerca_avviata, riprendi = contesto.Event(), contesto.Event()
        scansione_avviata = Event()
        ricerca = partial(ricerca_prezzi_lenta, ricerca_avviata, riprendi)
        try:
            with patch.multiple(bot, BLOCCO_SCANNER=blocco, PENDENTE=self.dati / "pendente.json",
                                esegui_aggiornamento_prezzi=ricerca), \
                    patch.object(controllo, "esegui", side_effect=lambda *_args, **_kw: scansione_avviata.set()):
                with bot.blocco_esclusivo(blocco) as libero:
                    self.assertTrue(libero)
                    self.assertIsNone(controllo.avvia_manutenzione("aggiornavalori"))
                    self.assertTrue(sheets.poll(5))
                    self.assertIsNone(sheets.recv())
                    sheets.send((0, None))
                    self.assertTrue(ricerca_avviata.wait(5))
                self.assertIn("Ricerca prezzi già in corso", controllo.avvia_manutenzione("aggiornavalori"))
                self.assertIsNone(controllo.avvia("BOX7A", 1, ("99:token", 123, True)))
                self.assertTrue(scansione_avviata.wait(5))
                self.assertTrue(controllo.lavoro_prezzi.is_alive())
                riprendi.set()
                self.assertTrue(sheets.poll(5))
                self.assertEqual(sheets.recv(), {"000001": "preventivo"})
                sheets.send((1, None))
        finally:
            riprendi.set()
            sheets.close()
            for lavoro in (controllo.lavoro, controllo.lavoro_prezzi):
                if lavoro is not None:
                    lavoro.join(5)
        self.assertNotEqual(controllo.preventivi["pid"], os.getpid())
        self.assertIn("Prezzi aggiornati · 1 su 1 righe", controllo.avvisi.popleft())

    def test_acquisizione_in_un_processo_separato_dal_bot_e_dal_display(self):
        controllo = bot.ControlloScansione()
        eseguito = Mock()
        with patch.object(bot, "esegui_acquisizione", acquisizione_finta):
            controllo.esegui("BOX7A", 1, ("99:token", 123, True), eseguito=eseguito)
        eseguito.assert_called_once_with()
        percorso, = bot.CODA_ARCHIVIAZIONI.glob("123-*.comando")
        self.assertEqual(bot.leggi_json(percorso), {"42": 100})
        self.assertNotEqual(controllo.avvisi.popleft(), os.getpid())

    def test_avvisi_di_fine_scansione(self):
        stato = self.dati / "stato.json"
        for motivo, titolo in (("totale_raggiunto", "Scansione completata"),
                               ("timeout_carta", "Scansione terminata per timeout"),
                               ("arresto_richiesto", "Scansione fermata"),
                               ("errore", "Scansione interrotta")):
            with self.subTest(motivo=motivo), patch.object(bot, "FILE_STATO", stato):
                invio = MagicMock()

                def termina(*_args, **_kwargs):
                    bot.scrivi_json(stato, {"sessione": motivo, "motivo_fine": motivo, "carte": 1, "coda_ocr": 2,
                                           "aggiornato": "2026-12-04T03:22:36+01:00"})

                with patch("ciclo_scansione.avvia_scansione", side_effect=termina):
                    bot.esegui_acquisizione("BOX7A", 1, Event(), invio, ("99:token", 123, True))
                if motivo == "totale_raggiunto":
                    invio.send.assert_called_once_with(True)
                else:
                    invio.send.assert_not_called()
                consegna = Mock(side_effect=[OSError("Telegram temporaneamente non disponibile"), None])
                with self.assertRaises(OSError):
                    bot.inoltra_fine_scansioni(consegna)
                self.assertEqual(len(list(bot.CODA_FINE_SCANSIONI.glob("*.json"))), 1)
                bot.inoltra_fine_scansioni(consegna)
                bot.inoltra_fine_scansioni(consegna)
                self.assertEqual(consegna.call_count, 2)
                testo = consegna.call_args.args[0]
                self.assertIn(titolo, testo)
                self.assertIn("03:22:36", testo)
                self.assertIn("Carte in coda OCR alla fine · 2", testo)
