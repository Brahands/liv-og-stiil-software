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

Robotten trykker aldrig på "Slet" og aldrig på OK i "Ret Katalogvare". Den bruger heller ikke "Alle":
hvert flueben sættes for sig, så varen kan føres præcis tilbage til det, den var.
"""
from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field
from typing import Callable

from .robot import RobotFejl
from .vare_robot import VareRobot

log = logging.getLogger(__name__)

MAKS_HITS = 15  # DDD viser højst 15 varer pr. søgning


@dataclass(frozen=True)
class KatalogVare:
    levnr: int
    vgr: int
    varenr: str
    dessin: str  # som på varelisten: dessin, og "/kampagne", hvis varen har en

    @property
    def navn(self) -> str:
        return f"{self.varenr} {self.dessin}".strip()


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


class WebshopRobot(VareRobot):
    # ---------- søgning ----------
    def _aabn_katalog(self, page):
        self._vaelg_menu(page, "Katalogvarer", "Vedligeholdelse")
        return self._vent(page, "Left", "input[name='EANCODE']")

    def _katalogsoeg(self, page, levnr: int, vgr: int, varenr: str = "", dessin: str = "") -> tuple[list[dict], bool]:
        """Returnerer (rækker, afkortet). Venter på, at DDD har skiftet resultatet ud, så et gammelt ikke læses."""
        f = self._vent(page, "Left", "input[name='EANCODE']")
        if not f.evaluate("""([lev, vgr]) => {
                const saet = (navn, v) => { const s = document.querySelector(`select[name="${navn}"]`);
                    const o = s && [...s.options].find(o => o.value.trim() == v); if (o) s.value = o.value; return !!o };
                return saet('LEVVALG', lev) && (vgr == '0' || saet('VAREGRUPPEVALG', vgr)) }""", [str(levnr), str(vgr)]):
            raise RobotFejl(f"Leverandør {levnr} eller varegruppe {vgr} findes ikke under Katalogvarer i DDD.")
        self._udfyld(f, "LEVNR", str(levnr))
        self._udfyld(f, "VAREGRUPPENR", str(vgr))
        for navn, v in (("KATALOG1", varenr), ("KATALOG2", dessin), ("KATALOG3", ""), ("KATALOG4", ""), ("EANCODE", "")):
            self._udfyld(f, navn, v)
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
            raise RobotFejl("DDD svarede ikke på søgningen under Katalogvarer.")
        page.wait_for_timeout(200)
        raekker = r.evaluate("""() => [...document.querySelectorAll('tr')]
            .filter(tr => tr.cells.length >= 6 && tr.cells[4].querySelector('a, img, input'))
            .map((tr, i) => ({varenr: tr.cells[0].textContent.trim(), raekke: i,
                              dessin: [tr.cells[1], tr.cells[2]].map(c => c.textContent.trim()).filter(Boolean).join('/'),
                              har_varianter: !!tr.cells[5].querySelector('a, img, input')}))""")
        afkortet = len(raekker) >= MAKS_HITS
        for ramme in page.frames:
            try:
                if "Mere end" in (ramme.evaluate("() => document.body ? document.body.innerText : ''") or ""):
                    afkortet = True
            except Exception:  # noqa: BLE001
                pass
        return raekker, afkortet

    # ---------- vinduerne ----------
    def _aabn_ret(self, page, vare: KatalogVare):
        """Finder netop denne vare og åbner "Ret Katalogvare". Stopper, hvis der er to ens.
        Returnerer (rammen, om varen har varianter)."""
        def ord_(t):
            return " ".join(t.split())
        ens, afkortet = [], False
        for soeg in ({"varenr": vare.varenr}, {"varenr": vare.varenr, "dessin": vare.dessin.split("/")[0]}):
            raekker, afkortet = self._katalogsoeg(page, vare.levnr, vare.vgr, **soeg)
            ens = [r for r in raekker if (ord_(r["varenr"]), ord_(r["dessin"])) == (ord_(vare.varenr), ord_(vare.dessin))]
            if not afkortet:
                break
        if afkortet:
            raise RobotFejl(f"{vare.navn}: DDD viser ikke alle varer i søgningen, så robotten kan ikke være sikker på varen.")
        if len(ens) != 1:
            raise RobotFejl(f"{vare.navn}: DDD viser {len(ens)} varer med det navn og varenr. Robotten rører den ikke.")
        r = self._ramme(page, "Right", "table", 10)
        pil = r.evaluate_handle("""i => [...document.querySelectorAll('tr')]
            .filter(tr => tr.cells.length >= 6 && tr.cells[4].querySelector('a, img, input'))[i]
            .cells[4].querySelector('a, input, img')""", ens[0]["raekke"]).as_element()
        pil.click()
        r = self._vent(page, "Right", "input[name='KATPARAM1']")
        nr, dessin, kampagne = (r.input_value(f"input[name='{n}']") or "" for n in ("KATPARAM1", "KATPARAM2", "KATPARAM3"))
        paa_siden = (ord_(nr), "/".join(x for x in (ord_(dessin), ord_(kampagne)) if x))
        if paa_siden != (ord_(vare.varenr), ord_(vare.dessin)):
            raise RobotFejl(f"{vare.navn}: DDD åbnede en anden vare ({' '.join(paa_siden)}). Robotten stopper.")
        return r, ens[0]["har_varianter"]

    def _vindue(self, fra, ramme, knap: str, tekst: str):
        """Trykker på en knap, der åbner et nyt vindue, og venter på, at teksten står i det."""
        with fra.expect_popup(timeout=20_000) as p:
            self._knap(ramme, knap)
        vindue = p.value
        slut = time.time() + 20
        while time.time() < slut:
            for f in vindue.frames:
                try:
                    if tekst in (f.evaluate("() => document.body ? document.body.innerText : ''") or ""):
                        return vindue, f
                except Exception:  # noqa: BLE001
                    pass
            vindue.wait_for_timeout(250)
        raise RobotFejl(f"DDD's vindue '{knap}' kom ikke frem. Har DDD ændret siden?")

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
        """Rækkerne farve, størrelse, flueben. Rækken "Alle" har ikke tre celler med farve først og tages ikke med."""
        h = f.evaluate_handle("""() => [...document.querySelectorAll('tr')].filter(tr => tr.cells.length == 3
            && tr.cells[2].querySelectorAll('input[type=checkbox]').length == 1
            && !/^alle:?$/i.test(tr.cells[0].textContent.trim()) && !/^alle:?$/i.test(tr.cells[1].textContent.trim()))""")
        ud = []
        for i in range(h.evaluate("a => a.length")):
            celler = h.evaluate("(a, i) => [a[i].cells[0].textContent.trim(), a[i].cells[1].textContent.trim()]", i)
            boks = h.evaluate_handle("(a, i) => a[i].cells[2].querySelector('input[type=checkbox]')", i).as_element()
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
                ud.varianter = [[a, b, boks.is_checked()] for a, b, boks in self._variantbokse(g)]
                if not ud.varianter:
                    raise RobotFejl(f"{vare.navn}: varianterne kunne ikke læses i DDD's webshop-vindue.")
            return ud
        finally:
            self._luk(var, kat)

    def _gem_vindue(self, vindue, ramme) -> None:
        self._knap(ramme, "OK")
        slut = time.time() + 5
        while time.time() < slut and not vindue.is_closed():
            try:
                vindue.wait_for_timeout(250)
            except Exception:  # noqa: BLE001  vinduet lukkede sig selv
                break

    def _skriv(self, page, vare: KatalogVare, maal: Flueben) -> None:
        """Sætter fluebenene, som de står i maal. Varianterne først, derefter katalogvaren."""
        if maal.varianter:
            r, _ = self._aabn_ret(page, vare)
            kat = var = None
            try:
                kat, f = self._vindue(page, r, "Webshop", "Overfør til Webshop")
                var, g = self._vindue(kat, f, "Varianter", "Til webshop")
                bokse = self._variantbokse(g)
                if [[a, b] for a, b, _ in bokse] != [v[:2] for v in maal.varianter]:
                    raise RobotFejl(f"{vare.navn}: varianterne i DDD passer ikke med kopien. Intet er ændret på varen.")
                aendret = False
                for (_, _, boks), (_, _, til) in zip(bokse, maal.varianter):
                    if boks.is_checked() != til:
                        boks.set_checked(til)
                        aendret = True
                if [b.is_checked() for _, _, b in bokse] != [v[2] for v in maal.varianter]:
                    raise RobotFejl(f"{vare.navn}: DDD ændrede selv på fluebenene. Intet er gemt på varianterne.")
                if aendret:
                    self._gem_vindue(var, g)
            finally:
                self._luk(var, kat)
        r, _ = self._aabn_ret(page, vare)
        kat = None
        try:
            kat, f = self._vindue(page, r, "Webshop", "Overfør til Webshop")
            boks = self._boks(f, "Overfør til Webshop")
            if boks.is_checked() != maal.kat:
                boks.set_checked(maal.kat)
                self._gem_vindue(kat, f)
        finally:
            self._luk(kat)

    # ---------- det, tjenesten bruger ----------
    def laes_flueben(self, varer: list[KatalogVare], modtag: Callable[[KatalogVare, Flueben], None],
                     fejl: Callable[[KatalogVare, str], None] | None = None) -> None:
        """Læser fluebenene på varerne og ændrer intet. Med fejl() fortsætter den efter en vare, der ikke kan læses."""
        def arbejde(_robot, page):
            self._aabn_katalog(page)
            for v in varer:
                try:
                    f = self._laes(page, v)
                except RobotFejl as e:
                    if fejl is None:
                        raise
                    fejl(v, str(e))
                    continue
                modtag(v, f)

        self.session([arbejde], lambda: True, 0)

    def saet_flueben(self, opgaver: list[tuple[KatalogVare, Flueben | None, Flueben]],
                     foer: Callable[[KatalogVare], None], efter: Callable[[KatalogVare], None]) -> None:
        """For hver (vare, forventet nu, mål): læs, sammenlign med forventet, skriv, læs igen, sammenlign med mål.
        Stopper ved den første afvigelse. forventet=None: varen må stå, som den vil (bruges kun til at føre en
        afbrudt vare tilbage). foer() kaldes, lige før varen ændres."""
        def arbejde(_robot, page):
            self._aabn_katalog(page)
            for vare, forventet, maal in opgaver:
                nu = self._laes(page, vare)
                if nu != maal:
                    if forventet is not None and nu != forventet:
                        raise RobotFejl(f"{vare.navn}: fluebenene i DDD er ændret, siden kopien blev gemt. "
                                        f"Robotten stopper og har ikke rørt varen.")
                    foer(vare)
                    self._skriv(page, vare, maal)
                    if self._laes(page, vare) != maal:
                        raise RobotFejl(f"{vare.navn}: DDD gemte ikke fluebenene som ventet. Robotten er stoppet.")
                efter(vare)

        self.session([arbejde], lambda: True, 0)
