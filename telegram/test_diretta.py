import hmac
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from acquisizione import webcam_windows

from . import diretta


class DirettaTest(TestCase):
    def dati_firmati(self, utente=42, data=1000):
        dati = {"auth_date": str(data), "query_id": "test", "user": json.dumps({"id": utente})}
        chiave = hmac.digest(b"WebAppData", b"token-di-prova", "sha256")
        testo = "\n".join(f"{k}={v}" for k, v in sorted(dati.items()))
        dati["hash"] = hmac.digest(chiave, testo.encode(), "sha256").hex()
        return urlencode(dati)

    def test_verifica_firma_utente_scadenza_e_parametri_duplicati(self):
        buoni = self.dati_firmati()
        self.assertTrue(diretta.convalida_accesso(buoni, "token-di-prova", 42, 1000))
        for dati in (buoni + "&auth_date=1000", self.dati_firmati(utente=43),
                     self.dati_firmati(data=699), self.dati_firmati(data=1001), buoni.replace("test", "altro"), ""):
            with self.subTest(dati=dati):
                self.assertFalse(diretta.convalida_accesso(dati, "token-di-prova", 42, 1000))

    def test_rileva_solo_la_webcam_usb_e_applica_il_profilo(self):
        uscita = (b'[dshow] "HD Web Camera" (video)\r\n'
                  b'[dshow] Alternative name "@device_pnp_\\\\?\\usb#vid_05a3"\r\n'
                  b'[dshow] "Camera virtuale" (video)\r\n'
                  b'[dshow] Alternative name "@device_sw_virtuale"\r\n'
                  b'[dshow] "Microfono" (audio)\r\n'
                  b'[dshow] Alternative name "@device_pnp_\\\\?\\usb#audio"\r\n')
        with TemporaryDirectory() as cartella, patch.object(webcam_windows, "ffmpeg_esegui") as ffmpeg:
            config = Path(cartella) / "webcam.json"
            ffmpeg.return_value.stderr = uscita
            with patch.object(webcam_windows, "CONFIG", config):
                argomenti, nome, risoluzione, fps = webcam_windows.ingresso_webcam("ffmpeg.exe")
                self.assertEqual((nome, risoluzione, fps), ("HD Web Camera", "1920x1080", 30))
                self.assertEqual(argomenti[-1], r"video=@device_pnp_\\?\usb#vid_05a3")
                config.write_text('{"dispositivo":"HD Web Camera","risoluzione":"1280x720","fps":25}')
                self.assertEqual(webcam_windows.ingresso_webcam("ffmpeg.exe")[-2:], ("1280x720", 25))
                config.write_text('{"fps":true}')
                with self.assertRaisesRegex(ValueError, "webcam.json"):
                    webcam_windows.ingresso_webcam("ffmpeg.exe")

    def test_snapshot_riusa_il_video_in_diretta_senza_riaprire_la_webcam(self):
        live = diretta.Diretta("bot", 42)
        live.rtsp = "rtsp://127.0.0.1:8554/usb"
        with patch.object(webcam_windows, "eseguibile", return_value="ffmpeg"), \
                patch.object(webcam_windows, "ingresso_webcam") as usb, \
                patch.object(webcam_windows, "ffmpeg_esegui", return_value=Mock(stdout=b"\xff\xd8jpeg")) as ffmpeg:
            self.assertEqual(live.snapshot(), b"\xff\xd8jpeg")
            usb.assert_not_called()
            self.assertIn(live.rtsp, ffmpeg.call_args.args[0])

    def test_terminazione_forza_solo_il_processo_che_non_si_chiude(self):
        processo = Mock()
        processo.poll.return_value = None
        processo.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 1), 0]
        diretta.termina(processo)
        processo.terminate.assert_called_once()
        processo.kill.assert_called_once()
