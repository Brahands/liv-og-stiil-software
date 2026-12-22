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


# Mærker, Brian har peget på som DK Company. De er sat op fra start. Resten sættes op på varen eller under Webshop, Leverandører
DK_COMPANY = {"b.young", "kaffe", "pulz"}
DK_STED = {"id": 0, "navn": "DK Company", "adresse": "https://assets.dkcompany.com/?styleCodes={varenr}", "note": ""}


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

    # ---------- leverandørens billedsteder ----------
    def billedsteder(self, navne: dict[int, str]) -> dict[int, list[dict]]:
        """Leverandørnr. -> steder (id, navn, adresse, note). DK Companys mærker har billedbanken, til man selv retter det."""
        with self.db.forbindelse() as c:
            valgt = {r[0] for r in c.execute("SELECT levnr FROM billedsted_valgt")}
            raekker = c.execute("SELECT * FROM billedsted ORDER BY id").fetchall()
        ud = {n: [dict(DK_STED)] for n, navn in navne.items() if n not in valgt and navn.strip().lower() in DK_COMPANY}
        for r in raekker:
            ud.setdefault(r["levnr"], []).append({k: r[k] for k in ("id", "navn", "adresse", "note")})
        return ud

    def _ret_steder(self, c, levnr: int, levnavn: str) -> None:
        """Første gang stederne rettes, bliver det forudfyldte sted til et almindeligt."""
        if c.execute("INSERT OR IGNORE INTO billedsted_valgt VALUES (?)", (levnr,)).rowcount and levnavn.strip().lower() in DK_COMPANY:
            c.execute("INSERT INTO billedsted (levnr, navn, adresse) VALUES (?,?,?)", (levnr, DK_STED["navn"], DK_STED["adresse"]))

    def tilfoej_sted(self, levnr: int, levnavn: str, navn: str, adresse: str, note: str = "", erstat: int | None = None) -> bool:
        """Gemmer et sted. Står et af leverandørens varenumre i adressen, bliver det skiftet ud med varens eget hver gang.
        erstat: id på det sted, det nye afløser (0 er det forudfyldte). Dets note følger med.
        Returnerer, om adressen fører direkte til varen."""
        adresse = adresse.strip()
        if adresse and "://" not in adresse:
            adresse = "https://" + adresse
        try:
            d = urlsplit(adresse)
            ok = d.scheme in ("https", "http") and "." in (d.hostname or "") and "{" not in d.netloc and not re.search(r"\s", adresse)
        except ValueError:
            ok = False
        if not ok:
            raise BilledFejl("Adressen er ikke gyldig. Kopiér den fra feltet øverst i browseren.")
        with self.db.transaktion() as c:
            if "{" not in adresse:
                start = adresse.index(d.netloc) + len(d.netloc)
                numre = {n for r in c.execute("SELECT DISTINCT varenr FROM produkt WHERE levnr=?", (levnr,)) for n in (r[0], kort_varenr(r[0])) if len(n) >= 4}
                for n in sorted(numre, key=len, reverse=True):
                    m = re.search(rf"(?<![A-Za-z0-9]){re.escape(quote(n, safe=''))}(?![A-Za-z0-9])", adresse[start:], re.I)
                    if m:
                        adresse = adresse[:start + m.start()] + "{varenr}" + adresse[start + m.end():]
                        break
            self._ret_steder(c, levnr, levnavn)
            if erstat is not None:
                hvor, v = ("id=?", erstat) if erstat else ("adresse=?", DK_STED["adresse"])
                gammelt = c.execute(f"SELECT note FROM billedsted WHERE levnr=? AND {hvor}", (levnr, v)).fetchone()
                note = note or (gammelt[0] if gammelt else "")
                c.execute(f"DELETE FROM billedsted WHERE levnr=? AND {hvor}", (levnr, v))
            c.execute("INSERT INTO billedsted (levnr, navn, adresse, note) VALUES (?,?,?,?)",
                      (levnr, navn.strip()[:60] or d.hostname.removeprefix("www."), adresse, note.strip()[:200]))
        return "{" in adresse

    @staticmethod
    def sted_besked(direkte: bool) -> str:
        return ("Billedstedet er gemt. Appen fandt varenummeret i adressen, så knappen åbner den rigtige vare hver gang." if direkte else
                "Billedstedet er gemt. Der var ikke et varenummer i adressen, så knappen åbner den samme side hver gang, og du søger selv videre.")

    def fjern_sted(self, levnr: int, levnavn: str, sted: int) -> bool:
        """sted 0 er det forudfyldte."""
        with self.db.transaktion() as c:
            self._ret_steder(c, levnr, levnavn)
            if not sted:
                return c.execute("DELETE FROM billedsted WHERE levnr=? AND adresse=?", (levnr, DK_STED["adresse"])).rowcount > 0
            return c.execute("DELETE FROM billedsted WHERE levnr=? AND id=?", (levnr, sted)).rowcount > 0

    @staticmethod
    def sted_adresse(adresse: str, p: dict, farve: str = "") -> str:
        for navn, v in (("{varenr}", kort_varenr(p["varenr"])), ("{navn}", p["dessin"]), ("{farve}", farve)):
            adresse = adresse.replace(navn, quote(v, safe=""))
        return adresse

    def soeg(self, p: dict, farve: str, levnavn: str, steder: list[dict]) -> dict:
        """Adresserne på netop den vare: leverandørens egne steder, og en billedsøgning på nettet."""
        return {"steder": [{**s, "adresse": self.sted_adresse(s["adresse"], p, farve), "direkte": "{" in s["adresse"]} for s in steder],
                "nettet": "https://www.google.com/search?udm=2&q=" + quote_plus(" ".join(f"{levnavn} {kort_varenr(p['varenr'])} {p['dessin']} {farve}".split()))}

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
