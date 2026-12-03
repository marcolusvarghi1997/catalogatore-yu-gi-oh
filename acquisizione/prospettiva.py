"""Isola il contorno della carta e corregge la prospettiva dai quattro angoli."""

import cv2
import numpy as np
from PIL import Image


LARGHEZZA, ALTEZZA = 590, 860


def ritaglia_carta(immagine, calibrata, bordo=None):
    carta = raddrizza(np.asarray(immagine), calibrata=calibrata, nativa=True, bordo=bordo)
    return Image.fromarray(carta) if carta is not None else None


def raddrizza(frame, *, calibrata=False, nativa=False, bordo=None):
    altezza, larghezza = frame.shape[:2]
    scala = min(1.0, 640 / max(altezza, larghezza))
    ridotta = cv2.resize(frame, None, fx=scala, fy=scala, interpolation=cv2.INTER_AREA)
    h, w = ridotta.shape[:2]
    if min(h, w) < 50:
        return None

    grigio = cv2.cvtColor(ridotta, cv2.COLOR_RGB2GRAY if nativa else cv2.COLOR_BGR2GRAY)
    contrasto = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(grigio)
    saturazione = cv2.cvtColor(ridotta, cv2.COLOR_RGB2HSV if nativa else cv2.COLOR_BGR2HSV)[:, :, 1]
    soglie = (25, 75) if bordo is not None else (30, 95)
    bordi = cv2.bitwise_or(*(cv2.Canny(cv2.GaussianBlur(canale, (5, 5), 0), *soglie)
                              for canale in (contrasto, saturazione)))

    angoli = bordi_con_riferimento(bordi, bordo * scala) if calibrata and bordo is not None else None
    guidata = angoli is not None
    if angoli is None and (calibrata or w >= h * 1.4):
        contorno = segmenta_carta(ridotta, calibrata)
        limite = .96 if calibrata else .62
        if contorno is not None and .15 * w * h < cv2.contourArea(contorno) < limite * w * h:
            angoli = interseca_lati(contorno)
            if angoli is None:
                angoli = approssima_quadrilatero(cv2.convexHull(contorno), .055)
    if angoli is None:
        chiusi = cv2.morphologyEx(bordi, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        contorni, _ = cv2.findContours(chiusi, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        margine = .008 if calibrata else .035
        limite = .97 if calibrata else .86
        for contorno in sorted(contorni, key=cv2.contourArea, reverse=True):
            if not .14 * w * h < cv2.contourArea(contorno) < limite * w * h:
                continue
            candidato = approssima_quadrilatero(contorno, .025)
            if (candidato is not None and np.all(candidato >= (w * margine, h * margine))
                    and np.all(candidato <= (w * (1 - margine), h * (1 - margine)))
                    and cv2.pointPolygonTest(candidato, (w / 2, h / 2), False) >= 0):
                angoli = candidato
                break
    if angoli is None:
        return None

    # Il primo vertice resta in alto a sinistra nella foto quando l’OCR decide l’orientamento.
    if cv2.contourArea(angoli, oriented=True) < 0:
        angoli = angoli[::-1]
    angoli = np.roll(angoli, -int(np.argmin(angoli.sum(axis=1))), axis=0)
    lati = np.linalg.norm(np.roll(angoli, -1, axis=0) - angoli, axis=1)
    if min(lati) < 30 or not 1.05 < max(lati[::2].mean(), lati[1::2].mean()) / min(
            lati[::2].mean(), lati[1::2].mean()) < 2.8:
        return None
    if not nativa and lati[0] > lati[1]:
        angoli = np.roll(angoli, -1, axis=0)
    bordi_tenui = cv2.Canny(cv2.GaussianBlur(contrasto, (5, 5), 0), 12, 38)
    if guidata:
        angoli = proteggi_bordo(angoli, cv2.bitwise_or(bordi, bordi_tenui), min(lati), solo_destra=True)
    else:
        angoli = proteggi_bordo(angoli, cv2.bitwise_or(bordi, bordi_tenui), min(lati))
        if bordo is not None:
            rilevato = applica_riferimento(angoli, bordo * scala)
            if rilevato is not None:
                angoli = rilevato
    larghezza, altezza = LARGHEZZA, ALTEZZA
    if nativa:
        dimensioni = np.linalg.norm(np.roll(angoli, -1, axis=0) - angoli, axis=1)
        orizzontale, verticale = max(dimensioni[::2]) / scala, max(dimensioni[1::2]) / scala
        if orizzontale > verticale:
            larghezza, altezza = ALTEZZA, LARGHEZZA
        fattore = max(orizzontale / larghezza, verticale / altezza)
        larghezza, altezza = round(larghezza * fattore), round(altezza * fattore)
    rettangolo = np.float32(((0, 0), (larghezza - 1, 0), (larghezza - 1, altezza - 1), (0, altezza - 1)))
    matrice = cv2.getPerspectiveTransform(angoli / scala, rettangolo)
    return cv2.warpPerspective(frame, matrice, (larghezza, altezza), borderMode=cv2.BORDER_REPLICATE)


def segmenta_carta(frame, calibrata):
    h, w = frame.shape[:2]
    maschera = np.full((h, w), cv2.GC_BGD, np.uint8)
    if calibrata:
        maschera[max(1, int(.018 * h)):int(.982 * h), max(1, int(.018 * w)):int(.982 * w)] = cv2.GC_PR_BGD
        maschera[int(.13 * h):int(.87 * h), int(.13 * w):int(.87 * w)] = cv2.GC_PR_FGD
        maschera[int(.33 * h):int(.67 * h), int(.33 * w):int(.67 * w)] = cv2.GC_FGD
    else:
        # shortcut: questi semi seguono l'inquadratura di fabbrica fino alla calibrazione manuale.
        maschera[int(.16 * h):int(.94 * h), int(.215 * w):int(.82 * w)] = cv2.GC_PR_BGD
        maschera[int(.27 * h):int(.81 * h), int(.27 * w):int(.70 * w)] = cv2.GC_PR_FGD
        maschera[int(.38 * h):int(.70 * h), int(.33 * w):int(.64 * w)] = cv2.GC_FGD
    cv2.grabCut(frame, maschera, None, np.zeros((1, 65)), np.zeros((1, 65)), 3, cv2.GC_INIT_WITH_MASK)
    chiusa = cv2.morphologyEx(maschera & 1, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    pulita = cv2.morphologyEx(chiusa, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    contorni, _ = cv2.findContours(pulita, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    return max(contorni, key=cv2.contourArea, default=None)


def approssima_quadrilatero(contorno, limite):
    perimetro = cv2.arcLength(contorno, True)
    for epsilon in np.arange(.01, limite + .001, .005):
        approssimato = cv2.approxPolyDP(contorno, perimetro * epsilon, True)
        if len(approssimato) == 4 and cv2.isContourConvex(approssimato):
            return approssimato[:, 0].astype(np.float32)
    return None


def interseca_lati(contorno):
    riquadro = cv2.boxPoints(cv2.minAreaRect(contorno))
    punti = contorno[:, 0]
    vettori = np.roll(riquadro, -1, axis=0) - riquadro
    lunghezze = np.linalg.norm(vettori, axis=1)
    assi = vettori / lunghezze[:, None]
    relativi = punti[None, :, :] - riquadro[:, None, :]
    normali = assi[:, ::-1] * (-1, 1)
    distanze = np.abs(np.sum(relativi * normali[:, None, :], axis=2))
    posizione = np.sum(relativi * assi[:, None, :], axis=2)
    lato_vicino = distanze.argmin(axis=0)
    rette = []
    for i, lunghezza in enumerate(lunghezze):
        validi = (lato_vicino == i) & (posizione[i] > .12 * lunghezza) & (posizione[i] < .88 * lunghezza)
        if validi.sum() < .42 * lunghezza:
            return None
        vx, vy, x, y = cv2.fitLine(punti[validi], cv2.DIST_WELSCH, 0, .01, .01).ravel()
        if abs(np.dot((vx, vy), assi[i])) < .985:
            return None
        rette.append((vy, -vx, vx * y - vy * x))
    angoli = da_rette(rette)
    return angoli if angoli is not None and cv2.isContourConvex(angoli) else None


def proteggi_bordo(angoli, bordi, lato_corto, *, solo_destra=False):
    supporto = cv2.dilate(bordi, np.ones((7, 7) if solo_destra else (3, 3), np.uint8))
    h, w = bordi.shape
    rette = []
    frazioni = np.linspace(.14, .86, 90)
    margine = lato_corto * .012
    spostamenti = np.arange(0, lato_corto * (.12 if solo_destra else .085), 1)
    for indice, (a, b) in enumerate(zip(angoli, np.roll(angoli, -1, axis=0))):
        lato = b - a
        normale = lato[::-1] * (1, -1) / np.linalg.norm(lato)
        if solo_destra and indice != 1:
            rette.append((*normale, -np.dot(normale, a)))
            continue
        tracce = a + frazioni[:, None] * lato + spostamenti[:, None, None] * normale
        x, y = tracce.round().astype(int).transpose(2, 0, 1)
        copertura = (supporto[y.clip(0, h - 1), x.clip(0, w - 1)] > 0).mean(axis=1)
        continui = np.flatnonzero(copertura >= max(.68, .87 * copertura.max()))
        distanza = margine + (spostamenti[continui[-1]] if continui.size else 0)
        rette.append((*normale, -np.dot(normale, a) - distanza))
    nuovi = da_rette(rette)
    return angoli if nuovi is None else nuovi


def da_rette(rette):
    vertici = np.cross(np.roll(rette, 1, axis=0), rette)
    if np.any(np.abs(vertici[:, 2]) < .25):
        return None
    return (vertici[:, :2] / vertici[:, 2:]).astype(np.float32)


def applica_riferimento(angoli, bordo):
    punti = np.column_stack((angoli, np.ones(4)))
    rette = np.cross(punti, np.roll(punti, -1, axis=0))
    rette[-1] = np.cross(*np.column_stack((bordo, np.ones(2))))
    rette /= np.linalg.norm(rette[:, :2], axis=1)[:, None]
    nuovi = da_rette(rette)
    if (nuovi is not None and cv2.isContourConvex(nuovi) and cv2.contourArea(nuovi, oriented=True) > 0
            and max(np.linalg.norm(nuovi[[0, 3]] - angoli[[0, 3]], axis=1)) < .20 * np.linalg.norm(angoli[1] - angoli[0])):
        return nuovi
    return None


def bordi_con_riferimento(bordi, riferimento):
    # shortcut: i tre lati cadono vicino ai bordi dell’area calibrata della piattaforma fissa.
    h, w = bordi.shape
    segmenti = cv2.HoughLinesP(bordi, 1, np.pi / 180, 50, minLineLength=round(h * .24), maxLineGap=20)
    if segmenti is None:
        return None
    rette = {}
    for x, y, u, v in segmenti[:, 0]:
        dx, dy = abs(u - x), abs(v - y)
        mx, my = (x + u) / (2 * w), (y + v) / (2 * h)
        if dx > .58 * w and dy < dx * .14 and .025 < my < .19:
            lato, qualita = 0, dx
        elif dy > .55 * h and dx < dy * .14 and .88 < mx < .985:
            lato, qualita = 1, dy - (1 - mx) * h * 2
        elif dx > .45 * w and dy < dx * .14 and .91 < my < .975:
            lato, qualita = 2, dx - (1 - my) * w
        else:
            continue
        if lato not in rette or qualita > rette[lato][0]:
            rette[lato] = (qualita, np.cross((x, y, 1), (u, v, 1)))
    if len(rette) != 3:
        return None
    equazioni = np.array([rette[i][1] for i in range(3)] + [np.cross(*np.column_stack((riferimento, np.ones(2))))])
    angoli = da_rette(equazioni / np.linalg.norm(equazioni[:, :2], axis=1)[:, None])
    if (angoli is not None and cv2.contourArea(angoli, oriented=True) > .45 * w * h
            and cv2.isContourConvex(angoli) and np.all(angoli >= 0) and np.all(angoli < (w, h))):
        return angoli
    return None
