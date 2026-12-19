"""Læser Verdo el-fakturaer (PDF) og laver et bogføringsforslag.

En Verdo-faktura har pr. måler en opgørelse (faktisk forbrug for sidste kvartal, minus den
aconto, der allerede er betalt) og en ny aconto (forudbetaling for næste kvartal), plus
"Øvrige ydelser" (gebyr for Betalingsservice). Det beløb, der trækkes, er summen af det hele.

Alle beløb er i øre (heltal), så der aldrig opstår afrundingsfejl.
"""
from __future__ import annotations

import io
import re
from dataclasses import asdict, dataclass, field
from datetime import date

MAANEDER = {"januar": 1, "februar": 2, "marts": 3, "april": 4, "maj": 5, "juni": 6, "juli": 7,
            "august": 8, "september": 9, "oktober": 10, "november": 11, "december": 12}

TAL = r"-?\d{1,3}(?:\.\d{3})*,\d{2}"


class VerdoFejl(ValueError):
    pass


def oere(tekst: str) -> int:
    """'1.070,06' -> 107006, '-3.381,15' -> -338115."""
    t = tekst.strip().replace(".", "").replace(",", "")
    return int(t)


def kwh(tekst: str) -> float:
    return float(tekst.replace(".", "").replace(",", "."))


def _dato(dmy: str) -> date:
    d, m, y = re.split(r"[.-]", dmy)
    return date(int(y), int(m), int(d))


@dataclass
class Opgoerelse:
    adresse: str
    aftagernr: str
    maalernr: str
    fra: date
    til: date
    kwh: float
    beloeb: int            # opgørelse for perioden inkl. moms
    aconto_betalt: int     # tidligere opkrævet aconto (positivt tal)
    elafgift: int
    minimumsafgift: int
    moms: int

    @property
    def difference(self) -> int:
        """Det, der skal betales ekstra (+) eller fås tilbage (-) for perioden."""
        return self.beloeb - self.aconto_betalt


@dataclass
class Aconto:
    adresse: str
    aftagernr: str
    maalernr: str
    fra: date
    til: date
    kwh: float             # Verdos skøn
    beloeb: int


@dataclass
class VerdoFaktura:
    fakturanr: str
    fakturadato: date | None
    betalingsdato: date | None
    kundenr: str
    total: int
    opgoerelser: list[Opgoerelse] = field(default_factory=list)
    acontoer: list[Aconto] = field(default_factory=list)
    oevrige: int = 0

    def kontrolsum(self) -> int:
        return sum(o.difference for o in self.opgoerelser) + sum(a.beloeb for a in self.acontoer) + self.oevrige

    def til_dict(self) -> dict:
        d = asdict(self)
        for liste in ("opgoerelser", "acontoer"):
            for x in d[liste]:
                x["fra"], x["til"] = x["fra"].isoformat(), x["til"].isoformat()
        for k in ("fakturadato", "betalingsdato"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


def pdf_tekst(pdf: bytes) -> str:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(pdf)) as p:
        return "\n".join(side.extract_text() or "" for side in p.pages)


def _beloeb_paa_linje(sektion: str, navn: str) -> int:
    """Sidste beløb på den linje, der starter med navn. 0 hvis linjen ikke findes."""
    m = re.search(rf"^{re.escape(navn)}\b.*?({TAL}) DKK\s*$", sektion, re.M)
    return oere(m.group(1)) if m else 0


def _hoved(sektion: str):
    adresse = sektion.split("\n", 2)[1].strip()
    m = re.search(r"(\d{18}) (\d+) (\d\d\.\d\d\.\d{4}) - (\d\d\.\d\d\.\d{4})(?: ([\d.,]+) kWh)?", sektion)
    if not m:
        raise VerdoFejl("Kunne ikke finde måler og periode i en sektion af fakturaen.")
    return adresse, m.group(1), m.group(2), _dato(m.group(3)), _dato(m.group(4)), m.group(5)


