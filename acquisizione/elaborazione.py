"""Riconosce una carta dagli scatti già acquisiti."""

from catalogo.schema import campi_mancanti, da_verificare

from .area import area_pixel
from .fotocamera_android import FOTO_60_FLASH
from .ocr import MINIMO_TITOLO_FOTO, OCRDaVerificare, chiave
from .orientamento import rotazione_riferimenti, ruota_foto
from .retro import is_retro_tcg


def riconosci_carta(riconoscitore, fotogrammi, area_60):
    rotazioni = {angolo: rotazione_riferimenti(foto) for angolo, foto in fotogrammi.items()}
    foto_ocr = {angolo: ruota_foto(foto.crop(area_pixel(area_60, foto.size))
                                  if angolo in (60, FOTO_60_FLASH) and area_60 is not None else foto, rotazioni[angolo])
                for angolo, foto in fotogrammi.items()}

    if any(is_retro_tcg(foto) for foto in foto_ocr.values()):
        return {"Esito riconoscimento": "Carta capovolta",
                "Fonte riconoscimento": "Riconoscimento visivo del retro"}, [], "", True

    letture = []
    for angolo, foto in foto_ocr.items():
        rotazione = rotazioni[angolo]
        if rotazione is None:
            lettura = riconoscitore.leggi_fotogramma(foto, angolo)
        else:
            lettura = riconoscitore.leggi_fotogramma(foto, angolo, orientata=True)
            lettura["rotazione"] = (rotazione + (lettura.get("rotazione") or 0)) % 360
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
