"""Conserva i fotogrammi in attesa e cataloga le carte nell’ordine di acquisizione."""

from datetime import datetime
from io import BytesIO
import json
from time import monotonic
from zipfile import ZipFile

from PIL import Image, ImageOps

from acquisizione.area import area_pixel
from acquisizione.elaborazione import riconosci_carta
from acquisizione.orientamento import rotazione_riferimenti, ruota_foto
from archivio.file_locali import riprova_permesso
from archivio.foto import MOTIVO_FOTO_RECUPERO, salva_foto
from archivio.stato import scrivi_json
from catalogo.schema import da_verificare


def foto_archivio(jpeg, area, rotazione_ocr):
    with Image.open(BytesIO(jpeg)) as originale:
        foto = ImageOps.exif_transpose(originale).convert("RGB")
        rotazione = rotazione_riferimenti(foto)
        if rotazione is None:
            rotazione = rotazione_ocr if rotazione_ocr is not None else (90 if foto.width > foto.height else 0)
        if area is None and not rotazione:
            return jpeg
        if area is not None:
            foto = foto.crop(area_pixel(area, foto.size))
        with BytesIO() as file:
            ruota_foto(foto, rotazione or 0).save(file, format="JPEG", quality=95)
            return file.getvalue()


def elabora_scansione(percorso, riconoscitore, catalogo, area_60, foto_da_verificare, *, id_foglio=None):
    inizio = monotonic()
    registro = percorso.with_suffix(".json")
    with ZipFile(percorso) as archivio:
        pendente = json.loads(archivio.read("scansione.json"))
        if (pendente["destinazione"] == "locale") != (id_foglio is None) or pendente.get("id_foglio") != id_foglio:
            raise ValueError(f"La scansione {pendente['id']} in coda appartiene a un altro catalogo.")
        try:
            esito = json.loads(registro.read_bytes())
        except FileNotFoundError:
            esito = None
        ripresa = esito is not None
        if esito is None:
            fotogrammi = {}
            for nome in archivio.namelist():
                if nome.endswith(".jpg"):
                    with Image.open(BytesIO(archivio.read(nome))) as immagine:
                        fotogrammi[int(nome[:-4])] = ImageOps.exif_transpose(immagine).convert("RGB")
            dati, letture, motivo, retro = riconosci_carta(riconoscitore, fotogrammi, area_60)
            rotazioni = {lettura.get("angolo"): lettura.get("rotazione") for lettura in letture}
            fallback = next((rotazioni[a] for a in (60, 40, 80) if rotazioni.get(a) is not None), None)
            da_compilare = not retro and da_verificare(dati)
            codice = "RETRO" if retro else "ND" if da_compilare else dati["Codice set"]
            dati.update({"ID scansione": pendente["id"], "Scatola": pendente["scatola"],
                         "Data e ora": datetime.fromisoformat(pendente["data"]).isoformat(timespec="seconds"),
                         "Durata (s)": round(pendente["durata"] + monotonic() - inizio, 2)})
            recupero = pendente.get("dopo_recupero", False)
            if recupero:
                motivo = "\n".join(filter(None, (MOTIVO_FOTO_RECUPERO, motivo)))
            esito = {"riga": dati, "codice": codice, "motivo": motivo, "rotazione": fallback,
                     "avvisa": recupero or retro or da_compilare}
            scrivi_json(registro, esito)
        foto = salva_foto(foto_archivio(archivio.read("60.jpg"), area_60, esito.get("rotazione")), pendente["scatola"],
                         datetime.fromisoformat(pendente["data"]), esito["codice"], pendente["id"])

    dati = esito["riga"]
    dati["File foto"] = foto.name
    if not esito.get("catalogata"):
        catalogo.registra(dati, consenti_esistente=ripresa)
        esito["catalogata"] = True
        scrivi_json(registro, esito)
    if esito["avvisa"] and foto_da_verificare is not None:
        foto_da_verificare(foto.name, esito["motivo"])
    riprova_permesso(percorso.unlink)
    registro.unlink(missing_ok=True)
    return dati, 60
