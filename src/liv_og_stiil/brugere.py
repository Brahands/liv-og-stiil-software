"""Fundament: brugere, roller og login for personalet.

Roller:
  ejer      adgang til alt, kan oprette brugere
  personale adgang til Loyalitet (kundeklub og gavekort)
Finans og indstillinger får senere deres egen rolle (kun ejere).
"""
import hashlib
import hmac
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import omraader
from ..db import Database, nu_iso
from ..web import besked, tjek_csrf, vis

ROLLER = ("ejer", "personale")

SKEMA = """
CREATE TABLE IF NOT EXISTS brugere (
    id INTEGER PRIMARY KEY,
    brugernavn TEXT NOT NULL UNIQUE COLLATE NOCASE,
    navn TEXT NOT NULL,
    rolle TEXT NOT NULL CHECK (rolle IN ('ejer','personale')),
    kodeord_hash TEXT NOT NULL,
    aktiv INTEGER NOT NULL DEFAULT 1,
    oprettet TEXT NOT NULL,
    sidst_logget_ind TEXT
);
CREATE TABLE IF NOT EXISTS login_forsoeg (
    brugernavn TEXT NOT NULL,
    tidspunkt TEXT NOT NULL
);
"""


def hash_kodeord(kodeord: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(kodeord.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${h.hex()}"


def tjek_kodeord(kodeord: str, gemt: str) -> bool:
    try:
        _, salt, h = gemt.split("$")
    except ValueError:
        return False
    ny = hashlib.scrypt(kodeord.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(ny.hex(), h)


class Brugere:
    def __init__(self, db: Database):
        self.db = db

    def opret(self, brugernavn: str, navn: str, rolle: str, kodeord: str) -> int:
        if rolle not in ROLLER:
            raise ValueError("Ukendt rolle")
        if len(kodeord) < 10:
            raise ValueError("Kodeordet skal være mindst 10 tegn")
        with self.db.forbindelse() as c:
            cur = c.execute(
                "INSERT INTO brugere (brugernavn, navn, rolle, kodeord_hash, oprettet) VALUES (?,?,?,?,?)",
                (brugernavn.strip(), navn.strip(), rolle, hash_kodeord(kodeord), nu_iso()),
            )
            return cur.lastrowid

    def hent(self, bruger_id: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM brugere WHERE id=? AND aktiv=1", (bruger_id,)).fetchone()

    def alle(self):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM brugere ORDER BY navn").fetchall()

    def log_ind(self, brugernavn: str, kodeord: str):
        with self.db.forbindelse() as c:
            # Højst 10 forkerte forsøg pr. brugernavn i et kvarter
            c.execute("DELETE FROM login_forsoeg WHERE tidspunkt < datetime('now','-15 minutes')")
            antal = c.execute(
                "SELECT COUNT(*) FROM login_forsoeg WHERE brugernavn=? COLLATE NOCASE", (brugernavn,)
            ).fetchone()[0]
            if antal >= 10:
                return None
            r = c.execute("SELECT * FROM brugere WHERE brugernavn=? COLLATE NOCASE AND aktiv=1", (brugernavn.strip(),)).fetchone()
            if not r or not tjek_kodeord(kodeord, r["kodeord_hash"]):
                c.execute("INSERT INTO login_forsoeg VALUES (?, datetime('now'))", (brugernavn,))
                return None
            c.execute("UPDATE brugere SET sidst_logget_ind=? WHERE id=?", (nu_iso(), r["id"]))
            return r

    def deaktiver(self, bruger_id: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE brugere SET aktiv=0 WHERE id=?", (bruger_id,))

    def antal_ejere(self) -> int:
        with self.db.forbindelse() as c:
            return c.execute("SELECT COUNT(*) FROM brugere WHERE rolle='ejer' AND aktiv=1").fetchone()[0]


def kraev_rolle(*roller: str):
    """Afhængighed til ruter: kræver login og en af rollerne."""

    def tjek(request: Request):
        bruger_id = request.session.get("bruger_id")
        bruger = request.app.state.brugere.hent(bruger_id) if bruger_id else None
        if not bruger:
            raise HTTPException(status_code=303, headers={"Location": f"/login?videre={request.url.path}"})
        if roller and bruger["rolle"] not in roller:
            raise HTTPException(403, "Du har ikke adgang til denne side.")
        request.state.bruger = bruger
        return bruger

    return tjek


router = APIRouter()


@router.get("/login")
def login_side(request: Request, videre: str = "/"):
    return vis(request, "fundament/login.html", videre=videre if videre.startswith("/") else "/")


@router.post("/login", dependencies=[Depends(tjek_csrf)])
async def login(request: Request):
    form = await request.form()
    bruger = request.app.state.brugere.log_ind(str(form.get("brugernavn", "")), str(form.get("kodeord", "")))
    videre = str(form.get("videre", "/"))
    if not videre.startswith("/") or videre.startswith("//"):
        videre = "/"
    if not bruger:
        besked(request, "Forkert brugernavn eller kodeord.", "fejl")
        return RedirectResponse(f"/login?videre={videre}", 303)
    request.session.clear()
    request.session["bruger_id"] = bruger["id"]
    return RedirectResponse(videre, 303)


@router.post("/logout", dependencies=[Depends(tjek_csrf)])
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


@router.get("/")
def forside(request: Request, bruger=Depends(kraev_rolle())):
    return vis(request, "velkommen.html", omraader=omraader.synlige(bruger))


@router.get("/brugere")
def brugerliste(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    return vis(request, "fundament/brugere.html", brugere=request.app.state.brugere.alle(), roller=ROLLER)


@router.post("/brugere", dependencies=[Depends(tjek_csrf)])
async def opret_bruger(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    f = await request.form()
    try:
        request.app.state.brugere.opret(str(f["brugernavn"]), str(f["navn"]), str(f["rolle"]), str(f["kodeord"]))
        besked(request, f"Brugeren {f['navn']} er oprettet.")
    except Exception as e:  # noqa: BLE001
        besked(request, f"Kunne ikke oprette brugeren: {e}", "fejl")
    return RedirectResponse("/brugere", 303)


@router.post("/brugere/{bruger_id}/deaktiver", dependencies=[Depends(tjek_csrf)])
def deaktiver_bruger(bruger_id: int, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    if bruger_id == bruger["id"]:
        besked(request, "Du kan ikke deaktivere dig selv.", "fejl")
    else:
        request.app.state.brugere.deaktiver(bruger_id)
        besked(request, "Brugeren er deaktiveret.")
    return RedirectResponse("/brugere", 303)
