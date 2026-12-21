"""Produktkataloget: alle varer fra DDD's vareliste, med hele familien af farver og størrelser samlet pr. vare.

EDB-nummeret er det eneste entydige nummer i DDD (ét pr. farve/størrelse). Lev. varenr. og dessin er det ikke:
den samme vare kan være oprettet to gange, typisk i hver sin farve. En vare genkendes derfor på sine EDB-numre.
En ny vareliste retter kun de varer, der står på den. Varer, der mangler, slettes ikke: listen kan være for én
leverandør. sidst_set og sidst_paa_lager viser, hvornår varen sidst var på en liste, og sidst var på lager.
"""
from __future__ import annotations

from pathlib import Path

from ..db import Database, nu_iso
from .vareliste import IkkeVareliste, Vareliste, laes_pdf

SKEMA = """
CREATE TABLE IF NOT EXISTS produkt (
    id INTEGER PRIMARY KEY, levnr INTEGER NOT NULL, vgr INTEGER NOT NULL, varenr TEXT NOT NULL, dessin TEXT NOT NULL,
    webshop TEXT NOT NULL, foerst_set TEXT NOT NULL, sidst_set TEXT NOT NULL, sidst_paa_lager TEXT,
    web TEXT NOT NULL DEFAULT '', web_tid TEXT,
    billede TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS produkt_lev ON produkt (levnr, varenr);
CREATE TABLE IF NOT EXISTS variant (
    edbnr INTEGER PRIMARY KEY, produkt_id INTEGER NOT NULL REFERENCES produkt(id), nr INTEGER NOT NULL,
    tekst TEXT NOT NULL, kost_oere INTEGER NOT NULL, salg_oere INTEGER NOT NULL, antal INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS variant_produkt ON variant (produkt_id);
CREATE TABLE IF NOT EXISTS indlaesning (
    id INTEGER PRIMARY KEY, tid TEXT NOT NULL, listedato TEXT NOT NULL, varer INTEGER NOT NULL,
    varianter INTEGER NOT NULL, nye INTEGER NOT NULL, leverandoerer TEXT NOT NULL);
"""


WEB_TEKST = {"": "Ikke læst", "ja": "Ja", "delvis": "Delvist", "nej": "Nej", "fejl": "Kunne ikke læses"}


