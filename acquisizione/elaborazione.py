"""Riconosce una carta dai tre scatti già acquisiti."""

from catalogo.schema import campi_mancanti, da_verificare

from .area import area_pixel
from .ocr import OCRDaVerificare, ruota_foto
from .orientamento import rotazione_riferimenti
from .retro import is_retro_tcg


def riconosci_carta(riconoscitore, fotogrammi, area_60):
    foto_ocr = fotogrammi.copy()
    rotazione = None
    if 60 in fotogrammi:
        originale = fotogrammi[60]
        rotazione = rotazione_riferimenti(originale)
        ritaglio = originale.crop(area_pixel(area_60, originale.size)) if area_60 is not None else originale
        foto_ocr[60] = ruota_foto(ritaglio, rotazione)

    if any(is_retro_tcg(foto) for foto in foto_ocr.values()):
        return {"Esito riconoscimento": "Carta capovolta",
                "Fonte riconoscimento": "Riconoscimento visivo del retro"}, [], "", True

    letture = []
    for angolo, foto in foto_ocr.items():
        lettura = riconoscitore.leggi_fotogramma(foto, angolo)
        if angolo == 60:
            if area_60 is not None:
                lettura = dict(lettura, zona="ritaglio fisso")
            if rotazione is not None:
                lettura = dict(lettura, rotazione=(rotazione + (lettura.get("rotazione") or 0)) % 360)
        letture.append(lettura)

    motivo_ocr = ""
    try:
        dati = riconoscitore.riconosci(letture.copy())
    except OCRDaVerificare as errore:
        dati, motivo_ocr = errore.dati, str(errore)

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
