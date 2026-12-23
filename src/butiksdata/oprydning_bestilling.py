"""Webshop-oprydning, som Brian har bestilt med ord: "ryd op hos de leverandører" (23-12-2026).

Bestillingen lægges i databasen med scripts/oprydning.py, og appen udfører den, for kun appen må styre robotten i DDD.
Hvert skridt er et almindeligt job med kopi, kontrol i DDD og Læg tilbage:
  1. proeve:  fluebenene fjernes på én vare.
  2. tilbage: de sættes på igen og kontrolleres. Så er det vist, at en vare kan komme tilbage.
  3. alt:     alle leverandørernes udsolgte varer.
Går noget anderledes end ventet, stopper bestillingen. Kun hvis appen blev genstartet under skridt 3, fortsætter den selv.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from ..db import Database, nu_iso
from .produkter import Produkter
from .webshop_oprydning import GENSTARTET, OprydningFejl, WebshopOprydning

log = logging.getLogger(__name__)
MAKS_PROEVER = 10  # så mange varer prøves, før den opgiver at finde en med flueben
MAKS_IGEN = 3  # så mange gange prøves det store job igen, hvis det stoppede, før det kom i gang (fx et afvist login)

SKEMA = """
CREATE TABLE IF NOT EXISTS bestilling (
    id INTEGER PRIMARY KEY, levnre TEXT NOT NULL, levnavn TEXT NOT NULL, kun_lager INTEGER NOT NULL, af TEXT NOT NULL,
    oprettet TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'venter', besked TEXT NOT NULL DEFAULT '', job TEXT NOT NULL DEFAULT '[]');
