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
    elafgift: int          # elafgift, der kan godtgøres (uden minimumsafgift)
    minimumsafgift: int
    moms: int
    aftalenr: str = ""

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
    aftalenr: str = ""


@dataclass
class VerdoFaktura:
    fakturanr: str
    fakturadato: date | None
    betalingsdato: date | None
    kundenr: str
    total: int             # negativ, når Verdo betaler penge tilbage
    opgoerelser: list[Opgoerelse] = field(default_factory=list)
    acontoer: list[Aconto] = field(default_factory=list)
    oevrige: int = 0
    layout: str = ""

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
        # dedupe_chars: nogle af Verdos ældre PDF'er har teksten lagt dobbelt
        return "\n".join(side.dedupe_chars().extract_text() or "" for side in p.pages)


def _beloeb_paa_linje(sektion: str, navn: str) -> int:
    """Sidste beløb på den linje, der starter med navn. 0 hvis linjen ikke findes."""
    m = re.search(rf"^{re.escape(navn)}\b.*?({TAL}) DKK\s*$", sektion, re.M)
    return oere(m.group(1)) if m else 0


def _find(moenster: str, tekst: str, fejl: str | None = None, gruppe: int = 1):
    m = re.search(moenster, tekst, re.M)
    if not m:
        if fejl:
            raise VerdoFejl(fejl)
        return None
    return m.group(gruppe)


def _hoved(tekst: str, f: VerdoFaktura) -> None:
    f.fakturanr = _find(r"Fakturanr\.:?\s*(\d+)", tekst, "Fandt ikke et fakturanummer.")
    f.kundenr = _find(r"Kundenr\.:?\s*(\d+)", tekst) or ""
    md = re.search(r"(\d{1,2})\. (" + "|".join(MAANEDER) + r") (\d{4})", tekst)
    if md:
        f.fakturadato = date(int(md.group(3)), MAANEDER[md.group(2)], int(md.group(1)))
    bet = _find(r"(\d\d-\d\d-\d{4}) " + TAL + r" DKK", tekst)
    f.betalingsdato = _dato(bet) if bet else None
    total = _find(r"Din samlede pris:?\s*(" + TAL + r") DKK", tekst)
    if total is not None:
        f.total = oere(total)
    else:
        udbetaling = _find(r"I alt til udbetaling\s*(" + TAL + r") DKK", tekst,
                           "Fandt hverken 'Din samlede pris' eller 'I alt til udbetaling' på fakturaen.")
        f.total = -abs(oere(udbetaling))


# ---------- Layout fra juni 2026 (nyt system, fakturanr. med 5 cifre) ----------

def _laes_nyt(tekst: str, f: VerdoFaktura) -> None:
    linjer = tekst.splitlines()
    blokke: list[tuple[str, str, list[str]]] = []   # (art, adresse, linjer)
    aktuel = None
    for i, linje in enumerate(linjer):
        s = linje.strip()
        if s.startswith("Aftagernr Målernr Periode"):
            adresse = linjer[i - 1].strip() if i else ""
            aktuel = ("maaler", adresse, [])
            blokke.append(aktuel)
        elif s == "Øvrige ydelser" or s == "Øvrige ydelser - opgørelse":
            aktuel = ("oevrige", "", [])
            blokke.append(aktuel)
        elif s.startswith("Moms og afgifter"):
            aktuel = None
        elif aktuel is not None:
            aktuel[2].append(linje)
    for art, adresse, bl in blokke:
        sek = "\n".join(bl)
        if art == "oevrige":
            v = _find(r"^Opgørelse i alt\s+(" + TAL + r") DKK", sek)
            f.oevrige += oere(v) if v else 0
            continue
        m = re.search(r"(\d{18}) (\d+) (\d\d\.\d\d\.\d{4}) - (\d\d\.\d\d\.\d{4})(?: ([\d.,]+) kWh)?", sek)
        if not m:
            raise VerdoFejl("Kunne ikke finde måler og periode i en sektion af fakturaen.")
        aft, mnr, fra, til, forbrug = m.group(1), m.group(2), _dato(m.group(3)), _dato(m.group(4)), m.group(5)
        forud = _find(r"^Forudbetaling i alt\s+(" + TAL + r") DKK", sek)
        if forud is not None:
            spot = _find(r"^Spotpris ([\d.,]+) kWh", sek)
            f.acontoer.append(Aconto(adresse=adresse, aftagernr=aft, maalernr=mnr, fra=fra, til=til,
                                     kwh=kwh(spot) if spot else 0.0, beloeb=oere(forud)))
            continue
        periode = _find(r"^Opgørelse for perioden\s+(" + TAL + r") DKK", sek) or \
            _find(r"^Opgørelse i alt\s+(" + TAL + r") DKK", sek, f"Fandt ikke opgørelsens beløb for måler {mnr}.")
        aconto = _find(r"^Acontobetaling El.*?(" + TAL + r") DKK", sek)
        f.opgoerelser.append(Opgoerelse(
            adresse=adresse, aftagernr=aft, maalernr=mnr, fra=fra, til=til,
            kwh=kwh(forbrug) if forbrug else 0.0, beloeb=oere(periode),
            aconto_betalt=-oere(aconto) if aconto else 0,
            elafgift=_beloeb_paa_linje(sek, "Elafgift"),
            minimumsafgift=_beloeb_paa_linje(sek, "Minimumsafgift"),
            moms=_beloeb_paa_linje(sek, "Moms")))


