"""Scanner Yu-Gi-Oh! per PC con ESP32, OCR locale e Google Sheets."""

from argparse import ArgumentParser, ArgumentTypeError
from contextlib import suppress
import json
from pathlib import Path
import sys

from acquisizione.fotocamera_windows import RISOLUZIONE
from archivio.foto import accoda_foto, chiedi_scatola
from archivio.stato import registra_errore
from ciclo_scansione import avvia_scansione, valida_parametri
from esp32 import protocollo
import operazioni_scanner as operazioni


def risoluzione(valore):
    try:
        return operazioni.leggi_risoluzione(valore)
    except ValueError as errore:
        raise ArgumentTypeError(str(errore)) from errore


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="Porta seriale ESP32, ad esempio COM3")
    parser.add_argument("--camera", type=int, default=0, help="Indice DirectShow della fotocamera")
    parser.add_argument("--risoluzione", type=risoluzione, default=RISOLUZIONE, help="Risoluzione, predefinita 1920x1080")
    parser.add_argument("--catalogo", type=Path, action="append", help="Catalogo JSON locale; ripetibile per più lingue")
    parser.add_argument("--ir-active", type=int, choices=(0, 1), help="Livello IR occupato (predefinito: 0)")
    parser.add_argument("--once", action="store_true", help="Scansiona una sola carta")
    parser.add_argument("--totale", type=int, help="Totale della scatola, comprese le carte già elaborate")
    parser.add_argument("--scatola", help="Codice di cinque lettere o cifre")
    parser.add_argument("--locale", action="store_true", help="Collaudo offline: registra nel CSV, sincronizzato al prossimo avvio online")
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument("--dispositivi", action="store_true", help="Elenca le porte COM senza aprirle")
    modo.add_argument("--stato-esp32", action="store_true", help="Leggi lo stato e D0 senza muovere i motori")
    modo.add_argument("--recover", action="store_true", help="Prova a liberare l’IR muovendo piattaforma e motori")
    modo.add_argument("--pendente", action="store_true", help="Leggi il riepilogo di una scansione interrotta")
    modo.add_argument("--prova-foto", type=Path, help="Salva un PNG dalla webcam senza collegarsi all’ESP32")
    modo.add_argument("--verifica-foglio", action="store_true", help="Verifica l’accesso e le intestazioni di Google Sheets")
    modo.add_argument("--sincronizza", action="store_true", help="Riconcilia CSV e Google Sheets senza avviare lo scanner")
    args = parser.parse_args(argv)
    try:
        valida_parametri(args.camera, args.totale)
    except ValueError as errore:
        parser.error(str(errore))
    ciclo_avviato = False
    try:
        if args.dispositivi:
            operazioni.elenca_dispositivi()
        elif args.pendente:
            if dati := operazioni.leggi_pendente():
                dati.pop("riga", None)
                print(json.dumps(dati, indent=2, ensure_ascii=False))
            else:
                print("Nessuna scansione pendente.")
        elif args.verifica_foglio:
            operazioni.verifica_foglio()
        elif args.prova_foto:
            operazioni.prova_foto(args.prova_foto, args.camera, args.risoluzione)
        elif args.stato_esp32 or args.recover:
            operazioni.controlla_esp32(args.port, args.ir_active, recupera=args.recover)
        elif args.sincronizza:
            operazioni.sincronizza_catalogo(foto_da_verificare=accoda_foto)
        else:
            ciclo_avviato = True
            polarita = protocollo.IR_ATTIVO if args.ir_active is None else args.ir_active
            return avvia_scansione(args.scatola or chiedi_scatola, port=args.port, camera=args.camera,
                                   risoluzione=args.risoluzione, catalogo=args.catalogo, ir_active=polarita,
                                   once=args.once, totale=args.totale, locale=args.locale,
                                   foto_da_verificare=accoda_foto)
        return 0
    except (KeyboardInterrupt, EOFError):
        return 130
    except Exception as errore:
        messaggio = f"{type(errore).__name__}: {errore}"
        print(messaggio, file=sys.stderr)
        if not ciclo_avviato:
            with suppress(OSError):
                registra_errore("avvio", messaggio)
        return 1


if __name__ == "__main__":
    sys.exit(main())
