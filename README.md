# Catalogatore Yu-Gi-Oh!

Catalogatore per Windows che controlla uno scanner ESP32, fotografa le carte con un telefono Android via USB e registra le scansioni in CSV e Google Sheets. Il bot Telegram consente di avviare le scansioni, controllare lo stato e correggere i riconoscimenti. Il catalogo riporta le quotazioni di TCGplayer, Trading Card Mint e Cardmarket.

[Pagina del progetto](https://marcolusvarghi1997.github.io/catalogatore-yu-gi-oh/)

## Installazione

Servono Windows, Python 3.12 a 64 bit, un telefono Android 6 o superiore con fotocamera posteriore, un cavo USB dati e uno scanner ESP32. Il display Turing è facoltativo. Con Arduino IDE e il core ESP32, carica lo [sketch del catalogatore](esp32/firmware/catalogatore/catalogatore.ino). Le assegnazioni dei pin sono all’inizio dello sketch.

Esegui questi comandi in PowerShell dalla cartella del progetto.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
New-Item -ItemType Directory -Force dati, risorse | Out-Null
Invoke-WebRequest 'https://db.ygoprodeck.com/api/v7/cardinfo.php' -OutFile 'dati/cardinfo.json'
Invoke-WebRequest 'https://db.ygoprodeck.com/api/v7/cardinfo.php?language=it' -OutFile 'dati/cardinfo-it.json'
```

Il catalogo inglese serve per riconoscimento e quotazioni. Quello italiano aggiunge i nomi e i testi localizzati. [API YGOPRODeck](https://ygoprodeck.com/api-guide/)

### Fotocamera Android via USB

1. Installa [Android Platform Tools](https://developer.android.com/tools/releases/platform-tools) e aggiungi al `PATH` la cartella di `adb.exe`. Collega il telefono, sbloccalo, abilita il debug USB e autorizza il PC quando Android lo chiede. `adb -d get-state` deve rispondere `device`.
2. Per compilare l’APK installa JDK 17, Android SDK Platform 35 e Build Tools 35.0.1. Imposta `JAVA_HOME` sulla cartella del JDK e `ANDROID_HOME` sulla cartella dell’SDK. [Android SDK Manager](https://developer.android.com/studio/intro/update#sdk-manager)

   ```powershell
   powershell -ExecutionPolicy Bypass -File acquisizione/android/compila.ps1
   adb -d install -r build/android/Catalogatore-Fotocamera.apk
   .\.venv\Scripts\python.exe scanner.py --prova-foto dati/prova.png
   ```

3. Al primo scatto, consenti a **Catalogatore Yu-Gi-Oh!** di usare la fotocamera sul telefono. Se Android blocca l’installazione ADB, copia l’APK con `adb -d push build/android/Catalogatore-Fotocamera.apk /sdcard/Download/` e aprilo dal gestore file del telefono. Usa la foto di prova per fissare inquadratura e distanza e illumina la piattaforma con luce diffusa. Il flash resta spento durante gli scatti.

L’app imposta lo zoom 2× già durante la messa a fuoco e seleziona il JPEG più grande esposto dalle fotocamere posteriori tramite Camera2, anche in modalità sensore a massima risoluzione quando disponibile. Trasferisce lo scatto a qualità 100 via USB. La prova scrive un PNG con gli stessi pixel decodificati usati dall’OCR. Se hai calibrato il ritaglio o la piattaforma vuota con un altro zoom, rifai la calibrazione a 2×.

### Configurazione

1. Crea un foglio Google con una scheda vuota chiamata `Carte`. Abilita l’API Google Sheets, condividi il foglio con l’account di servizio come Editor e salva le sue credenziali in `%LOCALAPPDATA%\CatalogatoreYuGiOh\google-sheets.json`. Scrivi l’ID del foglio in `dati/foglio-id.txt`. Il programma accetta anche le variabili `GOOGLE_APPLICATION_CREDENTIALS` e `CATALOGATORE_FOGLIO_ID`.
2. Salva il token del bot Telegram in `dati/telegram-token.txt` e crea `dati/telegram.json` con il tuo ID chat al posto di `123456789`. In alternativa usa le variabili `CATALOGATORE_TELEGRAM_TOKEN` e `CATALOGATORE_TELEGRAM_CHAT_ID`.

   ```json
   {"chat_id": 123456789, "file_token": "telegram-token.txt"}
   ```

3. Prepara `risorse/retro-tcg.jpg` fotografando il retro di una carta TCG, dritto e ben illuminato. Il riferimento usa un’immagine quadrata con la carta centrata tra il 15,5% e l’84,5% della larghezza e fasce bianche ai lati. Per calibrare il ritaglio e il controllo della piattaforma vuota, acquisisci un PNG con il telefono montato e la piattaforma a 60°. Imposta il ritaglio in `dati/area_android_60.json` come array `[sinistra, alto, destra, basso]` con coordinate da 0 a 1. Salva il 64% centrale del ritaglio della piattaforma vuota, ridimensionato a 32 × 32 pixel, in `risorse/piattaforma-vuota-android.png`.
4. Esegui `.\.venv\Scripts\python.exe scanner.py --sincronizza` per inizializzare le intestazioni del foglio e il CSV. Avvia `Avvia catalogatore.cmd` e invia `/status` al bot dalla chat privata.

Il terminale mostra il log. Per arrestare il programma usa `Ctrl+C`. Durante una scansione invia prima `/stopscan` e attendi la fine del ciclo.

## Comandi Telegram

| Comando | Operazione |
| --- | --- |
| `/startscan` | Riprende il conteggio della scatola. Rispondi per esempio `BOX7A 120` per arrivare a 120 carte complessive o `BOX7A auto` per continuare fino a esaurimento. Puoi anche scrivere `/startscan BOX7A 120`. |
| `/azzerascatola BOX7A` | Dopo `/azzeraconferma CODICE`, cancella la scatola dal CSV e dalla scheda Carte in Google Sheets. Elimina le sue foto archiviate, i relativi invii in coda e le sospensioni archiviate. Il contatore riparte da zero. |
| `/azzeracontatore BOX7A` | Fa ripartire da zero il contatore della scatola scelta e conserva le carte catalogate e le foto. |
| `/stopscan` | Ferma la scansione a fine carta. Il bot avvisa anche quando raggiunge il totale o scade l’attesa. |
| `/status` | Mostra avanzamento, ESP32, livello IR, comandi ai motori e al servo, fotocamera Android, display e stato dei servizi. A riposo verifica la seriale e acquisisce una foto. |
| `/riepilogo`, `/ultima`, `/errori` | Mostrano l’esito, i dati dell’ultima carta e gli errori recenti. `/ultima` include nome, codice set, codice univoco della carta, ID scansione e scatola. |
| `/foto` | Scatta una foto dal telefono Android USB, con i motori fermi. |
| `/fotocarta ID` | Invia il JPEG archiviato. Per esempio, `/fotocarta 123` apre la scansione `000123`. |
| `/aggiornavalori` | Avvia un aggiornamento prezzi in un processo separato, anche durante una scansione. A bot aperto le nuove carte vengono controllate circa ogni minuto e le quotazioni vengono rinnovate ogni 12 ore. |
| `/catalogo` | Invia il link al catalogo configurato su Google Sheets. |
| `/catalogocsv` | Invia nella chat privata una copia aggiornata del CSV locale come allegato. |
| `/puliscichat` | Cerca i messaggi da cancellare negli ultimi 500 ID della chat privata, incluso il comando. Telegram consente la cancellazione entro 48 ore. |
| `/sincronizza` | Allinea CSV e Google Sheets e completa eventuali salvataggi interrotti. |
| `/azzeracatalogo` | Genera un codice valido per 5 minuti da inviare con `/azzeraconferma`. Dopo la conferma, elimina tutte le righe della scheda Carte e del CSV, le foto dello scanner, la coda foto di Telegram e le scansioni sospese già archiviate. Conserva le intestazioni. |
| `/pendente`, `/recupera`, `/archiviapendente ID` | Consultano la carta sospesa, provano a liberare la piattaforma e archiviano la sospensione. |

Invia un comando senza i parametri obbligatori per ricevere le istruzioni. Inserisci i valori rispondendo al messaggio del bot entro cinque minuti.

Per cancellare una scatola, ferma prima la scansione. Se la cancellazione si interrompe, ripeti `/azzerascatola` con lo stesso codice scatola e conferma con il nuovo codice ricevuto.

Il codice scatola comprende cinque lettere o cifre. Le lettere vengono convertite in maiuscolo. Prima di alimentare la prima carta il bot verifica l’ESP32, la fotocamera Android via USB e Google Sheets. Il display Turing è facoltativo e può collegarsi durante la scansione. Lo scanner avvia il recupero automatico se l’IR blocca l’avvio di un ciclo o lo scarico. A fine scarico la piattaforma resta chiusa, il motore accelera finché l’IR è stabilmente libero e la scansione riparte. Telegram segnala l’avvio e l’esito del recupero e invia il JPEG della prima carta dopo lo sblocco. `/recupera` avvia un nuovo ciclo con la piattaforma e, se necessario, fino a 30 tentativi con i motori. Se c’è una carta in sospeso, controlla la posizione fisica della carta. Usa `/sincronizza` se il salvataggio online si è interrotto. `/archiviapendente ID` richiede che l’ESP32 sia a riposo e l’IR libero. Per una scansione offline, ripete il salvataggio nel CSV se la riga manca.

## Catalogo e acquisizione

Il programma conserva il CSV in `dati/catalogo_locale.csv` e sincronizza i dati nella scheda Carte. Le prime colonne sono **ID scansione**, **Nome carta**, **Codice set** e **Codice univoco carta**. Il codice univoco corrisponde al precedente Passcode. Le nuove scansioni ricevono un ID progressivo da `000001` a `100000`. Le scansioni già archiviate restano accessibili con il loro ID originale. In Excel, importa gli identificativi come testo per conservare gli zeri iniziali.

Il riconoscimento consulta i cataloghi YGOPRODeck `dati/cardinfo.json` e `dati/cardinfo-it.json`. Per il fronte legge nome, codice set e codice univoco a 40°, 60° e 80°. L’OCR legge le foto a risoluzione nativa in aree sovrapposte e, se serve, riprova sul ritaglio calibrato a 60°. Dalle coordinate del nome o del codice sceglie la rotazione in multipli di 90° per portare il nome in alto e il codice in basso. In assenza di indizi di orientamento conserva l’inquadratura originale.

Il JPEG archiviato in `dati/foto/` proviene dallo scatto a 60°, con l’eventuale ritaglio calibrato e qualità 90. Il confronto visivo rileva il retro standard TCG e, dopo la calibrazione, gli scatti a piattaforma vuota. Telegram invia le immagini delle carte capovolte e dei riconoscimenti incompleti, usando un allegato quando il JPEG supera i limiti delle foto.

Per compilare i campi mancanti, rispondi alla foto in Telegram. Se manca un solo campo, scrivi direttamente il valore. Se ne mancano più di uno, usa una riga per ciascun campo che vuoi compilare.

```text
nome: Mago Nero
set: LOB-EN005
id: 46986414
```

`id` è il codice a otto cifre stampato sulla carta. Il bot aggiunge i valori ai campi vuoti nel CSV e in Google Sheets. Per una carta disponibile solo nel CSV, usa `/sincronizza` per pubblicarla.

La scansione scarica la carta dopo il salvataggio del CSV e di Google Sheets. Il bot aggiorna i prezzi in background sulle righe presenti in entrambi gli archivi, abbinate per ID scansione e codice set. **Valore carta (€)** mostra il minimo tra le offerte trovate per quel codice set, senza filtro per rarità, e **Link riferimento valore** apre l’offerta usata. Le fonti sono [TCGplayer tramite TCGCSV](https://tcgcsv.com/docs) e [Trading Card Mint](https://www.tradingcardmint.com/). La conversione usa il [cambio della BCE](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html).

**Prezzo Cardmarket (€)** si trova accanto al valore già presente. Usa il minimo del listino giornaliero Cardmarket per la carta nel set abbinato, senza filtro per lingua, condizione o rarità. Se il codice stampa manca o il set ha più abbinamenti plausibili, la cella resta vuota. I prezzi si riferiscono alla singola carta, spedizione esclusa. [Listino Cardmarket](https://www.cardmarket.com/en/Magic/Data/Price-Guide)

## Diagnostica

- `scanner.py --dispositivi` elenca le porte senza aprirle. L’adattatore ESP32 CH340 `1A86:7523` viene individuato automaticamente se è l’unico rilevato.
- `scanner.py --stato-esp32`, `scanner.py --prova-foto dati/prova.png` e `scanner.py --verifica-foglio` verificano separatamente seriale, Android USB e accesso Google Sheets.
- Lo sketch usa il protocollo 4. Il programma e il firmware controllano che il sensore IR sia libero prima di incrementare il contatore. `CATALOGATORE_OCR=cpu` seleziona la CPU anche quando DirectML è disponibile.

## Test

Esegui `.\.venv\Scripts\python.exe -B -m unittest discover` dalla cartella del progetto. Le prove verificano separatamente riconoscimento, ciclo con periferiche simulate, persistenza CSV, sincronizzazione Sheets e comandi Telegram. Dopo l’installazione, controlla il menu Telegram e la scheda Carte. Per il collaudo con l’hardware, usa `/foto` e poi prova una carta, controlla la riga in entrambi gli archivi e richiedi il JPEG con il suo ID.
