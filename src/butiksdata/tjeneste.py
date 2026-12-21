"""Den daglige hentning af DDD-rapporter: kører i appens baggrund på MSI'en.

Hvert 10. minut: nye finansrapporter i SaClient-mappen læses og arkiveres (også dem, Brian selv bestiller).
Hver morgen (DDD_HENT_KL): robotten bestiller de dage, der mangler (højst 14 dage tilbage).
Fejler robotten, prøves igen hver time (højst 3 gange om dagen), og ADVARSEL_MAIL får én mail.
"""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta

from ..config import Indstillinger
from ..db import DK, Database, nu_iso
from ..integrationer.beskeder import UDBAKKE_SKEMA, Afsender
from .lager import Butiksdata
from .robot import DddRobot, LoginKraevet, RobotFejl

log = logging.getLogger(__name__)

MAX_FORSOEG = 3


class DddHentning:
    def __init__(self, ind: Indstillinger, bd: Butiksdata | None = None, robot: DddRobot | None = None):
        self.ind = ind
        self.bd = bd or Butiksdata(ind.data_dir, ind.ddd_kassebilag, ind.saclient_mappe)
        self.robot = robot or DddRobot(ind.ddd_chrome_profil, ind.ddd_butik_id)
        self.afsender = Afsender(ind, Database(ind.data_dir / "butiksdata.db", UDBAKKE_SKEMA))
        self.laas = threading.Lock()

    # ---------- til/fra ----------
    @property
    def robot_til(self) -> bool:
        return self.bd.indstilling("robot_til") == "1"

    def saet_robot(self, til: bool) -> None:
        self.bd.gem_indstilling("robot_til", "1" if til else "0")

    def status(self) -> dict:
        return {
            "robot_til": self.robot_til,
            "hent_kl": self.ind.ddd_hent_kl,
            "saclient": self.ind.saclient_mappe,
            "saclient_findes": bool(self.ind.saclient_mappe and (self.ind.saclient_mappe / "download").is_dir()),
            "kassebilag": self.ind.ddd_kassebilag,
            "kassebilag_findes": bool(self.ind.ddd_kassebilag and self.ind.ddd_kassebilag.is_dir()),
            "login_mangler": self.bd.indstilling("login_mangler") == "1",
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
        if not self.laas.acquire(timeout=1):
            return "Robotten kører allerede."
        try:
            self.bd.scan_saclient()  # tag først det, der allerede ligger
            datoer = datoer if datoer is not None else self.bd.manglende(i_dag)
            if not datoer:
                self.bd.gem_indstilling("sidste_fejl", "")
                self.bd.gem_indstilling("sidste_ok", nu_iso())
                return "Alle dage er hentet. Der manglede ingen."

            def modtaget(d: date, bestilt: float) -> bool:
                self.bd.scan_saclient(efter=bestilt - 5)
                r = self.bd.rapport(d)
                return bool(r and r["kilde"] == "saclient"
                            and datetime.fromisoformat(r["opdateret"]).timestamp() >= bestilt - 5)

            try:
                hentet = self.robot.bestil_finansrapporter(datoer, modtaget)
            except LoginKraevet as e:
                self.bd.gem_indstilling("login_mangler", "1")
                self._fejl(str(e), "login")
                return str(e)
            except RobotFejl as e:
                self._fejl(str(e), "fejl")
                return str(e)
            except Exception as e:  # noqa: BLE001
                log.exception("DDD-robotten fejlede")
                self._fejl(f"Uventet fejl: {e}", "fejl")
                return f"Uventet fejl: {e}"
            self.bd.gem_indstilling("login_mangler", "0")
            self.bd.gem_indstilling("sidste_fejl", "")
            self.bd.gem_indstilling("sidste_ok", nu_iso())
            tekst = "Hentet: " + ", ".join(d.strftime("%d-%m-%Y") for d in hentet) + "."
            self.bd.log("robot", "ok", tekst)
            return tekst
        finally:
            self.laas.release()

    def _fejl(self, besked: str, status: str) -> None:
        self.bd.log("robot", status, besked)
        self.bd.gem_indstilling("sidste_fejl", f"{nu_iso()}|{besked}")
        i_dag = datetime.now(DK).date().isoformat()
        if self.ind.advarsel_mail and self.bd.indstilling("advaret_dato") != i_dag:
            self.bd.gem_indstilling("advaret_dato", i_dag)
            self.afsender.mail(self.ind.advarsel_mail, "DDD-robotten kunne ikke hente rapporter",
                               f"<p>Robotten i Liv og Stiil Software kunne ikke hente DDD-rapporter i dag.</p>"
                               f"<p><b>{besked}</b></p><p>Se siden Butiksdata i appen.</p>")

    def tik(self, nu: datetime | None = None) -> None:
        """Kaldes hvert 10. minut fra appen."""
        nu = nu or datetime.now(DK)
        try:
            self.scan()
        except Exception:  # noqa: BLE001
            log.exception("Scan af SaClient fejlede")
        if not self.robot_til:
            return
        hh, mm = (int(x) for x in self.ind.ddd_hent_kl.split(":"))
        if nu.time() < nu.replace(hour=hh, minute=mm).time():
            return
        i_dag = nu.date().isoformat()
        if self.bd.indstilling("koert_dato") == i_dag:
            return
        forsoeg = int(self.bd.indstilling(f"forsoeg_{i_dag}", "0"))
        sidst = self.bd.indstilling("sidste_forsoeg")
        if forsoeg >= MAX_FORSOEG or (sidst and nu - datetime.fromisoformat(sidst) < timedelta(minutes=55)):
            return
        self.bd.gem_indstilling(f"forsoeg_{i_dag}", str(forsoeg + 1))
        self.bd.gem_indstilling("sidste_forsoeg", nu.isoformat())
        self.hent(i_dag=nu.date())
        if not self.bd.indstilling("sidste_fejl"):
            self.bd.gem_indstilling("koert_dato", i_dag)
