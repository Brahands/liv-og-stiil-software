"""Loyalitet: klippekortet i Apple Wallet og Google Wallet.

Kunden trykker "Læg i Apple Wallet" eller "Læg i Google Wallet" på sin egen side. Kortet viser klip,
gavekort og en QR-kode, som personalet kan scanne for at åbne kunden. Når klip eller gavekort ændrer
sig, opdateres kortet på telefonen af sig selv:

  Apple:  appen sender et tomt push til Apple (APNs). Telefonen henter så det nye kort fra
          /wallet/apple/v1/... (Apples "web service"-protokol).
  Google: appen retter kortet direkte hos Google (Wallet REST API).

Opsætning (kun ejere) sker på /loyalitet/wallet. Nøgler og certifikater ligger i data/wallet/,
som aldrig kommer på GitHub.
"""
import base64
import hashlib
import io
import json
import logging
import secrets
import threading
import time
import zipfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID
from PIL import Image, ImageDraw

from ..db import dansk_tid, nu_iso
from .brand import LOGO_SORT, RGB
from .klub import KLIP_TIL_GAVEKORT, fornavn

log = logging.getLogger("liv-og-stiil.wallet")

WWDR_URL = "https://www.apple.com/certificateauthority/AppleWWDRCAG4.cer"
APNS_URL = "https://api.push.apple.com/3/device/"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_API = "https://walletobjects.googleapis.com/walletobjects/v1"
GOOGLE_SCOPE = "https://www.googleapis.com/auth/wallet_object.issuer"
MAKS_BESKED = 150
DESIGN_VERSION = 2  # hæv tallet, når kortets udseende ændres; så får alle telefoner det nye kort

SKEMA = """
CREATE TABLE IF NOT EXISTS wallet_pas (
    serial TEXT PRIMARY KEY,
    medlem_id INTEGER UNIQUE,
    auth_token TEXT NOT NULL,
    indhold_hash TEXT,
    opdateret INTEGER NOT NULL,
    google_gemt INTEGER NOT NULL DEFAULT 0,
    slettet INTEGER NOT NULL DEFAULT 0,
    oprettet TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wallet_enheder (
    enhed TEXT NOT NULL,
    serial TEXT NOT NULL REFERENCES wallet_pas(serial) ON DELETE CASCADE,
    push_token TEXT NOT NULL,
    oprettet TEXT NOT NULL,
    PRIMARY KEY (enhed, serial)
);
CREATE TABLE IF NOT EXISTS wallet_beskeder (
    id INTEGER PRIMARY KEY,
    tekst TEXT NOT NULL,
    sendt_af TEXT NOT NULL,
    modtagere INTEGER NOT NULL DEFAULT 0,
    oprettet TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wallet_indstillinger (
    noegle TEXT PRIMARY KEY,
    vaerdi TEXT NOT NULL
);
"""


class WalletFejl(Exception):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _rgb(navn: str) -> str:
    r, g, b = RGB[navn]
    return f"rgb({r}, {g}, {b})"


def _hex(navn: str) -> str:
    return "#%02X%02X%02X" % RGB[navn]


# ---------------------------------------------------------------------- billeder
def _hjerte(d: ImageDraw.ImageDraw, cx: float, cy: float, s: float, farve) -> None:
    """Et lille hjerte (som i logoet) med centrum (cx, cy) og bredde ca. 2*s."""
    r = s * 0.52
    d.ellipse((cx - s, cy - s * 0.75, cx - s + 2 * r, cy - s * 0.75 + 2 * r), fill=farve)
    d.ellipse((cx + s - 2 * r, cy - s * 0.75, cx + s, cy - s * 0.75 + 2 * r), fill=farve)
    d.polygon([(cx - s * 0.98, cy - s * 0.2), (cx + s * 0.98, cy - s * 0.2), (cx, cy + s * 0.95)], fill=farve)


