import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch, sentinel

from google.auth.exceptions import DefaultCredentialsError
from requests import ReadTimeout

from .google_sheets import (CatalogoGoogle, ETICHETTA_STATISTICHE, INTESTAZIONI_COREANE,
                            SCHEDA_COREANE, STATISTICHE, id_foglio_configurato)
from .schema import (
    CELLE_VALORE, COLONNE, COLONNE_CON_CARDMARKET, COLONNE_CON_EDIZIONE_ESTESA,
    COLONNE_LEGACY_RARITA, ESITO, TITOLO_ESTESO_EDIZIONE, riga_catalogo, riga_da_dati,
)


class TestScritturaGoogle(TestCase):
    def test_crea_la_scheda_coreana_con_il_nome_italiano_in_a_e_riusa_la_scheda(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        documento = {"properties": {"locale": "it_IT"}, "sheets": [{"properties": {"title": "Carte"}}]}
        proprieta = {"title": SCHEDA_COREANE, "sheetId": 42,
                     "gridProperties": {"rowCount": 102, "columnCount": len(INTESTAZIONI_COREANE)}}
        sessione.get.return_value.json.return_value = documento
        sessione.post.return_value.json.return_value = {"replies": [{"addSheet": {"properties": proprieta}}]}

        catalogo.prepara_coreane(2)

        aggiunta, scrittura = (c.kwargs["json"]["requests"][0] for c in sessione.post.call_args_list)
        self.assertEqual(aggiunta["addSheet"]["properties"]["title"], SCHEDA_COREANE)
        self.assertEqual(scrittura["updateCells"]["start"]["sheetId"], 42)
        intestazioni, dati = scrittura["updateCells"]["rows"]
        self.assertEqual(tuple(cella["userEnteredValue"]["stringValue"] for cella in intestazioni["values"]),
                         ("Nome in italiano", *COLONNE))
        formula = dati["values"][0]["userEnteredValue"]["formulaValue"]
        self.assertIn("=IFNA(FILTER(HSTACK('Carte'!", formula)
        self.assertIn(';"^(KR|KO)$")', formula)

        catalogo.prepara_coreane(3)
        self.assertEqual(sessione.post.call_count, 2)
        documento["sheets"].append({"properties": proprieta})
        sessione.get.return_value.json.side_effect = [documento, {"values": [list(INTESTAZIONI_COREANE), [formula]]}]
        catalogo.prepara_coreane(102)
        self.assertEqual(sessione.post.call_args.kwargs["json"]["requests"], [{"updateSheetProperties": {
            "properties": {"sheetId": 42, "gridProperties": {"rowCount": 202}},
            "fields": "gridProperties.rowCount",
        }}])

    def test_evidenzia_revisioni_e_capovolte_riusando_le_regole_restituite_da_google(self):
        sessione = Mock()
        google = CatalogoGoogle(sessione, "foglio-fittizio")
        dimensioni = {"rowCount": 1001, "frozenColumnCount": 3}
        scheda = {"properties": {"sheetId": 7, "gridProperties": dimensioni}}
        sessione.get.return_value.json.return_value = {"properties": {"locale": "it_IT"}, "sheets": [scheda]}
        google.evidenzia_revisioni()

        richieste = sessione.post.call_args.kwargs["json"]["requests"]
        manuale = richieste[0]["addConditionalFormatRule"]["rule"]
        self.assertEqual(manuale["ranges"], [{"sheetId": 7, "startRowIndex": 2,
                                              "startColumnIndex": 6, "endColumnIndex": 7}])
        self.assertEqual(manuale["booleanRule"]["condition"]["values"],
                         [{"userEnteredValue": '=AND(ISNUMBER($G3);$J3="")'}])
        self.assertEqual([r["addConditionalFormatRule"]["index"] for r in richieste], [0, 1, 1, 1, 1])
        regola = richieste[1]["addConditionalFormatRule"]["rule"]
        self.assertEqual(regola["ranges"], [{"sheetId": 7, "startRowIndex": 2, "endColumnIndex": len(COLONNE)}])
        self.assertEqual(regola["booleanRule"]["condition"]["values"], [{"userEnteredValue": '=$L3="DA RIGUARDARE"'}])
        colore = regola["booleanRule"]["format"]["backgroundColorStyle"]["rgbColor"]
        self.assertGreater(colore["green"], colore["blue"])

        capovolta = richieste[2]["addConditionalFormatRule"]["rule"]
        self.assertEqual(capovolta["ranges"], regola["ranges"])
        self.assertEqual(capovolta["booleanRule"]["condition"]["values"],
                         [{"userEnteredValue": '=$L3="Carta capovolta"'}])
        formato = capovolta["booleanRule"]["format"]
        sfondo = formato["backgroundColorStyle"]["rgbColor"]
        testo = formato["textFormat"]["foregroundColorStyle"]["rgbColor"]
        self.assertGreater(sfondo["red"], sfondo["green"])
        self.assertGreater(sfondo["blue"] - testo["red"], .4)

        tcg = richieste[3]["addConditionalFormatRule"]["rule"]
        self.assertEqual(tcg["ranges"], manuale["ranges"])
        formula, = tcg["booleanRule"]["condition"]["values"]
        self.assertIn("ISNUMBER($G3);", formula["userEnteredValue"])
        self.assertIn('<>"EN"', formula["userEnteredValue"])
        stima = richieste[4]["addConditionalFormatRule"]["rule"]
        self.assertEqual(stima["ranges"], [{"sheetId": 7, "startRowIndex": 2,
                                           "startColumnIndex": 7, "endColumnIndex": 9}])
        self.assertEqual(stima["booleanRule"]["condition"]["values"],
                         [{"userEnteredValue": '=RIGHT($K3;17)="#stima-cardmarket"'}])
        scheda["conditionalFormats"] = [manuale, tcg, capovolta, regola, stima]
        for regola in scheda["conditionalFormats"]:
            regola["ranges"] = [{"startColumnIndex": 0} | regola["ranges"][0] | {"endRowIndex": 1001}]
        google.evidenzia_revisioni()
        sessione.post.assert_called_once()

        dimensioni.update(rowCount=1101, frozenColumnCount=1)
        google.evidenzia_revisioni()
        aggiornamenti = sessione.post.call_args.kwargs["json"]["requests"]
        self.assertEqual(aggiornamenti[0]["updateSheetProperties"], {
            "properties": {"sheetId": 7, "gridProperties": {"frozenColumnCount": 3}},
            "fields": "gridProperties.frozenColumnCount",
        })
        self.assertEqual([r["updateConditionalFormatRule"]["index"] for r in aggiornamenti[1:]], [0, 3, 2, 1, 4])

    def test_scheda_vuota_disponibile_per_inizializzazione(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        sessione.get.return_value.json.return_value = {"range": "'Carte'!A1:Z1000"}

        self.assertEqual(catalogo.leggi(), ((), {}))
        sessione.get.return_value.json.return_value = {"values": [["Intestazione estranea"]]}
        with self.assertRaisesRegex(ValueError, "intestazioni"):
            catalogo.leggi()

    def test_fissa_le_altezze_originali_prima_di_scrivere(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        sessione.get.return_value.json.side_effect = [
            {"sheets": [{"properties": {"sheetId": 7, "gridProperties": {
                "rowCount": 100, "columnCount": len(COLONNE),
            }}}]},
            {"sheets": [{"data": [{"startRow": 3, "rowMetadata": [
                {"pixelSize": 21}, {"pixelSize": 38},
            ]}]}]},
        ]
        righe = [
            riga_catalogo(["012345abcdef", "Mago Nero"]),
            riga_catalogo(["abcdef012345", "Drago Bianco"]),
        ]
        righe[0][COLONNE.index("Testo carta")] = "Prima riga\nSeconda riga"
        sessione.put.return_value.json.return_value = {
            "updatedRows": 2, "updatedData": {"values": righe},
        }

        catalogo.scrivi(4, righe)

        sessione.get.assert_called_with(
            catalogo.base,
            params={"ranges": "'Carte'!A4:A5", "fields": "sheets(data(startRow,rowMetadata(pixelSize)))"},
            timeout=15,
        )
        self.assertEqual(sessione.post.call_args_list[0], call(catalogo.base + ":batchUpdate", json={"requests": [
            {"updateDimensionProperties": {
                "range": {"sheetId": 7, "dimension": "ROWS", "startIndex": 3, "endIndex": 4},
                "properties": {"pixelSize": 21}, "fields": "pixelSize",
            }},
            {"updateDimensionProperties": {
                "range": {"sheetId": 7, "dimension": "ROWS", "startIndex": 4, "endIndex": 5},
                "properties": {"pixelSize": 38}, "fields": "pixelSize",
            }},
        ]}, timeout=15))
        sessione.put.assert_called_once()
        self.assertEqual(sessione.put.call_args.kwargs["json"]["values"], righe)
        self.assertEqual([chiamata[0] for chiamata in sessione.method_calls],
                         ["get", "get", "post", "put"])

    def test_il_timeout_della_formattazione_lascia_proseguire_la_scrittura(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        sessione.get.return_value.json.return_value = {"sheets": [{"data": [
            {"startRow": 2, "rowMetadata": [{"pixelSize": 21}]},
        ]}]}
        riga = riga_catalogo(["000001", "Kuriboh"])
        sessione.put.return_value.json.return_value = {"updatedRows": 1, "updatedData": {"values": [riga]}}
        sessione.post.side_effect = ReadTimeout
        with patch("catalogo.google_sheets.print") as registro:
            catalogo.scrivi(3, [riga])
            catalogo.adatta_colonne_editabili()
            self.assertEqual(registro.call_count, 2)
        sessione.put.assert_called_once()

        sessione.put.side_effect = ReadTimeout
        with patch("catalogo.google_sheets.print"), self.assertRaises(ReadTimeout):
            catalogo.scrivi(3, [riga])

    def test_auto_resize_delle_colonne_editabili_rispetta_i_minimi_senza_tagliare_valori_lunghi(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7}
        sessione.post.return_value.json.return_value = {"updatedSpreadsheet": {"sheets": [{"data": [
            {"startColumn": 1, "columnMetadata": [{"pixelSize": n} for n in (412, 90, 160, 280)]},
        ]}]}}

        catalogo.adatta_colonne_editabili()

        prima, seconda = sessione.post.call_args_list
        self.assertEqual(prima.kwargs["json"]["requests"][0]["autoResizeDimensions"]["dimensions"],
                         {"sheetId": 7, "dimension": "COLUMNS", "startIndex": 1, "endIndex": 5})
        richieste = seconda.kwargs["json"]["requests"]
        self.assertEqual(len(richieste), 1)
        larghezza = richieste[0]["updateDimensionProperties"]
        self.assertEqual((larghezza["range"]["startIndex"], larghezza["properties"]["pixelSize"]), (2, 170))

    def test_conteggio_riconosciute_viene_dalla_formula_e1_del_foglio(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        with patch.object(catalogo, "_valori", side_effect=[[[42]], [["#REF!"]]]) as leggi:
            self.assertEqual(catalogo.totale_riconosciute(), 42)
            with self.assertRaises(RuntimeError):
                catalogo.totale_riconosciute()
        self.assertEqual(leggi.call_args_list, [call("'Carte'!E1"), call("'Carte'!E1")])

    def test_reset_scrive_solo_valori_e_preserva_formati_e_altezze(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        catalogo.preambolo = 1
        with patch.object(catalogo, "_valori", return_value=[[ETICHETTA_STATISTICHE, 0], list(COLONNE)]):
            catalogo.azzera(5)
        modifiche = sessione.post.call_args.kwargs["json"]["requests"][0]["updateCells"]
        self.assertEqual((modifiche["range"]["startRowIndex"], modifiche["range"]["endRowIndex"]), (2, 6))
        self.assertEqual(modifiche["fields"], "userEnteredValue")
        self.assertEqual(modifiche["rows"], [])

    def test_elimina_righe_solo_negli_intervalli_indicati_dal_basso(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7}
        catalogo.elimina_righe([2, 3, 7, 9, 10])

        sessione.post.assert_called_once_with(catalogo.base + ":batchUpdate", timeout=60, json={
            "requests": [{"deleteDimension": {"range": {
                "sheetId": 7, "dimension": "ROWS", "startIndex": primo, "endIndex": ultimo,
            }}} for primo, ultimo in ((8, 10), (6, 7), (1, 3))],
        })
        sessione.get.assert_not_called()
        with self.assertRaisesRegex(ValueError, "intestazioni"):
            catalogo.elimina_righe([1, 3])

    def test_prezzi_toccano_solo_le_celle_attese(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        catalogo.preambolo = 1
        sessione.post.return_value.json.return_value = {"responses": [{}]}
        with patch.object(catalogo, "_mantieni_altezze") as altezze:
            catalogo.scrivi_valori({2: (None, "0.35", "0.42", None, "https://www.cardmarket.com/en/YuGiOh/Products?idProduct=42")})
        altezze.assert_called_once_with(2, 2)
        sessione.post.assert_called_once()
        self.assertEqual(sessione.post.call_args.kwargs["json"]["data"], [
            {"range": "'Carte'!G3:K3", "values": [[None, 0.35, 0.42, None,
                "https://www.cardmarket.com/en/YuGiOh/Products?idProduct=42"]]},
        ])

    def test_migrazione_sposta_le_colonne_e_inserisce_statistiche_con_formule(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        self.assertTrue(catalogo.migra(COLONNE_CON_CARDMARKET))
        richieste = sessione.post.call_args.kwargs["json"]["requests"]
        self.assertEqual(richieste[0]["moveDimension"]["destinationIndex"], 4)
        self.assertEqual(richieste[1]["moveDimension"]["destinationIndex"], 5)
        inserimento = next(r["insertDimension"] for r in richieste if "insertDimension" in r)
        self.assertEqual(inserimento["range"],
                         {"sheetId": 7, "dimension": "ROWS", "startIndex": 0, "endIndex": 1})
        statistiche, intestazioni = next(r["updateCells"]["rows"] for r in richieste if "start" in r.get("updateCells", {}))
        font = next(r["repeatCell"] for r in richieste if "repeatCell" in r)
        self.assertEqual(font["range"], {"sheetId": 7})
        self.assertEqual(font["cell"]["userEnteredFormat"]["textFormat"], {"fontFamily": "Arial", "fontSize": 10})
        self.assertEqual([c["userEnteredValue"]["stringValue"] for c in intestazioni["values"]], list(COLONNE))
        self.assertEqual(statistiche["values"][1]["userEnteredValue"],
                         {"formulaValue": '=SUMPRODUCT((A3:A<>"")*(BM3:BM<>"Esclusa"))'})
        self.assertEqual(statistiche["values"][5:], [
            {"userEnteredValue": {"stringValue": "Valore Stimato Collezione (TCG - Low,CM - Avg,CM)"}},
            {"userEnteredValue": {"formulaValue": '=SUMPRODUCT(N(G3:G)*(BM3:BM<>"Esclusa"))'}},
            {"userEnteredValue": {"formulaValue": '=SUMPRODUCT(N(H3:H)*(BM3:BM<>"Esclusa"))'}},
            {"userEnteredValue": {"formulaValue": '=SUMPRODUCT(N(I3:I)*(BM3:BM<>"Esclusa"))'}},
        ])
        formati = [r["repeatCell"] for r in richieste
                   if r.get("repeatCell", {}).get("range", {}).get("startRowIndex") == 0]
        self.assertEqual([r["range"]["startColumnIndex"] for r in formati], [6, 7, 8])
        colori = [r["cell"]["userEnteredFormat"]["backgroundColorStyle"]["rgbColor"] for r in formati]
        self.assertEqual(len({tuple(c.values()) for c in colori}), 3)
        self.assertIn({"updateCells": {"range": {"sheetId": 7, "startRowIndex": 2,
                                                "startColumnIndex": 7, "endColumnIndex": 8},
                                       "fields": "userEnteredValue"}}, richieste)
        self.assertEqual(catalogo._intervallo(2, 2).split(":")[0], "'Carte'!A3")
        self.assertFalse(catalogo.migra(COLONNE))

    def test_migrazione_ripristina_edizione_solo_se_il_titolo_era_esteso(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        statistiche = [0 if valore.startswith("=") else valore for valore in STATISTICHE]
        precedente = riga_da_dati({"ID scansione": "000001", "Edizione": "Prima edizione"})
        sessione.get.return_value.json.return_value = {"values": [statistiche, list(COLONNE), precedente]}
        intestazioni, righe = catalogo.leggi()
        self.assertIn("Edizione", intestazioni)
        self.assertEqual(righe["000001"], precedente)
        self.assertFalse(catalogo.migra(intestazioni))
        sessione.post.assert_not_called()

        dati = dict(zip(COLONNE, precedente)) | {TITOLO_ESTESO_EDIZIONE: "Prima edizione"}
        vecchia_riga = [dati.get(colonna, "") for colonna in COLONNE_CON_EDIZIONE_ESTESA]
        sessione.get.return_value.json.return_value = {
            "values": [statistiche, list(COLONNE_CON_EDIZIONE_ESTESA), vecchia_riga],
        }

        intestazioni, righe = catalogo.leggi()
        self.assertEqual(righe["000001"], precedente)
        self.assertTrue(catalogo.migra(intestazioni))

        richieste = sessione.post.call_args.kwargs["json"]["requests"]
        self.assertFalse(any("insertDimension" in richiesta for richiesta in richieste))
        aggiornamenti = [r["updateCells"] for r in richieste if "start" in r.get("updateCells", {})]
        self.assertEqual(len(aggiornamenti), 1)
        self.assertEqual(len(aggiornamenti[0]["rows"]), 2)
        indice_edizione = COLONNE.index("Edizione")
        self.assertEqual(aggiornamenti[0]["rows"][1]["values"][indice_edizione],
                         {"userEnteredValue": {"stringValue": "Edizione"}})

    def test_migrazione_compila_esiti_e_conserva_solo_il_prezzo_della_fonte_corrispondente(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        tcg = "https://www.tcgplayer.com/product/42"
        sessione.get.return_value.json.return_value = {"values": [
            [ETICHETTA_STATISTICHE], list(COLONNE_LEGACY_RARITA),
            [1, "Kuriboh", "MRD-EN071", "40640057", "", "", 1.1, 0.3, tcg],
            [2, "Kuriboh", "MRD-EN071", "", "", "", 0.5, 0.4, "https://www.tradingcardmint.com/42"],
        ]}
        intestazioni, righe = catalogo.leggi()
        self.assertEqual(righe["000001"][CELLE_VALORE], ["1.1", "", "", tcg, ""])
        self.assertEqual(righe["000002"][CELLE_VALORE], ["", "", "", "", ""])
        self.assertEqual([riga[COLONNE.index(ESITO)] for riga in righe.values()], ["Riconosciuta", "Da completare"])
        self.assertTrue(catalogo.migra(intestazioni))
        richieste = sessione.post.call_args.kwargs["json"]["requests"]
        celle = {(r["start"]["rowIndex"], r["start"]["columnIndex"]): r["rows"][0]["values"][0]
                 for richiesta in richieste if (r := richiesta.get("updateCells")) and r.get("start", {}).get("rowIndex", 0) >= 2}
        self.assertEqual(celle, {
            (2, 11): {"userEnteredValue": {"stringValue": "Riconosciuta"}},
            (3, 11): {"userEnteredValue": {"stringValue": "Da completare"}},
            (3, 6): {}, (3, 9): {},
        })

    def test_sposta_il_conteggio_delle_carte_senza_spostare_righe_o_colonne(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        statistiche = list(STATISTICHE)
        for colonna, valore in {1: 1, 2: "Carte riconosciute", 3: 1, 4: "", 6: 0, 7: 0}.items():
            statistiche[colonna] = valore
        sessione.get.return_value.json.return_value = {"values": [statistiche, list(COLONNE), [1, "Kuriboh"]]}

        intestazioni, righe = catalogo.leggi()
        self.assertEqual(list(righe), ["000001"])
        self.assertTrue(catalogo.migra(intestazioni))
        richieste = sessione.post.call_args.kwargs["json"]["requests"]
        self.assertFalse(any("moveDimension" in r or "insertDimension" in r for r in richieste))
        celle = richieste[0]["updateCells"]["rows"][0]["values"]
        self.assertEqual(celle[2:4], [{}, {"userEnteredValue": {"stringValue": "Carte riconosciute"}}])
        formula = celle[4]["userEnteredValue"]["formulaValue"]
        self.assertEqual(formula, '=SUMPRODUCT((A3:A<>"")*(B3:B<>"")*(C3:C<>"")*'
                                  '(((D3:D<>"")+(L3:L="Verificata senza passcode")*'
                                  '((R3:R="Token")+(R3:R="Skill Card")))>0)*'
                                  '(L3:L<>"DA RIGUARDARE")*(BM3:BM<>"Esclusa"))')

    def test_codici_storici_diventano_testo_senza_toccare_le_formule(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        statistiche = [0 if valore.startswith("=") else valore for valore in STATISTICHE]
        righe = [riga_da_dati({"ID scansione": numero, "Nome carta": "Kuriboh", "Codice set": "MRD-EN071",
                              "Passcode": "04674609"}) for numero in ("1", "2", "3", "4")]
        for riga, valore in zip(righe, (4674609, "4674609", 4674609, "04674609"), strict=True):
            riga[3] = valore
        with patch.object(catalogo, "_valori", side_effect=[
            [statistiche, list(COLONNE), *righe], [[4674609], ["4674609"], ["=4674609"]],
        ]) as leggi:
            intestazioni, righe_lette = catalogo.leggi()
        self.assertEqual([riga[3] for riga in righe_lette.values()], ["04674609"] * 4)
        leggi.assert_called_with("'Carte'!D3:D5", modo="FORMULA")
        self.assertTrue(catalogo.migra(intestazioni))
        formato, numero, stringa = sessione.post.call_args.kwargs["json"]["requests"]
        numero_formato = {"numberFormat": {"type": "TEXT", "pattern": "@"}}
        self.assertEqual(formato, {"repeatCell": {
            "range": {"sheetId": 7, "startRowIndex": 2, "startColumnIndex": 3, "endColumnIndex": 4},
            "cell": {"userEnteredFormat": numero_formato},
            "fields": "userEnteredFormat.numberFormat",
        }})
        for richiesta, indice in ((numero, 2), (stringa, 3)):
            self.assertEqual(richiesta, {"updateCells": {
                "start": {"sheetId": 7, "rowIndex": indice, "columnIndex": 3},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": "04674609"},
                                      "userEnteredFormat": numero_formato}]}],
                "fields": "userEnteredValue,userEnteredFormat.numberFormat",
            }})

    def test_nuove_righe_di_sheets_ereditano_il_formato_testo_del_codice(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        catalogo._riserva(101)
        crescita, formato = sessione.post.call_args.kwargs["json"]["requests"]
        self.assertEqual(crescita["updateSheetProperties"]["properties"]["gridProperties"], {"rowCount": 200})
        self.assertEqual(formato["repeatCell"]["range"],
                         {"sheetId": 7, "startRowIndex": 100, "startColumnIndex": 3, "endColumnIndex": 4})
        self.assertEqual(formato["repeatCell"]["cell"]["userEnteredFormat"]["numberFormat"],
                         {"type": "TEXT", "pattern": "@"})

    def test_completamento_scrive_solo_i_campi_scelti_e_conserva_gli_zeri(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        sessione.post.return_value.json.return_value = {"totalUpdatedCells": 2}
        with patch.object(catalogo, "_mantieni_altezze") as altezze:
            catalogo.completa(8, {2: "Mago Nero", 4: "4674609"})
        altezze.assert_called_once_with(8, 8)
        sessione.post.assert_called_once_with(catalogo.base + "/values:batchUpdate", timeout=15, json={
            "valueInputOption": "RAW", "data": [
                {"range": "'Carte'!B8", "values": [["Mago Nero"]]},
                {"range": "'Carte'!D8", "values": [["04674609"]]},
            ],
        })

    def test_correzione_non_scrive_se_la_riga_cambia_prima_del_batch(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        catalogo.griglia = {"sheetId": 7, "gridProperties": {"rowCount": 100, "columnCount": len(COLONNE)}}
        id_ = "000001"
        prima = riga_catalogo([id_, "Drago Bianco"])
        modificata = riga_catalogo([id_, "Kuriboh"])
        with patch.object(catalogo, "_mantieni_altezze"), \
                patch.object(catalogo, "leggi", return_value=(COLONNE, {id_: modificata})):
            self.assertFalse(catalogo.scrivi_celle({2: {2: "Mago Nero"}}, attesi={id_: prima}))
        sessione.post.assert_not_called()

    def test_id_progressivo_numerico_letto_da_sheets_viene_normalizzato(self):
        sessione = Mock()
        catalogo = CatalogoGoogle(sessione, "foglio-fittizio")
        sessione.get.return_value.json.return_value = {"values": [list(COLONNE), [123, "Mago Nero"]]}
        _, righe = catalogo.leggi()
        self.assertEqual(righe["000123"][:2], ["000123", "Mago Nero"])


class TestCredenzialiGoogle(TestCase):
    def setUp(self):
        appdata = Path(self.enterContext(TemporaryDirectory()))
        self.file_locale = appdata / "CatalogatoreYuGiOh" / "google-sheets.json"
        self.file_id_foglio = appdata / "foglio-id.txt"
        self.file_id_foglio.write_text("foglio-locale\n", encoding="utf-8")
        self.enterContext(patch("catalogo.google_sheets.FILE_ID_FOGLIO", self.file_id_foglio))
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(appdata)}, clear=True))
        self.adc = self.enterContext(patch("google.auth.default", return_value=(sentinel.adc, None)))
        self.carica = self.enterContext(patch("google.auth.load_credentials_from_file",
                                              return_value=(sentinel.file_locale, None)))
        self.sessione = self.enterContext(patch("google.auth.transport.requests.AuthorizedSession"))

    def test_usa_il_file_locale_se_presente(self):
        self.file_locale.parent.mkdir()
        self.file_locale.write_text("{}", encoding="utf-8")

        self.assertEqual(CatalogoGoogle.da_ambiente().id_foglio, "foglio-locale")

        self.carica.assert_called_once_with(str(self.file_locale),
                                            scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.adc.assert_not_called()
        self.sessione.assert_called_once_with(sentinel.file_locale)
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", os.environ)

    def test_il_percorso_esplicito_ha_precedenza(self):
        self.file_locale.parent.mkdir()
        self.file_locale.write_text("{}", encoding="utf-8")
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = "credenziali-esplicite.json"
        os.environ["CATALOGATORE_FOGLIO_ID"] = "foglio-fittizio"

        self.assertEqual(CatalogoGoogle.da_ambiente().id_foglio, "foglio-fittizio")

        self.adc.assert_called_once_with(scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.carica.assert_not_called()
        self.sessione.assert_called_once_with(sentinel.adc)

    def test_senza_file_locale_usa_adc(self):
        CatalogoGoogle.da_ambiente()

        self.adc.assert_called_once_with(scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.carica.assert_not_called()
        self.sessione.assert_called_once_with(sentinel.adc)

    def test_senza_credenziali_indica_dove_inserirle(self):
        self.adc.side_effect = DefaultCredentialsError("Credenziali assenti")

        with self.assertRaises(DefaultCredentialsError) as esito:
            CatalogoGoogle.da_ambiente()

        self.assertIn(str(self.file_locale), str(esito.exception))
        self.assertIn("GOOGLE_APPLICATION_CREDENTIALS", str(esito.exception))

    def test_senza_id_indica_la_configurazione_locale(self):
        self.file_id_foglio.unlink()
        with self.assertRaisesRegex(ValueError, "dati/foglio-id.txt"):
            id_foglio_configurato()
