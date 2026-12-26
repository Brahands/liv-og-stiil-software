"""Webshop-oprydning: fjern webshop-fluebenene på varer i DDD, med kopi og fortryd.

Reglerne (Brian 21-12-2026): Der køres aldrig bare en stor kørsel. Webshoppen har ingen anden backup, så:
  1. Varerne vælges fra kataloget (DDD's vareliste). Det ændrer intet i DDD.
  2. Robotten læser fluebenene på de valgte varer og gemmer dem som kopi, både i databasen og som fil. Filen læses igen.
  3. Ejeren godkender netop de varer: enten før kopien tages ("Slet webshop-artikler i DDD") eller efter en prøvekørsel.
     Uden en kontrolleret kopi ændres intet. Lige før en vare ændres, skal DDD stadig passe med kopien.
     Varer med flueben slås op i DDD. Er der noget på lager, eller har varen været købt eller solgt inden for 13 måneder eller rettet i år,
     bliver fluebenene stående (Brian 22-12-2026, se produkter.nylig_handel). Skal hele leverandøren ud
     af webshoppen, har jobbet et andet krav (Brian 23-12-2026, se oprydning_bestilling.py og kravene i produkter.py).
  4. Efter hver vare læses DDD igen. Ved den første afvigelse stopper robotten. En vare, der ikke kan læses, springes over.
     Om natten arbejder en robot mere på dashboardets DDD-maskine, og de to deler holdene (se _fordel).
     Store job tages i hold à HOLD varer, så anden brug af DDD kan komme til imellem. Ejeren kan stoppe et job undervejs.
  5. "Fortryd kørsel" sætter hvert flueben tilbage, som det stod i kopien.
Første gang kan der kun vælges 1 vare. Når dens flueben er fjernet og kontrolleret i DDD, er der intet loft, og et job kan have
varer fra flere leverandører (Brian 22-12-2026). Varer uden flueben tæller ikke med, for dér har robotten intet ændret.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter, deque
from pathlib import Path

from ..db import Database, nu_iso
from ..integrationer.sumoshop import ServerFejl, SumoFejl, SumoShop
from .produkter import INTET, STILLE, Produkter, nylig_handel
from .robot import LoginKraevet, RobotFejl
from .vareliste import JA_NEJ
from .webshop_robot import FORBIGAAENDE, Flueben, KatalogVare, WebshopRobot

log = logging.getLogger(__name__)

SKEMA = """
CREATE TABLE IF NOT EXISTS koersel (
    id INTEGER PRIMARY KEY, levnr INTEGER NOT NULL, levnavn TEXT NOT NULL, status TEXT NOT NULL,
    besked TEXT NOT NULL DEFAULT '', oprettet TEXT NOT NULL, oprettet_af TEXT NOT NULL,
    godkendt TEXT, godkendt_af TEXT, faerdig TEXT, fortrudt TEXT, fortrudt_af TEXT,
    hjemmeside_ok TEXT, krav TEXT NOT NULL DEFAULT 'stille');
CREATE TABLE IF NOT EXISTS koersel_vare (
    id INTEGER PRIMARY KEY, koersel_id INTEGER NOT NULL REFERENCES koersel(id), vgr INTEGER NOT NULL,
    varenr TEXT NOT NULL, dessin TEXT NOT NULL, produkt_id INTEGER NOT NULL, paa_lager INTEGER NOT NULL,
    varianter TEXT NOT NULL, kopi TEXT, kopi_tid TEXT, status TEXT NOT NULL DEFAULT 'valgt', aendret TEXT,
    levnr INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
    nr INTEGER NOT NULL DEFAULT 0, ens INTEGER NOT NULL DEFAULT 1, web TEXT NOT NULL DEFAULT '');  -- se webshop_robot.KatalogVare
CREATE INDEX IF NOT EXISTS ix_koersel_vare ON koersel_vare(koersel_id);
CREATE TABLE IF NOT EXISTS webshop_tjek (  -- varerne, som de stod i SUMOshop før sletningen og ved hvert senere tjek
    id INTEGER PRIMARY KEY, koersel_id INTEGER NOT NULL REFERENCES koersel(id), tid TEXT NOT NULL,
    fase TEXT NOT NULL, indhold TEXT NOT NULL);
