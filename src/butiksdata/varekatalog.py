"""Opslag i produktkataloget (DDD's vareliste, se produkter.py) til varemodtagelsen: søg en vare frem, og se om en
vare fra en faktura allerede findes i DDD. Kun læsning, og kun lette forespørgsler: kataloget har ~100.000 varianter.
"""
from __future__ import annotations

import re

from .produkter import Produkter, ddd_ean


def farve_str(tekst: str) -> tuple[str, str]:
    """DDD skriver varianten som 'farve/størrelse', og farven kan selv indeholde '/' (fx 'SAND/BLACK STRIPE/M')."""
    t = (tekst or "").strip()
    if "/" not in t:
        return t, ""
    f, s = t.rsplit("/", 1)
    return f.strip(), s.strip()


def _noegle(varenr: str, dessin: str) -> str:
    """Samme nøgle som saml_varer: lev. varenr., ellers 'd:' + dessin."""
    return (varenr or "").strip().lower() or "d:" + (dessin or "").strip().lower()


class Varekatalog:
    def __init__(self, produkter: Produkter | None):
        self.p = produkter

    @property
    def klar(self) -> bool:
        if not self.p:
            return False
        with self.p.db.forbindelse() as c:
            return c.execute("SELECT 1 FROM produkt LIMIT 1").fetchone() is not None

    def findes(self, levnr: int | None, noegler: list[str]) -> dict[str, int]:
        """nøgle (som i saml_varer) -> produkt-id for de varer, der findes i kataloget hos leverandøren."""
        if not self.p or not levnr or not noegler:
            return {}
        ud: dict[str, int] = {}
        with self.p.db.forbindelse() as c:
            for n in dict.fromkeys(noegler):
                if n.startswith("d:"):
                    r = c.execute("SELECT id FROM produkt WHERE levnr=? AND lower(trim(dessin))=? ORDER BY sidst_set DESC LIMIT 1",
                                  (levnr, n[2:])).fetchone()
                else:
                    r = c.execute("SELECT id FROM produkt WHERE levnr=? AND lower(trim(varenr))=? ORDER BY sidst_set DESC LIMIT 1",
                                  (levnr, n)).fetchone()
                if r:
                    ud[n] = r[0]
        return ud

    def soeg(self, q: str, levnr: int | None = None, maks: int = 25) -> list[dict]:
        if not self.p:
            return []
        hvor, arg = [], []
        if levnr:
            hvor.append("p.levnr=?")
            arg.append(levnr)
        t = (q or "").strip()
        if t.isdigit() and len(t) == 13 and t.startswith("2999"):  # DDD's egen stregkode = EDB-nummeret
            hvor.append("p.id IN (SELECT produkt_id FROM variant WHERE edbnr=?)")
            arg.append(int(t[4:12]))
        elif t.isdigit() and len(t) == 13:
            hvor.append("p.id IN (SELECT v.produkt_id FROM variant v JOIN variant_ean a ON a.edbnr=v.edbnr WHERE a.ean=?)")
            arg.append(t)
        else:
            for ord_ in re.findall(r"\S+", t)[:5]:
                hvor.append("(p.varenr LIKE ? OR p.dessin LIKE ?)")
                arg += [f"%{ord_}%"] * 2
        if not hvor:
            return []
        sql = ("SELECT p.id, p.levnr, p.vgr, p.varenr, p.dessin, p.sidst_set FROM produkt p WHERE " + " AND ".join(hvor)
               + " ORDER BY (p.sidst_paa_lager IS NULL), p.sidst_paa_lager DESC, p.sidst_set DESC LIMIT ?")
        with self.p.db.forbindelse() as c:
            rk = [dict(r) for r in c.execute(sql, arg + [maks])]
        return [self._med_varianter(r) for r in rk]

    def hent(self, pid: int) -> dict | None:
        if not self.p:
            return None
        with self.p.db.forbindelse() as c:
            r = c.execute("SELECT id, levnr, vgr, varenr, dessin, sidst_set FROM produkt WHERE id=?", (pid,)).fetchone()
        return self._med_varianter(dict(r)) if r else None

    def _med_varianter(self, p: dict) -> dict:
        with self.p.db.forbindelse() as c:
            vs = [dict(r) for r in c.execute("SELECT edbnr, nr, tekst, kost_oere, salg_oere, antal FROM variant "
                                             "WHERE produkt_id=? ORDER BY nr", (p["id"],))]
        farver, stoer = [], []
        for v in vs:
            v["farve"], v["str"] = farve_str(v["tekst"])
            v["ean"] = ddd_ean(v["edbnr"])
            if v["farve"] not in farver:
                farver.append(v["farve"])
            if v["str"] not in stoer:
                stoer.append(v["str"])
        from .faktura_ai import sorter_stoerrelser
        p["varianter"] = vs
        p["farver"] = farver
        p["stoerrelser"] = sorter_stoerrelser(stoer)
        p["kost_oere"] = max((v["kost_oere"] for v in vs), default=0)
        p["salg_oere"] = max((v["salg_oere"] for v in vs), default=0)
        p["lager"] = sum(max(v["antal"], 0) for v in vs)
        p["noegle"] = _noegle(p["varenr"], p["dessin"])
        return p
