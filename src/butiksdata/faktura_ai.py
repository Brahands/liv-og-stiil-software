"""Leverandørfaktura (PDF) -> linjer i en varemodtagelse, læst af Claude (Anthropic).

Bygger på fakturalæsningen i Sitoo-portalen (faktura_ai.py): Claude får selve PDF'en (også fakturaer,
der kun er et billede, fx Continue) og svarer i et fast JSON-skema. Svaret bliver til almindelige linjer
i modtagelsen, som man ser igennem og retter, før man trykker "Send til DDD". Intet sendes til DDD herfra.

Nøglen ligger kun i .env på MSI'en: ANTHROPIC_API_KEY=sk-ant-...
"""
from __future__ import annotations

import base64
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

MODEL = "claude-opus-5-5"
STANDARD_FAKTOR = 2.5  # DDD's standardfaktor 250, bruges kun når fakturaen ikke har en vejl. udsalgspris


class AiFejl(Exception):
    pass


SKEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["dokumenttype", "leverandoer", "fakturanr", "dato", "valuta", "fragt", "varer", "advarsler"],
    "properties": {
        "dokumenttype": {"type": "string", "enum": ["faktura", "kreditnota", "andet"]},
        "leverandoer": {"type": "string"},
        "fakturanr": {"type": "string"},
        "dato": {"type": "string"},
        "valuta": {"type": "string"},
        "fragt": {"type": "number"},
        "advarsler": {"type": "array", "items": {"type": "string"}},
        "varer": {"type": "array", "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["varenr", "navn", "kost", "rrp", "varegruppe_nr", "sortiment_nr", "stoerrelser", "farver"],
            "properties": {
                "varenr": {"type": "string"},
                "navn": {"type": "string"},
                "kost": {"type": "number"},
                "rrp": {"type": "number"},
                "varegruppe_nr": {"type": "integer"},
                "sortiment_nr": {"type": "integer"},
                "stoerrelser": {"type": "array", "items": {"type": "string"}},
                "farver": {"type": "array", "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["farve", "antal"],
                    "properties": {
                        "farve": {"type": "string"},
                        "antal": {"type": "array", "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["str", "antal"],
                            "properties": {"str": {"type": "string"}, "antal": {"type": "integer"}},
                        }},
                    },
                }},
            },
        }},
    },
}

SYSTEM = """Du læser leverandørfakturaer (tøj, sko og accessories) for en dansk butik, Liv & Stiil.
Butikken er KØBEREN - leverandøren er det firma, der har udstedt fakturaen.

Udfyld felterne sådan:
- dokumenttype: "faktura", "kreditnota" (kreditering/credit note, også hvis beløbene er negative) eller "andet"
  (fx ordrebekræftelse, rykker, kontoudtog, reklame). Ved kreditnota skrives antal som positive tal.
- leverandoer: leverandørens firmanavn. fakturanr: fakturanummeret. dato: fakturadatoen som DD-MM-YYYY.
- valuta: fx DKK, EUR, SEK. fragt: fragt/forsendelse ekskl. moms (0 hvis ingen).
- varer: én post pr. leverandørens varenr./style. Flere farver af samme style er STADIG én vare.
  - varenr: leverandørens varenr./style no. præcist som på fakturaen (tjek hvert tegn).
  - navn: varens navn med små bogstaver, UDEN farve og varenr., fx "jessie stripe skjorte" eller "jiya bluse".
    Slut gerne med varetypen på dansk (bluse, skjorte, bukser, kjole, cardigan ...).
  - kost: stykpris ekskl. moms efter rabat, i fakturaens valuta.
  - rrp: vejledende udsalgspris inkl. moms (RRP), 0 hvis den ikke står på fakturaen.
  - varegruppe_nr: nr. på den varegruppe fra listen, der passer bedst, 0 hvis ingen passer.
  - sortiment_nr: nr. på det størrelsessortiment fra listen, hvis størrelser passer til varens størrelser,
    0 hvis ingen passer eller varen er uden størrelser.
  - stoerrelser: HELE størrelsesrækken, som fakturaen viser for varen (også størrelser med 0 stk.), i fakturaens
    rækkefølge. Tom liste, hvis varen er uden størrelser.
  - farver: farve = farvens navn som på fakturaen. antal = antal pr. størrelse (kun størrelser med mere end 0),
    størrelsen skrevet som på fakturaen (XS, S, M, 36, 38 ...). Uden størrelser: [{"str": "", "antal": N}].
    Står der ingen farve, så brug farve "".
- advarsler: korte danske sætninger om alt, du er usikker på: tal der er svære at læse, antal pr. størrelse
  der ikke passer med linjens total, manglende RRP, rabatter, anden valuta end DKK osv.
Linjer som fragt, følgeseddelnummer, forsendelsesnr., oprindelsesland, sidehoveder og sidetal er ikke varer.
Antal pr. størrelse aflæses efter, hvilken størrelseskolonne tallet står under - tomme kolonner har 0 stk.
Gæt aldrig et varenr. eller antal - skriv hellere en advarsel."""


