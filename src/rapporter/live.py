"""Dagens salg i realtid til Dashboard.

Robotten (se src/butiksdata) læser DDD hvert 5. minut i åbningstiden og kalder:
  - gem_trafik(tid, tal): tallene fra Opslag -> Trafikanalyse for dagen.
    Nøgler (kroner som float, antal som int): brutto, rabat, retur, netto, ba, ba_pct, eksp, varer,
    og indlaest (DDD's "Seneste indlæsning", fx "17:13").
  - gem_linjer(dato, linjer): dagens transaktionslinjer. Erstatter dagens linjer.
    Hver linje: edbnr (int, kan mangle), varenr (str), tekst (str), antal (int), beloeb (kr inkl. moms),
    og gerne bon og tid.
Siden læser kun herfra. Beløb gemmes i øre.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from ..db import DK, Database, nu, nu_iso

SKEMA = """
CREATE TABLE IF NOT EXISTS trafik (
    dato TEXT PRIMARY KEY,              -- YYYY-MM-DD; seneste aflæsning for dagen
    tid TEXT NOT NULL,                  -- hvornår DDD blev læst
    brutto_oere INTEGER NOT NULL,
    rabat_oere INTEGER NOT NULL,        -- negativ som i DDD
    retur_oere INTEGER NOT NULL,        -- negativ som i DDD
    netto_oere INTEGER NOT NULL,        -- inkl. moms
    ba_oere INTEGER NOT NULL,           -- bruttoavance, ekskl. moms
    ba_pct REAL,
    eksp INTEGER NOT NULL,
    varer INTEGER NOT NULL,
    indlaest TEXT                       -- DDD's "Seneste indlæsning", fx 17:13
);
CREATE TABLE IF NOT EXISTS trafik_forloeb (  -- alle aflæsninger, til kurven over dagen
    tid TEXT PRIMARY KEY,
    dato TEXT NOT NULL,
    netto_oere INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS linje (
    dato TEXT NOT NULL,
    nr INTEGER NOT NULL,
    bon TEXT,
    tid TEXT,
    edbnr INTEGER,
    varenr TEXT NOT NULL,
    tekst TEXT NOT NULL,
    antal INTEGER NOT NULL,
    beloeb_oere INTEGER NOT NULL,
    PRIMARY KEY (dato, nr)
);
CREATE TABLE IF NOT EXISTS linje_status (dato TEXT PRIMARY KEY, tid TEXT NOT NULL);
"""


def _oere(kr) -> int:
    return round(float(kr or 0) * 100)


class LiveSalg:
    def __init__(self, data_dir: Path):
        self.db = Database(Path(data_dir) / "live.db", SKEMA)

    # ---------- skrives af robotten ----------
    def gem_trafik(self, tid: datetime, tal: dict) -> None:
        dato = tid.astimezone(DK).date().isoformat()
        r = (dato, tid.isoformat(timespec="seconds"), _oere(tal.get("brutto")), _oere(tal.get("rabat")),
             _oere(tal.get("retur")), _oere(tal.get("netto")), _oere(tal.get("ba")),
             None if tal.get("ba_pct") is None else float(tal["ba_pct"]), int(tal.get("eksp") or 0),
             int(tal.get("varer") or 0), tal.get("indlaest"))
        with self.db.transaktion() as c:
            c.execute("INSERT OR REPLACE INTO trafik VALUES (?,?,?,?,?,?,?,?,?,?,?)", r)
            c.execute("INSERT OR REPLACE INTO trafik_forloeb VALUES (?,?,?)", (r[1], dato, r[5]))

    def gem_linjer(self, dato: date, linjer: list[dict]) -> None:
        with self.db.transaktion() as c:
            c.execute("DELETE FROM linje WHERE dato=?", (dato.isoformat(),))
            c.executemany("INSERT INTO linje VALUES (?,?,?,?,?,?,?,?,?)", [
                (dato.isoformat(), i, l.get("bon"), l.get("tid"), l.get("edbnr"), str(l.get("varenr") or ""),
                 str(l.get("tekst") or ""), int(l.get("antal") or 0), _oere(l.get("beloeb")))
                for i, l in enumerate(linjer)])
            c.execute("INSERT OR REPLACE INTO linje_status VALUES (?,?)", (dato.isoformat(), nu_iso()))

    # ---------- læses af siden ----------
    def trafik(self, dato: date):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM trafik WHERE dato=?", (dato.isoformat(),)).fetchone()

    def forloeb(self, dato: date) -> list:
        with self.db.forbindelse() as c:
            return c.execute("SELECT tid, netto_oere FROM trafik_forloeb WHERE dato=? ORDER BY tid",
                             (dato.isoformat(),)).fetchall()

    def top(self, dato: date, antal: int = 10, efter: str = "antal") -> list[dict]:
        """Dagens bedst sælgende varer (antal 0 = alle) samlet pr. vare (varenr + tekst), returer trukket fra."""
        orden = "beloeb DESC, antal DESC" if efter == "beloeb" else "antal DESC, beloeb DESC"
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute(
                f"SELECT varenr, MIN(tekst) AS tekst, SUM(antal) AS antal, SUM(beloeb_oere) AS beloeb, "
                f"GROUP_CONCAT(DISTINCT edbnr) AS edbnr FROM linje WHERE dato=? "
                f"GROUP BY lower(varenr), lower(tekst) HAVING SUM(antal) > 0 ORDER BY {orden} LIMIT ?",
                (dato.isoformat(), int(antal) if antal else -1))]

    def linjer_hentet(self, dato: date) -> str | None:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT tid FROM linje_status WHERE dato=?", (dato.isoformat(),)).fetchone()
        return r["tid"] if r else None


def i_dag() -> date:
    return nu().astimezone(DK).date()
