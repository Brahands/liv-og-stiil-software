"""Dagens salg fra DDD til dashboardet: i åbningstiden hentes tallene hvert 5. minut.

En runde er ét kort besøg i DDD med log ind og log af:
  1. Opslag -> Trafikanalyse giver dagens nøgletal.
  2. Er der kommet nye ekspeditioner, bestilles Udskrifter -> Transaktioner for i dag. SaClient lægger den som PDF
     efter få sekunder, og linjerne parres med varerne i produktkataloget.
Rapporter-delen gemmer og viser tallene (gem_trafik og gem_linjer i src/rapporter/live.py).

Hentningen har sin egen DDD-maskine og sin egen Chrome-profil (Brian 22-12-2026), så den kører samtidig med de andre job.
Dens fejl og afviste login tæller ikke med i DddHentnings spærring: dashboardet må aldrig standse natkørslen eller
morgenens rapporter. Master-login på maskinen laves én gang med "ddd_opsaet.bat live".
Kundenavne og ekspedienter læses ikke ud af udskriften. Kun udskrifter, robotten selv har bestilt, slettes i SaClient.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime, time as klokken, timedelta
from pathlib import Path

from ..db import DK
from .produkter import Produkter
from .robot import DddRobot, LoginAfvist, LoginKraevet, RobotFejl, live_robot
from .tjeneste import DddHentning

log = logging.getLogger(__name__)

INTERVAL = timedelta(minutes=5)
AABNER, LUKKER = klokken(9, 0), klokken(18, 30)
NAT_FRA, NAT_TIL = klokken(22, 0), klokken(8, 45)
FOER_TID = timedelta(minutes=15)
PAUSE = timedelta(minutes=30)    # efter et afvist login, eller når Transaktioner ikke kommer frem
MAX_AFVIST = 3                   # i træk på en dag; derefter venter dashboardet til i morgen
PDF_SEKUNDER = 60
TITEL = "salgstransaktioner"
BUTIK = "randers"                # butikkens kolonne i Trafikanalysen ("Liv & Stiil Randers")

# Rækkens id i Trafikanalysen -> (nøgle, begyndelsen af rækkens navn)
NOEGLETAL = {"KEYFIGURE001": ("indlaest", "seneste indl"), "KEYFIGURE002": ("brutto", "bruttooms"), "KEYFIGURE003": ("rabat", "rabat"),
             "KEYFIGURE004": ("retur", "retur"), "KEYFIGURE005": ("netto", "nettooms"), "KEYFIGURE006": ("ba", "bruttoavance"),
             "KEYFIGURE007": ("ba_pct", "bruttoavance %"), "KEYFIGURE008": ("eksp", "antal eksp"), "KEYFIGURE011": ("varer", "antal varer")}

TAL = r"(-?[\d.]+,\d\d)"
BON = re.compile(r"^(\d\d/\d\d/\d{4}) (\d\d:\d\d) (\d+)\b")
SALG = re.compile(rf"^(\d+) (.*?) ?- ?(\d+) (.+?)[ .|]+(-?\d+) {TAL} {TAL} {TAL}$")
LIGNER_SALG = re.compile(rf"^\d+ .*- ?\d+ .*{TAL}$")


class IkkeTransaktioner(ValueError):
    pass


def _kr(t: str) -> float:
    t = t.replace("\xa0", "").strip()
    return float(t.replace(".", "").replace(",", ".")) if t else 0.0


def tolk_trafik(raekker: list[list[str]]) -> dict:
    """raekker: [række-id, celle, celle, ...], overskriften først. Giver tallene for butikken i kroner."""
    kolonne = next((i for i, t in enumerate(raekker[0][1:], 1) if BUTIK in t.lower()), None) if raekker else None
    if kolonne is None:
        raise RobotFejl("Trafikanalysen viser ikke butikken i Randers. Har DDD ændret siden?")
    tal = {}
    for id_, *celler in raekker:
        if id_ not in NOEGLETAL:
            continue
        noegle, navn = NOEGLETAL[id_]
        if not " ".join(celler[0].split()).lower().startswith(navn):
            raise RobotFejl(f"Trafikanalysens række {id_} hedder nu '{celler[0].strip()}'. Har DDD ændret siden?")
        vaerdi = celler[kolonne - 1].replace("\xa0", " ").strip()
        try:
            tal[noegle] = vaerdi if noegle == "indlaest" else int(_kr(vaerdi)) if noegle in ("eksp", "varer") else _kr(vaerdi)
        except ValueError:
            raise RobotFejl(f"Trafikanalysens tal for {navn} kan ikke læses: '{vaerdi}'.") from None
    if (mangler := {n for n, _ in NOEGLETAL.values()} - set(tal)):
        raise RobotFejl(f"Trafikanalysen mangler {', '.join(sorted(mangler))}. Har DDD ændret siden?")
    return tal


def tolk_transaktioner(sider: list[str]) -> list[dict]:
    """Varelinjerne på udskriften: dato, tid, bon, levnr, vgr, tekst (varegruppens navn og varen), antal, beloeb, rabat.
    Betalinger og leverandør 0 (gavekort, tilgodebeviser og andet manuelt salg) er ikke med."""
    if not sider or "Bonlinier" not in sider[0]:
        raise IkkeTransaktioner("Filen er ikke en udskrift af Transaktioner.")
    ud, bon, ulaest = [], None, 0
    for linje in "\n".join(sider).splitlines():
        linje = " ".join(linje.replace("|", " ").split())
        if (m := BON.match(linje)):
            bon = m.groups()
        elif "Betalingspost" in linje:
            continue
        elif (m := SALG.match(linje)):
            if not bon:
                raise IkkeTransaktioner("En varelinje står uden en bon over sig.")
            if int(m[1]):
                ud.append({"dato": datetime.strptime(bon[0], "%d/%m/%Y").date(), "tid": bon[1], "bon": int(bon[2]), "levnr": int(m[1]),
                           "vgr": int(m[3]), "tekst": m[4].strip(" ."), "antal": int(m[5]), "rabat": _kr(m[6]), "beloeb": _kr(m[8])})
        elif LIGNER_SALG.match(linje):
            ulaest += 1
    if ulaest:
        log.warning("Transaktioner: %s linjer ligner salg, men kunne ikke læses", ulaest)
    return ud


def laes_pdf(data: bytes) -> list[dict]:
    import pypdfium2

    try:
        pdf = pypdfium2.PdfDocument(data)
    except pypdfium2.PdfiumError as e:
        raise IkkeTransaktioner(f"Filen kan ikke læses endnu: {e}") from None
    try:
        return tolk_transaktioner([pdf[i].get_textpage().get_text_range() for i in range(len(pdf))])
    finally:
        pdf.close()


def _norm(t: str) -> str:
    return re.sub(r"[\W_]+", "", t.lower())


def find_varer(linjer: list[dict], katalog: list[dict]) -> list[dict]:
    """Udskriften har ingen EDB-numre. En linje slutter med varenr., dessin, webshop-feltet og farve/størrelse, og det
    er tilsammen én variant i kataloget. Linjer uden en vare (fx varer oprettet i dag) er med uden edbnr."""
    noegler: dict[tuple[int, int], dict[str, list[dict]]] = {}
    for v in katalog:
        gruppe = noegler.setdefault((v["levnr"], v["vgr"]), {})
        for web in {v["webshop"], "ja", "nej", ""}:  # feltet kan være rettet, siden varelisten blev læst
            gruppe.setdefault(_norm(f"{v['varenr']} {v['dessin']} {web} {v['tekst']}"), []).append(v)
    ud = []
    for x in linjer:
        gruppe, tekst = noegler.get((x["levnr"], x["vgr"]), {}), _norm(x["tekst"])
        hits = next((gruppe[tekst[i:]] for i in range(max(len(tekst) - 3, 0)) if tekst[i:] in gruppe), [])
        # DDD kan have samme vare to gange: tag den, hvis pris passer, og ellers den nyeste
        fuld_pris = round((x["beloeb"] + x["rabat"]) * 100 / (x["antal"] or 1))
        v = max(hits, key=lambda v: (v["salg_oere"] == fuld_pris, v["edbnr"]), default=None)
        r = {"bon": x["bon"], "tid": x["tid"], "antal": x["antal"], "beloeb": x["beloeb"], "levnr": x["levnr"]}
        ud.append(r | ({"edbnr": v["edbnr"], "produkt_id": v["produkt_id"], "varenr": v["varenr"], "tekst": v["dessin"], "variant": v["tekst"]}
                       if v else {"edbnr": None, "produkt_id": None, "varenr": "", "tekst": x["tekst"], "variant": ""}))
    return ud


class Livesalg:
    def __init__(self, ddd: DddHentning, produkter: Produkter, gem, robot: DddRobot | None = None):
        self.ddd, self.bd, self.produkter = ddd, ddd.bd, produkter
        self.gem = gem            # giver den, der har gem_trafik og gem_linjer, eller None
        self.robot = robot or live_robot(ddd.ind)
        self.naeste: datetime | None = None
        self.naeste_pdf: datetime | None = None
        self.afvist: tuple[date | None, int] = (None, 0)
        self.fejl = 0
        self.stand = None         # (dag, seneste indlæsning, ekspeditioner), da linjerne sidst blev hentet
        self.venter: tuple[float, tuple] | None = None  # (tidspunkt, stand) for en udskrift, der ikke er kommet endnu

    def tik(self, nu: datetime | None = None) -> bool:
        """Kaldes hvert minut. Returnerer True, hvis der blev hentet."""
        nu = nu or datetime.now(DK)
        if self.ddd.ind.er_test or self.ddd.salgspause(nu) or not AABNER <= nu.time() <= LUKKER or (self.naeste and nu < self.naeste):
            return False
        if self.gem() is None or not self.ddd.robot_til or not self.robot.profil.is_dir():  # ingen profil: ikke sat op endnu
            return False
        return self.hent(nu)

    def ledig(self, nu: datetime | None = None) -> bool:
        """Om maskinen kan hjælpe med andet: butikken er lukket fra kl. 22 til 9 (Brian 22-12-2026), eller salgstallene er på pause.
        Slutter lidt før, så dagens tal ikke venter."""
        nu = nu or datetime.now(DK)
        t = nu.time()
        return (t >= NAT_FRA or t < NAT_TIL or self.ddd.salgspause(nu + FOER_TID) is not None) and not self.ddd.ind.er_test and self.ddd.robot_til and self.robot.profil.is_dir()

    def hent(self, nu: datetime | None = None) -> bool:
        nu = nu or datetime.now(DK)
        self.naeste = nu + INTERVAL
        i_morgen = datetime.combine(nu.date() + timedelta(days=1), AABNER, DK)
        try:
            self.robot.session([lambda robot, page: self._runde(robot, page, nu)], lambda: True, 0)
            self.fejl, self.afvist = 0, (None, 0)
        except LoginAfvist:
            antal = (self.afvist[1] if self.afvist[0] == nu.date() else 0) + 1
            self.afvist = (nu.date(), antal)
            self._vent(nu + PAUSE if antal < MAX_AFVIST else i_morgen, f"DDD afviste login til dagens tal ({antal}. gang).", "login")
            return False
        except LoginKraevet as e:  # master-login skal et menneske klare
            self._vent(i_morgen, f"Dagens tal: {str(e).replace('ddd_opsaet.bat', 'ddd_opsaet.bat live')}", "login")
            return False
        except Exception as e:  # noqa: BLE001
            if not isinstance(e, RobotFejl):
                log.exception("Dagens tal fra DDD fejlede")
            self.fejl += 1
            self._vent(nu + min(INTERVAL * 2 ** self.fejl, timedelta(hours=1)), f"Dagens tal blev ikke hentet: {e}")
        if not self.robot.logget_af:  # brugeren kan hænge på maskinen i 15 minutter
            self._vent(max(self.naeste, nu + timedelta(minutes=20)), "Robotten til dagens tal kunne ikke logge af i DDD.")
        return not self.fejl

    def _vent(self, til: datetime, besked: str, status: str = "fejl") -> None:
        self.naeste = til
        self.bd.log("live", status, f"{besked} Prøver igen {til:%d-%m kl. %H:%M}.")

    # ---------- en runde ----------
    def _runde(self, robot, page, nu: datetime) -> None:
        tal = tolk_trafik(robot.laes_trafikanalyse(page, nu.date()))
        self.gem().gem_trafik(nu, tal)
        stand = (nu.date(), tal["indlaest"], tal["eksp"])
        if stand == self.stand or not tal["eksp"] or (self.naeste_pdf and nu < self.naeste_pdf):
            return
        try:
            self._linjer(robot, page, nu.date(), stand)
            self.naeste_pdf = None
        except (RobotFejl, IkkeTransaktioner) as e:  # nøgletallene er gemt og må ikke vente på udskriften
            self.naeste_pdf = nu + PAUSE
            self.bd.log("live", "fejl", f"Dagens solgte varer blev ikke hentet: {e} Prøver igen kl. {self.naeste_pdf:%H:%M}.")

    def _linjer(self, robot, page, dag: date, stand: tuple) -> None:
        if self.venter and (self.venter[1][0] != dag or time.time() - self.venter[0] > 3600):
            self.venter = None
        if not self.venter:  # ellers hentes den, der allerede er bestilt, så de ikke hober sig op i SaClient
            bestilt = time.time()
            robot.bestil_transaktioner(page, dag)
            self.bd.ny_bestilling("transaktioner", dag, dag, bestilt=bestilt, status="bestilt")
            self.venter = (bestilt, stand)
        bestilt, stand = self.venter
        slut, sidste_fejl = time.time() + PDF_SEKUNDER, None
        while True:
            filer = self._udskrifter(bestilt)
            for pdf in filer:
                try:
                    raa = laes_pdf(pdf.read_bytes())
                except (IkkeTransaktioner, OSError) as e:
                    sidste_fejl = e  # SaClient skriver måske stadig filen
                    continue
                if any(x["dato"] != dag for x in raa):
                    continue  # en anden periode: den har robotten ikke bestilt
                self.gem().gem_linjer(dag, self._med_varer(raa))
                self.stand, self.venter = stand, None
                if len(filer) == 1:  # ligger der to, kan den ene være Brians egen: så slettes ingen af dem
                    self.bd.marker_indlaest(pdf, "transaktioner", dag, dag)
                    self.bd.ryd_saclient(stille=True)
                return
            if time.time() > slut:
                raise RobotFejl(f"Udskriften af Transaktioner kunne ikke læses: {sidste_fejl}" if sidste_fejl else
                                f"Udskriften af Transaktioner kom ikke i SaClient inden for {PDF_SEKUNDER} sekunder.")
            page.wait_for_timeout(2000)

    def _udskrifter(self, bestilt: float) -> list[Path]:
        """Udskrifter af Transaktioner i SaClient, der er dannet, da robotten bestilte."""
        mappe = self.bd.saclient and self.bd.saclient / "download"
        if not mappe or not mappe.is_dir():
            raise RobotFejl("SaClient-mappen findes ikke.")
        t = datetime.fromtimestamp(bestilt, DK).replace(tzinfo=None)
        ud = []
        for pdf in sorted(mappe.glob("*.pdf")):
            try:
                if pdf.stat().st_mtime < bestilt - 2 or not self.bd.saclient_titel(pdf).lower().startswith(TITEL):
                    continue
            except OSError:
                continue
            udskrevet = self.bd.saclient_udskrevet(pdf)
            if udskrevet and t - timedelta(minutes=2) <= udskrevet <= t + timedelta(minutes=3):
                ud.append(pdf)
        return ud

    def _med_varer(self, raa: list[dict]) -> list[dict]:
        return find_varer(raa, self.produkter.varianter_hos({x["levnr"] for x in raa}))
