"""Overblik over webshoppens varer: hvad er nyt, og hvad mangler billede. Læser kun i kataloget, ikke direkte i SUMOshop."""
from __future__ import annotations

from bisect import bisect_left
from datetime import date, timedelta
from statistics import median_low

from ..butiksdata.egne_billeder import EgneBilleder
from ..butiksdata.produkter import farver as farver_paa
from ..db import nu_iso

STATUS = {"": "Alle nye", "billede": "Mangler billede i SUMOshop", "skjult": "Skjult i SUMOshop", "mangler": "Findes ikke i SUMOshop"}


class WebshopVarer:
    def __init__(self, egne: EgneBilleder):
        self.egne, self.produkter, self.db = egne, egne.produkter, egne.db

    def oprettet(self) -> dict[int, tuple[str, bool]]:
        """SUMOshop-vare -> (dato, anslået). SUMOshop mangler datoen på nogle varer. Så bruges den dag, appen først så
        varen, og ellers datoen på varerne med nærmeste numre, fordi numrene følger rækkefølgen."""
        with self.db.forbindelse() as c:
            r = c.execute("SELECT id, oprettet, set_foerst FROM sumo_vare ORDER BY id").fetchall()
        kendt = [(x["id"], x["oprettet"] or x["set_foerst"]) for x in r if x["oprettet"] or x["set_foerst"]]
        numre, ud = [k[0] for k in kendt], {}
        for x in r:
            if x["oprettet"] or x["set_foerst"]:
                ud[x["id"]] = (x["oprettet"] or x["set_foerst"], not x["oprettet"])
            elif kendt:
                i = bisect_left(numre, x["id"])
                ud[x["id"]] = (median_low(d for _, d in kendt[max(0, i - 5):i + 5]), True)
        return ud

    def _berig(self, v: dict, datoer: dict) -> dict:
        """Hvilke farver mangler hvad i SUMOshop."""
        farver = self.egne.pr_farve(v)
        kendt = [datoer[x["sumo_id"]] for x in v["variantliste"] if x["sumo_id"] in datoer]
        v["oprettet"], v["anslaaet"] = max(kendt, key=lambda d: d[0]) if kendt else (v["foerst_set"], False)
        # Kun farver, hvis side appen har set efter på. Et egent billede ligger i appen, men er ikke i SUMOshop endnu
        v["uden_billede"] = [f for f in farver if f["tjekket"] and not f["webshop"]]
        sumo = {}  # SUMOshop-vare -> de farver, den dækker
        for farve, varianter in farver_paa(v).items():
            for i in {x["sumo_id"] for x in varianter if x["sumo_id"]}:
                sumo.setdefault(i, []).append(farve or "varen")
        v["sumo_varer"] = [(i, ", ".join(f)) for i, f in sumo.items()]
        noter = []
        v["varsler"] = [f"{tekst}: " + ", ".join(farver_) for tekst, farver_ in (
            ("Mangler billede i SUMOshop", [f["farve"] or "varen" for f in v["uden_billede"] if not f["egne"]]),
            ("Billedet er fundet og skal lægges i SUMOshop", [f["farve"] or "varen" for f in v["uden_billede"] if f["egne"]])) if farver_]
        if ikke := [f["farve"] or "varen" for f in farver if not f["sumo"]]:
            noter.append("Findes ikke i SUMOshop: " + ", ".join(ikke))
        v["note"] = ". ".join(noter)
        return v

    def uden_billeder(self, levnr: int | None = None, lager: str = "ja", vises: str = "") -> list[dict]:
        """Varer med mindst én farve, der er i SUMOshop uden billede, og hvor der heller ikke ligger et i appen. lager='ja': netop den farve er på lager. Nyeste først."""
        hvor = ["s.billede=0", "s.tjekket IS NOT NULL"]
        if lager == "ja":
            hvor.append("v.antal>0")
        if vises:
            hvor.append("s.aktiv=" + ("1" if vises == "ja" else "0"))
        hvor.append("NOT EXISTS (SELECT 1 FROM eget_billede_variant b JOIN eget_billede e ON e.id=b.billede_id "
                    "WHERE b.edbnr=v.edbnr AND e.fjernet IS NULL)")
        with self.db.forbindelse() as c:
            nyeste = dict(c.execute("SELECT v.produkt_id, MAX(s.id) FROM variant v JOIN sumo_variant k ON k.edbnr=v.edbnr JOIN sumo_vare s "
                                    f"ON s.id=k.sumo_id WHERE {' AND '.join(hvor)} GROUP BY v.produkt_id").fetchall())
        datoer = self.oprettet()
        varer = [self._berig(v, datoer) for v in self.produkter.liste(levnr, ider=list(nyeste))]
        return sorted(varer, key=lambda v: nyeste[v["id"]], reverse=True)

    def klar(self) -> list[dict]:
        """Farver, hvor billedet er lagt i appen, men mangler i SUMOshop. Én linje pr. SUMOshop-vare, dem på lager først."""
        with self.db.forbindelse() as c:
            pids = [r[0] for r in c.execute(
                "SELECT DISTINCT v.produkt_id FROM variant v JOIN sumo_variant k ON k.edbnr=v.edbnr JOIN sumo_vare s ON s.id=k.sumo_id "
                "JOIN eget_billede_variant b ON b.edbnr=v.edbnr JOIN eget_billede e ON e.id=b.billede_id WHERE s.billede=0 AND e.fjernet IS NULL")]
        ud = []
        for p in self.produkter.liste(ider=pids):
            sumo = {farve: list(dict.fromkeys(x["sumo_id"] for x in v if x["sumo_id"])) for farve, v in farver_paa(p).items()}
            ud += [{"pid": p["id"], "varenr": p["varenr"], "navn": p["dessin"] or p["varenr"], "levnr": p["levnr"], "farve": f["farve"], "antal": f["antal"],
                    "vises": f["sumo"] == "ja", "billeder": f["egne"], "sumo_id": i}
                   for f in self.egne.pr_farve(p) if f["egne"] and not f["webshop"] for i in sumo[f["farve"]]]
        return sorted(ud, key=lambda x: (x["antal"] <= 0, -x["sumo_id"]))

    def nye(self, fra: str, til: str, levnr: int | None = None) -> list[dict]:
        """Varer oprettet i SUMOshop mellem de to datoer, begge med. Er varen der ikke endnu, tæller den dag, den først
        stod på DDD's vareliste. Det kan kun ses for varer, der er kommet til efter den første vareliste."""
        datoer = self.oprettet()
        ider = [i for i, (d, _) in datoer.items() if fra <= d <= til]
        with self.db.forbindelse() as c:
            c.execute("CREATE TEMP TABLE nye_sumo (id INTEGER PRIMARY KEY)")
            c.executemany("INSERT INTO nye_sumo VALUES (?)", [(i,) for i in ider])
            pids = {r[0] for r in c.execute("SELECT DISTINCT v.produkt_id FROM nye_sumo n JOIN sumo_variant k ON k.sumo_id=n.id JOIN variant v ON v.edbnr=k.edbnr")}
            c.execute("DROP TABLE nye_sumo")
            pids |= {r[0] for r in c.execute(
                "SELECT p.id FROM produkt p WHERE p.foerst_set BETWEEN ? AND ? AND p.foerst_set > (SELECT MIN(listedato) FROM indlaesning) "
                "AND NOT EXISTS (SELECT 1 FROM variant v JOIN sumo_variant k ON k.edbnr=v.edbnr WHERE v.produkt_id=p.id)", (fra, til))}
        varer = [self._berig(v, datoer) for v in self.produkter.liste(levnr, ider=sorted(pids))]
        return sorted(varer, key=lambda v: (v["oprettet"], max(x["edbnr"] for x in v["variantliste"])), reverse=True)

    def aabne(self, idag: date) -> list[dict]:
        """Nye varer, som ingen har gjort færdige. De bliver stående, til det sker, også hen over weekender og ferier.
        Får en færdig vare en ny farve, kommer den på listen igen. Listen begynder 14 dage før første besøg."""
        with self.db.transaktion() as c:
            c.execute("INSERT OR IGNORE INTO sumo_status VALUES ('vedligehold_fra', ?)", ((idag - timedelta(days=14)).isoformat(),))
            fra = c.execute("SELECT vaerdi FROM sumo_status WHERE noegle='vedligehold_fra'").fetchone()[0]
            faerdige = dict(c.execute("SELECT produkt_id, hoejeste FROM vedligeholdt").fetchall())
        return [v for v in self.nye(fra, idag.isoformat()) if max(x["edbnr"] for x in v["variantliste"]) > faerdige.get(v["id"], 0)]

    def saet_faerdig(self, pid: int) -> bool:
        with self.db.transaktion() as c:
            return c.execute("INSERT INTO vedligeholdt SELECT produkt_id, MAX(edbnr), ? FROM variant WHERE produkt_id=? GROUP BY produkt_id "
                             "ON CONFLICT(produkt_id) DO UPDATE SET hoejeste=excluded.hoejeste, tid=excluded.tid", (nu_iso(), pid)).rowcount > 0

    def laeg_tilbage(self, pid: int) -> bool:
        with self.db.transaktion() as c:
            return c.execute("DELETE FROM vedligeholdt WHERE produkt_id=?", (pid,)).rowcount > 0

    def faerdige(self, antal: int = 30) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute("SELECT p.id, p.varenr, p.dessin, p.levnr, f.tid FROM vedligeholdt f JOIN produkt p "
                                               "ON p.id=f.produkt_id ORDER BY f.tid DESC LIMIT ?", (antal,))]

    @staticmethod
    def passer(v: dict, status: str) -> bool:
        return {"billede": bool(v["uden_billede"]), "skjult": v["sumo"] == "nej", "mangler": not v["sumo"]}.get(status, True)

    def edb_log(self, dage: int = 30) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute("SELECT * FROM edb_log ORDER BY dato DESC LIMIT ?", (dage,))]
