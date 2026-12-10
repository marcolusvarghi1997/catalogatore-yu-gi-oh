"""Confronta l’OCR con il catalogo locale YGOPRODeck."""

from argparse import ArgumentParser
from collections import defaultdict
from functools import cached_property
import json
from pathlib import Path
import os
import re
import sys
from unicodedata import normalize

from PIL import Image

from archivio.file_locali import DATI

from .orientamento import ruota_foto

CARATTERI_SIMILI = str.maketrans({"I": "1", "L": "1", "O": "0", "S": "5", "Z": "2", "B": "8"})
CODICE_OCR = re.compile(r"\b[A-Z0-9]{2,9}-(?:[A-Z]{0,3}[0-9OILSZB]{2,4}|[A-Z]{2}SP[0-9]{1,2})\b")
CODICE_GREZZO = re.compile(r"\b[A-Z0-9]{2,9}-[A-Z0-9]{2,7}\b")
STATS_OCR = re.compile(r"\b(ATK|DEF)\s*[/.:]?\s*(\d{1,5}|[?∞])(?!\d)", re.IGNORECASE)
PRIME_EDIZIONI = re.compile(r"1STEDITION|1EDITION|PRIMAEDIZIONE|1EDIZIONE|1AEDIZIONE|1OEDIZIONE")
CARATTERI_EDIZIONE = str.maketrans("L10", "IIO")
EDIZIONI_LIMITATE = {dicitura.translate(CARATTERI_EDIZIONE) for dicitura in (
    "LIMITEDEDITION", "EDIZIONELIMITATA", "EDITIONLIMITEE", "LIMITIERTEAUFLAGE",
    "EDICIONLIMITADA", "EDICAOLIMITADA",
)}
PASSCODE_OCR = re.compile(r"(?<![A-Z0-9])[0-9]{8}(?=$|[^A-Z0-9]|1(?:ST|A|O)?(?:EDITION|EDIZIONE))")
HANGUL = re.compile(r"[가-힣]")
MODELLO_COREANO = DATI / "korean_PP-OCRv4_rec_mobile.onnx"
DISTACCO_MINIMO = .10
MINIMO_CODICE_SET = .72
MINIMO_TITOLO_FOTO = .95
LATO_OCR = 2048


class OCRDaVerificare(ValueError):
    def __init__(self, messaggio, letture, dati):
        super().__init__(messaggio)
        self.letture = letture
        self.dati = dati


class MotoreOCRNonDisponibile(RuntimeError):
    pass


def cataloghi_predefiniti():
    inglese = DATI / "cardinfo.json"
    return [inglese, *(p for lingua in ("it", "ko") if (p := DATI / f"cardinfo-{lingua}.json").is_file())]


def chiave(testo):
    return "".join(parole(testo))


def parole(testo):
    coreano = normalize("NFC", testo)
    if HANGUL.search(coreano):
        return re.findall(r"[A-Z0-9가-힣]+", coreano.upper())
    ascii_testo = normalize("NFKD", testo.upper()).encode("ascii", errors="ignore").decode()
    return re.findall(r"[A-Z0-9]+", ascii_testo)


def edizione_limitata(testo):
    # shortcut: una dicitura per riquadro OCR, unire riquadri solo se le foto mostrano separazioni ricorrenti.
    stampato = re.sub(r"^[0-9]{8}", "", chiave(testo))
    return stampato.translate(CARATTERI_EDIZIONE) in EDIZIONI_LIMITATE


def passcode_ocr(testo):
    codici = PASSCODE_OCR.findall(testo.upper())
    if not codici and (inizio := re.match(r"\s*([0-9]{8})", testo)) and edizione_limitata(testo):
        return [inizio[1]]
    return codici


def lingua_stampa(codice):
    lingua = re.search(r"-([A-Z]{2}|I|K)[A-Z]{0,2}[0-9]+$", codice)
    if lingua is None:
        return ""
    return {"I": "IT", "K": "KR", "KO": "KR"}.get(lingua[1], lingua[1])


def lingua_della_stampa(stampa):
    return stampa.get("lingua") or lingua_stampa(stampa["set_code"])


