"""Conserva i fotogrammi in attesa e cataloga le carte nell’ordine di acquisizione."""

from contextlib import suppress
from datetime import datetime
from io import BytesIO
import json
import re
from time import monotonic
from zipfile import ZipFile

from PIL import ExifTags, Image, ImageOps

from acquisizione.area import area_pixel
from acquisizione.elaborazione import riconosci_carta, rotazione_condivisa
from acquisizione.fotocamera_android import FOTO_60_FLASH
from acquisizione.orientamento import rotazione_riferimenti, ruota_foto
from acquisizione.qualita import PIU_CARTE, TITOLO_DISCORDE, analizza_foto_60
from archivio.file_locali import riprova_permesso, scrivi_atomico
from archivio.foto import TITOLO_PROBLEMI_FOTO, bozza_foto, motivo_foto_senza_recupero, ora_di_roma, salva_foto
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


def leggi_fotogramma(archivio, nome):
    with Image.open(BytesIO(archivio.read(nome))) as immagine:
        return ImageOps.exif_transpose(immagine).convert("RGB")


def istante_scatto(foto, data_scansione):
    scatto = datetime.fromisoformat(data_scansione)
    with suppress(TypeError, ValueError):
        exif = foto.getexif().get_ifd(ExifTags.IFD.Exif)
        ora = datetime.strptime(exif.get(ExifTags.Base.DateTimeOriginal), "%Y:%m:%d %H:%M:%S")
        fuso = exif.get(ExifTags.Base.OffsetTimeOriginal)
        scatto = datetime.fromisoformat(ora.isoformat() + fuso) if fuso else ora
    return ora_di_roma(scatto)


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
        controlla_foto = esito is None or "problemi_foto" not in esito
        if esito is None:
            fotogrammi = {}
            for nome in archivio.namelist():
                if nome.endswith(".jpg"):
                    angolo = FOTO_60_FLASH if nome == f"{FOTO_60_FLASH}.jpg" else int(nome[:-4])
                    fotogrammi[angolo] = leggi_fotogramma(archivio, nome)
            foto_60 = fotogrammi[60]
            dati, letture, motivo, retro = riconosci_carta(riconoscitore, fotogrammi, area_60)
            rotazione = rotazione_condivisa(letture, fotogrammi, area_60)
            da_compilare = not retro and da_verificare(dati)
            codice = "RETRO" if retro else "ND" if da_compilare else dati["Codice set"]
            dati.update({"ID scansione": pendente["id"], "Scatola": pendente["scatola"],
                         "Data e ora": istante_scatto(foto_60, pendente["data"]).isoformat(timespec="seconds"),
                         "Durata (s)": round(pendente["durata"] + monotonic() - inizio, 2)})
            esito = {"riga": dati, "codice": codice, "motivo": motivo, "rotazione": rotazione}
        elif controlla_foto:
            foto_60 = leggi_fotogramma(archivio, "60.jpg")
            dettaglio = esito["riga"].get("Dettaglio OCR (JSON)")
            letture = []
            if dettaglio:
                with suppress(ValueError):
                    letture = json.loads(dettaglio)
        dati = esito["riga"]
        if controlla_foto:
            titoli = [dati.get(campo) for campo in ("Nome carta", "Nome catalogo IT", "Nome catalogo EN")]
            rotazione = esito.get("rotazione")
            if rotazione is None:
                rotazione = rotazione_riferimenti(foto_60)
            esito["problemi_foto"] = analizza_foto_60(foto_60, letture, area_60, rotazione, riconoscitore.nomi, titoli)
            if not ripresa and not retro and {PIU_CARTE, TITOLO_DISCORDE}.intersection(esito["problemi_foto"]):
                # La foto archiviata deve identificare la stessa carta delle letture confermate.
                dati = {campo: valore for campo, valore in dati.items()
                        if "OCR" in campo or campo in {"ID scansione", "Scatola", "Data e ora", "Durata (s)"}}
                esito.update(riga=dati, codice="ND")
            scrivi_json(registro, esito)
        precedente = None
        if ripresa:
            istante = datetime.fromisoformat(pendente["data"])
            codice = re.sub(r"[^A-Z0-9-]", "", esito["codice"].upper())[:16] or "ND"
            precedente = esito["riga"].get("File foto") or (
                f"{pendente['scatola']}_{istante:%Y%m%d-%H%M%S}_{codice}_{pendente['id']}.jpg"
            )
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
    motivo = motivo_foto_senza_recupero(esito["motivo"])
    # Una scansione sospesa può avere ancora il vecchio motivo salvato.
    problemi_foto = [problema for problema in esito["problemi_foto"]
                     if problema != "titolo non confermato nella foto a 60°"]
    if problemi_foto:
        motivo = f"{TITOLO_PROBLEMI_FOTO}\n60° · {', '.join(problemi_foto)}"
    if ((problemi_foto or da_verificare(dati))
            and foto_da_verificare is not None and (bozza is None or bozza.exists())):
        foto_da_verificare(dati["File foto"], motivo)
    riprova_permesso(percorso.unlink)
    registro.unlink(missing_ok=True)
    return dati, 60
