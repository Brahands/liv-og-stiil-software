"""Produktkataloget: alle varer fra DDD's vareliste, med hele familien af farver og størrelser samlet pr. vare.

EDB-nummeret er det eneste entydige nummer i DDD (ét pr. farve/størrelse). Lev. varenr. og dessin er det ikke:
den samme vare kan være oprettet to gange, typisk i hver sin farve. En vare genkendes derfor på sine EDB-numre.
En ny vareliste retter kun de varer, der står på den. Varer, der mangler, slettes ikke: listen kan være for én
leverandør. sidst_set og sidst_paa_lager viser, hvornår varen sidst var på en liste, og sidst var på lager.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from ..db import DK, Database, iso, nu, nu_iso, plus_maaneder
from .vareliste import IkkeVareliste, Vareliste, laes_pdf

SKEMA = """
CREATE TABLE IF NOT EXISTS produkt (
    id INTEGER PRIMARY KEY, levnr INTEGER NOT NULL, vgr INTEGER NOT NULL, varenr TEXT NOT NULL, dessin TEXT NOT NULL,
    webshop TEXT NOT NULL, foerst_set TEXT NOT NULL, sidst_set TEXT NOT NULL, sidst_paa_lager TEXT,
    web TEXT NOT NULL DEFAULT '', web_tid TEXT,
    -- fra DDD's opslag "Vare staminformationer" (datoer) og lageret, da det blev læst
    koeb_foerst TEXT, koeb_sidst TEXT, salg_foerst TEXT, salg_sidst TEXT, opslag_lager INTEGER, opslag_tid TEXT,
    tal TEXT,          -- alle tal fra samme side (JSON, se webshop_robot.Bevaegelser). '' = kunne ikke læses
    aendret INTEGER NOT NULL DEFAULT 0,  -- 1 = lageret er ændret, siden tallene blev læst
    orden TEXT);       -- farver og størrelser i rækkefølgen fra Katalogvarer, Varianter (JSON). '' = varen har ingen
