"""Butiksdata: dagsrapporter fra DDD Retail i butiksdata.db, og arkivering af PDF'erne i OneDrive.

Kilder til PDF'er:
- 'saclient': DDD's lokale program SaClient lægger hver bestilt rapport i C:\\SaClient\\download
  (fx P750727.pdf) med en lille styrefil i C:\\SaClient\\script (P750727.SCR). Appen kopierer filen,
  men rører aldrig ved SaClients egne filer, så DDD-portalen virker som før.
- 'upload': en PDF uploadet på siden DDD Retail.
- 'arkiv': Brians eksisterende bilag i OneDrive (læses kun, kopieres ikke).

Arkivet i OneDrive følger Brians system:
  ...\\DdD Kasse bilag\\regnskabsår 2026-2027\\2026-12\\19-12-2026.pdf
Regnskabsåret går 1/7-30/6. En eksisterende fil overskrives aldrig. Lukkedage (tom rapport) arkiveres ikke.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ..db import Database, nu_iso
from . import artikelrapport
from .finansrapport import Finansrapport, IkkeFinansrapport, laes_pdf

log = logging.getLogger(__name__)

SKEMA = """
CREATE TABLE IF NOT EXISTS dagsrapport (
    dato TEXT PRIMARY KEY,              -- YYYY-MM-DD
    lukket INTEGER NOT NULL DEFAULT 0,
    netto1_oere INTEGER NOT NULL DEFAULT 0,
    netto2_oere INTEGER NOT NULL DEFAULT 0,
    antal INTEGER NOT NULL DEFAULT 0,
    vareforbrug_oere INTEGER NOT NULL DEFAULT 0,
    bruttoavance_oere INTEGER NOT NULL DEFAULT 0,
    gavekort_udstedt_oere INTEGER NOT NULL DEFAULT 0,
    gavekort_indloest_oere INTEGER NOT NULL DEFAULT 0,
    kilde TEXT NOT NULL,                -- saclient / upload / arkiv
    arkiv_fil TEXT,                     -- stien i OneDrive, hvis filen ligger der
    opdateret TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS set_fil (
    noegle TEXT PRIMARY KEY,            -- filnavn|størrelse|ændret, så samme fil kun læses én gang
    set_tid TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artikel_rapport (
    maaned TEXT PRIMARY KEY,            -- YYYY-MM; den nyeste rapport for måneden erstatter den forrige
    fra TEXT NOT NULL,
    til TEXT NOT NULL,                  -- sidste dag med i tallene (måned til dato eller hele måneden)
    linjer INTEGER NOT NULL,
    netto_kr INTEGER NOT NULL,
    hentet TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artikel_salg (
    maaned TEXT NOT NULL REFERENCES artikel_rapport(maaned) ON DELETE CASCADE,
    lev INTEGER NOT NULL,
    vgr INTEGER NOT NULL,
    varenr TEXT NOT NULL,
    beskrivelse TEXT NOT NULL,
    webshop INTEGER NOT NULL,
    afsaetning INTEGER NOT NULL,
    netto_kr INTEGER NOT NULL,          -- inkl. moms
    netto_sa_kr INTEGER NOT NULL,
    ba_kr INTEGER NOT NULL,             -- bruttoavance, ekskl. moms
    ba_sa_kr INTEGER NOT NULL,
    ulag_ant INTEGER NOT NULL,          -- lager ved periodens slutning
    ulag_ant_sa INTEGER NOT NULL,
    ulag_bel_kr INTEGER NOT NULL,       -- lagerværdi, ekskl. moms
    ulag_bel_sa_kr INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS artikel_salg_maaned ON artikel_salg (maaned, lev);
CREATE TABLE IF NOT EXISTS navn (
    type TEXT NOT NULL,                 -- lev / vgr
    nr INTEGER NOT NULL,
    navn TEXT NOT NULL,
    PRIMARY KEY (type, nr)
);
CREATE TABLE IF NOT EXISTS bestilling (
    id INTEGER PRIMARY KEY,
    type TEXT NOT NULL,                 -- artikel
    fra TEXT NOT NULL,
    til TEXT NOT NULL,
    bestilt TEXT NOT NULL,
    modtaget TEXT,
    status TEXT NOT NULL DEFAULT 'venter'   -- venter / modtaget / udloebet
);
CREATE TABLE IF NOT EXISTS indstilling (
    noegle TEXT PRIMARY KEY,
    vaerdi TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS koersel (
    id INTEGER PRIMARY KEY,
    tid TEXT NOT NULL,
    type TEXT NOT NULL,                 -- robot / saclient / arkiv / upload
    status TEXT NOT NULL,               -- ok / fejl / login
    besked TEXT NOT NULL
);
"""


def regnskabsaar(d: date) -> int:
    """Startåret for regnskabsåret, som går 1/7-30/6."""
    return d.year if d.month >= 7 else d.year - 1


def arkiv_sti(rod: Path, d: date) -> Path:
    aar = regnskabsaar(d)
    return rod / f"regnskabsår {aar}-{aar + 1}" / f"{d:%Y-%m}" / f"{d:%d-%m-%Y}.pdf"


class Butiksdata:
    def __init__(self, data_dir: Path, kassebilag: Path | None, saclient: Path | None):
        self.db = Database(data_dir / "butiksdata.db", SKEMA)
        self.kassebilag = kassebilag
        self.saclient = saclient

    # ---------- indstillinger ----------
    def indstilling(self, noegle: str, standard: str = "") -> str:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT vaerdi FROM indstilling WHERE noegle=?", (noegle,)).fetchone()
        return r["vaerdi"] if r else standard

    def gem_indstilling(self, noegle: str, vaerdi: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO indstilling (noegle, vaerdi) VALUES (?,?) "
                      "ON CONFLICT(noegle) DO UPDATE SET vaerdi=excluded.vaerdi", (noegle, vaerdi))

    def rapport(self, d: date):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM dagsrapport WHERE dato=?", (d.isoformat(),)).fetchone()

    # ---------- artikelrapporter (leverandør-report på katalogniveau) ----------
    def gem_artikelrapport(self, r: artikelrapport.Artikelrapport) -> str:
        if (r.fra.year, r.fra.month) != (r.til.year, r.til.month) or r.fra.day != 1:
            raise artikelrapport.IkkeArtikelrapport(
                f"Perioden {r.fra:%d-%m-%Y} til {r.til:%d-%m-%Y} er ikke en måned (til dato). Den gemmes ikke.")
        maaned = f"{r.fra:%Y-%m}"
        with self.db.transaktion() as c:
            gammel = c.execute("SELECT til FROM artikel_rapport WHERE maaned=?", (maaned,)).fetchone()
            if gammel and gammel["til"] > r.til.isoformat():
                return f"{maaned}: der findes allerede nyere tal (til {gammel['til']}). Ikke gemt."
            c.execute("DELETE FROM artikel_salg WHERE maaned=?", (maaned,))
            c.execute("INSERT OR REPLACE INTO artikel_rapport (maaned, fra, til, linjer, netto_kr, hentet) "
                      "VALUES (?,?,?,?,?,?)", (maaned, r.fra.isoformat(), r.til.isoformat(), len(r.artikler),
                                               r.i_alt.get("netto", 0), nu_iso()))
            c.executemany(
                "INSERT INTO artikel_salg VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(maaned, a.lev, a.vgr, a.varenr, a.beskrivelse, int(a.webshop), a.tal["afsaetning"], a.tal["netto"],
                  a.tal["netto_sa"], a.tal["ba"], a.tal["ba_sa"], a.tal["ulag_ant"], a.tal["ulag_ant_sa"],
                  a.tal["ulag_bel"], a.tal["ulag_bel_sa"]) for a in r.artikler])
        self.marker_modtaget("artikel", r.fra, r.til)
        return f"{maaned}: {len(r.artikler)} artikler til og med {r.til:%d-%m-%Y} (nettooms. {r.i_alt.get('netto', 0):,} kr).".replace(",", ".")

    def artikel_maaneder(self) -> list:
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM artikel_rapport ORDER BY maaned DESC").fetchall()

    def gem_navne(self, type_: str, navne: dict[int, str]) -> None:
        with self.db.forbindelse() as c:
            c.executemany("INSERT INTO navn (type, nr, navn) VALUES (?,?,?) ON CONFLICT(type, nr) DO UPDATE SET "
                          "navn=excluded.navn", [(type_, nr, n) for nr, n in navne.items()])

    # ---------- bestillinger (langsomme rapporter) ----------
    def ny_bestilling(self, type_: str, fra: date, til: date) -> None:
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO bestilling (type, fra, til, bestilt) VALUES (?,?,?,?)",
                      (type_, fra.isoformat(), til.isoformat(), nu_iso()))

    def ventende(self, type_: str | None = None) -> list:
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM bestilling WHERE status='venter' AND (? IS NULL OR type=?) ORDER BY id",
                             (type_, type_)).fetchall()

    def bestillinger(self, antal: int = 30) -> list:
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM bestilling ORDER BY id DESC LIMIT ?", (antal,)).fetchall()

    def marker_modtaget(self, type_: str, fra: date, til: date) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE bestilling SET status='modtaget', modtaget=? WHERE status='venter' AND type=? "
                      "AND fra=? AND til=?", (nu_iso(), type_, fra.isoformat(), til.isoformat()))

    def udloeb_gamle(self, timer: int = 3) -> int:
        graense = (datetime.now(timezone.utc) - timedelta(hours=timer)).isoformat(timespec="seconds")
        with self.db.forbindelse() as c:
            return c.execute("UPDATE bestilling SET status='udloebet' WHERE status='venter' AND bestilt < ?",
                             (graense,)).rowcount

    # ---------- log ----------
    def log(self, type_: str, status: str, besked: str) -> None:
        (log.info if status == "ok" else log.warning)("Butiksdata %s %s: %s", type_, status, besked)
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO koersel (tid, type, status, besked) VALUES (?,?,?,?)",
                      (nu_iso(), type_, status, besked))
            c.execute("DELETE FROM koersel WHERE id NOT IN (SELECT id FROM koersel ORDER BY id DESC LIMIT 300)")

    def koersler(self, antal: int = 30) -> list:
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM koersel ORDER BY id DESC LIMIT ?", (antal,)).fetchall()

    # ---------- dagsrapporter ----------
    def gem(self, r: Finansrapport, kilde: str, arkiv_fil: str | None) -> None:
        with self.db.forbindelse() as c:
            gammel = c.execute("SELECT kilde, arkiv_fil FROM dagsrapport WHERE dato=?", (r.fra.isoformat(),)).fetchone()
            if gammel and kilde == "arkiv" and gammel["kilde"] != "arkiv":
                return  # en ny hentning vinder over en gammel arkivfil med samme dato
            c.execute(
                """INSERT INTO dagsrapport (dato, lukket, netto1_oere, netto2_oere, antal, vareforbrug_oere,
                   bruttoavance_oere, gavekort_udstedt_oere, gavekort_indloest_oere, kilde, arkiv_fil, opdateret)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(dato) DO UPDATE SET lukket=excluded.lukket, netto1_oere=excluded.netto1_oere,
                   netto2_oere=excluded.netto2_oere, antal=excluded.antal, vareforbrug_oere=excluded.vareforbrug_oere,
                   bruttoavance_oere=excluded.bruttoavance_oere, gavekort_udstedt_oere=excluded.gavekort_udstedt_oere,
                   gavekort_indloest_oere=excluded.gavekort_indloest_oere, kilde=excluded.kilde,
                   arkiv_fil=COALESCE(excluded.arkiv_fil, dagsrapport.arkiv_fil), opdateret=excluded.opdateret""",
                (r.fra.isoformat(), int(r.lukket), r.netto1, r.netto2, r.antal, r.vareforbrug, r.bruttoavance,
                 r.gavekort_udstedt, r.gavekort_indloest, kilde, arkiv_fil, nu_iso()),
            )

    def dage(self, fra: date | None = None) -> list:
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM dagsrapport WHERE dato >= ? ORDER BY dato DESC",
                             ((fra or date(2000, 1, 1)).isoformat(),)).fetchall()

    def kendte_datoer(self) -> set[str]:
        with self.db.forbindelse() as c:
            return {r["dato"] for r in c.execute("SELECT dato FROM dagsrapport")}

    def manglende(self, i_dag: date, max_dage: int = 14) -> list[date]:
        """Dage fra og med i går og op til max_dage tilbage, som vi ikke har en rapport for (ældste først)."""
        kendte = self.kendte_datoer()
        dage = [i_dag - timedelta(days=n) for n in range(1, max_dage + 1)]
        if not kendte:
            dage = dage[:1]  # ingen historik endnu: kun i går (arkivet læses ind særskilt)
        return sorted(d for d in dage if d.isoformat() not in kendte)

    # ---------- indlæsning af én PDF ----------
    def indlaes(self, data: bytes, kilde: str) -> Finansrapport:
        """Læser en finansrapport, gemmer tallene og kopierer PDF'en til OneDrive-arkivet (ikke ved kilde 'arkiv')."""
        r = laes_pdf(data)
        if not r.en_dag:
            raise IkkeFinansrapport(
                f"Rapporten dækker {r.fra:%d-%m-%Y} til {r.til:%d-%m-%Y}. Kun dagsrapporter (én dato) gemmes.")
        arkiv_fil = None
        if not r.lukket and kilde != "arkiv" and self.kassebilag:
            maal = arkiv_sti(self.kassebilag, r.fra)
            if not maal.exists():
                maal.parent.mkdir(parents=True, exist_ok=True)
                midlertidig = maal.with_suffix(".tmp")
                midlertidig.write_bytes(data)
                midlertidig.replace(maal)
            arkiv_fil = str(maal)
        self.gem(r, kilde, arkiv_fil)
        return r

    # ---------- SaClient ----------
    def _set(self, noegle: str) -> bool:
        with self.db.forbindelse() as c:
            return c.execute("SELECT 1 FROM set_fil WHERE noegle=?", (noegle,)).fetchone() is not None

    def _marker_set(self, noegle: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("INSERT OR IGNORE INTO set_fil (noegle, set_tid) VALUES (?,?)", (noegle, nu_iso()))

    def saclient_titel(self, pdf: Path) -> str:
        """Linje 3 i styrefilen, fx 'Finansrapport - 21/12/2026-09:32)'."""
        if not self.saclient:
            return ""
        scr = self.saclient / "script" / (pdf.stem + ".SCR")
        try:
            for linje in scr.read_text(encoding="latin-1").splitlines():
                dele = linje.split(",", 2)
                if len(dele) >= 2 and dele[0].strip() == "3":
                    return dele[1].strip()
        except OSError:
            pass
        return ""

    def scan_saclient(self, efter: float = 0) -> list[Finansrapport]:
        """Kopierer nye finansrapporter fra SaClients download-mappe. efter = kun filer ændret efter dette tidspunkt."""
        if not self.saclient or not (self.saclient / "download").is_dir():
            return []
        fundet = []
        for pdf in sorted((self.saclient / "download").glob("*.pdf"), key=lambda p: p.stat().st_mtime):
            st = pdf.stat()
            if st.st_mtime < efter or 0 <= time.time() - st.st_mtime < 10:
                continue  # for gammel, eller SaClient skriver måske stadig filen
            noegle = f"{pdf.name}|{st.st_size}|{int(st.st_mtime)}"
            if self._set(noegle):
                continue
            titel = self.saclient_titel(pdf).lower()
            try:
                data = pdf.read_bytes()
            except OSError:
                continue  # SaClient skriver stadig filen; prøv igen næste gang
            if titel.startswith("overbliksrapport"):
                try:
                    tekst = self.gem_artikelrapport(artikelrapport.laes_pdf(data))
                    self.log("saclient", "ok", f"{pdf.name}: artikelrapport {tekst}")
                except artikelrapport.IkkeArtikelrapport as e:
                    self.log("saclient", "ok", f"{pdf.name}: sprunget over. {e}")
                self._marker_set(noegle)
                continue
            if titel and not titel.startswith("finansrapport"):
                self._marker_set(noegle)
                continue
            try:
                r = self.indlaes(data, "saclient")
                fundet.append(r)
                tekst = "lukket" if r.lukket else f"nettoomsætning 2 = {r.netto2 / 100:,.2f} kr".replace(",", "X").replace(".", ",").replace("X", ".")
                self.log("saclient", "ok", f"{pdf.name}: finansrapport {r.fra:%d-%m-%Y} ({tekst}).")
            except IkkeFinansrapport as e:
                self.log("saclient", "ok", f"{pdf.name}: sprunget over. {e}")
            self._marker_set(noegle)
        return fundet

    # ---------- eksisterende arkiv ----------
    def importer_arkiv(self) -> int:
        """Læser alle dagsrapporter i OneDrive-arkivet ind (kun læsning). Returnerer antal dage."""
        if not self.kassebilag or not self.kassebilag.is_dir():
            self.log("arkiv", "fejl", f"Mappen findes ikke: {self.kassebilag}")
            return 0
        antal = 0
        for pdf in sorted(self.kassebilag.glob("regnskabsår */**/*.pdf")):
            try:
                r = self.indlaes(pdf.read_bytes(), "arkiv")
                if not r.lukket:
                    with self.db.forbindelse() as c:
                        c.execute("UPDATE dagsrapport SET arkiv_fil=COALESCE(arkiv_fil, ?) WHERE dato=?",
                                  (str(pdf), r.fra.isoformat()))
                antal += 1
            except (IkkeFinansrapport, OSError, ValueError) as e:
                log.info("Arkiv: %s sprunget over (%s)", pdf.name, e)
        self.log("arkiv", "ok", f"{antal} dagsrapporter læst fra arkivet i OneDrive.")
        return antal
