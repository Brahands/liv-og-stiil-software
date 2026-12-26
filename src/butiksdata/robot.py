"""Robot, der bestiller rapporter i DDD Retails backoffice (https://dddbackoffice.com) i Google Chrome.

Sådan virker DDD: En rapport bestilles i portalen. DDD's lokale program SaClient (C:\\SaClient) henter
den og lægger PDF'en i C:\\SaClient\\download. Robotten bestiller derfor kun rapporten og holder siden
åben, til filen er kommet. Selve filen læses af Butiksdata.scan_saclient().

Robotten bruger sin egen Chrome-profil (data/ddd-chrome). Brian logger selv ind én gang med
ddd_opsaet.bat og vælger, at maskinen skal huskes. Robotten kender aldrig adgangskoden.
Hvis portalen beder om login igen, stopper robotten og appen viser en advarsel.

Kør fra kommandolinjen:
  python -m src.butiksdata.robot opsaet     åbner Chrome, så du kan logge ind
  python -m src.butiksdata.robot test       bestiller gårsdagens finansrapport og viser det på skærmen
"""
from __future__ import annotations

import logging
import re
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

STANDARD_URL = "https://dddbackoffice.com"
GENVEJE = {"no5": "https://no5.dddbackoffice.com", "se": "https://se.dddbackoffice.com", "dk": "https://dk.dddbackoffice.com", "standard": STANDARD_URL}
PORTAL = STANDARD_URL + "/main_home.htm"
LOGIN = STANDARD_URL + "/"  # main_home.htm er blank, hvis man ikke er logget ind


def url_kilde(ind):
    """Den DDD-adresse, alle robotter bruger: den, ddd_test.bat sidst har testet og skiftet til
    (butiksdata.db), ellers DDD_URL i .env, ellers dddbackoffice.com. Læses ved hver session."""
    from .lager import Butiksdata
    bd = Butiksdata(ind.data_dir, None, None)
    return lambda: bd.indstilling("ddd_url") or ind.ddd_url


def normaliser_url(url: str) -> str:
    """'no5' -> 'https://no5.dddbackoffice.com'. Kun adresser under dddbackoffice.com godtages."""
    url = (url or "").strip().rstrip("/")
    url = GENVEJE.get(url.lower(), url)
    if not url.startswith("http"):
        url = "https://" + url
    skema, rest = url.split("://", 1)
    vaert = rest.split("/", 1)[0].lower()
    if vaert.split(":")[0] in ("127.0.0.1", "localhost"):
        return f"{skema}://{vaert}"  # kun i test
    if vaert != "dddbackoffice.com" and not vaert.endswith(".dddbackoffice.com"):
        raise ValueError(f"{url} er ikke en DDD-adresse.")
    return f"https://{vaert}"

# Robottens Chrome-profil kan kun være åben én gang: rapporter og varemodtagelse venter på hinanden.
PROFIL_LAAS = threading.Lock()


class RobotFejl(RuntimeError):
    pass


class SideFejl(RobotFejl):
    """En side, et vindue eller en menu i DDD kom ikke frem i tide. Det sker enkelte gange og går som regel over af sig selv."""


class LoginKraevet(RobotFejl):
    pass


class LoginAfvist(LoginKraevet):
    """DDD tog ikke imod brugerloginet, typisk fordi DDD er åben et andet sted. Går ofte over af sig selv."""


