"""Læser DDD Retails "Finansrapport" (dagsrapport fra kassen) fra PDF.

Tallene i rapporten er inkl. moms, undtagen vareforbrug og bruttoavance, som er ekskl. moms.
En tom rapport (kun stjerner) betyder, at butikken var lukket den dag.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import date, datetime


class IkkeFinansrapport(ValueError):
    pass


@dataclass
class Finansrapport:
    fra: date
    til: date
    lager: str
    udskrevet: datetime | None
    lukket: bool
    netto1: int = 0           # øre, Nettoomsætning i alt 1 (varer)
    netto2: int = 0           # øre, Nettoomsætning i alt 2 (varer + gavekort/tilgodesedler)
    antal: int = 0            # stk. i Nettoomsætning i alt 1
    vareforbrug: int = 0      # øre, ekskl. moms
    bruttoavance: int = 0     # øre, ekskl. moms
    gavekort_udstedt: int = 0
    gavekort_indloest: int = 0

    @property
    def en_dag(self) -> bool:
        return self.fra == self.til


def oere(tekst: str) -> int:
    """'26242,00' -> 2624200, '-1.908,00' -> -190800"""
    t = tekst.replace(".", "").replace(",", ".")
    return round(float(t) * 100)


def _dato(t: str) -> date:
    return datetime.strptime(t, "%d/%m/%Y").date()


BELOEB = r"(-?[\d.]+,\d\d)\s*DKK"


def laes_tekst(tekst: str) -> Finansrapport:
    if "Finansrapport" not in tekst[:200]:
        raise IkkeFinansrapport("Filen er ikke en finansrapport fra DDD.")
    linjer = [l.strip() for l in tekst.splitlines() if l.strip()]
    periode = None
    for l in linjer[:8]:
        m = re.match(r"^(\d\d/\d\d/\d{4})(?:\s*-\s*(\d\d/\d\d/\d{4}))?\s+Side\b", l)
        if m:
            periode = (_dato(m.group(1)), _dato(m.group(2) or m.group(1)))
            break
    if not periode:
        raise IkkeFinansrapport("Kunne ikke finde rapportens dato.")
    lager = ""
    udskrevet = None
    m = re.search(r"^(.*?)\s+Tid\s+(\d\d:\d\d)", tekst, re.M)
    if m:
        lager = m.group(1).strip()
    m2 = re.search(r"Dato\s+(\d\d/\d\d/\d{4})", tekst)
    if m2 and m:
        udskrevet = datetime.strptime(f"{m2.group(1)} {m.group(2)}", "%d/%m/%Y %H:%M")

    def find(moenster: str) -> re.Match | None:
        return re.search(moenster, tekst)

    n1 = find(r"Nettoomsætning i alt 1\s+" + BELOEB + r"\s+(-?\d+)\s*Stk")
    r = Finansrapport(fra=periode[0], til=periode[1], lager=lager, udskrevet=udskrevet, lukket=n1 is None)
    if n1 is None:
        return r
    r.netto1, r.antal = oere(n1.group(1)), int(n1.group(2))
    n2 = find(r"Nettoomsætning i alt 2\s+" + BELOEB)
    r.netto2 = oere(n2.group(1)) if n2 else r.netto1
    if m := find(r"Vareforbrug\s+" + BELOEB):
        r.vareforbrug = oere(m.group(1))
    if m := find(r"Bruttoavance\s+" + BELOEB):
        r.bruttoavance = oere(m.group(1))
    if m := find(r"Gavekort egne\s+" + BELOEB + r"\s+-?\d+\s*Stk\.?\s+" + BELOEB):
        r.gavekort_udstedt, r.gavekort_indloest = oere(m.group(1)), oere(m.group(2))
    return r


def laes_pdf(data: bytes) -> Finansrapport:
    import pdfplumber

    if not data.startswith(b"%PDF"):
        raise IkkeFinansrapport("Filen er ikke en PDF.")
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        tekst = "\n".join((s.extract_text() or "") for s in pdf.pages[:3])
    return laes_tekst(tekst)