@dataclass
class FakturaVare:
    levvarenr: str
    dessin: str
    kost_oere: int
    salg_oere: int
    varegruppe: int | None
    sortiment: int | None
    antal: dict[tuple[str, str], int] = field(default_factory=dict)  # (farve, størrelse) -> stk.
    salg_beregnet: bool = False
    valgt: bool = False          # varegruppe/sortiment er valgt af en person (ikke kun AI'ens forslag)
    stoerrelser: list[str] = field(default_factory=list)  # hele størrelsesrækken, i fakturaens rækkefølge
    opret: bool = False  # "Opret som nyt produkt": robotten må oprette varen, hvis den ikke findes i DDD


@dataclass
class Faktura:
    dokumenttype: str
    leverandoer: str
    fakturanr: str
    dato: str
    valuta: str
    fragt: float
    varer: list[FakturaVare]
    advarsler: list[str]


_STR_ORDEN = ["XXXS", "XXS", "XS", "S", "S/M", "M", "M/L", "L", "L/XL", "XL", "XXL", "2XL", "XXXL", "3XL", "4XL", "ONE SIZE", "OS"]


def sorter_stoerrelser(st: list[str]) -> list[str]:
    """XS, S, M, L ... og tal (36, 38 / 28/30) i stigende rækkefølge. Ukendte beholder deres plads til sidst."""
    import re as _re

    def noegle(x: str):
        u = x.upper().strip()
        if u in _STR_ORDEN:
            return (0, _STR_ORDEN.index(u), 0.0)
        tal = _re.findall(r"\d+(?:[.,]\d+)?", u)
        if tal:
            return (1, float(tal[0].replace(",", ".")), float(tal[1].replace(",", ".")) if len(tal) > 1 else 0.0)
        return (2, st.index(x), 0.0)
    return sorted(dict.fromkeys(st), key=noegle)


def _oere(kr: float) -> int:
    return round(float(kr or 0) * 100)


def tilpas(r: dict, varegrupper: set[int], sortimenter: set[int]) -> Faktura:
    """Claudes svar -> Faktura. Ukendte varegruppe-/sortimentnumre droppes, antal lægges sammen."""
    adv = [str(a).strip() for a in r.get("advarsler") or [] if str(a).strip()]
    valuta = (r.get("valuta") or "DKK").strip().upper()
    if valuta not in ("DKK", "KR", "DKR"):
        adv.append(f"Fakturaen er i {valuta}. Kostpriserne er IKKE omregnet til kroner.")
    varer = []
    for v in r.get("varer") or []:
        antal: dict[tuple[str, str], int] = {}
        for f in v.get("farver") or []:
            farve = str(f.get("farve") or "").strip().upper()
            for a in f.get("antal") or []:
                n = int(a.get("antal") or 0)
                if n > 0:
                    k = (farve, str(a.get("str") or "").strip().upper())
                    antal[k] = antal.get(k, 0) + n
        if not antal:
            continue
        kost = _oere(v.get("kost"))
        salg = _oere(v.get("rrp"))
        beregnet = salg <= 0
        if beregnet:  # som DDD's faktor 250, rundet op til hele kroner
            salg = math.ceil(kost * STANDARD_FAKTOR / 100) * 100
        vg, so = int(v.get("varegruppe_nr") or 0), int(v.get("sortiment_nr") or 0)
        rk = [str(x).strip().upper() for x in v.get("stoerrelser") or [] if str(x).strip()]
        rk += [st for _, st in antal if st not in rk]
        varer.append(FakturaVare(str(v.get("varenr") or "").strip(), str(v.get("navn") or "").strip().lower(),
                                 kost, salg, vg if vg in varegrupper else None, so if so in sortimenter else None,
                                 antal, beregnet, False, sorter_stoerrelser(rk)))
        if beregnet:
            adv.append(f"{varer[-1].levvarenr} {varer[-1].dessin}: ingen vejl. udsalgspris på fakturaen. "
                       "Salgsprisen er sat til kostpris gange 2,5. Ret den, hvis den skal være anderledes.")
    fragt = float(r.get("fragt") or 0)
    if fragt:
        fragt_tekst = f"{fragt:.2f}".replace(".", ",")
        adv.append(f"Fragt {fragt_tekst} står på fakturaen. Den kommer ikke med i varemodtagelsen.")
    dt = str(r.get("dokumenttype") or "faktura").strip().lower()
    return Faktura(dt if dt in ("faktura", "kreditnota", "andet") else "faktura", str(r.get("leverandoer") or "").strip(), str(r.get("fakturanr") or "").strip(),
                   str(r.get("dato") or "").strip(), valuta, fragt, varer, adv)


