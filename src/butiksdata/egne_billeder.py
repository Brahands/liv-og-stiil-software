"""Billeder, som Brian selv lægger på en vare, når webshoppen ikke har et.

Et billede hører til én farve og kobles på alle farvens EDB-numre, så det følger varen, også når varelisten læses ind
igen, og kan sendes videre til webshoppen. JPG og PNG gemmes uændret. Andre formater laves om til PNG i fuld opløsning.
Ved siden af ligger en mindre kopi, som appen viser. Et fjernet billede bliver på disken og kan fortrydes.
Intet herfra sendes til SUMOshop.
"""
from __future__ import annotations

import io
import re
import unicodedata
from pathlib import Path
from urllib.parse import quote, quote_plus, urlsplit

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError

from ..db import nu_iso
from .produkter import Produkter, farver

pillow_heif.register_heif_opener()  # billeder fra iPhone (HEIC)
MAKS_BYTES = 40 * 1024 * 1024
VIS_SIDE = 1000
WEBSHOP_SIDE = 1160  # webshoppens billeder er 1160 x 1160


# Mærker, Brian har peget på som DK Company. Flere kan skrives ind på siden Leverandørernes billedsider
DK_COMPANY = {"b.young", "kaffe", "pulz"}
DK_ADRESSE = "https://assets.dkcompany.com/?styleCodes={varenr}"


def kort_varenr(varenr: str) -> str:
    """DK Companys varenumre har otte cifre og i DDD nogle gange et tillæg, fx 20806528-26."""
    return m[1] if (m := re.fullmatch(r"(\d{8})\D.*", varenr)) else varenr


class BilledFejl(ValueError):
    pass


def _navn(t: str) -> str:
    t = t.lower().replace("æ", "ae").replace("ø", "oe").replace("å", "aa")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:40]


