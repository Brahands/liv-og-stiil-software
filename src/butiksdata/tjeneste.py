"""Den daglige hentning af DDD-rapporter: kører i appens baggrund på MSI'en.

Hvert 10. minut: nye rapporter i SaClient-mappen læses (også dem, Brian selv bestiller).
Hver morgen (DDD_HENT_KL): robotten bestiller de finansrapporter, der mangler (højst 14 dage tilbage),
og artikelrapporten (leverandør-report på katalogniveau) for måneden til og med i går.
Den 1. i måneden bliver det hele forrige måned, så måneden lukkes med de endelige tal.
Historik: når intet venter, bestilles én af de seneste 12 hele måneder hver anden time.
Artikelrapporten tager op til en time i DDD. Mens den venter, åbner robotten portalen hvert 10. minut
et par minutter, for SaClient kan kun levere, mens DDD er åben i Chrome.
Fejler robotten, prøves igen hver time (højst 3 gange om dagen), og ADVARSEL_MAIL får én mail.
"""
from __future__ import annotations

import logging
import time
import threading
import calendar
from datetime import date, datetime, timedelta

from ..config import Indstillinger
from ..db import DK, Database, nu_iso
from ..integrationer.beskeder import UDBAKKE_SKEMA, Afsender
from .lager import Butiksdata
from .robot import DddRobot, LoginAfvist, LoginKraevet, RobotFejl

log = logging.getLogger(__name__)

MAX_FORSOEG = 3
HISTORIK_MAANEDER = 12
HISTORIK_INTERVAL = timedelta(hours=2)
AFHENT_SEKUNDER = 150
LOGIN_IGEN = timedelta(minutes=30)  # et afvist login kan låse DDD-brugeren i 15 minutter
MAX_LOGIN_AFVIST = 8                # pr. døgn; derefter skal nogen se på det


