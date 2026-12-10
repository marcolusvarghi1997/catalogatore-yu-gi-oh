"""Riconosce una carta dagli scatti già acquisiti."""

from statistics import multimode

from catalogo.schema import campi_mancanti, da_verificare

from .area import area_pixel
from .fotocamera_android import FOTO_60_FLASH
from .ocr import MINIMO_TITOLO_FOTO, OCRDaVerificare, chiave
from .orientamento import rotazione_riferimenti, ruota_foto
from .retro import is_retro_tcg


def rotazione_condivisa(letture, fotogrammi=None, area_60=None):
    verticale = None
    if fotogrammi is not None:
        principale = fotogrammi[60]
        larghezza, altezza = principale.size
        if area_60 is not None:
            x, y, destra, basso = area_pixel(area_60, principale.size)
            larghezza, altezza = destra - x, basso - y
        verticale = larghezza <= altezza
    riferimento_60 = next((r["rotazione_riferimenti"] for r in letture
                           if r["angolo"] == 60 and r.get("rotazione_riferimenti") is not None), None)
    ocr, piattaforma = {}, {}
    for lettura in letture:
        rotazione = lettura.get("rotazione")
        if rotazione is None:
            continue
        angolo = lettura["angolo"]
        riferimento = lettura.get("rotazione_riferimenti")
        if riferimento is not None and riferimento_60 is not None:
            rotazione = (rotazione - riferimento + riferimento_60) % 360
        elif fotogrammi is not None and angolo != 60:
            foto = fotogrammi[angolo]
            # shortcut: senza entrambi i riferimenti, gli scatti dello stesso formato condividono il montaggio fisso.
            if (foto.width > foto.height) != (principale.width > principale.height):
                continue
        if verticale is not None and (rotazione % 180 == 0) != verticale:
            continue
        voti = ocr if lettura.get("orientamento_ocr", True) else piattaforma
        voti.setdefault(angolo, rotazione)

    if 60 in ocr:
        return ocr[60]
    for voti in (ocr, piattaforma):
        migliori = multimode(voti.values())
        if len(migliori) == 1:
            return migliori[0]
        if voti.get(60) in migliori:
            return voti[60]
    return None if verticale is None else 0 if verticale else 90


def riconosci_carta(riconoscitore, fotogrammi, area_60):
    rotazioni = {angolo: rotazione_riferimenti(foto) for angolo, foto in fotogrammi.items()}
    foto_ocr = {angolo: ruota_foto(foto.crop(area_pixel(area_60, foto.size))
                                  if angolo in (60, FOTO_60_FLASH) and area_60 is not None else foto, rotazioni[angolo])
                for angolo, foto in fotogrammi.items()}

    retro_60 = 60 in foto_ocr and is_retro_tcg(foto_ocr[60])
    if retro_60 or sum(is_retro_tcg(foto) for angolo, foto in foto_ocr.items() if angolo != 60) >= 2:
        riferimenti = [{"angolo": angolo, "rotazione": rotazione, "rotazione_riferimenti": rotazione,
                        "orientamento_ocr": False, "retro": angolo == 60 and retro_60}
                       for angolo, rotazione in rotazioni.items() if rotazione is not None or (angolo == 60 and retro_60)]
        return {"Esito riconoscimento": "Carta capovolta",
                "Fonte riconoscimento": "Riconoscimento visivo del retro"}, riferimenti, "", True

    letture = []
    for angolo, foto in foto_ocr.items():
        rotazione = rotazioni[angolo]
        if rotazione is None:
            lettura = riconoscitore.leggi_fotogramma(foto, angolo)
        else:
            lettura = riconoscitore.leggi_fotogramma(foto, angolo, orientata=True)
            lettura["rotazione"] = (rotazione + (lettura.get("rotazione") or 0)) % 360
            lettura["rotazione_riferimenti"] = rotazione
        if angolo in (60, FOTO_60_FLASH) and area_60 is not None:
            lettura = dict(lettura, zona="ritaglio fisso")
        letture.append(lettura)

    def abbina():
        try:
            return riconoscitore.riconosci(letture.copy()), ""
        except OCRDaVerificare as errore:
            return errore.dati, str(errore)

    dati, motivo_ocr = abbina()
    if da_verificare(dati):
        preferita = next((lettura for lettura in letture if lettura["angolo"] == 60), None)
        if preferita is not None:
            originale = fotogrammi[60]
            if area_60 is not None:
                originale = originale.crop(area_pixel(area_60, originale.size))
            rilettura = riconoscitore.rileggi_fotogramma(originale, 60, preferita.get("rotazione"))
            if rotazioni[60] is not None:
                rilettura["rotazione_riferimenti"] = rotazioni[60]
            letture.append(rilettura)
            riletti, nuovo_motivo = abbina()
            titolo = chiave(riletti.get("Nome OCR", ""))
            confermato_dalla_foto = titolo and any(score >= MINIMO_TITOLO_FOTO and chiave(testo) == titolo
                                                  for testo, score in rilettura.get("titoli", ()))
            if confermato_dalla_foto or len(campi_mancanti(riletti)) < len(campi_mancanti(dati)):
                dati, motivo_ocr = riletti, nuovo_motivo
            else:
                dati = dati | {campo: riletti[campo] for campo in (
                    "Testo OCR", "Dettaglio OCR (JSON)", "Edizione", "Edizione OCR", "Confidenza edizione OCR",
                ) if campo in riletti}

    if da_verificare(dati):
        dettagli = [f"Campi mancanti · {', '.join(campi_mancanti(dati))}"]
        if motivo_ocr:
            dettagli.append(motivo_ocr)
        elif dati.get("Nome carta") and not dati.get("Codice set"):
            dettagli.append(f"Nome riconosciuto · {dati['Nome carta']}")
            if dati.get("Codice set OCR"):
                dettagli.append("Il codice letto non corrisponde con certezza a una stampa.")
            else:
                dettagli.append("L’OCR non ha letto un codice set utilizzabile.")
        if dati.get("Codice set OCR") and not dati.get("Codice set"):
            dettagli.append(f"Codice letto dalla fotocamera · {dati['Codice set OCR']}")
        motivo_ocr = "\n".join(dettagli)
    return dati.copy(), letture, motivo_ocr, False
