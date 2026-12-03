"""Stampa le intestazioni del catalogo."""

import csv
import sys

from catalogo.schema import COLONNE


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="")
    csv.writer(sys.stdout).writerow(COLONNE)
