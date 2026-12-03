"""Conserva i fotogrammi in attesa e cataloga le carte nell’ordine di acquisizione."""

from datetime import datetime
from io import BytesIO
import json
from time import monotonic
from zipfile import ZipFile

from PIL import Image, ImageOps

from acquisizione.elaborazione import riconosci_carta
from archivio.file_locali import scrivi_atomico
from archivio.foto import MOTIVO_FOTO_RECUPERO, salva_foto
from archivio.stato import CARTELLA_OCR, scrivi_json
from catalogo.schema import da_verificare
from catalogo.sincronizzazione import CatalogoSincronizzato


def salva_lavoro(pendente, dati, fotogrammi):
    percorso = pendente.with_name(CARTELLA_OCR) / f"{dati['id']}.zip"

    def scrivi(file):
        with ZipFile(file, "w") as archivio:
            archivio.writestr("scansione.json", json.dumps(dati, ensure_ascii=False))
            for angolo, jpeg in fotogrammi.items():
                archivio.writestr(f"{angolo}.jpg", jpeg)

    scrivi_atomico(percorso, scrivi)
    return percorso


def elabora_scansione(percorso, riconoscitore, foglio, area_60, foto_da_verificare):
    inizio = monotonic()
    registro = percorso.with_suffix(".json")
    with ZipFile(percorso) as archivio:
        pendente = json.loads(archivio.read("scansione.json"))
        id_foglio = foglio.google.id_foglio if isinstance(foglio, CatalogoSincronizzato) else None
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
            dati, _, motivo, retro = riconosci_carta(riconoscitore, fotogrammi, area_60)
            da_compilare = not retro and da_verificare(dati)
            codice = "RETRO" if retro else "ND" if da_compilare else dati["Codice set"]
            dati.update({"ID scansione": pendente["id"], "Scatola": pendente["scatola"],
                         "Data e ora": datetime.fromisoformat(pendente["data"]).isoformat(timespec="seconds"),
                         "Durata (s)": round(pendente["durata"] + monotonic() - inizio, 2)})
            recupero = pendente.get("dopo_recupero", False)
            if recupero:
                motivo = "\n".join(filter(None, (MOTIVO_FOTO_RECUPERO, motivo)))
            esito = {"riga": dati, "codice": codice, "motivo": motivo, "avvisa": recupero or retro or da_compilare}
            scrivi_json(registro, esito)
        foto = salva_foto(archivio.read(f"{pendente['angolo_foto']}.jpg"), pendente["scatola"],
                         datetime.fromisoformat(pendente["data"]), esito["codice"], pendente["id"])

    dati = esito["riga"]
    dati["File foto"] = foto.name
    if not esito.get("catalogata"):
        if ripresa and isinstance(foglio, CatalogoSincronizzato):
            foglio.sincronizza(dati)
        elif ripresa:
            foglio.registra(dati, consenti_esistente=True)
        else:
            foglio.registra(dati)
        esito["catalogata"] = True
        scrivi_json(registro, esito)
    if esito["avvisa"] and foto_da_verificare is not None:
        foto_da_verificare(foto.name, esito["motivo"])
    percorso.unlink()
    registro.unlink(missing_ok=True)
    return dati, pendente["angolo_foto"]


def elabora_coda(coda, risultati, riconoscitore, foglio, area_60, foto_da_verificare):
    for lavoro in iter(coda.get, None):
        risultati.put(elabora_scansione(lavoro, riconoscitore, foglio, area_60, foto_da_verificare))