def ridimensiona_ocr(foto):
    scala = LATO_OCR / max(foto.size)
    if scala >= 1:
        return foto
    return foto.resize(tuple(max(1, round(lato * scala)) for lato in foto.size), Image.Resampling.LANCZOS)


class Riconoscitore:
    def __init__(self, percorsi):
        self._usa_cpu = os.environ.get("CATALOGATORE_OCR", "").lower() == "cpu"
        self.carica_cataloghi(percorsi)

    @cached_property
    def ocr(self):
        return self._motore_ocr()

    @cached_property
    def ocr_coreano(self):
        return self._motore_ocr(rec_model_path=str(MODELLO_COREANO))

    def _motore_ocr(self, **opzioni):
        directml = str(Path(sys.prefix) / "directml")
        if not self._usa_cpu and Path(directml).is_dir() and directml not in sys.path:
            sys.path.insert(0, directml)
        from onnxruntime import get_available_providers
        from onnxruntime.capi.onnxruntime_pybind11_state import EPFail, Fail
        from rapidocr_onnxruntime import RapidOCR
        from rapidocr_onnxruntime.utils.infer_engine import ONNXRuntimeError

        usa_dml = not self._usa_cpu and "DmlExecutionProvider" in get_available_providers()
        motore = None
        guasti = (ONNXRuntimeError, EPFail, Fail, UnicodeDecodeError)

        def riconosci(pixel, **parametri):
            nonlocal motore, usa_dml
            while True:
                if usa_dml and self._usa_cpu:
                    usa_dml, motore = False, None
                try:
                    if motore is None:
                        motore = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, max_side_len=LATO_OCR,
                                          det_use_dml=usa_dml, cls_use_dml=usa_dml, rec_use_dml=usa_dml, **opzioni)
                    return motore(pixel, **parametri)
                except guasti as errore:
                    if not usa_dml:
                        raise MotoreOCRNonDisponibile("OCR non disponibile. La scansione resta in coda e verrà riprovata.") from errore
                    print("OCR · DirectML non disponibile, passo alla CPU.", file=sys.stderr, flush=True)
                    self._usa_cpu = True

        return riconosci

    def carica_cataloghi(self, percorsi):
        self.carte = {}
        self.italiano = {}
        self.inglese = {}
        self.coreano = {}
        self.nomi = defaultdict(set)
        self.stampe = defaultdict(list)
        self.descrizioni = defaultdict(lambda: defaultdict(set))
        for percorso in percorsi:
            for carta in json.loads(percorso.read_bytes())["data"]:
                nome = chiave(carta["name"])
                if not nome:
                    continue
                identita = carta["id"]
                principale = self.carte.setdefault(identita, carta)
                lingua = ""
                if percorso.stem.lower().endswith("-it"):
                    lingua = "IT"
                    self.italiano.setdefault(identita, carta)
                elif percorso.stem.lower().endswith("-ko"):
                    lingua = "KR"
                    self.coreano.setdefault(identita, carta)
                elif not carta.get("name_en"):
                    lingua = "EN"
                    self.inglese.setdefault(identita, carta)
                self.nomi[nome].add(identita)
                for campo in ("desc", "pend_desc", "monster_desc"):
                    testo = parole(carta.get(campo) or "")
                    if len(testo) >= 10:
                        self.descrizioni[identita][f" {' '.join(testo)} "].add(lingua)
                for stampa in carta.get("card_sets", []):
                    if principale is not carta:
                        stampe = principale.setdefault("card_sets", [])
                        if stampa in stampe:
                            continue
                        stampe.append(stampa)
                    chiave_set = chiave(stampa["set_code"])
                    self.stampe[chiave_set].append((identita, stampa))

    def orientamento_ocr(self, righe):
        titoli, fondi, stampe = {}, {}, {}
        for testo, score, _, y in righe:
            if score < .73:
                continue
            valore = chiave(testo)
            if (y < .34 or y > .66) and len(valore) >= (2 if HANGUL.search(valore) else 3) and valore in self.nomi:
                titoli[y > .5] = max(score, titoli.get(y > .5, 0))
            if abs(y - .5) > .05 and (
                    passcode_ocr(testo) or "KAZUKITAKAHASHI" in valore or STATS_OCR.search(testo)):
                fondi[y < .5] = max(score, fondi.get(y < .5, 0))
            codice = re.sub(r"\s*[-–—]\s*", "-", testo.upper())
            if abs(y - .5) > .08 and (valore in self.stampe or (
                    score >= .85 and CODICE_OCR.fullmatch(codice) and any(c.isdigit() for c in codice))):
                stampe[y < .5] = max(score, stampe.get(y < .5, 0))
        diretto, inverso = (sum(segnale.get(lato, 0) * peso
                               for segnale, peso in ((titoli, 2), (fondi, 1.5), (stampe, 1)))
                            for lato in (False, True))
        return inverso > diretto if abs(inverso - diretto) >= .65 else None

    def leggi_fotogramma(self, immagine, angolo, *, orientata=False, dettaglio=False):
        import numpy as np

        def leggi_tassello(tassello, sinistra, alto, larghezza, altezza, cerca_coreano):
            pixel = np.asarray(tassello)[:, :, ::-1].copy()
            risultati, _ = self.ocr(pixel, use_cls=True)
            risultati = risultati or []
            if self.coreano and MODELLO_COREANO.is_file() and (
                any(lingua_stampa(codice) == "KR" for _, testo, _ in risultati
                    for codice in CODICE_GREZZO.findall(testo.upper()))
                or (cerca_coreano and not any(score >= .85 and chiave(testo) in self.nomi
                                            for _, testo, score in risultati))
            ):
                hangul, _ = self.ocr_coreano(pixel, use_cls=True)
                risultati = [*risultati, *(riga for riga in hangul or () if HANGUL.search(riga[1]))]
            for punti, testo, score in risultati or ():
                xs, ys = zip(*punti)
                if max(xs) - min(xs) < max(ys) - min(ys):
                    continue
                x = (sinistra + sum(xs) / len(xs)) / larghezza
                y = (alto + sum(ys) / len(ys)) / altezza
                yield testo, float(score), x, y

        def leggi(foto, gradi):
            larghezza, altezza = foto.size
            sovrapposizione = 512
            passo = LATO_OCR - sovrapposizione
            righe = []
            for alto in range(0, max(1, altezza - sovrapposizione), passo):
                for sinistra in range(0, max(1, larghezza - sovrapposizione), passo):
                    tassello = foto if max(foto.size) <= LATO_OCR else foto.crop((
                        sinistra, alto, min(sinistra + LATO_OCR, larghezza), min(alto + LATO_OCR, altezza),
                    ))
                    righe.extend(leggi_tassello(tassello, sinistra, alto, larghezza, altezza, angolo == 60 and alto == 0))
            uniche = []
            for riga in sorted(righe, key=lambda riga: riga[1], reverse=True):
                testo, _, x, y = riga
                if not any(testo == presente and abs(x - px) < .02 and abs(y - py) < .02
                           for presente, _, px, py in uniche):
                    uniche.append(riga)

            capovolta = self.orientamento_ocr(uniche)
            orientamento_ocr = capovolta is not None
            if capovolta is None and orientata:
                capovolta = False
            if capovolta:
                uniche = [(testo, score, 1 - x, 1 - y) for testo, score, x, y in uniche]
            rotazione = None if capovolta is None else (gradi + 180 * capovolta) % 360
            return {"angolo": angolo, "zona": "foto intera", "rotazione": rotazione,
                    "orientamento_ocr": orientamento_ocr,
                    "righe": [(testo, score) for testo, score, _, _ in uniche],
                    "titoli": [(testo, score) for testo, score, _, y in uniche if y < .42],
                    "fondo": [(testo, score) for testo, score, _, y in uniche
                              if y >= .64 or (y >= .58 and passcode_ocr(testo))],
                    "descrizione": [(testo, score) for testo, score, _, y in uniche
                                    if rotazione is None or y >= .50],
                    "coordinate": [[testo, x, y] for testo, _, x, y in uniche]}

        gradi = 90 if not orientata and immagine.width > immagine.height else 0
        if not dettaglio:
            immagine = ridimensiona_ocr(immagine)
        lettura = leggi(ruota_foto(immagine, gradi), gradi)
        if lettura["rotazione"] is None:
            alternativa = (gradi + 90) % 360
            altra = leggi(ruota_foto(immagine, alternativa), alternativa)
            if altra["rotazione"] is not None or len(altra["righe"]) > len(lettura["righe"]):
                return altra
        return lettura

    def rileggi_fotogramma(self, immagine, angolo, rotazione):
        import cv2
        import numpy as np

        gradi = rotazione if rotazione is not None else (90 if immagine.width > immagine.height else 0)
        foto = ruota_foto(immagine, gradi)
        luminanza = np.asarray(foto.convert("L"))
        contrasto = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(luminanza)
        foto_contrastata = Image.fromarray(contrasto).convert("RGB")
        lettura = self.leggi_fotogramma(foto_contrastata, angolo, orientata=True, dettaglio=True)
        correzione = lettura["rotazione"]
        if correzione:
            # Il classificatore può orientare le righe senza decifrare correttamente i caratteri.
            altra = self.leggi_fotogramma(ruota_foto(foto_contrastata, correzione), angolo,
                                          orientata=True, dettaglio=True)
            if altra["rotazione"] == 0:
                lettura = dict(altra, rotazione=correzione, orientamento_ocr=lettura.get("orientamento_ocr", True))
        if lettura["rotazione"] is not None:
            lettura["rotazione"] = (gradi + lettura["rotazione"]) % 360
        return dict(lettura, zona="rilettura con contrasto locale")

    def nomi_foto(self, letture, minimo=.85):
        nomi = set()
        for lettura in letture:
            if lettura.get("angolo") != 60:
                continue
            titoli = lettura.get("titoli")
            if titoli is None:
                in_alto = {testo for testo, _, y in lettura.get("coordinate", ()) if y < .42}
                titoli = [(testo, score) for testo, score in lettura.get("righe", ()) if testo in in_alto]
            for testo, score in titoli:
                if score >= minimo:
                    nomi.update(self.nomi.get(chiave(testo), ()))
        return nomi & self.carte.keys()

    def riconosci(self, letture):
        righe = [riga for lettura in letture for riga in lettura["righe"]]
        titoli = [riga for lettura in letture for riga in lettura["titoli"]]
        fondo = [riga for lettura in letture for riga in lettura["fondo"]]
        descrizioni = [riga for lettura in letture for riga in lettura.get("descrizione", lettura["fondo"])]
        fascia_set = []
        for lettura in letture:
            coordinate = lettura.get("coordinate")
            # shortcut: le coordinate sono normalizzate sulla foto, da ricalibrare se cambia l’inquadratura.
            in_fascia = None if coordinate is None else {testo for testo, _, y in coordinate if .48 <= y <= .96}
            fascia_set.extend((testo, score) for testo, score in lettura["righe"]
                              if in_fascia is None or testo in in_fascia)
        stampati = dati_stampati(fondo, fascia_set, righe)
        traccia = {
            "Testo OCR": "\n".join(dict.fromkeys(testo for testo, _ in righe)),
            "Dettaglio OCR (JSON)": json.dumps(
                [{k: v for k, v in lettura.items() if k not in ("titoli", "fondo")} for lettura in letture],
                ensure_ascii=False, separators=(",", ":")),
        }
        try:
            return self.abbina(righe, stampati, titoli, fascia_set=fascia_set, descrizioni=descrizioni, fondo=fondo,
                               nomi_foto=self.nomi_foto(letture, minimo=MINIMO_TITOLO_FOTO)) | traccia
        except ValueError as errore:
            stampati["Passcode"] = ""
            raise OCRDaVerificare(str(errore), letture, stampati | traccia) from errore

    def abbina(self, righe, stampati, titoli, *, fascia_set, descrizioni=(), fondo=(), nomi_foto=()):
        codici, passcode, nomi = {}, {}, {}
        codice_stampato = chiave(stampati["Codice set OCR"])
        if codice_stampato in self.stampe:
            codici[codice_stampato] = stampati["Confidenza codice set OCR"]
        if stampati["Passcode OCR"] and (identita := int(stampati["Passcode OCR"])) in self.carte:
            passcode[identita] = stampati["Confidenza passcode OCR"]
        for testo, confidenza in fondo:
            if confidenza >= .80:
                for codice in passcode_ocr(testo):
                    identita = int(codice)
                    if identita in self.carte:
                        passcode[identita] = max(passcode.get(identita, 0), confidenza)
        for testo, confidenza in fascia_set:
            if confidenza < MINIMO_CODICE_SET:
                continue
            stampato = re.sub(r"\s*[-–—]\s*", "-", testo.upper())
            for valore in {chiave(testo), *(chiave(codice) for codice in CODICE_GREZZO.findall(stampato))}:
                if valore in self.stampe:
                    codici[valore] = max(codici.get(valore, 0), confidenza)
        for testo, confidenza in titoli:
            valore = chiave(testo)
            if confidenza >= .85 and len(valore) >= (2 if HANGUL.search(valore) else 3) and valore in self.nomi:
                for identita in self.nomi[valore]:
                    nomi[identita] = max(nomi.get(identita, 0), confidenza)

        fiducia_set = {}
        for codice, score in codici.items():
            for identita, _ in self.stampe[codice]:
                fiducia_set[identita] = max(score, fiducia_set.get(identita, 0))
        candidati = set(fiducia_set) | set(passcode) | set(nomi)
        if nomi_foto:
            # Il titolo dello scatto archiviato esclude le carte intraviste negli altri angoli.
            candidati.intersection_update(nomi_foto)
        carta_dal_testo, fiducia_testo, lingue_testo = self._descrizione_probabile(descrizioni, candidati)
        nome_letto = ("", "")
        if candidati:
            indizi = (fiducia_set, passcode, nomi)
            punteggi = {carta: sum(segnale.get(carta, 0) for segnale in indizi) for carta in candidati}
            identita, _ = statistica_ocr(punteggi.items())
            if identita == "":
                if max(punteggi.values()) - punteggi.get(carta_dal_testo, 0) >= DISTACCO_MINIMO:
                    raise ValueError("Le letture indicano carte diverse con confidenze troppo vicine.")
                identita = carta_dal_testo
            if identita not in nomi and identita not in passcode and identita != carta_dal_testo:
                raise ValueError("Il codice set richiede conferma da titolo, passcode o descrizione.")
            fonte = "OCR + codice set" if identita in fiducia_set else (
                "OCR + passcode" if identita in passcode else "OCR + nome")
            nome_letto = evidenza(titoli, lambda testo: identita in self.nomi.get(chiave(testo), ()))
            confidenza = max(segnale.get(identita, 0) for segnale in indizi)
            if identita == carta_dal_testo:
                fonte += " + descrizione"
                confidenza = max(confidenza, fiducia_testo)
        elif carta_dal_testo != "":
            identita, confidenza = carta_dal_testo, fiducia_testo
            fonte = "OCR + descrizione"
        else:
            raise ValueError("Nessun abbinamento OCR sufficientemente affidabile.")

        nomi_localizzati = {lingua: chiave(carte.get(identita, {}).get("name", ""))
                            for lingua, carte in (("IT", self.italiano), ("EN", self.inglese))}
        lingua_titolo = ""
        if all(nomi_localizzati.values()) and nomi_localizzati["IT"] != nomi_localizzati["EN"]:
            lingua_titolo, _ = statistica_ocr(
                (lingua, score) for testo, score in titoli if score >= .85
                for lingua, nome in nomi_localizzati.items() if nome == chiave(testo))
        nome_coreano = chiave(self.coreano.get(identita, {}).get("name", ""))
        if HANGUL.search(nome_coreano) and any(score >= .85 and chiave(testo) == nome_coreano for testo, score in titoli):
            lingua_titolo = "KR"
        lingua_ocr = lingua_titolo or lingue_testo.get(identita, "") or self._lingua_da_testo_esatto(identita, descrizioni)
        set_letti = [(codice, score) for codice, score in codici.items()
                     if any(candidato == identita and (not lingua_ocr or lingua_della_stampa(stampa) in ("", lingua_ocr))
                            for candidato, stampa in self.stampe[codice])]
        codice_scelto, _ = statistica_ocr(set_letti)
        stampe = [stampa for candidato, stampa in self.stampe.get(codice_scelto, ())
                  if candidato == identita and (not lingua_ocr or lingua_della_stampa(stampa) in ("", lingua_ocr))]
        if not codici:
            disponibili = [stampa for stampa in self.carte[identita].get("card_sets", ())
                           if not lingua_ocr or lingua_della_stampa(stampa) in ("", lingua_ocr)]
            stampe = self._stampa_probabile(disponibili, fascia_set)
            if stampe:
                fonte += " (stampa da caratteri OCR simili)"
        codice_set = univoco(stampe, "set_code")
        codice_letto = evidenza(fascia_set, lambda testo: bool(codice_set) and chiave(testo) == chiave(codice_set))
        if not codice_letto[0]:
            codice_letto = evidenza(fascia_set, lambda testo: bool(codice_set)
                                    and corrisponde_stampa(codice_set, testo), minimo=MINIMO_CODICE_SET)
        if codice_letto[0]:
            prefisso = codice_set.upper().partition("-")[0] + "-"
            if any(codice.startswith(prefisso) and len(codice) == len(codice_set)
                   and not corrisponde_stampa(codice_set, codice)
                   for testo, score in fascia_set
                   if score >= max(MINIMO_CODICE_SET, codice_letto[1] - DISTACCO_MINIMO)
                   for codice in CODICE_OCR.findall(re.sub(r"\s*[-–—]\s*", "-", testo.upper()))):
                stampe, codice_letto = [], ("", "")
        dati_catalogo = self.dati_catalogo(identita, stampe, lingua_ocr=lingua_ocr)
        statistiche = defaultdict(list)
        for testo, score in righe:
            if score >= 0.75:
                for campo, valore in STATS_OCR.findall(testo):
                    statistiche[campo.upper()].append((valore, score))
        atk, fiducia_atk = statistica_ocr(statistiche["ATK"])
        difesa, fiducia_difesa = statistica_ocr(statistiche["DEF"])
        return {
            **stampati, **dati_catalogo,
            "Passcode": dati_catalogo["Passcode"],
            "Fonte riconoscimento": fonte, "Confidenza OCR": round(confidenza, 3),
            "Nome OCR": nome_letto[0], "Confidenza nome OCR": nome_letto[1],
            "Codice set OCR": codice_letto[0] or stampati["Codice set OCR"],
            "Confidenza codice set OCR": codice_letto[1] or stampati["Confidenza codice set OCR"],
            "ATK OCR": atk, "Confidenza ATK OCR": fiducia_atk,
            "DEF OCR": difesa, "Confidenza DEF OCR": fiducia_difesa,
        }

    def carta_localizzata(self, identita, lingua):
        if lingua == "IT":
            return self.italiano.get(identita, self.carte[identita])
        if lingua == "EN":
            return self.inglese.get(identita, self.carte[identita])
        if lingua == "KR":
            return self.coreano.get(identita, self.carte[identita])
        return self.carte[identita]

    def dati_catalogo(self, identita, stampe, *, lingua_ocr=""):
        carta = self.carte[identita]
        codice_set = univoco(stampe, "set_code")
        lingue_stampe = {lingua_della_stampa(stampa) for stampa in stampe} - {""}
        lingua = lingua_ocr or (next(iter(lingue_stampe)) if len(lingue_stampe) == 1 else lingua_stampa(codice_set))
        italiano = self.italiano.get(identita, {})
        inglese = self.inglese.get(identita, {})
        localizzata = self.carta_localizzata(identita, lingua)
        if not lingua and italiano and inglese:
            localizzata = {campo: valore for campo, valore in localizzata.items()
                           if italiano.get(campo) == inglese.get(campo)}
        tipo_rango = carta.get("frameType", "").startswith("xyz")
        immagini = carta.get("card_images") or [{}]
        banlist = carta.get("banlist_info") or {}
        coreano = self.coreano.get(identita, {}) if lingua == "KR" else {}
        testo_it = italiano.get("desc") or coreano.get("desc_it", "")
        nome_it = italiano.get("name") or coreano.get("name_it", "")
        return {
            "Nome carta": localizzata.get("name", ""), "Codice set": codice_set,
            "Passcode": f"{identita:08d}" if identita < 100_000_000 else "",
            "Lingua": lingua, "Rarità": univoco(stampe, "set_rarity"),
            "Set": univoco(stampe, "set_name"), "Tipo": carta.get("type", ""),
            "Sottotipo": carta.get("humanReadableCardType", ""), "Attributo": carta.get("attribute", ""),
            "Razza": carta.get("race", ""), "Archetipo": carta.get("archetype", ""),
            "Livello / rango / link": carta.get("level", carta.get("linkval", "")),
            "ATK": carta.get("atk", ""), "DEF": carta.get("def", ""), "Scala Pendulum": carta.get("scale", ""),
            "Frecce Link": ", ".join(carta.get("linkmarkers", [])), "Testo carta": localizzata.get("desc", ""),
            "ID YGOPRODeck": identita, "Nome catalogo IT": nome_it,
            "Nome catalogo EN": inglese.get("name") or carta.get("name_en", ""),
            "Testo catalogo IT": testo_it, "Testo catalogo EN": inglese.get("desc", ""),
            "Frame": carta.get("frameType", ""), "Tipi stampati": ", ".join(carta.get("typeline", [])),
            "Livello": carta.get("level", "") if not tipo_rango and "linkval" not in carta else "",
            "Rango": carta.get("level", "") if tipo_rango else "", "Valore Link": carta.get("linkval", ""),
            "Testo Pendulum": localizzata.get("pend_desc", ""), "Testo mostro Pendulum": localizzata.get("monster_desc", ""),
            "Codice rarità": univoco(stampe, "set_rarity_code"),
            "Rarità possibili": ", ".join(sorted({s["set_rarity"] for s in stampe if s.get("set_rarity")})),
            "URL YGOPRODeck": carta.get("ygoprodeck_url", ""), "URL immagine catalogo": immagini[0].get("image_url", ""),
            "Banlist TCG (catalogo)": banlist.get("ban_tcg", ""), "Banlist OCG (catalogo)": banlist.get("ban_ocg", ""),
            "Banlist Goat (catalogo)": banlist.get("ban_goat", ""),
        }

    def _lingua_da_testo_esatto(self, identita, righe):
        # shortcut: ricompone al massimo due righe, usare la geometria se servono più frammenti.
        lette = {tuple(parole(testo)) for testo, score in righe if score >= .88} - {()}
        lingue = []
        for lingua, catalogo in (("IT", self.italiano), ("EN", self.inglese), ("KR", self.coreano)):
            carta = catalogo.get(identita, {})
            for campo in ("desc", "pend_desc", "monster_desc"):
                testo = tuple(parole(carta.get(campo) or ""))
                if len(testo) >= 5 and (testo in lette or any(
                        testo[:taglio] in lette and testo[taglio:] in lette for taglio in range(2, len(testo) - 1))):
                    lingue.append(lingua)
                    break
        return lingue[0] if len(lingue) == 1 else ""

    def _descrizione_probabile(self, righe, candidati):
        frammenti = {}
        for testo, confidenza in righe:
            if confidenza < .78:
                continue
            termini = parole(testo)
            for inizio in range(len(termini) - 4):
                frammento = " " + " ".join(termini[inizio:inizio + 5])
                if len(frammento) >= 24:
                    frammenti[frammento] = max(frammenti.get(frammento, 0), confidenza)
        if len(frammenti) < 2:
            return "", "", {}
        ricerca = re.compile("(?:" + "|".join(frammenti) + ")(?= )")
        migliori, lingue = {}, defaultdict(dict)
        for identita in candidati or self.descrizioni:
            testi = self.descrizioni.get(identita, {})
            for testo, lingue_catalogo in testi.items():
                corrispondenze = {m.group() for m in ricerca.finditer(testo)}
                # shortcut: servono due frammenti distinti e disgiunti, da ricalibrare su foto reali.
                if len(corrispondenze) >= 2:
                    fiducie = sorted((frammenti[m] for m in corrispondenze), reverse=True)
                    migliori[identita] = max(migliori.get(identita, (0, 0)), (len(fiducie), fiducie[1]))
                    for lingua in lingue_catalogo:
                        punteggi = lingue[identita]
                        punteggi[lingua] = max(punteggi.get(lingua, 0), len(fiducie))
        identita, _ = statistica_ocr((carta, numero) for carta, (numero, _) in migliori.items())
        lingue_lette = {carta: statistica_ocr(punteggi.items())[0] for carta, punteggi in lingue.items()}
        return identita, migliori.get(identita, (0, ""))[1], lingue_lette

    def _stampa_probabile(self, stampe, righe):
        osservati = [(codice, confidenza) for testo, confidenza in righe if confidenza >= MINIMO_CODICE_SET
                     for codice in CODICE_GREZZO.findall(re.sub(r"\s*[-–—]\s*", "-", testo.upper()))]
        punteggi = {}
        for stampa in stampe:
            codice = stampa["set_code"]
            punteggi[codice] = max((score for testo, score in osservati if corrisponde_stampa(codice, testo)), default=0)
        migliore, _ = statistica_ocr((codice, score) for codice, score in punteggi.items() if score)
        return [stampa for stampa in stampe if stampa["set_code"] == migliore] if migliore else []


