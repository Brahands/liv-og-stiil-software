"""Finder selv billeder på leverandørens hjemmeside til de varer, der mangler et.

Kører leverandørens side på Shopify, ligger hele produktlisten offentligt på /products.json: varenummer, farve og
billeder i fuld størrelse. Appen læser listen én gang i døgnet, stille og roligt, og matcher på varenummer og farve med
almindelig kode. Billederne bliver kun vist som forslag. De hentes først og lægges på varen, når en person trykker.
Kan stedet ikke læses sådan, står det på varen, og knappen til stedet virker som før.

DK Companys billedbank er ikke med: dér hentes en ZIP-fil (se billedbank.py), og appen må ikke logge ind.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import httpx

from ..db import nu, nu_iso
from .billedbank import VAERT as DK_VAERT
from .egne_billeder import MAKS_BYTES, BilledFejl, EgneBilleder, _navn

log = logging.getLogger(__name__)
PAUSE = 5               # sekunder mellem to sider af listen
MAKS_SIDER = 40         # 250 varer pr. side
LAES_IGEN = timedelta(hours=24)
FEJL_IGEN = timedelta(hours=6)
CDN = "cdn.shopify.com"
HOVEDER = {"User-Agent": "ButiksBilleder/1.0"}


def _grund(varenr: str) -> str:
    """Varenummeret uden tillæg efter bindestreg, for eksempel wl626-26. Tomt, hvis det er for kort til at søge sikkert på."""
    g = re.split(r"[-/\s]", varenr.strip().lower())[0]
    return g if len(g) >= 4 and re.search(r"\d", g) else ""


def _kode_og_navn(farve: str) -> tuple[str, str]:
    """'511 BLANC DE BLANC' -> ('511', 'blanc-de-blanc')"""
    m = re.fullmatch(r"(\d{2,4})\s+(.+)", farve.strip())
    return (m[1].lstrip("0"), _navn(m[2])) if m else ("", _navn(farve))


def _vaert(adresse: str) -> str:
    return (urlsplit(adresse).hostname or "").lower()


def udpak(produkter: list[dict]) -> list[tuple]:
    """Én række pr. vare og farve: (sku, titel, handle, farvenavne, billeder)."""
    ud = []
    for p in produkter:
        titel, varianter, billeder = str(p.get("title") or ""), p.get("variants") or [], p.get("images") or []
        nr = next((i for i, o in enumerate(p.get("options") or [], 1)
                   if re.search(r"farve|colou?r|farbe", str(o.get("name") or ""), re.I)), 0)
        grupper: dict[str, list[dict]] = {}
        for v in varianter:
            grupper.setdefault(str(v.get(f"option{nr}") or "") if nr else "", []).append(v)
        for farve, vs in grupper.items():
            ider = {v.get("id") for v in vs}
            egne = billeder if len(grupper) == 1 else [b for b in billeder if ider & set(b.get("variant_ids") or [])]
            adr = [[b["src"], b.get("width") or 0, b.get("height") or 0] for b in egne if _vaert(str(b.get("src") or "")) == CDN]
            sku = next((str(v["sku"]).strip().lower() for v in vs if v.get("sku")), "")
            if sku and adr:
                navne = {_navn(farve), _navn(titel.rsplit(" - ", 1)[1]) if " - " in titel else ""} - {""}
                ud.append((sku, titel, str(p.get("handle") or ""), json.dumps(sorted(navne)), json.dumps(adr)))
    return ud


class Leverandoerbilleder:
    def __init__(self, egne: EgneBilleder, klient: httpx.Client | None = None):
        self.egne, self.produkter, self.db = egne, egne.produkter, egne.db
        self.klient = klient or httpx.Client(timeout=30, follow_redirects=True, headers=HOVEDER)
        self.laas = threading.Lock()       # læsning af lister
        self.job_laas = threading.Lock()   # læg alle sikre på
        self.job: dict = {}

    # ---------- leverandørens produktliste ----------
    def _vaerter(self, steder: list[dict]) -> list[str]:
        return [v for v in dict.fromkeys(_vaert(s["adresse"]) for s in steder) if v and v != DK_VAERT]

    def status(self, steder: list[dict]) -> dict[str, dict]:
        """vært -> hvad appen ved om stedet. art: 'ok', 'ikke' (kan ikke læses automatisk) eller 'vent'."""
        with self.db.forbindelse() as c:
            r = {x["vaert"]: dict(x) for x in c.execute("SELECT * FROM billedkilde")}
        return {v: r.get(v, {"art": "ny", "antal": 0, "laest": None}) for v in self._vaerter(steder)}

    def tik(self) -> None:
        """Læser de lister, der er over et døgn gamle. Kaldes hvert 10. minut og lige efter, at et sted er angivet."""
        if not self.laas.acquire(blocking=False):
            return
        try:
            with self.db.forbindelse() as c:
                kendt = {x["vaert"]: x for x in c.execute("SELECT * FROM billedkilde")}
            alle = self._vaerter([s for l in self.egne.billedsteder({}).values() for s in l])
            for v in alle:
                k = kendt.get(v)
                if k and nu() - datetime.fromisoformat(k["proevet"]) < (FEJL_IGEN if k["art"] == "vent" else LAES_IGEN):
                    continue
                self._laes(v)
        finally:
            self.laas.release()

    def _laes(self, vaert: str) -> None:
        raekker, art, sidste = [], "ok", ""
        for side in range(1, MAKS_SIDER + 1):
            if side > 1:
                time.sleep(PAUSE)
            try:
                r = self.klient.get(f"https://{vaert}/products.json", params={"limit": 250, "page": side})
                if r.status_code == 429 or r.status_code >= 500:
                    art = "vent"
                    break
                if r.status_code != 200:
                    raise ValueError(r.status_code)
                produkter = r.json()["products"]
                if not isinstance(produkter, list) or (produkter and r.text == sidste):
                    raise ValueError("uventet svar")
                sidste = r.text
                raekker += udpak(produkter)
            except httpx.HTTPError:
                art = "vent"
                break
            except (ValueError, KeyError, TypeError, AttributeError):
                art = "ikke"
                break
            if len(produkter) < 250:
                break
        with self.db.transaktion() as c:
            if art == "ok":  # ved fejl beholdes den liste, der blev læst sidst
                c.execute("DELETE FROM billedkilde_vare WHERE vaert=?", (vaert,))
                c.executemany("INSERT INTO billedkilde_vare (vaert, sku, titel, handle, farver, billeder) VALUES (?,?,?,?,?,?)",
                              [(vaert, *x) for x in raekker])
                c.execute("INSERT OR REPLACE INTO billedkilde VALUES (?,?,?,?,?)", (vaert, "ok", len(raekker), nu_iso(), nu_iso()))
            else:
                c.execute("INSERT INTO billedkilde VALUES (?,?,0,NULL,?) ON CONFLICT (vaert) DO UPDATE SET art=excluded.art, proevet=excluded.proevet",
                          (vaert, art, nu_iso()))
        log.info("Billeder hos %s: %s, %s varer", vaert, art, len(raekker))

    # ---------- forslag ----------
    def forslag(self, p: dict, farve: str, steder: list[dict]) -> list[dict]:
        """Varerne hos leverandøren med samme varenummer og farve. Kun ét forslag, hvis det er sikkert, ellers dem, der ligner."""
        grund, (kode, navn) = _grund(p["varenr"]), _kode_og_navn(farve)
        vaerter = self._vaerter(steder)
        if not grund or not vaerter or not farve:
            return []
        with self.db.forbindelse() as c:
            r = c.execute(f"SELECT * FROM billedkilde_vare WHERE vaert IN ({','.join('?' * len(vaerter))}) AND substr(sku,1,?)=? ORDER BY id",
                          (*vaerter, len(grund), grund)).fetchall()
        sikre, maaske = [], []
        for x in r:
            rest = x["sku"][len(grund):]
            if rest[:1].isalnum():
                continue  # et længere varenummer, der bare begynder ens
            dele = [d.lstrip("0") for d in re.split(r"[^a-z0-9]+", rest) if d]
            navne = json.loads(x["farver"])
            ens_navn, ens_kode = navn in navne, bool(kode) and dele[:1] == [kode]
            ligner = any(set(navn.split("-")) <= set(n.split("-")) or set(n.split("-")) <= set(navn.split("-")) for n in navne)
            f = {"id": x["id"], "titel": x["titel"], "adresse": f"https://{x['vaert']}/products/{x['handle']}",
                 "billeder": [{"adr": a, "bredde": b, "hoejde": h} for a, b, h in json.loads(x["billeder"])]}
            if ens_kode or (ens_navn and not kode):
                sikre.append({**f, "sikker": True})
            elif ens_navn or ligner:
                maaske.append({**f, "sikker": False})
        return sikre if len(sikre) == 1 else [{**f, "sikker": False} for f in sikre + maaske][:4]

    def mangler(self, levnr: int, steder: list[dict]) -> list[dict]:
        """Farver på lager uden billede hos én leverandør, med det, appen har fundet."""
        return [{"pid": p["id"], "farve": f["farve"], "forslag": self.forslag(p, f["farve"], steder)}
                for p in self.produkter.liste(levnr, lager="ja") for f in self.egne.pr_farve(p)
                if f["antal"] > 0 and not f["egne"] and not f["webshop"]]

    # ---------- læg på varen ----------
    def _hent(self, adresse: str) -> bytes:
        if _vaert(adresse) != CDN or urlsplit(adresse).scheme != "https":
            raise BilledFejl("Billedet kunne ikke hentes.")
        try:
            with self.klient.stream("GET", adresse) as r:
                if r.status_code != 200:
                    raise BilledFejl("Billedet kunne ikke hentes hos leverandøren. Prøv igen lidt senere.")
                data = bytearray()
                for del_ in r.iter_bytes():
                    data += del_
                    if len(data) > MAKS_BYTES:
                        raise BilledFejl("Billedet er for stort (højst 40 MB).")
            return bytes(data)
        except httpx.HTTPError as e:
            raise BilledFejl("Billedet kunne ikke hentes hos leverandøren. Prøv igen lidt senere.") from e

    def brug(self, pid: int, farve: str, forslag_id: int, nr: int | None, steder: list[dict]) -> int:
        """Henter forslagets billeder i fuld størrelse og lægger dem på farven. nr: kun ét af dem."""
        p = self.produkter.hent(pid)
        f = next((x for x in self.forslag(p, farve, steder) if x["id"] == forslag_id), None) if p else None
        if not f or (nr is not None and nr >= len(f["billeder"])):
            raise BilledFejl("Forslaget findes ikke længere. Opdatér siden, og prøv igen.")
        # Alle hentes, før det første gemmes, så en afbrudt forbindelse ikke efterlader halvdelen
        filer = [self._hent(b["adr"]) for b in (f["billeder"] if nr is None else [f["billeder"][nr]])]
        for data in filer:
            self.egne.gem(pid, farve, data)
        return len(filer)

    def brug_sikre(self, levnr: int, steder: list[dict]) -> bool:
        """Lægger billeder på alle leverandørens farver med et sikkert fund. Kører i baggrunden. False, hvis den allerede er i gang."""
        if not self.job_laas.acquire(blocking=False):
            return False
        self.job = {"levnr": levnr, "koerer": True, "faerdig": 0, "ialt": 0, "fejl": 0}
        threading.Thread(target=self._brug_sikre, args=(levnr, steder), daemon=True).start()
        return True

    def _brug_sikre(self, levnr: int, steder: list[dict]) -> None:
        try:
            sikre = [m for m in self.mangler(levnr, steder) if m["forslag"] and m["forslag"][0]["sikker"]]
            self.job["ialt"] = len(sikre)
            for m in sikre:
                try:
                    self.brug(m["pid"], m["farve"], m["forslag"][0]["id"], None, steder)
                    self.job["faerdig"] += 1
                except BilledFejl as e:
                    log.warning("Billeder til vare %s: %s", m["pid"], e)
                    self.job["fejl"] += 1
        except Exception:  # noqa: BLE001
            log.exception("Billeder fra leverandøren fejlede")
            self.job["fejl"] += 1
        finally:
            self.job["koerer"] = False
            self.job_laas.release()
