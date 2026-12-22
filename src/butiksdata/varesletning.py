"""Slet varer helt i DDD: kun varer på 0, der aldrig har haft et køb, et salg eller en lagerpostering.

DDD spærrer selv for varer med transaktioner, men alt andet slettes straks og kan ikke hentes tilbage. Derfor (Brian 22-12-2026):
  1. Listen kommer fra kataloget (Produkter.uden_transaktioner). Kun varer på listen kan slettes.
  2. Ejeren vælger varerne og siger ja til antallet og navnene.
  3. For hver vare slår robotten op i DDD, gemmer en kopi i databasen og som fil, sletter og søger efter varen igen.
Kopien kan bruges til at oprette varen igen i hånden. Loftet pr. job er 1, indtil robotten har slettet én vare, så 5 og derefter 50.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from ..db import Database, nu_iso
from .webshop_oprydning import LOFT_TRIN, OprydningFejl, WebshopOprydning
from .webshop_robot import KatalogVare

SKEMA = """
CREATE TABLE IF NOT EXISTS job (
    id INTEGER PRIMARY KEY, status TEXT NOT NULL, besked TEXT NOT NULL DEFAULT '', oprettet TEXT NOT NULL,
    oprettet_af TEXT NOT NULL, faerdig TEXT);
CREATE TABLE IF NOT EXISTS job_vare (
    id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES job(id), noegle TEXT NOT NULL, levnr INTEGER NOT NULL,
    vgr INTEGER NOT NULL, varenr TEXT NOT NULL, dessin TEXT NOT NULL, kopi TEXT, status TEXT NOT NULL DEFAULT 'valgt',
    svar TEXT NOT NULL DEFAULT '', tid TEXT);
