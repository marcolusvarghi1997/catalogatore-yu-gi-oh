import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

import requests

from acquisizione.ocr import dati_stampati
from archivio.stato import leggi_json

from .correzioni import CAMPI_OCR, MANUALE
from .google_sheets import CatalogoGoogle
from .locale import CatalogoLocale, CatalogoOccupato
from .schema import (
    CELLE_VALORE, CODICE_CARTA, COLONNA_EDIZIONE, COLONNE, COLONNE_CON_EDIZIONE_ESTESA, COLONNE_ORIGINALI,
    COLONNE_PRECEDENTI, DA_RIGUARDARE, ESCLUSA, ESITO, I_SCATOLA_DESTINAZIONE, I_STATO_COPIA,
    campi_mancanti, riga_catalogo, riga_da_dati,
)
from . import sincronizzazione
from .sincronizzazione import CatalogoSincronizzato


class TestSincronizzazione(TestCase):
    def test_uscita_ristampa_e_migrazione_righe_esistenti(self):
        from .formati import formato

        self.assertEqual(formato("2005-08-16"), "GOAT")
        self.assertEqual(formato("2005-08-17"), "Edison")
        self.assertEqual(formato("2014-07-11"), "HAT")
        with patch("catalogo.formati.date_catalogo", return_value=({"4674609": "2002-03-08"}, {})):
            dati = {"ID scansione": self.id_scansione, CODICE_CARTA: "04674609", "Codice set": "MP21-IT001"}
            riga = riga_da_dati(dati)
            self.assertEqual(riga[-2:], ["2002-03-08", "GOAT"])
            vecchia = riga_catalogo(riga[:-2])
            self.locale.scrivi({self.id_scansione: vecchia})
            online = self.modifica_google(vecchia)
            self.catalogo.sincronizza()
            self.assertEqual(online, riga)
            self.assertEqual(self.locale.leggi()[1][self.id_scansione], riga)

    def test_senza_passcode_solo_per_token_e_abilita_verificati(self):
        carta = {"Nome carta": "Albaz l'Ammantato", "Codice set": "SDAZ-IT047", "Tipo": "Token"}
        self.assertEqual(campi_mancanti(carta), [CODICE_CARTA])
        carta[ESITO] = "Verificata senza passcode"
        self.assertEqual(campi_mancanti(carta), [])
        self.assertEqual(campi_mancanti(carta | {"Tipo": "Skill Card"}), [])
        self.assertEqual(campi_mancanti(carta | {"Tipo": "Spell Card"}), [CODICE_CARTA])
        self.assertEqual(campi_mancanti(carta | {"Codice set": ""}), ["Codice set"])

    def setUp(self):
        cartella = Path(self.enterContext(TemporaryDirectory()))
        self.locale = CatalogoLocale(cartella / "catalogo.csv")
        self.google = Mock(spec=CatalogoGoogle, id_foglio="foglio-test")
        self.catalogo = CatalogoSincronizzato(self.locale, self.google)
        self.id_scansione = "012345abcdef"
        self.riga = riga_catalogo([self.id_scansione, "Mago Nero"])
        self.locale.scrivi({self.id_scansione: self.riga})
        fonte = cartella / "catalogo.json"
        fonte.write_text(json.dumps({"data": [
            {"id": 4674609, "name": "Mago Nero", "atk": 2500},
            {"id": 89631139, "name": "Drago Bianco", "atk": 3000, "card_sets": [
                {"set_code": "LOB-EN001", "set_name": "Set Uno", "set_rarity": "Ultra Rare", "set_rarity_code": "UR"},
                {"set_code": "LOB-EN001", "set_name": "Set Uno", "set_rarity": "Rare", "set_rarity_code": "R"},
            ]},
        ]}), encoding="utf-8")
        self.enterContext(patch("catalogo.correzioni.cataloghi_predefiniti", return_value=[fonte]))

    def modifica_google(self, riga, dopo_scrittura=None):
        online = riga.copy()
        self.google.leggi.side_effect = lambda: (COLONNE, {self.id_scansione: online.copy()})

        def scrivi(aggiornamenti, *, attesi):
            if online != attesi[self.id_scansione]:
                return False
            for colonna, valore in aggiornamenti[2].items():
                online[colonna - 1] = valore
            if dopo_scrittura:
                dopo_scrittura(online)

        self.google.scrivi_celle.side_effect = scrivi
        return online

    def test_solo_il_foglio_allineato_permette_di_riusare_il_catalogo_locale(self):
        self.locale.percorso.with_suffix(".sincronizzato").touch()
        self.assertFalse(self.catalogo.allineato_con_foglio())
        self.google.leggi.return_value = COLONNE, {self.id_scansione: self.riga}
        self.catalogo.sincronizza()
        self.assertTrue(self.catalogo.allineato_con_foglio())
        self.google.id_foglio = "altro-foglio"
        self.assertFalse(self.catalogo.allineato_con_foglio())

    def test_il_servizio_pubblica_i_conteggi_per_scatola_e_li_conserva_se_sheets_non_risponde(self):
        percorso = self.locale.percorso.with_name("conteggi_sheets.json")
        completa = {"Nome carta": "Mago Nero", "Codice set": "LOB-EN001", CODICE_CARTA: "04674609"}
        da_pubblicare = riga_da_dati(completa | {"ID scansione": "000001", "Scatola": "BOX01"})
        self.locale.scrivi({da_pubblicare[0]: da_pubblicare})
        online = [
            riga_da_dati(completa | {"ID scansione": self.id_scansione, "Scatola": " box01 "}),
            riga_da_dati({"ID scansione": "000002", "Scatola": "BOX02"}),
            riga_da_dati(completa | {"ID scansione": "000003", "Scatola": "BOX02", ESITO: DA_RIGUARDARE}),
            riga_da_dati(completa | {"ID scansione": "000004", "Scatola": "BOX02"}),
        ]
        stop = Mock()
        stop.is_set.side_effect = [False, False, True]
        self.google.leggi.side_effect = [(COLONNE, {riga[0]: riga for riga in online}), RuntimeError("Foglio non disponibile")]
        with patch.multiple(sincronizzazione, COUNT_SHEETS=percorso, FILE_CATALOGO=self.locale.percorso), \
                patch.object(sincronizzazione, "RESET_IN_CORSO", self.locale.percorso.with_suffix(".reset")), \
                patch.object(CatalogoGoogle, "da_ambiente", return_value=self.google), \
                patch.object(sincronizzazione, "registra_errore"):
            sincronizzazione.esegui_sincronizzazione(stop)
        self.assertEqual(leggi_json(percorso), {"BOX01": 2, "BOX02": 1})
        self.google.scrivi.assert_called_once_with(6, [da_pubblicare])
        self.assertEqual(self.google.leggi.call_count, 2)

    def test_il_servizio_salta_il_blocco_e_avvisa_una_volta_per_interruzione_di_rete(self):
        quota = requests.Response()
        quota.status_code = 429
        errore_quota = requests.HTTPError("Quota superata", response=quota)
        tentativi = [requests.ReadTimeout, CatalogoOccupato, requests.ConnectionError, errore_quota,
                     requests.ReadTimeout, requests.ReadTimeout, 1,
                     requests.ReadTimeout, requests.ReadTimeout, requests.ReadTimeout]
        stop = Mock()
        stop.is_set.side_effect = [False] * len(tentativi) + [True]
        catalogo = Mock()
        catalogo.sincronizza.side_effect = tentativi
        with patch.object(sincronizzazione, "RESET_IN_CORSO", self.locale.percorso.with_suffix(".reset")), \
                patch.object(sincronizzazione, "CatalogoSincronizzato", return_value=catalogo), \
                patch.object(CatalogoGoogle, "da_ambiente", return_value=self.google), \
                patch.object(sincronizzazione, "registra_errore") as registra:
            sincronizzazione.esegui_sincronizzazione(stop)
        self.assertEqual(stop.wait.call_args_list, [call(s) for s in (20, 20, 40, 80, 120, 120, 20, 20, 40, 80)])
        self.assertEqual([c.kwargs["inoltra_telegram"] for c in registra.call_args_list],
                         [False, False, True, False, False, False, False, True])
        catalogo.sincronizza.assert_called_with(conteggi=sincronizzazione.COUNT_SHEETS, attesa=0)

    def test_il_servizio_pubblica_i_prezzi_solo_dopo_una_sincronizzazione_riuscita(self):
        stop = Mock()
        stop.is_set.side_effect = [False, False, True]
        prezzi = Mock()
        prezzi.recv.side_effect = [{"000001": "prima proposta"}, {"000002": "seconda proposta"}]
        catalogo = Mock(locale=self.locale, google=self.google)
        catalogo.sincronizza.side_effect = [requests.ReadTimeout, 1]
        with patch.object(sincronizzazione, "RESET_IN_CORSO", self.locale.percorso.with_suffix(".reset")), \
                patch.object(sincronizzazione, "CatalogoSincronizzato", return_value=catalogo), \
                patch.object(CatalogoGoogle, "da_ambiente", return_value=self.google), \
                patch.object(sincronizzazione, "registra_errore"), \
                patch("catalogo.manutenzione.pubblica_valori", return_value=1) as pubblica:
            sincronizzazione.esegui_sincronizzazione(stop, prezzi=prezzi)
        pubblica.assert_called_once_with(self.locale, {"000002": "seconda proposta"}, google=self.google)
        self.assertEqual(prezzi.send.call_args_list, [
            call((None, "Attendi il prossimo allineamento con Google Sheets.")), call((1, None)),
        ])

    def test_revisione_salva_segnaposto_e_conserva_le_modifiche_manuali_al_foglio(self):
        nome_foto = f"BOX01_{self.id_scansione}.jpg"
        self.riga[COLONNE.index("File foto")] = nome_foto
        self.riga[COLONNE.index("Scatola")] = "BOX01"
        self.riga[COLONNE.index("ATK")] = "2500"
        self.locale.scrivi({self.id_scansione: self.riga})
        online = self.modifica_google(self.riga)
        self.google.preambolo = 1

        def scrivi(aggiornamenti, *, attesi):
            self.assertEqual(attesi[self.id_scansione], online)
            for indice, valore in aggiornamenti[2].items():
                online[indice - 1] = valore
            return True

        self.google.scrivi_celle.side_effect = scrivi
        self.assertEqual(self.locale.catalogate_scatola("BOX01"), 0)
        self.catalogo.segna_da_riguardare(self.id_scansione, nome_foto)
        self.assertEqual(self.locale.catalogate_scatola("BOX01"), 1)
        self.google.evidenzia_revisioni.assert_called_once_with()
        segnata = dict(zip(COLONNE, self.locale.leggi()[1][self.id_scansione]))
        self.assertEqual(segnata[ESITO], DA_RIGUARDARE)
        self.assertEqual(segnata["File foto"], nome_foto)
        self.assertEqual(segnata["ATK"], "")
        self.assertEqual(len(campi_mancanti(segnata)), 3)
        self.assertTrue(all(self.id_scansione in segnata[campo] for campo in campi_mancanti(segnata)))
        self.assertEqual(list(segnata.values()), online)

        online[1] = "Carta inserita manualmente con un nome lungo che deve restare leggibile nella scheda"
        online[COLONNE.index("ATK")] = "3000"
        self.catalogo.sincronizza()
        self.assertEqual(self.locale.leggi()[1][self.id_scansione], online)
        self.assertEqual(online[COLONNE.index(ESITO)], DA_RIGUARDARE)
        self.google.adatta_colonne_editabili.assert_called_once_with()
        online[2:4] = ["PROVA-EN001", "12345678"]
        self.catalogo.sincronizza()
        self.assertEqual(self.locale.leggi()[1][self.id_scansione], online)
        self.assertEqual(online[COLONNE.index(ESITO)], MANUALE)
        self.assertEqual(online[COLONNE.index("ATK")], "3000")
        self.assertEqual(self.locale.catalogate_scatola("BOX01"), 1)

    def test_importa_campi_aggiunti_a_una_riga_gia_compilata_in_parte(self):
        aggiornata = self.riga.copy()
        aggiornata[COLONNE.index(CODICE_CARTA)] = "04674609"
        online = self.modifica_google(aggiornata)

        with patch("rapidocr_onnxruntime.RapidOCR") as motore:
            self.assertEqual(self.catalogo.sincronizza(), 1)
        motore.assert_not_called()
        self.assertEqual(self.locale.leggi()[1], {self.id_scansione: online})
        self.assertEqual(online[COLONNE.index("ATK")], "2500")
        self.assertTrue(all(online[COLONNE.index(campo)] == MANUALE for campo in CAMPI_OCR))
        self.google.scrivi.assert_not_called()

    def test_segnala_le_modifiche_fuori_dai_campi_correggibili(self):
        self.riga[COLONNE.index("Scatola")] = "BOX01"
        self.locale.scrivi({self.id_scansione: self.riga})
        aggiornata = self.riga.copy()
        aggiornata[COLONNE.index("Scatola")] = "BOX02"
        self.modifica_google(aggiornata)
        with self.assertRaisesRegex(ValueError, "Conflitto.*Scatola"):
            self.catalogo.sincronizza()

    def test_sposta_esclude_e_ripristina_una_copia_nei_conteggi_locali_e_sheets(self):
        identificativo = self.id_scansione
        foto = f"BOX01_{identificativo}.jpg"
        riga = riga_da_dati({"ID scansione": identificativo, "Scatola": "BOX01", "File foto": foto,
                             "Nome carta": "Mago Nero", "Codice set": "LOB-EN001", CODICE_CARTA: "04674609"})
        self.locale.scrivi({identificativo: riga})
        online = self.modifica_google(riga)
        conteggi = self.locale.percorso.with_suffix(".conteggi")
        for esclusa in (True, False):
            with self.subTest(esclusa=esclusa):
                modificata = self.locale.gestisci_copia(identificativo, esclusa=esclusa, scatola="box02")
                self.assertEqual(modificata["File foto"], foto)
                self.assertEqual(modificata["Scatola"], "BOX01")
                self.assertEqual(self.locale.stato_scatola("BOX01")[0], 0)
                self.assertEqual(self.locale.stato_scatola("BOX02")[0], int(not esclusa))
                with patch("catalogo.locale.bozze_foto", return_value=[]):
                    self.assertEqual(self.locale.scaricate_totali(), int(not esclusa))
                self.catalogo.sincronizza(conteggi=conteggi)
                self.assertEqual(online[I_SCATOLA_DESTINAZIONE], "BOX02")
                self.assertEqual(online[I_STATO_COPIA], ESCLUSA if esclusa else "")
                self.assertEqual(leggi_json(conteggi), {} if esclusa else {"BOX02": 1})

    def test_conserva_modifica_rarita_durante_la_scrittura_e_invalida_i_prezzi(self):
        self.riga[CELLE_VALORE] = ["0.02", "0.14", "0.22", "https://example.test/tcg", "https://example.test/cardmarket"]
        self.locale.scrivi({self.id_scansione: self.riga})
        aggiornata = self.riga.copy()
        aggiornata[1:4] = ["Drago Bianco", "LOB-EN001", "89631139"]
        indice = COLONNE.index("Rarità")
        aggiornata[indice] = "Ultra Rare"
        online = self.modifica_google(aggiornata, lambda riga: riga.__setitem__(indice, "Rare"))
        self.assertEqual(self.catalogo.sincronizza(), 1)
        riga, = self.locale.leggi()[1].values()
        self.assertEqual(riga, online)
        self.assertEqual(riga[CELLE_VALORE], ["", "", "", "", ""])
        self.assertEqual(riga[indice], "Rare")
        self.assertEqual(riga[COLONNE.index("Codice rarità")], "R")
        self.assertEqual(riga[COLONNE.index("Rarità possibili")], "Rare, Ultra Rare")
        self.assertEqual(riga[COLONNE.index(CODICE_CARTA)], "89631139")
        self.assertEqual(self.google.scrivi_celle.call_count, 2)

    def test_ripristino_scansione_accetta_la_correzione_gia_persistita(self):
        pendente = {"ID scansione": self.id_scansione, "Nome carta": "Mago Nero"}
        aggiornata = self.riga.copy()
        aggiornata[1] = "Drago Bianco"
        self.modifica_google(aggiornata)
        self.catalogo.sincronizza()
        self.assertEqual(self.catalogo.sincronizza(pendente), 1)
        self.assertEqual(self.locale.leggi()[1][self.id_scansione][1], "Drago Bianco")
        self.google.scrivi.assert_not_called()

    def test_cambio_set_corregge_le_altre_chiavi_e_riprende_dopo_errore_csv(self):
        precedente = self.riga.copy()
        precedente[2:6] = ["SDK-EN001", "04674609", "Common", "Common"]
        precedente[COLONNE.index(COLONNA_EDIZIONE)] = "Prima edizione"
        precedente[CELLE_VALORE] = ["0.25", "0.35", "0.5", "https://example.test/tcg", "https://example.test/cardmarket"]
        self.locale.scrivi({self.id_scansione: precedente})
        aggiornata = precedente.copy()
        aggiornata[2] = "LOB-EN001"
        online = self.modifica_google(aggiornata)
        with patch.object(self.locale, "scrivi", side_effect=PermissionError), self.assertRaises(PermissionError):
            self.catalogo.sincronizza()
        self.assertEqual(self.locale.leggi()[1][self.id_scansione], precedente)
        self.assertEqual(online[1:6], ["Drago Bianco", "LOB-EN001", "89631139", "", "Rare, Ultra Rare"])
        self.assertEqual(online[COLONNE.index(COLONNA_EDIZIONE)], "")
        self.assertEqual(online[CELLE_VALORE], ["", "", "", "", ""])
        self.assertEqual(self.catalogo.sincronizza(), 1)
        self.assertEqual(self.locale.leggi()[1][self.id_scansione], online)
        self.google.scrivi_celle.assert_called_once()

    def test_cambio_nome_svuota_una_stampa_incompatibile_senza_sostituzione_univoca(self):
        precedente = self.riga.copy()
        precedente[1:5] = ["Drago Bianco", "LOB-EN001", "89631139", "Ultra Rare"]
        self.locale.scrivi({self.id_scansione: precedente})
        aggiornata = precedente.copy()
        aggiornata[1] = "Mago Nero"
        self.modifica_google(aggiornata)
        self.assertEqual(self.catalogo.sincronizza(), 1)
        riga, = self.locale.leggi()[1].values()
        self.assertEqual(riga[1:6], ["Mago Nero", "", "04674609", "", ""])
        self.assertEqual(riga[COLONNE.index("ATK")], "2500")

    def test_completa_la_traduzione_di_una_carta_coreana_gia_archiviata(self):
        fonte = self.locale.percorso.with_name("cardinfo-ko.json")
        fonte.write_text(json.dumps({"data": [{"id": 89631139, "name": "푸른 눈의 백룡",
            "name_it": "Drago Bianco Occhi Blu", "desc_it": "Un drago leggendario.",
            "card_sets": [{"set_code": "LOB-K001", "lingua": "KR"}],
        }]}), encoding="utf-8")
        precedente = riga_da_dati({"ID scansione": self.id_scansione, "Nome carta": "?",
                                   "Codice set": "LOB-K001", CODICE_CARTA: "89631139"})
        self.locale.scrivi({self.id_scansione: precedente})
        online = self.modifica_google(precedente)

        with patch("catalogo.correzioni.cataloghi_predefiniti", return_value=[fonte]):
            self.assertEqual(self.catalogo.sincronizza(), 1)
            self.assertEqual(self.catalogo.sincronizza(), 1)

        locale = self.locale.leggi()[1][self.id_scansione]
        self.assertEqual(locale, online)
        self.assertEqual(locale[COLONNE.index("Nome catalogo IT")], "Drago Bianco Occhi Blu")
        self.assertEqual(locale[COLONNE.index("Testo catalogo IT")], "Un drago leggendario.")
        self.assertEqual(locale[1:4], precedente[1:4])
        self.google.scrivi_celle.assert_called_once()
        self.google.prepara_coreane.assert_called_with(1)

    def test_append_concorrente_conservato_e_pubblicato_al_giro_successivo(self):
        nuovo = "000003"
        conteggi = self.locale.percorso.with_name("conteggi_sheets.json")

        def appendi():
            self.locale.registra({"ID scansione": nuovo, "Nome carta": "Drago Bianco", "Scatola": "BOX02",
                                  "Codice set": "LOB-EN001", CODICE_CARTA: "89631139"})
            return COLONNE, {self.id_scansione: self.riga}

        self.google.leggi.side_effect = appendi
        self.assertEqual(self.catalogo.sincronizza(conteggi=conteggi), 1)
        self.assertEqual(leggi_json(conteggi), {})
        riga = self.locale.leggi()[1][nuovo]
        self.google.scrivi.assert_not_called()
        self.google.leggi.side_effect = None
        self.google.leggi.return_value = COLONNE, {self.id_scansione: self.riga}
        self.assertEqual(self.catalogo.sincronizza(conteggi=conteggi), 2)
        self.assertEqual(leggi_json(conteggi), {"BOX02": 1})
        self.google.scrivi.assert_called_once_with(3, [riga])

    def test_append_concorrente_segnala_id_occupato_da_un_altra_carta(self):
        nuovo = "000003"

        def appendi():
            self.locale.registra({"ID scansione": nuovo, "Nome carta": "Drago Bianco"})
            return COLONNE, {nuovo: riga_catalogo([nuovo, "Kuriboh"]), self.id_scansione: self.riga}

        self.google.leggi.side_effect = appendi
        with self.assertRaisesRegex(ValueError, "Conflitto.*Nome carta"):
            self.catalogo.sincronizza()
        self.assertEqual(self.locale.leggi()[1][nuovo][1], "Drago Bianco")
        self.google.scrivi.assert_not_called()

    def test_pubblica_edizione_ocr_e_conserva_la_prima_edizione_nel_csv_migrato(self):
        indice_edizione = COLONNE.index(COLONNA_EDIZIONE)
        precedente = self.riga.copy()
        precedente[indice_edizione] = "Prima edizione"
        valori = dict(zip(COLONNE, precedente))
        vecchia_riga = [valori[COLONNA_EDIZIONE] if colonna == "1ª edizione / edizione limitata"
                       else valori.get(colonna, "") for colonna in COLONNE_CON_EDIZIONE_ESTESA]
        with self.locale.percorso.open("w", encoding="utf-8-sig", newline="") as file:
            csv.writer(file, delimiter=";").writerows((COLONNE_CON_EDIZIONE_ESTESA, vecchia_riga))
        self.google.leggi.return_value = COLONNE, {self.id_scansione: precedente}
        dati = dati_stampati([], [("Limitierte Auflage", .95)]) | {
            "ID scansione": "000002", "Nome carta": "Kuriboh", "Codice set": "PROVA-DE001", CODICE_CARTA: "40640057",
        }

        self.assertEqual(self.catalogo.sincronizza(pendente=dati), 2)

        intestazioni, righe = self.locale.leggi()
        self.assertEqual(intestazioni, COLONNE)
        self.assertEqual(righe[self.id_scansione][indice_edizione], "Prima edizione")
        self.assertEqual(righe["000002"][indice_edizione], "Edizione limitata")
        self.google.scrivi.assert_called_once_with(3, [righe["000002"]])

    def test_riscrive_le_righe_legacy_con_le_intestazioni_riordinate(self):
        riga_legacy = [self.id_scansione, "2026-12-03", "SCT02", "Mago Nero", "LOB-EN001", "04674609"]
        canonica = riga_catalogo(riga_legacy, COLONNE_ORIGINALI)
        self.locale.scrivi({self.id_scansione: canonica})
        self.google.leggi.return_value = COLONNE_ORIGINALI, {self.id_scansione: canonica}
        self.assertEqual(self.catalogo.sincronizza(), 1)
        self.google.migra.assert_called_once_with(COLONNE_ORIGINALI)
        self.google.scrivi.assert_not_called()
        self.assertEqual(canonica[:4], [self.id_scansione, "Mago Nero", "LOB-EN001", "04674609"])
        self.assertEqual(canonica[COLONNE.index("Scatola")], "SCT02")

    def test_migra_catalogo_con_prezzi_senza_riscrivere_righe_esistenti(self):
        riga_vecchia = [self.id_scansione, "Mago Nero", "", "", "1.25", "https://www.tcgplayer.com/product/42", "Esito"]
        canonica = riga_catalogo(riga_vecchia, COLONNE_PRECEDENTI)
        self.google.leggi.return_value = COLONNE_PRECEDENTI, {self.id_scansione: canonica}
        self.locale.percorso.write_text(
            ";".join(COLONNE_PRECEDENTI) + "\n" + ";".join(riga_vecchia) + "\n", encoding="utf-8-sig",
        )
        self.assertEqual(self.catalogo.sincronizza(), 1)
        self.google.migra.assert_called_once_with(COLONNE_PRECEDENTI)
        self.google.scrivi.assert_not_called()
        self.assertEqual(self.locale.leggi(), (COLONNE, {self.id_scansione: canonica}))
        self.assertEqual(canonica[CELLE_VALORE], ["1.25", "", "", "https://www.tcgplayer.com/product/42", ""])

    def test_sincronizzazione_a_vuoto_non_ricrea_il_csv_appena_azzerato(self):
        self.locale.percorso.unlink()
        self.google.leggi.return_value = COLONNE, {}
        self.assertEqual(self.catalogo.sincronizza(), 0)
        self.assertFalse(self.locale.percorso.exists())
        self.google.leggi.return_value = COLONNE, {self.id_scansione: self.riga}
        self.assertEqual(self.catalogo.sincronizza(), 1)
        self.assertEqual(self.locale.leggi()[1], {self.id_scansione: self.riga})

    def test_completamento_si_puo_riprovare_dopo_un_errore_di_scrittura_csv(self):
        id_ = self.id_scansione
        online = self.riga.copy()
        self.google.leggi.return_value = COLONNE_ORIGINALI, {id_: online}

        def salva(numero, celle):
            self.assertEqual((numero, celle), (2, {6: "04674609"}))
            online[COLONNE.index(CODICE_CARTA)] = celle[6]

        self.google.completa.side_effect = salva
        campi = {CODICE_CARTA: "04674609"}
        with patch.object(self.locale, "scrivi", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.catalogo.completa(id_, lambda _: campi)
        self.assertEqual(self.locale.leggi()[1][id_], self.riga)

        self.assertEqual(self.catalogo.completa(id_, lambda _: campi), (campi, True))
        self.google.completa.assert_called_once()
        self.assertEqual(self.locale.leggi()[1][id_], online)

    def test_completamento_rispetta_un_campo_gia_compilato_su_sheets(self):
        id_ = self.id_scansione
        online = self.riga.copy()
        online[COLONNE.index("Codice set")] = "LOB-EN001"
        self.google.leggi.return_value = COLONNE, {id_: online}
        with self.assertRaisesRegex(ValueError, "altro valore su Google Sheets"):
            self.catalogo.completa(id_, lambda _: {CODICE_CARTA: "04674609", "Codice set": "LOB-EN005"})
        self.google.completa.assert_not_called()
        self.assertEqual(self.locale.leggi()[1][id_], self.riga)

    def test_completamento_manuale_arricchisce_la_stampa_senza_inventare_la_rarita(self):
        id_ = self.id_scansione
        riga = riga_catalogo([id_, "Drago Bianco", "", "89631139"])
        riga[COLONNE.index("ATK")] = "3100"
        riga[COLONNE.index("Nome OCR")] = "DRAGO BIANCO"
        self.locale.scrivi({id_: riga})
        self.google.leggi.return_value = COLONNE, {id_: riga}
        self.catalogo.completa(id_, lambda _: {"Codice set": "LOB-EN001"})

        salvata = dict(zip(COLONNE, self.locale.leggi()[1][id_]))
        self.assertEqual(salvata["Set"], "Set Uno")
        self.assertEqual(salvata["Rarità possibili"], "Rare, Ultra Rare")
        self.assertEqual(salvata["Rarità"], "")
        self.assertEqual(salvata["ATK"], "3100")
        self.assertEqual(salvata["Nome OCR"], "DRAGO BIANCO")
        self.assertEqual(salvata[ESITO], MANUALE)
        self.assertEqual(self.google.completa.call_args.args[1][COLONNE.index("Set") + 1], "Set Uno")

    def test_completamento_telegram_pubblica_anche_una_riga_solo_locale(self):
        online = {}
        self.google.leggi.return_value = COLONNE, online

        def allinea(_numero, righe):
            online.update((riga[0], riga.copy()) for riga in righe)

        def salva(_numero, celle):
            for colonna, valore in celle.items():
                online[self.id_scansione][colonna - 1] = valore

        self.google.scrivi.side_effect = allinea
        self.google.completa.side_effect = salva
        campi = {CODICE_CARTA: "04674609"}

        self.assertEqual(self.catalogo.completa(self.id_scansione, lambda _: campi, pubblica=True), (campi, True))
        self.assertEqual(self.locale.leggi()[1], online)
        self.assertEqual(online[self.id_scansione][COLONNE.index(CODICE_CARTA)], "04674609")
        self.google.scrivi.assert_called_once()
        self.assertGreater(sincronizzazione.ultima_sincronizzazione(self.locale.percorso), 0)
