"""Loyalitet: kundeklub med klippekort og gavekort.

Regler (aftalt med Brian 2026-12-13):
  * 1 klip pr. hele 350 kr i ét køb. Resten føres ikke videre (450 kr = 1 klip, 740 kr = 2 klip).
  * 10 klip giver automatisk et gavekort på 350 kr.
  * Klip og gavekort gælder i 12 måneder.
  * Returvarer fjerner klippene igen.
  * Et gavekort har et unikt nummer og kan kun indløses én gang.
  * Indløsning: tryk Indløs her OG modregn på kassen i DDD Retail (to manuelle trin).
"""
import hashlib
import logging
import hmac
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from ..config import Indstillinger
from ..db import Database, iso, nu, nu_iso, plus_maaneder
from ..integrationer.beskeder import UDBAKKE_SKEMA, Afsender

KLIP_GRAENSE_OERE = 35_000
log = logging.getLogger(__name__)
KLUBNR_START = 10000001
KLIP_TIL_GAVEKORT = 10
GAVEKORT_OERE = 35_000
GYLDIG_MAANEDER = 12
VILKAAR_VERSION = "2026-12-13"

SAMTYKKE_TYPER = {
    "medlem": "Medlem af kundeklubben (klip og gavekort)",
    "sms_status": "Sms om klip og gavekort",
    "mail_status": "E-mail om klip og gavekort",
    "sms_nyheder": "Nyheder og tilbud på sms",
    "mail_nyheder": "Nyheder og tilbud på mail",
    "wallet_nyheder": "Nyheder og tilbud på mit Wallet-kort (besked på telefonen)",
}

SKEMA = UDBAKKE_SKEMA + """
CREATE TABLE IF NOT EXISTS medlemmer (
    id INTEGER PRIMARY KEY,
    navn TEXT NOT NULL,
    mobil TEXT NOT NULL UNIQUE,
    email TEXT,
    status TEXT NOT NULL CHECK (status IN ('afventer','aktiv')),
    side_token TEXT NOT NULL UNIQUE,
    oprettet TEXT NOT NULL,
    oprettet_af TEXT NOT NULL,
    bekraeftet TEXT,
    sidst_aktiv TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS samtykke (
    id INTEGER PRIMARY KEY,
    medlem_id INTEGER REFERENCES medlemmer(id) ON DELETE SET NULL,
    type TEXT NOT NULL,
    givet INTEGER NOT NULL,
    kilde TEXT NOT NULL,
    vilkaar_version TEXT NOT NULL,
    tidspunkt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS koder (
    mobil TEXT NOT NULL,
    formaal TEXT NOT NULL,
    kode_hash TEXT NOT NULL,
    udloeber TEXT NOT NULL,
    forsoeg INTEGER NOT NULL DEFAULT 0,
    oprettet TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS koeb (
    id INTEGER PRIMARY KEY,
    medlem_id INTEGER REFERENCES medlemmer(id) ON DELETE CASCADE,
    beloeb_oere INTEGER NOT NULL CHECK (beloeb_oere > 0),
    retur_oere INTEGER NOT NULL DEFAULT 0,
    tidspunkt TEXT NOT NULL,
    bruger TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gavekort (
    id INTEGER PRIMARY KEY,
    kode TEXT NOT NULL UNIQUE,
    token TEXT NOT NULL UNIQUE,
    medlem_id INTEGER REFERENCES medlemmer(id) ON DELETE SET NULL,
    navn TEXT NOT NULL,
    beloeb_oere INTEGER NOT NULL,
    udstedt TEXT NOT NULL,
    udloeber TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('aktiv','indloest','annulleret')),
    indloest TEXT,
    indloest_af TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS klip (
    id INTEGER PRIMARY KEY,
    medlem_id INTEGER REFERENCES medlemmer(id) ON DELETE CASCADE,
    koeb_id INTEGER REFERENCES koeb(id) ON DELETE CASCADE,
    optjent TEXT NOT NULL,
    udloeber TEXT NOT NULL,
    gavekort_id INTEGER REFERENCES gavekort(id),
    fjernet TEXT
);
CREATE TABLE IF NOT EXISTS haendelser (
    id INTEGER PRIMARY KEY,
    medlem_id INTEGER REFERENCES medlemmer(id) ON DELETE CASCADE,
    tekst TEXT NOT NULL,
    bruger TEXT NOT NULL,
    tidspunkt TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_klip_medlem ON klip(medlem_id);
CREATE INDEX IF NOT EXISTS ix_koeb_medlem ON koeb(medlem_id);
CREATE INDEX IF NOT EXISTS ix_gavekort_medlem ON gavekort(medlem_id);
"""

KODE_ALFABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # uden 0/O og 1/I, så koden er let at læse op


class KlubFejl(Exception):
    """Fejl, der kan vises direkte til brugeren."""


def normaliser_mobil(tekst: str) -> str:
    tal = re.sub(r"[^\d+]", "", tekst or "")
    if tal.startswith("+"):
        tal = tal[1:]
    elif tal.startswith("00"):
        tal = tal[2:]
    if len(tal) == 8:
        tal = "45" + tal
    if not re.fullmatch(r"45\d{8}", tal):
        raise KlubFejl("Skriv et dansk mobilnummer med 8 cifre.")
    return tal


def vis_mobil(mobil: str) -> str:
    m = mobil[2:] if mobil.startswith("45") else mobil
    return " ".join(m[i:i + 2] for i in range(0, len(m), 2))


def klip_for_beloeb(oere: int) -> int:
    return max(oere, 0) // KLIP_GRAENSE_OERE


def kr_til_oere(tekst: str) -> int:
    t = (tekst or "").strip().replace(" ", "").replace("kr", "").replace(".", "").replace(",", ".")
    try:
        v = round(float(t) * 100)
    except ValueError:
        raise KlubFejl("Skriv beløbet i kroner, fx 450 eller 449,95.") from None
    if v <= 0 or v > 100_000_00:
        raise KlubFejl("Beløbet skal være mellem 1 og 100.000 kr.")
    return v


def navne(navn: str | None = None, fornavn: str | None = None, efternavn: str | None = None) -> tuple[str, str, str]:
    """(fulde navn, fornavn, efternavn). Formularerne har to felter; gamle kald giver ét samlet navn."""
    if fornavn is not None or efternavn is not None:
        f_, e_ = " ".join((fornavn or "").split()), " ".join((efternavn or "").split())
        if len(f_) < 2:
            raise KlubFejl("Skriv fornavn.")
        if len(e_) < 2:
            raise KlubFejl("Skriv efternavn.")
    else:
        hele = " ".join((navn or "").split())
        if len(hele) < 2:
            raise KlubFejl("Skriv et navn.")
        f_, _, e_ = hele.partition(" ")
    return f"{f_} {e_}".strip(), f_, e_


