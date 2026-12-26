"""Opfyldningsliste: varerne, der blev solgt på en dag, med flueben, når de er fyldt op fra lageret.

Salget kommer fra dagens transaktioner (live.db, se live.py), som robotten henter hen over dagen.
Farve/størrelse, lager og leverandør slås op i produktkataloget (produkter.db) via EDB-nummeret;
lageret er fra den seneste vareliste (læst om natten). Fluebenene gemmes pr. dag i live.db.
"""
from __future__ import annotations

import json
from datetime import date

from ..db import nu_iso

SKEMA = """
CREATE TABLE IF NOT EXISTS opfyldt (
    dato TEXT NOT NULL,                 -- salgsdagen
    noegle TEXT NOT NULL,               -- 'e<edbnr>', eller 'v<varenr>|<tekst>' for linjer uden EDB-nummer
    tid TEXT NOT NULL,
    bruger TEXT,
    PRIMARY KEY (dato, noegle)
);
"""


def noegle(edbnr, varenr: str, tekst: str) -> str:
    return f"e{edbnr}" if edbnr else f"v{varenr.lower()}|{tekst.lower()}"


class Opfyldning:
    def __init__(self, live, produkter=None, lev_navne=None):
        self.live = live
        self.produkter = produkter          # Produkter (kataloget) eller None
        self.lev_navne = lev_navne or (lambda: {})
        with self.live.db.forbindelse() as c:
            c.executescript(SKEMA)

    def solgt(self, dato: date) -> list[dict]:
        """Dagens salg pr. variant (returer trukket fra), kun det, der er solgt netto."""
        with self.live.db.forbindelse() as c:
            return [dict(r) for r in c.execute(
                "SELECT edbnr, varenr, MIN(tekst) AS tekst, SUM(antal) AS antal FROM linje WHERE dato=? "
                "GROUP BY COALESCE(edbnr, lower(varenr) || '|' || lower(tekst)) HAVING SUM(antal) > 0",
                (dato.isoformat(),))]

    def fyldt(self, dato: date) -> dict[str, dict]:
        with self.live.db.forbindelse() as c:
            return {r["noegle"]: dict(r) for r in c.execute("SELECT * FROM opfyldt WHERE dato=?", (dato.isoformat(),))}

    def saet(self, dato: date, noegle_: str, til: bool, bruger: str | None = None) -> None:
        with self.live.db.forbindelse() as c:
            if til:
                c.execute("INSERT OR REPLACE INTO opfyldt VALUES (?,?,?,?)", (dato.isoformat(), noegle_, nu_iso(), bruger))
            else:
                c.execute("DELETE FROM opfyldt WHERE dato=? AND noegle=?", (dato.isoformat(), noegle_))

    def dage(self, foer: date, antal: int = 21) -> list[dict]:
        """De seneste dage før 'foer' med salg: {dato, linjer, fyldt}. Nyeste først."""
        with self.live.db.forbindelse() as c:
            datoer = [r["dato"] for r in c.execute(
                "SELECT dato FROM linje WHERE dato < ? GROUP BY dato HAVING SUM(antal) > 0 ORDER BY dato DESC LIMIT ?",
                (foer.isoformat(), antal))]
        ud = []
        for d in datoer:
            dag = date.fromisoformat(d)
            noegler = {noegle(r["edbnr"], r["varenr"], r["tekst"]) for r in self.solgt(dag)}
            ud.append({"dato": dag, "linjer": len(noegler), "fyldt": len(noegler & self.fyldt(dag).keys())})
        return ud

    def _katalog(self, edbnumre: list[int]) -> dict[int, dict]:
        if not edbnumre or self.produkter is None:
            return {}
        with self.produkter.db.forbindelse() as c:
            return {r["edbnr"]: dict(r) for r in c.execute(
                "SELECT v.edbnr, v.produkt_id, v.nr, v.tekst AS variant, v.antal AS lager, p.levnr, p.varenr, p.dessin "
                "FROM variant v JOIN produkt p ON p.id=v.produkt_id WHERE v.edbnr IN (SELECT value FROM json_each(?))",
                (json.dumps(edbnumre),))}

    def liste(self, dato: date) -> list[dict]:
        """Varerne samlet pr. produkt med varianterne (farve/størrelse) under, i katalogets rækkefølge.
        Produkter med noget, der ikke er fyldt op, står først; ellers efter leverandør og navn."""
        solgt = self.solgt(dato)
        kat = self._katalog([r["edbnr"] for r in solgt if r["edbnr"]])
        fyldt = self.fyldt(dato)
        levn = self.lev_navne()
        varer: dict = {}
        for r in solgt:
            k = kat.get(r["edbnr"]) if r["edbnr"] else None
            pk = ("p", k["produkt_id"]) if k else ("t", r["varenr"].lower(), r["tekst"].lower())
            v = varer.get(pk)
            if not v:
                levnr = k["levnr"] if k else None
                v = varer[pk] = {"navn": (k["dessin"] if k else r["tekst"]) or r["tekst"],
                                 "varenr": k["varenr"] if k else r["varenr"], "levnr": levnr,
                                 "leverandoer": levn.get(levnr, f"Leverandør {levnr}") if levnr else "",
                                 "edbnumre": [], "varianter": []}
            n = noegle(r["edbnr"], r["varenr"], r["tekst"])
            v["varianter"].append({"noegle": n, "edbnr": r["edbnr"], "nr": k["nr"] if k else 0,
                                   "variant": k["variant"] if k else "", "antal": r["antal"],
                                   "lager": k["lager"] if k else None, "fyldt": n in fyldt,
                                   "fyldt_af": (fyldt.get(n) or {}).get("bruger")})
            if r["edbnr"]:
                v["edbnumre"].append(r["edbnr"])
        ud = list(varer.values())
        for v in ud:
            v["varianter"].sort(key=lambda x: x["nr"])
            v["antal"] = sum(x["antal"] for x in v["varianter"])
            v["faerdig"] = all(x["fyldt"] for x in v["varianter"])
        ud.sort(key=lambda v: (v["faerdig"], v["leverandoer"].lower(), v["navn"].lower()))
        return ud
