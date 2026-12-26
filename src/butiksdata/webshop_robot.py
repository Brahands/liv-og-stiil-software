"""Robotten, der læser og sætter webshop-fluebenene på varer i DDD-portalen.

Sider i DDD (set 21-12-2026 sammen med Brian):
  Vedligeholdelse -> Katalogvarer   frame Left, form katalogform: LEVNR/LEVVALG, VAREGRUPPENR/VAREGRUPPEVALG,
                                    KATALOG1 lev. varenr., KATALOG2 dessin, knappen Søg. DDD kræver lev. nr. og
                                    vgr. nr., eller en søgetekst. Der søges på "indeholder", og kun de første 15
                                    varer vises ("Mere end 15 linjer er fundet").
                                    frame Right: Lev. varenr., Dessin, Kampagne, webshop ja/nej, pil Kat., pil Var.
  Pil Kat.                          frame Right, "Ret Katalogvare" (KATPARAM1-4) med knapperne Webshop, Slet og OK
  Knappen Webshop                   nyt vindue webshop_kat: Fritekst, flueben "Overfør til Webshop" og
                                    "Overfør fritekst", knapperne Fortryd, OK og Varianter
  Knappen Varianter                 nyt vindue webshop_var: flueben "Til webshop" pr. farve/størrelse, "Alle",
                                    knapperne Tilbage og OK

  Opslag -> Vare staminformationer  samme søgefelter i Left. Right har kun én pil, i sjette kolonne. Den åbner en side
                                    med Lev. varenr., Dessin, Kampagne og Lagerantal, tabellen Varebevægelser, og en boks med Køb Første/Seneste
                                    og Salg Første/Seneste (dd/mm/åååå)

  Knappen Varianter på opslaget      nyt vindue opslag_var_liste: en linje pr. farve/størrelse med antal, kost og køb, salg og
                                    korrektion for måned, år og levetid. Tom celle = 0

  Pil Var. under Katalogvarer       Left viser varen, Right en række pr. farve/størrelse med feltet EAN nummer (EANNO_<n>).
                                    Her læses kun: robotten går altid væk via menuen og aldrig med OK

Sådan gemmer DDD webshop-fluebenene (læst i sidernes egen kode 23-12-2026): OK i de to webshop-vinduer gemmer intet. Når et
vindue lukker, skriver siden bagved valget i sine skjulte felter, og først OK i "Ret Katalogvare" sender det til DDD. Den OK
sender hele varekortet, også kost og salgspris. Derfor trykker robotten kun på den i _gem_varekort(): alle andre felter skal
stå, som DDD sendte dem, og _kontrol() læser kortet igen og stopper ved den mindste forskel.

"Slet" trykker den kun på i slet_varer(), som ejeren har sagt ja til vare
for vare. DDD spørger ikke først: den sletter straks ("Varen er nu slettet!") eller afviser ("Varen kan ikke slettes, da der
findes transaktioner!!!"), hvis varen har haft et køb, et salg eller en lagerpostering. Robotten bruger heller ikke "Alle":
hvert flueben sættes for sig, så varen kan føres præcis tilbage til det, den var.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Callable

from playwright.sync_api import Error as PlaywrightFejl
from playwright.sync_api import TimeoutError as PlaywrightTid

from .robot import LoginKraevet, RobotFejl, SideFejl
from .vare_robot import VareRobot

log = logging.getLogger(__name__)

VINDUE_SEKUNDER = 20  # så længe ventes der på et nyt vindue, før der prøves igen
GEM_SEKUNDER = 20  # så længe må DDD være om at gemme og lukke et vindue
KONTROL_PAUSER = (0, 3, 6, 10)  # sekunder før hver læsning, når det kontrolleres, om DDD gemte
SOEG_PAUSE = 3000  # millisekunder, før der søges igen
SOEG_IGEN = 2  # så mange gange søges der igen, når DDD ikke viser varen. Den 24-12-2026 svarede DDD 0 varer på en vare, der var der to minutter før
MAKS_HITS = 15  # DDD viser højst 15 varer pr. søgning


class VareFejl(RobotFejl):
    """Netop denne vare kan ikke findes sikkert i DDD. Det siger intet om de andre, så det tæller ikke med som fejl i træk."""


class VindueFejl(SideFejl):
    """DDD åbnede ikke et vindue i tide. Er det før OK på varekortet, er intet ændret."""


class IkkeLaestFejl(RobotFejl):
    """Der er trykket OK på varekortet, men varen kunne ikke læses igen bagefter, så det er uvist, om DDD gemte."""


FORBIGAAENDE = (SideFejl, IkkeLaestFejl, PlaywrightFejl)  # DDD drillede. Med et nyt login kan robotten fortsætte, hvor den slap


@dataclass(frozen=True)
class KatalogVare:
    levnr: int
    vgr: int
    varenr: str
    dessin: str  # som på varelisten: dessin, og "/kampagne", hvis varen har en
    nr: int = 0  # DDD kan have flere varer med samme navn og nummer. Kun når de alle skal behandles ens, tages de
    ens: int = 1  # efter deres plads i søgningen: nr. 0, 1 ... af ens
    web: str = field(default="", compare=False)  # varelistens webshop-tekst, når den ikke er ja eller nej. Er feltet tomt i DDD, er det
    #  i stedet den sidste del af et navn med skråstreg: "REX DUG 160x160 M/4 kanter" bliver til "REX DUG 160x160 M" og "4 kanter"

    @property
    def navn(self) -> str:
        return f"{self.varenr} {self.dessin}".strip() + (f" ({self.nr + 1} af {self.ens} ens)" if self.ens > 1 else "")


@dataclass
class Flueben:
    """Webshop-indstillingerne på én vare, som de står i DDD. Det er denne, der gemmes som kopi."""
    kat: bool
    fritekst: str = ""
    overfoer_fritekst: bool = False
    varianter: list[list] = field(default_factory=list)  # [farve, størrelse, flueben] i DDD's rækkefølge

    def som_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def fra_dict(cls, d: dict) -> "Flueben":
        return cls(bool(d["kat"]), d.get("fritekst", ""), bool(d.get("overfoer_fritekst")),
                   [[f, s, bool(v)] for f, s, v in d.get("varianter", [])])

    def uden_webshop(self) -> "Flueben":
        return Flueben(False, self.fritekst, self.overfoer_fritekst, [[f, s, False] for f, s, _ in self.varianter])

    @property
    def antal_til(self) -> int:
        return sum(1 for v in self.varianter if v[2])

    @property
    def i_webshop(self) -> bool:
        return self.kat or self.antal_til > 0

    @property
    def status(self) -> str:
        """'ja' = alle flueben sat, 'nej' = ingen, 'delvis' = noget midt imellem."""
        if not self.i_webshop:
            return "nej"
        return "ja" if self.kat and self.antal_til == len(self.varianter) else "delvis"


@dataclass(frozen=True)
class Bevaegelser:
    """Datoerne fra Opslag, Vare staminformationer. None = varen er aldrig købt hjem eller solgt."""
    lager: int
    koeb_foerst: date | None
    koeb_sidst: date | None
    salg_foerst: date | None
    salg_sidst: date | None
    tal: dict | None = None  # {"felter": {"Lagerbeløb (DKK)": "2035,00", ...}, "bevaegelser": {"Køb": {"Måned": ["0", "0,00"], ...}, ...},
    #  "varianter": [{"Farve": "BLACK", "Størrelse": "XS", "Antal": "1", "Måned Køb": "", ...}, ...] eller None}


# Tabellen Varebevægelser. Cellerne findes efter, hvor de står på siden, for DDD bygger den af flere tabeller
BEVAEGELSER_JS = """() => {
    const celler = [...document.querySelectorAll('td, th')].filter(c => !c.querySelector('table, td')).map(c => {
        const r = c.getBoundingClientRect(); return {t: c.textContent.replace(/\\s+/g, ' ').trim(), v: r.left, h: r.right, o: r.top, n: r.bottom} })
        .filter(c => c.t && c.h > c.v);
    const hoved = ['Måned', 'År til dato', 'Varens levetid'].map(t => celler.find(c => c.t == t));
    if (hoved.some(h => !h)) return null;
    const ud = {};
    for (const r of celler) {
        if (r.h > hoved[0].v + 2 || r.o < hoved[0].o || !/^(Køb|Salg|Korrektion ?status|Korrektion ?manuel|Vareforbrug|Bruttoavance)$/.test(r.t)) continue;
        ud[r.t.replace(/^Korrektion ?/, 'Korrektion ')] = Object.fromEntries(hoved.map(h => [h.t, celler.filter(c => (c.o + c.n) / 2 > r.o && (c.o + c.n) / 2 < r.n
            && (c.v + c.h) / 2 > h.v && (c.v + c.h) / 2 < h.h).sort((a, b) => a.v - b.v).map(c => c.t)]));
    }
    return ud;
}"""


# Vinduet Varianter under opslaget, også læst efter cellernes plads. Varianter, der aldrig er handlet, er tomme rækker
VARIANTER_JS = """() => {
    const celler = [...document.querySelectorAll('td, th')].filter(c => !c.querySelector('table, td')).map(c => {
        const r = c.getBoundingClientRect(); return {t: c.textContent.replace(/\\s+/g, ' ').trim(), x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2,
            v: r.left, h: r.right, o: r.top, n: r.bottom} }).filter(c => c.t && c.h > c.v);
    const antal = celler.find(c => c.t == 'Antal'), grupper = ['Måned', 'År', 'Levetid'].map(t => celler.find(c => c.t == t));
    if (!antal || grupper.some(g => !g)) return null;
    const hoved = celler.filter(c => c.y > antal.o && c.y < antal.n).sort((a, b) => a.x - b.x).map(c => {
        const g = grupper.find(g => c.x > g.v && c.x < g.h); return {...c, t: (g ? g.t + ' ' : '') + c.t.replace(' (DKK)', '')} });
    const navne = hoved.filter(c => c.x < antal.x), rows = celler.filter(c => c.y > antal.n && navne.length && c.x > navne[0].v && c.x < navne[0].h);
    return {hoved: hoved.map(h => h.t), varenr: (() => { const i = celler.findIndex(c => c.t == 'Lev. varenr.'); return i < 0 ? '' :
            (celler.find(c => c.y > celler[i].o && c.y < celler[i].n && c.x > celler[i].h) || {t: ''}).t })(),
        rows: rows.map(r => { const paa = celler.filter(c => c.y > r.o && c.y < r.n);
            return Object.fromEntries(hoved.map(h => [h.t, (paa.find(c => c.x > h.v && c.x < h.h) || {t: ''}).t])) })};
}"""
VARIANT_FELTER = ["Antal", "Sidste kost", "Gennemsnit kost"] + [f"{p} {t}" for p in ("Måned", "År", "Levetid") for t in ("Køb", "Salg", "Korr.")]
FELTER = ("Lager", "Er vare i webshop (Ja/nej)", "Lagerantal", "Lagerbeløb (DKK)", "Gennemsnit kost (DKK)", "Seneste kostpris Kalkuleret (DKK)",
          "Seneste rabat Kalkuleret (DKK)", "Seneste salgspris Kalkuleret (DKK)")


def _tal_ok(t: dict | None, felter: dict) -> dict | None:
    """Tallene gemmes kun, hvis tabellen er, som den plejer: antal og beløb for køb og salg i alle tre perioder."""
    def ok(r):
        return len(r) == 3 and all(len(x) == 2 and re.fullmatch(r"-?[\d.]+", x[0]) for x in r.values())
    if not t or not all(ok(t.get(n, {})) for n in ("Køb", "Salg")):
        return None
    return {"felter": {n: felter[n] for n in FELTER if n in felter}, "bevaegelser": t, "varianter": None}


def forskel(maal: Flueben, nu: Flueben) -> str:
    """Hvad der står anderledes i DDD, end det skulle."""
    ud = []
    if nu.kat != maal.kat:
        ud.append(f"katalogvaren {'har' if nu.kat else 'mangler'} flueben")
    if [v[:2] for v in nu.varianter] != [v[:2] for v in maal.varianter]:
        ud.append(f"{len(nu.varianter)} varianter i stedet for {len(maal.varianter)}")
    elif forkerte := sum(a[2] != b[2] for a, b in zip(nu.varianter, maal.varianter)):
        ud.append(f"{forkerte} af {len(maal.varianter)} varianter {'har' if maal.antal_til < nu.antal_til else 'mangler'} flueben")
    if (nu.fritekst, nu.overfoer_fritekst) != (maal.fritekst, maal.overfoer_fritekst):
        ud.append("friteksten er ændret")
    return ", ".join(ud) or "ingen forskel"


def _kort(e: Exception) -> str:
    return str(e) if isinstance(e, RobotFejl) else f"DDD-siden skiftede, mens robotten læste den ({str(e).splitlines()[0]})"


def _ord(t: str) -> str:
    return " ".join(t.split())


def _navn(t: str) -> str:
    """Et navn til sammenligning. Varelisten gemmes uden mellemrum omkring skråstreger, men de kan stå i DDD."""
    return re.sub(r" ?/ ?", "/", _ord(t))


# Læser opslagssiden i alle rammer: feltnavne med værdi, og datoerne under Første/Seneste i den rækkefølge, de står
OPSLAG_JS = """() => { const felter = {}, datoer = [], hoved = [];
    for (const tr of document.querySelectorAll('tr')) {
        if (tr.querySelector('table')) continue;
        const c = [...tr.cells].map(x => x.textContent.replace(/\\s+/g, ' ').trim());
        if (c.length == 2) felter[c[0]] = c[1];
        for (const x of c) if (x == 'Køb' || x == 'Salg') hoved.push([x, c.length]);
        const t = c.filter(x => x == 'Første' || x == 'Seneste');
        if (!t.length || t.length != c.filter(Boolean).length) continue;
        let n = tr.nextElementSibling;
        if (!n || n.cells.length != tr.cells.length) return {fejl: 'datoer'};
        c.forEach((x, i) => { if (x) datoer.push([x, n.cells[i].textContent.trim()]) });
    }
    const tekst = document.body ? document.body.innerText : '';
    return {gammel: !!window.__gammel, felter, datoer, koeb_foerst: tekst.search(/(^|\\s)Køb\\s/) >= 0
        && tekst.search(/(^|\\s)Køb\\s/) < tekst.search(/(^|\\s)Salg\\s/)} }"""


# Varekortet, som DDD sendte det. Siden regner selv FAKTOR om, så det er standardværdien, der læses, og ikke det, der står i feltet.
# KATPARAM4 er teksten "Er vare i webshop", som DDD selv må rette, når fluebenene ændres
KORT_JS = """() => [...document.querySelectorAll('input, select, textarea')].filter(e => e.name && e.name != 'KATPARAM4'
        && (['LEVNR', 'KATALOGNR', 'VAREGRUPPENR'].includes(e.name) || !['hidden', 'button', 'submit', 'image', 'password'].includes(e.type)))
    .map(e => [e.name, e.type == 'checkbox' || e.type == 'radio' ? String(e.defaultChecked)
        : e.tagName == 'SELECT' ? [...e.options].filter(o => o.defaultSelected).map(o => o.value).join() : e.defaultValue.trim()])"""

# Fører felterne tilbage til det, DDD sendte, og returnerer de skjulte felter, der afgør, hvad OK gør
KLAR_JS = """() => { const f = document.forms['katalog_opret_form'];
    if (!f) return null;
    for (const e of f.elements) {
        if (!e.name || e.disabled || ['hidden', 'button', 'submit', 'image'].includes(e.type)) continue;
        if (e.type == 'checkbox' || e.type == 'radio') e.checked = e.defaultChecked;
        else if (e.tagName != 'SELECT') e.value = e.defaultValue;
        else if ([...e.options].some(o => o.selected != o.defaultSelected) && [...e.options].some(o => o.defaultSelected)) return null;
    }
    return Object.fromEntries([...f.elements].filter(e => e.type == 'hidden').map(e => [e.name, e.value])) }"""


FELTER_JS = """navne => Object.fromEntries(navne.map(n => {
    const e = document.querySelector(`[name="${n}"]`); return [n, e ? e.value.trim() : null] }))"""


class WebshopRobot(VareRobot):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._uafsluttet: dict[KatalogVare, tuple[list, Flueben]] = {}  # der er trykket OK, men DDD er ikke læst igen: (varekortet før, mål)

    # ---------- søgning ----------
    def _aabn_soegning(self, page, menu: str, gruppe: str) -> None:
        """Vælger menupunktet og venter på den nye søgeside. Den gamle har de samme felter og må ikke bruges."""
        for f in page.frames:
            if f.name == "Left":
                try:
                    f.evaluate("() => { window.__gammel = true }")
                except PlaywrightFejl:
                    pass
        self._vaelg_menu(page, menu, gruppe)
        slut = time.time() + 10
        while time.time() < slut:
            f = self._vent(page, "Left", "input[name='EANCODE']")
            try:
                if f.evaluate("() => !window.__gammel && document.readyState == 'complete'"):
                    page.wait_for_timeout(400)
                    if f.evaluate("() => !window.__gammel"):  # stadig den samme side
                        return
            except PlaywrightFejl:  # rammen blev skiftet ud
                pass
            page.wait_for_timeout(250)

    def _aabn_katalog(self, page) -> None:
        self._aabn_soegning(page, "Katalogvarer", "Vedligeholdelse")

    def _genopret(self, page) -> None:
        """Gør søgesiden klar efter en fejl. Er portalen gået i stå, eller har DDD logget robotten af, åbnes den forfra."""
        self._luk(*[p for p in page.context.pages if p != page])
        try:
            if not self._er_logget_af(page):
                self._aabn_katalog(page)
                return
        except (SideFejl, PlaywrightFejl) as e:
            log.warning("DDD: %s Robotten åbner portalen igen", _kort(e))
        self._aabn_portal(page)
        self._aabn_katalog(page)

    def _udfyld_soegning(self, page, levnr: int, vgr: int, felter: dict[str, str]):
        """Udfylder søgefelterne ét ad gangen og returnerer rammen, når de står rigtigt. DDD's side ændrer selv på
        felterne undervejs (og kan genindlæses), så kun de felter, der ikke står rigtigt, udfyldes igen."""
        alle = {"LEVNR": str(levnr), "VAREGRUPPENR": str(vgr), **felter}
        valg = {"LEVNR": "LEVVALG", "VAREGRUPPENR": "VAREGRUPPEVALG"}
        mangler: list[str] = []
        for forsoeg in range(4):
            f = self._vent(page, "Left", "input[name='EANCODE']")
            try:
                if not mangler:  # rør ikke felter, der allerede er rigtige: DDD nulstiller de andre, når nogle af dem ændres
                    staar = f.evaluate(FELTER_JS, [*alle, *valg.values()])
                    mangler = [n for n, v in alle.items() if not self._staar_rigtigt(n, v, staar, valg)]
                if not f.evaluate("""([lev, vgr]) => {
                        const findes = (navn, v) => { const s = document.querySelector(`select[name="${navn}"]`);
                            return !!s && [...s.options].some(o => o.value.trim() == v) };
                        return findes('LEVVALG', lev) && (vgr == '0' || findes('VAREGRUPPEVALG', vgr)) }""", [str(levnr), str(vgr)]):
                    raise RobotFejl(f"Leverandør {levnr} eller varegruppe {vgr} findes ikke i DDD's søgning.")
                for navn in mangler:
                    f = self._vent(page, "Left", "input[name='EANCODE']")
                    if navn in valg and forsoeg % 2:  # feltet tog ikke imod tallet, så vælges der på listen i stedet
                        f.evaluate("""([navn, v]) => { const s = document.querySelector(`select[name="${navn}"]`);
                            const o = [...s.options].find(o => o.value.trim() == v); if (o) { s.value = o.value;
                                s.dispatchEvent(new Event('change', {bubbles: true})) } }""", [valg[navn], alle[navn]])
                    else:
                        self._udfyld(f, navn, alle[navn])
                    if navn in valg:
                        page.wait_for_timeout(400)
                page.wait_for_timeout(200)
                f = self._vent(page, "Left", "input[name='EANCODE']")
                staar = f.evaluate(FELTER_JS, [*alle, *valg.values()])
                mangler = [n for n, v in alle.items() if not self._staar_rigtigt(n, v, staar, valg)]
                if not mangler:
                    return f
                log.info("DDD: søgefelter, der ikke blev som skrevet: %s", "; ".join(
                    f"{n} skrevet '{alle[n]}' står '{staar[n]}'" for n in mangler) + f"; lister {[staar[x] for x in valg.values()]}")
            except PlaywrightFejl:
                log.info("DDD: søgesiden blev genindlæst, mens den blev udfyldt")
            page.wait_for_timeout(500)
        try:
            log.warning("DDD: søgeformularens felter: %s", f.evaluate("""() => [...document.querySelectorAll('input, select')].map(e =>
                [e.tagName, e.type, e.name, e.maxLength, ...['onchange', 'onblur', 'onfocus', 'onkeyup', 'onkeydown', 'onkeypress']
                    .filter(h => e.getAttribute(h)).map(h => h + '=' + e.getAttribute(h).slice(0, 80))].join(' ')).join(' | ')"""))
        except PlaywrightFejl:
            pass
        raise SideFejl("Søgefelterne i DDD kunne ikke udfyldes: " + ", ".join(mangler))

    @staticmethod
    def _staar_rigtigt(navn: str, v: str, staar: dict, valg: dict) -> bool:
        s = _ord(staar[navn] or "")
        if navn in valg:  # nummeret eller listen, for DDD bruger begge dele. De må ikke være uenige
            tal = [int(x) for x in (s, _ord(staar[valg[navn]] or "")) if x.isdigit() and int(x)]
            return bool(tal) and set(tal) == {int(v)} or (int(v) == 0 and not tal)
        # Et felt kan være kortere end teksten. Så søges der på begyndelsen af den
        return bool(s) == bool(_ord(v)) and _ord(v).lower().startswith(s.lower())

    def _katalogsoeg(self, page, levnr: int, vgr: int, varenr: str = "", dessin: str = "",
                     pil: int = 4) -> tuple[list[dict], bool]:
        """Returnerer (rækker, afkortet). Venter på, at DDD har skiftet resultatet ud, så et gammelt ikke læses."""
        f = self._udfyld_soegning(page, levnr, vgr, {"KATALOG1": varenr, "KATALOG2": dessin, "KATALOG3": "",
                                                     "KATALOG4": "", "EANCODE": ""})
        for ramme in page.frames:
            if ramme.name == "Right":
                ramme.evaluate("() => { window.__gammel = true }")
        self._knap(f, "Søg")
        slut = time.time() + 25
        while time.time() < slut:
            page.wait_for_timeout(250)
            r = self._ramme(page, "Right", "body", 1)
            try:
                if r is not None and r.evaluate("() => !window.__gammel && document.readyState == 'complete'"):
                    break
            except Exception:  # noqa: BLE001  rammen skiftes ud lige nu
                continue
        else:
            raise SideFejl("DDD svarede ikke på søgningen.")
        page.wait_for_timeout(200)
        raekker = r.evaluate("""pil => [...document.querySelectorAll('tr')]
            .filter(tr => tr.cells.length >= 6 && tr.cells[pil].querySelector('a, img, input'))
            .map((tr, i) => ({varenr: tr.cells[0].textContent.trim(), raekke: i,
                              dessin: [tr.cells[1], tr.cells[2]].map(c => c.textContent.trim()).filter(Boolean).join('/'),
                              har_varianter: !!tr.cells[5].querySelector('a, img, input')}))""", pil)
        afkortet = len(raekker) >= MAKS_HITS
        for ramme in page.frames:
            try:
                if "Mere end" in (ramme.evaluate("() => document.body ? document.body.innerText : ''") or ""):
                    afkortet = True
            except Exception:  # noqa: BLE001
                pass
        return raekker, afkortet

    # ---------- vinduerne ----------
    def _aabn_vare(self, page, vare: KatalogVare, kolonne: int = 4) -> dict:
        """Finder netop denne vare og trykker på pilen i kolonnen. Stopper, hvis der er flere ens, end der skal være."""
        for forsoeg in range(SOEG_IGEN + 1):
            if forsoeg:
                page.wait_for_timeout(SOEG_PAUSE)
            ens, afkortet = self._find_ens(page, vare, kolonne)
            if ens or afkortet:
                break
        if afkortet:
            raise VareFejl(f"{vare.navn}: DDD viser ikke alle varer i søgningen, så robotten kan ikke være sikker på varen.")
        if not vare.nr < len(ens) <= vare.ens:
            raise VareFejl(f"{vare.navn}: DDD viser {len(ens)} varer med det navn og varenr. Robotten rører den ikke.")
        r = self._ramme(page, "Right", "table", 10)
        r.evaluate_handle("""([i, k]) => [...document.querySelectorAll('tr')]
            .filter(tr => tr.cells.length >= 6 && tr.cells[k].querySelector('a, img, input'))[i]
            .cells[k].querySelector('a, input, img')""", [ens[vare.nr]["raekke"], kolonne]).as_element().click()
        return ens[vare.nr]

    def _find_ens(self, page, vare: KatalogVare, kolonne: int) -> tuple[list[dict], bool]:
        """Rækkerne med netop dette varenr. og navn, og om DDD viste færre varer, end den fandt."""
        ens, afkortet = [], False
        for soeg in ({"varenr": vare.varenr}, {"varenr": vare.varenr, "dessin": vare.dessin.split("/")[0]}):
            raekker, afkortet = self._katalogsoeg(page, vare.levnr, vare.vgr, **soeg, pil=kolonne)
            samme_nr = [r for r in raekker if _ord(r["varenr"]) == _ord(vare.varenr)]
            ens = [r for r in samme_nr if _navn(r["dessin"]) == _navn(vare.dessin)]
            if not ens and vare.web:
                ens = [r for r in samme_nr if _navn(r["dessin"]).lower() == _navn(f"{vare.dessin}/{vare.web}").lower()]
            if not afkortet:
                break
        return ens, afkortet

    def _aabn_ret(self, page, vare: KatalogVare):
        """Åbner "Ret Katalogvare" på varen. Returnerer (rammen, om varen har varianter)."""
        fundet = self._aabn_vare(page, vare)
        r = self._vent(page, "Right", "input[name='KATPARAM1']")
        nr, dessin, kampagne = (r.input_value(f"input[name='{n}']") or "" for n in ("KATPARAM1", "KATPARAM2", "KATPARAM3"))
        paa_siden = (_ord(nr), "/".join(x for x in (_ord(dessin), _ord(kampagne)) if x))
        if paa_siden != (_ord(fundet["varenr"]), _ord(fundet["dessin"])):
            raise RobotFejl(f"{vare.navn}: DDD åbnede en anden vare ({' '.join(paa_siden)}). Robotten stopper.")
        return r, fundet["har_varianter"]

    # ---------- opslag ----------
    def _slaa_op_alt(self, page, vare: KatalogVare) -> Bevaegelser:
        """Opslaget med tallene pr. farve og størrelse fra vinduet Varianter."""
        b = self._slaa_op(page, vare)
        if b.tal and self._varianter_fejl < 3:  # kan vinduet ikke læses tre gange i træk, springes det over resten af gangen
            try:
                b.tal["varianter"] = self._laes_varianter(page, vare)
                self._varianter_fejl = 0
            except (RobotFejl, PlaywrightFejl) as e:
                self._varianter_fejl += 1
                log.warning("%s: varianterne blev ikke læst: %s", vare.navn, _kort(e))
        return b

    def _laes_varianter(self, page, vare: KatalogVare) -> list[dict] | None:
        ramme = next((f for f in page.frames if f.evaluate("() => (document.body ? document.body.innerText : '').includes('Lagerantal') "
                                                           "&& !window.__gammel")), None)
        if ramme is None:
            raise RobotFejl("opslaget er væk")
        if not ramme.evaluate("""() => [...document.querySelectorAll('input, button, a, img')].some(e =>
                (e.value || e.alt || e.textContent || '').trim() == 'Varianter')"""):
            return None  # varen har ingen farver eller størrelser
        vindue, f = self._vindue(page, ramme, "Varianter", "Levetid")
        try:
            d = f.evaluate(VARIANTER_JS)
        finally:
            self._luk(vindue)
        if not d or not d["rows"] or any(n not in d["hoved"] for n in VARIANT_FELTER):
            raise RobotFejl("tabellen er ikke, som den plejer. Har DDD ændret siden?")
        if _ord(d["varenr"]) != _ord(vare.varenr):
            raise RobotFejl(f"DDD viste varianterne på en anden vare ({d['varenr']})")
        return [{n: r.get(n, "") for n in ["Farve", "Størrelse", *VARIANT_FELTER]} for r in d["rows"]]

    def _slaa_op(self, page, vare: KatalogVare) -> Bevaegelser:
        self._aabn_soegning(page, "Vare staminformationer", "Opslag")
        fundet = self._aabn_vare(page, vare, kolonne=5)
        slut = time.time() + 25
        while time.time() < slut:
            page.wait_for_timeout(300)
            felter, datoer, bevaegelser = {}, [], None
            for f in page.frames:
                try:
                    d = f.evaluate(OPSLAG_JS)
                    b = None if d.get("gammel", True) else f.evaluate(BEVAEGELSER_JS)
                except Exception:  # noqa: BLE001  rammen skiftes ud lige nu
                    continue
                if d.get("fejl"):
                    raise RobotFejl(f"{vare.navn}: datoerne kan ikke læses i DDD's opslag. Har DDD ændret siden?")
                if d["gammel"]:
                    continue
                felter.update(d["felter"])
                bevaegelser = b or bevaegelser
                if d["datoer"]:
                    datoer = d["datoer"] if d["koeb_foerst"] else []
            if "Lagerantal" in felter and datoer:
                break
        else:
            raise RobotFejl(f"{vare.navn}: DDD's opslag kom ikke frem. Har DDD ændret siden?")
        paa_siden = (_ord(felter.get("Lev. varenr.", "")),
                     "/".join(x for x in (_ord(felter.get("Dessin", "")), _ord(felter.get("Kampagne", ""))) if x))
        if paa_siden != (_ord(fundet["varenr"]), _ord(fundet["dessin"])):
            raise RobotFejl(f"{vare.navn}: DDD åbnede en anden vare ({' '.join(paa_siden)}).")
        if [n for n, _ in datoer] != ["Første", "Seneste"] * 2:
            raise RobotFejl(f"{vare.navn}: datoerne står ikke som ventet i DDD's opslag.")
        try:
            tal = [datetime.strptime(v, "%d/%m/%Y").date() if v not in ("", "-") else None for _, v in datoer]  # "-" = ingen dato
            if (tal[0] is None) != (tal[1] is None) or (tal[2] is None) != (tal[3] is None):
                raise ValueError("kun den ene af datoerne Første og Seneste er udfyldt")
            return Bevaegelser(int(felter["Lagerantal"].replace(".", "")), *tal, _tal_ok(bevaegelser, felter))
        except ValueError as e:
            raise RobotFejl(f"{vare.navn}: DDD's opslag har en værdi, der ikke kan læses ({e}).") from e

    def _vindue(self, fra, ramme, knap: str, tekst: str):
        """Trykker på en knap, der åbner et nyt vindue, og venter på, at teksten står i det. Kommer det ikke, prøves der én gang til."""
        for sidste in (False, True):
            try:
                return self._vindue_en_gang(fra, ramme, knap, tekst)
            except VindueFejl:
                if sidste:
                    raise
                log.warning("DDD's vindue '%s' kom ikke frem. Robotten prøver igen", knap)

    def _vindue_en_gang(self, fra, ramme, knap: str, tekst: str):
        try:
            with fra.expect_popup(timeout=VINDUE_SEKUNDER * 1000) as p:
                self._knap(ramme, knap)
        except PlaywrightTid as e:
            raise VindueFejl(f"DDD's vindue '{knap}' kom ikke frem.") from e
        vindue = p.value
        slut = time.time() + VINDUE_SEKUNDER
        while time.time() < slut:
            for f in vindue.frames:
                try:
                    if tekst in (f.evaluate("() => document.body ? document.body.innerText : ''") or ""):
                        return vindue, f
                except Exception:  # noqa: BLE001
                    pass
            vindue.wait_for_timeout(250)
        self._luk(vindue)
        raise VindueFejl(f"DDD's vindue '{knap}' kom ikke frem. Har DDD ændret siden?")

    @staticmethod
    def _boks(f, tekst: str):
        """Fluebenet i den tabelrække, hvis første celle er teksten."""
        el = f.evaluate_handle("""t => { const tr = [...document.querySelectorAll('tr')].filter(tr =>
                tr.cells.length >= 2 && tr.cells[0].textContent.trim().toLowerCase() == t.toLowerCase()
                && tr.querySelectorAll('input[type=checkbox]').length == 1);
            return tr.length == 1 ? tr[0].querySelector('input[type=checkbox]') : null }""", tekst).as_element()
        if el is None:
            raise RobotFejl(f"Fluebenet '{tekst}' findes ikke i DDD's webshop-vindue. Har DDD ændret siden?")
        return el

    @staticmethod
    def _variantbokse(f) -> list[tuple[str, str, object]]:
        """Rækkerne farve, størrelse, flueben. Varer uden størrelser har kun farve og flueben. Rækken "Alle" tages ikke med."""
        h = f.evaluate_handle("""() => [...document.querySelectorAll('tr')].filter(tr => (tr.cells.length == 2 || tr.cells.length == 3)
            && !tr.querySelector('table') && tr.querySelectorAll('input').length == 1
            && tr.cells[tr.cells.length - 1].querySelector('input[type=checkbox]')
            && [...tr.cells].every(c => !/^(alle:?|overfør .*)$/i.test(c.textContent.trim())))""")
        ud = []
        for i in range(h.evaluate("a => a.length")):
            celler = h.evaluate("(a, i) => { const t = [...a[i].cells].slice(0, -1).map(c => c.textContent.trim()); return [t[0], t[1] || ''] }", i)
            boks = h.evaluate_handle("(a, i) => a[i].querySelector('input[type=checkbox]')", i).as_element()
            ud.append((celler[0], celler[1], boks))
        return ud

    @staticmethod
    def _luk(*vinduer) -> None:
        for v in vinduer:
            try:
                if v is not None and not v.is_closed():
                    v.close()
            except Exception:  # noqa: BLE001
                pass

    def _gem_sider_en_gang(self, kat, var) -> None:
        """Gemmer de to vinduer som HTML i data/ddd-sider, så det kan ses, hvordan DDD gemmer. Sker før noget ændres."""
        if not getattr(self, "_vinduer_gemt", False):
            self._vinduer_gemt = True
            self._gem_side(kat, "webshop_kat")
            self._gem_side(var, "webshop_var")

    def _laes(self, page, vare: KatalogVare) -> Flueben:
        r, har_varianter = self._aabn_ret(page, vare)
        kat = var = None
        try:
            kat, f = self._vindue(page, r, "Webshop", "Overfør til Webshop")
            tekst = f.query_selector("textarea")
            ud = Flueben(self._boks(f, "Overfør til Webshop").is_checked(),
                         tekst.input_value() if tekst else "", self._boks(f, "Overfør fritekst").is_checked())
            if har_varianter:
                var, g = self._vindue(kat, f, "Varianter", "Til webshop")
                self._gem_sider_en_gang(kat, var)
                ud.varianter = [[a, b, boks.is_checked()] for a, b, boks in self._variantbokse(g)]
                if not ud.varianter:
                    log.warning("%s: rækker i varianternes webshop-vindue: %s", vare.navn, g.evaluate("""() => [...document.querySelectorAll('tr')]
                        .filter(tr => !tr.querySelector('table')).slice(0, 8).map(tr => [...tr.cells].map(c => c.textContent.trim().slice(0, 30)
                        + [...c.querySelectorAll('input')].map(i => '[' + i.type + ' ' + i.name + ']').join('')).join(' ; ')).join(' | ')"""))
                    raise RobotFejl(f"{vare.navn}: varianterne kunne ikke læses i DDD's webshop-vindue.")
            return ud
        finally:
            self._luk(var, kat)

    def _gem_vindue(self, vindue, ramme, vare: KatalogVare) -> None:
        """Trykker OK og venter på, at DDD selv lukker vinduet. Spørger eller advarer DDD om noget, stopper robotten og viser teksten."""
        beskeder = []

        def dialog(d):
            beskeder.append(_ord(d.message))
            d.accept() if d.type == "alert" else d.dismiss()
        vindue.on("dialog", dialog)
        try:
            self._knap(ramme, "OK")
        except PlaywrightFejl:  # vinduet kan nå at lukke, før klikket er meldt færdigt. Felterne på siden bagved viser, om valget kom med
            if not vindue.is_closed():
                raise
        slut = time.time() + GEM_SEKUNDER
        while time.time() < slut and not beskeder and not vindue.is_closed():
            try:
                vindue.wait_for_timeout(250)
            except PlaywrightFejl:  # vinduet lukkede sig selv
                break
        if beskeder:
            raise RobotFejl(f"{vare.navn}: DDD svarede: {beskeder[0]}")
        if not vindue.is_closed():
            try:
                log.warning("%s: DDD lukkede ikke webshop-vinduet efter OK. Der står: %s", vare.navn,
                            _ord(ramme.evaluate("() => document.body ? document.body.innerText : ''"))[:300])
            except PlaywrightFejl:
                pass

    @staticmethod
    def _vent_paa_felter(ramme, ok: Callable[[dict], bool], sekunder: float = 10) -> dict | None:
        """Venter på, at et lukket vindue har skrevet valget i de skjulte felter på siden bagved. None = det skete ikke."""
        slut = time.time() + sekunder
        while True:
            felter = ramme.evaluate("""() => Object.fromEntries([...document.querySelectorAll('input[type=hidden]')]
                .filter(e => e.name).map(e => [e.name, e.value]))""")
            if ok(felter):
                return felter
            if time.time() > slut:
                return None
            ramme.page.wait_for_timeout(200)

    def _skriv(self, page, vare: KatalogVare, maal: Flueben) -> list:
        """Sætter fluebenene, som de står i maal: varianterne og OK, katalogvaren og OK, og til sidst OK på selve varekortet, for først
        den gemmer. Returnerer varekortet, som det stod før, til _kontrol()."""
        r, _ = self._aabn_ret(page, vare)
        kort = r.evaluate(KORT_JS)
        kat = var = None

        def antal(felter, navn="WEBVARS"):
            return len([x for x in felter.get(navn, "").split(",") if x.strip()])
        try:
            kat, f = self._vindue(page, r, "Webshop", "Overfør til Webshop")
            aendret = False
            if maal.varianter:
                var, g = self._vindue(kat, f, "Varianter", "Til webshop")
                bokse = self._variantbokse(g)
                if [[a, b] for a, b, _ in bokse] != [v[:2] for v in maal.varianter]:
                    raise RobotFejl(f"{vare.navn}: varianterne i DDD passer ikke med kopien. Intet er ændret på varen.")
                for (_, _, boks), (_, _, til) in zip(bokse, maal.varianter):
                    if boks.is_checked() != til:
                        boks.set_checked(til)
                        aendret = True
                if [b.is_checked() for _, _, b in bokse] != [v[2] for v in maal.varianter]:
                    raise RobotFejl(f"{vare.navn}: DDD ændrede selv på fluebenene. Intet er gemt på varen.")
                if aendret:
                    self._gem_vindue(var, g, vare)
                    if not self._vent_paa_felter(f, lambda x: x.get("WEBVARSCHANGEDKAT") == "OK" and antal(x) == maal.antal_til):
                        raise RobotFejl(f"{vare.navn}: DDD tog ikke imod valget af varianter. Intet er gemt på varen.")
                self._luk(var)
            self._boks(f, "Overfør til Webshop").set_checked(maal.kat)
            self._gem_vindue(kat, f, vare)
            if not self._vent_paa_felter(r, lambda x: x.get("WEBSHOP") == "TRUE"):
                raise RobotFejl(f"{vare.navn}: DDD tog ikke imod webshop-valget. Intet er gemt på varen.")
        finally:
            self._luk(var, kat)
        self._gem_varekort(page, r, vare, maal, aendret, antal, kort)
        return kort

    def _gem_varekort(self, page, r, vare: KatalogVare, maal: Flueben, varianter_aendret: bool, antal: Callable[[dict], int], kort: list) -> None:
        """Trykker OK i "Ret Katalogvare", men kun når de skjulte felter siger netop det, der skal gemmes, og intet andet."""
        x = r.evaluate(KLAR_JS)
        if x is None:
            raise RobotFejl(f"{vare.navn}: varekortet i DDD ser anderledes ud, end det plejer. Intet er gemt på varen.")

        def ens(a, b):
            return a.replace("\r", "") == b.replace("\r", "")
        krav = {"DELETEKAT": x.get("DELETEKAT") == "FALSE", "OPRET": x.get("OPRET") == "FALSE", "OPDATERVARS": x.get("OPDATERVARS") == "FALSE",
                "LEVNR": x.get("LEVNR", "").strip() == str(vare.levnr), "VAREGRUPPENR": x.get("VAREGRUPPENR", "").strip() == str(vare.vgr),
                "OUTTOWEB": x.get("OUTTOWEB", "").lower() == str(maal.kat).lower(),
                "TEXTTOWEB": x.get("TEXTTOWEB", "").lower() == str(maal.overfoer_fritekst).lower(),
                "FRITEKST": ens(x.get("FRITEKST", ""), maal.fritekst), "WEBSHOPS": bool(x.get("WEBSHOPS", "").strip(" ,")),
                "WEBVARS": x.get("WEBVAR") == "TRUE" and x.get("WEBVARSCHANGED") == "OK" and antal(x) == maal.antal_til if varianter_aendret
                else x.get("WEBVAR") == "FALSE" or antal(x) == maal.antal_til > 0}
        if forkerte := [n for n, ok in krav.items() if not ok]:
            raise RobotFejl(f"{vare.navn}: varekortet i DDD er ikke klar til at blive gemt ({', '.join(forkerte)}). Intet er gemt på varen.")
        knapper = r.query_selector_all("[name='SUBMIT_KNAP_RET_KATALOG']")
        if len(knapper) != 1:
            raise RobotFejl(f"{vare.navn}: knappen OK findes ikke på varekortet i DDD. Intet er gemt på varen.")
        beskeder = []

        def dialog(d):
            beskeder.append(_ord(d.message))
            d.accept() if d.type == "alert" else d.dismiss()
        page.on("dialog", dialog)
        svar = None
        try:
            r.evaluate("() => { window.__gammel = true }")
            log.info("%s: trykker OK på varekortet", vare.navn)
            self._uafsluttet[vare] = (kort, maal)
            knapper[0].click()
            slut = time.time() + GEM_SEKUNDER
            while time.time() < slut and not beskeder and svar is None:
                page.wait_for_timeout(250)
                try:
                    svar = next((_ord(h.evaluate("() => document.body ? document.body.innerText : ''") or "") for h in page.frames if h.name == "Right"
                                 and h.evaluate("() => !window.__gammel && document.readyState == 'complete'")), None)
                except PlaywrightFejl:  # rammen skiftes ud lige nu
                    pass
        finally:
            page.remove_listener("dialog", dialog)
        if beskeder:
            raise RobotFejl(f"{vare.navn}: DDD svarede: {beskeder[0]}")
        if svar is None:
            raise IkkeLaestFejl(f"{vare.navn}: DDD svarede ikke, da varekortet blev gemt. Se efter i DDD, hvordan varen står.")
        if not getattr(self, "_svar_gemt", False):
            self._svar_gemt = True
            log.info("%s: DDD's svar efter OK på varekortet: %s", vare.navn, svar[:300])
            self._gem_side(page, "webshop_svar")

    def _kontrol(self, page, vare: KatalogVare, maal: Flueben, kort: list) -> None:
        """Læser varen igen, til fluebenene står som i maal, og kontrollerer, at resten af varekortet er, som det var."""
        nu, klar = None, self._aabn_katalog
        for pause in KONTROL_PAUSER:
            page.wait_for_timeout(pause * 1000)
            try:
                if klar:
                    klar(page)
                staar = self._laes(page, vare)
                kort_nu = self._vent(page, "Right", "input[name='KATPARAM1']").evaluate(KORT_JS)
            except (VareFejl, SideFejl, PlaywrightFejl) as e:
                log.warning("%s: efter OK i DDD: %s", vare.navn, _kort(e))
                klar = self._genopret
                continue
            nu, klar = staar, None
            if kort_nu != kort:
                aendret = [f"{a[0]} fra '{a[1]}' til '{b[1]}'" for a, b in zip(kort, kort_nu) if a != b] or ["andre felter end før"]
                raise RobotFejl(f"{vare.navn}: noget andet end webshop er ændret på varen i DDD ({', '.join(aendret)}). Robotten er stoppet.")
            if nu == maal:
                self._uafsluttet.pop(vare, None)
                return
            log.warning("%s: efter OK i DDD: %s", vare.navn, forskel(maal, nu))
        if nu is None:  # der er trykket OK, så det er ikke nok at springe varen over
            raise IkkeLaestFejl(f"{vare.navn}: varen kunne ikke læses igen, efter at den blev gemt i DDD. Se efter, hvordan den står.")
        raise RobotFejl(f"{vare.navn}: DDD gemte ikke fluebenene som ventet ({forskel(maal, nu)}). Robotten er stoppet.")

    def _laes_ean(self, page, vare: KatalogVare) -> list[tuple[str, str, str]]:
        """(farve, størrelse, EAN) pr. variant i den rækkefølge, DDD viser dem på Katalogvarer -> Var. Ændrer intet."""
        self._aabn_katalog(page)
        fundet = self._aabn_vare(page, vare, kolonne=5)
        f = self._find_ramme_med(page, "input[name^='EANNO_']")
        v = self._vent(page, "Left", "table").evaluate("""() => Object.fromEntries([...document.querySelectorAll('tr')]
            .filter(tr => tr.cells.length == 2).map(tr => [...tr.cells].map(c => c.textContent.trim())))""")
        paa_siden = (_ord(v.get("Lev. varenr.", "")),
                     "/".join(x for x in (_ord(v.get("Dessin", "")), _ord(v.get("Kampagne", ""))) if x))
        if paa_siden != (_ord(fundet["varenr"]), _ord(fundet["dessin"])):
            raise RobotFejl(f"{vare.navn}: DDD åbnede varianterne på en anden vare ({' '.join(paa_siden)}).")
        ud = [(r["farve"], r["stoerrelse"], r["ean"]) for r in self._ean_raekker(f)]
        self._aabn_katalog(page)
        return ud

    # ---------- det, tjenesten bruger ----------
    def laes_flueben(self, varer: list[KatalogVare], modtag: Callable[[KatalogVare, Flueben], None],
                     fejl: Callable[[KatalogVare, str], None] | None = None,
                     modtag_ean: Callable[[KatalogVare, list], None] | None = None) -> None:
        """Læser fluebenene på varerne og ændrer intet. Med fejl() fortsætter den efter en vare, der ikke kan læses (men stopper efter fem i træk).
        Med modtag_ean() læses EAN-numrene også."""
        def laes(page, v):
            f = self._laes(page, v)
            return f, self._laes_ean(page, v) if modtag_ean and f.varianter else None

        def gem(v, r):
            modtag(v, r[0])
            if r[1] is not None:
                modtag_ean(v, r[1])

        self.session([lambda _robot, page: self._en_for_en(page, varer, laes, gem, fejl, self._aabn_katalog)], lambda: True, 0)

    def saet_alle_til(self, varer: list[KatalogVare], efter: Callable[[KatalogVare, Flueben], None]) -> None:
        """Til nyoprettede varer: sætter "Overfør til Webshop" og "Til webshop" på alle varianter. Fritekst røres ikke.
        Læser igen bagefter og stopper med RobotFejl, hvis DDD ikke gemte det."""
        def arbejde(_robot, page):
            self._aabn_katalog(page)
            for vare in varer:
                nu = self._laes(page, vare)
                maal = Flueben(True, nu.fritekst, nu.overfoer_fritekst, [[f, s, True] for f, s, _ in nu.varianter])
                if nu != maal:
                    kort = self._skriv(page, vare, maal)
                    self._kontrol(page, vare, maal, kort)
                efter(vare, maal)

        self.session([arbejde], lambda: True, 0)

    def _en_for_en(self, page, varer: list[KatalogVare], laes, gem, fejl, forfra) -> None:
        """Læser varerne enkeltvis og stopper efter fem fejl i træk. forfra() gør siden klar igen efter en fejl.
        DDD logger af efter et kvarter uden aktivitet. Er det sket, logger robotten ind igen og tager samme vare om."""
        forfra(page)
        i_traek = logins = 0
        for v in varer:
            while True:
                try:
                    r = laes(page, v)
                except (RobotFejl, PlaywrightFejl) as e:
                    if logins < 3 and self._er_logget_af(page):
                        logins += 1
                        log.warning("DDD har logget robotten af. Den logger ind igen og fortsætter ved %s", v.navn)
                        self._aabn_portal(page)
                        forfra(page)
                        continue
                    if fejl is None:
                        raise
                    fejl(v, _kort(e))
                    i_traek += not isinstance(e, VareFejl)
                    if i_traek >= 5:
                        raise
                    forfra(page)
                    break
                i_traek = 0
                gem(v, r)
                break

    def _er_logget_af(self, page) -> bool:
        try:
            if any("LOGON" in f.url.upper() or f.query_selector('input[name="PASSW"]') for f in page.frames):
                return True
            menu = self._ramme(page, "Menubar", "a", sekunder=5)
            return menu is None or not self._er_logget_ind(menu)
        except PlaywrightFejl:  # rammen skiftes ud lige nu
            return False

    def slaa_op(self, varer: list[KatalogVare], modtag: Callable[[KatalogVare, Bevaegelser], None],
                fejl: Callable[[KatalogVare, str], None]) -> None:
        """Læser alt på Vare staminformationer: lager, datoer, tal og varianter. Ændrer intet. Stopper efter fem fejl i træk."""
        self._varianter_fejl = 0
        self.session([lambda _robot, page: self._en_for_en(page, varer, self._slaa_op_alt, modtag, fejl, lambda _page: None)],
                     lambda: True, 0)

    def saet_flueben(self, opgaver: list[tuple[KatalogVare, Flueben | None, Flueben]],
                     foer: Callable[[KatalogVare], None], efter: Callable[[KatalogVare], None],
                     sprunget: Callable[[KatalogVare, str], None] | None = None) -> None:
        """For hver (vare, forventet nu, mål): læs, sammenlign med forventet, skriv, læs igen, sammenlign med mål.
        Stopper ved den første afvigelse. forventet=None: varen må stå, som den vil (bruges kun til at føre en
        afbrudt vare tilbage). foer() kaldes, lige før varen ændres. Med sprunget() fortsætter den, når DDD ikke viser varen, siden eller et vindue,
        men stopper efter fem i træk. Er der trykket OK, springes varen aldrig over: så stopper den med IkkeLaestFejl. Kaldes den igen med de
        samme opgaver, læses den vare først, og resten fortsætter, for en vare, der allerede står som i mål, røres ikke."""
        def arbejde(_robot, page):
            self._aabn_katalog(page)
            i_traek = 0
            for vare, forventet, maal in opgaver:
                try:
                    nu = self._laes(page, vare)
                    kort, maal_foer = self._uafsluttet.pop(vare, (None, None))
                    if nu == maal == maal_foer:  # DDD gemte. Resten af varekortet mangler stadig at blive kontrolleret
                        self._uafsluttet[vare] = (kort, maal)
                        self._kontrol(page, vare, maal, kort)
                    if nu != maal:
                        if forventet is not None and nu != forventet:
                            raise RobotFejl(f"{vare.navn}: fluebenene i DDD er ændret, siden kopien blev gemt. "
                                            f"Robotten stopper og har ikke rørt varen.")
                        foer(vare)
                        kort = self._skriv(page, vare, maal)
                        self._kontrol(page, vare, maal, kort)
                except (VareFejl, SideFejl, PlaywrightFejl) as e:
                    if vare in self._uafsluttet:
                        raise IkkeLaestFejl(f"{vare.navn}: varen kunne ikke læses igen, efter at den blev gemt i DDD. {_kort(e)}") from e
                    i_traek += 1
                    if sprunget is None or i_traek >= 5:
                        raise
                    log.warning("Sprunget over: %s: %s", vare.navn, _kort(e))
                    sprunget(vare, _kort(e))
                    self._genopret(page)
                    continue
                except (IkkeLaestFejl, LoginKraevet):
                    raise
                except RobotFejl:
                    self._uafsluttet.pop(vare, None)  # en afvigelse skal ses af et menneske
                    raise
                i_traek = 0
                efter(vare)

        self.session([arbejde], lambda: True, 0)

    # ---------- slet varer uden transaktioner ----------
    def _kopi(self, page, vare: KatalogVare) -> dict:
        """Alt, hvad DDD viser om varen, så den kan oprettes igen i hånden. En slettet vare kan ikke hentes tilbage."""
        self._aabn_katalog(page)
        r, pil = self._aabn_ret(page, vare)
        felter = r.evaluate("""() => Object.fromEntries([...document.querySelectorAll('input, select, textarea')]
            .filter(e => e.name && !['button', 'submit', 'image', 'hidden'].includes(e.type))
            .map(e => [e.name, e.type == 'checkbox' ? e.checked : e.value.trim()]))""")
        varianter = []
        if pil:
            self._aabn_katalog(page)
            self._aabn_vare(page, vare, kolonne=5)
            try:
                f = self._find_ramme_med(page, "input[name^='EANNO_']", 8)
            except RobotFejl:  # varen har ingen farver eller størrelser
                f = None
            if f:
                varianter = f.evaluate("""() => [...document.querySelectorAll("input[name^='EANNO_']")].map(i =>
                    [...i.closest('tr').cells].map(c => { const x = c.querySelector('input');
                        return !x ? c.textContent.trim() : x.type == 'checkbox' ? null : x.value.trim() }).filter(x => x !== null))""")
        self._aabn_katalog(page)
        if varianter:
            flueben = self._laes(page, vare)
        else:
            r, _ = self._aabn_ret(page, vare)
            kat, f = self._vindue(page, r, "Webshop", "Overfør til Webshop")
            try:
                tekst = f.query_selector("textarea")
                flueben = Flueben(self._boks(f, "Overfør til Webshop").is_checked(), tekst.input_value() if tekst else "",
                                  self._boks(f, "Overfør fritekst").is_checked())
            finally:
                self._luk(kat)
        return {**asdict(vare), "felter": felter, "varianter": varianter, "webshop": flueben.som_dict()}

    def _tryk_slet(self, page, vare: KatalogVare) -> tuple[bool, str]:
        """Trykker på Slet én gang og returnerer (slettet, DDD's svar)."""
        self._aabn_katalog(page)
        r, _ = self._aabn_ret(page, vare)
        uventet = []

        def dialog(d):
            if d.type == "confirm" and "slet" in d.message.lower():
                d.accept()
            else:
                uventet.append(d.message)
                d.dismiss()
        page.on("dialog", dialog)
        try:
            self._knap(r, "Slet")
            slut = time.time() + 25
            while time.time() < slut and not uventet:
                for f in page.frames:
                    try:
                        svar = _ord(f.evaluate("() => document.body ? document.body.innerText : ''") or "")
                    except PlaywrightFejl:  # rammen skiftes ud lige nu
                        continue
                    if m := re.search(r"Varen (er nu slettet|kan ikke slettes)[^!]*!*", svar):
                        return m.group(1) == "er nu slettet", m.group(0)
                page.wait_for_timeout(250)
        finally:
            page.remove_listener("dialog", dialog)
        raise RobotFejl(f"{vare.navn}: DDD svarede ikke som ventet på Slet{': ' + uventet[0] if uventet else ''}. "
                        "Se efter i DDD, om varen er der endnu.")

    def slet_varer(self, varer: list[KatalogVare], kopi: Callable[[KatalogVare, dict], None], foer: Callable[[KatalogVare], None],
                   resultat: Callable[[KatalogVare, str, str], None]) -> None:
        """Sletter varerne i DDD én ad gangen. Rækkefølgen er: opslag (lager 0 og ingen datoer), kopi(), foer(), Slet, og søg igen.
        resultat() får 'slettet', 'spaerret' (DDD afviste) eller 'sprunget' (robotten rørte ikke varen).
        Går noget galt, efter at der er trykket på Slet, stopper den helt. Det gør den også efter tre oversprungne fejl i træk."""
        def arbejde(_robot, page):
            i_traek = 0
            for v in varer:
                try:
                    b = self._slaa_op(page, v)
                    if b.lager or any((b.koeb_foerst, b.koeb_sidst, b.salg_foerst, b.salg_sidst)):
                        resultat(v, "sprunget", f"DDD's opslag viser {b.lager} på lager og køb eller salg på varen.")
                        i_traek = 0
                        continue
                    kopi(v, self._kopi(page, v))
                except (RobotFejl, PlaywrightFejl) as e:
                    resultat(v, "sprunget", _kort(e))
                    i_traek += 1
                    if i_traek >= 3:
                        raise RobotFejl(f"Tre varer i træk kunne ikke læses. {_kort(e)}") from e
                    continue
                i_traek = 0
                foer(v)
                slettet, svar = self._tryk_slet(page, v)
                self._aabn_katalog(page)
                raekker, afkortet = self._katalogsoeg(page, v.levnr, v.vgr, v.varenr, v.dessin.split("/")[0])
                findes = any((_ord(r["varenr"]), _ord(r["dessin"])) == (_ord(v.varenr), _ord(v.dessin)) for r in raekker)
                if findes == slettet and not afkortet:
                    raise RobotFejl(f"{v.navn}: DDD svarede '{svar}', men varen {'findes stadig' if findes else 'er væk'}. Robotten stopper.")
                resultat(v, "slettet" if slettet else "spaerret", svar)

        self.session([arbejde], lambda: True, 0)
