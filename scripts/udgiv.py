"""Test og produktion side om side på MSI'en.

Produktion: C:\\Udvikling\\liv-og-stiil-software  (port 8870, ls-software.closio.cloud, rigtige data)
Test:       C:\\Udvikling\\liv-og-stiil-test      (port 8871, ls-test.closio.cloud, egne testdata, MILJOE=test)

Begge mapper er git-kloner af GitHub-repoet. Test følger main. Produktion står fast på en bestemt version
og flyttes kun med "Udgiv.bat", der tager præcis den version, der kører i test.

    python -m scripts.udgiv opdater-test   henter nyeste main til test og genstarter test
    python -m scripts.udgiv udgiv          sikkerhedskopi af produktionens data, version fra test, genstart
    python -m scripts.udgiv fortryd        sætter produktionen tilbage til versionen og data før sidste udgivelse
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROD = Path(__file__).resolve().parent.parent
STANDARD_TEST = Path(r"C:\Udvikling\liv-og-stiil-test")
STANDARD_PROD = Path(r"C:\Udvikling\liv-og-stiil-software")
REPO_URL = "https://github.com/Brahands/liv-og-stiil-software.git"


def env(mappe: Path) -> dict[str, str]:
    ud: dict[str, str] = {}
    fil = mappe / ".env"
    if fil.exists():
        for linje in fil.read_text(encoding="utf-8").splitlines():
            linje = linje.strip()
            if linje and not linje.startswith("#") and "=" in linje:
                k, v = linje.split("=", 1)
                ud[k.strip()] = v.strip()
    return ud


def git(mappe: Path, *args: str, fang: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(mappe), *args], capture_output=fang, text=True)
    if r.returncode:
        raise SystemExit(f"git {' '.join(args)} fejlede i {mappe}:\n{(r.stderr or '').strip()}")
    return (r.stdout or "").strip()


def version(mappe: Path) -> tuple[str, str]:
    """(commit, kort beskrivelse) for det, der står i mappen."""
    return git(mappe, "rev-parse", "HEAD"), git(mappe, "log", "-1", "--format=%h %cd  %s", "--date=format:%d-%m-%Y %H:%M")


def port_svarer(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def stop(mappe: Path, port: int) -> None:
    """Stopper appen i mappen (via data\\app.pid, som appen selv skriver ved start)."""
    pid_fil = Path(env(mappe).get("DATA_DIR") or mappe / "data") / "app.pid"
    if pid_fil.exists():
        pid = pid_fil.read_text().strip()
        subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True)
    for _ in range(20):
        if not port_svarer(port):
            return
        time.sleep(0.5)
    raise SystemExit(f"Appen på port {port} ville ikke stoppe. Luk dens vindue og prøv igen.")


def autostart_tid(mappe: Path) -> float:
    """Hvornår autostart.bat-løkken sidst gik en runde. Den skriver data\\autostart.aktiv, lige før den
    starter appen, altså ca. 15 sekunder efter at appen er stoppet. Mens appen kører, står løkken stille."""
    fil = Path(env(mappe).get("DATA_DIR") or mappe / "data") / "autostart.aktiv"
    return fil.stat().st_mtime if fil.exists() else 0.0


def start(mappe: Path, port: int) -> None:
    """Starter appen igen. Kører autostart.bat-løkken, starter den selv appen ca. 15 sekunder efter, at den
    er stoppet: det ses på, at data\\autostart.aktiv bliver skrevet igen, og så venter vi bare på den.
    Sker der intet inden for 25 sekunder, startes appen med Windows-opgaven i APP_OPGAVE (.env) eller
    skjult med autostart_skjult.vbs (ingen vinduer, der kan lukkes ved et uheld; løkken starter appen igen)."""
    t0 = time.time()
    while time.time() - t0 < 25:
        if port_svarer(port):
            return
        if autostart_tid(mappe) >= t0 - 2:  # løkken kører og starter appen nu
            for _ in range(90):
                if port_svarer(port):
                    return
                time.sleep(1)
            raise SystemExit(f"Appen på port {port} startede ikke inden for 1½ minut. Se data\\app.log.")
        time.sleep(1)
    opgave = env(mappe).get("APP_OPGAVE", "")
    if opgave:
        subprocess.run(["schtasks", "/Run", "/TN", opgave], capture_output=True)
    else:
        subprocess.Popen(["wscript.exe", str(mappe / "autostart_skjult.vbs")], cwd=mappe)
    for _ in range(90):
        if port_svarer(port):
            return
        time.sleep(1)
    raise SystemExit(f"Appen på port {port} startede ikke inden for 1½ minut. Se data\\app.log.")


def kopier_databaser(fra: Path, til: Path) -> list[str]:
    """Sikker kopi af alle SQLite-filer (også mens appen kører) og wallet-nøglerne."""
    til.mkdir(parents=True, exist_ok=True)
    navne = []
    for db in sorted(fra.glob("*.db")):
        kilde = sqlite3.connect(db)
        maal = sqlite3.connect(til / db.name)
        with maal:
            kilde.backup(maal)
        kilde.close()
        maal.close()
        navne.append(db.name)
    return navne


def gendan_databaser(fra: Path, til: Path) -> None:
    for db in fra.glob("*.db"):
        for ekstra in ("-wal", "-shm"):
            (til / (db.name + ekstra)).unlink(missing_ok=True)
        (til / db.name).write_bytes(db.read_bytes())


def sikr_git(prod: Path, url: str) -> None:
    """Produktionsmappen var oprindelig kopieret fra GitHub. Gør den til en git-klon uden at røre filerne,
    så Udgiv.bat kan skifte version. data\\ og .env er ikke i git og bliver aldrig rørt."""
    if (prod / ".git").exists():
        return
    git(prod, "init", "-q")
    git(prod, "remote", "add", "origin", url)
    git(prod, "fetch", "-q", "origin", "main")
    git(prod, "reset", "-q", "--mixed", "origin/main")
    print(f"{prod} er nu en git-klon (filerne er ikke ændret).")


def hent_commit(prod: Path, test: Path, commit: str) -> None:
    """Henter testens version ind i produktionsmappen (fra GitHub, ellers direkte fra testmappen)."""
    git(prod, "fetch", "origin")
    if subprocess.run(["git", "-C", str(prod), "cat-file", "-e", commit + "^{commit}"], capture_output=True).returncode:
        git(prod, "fetch", str(test), "HEAD")


def ja(tekst: str) -> bool:
    return input(f"{tekst} (j/n): ").strip().lower() in ("j", "ja", "y")


def opdater_test(test: Path) -> None:
    port = int(env(test).get("PORT", "8871"))
    gammel = version(test)[1]
    git(test, "fetch", "origin", "main")
    git(test, "checkout", "--detach", "origin/main")
    ny = version(test)[1]
    print(f"Test før: {gammel}\nTest nu:  {ny}")
    stop(test, port)
    start(test, port)
    print(f"Test kører igen på http://localhost:{port}")


def udgiv(prod: Path, test: Path) -> None:
    port = int(env(prod).get("PORT", "8870"))
    if env(prod).get("MILJOE", "").lower() == "test":
        raise SystemExit("Denne mappe er testmiljøet. Kør Udgiv.bat i produktionsmappen.")
    ny_commit, ny_tekst = version(test)
    sikr_git(prod, git(test, "remote", "get-url", "origin"))
    gammel_commit, gammel_tekst = version(prod)
    if ny_commit == gammel_commit:
        print(f"Produktionen kører allerede den version, der er i test:\n  {ny_tekst}")
        return
    print(f"Produktion nu:    {gammel_tekst}\nUdgiv fra test:   {ny_tekst}\n")
    print("Ændringer siden sidste udgivelse:")
    git(test, "--no-pager", "log", "--format=  %h %s", f"{gammel_commit}..{ny_commit}", fang=False)
    if not ja("\nUdgiv denne version til produktion nu? Kunderne mærker en pause på ca. 10 sekunder."):
        print("Intet ændret.")
        return
    data = Path(env(prod).get("DATA_DIR") or prod / "data")
    mappe = data / "udgivelser" / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    stop(prod, port)
    try:
        navne = kopier_databaser(data, mappe)
        (mappe / "udgivelse.json").write_text(json.dumps(
            {"tid": datetime.now().isoformat(timespec="seconds"), "fra": gammel_commit, "til": ny_commit,
             "databaser": navne}, indent=2), encoding="utf-8")
        hent_commit(prod, test, ny_commit)
        git(prod, "checkout", "-q", "-f", "--detach", ny_commit)  # -f: filer kopieret ind i hånden overskrives
    finally:
        start(prod, port)
    print(f"\nUdgivet. Produktionen kører nu {ny_tekst}\nSikkerhedskopi af data: {mappe}")
    print("Går noget galt, så kør 'Fortryd udgivelse.bat'.")


def fortryd(prod: Path) -> None:
    port = int(env(prod).get("PORT", "8870"))
    data = Path(env(prod).get("DATA_DIR") or prod / "data")
    udg = sorted((data / "udgivelser").glob("*/udgivelse.json")) if (data / "udgivelser").is_dir() else []
    if not udg:
        raise SystemExit("Der er ingen udgivelse at fortryde.")
    info = json.loads(udg[-1].read_text(encoding="utf-8"))
    print(f"Sidste udgivelse: {info['tid']}. Produktionen sættes tilbage til version {info['fra'][:7]}.")
    print("Data (kunder, klip, gavekort) beholdes som de er nu. Det er normalt det rigtige.")
    data_ogsaa = ja("Skal data OGSÅ sættes tilbage til lige før udgivelsen? Alt, der er sket siden, forsvinder")
    if not ja("Fortryd udgivelsen nu?"):
        print("Intet ændret.")
        return
    stop(prod, port)
    try:
        if data_ogsaa:
            kopier_databaser(data, udg[-1].parent / "foer-fortryd")  # så intet går helt tabt
            gendan_databaser(udg[-1].parent, data)
        git(prod, "checkout", "-q", "-f", "--detach", info["fra"])
        udg[-1].rename(udg[-1].with_name("fortrudt.json"))
    finally:
        start(prod, port)
    print(f"Produktionen kører igen version {info['fra'][:7]}" + (" med data fra før udgivelsen." if data_ogsaa else "."))


def main(argv: list[str]) -> None:
    prod = Path(os.environ.get("PROD_MAPPE", STANDARD_PROD))
    test = Path(os.environ.get("TEST_MAPPE", STANDARD_TEST))
    kommando = argv[0] if argv else ""
    if kommando == "opdater-test":
        opdater_test(test)
    elif kommando == "udgiv":
        udgiv(prod, test)
    elif kommando == "fortryd":
        fortryd(prod)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