class Produkter:
    def __init__(self, data_dir: Path):
        self.db = Database(Path(data_dir) / "produkter.db", SKEMA)

    def indlaes_pdf(self, data: bytes) -> dict:
        return self.indlaes(laes_pdf(data))

    def indlaes(self, liste: Vareliste) -> dict:
        if not any(v.antal == 0 for x in liste.varer for v in x.varianter):
            raise IkkeVareliste("Listen har ingen varer med 0 på lager. Fjern fluebenet Nulskip i DDD, og bestil den igen.")
        dato, nye = liste.dato.isoformat(), 0
        with self.db.transaktion() as c:
            nyere = c.execute("SELECT MAX(listedato) FROM indlaesning").fetchone()[0]
            if nyere and nyere > dato:
                raise IkkeVareliste(f"Listen er fra {dato}, men der er allerede indlæst en fra {nyere}.")
            for x in liste.varer:
                numre = [v.edbnr for v in x.varianter]
                pid = None
                for nr in numre:
                    r = c.execute("SELECT produkt_id FROM variant WHERE edbnr=?", (nr,)).fetchone()
                    if r:
                        pid = r[0]
                        break
                lager = dato if x.paa_lager else None
                if pid is None:
                    nye += 1
                    pid = c.execute("INSERT INTO produkt (levnr, vgr, varenr, dessin, webshop, foerst_set, sidst_set, "
                                    "sidst_paa_lager) VALUES (?,?,?,?,?,?,?,?)",
                                    (x.levnr, x.vgr, x.varenr, x.dessin, x.webshop, dato, dato, lager)).lastrowid
                else:
                    c.execute("UPDATE produkt SET levnr=?, vgr=?, varenr=?, dessin=?, webshop=?, sidst_set=?, "
                              "sidst_paa_lager=COALESCE(?, sidst_paa_lager) WHERE id=?",
                              (x.levnr, x.vgr, x.varenr, x.dessin, x.webshop, dato, lager, pid))
                    c.execute("DELETE FROM variant WHERE produkt_id=?", (pid,))
                c.executemany("INSERT OR REPLACE INTO variant VALUES (?,?,?,?,?,?,?)",
                              [(v.edbnr, pid, i, v.tekst, v.kost_oere, v.salg_oere, v.antal)
                               for i, v in enumerate(x.varianter)])
            varianter = sum(len(x.varianter) for x in liste.varer)
            c.execute("INSERT INTO indlaesning (tid, listedato, varer, varianter, nye, leverandoerer) VALUES (?,?,?,?,?,?)",
                      (nu_iso(), dato, len(liste.varer), varianter, nye, ",".join(map(str, liste.leverandoerer))))
        return {"varer": len(liste.varer), "varianter": varianter, "nye": nye, "leverandoerer": liste.leverandoerer}

    def saet_web(self, pid: int, status: str) -> None:
        """Webshop-fluebenene, som de sidst blev læst i DDD: 'ja', 'delvis', 'nej' eller 'fejl' (kunne ikke læses)."""
        with self.db.forbindelse() as c:
            c.execute("UPDATE produkt SET web=?, web_tid=? WHERE id=?", (status, nu_iso(), pid))

    def naeste_uden_web(self, levnr: int, antal: int) -> list[dict]:
        """De varer, hvis webshop-flueben aldrig er læst, eller er læst for længst siden. Dobbelte varer springes over."""
        varer = [v for v in self.liste(levnr) if v["ens"] == 1]
        return sorted(varer, key=lambda v: v["web_tid"] or "")[:antal]

    # ---------- visning ----------
    _VARE = ("SELECT p.*, COUNT(v.edbnr) AS varianter, COALESCE(SUM(v.antal),0) AS antal, "
             "COALESCE(MAX(v.antal),0) > 0 AS paa_lager, MIN(v.salg_oere) AS salg_oere, MIN(v.kost_oere) AS kost_oere, "
             "(SELECT COUNT(*) FROM produkt d WHERE d.levnr=p.levnr AND d.vgr=p.vgr AND d.varenr=p.varenr "
             " AND d.dessin=p.dessin) AS ens "
             "FROM produkt p LEFT JOIN variant v ON v.produkt_id=p.id ")

    def leverandoerer(self) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute(
                "SELECT levnr, COUNT(*) AS varer, SUM(EXISTS (SELECT 1 FROM variant v WHERE v.produkt_id=p.id AND v.antal>0)) "
                "AS paa_lager, MAX(sidst_set) AS sidst_set FROM produkt p GROUP BY levnr ORDER BY levnr")]

    def liste(self, levnr: int | None = None, soeg: str = "", lager: str = "", web: str = "", maks: int | None = None) -> list[dict]:
        """lager: 'ja' = mindst én farve/størrelse på lager, 'nej' = hele familien er udsolgt."""
        hvor, arg = [], []
        if levnr is not None:
            hvor.append("p.levnr=?")
            arg.append(levnr)
        if soeg.strip():
            hvor.append("(p.varenr LIKE ? OR p.dessin LIKE ? OR EXISTS (SELECT 1 FROM variant e WHERE e.produkt_id=p.id "
                        "AND CAST(e.edbnr AS TEXT)=?))")
            arg += [f"%{soeg.strip()}%"] * 2 + [soeg.strip()]
        if web:  # 'ulaest' = fluebenene er ikke læst endnu
            hvor.append("p.web=?")
            arg.append("" if web == "ulaest" else web)
        sql = self._VARE + ("WHERE " + " AND ".join(hvor) if hvor else "") + " GROUP BY p.id"
        sql += {"ja": " HAVING paa_lager", "nej": " HAVING NOT paa_lager"}.get(lager, "")
        sql += " ORDER BY p.levnr, p.varenr, p.dessin, p.id"
        if maks:
            sql += f" LIMIT {int(maks)}"
        with self.db.forbindelse() as c:
            varer = {r["id"]: {**dict(r), "variantliste": []} for r in c.execute(sql, arg)}
            for r in c.execute("SELECT * FROM variant ORDER BY produkt_id, nr"):
                if r["produkt_id"] in varer:
                    varer[r["produkt_id"]]["variantliste"].append(dict(r))
        return list(varer.values())

    def hent(self, pid: int) -> dict | None:
        with self.db.forbindelse() as c:
            p = c.execute(self._VARE + "WHERE p.id=? GROUP BY p.id", (pid,)).fetchone()
            if not p:
                return None
            v = [dict(r) for r in c.execute("SELECT * FROM variant WHERE produkt_id=? ORDER BY nr", (pid,))]
        return {**dict(p), "variantliste": v}

    def seneste(self, antal: int = 5) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute("SELECT * FROM indlaesning ORDER BY id DESC LIMIT ?", (antal,))]