def evidenza(righe, corrisponde, minimo=0.70):
    compatibili = [(testo, score) for testo, score in righe if score >= minimo and corrisponde(testo)]
    if not compatibili:
        return "", ""
    testo, score = max(compatibili, key=lambda riga: riga[1])
    return testo, round(score, 3)


def dati_stampati(fondo, fascia, righe=None):
    passcode, fiducia_passcode = statistica_ocr([
        (codice, score) for testo, score in fondo if score >= .73 for codice in passcode_ocr(testo)
    ])
    codici = [(codice, score) for testo, score in fascia if score >= MINIMO_CODICE_SET
              for codice in CODICE_OCR.findall(re.sub(r"\s*[-–—]\s*", "-", testo.upper()))]
    codice_set, fiducia_set = statistica_ocr(codici)
    if righe is None:
        righe = fondo + fascia
    edizione_letta, fiducia_edizione = evidenza(
        righe, lambda testo: PRIME_EDIZIONI.search(re.sub(r"^[0-9]{8}", "", chiave(testo))), minimo=.73,
    )
    if edizione_letta:
        edizione = "Prima edizione"
    else:
        edizione_letta, fiducia_edizione = evidenza(righe, edizione_limitata, minimo=.73)
        edizione = "Edizione limitata" if edizione_letta else ""
    return {"Passcode": passcode, "Passcode OCR": passcode, "Confidenza passcode OCR": fiducia_passcode,
            "Codice set OCR": codice_set, "Confidenza codice set OCR": fiducia_set,
            "Edizione": edizione, "Edizione OCR": edizione_letta, "Confidenza edizione OCR": fiducia_edizione}


