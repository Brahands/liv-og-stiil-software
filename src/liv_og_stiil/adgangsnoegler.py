"""Log ind med Face ID, Touch ID eller Windows Hello (adgangsnøgler / passkeys, WebAuthn).

En bruger logger først ind med kodeord og slår så Face ID til under "Min konto". Telefonen eller
computeren laver en adgangsnøgle, som kun virker på denne adresse (BASE_URL). Næste gang kan
brugeren trykke "Log ind med Face ID" på login-siden uden brugernavn og kodeord.

Ansigtet eller fingeraftrykket forlader aldrig enheden: appen gemmer kun nøglens offentlige del.
"""
import json
import logging
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from ..db import nu_iso
from ..web import besked, tjek_csrf, vis
from .brugere import kraev_rolle

log = logging.getLogger("liv-og-stiil.adgangsnoegler")

SKEMA = """
CREATE TABLE IF NOT EXISTS adgangsnoegler (
    id INTEGER PRIMARY KEY,
    bruger_id INTEGER NOT NULL REFERENCES brugere(id),
    credential_id BLOB NOT NULL UNIQUE,
    offentlig_noegle BLOB NOT NULL,
    taeller INTEGER NOT NULL DEFAULT 0,
    navn TEXT NOT NULL,
    oprettet TEXT NOT NULL,
    sidst_brugt TEXT
);
"""


