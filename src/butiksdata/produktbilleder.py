"""Billeder fra SUMOshop til produktkataloget, koblet på EDB-nummeret.

SUMOshop har typisk én vare pr. farve, så en vare i DDD kan have flere billeder. Et hentet billede bliver liggende i
data/produktbilleder, også hvis varen senere forsvinder fra webshoppen. Varer uden billede prøves igen: aktive hver
dag, deaktiverede hver uge.
"""
from __future__ import annotations

import io
import logging
import re
import threading
from datetime import timedelta
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from ..db import DK, iso, nu, nu_iso
from ..integrationer.sumoshop import SumoFejl, SumoShop
from .produkter import Produkter

log = logging.getLogger(__name__)
MAKS_PR_KOERSEL = 1500
MAKS_SIDE = 1160  # som webshoppen selv viser dem
TIDLIGST_KL = 5  # efter kl. 4, hvor SUMOshop får nattens ændringer fra DDD


def _dato(t) -> str:
    """SUMOshops oprettelsesdato. Nogle varer har 1901-01-01, som betyder, at datoen ikke kendes."""
    t = str(t or "")[:10]
    return t if re.fullmatch(r"20\d\d-\d\d-\d\d", t) else ""


class Produktbilleder:
    def __init__(self, data_dir: Path, produkter: Produkter, sumo: SumoShop):
        self.mappe = Path(data_dir) / "produktbilleder"
        self.db = produkter.db
        self.sumo = sumo
        self.arbejder = threading.Lock()
        self.besked = ""
        self.tving = False  # læs varerne, selvom de er læst i dag
        self.igen = None  # efter en fejl: hvornår der tidligst prøves igen

    def fil(self, sumo_id: int) -> Path:
        return self.mappe / f"{int(sumo_id)}.jpg"

    def start(self, tving: bool = False) -> bool:
        """Henter i baggrunden. False, hvis den allerede er i gang."""
        if not self.arbejder.acquire(blocking=False):
            return False
        self.tving = tving
        threading.Thread(target=self._koer, daemon=True).start()
        return True

    def tik(self) -> None:
        """Kaldes jævnligt: læser SUMOshop én gang i døgnet og henter billeder, så længe der mangler nogen."""
        t = nu().astimezone(DK)
        if self.igen and t < self.igen:
            return
        with self.db.forbindelse() as c:
            sidst = c.execute("SELECT vaerdi FROM sumo_status WHERE noegle='laest'").fetchone()
            varer = c.execute("SELECT EXISTS (SELECT 1 FROM produkt)").fetchone()[0]
            # Læst, før appen gemte oprettelsesdatoen: så læses varerne igen med det samme
            uden_dato = c.execute("SELECT EXISTS (SELECT 1 FROM sumo_vare WHERE oprettet IS NULL AND aktiv=1)").fetchone()[0]
        if self.sumo.klar and varer and (uden_dato or
                t.hour >= TIDLIGST_KL and (not sidst or sidst[0] != t.date().isoformat()) or self.mangler(1)):
            self.start(tving=bool(uden_dato))

    def _koer(self) -> None:
        try:
            dag = nu().astimezone(DK).date().isoformat()
            with self.db.forbindelse() as c:
                sidst = c.execute("SELECT vaerdi FROM sumo_status WHERE noegle='laest'").fetchone()
            if self.tving or not sidst or sidst[0] != dag or not self.mangler(1):
                self.besked = "Læser varerne i SUMOshop."
                self.hent_varer()
                with self.db.forbindelse() as c:
                    c.execute("INSERT OR REPLACE INTO sumo_status VALUES ('laest', ?)", (dag,))
            self.igen = None
            self.besked = "Henter billeder."
            nye, uden = self.hent_billeder()
            self.besked = f"{nye} nye billeder er hentet. {uden} varer har ikke et billede i webshoppen endnu."
        except SumoFejl as e:
            self.igen = nu().astimezone(DK) + timedelta(hours=1)
            log.warning("SUMOshop: %s", e)
            self.besked = f"Hentningen stoppede: {e}"
        except Exception:  # noqa: BLE001
            self.igen = nu().astimezone(DK) + timedelta(hours=1)
            log.exception("Produktbilleder fejlede")
            self.besked = "Hentningen stoppede på grund af en fejl. Se app.log."
        finally:
            self.arbejder.release()

    def hent_varer(self) -> int:
        """Læser alle varer i SUMOshop. Koblingen skiftes først ud, når hele listen er læst."""
        varer, varianter = [], []
        for v in self.sumo.varer():
            varer.append((int(v["id"]), v.get("title") or "", 1 if v.get("enabled") in (True, 1, "true", "1") else 0, _dato(v.get("created")), self.sumo.foerste_billede(v)))
            for i in v.get("items") or []:
                if str(i.get("externalid") or "").isdigit():
                    varianter.append((int(i["externalid"]), int(v["id"])))
        sprunget = [(fra, til or 2**62) for fra, til in self.sumo.sprunget]
        for fra, til in self.sumo.sprunget:
            log.warning("SUMOshop fejler på en vare mellem id %s og %s. Den er sprunget over.", fra, til or "slutningen")
        with self.db.transaktion() as c:
            foer = c.execute("SELECT COUNT(*) FROM sumo_variant").fetchone()[0]
            if len(varianter) < foer / 2:
                raise SumoFejl(f"SUMOshop viser kun {len(varianter)} varianter mod {foer} sidst. Den gamle liste er beholdt.")
            # En vare, SUMOshop ikke kunne vise, beholder det, appen vidste om den i forvejen
            c.execute("UPDATE sumo_vare SET aktiv=0" + (" WHERE NOT (" + " OR ".join(["id>? AND id<?"] * len(sprunget)) + ")" if sprunget else ""),
                      [x for s in sprunget for x in s])
            dag = nu().astimezone(DK).date().isoformat() if foer else None
            # Er der kommet et billede siden sidst, hentes det med det samme (tjekket nulstilles)
            c.executemany("INSERT INTO sumo_vare (id, titel, aktiv, oprettet, billedsti, set_foerst) VALUES (?,?,?,?,?,?) ON CONFLICT(id) "
                          "DO UPDATE SET titel=excluded.titel, aktiv=excluded.aktiv, oprettet=excluded.oprettet, tjekket=CASE WHEN billede=0 AND "
                          "excluded.billedsti NOT IN ('', COALESCE(billedsti,'')) THEN NULL ELSE tjekket END, billedsti=excluded.billedsti",
                          [(*v, dag) for v in varer])
            # Koblinger slettes ikke: et billede skal kunne findes, selvom varen er væk fra webshoppen
            c.executemany("INSERT OR REPLACE INTO sumo_variant VALUES (?,?)", varianter)
        return len(varer)

    def mangler(self, antal: int) -> list[int]:
        """SUMOshop-varer, der findes i kataloget og mangler et billede. Varer på lager først."""
        with self.db.forbindelse() as c:
            return [r[0] for r in c.execute(
                "SELECT s.id FROM sumo_vare s JOIN sumo_variant k ON k.sumo_id=s.id JOIN variant v ON v.edbnr=k.edbnr "
                "WHERE s.billede=0 AND (s.tjekket IS NULL OR s.tjekket < CASE WHEN s.aktiv OR EXISTS (SELECT 1 FROM "
                "eget_billede_variant b WHERE b.edbnr=v.edbnr) THEN ? ELSE ? END) "
                "GROUP BY s.id ORDER BY MAX(v.antal)>0 DESC, s.aktiv DESC, s.id DESC LIMIT ?",
                (iso(nu() - timedelta(hours=20)), iso(nu() - timedelta(days=7)), antal))]

    def hent_billeder(self, antal: int = MAKS_PR_KOERSEL) -> tuple[int, int]:
        self.mappe.mkdir(parents=True, exist_ok=True)
        nye = uden = fejl = 0
        for sid in self.mangler(antal):
            try:
                data = self._hent_et(sid)
                fejl = 0
            except (SumoFejl, UnidentifiedImageError, OSError) as e:
                log.warning("Billede til SUMOshop-vare %s: %s", sid, e)
                data, fejl = None, fejl + 1
                if fejl >= 5:
                    raise SumoFejl("Fem billeder i træk kunne ikke hentes.") from e
            nye, uden = nye + bool(data), uden + (not data)
            self._tjekket(sid, data)
        return nye, uden

    def _hent_et(self, sid: int, sti: str | None = None) -> bool:
        if sti is None:
            with self.db.forbindelse() as c:
                r = c.execute("SELECT billedsti FROM sumo_vare WHERE id=?", (sid,)).fetchone()
            sti = r[0] if r and r[0] else ""
        data = self.sumo.billede(sid, sti)
        if data:
            ud, im = io.BytesIO(), Image.open(io.BytesIO(data)).convert("RGB")
            im.thumbnail((MAKS_SIDE, MAKS_SIDE))
            im.save(ud, "JPEG", quality=88)
            self.mappe.mkdir(parents=True, exist_ok=True)
            self.fil(sid).write_bytes(ud.getvalue())
        return bool(data)

    def _tjekket(self, sid: int, fundet: bool | None) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE sumo_vare SET billede=?, tjekket=? WHERE id=?", (int(bool(fundet)), nu_iso(), sid))

    def tjek(self, sid: int) -> bool:
        """Ser efter på varens side i webshoppen med det samme. True, hvis den har fået et billede."""
        try:
            fundet = self._hent_et(sid, self.sumo.foerste_billede(self.sumo.vare(sid) or {}))
        except (UnidentifiedImageError, OSError) as e:
            raise SumoFejl("Billedet i webshoppen kunne ikke læses.") from e
        self._tjekket(sid, fundet)
        return fundet