@lru_cache(maxsize=64)
def stempelbillede(klip: int, bredde: int = 750, hoejde: int = 288) -> bytes:
    """Strimmel med 10 stempler i to rækker. Fyldte stempler er sorte med et champagne-hjerte,
    tomme har et diskret nummer. God luft til kanterne, så intet bliver skåret af i Wallet."""
    from .brand import pil_font
    skala = 4  # tegn stort og skaler ned, så kanterne bliver bløde
    W, H = bredde * skala, hoejde * skala
    im = Image.new("RGB", (W, H), RGB["sandbeige"])
    d = ImageDraw.Draw(im)
    pr_raekke = KLIP_TIL_GAVEKORT // 2
    margin = W * 0.12
    afst_x = (W - 2 * margin) / (pr_raekke - 1)
    r = min(afst_x * 0.27, H * 0.14)
    raekke_y = (H * 0.29, H * 0.71)
    tal = pil_font("Jost-Light.ttf", int(r * 0.75))
    linje = max(1, int(1.2 * skala * bredde / 375))
    for i in range(KLIP_TIL_GAVEKORT):
        raekke, kol = divmod(i, pr_raekke)
        cx, cy = margin + afst_x * kol, raekke_y[raekke]
        if i < klip:
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=RGB["sort"])
            _hjerte(d, cx, cy + r * 0.04, r * 0.42, RGB["champagne"])
        else:
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=RGB["offwhite"], outline=RGB["greige"], width=linje)
            d.text((cx, cy), str(i + 1), fill=(168, 153, 140), font=tal, anchor="mm")
    im = im.resize((bredde, hoejde), Image.LANCZOS)
    ud = io.BytesIO()
    im.save(ud, "PNG", optimize=True)
    return ud.getvalue()


@lru_cache(maxsize=16)
def ikon(stoerrelse: int, baggrund: str = "offwhite") -> bytes:
    skala = 4
    S = stoerrelse * skala
    im = Image.new("RGB", (S, S), RGB[baggrund])
    _hjerte(ImageDraw.Draw(im), S / 2, S / 2, S * 0.3, RGB["sort"])
    im = im.resize((stoerrelse, stoerrelse), Image.LANCZOS)
    ud = io.BytesIO()
    im.save(ud, "PNG", optimize=True)
    return ud.getvalue()


@lru_cache(maxsize=8)
def logo(maks_b: int, maks_h: int) -> bytes:
    with Image.open(LOGO_SORT) as im:
        im = im.convert("RGBA")
        im.thumbnail((maks_b, maks_h), Image.LANCZOS)
        ud = io.BytesIO()
        im.save(ud, "PNG", optimize=True)
        return ud.getvalue()


