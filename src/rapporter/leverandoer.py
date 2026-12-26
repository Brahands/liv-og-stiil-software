"""Leverandørrapporten: salg, bruttoavance og lager pr. leverandør, varegruppe eller artikel.

Tallene kommer fra DDD's "Liv & Stiil leverandør-report" (Niveau = Katalogvarer), som robotten henter én
gang pr. måned (måned til dato) og gemmer i butiksdata.db (artikel_salg). En periode består derfor af hele
måneder: fra-datoens måned til til-datoens måned. Salg og avance lægges sammen over månederne, mens lageret
er det, der lå ved periodens slutning (den sidste måned i perioden).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

NIVEAUER = {"lev": "Leverandør", "vgr": "Varegruppe", "artikel": "Artikel",
            "levvgr": "Leverandør med varegrupper", "vgrlev": "Varegruppe med leverandører"}
# Krydsrapporterne: linjerne er (leverandør, varegruppe) samlet under en overlinje.
KRYDS = {"levvgr": "lev", "vgrlev": "vgr"}

KOLONNER = {  # nøgle: (overskrift, er tal)
    "navn": ("Navn", False),
    "afsaetning": ("Solgt stk.", True),
    "netto": ("Nettooms.", True),
    "netto_sa": ("Sidste år", True),
    "indx": ("Indeks", True),
    "ba": ("Bruttoavance", True),
    "ba_sa": ("B.a. sidste år", True),
    "ba_pct": ("Avance %", True),
    "andel": ("Andel %", True),
    "ulag_ant": ("Lager stk.", True),
    "ulag_bel": ("Lagerværdi", True),
}
SUM_FELTER = ("afsaetning", "netto", "netto_sa", "ba", "ba_sa")
LAGER_FELTER = ("ulag_ant", "ulag_ant_sa", "ulag_bel", "ulag_bel_sa")


@dataclass
class Linje:
    noegle: tuple
    navn: str
    lev: int | None = None
    vgr: int | None = None
    varenr: str = ""
    webshop: bool = False
    tal: dict = field(default_factory=lambda: dict.fromkeys(SUM_FELTER + LAGER_FELTER, 0))

    def beregn(self, total_netto: int) -> None:
        t = self.tal
        t["indx"] = round(t["netto"] / t["netto_sa"] * 100) if t["netto_sa"] > 0 else None
        # Omsætning er inkl. moms, bruttoavance ekskl. moms: avance % af omsætning ekskl. moms.
        t["ba_pct"] = round(t["ba"] / (t["netto"] / 1.25) * 100, 1) if t["netto"] > 0 else None
        t["andel"] = round(t["netto"] / total_netto * 100, 1) if total_netto > 0 else None


@dataclass
class Rapport:
    fra: date | None
    til: date | None
    maaneder: list[str]
    niveau: str
    linjer: list[Linje]
    i_alt: Linje
    manglende: list[str]          # måneder i perioden, som appen ikke har tal for endnu
    sidste_dato: str | None       # sidste dag med i tallene
    grupper: list = field(default_factory=list)  # krydsrapporter: [(overlinje, [linjer])]


def maaneder_i(fra: date, til: date) -> list[str]:
    ud, d = [], fra.replace(day=1)
    while d <= til:
        ud.append(f"{d:%Y-%m}")
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return ud


def navne(c) -> dict:
    ud = {"lev": {}, "vgr": {}}
    for r in c.execute("SELECT type, nr, navn FROM navn"):
        ud.setdefault(r["type"], {})[r["nr"]] = r["navn"]
    return ud


def lav(db, fra: date, til: date, niveau: str = "lev", lev: int | None = None, vgr: int | None = None,
        soeg: str = "", kun_webshop: bool = False, sorter: str = "netto", faldende: bool = True) -> Rapport:
    if niveau not in NIVEAUER:
        niveau = "lev"
    if til < fra:
        fra, til = til, fra
    oenskede = maaneder_i(fra, til)
    with db.forbindelse() as c:
        n = navne(c)
        kendte = {r["maaned"]: r["til"] for r in c.execute("SELECT maaned, til FROM artikel_rapport")}
        maaneder = [m for m in oenskede if m in kendte]
        sidste = maaneder[-1] if maaneder else None
        rows = c.execute(
            f"SELECT * FROM artikel_salg WHERE maaned IN ({','.join('?' * len(maaneder))})", maaneder
        ).fetchall() if maaneder else []

    soeg = soeg.strip().lower()
    grupper: dict[tuple, Linje] = {}
    for r in rows:
        if lev is not None and r["lev"] != lev:
            continue
        if vgr is not None and r["vgr"] != vgr:
            continue
        if kun_webshop and not r["webshop"]:
            continue
        if soeg and soeg not in r["beskrivelse"].lower():
            continue
        if niveau == "lev":
            k, navn = (r["lev"],), n["lev"].get(r["lev"], f"Leverandør {r['lev']}")
        elif niveau == "vgr":
            k, navn = (r["vgr"],), n["vgr"].get(r["vgr"], f"Varegruppe {r['vgr']}")
        elif niveau in KRYDS:
            k = (r["lev"], r["vgr"])
            navn = (n["vgr"].get(r["vgr"], f"Varegruppe {r['vgr']}") if niveau == "levvgr"
                    else n["lev"].get(r["lev"], f"Leverandør {r['lev']}"))
        else:
            k, navn = (r["lev"], r["vgr"], r["beskrivelse"].lower()), r["beskrivelse"]
        li = grupper.get(k)
        if not li:
            li = grupper[k] = Linje(k, navn, lev=r["lev"] if niveau != "vgr" else None,
                                    vgr=r["vgr"] if niveau != "lev" else None,
                                    varenr=r["varenr"] if niveau == "artikel" else "")
        li.webshop = li.webshop or bool(r["webshop"])
        t = li.tal
        t["afsaetning"] += r["afsaetning"]
        t["netto"] += r["netto_kr"]
        t["netto_sa"] += r["netto_sa_kr"]
        t["ba"] += r["ba_kr"]
        t["ba_sa"] += r["ba_sa_kr"]
        if r["maaned"] == sidste:  # lager = ved periodens slutning
            t["ulag_ant"] += r["ulag_ant"]
            t["ulag_ant_sa"] += r["ulag_ant_sa"]
            t["ulag_bel"] += r["ulag_bel_kr"]
            t["ulag_bel_sa"] += r["ulag_bel_sa_kr"]

    linjer = list(grupper.values())
    i_alt = Linje(("i alt",), "I alt")
    for li in linjer:
        for f in SUM_FELTER + LAGER_FELTER:
            i_alt.tal[f] += li.tal[f]
    for li in linjer + [i_alt]:
        li.beregn(i_alt.tal["netto"])

    linjer = _sorter(linjer, sorter, faldende)

    over = []
    if niveau in KRYDS:
        felt = KRYDS[niveau]
        hoved: dict[int, Linje] = {}
        for li in linjer:
            nr = getattr(li, felt)
            o = hoved.get(nr)
            if not o:
                o = hoved[nr] = Linje((nr,), n[felt].get(nr, f"{'Leverandør' if felt == 'lev' else 'Varegruppe'} {nr}"),
                                      **{felt: nr})
            for f in SUM_FELTER + LAGER_FELTER:
                o.tal[f] += li.tal[f]
        for o in hoved.values():
            o.beregn(i_alt.tal["netto"])
        over = [(o, [li for li in linjer if getattr(li, felt) == o.noegle[0]])
                for o in _sorter(list(hoved.values()), sorter, faldende)]

    return Rapport(fra, til, maaneder, niveau, linjer, i_alt,
                   manglende=[m for m in oenskede if m not in kendte],
                   sidste_dato=kendte.get(sidste) if sidste else None, grupper=over)


def _sorter(linjer: list[Linje], sorter: str, faldende: bool) -> list[Linje]:
    if sorter == "navn":
        return sorted(linjer, key=lambda li: li.navn.lower(), reverse=faldende)
    if sorter not in KOLONNER:
        return linjer
    # Tomme værdier (fx indeks uden salg sidste år) altid nederst
    med = [li for li in linjer if li.tal.get(sorter) is not None]
    uden = [li for li in linjer if li.tal.get(sorter) is None]
    med.sort(key=lambda li: li.tal[sorter], reverse=faldende)
    return med + sorted(uden, key=lambda li: li.navn.lower())


def leverandoerer(db) -> list[tuple[int, str]]:
    """Leverandører, der har salg eller lager i de hentede rapporter, sorteret efter navn."""
    with db.forbindelse() as c:
        n = navne(c)["lev"]
        nr = [r["lev"] for r in c.execute("SELECT DISTINCT lev FROM artikel_salg")]
    return sorted(((x, n.get(x, f"Leverandør {x}")) for x in nr), key=lambda p: p[1].lower())


def varegrupper(db) -> list[tuple[int, str]]:
    with db.forbindelse() as c:
        n = navne(c)["vgr"]
        nr = [r["vgr"] for r in c.execute("SELECT DISTINCT vgr FROM artikel_salg")]
    return sorted(((x, n.get(x, f"Varegruppe {x}")) for x in nr), key=lambda p: p[1].lower())


def hentede_perioder(db) -> tuple[str | None, str | None]:
    with db.forbindelse() as c:
        r = c.execute("SELECT MIN(fra) AS fra, MAX(til) AS til FROM artikel_rapport").fetchone()
    return (r["fra"], r["til"]) if r else (None, None)
