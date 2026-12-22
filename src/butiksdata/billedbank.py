"""Billeder fra DK Companys billedbank (b.young, Kaffe, Pulz m.fl.).

Appen logger ikke ind i billedbanken. Den laver et link til de varer, der mangler et billede, en person henter ZIP-filen
dér, og appen fordeler billederne. Filerne hedder {varenr}_{farvekode}_{vinkel}.jpg. DDD har kun farvens navn, så en
person klikker på det rigtige billede. Appen husker koden og foreslår den næste gang, men gemmer aldrig selv et billede.

DK Companys vilkår tillader brug i egen webshop, men forbyder enhver brug med AI. Billederne må derfor kun behandles med
almindelig kode som her, og aldrig sendes til en AI-tjeneste.
"""
from __future__ import annotations

import io
import re
import shutil
import threading
import zipfile
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from PIL import Image, ImageOps

from ..db import nu_iso
from .egne_billeder import MAKS_BYTES, BilledFejl, EgneBilleder, kort_varenr

VAERT = "assets.dkcompany.com"
PR_LINK = 5  # en vare kan have over 30 farver, og alle følger med i ZIP-filen
MAKS_ZIP = 1024 ** 3
MAKS_FILER = 3000
FIL = re.compile(r"([0-9A-Za-z]+)_([0-9A-Za-z]+)_([0-9A-Za-z]+)\.jpe?g", re.I)


