"""Læser DDD's "Vareliste" (Udskrifter -> Vareliste): alle katalogvarer med varianter, EDB-numre og lager.

Listen har to slags linjer:
  <lev> <vgr> <lev. varenr.>/<dessin>[/<kampagne>]/<i webshop>       katalogvaren (den grå linje)
  <edb-nr.> <farve>[/<størrelse>] ... DKK <kost> <salg> <antal>      én variant, unik på EDB-nummeret
En vare kan fortsætte på næste side. Uden "Nulskip" er varer med 0 på lager med.
En linje, der ikke kan forstås, gør varen før den og resten af linjerne frem til næste katalogvare usikre. De varer
springes over. Er det mere end 1 % af varerne, afvises hele filen.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime

KATALOG = re.compile(r"^(\d+) (\d+)(?: (.*))?$")
JA_NEJ = {"ja", "nej", "jha", "jas", "kja", "hja"}  # webshop-feltet er fritekst, og slåfejlene findes i DDD
VARIANT = re.compile(r"^(\d+) (.*?)[. ]*\bDKK (-?[\d.]+,\d\d) (-?[\d.]+,\d\d) (-?[\d.]+)[. ]*$")
HOVED = re.compile(r"^(Vareliste\b|Edb-numre angivet|Side \d+|Dato \d|Tid \d|Lev\. varenr\./Dessin|Lev\. Vgr\.|\*[* ]*$)")


class IkkeVareliste(ValueError):
    pass


@dataclass
class ListeVariant:
    edbnr: int
    tekst: str  # farve/størrelse, som DDD skriver det (farven kan selv indeholde "/")
    kost_oere: int
    salg_oere: int
    antal: int


@dataclass
class ListeVare:
    levnr: int
    vgr: int
    varenr: str
    dessin: str  # inkl. en eventuel kampagne: listen skiller dem kun med "/", som også kan stå i dessinet
    webshop: str
    varianter: list[ListeVariant] = field(default_factory=list)

    @property
    def antal(self) -> int:
        return sum(v.antal for v in self.varianter)

    @property
    def paa_lager(self) -> bool:
        """Hele familien hører sammen: er bare én farve eller størrelse på lager, er varen på lager."""
        return any(v.antal > 0 for v in self.varianter)


@dataclass
class Vareliste:
    dato: date
    varer: list[ListeVare]
    sprunget: list[str] = field(default_factory=list)  # linjer, der ikke kunne læses sikkert

    @property
    def leverandoerer(self) -> list[int]:
        return sorted({v.levnr for v in self.varer})


def _oere(t: str) -> int:
    return round(float(t.replace(".", "").replace(",", ".")) * 100)


def _felter(tekst: str) -> tuple[str, str, str]:
    """Varenr., dessin og webshop. DDD udelader tomme felter, så "10552-50/kæde" er en vare uden webshop-tekst."""
    varenr, *rest = (x.strip() for x in tekst.split("/"))
    webshop = rest.pop().lower() if rest and (len(rest) > 1 or rest[-1].lower() in JA_NEJ) else ""
    return varenr, "/".join(rest), webshop


def laes_sider(sider: list[str]) -> Vareliste:
    if not sider or "Vareliste" not in sider[0] or "Edb-numre" not in sider[0]:
        raise IkkeVareliste("Filen er ikke en Vareliste fra DDD.")
    m = re.search(r"Dato (\d\d/\d\d/\d{4})", sider[0])
    if not m:
        raise IkkeVareliste("Kunne ikke finde datoen på varelisten.")
    if not re.search(r"\*( ?\*){3,}\s*$", sider[-1]):
        raise IkkeVareliste("Varelisten slutter ikke med DDD's slutmærke. Er den hentet helt?")
    butik = re.search(r"^(?:Side \d+ )?(.+)$", _linje_foer(sider[0], "Lev. varenr./Dessin"))
    varer: list[ListeVare] = []
    sprunget: list[str] = []
    usikker = False
    for nr, side in enumerate(sider, 1):
        for linje in side.splitlines():
            linje = " ".join(linje.split())
            if not linje or HOVED.match(linje) or (butik and linje == butik.group(1)):
                continue
            if (v := VARIANT.match(linje)):
                if usikker:
                    continue
                if not varer:
                    raise IkkeVareliste(f"Side {nr}: en variant står uden en vare over sig.")
                varer[-1].varianter.append(ListeVariant(int(v.group(1)), v.group(2).strip(), _oere(v.group(3)),
                                                        _oere(v.group(4)), int(v.group(5).replace(".", ""))))
            elif "DKK" not in linje and (k := KATALOG.match(linje)):
                usikker = False
                varer.append(ListeVare(int(k.group(1)), int(k.group(2)), *_felter(k.group(3) or "")))
            else:
                sprunget.append(f"Side {nr}: linjen kan ikke forstås: {linje[:90]}")
                if varer and not usikker:
                    varer.pop()
                usikker = True
    antal = Counter(v.edbnr for x in varer for v in x.varianter)
    dobbelte = [x for x in varer if any(antal[v.edbnr] > 1 for v in x.varianter)]
    if dobbelte:
        sprunget += [f"{x.varenr} {x.dessin}: samme EDB-nummer står to gange på listen." for x in dobbelte]
        varer = [x for x in varer if x not in dobbelte]
    if len(sprunget) > len(varer) / 100:
        raise IkkeVareliste(f"{len(sprunget)} linjer er usikre. {sprunget[0]}")
    if not varer:
        raise IkkeVareliste("Der er ingen varer på listen.")
    return Vareliste(datetime.strptime(m.group(1), "%d/%m/%Y").date(), varer, sprunget)


def _linje_foer(side: str, tekst: str) -> str:
    linjer = [" ".join(x.split()) for x in side.splitlines() if x.strip()]
    i = next((i for i, x in enumerate(linjer) if x.startswith(tekst)), 0)
    return linjer[i - 1] if i else ""


def er_vareliste(data: bytes) -> bool:
    """Ser kun på første side, så store rapporter af andre slags hurtigt kan springes over."""
    import pypdfium2

    try:
        pdf = pypdfium2.PdfDocument(data)
        try:
            tekst = pdf[0].get_textpage().get_text_range()
        finally:
            pdf.close()
    except Exception:  # noqa: BLE001  ikke en læsbar PDF
        return False
    return "Vareliste" in tekst and "Edb-numre" in tekst


def laes_pdf(data: bytes) -> Vareliste:
    import pypdfium2

    if not data.startswith(b"%PDF"):
        raise IkkeVareliste("Filen er ikke en PDF.")
    pdf = pypdfium2.PdfDocument(data)
    try:
        return laes_sider([pdf[i].get_textpage().get_text_range() for i in range(len(pdf))])
    finally:
        pdf.close()
