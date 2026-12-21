"""Opretter testmiljøet ved siden af produktionen. Køres én gang fra produktionsmappen: Opsaet test.bat

Laver C:\\Udvikling\\liv-og-stiil-test som en git-klon af samme repo, med sin egen .env (MILJOE=test, port 8871)
og sin egen tomme data-mappe. Produktionens data og .env røres ikke.
"""
import os
import sys
from pathlib import Path

from scripts.udgiv import STANDARD_TEST, ROD, env, git

TEST_ADRESSE = "https://ls-test.closio.cloud"


def main() -> None:
    test = Path(os.environ.get("TEST_MAPPE", STANDARD_TEST))
    if env(ROD).get("MILJOE", "").lower() == "test":
        raise SystemExit("Kør dette fra produktionsmappen.")
    if not (test / ".git").exists():
        if test.exists() and any(test.iterdir()):
            raise SystemExit(f"{test} findes allerede og er ikke tom. Ryd den eller vælg en anden mappe.")
        git(ROD, "fetch", "origin", "main")
        git(Path.cwd(), "clone", git(ROD, "remote", "get-url", "origin"), str(test), fang=False)
        git(test, "checkout", "--detach", "origin/main")
    fil = test / ".env"
    if fil.exists():
        print(f"{fil} findes allerede og er ikke ændret.")
    else:
        prod = env(ROD)
        tekst = (ROD / ".env.example").read_text(encoding="utf-8")
        erstat = {
            "MILJOE=produktion": "MILJOE=test",
            "BASE_URL=http://localhost:8870": f"BASE_URL={TEST_ADRESSE}",
            "PORT=8870": "PORT=8871",
            "ANTHROPIC_API_KEY=": f"ANTHROPIC_API_KEY={prod.get('ANTHROPIC_API_KEY', '')}",  # fakturalæsning kan testes
        }
        for gammel, ny in erstat.items():
            tekst = tekst.replace(gammel, ny, 1)
        fil.write_text(tekst, encoding="utf-8")
        print(f"Skrev {fil} (MILJOE=test, port 8871, {TEST_ADRESSE}). Ingen sms-, mail- eller DDD-login er kopieret.")
    print(f"\nTestmiljøet ligger i {test}.\nStart det med start.bat dér, og opret dig selv med opret_bruger.bat dér.")


if __name__ == "__main__":
    main()
    sys.exit(0)
