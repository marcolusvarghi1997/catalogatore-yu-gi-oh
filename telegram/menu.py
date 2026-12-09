"""Categorie del menu Telegram e tastiere per navigazione e comandi."""

DESCRIZIONE_BOT = (
    "Gestisci lo scanner, rivedi le carte Yu-Gi-Oh! e consulta il catalogo con conteggi e valori per scatola."
    "\n\nInvia /start per aprire il menu dei comandi."
)

COMANDI = {
    "startscan": "Avvia una sessione indicando scatola e numero di nuove carte",
    "pausescan": "Metti in pausa la sessione a fine carta",
    "resumescan": "Riprendi la sessione in pausa",
    "stopscan": "Ferma la scansione a fine carta",
    "status": "Stato dei componenti e progresso della scansione",
    "foto": "Scatta e invia una foto dal telefono Android USB",
    "live": "Avvia la diretta della webcam USB",
    "stoplive": "Interrompi la diretta della webcam USB",
    "snapshot": "Scatta e invia una foto dalla webcam USB",
    "livestatus": "Stato della diretta della webcam USB",
    "fotocarta": "Invia il JPEG archiviato. Aggiungi l’ID della scansione",
    "rivedi": "Mostra le carte da verificare e riapre le loro foto",
    "spostacarta": "Sposta una copia. Aggiungi ID scansione e scatola di destinazione",
    "backup": "Salva l’intera collezione in un archivio ZIP sul PC del bot",
    "aggiornavalori": "Aggiorna i prezzi del catalogo adesso",
    "azzeracatalogo": "Richiedi l’azzeramento completo del catalogo, delle foto e dei contatori",
    "azzeraconferma": "Conferma l’azzeramento con il codice ricevuto",
    "azzerascatola": "Richiedi la cancellazione di una scatola dal catalogo e dall’archivio foto",
    "azzeracontatore": "Azzera il contatore di una scatola",
    "sincronizza": "Allinea CSV e Google Sheets",
    "catalogo": "Invia il link al catalogo su Google Sheets",
    "catalogocsv": "Invia il catalogo locale aggiornato come file CSV",
    "scatole": "Mostra copie, riconoscimenti e valore stimato per scatola",
    "stepper": "Fai girare il motore passo-passo per 0,5 secondi",
    "motore": "Aziona il motore DC al 60% PWM per 0,5 s",
    "piattaforma": "Apri e richiudi la piattaforma, poi verifica l’IR",
    "ciclorecupero": "Libera l’IR in due fasi, fino a 5 tentativi con solo DC e 20 con DC e stepper",
    "archiviapendente": "Archivia la sospensione. Aggiungi l’ID della scansione",
    "riepilogo": "Conteggio e tempi della sessione più recente",
    "codaocr": "Numero di carte ancora in coda OCR",
    "turing": "Mostra i due contatori del display Turing",
    "ultima": "Nome, set e identificativi dell’ultima carta catalogata",
    "pendente": "Scansione in corso o da verificare",
    "errori": "Ultimi tre errori del catalogatore",
    "terminali": "Ultima riga di ogni terminale nella finestra del catalogatore",
    "puliscichat": "Cancella i messaggi recenti della chat privata (entro 48 ore)",
    "help": "Elenco dei comandi disponibili",
    "start": "Apri il menu del catalogatore",
}

CATEGORIE = {
    "scansione": ("📸 Scansione", ("startscan", "pausescan", "resumescan", "stopscan", "status", "foto")),
    "webcam": ("🎥 Webcam", ("live", "stoplive", "snapshot", "livestatus")),
    "carte": ("🃏 Carte", ("rivedi", "ultima", "fotocarta", "spostacarta")),
    "archivio": ("🗂️ Archivio", ("catalogo", "catalogocsv", "aggiornavalori", "sincronizza", "backup")),
    "statistiche": ("📊 Statistiche", ("scatole", "riepilogo", "turing")),
    "diagnostica": ("🔎 Diagnostica", ("pendente", "archiviapendente", "codaocr", "errori", "terminali")),
    "manutenzione": ("🛠️ Manutenzione", ("stepper", "motore", "piattaforma", "ciclorecupero")),
    "impostazioni": ("⚙️ Impostazioni", ("azzeracontatore", "azzerascatola", "azzeracatalogo",
                                      "azzeraconferma", "puliscichat")),
}


def tastiera(categoria=None):
    if categoria is None:
        pulsanti = [{"text": titolo, "callback_data": f"menu:{nome}"} for nome, (titolo, _) in CATEGORIE.items()]
        righe = [pulsanti[i:i + 2] for i in range(0, len(pulsanti), 2)]
    else:
        _, comandi = CATEGORIE[categoria]
        righe = [[{"text": f"/{nome}", "callback_data": f"esegui:{nome}"}] for nome in comandi]
        righe.append([{"text": "← Categorie", "callback_data": "menu:"}])
    return {"inline_keyboard": righe}


def categoria_comando(comando):
    return next((nome for nome, (_, comandi) in CATEGORIE.items() if comando in comandi), None)