"""
JOB_TEKST = {"koerer": "Robotten sletter", "faerdig": "Færdig", "stoppet": "Stoppet"}
VARE_TEKST = {"valgt": "Ikke slettet", "i_gang": "Usikker: tjek varen i DDD", "slettet": "Slettet i DDD",
              "spaerret": "DDD afviste", "sprunget": "Sprunget over"}


class VareSletning:
    def __init__(self, data_dir: Path, oprydning: WebshopOprydning, paa_vej: Callable[[], set] = set):
        self.db = Database(Path(data_dir) / "varesletning.db", SKEMA)
        self.kopier = Path(data_dir) / "slettede-varer"
        self.o = oprydning  # samme robot og samme lås: der arbejdes kun ét sted i DDD ad gangen
        self.paa_vej = paa_vej  # {(levnr, varenr med små bogstaver)} på appens egne varemodtagelser
        with self.db.forbindelse() as c:
            c.execute("UPDATE job SET status='stoppet', besked='Appen blev genstartet, mens robotten arbejdede.' WHERE status='koerer'")

    # ---------- listen ----------
    def varer(self, levnr: int | None = None) -> list[dict]:
        """Varerne, der kan slettes. laast forklarer, hvorfor en vare ikke kan vælges. Varer, DDD har afvist, er ikke med."""
        paa_vej = self.paa_vej()
        with self.db.forbindelse() as c:
            sidst = {(r["levnr"], r["vgr"], r["varenr"], r["dessin"]): r for r in c.execute("SELECT * FROM job_vare ORDER BY id")}
        ud = []
        for v in self.o.produkter.uden_transaktioner():
            s = sidst.get((v["levnr"], v["vgr"], v["varenr"], v["dessin"]))
            if levnr not in (None, v["levnr"]) or (s and s["status"] == "spaerret"):
                continue
            v["laast"] = ("Findes flere gange i DDD med samme navn, tages i hånden" if v["ens"] > 1 else
                          "Mangler både varenr. og navn, tages i hånden" if not (v["varenr"] or v["dessin"]) else
                          "Ligger på en varemodtagelse i appen" if (v["levnr"], v["varenr"].lower()) in paa_vej else "")
            v["note"] = s["svar"] if s and s["status"] == "sprunget" else ""
            ud.append(v)
        return ud

    def loft(self) -> int:
        with self.db.forbindelse() as c:
            if not c.execute("SELECT 1 FROM job_vare WHERE status='slettet'").fetchone():
                return LOFT_TRIN[0]
            stor = c.execute("SELECT 1 FROM job j WHERE status='faerdig' AND (SELECT COUNT(*) FROM job_vare v WHERE v.job_id=j.id "
                             "AND v.status='slettet') >= ?", (LOFT_TRIN[1],)).fetchone()
        return LOFT_TRIN[2] if stor else LOFT_TRIN[1]

    # ---------- sletning ----------
    def slet(self, noegler: list[str], antal: int, af: str) -> int:
        """Ejeren har sagt ja til at slette netop de varer. antal er det tal, ejeren sagde ja til."""
        noegler = list(dict.fromkeys(noegler))
        kan = {v["noegle"]: v for v in self.varer() if not v["laast"]}
        if not noegler or any(n not in kan for n in noegler):
            raise OprydningFejl("Vælg mindst én vare fra listen. Intet er slettet.")
        if antal != len(noegler):
            raise OprydningFejl("Antallet af varer passer ikke med det, du sagde ja til. Intet er slettet. Vælg varerne igen.")
        if antal > self.loft():
            raise OprydningFejl(f"Du har valgt {antal} varer. Lige nu må et job højst have {self.loft()}. Intet er slettet.")
        self.o._tag_laas()
        try:
            with self.db.transaktion() as c:
                jid = c.execute("INSERT INTO job (status, oprettet, oprettet_af) VALUES ('koerer',?,?)", (nu_iso(), af)).lastrowid
                c.executemany("INSERT INTO job_vare (job_id, noegle, levnr, vgr, varenr, dessin) VALUES (?,?,?,?,?,?)",
                              [(jid, n, *(kan[n][f] for f in ("levnr", "vgr", "varenr", "dessin"))) for n in noegler])
        except Exception:
            self.o.arbejder.release()
            raise
        self.o._i_baggrund(self._slet, jid)
        return jid

    def _slet(self, jid: int) -> None:
        varer = {KatalogVare(v["levnr"], v["vgr"], v["varenr"], v["dessin"]): v for v in self.job(jid)["varer"]}

        def kopi(vare, k):
            tekst = json.dumps(k, ensure_ascii=False, indent=1)
            self._ret(varer[vare]["id"], kopi=tekst)
            self.kopier.mkdir(parents=True, exist_ok=True)
            fil = self.kopifil(jid, varer[vare]["id"])
            fil.write_text(tekst, encoding="utf-8")
            if json.loads(fil.read_text(encoding="utf-8")) != k:
                raise OprydningFejl(f"Kopien af {vare.navn} kunne ikke gemmes. Varen er ikke slettet.")

        def resultat(vare, status, svar):
            self._ret(varer[vare]["id"], status=status, svar=svar)
            if status == "slettet":
                self.o.produkter.fjern_slettet(varer[vare]["noegle"])
        try:
            self.o.robot.slet_varer(list(varer), kopi, lambda v: self._ret(varer[v]["id"], status="i_gang"), resultat)
        except Exception as e:  # noqa: BLE001
            self._status(jid, "stoppet", self.o._fejltekst(e))
            self.o._meld(e)
            return
        self.o._meld(None)
        antal = [v["status"] for v in self.job(jid)["varer"]]
        n = antal.count("slettet")
        self._status(jid, "faerdig", f"{n} {'vare' if n == 1 else 'varer'} er slettet i DDD." + (
            f" {len(antal) - n} blev ikke slettet. Se hvorfor nedenfor." if n < len(antal) else ""))

    def _ret(self, vid: int, **felter) -> None:
        with self.db.forbindelse() as c:
            c.execute(f"UPDATE job_vare SET {', '.join(f + '=?' for f in felter)}, tid=? WHERE id=?", (*felter.values(), nu_iso(), vid))

    def _status(self, jid: int, status: str, besked: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE job SET status=?, besked=?, faerdig=? WHERE id=?", (status, besked, nu_iso(), jid))

    # ---------- visning ----------
    def kopifil(self, jid: int, vid: int) -> Path:
        return self.kopier / f"job-{jid}-vare-{vid}.json"

    def job(self, jid: int) -> dict | None:
        with self.db.forbindelse() as c:
            j = c.execute("SELECT * FROM job WHERE id=?", (jid,)).fetchone()
            if not j:
                return None
            varer = [dict(v) for v in c.execute("SELECT * FROM job_vare WHERE job_id=? ORDER BY id", (jid,))]
        return {**dict(j), "varer": varer, "gjort": sum(v["status"] not in ("valgt", "i_gang") for v in varer)}

    def jobs(self) -> list[dict]:
        with self.db.forbindelse() as c:
            ids = [r["id"] for r in c.execute("SELECT id FROM job ORDER BY id DESC LIMIT 50")]
        return [self.job(i) for i in ids]

    def aktiv(self) -> dict | None:
        return next((j for j in self.jobs()[:1] if j["status"] == "koerer"), None)
