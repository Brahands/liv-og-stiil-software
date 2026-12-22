"""Fundament: brugere, profiler og login for personalet.

En bruger er enten administrator (rolle 'ejer' i databasen) og må alt, eller har en profil.
En profil er en gemt samling af punkter (se adgang.py). Hver bruger kan desuden have punkter
lagt til ('ekstra') eller taget fra ('fjernet') i forhold til sin profil.
"""
import hashlib
import hmac
import json
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import omraader
from . import adgang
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
CREATE TABLE IF NOT EXISTS profiler (
    id INTEGER PRIMARY KEY,
    navn TEXT NOT NULL UNIQUE COLLATE NOCASE,
    punkter TEXT NOT NULL DEFAULT '[]',
    oprettet TEXT NOT NULL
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
        self._opgrader()

    def _opgrader(self) -> None:
        """Tilføjer profil-kolonnerne og standardprofilerne første gang. Eksisterende personale
        får profilen Butikspersonale; ejere er administratorer."""
        with self.db.transaktion() as c:
            kolonner = {r["name"] for r in c.execute("PRAGMA table_info(brugere)")}
            if "profil_id" not in kolonner:
                c.execute("ALTER TABLE brugere ADD COLUMN profil_id INTEGER REFERENCES profiler(id)")
                c.execute("ALTER TABLE brugere ADD COLUMN ekstra TEXT NOT NULL DEFAULT '[]'")
                c.execute("ALTER TABLE brugere ADD COLUMN fjernet TEXT NOT NULL DEFAULT '[]'")
            if not c.execute("SELECT 1 FROM profiler LIMIT 1").fetchone():
                for navn, punkter in adgang.STANDARDPROFILER.items():
                    c.execute("INSERT INTO profiler (navn, punkter, oprettet) VALUES (?,?,?)",
                              (navn, json.dumps(punkter), nu_iso()))
            butik = c.execute("SELECT id FROM profiler WHERE navn='Butikspersonale'").fetchone()
            if butik:
                c.execute("UPDATE brugere SET profil_id=? WHERE rolle='personale' AND profil_id IS NULL",
                          (butik["id"],))

    # ------------------------------------------------------------------ profiler
    def profiler(self) -> list[dict]:
        with self.db.forbindelse() as c:
            rows = c.execute(
                "SELECT p.*, (SELECT COUNT(*) FROM brugere b WHERE b.profil_id=p.id AND b.aktiv=1 "
                "AND b.rolle='personale') AS antal FROM profiler p ORDER BY p.navn").fetchall()
        return [{**dict(r), "punkter": adgang.rens(json.loads(r["punkter"]))} for r in rows]

    def profil(self, profil_id) -> dict | None:
        return next((p for p in self.profiler() if p["id"] == profil_id), None)

    def gem_profil(self, profil_id: int | None, navn: str, punkter) -> int:
        navn = navn.strip()
        if not navn:
            raise ValueError("Profilen skal have et navn.")
        if navn.lower() in ("administrator", adgang.ADMIN):
            raise ValueError("Navnet Administrator er reserveret.")
        data = json.dumps(adgang.rens(punkter))
        with self.db.forbindelse() as c:
            if profil_id:
                c.execute("UPDATE profiler SET navn=?, punkter=? WHERE id=?", (navn, data, profil_id))
                return profil_id
            return c.execute("INSERT INTO profiler (navn, punkter, oprettet) VALUES (?,?,?)",
                             (navn, data, nu_iso())).lastrowid

    def slet_profil(self, profil_id: int) -> None:
        with self.db.forbindelse() as c:
            b = c.execute("SELECT navn, aktiv FROM brugere WHERE profil_id=? AND rolle='personale' ORDER BY aktiv DESC",
                          (profil_id,)).fetchone()
            if b:  # også en deaktiveret bruger skal kunne få sin adgang igen
                raise ValueError(f"Profilen bruges af {b['navn']}{'' if b['aktiv'] else ', som er deaktiveret'}. "
                                 "Giv brugeren en anden profil først.")
            c.execute("UPDATE brugere SET profil_id=NULL WHERE profil_id=?", (profil_id,))
            c.execute("DELETE FROM profiler WHERE id=?", (profil_id,))

    # ------------------------------------------------------------------ adgang
    @staticmethod
    def er_admin(bruger) -> bool:
        return bool(bruger) and bruger["rolle"] == "ejer"

    def punkter(self, bruger) -> frozenset:
        """Brugerens punkter: profilens plus ekstra minus fjernet. Administratorer har alle."""
        if not bruger:
            return frozenset()
        if self.er_admin(bruger):
            return frozenset(p.noegle for p in adgang.PUNKTER)
        profil = self.profil(bruger["profil_id"]) if bruger["profil_id"] else None
        s = set(profil["punkter"] if profil else [])
        s |= set(json.loads(bruger["ekstra"] or "[]"))
        s -= set(json.loads(bruger["fjernet"] or "[]"))
        return frozenset(adgang.rens(s))

    def saet_adgang(self, bruger_id: int, profil: str, punkter) -> None:
        """profil er 'admin' eller et profil-id. punkter er de flueben, brugeren skal have;
        forskellen til profilen gemmes som ekstra og fjernet."""
        with self.db.transaktion() as c:
            b = c.execute("SELECT * FROM brugere WHERE id=?", (bruger_id,)).fetchone()
            if not b:
                raise ValueError("Ukendt bruger.")
            if profil == adgang.ADMIN:
                c.execute("UPDATE brugere SET rolle='ejer', ekstra='[]', fjernet='[]' WHERE id=?", (bruger_id,))
                return
            if b["rolle"] == "ejer" and b["aktiv"] and c.execute(
                    "SELECT COUNT(*) FROM brugere WHERE rolle='ejer' AND aktiv=1").fetchone()[0] <= 1:
                raise ValueError("Der skal altid være mindst én administrator.")
            p = c.execute("SELECT * FROM profiler WHERE id=?", (int(profil),)).fetchone()
            if not p:
                raise ValueError("Ukendt profil.")
            fra_profil = set(adgang.rens(json.loads(p["punkter"])))
            valgt = set(adgang.rens(punkter))
            c.execute("UPDATE brugere SET rolle='personale', profil_id=?, ekstra=?, fjernet=? WHERE id=?",
                      (p["id"], json.dumps(adgang.rens(valgt - fra_profil)),
                       json.dumps(adgang.rens(fra_profil - valgt)), bruger_id))

    def opret(self, brugernavn: str, navn: str, rolle: str, kodeord: str, profil_id: int | None = None) -> int:
        """rolle 'ejer' = administrator. 'personale' får profil_id, eller Butikspersonale, hvis intet er valgt."""
        if rolle not in ROLLER:
            raise ValueError("Ukendt rolle")
        if len(kodeord) < 10:
            raise ValueError("Kodeordet skal være mindst 10 tegn")
        with self.db.forbindelse() as c:
            if rolle == "personale" and not profil_id:
                r = c.execute("SELECT id FROM profiler WHERE navn='Butikspersonale'").fetchone()
                profil_id = r["id"] if r else None
            cur = c.execute(
                "INSERT INTO brugere (brugernavn, navn, rolle, kodeord_hash, oprettet, profil_id) VALUES (?,?,?,?,?,?)",
                (brugernavn.strip(), navn.strip(), rolle, hash_kodeord(kodeord), nu_iso(),
                 profil_id if rolle == "personale" else None),
            )
            return cur.lastrowid

    def hent(self, bruger_id: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM brugere WHERE id=? AND aktiv=1", (bruger_id,)).fetchone()

    def alle(self):
        with self.db.forbindelse() as c:
            return c.execute("SELECT b.*, p.navn AS profil_navn FROM brugere b "
                             "LEFT JOIN profiler p ON p.id=b.profil_id ORDER BY b.aktiv DESC, b.navn").fetchall()

    def hent_inkl_inaktive(self, bruger_id: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM brugere WHERE id=?", (bruger_id,)).fetchone()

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

    def marker_login(self, bruger_id: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE brugere SET sidst_logget_ind=? WHERE id=?", (nu_iso(), bruger_id))

    def deaktiver(self, bruger_id: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE brugere SET aktiv=0 WHERE id=?", (bruger_id,))

    def aktiver(self, bruger_id: int) -> None:
        """Deaktivering sletter intet, så brugeren får sin profil, sine flueben, sit kodeord og Face ID igen."""
        with self.db.forbindelse() as c:
            c.execute("UPDATE brugere SET aktiv=1 WHERE id=?", (bruger_id,))

    def antal_ejere(self) -> int:
        with self.db.forbindelse() as c:
            return c.execute("SELECT COUNT(*) FROM brugere WHERE rolle='ejer' AND aktiv=1").fetchone()[0]


def kraev_rolle(*roller: str):
    """Afhængighed til ruter: kræver login og adgang til siden.

    Adgangen afgøres af sidens adresse og brugerens punkter (adgang.py). Rollerne bruges kun,
    når ingen regel dækker adressen: uden roller kræves blot login, ellers administrator."""

    def tjek(request: Request):
        bruger_id = request.session.get("bruger_id")
        bruger = request.app.state.brugere.hent(bruger_id) if bruger_id else None
        if not bruger:
            raise HTTPException(status_code=303, headers={"Location": f"/login?videre={request.url.path}"})
        b = request.app.state.brugere
        punkter = b.punkter(bruger)
        if not adgang.har(punkter, request.url.path, b.er_admin(bruger), ubeskyttet=not roller):
            raise HTTPException(403, "Du har ikke adgang til denne side.")
        request.state.bruger = bruger
        request.state.punkter = punkter
        request.state.admin = b.er_admin(bruger)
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
    an = getattr(request.app.state, "adgangsnoegler", None)
    return vis(request, "velkommen.html", omraader=omraader.synlige(bruger, request.state.punkter, request.state.admin),
               uden_face_id=bool(an) and not an.for_bruger(bruger["id"]))


def _profilvalg(request: Request) -> list[dict]:
    """Valgmulighederne i profil-listen: Administrator først (kun for administratorer), så de gemte profiler."""
    admin = [{"id": adgang.ADMIN, "navn": "Administrator (alt)", "punkter": [p.noegle for p in adgang.KAN_TILDELES]}]
    return [*(admin if request.state.admin else []), *request.app.state.brugere.profiler()]


def _maa_rette(request: Request, den) -> None:
    """Kun administratorer må rette, deaktivere eller slå Face ID fra for en bruger.
    Punktet Brugere giver kun lov til at se listen og oprette nye brugere (Brian, 22-12-2026)."""
    if not request.state.admin:
        raise HTTPException(403, "Kun en administrator kan rette brugere.")


def _flueben(form) -> list[str]:
    return [str(v) for v in form.getlist("punkt")]


@router.get("/brugere")
def brugerliste(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    b = request.app.state.brugere
    return vis(request, "fundament/brugere.html", brugere=b.alle(), profiler=_profilvalg(request))


@router.post("/brugere", dependencies=[Depends(tjek_csrf)])
async def opret_bruger(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    f = await request.form()
    b = request.app.state.brugere
    profil = str(f.get("profil", ""))
    if profil == adgang.ADMIN and not request.state.admin:
        raise HTTPException(403, "Kun en administrator kan oprette administratorer.")
    try:
        ny = b.opret(str(f["brugernavn"]), str(f["navn"]), "ejer" if profil == adgang.ADMIN else "personale",
                     str(f["kodeord"]), int(profil) if profil.isdigit() else None)
        if not request.state.admin:
            besked(request, f"Brugeren {f['navn']} er oprettet.")
            return RedirectResponse("/brugere", 303)
        besked(request, f"Brugeren {f['navn']} er oprettet. Du kan give eller fjerne enkelte punkter herunder.")
        return RedirectResponse(f"/brugere/{ny}", 303)
    except Exception as e:  # noqa: BLE001
        besked(request, f"Kunne ikke oprette brugeren: {e}", "fejl")
    return RedirectResponse("/brugere", 303)


@router.get("/brugere/profiler")
def profilliste(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    return vis(request, "fundament/profiler.html", profiler=request.app.state.brugere.profiler(),
               grupper=adgang.grupperet(), alle_punkter=adgang.EFTER_NOEGLE)


@router.post("/brugere/profiler", dependencies=[Depends(tjek_csrf)])
async def opret_profil(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    f = await request.form()
    try:
        pid = request.app.state.brugere.gem_profil(None, str(f.get("navn", "")), _flueben(f))
        besked(request, f"Profilen {str(f.get('navn', '')).strip()} er oprettet.")
        return RedirectResponse(f"/brugere/profiler/{pid}", 303)
    except Exception as e:  # noqa: BLE001
        besked(request, f"Kunne ikke oprette profilen: {e}", "fejl")
    return RedirectResponse("/brugere/profiler", 303)


@router.get("/brugere/profiler/{profil_id}")
def ret_profil_side(profil_id: int, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    profil = request.app.state.brugere.profil(profil_id)
    if not profil:
        raise HTTPException(404)
    return vis(request, "fundament/profil.html", profil=profil, grupper=adgang.grupperet())


@router.post("/brugere/profiler/{profil_id}", dependencies=[Depends(tjek_csrf)])
async def gem_profil(profil_id: int, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    f = await request.form()
    try:
        request.app.state.brugere.gem_profil(profil_id, str(f.get("navn", "")), _flueben(f))
        besked(request, "Profilen er gemt. Alle brugere med profilen har fået ændringen.")
    except Exception as e:  # noqa: BLE001
        besked(request, f"Kunne ikke gemme profilen: {e}", "fejl")
    return RedirectResponse(f"/brugere/profiler/{profil_id}", 303)


@router.post("/brugere/profiler/{profil_id}/slet", dependencies=[Depends(tjek_csrf)])
def slet_profil(profil_id: int, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    try:
        request.app.state.brugere.slet_profil(profil_id)
        besked(request, "Profilen er slettet.")
        return RedirectResponse("/brugere/profiler", 303)
    except ValueError as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"/brugere/profiler/{profil_id}", 303)


@router.get("/brugere/{bruger_id}")
def ret_bruger_side(bruger_id: int, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    b = request.app.state.brugere
    den = b.hent_inkl_inaktive(bruger_id)
    if not den:
        raise HTTPException(404)
    _maa_rette(request, den)
    profil = adgang.ADMIN if b.er_admin(den) else den["profil_id"]
    an = getattr(request.app.state, "adgangsnoegler", None)
    return vis(request, "fundament/bruger.html", den=den, valgt_profil=profil, profiler=_profilvalg(request),
               punkter=b.punkter(den), grupper=adgang.grupperet(),
               face_id=an.for_bruger(bruger_id) if an else [])


@router.post("/brugere/{bruger_id}/face-id/slet", dependencies=[Depends(tjek_csrf)])
def slet_face_id(bruger_id: int, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    """Fx hvis en telefon er blevet væk: ingen af brugerens enheder kan længere logge ind med Face ID."""
    _maa_rette(request, request.app.state.brugere.hent_inkl_inaktive(bruger_id))
    request.app.state.adgangsnoegler.slet_alle(bruger_id)
    besked(request, "Face ID er slået fra på alle brugerens enheder.")
    return RedirectResponse(f"/brugere/{bruger_id}", 303)


@router.post("/brugere/{bruger_id}", dependencies=[Depends(tjek_csrf)])
async def gem_bruger(bruger_id: int, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    f = await request.form()
    _maa_rette(request, request.app.state.brugere.hent_inkl_inaktive(bruger_id))
    if str(f.get("profil", "")) == adgang.ADMIN and not request.state.admin:
        raise HTTPException(403, "Kun en administrator kan gøre andre til administrator.")
    try:
        request.app.state.brugere.saet_adgang(bruger_id, str(f.get("profil", "")), _flueben(f))
        besked(request, "Adgangen er gemt. Den gælder fra brugerens næste klik.")
    except Exception as e:  # noqa: BLE001
        besked(request, f"Kunne ikke gemme: {e}", "fejl")
    return RedirectResponse(f"/brugere/{bruger_id}", 303)


@router.post("/brugere/{bruger_id}/aktiver", dependencies=[Depends(tjek_csrf)])
def aktiver_bruger(bruger_id: int, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    b = request.app.state.brugere
    den = b.hent_inkl_inaktive(bruger_id)
    _maa_rette(request, den)
    if not den:
        raise HTTPException(404)
    b.aktiver(bruger_id)
    besked(request, f"{den['navn']} er aktiv igen med samme adgang og samme kodeord som før.")
    return RedirectResponse("/brugere", 303)


@router.post("/brugere/{bruger_id}/deaktiver", dependencies=[Depends(tjek_csrf)])
def deaktiver_bruger(bruger_id: int, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    if bruger_id == bruger["id"]:
        besked(request, "Du kan ikke deaktivere dig selv.", "fejl")
    else:
        _maa_rette(request, request.app.state.brugere.hent_inkl_inaktive(bruger_id))
        request.app.state.brugere.deaktiver(bruger_id)
        besked(request, "Brugeren er deaktiveret. Fortryder du, så tryk Aktivér igen ud for navnet.")
    return RedirectResponse("/brugere", 303)
