from time import monotonic, sleep

import serial
BAUD = 115200
VERSIONE_PROTOCOLLO = "11"
VERSIONE_RECUPERO_IR = "10"
CICLO_STEPPER = "STEPPER_PULSE"
CICLO_RECUPERO_IR = "RECOVERY_CYCLE"
INTERVALLO_PING = 0.4
ID_USB = (0x1A86, 0x7523)

# Impostazioni inviate all'ESP32 a ogni avvio della scansione o del recupero manuale.
# Funzionamento normale (tempi in secondi)
VELOCITA_DC = 0.3         # PWM DC da 0.0 a 1.0
FREQUENZA_PWM = 100       # Hz
PAUSA_AVVIO_DC = 0.05
DELAY_STEPPER = 0.002     # Intervallo tra passi
RITARDO_STEPPER = 0.5     # Stepper ancora in moto dopo rilevamento IR
RITARDO_DC = 0.8          # DC ancora in moto dopo lo stop dello stepper
TIMEOUT = 10              # Attesa massima per rilevare una carta
IR_ATTIVO = 0             # Livello D0 quando l'IR è occupato

# Recupero dell'IR (tempi in secondi)
RECUPERO_SOLO_DC = 0.45   # PWM della prima fase, fisso nel firmware
RECUPERO_SOLO_DC_MAX = 5  # Tentativi della prima fase, fissi nel firmware
RECUPERO_DC = 0.65        # PWM DC nella fase con stepper
RECUPERO_STEPPER = 0.1    # Intervallo tra passi
RECUPERO_DURATA = 4.0     # Massimo per ogni tentativo a motori avviati
RECUPERO_MAX = 20         # Massimo dei tentativi con DC e stepper
RECUPERO_PAUSA = 0.1      # Pausa a motori fermi tra tentativi
IR_LIBERO_STABILE = 0.25  # Conferma dell'IR libero a motori fermi nel firmware

# Piattaforma (angoli in gradi, tempi in secondi)
ANGOLO_MIN = 40           # Piattaforma chiusa
ANGOLO_MAX = 120          # Piattaforma aperta
ANGOLI_SCATTO = (ANGOLO_MIN, 60, 80)
PAUSA_TRA_FOTO = 1.5
TEMPO_SERVO = 0.8         # Tempo per raggiungere la posizione
TEMPO_APERTURA = 1.0      # Permanenza a piattaforma aperta
PAUSA_FOTO = 1.5          # Attesa dopo la foto, prima di scaricare

# Include scatto Android USB, OCR e salvataggio. Si rinnova a ogni posizione.
TIMEOUT_ACQUISIZIONE_E_SALVATAGGIO = 170


class ErroreESP32(RuntimeError):
    pass


def apri_porta(nome):
    porta = serial.Serial(baudrate=BAUD, timeout=0.1, write_timeout=0.5, exclusive=True)
    porta.dtr = False
    porta.rts = False
    porta.port = nome
    porta.open()
    return porta


