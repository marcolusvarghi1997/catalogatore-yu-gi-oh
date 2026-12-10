"""Controlli sulla foto Android archiviata a 60°."""

import cv2
import numpy as np
from PIL import Image

from .area import area_pixel
from .ocr import STATS_OCR, chiave, passcode_ocr
from .orientamento import ruota_foto


def estremita_corte(rgb, grigio, hsv, rettangolo, proporzione):
    x, y, w, h = rettangolo
    # Il bordo corto della carta può essere seguito dalla piattaforma o da un'altra carta.
    interno = slice(x + w // 8, x + w - w // 8)
    colori = rgb[:, interno]
    salto = (cv2.absdiff(colori[4:], colori[:-4]).max(axis=2) > 28).mean(axis=1)
    tono, saturazione, _ = cv2.split(hsv[:, interno])
    riferimenti = ((tono < 32) | (tono > 175)) & (saturazione > 185)
    verticale = cv2.absdiff(rgb[:, 4:], rgb[:, :-4]).max(axis=2) > 24
    sinistra = slice(max(0, x - 14), x + 12)
    destra = slice(max(0, x + w - 15), x + w + 12)
    larghezza = w * proporzione
    altezza = grigio.shape[0]
    piattaforme, sovrapposte = [], []
    for inizio, fine, linee, luci, caldi, lati in (
            (altezza - y - h, altezza - y, salto[::-1], grigio[::-1, interno], riferimenti[::-1], verticale[::-1]),
            (y, y + h, salto, grigio[:, interno], riferimenti, verticale)):
        salti = [riga for riga in np.flatnonzero(linee >= .72)
                 if inizio + 1.33 * larghezza <= riga + 2 <= inizio + 1.65 * larghezza]
        fasce = [slice(riga + 6, riga + 18) for riga in salti
                 if inizio + 1.38 * larghezza <= riga + 2 and riga + 18 <= fine]
        hardware = bool(fasce and (caldi[-8:].mean() >= .23 or any(caldi[fascia].mean() >= .18 for fascia in fasce)))
        # Se il ritaglio lascia solo poche righe di guida, il colore compare a ridosso del bordo.
        hardware |= (fine >= altezza - 6 and any(riga >= altezza - 28 for riga in salti)
                     and caldi[-24:-16].mean() < .08 and caldi[-8:].mean(axis=1).max() >= .16)
        if h < 1.58 * larghezza:
            fasce = [slice(riga + 6, riga + 18) for riga in salti if riga + 24 <= fine]
        sovrapposta = (not hardware and fine >= altezza - 12 and h >= 1.46 * larghezza and any(
            (luci[fascia] > 75).mean(axis=1).min() >= .79
            and lati[fascia, sinistra].mean(axis=0).max(initial=0) >= .75
            and lati[fascia, destra].mean(axis=0).max(initial=0) >= .75 for fascia in fasce
        ))
        piattaforme.append(hardware)
        sovrapposte.append(sovrapposta)
    return piattaforme, sovrapposte


def seconda_carta_separata(contorni, colore, rettangolo):
    x, y, w, h = rettangolo
    for contorno in contorni:
        sx, sy, sw, sh = cv2.boundingRect(contorno)
        sovrapposizione_x = min(x + w, sx + sw) - max(x, sx)
        sovrapposizione_y = min(y + h, sy + sh) - max(y, sy)
        di_lato = sovrapposizione_x <= 2 and sovrapposizione_y >= .55 * h and sw >= .07 * w
        di_fronte = sovrapposizione_y <= 2 and sovrapposizione_x >= .55 * w and sh >= .07 * h
        if ((di_lato or di_fronte) and cv2.contourArea(contorno) >= .65 * sw * sh
                and colore[sy:sy + sh, sx:sx + sw].mean() >= .55):
            return True
    return False


def inquadratura(rgb, grigio, hsv, proporzione):
    altezza, larghezza = grigio.shape
    tono, saturazione, _ = cv2.split(hsv)
    piattaforma = ((tono < 15) | (tono > 168) | ((tono > 98) & (tono < 122))) & (saturazione > 185)
    visibile = (grigio > 106) & ~piattaforma
    area = visibile.astype(np.uint8)
    area = cv2.morphologyEx(area, cv2.MORPH_CLOSE, np.ones((7, 5), np.uint8))
    area = cv2.morphologyEx(area, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    contorni, _ = cv2.findContours(area, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    plausibili = [c for c in contorni if cv2.contourArea(c) >= larghezza * altezza * .055]
    if not plausibili:
        return None, []

    carta = max(plausibili, key=cv2.contourArea)
    x, y, w, h = cv2.boundingRect(carta)
    rettangolo = cv2.minAreaRect(carta)
    _, (lato, altro_lato), angolo = rettangolo
    silhouette = cv2.drawContours(np.zeros_like(area), [carta], -1, 1, cv2.FILLED)
    righe = silhouette[:, x + w // 7:x + w - w // 7].mean(axis=1)
    colonne = silhouette[y + h // 5:y + h - h // 5, :].mean(axis=0)
    yy = np.flatnonzero(righe >= .78)
    xx = np.flatnonzero(colonne >= .72)
    if len(yy) >= .64 * h and len(xx) >= .65 * w:
        x, y = int(xx[0]), int(yy[0])
        w, h = int(xx[-1]) + 1 - x, int(yy[-1]) + 1 - y

    problemi = []
    # shortcut: la carta laterale lascia una fascia colorata separata da un tratto scuro sul montaggio fisso.
    centro = np.s_[65:250, :]
    colore = (saturazione > 45) & (grigio > 75) & ~piattaforma
    lato_occupato = []
    for banda, luce in ((colore[centro], grigio[centro]), (colore[centro][:, ::-1], grigio[centro][:, ::-1])):
        lato_occupato.append(banda[:, :8].mean() > .65 and (luce[:, :12] > 95).mean() >= .50
                             and (luce[:, 12:55] < 82).mean(axis=0).max() > .62)
    # La carta oltre la guida può occupare solo una fascia stretta del margine.
    righe_carta = slice(y + h // 10, y + h - h // 10)
    bordo_visibile = (grigio > 65) & ((saturazione > 36) | (grigio > 120)) & ~piattaforma
    for i, margine, luce, fascia in (
            (0, x, grigio[righe_carta], bordo_visibile[righe_carta, :12]),
            (1, larghezza - x - w, grigio[righe_carta, ::-1], bordo_visibile[righe_carta, -12:])):
        if (14 <= margine <= 49 and fascia.mean() >= .47 and (fascia.mean(axis=1) > .40).mean() >= .53
                and (luce[:, :12] > 95).mean() >= .48):
            separazione = (luce[:, 12:margine + 7] < 79).mean(axis=0).max(initial=0)
            lato_occupato[i] |= separazione >= .70
    rettangolo_carta = (x, y, w, h)
    piattaforme, sovrapposte = estremita_corte(rgb, grigio, hsv, rettangolo_carta, proporzione)
    if any(lato_occupato) or any(sovrapposte):
        problemi.append("seconda carta visibile")
    elif seconda_carta_separata(contorni, colore, rettangolo_carta):
        # Se manca parte del contorno principale, la fascia può appartenere alla stessa carta.
        problemi.append("inquadratura da verificare" if h < 1.28 * w * proporzione else "seconda carta visibile")
    bordi_orizzontali = (visibile[:3, x:x + w], visibile[-3:, x:x + w])
    bordi_verticali = (visibile[y:y + h, :3], visibile[y:y + h, -3:])
    taglio_orizzontale = any(vicino and not riferimenti and not seconda and bordo.mean() > .57
                            for vicino, riferimenti, seconda, bordo in zip(
                                (y <= 3, y + h >= altezza - 3), piattaforme, sovrapposte, bordi_orizzontali))
    taglio_verticale = any(vicino and not occupato and bordo.mean() > .46 for vicino, occupato, bordo in
                          zip((x <= 3, x + w >= larghezza - 3), lato_occupato, bordi_verticali))
    if taglio_orizzontale or taglio_verticale:
        problemi.append("carta tagliata dal bordo")
    if min(angolo % 90, 90 - angolo % 90) > 10 and cv2.contourArea(carta) > .70 * lato * altro_lato:
        problemi.append("carta molto inclinata nel fotogramma")

    return rettangolo_carta, problemi


def luce_e_nitidezza(immagine, rettangolo, ha_titolo):
    x, y, w, h = rettangolo
    carta = immagine[y:y + h, x:x + w]
    carta = cv2.resize(carta, (160, 224), interpolation=cv2.INTER_AREA)
    carta = carta[7:-7, 8:-8]
    luce = cv2.cvtColor(carta, cv2.COLOR_RGB2GRAY)
    bianco = carta.min(axis=2) >= 239
    _, _, macchie, _ = cv2.connectedComponentsWithStats(bianco.astype(np.uint8))
    titolo = luce[4:30, 4:105]
    problemi = []
    if bianco.mean() >= .09 and macchie[1:, cv2.CC_STAT_AREA].max(initial=0) >= .055 * bianco.size:
        problemi.append("forte riflesso o sovraesposizione")
    if np.percentile(luce, 85) < 70:
        problemi.append("foto troppo scura")
    if not ha_titolo:
        dettaglio = cv2.absdiff(titolo, cv2.GaussianBlur(titolo, (5, 5), 0))
        contrasto_basso = titolo.mean() > 175 and np.percentile(dettaglio, 90) < 19
        if contrasto_basso or bianco[4:30, 4:105].mean() > .20 or np.percentile(titolo, 90) < 65:
            problemi.append("titolo poco leggibile")
    nitidezza = cv2.Laplacian(luce[24:-18, 12:-12], cv2.CV_32F).var()
    if nitidezza < 90 and bianco.mean() < .09:
        problemi.append("foto sfocata")
    return problemi


def testo_capovolto(lettura, rotazione):
    gradi = lettura.get("rotazione")
    if gradi is None or (gradi - (rotazione or 0)) % 180:
        return False
    inverti = gradi != (rotazione or 0)
    fiducia = dict(lettura.get("righe", ()))
    piede = {True: set(), False: set()}
    righe_lunghe = {True: 0, False: 0}
    for testo, _, y in lettura.get("coordinate", ()):
        if fiducia.get(testo, 0) < .82 or .37 <= y <= .63:
            continue
        in_alto = (y < .5) != inverti
        if passcode_ocr(testo):
            piede[in_alto].add("passcode")
        if "KAZUKITAKAHASHI" in chiave(testo) or len(testo) <= 30 and len(STATS_OCR.findall(testo)) == 2:
            piede[in_alto].add("piè di carta")
        righe_lunghe[in_alto] += len(testo) >= 30
    return bool(piede[True] and not piede[False] and (
        len(piede[True]) == 2 or righe_lunghe[True] >= max(3, 2 * righe_lunghe[False])))


def titoli_fotogramma(lettura):
    if "titoli" in lettura:
        return lettura["titoli"]
    fiducia = dict(lettura.get("righe", ()))
    return [(testo, fiducia.get(testo, 0)) for testo, _, y in lettura.get("coordinate", ()) if y < .42]


def piu_piedi_di_carta(lettura):
    fiducia = dict(lettura.get("righe", ()))
    codici, copyright = [], []
    for testo, x, y in lettura.get("coordinate", ()):
        if y < .60 or fiducia.get(testo, 0) < .77:
            continue
        if x < .48:
            codici.extend((codice, y) for codice in passcode_ocr(testo))
        stampato = chiave(testo)
        if x >= .48 and ("KAZUKITAKAHASHI" in stampato or "STUDIODICE" in stampato):
            copyright.append(y)

    # Una singola carta ha una sola riga in fondo, anche se l’OCR la spezza in più riquadri.
    return (any(a != b and abs(ya - yb) >= .02 for a, ya in codici for b, yb in codici)
            or bool(copyright and max(copyright) - min(copyright) >= .03))


PIU_CARTE = "più carte leggibili nello stesso scatto"
TITOLO_DISCORDE = "titolo diverso da quello letto negli altri scatti"


def analizza_foto_60(foto, letture, area_60, rotazione, nomi, titoli_attesi):
    principali = [r for r in letture if r["angolo"] == 60]
    attesi = {chiave(testo) for testo in titoli_attesi if testo}
    fascia = [(chiave(testo), score) for lettura in principali for testo, score in titoli_fotogramma(lettura)
              if score >= .84 and chiave(testo)]
    nomi_letti = {testo for testo, score in fascia if score >= .93 and testo in nomi}
    interi = {testo for testo in nomi_letti if not any(testo != altro and testo in altro for altro in nomi_letti)}
    titolo_atteso = any(testo in attesi and (testo not in nomi_letti or testo in interi) for testo, _ in fascia)
    ha_titolo = titolo_atteso or any(score >= .94 and testo in nomi for testo, score in fascia)
    confermato_altrove = any(score >= .95 and chiave(testo) in attesi
                             for lettura in letture if lettura["angolo"] != 60
                             for testo, score in titoli_fotogramma(lettura))
    if area_60 is not None:
        foto = foto.crop(area_pixel(area_60, foto.size))
    problemi = []
    retro = any(lettura.get("retro") for lettura in principali)
    if retro:
        problemi.append("si vede il retro della carta")
    orientamenti = [r["rotazione"] for r in principali if r.get("orientamento_ocr")
                    and r.get("rotazione") is not None]
    capovolta = (ha_titolo and orientamenti and all((gradi - (rotazione or 0)) % 360 == 180
                                                   for gradi in orientamenti)
                 or any(testo_capovolto(lettura, rotazione) for lettura in principali))
    if capovolta:
        problemi.append("carta a testa in giù")
    identita = [set(nomi[testo]) for testo in interi]
    due_titoli = len(identita) > 1 and not set.intersection(*identita)
    if due_titoli or any(piu_piedi_di_carta(lettura) for lettura in principali):
        problemi.append(PIU_CARTE)
    elif principali and not retro and not titolo_atteso and confermato_altrove:
        identita_attese = set().union(*(nomi.get(testo, ()) for testo in attesi)) if interi else set()
        if identita_attese and any(identita_attese.isdisjoint(nomi[testo])
                                   and not any(testo in atteso for atteso in attesi) for testo in interi):
            problemi.append(TITOLO_DISCORDE)
    foto = ruota_foto(foto, rotazione)
    if foto.width > foto.height:
        problemi.append("carta rimasta di lato")
        foto = ruota_foto(foto, 90)
    rgb = np.asarray(foto.resize((240, 320), Image.Resampling.BOX))
    grigio = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    proporzione = (foto.width / foto.height) / (rgb.shape[1] / rgb.shape[0])
    rettangolo, posizione = inquadratura(rgb, grigio, cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV), proporzione)
    problemi.extend(posizione)
    if rettangolo is None:
        problemi.append("carta non visibile o inquadratura molto scura")
    else:
        problemi.extend(luce_e_nitidezza(rgb, rettangolo, ha_titolo or retro))
    return problemi