class DddHentning:
    def __init__(self, ind: Indstillinger, bd: Butiksdata | None = None, robot: DddRobot | None = None):
        self.ind = ind
        self.bd = bd or Butiksdata(ind.data_dir, ind.ddd_kassebilag, ind.saclient_mappe)
        self.robot = robot or DddRobot(ind.ddd_chrome_profil, ind.ddd_butik_id,
                                       bruger=ind.ddd_bruger, kode=ind.ddd_kode,
                                       tilladt=not ind.er_test or ind.ddd_i_test,
                                       url=lambda: self.bd.indstilling("ddd_url") or ind.ddd_url)
        self.afsender = Afsender(ind, Database(ind.data_dir / "butiksdata.db", UDBAKKE_SKEMA))
        self.laas = threading.Lock()

    # ---------- til/fra ----------
    @property
    def robot_til(self) -> bool:
        return self.bd.indstilling("robot_til") == "1"

    def saet_robot(self, til: bool) -> None:
        self.bd.gem_indstilling("robot_til", "1" if til else "0")

    def salgspause(self, nu: datetime | None = None) -> datetime | None:
        """Tidspunktet, salgstallene hentes igen, når de er sat på pause, fx mens butikken holder lukket. Ellers None."""
        til = self.bd.indstilling("salgspause_til")
        til = datetime.fromisoformat(til) if til else None
        return til if til and (nu or datetime.now(DK)) < til else None

    def saet_salgspause(self, til: datetime | None) -> None:
        self.bd.gem_indstilling("salgspause_til", til.isoformat() if til else "")

    def status(self) -> dict:
        return {
            "salgspause": self.salgspause(),
            "robot_til": self.robot_til,
            "hent_kl": self.ind.ddd_hent_kl,
            "saclient": self.ind.saclient_mappe,
            "saclient_findes": bool(self.ind.saclient_mappe and (self.ind.saclient_mappe / "download").is_dir()),
            "kassebilag": self.ind.ddd_kassebilag,
            "kassebilag_findes": bool(self.ind.ddd_kassebilag and self.ind.ddd_kassebilag.is_dir()),
            "login_mangler": self.bd.indstilling("login_mangler") == "1",
            "ddd_url": self.bd.indstilling("ddd_url") or self.ind.ddd_url,
            "login_igen": self.bd.indstilling("login_igen"),
            "sidste_fejl": self.bd.indstilling("sidste_fejl"),
            "sidste_ok": self.bd.indstilling("sidste_ok"),
        }

    # ---------- arbejdet ----------
    def scan(self) -> int:
        with self.laas:
            return len(self.bd.scan_saclient())

    def hent(self, datoer: list[date] | None = None, i_dag: date | None = None) -> str:
        """Bestiller de manglende dage i DDD. Returnerer en kort tekst til siden/loggen."""
        i_dag = i_dag or datetime.now(DK).date()
        if self._pause():
            return "Robotten holder pause i op til 20 minutter, fordi den sidst ikke kunne logge af i DDD."
        if not self.laas.acquire(timeout=1):
            return "Robotten kører allerede. Prøv igen om et par minutter."
        try:
            self.bd.scan_saclient()  # tag først det, der allerede ligger
            datoer = datoer if datoer is not None else self.bd.manglende(i_dag)
            if not datoer:
                self.bd.gem_indstilling("sidste_fejl", "")
                self.bd.gem_indstilling("sidste_ok", nu_iso())
                return "Alle dage er hentet. Der manglede ingen."

            noteret: set = set()

            def modtaget(d: date, bestilt: float) -> bool:
                if (d, bestilt) not in noteret:  # robottens egen bestilling (så kun den slettes i SaClient bagefter)
                    noteret.add((d, bestilt))
                    self.bd.ny_bestilling("finans", d, d, bestilt=bestilt, status="bestilt")
                self.bd.scan_saclient(efter=bestilt - 5)
                r = self.bd.rapport(d)
                return bool(r and r["kilde"] == "saclient"
                            and datetime.fromisoformat(r["opdateret"]).timestamp() >= bestilt - 5)

            try:
                hentet = self.robot.bestil_finansrapporter(datoer, modtaget)
                self._tjek_log_af()
            except LoginKraevet as e:
                return self._login_fejl(e)
            except RobotFejl as e:
                self._fejl(str(e), "fejl")
                return str(e)
            except Exception as e:  # noqa: BLE001
                log.exception("DDD-robotten fejlede")
                self._fejl(f"Uventet fejl: {e}", "fejl")
                return f"Uventet fejl: {e}"
            self._login_ok()
            self.bd.gem_indstilling("sidste_fejl", "")
            self.bd.gem_indstilling("sidste_ok", nu_iso())
            tekst = "Hentet: " + ", ".join(d.strftime("%d-%m-%Y") for d in hentet) + "."
            self.bd.log("robot", "ok", tekst)
            return tekst
        finally:
            self.laas.release()

    def _tjek_log_af(self) -> None:
        if getattr(self.robot, "logget_ind", False):  # login virker, også selv om en rapport ikke kom frem
            self._login_ok()
        if getattr(self.robot, "logget_af", True) is False:
            self.bd.gem_indstilling("pause_til", (datetime.now(DK) + timedelta(minutes=20)).isoformat())
            self.bd.log("robot", "fejl", "Robotten kunne ikke logge af i DDD. Brugeren kan være låst i op til 15 minutter.")

    # ---------- login ----------
    def _login_ok(self) -> None:
        for k, v in (("login_mangler", "0"), ("login_igen", ""), ("login_afvist", "")):
            self.bd.gem_indstilling(k, v)

    def _login_fejl(self, e: LoginKraevet) -> str:
        """Et afvist login prøves igen af sig selv lidt senere. Alt andet, fx master-login, kræver et menneske."""
        nu = datetime.now(DK)
        dag, _, antal = self.bd.indstilling("login_afvist").partition("|")
        antal = (int(antal) if dag == nu.date().isoformat() else 0) + 1
        igen = nu + LOGIN_IGEN if isinstance(e, LoginAfvist) and antal < MAX_LOGIN_AFVIST else None
        tekst = str(e)
        if igen:
            tekst += f" Robotten prøver selv igen kl. {igen:%H:%M}."
        elif isinstance(e, LoginAfvist):
            tekst += (f" Det er sket {antal} gange i dag, så robotten prøver ikke mere selv. Tjek DDD_BRUGER og DDD_KODE i .env, "
                      "og tryk 'Hent manglende nu'.")
        self._fejl(tekst, "login", mail=igen is None)
        self.bd.gem_indstilling("login_afvist", f"{nu.date().isoformat()}|{antal}")
        self.bd.gem_indstilling("login_igen", igen.isoformat() if igen else "")
        self.bd.gem_indstilling("login_mangler", "1")
        return tekst

    def login_spaerrer(self, nu: datetime | None = None) -> bool:
        """Om robotten skal lade være med at logge ind af sig selv lige nu."""
        if self.bd.indstilling("login_mangler") != "1":
            return False
        igen = self.bd.indstilling("login_igen")
        return not igen or (nu or datetime.now(DK)) < datetime.fromisoformat(igen)

    def _fejl(self, besked: str, status: str, mail: bool = True) -> None:
        self._tjek_log_af()
        self.bd.log("robot", status, besked)
        self.bd.gem_indstilling("sidste_fejl", f"{nu_iso()}|{besked}")
        i_dag = datetime.now(DK).date().isoformat()
        if mail and self.ind.advarsel_mail and self.bd.indstilling("advaret_dato") != i_dag:
            self.bd.gem_indstilling("advaret_dato", i_dag)
            self.afsender.mail(self.ind.advarsel_mail, "DDD-robotten kunne ikke hente rapporter",
                               f"<p>Robotten i Liv og Stiil Software kunne ikke hente DDD-rapporter i dag.</p>"
                               f"<p><b>{besked}</b></p><p>Se siden DDD Retail i appen.</p>")

    # ---------- artikelrapporter ----------
    @staticmethod
    def maanedsslut(d: date) -> date:
        return d.replace(day=calendar.monthrange(d.year, d.month)[1])

    def manglende_historik(self, i_dag: date) -> list[date]:
        """Første dag i hver af de seneste hele måneder, der ikke er hentet komplet (nyeste først)."""
        komplette = {r["maaned"] for r in self.bd.artikel_maaneder() if r["til"] == self.maanedsslut(
            date.fromisoformat(r["fra"])).isoformat()}
        venter = {b["fra"][:7] for b in self.bd.ventende("artikel")}
        ud, d = [], i_dag.replace(day=1)
        for _ in range(HISTORIK_MAANEDER):
            d = (d - timedelta(days=1)).replace(day=1)
            if f"{d:%Y-%m}" not in komplette and f"{d:%Y-%m}" not in venter:
                ud.append(d)
        return ud

    def _pause(self) -> bool:
        """Efter et mislykket log af venter robotten 20 minutter, så DDD-brugeren ikke låses igen og igen."""
        til = self.bd.indstilling("pause_til")
        return bool(til) and datetime.now(DK) < datetime.fromisoformat(til)

    def _session(self, handlinger: list, faerdig, max_sekunder: int) -> bool:
        if self._pause() or not self.laas.acquire(timeout=1):
            return False
        try:
            self.robot.session(handlinger, faerdig, max_sekunder)
            self._tjek_log_af()
            self._login_ok()
            return True
        except LoginKraevet as e:
            self._login_fejl(e)
        except RobotFejl as e:
            self._fejl(str(e), "fejl")
        except Exception as e:  # noqa: BLE001
            log.exception("DDD-robotten fejlede")
            self._fejl(f"Uventet fejl: {e}", "fejl")
        finally:
            self.laas.release()
        return False

    def maa_arbejde(self) -> bool:
        """Om andre dele af appen må bruge DDD uden, at nogen har trykket på en knap."""
        return self.robot_til and not self.login_spaerrer() and not self._pause()

    def koer_session(self, handlinger: list, faerdig, max_sekunder: int) -> bool:
        return self._session(handlinger, faerdig, max_sekunder)

    def efter_session(self, robot, fejl: Exception | None) -> None:
        """Kaldes, når en anden robot har brugt DDD-brugeren, så den ikke låses af nye forsøg."""
        if getattr(robot, "logget_af", True) is False:
            self.bd.gem_indstilling("pause_til", (datetime.now(DK) + timedelta(minutes=20)).isoformat())
        if isinstance(fejl, LoginKraevet):
            self._login_fejl(fejl)
        elif getattr(robot, "logget_ind", False):
            self._login_ok()

    def bestil_artikel(self, fra: date, til: date) -> bool:
        klik = []

        def bestil(robot, page):
            klik.append(time.time())
            navne = robot.bestil_artikelrapport(page, fra, til)
            for type_, n in navne.items():
                self.bd.gem_navne(type_, n)

        ok = self._session([bestil], lambda: True, 0)
        if ok:
            self.bd.ny_bestilling("artikel", fra, til, bestilt=klik[-1] if klik else None)
            self.bd.log("robot", "ok", f"Artikelrapport {fra:%d-%m-%Y} – {til:%d-%m-%Y} bestilt i DDD.")
        return ok

    def afhent(self) -> None:
        """Holder DDD åben et par minutter, så SaClient kan levere ventende rapporter."""
        def faerdig() -> bool:
            self.bd.scan_saclient()
            return not self.bd.ventende("artikel")

        self._session([], faerdig, AFHENT_SEKUNDER)

    # ---------- tidsplan ----------
    def tik(self, nu: datetime | None = None) -> None:
        """Kaldes hvert 10. minut fra appen."""
        nu = nu or datetime.now(DK)
        try:
            self.scan()
        except Exception:  # noqa: BLE001
            log.exception("Scan af SaClient fejlede")
        if not self.robot_til or self.ind.er_test:
            return  # i testmiljøet kører robotten aldrig af sig selv (DDD-brugeren låses ved to samtidige logins)
        if self.login_spaerrer(nu):
            return  # prøver igen om lidt, eller venter på "Hent manglende nu" (undgår låst bruger)
        if (n := self.bd.udloeb_gamle(timer=3)):
            self.bd.log("robot", "fejl", f"{n} artikelrapport(er) kom ikke frem inden for 3 timer. De bestilles igen.")
        i_dag = nu.date()
        pause = self.salgspause(nu)  # dagene hentes, når pausen er slut
        if not pause and self._morgen(nu):
            return
        if self.bd.ventende("artikel"):
            self.afhent()
            return
        if pause:
            return
        sidst = self.bd.indstilling("sidste_historik")
        if sidst and nu - datetime.fromisoformat(sidst) < HISTORIK_INTERVAL:
            return
        if (mangler := self.manglende_historik(i_dag)):
            self.bd.gem_indstilling("sidste_historik", nu.isoformat())
            self.bestil_artikel(mangler[0], self.maanedsslut(mangler[0]))

    def _morgen(self, nu: datetime) -> bool:
        """Morgenkørslen. Returnerer True, hvis der blev arbejdet (så resten venter til næste tik)."""
        hh, mm = (int(x) for x in self.ind.ddd_hent_kl.split(":"))
        if nu.time() < nu.replace(hour=hh, minute=mm).time():
            return False
        i_dag = nu.date().isoformat()
        if self.bd.indstilling("koert_dato") == i_dag:
            return False
        forsoeg = int(self.bd.indstilling(f"forsoeg_{i_dag}", "0"))
        sidst = self.bd.indstilling("sidste_forsoeg")
        if forsoeg >= MAX_FORSOEG or (sidst and nu - datetime.fromisoformat(sidst) < timedelta(minutes=55)):
            return False
        self.bd.gem_indstilling(f"forsoeg_{i_dag}", str(forsoeg + 1))
        self.bd.gem_indstilling("sidste_forsoeg", nu.isoformat())
        self.hent(i_dag=nu.date())
        if self.bd.indstilling("sidste_fejl"):
            return True
        i_gaar = nu.date() - timedelta(days=1)
        if self.bestil_artikel(i_gaar.replace(day=1), i_gaar):
            self.bd.gem_indstilling("koert_dato", i_dag)
        return True
