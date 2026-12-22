"""Webshop-oprydning: fjern webshop-fluebenene på varer i DDD, med kopi og fortryd.

Reglerne (Brian 21-12-2026): Der køres aldrig bare en stor kørsel. Webshoppen har ingen anden backup, så:
  1. Varerne vælges fra kataloget (DDD's vareliste). Det ændrer intet i DDD.
  2. En prøvekørsel læser fluebenene på de valgte varer og gemmer dem som kopi, både i databasen og som fil.
     Filen læses igen, før kørslen kan godkendes.
  3. Ejeren godkender netop de varer. Lige før en vare ændres, skal DDD stadig passe med kopien.
  4. Efter hver vare læses DDD igen. Ved den første afvigelse stopper robotten.
  5. "Fortryd kørsel" sætter hvert flueben tilbage, som det stod i kopien.
Loftet over antal varer pr. kørsel er 1, indtil én vare er fjernet og ført tilbage igen, og ejeren har set på
hjemmesiden, at varen kom tilbage med tekst og billeder. Derefter er det 5, og når en kørsel med mindst 5 varer er gået godt, 50.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from ..db import Database, nu_iso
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
"""

STATUS_TEKST = {"laeser": "Prøvekørsel i gang", "klar": "Klar til godkendelse", "koerer": "Robotten fjerner",
                "faerdig": "Fjernet fra webshoppen", "stoppet": "Stoppet", "fortryder": "Robotten fører tilbage",
                "fortrudt": "Ført tilbage", "fejl": "Prøvekørsel fejlede"}
VARE_TEKST = {"valgt": "Ikke læst", "kopieret": "Kopi gemt, ikke ændret", "i_gang": "Usikker: tjek varen i DDD",
              "fjernet": "Fjernet", "fortrudt": "Ført tilbage"}
LOFT_TRIN = (1, 5, 50)


class OprydningFejl(ValueError):
    pass