# ---------- Layout til og med maj 2026 (fakturanr. med 7 cifre, "Aftalenummer") ----------

def _laes_gammelt(tekst: str, f: VerdoFaktura) -> None:
    dele = re.split(r"^(?=Aftalenummer: )", tekst, flags=re.M)
    aftale_til_maaler: dict[str, tuple[str, str]] = {}
    acontoer = []
    for sek in dele[1:]:
        aftalenr, adresse = re.match(r"Aftalenummer: (\d+) (.*)", sek).groups()
        adresse = adresse.replace(";", ",").strip()
        periode = re.search(r"El - (Opgørelse|Aconto) For perioden (\d\d\.\d\d\.\d{4}) - (\d\d\.\d\d\.\d{4})", sek)
        if not periode:
            continue
        art, fra, til = periode.group(1), _dato(periode.group(2)), _dato(periode.group(3))
        if art == "Opgørelse":
            aflaesninger = re.findall(r"^(\d{6,}) \d\d-\d\d-\d{4} \d\d-\d\d-\d{4} \S+ ([\d.]+) kWh", sek, re.M)
            mnr = aflaesninger[0][0] if aflaesninger else ""
            aftager = (_find(r"Aftagernummer ([\d-]+)", sek) or "").replace("-", "")
            aftale_til_maaler[aftalenr] = (mnr, aftager)
            beloeb = _find(r"^Ialt opgørelse - dit elforbrug\s+(" + TAL + r") DKK", sek,
                           f"Fandt ikke 'Ialt opgørelse' for aftale {aftalenr}.")
            aconto = _find(r"^Faktureret aconto.*?(" + TAL + r") DKK", sek)
            moms = _find(r"^Moms [\d,]+%\s+(" + TAL + r") DKK", sek)
            f.opgoerelser.append(Opgoerelse(
                adresse=adresse, aftagernr=aftager, maalernr=mnr, fra=fra, til=til,
                kwh=float(sum(int(k.replace(".", "")) for _, k in aflaesninger)),
                beloeb=oere(beloeb), aconto_betalt=-oere(aconto) if aconto else 0,
                elafgift=_beloeb_paa_linje(sek, "Elafgift"), minimumsafgift=0,
                moms=oere(moms) if moms else 0, aftalenr=aftalenr))
        else:
            spot = _find(r"^Spot SME ([\d.]+) ?kWh", sek)
            beloeb = _find(r"^Aconto i alt - dit forventede elforbrug\s+(" + TAL + r") DKK", sek,
                           f"Fandt ikke 'Aconto i alt' for aftale {aftalenr}.")
            acontoer.append((aftalenr, Aconto(adresse=adresse, aftagernr="", maalernr="", fra=fra, til=til,
                                              kwh=float(spot.replace(".", "")) if spot else 0.0,
                                              beloeb=oere(beloeb), aftalenr=aftalenr)))
    for aftalenr, a in acontoer:
        a.maalernr, a.aftagernr = aftale_til_maaler.get(aftalenr, (f"aftale {aftalenr}", ""))
        f.acontoer.append(a)
    v = _find(r"^Øvrige ydelser i alt\s+(" + TAL + r") DKK", tekst)
    f.oevrige = oere(v) if v else 0
    # Elafgift-linjen indeholder minimumsafgiften. Verdo oplyser den samlet ("Heraf minimumsafgift");
    # den fordeles på målerne efter elafgiftens størrelse.
    minimum = _find(r"^El Heraf minimumsafgift\s+(" + TAL + r")", tekst)
    if minimum:
        rest, total_afg = oere(minimum), sum(o.elafgift for o in f.opgoerelser)
        for i, o in enumerate(f.opgoerelser):
            andel = rest if i == len(f.opgoerelser) - 1 else round(oere(minimum) * o.elafgift / total_afg) if total_afg else 0
            rest -= andel
            o.minimumsafgift = andel
            o.elafgift -= andel


def laes_tekst(tekst: str) -> VerdoFaktura:
    if "Verdo" not in tekst:
        raise VerdoFejl("Det ligner ikke en faktura fra Verdo.")
    if re.search(r"^aftale nummer \d+", tekst, re.M) and "Fakturanr" not in tekst:
        raise VerdoFejl("Det er en udskrift af Excel-arket, ikke selve fakturaen fra Verdo. Upload Verdos PDF i stedet.")
    f = VerdoFaktura(fakturanr="", fakturadato=None, betalingsdato=None, kundenr="", total=0)
    _hoved(tekst, f)
    if re.search(r"^Aftalenummer: \d+", tekst, re.M):
        f.layout = "før juni 2026"
        _laes_gammelt(tekst, f)
    else:
        f.layout = "fra juni 2026"
        _laes_nyt(tekst, f)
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
