"""Sætter et nyt kodeord for en eksisterende bruger. Kør: nulstil_kodeord.bat"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.opret_ejer import laes_kodeord  # noqa: E402
from src.config import hent_indstillinger  # noqa: E402
from src.db import Database  # noqa: E402
from src.liv_og_stiil import brugere  # noqa: E402


def main():
    ind = hent_indstillinger()
    db = Database(ind.data_dir / "fundament.db", brugere.SKEMA)
    with db.forbindelse() as c:
        navne = [r["brugernavn"] for r in c.execute("SELECT brugernavn FROM brugere WHERE aktiv=1 ORDER BY id")]
    if not navne:
        print("Der findes ingen brugere endnu. Kør opret_bruger.bat.")
        return
    if len(navne) == 1:
        brugernavn = navne[0]
    else:
        print("Brugere:")
        for i, n in enumerate(navne, 1):
            print(f"  {i}. {n}")
        while True:
            valg = input("Skriv NUMMERET på brugeren (fx 1) og tryk Enter: ").strip() or "1"
            if valg.isdigit() and 1 <= int(valg) <= len(navne):
                brugernavn = navne[int(valg) - 1]
                break
            print("Skriv kun nummeret foran brugeren, ikke kodeordet.")
    print(f"Nyt kodeord til: {brugernavn}")
    print("Kodeordet må indeholde alle tegn: bogstaver, tal og specialtegn.")
    while True:
        kodeord = laes_kodeord("Nyt kodeord (mindst 10 tegn)")
        if len(kodeord) < 10:
            print("Kodeordet skal være mindst 10 tegn. Prøv igen.")
        elif kodeord != laes_kodeord("Gentag kodeord"):
            print("De to kodeord er ikke ens. Prøv igen.")
        else:
            break
    with db.forbindelse() as c:
        c.execute("UPDATE brugere SET kodeord_hash=? WHERE brugernavn=?", (brugere.hash_kodeord(kodeord), brugernavn))
        c.execute("DELETE FROM login_forsoeg WHERE brugernavn=? COLLATE NOCASE", (brugernavn,))
    print(f"Kodeordet er skiftet for {brugernavn}. Log ind på {ind.base_url}/login")


if __name__ == "__main__":
    main()
