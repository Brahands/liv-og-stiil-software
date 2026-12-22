import base64
import hashlib
import io
import json
import shutil
import subprocess
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from src.config import hent_indstillinger

PASS_ID = "pass.dk.livogstiil.kundeklub"


@pytest.fixture
def ind(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "https://test")
    return hent_indstillinger()


@pytest.fixture
def app(ind):
    from src.app import lav_app
    a = lav_app(ind)
    a.state.wallet.baggrund = False
    return a


def falsk_apple(ops, tmp_path):
    """Laver en falsk 'Apple' (CA) og underskriver anmodningsfilen, ligesom Apple gør."""
    ca_noegle = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nu = datetime.now(timezone.utc)
    ca_navn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Falsk WWDR")])
    ca = (x509.CertificateBuilder().subject_name(ca_navn).issuer_name(ca_navn).public_key(ca_noegle.public_key())
          .serial_number(1).not_valid_before(nu - timedelta(days=1)).not_valid_after(nu + timedelta(days=365))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .sign(ca_noegle, hashes.SHA256()))
    csr = x509.load_pem_x509_csr(ops.apple_anmodning())
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.USER_ID, PASS_ID),
                                     x509.NameAttribute(NameOID.COMMON_NAME, f"Pass Type ID: {PASS_ID}"),
                                     x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "TEAM123456")]))
            .issuer_name(ca_navn).public_key(csr.public_key()).serial_number(2)
            .not_valid_before(nu - timedelta(days=1)).not_valid_after(nu + timedelta(days=365))
            .sign(ca_noegle, hashes.SHA256()))
    info = ops.gem_apple_certifikat(cert.public_bytes(serialization.Encoding.DER))
    ops.gem_wwdr(ca.public_bytes(serialization.Encoding.DER))
    (tmp_path / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    return info


def nyt_medlem(app, navn="Helle Jensen"):
    k = app.state.klub
    mid = k.opret_medlem(navn, "20304050", None, status="afventer", oprettet_af="test")
    k.aktiver(mid, {"medlem": True}, "test")
    return k.hent(mid)


def test_apple_kort_underskrevet_og_opdateres(app, tmp_path, monkeypatch):
    w = app.state.wallet
    assert not w.ops.apple_klar
    info = falsk_apple(w.ops, tmp_path)
    assert info["pass_type_id"] == PASS_ID and info["team_id"] == "TEAM123456"
    assert w.ops.apple_klar
    m = nyt_medlem(app)
    app.state.klub.registrer_koeb(m["id"], 80000, "test")  # 2 klip

    c = TestClient(app, base_url="https://testserver")
    assert "Læg i Apple Wallet" in c.get(f"/k/{m['side_token']}").text
    r = c.get(f"/k/{m['side_token']}/wallet/apple.pkpass")
    assert r.status_code == 200 and r.headers["content-type"] == "application/vnd.apple.pkpass"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    navne = set(z.namelist())
    assert {"pass.json", "manifest.json", "signature", "icon.png", "logo.png", "strip@2x.png"} <= navne
    manifest = json.loads(z.read("manifest.json"))
    for navn, sha in manifest.items():
        assert hashlib.sha1(z.read(navn)).hexdigest() == sha
    pas = json.loads(z.read("pass.json"))
    assert pas["passTypeIdentifier"] == PASS_ID and pas["teamIdentifier"] == "TEAM123456"
    assert pas["storeCard"]["headerFields"][0]["value"] == "2 af 10"
    assert pas["webServiceURL"] == "https://test/wallet/apple"
    assert pas["barcodes"][0]["message"].startswith("https://test/loyalitet/scan/")

    if shutil.which("openssl"):
        (tmp_path / "manifest.json").write_bytes(z.read("manifest.json"))
        (tmp_path / "signature").write_bytes(z.read("signature"))
        v = subprocess.run(["openssl", "smime", "-verify", "-binary", "-inform", "DER", "-in", str(tmp_path / "signature"),
                            "-content", str(tmp_path / "manifest.json"), "-CAfile", str(tmp_path / "ca.pem"),
                            "-purpose", "any", "-out", "/dev/null"], capture_output=True, text=True)
        assert v.returncode == 0, v.stderr

    assert not app.state.wallet.i_apple_wallet(m["id"])
    # Telefonen tilmelder sig
    serial, auth = pas["serialNumber"], f"ApplePass {pas['authenticationToken']}"
    sti = f"/wallet/apple/v1/devices/iphone1/registrations/{PASS_ID}/{serial}"
    assert c.post(sti, json={"pushToken": "abc"}).status_code == 401
    assert c.post(sti, json={"pushToken": "abc"}, headers={"Authorization": auth}).status_code == 201
    assert c.post(sti, json={"pushToken": "abc"}, headers={"Authorization": auth}).status_code == 200
    r = c.get(f"/wallet/apple/v1/devices/iphone1/registrations/{PASS_ID}")
    tag = r.json()["lastUpdated"]
    assert r.json()["serialNumbers"] == [serial]
    assert c.get(f"/wallet/apple/v1/devices/iphone1/registrations/{PASS_ID}?passesUpdatedSince={tag}").status_code == 204
    assert app.state.wallet.i_apple_wallet(m["id"])
    assert "Ligger i din Apple Wallet" in c.get(f"/k/{app.state.klub.hent(m['id'])['side_token']}").text

    # Et køb sender push, og telefonen får det nye kort
    push = []
    monkeypatch.setattr(w, "_apns_push", lambda tokens: push.append(tokens))
    app.state.klub.registrer_koeb(m["id"], 35000, "test")
    assert push == [["abc"]]
    r = c.get(f"/wallet/apple/v1/devices/iphone1/registrations/{PASS_ID}?passesUpdatedSince={tag}")
    assert r.json()["serialNumbers"] == [serial]
    r = c.get(f"/wallet/apple/v1/passes/{PASS_ID}/{serial}", headers={"Authorization": auth})
    nyt = json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("pass.json"))
    assert nyt["storeCard"]["headerFields"][0]["value"] == "3 af 10"

    # Ingen ændring, intet push
    app.state.wallet.daglig()
    assert len(push) == 1

    # Personalet scanner QR-koden: kræver login
    r = c.get(f"/loyalitet/scan/{serial}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")

    # Kunden sletter sig: kortet bliver ugyldigt og uden navn
    app.state.klub.slet_medlem(m["id"], "test")
    assert len(push) == 2
    r = c.get(f"/wallet/apple/v1/passes/{PASS_ID}/{serial}", headers={"Authorization": auth})
    slettet = json.loads(zipfile.ZipFile(io.BytesIO(r.content)).read("pass.json"))
    assert slettet["voided"] is True and "Helle" not in json.dumps(slettet)
    assert c.delete(sti, headers={"Authorization": auth}).status_code == 200
    assert w.pas_via_serial(serial) is None