# ---------------------------------------------------------------------- opsætning
class Opsaetning:
    """Nøgler, certifikater og id'er til Apple og Google. Filerne ligger i data/wallet/."""

    def __init__(self, data_dir: Path, db):
        self.mappe = data_dir / "wallet"
        self.db = db

    # filer
    @property
    def apple_noegle(self) -> Path:
        return self.mappe / "apple-noegle.pem"

    @property
    def apple_cert(self) -> Path:
        return self.mappe / "apple-pass-certifikat.pem"

    @property
    def apple_wwdr(self) -> Path:
        return self.mappe / "apple-wwdr.pem"

    @property
    def google_konto(self) -> Path:
        return self.mappe / "google-tjenestekonto.json"

    def _skriv(self, sti: Path, data: bytes) -> None:
        self.mappe.mkdir(parents=True, exist_ok=True)
        sti.write_bytes(data)
        try:
            sti.chmod(0o600)
        except OSError:  # Windows
            pass

    def hent(self, noegle: str, standard: str = "") -> str:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT vaerdi FROM wallet_indstillinger WHERE noegle=?", (noegle,)).fetchone()
            return r[0] if r else standard

    def saet(self, noegle: str, vaerdi: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO wallet_indstillinger (noegle, vaerdi) VALUES (?,?) "
                      "ON CONFLICT(noegle) DO UPDATE SET vaerdi=excluded.vaerdi", (noegle, vaerdi))

    # Apple
    def _privat_noegle(self):
        if not self.apple_noegle.exists():
            noegle = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            self._skriv(self.apple_noegle, noegle.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        return serialization.load_pem_private_key(self.apple_noegle.read_bytes(), password=None)

    def apple_anmodning(self) -> bytes:
        """Anmodningsfilen (CSR), som uploades hos Apple. Den private nøgle bliver her på computeren."""
        csr = (x509.CertificateSigningRequestBuilder()
               .subject_name(x509.Name([
                   x509.NameAttribute(NameOID.COMMON_NAME, "Liv & Stiil Wallet"),
                   x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Liv & Stiil"),
                   x509.NameAttribute(NameOID.COUNTRY_NAME, "DK")]))
               .sign(self._privat_noegle(), hashes.SHA256()))
        return csr.public_bytes(serialization.Encoding.PEM)

    @staticmethod
    def _laes_cert(data: bytes) -> x509.Certificate:
        try:
            return x509.load_pem_x509_certificate(data) if b"-----BEGIN" in data else x509.load_der_x509_certificate(data)
        except ValueError as e:
            raise WalletFejl("Filen er ikke et certifikat. Det skal være filen pass.cer fra Apple.") from e

    def gem_apple_certifikat(self, data: bytes) -> dict:
        cert = self._laes_cert(data)
        if not self.apple_noegle.exists():
            raise WalletFejl("Hent først anmodningsfilen her på siden, og brug den hos Apple.")
        egen = self._privat_noegle().public_key().public_numbers()
        if cert.public_key().public_numbers() != egen:
            raise WalletFejl("Certifikatet passer ikke til anmodningsfilen fra denne computer. "
                             "Lav et nyt certifikat hos Apple med den anmodningsfil, du henter her.")
        info = self.cert_info(cert)
        if not info["pass_type_id"].startswith("pass."):
            raise WalletFejl("Det er ikke et Pass Type ID-certifikat. Vælg 'Pass Type ID Certificate' hos Apple.")
        self._skriv(self.apple_cert, cert.public_bytes(serialization.Encoding.PEM))
        return info

    def gem_wwdr(self, data: bytes) -> None:
        cert = self._laes_cert(data)
        self._skriv(self.apple_wwdr, cert.public_bytes(serialization.Encoding.PEM))

    def hent_wwdr(self) -> None:
        """Apples mellemcertifikat (WWDR G4) er offentligt. Hentes én gang fra apple.com."""
        if self.apple_wwdr.exists():
            return
        r = httpx.get(WWDR_URL, timeout=20, follow_redirects=True)
        r.raise_for_status()
        self.gem_wwdr(r.content)

    @staticmethod
    def cert_info(cert: x509.Certificate) -> dict:
        def felt(oid):
            v = cert.subject.get_attributes_for_oid(oid)
            return v[0].value if v else ""
        return {"pass_type_id": felt(NameOID.USER_ID), "team_id": felt(NameOID.ORGANIZATIONAL_UNIT_NAME),
                "udloeber": cert.not_valid_after_utc}

    def apple_info(self) -> dict | None:
        if not self.apple_cert.exists():
            return None
        return self.cert_info(self._laes_cert(self.apple_cert.read_bytes()))

    @property
    def apple_klar(self) -> bool:
        return self.apple_cert.exists() and self.apple_noegle.exists() and self.apple_wwdr.exists()

    # Google
    def gem_google_konto(self, data: bytes) -> str:
        try:
            konto = json.loads(data)
            assert konto.get("type") == "service_account" and konto["client_email"] and konto["private_key"]
            serialization.load_pem_private_key(konto["private_key"].encode(), password=None)
        except Exception as e:  # noqa: BLE001
            raise WalletFejl("Filen er ikke en nøglefil til en tjenestekonto fra Google Cloud (JSON).") from e
        self._skriv(self.google_konto, data)
        return konto["client_email"]

    def google_konto_data(self) -> dict | None:
        return json.loads(self.google_konto.read_text(encoding="utf-8")) if self.google_konto.exists() else None

    @property
    def google_issuer(self) -> str:
        return self.hent("google_issuer_id")

    @property
    def google_klar(self) -> bool:
        return bool(self.google_issuer) and self.google_konto.exists()


# ---------------------------------------------------------------------- selve kortene
class Wallet:
    def __init__(self, klub, baggrund: bool = True):
        self.klub = klub
        self.ind = klub.ind
        self.db = klub.db
        self.baggrund = baggrund  # test kører synkront
        with self.db.forbindelse() as c:
            c.executescript(SKEMA)
        self.ops = Opsaetning(self.ind.data_dir, self.db)
        self._google_token: tuple[str, float] | None = None
        self._laas = threading.Lock()
        klub.lyttere.append(self.aendret)

    # ---------------------------------------------------------------- pas-rækker
    def i_apple_wallet(self, medlem_id: int) -> bool:
        """Sandt, når mindst én iPhone/iPad har kortet: Wallet melder sig til, når kortet lægges ind, og fra, når det slettes."""
        with self.db.forbindelse() as c:
            return bool(c.execute("SELECT 1 FROM wallet_pas p JOIN wallet_enheder e ON e.serial=p.serial "
                                  "WHERE p.medlem_id=? AND p.slettet=0 LIMIT 1", (medlem_id,)).fetchone())

    def pas_for(self, medlem_id: int):
        with self.db.forbindelse() as c:
            r = c.execute("SELECT * FROM wallet_pas WHERE medlem_id=?", (medlem_id,)).fetchone()
            if r:
                return r
            serial = secrets.token_hex(16)
            c.execute("INSERT INTO wallet_pas (serial, medlem_id, auth_token, opdateret, oprettet) VALUES (?,?,?,?,?)",
                      (serial, medlem_id, secrets.token_urlsafe(24), int(time.time() * 1000), nu_iso()))
            return c.execute("SELECT * FROM wallet_pas WHERE serial=?", (serial,)).fetchone()

    def pas_via_serial(self, serial: str):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM wallet_pas WHERE serial=?", (serial,)).fetchone()

    def scan_link(self, serial: str) -> str:
        return f"{self.ind.base_url}/loyalitet/scan/{serial}"

    def _indhold(self, pas) -> dict:
        """Det, kortet viser. Bruges både til Apple, Google og til at se, om noget har ændret sig."""
        m = self.klub.hent(pas["medlem_id"]) if pas["medlem_id"] and not pas["slettet"] else None
        if not m:
            return {"slettet": True}
        s = self.klub.status(m["id"])
        nyhed = self.seneste_besked() if self.klub.samtykker(m["id"]).get("wallet_nyheder") else None
        return {"slettet": False, "design": DESIGN_VERSION, "navn": m["navn"], "klubnr": m["klubnr"],
                "nyhed": ({"id": nyhed["id"], "tekst": nyhed["tekst"]} if nyhed else None), "token": m["side_token"], "klip": s.klip,
                "gavekort": [{"kode": g["kode"], "token": g["token"], "udloeber": g["udloeber"]} for g in s.gavekort],
                "naeste_udloeb": s.naeste_udloeb}

    @staticmethod
    def _hash(indhold: dict) -> str:
        return hashlib.sha256(json.dumps(indhold, sort_keys=True).encode()).hexdigest()

    # ---------------------------------------------------------------- Apple: pass.json og .pkpass
    def _apple_json(self, pas, indhold: dict) -> dict:
        info = self.ops.apple_info() or {}
        d = {
            "formatVersion": 1,
            "passTypeIdentifier": info.get("pass_type_id", ""),
            "teamIdentifier": info.get("team_id", ""),
            "serialNumber": pas["serial"],
            "organizationName": "Liv & Stiil TEST" if self.ind.er_test else "Liv & Stiil",
            "description": "Klippekort i Liv & Stiils kundeklub" + (" (testmiljø)" if self.ind.er_test else ""),
            "backgroundColor": _rgb("offwhite"),
            "foregroundColor": _rgb("sort"),
            "labelColor": _rgb("daempet"),
            "sharingProhibited": True,
        }
        if self.ind.base_url.startswith("https://"):
            d["webServiceURL"] = f"{self.ind.base_url}/wallet/apple"
            d["authenticationToken"] = pas["auth_token"]
        if indhold["slettet"]:
            d["voided"] = True
            d["storeCard"] = {"secondaryFields": [{"key": "info", "label": "KUNDEKLUB", "value": "Medlemskabet er slettet"}],
                              "backFields": [{"key": "info", "label": "Liv & Stiil",
                                              "value": "Du er ikke længere med i kundeklubben. Du kan slette kortet fra Wallet."}]}
            return d
        g = indhold["gavekort"]
        d["barcodes"] = [{"format": "PKBarcodeFormatQR", "message": self.scan_link(pas["serial"]),
                          "messageEncoding": "iso-8859-1", "altText": "Vis koden ved kassen"}]
        bag = [
            {"key": "regler", "label": "Sådan virker kortet",
             "value": f"Du får 1 klip for hver hele 350 kr i et køb. {KLIP_TIL_GAVEKORT} klip giver et gavekort på 350 kr. "
                      "Klip og gavekort gælder i 12 måneder. Vis QR-koden ved kassen."},
            {"key": "side", "label": "Din side", "value": f"{self.ind.base_url}/k/{indhold['token']}",
             "attributedValue": f'<a href="{self.ind.base_url}/k/{indhold["token"]}">Se klip, gavekort og dine valg</a>'},
        ]
        for i, kort in enumerate(g):
            link = f"{self.ind.base_url}/g/{kort['token']}"
            bag.append({"key": f"gavekort{i}", "label": f"Gavekort {kort['kode']}", "value": link,
                        "attributedValue": f'<a href="{link}">Vis gavekortet</a> (gælder til {dansk_tid(kort["udloeber"], True)})'})
        bag.append({"key": "kontakt", "label": "Spørgsmål", "value": self.ind.mail_svar_til})
        if indhold.get("nyhed"):
            # Når teksten skifter, viser iPhonen den som en besked på låseskærmen (changeMessage)
            bag.insert(0, {"key": "nyhed", "label": "Nyt fra Liv & Stiil", "value": indhold["nyhed"]["tekst"],
                           "changeMessage": "%@"})
        d["storeCard"] = {
            "headerFields": [{"key": "klip", "label": "KLIP", "value": f"{indhold['klip']} af {KLIP_TIL_GAVEKORT}",
                              "changeMessage": "Dit klippekort: %@"}],
            "secondaryFields": [
                {"key": "navn", "label": "MEDLEM", "value": indhold["navn"]},
                {"key": "gavekort", "label": "GAVEKORT", "textAlignment": "PKTextAlignmentRight",
                 "value": (f"{len(g)} x 350 kr klar" if g else "Ingen endnu"), "changeMessage": "Gavekort: %@"},
            ],
            "auxiliaryFields": ([{"key": "klubnr", "label": "KUNDEKLUBNR.", "value": str(indhold.get("klubnr") or "")}]
                                + ([{"key": "udloeb", "label": "NÆSTE KLIP UDLØBER", "textAlignment": "PKTextAlignmentRight",
                                     "value": dansk_tid(indhold["naeste_udloeb"], True)}] if indhold["naeste_udloeb"] else [])),
            "backFields": bag,
        }
        return d

    def apple_pkpass(self, pas) -> bytes:
        if not self.ops.apple_klar:
            raise WalletFejl("Apple Wallet er ikke sat op endnu.")
        indhold = self._indhold(pas)
        filer = {
            "pass.json": json.dumps(self._apple_json(pas, indhold), ensure_ascii=False).encode(),
            "icon.png": ikon(29), "icon@2x.png": ikon(58), "icon@3x.png": ikon(87),
            "logo.png": logo(160, 50), "logo@2x.png": logo(320, 100), "logo@3x.png": logo(480, 150),
        }
        if not indhold["slettet"]:
            k = indhold["klip"]
            # Wallet viser strimlen i 375x144 punkter på et butikskort; samme format, så intet beskæres
            filer |= {"strip.png": stempelbillede(k, 375, 144), "strip@2x.png": stempelbillede(k, 750, 288),
                      "strip@3x.png": stempelbillede(k, 1125, 432)}
        manifest = json.dumps({n: hashlib.sha1(b).hexdigest() for n, b in filer.items()}).encode()
        cert = x509.load_pem_x509_certificate(self.ops.apple_cert.read_bytes())
        wwdr = x509.load_pem_x509_certificate(self.ops.apple_wwdr.read_bytes())
        signatur = (pkcs7.PKCS7SignatureBuilder().set_data(manifest)
                    .add_signer(cert, self.ops._privat_noegle(), hashes.SHA256())
                    .add_certificate(wwdr)
                    .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary]))
        ud = io.BytesIO()
        with zipfile.ZipFile(ud, "w", zipfile.ZIP_DEFLATED) as z:
            for navn, data in filer.items():
                z.writestr(navn, data)
            z.writestr("manifest.json", manifest)
            z.writestr("signature", signatur)
        self._gem_hash(pas["serial"], indhold)
        return ud.getvalue()

    def _gem_hash(self, serial: str, indhold: dict) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE wallet_pas SET indhold_hash=? WHERE serial=?", (self._hash(indhold), serial))

    # ---------------------------------------------------------------- Apple: web service
    def tjek_auth(self, serial: str, header: str | None):
        pas = self.pas_via_serial(serial)
        if not pas or not header or not secrets.compare_digest(header, f"ApplePass {pas['auth_token']}"):
            return None
        return pas

    def registrer_enhed(self, enhed: str, serial: str, push_token: str) -> bool:
        with self.db.forbindelse() as c:
            ny = not c.execute("SELECT 1 FROM wallet_enheder WHERE enhed=? AND serial=?", (enhed, serial)).fetchone()
            c.execute("INSERT INTO wallet_enheder (enhed, serial, push_token, oprettet) VALUES (?,?,?,?) "
                      "ON CONFLICT(enhed, serial) DO UPDATE SET push_token=excluded.push_token",
                      (enhed, serial, push_token, nu_iso()))
            return ny

    def afregistrer_enhed(self, enhed: str, serial: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("DELETE FROM wallet_enheder WHERE enhed=? AND serial=?", (enhed, serial))
            # Et slettet kort uden telefoner har ikke længere noget formål
            c.execute("DELETE FROM wallet_pas WHERE serial=? AND slettet=1 AND google_gemt=0 "
                      "AND NOT EXISTS (SELECT 1 FROM wallet_enheder WHERE serial=?)", (serial, serial))

    def opdaterede(self, enhed: str, siden: str | None) -> tuple[list[str], int]:
        try:
            graense = int(siden) if siden else 0
        except ValueError:
            graense = 0
        with self.db.forbindelse() as c:
            rk = c.execute("SELECT p.serial, p.opdateret FROM wallet_pas p JOIN wallet_enheder e ON e.serial=p.serial "
                           "WHERE e.enhed=? AND p.opdateret > ?", (enhed, graense)).fetchall()
        return [r["serial"] for r in rk], max((r["opdateret"] for r in rk), default=graense)

    def _apns_push(self, push_tokens: list[str]) -> None:
        info = self.ops.apple_info()
        if not info or not push_tokens:
            return
        with httpx.Client(http2=True, cert=(str(self.ops.apple_cert), str(self.ops.apple_noegle)), timeout=15) as h:
            for t in push_tokens:
                try:
                    r = h.post(APNS_URL + t, headers={"apns-topic": info["pass_type_id"]},
                               content=b"{}")
                    if r.status_code == 410:  # telefonen har fjernet kortet
                        with self.db.forbindelse() as c:
                            c.execute("DELETE FROM wallet_enheder WHERE push_token=?", (t,))
                    elif r.status_code != 200:
                        log.warning("Apple push svarede %s: %s", r.status_code, r.text[:200])
                except httpx.HTTPError:
                    log.exception("Apple push fejlede")

    # ---------------------------------------------------------------- Google
    def _google_signer(self, claims: dict) -> str:
        konto = self.ops.google_konto_data()
        noegle = serialization.load_pem_private_key(konto["private_key"].encode(), password=None)
        hoved = {"alg": "RS256", "typ": "JWT"}
        if konto.get("private_key_id"):
            hoved["kid"] = konto["private_key_id"]
        data = f"{_b64url(json.dumps(hoved).encode())}.{_b64url(json.dumps(claims, ensure_ascii=False).encode())}"
        return f"{data}.{_b64url(noegle.sign(data.encode(), padding.PKCS1v15(), hashes.SHA256()))}"

    def _google_klasse_id(self) -> str:
        # Testmiljøet får sin egen klasse, så en test aldrig ændrer de rigtige kunders kort hos Google
        return f"{self.ops.google_issuer}.livogstiil_kundeklub" + ("_test" if self.ind.er_test else "")

    def _google_klasse(self) -> dict:
        return {
            "id": self._google_klasse_id(),
            "issuerName": "Liv & Stiil",
            "programName": "Kundeklub (TEST)" if self.ind.er_test else "Kundeklub",
            "programLogo": {"sourceUri": {"uri": f"{self.ind.base_url}/wallet/billeder/ikon-660.png"},
                            "contentDescription": {"defaultValue": {"language": "da", "value": "Liv & Stiil"}}},
            "hexBackgroundColor": _hex("sandbeige"),
            "countryCode": "DK",
            "reviewStatus": "UNDER_REVIEW",
            "multipleDevicesAndHoldersAllowedStatus": "ONE_USER_ALL_DEVICES",
        }

    def _google_objekt(self, pas, indhold: dict) -> dict:
        o = {"id": f"{self.ops.google_issuer}.medlem_{pas['serial']}", "classId": self._google_klasse_id()}
        if indhold["slettet"]:
            return o | {"state": "INACTIVE", "accountName": "Slettet", "accountId": "-",
                        "textModulesData": [{"id": "info", "header": "Kundeklub", "body": "Medlemskabet er slettet."}]}
        g = indhold["gavekort"]
        tekster = [{"id": "regler", "header": "Sådan virker kortet",
                    "body": f"1 klip for hver hele 350 kr i et køb. {KLIP_TIL_GAVEKORT} klip giver et gavekort på 350 kr. "
                            "Klip og gavekort gælder i 12 måneder."}]
        if indhold["naeste_udloeb"]:
            tekster.append({"id": "udloeb", "header": "Næste klip udløber", "body": dansk_tid(indhold["naeste_udloeb"], True)})
        links = [{"id": "side", "uri": f"{self.ind.base_url}/k/{indhold['token']}", "description": "Min side i kundeklubben"}]
        links += [{"id": f"gavekort{i}", "uri": f"{self.ind.base_url}/g/{k['token']}", "description": f"Vis gavekort {k['kode']}"}
                  for i, k in enumerate(g)]
        return o | {
            "state": "ACTIVE",
            "accountName": indhold["navn"],
            "accountId": str(indhold.get("klubnr") or pas["serial"][:8].upper()),
            "loyaltyPoints": {"label": "Klip", "balance": {"string": f"{indhold['klip']} af {KLIP_TIL_GAVEKORT}"}},
            "secondaryLoyaltyPoints": {"label": "Gavekort", "balance": {"string": f"{len(g)} x 350 kr" if g else "Ingen endnu"}},
            "barcode": {"type": "QR_CODE", "value": self.scan_link(pas["serial"]), "alternateText": "Vis ved kassen"},
            "heroImage": {"sourceUri": {"uri": f"{self.ind.base_url}/wallet/billeder/stempler-{indhold['klip']}.png"}},
            "textModulesData": tekster,
            "linksModuleData": {"uris": links},
        }

    def google_link(self, pas) -> str:
        if not self.ops.google_klar:
            raise WalletFejl("Google Wallet er ikke sat op endnu.")
        indhold = self._indhold(pas)
        konto = self.ops.google_konto_data()
        claims = {"iss": konto["client_email"], "aud": "google", "typ": "savetowallet", "iat": int(time.time()),
                  "origins": [self.ind.base_url],
                  "payload": {"loyaltyClasses": [self._google_klasse()], "loyaltyObjects": [self._google_objekt(pas, indhold)]}}
        with self.db.forbindelse() as c:
            c.execute("UPDATE wallet_pas SET google_gemt=1 WHERE serial=?", (pas["serial"],))
        self._gem_hash(pas["serial"], indhold)
        return "https://pay.google.com/gp/v/save/" + self._google_signer(claims)

    def _google_adgang(self) -> str:
        if self._google_token and self._google_token[1] > time.time() + 60:
            return self._google_token[0]
        konto = self.ops.google_konto_data()
        t = int(time.time())
        assertion = self._google_signer({"iss": konto["client_email"], "scope": GOOGLE_SCOPE, "aud": GOOGLE_TOKEN_URL,
                                         "iat": t, "exp": t + 3600})
        r = httpx.post(GOOGLE_TOKEN_URL, data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                               "assertion": assertion}, timeout=15)
        r.raise_for_status()
        j = r.json()
        self._google_token = (j["access_token"], time.time() + int(j.get("expires_in", 3600)))
        return self._google_token[0]

    def _google_opdater(self, pas, indhold: dict) -> None:
        obj = self._google_objekt(pas, indhold)
        r = httpx.patch(f"{GOOGLE_API}/loyaltyObject/{obj['id']}", json=obj, timeout=15,
                        headers={"Authorization": f"Bearer {self._google_adgang()}"})
        if r.status_code == 404:  # kunden har aldrig gemt kortet
            return
        if r.status_code >= 400:
            log.warning("Google Wallet svarede %s: %s", r.status_code, r.text[:300])
            return
        if indhold.get("nyhed"):
            # Beskeden med notifikation. Samme id to gange afvises af Google, så den kommer kun én gang.
            n = indhold["nyhed"]
            httpx.post(f"{GOOGLE_API}/loyaltyObject/{obj['id']}/addMessage", timeout=15,
                       headers={"Authorization": f"Bearer {self._google_adgang()}"},
                       json={"message": {"id": f"nyhed{n['id']}", "header": "Nyt fra Liv & Stiil", "body": n["tekst"],
                                         "messageType": "TEXT_AND_NOTIFY"}})

    # ---------------------------------------------------------------- når noget ændrer sig
    def aendret(self, medlem_id: int, slettet: bool = False) -> None:
        """Kaldes af kundeklubben efter køb, retur, gavekort, navneændring og sletning."""
        with self.db.forbindelse() as c:
            pas = c.execute("SELECT * FROM wallet_pas WHERE medlem_id=?", (medlem_id,)).fetchone()
            if not pas:
                return
            if slettet:
                c.execute("UPDATE wallet_pas SET slettet=1, medlem_id=NULL WHERE serial=?", (pas["serial"],))
                pas = c.execute("SELECT * FROM wallet_pas WHERE serial=?", (pas["serial"],)).fetchone()
        self.opdater_pas(pas)

    def opdater_pas(self, pas) -> bool:
        indhold = self._indhold(pas)
        h = self._hash(indhold)
        if h == pas["indhold_hash"]:
            return False
        with self.db.forbindelse() as c:
            c.execute("UPDATE wallet_pas SET indhold_hash=?, opdateret=? WHERE serial=?",
                      (h, int(time.time() * 1000), pas["serial"]))
            tokens = [r[0] for r in c.execute("SELECT push_token FROM wallet_enheder WHERE serial=?", (pas["serial"],))]
        arbejde = []
        if tokens and self.ops.apple_klar:
            arbejde.append(lambda: self._apns_push(tokens))
        if pas["google_gemt"] and self.ops.google_klar:
            arbejde.append(lambda: self._google_opdater(pas, indhold))

        def koer():
            for a in arbejde:
                try:
                    a()
                except Exception:  # noqa: BLE001
                    log.exception("Wallet-opdatering fejlede")
        if arbejde:
            if self.baggrund:
                threading.Thread(target=koer, daemon=True).start()
            else:
                koer()
        return True

    # ---------------------------------------------------------------- beskeder til kortene
    def seneste_besked(self):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM wallet_beskeder ORDER BY id DESC LIMIT 1").fetchone()

    def beskeder(self, graense: int = 20):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM wallet_beskeder ORDER BY id DESC LIMIT ?", (graense,)).fetchall()

    def modtagere(self) -> int:
        """Antal kort hos kunder, der har sagt ja til nyheder i Wallet."""
        with self.db.forbindelse() as c:
            ids = [r[0] for r in c.execute("SELECT medlem_id FROM wallet_pas WHERE slettet=0 AND medlem_id IS NOT NULL "
                                           "AND (google_gemt=1 OR EXISTS (SELECT 1 FROM wallet_enheder e WHERE e.serial=wallet_pas.serial))")]
        return sum(1 for i in ids if self.klub.samtykker(i).get("wallet_nyheder"))

    def send_besked(self, tekst: str, af: str) -> int:
        tekst = " ".join((tekst or "").split())
        if len(tekst) < 5:
            raise WalletFejl("Skriv en besked.")
        if len(tekst) > MAKS_BESKED:
            raise WalletFejl(f"Beskeden må højst være {MAKS_BESKED} tegn, så den kan ses på låseskærmen.")
        antal = self.modtagere()
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO wallet_beskeder (tekst, sendt_af, modtagere, oprettet) VALUES (?,?,?,?)",
                      (tekst, af, antal, nu_iso()))
        self.daglig()  # alle kort med samtykke får den nye tekst og et push
        return antal

    def daglig(self) -> int:
        """Klip kan udløbe uden at nogen trykker på noget. Én gang i døgnet tjekkes alle kort."""
        with self.db.forbindelse() as c:
            alle = c.execute("SELECT * FROM wallet_pas").fetchall()
        return sum(1 for p in alle if self.opdater_pas(p))

    def status_tekst(self) -> dict:
        with self.db.forbindelse() as c:
            return {"pas": c.execute("SELECT COUNT(*) FROM wallet_pas WHERE slettet=0").fetchone()[0],
                    "iphones": c.execute("SELECT COUNT(DISTINCT enhed) FROM wallet_enheder").fetchone()[0],
                    "google": c.execute("SELECT COUNT(*) FROM wallet_pas WHERE google_gemt=1 AND slettet=0").fetchone()[0]}


def http_dato(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