class Collegamento:
    def __init__(self, porta, telemetria=None, *, verifica_priorita=lambda: None):
        self.porta = porta
        self.buffer = b""
        self.prossimo_ping = 0.0
        self.prossimo_stato = 0.0
        self.telemetria = telemetria
        self.verifica_priorita = verifica_priorita
        self.versione = None

    def invia(self, comando):
        dati = (comando + "\n").encode("ascii")
        if self.porta.write(dati) != len(dati):
            raise ErroreESP32("Scrittura seriale incompleta.")

    def ricevi(self):
        if b"\n" not in self.buffer:
            self.buffer += self.porta.read(min(self.porta.in_waiting or 1, 256))
        riga, separatore, resto = self.buffer.partition(b"\n")
        if separatore:
            self.buffer = resto
            return riga.decode("ascii", errors="replace").strip()
        if len(self.buffer) > 1024:
            self.buffer = b""
        return ""

    def leggi_stato(self, riga):
        campi = riga.split()
        if len(campi) != 4 or campi[0] != "STATUS":
            return None
        if campi[1] not in {"5", "6", "7", "8", "9", VERSIONE_RECUPERO_IR, VERSIONE_PROTOCOLLO}:
            raise ErroreESP32(
                f"Protocollo {campi[1]}. Carica il nuovo catalogatore.ino "
                f"sull'ESP32 per usare il protocollo {VERSIONE_PROTOCOLLO}."
            )
        if campi[3] not in ("0", "1"):
            raise ErroreESP32("Livello D0 non valido.")
        self.versione = campi[1]
        return campi[2], int(campi[3])

    def stato(self):
        fine = monotonic() + 5.0
        prossimo = 0.0
        while monotonic() < fine:
            self.verifica_priorita()
            if monotonic() >= prossimo:
                self.invia("STATUS")
                prossimo = monotonic() + INTERVALLO_PING
            if stato := self.leggi_stato(self.ricevi()):
                return stato
        raise ErroreESP32("Nessuna risposta STATUS dall'ESP32.")

    def verifica_collegamento(self):
        self.verifica_priorita()
        ora = monotonic()
        if ora >= self.prossimo_ping:
            self.invia("PING")
            self.prossimo_ping = ora + INTERVALLO_PING
        if self.telemetria is not None and ora >= self.prossimo_stato:
            self.invia("STATUS")
            self.prossimo_stato = ora + INTERVALLO_PING
        riga = self.ricevi()
        if riga.startswith("ERR "):
            raise ErroreESP32(riga[4:])
        if riga.startswith("READY "):
            raise ErroreESP32("L'ESP32 si è riavviato durante il ciclo.")
        if self.telemetria is not None and (stato := self.leggi_stato(riga)):
            self.telemetria(stato)
        return riga

    def attendi(self, evento, secondi):
        eventi = (evento,) if isinstance(evento, str) else evento
        fine = monotonic() + secondi
        while monotonic() < fine:
            riga = self.verifica_collegamento()
            if riga in eventi:
                return riga
            if riga == "FEEDING":
                print(f"Avanzamento avviato. PWM motore DC al {VELOCITA_DC:.0%}.")
            elif riga == "DETECTED":
                print(f"Carta rilevata. Stepper ancora attivo per {RITARDO_STEPPER:g} s.")
            elif riga == "STEPPER_STOPPED":
                print(f"Stepper fermo. DC ancora attivo per {RITARDO_DC:g} s.")
            elif riga.startswith("RECOVERING "):
                numero = riga.removeprefix("RECOVERING ")
                if not numero.isdigit():
                    continue
                tentativo = int(numero)
                if tentativo <= RECUPERO_SOLO_DC_MAX:
                    print(f"IR occupato. Tentativo {tentativo}/{RECUPERO_SOLO_DC_MAX} "
                          f"con solo DC al {RECUPERO_SOLO_DC:.0%}.")
                else:
                    print(f"IR occupato. Tentativo {tentativo - RECUPERO_SOLO_DC_MAX}/{RECUPERO_MAX} "
                          f"con DC al {RECUPERO_DC:.0%} e stepper.")
            elif riga == "IR_CLEAR":
                print("IR liberato.")
        raise ErroreESP32(f"Tempo scaduto in attesa di {' o '.join(eventi)}.")


def configura_esp32(collegamento, polarita):
    # Il firmware riceve il PWM in millesimi e i tempi in ms, salvo i passi in µs.
    pwm_dc = round(VELOCITA_DC * 1000)
    parametri = (
        pwm_dc, FREQUENZA_PWM, round(PAUSA_AVVIO_DC * 1000),
        round(DELAY_STEPPER * 1_000_000), round(RITARDO_STEPPER * 1000),
        round(RITARDO_DC * 1000), round(TIMEOUT * 1000), polarita,
        round(RECUPERO_DC * 1000), round(RECUPERO_STEPPER * 1_000_000),
        round(RECUPERO_DURATA * 1000), RECUPERO_MAX, round(RECUPERO_PAUSA * 1000),
        ANGOLO_MIN, ANGOLO_MAX, round(TEMPO_SERVO * 1000),
        round(TEMPO_APERTURA * 1000),
        round((TIMEOUT_ACQUISIZIONE_E_SALVATAGGIO + PAUSA_FOTO + 5) * 1000),
        pwm_dc, 1,  # Il protocollo 5 richiede PWM e durata di avvio (minimo 1 ms).
    )
    collegamento.invia("CONFIG " + " ".join(map(str, parametri)))
    collegamento.attendi("CONFIGURED", 2)


def tempo_massimo_recupero():
    # L'IR può liberarsi alla fine della pausa e tornare occupato appena prima della conferma.
    return (RECUPERO_SOLO_DC_MAX + RECUPERO_MAX) * (
        PAUSA_AVVIO_DC + RECUPERO_DURATA + RECUPERO_PAUSA + IR_LIBERO_STABILE
    )


def conferma_ir_libero(collegamento, polarita):
    libero_da = None
    fine = monotonic() + 1.5
    while True:
        stato, ir = collegamento.stato()
        ora = monotonic()
        if stato != "IDLE":
            raise ErroreESP32(f"ESP32 in stato {stato} dopo lo scarico.")
        if ir == polarita:
            libero_da = None
        elif libero_da is None:
            libero_da = ora
        elif ora - libero_da >= IR_LIBERO_STABILE:
            return
        if ora >= fine:
            raise ErroreESP32("IR_BLOCKED")
        sleep(0.10)


def ciclo_manutenzione(collegamento, polarita, comando):
    collegamento.invia(comando)
    durata = tempo_massimo_recupero() if comando == CICLO_RECUPERO_IR else 2 * TEMPO_SERVO + TEMPO_APERTURA
    collegamento.attendi("DONE", durata + 5)
    if comando in ("RECOVER", CICLO_RECUPERO_IR):
        conferma_ir_libero(collegamento, polarita)
