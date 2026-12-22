"""Webshop-oprydning: fjern webshop-fluebenene på varer i DDD, med kopi og fortryd.

Reglerne (Brian 21-12-2026): Der køres aldrig bare en stor kørsel. Webshoppen har ingen anden backup, så:
  1. Varerne vælges fra kataloget (DDD's vareliste). Det ændrer intet i DDD.
  2. En prøvekørsel læser fluebenene på de valgte varer og gemmer dem som kopi, både i databasen og som fil.
     Filen læses igen, før kørslen kan godkendes.
  3. Ejeren godkender netop de varer: enten før kopien tages ("Slet webshop-artikler i DDD") eller efter en prøvekørsel.
     Uden en kontrolleret kopi ændres intet. Lige før en vare ændres, skal DDD stadig passe med kopien.
  4. Efter hver vare læses DDD igen. Ved den første afvigelse stopper robotten.
  5. "Fortryd kørsel" sætter hvert flueben tilbage, som det stod i kopien.
Loftet over antal varer pr. kørsel er 1, indtil én vare er fjernet og ført tilbage igen, og ejeren har set på
hjemmesiden, at varen kom tilbage med tekst og billeder. Derefter er det 5. Når en kørsel med mindst 5 varer er gået godt, er det
100, og efter en med mindst 20 er der intet loft. Varer uden flueben tæller ikke med, for dér har robotten intet ændret.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from ..db import Database, nu_iso
from ..integrationer.sumoshop import SumoFejl, SumoShop
from .produkter import Produkter
from .robot import RobotFejl
from .webshop_robot import Flueben, KatalogVare, WebshopRobot

log = logging.getLogger(__name__)

SKEMA = """
CREATE TABLE IF NOT EXISTS koersel (
    id INTEGER PRIMARY KEY, levnr INTEGER NOT NULL, levnavn TEXT NOT NULL, status TEXT NOT NULL,
    besked TEXT NOT NULL DEFAULT '', oprettet TEXT NOT NULL, oprettet_af TEXT NOT NULL,
    godkendt TEXT, godkendt_af TEXT, faerdig TEXT, fortrudt TEXT, fortrudt_af TEXT,
    hjemmeside_ok TEXT);
CREATE TABLE IF NOT EXISTS koersel_vare (
    id INTEGER PRIMARY KEY, koersel_id INTEGER NOT NULL REFERENCES koersel(id), vgr INTEGER NOT NULL,
    varenr TEXT NOT NULL, dessin TEXT NOT NULL, produkt_id INTEGER NOT NULL, paa_lager INTEGER NOT NULL,
    varianter TEXT NOT NULL, kopi TEXT, kopi_tid TEXT, status TEXT NOT NULL DEFAULT 'valgt', aendret TEXT);
CREATE TABLE IF NOT EXISTS webshop_tjek (  -- varerne, som de stod i SUMOshop før sletningen og ved hvert senere tjek
    id INTEGER PRIMARY KEY, koersel_id INTEGER NOT NULL REFERENCES koersel(id), tid TEXT NOT NULL,
    fase TEXT NOT NULL, indhold TEXT NOT NULL);
