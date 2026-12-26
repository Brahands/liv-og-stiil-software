"""Robotten, der taster varemodtagelser ind i DDD-portalen (samme Chrome-profil og login som rapport-robotten).

Sider i DDD (set 21-12-2026):
  Lagersystem -> Varemodtagelse      frame Center, form levform: leverandør, FAKTNR, MODTAGDATE, MASKINVALG, OK
  Efter OK                           frame Left, form katalogform: KATALOG1 lev. varenr., KATALOG2 dessin,
                                     VAREGRUPPENR/VAREGRUPPEVALG, knapperne Søg og Opret
                                     frame Right: søgeresultat (Lev. varenr., Dessin, ..., Kladde, pil)
                                     eller form katalog_opret_form (KATPARAM1-4, KOST1, SALG1, UPARAM1 farve,
                                     UPARAM4 + SORT4 størrelsessortiment, OUTTOWEB1 Botex Randers webshop)
  Pil ud for en vare / efter Opret   frame Center, form VAREMODT_VAR: én række pr. farve/størrelse med
                                     TIL_KLADDE_ANTAL<n>, knapperne OK / Beregn / Tilbage. Øverst VARIANT1
                                     (farve), VARIANT4 (størrelse) og ANTAL (kun ved ny farve): en ny farve +
                                     en størrelse + antal 0 + OK opretter farven i hele sortimentet med EAN.

Robotten trykker aldrig "Ajourfør varemodtagelse". Efter hver vare søges den frem igen, og kolonnen "Kladde"
skal være steget med det antal, der blev tastet. Ellers stopper robotten.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import date
from typing import Callable

from .robot import PROFIL_LAAS, DddRobot, RobotFejl, SideFejl
from .varemodtagelse import Vare, farve_noegle, find_hit, fordel_antal, kr_tekst, parse_liste

log = logging.getLogger(__name__)


@dataclass
class VareResultat:
    vare: Vare
    status: str  # 'ok', 'delvis', 'oprettet', 'fejl'
    besked: str
    mangler: list = None


_KNAPPER = """[...document.querySelectorAll('input[type=button], input[type=submit], input[type=image], button, a, [onclick]')]
    .map(e => [e, (e.tagName == 'INPUT' && e.value || e.innerText || e.alt || e.title
        || (e.querySelector('img') || {}).alt || (e.querySelector('img') || {}).title || '').replace(/\\s+/g, ' ').trim()])
    .filter(([e, t]) => t && e.getClientRects().length)"""
KNAP_JS = f"tekst => (({_KNAPPER}).find(([, t]) => t.toLowerCase() == tekst.toLowerCase()) || [null])[0]"
KNAPPER_JS = f"() => ({_KNAPPER}).map(([, t]) => t.slice(0, 30))"


class VareRobot(DddRobot):
    # ---------- små hjælpere ----------
    def _vent(self, page, navn: str, selector: str, sekunder: float = 25):
        f = self._ramme(page, navn, selector, sekunder)
        if f is None:
            raise SideFejl(f"DDD-siden kom ikke frem (ventede på {selector}). Har DDD ændret siden?")
        return f

    @staticmethod
    def _knap(frame, tekst: str) -> None:
        """Klik på knappen med præcis denne tekst. DDD bruger både <input>, <button>, links og billeder som knapper."""
        slut = time.time() + 5
        while True:
            el = frame.evaluate_handle(KNAP_JS, tekst).as_element()
            if el:
                el.click()
                return
            if time.time() > slut:
                break
            frame.page.wait_for_timeout(500)
        findes = []
        for f in frame.page.frames:
            try:
                findes.append(f"{f.name}: {', '.join(f.evaluate(KNAPPER_JS)[:12])}")
            except Exception:  # noqa: BLE001  rammen skiftes ud lige nu
                pass
        log.warning("Knappen '%s' findes ikke i rammen %s. Knapper: %s", tekst, frame.name, " | ".join(findes))
        raise RobotFejl(f"Knappen '{tekst}' findes ikke på DDD-siden.")

    @staticmethod
    def _udfyld(frame, navn: str, vaerdi: str) -> None:
        el = frame.query_selector(f"[name='{navn}']")
        if el is None:
            raise RobotFejl(f"Feltet {navn} findes ikke på DDD-siden.")
        el.fill(vaerdi)
        el.dispatch_event("change")

    def _start(self, p):
        ctx = self._browser(p)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        self._aabn_portal(page)
        return ctx, page

    # ---------- stamdata ----------
    def _liste_fra_menu(self, page, menu: str) -> list[tuple[int, str]]:
        self._vaelg_menu(page, menu, "Vedligeholdelse")
        page.wait_for_timeout(2500)
        bedst: list[str] = []
        for f in page.frames:
            try:
                for s in f.query_selector_all("select"):
                    tekster = s.evaluate("s => [...s.options].map(o => o.text)")
                    if len(tekster) > len(bedst):
                        bedst = tekster
            except Exception:  # noqa: BLE001
                pass
        return parse_liste(bedst)

    def _gem_side(self, page, navn: str) -> None:
        """Gemmer siden (alle rammer) som HTML i data/ddd-sider, så den kan ses efter, hvis DDD ændrer den."""
        mappe = getattr(self, "sidemappe", None)
        if not mappe:
            return
        from pathlib import Path
        Path(mappe).mkdir(parents=True, exist_ok=True)
        dele = []
        for f in page.frames:
            try:
                dele.append(f"<!-- ramme {f.name or '-'} {f.url} -->\n" + f.content())
            except Exception:  # noqa: BLE001
                pass
        (Path(mappe) / f"{navn}.html").write_text("\n\n".join(dele), encoding="utf-8")

    def _sortiment_stoerrelser(self, page, sortimenter: list[tuple[int, str]]) -> list[tuple]:
        """Kun læsning: står på DDD's Sortimenter-side, vælger hvert sortiment i listen og læser de størrelser,
        siden viser (tekstfelter og celler med korte værdier). Der trykkes aldrig på Gem/OK."""
        self._gem_side(page, "sortimenter")
        fundet = None
        for f in page.frames:
            try:
                for s in f.query_selector_all("select"):
                    if len(s.evaluate("s => [...s.options].map(o => o.text)")) >= len(sortimenter) > 0:
                        fundet = (f, s)
                        break
            except Exception:  # noqa: BLE001
                pass
            if fundet:
                break
        if not fundet:
            return sortimenter
        ud = []
        for i, (nr, navn) in enumerate(sortimenter):
            f, s = fundet
            try:
                s.evaluate("(s, nr) => { const o = [...s.options].find(o => o.text.trim().startsWith(nr + ' -') || o.value.trim() == nr);"
                           " if (o) { s.value = o.value; s.dispatchEvent(new Event('change', {bubbles: true})); } }", str(nr))
                page.wait_for_timeout(1500)
                if i == 0:
                    self._gem_side(page, "sortiment_valgt")
                st = []
                for fr in page.frames:
                    try:
                        st += fr.evaluate("""() => [...document.querySelectorAll('input[type=text], input:not([type])')]
                            .filter(i => i.getClientRects().length && i.value.trim() && i.value.trim().length <= 8)
                            .map(i => [i.name || '', i.value.trim()])""")
                    except Exception:  # noqa: BLE001
                        pass
                # felter med navne som STR1, STOERRELSE3 osv. er sortimentets størrelser
                st = [v for n, v in st if re.match(r"(?i)^(str|st[oø]r|size|var|uparam|sort)\w*\d+$", n)]
                ud.append((nr, navn, list(dict.fromkeys(st))))
                fundet = next(((fr, el) for fr in page.frames for el in fr.query_selector_all("select")
                               if len(el.evaluate("s => [...s.options].map(o => o.text)")) >= len(sortimenter)), fundet)
            except Exception:  # noqa: BLE001
                ud.append((nr, navn, []))
        return ud

    def _maskiner(self, page) -> list[tuple[int, str]]:
        """Maskinerne i Varemodtagelses dropdown 'Maskine som varemodtagelseskladden ønskes behandlet på'."""
        self._vaelg_menu(page, "Varemodtagelse", "Lagersystem")
        f = self._vent(page, "Center", "select[name='MASKINVALG']")
        return [(int(v), t) for v, t in f.evaluate(
            "() => [...document.querySelector(\"select[name='MASKINVALG']\").options].map(o => [o.value.trim(), o.text.trim()])")
            if str(v).isdigit()]

    def hent_stamdata(self) -> dict:
        """Leverandører, varegrupper og sortimenter fra DDD's vedligeholdelseslister ('12 - By Brorson')."""
        from playwright.sync_api import sync_playwright

        with PROFIL_LAAS, sync_playwright() as p:
            ctx, page = self._start(p)
            try:
                ud = {"leverandoerer": self._liste_fra_menu(page, "Leverandører"),
                      "varegrupper": self._liste_fra_menu(page, "Varegrupper"),
                      "sortimenter": self._liste_fra_menu(page, "Sortimenter"),
                      "maskiner": self._maskiner(page)}
                try:  # størrelserne i hvert sortiment; må aldrig vælte resten af hentningen
                    ud["sortimenter"] = self._sortiment_stoerrelser(page, ud["sortimenter"])
                except Exception:  # noqa: BLE001
                    log.exception("Sortimenternes størrelser kunne ikke læses")
            finally:
                ctx.close()
        if not ud["leverandoerer"]:
            raise RobotFejl("Kunne ikke læse leverandørlisten i DDD. Har DDD ændret siden?")
        return ud

    # ---------- varemodtagelse ----------
    def _aabn_modtagelse(self, page, levnr: int, fakturanr: str, dato: date, maskine: str) -> None:
        self._vaelg_menu(page, "Varemodtagelse", "Lagersystem")
        f = self._vent(page, "Center", "input[name='FAKTNR']")
        sel = f.query_selector("form[name='levform'] select:not([name='MASKINVALG'])")
        if sel is None:
            raise RobotFejl("Leverandørlisten på Varemodtagelse findes ikke.")
        if not sel.evaluate("(s, v) => [...s.options].some(o => o.value.trim() == v)", str(levnr)):
            raise RobotFejl(f"Leverandør nr. {levnr} findes ikke i DDD's varemodtagelse.")
        valgt = sel.evaluate("(s, v) => { const o = [...s.options].find(o => o.value.trim() == v); "
                             "s.value = o.value; s.dispatchEvent(new Event('change', {bubbles: true})); return o.value }",
                             str(levnr))
        lev_felt = f.query_selector("input[name='LEVNR']")
        if lev_felt and lev_felt.input_value().strip() != str(levnr):
            lev_felt.fill(valgt.strip())
        self._udfyld(f, "FAKTNR", fakturanr)
        self._udfyld(f, "MODTAGDATE", dato.strftime("%d/%m/%Y"))
        if maskine:
            m = f.query_selector("select[name='MASKINVALG']")
            if m and not m.evaluate("(s, t) => { const o = [...s.options].find(o => o.text.trim().toLowerCase() == t);"
                                    " if (o) s.value = o.value; return !!o }", maskine.strip().lower()):
                raise RobotFejl(f"Maskinen '{maskine}' findes ikke i DDD (DDD_KLADDE_MASKINE).")
        self._knap(f, "OK")
        self._vent(page, "Left", "input[name='KATALOG1']")

    def _soeg(self, page, vare: Vare) -> list[dict]:
        f = self._vent(page, "Left", "input[name='KATALOG1']")
        for navn in ("KATALOG1", "KATALOG2", "KATALOG3", "KATALOG4"):
            self._udfyld(f, navn, "")
        self._udfyld(f, "VAREGRUPPENR", "0")
        f.evaluate("() => { const s = document.querySelector(\"select[name='VAREGRUPPEVALG']\"); if (s) s.value = '0' }")
        if vare.levvarenr:
            self._udfyld(f, "KATALOG1", vare.levvarenr)
        else:
            self._udfyld(f, "KATALOG2", vare.dessin)
        self._knap(f, "Søg")
        page.wait_for_timeout(2500)
        r = self._ramme(page, "Right", "table", 15)
        if r is None:
            return []
        return r.evaluate("""() => {
            const ud = [];
            for (const tr of document.querySelectorAll('tr')) {
                const td = [...tr.querySelectorAll('td')];
                if (td.length < 7 || !tr.querySelector('img, a, input[type=image]')) continue;
                const t = td.map(x => x.textContent.trim());
                ud.push({levvarenr: t[0], dessin: t[1], kladde: parseInt(t[td.length - 3]) || 0, raekke: ud.length});
            }
            return ud }""")

    def _aabn_hit(self, page, raekke: int) -> None:
        r = self._ramme(page, "Right", "table", 10)
        el = r.evaluate_handle("""i => { let n = 0;
            for (const tr of document.querySelectorAll('tr')) {
                const td = tr.querySelectorAll('td'); const k = tr.querySelector('img, a, input[type=image]');
                if (td.length < 7 || !k) continue; if (n++ == i) return td[td.length - 1].querySelector('img, a, input') || k; }
            return null }""", raekke)
        if not el or el.as_element() is None:
            raise RobotFejl("Kunne ikke åbne varen i søgeresultatet.")
        el.as_element().click()
        self._vent(page, "Center", "input[name='VARIANT1']")

    @staticmethod
    def _varianter(f) -> list[dict]:
        return f.evaluate("""() => [...document.querySelectorAll("input[name^='TIL_KLADDE_ANTAL']")]
            .filter(i => i.type != 'hidden').map(i => {
            const tr = i.closest('tr'); const t = [...tr.querySelectorAll('td')].filter(td => !td.querySelector('input'))
                .map(td => td.textContent.trim()).filter(Boolean);
            return {navn: i.name, farve: t[0] || '', stoerrelse: t[1] || ''} })""")

    def _ny_farve(self, page, farve: str, stoerrelse: str) -> None:
        """Ny farve på varen (set 21-12-2026): skriv farven og en størrelse fra sortimentet i boksen øverst,
        antal 0 og OK. DDD opretter så farven i alle sortimentets størrelser, med EAN, uden at røre kladden."""
        f = self._vent(page, "Center", "input[name='VARIANT1']")
        self._udfyld(f, "VARIANT1", farve)
        if stoerrelse and f.query_selector("input[name='VARIANT4']"):
            self._udfyld(f, "VARIANT4", stoerrelse)
        page.wait_for_timeout(500)
        if f.query_selector("input[name='ANTAL']"):
            self._udfyld(f, "ANTAL", "0")
        self._knap(f, "OK")
        page.wait_for_timeout(2500)
        g = self._vent(page, "Center", "input[name='VARIANT1']")
        if not any(farve_noegle(r["farve"]) == farve_noegle(farve) for r in self._varianter(g)):
            raise RobotFejl(f"Farven {farve} blev ikke oprettet i DDD.")

    def _tast_antal(self, page, vare: Vare) -> list:
        f = self._vent(page, "Center", "input[name='VARIANT1']")
        raekker = self._varianter(f)
        kendte = {farve_noegle(r["farve"]) for r in raekker}
        for farve in vare.farver:
            if farve_noegle(farve) not in kendte:
                st = next((v.stoerrelse for v in vare.varianter if v.farve == farve and v.stoerrelse), "")
                self._ny_farve(page, farve, st)
                kendte.add(farve_noegle(farve))
        f = self._vent(page, "Center", "input[name='VARIANT1']")
        raekker = self._varianter(f)
        fundet, mangler = fordel_antal(raekker, vare.varianter)
        for i, antal in fundet.items():
            self._udfyld(f, raekker[i]["navn"], str(antal))
        if fundet:
            self._knap(f, "OK")
            page.wait_for_timeout(2500)
        if self._ramme(page, "Left", "input[name='KATALOG1']", 5) is None:
            g = self._ramme(page, "Center", "input[name='VARIANT1']", 3)
            if g is not None:
                self._knap(g, "Tilbage")
        self._vent(page, "Left", "input[name='KATALOG1']")
        return mangler

    def _opret(self, page, vare: Vare) -> None:
        if not vare.varegruppe:
            raise RobotFejl(f"{vare.dessin or vare.levvarenr}: vælg en varegruppe, før varen kan oprettes.")
        f = self._vent(page, "Left", "input[name='VAREGRUPPENR']")
        self._udfyld(f, "VAREGRUPPENR", str(vare.varegruppe))
        f.evaluate("v => { const s = document.querySelector(\"select[name='VAREGRUPPEVALG']\"); if (s) s.value = v }",
                   str(vare.varegruppe))
        self._knap(f, "Opret")
        r = self._vent(page, "Right", "input[name='KATPARAM1']")
        self._udfyld(r, "KATPARAM1", vare.levvarenr)
        self._udfyld(r, "KATPARAM2", vare.dessin)
        self._udfyld(r, "KATPARAM4", "ja")
        self._udfyld(r, "KOST1", kr_tekst(vare.kost_oere))
        self._udfyld(r, "SALG1", kr_tekst(vare.salg_oere))
        med_farve = bool(vare.farver)
        med_str = bool(vare.sortiment)
        if not med_farve and not med_str:
            r.check("input[name='UDENVARIANTER']")
        if med_farve:
            r.check("input[name='UPARAM1']")  # farve som fri tekst, intet farvesortiment
        if med_str:
            r.check("input[name='UPARAM4']")
            r.select_option("select[name='SORT4']", str(vare.sortiment))
        # Brian: nye varer skal altid have flueben i "deltager i Botex Randers webshop". Stop hellere end at oprette uden.
        web = r.query_selector("input[name='OUTTOWEB1']")
        if web is None:
            raise RobotFejl(f"{vare.dessin}: fandt ikke fluebenet 'Botex Randers webshop' på opret-siden. Varen er ikke oprettet.")
        if not web.is_checked():
            web.check()
        if not web.is_checked():
            raise RobotFejl(f"{vare.dessin}: kunne ikke sætte fluebenet 'Botex Randers webshop'. Varen er ikke oprettet.")
        if med_str and r.eval_on_selector("select[name='SORT4']", "s => s.value") != str(vare.sortiment):
            raise RobotFejl(f"{vare.dessin}: sortimentet hører ikke til varegruppen i DDD. Vælg et andet.")
        self._knap(r, "Opret")
        # DDD går direkte til variantsiden for den nye vare (uden varianter endnu)
        self._vent(page, "Center", "input[name='VARIANT1']")

    def modtag(self, levnr: int, fakturanr: str, dato: date, varer: list[Vare], maskine: str = "",
               fremdrift: Callable[[VareResultat], None] | None = None) -> list[VareResultat]:
        """1) Nye varer oprettes med farver (uden antal). 2) Har de leverandørens EAN, skrives de ind i
        Vedligeholdelse -> Katalogvarer, mens lageret er 0. 3) Antal skrives i kladden for alle varer."""
        from playwright.sync_api import sync_playwright

        ud: list[VareResultat] = []
        nye: list[Vare] = []

        def meld(res: VareResultat):
            ud.append(res)
            if fremdrift:
                fremdrift(res)

        with PROFIL_LAAS, sync_playwright() as p:
            ctx, page = self._start(p)
            try:
                self._aabn_modtagelse(page, levnr, fakturanr, dato, maskine)
                try:
                    for vare in varer:
                        if self._opret_hvis_ny(page, vare):
                            nye.append(vare)
                    med_ean = [v for v in nye if any(x.ean for x in v.varianter)]
                    if med_ean:
                        for vare in med_ean:
                            self._saet_ean(page, levnr, vare)
                        self._aabn_modtagelse(page, levnr, fakturanr, dato, maskine)
                except RobotFejl as e:
                    meld(VareResultat(varer[0] if not nye else nye[-1], "fejl", str(e)))
                    return ud
                for vare in varer:
                    try:
                        res = self._en_vare(page, vare, ny=vare in nye)
                    except RobotFejl as e:
                        meld(VareResultat(vare, "fejl", str(e)))
                        break  # siden står et ukendt sted: stop, resten tastes ikke
                    meld(res)
            finally:
                ctx.close()
        return ud

    def _opret_hvis_ny(self, page, vare: Vare) -> bool:
        hits = self._soeg(page, vare)
        if find_hit(hits, vare.levvarenr, vare.dessin) is not None:
            return False
        if not vare.opret:
            raise RobotFejl(f"{vare.dessin or vare.levvarenr}: varen findes ikke i DDD, og 'Opret som nyt produkt' er "
                            "ikke afkrydset. Sæt fluebenet, eller fjern varen fra kladden.")
        self._opret(page, vare)  # står bagefter på den nye vares variantside
        for farve in vare.farver:
            st = next((v.stoerrelse for v in vare.varianter if v.farve == farve and v.stoerrelse), "")
            self._ny_farve(page, farve, st)
        f = self._vent(page, "Center", "input[name='VARIANT1']")
        lager = f.evaluate("""() => [...document.querySelectorAll("input[name^='TIL_KLADDE_ANTAL']")]
            .filter(i => i.type != 'hidden').map(i => [...i.closest('tr').querySelectorAll('td')]
            .map(td => td.textContent.trim()))""")
        vare.lager_nul = all(len(r) > 5 and r[5] in ("0", "") for r in lager)  # kolonnen "Lager antal"
        self._knap(f, "Tilbage")
        self._vent(page, "Left", "input[name='KATALOG1']")
        return True

    # ---------- EAN (kun nye varer, kun lager 0, kun DDD's egne 2999-numre overskrives) ----------
    def _saet_ean(self, page, levnr: int, vare: Vare) -> None:
        """Vedligeholdelse -> Katalogvarer -> leverandør + lev. varenr. -> Var. -> EAN pr. variant -> OK.
        Brian 21-12-2026: et EAN må kun rettes, når lageret er 0. Robotten gør det kun på varer, den selv
        har oprettet i samme kørsel, og kun hvor DDD har sat sit eget 2999-nummer."""
        if not getattr(vare, "lager_nul", False):
            raise RobotFejl(f"{vare.dessin}: lageret er ikke 0, så EAN rettes ikke.")
        self._vaelg_menu(page, "Katalogvarer", "Vedligeholdelse")
        f = self._vent(page, "Left", "input[name='EANCODE']")
        self._udfyld(f, "LEVNR", str(levnr))
        f.evaluate("v => { const s = document.querySelector(\"select[name='LEVVALG']\"); if (s) { "
                   "const o = [...s.options].find(o => o.value.trim() == v); if (o) s.value = o.value } }", str(levnr))
        for navn in ("KATALOG1", "KATALOG2", "KATALOG3", "KATALOG4", "EANCODE"):
            self._udfyld(f, navn, "")
        self._udfyld(f, "KATALOG1" if vare.levvarenr else "KATALOG2", vare.levvarenr or vare.dessin)
        self._knap(f, "Søg")
        page.wait_for_timeout(2500)
        r = self._ramme(page, "Right", "table", 15)
        if r is None:
            raise RobotFejl(f"{vare.dessin}: varen blev ikke fundet under Katalogvarer.")
        klik = r.evaluate_handle("""([lv, ds]) => {
            for (const tr of document.querySelectorAll('tr')) {
                const td = [...tr.querySelectorAll('td')]; if (td.length < 5) continue;
                const t = td.map(x => x.textContent.trim().toLowerCase());
                if ((lv && t[0] == lv) || (!lv && t[1] == ds)) return td[td.length - 1].querySelector('img, a, input');
            } return null }""", [vare.levvarenr.lower(), vare.dessin.lower()])
        if not klik or klik.as_element() is None:
            raise RobotFejl(f"{vare.dessin}: varen blev ikke fundet under Katalogvarer.")
        klik.as_element().click()
        v = self._find_ramme_med(page, "input[name^='EANNO_']")
        raekker = self._ean_raekker(v)
        aendret = 0
        for x in vare.varianter:
            if not x.ean:
                continue
            r_ = next((r for r in raekker if farve_noegle(r["farve"]) == farve_noegle(x.farve)
                       and r["stoerrelse"].upper() == x.stoerrelse.strip().upper()), None)
            if r_ is None or r_["ean"] == x.ean:
                continue
            if not r_["ean"].startswith("2999"):
                raise RobotFejl(f"{vare.dessin} {x.farve} {x.stoerrelse}: har allerede EAN {r_['ean']}; rettes ikke.")
            self._udfyld(v, r_["navn"], x.ean)
            aendret += 1
        if aendret:
            self._knap(v, "OK")
            page.wait_for_timeout(2500)
        log.info("DDD: %s EAN sat på %s", aendret, vare.dessin)

    @staticmethod
    def _find_ramme_med(page, selector: str, sekunder: float = 20):
        import time
        slut = time.time() + sekunder
        while time.time() < slut:
            for f in page.frames:
                try:
                    if f.query_selector(selector):
                        return f
                except Exception:  # noqa: BLE001
                    pass
            page.wait_for_timeout(500)
        raise RobotFejl("DDD's variantside under Katalogvarer kom ikke frem. Har DDD ændret siden?")

    @staticmethod
    def _ean_raekker(f) -> list[dict]:
        """Rækkerne på Katalogvarer -> Var.: farve, størrelse og EAN-feltet (EANNO_<n>)."""
        return f.evaluate("""() => [...document.querySelectorAll("input[name^='EANNO_']")].map(i => {
            const td = [...i.closest('tr').querySelectorAll('td')];
            const tekst = td.filter(x => !x.querySelector('input')).map(x => x.textContent.trim()).filter(Boolean);
            return {navn: i.name, ean: i.value.trim(), farve: tekst[0] || '', stoerrelse: tekst[1] || ''} })""")

    def _en_vare(self, page, vare: Vare, ny: bool = False) -> VareResultat:
        hits = self._soeg(page, vare)
        i = find_hit(hits, vare.levvarenr, vare.dessin)
        oprettet = ny
        if i is None:
            raise RobotFejl(f"{vare.dessin or vare.levvarenr}: varen findes ikke i DDD (oprettelsen fejlede?).")
        foer = hits[i]["kladde"]
        self._aabn_hit(page, hits[i]["raekke"])
        mangler = self._tast_antal(page, vare)
        forventet = foer + vare.stk - sum(v.antal for v in mangler)
        efter = self._soeg(page, vare)
        j = find_hit(efter, vare.levvarenr, vare.dessin)
        if j is None or efter[j]["kladde"] != forventet:
            raise RobotFejl(f"{vare.dessin or vare.levvarenr}: DDD's kladde viser "
                            f"{efter[j]['kladde'] if j is not None else '?'} stk., forventet {forventet}. Robotten stopper.")
        tekst = f"{vare.stk - sum(v.antal for v in mangler)} stk. i kladden"
        if mangler:
            tekst += "; findes ikke i DDD: " + ", ".join(f"{v.farve} {v.stoerrelse}".strip() for v in mangler)
        return VareResultat(vare, "delvis" if mangler else ("oprettet" if oprettet else "ok"), tekst, mangler)
