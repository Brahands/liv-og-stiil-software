"""Log ind med Face ID (adgangsnøgler). En lille software-nøgle spiller telefonens rolle."""
import base64
import hashlib
import json
import os
import re

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from src.config import hent_indstillinger

KODE = "hemmeligt-kodeord"
ORIGIN = "https://ls.test"


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def fra_b64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class SoftwareNoegle:
    """Opfører sig som Face ID på en telefon: laver en nøgle og underskriver med den."""

    def __init__(self, rp_id="ls.test"):
        self.rp_id = rp_id
        self.privat = ec.generate_private_key(ec.SECP256R1())
        self.cid = os.urandom(16)
        self.taeller = 0
        self.user_handle = b""

    def _auth_data(self, flag: int, attesteret: bytes = b"") -> bytes:
        self.taeller += 1
        return hashlib.sha256(self.rp_id.encode()).digest() + bytes([flag]) + self.taeller.to_bytes(4, "big") + attesteret

    def opret(self, o: dict, origin=ORIGIN) -> dict:
        self.user_handle = fra_b64(o["user"]["id"])
        tal = self.privat.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: tal.x.to_bytes(32, "big"), -3: tal.y.to_bytes(32, "big")})
        attesteret = bytes(16) + len(self.cid).to_bytes(2, "big") + self.cid + cose
        auth = self._auth_data(0x01 | 0x04 | 0x40, attesteret)  # UP, UV, AT
        cdj = json.dumps({"type": "webauthn.create", "challenge": o["challenge"], "origin": origin}).encode()
        return {"id": b64(self.cid), "rawId": b64(self.cid), "type": "public-key",
                "response": {"clientDataJSON": b64(cdj),
                             "attestationObject": b64(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth}))},
                "clientExtensionResults": {}}

    def log_ind(self, o: dict, origin=ORIGIN, uv=True) -> dict:
        auth = self._auth_data(0x01 | (0x04 if uv else 0))
        cdj = json.dumps({"type": "webauthn.get", "challenge": o["challenge"], "origin": origin}).encode()
        sig = self.privat.sign(auth + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64(self.cid), "rawId": b64(self.cid), "type": "public-key",
                "response": {"clientDataJSON": b64(cdj), "authenticatorData": b64(auth), "signature": b64(sig),
                             "userHandle": b64(self.user_handle)},
                "clientExtensionResults": {}}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", ORIGIN)
    from src.app import lav_app
    a = lav_app(hent_indstillinger())
    a.state.brugere.opret("anette", "Anette", "personale", KODE)
    return a


def csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def klient(app):
    return TestClient(app, base_url=ORIGIN)


def test_slaa_til_og_log_ind(app):
    n = SoftwareNoegle()
    c = klient(app)
    r = c.get("/login")
    assert "Log ind med Face ID" in r.text
    r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "anette", "kodeord": KODE, "videre": "/"})
    assert "slå Face ID til" in r.text
    t = csrf(c.get("/konto").text)
    o = c.post("/konto/face-id/start", data={"csrf": t}).json()
    assert o["rp"]["id"] == "ls.test" and o["authenticatorSelection"]["userVerification"] == "required"
    r = c.post("/konto/face-id/gem", data={"csrf": t, "data": json.dumps(n.opret(o))})
    assert r.status_code == 200, r.text
    side = c.get("/konto").text
    assert "Face ID er slået til" in side and "Enheder med Face ID" in side
    assert "slå Face ID til" not in c.get("/").text

    # en ny browser uden session logger ind med ansigtet alene
    ny = klient(app)
    t = csrf(ny.get("/login?videre=/loyalitet").text)
    o = ny.post("/login/face-id/start", data={"csrf": t}).json()
    r = ny.post("/login/face-id", data={"csrf": t, "videre": "/loyalitet", "data": json.dumps(n.log_ind(o))})
    assert r.status_code == 200 and r.json() == {"videre": "/loyalitet"}
    assert ny.get("/loyalitet").status_code == 200
    noegle = app.state.adgangsnoegler.for_bruger(app.state.brugere.alle()[0]["id"])[0]
    assert noegle["sidst_brugt"] and noegle["taeller"] == n.taeller


def test_afvises(app):
    n = SoftwareNoegle()
    c = klient(app)
    r = c.get("/login")
    r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "anette", "kodeord": KODE, "videre": "/"})
    t = csrf(c.get("/konto").text)
    o = c.post("/konto/face-id/start", data={"csrf": t}).json()
    c.post("/konto/face-id/gem", data={"csrf": t, "data": json.dumps(n.opret(o))})

    def forsoeg(noegle, **kw):
        ny = klient(app)
        t = csrf(ny.get("/login").text)
        o = ny.post("/login/face-id/start", data={"csrf": t}).json()
        r = ny.post("/login/face-id", data={"csrf": t, "data": json.dumps(noegle.log_ind(o, **kw))})
        return r.status_code, ny.get("/", follow_redirects=False).status_code

    assert forsoeg(SoftwareNoegle()) == (400, 303)          # ukendt nøgle
    assert forsoeg(n, origin="https://ondt.example") == (400, 303)  # forkert adresse
    assert forsoeg(n, uv=False) == (400, 303)               # uden ansigt/fingeraftryk
    # uden CSRF-nøgle
    ny = klient(app)
    ny.get("/login")
    assert ny.post("/login/face-id/start", data={}).status_code == 400
    # deaktiveret bruger kan ikke logge ind med Face ID
    aid = app.state.brugere.alle()[0]["id"]
    app.state.brugere.deaktiver(aid)
    assert forsoeg(n) == (400, 303)


def test_slaa_fra(app):
    n = SoftwareNoegle()
    c = klient(app)
    r = c.get("/login")
    c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "anette", "kodeord": KODE, "videre": "/"})
    t = csrf(c.get("/konto").text)
    o = c.post("/konto/face-id/start", data={"csrf": t}).json()
    c.post("/konto/face-id/gem", data={"csrf": t, "data": json.dumps(n.opret(o))})
    an = app.state.adgangsnoegler
    nid = an.for_bruger(1)[0]["id"]
    c.post(f"/konto/face-id/{nid}/slet", data={"csrf": t})
    assert an.for_bruger(1) == []
    # en administrator kan slå Face ID fra for en anden bruger (fx en mistet telefon)
    o = c.post("/konto/face-id/start", data={"csrf": t}).json()
    c.post("/konto/face-id/gem", data={"csrf": t, "data": json.dumps(SoftwareNoegle().opret(o))})
    app.state.brugere.opret("brian", "Brian", "ejer", KODE)
    admin = klient(app)
    r = admin.get("/login")
    r = admin.post("/login", data={"csrf": csrf(r.text), "brugernavn": "brian", "kodeord": KODE, "videre": "/brugere/1"})
    assert "Slå Face ID fra på alle enheder" in r.text
    admin.post("/brugere/1/face-id/slet", data={"csrf": csrf(r.text)})
    assert an.for_bruger(1) == []