"""

STATUS_TEKST = {"laeser": "Prøvekørsel i gang", "klar": "Prøven er færdig, intet er slettet", "koerer": "Robotten fjerner",
                "faerdig": "Fjernet fra webshoppen", "tom": "Der var intet at fjerne", "stoppet": "Stoppet", "fortryder": "Robotten lægger tilbage",
                "fortrudt": "Lagt tilbage i webshoppen", "fejl": "Stoppet, intet er slettet"}
VARE_TEKST = {"valgt": "Ikke læst", "kopieret": "Kopi gemt, ikke slettet", "i_gang": "Usikker: tjek varen i DDD",
              "fjernet": "Fjernet fra webshoppen", "fortrudt": "Lagt tilbage", "uden": "Havde intet flueben i forvejen"}
ALLE = 1_000_000  # intet loft
LOFT_TRIN = ((0, 5), (5, 100), (20, ALLE))  # (så mange varer i ét job er gået godt, så mange må der tages)
ANTAL_VALG = (1, 5, 20, 50, 100, ALLE)
FASE_TEKST = {"foer": "Før sletning", "slettet": "Efter sletning", "tilbage": "Efter tilbagelægning"}
TJEK_FELTER = {"title": "navn", "description": "tekst", "metatitle": "søgetitel", "metadescription": "søgetekst",
               "sections_id": "sektion", "categories_id": "kategori", "brand_id": "mærke", "price": "pris"}
MAKS_TJEK = 25  # varer i SUMOshop pr. tryk på "Tjek i SUMOshop"


class OprydningFejl(ValueError):
    pass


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
        self.robot = robot
        self.produkter = produkter
        self.sumo = sumo if sumo and sumo.klar else None
        self.arbejder = threading.Lock()
        self.status_besked = ""  # fra seneste læsning i DDD
        self.efter_session = None  # sættes af natkørslen: (robot, fejl) efter hver læsning
        # Blev appen genstartet midt i en kørsel, skal det kunne ses, og kørslen skal kunne fortrydes.
        with self.db.forbindelse() as c:
            c.execute("UPDATE koersel SET status='stoppet', besked='Appen blev genstartet, mens robotten arbejdede.' "
                      "WHERE status IN ('koerer', 'fortryder')")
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
        pid = {KatalogVare(v["levnr"], v["vgr"], v["varenr"], v["dessin"]): v["id"] for v in varer}
        self.status_besked = f"Læser {len(pid)} varer i DDD."
        laest, fejlet, gik_galt = [], [], None
        marker = (lambda p: self.produkter.saet_web(p, "fejl")) if laes == self._laes_status else (
            lambda p: self.produkter.saet_opslag(p, None))

        def fejl(vare, besked):
            log.warning("Læsning: %s", besked)
            fejlet.append(pid[vare])
        try:
            laes(pid, laest, fejl)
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
        with self.db.forbindelse() as c:
            stoerste = c.execute("SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM koersel k JOIN koersel_vare v ON v.koersel_id=k.id WHERE "
                                 "k.status IN ('faerdig','fortrudt') AND v.status IN ('fjernet','fortrudt') GROUP BY k.id)").fetchone()[0]
            proevet = c.execute("SELECT 1 FROM koersel_vare v JOIN koersel k ON k.id=v.koersel_id "
                                "WHERE k.status='fortrudt' AND v.status='fortrudt' AND k.hjemmeside_ok IS NOT NULL").fetchone()
        return loft_efter(stoerste or 0) if proevet else 1

    def bekraeft_hjemmeside(self, kid: int) -> None:
        """Ejeren har set, at varen er tilbage på livogstiil.dk med tekst, billeder og kategori."""
        with self.db.forbindelse() as c:
            if not c.execute("UPDATE koersel SET hjemmeside_ok=? WHERE id=? AND status='fortrudt'",
                             (nu_iso(), kid)).rowcount:
                raise OprydningFejl("Kørslen er ikke ført tilbage endnu.")

    # ---------- prøvekørsel ----------
    def ryd_op(self, levnr: int, levnavn: str, produkt_id: list[int], antal: int, af: str) -> int:
        """Ejeren har sagt ja til at fjerne fluebenene på netop de varer. antal er det tal, ejeren sagde ja til.
        Robotten gemmer og kontrollerer kopien først og fjerner derefter fluebenene i samme job."""
        if antal != len(set(produkt_id)):
            raise OprydningFejl("Antallet af varer passer ikke med det, du sagde ja til. Intet er ændret i DDD. Vælg varerne igen.")
        return self.proev(levnr, levnavn, produkt_id, af, godkendt=True)

    def proev(self, levnr: int, levnavn: str, produkt_id: list[int], af: str, godkendt: bool = False) -> int:
        """Opretter en kørsel med de valgte varer, læser fluebenene og gemmer kopien. Ændrer intet i DDD,
        medmindre kørslen er godkendt på forhånd (se ryd_op)."""
        varer = [p for p in (self.produkter.hent(i) for i in dict.fromkeys(produkt_id)) if p and p["levnr"] == levnr]
        if not varer or len(varer) != len(set(produkt_id)):
            raise OprydningFejl("Vælg mindst én vare fra listen.")
        if len(varer) > self.loft():
            raise OprydningFejl(f"Du har valgt {len(varer)} varer. Lige nu må en kørsel højst have {self.loft()}.")
        if (dobbelt := [p for p in varer if p["ens"] > 1]):
            raise OprydningFejl(f"{dobbelt[0]['varenr']} {dobbelt[0]['dessin']} findes flere gange i DDD med samme navn. "
                                "Robotten kan ikke kende dem fra hinanden, så dem skal du tage i hånden.")
        self._tag_laas()
        try:
            with self.db.transaktion() as c:
                kid = c.execute("INSERT INTO koersel (levnr, levnavn, status, oprettet, oprettet_af, godkendt, godkendt_af) "
                                "VALUES (?,?,?,?,?,?,?)", (levnr, levnavn, "laeser", nu_iso(), af, nu_iso() if godkendt else None,
                                                           af if godkendt else None)).lastrowid
                c.executemany("INSERT INTO koersel_vare (koersel_id, vgr, varenr, dessin, produkt_id, paa_lager, varianter) "
                              "VALUES (?,?,?,?,?,?,?)",
                              [(kid, p["vgr"], p["varenr"], p["dessin"], p["id"], int(p["paa_lager"]),
                                json.dumps([v["tekst"] for v in p["variantliste"]], ensure_ascii=False)) for p in varer])
        except Exception:
            self.arbejder.release()
            raise
        self._i_baggrund(self._proev, kid)
        return kid

    def _proev(self, kid: int) -> None:
        k = self.koersel(kid)
        ids = {self._som_vare(k, v): v["id"] for v in k["varer"]}
        produkt = {self._som_vare(k, v): v["produkt_id"] for v in k["varer"]}
        ventet = {self._som_vare(k, v): json.loads(v["varianter"]) for v in k["varer"]}

        def modtag(vare: KatalogVare, f: Flueben) -> None:
            i_ddd = sorted("/".join(x for x in v[:2] if x).upper() for v in f.varianter)
            # DDD viser også størrelser, der aldrig har været handlet. De står ikke på varelisten.
            if f.varianter and not {t.upper() for t in ventet[vare]} <= set(i_ddd):
                raise OprydningFejl(f"{vare.navn}: farver og størrelser i DDD passer ikke med varelisten i appen. "
                                    "Indlæs en ny vareliste, og prøv igen.")
            with self.db.forbindelse() as c:
                c.execute("UPDATE koersel_vare SET kopi=?, kopi_tid=?, status='kopieret' WHERE id=?",
                          (json.dumps(f.som_dict(), ensure_ascii=False), nu_iso(), ids[vare]))
            self.produkter.saet_web(produkt[vare], f.status)
        try:
            self.robot.laes_flueben(list(ids), modtag)
            self._gem_kopifil(kid)
            self._tjek_kopi(kid)
        except Exception as e:  # noqa: BLE001
            self._status(kid, "fejl", f"{self._fejltekst(e)} Intet er ændret i DDD.")
            self._meld(e)
            return
        self._meld(None)
        if k["godkendt"]:
            self._status(kid, "koerer", "Kopien er gemt og kontrolleret.")
            self._udfoer(kid, False)
            return
        self._status(kid, "klar", "Kopien er gemt og læst igen. Intet er ændret i DDD endnu.")

    def _meld(self, fejl: Exception | None) -> None:
        """Fortæller DDD-tjenesten, hvordan login og log af gik, så DDD-brugeren ikke låses af nye forsøg."""
        if self.efter_session:
            self.efter_session(self.robot, fejl)

    # ---------- kopi ----------
    def kopifil(self, kid: int) -> Path:
        return self.kopier / f"koersel-{kid}.json"

    def _kopi_indhold(self, kid: int) -> dict:
        k = self.koersel(kid)
        return {"koersel": kid, "levnr": k["levnr"], "leverandoer": k["levnavn"],
                "varer": [{"vgr": v["vgr"], "varenr": v["varenr"], "dessin": v["dessin"], "laest": v["kopi_tid"],
                           "flueben": v["kopi"]} for v in k["varer"]]}

    def _gem_kopifil(self, kid: int) -> None:
        self.kopier.mkdir(parents=True, exist_ok=True)
        tmp = self.kopifil(kid).with_suffix(".tmp")
        tmp.write_text(json.dumps(self._kopi_indhold(kid), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.kopifil(kid))

    def _tjek_kopi(self, kid: int) -> None:
        """Kopien skal findes for alle varer, og filen skal kunne læses og være ens med databasen."""
        indhold = self._kopi_indhold(kid)
        if not indhold["varer"] or any(v["flueben"] is None for v in indhold["varer"]):
            raise OprydningFejl("Der mangler en kopi af mindst én vare. Intet er ændret i DDD.")
        try:
            fil = json.loads(self.kopifil(kid).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise OprydningFejl("Kopifilen kunne ikke læses. Intet er ændret i DDD.") from e
        if fil != indhold:
            raise OprydningFejl("Kopifilen passer ikke med databasen. Intet er ændret i DDD.")

    # ---------- fjern og fortryd ----------
    @staticmethod
    def _som_vare(k: dict, v: dict) -> KatalogVare:
        return KatalogVare(k["levnr"], v["vgr"], v["varenr"], v["dessin"])

    def godkend(self, kid: int, antal: int, af: str) -> None:
        """Ejerens ja til netop denne kørsel. antal er det tal, ejeren selv har skrevet."""
        self._tag_laas()
        try:
            k = self.koersel(kid)
            if not k or k["status"] != "klar":
                raise OprydningFejl("Kørslen er ikke klar til godkendelse.")
            if antal != len(k["varer"]):
                raise OprydningFejl(f"Skriv tallet {len(k['varer'])} for at godkende. Intet er ændret i DDD.")
            if len(k["varer"]) > self.loft():
                raise OprydningFejl(f"En kørsel må højst have {self.loft()} varer lige nu.")
            self._tjek_kopi(kid)
            with self.db.forbindelse() as c:
                c.execute("UPDATE koersel SET status='koerer', besked='', godkendt=?, godkendt_af=? WHERE id=?",
                          (nu_iso(), af, kid))
        except Exception:
            self.arbejder.release()
            raise
        self._i_baggrund(self._udfoer, kid, False)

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
        self._i_baggrund(self._udfoer, kid, True, vid)

    def _udfoer(self, kid: int, tilbage: bool, kun: int | None = None) -> None:
        k = self.koersel(kid)
        vaelg = ("fjernet", "i_gang") if tilbage else ("kopieret",)
        ids, maal, opgaver = {}, {}, []
        for v in k["varer"]:
            if v["status"] not in vaelg or kun not in (None, v["id"]):
                continue
            vare, kopi = self._som_vare(k, v), Flueben.fra_dict(v["kopi"])
            if not tilbage and not kopi.i_webshop:
                self._varestatus(v["id"], "uden")
                continue
            ids[vare] = v
            maal[vare] = kopi if tilbage else kopi.uden_webshop()
            opgaver.append((vare, kopi.uden_webshop(), kopi) if tilbage else (vare, kopi, kopi.uden_webshop()))

        uden = sum(v["status"] == "uden" for v in self.koersel(kid)["varer"])
        if not opgaver:
            self._status(kid, "tom", f"{'Varen' if uden == 1 else 'Varerne'} havde intet webshop-flueben i forvejen. Intet er ændret i DDD.")
            return

        def foer(vare):
            self._varestatus(ids[vare]["id"], "i_gang")

        def efter(vare):
            self._varestatus(ids[vare]["id"], "fortrudt" if tilbage else "fjernet")
            self.produkter.saet_web(ids[vare]["produkt_id"], maal[vare].status)
        try:
            if not tilbage:
                try:
                    self._gem_tjek(kid, "foer")
                except SumoFejl as e:
                    raise OprydningFejl(f"Varens tekst og billede kunne ikke gemmes fra SUMOshop: {e} Intet er ændret i DDD.") from e
            if tilbage:
                # En vare, robotten stoppede midt i, kan stå halvt ændret. Den føres tilbage uden krav om, hvordan den står.
                self.robot.saet_flueben([(v, None if ids[v]["status"] == "i_gang" else f, m) for v, f, m in opgaver],
                                        foer, efter)
            else:
                self.robot.saet_flueben(opgaver, foer, efter)
        except Exception as e:  # noqa: BLE001
            self._status(kid, "stoppet", self._fejltekst(e))
            self._meld(e)
            return
        self._meld(None)
        rest = any(v["status"] in ("fjernet", "i_gang") for v in self.koersel(kid)["varer"])
        self._status(kid, "fortrudt" if tilbage and not rest else "faerdig",
                     f"{len(opgaver)} {'vare' if len(opgaver) == 1 else 'varer'} er "
                     f"{'lagt tilbage, som de stod i kopien,' if tilbage else 'fjernet fra webshoppen'} og kontrolleret i DDD."
                     + (f" {uden} {'vare' if uden == 1 else 'varer'} havde intet flueben i forvejen." if uden and not tilbage else ""))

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

    def _gem_tjek(self, kid: int, fase: str, maks: int | None = None) -> None:
        if not self.sumo:
            return
        ud = {}
        for i in self._sumo_id(self.koersel(kid))[:maks]:
            vare = self.sumo.vare(i)
            ud[i] = {"vare": vare, "billede": self.sumo.billedsti(i) if vare else ""}
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO webshop_tjek (koersel_id, tid, fase, indhold) VALUES (?,?,?,?)",
                      (kid, nu_iso(), fase, json.dumps(ud, ensure_ascii=False)))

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
        ud, foer = [], {}
        for tid, fase, indhold in alle:
            if fase == "foer":
                foer = indhold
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
            ids = [r["id"] for r in c.execute("SELECT id FROM koersel ORDER BY id DESC LIMIT 50")]
        return [self.koersel(i) for i in ids]
