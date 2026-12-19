"""Lager for el-afregninger (Verdo) i finans.db, og de originale PDF'er som bilag."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ..db import Database, nu_iso
from .verdo import STANDARD_KONTI, VerdoFaktura, laes_pdf

SKEMA = """
CREATE TABLE IF NOT EXISTS indstilling (
    noegle TEXT PRIMARY KEY,
    vaerdi TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS el_faktura (
    id INTEGER PRIMARY KEY,
    leverandoer TEXT NOT NULL DEFAULT 'Verdo',
    fakturanr TEXT NOT NULL,
    fakturadato TEXT,
    betalingsdato TEXT,
    total_oere INTEGER NOT NULL,
    data_json TEXT NOT NULL,
    pdf_fil TEXT NOT NULL,
    bogfoert_dato TEXT,
    oprettet TEXT NOT NULL,
    oprettet_af TEXT NOT NULL,
    UNIQUE (leverandoer, fakturanr)
);
CREATE TABLE IF NOT EXISTS maaler (
    maalernr TEXT PRIMARY KEY,
    navn TEXT NOT NULL
);
"""


class Dublet(ValueError):
    pass


class ElAfregninger:
    def __init__(self, data_dir: Path):
        self.db = Database(data_dir / "finans.db", SKEMA)
        self.bilag = data_dir / "finans" / "verdo"
        self.bilag.mkdir(parents=True, exist_ok=True)

    # Indstillinger (konti og momskode)
    def konti(self) -> dict:
        with self.db.forbindelse() as c:
            gemt = {r["noegle"]: r["vaerdi"] for r in c.execute("SELECT * FROM indstilling")}
        return {k: gemt.get(k, v) for k, v in STANDARD_KONTI.items()}

    def gem_konti(self, nye: dict) -> None:
        with self.db.transaktion() as c:
            for k in STANDARD_KONTI:
                if k in nye:
                    c.execute("INSERT INTO indstilling VALUES (?, ?) ON CONFLICT(noegle) DO UPDATE SET vaerdi=excluded.vaerdi",
                              (k, str(nye[k]).strip()))

    # Målernavne
    def maalernavne(self) -> dict:
        with self.db.forbindelse() as c:
            return {r["maalernr"]: r["navn"] for r in c.execute("SELECT * FROM maaler")}

    def gem_maalernavn(self, maalernr: str, navn: str) -> None:
        with self.db.transaktion() as c:
            c.execute("INSERT INTO maaler VALUES (?, ?) ON CONFLICT(maalernr) DO UPDATE SET navn=excluded.navn",
                      (maalernr, navn.strip()))

    # Fakturaer
    def indlaes(self, pdf: bytes, af: str) -> tuple[int, VerdoFaktura]:
        f = laes_pdf(pdf)
        with self.db.transaktion() as c:
            if c.execute("SELECT 1 FROM el_faktura WHERE leverandoer='Verdo' AND fakturanr=?", (f.fakturanr,)).fetchone():
                raise Dublet(f"Faktura {f.fakturanr} er allerede indlæst.")
            fil = f"{f.fakturanr}.pdf"
            (self.bilag / fil).write_bytes(pdf)
            cur = c.execute(
                "INSERT INTO el_faktura (fakturanr, fakturadato, betalingsdato, total_oere, data_json, pdf_fil, oprettet, oprettet_af)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (f.fakturanr, f.fakturadato and f.fakturadato.isoformat(), f.betalingsdato and f.betalingsdato.isoformat(),
                 f.total, json.dumps(f.til_dict(), ensure_ascii=False), fil, nu_iso(), af))
            for mnr, adr in {**{a.maalernr: a.adresse for a in f.acontoer}, **{o.maalernr: o.adresse for o in f.opgoerelser}}.items():
                c.execute("INSERT OR IGNORE INTO maaler VALUES (?, ?)", (mnr, adr))
            return cur.lastrowid, f

    def alle(self):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM el_faktura ORDER BY COALESCE(fakturadato, oprettet) DESC").fetchall()

    def hent(self, fid: int):
        with self.db.forbindelse() as c:
            r = c.execute("SELECT * FROM el_faktura WHERE id=?", (fid,)).fetchone()
        return r

    def faktura(self, fid: int) -> VerdoFaktura | None:
        r = self.hent(fid)
        return fra_dict(json.loads(r["data_json"])) if r else None

    def marker_bogfoert(self, fid: int, bogfoert: bool) -> None:
        with self.db.transaktion() as c:
            c.execute("UPDATE el_faktura SET bogfoert_dato=? WHERE id=?", (date.today().isoformat() if bogfoert else None, fid))

    def slet(self, fid: int) -> None:
        r = self.hent(fid)
        if not r:
            return
        with self.db.transaktion() as c:
            c.execute("DELETE FROM el_faktura WHERE id=?", (fid,))
        (self.bilag / r["pdf_fil"]).unlink(missing_ok=True)

    def forbrug(self) -> list[dict]:
        """Faktisk forbrug pr. måler og periode fra alle opgørelser, nyeste først."""
        ud = []
        for r in self.alle():
            for o in json.loads(r["data_json"])["opgoerelser"]:
                ud.append({**o, "fakturanr": r["fakturanr"]})
        ud.sort(key=lambda o: (o["fra"], o["maalernr"]), reverse=True)
        return ud


def fra_dict(d: dict) -> VerdoFaktura:
    from .verdo import Aconto, Opgoerelse
    dd = lambda v: date.fromisoformat(v) if v else None  # noqa: E731
    return VerdoFaktura(
        fakturanr=d["fakturanr"], fakturadato=dd(d["fakturadato"]), betalingsdato=dd(d["betalingsdato"]),
        kundenr=d["kundenr"], total=d["total"], oevrige=d["oevrige"], layout=d.get("layout", ""),
        opgoerelser=[Opgoerelse(**{**o, "fra": dd(o["fra"]), "til": dd(o["til"])}) for o in d["opgoerelser"]],
        acontoer=[Aconto(**{**a, "fra": dd(a["fra"]), "til": dd(a["til"])}) for a in d["acontoer"]])