"""
AABEN = ("venter", "proeve", "tilbage", "alt")


class Bestillinger:
    def __init__(self, data_dir: Path, produkter: Produkter, oprydning: WebshopOprydning | None = None, klar=lambda: False):
        """Uden oprydning kan der kun bestilles, ses og stoppes. Sådan bruger scriptet den ved siden af appen."""
        self.db = Database(Path(data_dir) / "oprydning_bestilling.db", SKEMA)
        self.produkter, self.oprydning, self.klar = produkter, oprydning, klar

    # ---------- bestil, se og stop ----------
    def antal(self, levnre: list[int], kun_lager: bool) -> dict[int, int]:
        """Hvor mange varer det højst drejer sig om pr. leverandør."""
        ud = dict.fromkeys(levnre, 0)
        for v in self.produkter.til_oprydning(levnre, kun_lager):
            ud[v["levnr"]] += 1
        return ud

    def bestil(self, navne: dict[int, str], kun_lager: bool, antal: int, af: str) -> int:
        """navne: {leverandørnummer: navn}. antal er det tal, der er vist på forhånd."""
        findes = sum(self.antal(list(navne), kun_lager).values())
        if not findes or findes != antal:
            raise OprydningFejl(f"Der er {findes} varer hos leverandørerne, ikke {antal}. Intet er bestilt.")
        with self.db.transaktion() as c:
            if c.execute(f"SELECT 1 FROM bestilling WHERE status IN {AABEN}").fetchone():
                raise OprydningFejl("Der er allerede en oprydning i gang.")
            return c.execute("INSERT INTO bestilling (levnre, levnavn, kun_lager, af, oprettet, besked) VALUES (?,?,?,?,?,?)", (
                json.dumps(list(navne)), ", ".join(navne.values()), int(kun_lager), af, nu_iso(),
                f"Venter på robotten. Det drejer sig om op til {antal} varer.")).lastrowid

    def seneste(self) -> dict | None:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT * FROM bestilling ORDER BY id DESC LIMIT 1").fetchone()
        return {**dict(r), "levnre": json.loads(r["levnre"]), "job": json.loads(r["job"]), "aaben": r["status"] in AABEN} if r else None

    def stop(self) -> bool:
        """Stopper bestillingen. Kører der et job for den, gør robotten den vare færdig, den er i gang med."""
        b = self.seneste()
        if not b or not b["aaben"]:
            return False
        self._saet(b, "stoppet", "Oprydningen blev stoppet.")
        self._stop_job(b)
        return True

    def _stop_job(self, b: dict) -> None:
        """Stopper bestillingens job, hvis det er i gang. Er robotten ved at lægge prøvevaren tilbage, får den lov at blive færdig."""
        k = self.oprydning and b["job"] and self.oprydning.koersel(b["job"][-1])
        if k and k["status"] == "koerer" and not self.oprydning.stop:
            try:
                self.oprydning.bed_om_stop(k["id"])
            except OprydningFejl:
                pass  # jobbet blev lige færdigt

    def _saet(self, b: dict, status: str, besked: str, job: int | None = None) -> None:
        with self.db.forbindelse() as c:  # en bestilling, der er stoppet imens, må ikke gå i gang igen
            c.execute(f"UPDATE bestilling SET status=?, besked=?, job=? WHERE id=? AND status IN {AABEN}",
                      (status, besked, json.dumps(b["job"] + ([job] if job else [])), b["id"]))
        log.info("Bestilt oprydning %s: %s. %s", b["id"], status, besked)

    # ---------- arbejdet ----------
    def tik(self) -> None:
        """Kaldes hvert andet minut fra appen og tager næste skridt, når robotten er ledig."""
        b = self.seneste()
        if b and b["status"] == "stoppet":
            self._stop_job(b)  # stoppet med scriptet, som ikke kan nå robotten selv
        if not b or not b["aaben"] or self.oprydning.koerer or not self.klar():
            return
        try:
            self._skridt(b)
        except OprydningFejl as e:
            if not self.oprydning.koerer:  # ellers nåede en anden at bruge robotten først, og så prøves der igen
                self._saet(b, "stoppet", f"Oprydningen er stoppet: {e}")

    def _skridt(self, b: dict) -> None:
        job = [self.oprydning.koersel(k) for k in b["job"]]
        sidste = job[-1] if job else None
        if sidste and self.oprydning.stop:
            self._saet(b, "stoppet", "Jobbet blev stoppet på siden.")
        elif b["status"] == "venter":
            self._proev_en(b, job)
        elif b["status"] == "proeve":
            vare = sidste["varer"][0]
            if vare["status"] == "fjernet":
                self.oprydning.fortryd(sidste["id"], b["af"])
                self._saet(b, "tilbage", f"{vare['dessin']}: fluebenene er fjernet i DDD. Nu lægges de tilbage som prøve.")
            elif vare["status"] == "i_gang":
                self._saet(b, "stoppet", f"Prøven stoppede. {sidste['besked']}")
            else:
                self._proev_en(b, job)
        elif b["status"] == "tilbage":
            if sidste["varer"][0]["status"] == "fortrudt":
                self._alt(b, job)
            else:
                self._saet(b, "stoppet", f"Prøvevaren kunne ikke lægges tilbage. {sidste['besked']}")
        elif sidste["status"] in ("faerdig", "tom"):
            self._saet(b, "faerdig", self._resultat(job))
        elif sidste["status"] == "stoppet" and sidste["besked"] == GENSTARTET:
            self._alt(b, job)
        elif all(v["status"] == "valgt" for v in sidste["varer"]) and sum(
                len(k["varer"]) > 1 and all(v["status"] == "valgt" for v in k["varer"]) for k in job) <= MAKS_IGEN:
            self._alt(b, job)
        else:
            self._saet(b, "stoppet", f"{self._resultat(job)} {sidste['besked']}")

    def _varer(self, b: dict, job: list[dict], undgaa: tuple) -> list[int]:
        """Det, der mangler. undgaa: varer, der har fået den status tidligere i bestillingen, tages ikke igen."""
        ude = {v["produkt_id"] for k in job for v in k["varer"] if v["status"] in undgaa}
        return [v["id"] for v in self.produkter.til_oprydning(b["levnre"], bool(b["kun_lager"])) if v["id"] not in ude]

    def _start(self, b: dict, ider: list[int]) -> int:
        levnr = b["levnre"][0] if len(b["levnre"]) == 1 else 0
        return self.oprydning.ryd_op(levnr, b["levnavn"], ider, len(ider), b["af"], kun_lager=bool(b["kun_lager"]))

    def _proev_en(self, b: dict, job: list[dict]) -> None:
        ider = self._varer(b, job, ("uden", "sprunget"))
        if not ider:
            self._saet(b, "faerdig", "Ingen af varerne havde flueben, der kunne fjernes. Intet er ændret i DDD.")
        elif len(job) >= MAKS_PROEVER:
            self._saet(b, "stoppet", f"{MAKS_PROEVER} prøver gav ingen vare, der kunne prøves på. {job[-1]['besked']}")
        else:
            self._saet(b, "proeve", "Robotten prøver først på én vare.", self._start(b, ider[:1]))

    def _alt(self, b: dict, job: list[dict]) -> None:
        # En vare, robotten blev afbrudt midt i, skal ikke have en ny kopi af sin halve tilstand
        ider = self._varer(b, job, ("uden", "sprunget", "i_gang"))
        if not ider:
            self._saet(b, "faerdig", self._resultat(job))
            return
        self._saet(b, "alt", f"Prøven gik godt. Robotten tager nu {len(ider)} varer.", self._start(b, ider))

    @staticmethod
    def _resultat(job: list[dict]) -> str:
        sidst = {v["produkt_id"]: v["status"] for k in job for v in k["varer"]}
        n = {s: sum(x == s for x in sidst.values()) for s in ("fjernet", "uden", "sprunget", "i_gang")}
        return f"{n['fjernet']} varer er fjernet fra webshoppen." + "".join(
            f" {n[s]} {t}" for s, t in (("uden", "havde intet flueben."), ("sprunget", "blev sprunget over."),
                                        ("i_gang", "er usikre og skal tjekkes i DDD.")) if n[s])
