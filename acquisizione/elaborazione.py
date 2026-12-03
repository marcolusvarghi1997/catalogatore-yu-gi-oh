"""Riconosce una carta dai tre scatti già acquisiti."""

from catalogo.schema import campi_mancanti, da_verificare

from .area import area_pixel
from .ocr import OCRDaVerificare
from .retro import is_retro_tcg


def riconosci_carta(riconoscitore, fotogrammi, area_60):
    foto_ocr = fotogrammi.copy()
    if area_60 is not None:
        originale = fotogrammi[60]
        foto_ocr[60] = originale.crop(area_pixel(area_60, originale.size))

    if any(is_retro_tcg(foto) for foto in foto_ocr.values()):
        return {"Esito riconoscimento": "Carta capovolta",
                "Fonte riconoscimento": "Riconoscimento visivo del retro"}, [], "", True

    letture = []
    for angolo, foto in foto_ocr.items():
        lettura = riconoscitore.leggi_fotogramma(foto, angolo)
        if angolo == 60 and area_60 is not None:
            lettura = dict(lettura, zona="ritaglio fisso")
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
