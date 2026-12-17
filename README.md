# Catalogatore Yu-Gi-Oh!

![Dallo scanner ESP32 con telefono Android al riconoscimento OCR, al catalogo e al bot Telegram](docs/banner.webp)

Catalogatore per Windows che controlla uno scanner ESP32, fotografa le carte con un telefono Android via USB e le riconosce con OCR locale. Salva le scansioni in CSV e le sincronizza con Google Sheets. Da Telegram puoi avviare le scansioni, vedere la webcam in diretta e correggere i riconoscimenti. Il catalogo mostra il prezzo TCGplayer e il minimo e la media Cardmarket in euro, con i link alle relative stampe.

[Pagina del progetto](https://marcolusvarghi1997.github.io/catalogatore-yu-gi-oh/)

## Installazione

Servono Windows, Python 3.12 a 64 bit, un telefono Android 6 o superiore con fotocamera posteriore, un cavo USB dati e uno scanner ESP32. Il display Turing è facoltativo.

Esegui questi comandi in PowerShell dalla cartella del progetto.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
New-Item -ItemType Directory -Force dati, risorse | Out-Null
Invoke-WebRequest 'https://db.ygoprodeck.com/api/v7/cardinfo.php' -OutFile 'dati/cardinfo.json'
Invoke-WebRequest 'https://db.ygoprodeck.com/api/v7/cardinfo.php?misc=yes' -OutFile 'dati/cardinfo-misc.json'
Invoke-WebRequest 'https://db.ygoprodeck.com/api/v7/cardsets.php' -OutFile 'dati/cardsets.json'
.\.venv\Scripts\python.exe -m catalogo.aggiorna_italiano
.\.venv\Scripts\python.exe -m catalogo.aggiorna_coreano
```

Il catalogo inglese serve per riconoscimento e quotazioni. Il comando crea `dati/cardinfo-it.json` con i nomi e i testi italiani di YGOPRODeck e i codici delle stampe italiane disponibili nell’archivio YGOJSON, inclusi quelli storici come `LDD-I003`. Puoi rieseguirlo per aggiornare il file. Riavvia il catalogatore dopo l’aggiornamento. [API YGOPRODeck](https://ygoprodeck.com/api-guide/) · [Archivio YGOJSON](https://github.com/iconmaster5326/YGOJSON)

Il comando `aggiorna_coreano` installa `dati/cardinfo-ko.json` e il modello ONNX coreano di RapidOCR. Il riconoscimento incrocia il titolo in hangul con il codice stampa o il passcode. Salva il nome e il testo originali e registra il nome e il testo italiani disponibili nelle colonne **Nome catalogo IT** e **Testo catalogo IT**. Le traduzioni assenti dalle fonti hanno celle vuote. Dopo l’installazione riavvia il catalogatore. [Modelli RapidOCR](https://github.com/RapidAI/RapidOCRDocs/blob/main/docs/model_list.md)

**Data di uscita TCG** indica la prima uscita della carta secondo YGOPRODeck, anche per le ristampe. Per i segnalini si usa la data del set. **Formato di riferimento** indica il primo periodo selezionato che include quella data. Le soglie inclusive sono GOAT (16/08/2005), Edison (24/04/2010), Tengu Plant (17/09/2011), HAT (11/07/2014), Nekroz (27/06/2015) e TOSS (30/11/2019). Le uscite successive sono Post-TOSS. Le carte Abilità e i segnalini riportano Speed Duel e Token. La classificazione non verifica le banlist. Per aggiornare le fonti ripeti i due download di `cardinfo-misc.json` e `cardsets.json`, poi riavvia e sincronizza per compilare le celle vuote.

### Firmware ESP32

Con il bot fermo, apri lo [sketch del catalogatore](esp32/firmware/catalogatore/catalogatore.ino) in Arduino IDE con il core ESP32. Seleziona **ESP32 Dev Module** e la porta dell’adattatore **CH340**, quindi carica lo sketch. Le assegnazioni dei pin sono all’inizio dello sketch. Con Arduino CLI e il core `esp32:esp32` già installato, puoi caricarlo dalla cartella del progetto con questi comandi, sostituendo `COM4` con la porta dello scanner.

```powershell
arduino-cli compile --fqbn esp32:esp32:esp32 --output-dir build/firmware esp32/firmware/catalogatore
arduino-cli upload --fqbn esp32:esp32:esp32 --port COM4 --input-dir build/firmware esp32/firmware/catalogatore
.\.venv\Scripts\python.exe scanner.py --stato-esp32 --port COM4
```

Il firmware attuale risponde `STATUS 11 IDLE <livello IR>` al comando seriale `STATUS` a 115200 baud. Le scansioni e `/ciclorecupero` richiedono il protocollo 10 o successivo. `/stepper` richiede il protocollo 11.

### Fotocamera Android via USB

1. Installa [Android Platform Tools](https://developer.android.com/tools/releases/platform-tools) e aggiungi al `PATH` la cartella di `adb.exe`. Collega il telefono, sbloccalo, abilita il debug USB e autorizza il PC quando Android lo chiede. `adb -d get-state` deve rispondere `device`.
2. Per compilare l’APK installa JDK 17, Android SDK Platform 35 e Build Tools 35.0.1. Imposta `JAVA_HOME` sulla cartella del JDK e `ANDROID_HOME` sulla cartella dell’SDK. [Android SDK Manager](https://developer.android.com/studio/intro/update#sdk-manager)

   ```powershell
   powershell -ExecutionPolicy Bypass -File acquisizione/android/compila.ps1
   adb -d install -r build/android/Catalogatore-Fotocamera.apk
   .\.venv\Scripts\python.exe scanner.py --prova-foto dati/prova.png
   ```

3. Al primo scatto, consenti a **Catalogatore Yu-Gi-Oh!** di usare la fotocamera sul telefono. Se Android blocca l’installazione ADB, copia l’APK con `adb -d push build/android/Catalogatore-Fotocamera.apk /sdcard/Download/` e aprilo dal gestore file del telefono. Usa la foto di prova per fissare inquadratura e distanza e illumina la piattaforma con luce diffusa. La scansione di una carta richiede l’app Android 1.4 e un flash posteriore.

L’app imposta lo zoom 2× già durante la messa a fuoco e seleziona il JPEG più grande esposto dalle fotocamere posteriori tramite Camera2, anche in modalità sensore a massima risoluzione quando disponibile. Trasferisce lo scatto a qualità 100 via USB. Fotocamera, autofocus e schermo restano attivi tra gli scatti finché l’app è in primo piano. La prova scrive un PNG con gli stessi pixel decodificati usati dall’OCR. Se hai calibrato il ritaglio o la piattaforma vuota con un altro zoom, rifai la calibrazione a 2×.

### Configurazione

1. Crea un foglio Google con una scheda vuota chiamata `Carte`. Abilita l’API Google Sheets, condividi il foglio con l’account di servizio come Editor e salva le sue credenziali in `%LOCALAPPDATA%\CatalogatoreYuGiOh\google-sheets.json`. Scrivi l’ID del foglio in `dati/foglio-id.txt`. Il programma accetta anche le variabili `GOOGLE_APPLICATION_CREDENTIALS` e `CATALOGATORE_FOGLIO_ID`.
2. Salva il token del bot Telegram in `dati/telegram-token.txt` e crea `dati/telegram.json` con il tuo ID chat al posto di `123456789`. In alternativa usa le variabili `CATALOGATORE_TELEGRAM_TOKEN` e `CATALOGATORE_TELEGRAM_CHAT_ID`.

   ```json
   {"chat_id": 123456789, "file_token": "telegram-token.txt"}
   ```

3. Prepara `risorse/retro-tcg.jpg` fotografando il retro di una carta TCG, dritto e ben illuminato. Il riferimento usa un’immagine quadrata con la carta centrata tra il 15,5% e l’84,5% della larghezza e fasce bianche ai lati. Per calibrare il ritaglio e il controllo della piattaforma vuota, acquisisci un PNG con il telefono montato e la piattaforma a 60°. Imposta il ritaglio in `dati/area_android_60.json` come array `[sinistra, alto, destra, basso]` con coordinate da 0 a 1. Salva il 64% centrale del ritaglio della piattaforma vuota, ridimensionato a 32 × 32 pixel, in `risorse/piattaforma-vuota-android.png`.
4. Esegui `.\.venv\Scripts\python.exe scanner.py --sincronizza` per inizializzare o migrare le intestazioni del foglio. Il CSV viene creato alla prima scansione o quando il foglio contiene già carte. Avvia `Avvia catalogatore.cmd` e invia `/start` al bot dalla chat privata.

`Avvia catalogatore.cmd` apre una finestra massimizzata con quattro riquadri uguali per Telegram, OCR, Google Sheets e display Turing. Tutti i terminali hanno il testo bianco. Acquisizione, prezzi e strumenti della diretta o della calibrazione compaiono in schede quando partono. Chiudendo la finestra si chiudono anche il bot e i processi che ha avviato. Se vuoi completare la carta in lavorazione, invia prima `/stopscan` e attendi la fine del ciclo. Dalla riga di comando puoi ancora avviare `telegram_scanner.py` e usare `Ctrl+C` per l’arresto ordinato. Il file `dati/catalogatore.log` registra apertura e chiusura delle scansioni e gli esiti OCR con data, ora, secondi e fuso.

## Comandi Telegram

Il menu nativo mostra `/start` seguito da **📸 Scansione**, **🎥 Webcam**, **🃏 Carte**, **🗂️ Archivio**, **📊 Statistiche**, **🔎 Diagnostica**, **🛠️ Manutenzione** e **⚙️ Impostazioni**. `/start` e `/help` aprono tutte le categorie con pulsanti in chat. I pulsanti aggiornano il menu nello stesso messaggio e **Categorie** riporta all’elenco. Puoi digitare direttamente qualsiasi comando, anche con i suoi parametri.

| Comando | Operazione |
| --- | --- |
| `/startscan` | Rispondi per esempio `BOX7A 120` per scansionare 120 nuove carte in questa sessione o `BOX7A auto` per continuare fino a esaurimento. Puoi anche scrivere `/startscan BOX7A 120`. La prima carta rientra nelle 120 se scegli di catalogarla durante la calibrazione. Il conteggio della scatola continua a includere le carte precedenti. Con un numero, il bot stima durata e orario di fine usando le carte rimanenti della sessione e il tempo medio misurato, inizialmente 20 secondi a carta. |
| `/pausescan` | Mette in pausa la sessione dopo lo scarico della carta in corso. |
| `/resumescan` | Riprende la stessa sessione, con il conteggio e la calibrazione già in uso. |
| `/azzerascatola BOX7A` | Dopo `/azzeraconferma CODICE`, cancella la scatola dal CSV e dalla scheda Carte in Google Sheets. Elimina le sue foto archiviate, i relativi invii in coda e le sospensioni archiviate. Il contatore riparte da zero. |
| `/azzeracontatore BOX7A` | Azzera il conteggio della scatola. Le righe e le foto precedenti restano archiviate e gli ID continuano dal progressivo globale. |
| `/stopscan` | Ferma la scansione a fine carta. Il bot avvisa anche quando raggiunge il totale o scade l’attesa. |
| `/status` | Mostra avanzamento, ESP32, livello IR, comandi ai motori e al servo, fotocamera Android, display e stato dei servizi. A riposo verifica la seriale e acquisisce una foto. |
| `/riepilogo`, `/ultima`, `/errori` | Mostrano l’esito, i dati dell’ultima carta e gli errori recenti. `/ultima` include nome, codice set, codice univoco della carta, ID scansione e scatola. |
| `/codaocr` | Mostra quante carte attendono o stanno completando l’OCR. Il comando è anche in **🔎 Diagnostica**. |
| `/terminali` | Con `Avvia catalogatore.cmd`, mostra l’ultima riga non vuota di ogni riquadro e scheda, con data e ora fino ai secondi. Il comando è anche in **🔎 Diagnostica**. |
| `/turing` | Mostra gli stessi conteggi del display Turing, per la scatola in scansione oppure per tutte le scatole a scanner fermo. |
| `/scatole` | In **📊 Statistiche**, mostra quante scatole hanno copie attive e, per ciascuna, quante copie contiene, quante sono riconosciute e i valori stimati TCGplayer, Cardmarket Low e Cardmarket Avg, con il numero di copie quotate per ciascuna colonna. Usa i prezzi salvati nel CSV e attribuisce le copie spostate alla destinazione. L’azzeramento del contatore di scansione conserva i conteggi della collezione. |
| `/foto` | Scatta dal telefono Android USB a motori fermi. Durante una scansione aspetta la fine della carta in corso e mette in pausa la sessione fino all’invio. Una pausa manuale richiede comunque `/resumescan`. |
| `/live` | Accende la webcam USB e mostra il pulsante per aprire la diretta nella Mini App. |
| `/stoplive` | Chiude la diretta e libera la webcam. |
| `/snapshot` | Invia un JPEG della webcam USB, anche durante una diretta. |
| `/livestatus` | Mostra lo stato della diretta, il profilo video e il numero di spettatori. |
| `/fotocarta ID` | Invia il JPEG archiviato. Per esempio, `/fotocarta 123` apre la scansione `000123`. |
| `/rivedi` | Mostra bozze e scansioni ancora da verificare, dalla più recente. Tocca una riga per riaprire la foto. |
| `/spostacarta ID SCATOLA` | Sposta una copia già archiviata nella scatola indicata. Per esempio, `/spostacarta 123 BOX02`. |
| `/aggiornavalori` | Avvia un aggiornamento prezzi in un processo separato, anche durante una scansione. A bot aperto le nuove carte vengono controllate circa ogni minuto e l’intero catalogo viene ricontrollato ogni 12 ore. |
| `/catalogo` | Invia il link al catalogo configurato su Google Sheets. |
| `/catalogocsv` | Invia nella chat privata una copia aggiornata del CSV locale come allegato. |
| `/backup` | Salva uno ZIP della collezione sul PC del bot e comunica il percorso nella chat. |
| `/puliscichat` | Cerca i messaggi da cancellare negli ultimi 500 ID della chat privata, incluso il comando. Telegram consente la cancellazione entro 48 ore. |
| `/sincronizza` | Allinea CSV e Google Sheets e completa eventuali salvataggi interrotti. |
| `/azzeracatalogo` | Richiede l’azzeramento completo. Invia `/azzeraconferma CODICE` entro 5 minuti per eliminare il CSV, svuotare la scheda Carte, eliminare foto, code e scansioni sospese e azzerare contatori e progressivo. |
| `/pendente`, `/archiviapendente ID` | Consultano e archiviano una scansione sospesa. |
| `/stepper` | Fa girare solo il motore passo-passo per 0,5 secondi, a scanner fermo. |
| `/motore` | Fa girare il motore DC al 60% PWM per 0,5 secondi, poi lo ferma. |
| `/piattaforma` | Apre e richiude la piattaforma e controlla che il sensore IR sia libero. |
| `/ciclorecupero` | Prova a liberare l’IR con massimo 5 tentativi di solo motore DC al 45%, seguiti, se serve, da massimo 20 con DC e stepper. |

Invia un comando senza i parametri obbligatori per ricevere le istruzioni. Telegram apre automaticamente la risposta al messaggio del bot. Inserisci i valori entro cinque minuti. Il bot elimina la domanda quando il flusso passa alla successiva. Dopo la calibrazione rimuove anche **Apri calibrazione**. Per **Foto** e **Manutenzione** ricevi direttamente l’esito.

Su una foto aperta con `/rivedi` o `/fotocarta`, **Escludi** toglie la copia dai conteggi e dal valore della collezione conservando la riga, l’ID e la foto. **Ripristina** la reintegra. Gli spostamenti aggiornano i conteggi per scatola e compaiono nella colonna **Spostata in scatola**. La colonna **Scatola** conserva la provenienza del JPEG.

### Backup e ripristino

A scanner fermo, `/backup` salva nella cartella `Backup catalogatore Yu-Gi-Oh!` del profilo Windows. Lo ZIP contiene il CSV, i JPEG, le bozze, il progressivo degli ID e le acquisizioni OCR in sospeso. Esegui il backup prima di confermare un azzeramento se vuoi conservare la collezione.

Da PowerShell, nella cartella del catalogatore, puoi creare lo ZIP o ripristinarlo in una cartella nuova.

```powershell
.\.venv\Scripts\python.exe -m catalogo.backup crea
.\.venv\Scripts\python.exe -m catalogo.backup ripristina "C:\percorso\collezione.zip" "C:\percorso\collezione-ripristinata"
```

Per ricaricare il backup dopo un azzeramento completo, chiudi il catalogatore e copia il contenuto verificato della cartella ripristinata in `dati`. Poi riavvia e usa `/sincronizza` per pubblicare le carte sul foglio svuotato.

Usa **❌** sotto un messaggio del bot per eliminarlo. Per le foto delle carte da archiviare, scegli una delle azioni sotto la foto. I comandi che scrivi e le risposte ai parametri restano visibili mentre l’operazione è in corso. Il bot li elimina dopo l’esecuzione riuscita. Per **/startscan** aspetta che la scansione parta e per **/stopscan** che si fermi. Telegram permette la cancellazione entro 48 ore. [Regole di cancellazione di Telegram](https://core.telegram.org/bots/api#deletemessage)

Per cancellare una scatola, ferma prima la scansione. Se la cancellazione si interrompe, ripeti `/azzerascatola` con lo stesso codice scatola e conferma con il nuovo codice ricevuto.

Per ripartire da un archivio vuoto, ferma la scansione e usa `/azzeracatalogo` nella chat privata. La scheda **Carte** conserva intestazioni, formattazione e totali a zero. La scansione successiva riparte da `000001`. Restano disponibili configurazione, calibrazione, file di riferimento, registri operativi e cronologia della chat Telegram. Se l’azzeramento si interrompe, la sincronizzazione si ferma fino al prossimo `/azzeracatalogo` confermato.

Il codice scatola comprende cinque lettere o cifre. Dopo aver scelto scatola e totale, tocca **Sì · in chat** per catalogare anche la prima carta oppure **No · in chat** per usarla solo per calibrare. Il bot invia nella chat privata lo scatto a 60° con un rettangolo verde. Usa le frecce sotto la foto per spostare ciascun bordo, attendi l’anteprima aggiornata e premi **Salva ritaglio** entro cinque minuti. Puoi cambiare il passo tra 1% e 5% o ripristinare il rettangolo iniziale. Se l’inquadratura è invariata, **Sì, riusa ritaglio salvato** include la prima carta e riparte subito.

Le opzioni **Mini App** aprono l’editor con il rettangolo trascinabile tramite `cloudflared`. Se la pagina pubblica non risponde entro 45 secondi, il bot propone la stessa foto in chat. Da terminale si apre l’editor locale Windows.

La scansione ha la precedenza su diagnosi, scatti richiesti a riposo e backup. Il bot avvia la sessione appena le periferiche sono state rilasciate. Un azzeramento già in corso termina prima dell’avvio. Dopo il primo allineamento con il foglio configurato, le scansioni Telegram iniziano dal catalogo locale e l’allineamento prosegue in background.

Il display Turing mostra in bianco le carte scaricate e in turchese le carte riconosciute completamente su Google Sheets. Durante la scansione entrambi i conteggi riguardano la scatola attiva. A scanner fermo mostrano i totali di tutte le scatole. Il bianco legge una versione completa del CSV anche mentre OCR e Sheets lo aggiornano e tiene conto degli azzeramenti e delle carte in attesa di OCR o di revisione. Il turchese si aggiorna con la sincronizzazione, di norma ogni 20 secondi, e conserva l’ultimo dato ricevuto se il collegamento manca. Le bozze e le carte **🟨 Da riguardare** entrano nel turchese dopo il completamento e la pubblicazione. Una carta usata soltanto per calibrare resta fuori dai conteggi.

Al termine dello scarico, Telegram indica l’ora, il motivo, il numero di carte scaricate e l’eventuale coda OCR. Se l’invio fallisce, il bot conserva l’avviso su disco e riprova. Il motivo resta visibile in `/riepilogo`.

A fine sessione lo scanner salva in `dati/tempi_scansione.json` il numero di carte misurate e il tempo totale dei cicli completati. La media comprende anche le carte scansionate in modalità `auto` e prescinde dall’attesa di conferma del ritaglio.

Lo scanner avvia il recupero automatico se l’IR blocca l’avvio di un ciclo o lo scarico. Prova fino a 5 volte con il solo motore DC al 45%. Se l’IR resta occupato, prova fino a 20 volte con il DC al 65% e lo stepper. Ogni tentativo dura fino a 4 secondi a motori avviati. Appena l’IR si libera, i motori si fermano. Dopo 250 ms di segnale libero stabile, lo scanner riparte dalla foto a 40° anche se il recupero è avvenuto durante lo scarico. Completa le foto e lo scarico prima di alimentare la carta successiva. Se la nuova foto mostra la piattaforma vuota, conserva eventuali scatti validi già acquisiti nella stessa scansione. Se l’IR resta occupato al termine dei tentativi, i motori restano fermi e il bot segnala il blocco. `/ciclorecupero` esegue lo sblocco da **Manutenzione**, a scanner fermo. Dopo lo sblocco, la prossima acquisizione parte dalla fotografia della piattaforma. Puoi anche scrivere `/ciclo recupero`. `/archiviapendente ID` richiede che il sensore IR sia libero. Carica lo sketch aggiornato sull’ESP32 per applicare il PWM al 45%.

Telegram mostra un solo avviso quando inizia il recupero automatico e lo mantiene se il sensore resta occupato. Appena lo scanner conferma lo sblocco, anche dopo `/ciclorecupero` o `/piattaforma`, il bot cancella l’avviso. Telegram consente ai bot di cancellare i messaggi inviati da meno di 48 ore.

## Webcam USB e diretta Telegram

1. Collega la webcam USB a Windows. Installa le dipendenze Python con `pip install -r requirements.txt` nell’ambiente del catalogatore.
2. Metti `ffmpeg.exe`, `go2rtc.exe` o `go2rtc_windows_amd64.exe` e `cloudflared.exe` nel `PATH` o in `build/live-tools/`. Usa una build FFmpeg con DirectShow e libx264. [FFmpeg per Windows](https://ffmpeg.org/download.html#build-windows) · [go2rtc per Windows](https://github.com/AlexxIT/go2rtc/releases) · [cloudflared per Windows](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/)
3. Con una sola webcam USB il bot la seleziona automaticamente. Con più webcam, crea `dati/webcam.json` e indica il nome DirectShow o il nome alternativo. `ffmpeg -list_devices true -f dshow -i dummy` elenca le webcam e `ffmpeg -f dshow -list_options true -i 'video=HD Web Camera'` elenca i profili supportati. Il profilo iniziale è 1080p a 30 FPS.

   ```json
   {"dispositivo": "HD Web Camera", "risoluzione": "1920x1080", "fps": 30}
   ```

Apri **Webcam → /live → Apri la diretta** dalla chat privata autorizzata. La Mini App usa H.264 a bassa latenza tramite go2rtc e Media Source Extensions. Il tunnel HTTPS temporaneo di Cloudflare si apre per ogni diretta e cambia indirizzo al successivo avvio. Il gateway verifica i dati firmati da Telegram e l’ID della chat prima di inoltrare il video. La webcam non acquisisce audio. [Autenticazione Mini App](https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app) · [Tunnel temporanei Cloudflare](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

La diretta e i JPEG di `/snapshot` sono ruotati di 180° per compensare il montaggio capovolto della webcam. `/snapshot` riusa il video già orientato se la diretta è accesa e altrimenti apre la webcam e applica la stessa rotazione allo scatto. `/stoplive` chiude i processi. La diretta si chiude anche dopo 60 secondi senza spettatori, quando la webcam smette di inviare fotogrammi o quando si arresta il bot. Windows chiude i processi della diretta anche dopo un arresto improvviso del bot, liberando la webcam. La catalogazione usa la fotocamera del telefono Android.

## Catalogo e acquisizione

Il programma conserva il CSV in `dati/catalogo_locale.csv` e sincronizza la scheda Carte. La prima riga mostra le scansioni, **Carte riconosciute** in D1:E1 e **Valore Stimato Collezione (TCG - Low,CM - Avg,CM)**, con tre totali in euro sopra le rispettive colonne. TCGplayer è azzurrino, Cardmarket Low è giallino e Cardmarket Avg è verdino. Le formule contano ogni copia attiva e includono anche le nuove scansioni. Le colonne A, B e C restano visibili durante lo scorrimento. Il foglio usa Arial 10. **Nome carta**, **Codice set**, **Codice univoco carta** e **Rarità** si adattano alle correzioni manuali alla sincronizzazione, anche quando una carta **Da riguardare** è stata compilata solo in parte. Il codice univoco corrisponde al precedente Passcode. Le nuove scansioni ricevono un ID progressivo da `000001` a `100000`. In Excel, importa gli identificativi come testo per conservare gli zeri iniziali.

**Esito riconoscimento** indica se una carta è **Riconosciuta**, **Da completare**, **Carta capovolta**, **Modifica manuale**, **Verificata senza passcode** o **DA RIGUARDARE**. L’allineamento compila gli esiti mancanti anche per le righe esistenti.

Usa **Verificata senza passcode** solo dopo aver verificato sulla foto una stampa di tipo **Token** o **Skill Card** priva del numero a otto cifre. Nome e codice set restano obbligatori. Il campo **Codice univoco carta** resta vuoto e l’eventuale identificativo del catalogo va in **ID YGOPRODeck**.

La sincronizzazione crea **Carte coreane** nello stesso file Google Sheets. La prima colonna, **Nome in italiano**, precede le colonne della scheda **Carte**. La vista si aggiorna automaticamente e include le righe con lingua coreana o codice stampa coreano. Se codice stampa e passcode coincidono con il catalogo, la sincronizzazione completa anche le traduzioni mancanti delle carte già archiviate. Le correzioni si fanno in **Carte** o da Telegram.

Per ogni carta catalogata lo scanner scatta a 40°, a 60°, a 60° con flash e a 80°. Android programma la coppia a 60° per un secondo fra le esposizioni. La prova fotocamera all’avvio della scansione verifica il flash e calibra il ritardo prima di caricare la prima carta. Lo scanner aspetta 1,5 secondi dopo ogni cambio di inclinazione e almeno 1,5 secondi dopo l’ultimo scatto prima dello scarico. Durante l’alimentazione normale il motore DC usa un PWM fisso al 30%. Prima dello scarico salva i JPEG nella coda su disco `dati/ocr_pendente/`. Il processo OCR legge le carte già scaricate anche a scanner fermo. Per le scansioni avviate da Telegram, le carte con dati mancanti restano in bozza fino a una scelta. Il bot sincronizza Google Sheets in un processo separato. `/pendente` mostra quanti lavori restano.

Il controllo della qualità usa il JPEG a 60° senza flash, dopo il ritaglio e l’orientamento. Se rileva un problema, Telegram invia quella foto con l’ID della scansione, la data e l’ora dello scatto e il motivo. Il catalogatore usa il timestamp EXIF dello scatto a 60°. Se manca, usa l’ora registrata all’avvio della scansione. Telegram mostra gli orari nel fuso di Roma con l’ora legale applicata automaticamente e senza offset numerico. I tre scatti aggiuntivi contribuiscono al riconoscimento OCR. Durante il recupero IR Telegram mostra un avviso testuale che si cancella allo sblocco e resta visibile se l’IR rimane occupato.

L’OCR combina le letture di tutte e quattro le foto per leggere nome, codice set e codice univoco. Al primo passaggio ridimensiona le immagini a un massimo di 2.048 pixel sul lato lungo. Per archiviare il JPEG in `dati/foto/` usa lo scatto normale a 60° alla risoluzione originale, applicando il ritaglio e la rotazione previsti. Applica lo stesso ritaglio fisso alle due foto a 60° quando è configurato in `dati/area_android_60.json`. Se mancano campi, rilegge lo scatto normale a 60° in tasselli alla risoluzione originale con contrasto locale. Confronta il titolo con i cataloghi italiano e inglese. Quando il titolo non distingue la lingua, confronta l’effetto o la descrizione. Salva la lingua riconosciuta e usa il nome e il testo del catalogo corrispondente.

La colonna **Edizione** registra **Prima edizione** o **Edizione limitata** quando l’OCR legge la dicitura stampata. L’edizione limitata è riconosciuta in italiano, inglese, francese, tedesco, spagnolo e portoghese. Senza una lettura attendibile, la cella resta vuota.

Per archiviare automaticamente una stampa, l’OCR richiede un codice set completo e coerente con titolo, passcode o descrizione. Accetta le sostituzioni comuni quando l’OCR scambia una lettera con una cifra. Un codice parziale, incompatibile o in conflitto con un’altra lettura resta da verificare anche se il catalogo ha una sola stampa. Quando titolo e testo sono inconcludenti, il codice di una stampa confermata può identificare la lingua. Se la lingua resta incerta, si salvano solo i dati che coincidono tra le due versioni.

La sequenza bianco–arancione–arancione–nero orienta la piattaforma. Se il fronte è inserito a testa in giù, il programma lo raddrizza usando la posizione del titolo, del codice e del testo a piè di carta. In `dati/foto/` il JPEG a 60° viene salvato con il ritaglio configurato e il nome `<nome_scatola>_<ID_Scansione>.jpg`, per esempio `BOX7A_000123.jpg`. `/fotocarta ID` trova anche i JPEG salvati con il nome precedente. Il confronto visivo rileva il retro standard TCG e gli scatti a piattaforma vuota.

Le carte capovolte vengono archiviate subito con nome, set e codice carta vuoti. Google Sheets evidenzia tutta la riga in marrone chiaro con testo scuro. Telegram mostra la foto come avviso. Se l’invio segue uno sblocco IR, puoi anche compilare la carta a mano.

Sotto ogni foto da verificare trovi le opzioni compatibili con i dati riconosciuti. Se l’OCR non trova indizi affidabili, puoi compilare a mano, confermare una lettura OCR disponibile o rinviare la verifica. Usa **Avanti** e **Indietro** per sfogliarle. **🗑 Scarta scansione** elimina foto e dati della bozza, per esempio quando la piattaforma era vuota. La bozza resta fuori da CSV e Google Sheets fino alla scelta. **📥 Archivia con dato mancante** salva la foto e i dati disponibili. Con **🟨 Da riguardare**, il bot conserva ID scansione, scatola, data, durata e foto e inserisce tre segnaposto univoci per nome, set e codice carta. Cerca **DA RIGUARDARE** nel CSV. In Google Sheets l’intera riga è gialla finché non compili nome, set e codice carta. Dopo un errore temporaneo di Sheets, il bot conserva la scelta e la riprova al prossimo allineamento riuscito. Se la scelta richiede un intervento, ripropone la foto con **Carta ancora da aggiornare**. Puoi riaprire una foto disponibile con `/fotocarta ID`.

Telegram usa **Carta da verificare** quando mancano campi, anche se la foto a 60° ha un problema. Se lo scatto mostra più carte leggibili o contraddice il titolo degli altri scatti, la scansione resta da verificare anche con un abbinamento OCR completo. Il pulsante **OCR** accoda il valore che hai scelto e Telegram conferma subito la presa in carico. Il bot aggiorna la stessa foto al termine del salvataggio e riprova dopo la sincronizzazione se il catalogo è temporaneamente indisponibile.

Tocca **Compila a mano** e usa **Rispondi** sul messaggio con i campi richiesti. Puoi rispondere direttamente anche alla foto. Il pulsante è disponibile anche quando l’IR si è sbloccato e il catalogo non propone corrispondenze. Se manca un solo campo, scrivi direttamente il valore. Per più campi, usa `nome:`, `set:` e `id:` su righe separate.

```text
nome: Mago Nero
set: LOB-EN005
id: 46986414
```

`id` è il codice a otto cifre stampato sulla carta. Il bot aggiunge i valori ai campi mancanti. Quando codice set e identificativo corrispondono nel database, completa anche set, rarità e altri dati disponibili. Se il database conosce più rarità per quel codice, le elenca in **Rarità possibili**. Una volta completata la scheda, il bot cancella i messaggi legati a quella scansione in chat, entro i limiti di Telegram. Se la riga è disponibile solo nel CSV, la sincronizzazione la pubblica su Google Sheets.

In caso di interruzione, `/pendente` mostra lo stato della carta sospesa e l’eventuale JPEG di recupero in `dati/`.

Se correggi il nome, il codice set o il codice univoco direttamente in Google Sheets, il bot ricalcola i campi collegati, contrassegna i dati OCR come **Modifica manuale** e riallinea il CSV. Usa **Rarità possibili** per scegliere una variante nella colonna **Rarità**. Il bot controlla il foglio normalmente ogni 20 secondi. Il processo prezzi calcola le quotazioni dal CSV e passa gli aggiornamenti al processo Sheets. Le quotazioni vengono rinnovate ogni 12 ore. Un cambio di rarità aggiorna la ricerca per entrambe le fonti. Usa `/aggiornavalori` per un aggiornamento manuale.

Se il catalogo è occupato, la sincronizzazione automatica salta il giro. Il bot esclude `OSError: CSV locale occupato.` dagli avvisi automatici e l’errore resta consultabile con `/errori`. Dopo un errore temporaneo di collegamento il processo Sheets riprova dopo 20, 40, 80 e poi 120 secondi. Al terzo errore invia un avviso su Telegram. Il successivo allineamento riuscito ripristina la cadenza normale e rimuove gli avvisi di sincronizzazione dalla chat entro i limiti di Telegram. I dettagli restano nel registro locale.

Le tre colonne dei prezzi sono **Prezzo TCGplayer (€)**, **Prezzo Cardmarket Low (€)** e **Prezzo Cardmarket Avg (€)**. Seguono i link alle stampe di TCGplayer e Cardmarket. TCGplayer usa il minimo della stampa inglese, convertito in euro con il cambio BCE. Cardmarket usa i campi `low` (minimo pubblicato) e `avg` (prezzo medio di vendita) della guida ufficiale per lo stesso `idProduct`, senza filtri per lingua o condizione. Se l’elenco delle carte lascia più espansioni possibili, il catalogatore verifica il nome del set e il prefisso prima del trattino nel catalogo ufficiale dei prodotti sigillati. I prefissi storici come `MIK` identificano l’espansione locale. I prezzi sono per singola carta, spedizione esclusa. Le carte senza un abbinamento all’espansione o senza quotazioni disponibili hanno celle vuote. [TCGplayer tramite TCGCSV](https://tcgcsv.com/docs) · [Cambio BCE](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html) · [Guida ufficiale Cardmarket (JSON)](https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_3.json) · [Catalogo ufficiale Cardmarket](https://www.cardmarket.com/en/YuGiOh/Data/Product-List)

Quando carta ed espansione sono confermate e rimangono più varianti possibili, il catalogatore usa il prodotto con il Low più basso. Se tutti i Low sono assenti, sceglie l’Avg più basso. Entrambi i valori provengono dal prodotto scelto. Queste stime sono evidenziate in lilla nel foglio, contate in `/scatole` e riconoscibili dal suffisso `#stima-cardmarket` nel link del CSV.

Per Cardmarket, il catalogatore può usare una stampa italiana storica anche quando il catalogo inglese contiene più codici equivalenti. Può quotare anche una scheda corretta a mano con Set vuoto quando il catalogo conferma sia il codice set sia il codice univoco. I dati della carta restano quelli della scheda.

Al primo allineamento il catalogatore sostituisce la vecchia colonna Cardmarket con Low e aggiunge Avg nel CSV e nella scheda **Carte**. Il primo aggiornamento prezzi ricalcola le copie attive già archiviate. Cardmarket pubblica la guida ogni giorno. Il catalogatore verifica se il JSON è cambiato quando aggiorna i prezzi e pubblica i nuovi valori su Google Sheets e nel CSV. Se il download fallisce, conserva le quotazioni già ottenute dalla guida e riprova al ciclo successivo.

Per inserire un prezzo a mano, scrivi l’importo nella colonna del listino e lascia vuota la cella del link corrispondente. Google Sheets evidenzia l’importo in giallo tenue e il prezzatore lo conserva. Svuota la cella del prezzo per tornare alla valutazione automatica.

## Diagnostica

- `scanner.py --dispositivi` elenca le porte senza aprirle. L’adattatore ESP32 CH340 `1A86:7523` viene individuato automaticamente se è l’unico rilevato.
- `scanner.py --stato-esp32`, `scanner.py --prova-foto dati/prova.png` e `scanner.py --verifica-foglio` verificano separatamente seriale, Android USB e accesso Google Sheets.
- `scanner.py --stato-esp32` legge lo stato e l’IR a motori fermi. I firmware con protocollo 5–9 sono riconosciuti dalla diagnostica. Per riprendere dalla fotografia dopo un recupero, carica il firmware con protocollo 10 o successivo. Il programma conferma che il sensore IR sia libero prima di incrementare il contatore delle carte scaricate.
- Se DirectML si interrompe durante l’OCR, il catalogatore riprova subito sulla CPU e la usa per entrambi i modelli fino al riavvio del riconoscitore. `CATALOGATORE_OCR=cpu` seleziona la CPU dall’avvio. Se il guasto persiste, il lavoro resta in coda e il bot evita di ripetere lo stesso avviso a ogni tentativo. I dettagli tecnici del motore restano nel terminale OCR.

## Test

Esegui `.\.venv\Scripts\python.exe -B -m unittest discover` dalla cartella del progetto. Le prove verificano separatamente riconoscimento, ciclo con periferiche simulate, persistenza CSV, sincronizzazione Sheets e comandi Telegram. Dopo l’installazione, controlla il menu Telegram e la scheda Carte. Per il collaudo con l’hardware, usa `/foto` e poi prova una carta, controlla la riga in entrambi gli archivi e richiedi il JPEG con il suo ID.

Con Zig installato, puoi riprodurre la regressione del firmware con IR, GPIO e PWM simulati. Il test copre le due fasi del recupero, i rimbalzi del sensore, lo stop, il ritorno alla fotografia dopo lo sblocco e il nuovo avanzamento dopo lo scarico.

```powershell
New-Item -ItemType Directory -Force build | Out-Null
zig c++ -std=c++17 -I esp32/firmware/test esp32/firmware/test/recupero.cpp -o build/recupero-test.exe
.\build\recupero-test.exe
```