def statistica_ocr(letture):
    migliori = {}
    for valore, score in letture:
        migliori[valore] = max(migliori.get(valore, 0), score)
    if not migliori:
        return "", ""
    graduatoria = sorted(migliori, key=migliori.get, reverse=True)
    valore = graduatoria[0]
    score = migliori[valore]
    if len(graduatoria) > 1 and score - migliori[graduatoria[1]] < DISTACCO_MINIMO:
        return "", ""
    return valore, round(score, 3)


def corrisponde_stampa(codice, testo):
    prefisso, separatore, atteso = codice.upper().partition("-")
    letto_prefisso, _, letto = testo.strip().upper().partition("-")
    return (bool(separatore) and prefisso.translate(CARATTERI_SIMILI) == letto_prefisso.translate(CARATTERI_SIMILI)
            and len(atteso) == len(letto)
            and all(a == b or (a.isdigit() or b.isdigit()) and a.translate(CARATTERI_SIMILI) == b.translate(CARATTERI_SIMILI)
                    or (a in "IT" and b in "IT1L")
                    for a, b in zip(atteso, letto)))


def univoco(stampe, campo):
    valori = {stampa[campo] for stampa in stampe if stampa.get(campo)}
    return valori.pop() if len(valori) == 1 else ""


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("foto", type=Path, nargs="+")
    parser.add_argument("--catalogo", type=Path, action="append")
    parser.add_argument("--angolo", type=int, choices=(40, 60, 80), default=60)
    args = parser.parse_args()
    riconoscitore = Riconoscitore(args.catalogo or cataloghi_predefiniti())
    for foto in args.foto:
        try:
            with Image.open(foto) as immagine:
                lettura = riconoscitore.leggi_fotogramma(immagine.convert("RGB"), args.angolo)
                dati = riconoscitore.riconosci([lettura])
            print(foto.name, json.dumps(dati, ensure_ascii=True))
        except ValueError as errore:
            print(foto.name, errore)