"""

STATUS_TEKST = {"laeser": "Prøvekørsel i gang", "klar": "Prøven er færdig, intet er slettet", "koerer": "Robotten fjerner",
                "faerdig": "Fjernet fra webshoppen", "tom": "Der var intet at fjerne", "stoppet": "Stoppet", "fortryder": "Robotten lægger tilbage",
                "fortrudt": "Lagt tilbage i webshoppen", "fejl": "Stoppet, intet er slettet"}
VARE_TEKST = {"valgt": "Ikke læst", "kopieret": "Kopi gemt, ikke slettet", "i_gang": "Usikker: tjek varen i DDD",
              "fjernet": "Fjernet fra webshoppen", "fortrudt": "Lagt tilbage", "uden": "Havde intet flueben i forvejen",
              "sprunget": "Sprunget over, intet er ændret"}
GENSTARTET = "Appen blev genstartet, mens robotten arbejdede."
PAUSE = 1.5  # sekunder mellem to hold
LOGIN_FORSOEG, LOGIN_PAUSE = 4, 20 * 60
FORBI_PAUSER = (30, 600, 1800)  # sekunder, før der logges ind igen og fortsættes, når DDD ikke viste en side i tide
HJAELP_KIG = 30  # sekunder mellem at se efter, om den anden maskine er blevet ledig
HOLD = 10  # så mange varer læses og fjernes ad gangen
SEK_LAES, SEK_FJERN = 12, 60  # omtrentlig tid pr. vare uden og med flueben
ALLE = 1_000_000  # intet loft
LOFT_TRIN = ((0, 5), (5, 100), (20, ALLE))  # (så mange varer i ét job er gået godt, så mange må der tages)
ANTAL_VALG = (1, 5, 20, 50, 100, ALLE)
FASE_TEKST = {"foer": "Før sletning", "slettet": "Efter sletning", "tilbage": "Efter tilbagelægning"}
TJEK_FELTER = {"title": "navn", "description": "tekst", "metatitle": "søgetitel", "metadescription": "søgetekst",
               "sections_id": "sektion", "categories_id": "kategori", "brand_id": "mærke", "price": "pris"}
MAKS_SUMOFEJL = 2  # i et hold
MAKS_TJEK = 25  # varer i SUMOshop pr. tryk på "Tjek i SUMOshop"


class OprydningFejl(ValueError):
    pass


def _varer(n: int) -> str:
    return "1 vare" if n == 1 else f"{n} varer"


def _web(p: dict) -> str:
    """Varelistens webshop-tekst, når den kan være en del af navnet. Se KatalogVare.web."""
    return "" if p["webshop"] in JA_NEJ else p["webshop"]


def _i_hold(ider: list[int]) -> list[list[int]]:
    return [ider[i:i + HOLD] for i in range(0, len(ider), HOLD)]


def loft_efter(stoerste: int) -> int:
    """Loftet, når det største job, der er gået godt, havde så mange varer."""
    return next(loft for krav, loft in reversed(LOFT_TRIN) if stoerste >= krav)


def loft_visning(loft: int) -> dict:
    """Det, siderne skal bruge til at vise valget af antal, og hvad der åbner for det næste trin."""
    trin = next((k for k, l in LOFT_TRIN if l > loft), None) if loft > 1 else None
    return {"loft": loft, "naeste_trin_antal": trin, "naeste_loft": next((l for _, l in LOFT_TRIN if l > loft), None),
            "antal_valg": [(n, "Alle" if n == ALLE else str(n), n <= loft) for n in ANTAL_VALG], "ALLE": ALLE}


class WebshopOprydning:
    def __init__(self, data_dir: Path, robot: WebshopRobot, produkter: Produkter, sumo: SumoShop | None = None):
        self.db = Database(Path(data_dir) / "webshop_oprydning.db", SKEMA)
        self.kopier = Path(data_dir) / "webshop-kopier"
        self._robot = robot
        self._traad = threading.local()  # den tråd, der bruger den anden DDD-maskine, har sin egen robot
        self.natrobot, self.natrobot_klar = None, lambda: False  # sættes af app.py
        self.afbrudt: Exception | None = None  # den ene robot stødte på en afvigelse, så den anden stopper også
        self.fillaas = threading.Lock()
        self.produkter = produkter
        self.sumo = sumo if sumo and sumo.klar else None
        self.arbejder = threading.Lock()
        self.status_besked = ""  # fra seneste læsning i DDD
        self.efter_session = None  # sættes af natkørslen: (robot, fejl) efter hver læsning
        # Blev appen genstartet midt i en kørsel, skal det kunne ses, og kørslen skal kunne fortrydes.
        self.stop = False  # ejeren har trykket på Stop jobbet
        with self.db.forbindelse() as c:
            kolonner = {r["name"] for r in c.execute("PRAGMA table_info(koersel_vare)")}
            if "note" not in kolonner:
                c.execute("ALTER TABLE koersel_vare ADD COLUMN note TEXT NOT NULL DEFAULT ''")
            if "levnr" not in kolonner:
                c.execute("ALTER TABLE koersel_vare ADD COLUMN levnr INTEGER NOT NULL DEFAULT 0")
                c.execute("UPDATE koersel_vare SET levnr=(SELECT levnr FROM koersel k WHERE k.id=koersel_id)")
            if "ens" not in kolonner:
                c.execute("ALTER TABLE koersel_vare ADD COLUMN nr INTEGER NOT NULL DEFAULT 0")
                c.execute("ALTER TABLE koersel_vare ADD COLUMN ens INTEGER NOT NULL DEFAULT 1")
            if "web" not in kolonner:
                c.execute("ALTER TABLE koersel_vare ADD COLUMN web TEXT NOT NULL DEFAULT ''")
            if "krav" not in {r["name"] for r in c.execute("PRAGMA table_info(koersel)")}:
                c.execute("ALTER TABLE koersel ADD COLUMN krav TEXT NOT NULL DEFAULT 'stille'")
            c.execute("UPDATE koersel SET status='stoppet', besked=? WHERE status IN ('koerer', 'fortryder')", (GENSTARTET,))
            c.execute("UPDATE koersel SET status='fejl', besked='Appen blev genstartet under prøvekørslen.' "
                      "WHERE status='laeser'")
            self._ret_uden_flueben(c)

    @staticmethod
    def _ret_uden_flueben(c) -> None:
        """Indtil 22-12-2026 stod varer uden flueben som fjernet, selv om robotten ikke havde ændret noget."""
        ramt = [(r["id"], r["koersel_id"]) for r in c.execute("SELECT id, koersel_id, kopi FROM koersel_vare WHERE status='fjernet' "
                                                             "AND kopi IS NOT NULL") if not Flueben.fra_dict(json.loads(r["kopi"])).i_webshop]
        c.executemany("UPDATE koersel_vare SET status='uden' WHERE id=?", [(i,) for i, _ in ramt])
        c.executemany("UPDATE koersel SET status='tom', besked=? WHERE id=? AND status='faerdig' AND NOT EXISTS "
                      "(SELECT 1 FROM koersel_vare v WHERE v.koersel_id=koersel.id AND v.status<>'uden')",
                      [("Varerne havde intet webshop-flueben i forvejen. Intet er ændret i DDD.", k) for k in {k for _, k in ramt}])

    @property
    def robot(self):
        return getattr(self._traad, "robot", None) or self._robot

    @robot.setter
    def robot(self, robot) -> None:
        self._robot = robot

    def _er_hjaelper(self) -> bool:
        return getattr(self._traad, "robot", None) is not None

    def har_hjaelp(self) -> bool:
        return self.natrobot is not None and bool(self.natrobot_klar())

    def _fordel(self, hold: list, arbejde) -> None:
        """Udfører arbejde(h) for hvert hold. Når den anden DDD-maskine er ledig, tager den hold fra den samme kø.
        Går noget galt hos den ene, stopper begge. Et afvist login hos hjælperen standser ikke jobbet: holdet lægges tilbage."""
        koe, slut = deque(hold), threading.Event()

        def hjaelp():
            self._traad.robot, afvist = self.natrobot, 0
            while koe and not (slut.is_set() or self.stop or self.afbrudt):
                if not self.har_hjaelp():
                    slut.wait(HJAELP_KIG)
                    continue
                try:
                    h = koe.popleft()
                except IndexError:
                    return
                try:
                    arbejde(h)
                    afvist = 0
                except LoginKraevet as e:
                    koe.appendleft(h)
                    afvist += 1
                    log.warning("Oprydning: den anden DDD-maskine kunne ikke logge ind: %s", e)
                    if afvist == LOGIN_FORSOEG:
                        return
                    slut.wait(LOGIN_PAUSE)
                    continue
                except Exception as e:  # noqa: BLE001
                    self.afbrudt = self.afbrudt or e
                    return
                slut.wait(PAUSE if getattr(self.natrobot, "logget_af", True) else LOGIN_PAUSE)
        traad = threading.Thread(target=hjaelp, daemon=True) if self.natrobot and len(hold) > 1 else None
        if traad:
            traad.start()
        try:
            while True:
                try:
                    h = koe.popleft()
                except IndexError:
                    slut.set()
                    if traad:
                        traad.join()
                    if koe and not self.afbrudt:
                        continue
                    break
                arbejde(h)
                if koe:
                    self._vent(PAUSE)  # dagens rapport, en varemodtagelse eller nattens vareliste kan komme til i DDD
        except Exception as e:  # noqa: BLE001
            self.afbrudt = self.afbrudt or e
        finally:
            slut.set()
            if traad:
                traad.join()
        if self.afbrudt:
            raise self.afbrudt

    @property
    def koerer(self) -> bool:
        return self.arbejder.locked()

    def _i_baggrund(self, fn, *args) -> None:
        """Kaldes med låsen taget; slipper den, når arbejdet er færdigt."""
        def koer():
            try:
                fn(*args)
            finally:
                self.arbejder.release()
        threading.Thread(target=koer, daemon=True).start()

    def _tag_laas(self) -> None:
        if not self.arbejder.acquire(blocking=False):
            raise OprydningFejl("Robotten arbejder allerede. Vent, til den er færdig.")
        self.stop, self.afbrudt = False, None

    def _tjek_stop(self) -> None:
        if self.stop:
            raise OprydningFejl("Du stoppede jobbet.")
        if self.afbrudt:
            raise OprydningFejl("Den anden robot er stoppet.")

    def bed_om_stop(self, kid: int) -> None:
        """Robotten gør den vare færdig, den er i gang med, og rører ikke resten."""
        k = self.aktiv()
        if not k or k["id"] != kid or not self.koerer:
            raise OprydningFejl("Jobbet er ikke i gang længere.")
        self.stop = True

    @staticmethod
    def _fejltekst(e: Exception) -> str:
        if isinstance(e, (RobotFejl, OprydningFejl)):
            return str(e)
        log.error("Webshop-oprydning fejlede", exc_info=e)
        return f"Uventet fejl: {e}"

    # ---------- varerne ----------
    def varer(self, levnr: int, lager: str = "") -> list[dict]:
        """Leverandørens varer fra kataloget, med det seneste, appen selv har gjort ved dem."""
        with self.db.forbindelse() as c:
            sidst = {r["produkt_id"]: r["status"] for r in c.execute(
                "SELECT produkt_id, status FROM koersel_vare WHERE status IN ('fjernet','fortrudt','i_gang') ORDER BY id")}
        return [{**v, "sidst": sidst.get(v["id"])} for v in self.produkter.liste(levnr, lager=lager)]

    def valgbare(self, levnre=None) -> list[dict]:
        """Varerne, der med sikkerhed har flueben, og som kan vælges enkeltvis. levnre=None: hos alle leverandører."""
        ider = [v["id"] for v in self.produkter.til_oprydning(levnre) if v["kendt"]]
        return self.produkter.liste(ider=ider) if ider else []

    # ---------- læsning fra DDD (ændrer intet) ----------
    def laes_status(self, varer: list[dict], faerdig=None) -> None:
        """Læser "i webshoppen eller ej" og EAN for varerne i baggrunden."""
        self._start_laesning(varer, "Webshop-status og EAN er læst", self._laes_status, faerdig)

    def laes_datoer(self, varer: list[dict], faerdig=None) -> None:
        """Slår varerne op i DDD og gemmer datoerne for køb og salg."""
        self._start_laesning(varer, "Tal og datoer er læst", self._laes_datoer, faerdig)

    def _start_laesning(self, varer: list[dict], tekst: str, laes, faerdig) -> None:
        if not varer:
            raise OprydningFejl("Der er ingen varer, der mangler at blive læst.")
        self._tag_laas()
        self._i_baggrund(self._laesning, varer, tekst, laes, faerdig)

    def _laesning(self, varer: list[dict], tekst: str, laes, faerdig) -> None:
        pid = {KatalogVare(v["levnr"], v["vgr"], v["varenr"], v["dessin"], web=_web(v)): v["id"] for v in varer}
        self.status_besked = f"Læser {len(pid)} varer i DDD."
        laest, fejlet, gik_galt = [], [], None
        marker = (lambda p: self.produkter.saet_web(p, "fejl")) if laes == self._laes_status else (
            lambda p: self.produkter.saet_opslag(p, None))

        def fejl(vare, besked):
            log.warning("Læsning: %s", besked)
            fejlet.append(pid[vare])
        hjaelper = None
        if len(pid) > 1 and self.har_hjaelp():
            anden = dict(list(pid.items())[1::2])
            pid_her = {v: p for v, p in pid.items() if v not in anden}

            def hjaelp():
                self._traad.robot = self.natrobot
                try:
                    laes(anden, laest, fejl)
                except Exception as e:  # noqa: BLE001  varerne er stadig ulæste og tages igen senere
                    log.warning("Læsning på den anden DDD-maskine stoppede: %s", self._fejltekst(e))
            hjaelper = threading.Thread(target=hjaelp, daemon=True)
            hjaelper.start()
        else:
            pid_her = pid
        try:
            try:
                laes(pid_her, laest, fejl)
            finally:
                if hjaelper:
                    hjaelper.join()
            self.status_besked = f"{tekst} for {len(laest)} {'vare' if len(laest) == 1 else 'varer'}." + (
                f" {len(fejlet)} kunne ikke læses." if fejlet else "")
        except Exception as e:  # noqa: BLE001
            gik_galt = e
            self.status_besked = f"Læsningen stoppede efter {len(laest)} varer: {self._fejltekst(e)}"
        # Varer, der ikke kunne læses, går bag i køen og prøves igen om nogle dage. Ellers spærrer de for resten
        for p in fejlet if laest or getattr(self.robot, "logget_ind", False) else []:
            marker(p)
        if self.efter_session:
            self.efter_session(self.robot, gik_galt)
        if faerdig:
            faerdig(len(laest))

    def _laes_status(self, pid: dict, laest: list, fejl):
        def modtag(vare, f):
            self.produkter.saet_web(pid[vare], f.status, laest=True)
            laest.append(pid[vare])

        def modtag_ean(vare, raekker):
            try:
                self.produkter.saet_ean(pid[vare], raekker)
            except ValueError as e:
                log.warning("EAN: %s: %s", vare.navn, e)
        self.robot.laes_flueben(list(pid), modtag, fejl, modtag_ean)

    def _laes_datoer(self, pid: dict, laest: list, fejl):
        def modtag(vare, b):
            self.produkter.saet_opslag(pid[vare], b)
            laest.append(pid[vare])
        self.robot.slaa_op(list(pid), modtag, fejl)

    # ---------- loft ----------
    def loft(self) -> int:
        """1, indtil den første vares flueben er fjernet og kontrolleret i DDD. Derefter er der intet loft."""
        with self.db.forbindelse() as c:
            return ALLE if c.execute("SELECT 1 FROM koersel_vare WHERE status IN ('fjernet','fortrudt')").fetchone() else 1

    # ---------- prøvekørsel ----------
    def ryd_op(self, levnr: int, levnavn: str, produkt_id: list[int], antal: int, af: str, krav: str = STILLE) -> int:
        """Ejeren har sagt ja til at fjerne fluebenene på netop de varer. antal er det tal, ejeren sagde ja til.
        Robotten gemmer og kontrollerer kopien først og fjerner derefter fluebenene i samme job."""
        if antal != len(set(produkt_id)):
            raise OprydningFejl("Antallet af varer passer ikke med det, du sagde ja til. Intet er ændret i DDD. Vælg varerne igen.")
        return self.proev(levnr, levnavn, produkt_id, af, godkendt=True, krav=krav)

    def proev(self, levnr: int, levnavn: str, produkt_id: list[int], af: str, godkendt: bool = False, krav: str = STILLE) -> int:
        """Opretter en kørsel med de valgte varer, læser fluebenene og gemmer kopien. Ændrer intet i DDD,
        medmindre kørslen er godkendt på forhånd (se ryd_op). levnr=0: varer fra flere leverandører."""
        ider = list(dict.fromkeys(produkt_id))
        fundet = {p["id"]: p for p in self.produkter.liste(ider=ider) if not levnr or p["levnr"] == levnr}
        if not ider or len(fundet) != len(ider):
            raise OprydningFejl("Vælg mindst én vare fra listen.")
        varer = [fundet[i] for i in ider]
        if len(varer) > self.loft():
            raise OprydningFejl(f"Du har valgt {len(varer)} varer. Den første gang kan du kun vælge 1.")
        if krav != INTET and (dobbelt := [p for p in varer if p["ens"] > 1]):
            raise OprydningFejl(f"{dobbelt[0]['varenr']} {dobbelt[0]['dessin']} findes flere gange i DDD med samme navn. "
                                "Robotten kan ikke kende dem fra hinanden, så dem skal du tage i hånden.")
        plads = {p["id"]: self.produkter.plads(p["id"]) if p["ens"] > 1 else (0, 1) for p in varer}
        self._tag_laas()
        try:
            with self.db.transaktion() as c:
                kid = c.execute("INSERT INTO koersel (levnr, levnavn, status, oprettet, oprettet_af, godkendt, godkendt_af, krav) "
                                "VALUES (?,?,?,?,?,?,?,?)", (levnr, levnavn, "koerer" if godkendt else "laeser", nu_iso(), af, nu_iso() if godkendt else None,
                                                           af if godkendt else None, krav)).lastrowid
                c.executemany("INSERT INTO koersel_vare (koersel_id, levnr, vgr, varenr, dessin, produkt_id, paa_lager, varianter, nr, ens, web) "
                              "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                              [(kid, p["levnr"], p["vgr"], p["varenr"], p["dessin"], p["id"], int(p["paa_lager"]),
                                json.dumps([v["tekst"] for v in p["variantliste"]], ensure_ascii=False), *plads[p["id"]], _web(p)) for p in varer])
        except Exception:
            self.arbejder.release()
            raise
        self._i_baggrund(self._koer, kid)
        return kid

    def _koer(self, kid: int) -> None:
        """Hele jobbet, HOLD varer ad gangen: kopi, kontrol af kopien og, hvis ejeren har sagt ja, fjernelse."""
        k = self.koersel(kid)
        try:
            def arbejde(hold):
                self._laes_hold(kid, hold)
                if k["godkendt"]:
                    self._skift_hold(kid, hold, False)
            self._fordel(_i_hold([v["id"] for v in k["varer"]]), arbejde)
        except Exception as e:  # noqa: BLE001
            self._stoppet(kid, e)
            return
        if k["godkendt"]:
            self._afslut(kid)
        elif any(v["status"] == "kopieret" for v in self.koersel(kid)["varer"]):
            self._status(kid, "klar", "Kopien er gemt og læst igen. Intet er ændret i DDD endnu.")
        else:
            self._status(kid, "fejl", f"{self._noter(kid)} Intet er ændret i DDD.")

    def _noter(self, kid: int) -> str:
        noter = [v["note"] for v in self.koersel(kid)["varer"] if v["status"] == "sprunget"]
        return noter[0] if len(noter) == 1 else f"{len(noter)} varer blev sprunget over."

    def _stoppet(self, kid: int, e: Exception) -> None:
        antal = Counter(v["status"] for v in self.koersel(kid)["varer"])
        n, usikre = antal["fjernet"], antal["i_gang"]
        self._status(kid, "stoppet" if n or usikre else "fejl", f"{self._fejltekst(e)} " + (
            f"{_varer(n)} nåede at blive fjernet. " + (f"{_varer(usikre)} er usikker og skal tjekkes i DDD. " if usikre else "")
            + "Resten er ikke ændret." if n or usikre else "Intet er ændret i DDD."))

    def _laes_hold(self, kid: int, hold: list[int]) -> None:
        k = self.koersel(kid)
        varer = {}
        for v in k["varer"]:
            if v["id"] not in hold or v["status"] not in ("valgt", "kopieret"):
                continue
            nu = self.produkter.hent(v["produkt_id"])
            if not nu or nu["paa_lager"] and not v["paa_lager"] and k["krav"] != INTET:  # et stort job kan vare i dagevis
                self._spring_over(v["id"], "Varen er kommet på lager igen, siden du valgte den." if nu else "Varen findes ikke i kataloget længere.")
                continue
            varer[self._som_vare(v)] = v
        if not varer:
            return
        self._tjek_stop()

        def modtag(vare: KatalogVare, f: Flueben) -> None:
            self._tjek_stop()
            v, i_ddd = varer[vare], {"/".join(x for x in r[:2] if x).upper() for r in f.varianter}
            # DDD viser også størrelser, der aldrig har været handlet. De står ikke på varelisten.
            # Er der flere ens, kan de stå i en anden rækkefølge i DDD end i appen. De skal alle væk, så det er lige meget
            if v["ens"] == 1 and f.varianter and not {t.upper() for t in json.loads(v["varianter"])} <= i_ddd:
                self._spring_over(v["id"], f"{vare.navn}: farver og størrelser i DDD passer ikke med varelisten i appen. "
                                           "Indlæs en ny vareliste, og prøv igen.")
                return
            with self.db.forbindelse() as c:
                c.execute("UPDATE koersel_vare SET kopi=?, kopi_tid=?, status='kopieret' WHERE id=?",
                          (json.dumps(f.som_dict(), ensure_ascii=False), nu_iso(), v["id"]))
            self.produkter.saet_web(v["produkt_id"], f.status)

        def fejl(vare: KatalogVare, besked: str) -> None:
            self._tjek_stop()
            self._spring_over(varer[vare]["id"], besked)
            self.produkter.saet_web(varer[vare]["produkt_id"], "fejl")
        self._i_ddd(lambda: self.robot.laes_flueben(list(varer), modtag, fejl), any(v["status"] != "valgt" for v in k["varer"]))
        self._tjek_handel(varer, any(v["status"] != "valgt" for v in k["varer"]), k["krav"])
        with self.fillaas:
            self._gem_kopifil(kid)
            self._tjek_kopi(kid, hold)

    def _tjek_handel(self, varer: dict, igen: bool, krav: str) -> None:
        """Slår lager, køb og salg op i DDD lige nu for varerne med flueben og springer dem over, der ikke har ligget stille i 13 måneder.
        Skal hele leverandøren ud, betyder lager og handel ikke noget."""
        if krav == INTET:
            return
        with self.db.forbindelse() as c:
            kopieret = {r["id"] for r in c.execute("SELECT id, kopi FROM koersel_vare WHERE status='kopieret' AND id IN (SELECT value FROM json_each(?))",
                                                   (json.dumps([v["id"] for v in varer.values()]),)) if Flueben.fra_dict(json.loads(r["kopi"])).i_webshop}
        mangler = {vare: v for vare, v in varer.items() if v["id"] in kopieret}
        if not mangler:
            return
        self._tjek_stop()

        def modtag(vare, b) -> None:
            self._tjek_stop()
            v = mangler.pop(vare)
            self.produkter.saet_opslag(v["produkt_id"], b)
            if grund := nylig_handel(b, krav):
                self._spring_over(v["id"], f"{grund} Fluebenet er ikke fjernet.")
        alle = list(mangler)
        self._i_ddd(lambda: self.robot.slaa_op([v for v in alle if v in mangler], modtag, lambda vare, besked: self._tjek_stop()), igen)
        for v in mangler.values():  # kunne ikke slås op
            self._spring_over(v["id"], "Lager, køb og salg kunne ikke læses i DDD. Fluebenet er ikke fjernet.")

    def _spring_over(self, vid: int, note: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE koersel_vare SET status='sprunget', note=?, aendret=? WHERE id=?", (note, nu_iso(), vid))

    def _vent(self, sekunder: float) -> None:
        slut = time.time() + sekunder
        while time.time() < slut:
            self._tjek_stop()
            time.sleep(0.5)

    def _i_ddd(self, fn, igen: bool = False) -> None:
        """igen: jobbet er godt i gang, så et afvist login prøves igen, når DDD har sluppet brugeren."""
        igen = igen and not self._er_hjaelper()  # hjælperen giver holdet videre i stedet
        forsoeg, pauser = 0, list(FORBI_PAUSER)
        while True:
            try:
                fn()
            except Exception as e:
                self._meld(e)
                if isinstance(e, FORBIGAAENDE) and pauser:  # fn kan altid tages forfra: det, der er gjort, bliver kun læst igen
                    log.warning("Oprydning: %s Robotten logger ind igen om %s sekunder og fortsætter", str(e).splitlines()[0], pauser[0])
                    self._vent(pauser.pop(0))
                    continue
                if not isinstance(e, LoginKraevet) or not igen or forsoeg == LOGIN_FORSOEG - 1:
                    raise
                forsoeg += 1
                self._vent(LOGIN_PAUSE)
                continue
            self._meld(None)
            return

    def _meld(self, fejl: Exception | None) -> None:
        """Fortæller DDD-tjenesten, hvordan login og log af gik, så DDD-brugeren ikke låses af nye forsøg."""
        if self.efter_session and not self._er_hjaelper():
            self.efter_session(self.robot, fejl)

    # ---------- kopi ----------
    def kopifil(self, kid: int) -> Path:
        return self.kopier / f"koersel-{kid}.json"

    def _kopi_indhold(self, kid: int, hold: list[int] | None = None) -> dict:
        k = self.koersel(kid)
        return {"koersel": kid, "levnr": k["levnr"], "leverandoer": k["levnavn"],
                "varer": [{"levnr": v["levnr"], "vgr": v["vgr"], "varenr": v["varenr"], "dessin": v["dessin"], "nr": v["nr"], "ens": v["ens"], "laest": v["kopi_tid"],
                           "flueben": v["kopi"]} for v in k["varer"] if v["status"] not in ("valgt", "sprunget")
                          and (hold is None or v["id"] in hold)]}

    def _gem_kopifil(self, kid: int) -> None:
        self.kopier.mkdir(parents=True, exist_ok=True)
        tmp = self.kopifil(kid).with_suffix(".tmp")
        tmp.write_text(json.dumps(self._kopi_indhold(kid), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.kopifil(kid))

    def _tjek_kopi(self, kid: int, hold: list[int] | None = None) -> None:
        """Kopien skal findes for alle de læste varer, og filen skal kunne læses og være ens med databasen."""
        indhold = self._kopi_indhold(kid, hold)
        if any(v["flueben"] is None for v in indhold["varer"]):
            raise OprydningFejl("Der mangler en kopi af mindst én vare. Intet er ændret i DDD.")
        try:
            fil = json.loads(self.kopifil(kid).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise OprydningFejl("Kopifilen kunne ikke læses. Intet er ændret i DDD.") from e
        # Med hold: kun dem. Den anden robot kan være i gang med at gemme sine
        if fil != indhold if hold is None else any(v not in fil.get("varer", []) for v in indhold["varer"]):
            raise OprydningFejl("Kopifilen passer ikke med databasen. Intet er ændret i DDD.")

    # ---------- fjern og fortryd ----------
    @staticmethod
    def _som_vare(v: dict) -> KatalogVare:
        return KatalogVare(v["levnr"], v["vgr"], v["varenr"], v["dessin"], v["nr"], v["ens"], v["web"])

    def godkend(self, kid: int, antal: int, af: str) -> None:
        """Ejerens ja til netop denne kørsel. antal er det tal, ejeren selv har skrevet."""
        self._tag_laas()
        try:
            k = self.koersel(kid)
            if not k or k["status"] != "klar":
                raise OprydningFejl("Kørslen er ikke klar til godkendelse.")
            if antal != sum(v["status"] == "kopieret" for v in k["varer"]):
                raise OprydningFejl("Antallet af varer passer ikke med det, du sagde ja til. Intet er ændret i DDD.")
            self._tjek_kopi(kid)
            with self.db.forbindelse() as c:
                c.execute("UPDATE koersel SET status='koerer', besked='', godkendt=?, godkendt_af=? WHERE id=?",
                          (nu_iso(), af, kid))
        except Exception:
            self.arbejder.release()
            raise
        self._i_baggrund(self._fjern, kid)

    def fortryd(self, kid: int, af: str, vid: int | None = None) -> None:
        """Lægger alle kørslens varer tilbage, eller kun én af dem (vid)."""
        self._tag_laas()
        try:
            k = self.koersel(kid)
            if not k or k["status"] not in ("faerdig", "stoppet") or not any(
                    v["status"] in ("fjernet", "i_gang") and vid in (None, v["id"]) for v in k["varer"]):
                raise OprydningFejl("Der er intet at føre tilbage i denne kørsel.")
            with self.db.forbindelse() as c:
                c.execute("UPDATE koersel SET status='fortryder', besked='', fortrudt=?, fortrudt_af=? WHERE id=?",
                          (nu_iso(), af, kid))
        except Exception:
            self.arbejder.release()
            raise
        self._i_baggrund(self._tilbage, kid, vid)

    def _fjern(self, kid: int) -> None:
        """Efter en prøvekørsel: fjerner fluebenene på de varer, der er kopi af."""
        k = self.koersel(kid)
        ider = [v["id"] for v in k["varer"] if v["status"] == "kopieret"]
        try:
            def arbejde(hold):  # prøvekørslen kan være gammel, så lager og handel slås op igen
                self._tjek_handel({self._som_vare(v): v for v in self.koersel(kid)["varer"] if v["id"] in hold}, True, k["krav"])
                self._skift_hold(kid, hold, False)
            self._fordel(_i_hold(ider), arbejde)
        except Exception as e:  # noqa: BLE001
            self._stoppet(kid, e)
            return
        self._afslut(kid)

    def _afslut(self, kid: int) -> None:
        antal = Counter(v["status"] for v in self.koersel(kid)["varer"])
        n, uden, sprunget = antal["fjernet"], antal["uden"], antal["sprunget"]
        rest = (f" {_varer(uden)} havde intet flueben i forvejen." if uden else "") + (
            f" {_varer(sprunget)} blev sprunget over og er ikke ændret." if sprunget else "")
        if n:
            self._status(kid, "faerdig", f"{_varer(n)} er fjernet fra webshoppen og kontrolleret i DDD.{rest}")
        elif uden:
            self._status(kid, "tom", f"{'Varen' if uden == 1 else 'Varerne'} havde intet webshop-flueben i forvejen. Intet er ændret i DDD."
                         + (f" {_varer(sprunget)} blev sprunget over." if sprunget else ""))
        else:
            self._status(kid, "fejl", f"{self._noter(kid)} Intet er ændret i DDD.")

    def _tilbage(self, kid: int, kun: int | None) -> None:
        ider = [v["id"] for v in self.koersel(kid)["varer"] if v["status"] in ("fjernet", "i_gang") and kun in (None, v["id"])]
        try:
            self._fordel(_i_hold(ider), lambda hold: self._skift_hold(kid, hold, True))
        except Exception as e:  # noqa: BLE001
            self._status(kid, "stoppet", self._fejltekst(e))
            return
        rest = any(v["status"] in ("fjernet", "i_gang") for v in self.koersel(kid)["varer"])
        self._status(kid, "faerdig" if rest else "fortrudt", f"{_varer(len(ider))} er lagt tilbage, som de stod i kopien, og kontrolleret i DDD."
                     if len(ider) != 1 else "1 vare er lagt tilbage, som den stod i kopien, og kontrolleret i DDD.")

    def _skift_hold(self, kid: int, hold: list[int], tilbage: bool) -> None:
        """Fjerner fluebenene på holdets varer eller lægger dem tilbage efter kopien."""
        ids, maal, opgaver = {}, {}, []
        for v in self.koersel(kid)["varer"]:
            if v["id"] not in hold or v["status"] not in (("fjernet", "i_gang") if tilbage else ("kopieret",)):
                continue
            vare, kopi = self._som_vare(v), Flueben.fra_dict(v["kopi"])
            if not tilbage and not kopi.i_webshop:
                self._varestatus(v["id"], "uden")
                continue
            ids[vare], maal[vare] = v, kopi if tilbage else kopi.uden_webshop()
            # En vare, robotten stoppede midt i, kan stå halvt ændret. Den føres tilbage uden krav om, hvordan den står.
            forventet = (None if v["status"] == "i_gang" else kopi.uden_webshop()) if tilbage else kopi
            opgaver.append((vare, forventet, maal[vare]))
        if not opgaver:
            return
        self._tjek_stop()

        def foer(vare):
            self._tjek_stop()
            self._varestatus(ids[vare]["id"], "i_gang")

        def efter(vare):
            self._varestatus(ids[vare]["id"], "fortrudt" if tilbage else "fjernet")
            self.produkter.saet_web(ids[vare]["produkt_id"], maal[vare].status)
        if not tilbage:
            try:
                fejler = self._gem_tjek(kid, "foer", produkter=[v["produkt_id"] for v in ids.values()])
            except SumoFejl as e:
                raise OprydningFejl(f"Varens tekst og billede kunne ikke gemmes fra SUMOshop: {e}") from e
            for vare, v in ids.items():
                if fejler and fejler & set(self.produkter.sumo_varer(v["produkt_id"])):
                    self._spring_over(v["id"], "Varens tekst og billede kunne ikke gemmes, for SUMOshop fejler på varen. Fluebenet er ikke fjernet.")
                    opgaver = [o for o in opgaver if o[0] != vare]
            if not opgaver:
                return

        def sprunget(vare, besked):
            self._spring_over(ids[vare]["id"], besked)
            self.produkter.saet_web(ids[vare]["produkt_id"], "fejl")
        # Kan en vare ikke lægges tilbage, skal jobbet stoppe, så det bliver set
        self._i_ddd(lambda: self.robot.saet_flueben(opgaver, foer, efter, *([] if tilbage else [sprunget])), True)

    def _varestatus(self, vid: int, status: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE koersel_vare SET status=?, aendret=? WHERE id=?", (status, nu_iso(), vid))

    def _status(self, kid: int, status: str, besked: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE koersel SET status=?, besked=?, faerdig=? WHERE id=?", (status, besked, nu_iso(), kid))

    # ---------- tjek i SUMOshop (læser kun) ----------
    def _sumo_id(self, k: dict) -> list[int]:
        return list(dict.fromkeys(i for v in k["varer"] for i in self.produkter.sumo_varer(v["produkt_id"])))

    def kan_tjekkes(self, k: dict) -> bool:
        return bool(self.sumo and k["status"] in ("faerdig", "stoppet", "fortrudt") and self._sumo_id(k))

    def _gem_tjek(self, kid: int, fase: str, maks: int | None = None, produkter: list[int] | None = None) -> set[int]:
        """Returnerer de SUMOshop-varer, som SUMOshop selv fejler på (som 1184 den 23-12-2026)."""
        fejler: set[int] = set()
        if not self.sumo:
            return fejler
        ud = {}
        numre = self._sumo_id(self.koersel(kid)) if produkter is None else list(dict.fromkeys(
            i for p in produkter for i in self.produkter.sumo_varer(p)))
        for i in numre[:maks]:
            try:
                vare = self.sumo.vare(i)
            except ServerFejl:
                fejler.add(i)
                if len(fejler) > MAKS_SUMOFEJL:  # så er det ikke bare en enkelt vare
                    raise
                continue
            ud[i] = {"vare": vare, "billede": self.sumo.billedsti(i) if vare else ""}
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO webshop_tjek (koersel_id, tid, fase, indhold) VALUES (?,?,?,?)",
                      (kid, nu_iso(), fase, json.dumps(ud, ensure_ascii=False)))
        return fejler

    def tjek_webshop(self, kid: int) -> None:
        """Slår varerne op i SUMOshop, så det kan ses, om tekst og billede stadig er der."""
        k = self.koersel(kid)
        if not k or not self.kan_tjekkes(k):
            raise OprydningFejl("Varen findes ikke i SUMOshop, eller jobbet er ikke færdigt.")
        try:
            self._gem_tjek(kid, "tilbage" if k["status"] == "fortrudt" else "slettet", MAKS_TJEK)
        except SumoFejl as e:
            raise OprydningFejl(str(e)) from e

    def tjek_liste(self, kid: int) -> list[dict]:
        """Hvert tjek sammenlignet med, hvordan varen stod i SUMOshop før sletningen."""
        with self.db.forbindelse() as c:
            alle = [(r["tid"], r["fase"], json.loads(r["indhold"])) for r in c.execute(
                "SELECT * FROM webshop_tjek WHERE koersel_id=? ORDER BY id", (kid,))]
        # Hvert hold har sin egen læsning fra før sletningen. De vises som én
        ud, foer = [], {i: x for _, fase, indhold in alle if fase == "foer" for i, x in indhold.items()}
        if foer:
            alle = [(next(t for t, f, _ in alle if f == "foer"), "foer", dict(list(foer.items())[:MAKS_TJEK])),
                    *(x for x in alle if x[1] != "foer")]
        for tid, fase, indhold in alle:
            linjer = []
            for i, x in indhold.items():
                v, f = x["vare"], foer.get(i) or {"vare": None, "billede": ""}
                aendret = [t for n, t in TJEK_FELTER.items() if v and f["vare"] and (v.get(n) or "") != (f["vare"].get(n) or "")]
                linjer.append({"id": int(i), "findes": bool(v), "vises": bool(v) and v.get("enabled") in (True, 1, "true", "1"),
                               "titel": (v or f["vare"] or {}).get("title") or f"Vare {i}", "billede": bool(x["billede"]),
                               "ens": bool(v and f["vare"]) and not aendret and x["billede"] == f["billede"], "aendret": aendret,
                               "billede_foer": bool(f["billede"])})
            ud.append({"tid": tid, "fase": fase, "tekst": FASE_TEKST[fase], "linjer": linjer})
        return ud

    # ---------- visning ----------
    def aktiv(self) -> dict | None:
        """Den kørsel, robotten arbejder på lige nu."""
        with self.db.forbindelse() as c:
            r = c.execute("SELECT id FROM koersel WHERE status IN ('laeser','koerer','fortryder') ORDER BY id DESC").fetchone()
        return self.koersel(r["id"]) if r else None

    def koersel(self, kid: int) -> dict | None:
        with self.db.forbindelse() as c:
            k = c.execute("SELECT * FROM koersel WHERE id=?", (kid,)).fetchone()
            if not k:
                return None
            varer = [dict(v) for v in c.execute("SELECT * FROM koersel_vare WHERE koersel_id=? ORDER BY id", (kid,))]
        for v in varer:
            v["kopi"] = json.loads(v["kopi"]) if v["kopi"] else None
        return {**dict(k), "varer": varer, "kan_tilbage": k["status"] in ("faerdig", "stoppet") and any(
            v["status"] in ("fjernet", "i_gang") for v in varer)}

    def koersler(self) -> list[dict]:
        with self.db.forbindelse() as c:
            ids = [r["id"] for r in c.execute("SELECT id FROM koersel ORDER BY id DESC LIMIT 30")]
        return [self.koersel(i) for i in ids]
