"""Opretter den første ejer-bruger. Kør: python -m scripts.opret_ejer"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import hent_indstillinger  # noqa: E402
from src.db import Database  # noqa: E402
from src.liv_og_stiil import brugere  # noqa: E402


def main():
    ind = hent_indstillinger()
    b = brugere.Brugere(Database(ind.data_dir / "fundament.db", brugere.SKEMA))
    navn = input("Dit navn: ").strip()
    brugernavn = input("Brugernavn: ").strip()
    kodeord = getpass.getpass("Kodeord (mindst 10 tegn): ")
    rolle = "ejer" if b.antal_ejere() == 0 or input("Rolle (ejer/personale) [personale]: ").strip() == "ejer" else "personale"
    b.opret(brugernavn, navn, rolle, kodeord)
    print(f"Oprettet: {navn} ({rolle}). Log ind på {ind.base_url}/login")


if __name__ == "__main__":
    main()
