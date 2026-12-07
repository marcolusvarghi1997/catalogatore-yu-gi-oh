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
        fasce = [slice(riga + 6, riga + 18) for riga in np.flatnonzero(linee >= .72)
                 if inizio + 1.38 * larghezza <= riga + 2 <= inizio + 1.65 * larghezza and riga + 18 <= fine]
        hardware = bool(fasce and (caldi[-8:].mean() >= .23 or any(caldi[fascia].mean() >= .18 for fascia in fasce)))
        sovrapposta = (not hardware and fine >= altezza - 12 and h >= 1.58 * larghezza and any(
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
        lato_occupato.append(banda[:, :8].mean() > .65 and (luce[:, 12:55] < 82).mean(axis=0).max() > .62)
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


def analizza_foto_60(foto, letture, area_60, rotazione, nomi, titoli_attesi):
    lettura = next((r for r in reversed(letture) if r["angolo"] == 60), {})
    attesi = {chiave(testo) for testo in titoli_attesi if testo}
    fascia = [(testo, score) for testo, score in lettura.get("titoli", ()) if score >= .84]
    ha_titolo = any(chiave(testo) in attesi or (score >= .94 and chiave(testo) in nomi) for testo, score in fascia)
    if area_60 is not None:
        foto = foto.crop(area_pixel(area_60, foto.size))
    problemi = []
    if lettura.get("retro"):
        problemi.append("si vede il retro della carta")
    titolo_in_basso = (ha_titolo and lettura.get("orientamento_ocr")
                       and (lettura["rotazione"] - (rotazione or 0)) % 360 == 180)
    if titolo_in_basso or testo_capovolto(lettura, rotazione):
        problemi.append("carta a testa in giù")
    identita = [set(nomi[chiave(testo)]) for testo, score in fascia if score >= .93 and chiave(testo) in nomi]
    if len(identita) > 1 and not set.intersection(*identita):
        problemi.append("più carte leggibili nello stesso scatto")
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
        problemi.extend(luce_e_nitidezza(rgb, rettangolo, ha_titolo or lettura.get("retro")))
    return problemi
