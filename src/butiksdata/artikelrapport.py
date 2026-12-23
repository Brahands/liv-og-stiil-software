"""Læser DDD's "Liv & Stiil leverandør-report" bestilt med Niveau = Katalogvarer (én linje pr. artikel).

Kolonner pr. linje: Lev. Vgr. varenr+tekst [ja] Afsætning, Nettooms., Nettooms. sidste år, Indx,
B.a. beløb, B.a. beløb sidste år, U.lag ant, U.lag ant sidste år, U.lag bel, U.lag bel sidste år.
Beløb er hele kroner. Nettooms. er inkl. moms; bruttoavance og lagerværdi er ekskl. moms.
'ja' betyder, at varen er i webshoppen. Varenummer og tekst står i samme felt uden fast skel:
første ord gemmes som varenr (bedste gæt), og hele feltet gemmes som beskrivelse.
Rapportens "I alt"-linje bruges som kontrolsum (antal præcist, beløb med afrundingstolerance).
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime

TAL = ["afsaetning", "netto", "netto_sa", "indx", "ba", "ba_sa", "ulag_ant", "ulag_ant_sa", "ulag_bel", "ulag_bel_sa"]
SUM_TAL = [t for t in TAL if t != "indx"]

# DDD skriver stjerner i Indx, når tallet er for stort til kolonnen. I de andre felter mangler der så et rigtigt tal
_TAL = r"((?:-?\d+ ){3}(?:-?\d+|\*+) (?:-?\d+ ){5}-?\d+)$"
LINJE = re.compile(r"^(\d+) (\d+) (.+?) " + _TAL)
I_ALT = re.compile(r"^I alt (\d\d/\d\d/\d{4}) - (\d\d/\d\d/\d{4}) " + _TAL)


class IkkeArtikelrapport(ValueError):
    pass


@dataclass
class Artikel:
    lev: int
    vgr: int
    varenr: str
    beskrivelse: str
    webshop: bool
    tal: dict[str, int]


@dataclass
class Artikelrapport:
    fra: date
    til: date
    artikler: list[Artikel] = field(default_factory=list)
    i_alt: dict[str, int] = field(default_factory=dict)

    def summer(self) -> dict[str, int]:
        return {t: sum(a.tal[t] for a in self.artikler) for t in SUM_TAL}


def _d(t: str) -> date:
    return datetime.strptime(t, "%d/%m/%Y").date()


def laes_tekst(tekst: str) -> Artikelrapport:
    hoved = tekst[:1500]
    if "leverandør-report" not in hoved or "Katalogvarer vises" not in hoved:
        raise IkkeArtikelrapport("Ikke en Liv & Stiil leverandør-report på katalogniveau.")
    m = re.search(r"Periode (\d\d/\d\d/\d{4}) - (\d\d/\d\d/\d{4})", tekst)
    if not m:
        raise IkkeArtikelrapport("Kunne ikke finde rapportens periode.")
    r = Artikelrapport(_d(m.group(1)), _d(m.group(2)))
    for linje in tekst.splitlines():
        linje = linje.strip()
        if (t := I_ALT.match(linje)):
            r.i_alt = {k: int(v) for k, v in zip(TAL, t.group(3).split()) if k != "indx"}
            continue
        if not (a := LINJE.match(linje)):
            continue
        felt = a.group(3).split()
        webshop = len(felt) > 1 and felt[-1] == "ja"
        if webshop:
            felt = felt[:-1]
        r.artikler.append(Artikel(int(a.group(1)), int(a.group(2)), felt[0], " ".join(felt), webshop,
                                  dict(zip(TAL, (0 if x[0] == "*" else int(x) for x in a.group(4).split())))))
    if not r.i_alt:
        raise IkkeArtikelrapport("Rapporten mangler 'I alt'-linjen. Er den hentet helt?")
    # Antal skal passe præcist. Beløb er afrundet til hele kroner pr. linje, så summen må afvige op til ½ kr pr. linje.
    tolerance = {k: 0 if k in ("afsaetning", "ulag_ant", "ulag_ant_sa") else len(r.artikler) // 2 + 1 for k in SUM_TAL}
    summer = r.summer()
    forskel = {k: (summer[k], r.i_alt[k]) for k in SUM_TAL if abs(summer[k] - r.i_alt[k]) > tolerance[k]}
    if forskel:
        raise IkkeArtikelrapport(f"Linjerne summer ikke til 'I alt': {forskel}")
    return r


def laes_pdf(data: bytes) -> Artikelrapport:
    import pdfplumber

    if not data.startswith(b"%PDF"):
        raise IkkeArtikelrapport("Filen er ikke en PDF.")
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        tekst = "\n".join((s.extract_text() or "") for s in pdf.pages)
    return laes_tekst(tekst)