class Adgangsnoegler:
    def __init__(self, db, base_url: str):
        self.db = db
        self.origin = base_url.rstrip("/")
        self.rp_id = urlparse(self.origin).hostname or "localhost"
        with db.forbindelse() as c:
            c.executescript(SKEMA)

    def for_bruger(self, bruger_id: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM adgangsnoegler WHERE bruger_id=? ORDER BY oprettet", (bruger_id,)).fetchall()

    def via_credential(self, credential_id: bytes):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM adgangsnoegler WHERE credential_id=?", (credential_id,)).fetchone()

    def gem(self, bruger_id: int, credential_id: bytes, offentlig: bytes, taeller: int, navn: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO adgangsnoegler (bruger_id, credential_id, offentlig_noegle, taeller, navn, oprettet) "
                      "VALUES (?,?,?,?,?,?)", (bruger_id, credential_id, offentlig, taeller, navn[:60], nu_iso()))

    def brugt(self, nid: int, taeller: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE adgangsnoegler SET taeller=?, sidst_brugt=? WHERE id=?", (taeller, nu_iso(), nid))

    def slet(self, bruger_id: int, nid: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("DELETE FROM adgangsnoegler WHERE id=? AND bruger_id=?", (nid, bruger_id))

    def slet_alle(self, bruger_id: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("DELETE FROM adgangsnoegler WHERE bruger_id=?", (bruger_id,))


def _an(request: Request) -> Adgangsnoegler:
    return request.app.state.adgangsnoegler


def _enhedsnavn(user_agent: str) -> str:
    ua = user_agent.lower()
    for noegle, navn in (("iphone", "iPhone"), ("ipad", "iPad"), ("android", "Android"), ("windows", "Windows-pc"),
                         ("macintosh", "Mac")):
        if noegle in ua:
            return navn
    return "Enhed"


async def _data(request: Request) -> tuple[dict, object]:
    """Svaret fra browseren kommer som feltet 'data' (JSON) i en formular med csrf, så den normale CSRF-kontrol gælder."""
    form = await request.form()
    try:
        return json.loads(str(form.get("data", ""))), form
    except ValueError:
        raise HTTPException(400, "Ugyldigt svar fra browseren.") from None


router = APIRouter()


@router.get("/konto")
def konto(request: Request, bruger=Depends(kraev_rolle())):
    return vis(request, "fundament/konto.html", noegler=_an(request).for_bruger(bruger["id"]))


@router.post("/konto/face-id/start", dependencies=[Depends(tjek_csrf)])
def registrer_start(request: Request, bruger=Depends(kraev_rolle())):
    an = _an(request)
    eksisterende = [PublicKeyCredentialDescriptor(id=bytes(n["credential_id"])) for n in an.for_bruger(bruger["id"])]
    opt = generate_registration_options(
        rp_id=an.rp_id, rp_name="Liv & Stiil", user_name=bruger["brugernavn"], user_display_name=bruger["navn"],
        user_id=f"ls-{bruger['id']}".encode(), exclude_credentials=eksisterende,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED))
    request.session["wa_reg"] = opt.challenge.hex()
    return JSONResponse(json.loads(options_to_json(opt)))


@router.post("/konto/face-id/gem", dependencies=[Depends(tjek_csrf)])
async def registrer_gem(request: Request, bruger=Depends(kraev_rolle())):
    an = _an(request)
    data, _ = await _data(request)
    udfordring = request.session.pop("wa_reg", None)
    if not udfordring:
        raise HTTPException(400, "Start forfra.")
    try:
        v = verify_registration_response(credential=data, expected_challenge=bytes.fromhex(udfordring),
                                         expected_rp_id=an.rp_id, expected_origin=an.origin,
                                         require_user_verification=True)
    except Exception as e:  # noqa: BLE001
        log.info("Face ID kunne ikke slås til for %s: %s", bruger["brugernavn"], e)
        return JSONResponse({"fejl": "Face ID kunne ikke slås til. Prøv igen."}, 400)
    an.gem(bruger["id"], v.credential_id, v.credential_public_key, v.sign_count,
           _enhedsnavn(request.headers.get("user-agent", "")))
    besked(request, "Face ID er slået til på denne enhed. Næste gang kan du logge ind med ansigtet.")
    return JSONResponse({"videre": "/konto"})


@router.post("/konto/face-id/{nid}/slet", dependencies=[Depends(tjek_csrf)])
def slet(nid: int, request: Request, bruger=Depends(kraev_rolle())):
    _an(request).slet(bruger["id"], nid)
    besked(request, "Enheden kan ikke længere logge ind med Face ID.")
    return RedirectResponse("/konto", 303)


@router.post("/login/face-id/start", dependencies=[Depends(tjek_csrf)])
def login_start(request: Request):
    an = _an(request)
    opt = generate_authentication_options(rp_id=an.rp_id, user_verification=UserVerificationRequirement.REQUIRED)
    request.session["wa_login"] = opt.challenge.hex()
    return JSONResponse(json.loads(options_to_json(opt)))


@router.post("/login/face-id", dependencies=[Depends(tjek_csrf)])
async def login(request: Request):
    an = _an(request)
    data, form = await _data(request)
    udfordring = request.session.pop("wa_login", None)
    fejl = JSONResponse({"fejl": "Face ID virkede ikke. Log ind med brugernavn og kodeord."}, 400)
    if not udfordring:
        return fejl
    try:
        noegle = an.via_credential(base64url_to_bytes(str(data.get("rawId") or data.get("id") or "")))
    except Exception:  # noqa: BLE001
        noegle = None
    bruger = request.app.state.brugere.hent(noegle["bruger_id"]) if noegle else None
    if not bruger:  # ukendt nøgle eller deaktiveret bruger
        return fejl
    try:
        v = verify_authentication_response(
            credential=data, expected_challenge=bytes.fromhex(udfordring), expected_rp_id=an.rp_id,
            expected_origin=an.origin, credential_public_key=bytes(noegle["offentlig_noegle"]),
            credential_current_sign_count=noegle["taeller"], require_user_verification=True)
    except Exception as e:  # noqa: BLE001
        log.info("Face ID-login afvist for %s: %s", bruger["brugernavn"], e)
        return fejl
    an.brugt(noegle["id"], v.new_sign_count)
    videre = str(form.get("videre") or "/")
    if not videre.startswith("/") or videre.startswith("//"):
        videre = "/"
    request.session.clear()
    request.session["bruger_id"] = bruger["id"]
    request.app.state.brugere.marker_login(bruger["id"])
    return JSONResponse({"videre": videre})