def navne_fra_form(form) -> dict:
    """Til kald som opret_medlem(**navne_fra_form(f), ...): virker med både fornavn/efternavn og ét navnefelt."""
    if "fornavn" in form or "efternavn" in form:
        return {"navn": None, "fornavn": str(form.get("fornavn", "")), "efternavn": str(form.get("efternavn", ""))}
    return {"navn": str(form.get("navn", ""))}


def fornavn(navn: str) -> str:
    return (navn or "").split(" ")[0]


@dataclass
class Status:
    klip: int
    mangler: int
    gavekort: list = field(default_factory=list)
    naeste_udloeb: str | None = None


class Klub:
    def __init__(self, ind: Indstillinger, db: Database | None = None):
        self.ind = ind
        self.db = db or Database(ind.data_dir / "loyalitet.db", SKEMA)
        self.afsender = Afsender(ind, self.db)
        with self.db.forbindelse() as c:
            kolonner = [r[1] for r in c.execute("PRAGMA table_info(medlemmer)")]
            for kol in ("kodeord_hash", "adresse", "fornavn", "efternavn", "postnr", "bynavn", "hjemmeskaerm"):
                if kol not in kolonner:
                    c.execute(f"ALTER TABLE medlemmer ADD COLUMN {kol} TEXT")
            # Kundeklubnummer: 8 cifre, fortløbende fra 10000001, bruges aldrig igen (heller ikke efter sletning)
            if "klubnr" not in kolonner:
                c.execute("ALTER TABLE medlemmer ADD COLUMN klubnr INTEGER")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS medlemmer_klubnr ON medlemmer(klubnr)")
            c.execute("CREATE TABLE IF NOT EXISTS klubnr_taeller (id INTEGER PRIMARY KEY CHECK (id=1), naeste INTEGER NOT NULL)")
            for r in c.execute("SELECT id FROM medlemmer WHERE klubnr IS NULL ORDER BY id").fetchall():
                c.execute("UPDATE medlemmer SET klubnr=? WHERE id=?", (self._naeste_klubnr(c), r["id"]))
            # Kunder fra før 22-12-2026 har kun ét navnefelt: første ord bliver fornavn, resten efternavn
            for r in c.execute("SELECT id, navn FROM medlemmer WHERE fornavn IS NULL").fetchall():
                f_, _, e_ = (r["navn"] or "").strip().partition(" ")
                c.execute("UPDATE medlemmer SET fornavn=?, efternavn=? WHERE id=?", (f_, e_.strip(), r["id"]))
            # Hvor klippene kommer fra: 'manuel' (tastet i appen), 'butik' (med bonnummer) og senere 'webshop'
            koeb_kol = [r[1] for r in c.execute("PRAGMA table_info(koeb)")]
            if "kilde" not in koeb_kol:
                c.execute("ALTER TABLE koeb ADD COLUMN kilde TEXT NOT NULL DEFAULT 'manuel'")
            if "bon_nr" not in koeb_kol:
                c.execute("ALTER TABLE koeb ADD COLUMN bon_nr TEXT")
            c.execute("CREATE TABLE IF NOT EXISTS login_forsoeg (medlem_id INTEGER NOT NULL, tidspunkt TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS kodeord_nulstil (token_hash TEXT PRIMARY KEY, medlem_id INTEGER NOT NULL, "
                      "udloeber TEXT NOT NULL, oprettet TEXT NOT NULL, brugt TEXT)")
        self.lyttere: list = []  # fx Wallet-kortene, der skal opdateres, når klip og gavekort ændrer sig

    def _aendret(self, medlem_id, slettet: bool = False) -> None:
        if not medlem_id:
            return
        for f in self.lyttere:
            try:
                f(medlem_id, slettet)
            except Exception:  # noqa: BLE001  en fejl i Wallet må aldrig stoppe et køb
                import logging
                logging.getLogger("liv-og-stiil").exception("Lytter fejlede")

    # ------------------------------------------------------------------ hjælpere
    def _link(self, sti: str) -> str:
        return f"{self.ind.base_url}{sti}"

    def _haendelse(self, c, medlem_id, tekst, bruger="system"):
        c.execute("INSERT INTO haendelser (medlem_id, tekst, bruger, tidspunkt) VALUES (?,?,?,?)",
                  (medlem_id, tekst, bruger, nu_iso()))

    def _ny_gavekortkode(self, c) -> str:
        while True:
            k = "".join(secrets.choice(KODE_ALFABET) for _ in range(8))
            kode = f"LS-{k[:4]}-{k[4:]}"
            if not c.execute("SELECT 1 FROM gavekort WHERE kode=?", (kode,)).fetchone():
                return kode

    # ------------------------------------------------------------------ medlemmer
    def hent(self, medlem_id: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM medlemmer WHERE id=?", (medlem_id,)).fetchone()

    def hent_via_token(self, token: str):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM medlemmer WHERE side_token=?", (token,)).fetchone()

    def hent_via_mobil(self, mobil: str):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM medlemmer WHERE mobil=?", (mobil,)).fetchone()

    def hent_via_email(self, email: str):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM medlemmer WHERE email=? COLLATE NOCASE ORDER BY sidst_aktiv DESC LIMIT 1",
                             ((email or "").strip().lower(),)).fetchone()

    MIN_SOEG = 3

    def soeg(self, q: str, graense: int = 200):
        """Søger først fra 3 tegn, så personalet ikke ser hele kundelisten på én gang.
        Bogstaver findes hvor som helst i navnet eller e-mailen ("ras" finder Rasmussen, "sen" alle -sen).
        Flere ord skal alle passe ("an ras" finder Anette Rasmussen). Tal søges i mobilnummeret og kundeklubnummeret."""
        q = (q or "").strip()
        if len(q.replace(" ", "")) < self.MIN_SOEG:
            return []
        with self.db.forbindelse() as c:
            cifre = re.sub(r"\D", "", q)
            if len(cifre) >= self.MIN_SOEG and not re.search(r"[^\d\s+]", q):
                return c.execute("SELECT * FROM medlemmer WHERE mobil LIKE ? OR CAST(klubnr AS TEXT) LIKE ? ORDER BY navn LIMIT ?",
                                 (f"%{cifre}%", f"%{cifre}%", graense)).fetchall()
            ord_ = q.lower().split()
            where = " AND ".join(["(lower(navn) LIKE ? OR lower(COALESCE(email,'')) LIKE ?)"] * len(ord_))
            args = [a for o in ord_ for a in (f"%{o}%", f"%{o}%")]
            return c.execute(f"SELECT * FROM medlemmer WHERE {where} ORDER BY navn LIMIT ?", (*args, graense)).fetchall()

    def opret_testkunder(self) -> int:
        """Kun i testmiljøet: opretter opdigtede kunder med forskellige klip, så søgning og lister kan prøves."""
        if not self.ind.er_test:
            raise KlubFejl("Testkunder kan kun oprettes i testmiljøet.")
        fornavne = ["Anette", "Brian", "Helle", "Mette", "Susanne", "Hanne", "Lone", "Pia", "Tina", "Karin",
                    "Lene", "Charlotte", "Annette", "Bente", "Dorthe", "Jane", "Maria", "Louise", "Camilla", "Rikke"]
        efternavne = ["Rasmussen", "Jensen", "Nielsen", "Hansen", "Pedersen", "Andersen", "Christensen", "Larsen",
                      "Sørensen", "Madsen", "Kristensen", "Olsen", "Thomsen", "Poulsen", "Johansen", "Møller"]
        antal = 0
        for i in range(60):
            navn = f"{fornavne[i % len(fornavne)]} {efternavne[(i * 7) % len(efternavne)]}"
            mobil = f"4599{i:06d}"
            if self.hent_via_mobil(mobil):
                continue
            mid = self.opret_medlem(navn, mobil, None, status="afventer", oprettet_af="testkunde")
            self.aktiver(mid, {"medlem": True}, "testkunde")
            for _ in range(i % 7):
                self.registrer_koeb(mid, 40000, "testkunde")
            antal += 1
        return antal

    @staticmethod
    def _naeste_klubnr(c) -> int:
        """Tager næste kundeklubnummer. Tælleren går kun op, så et slettet nummer aldrig gives videre."""
        r = c.execute("SELECT naeste FROM klubnr_taeller WHERE id=1").fetchone()
        hoejeste = c.execute("SELECT MAX(klubnr) FROM medlemmer").fetchone()[0] or 0
        nr = max(r["naeste"] if r else KLUBNR_START, hoejeste + 1, KLUBNR_START)
        c.execute("INSERT INTO klubnr_taeller (id, naeste) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET naeste=excluded.naeste",
                  (nr + 1,))
        return nr

    def opret_medlem(self, navn: str | None, mobil: str, email: str | None, *, status: str, oprettet_af: str,
                     fornavn: str | None = None, efternavn: str | None = None) -> int:
        navn, fornavn_, efternavn_ = navne(navn, fornavn, efternavn)
        mobil = normaliser_mobil(mobil)
        email = (email or "").strip().lower() or None
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise KlubFejl("E-mailadressen ser forkert ud.")
        with self.db.transaktion() as c:
            if c.execute("SELECT 1 FROM medlemmer WHERE mobil=?", (mobil,)).fetchone():
                raise KlubFejl("Der findes allerede et medlem med det mobilnummer.")
            self._tjek_email_fri(c, email, None)
            t = nu_iso()
            cur = c.execute(
                "INSERT INTO medlemmer (navn, fornavn, efternavn, mobil, email, status, side_token, oprettet, oprettet_af, sidst_aktiv, klubnr)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (navn, fornavn_, efternavn_, mobil, email, status, secrets.token_urlsafe(24), t, oprettet_af, t, self._naeste_klubnr(c)),
            )
            self._haendelse(c, cur.lastrowid, f"Oprettet ({'af personale' if status == 'afventer' else 'selv via tilmelding'})", oprettet_af)
            return cur.lastrowid

    def opdater_kontakt(self, medlem_id: int, navn: str | None, email: str | None, bruger: str, adresse: str | None = None,
                        fornavn: str | None = None, efternavn: str | None = None,
                        postnr: str | None = None, bynavn: str | None = None) -> None:
        """adresse/postnr/bynavn=None lader dem være, som de er."""
        if postnr is not None:
            postnr = re.sub(r"\s", "", postnr)
            if postnr and not re.fullmatch(r"\d{4}", postnr):
                raise KlubFejl("Postnummeret skal være 4 cifre.")
        email = (email or "").strip().lower() or None
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise KlubFejl("E-mailadressen ser forkert ud.")
        navn, fornavn_, efternavn_ = navne(navn, fornavn, efternavn)
        with self.db.transaktion() as c:
            self._tjek_email_fri(c, email, medlem_id)
            c.execute("UPDATE medlemmer SET navn=?, fornavn=?, efternavn=?, email=? WHERE id=?",
                      (navn, fornavn_, efternavn_, email, medlem_id))
            if adresse is not None:
                c.execute("UPDATE medlemmer SET adresse=? WHERE id=?", (adresse.strip()[:200] or None, medlem_id))
            if postnr is not None:
                c.execute("UPDATE medlemmer SET postnr=? WHERE id=?", (postnr or None, medlem_id))
            if bynavn is not None:
                c.execute("UPDATE medlemmer SET bynavn=? WHERE id=?", (" ".join(bynavn.split())[:80] or None, medlem_id))
            self._haendelse(c, medlem_id, "Kontaktoplysninger rettet", bruger)
        self._aendret(medlem_id)

    def skift_mobil(self, medlem_id: int, ny_mobil: str) -> None:
        """Kalds først, når kunden har bekræftet det nye nummer med en kode."""
        with self.db.transaktion() as c:
            if c.execute("SELECT 1 FROM medlemmer WHERE mobil=? AND id<>?", (ny_mobil, medlem_id)).fetchone():
                raise KlubFejl("Nummeret bruges allerede af et andet medlem.")
            gammel = c.execute("SELECT mobil FROM medlemmer WHERE id=?", (medlem_id,)).fetchone()[0]
            c.execute("UPDATE medlemmer SET mobil=? WHERE id=?", (ny_mobil, medlem_id))
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='aftentilmeldinger'").fetchone():
                c.execute("UPDATE aftentilmeldinger SET mobil=? WHERE mobil=?", (ny_mobil, gammel))
            self._haendelse(c, medlem_id, "Mobilnummer skiftet af kunden (bekræftet med kode)", "kunde")

    # ------------------------------------------------------------------ kodeord til kundeportalen
    def saet_kodeord(self, medlem_id: int, kodeord: str) -> None:
        from ..liv_og_stiil.brugere import hash_kodeord
        if len(kodeord or "") < 8:
            raise KlubFejl("Kodeordet skal være mindst 8 tegn.")
        with self.db.transaktion() as c:
            c.execute("UPDATE medlemmer SET kodeord_hash=? WHERE id=?", (hash_kodeord(kodeord), medlem_id))
            self._haendelse(c, medlem_id, "Kodeord oprettet/skiftet", "kunde")

    # Glemt kodeord: et link på e-mail eller sms (Brian 23-12-2026), gyldigt i 1 time og kun én gang.
    # Sms er lige så sikkert som mail her: mobilnummeret er bekræftet med en kode ved tilmeldingen.
    NULSTIL_TIMER = 1

    def send_nulstil(self, indtastet: str, kanal: str | None = None) -> None:
        """Sender et nulstillingslink, hvis e-mailen/mobilnummeret hører til et aktivt medlem: på mail, hvis der
        blev skrevet en e-mail, ellers på sms. Siger intet om, hvorvidt det gør (så ingen kan finde ud af, hvem der er medlem)."""
        indtastet = (indtastet or "").strip().lower()
        try:
            m = self.hent_via_email(indtastet) if "@" in indtastet else self.hent_via_mobil(normaliser_mobil(indtastet))
        except KlubFejl:
            m = None
        # Kunden vælger selv mail eller sms; linket går til den e-mail/det mobilnummer, vi har på kunden
        via_mail = (kanal == "mail") if kanal in ("mail", "sms") else ("@" in indtastet)
        if not m or m["status"] != "aktiv" or (via_mail and (not m["email"] or not self.afsender.mail_klar)):
            log.info("Glemt kodeord: intet sendt (%s)", "ukendt" if not m else f"medlem {m['id']} status={m['status']} "
                     f"mail={'ja' if m['email'] else 'nej'} kanal={'mail' if via_mail else 'sms'}")
            return
        token = secrets.token_urlsafe(32)
        with self.db.transaktion() as c:
            c.execute("DELETE FROM kodeord_nulstil WHERE udloeber < ?", (iso(nu() - timedelta(days=1)),))
            if c.execute("SELECT COUNT(*) FROM kodeord_nulstil WHERE medlem_id=? AND oprettet > ?",
                         (m["id"], iso(nu() - timedelta(hours=1)))).fetchone()[0] >= 3:
                return
            c.execute("INSERT INTO kodeord_nulstil (token_hash, medlem_id, udloeber, oprettet) VALUES (?,?,?,?)",
                      (hashlib.sha256(token.encode()).hexdigest(), m["id"], iso(nu() + timedelta(hours=self.NULSTIL_TIMER)), nu_iso()))
            self._haendelse(c, m["id"], f"Link til nyt kodeord sendt på {'e-mail' if via_mail else 'sms'}", "kunde")
        link = self._link(f"/k/nulstil/{token}")
        if not via_mail:
            self.afsender.sms(m["mobil"], f"Lav et nyt kodeord til Liv & Stiil kundeklub her (virker 1 time): {link}")
            return
        self.afsender.mail(m["email"], "Lav et nyt kodeord til Liv & Stiils kundeklub", (
            f"<p>Hej {fornavn(m['navn'])}</p><p>Du har bedt om at lave et nyt kodeord til din side i Liv &amp; Stiils kundeklub.</p>"
            f"<p><a href='{link}' style='display:inline-block;background:#1E1D1C;color:#F6F2EC;padding:12px 20px;"
            "border-radius:8px;text-decoration:none'>Lav et nyt kodeord</a></p>"
            "<p>Linket virker i 1 time og kun én gang.</p>"
            "<p style='font-size:12px;color:#666'>Har du ikke bedt om det, kan du se bort fra mailen. Dit kodeord er ikke ændret.</p>"))

    def nulstil_medlem(self, token: str):
        """Medlemmet bag et gyldigt, ubrugt link, ellers None."""
        with self.db.forbindelse() as c:
            r = c.execute("SELECT medlem_id FROM kodeord_nulstil WHERE token_hash=? AND brugt IS NULL AND udloeber > ?",
                          (hashlib.sha256((token or "").encode()).hexdigest(), nu_iso())).fetchone()
        m = self.hent(r["medlem_id"]) if r else None
        return m if m and m["status"] == "aktiv" else None

    def nulstil_kodeord(self, token: str, kodeord: str):
        m = self.nulstil_medlem(token)
        if not m:
            raise KlubFejl("Linket er udløbet eller allerede brugt. Bed om et nyt.")
        self.saet_kodeord(m["id"], kodeord)
        with self.db.forbindelse() as c:
            # Alle links til kunden holder op med at virke, og spærringen efter forkerte forsøg ophæves
            c.execute("UPDATE kodeord_nulstil SET brugt=? WHERE medlem_id=? AND brugt IS NULL", (nu_iso(), m["id"]))
            c.execute("DELETE FROM login_forsoeg WHERE medlem_id=?", (m["id"],))
        return m

    def fjern_kodeord(self, medlem_id: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE medlemmer SET kodeord_hash=NULL WHERE id=?", (medlem_id,))

    def log_ind_kodeord(self, indtastet: str, kodeord: str):
        """Mobil eller e-mail + kodeord. Højst 5 forkerte forsøg pr. kvarter pr. kunde."""
        from ..liv_og_stiil.brugere import tjek_kodeord
        indtastet = (indtastet or "").strip()
        try:
            m = self.hent_via_email(indtastet) if "@" in indtastet else self.hent_via_mobil(normaliser_mobil(indtastet))
        except KlubFejl:
            m = None
        if not m or not m["kodeord_hash"]:
            return None
        with self.db.forbindelse() as c:
            c.execute("DELETE FROM login_forsoeg WHERE tidspunkt < ?", (iso(nu() - timedelta(minutes=15)),))
            if c.execute("SELECT COUNT(*) FROM login_forsoeg WHERE medlem_id=?", (m["id"],)).fetchone()[0] >= 5:
                raise KlubFejl("For mange forkerte forsøg. Vent et kvarter, eller få en kode i stedet.")
            if tjek_kodeord(kodeord or "", m["kodeord_hash"]):
                c.execute("DELETE FROM login_forsoeg WHERE medlem_id=?", (m["id"],))
                return m
            c.execute("INSERT INTO login_forsoeg (medlem_id, tidspunkt) VALUES (?,?)", (m["id"], nu_iso()))
        return None

    def _tjek_email_fri(self, c, email: str | None, undtagen_id: int | None) -> None:
        """Samme e-mail må kun høre til ét medlem."""
        if not email:
            return
        r = c.execute("SELECT id FROM medlemmer WHERE email=? COLLATE NOCASE AND id IS NOT ?", (email, undtagen_id)).fetchone()
        if r:
            raise KlubFejl("E-mailadressen bruges allerede af et andet medlem.")

    def aktiver(self, medlem_id: int, samtykker: dict[str, bool], kilde: str) -> None:
        """Kunden har selv bekræftet med sms-kode eller bekræftelseslink."""
        if not samtykker.get("medlem"):
            raise KlubFejl("Du skal sige ja til at være medlem for at få klip og gavekort.")
        with self.db.transaktion() as c:
            c.execute("UPDATE medlemmer SET status='aktiv', bekraeftet=?, sidst_aktiv=? WHERE id=?",
                      (nu_iso(), nu_iso(), medlem_id))
            for typ, givet in samtykker.items():
                self._samtykke(c, medlem_id, typ, givet, kilde)
            self._haendelse(c, medlem_id, f"Medlemskab bekræftet af kunden ({kilde})", "kunde")

    # ------------------------------------------------------------------ samtykke
    def _samtykke(self, c, medlem_id: int, typ: str, givet: bool, kilde: str) -> None:
        if typ not in SAMTYKKE_TYPER:
            raise ValueError(typ)
        c.execute("INSERT INTO samtykke (medlem_id, type, givet, kilde, vilkaar_version, tidspunkt) VALUES (?,?,?,?,?,?)",
                  (medlem_id, typ, 1 if givet else 0, kilde, VILKAAR_VERSION, nu_iso()))

    def saet_samtykke(self, medlem_id: int, typ: str, givet: bool, kilde: str) -> None:
        with self.db.transaktion() as c:
            self._samtykke(c, medlem_id, typ, givet, kilde)
            self._haendelse(c, medlem_id, f"{SAMTYKKE_TYPER[typ]}: {'ja' if givet else 'nej'} ({kilde})", "kunde")
        self._aendret(medlem_id)

    def samtykker(self, medlem_id: int) -> dict[str, bool]:
        with self.db.forbindelse() as c:
            rows = c.execute(
                "SELECT type, givet FROM samtykke WHERE id IN (SELECT MAX(id) FROM samtykke WHERE medlem_id=? GROUP BY type)",
                (medlem_id,),
            ).fetchall()
        res = {t: False for t in SAMTYKKE_TYPER}
        res.update({r["type"]: bool(r["givet"]) for r in rows})
        return res

    def samtykkelog(self, medlem_id: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM samtykke WHERE medlem_id=? ORDER BY id DESC", (medlem_id,)).fetchall()

    # ------------------------------------------------------------------ sms-koder
    def _hash_kode(self, mobil: str, kode: str) -> str:
        return hmac.new(self.ind.secret_key.encode(), f"{mobil}:{kode}".encode(), hashlib.sha256).hexdigest()

    def send_kode(self, mobil: str, formaal: str, email: str | None = None) -> None:
        """Sender en engangskode på sms, eller på e-mail hvis email er givet."""
        with self.db.transaktion() as c:
            c.execute("DELETE FROM koder WHERE udloeber < ?", (nu_iso(),))
            antal = c.execute("SELECT COUNT(*) FROM koder WHERE mobil=? AND oprettet > ?",
                              (mobil, iso(nu() - timedelta(hours=1)))).fetchone()[0]
            if antal >= 5:
                raise KlubFejl("Der er sendt for mange koder til det nummer. Prøv igen om en time.")
            kode = f"{secrets.randbelow(1_000_000):06d}"
            c.execute("INSERT INTO koder (mobil, formaal, kode_hash, udloeber, oprettet) VALUES (?,?,?,?,?)",
                      (mobil, formaal, self._hash_kode(mobil, kode), iso(nu() + timedelta(minutes=10)), nu_iso()))
        # Kan mailen ikke sendes (fx fejl hos Microsoft), får kunden koden på sms i stedet
        if email and self.afsender.mail_klar and self.afsender.mail(email, f"Din kode til Liv & Stiil kundeklub: {kode}", (
                f"<p>Din kode til Liv &amp; Stiils kundeklub er</p><p style='font-size:28px;letter-spacing:4px'><b>{kode}</b></p>"
                "<p>Koden gælder i 10 minutter. Har du ikke bedt om den, kan du se bort fra mailen.</p>")):
            pass
        else:
            self.afsender.sms(mobil, f"Din kode til Liv & Stiil kundeklub er {kode}. Koden gælder i 10 minutter.")

    def tjek_kode(self, mobil: str, kode: str, formaal: str) -> bool:
        kode = re.sub(r"\D", "", kode or "")
        with self.db.transaktion() as c:
            r = c.execute("SELECT rowid, * FROM koder WHERE mobil=? AND formaal=? AND udloeber > ? ORDER BY oprettet DESC LIMIT 1",
                          (mobil, formaal, nu_iso())).fetchone()
            if not r or r["forsoeg"] >= 5:
                return False
            if hmac.compare_digest(r["kode_hash"], self._hash_kode(mobil, kode)):
                c.execute("DELETE FROM koder WHERE mobil=? AND formaal=?", (mobil, formaal))
                return True
            c.execute("UPDATE koder SET forsoeg = forsoeg + 1 WHERE rowid=?", (r["rowid"],))
            return False

    # ------------------------------------------------------------------ status
    def status(self, medlem_id: int) -> Status:
        with self.db.forbindelse() as c:
            return self._status(c, medlem_id)

    def _status(self, c, medlem_id: int) -> Status:
        t = nu_iso()
        r = c.execute("SELECT COUNT(*), MIN(udloeber) FROM klip WHERE medlem_id=? AND fjernet IS NULL "
                      "AND gavekort_id IS NULL AND udloeber > ?", (medlem_id, t)).fetchone()
        kort = c.execute("SELECT * FROM gavekort WHERE medlem_id=? AND status='aktiv' AND udloeber > ? ORDER BY udstedt",
                         (medlem_id, t)).fetchall()
        return Status(klip=r[0], mangler=KLIP_TIL_GAVEKORT - r[0], gavekort=kort, naeste_udloeb=r[1])

    def koebsliste(self, medlem_id: int):
        with self.db.forbindelse() as c:
            return c.execute(
                "SELECT k.*, (SELECT COUNT(*) FROM klip WHERE koeb_id=k.id AND fjernet IS NULL) AS klip "
                "FROM koeb k WHERE medlem_id=? ORDER BY tidspunkt DESC", (medlem_id,)).fetchall()

    def gavekort_for(self, medlem_id: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM gavekort WHERE medlem_id=? ORDER BY udstedt DESC", (medlem_id,)).fetchall()

    def haendelser(self, medlem_id: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM haendelser WHERE medlem_id=? ORDER BY id DESC LIMIT 100", (medlem_id,)).fetchall()

    # ------------------------------------------------------------------ køb og klip
    def registrer_koeb(self, medlem_id: int, beloeb_oere: int, bruger: str, bon_nr: str | None = None,
                       kilde: str | None = None) -> dict:
        """kilde: 'manuel' (uden bon), 'butik' (med bonnummer) eller 'webshop' (ordrenummer i bon_nr)."""
        bon_nr = re.sub(r"[^0-9A-Za-z-]", "", bon_nr or "")[:30] or None
        kilde = kilde or ("butik" if bon_nr else "manuel")
        nye_kort = []
        with self.db.transaktion() as c:
            m = c.execute("SELECT * FROM medlemmer WHERE id=?", (medlem_id,)).fetchone()
            if not m:
                raise KlubFejl("Kunden findes ikke.")
            t = nu()
            cur = c.execute("INSERT INTO koeb (medlem_id, beloeb_oere, tidspunkt, bruger, kilde, bon_nr) VALUES (?,?,?,?,?,?)",
                            (medlem_id, beloeb_oere, iso(t), bruger, kilde, bon_nr))
            antal = klip_for_beloeb(beloeb_oere)
            for _ in range(antal):
                c.execute("INSERT INTO klip (medlem_id, koeb_id, optjent, udloeber) VALUES (?,?,?,?)",
                          (medlem_id, cur.lastrowid, iso(t), iso(plus_maaneder(t, GYLDIG_MAANEDER))))
            c.execute("UPDATE medlemmer SET sidst_aktiv=? WHERE id=?", (iso(t), medlem_id))
            self._haendelse(c, medlem_id, f"Køb {beloeb_oere / 100:.2f} kr gav {antal} klip", bruger)
            nye_kort = self._udsted_gavekort_hvis_nok(c, m, bruger)
            status = self._status(c, medlem_id)
        self._aendret(medlem_id)
        kanal = self._besked_efter_koeb(m, antal, status, nye_kort, beloeb_oere, bon_nr)
        return {"klip": antal, "status": status, "nye_gavekort": nye_kort, "besked": kanal or "ingen"}

    def _udsted_gavekort_hvis_nok(self, c, m, bruger: str) -> list:
        nye = []
        while True:
            klip = c.execute("SELECT id FROM klip WHERE medlem_id=? AND fjernet IS NULL AND gavekort_id IS NULL "
                             "AND udloeber > ? ORDER BY udloeber LIMIT ?",
                             (m["id"], nu_iso(), KLIP_TIL_GAVEKORT)).fetchall()
            if len(klip) < KLIP_TIL_GAVEKORT:
                return nye
            t = nu()
            kode = self._ny_gavekortkode(c)
            cur = c.execute(
                "INSERT INTO gavekort (kode, token, medlem_id, navn, beloeb_oere, udstedt, udloeber, status)"
                " VALUES (?,?,?,?,?,?,?,'aktiv')",
                (kode, secrets.token_urlsafe(24), m["id"], m["navn"], GAVEKORT_OERE, iso(t),
                 iso(plus_maaneder(t, GYLDIG_MAANEDER))),
            )
            c.executemany("UPDATE klip SET gavekort_id=? WHERE id=?", [(cur.lastrowid, k["id"]) for k in klip])
            self._haendelse(c, m["id"], f"Gavekort {kode} på 350 kr udstedt", bruger)
            nye.append(c.execute("SELECT * FROM gavekort WHERE id=?", (cur.lastrowid,)).fetchone())

    def registrer_retur(self, koeb_id: int, retur_oere: int, bruger: str) -> dict:
        """Kunden returnerer varer for retur_oere fra et tidligere køb. Klip over det nye beløb fjernes."""
        with self.db.transaktion() as c:
            k = c.execute("SELECT * FROM koeb WHERE id=?", (koeb_id,)).fetchone()
            if not k:
                raise KlubFejl("Købet findes ikke.")
            ny_retur = k["retur_oere"] + retur_oere
            if ny_retur > k["beloeb_oere"]:
                raise KlubFejl("Der kan ikke returneres for mere end købet.")
            c.execute("UPDATE koeb SET retur_oere=? WHERE id=?", (ny_retur, koeb_id))
            maal = klip_for_beloeb(k["beloeb_oere"] - ny_retur)
            aktive = c.execute("SELECT * FROM klip WHERE koeb_id=? AND fjernet IS NULL ORDER BY gavekort_id IS NOT NULL, id",
                               (koeb_id,)).fetchall()
            fjern = aktive[: max(len(aktive) - maal, 0)]
            advarsel = None
            mangler_at_fjerne = 0
            for kl in fjern:
                c.execute("UPDATE klip SET fjernet=? WHERE id=?", (nu_iso(), kl["id"]))
                if kl["gavekort_id"]:
                    mangler_at_fjerne += 1
            # Klip, der allerede er brugt på et gavekort, modregnes i kundens andre ubrugte klip
            if mangler_at_fjerne:
                andre = c.execute("SELECT id FROM klip WHERE medlem_id=? AND fjernet IS NULL AND gavekort_id IS NULL "
                                  "ORDER BY optjent DESC LIMIT ?", (k["medlem_id"], mangler_at_fjerne)).fetchall()
                for a in andre:
                    c.execute("UPDATE klip SET fjernet=? WHERE id=?", (nu_iso(), a["id"]))
                rest = mangler_at_fjerne - len(andre)
                if rest:
                    advarsel = (f"{rest} klip fra dette køb er allerede brugt på et gavekort, og kunden har ikke "
                                "andre klip at trække fra. Overvej om gavekortet skal annulleres.")
            self._haendelse(c, k["medlem_id"], f"Retur {retur_oere / 100:.2f} kr på køb #{koeb_id}: {len(fjern)} klip fjernet", bruger)
        self._aendret(k["medlem_id"])
        return {"fjernet": len(fjern), "advarsel": advarsel}

    # ------------------------------------------------------------------ gavekort
    def gavekort_via_token(self, token: str):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM gavekort WHERE token=?", (token,)).fetchone()

    def gavekort_via_id(self, gid: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM gavekort WHERE id=?", (gid,)).fetchone()

    def aktive_gavekort(self, q: str = ""):
        with self.db.forbindelse() as c:
            sql = ("SELECT g.*, m.mobil FROM gavekort g LEFT JOIN medlemmer m ON m.id=g.medlem_id "
                   "WHERE g.status='aktiv' AND g.udloeber > ?")
            args: list = [nu_iso()]
            if q:
                sql += " AND (g.navn LIKE ? OR g.kode LIKE ? OR m.mobil LIKE ?)"
                args += [f"%{q}%", f"%{q.upper()}%", f"%{re.sub(r'[^0-9]', '', q) or 'x'}%"]
            return c.execute(sql + " ORDER BY g.udstedt", args).fetchall()

    def indloes(self, gavekort_id: int, bruger: str):
        """Indløser et gavekort præcis én gang. Returnerer gavekortet eller kaster KlubFejl."""
        with self.db.transaktion() as c:
            g = c.execute("SELECT * FROM gavekort WHERE id=?", (gavekort_id,)).fetchone()
            if not g:
                raise KlubFejl("Gavekortet findes ikke.")
            if g["status"] == "indloest":
                raise KlubFejl(f"Gavekortet {g['kode']} er allerede brugt ({g['indloest'][:10]}).")
            if g["status"] == "annulleret":
                raise KlubFejl(f"Gavekortet {g['kode']} er annulleret.")
            if g["udloeber"] <= nu_iso():
                raise KlubFejl(f"Gavekortet {g['kode']} er udløbet.")
            cur = c.execute("UPDATE gavekort SET status='indloest', indloest=?, indloest_af=? WHERE id=? AND status='aktiv'",
                            (nu_iso(), bruger, gavekort_id))
            if cur.rowcount != 1:
                raise KlubFejl("Gavekortet kunne ikke indløses. Prøv igen.")
            if g["medlem_id"]:
                c.execute("UPDATE medlemmer SET sidst_aktiv=? WHERE id=?", (nu_iso(), g["medlem_id"]))
                self._haendelse(c, g["medlem_id"], f"Gavekort {g['kode']} indløst", bruger)
            m = c.execute("SELECT * FROM medlemmer WHERE id=?", (g["medlem_id"],)).fetchone() if g["medlem_id"] else None
            status = self._status(c, m["id"]) if m else None
        self._aendret(g["medlem_id"])
        if m and self._maa_sende_sms(m):
            self.afsender.sms(m["mobil"], (
                f"Hej {fornavn(m['navn'])}. Dit gavekort {g['kode']} på 350 kr er nu brugt hos Liv & Stiil. "
                f"Tak fordi du handler hos os. Du har {status.klip} klip på dit nye kort. "
                f"Spørgsmål: {self.ind.mail_svar_til}"))
        return g

    def annuller_gavekort(self, gavekort_id: int, grund: str, bruger: str) -> None:
        with self.db.transaktion() as c:
            g = c.execute("SELECT * FROM gavekort WHERE id=? AND status='aktiv'", (gavekort_id,)).fetchone()
            if not g:
                raise KlubFejl("Kun aktive gavekort kan annulleres.")
            c.execute("UPDATE gavekort SET status='annulleret', note=? WHERE id=?", (grund, gavekort_id))
            if g["medlem_id"]:
                self._haendelse(c, g["medlem_id"], f"Gavekort {g['kode']} annulleret: {grund}", bruger)
        self._aendret(g["medlem_id"])

    # ------------------------------------------------------------------ beskeder
    def _maa_sende_sms(self, m) -> bool:
        """Sms om klip kun, hvis kunden selv har valgt sms (sms koster penge; mail er standard)."""
        return m["status"] == "aktiv" and self.samtykker(m["id"]).get("sms_status", False)

    def _mail_virker(self, m) -> bool:
        return bool(m["email"]) and self.afsender.mail_klar

    def _maa_sende_mail(self, m) -> bool:
        return m["status"] == "aktiv" and self._mail_virker(m) and self.samtykker(m["id"]).get("mail_status", False)

    def _mail_fod(self, m) -> str:
        return ("<p style='font-size:12px;color:#666'>Du får denne mail, fordi du er medlem af Liv &amp; Stiils kundeklub. "
                f"<a href='{self._link('/k/' + m['side_token'])}'>Se dine oplysninger eller afmeld</a>.</p>")

    def _afmeld_tekst(self, m) -> str:
        return f"Spørgsmål: {self.ind.mail_svar_til}. Afmeld: {self._link('/k/' + m['side_token'] + '/afmeld')}"

    def _besked_efter_koeb(self, m, antal: int, status: Status, nye_kort: list, beloeb_oere: int = 0,
                           bon_nr: str | None = None) -> str | None:
        if m["status"] != "aktiv":
            return None
        for g in nye_kort:
            self.send_gavekort(g, m)
        if nye_kort:
            return "gavekort"
        if self._maa_sende_mail(m):
            kr = f"{beloeb_oere / 100:,.0f}".replace(",", ".")
            self.afsender.mail(m["email"], f"Tak for dit køb: du har nu {status.klip} klip hos Liv & Stiil", (
                f"<p>Hej {fornavn(m['navn'])}</p><p>Tak for dit køb hos Liv &amp; Stiil. Vi har registreret et køb på "
                f"<b>{kr} kr</b>{f' (bon {bon_nr})' if bon_nr else ''}.</p><p>"
                + (f"Du fik {antal} klip og har nu <b>{status.klip} af {KLIP_TIL_GAVEKORT}</b>. " if antal
                   else f"Købet gav ingen klip denne gang (1 klip pr. hele 350 kr). Du har <b>{status.klip} af {KLIP_TIL_GAVEKORT}</b>. ")
                + f"Du mangler {status.mangler} klip til et gavekort på 350 kr.</p>"
                f"<p><a href='{self._link('/k/' + m['side_token'])}'>Se dine klip og køb</a></p>" + self._mail_fod(m)))
            return "mail"  # mail er nok; ingen sms oveni
        if not self._maa_sende_sms(m):
            return None
        self.afsender.sms(m["mobil"], (
            f"Hej {fornavn(m['navn'])}. Tak for dit køb hos Liv & Stiil. "
            + (f"Du fik {antal} klip og har nu {status.klip}. " if antal else f"Du har {status.klip} klip. ")
            + f"Du mangler {status.mangler} til et gavekort på 350 kr. "
            f"Se dine klip: {self._link('/k/' + m['side_token'])} {self._afmeld_tekst(m)}"))
        return "sms"

    def send_gavekort(self, g, m=None) -> None:
        m = m or (self.hent(g["medlem_id"]) if g["medlem_id"] else None)
        if not m or m["status"] != "aktiv":
            return
        link = self._link(f"/g/{g['token']}")
        # Gavekortet er selve fordelen ved klubben, så kunden får det altid: på sms, hvis mail ikke kan bruges
        if self._maa_sende_sms(m) or not self._mail_virker(m):
            self.afsender.sms(m["mobil"], (
                f"Hej {fornavn(m['navn'])}. Du har samlet 10 klip, og her er dit gavekort på 350 kr fra Liv & Stiil: "
                f"{link} Vis det i butikken. {self._afmeld_tekst(m)}"))
        if self._mail_virker(m) and (self._maa_sende_mail(m) or not self._maa_sende_sms(m)):
            from .gavekort_pdf import lav_pdf
            from ..db import dansk_tid
            html = (
                f"<p>Hej {m['navn']}</p><p>Her er dit gavekort fra Liv &amp; Stiil via din klippekortordning. "
                f"Du har samlet 10 klip, og gavekortet er på <b>350 kr</b>.</p>"
                f"<p><a href='{link}'>Se dit gavekort</a> og vis det i butikken. Det gælder til "
                f"{dansk_tid(g['udloeber'], True)}.</p><p>Kærlig hilsen<br>Liv &amp; Stiil</p>" + self._mail_fod(m))
            self.afsender.mail(m["email"], "Dit gavekort fra Liv & Stiil", html,
                               (f"gavekort-{g['kode']}.pdf", lav_pdf(g)))

    def send_bekraeftelse(self, m, kanal: str = "sms") -> None:
        """Personalet har oprettet kunden. Kunden skal selv bekræfte og vælge samtykker.
        kanal: 'sms' eller 'mail' (mail kræver en e-mailadresse)."""
        link = self._link('/k/' + m['side_token'] + '/bekraeft')
        if kanal == "mail" and m["email"] and self.afsender.mail_klar:
            self.afsender.mail(m["email"], "Bekræft dit medlemskab af Liv & Stiils kundeklub", (
                f"<p>Hej {fornavn(m['navn'])}</p><p>Du er skrevet op til Liv &amp; Stiils kundeklub i butikken. "
                "Med medlemskabet får du 1 klip for hver 350 kr, og 10 klip giver et gavekort på 350 kr.</p>"
                f"<p><a href='{link}' style='display:inline-block;background:#1E1D1C;color:#F6F2EC;padding:12px 20px;"
                "border-radius:8px;text-decoration:none'>Bekræft og vælg hvad du vil modtage</a></p>"
                "<p style='font-size:12px;color:#666'>Var det ikke dig, så se bort fra mailen. "
                "Ubekræftede oplysninger slettes automatisk efter 30 dage.</p>"))
            return
        self.afsender.sms(m["mobil"], (
            f"Hej {fornavn(m['navn'])}. Du er skrevet op til Liv & Stiils kundeklub. Bekræft og vælg, hvad du vil "
            f"modtage: {self._link('/k/' + m['side_token'] + '/bekraeft')} Var det ikke dig, så ignorer beskeden."))

    def udbakke(self, graense: int = 100):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM udbakke ORDER BY id DESC LIMIT ?", (graense,)).fetchall()

    # ------------------------------------------------------------------ GDPR
    def eksport(self, medlem_id: int) -> str:
        """Alle oplysninger om kunden som fil (dataportabilitet)."""
        return json.dumps(self.oplysninger(medlem_id), ensure_ascii=False, indent=2)

    def oplysninger(self, medlem_id: int) -> dict:
        """Alle oplysninger om kunden (indsigtsret)."""
        with self.db.forbindelse() as c:
            data = {
                "medlem": dict(c.execute("SELECT klubnr, navn, mobil, email, adresse, postnr, bynavn, kodeord_hash IS NOT NULL AS har_kodeord, status, oprettet, oprettet_af, bekraeftet, sidst_aktiv "
                                         "FROM medlemmer WHERE id=?", (medlem_id,)).fetchone() or {}),
                "samtykke": [dict(r) for r in c.execute("SELECT type, givet, kilde, vilkaar_version, tidspunkt FROM samtykke WHERE medlem_id=?", (medlem_id,))],
                "koeb": [dict(r) for r in c.execute("SELECT beloeb_oere, retur_oere, tidspunkt, kilde, bon_nr FROM koeb WHERE medlem_id=?", (medlem_id,))],
                "gavekort": [dict(r) for r in c.execute("SELECT kode, beloeb_oere, udstedt, udloeber, status, indloest FROM gavekort WHERE medlem_id=?", (medlem_id,))],
                "beskeder": [dict(r) for r in c.execute("SELECT kanal, emne, tekst, oprettet FROM udbakke WHERE modtager IN "
                                                        "(SELECT mobil FROM medlemmer WHERE id=? UNION SELECT email FROM medlemmer WHERE id=?)",
                                                        (medlem_id, medlem_id))],
            }
        return data

    def slet_medlem(self, medlem_id: int, kilde: str) -> None:
        """Sletter kunden. Gavekort beholdes anonymt, fordi de skal kunne dokumenteres i regnskabet."""
        with self.db.transaktion() as c:
            m = c.execute("SELECT * FROM medlemmer WHERE id=?", (medlem_id,)).fetchone()
            if not m:
                return
            c.execute("UPDATE gavekort SET navn='Slettet kunde', status=CASE WHEN status='aktiv' THEN 'annulleret' ELSE status END, "
                      "note=COALESCE(note,'') || ' Kunden slettet (' || ? || ')' WHERE medlem_id=?", (kilde, medlem_id))
            c.execute("DELETE FROM udbakke WHERE modtager IN (?, ?)", (m["mobil"], m["email"] or "-"))
            c.execute("DELETE FROM koder WHERE mobil=?", (m["mobil"],))
            c.execute("DELETE FROM medlemmer WHERE id=?", (medlem_id,))
            # Samtykkeloggen beholdes uden navn og nummer som dokumentation (medlem_id sættes til NULL)
            c.execute("INSERT INTO samtykke (medlem_id, type, givet, kilde, vilkaar_version, tidspunkt) VALUES (NULL,'medlem',0,?,?,?)",
                      (f"slettet: {kilde}", VILKAAR_VERSION, nu_iso()))
        self._aendret(medlem_id, slettet=True)

    def ryd_op(self) -> int:
        """Sletter kunder uden aktivitet i SLET_INAKTIVE_EFTER_MAANEDER og ubekræftede kunder efter 30 dage."""
        graense = iso(plus_maaneder(nu(), -self.ind.slet_inaktive_efter_maaneder))
        ubekraeftet = iso(nu() - timedelta(days=30))
        with self.db.forbindelse() as c:
            ids = [r[0] for r in c.execute(
                "SELECT id FROM medlemmer m WHERE (sidst_aktiv < ? OR (status='afventer' AND oprettet < ?)) "
                "AND NOT EXISTS (SELECT 1 FROM gavekort g WHERE g.medlem_id=m.id AND g.status='aktiv' AND g.udloeber > ?)",
                (graense, ubekraeftet, nu_iso()))]
            c.execute("DELETE FROM udbakke WHERE oprettet < ?", (iso(nu() - timedelta(days=90)),))
        for i in ids:
            self.slet_medlem(i, "automatisk oprydning")
        return len(ids)
