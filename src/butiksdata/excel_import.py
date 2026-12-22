"""Excel-import til varemodtagelsen: leverandørens ark (xlsx eller csv) med varer, farver, størrelser og antal.

Appen finder overskriftsrækken og gætter, hvilken kolonne der er hvad (varenr., navn, farve, størrelse, antal, kost,
vejl. udsalgspris, EAN). Personen kan rette valget, og det huskes pr. leverandør på kolonnernes navne, så næste ark
fra samme leverandør læses af sig selv. To layouts kendes: én række pr. farve/størrelse med en antal-kolonne, eller
én række pr. farve med en kolonne pr. størrelse (34, 36, 38 ... eller XS, S, M ...).
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from .varemodtagelse import Fejl, oere

# felt -> (overskrift på siden, ord i kolonnenavnet, der peger på feltet)
FELTER: dict[str, tuple[str, tuple[str, ...]]] = {
    "varenr": ("Lev. varenr.", ("varenr", "vare nr", "style", "styleno", "style no", "item no", "itemno", "itemid",
                                "item number", "article", "artikel", "art no", "artno", "model", "sku", "product no")),
    "navn": ("Produktnavn", ("navn", "dessin", "description", "beskrivelse", "product name", "productname", "name",
                             "style name", "stylename", "item name", "produkt", "betegnelse", "tekst")),
    "farve": ("Farve", ("farve", "colour", "color", "col name", "colourname", "colorname", "color name", "colour name",
                        "kulør")),
    "str": ("Størrelse", ("str", "størrelse", "size", "sizes", "stoerrelse")),
    "antal": ("Antal", ("antal", "qty", "quantity", "pcs", "stk", "units", "amount", "ordered", "delivered",
                        "leveret", "mængde")),
    "kost": ("Kostpris", ("kostpris", "kost", "cost", "net price", "netprice", "wholesale", "whs", "indkøb", "price",
                          "pris", "unit price", "ws price", "netto")),
    "salg": ("Vejl. udsalgspris", ("rrp", "retail", "vejl", "udsalg", "salgspris", "srp", "recommended", "consumer price",
                                   "ck", "rec. retail")),
    "ean": ("EAN", ("ean", "barcode", "gtin", "stregkode", "upc")),
}
_STR_RE = re.compile(r"^(XXS|XS|S|M|L|XL|XXL|XXXL|2XL|3XL|S/M|M/L|L/XL|ONE ?SIZE|OS|\d{2}(/\d{2})?)$", re.I)


def _t(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9æøå ]", " ", (s or "").lower()).strip()


def laes_ark(data: bytes, filnavn: str) -> list[list[str]]:
    """Alle rækker som tekst. xlsx/xlsm via openpyxl, ellers csv (semikolon, komma eller tab)."""
    navn = (filnavn or "").lower()
    if data[:2] == b"PK" or navn.endswith((".xlsx", ".xlsm")):
        try:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as e:  # noqa: BLE001
            raise Fejl(f"Excel-filen kunne ikke åbnes: {e}") from e
        # arket med flest udfyldte celler
        bedst: list[list[str]] = []
        for ws in wb.worksheets:
            rk = [[_t(c) for c in r] for r in ws.iter_rows(values_only=True)]
            rk = [r for r in rk if any(r)]
            if sum(len([c for c in r if c]) for r in rk) > sum(len([c for c in r if c]) for r in bedst):
                bedst = rk
        return bedst
    if navn.endswith(".xls"):
        raise Fejl("Gamle .xls-filer kan ikke læses. Gem arket som .xlsx (Excel: Gem som > Excel-projektmappe) og prøv igen.")
    for kodning in ("utf-8-sig", "cp1252"):
        try:
            tekst = data.decode(kodning)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise Fejl("Filen kunne ikke læses som tekst.")
    try:
        dialekt = csv.Sniffer().sniff(tekst[:5000], delimiters=";,\t")
    except csv.Error:
        dialekt = csv.excel
        dialekt.delimiter = ";"
    return [[c.strip() for c in r] for r in csv.reader(io.StringIO(tekst), dialekt) if any(c.strip() for c in r)]


def _felt_for(overskrift: str) -> str | None:
    h = _norm(overskrift)
    if not h:
        return None
    bedst, laengst = None, 0
    for felt, (_, ord_) in FELTER.items():
        for o in ord_:
            if (h == o or re.search(rf"(^| ){re.escape(o)}( |$)", h)) and len(o) > laengst:
                bedst, laengst = felt, len(o)
    return bedst


def find_hoved(rk: list[list[str]]) -> int:
    """Indekset på overskriftsrækken: den første af de 30 første rækker med mindst to kendte kolonnenavne."""
    for i, r in enumerate(rk[:30]):
        if len({_felt_for(c) for c in r if _felt_for(c)}) >= 2:
            return i
    raise Fejl("Kunne ikke finde en overskriftsrække (fx Varenr., Farve, Størrelse, Antal) i de første 30 rækker.")


def str_kolonner(hoved: list[str]) -> list[int]:
    """Kolonner, hvis overskrift er en størrelse (34, 36 ... / XS, S, M ...): ark med én række pr. farve."""
    return [i for i, h in enumerate(hoved) if _STR_RE.match((h or "").strip())]


def foreslaa(hoved: list[str], husket: dict[str, str] | None = None) -> dict[str, int | None]:
    """felt -> kolonne. Huskede kolonnenavne (fra sidste ark fra leverandøren) går forud for gættet."""
    ud: dict[str, int | None] = {f: None for f in FELTER}
    norm = [_norm(h) for h in hoved]
    for felt, navn in (husket or {}).items():
        if felt in ud and _norm(navn) in norm:
            ud[felt] = norm.index(_norm(navn))
    brugt = {i for i in ud.values() if i is not None}
    for i, h in enumerate(hoved):
        f = _felt_for(h)
        if f and ud[f] is None and i not in brugt and not _STR_RE.match(h.strip()):
            ud[f] = i
            brugt.add(i)
    return ud


@dataclass
class ExcelVare:
    levvarenr: str
    dessin: str
    kost_oere: int
    salg_oere: int
    antal: dict[tuple[str, str], int] = field(default_factory=dict)
    ean: dict[tuple[str, str], str] = field(default_factory=dict)

    @property
    def stk(self) -> int:
        return sum(self.antal.values())


def byg_varer(rk: list[list[str]], hoved_i: int, kort: dict[str, int | None]) -> tuple[list[ExcelVare], list[str]]:
    """Rækkerne under overskriften -> varer (samlet på varenr., ellers navn). Returnerer (varer, advarsler)."""
    hoved = rk[hoved_i]
    matrix = str_kolonner(hoved) if kort.get("str") is None else []
    if kort.get("varenr") is None and kort.get("navn") is None:
        raise Fejl("Vælg mindst kolonnen med lev. varenr. eller produktnavn.")
    if not matrix and kort.get("antal") is None:
        raise Fejl("Vælg kolonnen med antal (eller brug et ark med en kolonne pr. størrelse).")

    def celle(r, felt):
        i = kort.get(felt)
        return r[i].strip() if i is not None and i < len(r) else ""

    def tal(v) -> int:
        v = (v or "").replace(" ", "").replace(",", ".")
        try:
            return int(round(float(v))) if v else 0
        except ValueError:
            return -1

    varer: dict[str, ExcelVare] = {}
    adv: list[str] = []
    sidst_vnr = sidst_navn = ""
    for nr, r in enumerate(rk[hoved_i + 1:], start=hoved_i + 2):
        vnr, navn = celle(r, "varenr"), celle(r, "navn")
        if not vnr and not navn:
            continue
        if _norm(vnr) in ("total", "i alt", "sum") or _norm(navn) in ("total", "i alt", "sum"):
            continue
        farve = celle(r, "farve").upper()
        try:
            kost = oere(celle(r, "kost")) if celle(r, "kost") else 0
            salg = oere(celle(r, "salg")) if celle(r, "salg") else 0
        except Fejl:
            adv.append(f"Række {nr}: prisen kunne ikke læses.")
            kost = salg = 0
        if matrix:
            antal = [(hoved[i].strip().upper(), tal(r[i] if i < len(r) else "")) for i in matrix]
        else:
            antal = [(celle(r, "str").upper(), tal(celle(r, "antal")))]
        if any(a < 0 for _, a in antal):
            adv.append(f"Række {nr}: et antal kunne ikke læses og er sprunget over.")
        antal = [(s, a) for s, a in antal if a > 0]
        if not antal:
            continue
        noegle = vnr.lower() or "d:" + navn.lower()
        v = varer.get(noegle)
        if v is None:
            v = varer[noegle] = ExcelVare(vnr, navn, kost, salg)
        else:
            if kost and not v.kost_oere:
                v.kost_oere = kost
            if salg and not v.salg_oere:
                v.salg_oere = salg
            if kost and v.kost_oere and kost != v.kost_oere and (vnr, navn) != (sidst_vnr, sidst_navn):
                adv.append(f"{vnr or navn}: forskellige kostpriser i arket. Den første ({v.kost_oere / 100:.2f}) bruges.")
        for s, a in antal:
            v.antal[(farve, s)] = v.antal.get((farve, s), 0) + a
            e = celle(r, "ean")
            if e and not matrix:
                v.ean[(farve, s)] = e
        sidst_vnr, sidst_navn = vnr, navn
    for v in varer.values():
        if not v.salg_oere and v.kost_oere:
            v.salg_oere = -(-v.kost_oere * 25 // 1000) * 100  # kost x 2,5, rundet op til hele kroner
            adv.append(f"{v.levvarenr or v.dessin}: ingen vejl. udsalgspris i arket, så kost x 2,5 er brugt.")
        if not v.salg_oere:
            adv.append(f"{v.levvarenr or v.dessin}: hverken kost- eller salgspris i arket. Ret den i kladden.")
    return list(varer.values()), list(dict.fromkeys(adv))