class DddRobot:
    def __init__(self, profil: Path, butik_id: str = "125001", synlig: bool = False,
                 bruger: str = "", kode: str = "", tilladt: bool = True, url=STANDARD_URL,
                 laas: threading.Lock | None = None):
        self.profil = profil
        self._url = url         # DDD-adressen, eller en funktion, der giver den (så den kan skiftes, mens appen kører)
        self.tilladt = tilladt  # False i testmiljøet: DDD har ingen test, og DDD-brugeren låses ved to samtidige logins
        self.laas = laas or PROFIL_LAAS  # robotten til dagens tal har sin egen profil og dermed sin egen lås
        self.butik_id = butik_id
        self.synlig = synlig
        self.bruger = bruger    # DDD-bruger til brugerlogin (DDD_BRUGER i .env)
        self.kode = kode        # DDD_KODE i .env; Brian skriver den selv, den vises og logges aldrig
        self.logget_af = True
        self.logget_ind = False  # om login lykkedes i den seneste session

    @property
    def url(self) -> str:
        return normaliser_url(self._url() if callable(self._url) else self._url)

    @url.setter
    def url(self, vaerdi) -> None:
        self._url = vaerdi

    @property
    def login(self) -> str:
        return self.url + "/"

    @property
    def portal(self) -> str:
        return self.url + "/main_home.htm"

    # ---------- browser ----------
    def _browser(self, p):
        if not self.tilladt:
            raise RobotFejl("Dette er testmiljøet. Robotten arbejder ikke i DDD herfra, fordi DDD ikke har noget "
                            "testmiljø, og fordi DDD-brugeren låses, hvis to robotter logger ind samtidig. "
                            "Sæt DDD_I_TEST=1 i testens .env, hvis du med vilje vil prøve mod DDD.")
        self.profil.mkdir(parents=True, exist_ok=True)
        try:
            return p.chromium.launch_persistent_context(
                str(self.profil), channel="chrome", headless=not self.synlig, chromium_sandbox=True,
                viewport={"width": 1400, "height": 900}, locale="da-DK")
        except Exception as e:  # noqa: BLE001
            raise RobotFejl(f"Kunne ikke starte Google Chrome: {e}") from e

    @staticmethod
    def _ramme(page, navn: str, vent_paa: str | None = None, sekunder: float = 20):
        """Find en frame på navn (DDD-portalen er bygget af frames), evt. først når et element findes i den."""
        slut = time.time() + sekunder
        while time.time() < slut:
            for f in page.frames:
                if f.name == navn:
                    try:
                        if not vent_paa or f.query_selector(vent_paa):
                            return f
                    except Exception:  # noqa: BLE001  frame genindlæses
                        pass
            page.wait_for_timeout(500)
        return None

    @staticmethod
    def _er_logget_ind(menu) -> bool:
        return menu.locator("a", has_text="Finansrapport").count() > 0

    def _brugerlogin(self, page, menu) -> None:
        """DDD's brugerlogin (vælg bruger + password) i menu-rammen. Kun med DDD_BRUGER og DDD_KODE i .env."""
        if not (self.bruger and self.kode):
            raise LoginKraevet("DDD beder om brugerlogin. Skriv DDD_BRUGER og DDD_KODE i .env på MSI'en "
                               "(se README) og genstart appen.")
        navne = [o.strip() for o in menu.locator('select[name="USER"] option').all_text_contents()]
        if self.bruger not in navne:
            raise LoginKraevet(f"DDD-brugeren '{self.bruger}' findes ikke i DDD's brugerliste. Ret DDD_BRUGER i .env.")
        menu.select_option('select[name="USER"]', label=self.bruger)
        menu.fill('input[name="PASSW"]', self.kode)
        if menu.locator("#licenscheck").count() and not menu.is_checked("#licenscheck"):
            menu.check("#licenscheck")
        menu.click("#submitbutton")
        slut = time.time() + 30
        while time.time() < slut:
            page.wait_for_timeout(1000)
            m = self._ramme(page, "Menubar", "a", sekunder=5)
            if m is not None and self._er_logget_ind(m):
                log.info("DDD: brugerlogin som %s", self.bruger)
                return
        raise LoginAfvist("DDD afviste brugerloginet. Det sker, når DDD er åben i en anden browser på MSI'en.")

    def _aabn_portal(self, page) -> None:
        """Åbner DDD via forsiden, som husker maskinen (master-login). Kommer DDD's brugerlogin, logger
        robotten ind med DDD_BRUGER/DDD_KODE. Beder DDD om master-login, stopper robotten."""
        page.goto(self.login, wait_until="load", timeout=60_000)
        menu = self._ramme(page, "Menubar", "a", sekunder=25)
        if menu is None:
            page.goto(self.portal, wait_until="load", timeout=60_000)
            menu = self._ramme(page, "Menubar", "a", sekunder=15)
        if menu is None or any("LOGON" in f.url.upper() for f in page.frames):
            raise LoginKraevet("DDD-portalen beder om master-login. Kør ddd_opsaet.bat på MSI'en og log ind igen.")
        if self._er_logget_ind(menu):
            return
        if menu.locator('input[name="PASSW"]').count():
            self._brugerlogin(page, menu)
            return
        raise RobotFejl("DDD's menu kom frem uden menupunkter. Har DDD ændret siden?")

    def _log_af(self, page) -> bool:
        """Log af i DDD med knappen "Logout". Ellers hænger brugeren i DDD i op til 15 minutter,
        og ingen kan logge ind med den imens. Returnerer True, hvis der blev logget af."""
        for forsoeg in range(2):
            try:
                for f in page.frames:
                    ud = self._foerste_synlige(f.get_by_text("Logout", exact=True))
                    if ud:
                        ud.click()
                        page.wait_for_timeout(3000)
                        log.info("DDD: logget af")
                        return True
            except Exception:  # noqa: BLE001  log af må aldrig skjule den egentlige fejl
                log.warning("DDD: fejl under log af", exc_info=True)
            page.wait_for_timeout(2000)
        log.warning("DDD: fandt ikke Logout-knappen; brugeren kan hænge i DDD i op til 15 minutter")
        return False

    @staticmethod
    def _foerste_synlige(locator):
        for i in range(locator.count()):
            el = locator.nth(i)
            try:
                if el.is_visible():
                    return el
            except Exception:  # noqa: BLE001
                pass
        return None

    def _vaelg_menu(self, page, tekst: str, gruppe: str = "Udskrifter", praecis: bool = False) -> None:
        """Klikker et menupunkt med rigtige museklik. (Et klik via JavaScript fik DDD til at kræve
        nyt master-login.) DDD's menu kan være klappet sammen: så åbnes menupanelet og gruppen først."""
        # Menu-rammen genindlæses efter login; vent op til 20 sekunder på, at menupunktet er der
        slut = time.time() + 20
        menu = links = None
        while time.time() < slut:
            menu = self._ramme(page, "Menubar", "a", sekunder=5)
            if menu is not None:
                try:
                    links = menu.locator("a", has_text=re.compile(rf"^\s*{re.escape(tekst)}\s*$") if praecis else tekst)
                    if links.count() > 0:
                        break
                except Exception:  # noqa: BLE001  rammen blev skiftet ud undervejs
                    pass
            links = None
            page.wait_for_timeout(1000)
        if menu is None:
            raise SideFejl("DDD's menu kom ikke frem.")
        if links is None:
            raise SideFejl(f"Menupunktet '{tekst}' kom ikke frem i DDD-menuen inden for 20 sekunder. "
                            f"Robotten prøver igen ved næste kørsel.")
        def menufanen():  # "MENU"-fanen; kun hvis panelet er lukket (ellers lukker klikket det)
            if self._foerste_synlige(menu.get_by_text(gruppe, exact=True)):
                return menu.locator("a.findes-ikke")
            return menu.locator('a[onclick*="toggleMenuPanel"], a[href*="toggleMenuPanel"]')

        trin = [menufanen, lambda: menu.get_by_text(gruppe, exact=True)]
        for find in [None] + trin:
            if (link := self._foerste_synlige(links)):
                link.click()
                return
            if find and (knap := self._foerste_synlige(find())):
                knap.click()
                page.wait_for_timeout(1000)
        if (link := self._foerste_synlige(links)):
            link.click()
            return
        log.warning("DDD: menupunktet %s er ikke synligt; klikker det uden at vise menuen", tekst)
        links.first.dispatch_event("click")

    # ---------- rapporter ----------
    def _udfyld_finansrapport(self, page, d: date):
        form = self._ramme(page, "UPPER", 'input[name="INDATEFRA"]')
        if form is None:
            raise RobotFejl("Finansrapportens formular kom ikke frem. Har DDD ændret siden?")
        dato = d.strftime("%d/%m/%Y")
        form.fill('input[name="INDATEFRA"]', dato)
        form.fill('input[name="INDATETIL"]', dato)
        for felt in ("#opdeling", "#allebutikker"):
            if form.query_selector(felt) and form.is_checked(felt):
                form.uncheck(felt)
        butikker = form.query_selector_all('input[name="BUTIKIDX"]')
        if not any(b.get_attribute("id") == f"check{self.butik_id}" for b in butikker):
            raise RobotFejl(f"Butikken {self.butik_id} findes ikke i formularen.")
        for b in butikker:
            skal = b.get_attribute("id") == f"check{self.butik_id}"
            if b.is_checked() != skal:
                b.click()
        return form

    def _udfyld_artikelrapport(self, page, fra: date, til: date, udskrift: str):
        form = self._ramme(page, "UPPER", 'input[name="DATOFRA"]')
        if form is None:
            raise RobotFejl("Lagerstatistikkens formular kom ikke frem. Har DDD ændret siden?")
        form.fill('input[name="DATOFRA"]', fra.strftime("%d/%m/%Y"))
        form.fill('input[name="DATOTIL"]', til.strftime("%d/%m/%Y"))
        if not form.is_checked("#niveaukat"):
            form.click("#niveaukat")
        if form.is_checked("#niveauvar"):
            form.click("#niveauvar")
        if not form.query_selector(f'#dropudskr option[value="{udskrift}"]'):
            raise RobotFejl(f"Udskriftstypen {udskrift} findes ikke i Lagerstatistikker. Har DDD ændret listen?")
        form.select_option("#dropudskr", udskrift)
        if form.query_selector("#checkboxall") and form.is_checked("#checkboxall"):
            form.click("#checkboxall")
        butikker = form.query_selector_all('input[name="BUTIKIDX"]')
        if not any(b.get_attribute("id") == f"butikidx{self.butik_id}" for b in butikker):
            raise RobotFejl(f"Butikken {self.butik_id} findes ikke i Lagerstatistikker.")
        for b in butikker:
            skal = b.get_attribute("id") == f"butikidx{self.butik_id}"
            if b.is_checked() != skal:
                b.click()
        return form

    def session(self, handlinger: list[Callable], faerdig: Callable[[], bool], max_sekunder: int) -> None:
        """Åbner portalen, udfører handlingerne (fx bestillinger) og holder siden åben, til faerdig() er sand
        eller tiden er gået. Siden skal være åben, for at SaClient kan levere de færdige rapporter."""
        from playwright.sync_api import sync_playwright

        with self.laas, sync_playwright() as p:
            self.logget_ind = False
            ctx = self._browser(p)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                try:
                    self._aabn_portal(page)
                    self.logget_ind = True
                    for h in handlinger:
                        h(self, page)
                    slut = time.time() + max_sekunder
                    while time.time() < slut and not faerdig():
                        page.wait_for_timeout(3000)
                finally:
                    self.logget_af = self._log_af(page)
            finally:
                ctx.close()

    def bestil_finansrapport(self, page, d: date) -> None:
        self._vaelg_menu(page, "Finansrapport")
        form = self._udfyld_finansrapport(page, d)
        form.click("#submitbutton")
        log.info("DDD: finansrapport %s bestilt", d)

    def bestil_artikelrapport(self, page, fra: date, til: date, udskrift: str = "44") -> dict:
        """Bestiller rapporten og returnerer leverandør- og varegruppenavne fra formularens lister."""
        self._vaelg_menu(page, "Lagerstatistikker")
        form = self._udfyld_artikelrapport(page, fra, til, udskrift)
        navne = {}
        for type_, felt in (("lev", "LEVDROPFRA"), ("vgr", "VGRDROPFRA")):
            par = form.evaluate(
                """n => [...document.querySelectorAll(`select[name="${n}"] option`)]
                        .map(o => [o.value, o.textContent.trim()])""", felt)
            navne[type_] = {int(v): t for v, t in par if v.strip().isdigit() and t}
        form.click("#submitbutton")
        page.wait_for_timeout(2000)
        log.info("DDD: artikelrapport %s-%s bestilt", fra, til)
        return navne

    def bestil_vareliste(self, page) -> None:
        """Udskrifter -> Vareliste for alle leverandører og varegrupper (formularens forvalg), med varer på 0."""
        self._vaelg_menu(page, "Vareliste")
        form = self._ramme(page, "UPPER", 'input[name="NULSKIP"]')
        if form is None:
            raise RobotFejl("Varelistens formular kom ikke frem. Har DDD ændret siden?")
        fra, til = (int(form.input_value(f'input[name="{n}"]') or 0) for n in ("LEVNRFRA", "LEVNRTIL"))
        if fra > 1 or til < 900:
            raise RobotFejl(f"Varelisten står til leverandør {fra}-{til} og ikke til alle. Har DDD ændret siden?")
        if form.is_checked('input[name="NULSKIP"]'):
            form.uncheck('input[name="NULSKIP"]')
        form.click("#submitbutton")
        page.wait_for_timeout(2000)
        log.info("DDD: vareliste bestilt")

    def laes_trafikanalyse(self, page, d: date) -> list[list[str]]:
        """Opslag -> Trafikanalyse for én dag. Hver række er [rækkens id, celle, celle, ...], overskriften først."""
        self._vaelg_menu(page, "Trafikanalyse", "Opslag")
        form = self._ramme(page, "UPPER", 'input[name="DATEFROM"]')
        if form is None:
            raise RobotFejl("Trafikanalysens formular kom ikke frem. Har DDD ændret siden?")
        dato = d.strftime("%d/%m/%Y")
        if form.input_value('input[name="DATEFROM"]') != dato:
            form.fill('input[name="DATEFROM"]', dato)
        form.click("#submitbutton")
        svar = self._ramme(page, "UPPER", "table#tableData tr[id^=KEYFIGURE]", sekunder=30)
        if svar is None:
            raise RobotFejl("Trafikanalysen kom ikke frem inden for 30 sekunder.")
        svar.wait_for_load_state()
        return svar.evaluate("() => [...document.querySelector('table#tableData').rows]"
                             ".map(r => [r.id, ...[...r.cells].map(c => c.textContent)])")

    def bestil_transaktioner(self, page, d: date) -> None:
        """Udskrifter -> Transaktioner for én dag: bonlinjer for butikken (udskriften "Varesalg")."""
        self._vaelg_menu(page, "Transaktioner", praecis=True)
        form = self._ramme(page, "UPPER", 'input[name="INDATE"]')
        if form is None or not form.query_selector('input[name="TODATE"]'):
            raise RobotFejl("Formularen til Transaktioner kom ikke frem. Har DDD ændret siden?")
        dato = d.strftime("%d/%m/%Y")
        for felt in ("INDATE", "TODATE"):
            if form.input_value(f'input[name="{felt}"]') != dato:
                form.fill(f'input[name="{felt}"]', dato)
        valgt = "n => [...document.getElementsByName(n)].filter(e => !['radio', 'checkbox'].includes(e.type) || e.checked).map(e => e.value)"
        if not any(self.butik_id in v for v in form.evaluate(valgt, "LISTBUTIK")):
            raise RobotFejl(f"Transaktioner står ikke til butikken {self.butik_id}. Har DDD ændret siden?")
        if form.evaluate(valgt, "PRINTTYPE") != ["1"]:
            raise RobotFejl("Transaktioner står ikke til Varesalg. Har DDD ændret siden?")
        form.click("#submitbutton")
        log.info("DDD: transaktioner %s bestilt", d)

    def bestil_finansrapporter(self, datoer: list[date], er_modtaget: Callable[[date, float], bool],
                               vent_sekunder: int = 180) -> list[date]:
        """Bestiller én finansrapport ad gangen og venter, til SaClient har leveret den.
        er_modtaget(dato, bestilt_tid) læser SaClient-mappen og svarer, om rapporten er kommet."""
        hentet: list[date] = []
        tilstand = {"d": None, "t": 0.0}

        def bestil_og_vent(robot, page):
            for d in datoer:
                tilstand["d"], tilstand["t"] = d, time.time()
                robot.bestil_finansrapport(page, d)
                while time.time() < tilstand["t"] + vent_sekunder:
                    page.wait_for_timeout(3000)
                    if er_modtaget(d, tilstand["t"]):
                        hentet.append(d)
                        break
                else:
                    raise RobotFejl(f"Finansrapporten for {d:%d-%m-%Y} kom ikke frem i SaClient inden for "
                                    f"{vent_sekunder} sekunder. Kører SaClient på MSI'en?")

        self.session([bestil_og_vent], lambda: True, 0)
        return hentet

    # ---------- opsætning ----------
    def opsaet(self) -> None:
        """Åbner robottens Chrome synligt, så Brian selv kan logge ind. Venter, til vinduet lukkes."""
        from playwright.sync_api import sync_playwright

        self.synlig = True
        with sync_playwright() as p:
            ctx = self._browser(p)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(self.login)
            print(f"\nLog ind i DDD ({self.url}) i det Chrome-vindue, der er åbnet.")
            print("Vælg 'Laveste sikkerhed (180 dage)', så maskinen huskes længst muligt.")
            print("Når du ser DDD's forside med menuen, så luk Chrome-vinduet.\n")
            try:
                page.wait_for_event("close", timeout=0)
            except Exception:  # noqa: BLE001
                pass
            try:
                ctx.close()
            except Exception:  # noqa: BLE001
                pass


