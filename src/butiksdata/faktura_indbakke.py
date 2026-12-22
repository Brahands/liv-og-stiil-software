"""Faktura-indbakke: leverandørfakturaer og kreditnotaer, der videresendes til info@, hentes automatisk,
læses af AI og venter på godkendelse. Intet går videre, før en person trykker:
  Indlæs  -> der oprettes en varemodtagelse med linjerne (som så tjekkes og sendes til DDD)
  Slet    -> bilaget skjules (fx kreditnota på defekte varer).
Når alle PDF'er i en mail er behandlet, flyttes mailen i postkassen ned i undermappen "Behandlet".
Afsenderadressen huskes pr. leverandør, så næste faktura fra samme adresse får leverandøren sat af sig selv.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..db import Database, nu_iso
from ..integrationer.postkasse import Postkasse, PostkasseFejl
from . import faktura_ai
from .varemodtagelse import Fejl, Varemodtagelser

log = logging.getLogger(__name__)

SKEMA = """
CREATE TABLE IF NOT EXISTS faktura (
    id INTEGER PRIMARY KEY, noegle TEXT NOT NULL UNIQUE, modtaget TEXT NOT NULL, afsender TEXT NOT NULL DEFAULT '',
    emne TEXT NOT NULL DEFAULT '', filnavn TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ny',      -- ny / laest / fejl / indlaest / slettet
    dokumenttype TEXT NOT NULL DEFAULT '', leverandoer TEXT NOT NULL DEFAULT '', levnr INTEGER,
    fakturanr TEXT NOT NULL DEFAULT '', dato TEXT NOT NULL DEFAULT '', stk INTEGER NOT NULL DEFAULT 0,
    data TEXT NOT NULL DEFAULT '', besked TEXT NOT NULL DEFAULT '', modtagelse_id INTEGER,
    behandlet TEXT, behandlet_af TEXT);
CREATE TABLE IF NOT EXISTS efaktura (
    levnr INTEGER PRIMARY KEY, adresser TEXT NOT NULL DEFAULT '', kendetegn TEXT NOT NULL DEFAULT '');
