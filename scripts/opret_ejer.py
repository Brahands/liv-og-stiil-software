"""Opretter en bruger (den første bliver ejer). Kør: opret_bruger.bat"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import hent_indstillinger  # noqa: E402
from src.db import Database  # noqa: E402
from src.liv_og_stiil import brugere  # noqa: E402


def laes_kodeord(tekst: str) -> str:
    """Viser * for hvert tegn på Windows, så man kan se, at man skriver."""
    try:
        import msvcrt
    except ImportError:
        return getpass.getpass(tekst + " (tegnene vises ikke): ")
    print(tekst + ": ", end="", flush=True)
    tegn: list[str] = []
    while True:
        c = msvcrt.getwch()
        if c in ("\r", "\n"):
            print()
            return "".join(tegn)
        if c == "\x03":
            raise KeyboardInterrupt
        if c == "\b":
            if tegn:
                tegn.pop()
                print("\b \b", end="", flush=True)
        elif c in ("\x00", "\xe0"):
            msvcrt.getwch()  # piletaster o.l. ignoreres
        else:
            tegn.append(c)
            print("*", end="", flush=True)


def main():
    ind = hent_indstillinger()
    b = brugere.Brugere(Database(ind.data_dir / "fundament.db", brugere.SKEMA))
    navn = input("Dit navn: ").strip()
    brugernavn = input("Brugernavn: ").strip()
    while True:
        kodeord = laes_kodeord("Kodeord (mindst 10 tegn)")
        if len(kodeord) < 10:
            print("Kodeordet skal være mindst 10 tegn. Prøv igen.")
        elif kodeord != laes_kodeord("Gentag kodeord"):
            print("De to kodeord er ikke ens. Prøv igen.")
        else:
            break
    rolle = "ejer" if b.antal_ejere() == 0 or input("Rolle (ejer/personale) [personale]: ").strip() == "ejer" else "personale"
    try:
        b.opret(brugernavn, navn, rolle, kodeord)
    except Exception as e:  # noqa: BLE001
        print(f"Kunne ikke oprette brugeren: {e}")
        return
    print(f"Oprettet: {navn} ({rolle}). Log ind på {ind.base_url}/login")


if __name__ == "__main__":
    main()
