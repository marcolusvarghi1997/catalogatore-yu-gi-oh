"""Selezione della porta COM e diagnostica ESP32 su Windows."""

from contextlib import suppress

from serial.tools.list_ports import comports

from porte_usb import display_turing

from . import protocollo


def tipo_porta(porta):
    usb = (porta.vid, porta.pid)
    if display_turing(porta):
        return "display Turing"
    if usb == protocollo.ID_USB:
        return "ESP32 / CH340"
    return porta.description


def porta_esp32(nome):
    porte = list(comports())
    if nome:
        if any(p.device.upper() == nome.upper() and tipo_porta(p) == "display Turing" for p in porte):
            raise ValueError(f"{nome} appartiene al display Turing.")
        return nome
    candidati = [p.device for p in porte if (p.vid, p.pid) == protocollo.ID_USB]
    if len(candidati) != 1:
        raise OSError("Collega l’ESP32 al PC. Usa --dispositivi e indica la porta con --port COMx.")
    return candidati[0]


def arresta(collegamento):
    with suppress(OSError, protocollo.ErroreESP32):
        collegamento.invia("STOP")
        collegamento.attendi("STOPPED", 1)


def diagnostica_esp32(nome, polarita, *, ciclo=None, segnala=print, telemetria=None,
                      verifica_priorita=lambda: None):
    nome = porta_esp32(nome)

    def aggiorna(stato):
        telemetria(nome, *stato, polarita)

    with protocollo.apri_porta(nome) as porta:
        porta.reset_input_buffer()
        collegamento = protocollo.Collegamento(porta, aggiorna if telemetria else None,
                                              verifica_priorita=verifica_priorita)
        stato, ir = collegamento.stato()
        if telemetria:
            aggiorna((stato, ir))
        segnala(f"ESP32 {stato}, IR D0={ir} ({'occupato' if ir == polarita else 'libero'})")
        if ciclo:
            richiesto = {
                protocollo.CICLO_STEPPER: int(protocollo.VERSIONE_PROTOCOLLO),
                protocollo.CICLO_RECUPERO_IR: int(protocollo.VERSIONE_RECUPERO_IR),
            }.get(ciclo, 6)
            if int(collegamento.versione) < richiesto:
                raise protocollo.ErroreESP32(f"Carica il firmware ESP32 con protocollo {richiesto} per usare questo comando.")
            if stato != "IDLE":
                raise protocollo.ErroreESP32(f"ESP32 in stato {stato}. Verifica il ciclo in corso.")
            try:
                protocollo.configura_esp32(collegamento, polarita)
                protocollo.ciclo_manutenzione(collegamento, polarita, ciclo)
                segnala("Ciclo completato.")
            finally:
                # La richiesta di precedenza deve lasciare passare la conferma di STOP.
                collegamento.verifica_priorita = lambda: None
                arresta(collegamento)
        return stato, ir