class WebshopOprydning:
    def __init__(self, data_dir: Path, robot: WebshopRobot, produkter: Produkter):
        self.db = Database(Path(data_dir) / "webshop_oprydning.db", SKEMA)
        self.kopier = Path(data_dir) / "webshop-kopier"
        self.robot = robot
        self.produkter = produkter
        self.arbejder = threading.Lock()
        self.status_besked = ""  # fra seneste læsning i DDD
        self.efter_session = None  # sættes af natkørslen: (robot, fejl) efter hver læsning
        # Blev appen genstartet midt i en kørsel, skal det kunne ses, og kørslen skal kunne fortrydes.
        with self.db.forbindelse() as c:
            c.execute("UPDATE koersel SET status='stoppet', besked='Appen blev genstartet, mens robotten arbejdede.' "
                      "WHERE status IN ('koerer', 'fortryder')")
            c.execute("UPDATE koersel SET status='fejl', besked='Appen blev genstartet under prøvekørslen.' "
                      "WHERE status='laeser'")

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
        self._start_laesning(varer, "Datoerne er læst", self._laes_datoer, faerdig)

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
            self.status_besked = f"{tekst} for {len(laest)} varer." + (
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
            self.produkter.saet_web(pid[vare], f.status)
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
            stor = c.execute("SELECT 1 FROM koersel k WHERE status IN ('faerdig','fortrudt') AND (SELECT COUNT(*) FROM "
                             "koersel_vare v WHERE v.koersel_id=k.id AND v.status IN ('fjernet','fortrudt')) >= ?",
                             (LOFT_TRIN[1],)).fetchone()
            proevet = c.execute("SELECT 1 FROM koersel_vare v JOIN koersel k ON k.id=v.koersel_id "
                                "WHERE k.status='fortrudt' AND v.status='fortrudt' AND k.hjemmeside_ok IS NOT NULL").fetchone()
        if not proevet:
            return LOFT_TRIN[0]
        return LOFT_TRIN[2] if stor else LOFT_TRIN[1]

    def bekraeft_hjemmeside(self, kid: int) -> None:
        """Ejeren har set, at varen er tilbage på livogstiil.dk med tekst, billeder og kategori."""
        with self.db.forbindelse() as c:
            if not c.execute("UPDATE koersel SET hjemmeside_ok=? WHERE id=? AND status='fortrudt'",
                             (nu_iso(), kid)).rowcount:
                raise OprydningFejl("Kørslen er ikke ført tilbage endnu.")

    # ---------- prøvekørsel ----------
    def proev(self, levnr: int, levnavn: str, produkt_id: list[int], af: str) -> int:
        """Opretter en kørsel med de valgte varer, læser fluebenene og gemmer kopien. Ændrer intet i DDD."""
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
                kid = c.execute("INSERT INTO koersel (levnr, levnavn, status, oprettet, oprettet_af) VALUES (?,?,?,?,?)",
                                (levnr, levnavn, "laeser", nu_iso(), af)).lastrowid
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
            self._status(kid, "fejl", self._fejltekst(e))
            return
        self._status(kid, "klar", "Kopien er gemt og læst igen. Intet er ændret i DDD endnu.")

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

    def fortryd(self, kid: int, af: str) -> None:
        self._tag_laas()
        try:
            k = self.koersel(kid)
            if not k or k["status"] not in ("faerdig", "stoppet") or not any(
                    v["status"] in ("fjernet", "i_gang") for v in k["varer"]):
                raise OprydningFejl("Der er intet at føre tilbage i denne kørsel.")
            with self.db.forbindelse() as c:
                c.execute("UPDATE koersel SET status='fortryder', besked='', fortrudt=?, fortrudt_af=? WHERE id=?",
                          (nu_iso(), af, kid))
        except Exception:
            self.arbejder.release()
            raise
        self._i_baggrund(self._udfoer, kid, True)

    def _udfoer(self, kid: int, tilbage: bool) -> None:
        k = self.koersel(kid)
        vaelg = ("fjernet", "i_gang") if tilbage else ("kopieret",)
        ids, maal, opgaver = {}, {}, []
        for v in k["varer"]:
            if v["status"] not in vaelg:
                continue
            vare, kopi = self._som_vare(k, v), Flueben.fra_dict(v["kopi"])
            ids[vare] = v
            maal[vare] = kopi if tilbage else kopi.uden_webshop()
            opgaver.append((vare, kopi.uden_webshop(), kopi) if tilbage else (vare, kopi, kopi.uden_webshop()))

        def foer(vare):
            self._varestatus(ids[vare]["id"], "i_gang")

        def efter(vare):
            self._varestatus(ids[vare]["id"], "fortrudt" if tilbage else "fjernet")
            self.produkter.saet_web(ids[vare]["produkt_id"], maal[vare].status)
        try:
            if tilbage:
                # En vare, robotten stoppede midt i, kan stå halvt ændret. Den føres tilbage uden krav om, hvordan den står.
                self.robot.saet_flueben([(v, None if ids[v]["status"] == "i_gang" else f, m) for v, f, m in opgaver],
                                        foer, efter)
            else:
                self.robot.saet_flueben(opgaver, foer, efter)
        except Exception as e:  # noqa: BLE001
            self._status(kid, "stoppet", self._fejltekst(e))
            return
        self._status(kid, "fortrudt" if tilbage else "faerdig",
                     f"{len(opgaver)} vare(r) er {'ført tilbage, som de stod i kopien' if tilbage else 'fjernet'} og kontrolleret i DDD.")

    def _varestatus(self, vid: int, status: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE koersel_vare SET status=?, aendret=? WHERE id=?", (status, nu_iso(), vid))

    def _status(self, kid: int, status: str, besked: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE koersel SET status=?, besked=?, faerdig=? WHERE id=?", (status, besked, nu_iso(), kid))

    # ---------- visning ----------
    def koersel(self, kid: int) -> dict | None:
        with self.db.forbindelse() as c:
            k = c.execute("SELECT * FROM koersel WHERE id=?", (kid,)).fetchone()
            if not k:
                return None
            varer = [dict(v) for v in c.execute("SELECT * FROM koersel_vare WHERE koersel_id=? ORDER BY id", (kid,))]
        for v in varer:
            v["kopi"] = json.loads(v["kopi"]) if v["kopi"] else None
        return {**dict(k), "varer": varer}

    def koersler(self) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute("SELECT k.*, (SELECT COUNT(*) FROM koersel_vare v WHERE v.koersel_id=k.id) "
                                               "AS antal FROM koersel k ORDER BY id DESC LIMIT 50")]