def live_robot(ind, synlig: bool = False, klasse=DddRobot, laas: threading.Lock | None = None):
    """Robotten til dagens tal: egen DDD-maskine og egen Chrome-profil, så den kan arbejde samtidig med de andre job.
    klasse og laas: en anden slags robot på den samme maskine (om natten hjælper den oprydningen)."""
    return klasse(ind.ddd_chrome_profil.with_name("ddd-chrome-live"), ind.ddd_butik_id, synlig=synlig, bruger=ind.ddd_bruger,
                    kode=ind.ddd_kode, tilladt=not ind.er_test or ind.ddd_i_test, url=ind.ddd_live_url, laas=laas or threading.Lock())


def main(argv: list[str]) -> None:
    """ddd_opsaet.bat [adresse] og ddd_test.bat [adresse]. Adressen kan være 'no5' eller en fuld DDD-adresse.
    Lykkes testen med en ny adresse, bruger robotten den adresse fra nu af.
    'live' i stedet for en adresse gælder robotten til dagens tal, som har sin egen DDD-maskine og Chrome."""
    from ..config import hent_indstillinger
    from .lager import Butiksdata

    logging.basicConfig(level=logging.INFO)
    ind = hent_indstillinger()
    if argv[1:] == ["live"]:
        robot = live_robot(ind, synlig=True)
        if argv[0] == "opsaet":
            robot.opsaet()
            return
        try:
            robot.session([lambda r, page: print("OK:", r.laes_trafikanalyse(page, date.today()))], lambda: True, 0)
        except RobotFejl as e:
            print(f"FEJL: {e}")
        return
    bd = Butiksdata(ind.data_dir, ind.ddd_kassebilag, ind.saclient_mappe)
    nu_url = bd.indstilling("ddd_url") or ind.ddd_url
    try:
        url = normaliser_url(argv[1]) if len(argv) > 1 else normaliser_url(nu_url)
    except ValueError as e:
        print(f"FEJL: {e}")
        return
    robot = DddRobot(ind.ddd_chrome_profil, ind.ddd_butik_id, synlig=True, bruger=ind.ddd_bruger, kode=ind.ddd_kode,
                     url=url)
    if not argv or argv[0] == "opsaet":
        robot.opsaet()
        print(f"Færdig med {url}.")
        if url != normaliser_url(nu_url):
            print(f"Robotten bruger stadig {normaliser_url(nu_url)}. Kør ddd_test.bat {argv[1]} for at skifte.")
        return
    if argv[0] == "test":
        d = date.today() - timedelta(days=1)

        def modtaget(dag, t):
            return any(r.fra == dag for r in bd.scan_saclient(efter=t - 5))

        try:
            robot.bestil_finansrapporter([d], modtaget)
            print(f"OK: finansrapporten for {d:%d-%m-%Y} er hentet og gemt via {url}.")
            if url != normaliser_url(nu_url):
                bd.gem_indstilling("ddd_url", url)
                bd.log("robot", "ok", f"Robotten bruger nu {url} (testet med ddd_test.bat).")
                print(f"Robotten bruger nu {url}.")
        except (RobotFejl, LoginKraevet) as e:
            print(f"FEJL: {e}")
            print(f"Robotten bruger stadig {normaliser_url(nu_url)}.")
        return
    print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