class EgneBilleder:
    def __init__(self, data_dir: Path, produkter: Produkter):
        self.mappe = Path(data_dir) / "egne_billeder"
        self.produkter, self.db = produkter, produkter.db

    def vis_fil(self, bid: int) -> Path:
        return self.mappe / "vis" / f"{int(bid)}.jpg"

    def original(self, bid: int) -> Path | None:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT fil FROM eget_billede WHERE id=?", (bid,)).fetchone()
        return self.mappe / r[0] if r and r[0] else None

    def gem(self, pid: int, farve: str, data: bytes) -> int:
        p = self.produkter.hent(pid)
        varianter = farver(p).get(farve) if p else None
        if not varianter:
            raise BilledFejl("Farven findes ikke på varen længere. Opdatér siden, og prøv igen.")
        if len(data) > MAKS_BYTES:
            raise BilledFejl("Billedet er for stort (højst 40 MB).")
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
            art = im.format
            profil = im.info.get("icc_profile")
            drejet = ImageOps.exif_transpose(im)
            if art not in ("JPEG", "PNG"):
                if drejet.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                    drejet = drejet.convert("RGB")
                ud = io.BytesIO()
                drejet.save(ud, "PNG", icc_profile=profil)
                data = ud.getvalue()
            # Gennemsigtige billeder vises på hvid bund
            if drejet.has_transparency_data:
                rgba = drejet.convert("RGBA")
                vis = Image.new("RGB", rgba.size, "white")
                vis.paste(rgba, mask=rgba.getchannel("A"))
            else:
                vis = drejet.convert("RGB")
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError, SyntaxError) as e:
            raise BilledFejl("Filen er ikke et billede, appen kan læse. Brug for eksempel JPG, PNG, WEBP eller HEIC.") from e
        bredde, hoejde = vis.size
        vis.thumbnail((VIS_SIDE, VIS_SIDE))
        (self.mappe / "vis").mkdir(parents=True, exist_ok=True)
        with self.db.transaktion() as c:
            bid = c.execute("INSERT INTO eget_billede (fil, bredde, hoejde, orden, tid) SELECT '', ?, ?, COALESCE(MAX(orden),0)+1, ? "
                            "FROM eget_billede", (bredde, hoejde, nu_iso())).lastrowid
            fil = f"{varianter[0]['edbnr']}-{_navn(p['varenr'])}-{_navn(farve) or 'vare'}-{bid}.{'jpg' if art == 'JPEG' else 'png'}"
            c.executemany("INSERT INTO eget_billede_variant VALUES (?,?)", [(bid, v["edbnr"]) for v in varianter])
            c.execute("UPDATE eget_billede SET fil=? WHERE id=?", (fil, bid))
            (self.mappe / fil).write_bytes(data)
            vis.save(self.vis_fil(bid), "JPEG", quality=88, icc_profile=profil if im.mode in ("RGB", "RGBA", "P") else None)
        return bid

    def _paa_varen(self, pid: int, bid: int) -> None:
        with self.db.forbindelse() as c:
            if not c.execute("SELECT 1 FROM eget_billede_variant k JOIN variant v ON v.edbnr=k.edbnr WHERE k.billede_id=? "
                             "AND v.produkt_id=?", (bid, pid)).fetchone():
                raise BilledFejl("Billedet findes ikke på varen længere.")

    def fjern(self, pid: int, bid: int, fortryd: bool = False) -> None:
        self._paa_varen(pid, bid)
        with self.db.forbindelse() as c:
            c.execute("UPDATE eget_billede SET fjernet=? WHERE id=?", (None if fortryd else nu_iso(), bid))

    def hovedbillede(self, pid: int, bid: int) -> None:
        self._paa_varen(pid, bid)
        with self.db.forbindelse() as c:
            c.execute("UPDATE eget_billede SET orden=(SELECT MIN(orden)-1 FROM eget_billede) WHERE id=?", (bid,))

    # ---------- leverandørens billedside ----------
    def billedsider(self, navne: dict[int, str]) -> dict[int, str]:
        """navne: leverandørernes navne. DK Companys mærker har billedbanken som adresse, til der skrives en anden."""
        with self.db.forbindelse() as c:
            return {n: DK_ADRESSE for n, navn in navne.items() if navn.strip().lower() in DK_COMPANY} | dict(c.execute("SELECT levnr, adresse FROM billedside").fetchall())

    def gem_billedsider(self, adresser: dict[int, str]) -> None:
        """Gemmer adresserne. En tom adresse fjerner leverandørens billedside."""
        for a in adresser.values():
            try:
                d = urlsplit(a)
                ok = not a or d.scheme in ("https", "http") and "." in (d.hostname or "") and "{" not in d.netloc
            except ValueError:
                ok = False
            if not ok:
                raise BilledFejl(f"{a[:80]} er ikke en adresse. Den skal begynde med https://")
        with self.db.transaktion() as c:
            c.executemany("DELETE FROM billedside WHERE levnr=?", [(n,) for n in adresser])
            c.executemany("INSERT INTO billedside VALUES (?,?)", [(n, a) for n, a in adresser.items() if a])

    def soeg_adresse(self, p: dict, farve: str, levnavn: str) -> str:
        """Leverandørens billedside på netop den vare. Uden en billedside bliver det en billedsøgning på Google."""
        varenr = kort_varenr(p["varenr"])
        adresse = self.billedsider({p["levnr"]: levnavn}).get(p["levnr"], "")
        if not adresse:
            return "https://www.google.com/search?udm=2&q=" + quote_plus(" ".join(f"{levnavn} {varenr} {p['dessin']} {farve}".split()))
        for navn, v in (("{varenr}", varenr), ("{navn}", p["dessin"]), ("{farve}", farve)):
            adresse = adresse.replace(navn, quote(v, safe=""))
        return adresse

    def pr_farve(self, p: dict) -> list[dict]:
        """Varens farver med egne billeder og webshoppens, og om farven findes i SUMOshop. Farver på lager først."""
        ud = []
        for farve, varianter in farver(p).items():
            edb = {v["edbnr"] for v in varianter}
            sumo = {v["sumo_id"]: v["sumo_aktiv"] for v in varianter if v["sumo_id"]}
            ud.append({"farve": farve, "antal": sum(v["antal"] for v in varianter),
                       "egne": [{**b, "lille": max(b["bredde"], b["hoejde"]) < WEBSHOP_SIDE} for b in p["egne"] if b["edb"] & edb],
                       "webshop": list(dict.fromkeys(v["sumo_id"] for v in varianter if v["har_billede"])),
                       "tjekket": any(v["sumo_tjekket"] for v in varianter),  # appen har set efter et billede i webshoppen
                       "sumo": "ja" if any(sumo.values()) else "nej" if sumo else ""})
        return sorted(ud, key=lambda f: f["antal"] <= 0)