"""

STATUS_TEKST = {"ukendt": "Ikke godkendt afsender", "ny": "Ikke læst", "laest": "Venter", "fejl": "Kunne ikke læses", "indlaest": "Indlæst",
                "slettet": "Slettet"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9æøå]", "", (s or "").lower())


def find_leverandoer(navn: str, leverandoerer: list[dict], husket: dict[str, int] | None = None) -> int | None:
    """DDD-leverandør ud fra navnet på fakturaen: husket valg, præcist navn, ellers det ene navn indeholder det andet."""
    n = _norm(navn)
    if not n:
        return None
    if husket and n in husket:
        return husket[n]
    for l in leverandoerer:
        if _norm(l["navn"]) == n:
            return l["nr"]
    kandidater = [l for l in leverandoerer if len(_norm(l["navn"])) >= 3 and (_norm(l["navn"]) in n or n in _norm(l["navn"]))]
    kandidater.sort(key=lambda l: (not l.get("aktiv"), -len(_norm(l["navn"]))))
    return kandidater[0]["nr"] if kandidater else None


def _liste(tekst: str) -> list[str]:
    return [x.strip().lower() for x in re.split(r"[,;\n]", tekst or "") if x.strip()]


def pdf_tekst(data: bytes, sider: int = 2) -> str:
    """Teksten på de første sider (tom for billed-PDF'er). Gratis, bruges kun til filteret."""
    try:
        import io
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            return "\n".join((s.extract_text() or "") for s in pdf.pages[:sider])
    except Exception:  # noqa: BLE001
        return ""


def match_filter(regler: list[dict], afsender: str, tekst: str) -> int | None:
    """Første leverandør, hvis afsenderadresse (eller @domæne) passer, eller hvis et kendetegn står i
    emne/filnavn/PDF-tekst. regler: [{'levnr', 'adresser', 'kendetegn'}]."""
    afs = (afsender or "").strip().lower()
    t = _norm(tekst)
    for r in regler:
        for a in _liste(r["adresser"]):
            if afs and (afs == a or (a.startswith("@") and afs.endswith(a))):
                return r["levnr"]
    for r in regler:
        for k in _liste(r["kendetegn"]):
            if len(_norm(k)) >= 3 and _norm(k) in t:
                return r["levnr"]
    return None


def dato_iso(tekst: str) -> str:
    """'03-12-2026' -> '2026-12-03'. Tom hvis den ikke kan læses."""
    m = re.match(r"^\s*(\d{1,2})[-./](\d{1,2})[-./](\d{4})\s*$", tekst or "")
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.match(r"^\s*(\d{4})-(\d{2})-(\d{2})", tekst or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


def laeg_i_modtagelse(vm: Varemodtagelser, mid: int, f: faktura_ai.Faktura) -> tuple[int, int, list[str]]:
    """Lægger fakturaens varer som linjer mærket 'tjek'. Returnerer (linjer, stk, advarsler)."""
    m = vm.hent(mid)
    adv = list(f.advarsler)
    if f.fakturanr and f.fakturanr.strip().lower() != (m["fakturanr"] or "").strip().lower():
        adv.insert(0, f"Fakturanummeret på PDF'en er {f.fakturanr}, men modtagelsen hedder {m['fakturanr']}.")
    linjer = stk = 0
    for v in f.varer:
        fs = vm.forslag(m["levnr"], v.dessin)
        if v.valgt:  # rettet og gemt på fakturaen: personens valg gælder og huskes
            vg, so, tjek = v.varegruppe, v.sortiment, "Fra fakturaen (gennemset)"
        else:
            vg, so = fs.get("varegruppe") or v.varegruppe, fs.get("sortiment") or v.sortiment
            tjek = "Fra fakturaen: tjek antal og priser" + ("" if fs.get("varegruppe") else ", og varegruppen hvis varen er ny")
        try:
            linjer += vm.tilfoej_linjer(
                mid, levvarenr=v.levvarenr, dessin=v.dessin, farver=[], stoerrelser=[], antal=v.antal,
                kost=f"{v.kost_oere / 100:.2f}", salg=f"{v.salg_oere / 100:.2f}",
                varegruppe=vg, sortiment=so, husk=v.valgt, besked=tjek, opret=v.opret)
            stk += sum(v.antal.values())
        except Fejl as e:
            adv.append(f"{v.levvarenr} {v.dessin}: {e}")
    return linjer, stk, adv


class FakturaIndbakke:
    def __init__(self, vm: Varemodtagelser, data_dir: Path, postkasse: Postkasse | None, ai_noegle: str = ""):
        self.vm = vm
        self.db = Database(vm.db.sti, SKEMA)
        self.mappe = Path(data_dir) / "fakturaer" / "indbakke"
        self.postkasse = postkasse
        self.katalog = None  # Varekatalog, sat af VaremodtagelseTjeneste: viser om varerne findes i DDD
        self.ai_noegle = ai_noegle

    # ---------- data ----------
    def liste(self, vis_alle: bool = False) -> list[dict]:
        with self.db.forbindelse() as c:
            sql = "SELECT * FROM faktura" + ("" if vis_alle else " WHERE status NOT IN ('slettet','indlaest','ukendt')")
            return [dict(r) for r in c.execute(sql + " ORDER BY modtaget DESC LIMIT 200")]

    def hent(self, fid: int) -> dict | None:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT * FROM faktura WHERE id=?", (fid,)).fetchone()
        return dict(r) if r else None

    def pdf(self, fid: int) -> bytes | None:
        sti = self.mappe / f"{fid}.pdf"
        return sti.read_bytes() if sti.exists() else None

    def ukendte(self) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute("SELECT * FROM faktura WHERE status='ukendt' ORDER BY modtaget DESC LIMIT 100")]

    def antal_venter(self) -> int:
        with self.db.forbindelse() as c:
            return c.execute("SELECT COUNT(*) FROM faktura WHERE status IN ('ny','laest','fejl')").fetchone()[0]

    def _husket(self) -> dict[str, int]:
        t = self.vm.indstilling("levnavne")
        return {k: int(v) for k, v in (json.loads(t) if t else {}).items()}

    def _husk(self, navn: str, afsender: str, levnr: int) -> None:
        """Leverandørens navn på fakturaen og afsenderadressen huskes, så de næste gang giver samme leverandør."""
        h = self._husket()
        if _norm(navn):
            h[_norm(navn)] = levnr
        if afsender and "@" in afsender:
            h["@" + afsender.lower()] = levnr
        self.vm.gem_indstilling("levnavne", json.dumps(h))

    def _flyt_hvis_faerdig(self, fid: int) -> None:
        """Er alle PDF'er i mailen indlæst eller slettet, flyttes mailen ned i 'Behandlet'."""
        fk = self.hent(fid)
        mail_id = fk["noegle"].split("/")[0]
        with self.db.forbindelse() as c:
            aabne = c.execute("SELECT COUNT(*) FROM faktura WHERE noegle LIKE ? AND status NOT IN ('indlaest','slettet')",
                              (mail_id + "/%",)).fetchone()[0]
        if aabne or not self.postkasse or not self.postkasse.klar:
            return
        try:
            self.postkasse.flyt_til_behandlet(mail_id)
            besked = "Mailen er flyttet til Behandlet."
        except PostkasseFejl as e:
            besked = f"Mailen blev ikke flyttet: {e}"
        except Exception as e:  # noqa: BLE001
            log.exception("Flytning af mail fejlede")
            besked = f"Mailen blev ikke flyttet: {e}"
        with self.db.forbindelse() as c:
            c.execute("UPDATE faktura SET besked=? WHERE noegle LIKE ?", (besked, mail_id + "/%"))

    # ---------- filter: hvilke leverandører der må komme igennem ----------
    @property
    def filter_aktiv(self) -> bool:
        return self.vm.indstilling("efaktura_filter", "1") == "1"

    def regler(self) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute("SELECT * FROM efaktura ORDER BY levnr")]

    def gem_regler(self, regler: dict[int, tuple[str, str]], filter_aktiv: bool) -> None:
        """regler: levnr -> (adresser, kendetegn). Leverandører, der ikke er med, slås fra."""
        with self.db.transaktion() as c:
            c.execute("DELETE FROM efaktura")
            for levnr, (adr, ken) in regler.items():
                c.execute("INSERT INTO efaktura VALUES (?,?,?)", (levnr, ", ".join(_liste(adr)), ", ".join(_liste(ken))))
        self.vm.gem_indstilling("efaktura_filter", "1" if filter_aktiv else "0")

    def godkend_afsender(self, fid: int, levnr: int) -> None:
        """Fra et ikke-godkendt bilag: leverandøren slås til, afsenderadressen tilføjes, og bilaget læses."""
        fk = self.hent(fid)
        if not fk:
            raise Fejl("Bilaget findes ikke.")
        with self.db.forbindelse() as c:
            r = c.execute("SELECT * FROM efaktura WHERE levnr=?", (levnr,)).fetchone()
            adr = _liste(r["adresser"]) if r else []
            ken = r["kendetegn"] if r else (self.vm.leverandoer(levnr) or {}).get("navn", "")
            if fk["afsender"] and fk["afsender"].lower() not in adr:
                adr.append(fk["afsender"].lower())
            c.execute("INSERT INTO efaktura VALUES (?,?,?) ON CONFLICT(levnr) DO UPDATE SET adresser=excluded.adresser",
                      (levnr, ", ".join(adr), ken))
            c.execute("UPDATE faktura SET levnr=? WHERE id=?", (levnr, fid))
        self.laes_igen(fid)

    def _filtrer(self, fid: int, afsender: str, emne: str, filnavn: str, data: bytes) -> bool:
        """True hvis bilaget må læses af AI. Ellers markeres det 'ukendt' og koster intet."""
        if not self.filter_aktiv:
            return True
        levnr = match_filter(self.regler(), afsender, f"{emne}\n{filnavn}\n{pdf_tekst(data)}")
        with self.db.forbindelse() as c:
            if levnr:
                c.execute("UPDATE faktura SET levnr=? WHERE id=?", (levnr, fid))
            else:
                c.execute("UPDATE faktura SET status='ukendt', besked='Afsenderen er ikke valgt under Opsætning. "
                          "Bilaget er ikke læst.' WHERE id=?", (fid,))
        return bool(levnr)

    # ---------- hent fra postkassen ----------
    def tilfoej(self, noegle: str, modtaget: str, afsender: str, emne: str, filnavn: str, data: bytes) -> int | None:
        with self.db.forbindelse() as c:
            try:
                fid = c.execute("INSERT INTO faktura (noegle, modtaget, afsender, emne, filnavn) VALUES (?,?,?,?,?)",
                                (noegle, modtaget or nu_iso(), afsender, emne[:200], filnavn[:200])).lastrowid
            except Exception:  # noqa: BLE001 - kendt i forvejen (UNIQUE)
                return None
        self.mappe.mkdir(parents=True, exist_ok=True)
        (self.mappe / f"{fid}.pdf").write_bytes(data)
        return fid

    def hent_nye(self) -> str:
        """Kaldes hvert 10. minut. Henter nye PDF-bilag og læser dem med AI. Returnerer en statustekst."""
        if not self.postkasse or not self.postkasse.klar:
            return "Postkassen er ikke sat op."
        with self.db.forbindelse() as c:
            kendte = {r[0] for r in c.execute("SELECT noegle FROM faktura")}
        siden = self.vm.indstilling("indbakke_siden")
        if not siden:  # første gang: de sidste 14 dage
            siden = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.vm.gem_indstilling("indbakke_siden", siden)
        try:
            nye = self.postkasse.nye_bilag(kendte, siden)
        except PostkasseFejl as e:
            self.vm.gem_indstilling("indbakke_status", f"Fejl: {e}")
            return str(e)
        nye_id, laest = [], 0
        for b in reversed(nye):
            fid = self.tilfoej(b.noegle, b.modtaget, b.afsender, b.emne, b.filnavn, b.data)
            if fid:
                nye_id.append(fid)
                if self._filtrer(fid, b.afsender, b.emne, b.filnavn, b.data):
                    self.laes(fid)
                    laest += 1
        status = f"Tjekket {datetime.now():%d-%m-%Y %H:%M}: {len(nye_id)} nye bilag" + \
            (f", {laest} læst, {len(nye_id) - laest} fra ikke godkendte afsendere." if len(nye_id) - laest else ".")
        self.vm.gem_indstilling("indbakke_status", status)
        return status

    # ---------- AI ----------
    def laes(self, fid: int) -> None:
        if not self.ai_noegle:
            return  # bliver stående som "Ikke læst", til der er en nøgle
        try:
            f = faktura_ai.laes(self.pdf(fid) or b"", self.ai_noegle, self.vm.varegrupper(), self.vm.sortimenter())
        except faktura_ai.AiFejl as e:
            with self.db.forbindelse() as c:
                c.execute("UPDATE faktura SET status='fejl', besked=? WHERE id=?", (str(e), fid))
            return
        fk = self.hent(fid)
        levnr = fk["levnr"] or self._husket().get("@" + (fk["afsender"] or "").lower()) or \
            find_leverandoer(f.leverandoer, self.vm.leverandoerer(), self._husket())
        with self.db.forbindelse() as c:
            c.execute("UPDATE faktura SET status='laest', dokumenttype=?, leverandoer=?, levnr=?, fakturanr=?, dato=?, "
                      "stk=?, data=?, besked='' WHERE id=?",
                      (f.dokumenttype, f.leverandoer, levnr, f.fakturanr, dato_iso(f.dato),
                       sum(sum(v.antal.values()) for v in f.varer), json.dumps(faktura_ai.til_json(f), ensure_ascii=False),
                       fid))

    def til_visning(self, fk: dict) -> dict | None:
        """Fakturaens data til siden: hver vare med farver x størrelser og forslag til varegruppe."""
        if not fk or not fk["data"]:
            return None
        d = json.loads(fk["data"])
        for v in d["varer"]:
            st = list(v.get("stoerrelser") or []) or list(dict.fromkeys(a[1] for a in v["antal"]))
            for a in v["antal"]:
                if a[1] not in st:
                    st.append(a[1])
            farver = list(dict.fromkeys(a[0] for a in v["antal"])) or [""]
            ant = {(a[0], a[1]): a[2] for a in v["antal"]}
            v["str_liste"], v["farve_liste"] = faktura_ai.sorter_stoerrelser(st), farver
            st = v["str_liste"]
            v["gitter"] = [[ant.get((f, x), 0) for x in st] for f in farver]
            v["noegle"] = (v["levvarenr"] or "").strip().lower() or "d:" + (v["dessin"] or "").strip().lower()
            if not v.get("valgt") and fk["levnr"]:
                fs = self.vm.forslag(fk["levnr"], v["dessin"])
                v["varegruppe"] = fs.get("varegruppe") or v["varegruppe"]
                v["sortiment"] = fs.get("sortiment") or v["sortiment"]
        fundet = self.katalog.findes(fk["levnr"], [v["noegle"] for v in d["varer"]]) if self.katalog else {}
        for v in d["varer"]:
            v["findes"] = v["noegle"] in fundet
        d["katalog_klar"] = bool(self.katalog and self.katalog.klar)
        return d

    def gem_rettelser(self, fid: int, levnr: int | None, fakturanr: str, dato: str, fragt: float,
                      varer: list[dict]) -> None:
        """Rettelser fra siden. varer: [{'levvarenr','dessin','kost_oere','salg_oere','varegruppe','sortiment',
        'stoerrelser': [...], 'antal': {(farve, str): n}}] i samme rækkefølge som fakturaen."""
        fk = self.hent(fid)
        if not fk or not fk["data"] or fk["status"] not in ("laest",):
            raise Fejl("Fakturaen kan ikke rettes.")
        f = faktura_ai.fra_json(json.loads(fk["data"]))
        nye = []
        for v in varer:
            antal = {k: n for k, n in v["antal"].items() if n > 0}
            if not antal:
                continue  # en vare uden antal fjernes
            nye.append(faktura_ai.FakturaVare(v["levvarenr"].strip(), v["dessin"].strip(), v["kost_oere"], v["salg_oere"],
                                              v["varegruppe"], v["sortiment"], antal, False, True, v["stoerrelser"],
                                              bool(v.get("opret"))))
        f.varer, f.fakturanr, f.dato, f.fragt = nye, fakturanr.strip() or f.fakturanr, dato or f.dato, fragt
        with self.db.forbindelse() as c:
            c.execute("UPDATE faktura SET data=?, levnr=?, fakturanr=?, dato=?, stk=? WHERE id=?",
                      (json.dumps(faktura_ai.til_json(f), ensure_ascii=False), levnr, f.fakturanr, dato_iso(f.dato),
                       sum(sum(v.antal.values()) for v in nye), fid))

    def laes_igen(self, fid: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE faktura SET status='ny', besked='' WHERE id=? AND status IN ('ny','laest','fejl','ukendt')", (fid,))
        self.laes(fid)

    # ---------- godkendelse ----------
    def indlaes(self, fid: int, levnr: int, fakturanr: str, dato: str, maskine: str, af: str) -> int:
        fk = self.hent(fid)
        if not fk:
            raise Fejl("Bilaget findes ikke.")
        if fk["status"] == "indlaest" and fk["modtagelse_id"]:
            return fk["modtagelse_id"]
        if fk["status"] != "laest" or not fk["data"]:
            raise Fejl("Bilaget er ikke læst endnu.")
        if fk["dokumenttype"] != "faktura":
            raise Fejl("Kun fakturaer kan indlæses som varemodtagelse. En kreditnota slettes her og krediteres i DDD.")
        f = faktura_ai.fra_json(json.loads(fk["data"]))
        mid = self.vm.ny(levnr, fakturanr or f.fakturanr, dato or fk["dato"] or datetime.now().date().isoformat(), af, maskine)
        laeg_i_modtagelse(self.vm, mid, f)
        self._husk(f.leverandoer, fk["afsender"], levnr)
        with self.db.forbindelse() as c:
            c.execute("UPDATE faktura SET status='indlaest', levnr=?, modtagelse_id=?, behandlet=?, behandlet_af=? "
                      "WHERE id=?", (levnr, mid, nu_iso(), af, fid))
        self._flyt_hvis_faerdig(fid)
        return mid

    def slet(self, fid: int, af: str) -> None:
        with self.db.forbindelse() as c:
            n = c.execute("UPDATE faktura SET status='slettet', behandlet=?, behandlet_af=? WHERE id=? "
                          "AND status!='indlaest'", (nu_iso(), af, fid)).rowcount
        if n:
            self._flyt_hvis_faerdig(fid)

    def fortryd(self, fid: int) -> None:
        """En slettet faktura tilbage i listen (mailen bliver i Behandlet)."""
        with self.db.forbindelse() as c:
            c.execute("UPDATE faktura SET status=CASE WHEN data='' THEN 'ukendt' ELSE 'laest' END, behandlet=NULL, "
                      "behandlet_af=NULL WHERE id=? AND status='slettet'", (fid,))