CREATE INDEX IF NOT EXISTS produkt_lev ON produkt (levnr, varenr);
CREATE TABLE IF NOT EXISTS variant (
    edbnr INTEGER PRIMARY KEY, produkt_id INTEGER NOT NULL REFERENCES produkt(id), nr INTEGER NOT NULL,
    tekst TEXT NOT NULL, kost_oere INTEGER NOT NULL, salg_oere INTEGER NOT NULL, antal INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS variant_produkt ON variant (produkt_id);
CREATE TABLE IF NOT EXISTS variant_ean (edbnr INTEGER PRIMARY KEY, ean TEXT NOT NULL, tid TEXT NOT NULL);  -- læst i DDD
CREATE TABLE IF NOT EXISTS sumo_vare (  -- varer i SUMOshop, typisk én pr. farve (se produktbilleder.py)
    id INTEGER PRIMARY KEY, titel TEXT NOT NULL, aktiv INTEGER NOT NULL, billede INTEGER NOT NULL DEFAULT 0, tjekket TEXT,
    oprettet TEXT,     -- oprettelsesdatoen i SUMOshop. '' = SUMOshop kender den ikke
    set_foerst TEXT);  -- den dag, appen så varen første gang (NULL for dem fra før 22-12-2026)
CREATE TABLE IF NOT EXISTS edb_log (  -- hvor langt oprettelserne i DDD er nået, dag for dag
    dato TEXT PRIMARY KEY, hoejeste INTEGER NOT NULL, nye_varianter INTEGER NOT NULL, nye_varer INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS vedligeholdt (  -- nye varer, der er gjort færdige under Webshop, Vedligehold
    produkt_id INTEGER PRIMARY KEY REFERENCES produkt(id), hoejeste INTEGER NOT NULL,  -- varens højeste EDB-nummer dengang
    tid TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sumo_variant (edbnr INTEGER PRIMARY KEY, sumo_id INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS sumo_variant_vare ON sumo_variant (sumo_id);
CREATE TABLE IF NOT EXISTS eget_billede (  -- lagt op i appen (se egne_billeder.py). Laveste orden er hovedbilledet
    id INTEGER PRIMARY KEY AUTOINCREMENT, fil TEXT NOT NULL, bredde INTEGER NOT NULL, hoejde INTEGER NOT NULL,
    orden INTEGER NOT NULL, tid TEXT NOT NULL, fjernet TEXT);
CREATE TABLE IF NOT EXISTS eget_billede_variant (
    billede_id INTEGER NOT NULL REFERENCES eget_billede(id), edbnr INTEGER NOT NULL, PRIMARY KEY (billede_id, edbnr));
CREATE INDEX IF NOT EXISTS eget_billede_edb ON eget_billede_variant (edbnr);
CREATE TABLE IF NOT EXISTS farvekode (  -- DK Companys farvekoder, som de er valgt til farvens navn i DDD (se billedbank.py)
    farve TEXT NOT NULL, kode TEXT NOT NULL, tid TEXT NOT NULL, PRIMARY KEY (farve, kode));
CREATE TABLE IF NOT EXISTS billedsted (  -- hvor en leverandørs billeder hentes (se egne_billeder.py)
    id INTEGER PRIMARY KEY, levnr INTEGER NOT NULL, navn TEXT NOT NULL, adresse TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS billedkilde (  -- leverandørsider, appen selv læser produktlisten på (se leverandoerbilleder.py)
    vaert TEXT PRIMARY KEY, art TEXT NOT NULL, antal INTEGER NOT NULL DEFAULT 0, laest TEXT, side INTEGER NOT NULL DEFAULT 1, klar_fra TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS billedkilde_vare (  -- én pr. vare og farve på listen. ny=1: læst i en runde, der ikke er færdig
    id INTEGER PRIMARY KEY AUTOINCREMENT, vaert TEXT NOT NULL, sku TEXT NOT NULL, titel TEXT NOT NULL, handle TEXT NOT NULL,
    farver TEXT NOT NULL, billeder TEXT NOT NULL, ny INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS billedkilde_sku ON billedkilde_vare (vaert, sku);
CREATE TABLE IF NOT EXISTS billedsted_valgt (levnr INTEGER PRIMARY KEY);  -- har selv rettet stederne, også hvis der ingen er
CREATE TABLE IF NOT EXISTS tom_vare (  -- katalogvarer uden varianter på varelisten: oprettet i DDD, men aldrig handlet
    id INTEGER PRIMARY KEY, levnr INTEGER NOT NULL, vgr INTEGER NOT NULL, varenr TEXT NOT NULL, dessin TEXT NOT NULL,
    webshop TEXT NOT NULL, antal INTEGER NOT NULL, foerst_set TEXT NOT NULL, sidst_set TEXT NOT NULL,
    UNIQUE (levnr, vgr, varenr, dessin));
CREATE TABLE IF NOT EXISTS nat_status (noegle TEXT PRIMARY KEY, vaerdi TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sumo_status (noegle TEXT PRIMARY KEY, vaerdi TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS indlaesning (
    id INTEGER PRIMARY KEY, tid TEXT NOT NULL, listedato TEXT NOT NULL, varer INTEGER NOT NULL,
    varianter INTEGER NOT NULL, nye INTEGER NOT NULL, leverandoerer TEXT NOT NULL);
"""


STILLE_MAANEDER = 13    # Brians regel: ingen køb eller salg så længe, og intet på lager
OPSLAG_GYLDIG_DAGE = 30  # derefter skal datoerne læses igen, før reglen må bruge dem
WEB_TEKST = {"": "Ikke læst", "ja": "Ja", "delvis": "Delvist", "nej": "Nej", "fejl": "Kunne ikke læses"}


def ddd_ean(edbnr: int) -> str:
    """Det EAN, DDD selv giver en variant: 2999, EDB-nummeret med otte cifre og et kontrolciffer."""
    t = f"2999{edbnr:08d}"
    return t + str(-sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(t)) % 10)


def _n(t: str) -> str:
    return " ".join(t.upper().split())


def _del(tekst: str, orden: dict) -> tuple[str, str]:
    """'SORT/36' -> ('SORT', '36'). En farve kan selv have en skråstreg, og '36/30' er størrelse og længde."""
    t = _n(tekst)
    for s in orden["stoerrelser"]:
        if s and t.endswith("/" + s) and t[:-len(s) - 1] in orden["farver"]:
            return t[:-len(s) - 1], s
    if t in orden["farver"]:
        return t, ""
    if m := re.fullmatch(r"(.+?)/(\d+/\d+)", t):
        return m[1], m[2]
    farve, _, stoerrelse = t.rpartition("/")
    return (farve, stoerrelse) if farve else (t, "")


def _orden(p: dict) -> dict:
    orden = json.loads(p["orden"]) if p["orden"] else {"farver": [], "stoerrelser": []}
    rk = (p.get("tal") or {}).get("varianter") or []  # rækkerne i opslagets vindue Varianter
    if rk and not orden["farver"]:
        orden = {"farver": list(dict.fromkeys(_n(r["Farve"]) for r in rk)), "stoerrelser": list(dict.fromkeys(_n(r["Størrelse"]) for r in rk))}
    return orden


def farver(p: dict) -> dict[str, list[dict]]:
    """Varens varianter samlet pr. farve."""
    orden, ud = _orden(p), {}
    for v in p["variantliste"]:
        ud.setdefault(_del(v["tekst"], orden)[0], []).append(v)
    return ud


def sorter(p: dict, efter: str = "stoerrelse") -> dict:
    """Varianterne samlet efter 'stoerrelse' eller 'farve', i rækkefølgen fra DDD's Varianter. Er den ikke læst endnu,
    bruges rækkefølgen i opslaget og ellers den på varelisten."""
    orden, rk = _orden(p), (p.get("tal") or {}).get("varianter") or []
    v = sorted(p["variantliste"], key=lambda x: x["nr"])
    dele = {x["edbnr"]: _del(x["tekst"], orden) for x in v}
    farver, stoerrelser = ({t: i for i, t in enumerate(dict.fromkeys(orden[navn] + [_n(r[("Farve", "Størrelse")[n]]) for r in rk] + [d[n] for d in dele.values()]))}
                           for n, navn in enumerate(("farver", "stoerrelser")))

    def plads(farve, stoerrelse):
        f, s = farver[farve], stoerrelser[stoerrelse]
        return (f, s) if efter == "farve" else (s, f)
    p["variantliste"] = sorted(v, key=lambda x: plads(*dele[x["edbnr"]]))
    if rk:
        p["tal"]["varianter"] = sorted(rk, key=lambda r: plads(_n(r["Farve"]), _n(r["Størrelse"])))
    return p


PERIODER = ("Måned", "År til dato", "Varens levetid")


# Hvad der kræves, før en vares flueben må fjernes: udsolgt og uden handel i 13 måneder, kun udsolgt, eller intet,
# når hele leverandøren skal ud af webshoppen, også det, der er på lager (Brian 23-12-2026)
STILLE, UDSOLGT, INTET = "stille", "udsolgt", "intet"


def nylig_handel(b, krav: str = STILLE) -> str:
    """Brians regel (22-12-2026): fluebenene må kun fjernes, når DDD viser 0 på lager, og varen slet ikke har været på lager eller
    handlet i 13 måneder. Er lageret 0, og er sidste køb og salg ældre end det, har varen ikke ligget på lager siden (Brian 23-12-2026).
    Viser DDD en lagerrettelse i år, lades varen være, for så kan den have været der alligevel.
    krav=UDSOLGT: 0 på lager er nok (Brian 23-12-2026).
    b er DDD's opslag (webshop_robot.Bevaegelser). Returnerer grunden til at lade varen være, eller ''."""
    if b.lager != 0:
        return f"DDD viser {b.lager} på lager."
    if krav == UDSOLGT:
        return ""
    graense = stille_graense()
    for d, hvad in ((b.salg_sidst, "solgt"), (b.koeb_sidst, "købt hjem")):
        if d and d.isoformat() >= graense:
            return f"Varen er {hvad} {d:%d-%m-%Y}, altså inden for {STILLE_MAANEDER} måneder."
    if not (b.salg_sidst or b.koeb_sidst):
        return "Varen har ingen køb eller salg i DDD og kan være nyoprettet."
    rettelser = [x for navn, x in ((b.tal or {}).get("bevaegelser") or {}).items() if navn.startswith("Korrektion")]
    for r in rettelser:
        if any(x.strip("0,.- ") for x in r.get("År til dato") or []):
            return "Varens lager er rettet i DDD i år."
    return ""


def stille_graense() -> str:
    return plus_maaneder(nu().astimezone(DK), -STILLE_MAANEDER).date().isoformat()


def bevaegelser(tal: dict) -> list[tuple[str, list[tuple[str, str]]]]:
    """Linjerne i tabellen Varebevægelser som [(navn, [(antal eller procent, beløb) pr. periode])]. DDD's to slags
    korrektioner er lagt sammen til én linje (Brian 22-12-2026)."""
    def talvaerdi(t):
        return Decimal(t.replace(".", "").replace(",", ".")) if t not in ("", "-") else Decimal(0)
    b = dict(tal["bevaegelser"])
    korr = [b.pop(n) for n in ("Korrektion status", "Korrektion manuel") if n in b]
    ud = {n: [tuple((b[n].get(q) or []) + ["", ""])[:2] for q in PERIODER] for n in b}
    if korr:
        def sum_af(q, i):
            s = sum(talvaerdi(k[q][i]) for k in korr if len(k.get(q) or []) == 2)
            return f"{s:.2f}".replace(".", ",") if i else f"{s:f}"
        ud["Korrektioner i status"] = [(sum_af(q, 0), sum_af(q, 1)) for q in PERIODER]
    foerst = ("Køb", "Salg", "Korrektioner i status", "Vareforbrug", "Bruttoavance")
    return [(n, ud[n]) for n in foerst if n in ud]


class Produkter:
    def __init__(self, data_dir: Path):
        self.db = Database(Path(data_dir) / "produkter.db", SKEMA)
        with self.db.forbindelse() as c:
            har = {r["name"] for r in c.execute("PRAGMA table_info(produkt)")}
            for navn, art in (("tal", "TEXT"), ("aendret", "INTEGER NOT NULL DEFAULT 0"), ("orden", "TEXT")):  # kom til 22-12-2026
                if navn not in har:
                    c.execute(f"ALTER TABLE produkt ADD COLUMN {navn} {art}")
            har = {r["name"] for r in c.execute("PRAGMA table_info(sumo_vare)")}
            for navn in ("oprettet", "set_foerst", "billedsti"):
                if navn not in har:
                    c.execute(f"ALTER TABLE sumo_vare ADD COLUMN {navn} TEXT")
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='billedside'").fetchone():  # før kunne der kun være én adresse
                c.execute("INSERT INTO billedsted (levnr, navn, adresse) SELECT levnr, 'Billedside', adresse FROM billedside")
                c.execute("INSERT OR IGNORE INTO billedsted_valgt SELECT levnr FROM billedside")
                c.execute("DROP TABLE billedside")
            # Loggen begynder ved den seneste vareliste, appen allerede har læst
            c.execute("INSERT INTO edb_log SELECT (SELECT MAX(listedato) FROM indlaesning), MAX(edbnr), 0, 0 FROM variant "
                      "WHERE NOT EXISTS (SELECT 1 FROM edb_log) HAVING MAX(edbnr) IS NOT NULL AND (SELECT MAX(listedato) FROM indlaesning) IS NOT NULL")

    def indlaes_pdf(self, data: bytes) -> dict:
        return self.indlaes(laes_pdf(data))

    def indlaes(self, liste: Vareliste) -> dict:
        if not any(v.antal == 0 for x in liste.varer for v in x.varianter):
            raise IkkeVareliste("Listen har ingen varer med 0 på lager. Fjern fluebenet Nulskip i DDD, og bestil den igen.")
        varer = [x for x in liste.varer if x.varianter]  # uden varianter er der hverken lager eller EDB-nr. at kende varen på
        dato, nye = liste.dato.isoformat(), 0
        with self.db.transaktion() as c:
            hoejeste = c.execute("SELECT MAX(hoejeste) FROM edb_log").fetchone()[0]
            nyere = c.execute("SELECT MAX(listedato) FROM indlaesning").fetchone()[0]
            if nyere and nyere > dato:
                raise IkkeVareliste(f"Listen er fra {dato}, men der er allerede indlæst en fra {nyere}.")
            for x in varer:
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
                    # Salg, varemodtagelse eller regulering siden sidste liste: så skal tallene slås op igen
                    foer = dict(c.execute("SELECT edbnr, antal FROM variant WHERE produkt_id=?", (pid,)).fetchall())
                    if foer != {v.edbnr: v.antal for v in x.varianter}:
                        c.execute("UPDATE produkt SET aendret=1 WHERE id=?", (pid,))
                    c.execute("DELETE FROM variant WHERE produkt_id=?", (pid,))
                c.executemany("INSERT OR REPLACE INTO variant VALUES (?,?,?,?,?,?,?)",
                              [(v.edbnr, pid, i, v.tekst, v.kost_oere, v.salg_oere, v.antal)
                               for i, v in enumerate(x.varianter)])
            self._gem_tomme(c, liste, dato)
            numre = [v.edbnr for x in varer for v in x.varianter]
            nye_numre = sum(n > hoejeste for n in numre) if hoejeste is not None else 0  # den første liste er udgangspunktet
            c.execute("INSERT INTO edb_log VALUES (?,?,?,?) ON CONFLICT(dato) DO UPDATE SET hoejeste=excluded.hoejeste, "
                      "nye_varianter=nye_varianter+excluded.nye_varianter, nye_varer=nye_varer+excluded.nye_varer",
                      (dato, max([hoejeste or 0, *numre]), nye_numre, nye if hoejeste is not None else 0))
            varianter = sum(len(x.varianter) for x in varer)
            c.execute("DELETE FROM produkt WHERE id NOT IN (SELECT produkt_id FROM variant)")
            c.execute("INSERT INTO indlaesning (tid, listedato, varer, varianter, nye, leverandoerer) VALUES (?,?,?,?,?,?)",
                      (nu_iso(), dato, len(varer), varianter, nye, ",".join(map(str, liste.leverandoerer))))
        return {"varer": len(varer), "varianter": varianter, "nye": nye, "leverandoerer": liste.leverandoerer,
                "sprunget_over": len(liste.sprunget)}

    @staticmethod
    def _gem_tomme(c, liste: Vareliste, dato: str) -> None:
        """Varelisten viser kun farver og størrelser, der har været handlet. En vare uden dem har altså næppe transaktioner."""
        antal = Counter((x.levnr, x.vgr, x.varenr, x.dessin, x.webshop) for x in liste.varer if not x.varianter)
        ens: dict[tuple, list] = {}
        for (*noegle, web), n in antal.items():
            t = ens.setdefault(tuple(noegle), [web, 0])
            t[1] += n
        c.executemany("INSERT INTO tom_vare (levnr, vgr, varenr, dessin, webshop, antal, foerst_set, sidst_set) VALUES (?,?,?,?,?,?,?,?) "
                      "ON CONFLICT (levnr, vgr, varenr, dessin) DO UPDATE SET webshop=excluded.webshop, antal=excluded.antal, "
                      "sidst_set=excluded.sidst_set", [(*k, web, n, dato, dato) for k, (web, n) in ens.items()])
        # Står varen ikke længere tom på leverandørens liste, har den fået varianter, eller den er slettet i DDD
        for lev in liste.leverandoerer:
            staar = {k for k in ens if k[0] == lev}
            c.executemany("DELETE FROM tom_vare WHERE id=?", [(r["id"],) for r in c.execute(
                "SELECT * FROM tom_vare WHERE levnr=?", (lev,)).fetchall()
                if (r["levnr"], r["vgr"], r["varenr"], r["dessin"]) not in staar])

    def uden_transaktioner(self) -> list[dict]:
        """Varer, der ser ud til aldrig at være købt, solgt eller reguleret: dem uden varianter på varelisten, og dem hvor
        opslaget i DDD viser 0 på lager og ingen datoer. DDD har altid det sidste ord, når varen slettes."""
        felter = "levnr, vgr, varenr, dessin, webshop, foerst_set, sidst_set"
        ens = "(SELECT COUNT(*) FROM produkt d WHERE d.levnr=p.levnr AND d.vgr=p.vgr AND d.varenr=p.varenr AND d.dessin=p.dessin)"
        tom = "(SELECT COALESCE(SUM(antal),0) FROM tom_vare d WHERE d.levnr=p.levnr AND d.vgr=p.vgr AND d.varenr=p.varenr AND d.dessin=p.dessin)"
        with self.db.forbindelse() as c:
            foerste = c.execute("SELECT MIN(listedato) FROM indlaesning").fetchone()[0] or ""
            varer = [dict(r) for r in c.execute(
                f"SELECT 't' || id AS noegle, {felter}, {ens} + {tom} AS ens FROM tom_vare p UNION ALL "
                f"SELECT 'p' || id, {felter}, {ens} + {tom} FROM produkt p WHERE opslag_lager=0 AND koeb_foerst IS NULL "
                "AND koeb_sidst IS NULL AND salg_foerst IS NULL AND salg_sidst IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM variant v WHERE v.produkt_id=p.id AND v.antal<>0)")]
        for v in varer:
            v["ny"] = v["foerst_set"] > foerste  # kom til, efter at appen begyndte at læse varelisten
        return sorted(varer, key=lambda v: (v["levnr"], v["varenr"].lower(), v["dessin"].lower()))

    def fjern_slettet(self, noegle: str) -> None:
        """Varen er slettet i DDD og skal derfor også ud af kataloget."""
        with self.db.transaktion() as c:
            if noegle[0] == "t":
                c.execute("DELETE FROM tom_vare WHERE id=?", (int(noegle[1:]),))
            else:
                c.execute("DELETE FROM variant WHERE produkt_id=?", (int(noegle[1:]),))
                c.execute("DELETE FROM produkt WHERE id=?", (int(noegle[1:]),))

    def saet_web(self, pid: int, status: str, laest: bool = False) -> None:
        """Webshop-fluebenene, som de sidst blev læst i DDD: 'ja', 'delvis', 'nej' eller 'fejl' (kunne ikke læses).
        laest: robotten har også været inde på varens varianter (se saet_ean)."""
        with self.db.forbindelse() as c:
            c.execute("UPDATE produkt SET web=?, web_tid=?, orden=CASE WHEN ? THEN COALESCE(orden,'') ELSE orden END WHERE id=?",
                      (status, nu_iso(), laest, pid))

    def saet_ean(self, pid: int, raekker: list[tuple[str, str, str]]) -> int:
        """Gemmer EAN-numrene læst i DDD: (farve, størrelse, EAN), og rækkefølgen af farver og størrelser. Rækker, der ikke er på varelisten, springes over
        (DDD viser også størrelser, der aldrig har været handlet)."""
        orden = {navn: list(dict.fromkeys(_n(r[i]) for r in raekker)) for i, navn in enumerate(("farver", "stoerrelser"))}
        with self.db.forbindelse() as c:
            c.execute("UPDATE produkt SET orden=? WHERE id=?", (json.dumps(orden, ensure_ascii=False) if raekker else "", pid))
        edb = {}
        for v in self.hent(pid)["variantliste"]:
            edb.setdefault(_n(v["tekst"]), []).append(v["edbnr"])
        gem = []
        for farve, stoerrelse, ean in raekker:
            numre = edb.get(_n("/".join(x for x in (farve, stoerrelse) if x)), [])
            if len(numre) != 1 or not ean:
                continue
            if ean.startswith("2999") and ean != ddd_ean(numre[0]):
                raise ValueError(f"EAN {ean} passer ikke til EDB-nr. {numre[0]}")
            gem.append((numre[0], ean, nu_iso()))
        with self.db.forbindelse() as c:
            c.executemany("INSERT OR REPLACE INTO variant_ean VALUES (?,?,?)", gem)
        return len(gem)

    def naeste_uden_web(self, levnr: int, antal: int) -> list[dict]:
        """De varer, hvis webshop-flueben aldrig er læst, eller er læst for længst siden. Dobbelte varer springes over."""
        varer = [v for v in self.liste(levnr) if v["ens"] == 1]
        return sorted(varer, key=lambda v: (v["web_tid"] or "", not v["paa_lager"]))[:antal]

    def saet_opslag(self, pid: int, b) -> None:
        """Gemmer datoerne fra DDD's opslag (webshop_robot.Bevaegelser). b=None: varen kunne ikke læses."""
        with self.db.forbindelse() as c:
            c.execute("UPDATE produkt SET koeb_foerst=?, koeb_sidst=?, salg_foerst=?, salg_sidst=?, opslag_lager=?, "
                      "opslag_tid=?, tal=?, aendret=0 WHERE id=?",
                      (*(d.isoformat() if d else None for d in (b.koeb_foerst, b.koeb_sidst, b.salg_foerst, b.salg_sidst)),
                       b.lager, nu_iso(), json.dumps(b.tal, ensure_ascii=False) if b.tal else "", pid) if b else
                      (None, None, None, None, None, nu_iso(), "", pid))

    def naeste_uden_opslag(self, levnr: int, antal: int) -> list[dict]:
        """Udsolgte varer, hvis datoer mangler eller er for gamle. Dobbelte varer springes over."""
        graense = iso(nu() - timedelta(days=OPSLAG_GYLDIG_DAGE - 5))
        varer = [v for v in self.liste(levnr, lager="nej") if v["ens"] == 1 and (v["opslag_tid"] or "") < graense]
        return sorted(varer, key=lambda v: v["opslag_tid"] or "")[:antal]

    def naeste_til_natten(self, antal: int) -> tuple[str, list[dict]]:
        """Hvad robotten skal læse nu: ('status' eller 'datoer', varer). Se rækkefølgen i natkoersel.py."""
        gammel = iso(nu() - timedelta(days=OPSLAG_GYLDIG_DAGE - 5))
        uge = iso(nu() - timedelta(days=7))
        fejl = iso(nu() - timedelta(days=3))  # varer, der ikke kunne læses, prøves igen efter tre dage
        # Månedens og årets tal begynder forfra den 1., så varer på lager læses igen dér
        maaned = iso(nu().astimezone(DK).replace(day=1, hour=0, minute=0, second=0, microsecond=0))
        varer = [v for v in self.liste() if v["ens"] == 1]

        def web(v, graense):
            return (v["web_tid"] or "") < (fejl if v["web"] == "fejl" else graense)

        def opslag(v):
            return v["tal"] is None and v["paa_lager"] or (v["opslag_tid"] or "") < (
                fejl if v["opslag_lager"] is None else maaned if v["paa_lager"] else gammel)
        for art, valgt in (
                ("datoer", [v for v in varer if v["aendret"] and v["opslag_tid"] and (v["opslag_lager"] is not None or opslag(v))]),
                ("status", [v for v in varer if v["paa_lager"] and web(v, gammel)]),
                ("status", [v for v in varer if v["paa_lager"] and v["orden"] is None and v["web"] != "fejl"]),
                ("datoer", [v for v in varer if v["paa_lager"] and opslag(v)]),
                ("datoer", [v for v in varer if not v["paa_lager"] and v["sumo"] == "ja" and opslag(v)]),
                ("status", [v for v in varer if v["stille"] and v["web"] != "nej" and web(v, uge)]),
                ("datoer", [v for v in varer if not v["paa_lager"] and opslag(v)])):
            if valgt:
                return art, sorted(valgt, key=lambda v: (v["web_tid"] if art == "status" else v["opslag_tid"]) or "")[
                    :antal * (4 if art == "datoer" else 1)]  # et opslag tager omkring tre sekunder
        return "", []

    def fremdrift(self) -> dict:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT COUNT(*) AS varer, COALESCE(SUM(web NOT IN ('', 'fejl')),0) AS status, "
                          "COALESCE(SUM(opslag_lager IS NOT NULL),0) AS datoer FROM produkt").fetchone()
            b = c.execute("SELECT COUNT(DISTINCT v.produkt_id) FROM variant v JOIN sumo_variant k ON k.edbnr=v.edbnr "
                          "JOIN sumo_vare s ON s.id=k.sumo_id WHERE s.billede=1").fetchone()[0]
            e = c.execute("SELECT COUNT(*) FROM variant_ean").fetchone()[0]
        return {**dict(r), "billeder": b, "ean": e}

    # ---------- visning ----------
    _VARE = ("SELECT p.*, COUNT(v.edbnr) AS varianter, COALESCE(SUM(v.antal),0) AS antal, "
             "COALESCE(MAX(v.antal),0) > 0 AS paa_lager, MIN(v.salg_oere) AS salg_oere, MIN(v.kost_oere) AS kost_oere, "
             "(SELECT COUNT(*) FROM produkt d WHERE d.levnr=p.levnr AND d.vgr=p.vgr AND d.varenr=p.varenr "
             " AND d.dessin=p.dessin) AS ens "
             "FROM produkt p LEFT JOIN variant v ON v.produkt_id=p.id ")

    _VARIANT = ("SELECT v.*, a.ean AS laest_ean, s.id AS sumo_id, s.aktiv AS sumo_aktiv, s.tjekket AS sumo_tjekket, COALESCE(s.billede,0) AS har_billede FROM variant v "
                "LEFT JOIN sumo_variant k ON k.edbnr=v.edbnr LEFT JOIN sumo_vare s ON s.id=k.sumo_id "
                "LEFT JOIN variant_ean a ON a.edbnr=v.edbnr ")

    @staticmethod
    def _egne(c, pid: int | None = None) -> dict[int, list[dict]]:
        """produkt-id -> de billeder, der er lagt op i appen, med hovedbilledet først."""
        ud: dict[int, dict[int, dict]] = {}
        for r in c.execute("SELECT v.produkt_id, v.edbnr, b.id, b.bredde, b.hoejde, b.tid FROM eget_billede b JOIN eget_billede_variant k "
                           "ON k.billede_id=b.id JOIN variant v ON v.edbnr=k.edbnr WHERE b.fjernet IS NULL"
                           + (" AND v.produkt_id=?" if pid is not None else "") + " ORDER BY b.orden, b.id", (pid,) if pid is not None else ()):
            ud.setdefault(r["produkt_id"], {}).setdefault(r["id"], {k: r[k] for k in ("id", "bredde", "hoejde", "tid")} | {"edb": set()})["edb"].add(r["edbnr"])
        return {p: list(b.values()) for p, b in ud.items()}

    @staticmethod
    def _med_billeder(p: dict, egne: list[dict]) -> dict:
        """billeder: egne billeder ('e' og nummeret) og derefter SUMOshop-varer med billede, på lager og aktive først. sumo: '' (findes ikke), 'ja' eller 'nej' (vises)."""
        v = p["variantliste"]
        for x in v:
            x["ean"] = x["laest_ean"] or ddd_ean(x["edbnr"])
        p["egne"], lager = egne, {x["edbnr"] for x in v if x["antal"] > 0}
        p["billeder"] = [f"e{b['id']}" for b in sorted(egne, key=lambda b: not b["edb"] & lager)] + list(dict.fromkeys(x["sumo_id"] for x in sorted(
            (x for x in v if x["har_billede"]), key=lambda x: (x["antal"] <= 0, not x["sumo_aktiv"]))))
        # Klar til oprydning: 0 på lager i både vareliste og opslag, og ingen køb eller salg i 13 måneder. En vare helt
        # uden datoer er ikke med: den kan være nyoprettet og på vej hjem.
        p["sidst_aktiv"] = max(filter(None, (p["koeb_sidst"], p["salg_sidst"])), default=None)
        p["stille"] = bool(
            p["sidst_aktiv"] and p["opslag_lager"] == 0 and all(x["antal"] == 0 for x in v)
            and p["opslag_tid"] >= iso(nu() - timedelta(days=OPSLAG_GYLDIG_DAGE))
            and p["sidst_aktiv"] < stille_graense())
        p["tal"] = json.loads(p["tal"]) if p["tal"] else p["tal"]
        p["sumo"] = "ja" if any(x["sumo_aktiv"] for x in v) else "nej" if any(x["sumo_id"] for x in v) else ""
        return p

    def sumo_varer(self, pid: int) -> list[int]:
        """Produktets varer i SUMOshop (typisk én pr. farve)."""
        with self.db.forbindelse() as c:
            return [r[0] for r in c.execute("SELECT DISTINCT k.sumo_id FROM variant v JOIN sumo_variant k ON k.edbnr=v.edbnr "
                                            "WHERE v.produkt_id=? ORDER BY k.sumo_id", (pid,))]

    def foerste_billeder(self) -> dict[int, int | str]:
        """produkt-id -> et eget billede eller en SUMOshop-vare med billede."""
        with self.db.forbindelse() as c:
            return dict(c.execute("SELECT v.produkt_id, MAX(s.id) FROM variant v JOIN sumo_variant k ON k.edbnr=v.edbnr "
                                  "JOIN sumo_vare s ON s.id=k.sumo_id WHERE s.billede=1 GROUP BY v.produkt_id").fetchall()) | {
                p: f"e{b[0]['id']}" for p, b in self._egne(c).items()}

    def billed_urler(self, edbnumre) -> dict[int, str]:
        """edbnr -> adressen på et billede: farvens eget, ellers farvens i SUMOshop, ellers et af varens andre.
        Numre uden billede er ikke med. Adresserne kræver ejerens login."""
        numre = json.dumps([int(n) for n in edbnumre if n])
        with self.db.forbindelse() as c:
            egne = dict(c.execute("SELECT k.edbnr, 'e' || b.id FROM eget_billede b JOIN eget_billede_variant k ON k.billede_id=b.id WHERE "
                                  "b.fjernet IS NULL AND k.edbnr IN (SELECT value FROM json_each(?)) ORDER BY b.orden DESC, b.id DESC", (numre,)).fetchall())
            sumo = dict(c.execute("SELECT k.edbnr, s.id FROM sumo_variant k JOIN sumo_vare s ON s.id=k.sumo_id WHERE s.billede=1 "
                                  "AND k.edbnr IN (SELECT value FROM json_each(?))", (numre,)).fetchall())
            varer = dict(c.execute("SELECT edbnr, produkt_id FROM variant WHERE edbnr IN (SELECT value FROM json_each(?))", (numre,)).fetchall())
        andre = self.foerste_billeder() if varer.keys() - egne.keys() - sumo.keys() else {}
        ud = {n: andre[p] for n, p in varer.items() if p in andre} | sumo | egne
        return {n: f"/butiksdata/produkter/billede/{b}" for n, b in ud.items()}

    def varianter_hos(self, levnumre) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute(
                "SELECT v.edbnr, v.produkt_id, v.tekst, v.salg_oere, p.levnr, p.vgr, p.varenr, p.dessin, p.webshop FROM variant v "
                "JOIN produkt p ON p.id=v.produkt_id WHERE p.levnr IN (SELECT value FROM json_each(?))", (json.dumps(list(levnumre)),))]

    def leverandoerer(self) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute(
                "SELECT levnr, COUNT(*) AS varer, SUM(EXISTS (SELECT 1 FROM variant v WHERE v.produkt_id=p.id AND v.antal>0)) "
                "AS paa_lager, SUM(web IN ('ja','delvis') AND NOT EXISTS (SELECT 1 FROM variant v WHERE v.produkt_id=p.id AND v.antal>0)) AS med_flueben, "
                "SUM(web IN ('','fejl') AND NOT EXISTS (SELECT 1 FROM variant v WHERE v.produkt_id=p.id AND v.antal>0)) AS ulaest, MAX(sidst_set) AS sidst_set FROM produkt p GROUP BY levnr ORDER BY levnr")]

    def til_oprydning(self, levnre=None, krav: str = STILLE) -> list[dict]:
        """Varer, hvis webshop-flueben kan fjernes: {id, levnr, kendt}. kendt=False: fluebenene er ikke læst i DDD endnu.
        Kun udsolgte varer, og ikke dem, vi ved er købt eller solgt inden for 13 måneder, medmindre krav siger noget andet. Dem, kunderne kan se i webshoppen, først, så dem på lager, og ellers dem med kendt flueben først, så dem med ja på varelisten, for de har næsten altid flueben. Dobbelte varer er kun med ved INTET, for så skal de alle væk."""
        hvor, arg = "", []
        if levnre is not None:
            hvor, arg = " AND p.levnr IN (SELECT value FROM json_each(?))", [json.dumps(list(levnre))]
        lager = "(EXISTS (SELECT 1 FROM variant v WHERE v.produkt_id=p.id AND v.antal>0) OR COALESCE(p.opslag_lager,0)<>0)"
        aktiv = "EXISTS (SELECT 1 FROM variant v JOIN sumo_variant s ON s.edbnr=v.edbnr JOIN sumo_vare w ON w.id=s.sumo_id WHERE v.produkt_id=p.id AND w.aktiv=1)"
        ens = "(SELECT COUNT(*) FROM produkt d WHERE d.levnr=p.levnr AND d.vgr=p.vgr AND d.varenr=p.varenr AND d.dessin=p.dessin)"
        if krav != INTET:
            hvor += f" AND NOT {lager} AND {ens}=1"
        if krav == STILLE:
            hvor += " AND MAX(COALESCE(p.koeb_sidst,''), COALESCE(p.salg_sidst,''))<?"
            arg.append(stille_graense())
        with self.db.forbindelse() as c:
            return [{**dict(r), "kendt": bool(r["kendt"])} for r in c.execute(
                "SELECT p.id, p.levnr, p.web IN ('ja','delvis') AS kendt FROM produkt p WHERE p.web<>'nej'" + hvor +
                f" ORDER BY {aktiv} DESC, {lager} DESC, {ens}>1, kendt DESC, p.webshop='ja' DESC, p.levnr, p.varenr, p.id", arg)]

    def plads(self, pid: int) -> tuple[int, int]:
        """(nr, ens): varens plads blandt dem med samme leverandør, varegruppe, varenr og navn, og hvor mange der er."""
        with self.db.forbindelse() as c:
            ider = [r[0] for r in c.execute("SELECT d.id FROM produkt d JOIN produkt p ON d.levnr=p.levnr AND d.vgr=p.vgr AND d.varenr=p.varenr "
                                            "AND d.dessin=p.dessin WHERE p.id=? ORDER BY d.id", (pid,))]
        return ider.index(pid), len(ider)

    def liste(self, levnr: int | None = None, soeg: str = "", lager: str = "", web: str = "", maks: int | None = None, billede: str = "", ider: list[int] | None = None) -> list[dict]:
        """lager: 'ja' = mindst én farve/størrelse på lager, 'nej' = hele familien er udsolgt. billede: 'mangler' = varen har slet intet billede."""
        hvor, arg = [], []
        kun = json.dumps(ider) if ider is not None else None
        if kun is not None:
            hvor.append("p.id IN (SELECT value FROM json_each(?))")
            arg.append(kun)
        if levnr is not None:
            hvor.append("p.levnr=?")
            arg.append(levnr)
        if soeg.strip():
            t = soeg.strip()
            edb = int(t[4:12]) if len(t) == 13 and t.isdigit() and t.startswith("2999") else int(t) if t.isdigit() else -1
            hvor.append("(p.varenr LIKE ? OR p.dessin LIKE ? OR EXISTS (SELECT 1 FROM variant e LEFT JOIN variant_ean a "
                        "ON a.edbnr=e.edbnr WHERE e.produkt_id=p.id AND (e.edbnr=? OR a.ean=?)))")
            arg += [f"%{t}%"] * 2 + [min(edb, 2**62), t]
        if web == "skjult":  # flueben i DDD, men varen kan ikke købes i webshoppen
            aktiv = "FROM variant e JOIN sumo_variant s ON s.edbnr=e.edbnr JOIN sumo_vare w ON w.id=s.sumo_id WHERE e.produkt_id=p.id"
            hvor.append(f"p.web='ja' AND EXISTS (SELECT 1 {aktiv}) AND NOT EXISTS (SELECT 1 {aktiv} AND w.aktiv=1)")
        elif web:  # 'ulaest' = fluebenene er ikke læst endnu
            hvor.append("p.web=?")
            arg.append("" if web == "ulaest" else web)
        if billede == "mangler":
            hvor.append("NOT EXISTS (SELECT 1 FROM variant e JOIN sumo_variant s ON s.edbnr=e.edbnr JOIN sumo_vare w ON w.id=s.sumo_id "
                        "WHERE e.produkt_id=p.id AND w.billede=1) AND NOT EXISTS (SELECT 1 FROM variant e JOIN eget_billede_variant k "
                        "ON k.edbnr=e.edbnr JOIN eget_billede b ON b.id=k.billede_id WHERE e.produkt_id=p.id AND b.fjernet IS NULL)")
        sql = self._VARE + ("WHERE " + " AND ".join(hvor) if hvor else "") + " GROUP BY p.id"
        sql += {"ja": " HAVING paa_lager", "nej": " HAVING NOT paa_lager"}.get(lager, "")
        sql += " ORDER BY p.levnr, p.varenr, p.dessin, p.id"
        if maks:
            sql += f" LIMIT {int(maks)}"
        with self.db.forbindelse() as c:
            varer = {r["id"]: {**dict(r), "variantliste": []} for r in c.execute(sql, arg)}
            for r in c.execute(self._VARIANT + ("WHERE v.produkt_id IN (SELECT value FROM json_each(?)) " if kun is not None else "")
                               + "ORDER BY v.produkt_id, v.nr", (kun,) if kun is not None else ()):
                if r["produkt_id"] in varer:
                    varer[r["produkt_id"]]["variantliste"].append(dict(r))
            egne = self._egne(c)
        return [self._med_billeder(v, egne.get(v["id"], [])) for v in varer.values()]

    def hent(self, pid: int) -> dict | None:
        with self.db.forbindelse() as c:
            p = c.execute(self._VARE + "WHERE p.id=? GROUP BY p.id", (pid,)).fetchone()
            if not p:
                return None
            v = [dict(r) for r in c.execute(self._VARIANT + "WHERE v.produkt_id=? ORDER BY v.nr", (pid,))]
            egne = self._egne(c, pid).get(pid, [])
        return sorter(self._med_billeder({**dict(p), "variantliste": v}, egne))

    def seneste(self, antal: int = 5) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute("SELECT * FROM indlaesning ORDER BY id DESC LIMIT ?", (antal,))]
