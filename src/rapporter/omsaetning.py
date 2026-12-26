"""Omsætning til dato mod sidste år: dag, måned, kvartal, halvår og regnskabsår (1/7-30/6).

Tallene kommer fra de daglige finansrapporter fra DDD (dagsrapport i butiksdata.db). En periode,
der ikke er slut, tæller kun til og med den valgte dag, og sidste år tæller de samme datoer.
Dagen sammenlignes med samme ugedag sidste år (52 uger tilbage).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

FELTER = {"netto2": "netto2_oere", "netto1": "netto1_oere"}
MAANEDER = ["jan", "feb", "mar", "apr", "maj", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]


def sidste_aar(d: date) -> date:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:  # 29. februar
        return d.replace(year=d.year - 1, day=28)


def fy_start(d: date) -> date:
    return date(d.year if d.month >= 7 else d.year - 1, 7, 1)


def plus_maaneder(d: date, n: int) -> date:
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, 1)


def maaned_slut(d: date) -> date:
    return plus_maaneder(d.replace(day=1), 1) - timedelta(days=1)


@dataclass
class Periode:
    navn: str
    under: str          # fx "1. dec. til 25. dec."
    fra: date
    til: date
    sa_fra: date
    sa_til: date
    sa_hele_til: date   # sidste års hele periode slutter her
    tal: int = 0
    sa: int = 0
    sa_hele: int = 0
    ba: int = 0
    ba_sa: int = 0
    netto1: int = 0     # til avance %
    netto1_sa: int = 0
    mangler: int = 0    # dage uden rapport i perioden

    @property
    def indeks(self):
        return round(self.tal / self.sa * 100) if self.sa > 0 else None

    @property
    def forskel(self):
        return self.tal - self.sa

    @property
    def andel_af_hele(self):
        return self.tal / self.sa_hele * 100 if self.sa_hele > 0 else None

    @property
    def ba_pct(self):
        return self.ba / (self.netto1 / 1.25) * 100 if self.netto1 > 0 else None

    @property
    def ba_pct_sa(self):
        return self.ba_sa / (self.netto1_sa / 1.25) * 100 if self.netto1_sa > 0 else None


def _kort(d: date) -> str:
    return f"{d.day}. {MAANEDER[d.month - 1]}."


def perioder(d: date) -> list[Periode]:
    """Perioderne til og med dagen d."""
    fy = fy_start(d)
    kv = plus_maaneder(fy, (d.month - 7) % 12 // 3 * 3)
    hv = plus_maaneder(fy, (d.month - 7) % 12 // 6 * 6)
    ud = [Periode("Dagen", f"mod {_kort(d - timedelta(days=364))} {d.year - 1} (samme ugedag)", d, d,
                  d - timedelta(days=364), d - timedelta(days=364), d - timedelta(days=364))]
    for navn, start, laengde in (("Måned til dato", d.replace(day=1), 1), ("Kvartal til dato", kv, 3),
                                 ("Halvår til dato", hv, 6), ("Regnskabsår til dato", fy, 12)):
        hele = plus_maaneder(start, laengde) - timedelta(days=1)
        ud.append(Periode(navn, f"{_kort(start)} til {_kort(d)}", start, d, sidste_aar(start), sidste_aar(d),
                          sidste_aar(hele)))
    return ud


def _sum(c, fra: date, til: date, felt: str) -> tuple[int, int, int, int]:
    r = c.execute(f"SELECT COALESCE(SUM({felt}),0), COALESCE(SUM(bruttoavance_oere),0), COALESCE(SUM(netto1_oere),0), "
                  "COUNT(*) FROM dagsrapport WHERE dato BETWEEN ? AND ?", (fra.isoformat(), til.isoformat())).fetchone()
    return r[0], r[1], r[2], r[3]


def beregn(db, d: date, maal: str = "netto2") -> list[Periode]:
    felt = FELTER.get(maal, FELTER["netto2"])
    ps = perioder(d)
    with db.forbindelse() as c:
        for p in ps:
            p.tal, p.ba, p.netto1, antal = _sum(c, p.fra, p.til, felt)
            p.sa, p.ba_sa, p.netto1_sa, _ = _sum(c, p.sa_fra, p.sa_til, felt)
            p.sa_hele = _sum(c, p.sa_fra, p.sa_hele_til, felt)[0]
            p.mangler = (p.til - p.fra).days + 1 - antal
    return ps


def maaned_for_maaned(db, d: date, maal: str = "netto2") -> list[dict]:
    """Regnskabsårets måneder: i år (til og med d), sidste år (hele måneden og samme dage) og akkumuleret."""
    felt = FELTER.get(maal, FELTER["netto2"])
    fy = fy_start(d)
    ud, akk, akk_sa = [], 0, 0
    with db.forbindelse() as c:
        for i in range(12):
            start = plus_maaneder(fy, i)
            slut = maaned_slut(start)
            igang = start <= d < slut
            i_aar = _sum(c, start, min(slut, d), felt)[0] if start <= d else None
            sa_hele = _sum(c, sidste_aar(start), sidste_aar(slut), felt)[0]
            sa_samme = _sum(c, sidste_aar(start), sidste_aar(d), felt)[0] if igang else sa_hele
            if i_aar is not None:
                akk += i_aar
                akk_sa += sa_samme
            ud.append({"maaned": f"{MAANEDER[start.month - 1]}. {start.year}", "i_aar": i_aar, "sa": sa_hele,
                       "sa_samme": sa_samme, "igang": igang,
                       "indeks": round(i_aar / sa_samme * 100) if i_aar is not None and sa_samme > 0 else None,
                       "akk": akk if i_aar is not None else None, "akk_sa": akk_sa if i_aar is not None else None})
    return ud


def seneste_dato(db, foer: date) -> date | None:
    with db.forbindelse() as c:
        r = c.execute("SELECT MAX(dato) FROM dagsrapport WHERE dato < ?", (foer.isoformat(),)).fetchone()
    return date.fromisoformat(r[0]) if r and r[0] else None
