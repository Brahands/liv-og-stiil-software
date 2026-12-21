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
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

PORTAL = "https://dddbackoffice.com/main_home.htm"

# Robottens Chrome-profil kan kun være åben én gang: rapporter og varemodtagelse venter på hinanden.
PROFIL_LAAS = threading.Lock()


class RobotFejl(RuntimeError):
    pass


class LoginKraevet(RobotFejl):
    pass


class DddRobot:
    def __init__(self, profil: Path, butik_id: str = "125001", synlig: bool = False):
        self.profil = profil
        self.butik_id = butik_id
        self.synlig = synlig

    # ---------- browser ----------
    def _browser(self, p):
        self.profil.mkdir(parents=True, exist_ok=True)
        try:
            return p.chromium.launch_persistent_context(
                str(self.profil), channel="chrome", headless=not self.synlig,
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

    def _aabn_portal(self, page) -> None:
        page.goto(PORTAL, wait_until="load", timeout=60_000)
        menu = self._ramme(page, "Menubar", "a", sekunder=25)
        if menu is None or any("LOGON" in f.url.upper() for f in page.frames):
            raise LoginKraevet("DDD-portalen beder om login. Kør ddd_opsaet.bat på MSI'en og log ind igen.")

    def _vaelg_menu(self, page, tekst: str) -> None:
        menu = self._ramme(page, "Menubar", "a")
        fundet = menu.evaluate(
            """t => { const a = [...document.querySelectorAll('a')].find(a => a.textContent.trim() === t);
                      if (a) a.click(); return !!a; }""", tekst)
        if not fundet:
            raise RobotFejl(f"Menupunktet '{tekst}' findes ikke i DDD-portalen. Har DDD ændret menuen?")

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

    def bestil_finansrapporter(self, datoer: list[date], er_modtaget: Callable[[date, float], bool],
                               vent_sekunder: int = 180) -> list[date]:
        """Bestiller én finansrapport pr. dato og venter på, at SaClient har leveret den.
        er_modtaget(dato, bestilt_tid) skal læse SaClient-mappen og svare, om rapporten er kommet."""
        from playwright.sync_api import sync_playwright

        hentet = []
        with PROFIL_LAAS, sync_playwright() as p:
            ctx = self._browser(p)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                self._aabn_portal(page)
                for d in datoer:
                    self._vaelg_menu(page, "Finansrapport")
                    form = self._udfyld_finansrapport(page, d)
                    bestilt = time.time()
                    form.click("#submitbutton")
                    log.info("DDD: finansrapport %s bestilt", d)
                    # Siden skal være åben, mens SaClient henter filen
                    while time.time() < bestilt + vent_sekunder:
                        page.wait_for_timeout(3000)
                        if er_modtaget(d, bestilt):
                            hentet.append(d)
                            break
                    else:
                        raise RobotFejl(f"Finansrapporten for {d:%d-%m-%Y} kom ikke frem i SaClient inden for "
                                        f"{vent_sekunder} sekunder. Kører SaClient på MSI'en?")
            finally:
                ctx.close()
        return hentet

    # ---------- opsætning ----------
    def opsaet(self) -> None:
        """Åbner robottens Chrome synligt, så Brian selv kan logge ind. Venter, til vinduet lukkes."""
        from playwright.sync_api import sync_playwright

        self.synlig = True
        with sync_playwright() as p:
            ctx = self._browser(p)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(PORTAL)
            print("\nLog ind i DDD i det Chrome-vindue, der er åbnet.")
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


def main(argv: list[str]) -> None:
    from ..config import hent_indstillinger
    from .lager import Butiksdata

    logging.basicConfig(level=logging.INFO)
    ind = hent_indstillinger()
    robot = DddRobot(ind.ddd_chrome_profil, ind.ddd_butik_id, synlig=True)
    if not argv or argv[0] == "opsaet":
        robot.opsaet()
        print("Færdig. Robotten bruger nu dette login.")
        return
    if argv[0] == "test":
        bd = Butiksdata(ind.data_dir, ind.ddd_kassebilag, ind.saclient_mappe)
        d = date.today() - timedelta(days=1)

        def modtaget(dag, t):
            return any(r.fra == dag for r in bd.scan_saclient(efter=t - 5))

        try:
            robot.bestil_finansrapporter([d], modtaget)
            print(f"OK: finansrapporten for {d:%d-%m-%Y} er hentet og gemt.")
        except RobotFejl as e:
            print(f"FEJL: {e}")
        return
    print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