def laes(pdf: bytes, noegle: str, varegrupper: list[dict], sortimenter: list[dict]) -> Faktura:
    """Sender PDF'en til Claude og returnerer varerne. varegrupper/sortimenter: [{'nr', 'navn'}] fra DDD."""
    try:
        import anthropic
    except ImportError as e:
        raise AiFejl("Python-pakken 'anthropic' mangler. Kør start.bat igen, så den installeres.") from e
    if not noegle:
        raise AiFejl("Der er ingen AI-nøgle. Skriv ANTHROPIC_API_KEY=sk-ant-... i .env på MSI'en og genstart appen.")
    if not pdf.startswith(b"%PDF"):
        raise AiFejl("Filen er ikke en PDF.")
    liste = ("Varegrupper (nr: navn):\n" + ("\n".join(f"{g['nr']}: {g['navn']}" for g in varegrupper) or "(ingen)")
             + "\n\nStørrelsessortimenter (nr: navn):\n"
             + ("\n".join(f"{s['nr']}: {s['navn']}" for s in sortimenter) or "(ingen)"))
    client = anthropic.Anthropic(api_key=noegle, timeout=600)
    try:
        with client.beta.messages.stream(
            model=MODEL,
            max_tokens=64000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM,
            output_config={"effort": "high", "format": {"type": "json_schema", "schema": SKEMA}},
            messages=[{"role": "user", "content": [
                {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                "data": base64.standard_b64encode(pdf).decode("ascii")}},
                {"type": "text", "text": liste + "\n\nLæs fakturaen."},
            ]}],
        ) as s:
            svar = s.get_final_message()
    except anthropic.AuthenticationError as e:
        raise AiFejl("AI-nøglen blev afvist af Anthropic. Tjek ANTHROPIC_API_KEY i .env.") from e
    except anthropic.RateLimitError as e:
        raise AiFejl("Anthropic har for travlt lige nu. Prøv igen om lidt.") from e
    except anthropic.APIStatusError as e:
        raise AiFejl(f"Fejl fra Anthropic ({e.status_code}): {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise AiFejl("Kunne ikke få forbindelse til Anthropic.") from e
    if svar.stop_reason == "refusal":
        raise AiFejl("AI'en ville ikke læse fakturaen.")
    if svar.stop_reason == "max_tokens":
        raise AiFejl("Fakturaen er for lang til én læsning. Del den op.")
    tekst = next((b.text for b in svar.content if b.type == "text"), "")
    try:
        r = json.loads(tekst)
    except ValueError as e:
        raise AiFejl("AI'en svarede ikke med gyldige data.") from e
    return tilpas(r, {int(g["nr"]) for g in varegrupper}, {int(s["nr"]) for s in sortimenter})


def laes_fil(sti: str | Path, noegle: str, varegrupper=(), sortimenter=()) -> Faktura:
    return laes(Path(sti).read_bytes(), noegle, list(varegrupper), list(sortimenter))


def til_json(f: Faktura) -> dict:
    """Til databasen: (farve, størrelse)-nøglerne bliver lister."""
    d = {k: getattr(f, k) for k in ("dokumenttype", "leverandoer", "fakturanr", "dato", "valuta", "fragt", "advarsler")}
    d["varer"] = [{"levvarenr": v.levvarenr, "dessin": v.dessin, "kost_oere": v.kost_oere, "salg_oere": v.salg_oere,
                   "varegruppe": v.varegruppe, "sortiment": v.sortiment, "salg_beregnet": v.salg_beregnet,
                   "valgt": v.valgt, "opret": v.opret, "stoerrelser": v.stoerrelser or list(dict.fromkeys(st for _, st in v.antal)),
                   "antal": [[fa, st, n] for (fa, st), n in v.antal.items()]} for v in f.varer]
    return d


def fra_json(d: dict) -> Faktura:
    varer = [FakturaVare(v["levvarenr"], v["dessin"], v["kost_oere"], v["salg_oere"], v["varegruppe"], v["sortiment"],
                         {(fa, st): n for fa, st, n in v["antal"]}, v.get("salg_beregnet", False), v.get("valgt", False),
                         list(v.get("stoerrelser") or []), bool(v.get("opret"))) for v in d["varer"]]
    return Faktura(d.get("dokumenttype", "faktura"), d["leverandoer"], d["fakturanr"], d["dato"], d["valuta"],
                   d["fragt"], varer, list(d.get("advarsler") or []))