class Billedbank:
    def __init__(self, data_dir: Path, egne: EgneBilleder):
        self.mappe = Path(data_dir) / "billedbank"
        self.egne, self.produkter, self.db = egne, egne.produkter, egne.db
        self.laas = threading.Lock()

    # ---------- hvad mangler ----------
    def leverandoerer(self, navne: dict[int, str]) -> set[int]:
        return {nr for nr, steder in self.egne.billedsteder(navne).items() if any(urlsplit(s["adresse"]).hostname == VAERT for s in steder)}

    def mangler(self, navne: dict[int, str], kun: int | None = None) -> list[dict]:
        """Varer på lager, hvor mindst én farve på lager er uden billede. kun: én leverandør."""
        ud = []
        for lev in sorted(self.leverandoerer(navne)):
            if kun and lev != kun:
                continue
            for p in self.produkter.liste(lev, lager="ja"):
                uden = [f["farve"] for f in self.egne.pr_farve(p) if f["antal"] > 0 and not f["egne"] and not f["webshop"]]
                if uden:
                    ud.append({"id": p["id"], "varenr": p["varenr"], "kort": kort_varenr(p["varenr"]), "dessin": p["dessin"],
                               "levnavn": navne.get(lev, ""), "farver": uden})
        return ud

    @staticmethod
    def adresse(varenumre: list[str], farvekode: str = "") -> str:
        q = [("styleCodes", f"{v}-{farvekode}" if farvekode else v) for v in dict.fromkeys(varenumre)]
        return f"https://{VAERT}/?" + urlencode(q + ([] if farvekode else [("type", "PACK"), ("perspective", "FRONT")]))

    def links(self, mangler: list[dict]) -> list[dict]:
        """Link til billedbanken, fem varer ad gangen. Varer, der allerede ligger klar til valg, er ikke med."""
        klar = {f["id"] for f in self.forslag(mangler)}
        rest = [m for m in mangler if m["id"] not in klar]
        return [{"varer": d, "adresse": self.adresse([m["kort"] for m in d])} for d in (rest[i:i + PR_LINK] for i in range(0, len(rest), PR_LINK))]

    # ---------- modtagelse af ZIP-filen ----------
    def modtag(self, fil_id: str, start: int, del_: bytes) -> int:
        """Lægger næste stykke af filen på. Den sendes i stykker, fordi en stor fil ellers bliver afvist på vejen."""
        if not re.fullmatch(r"[0-9a-f]{32}", fil_id):
            raise BilledFejl("Filen kunne ikke modtages. Prøv igen.")
        with self.laas:
            self.mappe.mkdir(parents=True, exist_ok=True)
            fil = self.mappe / f"{fil_id}.del"
            if start == 0:
                for f in self.mappe.glob("*.del"):  # rester fra en afbrudt overførsel
                    f.unlink(missing_ok=True)
            if start != (fil.stat().st_size if fil.exists() else 0):
                raise BilledFejl("Overførslen blev afbrudt. Prøv igen.")
            if start + len(del_) > MAKS_ZIP:
                fil.unlink(missing_ok=True)
                raise BilledFejl("ZIP-filen er for stor (højst 1 GB). Hent færre varer ad gangen.")
            with fil.open("ab") as f:
                f.write(del_)
            return start + len(del_)

    def indlaes(self, fil_id: str, navne: dict[int, str]) -> dict:
        """Læser den modtagne ZIP-fil og lægger billederne klar til valg. Intet kommer på en vare endnu."""
        with self.laas:
            fil = self.mappe / f"{fil_id}.del"
            if not re.fullmatch(r"[0-9a-f]{32}", fil_id) or not fil.is_file():
                raise BilledFejl("Filen kunne ikke findes. Prøv igen.")
            try:
                return self._laes_zip(fil, self.mangler(navne))
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as e:
                raise BilledFejl("Filen er ikke en ZIP-fil, appen kan læse.") from e
            finally:
                fil.unlink(missing_ok=True)

    def _laes_zip(self, fil: Path, mangler: list[dict]) -> dict:
        varer: dict[str, list[int]] = {}
        for m in mangler:
            varer.setdefault(m["kort"].lower(), []).append(m["id"])
        nye = ukendte = fejl = 0
        fundne = set()
        with zipfile.ZipFile(fil) as z:
            poster = z.infolist()
            if len(poster) > MAKS_FILER:
                raise BilledFejl("Der er for mange filer i ZIP-filen. Hent færre varer ad gangen.")
            for post in poster:
                m = FIL.fullmatch(post.filename.replace("\\", "/").rsplit("/", 1)[-1])
                if not m:
                    continue
                pids = varer.get(m[1].lower())
                if not pids:
                    ukendte += 1
                    continue
                try:
                    if post.file_size > MAKS_BYTES:
                        raise ValueError("for stor")
                    data = z.read(post)
                    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
                    vis = im.convert("RGB")
                    vis.thumbnail((500, 500))
                except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                    fejl += 1
                    continue
                for pid in pids:
                    mappe = self.mappe / str(pid)
                    (mappe / "vis").mkdir(parents=True, exist_ok=True)
                    navn = f"{m[2].upper()}_{m[3].upper()}.jpg"
                    (mappe / navn).write_bytes(data)
                    vis.save(mappe / "vis" / navn, "JPEG", quality=85)
                    fundne.add(pid)
                nye += 1
        return {"billeder": nye, "varer": len(fundne), "ukendte": ukendte, "fejl": fejl}

    # ---------- valg af farve ----------
    def _filer(self, pid: int) -> dict[str, list[str]]:
        """farvekode -> filer, med den laveste vinkel (forfra) først."""
        ud: dict[str, list[str]] = {}
        mappe = self.mappe / str(int(pid))
        for f in sorted(mappe.glob("*.jpg")) if mappe.is_dir() else []:
            ud.setdefault(f.stem.split("_")[0], []).append(f.name)
        return ud

    def vis_fil(self, pid: int, kode: str) -> Path | None:
        filer = self._filer(pid).get(kode)
        return self.mappe / str(int(pid)) / "vis" / filer[0] if filer else None

    def forslag(self, mangler: list[dict]) -> list[dict]:
        """Varerne med billeder, der venter på et valg. foreslaaet: koden er tidligere valgt til en farve med samme navn."""
        with self.db.forbindelse() as c:
            kendt = {(r["farve"], r["kode"]) for r in c.execute("SELECT farve, kode FROM farvekode")}
        ud = []
        for m in mangler:
            koder = list(self._filer(m["id"]))
            if koder:
                ud.append({**m, "koder": [{"kode": k, "adresse": self.adresse([m["kort"]], k)} for k in koder],
                           "valg": [{"farve": f, "foreslaaet": next((k for k in koder if (f, k) in kendt), "")} for f in m["farver"]]})
        return ud

    def gem_valg(self, valg: list[tuple[int, str, str]], navne: dict[int, str]) -> int:
        """valg: (produkt, farve, farvekode). Lægger billederne på farverne og husker koderne."""
        mangler = {m["id"]: m for m in self.mangler(navne)}
        antal = 0
        with self.laas:
            for pid, farve, kode in valg:
                filer = self._filer(pid).get(kode)
                if pid not in mangler or farve not in mangler[pid]["farver"] or not filer:
                    continue  # farven har fået et billede i mellemtiden
                for f in filer:
                    self.egne.gem(pid, farve, (self.mappe / str(pid) / f).read_bytes())
                with self.db.forbindelse() as c:
                    c.execute("INSERT OR REPLACE INTO farvekode VALUES (?,?,?)", (farve, kode, nu_iso()))
                mangler[pid]["farver"].remove(farve)
                antal += 1
                if not mangler[pid]["farver"]:
                    self._ryd(pid)
        return antal

    def _ryd(self, pid: int) -> None:
        shutil.rmtree(self.mappe / str(int(pid)), ignore_errors=True)

    def ryd(self, pid: int) -> None:
        """Fjerner de ventende billeder til en vare. Billeder, der er lagt på varen, røres ikke."""
        with self.laas:
            self._ryd(pid)