def laes_tekst(tekst: str) -> VerdoFaktura:
    if "Verdo" not in tekst:
        raise VerdoFejl("Det ligner ikke en faktura fra Verdo.")
    fnr = re.search(r"Fakturanr\.:\s*(\d+)", tekst)
    if not fnr:
        raise VerdoFejl("Fandt ikke et fakturanummer.")
    knr = re.search(r"Kundenr\.:\s*(\d+)", tekst)
    fdato = None
    md = re.search(r"(\d{1,2})\. (" + "|".join(MAANEDER) + r") (\d{4})", tekst)
    if md:
        fdato = date(int(md.group(3)), MAANEDER[md.group(2)], int(md.group(1)))
    bet = re.search(r"(\d\d-\d\d-\d{4}) (" + TAL + r") DKK", tekst)
    total_m = re.search(r"Din samlede pris:\s*(" + TAL + r") DKK", tekst)
    if not total_m:
        raise VerdoFejl("Fandt ikke 'Din samlede pris' på fakturaen.")

    f = VerdoFaktura(fakturanr=fnr.group(1), fakturadato=fdato,
                     betalingsdato=_dato(bet.group(1)) if bet else None,
                     kundenr=knr.group(1) if knr else "", total=oere(total_m.group(1)))

    # Del teksten op i sektioner ved overskrifterne.
    overskrifter = list(re.finditer(r"^(El - opgørelse|El - aconto|Øvrige ydelser - opgørelse|Moms og afgifter)\s*$",
                                    tekst, re.M))
    for i, o in enumerate(overskrifter):
        slut = overskrifter[i + 1].start() if i + 1 < len(overskrifter) else len(tekst)
        sek = tekst[o.start():slut]
        art = o.group(1)
        if art == "El - opgørelse":
            adr, aft, mnr, fra, til, forbrug = _hoved(sek)
            aconto = re.search(r"^Acontobetaling El.*?(" + TAL + r") DKK", sek, re.M)
            periode = re.search(r"^Opgørelse for perioden\s+(" + TAL + r") DKK", sek, re.M)
            if not periode:
                raise VerdoFejl(f"Fandt ikke 'Opgørelse for perioden' for måler {mnr}.")
            f.opgoerelser.append(Opgoerelse(
                adresse=adr, aftagernr=aft, maalernr=mnr, fra=fra, til=til,
                kwh=kwh(forbrug) if forbrug else 0.0,
                beloeb=oere(periode.group(1)),
                aconto_betalt=-oere(aconto.group(1)) if aconto else 0,
                elafgift=_beloeb_paa_linje(sek, "Elafgift"),
                minimumsafgift=_beloeb_paa_linje(sek, "Minimumsafgift"),
                moms=_beloeb_paa_linje(sek, "Moms")))
        elif art == "El - aconto":
            adr, aft, mnr, fra, til, _ = _hoved(sek)
            spot = re.search(r"^Spotpris ([\d.,]+) kWh", sek, re.M)
            forud = re.search(r"^Forudbetaling i alt\s+(" + TAL + r") DKK", sek, re.M)
            if not forud:
                raise VerdoFejl(f"Fandt ikke 'Forudbetaling i alt' for måler {mnr}.")
            f.acontoer.append(Aconto(adresse=adr, aftagernr=aft, maalernr=mnr, fra=fra, til=til,
                                     kwh=kwh(spot.group(1)) if spot else 0.0, beloeb=oere(forud.group(1))))
        elif art == "Øvrige ydelser - opgørelse":
            m = re.search(r"^Opgørelse i alt\s+(" + TAL + r") DKK", sek, re.M)
            f.oevrige += oere(m.group(1)) if m else 0

    if not f.opgoerelser and not f.acontoer:
        raise VerdoFejl("Fandt hverken opgørelser eller aconto på fakturaen.")
    if f.kontrolsum() != f.total:
        raise VerdoFejl(f"Tallene går ikke op: delbeløbene giver {f.kontrolsum() / 100:.2f} kr, "
                        f"men fakturaen siger {f.total / 100:.2f} kr. Tjek fakturaen manuelt.")
    return f


def laes_pdf(pdf: bytes) -> VerdoFaktura:
    return laes_tekst(pdf_tekst(pdf))


# ---------- Bogføring ----------

STANDARD_KONTI = {
    "konto_el": "3420",            # El, vand og varme
    "konto_bank": "6750",          # Bank
    "konto_elafgift": "6911",      # Elafgift (tilgodehavende, afregnes på momsangivelsen)
    "konto_refusion": "3425",      # Refusion elafgift
    "momskode_el": "I25",
    "refunder_minimumsafgift": "0",  # 0 = minimumsafgiften kan ikke godtgøres (EU-minimum)
}


@dataclass
class Postering:
    dato: date
    tekst: str
    konto: str
    modkonto: str
    beloeb: int
    momskode: str = ""


def kort_adresse(adresse: str) -> str:
    return adresse.split(",")[0].strip()


def posteringer(f: VerdoFaktura, konti: dict | None = None) -> list[Postering]:
    """Samme metode som i Excel-arket: det trukne beløb udgiftsføres på el-kontoen mod bank,
    og den elafgift, der kan godtgøres, flyttes fra udgift til tilgodehavende.

    Forskel fra arket: godtgørelsen beregnes af den elafgift, Verdo faktisk har opkrævet på
    opgørelsen (faktisk forbrug), ikke af kWh × sats ud fra aconto-skøn."""
    k = {**STANDARD_KONTI, **(konti or {})}
    d = f.betalingsdato or f.fakturadato or date.today()
    ud: list[Postering] = []
    acontoer = {a.maalernr: a for a in f.acontoer}
    maalere = list(dict.fromkeys([o.maalernr for o in f.opgoerelser] + [a.maalernr for a in f.acontoer]))
    for mnr in maalere:
        o = next((x for x in f.opgoerelser if x.maalernr == mnr), None)
        a = acontoer.get(mnr)
        beloeb = (o.difference if o else 0) + (a.beloeb if a else 0)
        adr = kort_adresse((o or a).adresse) + (" st. th." if "st. th" in (o or a).adresse else "")
        ud.append(Postering(d, f"Verdo {f.fakturanr} el {adr}", k["konto_el"], k["konto_bank"], beloeb, k["momskode_el"]))
    if f.oevrige:
        ud.append(Postering(d, f"Verdo {f.fakturanr} gebyr", k["konto_el"], k["konto_bank"], f.oevrige, k["momskode_el"]))
    godtgoer = sum(o.elafgift for o in f.opgoerelser)
    if str(k["refunder_minimumsafgift"]) == "1":
        godtgoer += sum(o.minimumsafgift for o in f.opgoerelser)
    if godtgoer:
        ud.append(Postering(d, f"Verdo {f.fakturanr} godtgørelse elafgift", k["konto_elafgift"], k["konto_refusion"], godtgoer))
    return ud


def csv_kassekladde(poster: list[Postering]) -> str:
    """Semikolon-CSV til import i e-conomics kassekladde (vælg kolonnerne ved import)."""
    linjer = ["Dato;Tekst;Konto;Modkonto;Beløb;Momskode"]
    for p in poster:
        b = f"{p.beloeb / 100:.2f}".replace(".", ",")
        linjer.append(f"{p.dato:%d-%m-%Y};{p.tekst};{p.konto};{p.modkonto};{b};{p.momskode}")
    return "\r\n".join(linjer) + "\r\n"