def test_google_link_og_opdatering(app, monkeypatch):
    w = app.state.wallet
    noegle = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    konto = {"type": "service_account", "client_email": "wallet@test.iam.gserviceaccount.com", "private_key_id": "k1",
             "private_key": noegle.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                 serialization.NoEncryption()).decode()}
    assert w.ops.gem_google_konto(json.dumps(konto).encode()) == konto["client_email"]
    w.ops.saet("google_issuer_id", "3388000000012345678")
    assert w.ops.google_klar
    m = nyt_medlem(app)
    c = TestClient(app, base_url="https://testserver")
    r = c.get(f"/k/{m['side_token']}/wallet/google", follow_redirects=False)
    assert r.status_code == 303
    jwt = r.headers["location"].removeprefix("https://pay.google.com/gp/v/save/")
    hoved, krop, sig = jwt.split(".")
    pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))  # noqa: E731
    noegle.public_key().verify(pad(sig), f"{hoved}.{krop}".encode(), padding.PKCS1v15(), hashes.SHA256())
    claims = json.loads(pad(krop))
    obj = claims["payload"]["loyaltyObjects"][0]
    assert claims["aud"] == "google" and obj["accountName"] == "Helle Jensen"
    assert obj["loyaltyPoints"]["balance"]["string"] == "0 af 10"
    assert obj["classId"] == "3388000000012345678.livogstiil_kundeklub"

    rettet = []
    monkeypatch.setattr(w, "_google_opdater", lambda pas, indhold: rettet.append(indhold["klip"]))
    app.state.klub.registrer_koeb(m["id"], 70000, "test")
    assert rettet == [2]
    assert c.get("/wallet/billeder/stempler-2.png").headers["content-type"] == "image/png"


def test_forkert_certifikat_afvises(app, tmp_path):
    from src.loyalitet.wallet import WalletFejl
    ops = app.state.wallet.ops
    with pytest.raises(WalletFejl):
        ops.gem_apple_certifikat(b"ikke et certifikat")
    ops.apple_anmodning()
    fremmed = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nu = datetime.now(timezone.utc)
    navn = x509.Name([x509.NameAttribute(NameOID.USER_ID, PASS_ID)])
    cert = (x509.CertificateBuilder().subject_name(navn).issuer_name(navn).public_key(fremmed.public_key())
            .serial_number(3).not_valid_before(nu).not_valid_after(nu + timedelta(days=1)).sign(fremmed, hashes.SHA256()))
    with pytest.raises(WalletFejl, match="passer ikke"):
        ops.gem_apple_certifikat(cert.public_bytes(serialization.Encoding.PEM))


def test_besked_til_wallet_kort_kun_med_samtykke(app, tmp_path, monkeypatch):
    w = app.state.wallet
    falsk_apple(w.ops, tmp_path)
    k = app.state.klub
    ja = nyt_medlem(app, "Helle Jensen")
    nej_id = k.opret_medlem("Pia Holm", "40506070", None, status="afventer", oprettet_af="test")
    k.aktiver(nej_id, {"medlem": True}, "test")
    k.saet_samtykke(ja["id"], "wallet_nyheder", True, "test")
    push = []
    monkeypatch.setattr(w, "_apns_push", lambda tokens: push.append(tokens))
    for mid, enhed in ((ja["id"], "iphone-ja"), (nej_id, "iphone-nej")):
        pas = w.pas_for(mid)
        w.apple_pkpass(pas)
        w.registrer_enhed(enhed, pas["serial"], f"token-{enhed}")
    assert w.modtagere() == 1
    assert w.send_besked("Husk kundeaften torsdag kl. 18", "Brian") == 1
    assert push == [["token-iphone-ja"]]
    z = zipfile.ZipFile(io.BytesIO(w.apple_pkpass(w.pas_for(ja["id"]))))
    bag = json.loads(z.read("pass.json"))["storeCard"]["backFields"][0]
    assert bag["key"] == "nyhed" and bag["changeMessage"] == "%@" and "torsdag" in bag["value"]
    z = zipfile.ZipFile(io.BytesIO(w.apple_pkpass(w.pas_for(nej_id))))
    assert "torsdag" not in z.read("pass.json").decode()
    from src.loyalitet.wallet import WalletFejl
    with pytest.raises(WalletFejl):
        w.send_besked("x" * 200, "Brian")
