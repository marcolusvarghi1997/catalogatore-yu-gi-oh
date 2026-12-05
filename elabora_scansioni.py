"""Conserva i fotogrammi in attesa e cataloga le carte nell’ordine di acquisizione."""

from contextlib import suppress
from datetime import datetime
from io import BytesIO
import json
import re
from time import monotonic
from zipfile import ZipFile

from PIL import Image, ImageOps

from acquisizione.area import area_pixel
from acquisizione.elaborazione import riconosci_carta
from acquisizione.fotocamera_android import FOTO_60_FLASH
from acquisizione.orientamento import rotazione_riferimenti, ruota_foto
from archivio.file_locali import riprova_permesso, scrivi_atomico
from archivio.foto import MOTIVO_FOTO_RECUPERO, bozza_foto, salva_foto
from archivio.stato import registra_evento, scrivi_json
from catalogo.schema import da_verificare


def foto_archivio(jpeg, area, rotazione_ocr):
    with Image.open(BytesIO(jpeg)) as originale:
        foto = ImageOps.exif_transpose(originale).convert("RGB")
        rotazione = rotazione_riferimenti(foto) if rotazione_ocr is None else rotazione_ocr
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
                        angolo = FOTO_60_FLASH if nome == f"{FOTO_60_FLASH}.jpg" else int(nome[:-4])
                        fotogrammi[angolo] = ImageOps.exif_transpose(immagine).convert("RGB")
            dati, letture, motivo, retro = riconosci_carta(riconoscitore, fotogrammi, area_60)
            fallback = next((lettura["rotazione"] for lettura in reversed(letture)
                             if lettura["angolo"] == 60 and lettura.get("rotazione") is not None), None)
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
        precedente = None
        if ripresa:
            istante = datetime.fromisoformat(pendente["data"])
            codice = re.sub(r"[^A-Z0-9-]", "", esito["codice"].upper())[:16] or "ND"
            precedente = esito["riga"].get("File foto") or (
                f"{pendente['scatola']}_{istante:%Y%m%d-%H%M%S}_{codice}_{pendente['id']}.jpg"
            )
        dati = esito["riga"]
        bozza = None
        if pendente.get("revisione_telegram") and da_verificare(dati):
            dati["File foto"] = f"{pendente['scatola']}_{pendente['id']}.jpg"
            bozza = bozza_foto(dati["File foto"])
            if not esito.get("bozza_pronta"):
                jpeg = foto_archivio(archivio.read("60.jpg"), area_60, esito.get("rotazione"))
                scrivi_atomico(bozza.with_suffix(".jpeg"), lambda file: file.write(jpeg))
                scrivi_json(bozza, dati)
                esito["bozza_pronta"] = True
                scrivi_json(registro, esito)
        else:
            foto = salva_foto(foto_archivio(archivio.read("60.jpg"), area_60, esito.get("rotazione")),
                             pendente["scatola"], pendente["id"], precedente=precedente)
            dati["File foto"] = foto.name

    if bozza is None and not esito.get("catalogata"):
        catalogo.registra(dati, consenti_esistente=ripresa)
        esito["catalogata"] = True
        scrivi_json(registro, esito)
        with suppress(OSError):
            registra_evento("OCR", f"{dati['Scatola']} · {dati['ID scansione']} · {esito['codice']} · "
                            f"{dati.get('Nome carta', '')} · {esito['motivo']}".rstrip(" ·"))
    if esito["avvisa"] and foto_da_verificare is not None and (bozza is None or bozza.exists()):
        foto_da_verificare(dati["File foto"], esito["motivo"])
    riprova_permesso(percorso.unlink)
    registro.unlink(missing_ok=True)
    return dati, 60
