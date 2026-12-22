"""Varemodtagelse i DDD: kladder i appen, som robotten taster ind i DDD-portalen.

Flowet (som Brian gør det i DDD): Lagersystem -> Varemodtagelse -> leverandør + faktura-/følgeseddelnr. -> OK.
For hver vare søges på leverandørens varenr. (eller dessin). Findes varen, skrives antal pr. farve/størrelse i
kladden. Findes den ikke, oprettes katalogvaren først (varegruppe, lev. varenr., dessin, kostpris, salgspris,
farve som fri tekst, størrelsessortiment, flueben i Botex Randers webshop). Ingen billeder: DDD kan ikke have dem.

Robotten stopper ved kladden. Brian trykker selv "Ajourfør varemodtagelse" på maskinen med labelprinteren.

Data ligger i varemodtagelse.db: DDD's leverandører, varegrupper og sortimenter (hentet af robotten),
hvilke leverandører der er "aktive" i appen, Brians valg af varegruppe pr. leverandør og varetype,
og selve modtagelserne med linjer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from ..db import Database, iso, nu, nu_iso

SKEMA = """
CREATE TABLE IF NOT EXISTS leverandoer (
    nr INTEGER PRIMARY KEY, navn TEXT NOT NULL, aktiv INTEGER NOT NULL DEFAULT 0, sidst_set TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS varegruppe (nr INTEGER PRIMARY KEY, navn TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sortiment (nr INTEGER PRIMARY KEY, navn TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS maskine (nr INTEGER PRIMARY KEY, navn TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS forslag (
    levnr INTEGER NOT NULL, ord TEXT NOT NULL, varegruppe INTEGER, sortiment INTEGER,
    PRIMARY KEY (levnr, ord));
CREATE TABLE IF NOT EXISTS modtagelse (
    id INTEGER PRIMARY KEY, levnr INTEGER NOT NULL, fakturanr TEXT NOT NULL, dato TEXT NOT NULL,
    maskine TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'kladde', oprettet TEXT NOT NULL, oprettet_af TEXT NOT NULL DEFAULT '',
    sendt TEXT, besked TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS linje (
    id INTEGER PRIMARY KEY, modtagelse_id INTEGER NOT NULL REFERENCES modtagelse(id) ON DELETE CASCADE,
    levvarenr TEXT NOT NULL DEFAULT '', dessin TEXT NOT NULL DEFAULT '', farve TEXT NOT NULL DEFAULT '',
    stoerrelse TEXT NOT NULL DEFAULT '', antal INTEGER NOT NULL, kost_oere INTEGER NOT NULL DEFAULT 0,
    salg_oere INTEGER NOT NULL DEFAULT 0, varegruppe INTEGER, sortiment INTEGER,
    status TEXT NOT NULL DEFAULT '', besked TEXT NOT NULL DEFAULT '',
    ean TEXT NOT NULL DEFAULT '', ean_kilde TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS indstilling (noegle TEXT PRIMARY KEY, vaerdi TEXT NOT NULL);
"""

STANDARD_MASKINE = "Claude"  # Brian 22-12-2026: DDD's mask3 ("Back office Kontor") hedder nu "Claude"
GAMLE_MASKINENAVNE = ("back office kontor",)  # gemte modtagelser og indstillinger flyttes til det nye navn

STATUS_TEKST = {"kladde": "Kladde", "koerer": "Robotten arbejder", "i_ddd": "Ligger i DDD's kladde", "fejl": "Fejl"}


class Fejl(ValueError):
    pass


def oere(tekst) -> int:
    """'1.234,50' / '1234.5' / '71,50' -> øre."""
    s = str(tekst or "").strip().replace(" ", "").replace("kr", "")
    if not s:
        return 0
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return round(float(s) * 100)
    except ValueError as e:
        raise Fejl(f"'{tekst}' er ikke et beløb.") from e


def kr_tekst(o: int) -> str:
    """Som DDD vil have det: 71,50"""
    return f"{o / 100:.2f}".replace(".", ",")


def varetype(dessin: str) -> str:
    """Sidste ord i dessin, fx 'pamila roll neck' -> 'neck', 'jiya bluse' -> 'bluse'. Bruges til at huske
    varegruppen pr. leverandør, så 'bukser' fra b.young næste gang foreslår samme varegruppe."""
    ord_ = re.findall(r"[a-zæøå]+", (dessin or "").lower())
    return ord_[-1] if ord_ else ""


@dataclass
class Variant:
    farve: str
    stoerrelse: str
    antal: int
    linje_id: int | None = None
    ean: str = ""  # leverandørens officielle EAN (kun brugt, når robotten selv opretter varen)


@dataclass
class Vare:
    """Én katalogvare i DDD (lev. varenr. + dessin) med de varianter, der skal modtages."""
    levvarenr: str
    dessin: str
    kost_oere: int
    salg_oere: int
    varegruppe: int | None
    sortiment: int | None
    varianter: list[Variant] = field(default_factory=list)
    lager_nul: bool = False
    opret: bool = True  # må robotten oprette varen, hvis den ikke findes i DDD ("Opret som nyt produkt")

    @property
    def farver(self) -> list[str]:
        return list(dict.fromkeys(v.farve for v in self.varianter if v.farve))

    @property
    def stk(self) -> int:
        return sum(v.antal for v in self.varianter)


def saml_varer(linjer: list[dict]) -> list[Vare]:
    """Linjerne (én pr. farve/størrelse) samles til katalogvarer på lev. varenr. (ellers dessin)."""
    varer: dict[str, Vare] = {}
    for l in linjer:
        noegle = (l["levvarenr"].strip().lower() or "d:" + l["dessin"].strip().lower())
        v = varer.get(noegle)
        if v is None:
            v = varer[noegle] = Vare(l["levvarenr"].strip(), l["dessin"].strip(), l["kost_oere"], l["salg_oere"],
                                     l["varegruppe"], l["sortiment"], opret=bool(l.get("opret", 1)))
        v.varianter.append(Variant(l["farve"].strip(), l["stoerrelse"].strip(), int(l["antal"]), l.get("id"),
                                   (l.get("ean") or "").strip()))
    return list(varer.values())


def find_hit(hits: list[dict], levvarenr: str, dessin: str) -> int | None:
    """Vælger rækken i DDD's søgeresultat: præcis lev. varenr., ellers præcis dessin. Ellers None (ny vare)."""
    lv, ds = levvarenr.strip().lower(), dessin.strip().lower()
    if lv:
        for i, h in enumerate(hits):
            if h["levvarenr"].strip().lower() == lv:
                return i
        return None  # et lev. varenr. er entydigt: findes det ikke, er varen ny
    for i, h in enumerate(hits):
        if ds and h["dessin"].strip().lower() == ds:
            return i
    return None


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", (s or "").upper())


FYLDORD = {"W", "WITH", "AND", "OG", "M", "MED"}


def farve_noegle(s: str) -> str:
    """Fakturaen skriver 'Sand w Black stripe', DDD 'SAND/BLACK STRIPE': begge -> 'BLACK SAND STRIPE'."""
    ord_ = re.findall(r"[A-ZÆØÅ0-9]+", (s or "").upper())
    return " ".join(sorted(o for o in ord_ if o not in FYLDORD))


def ean_gyldig(e: str) -> bool:
    e = str(e or "").strip()
    if len(e) != 13 or not e.isdigit():
        return False
    s = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(e[:12]))
    return (10 - s % 10) % 10 == int(e[12])


def fordel_antal(raekker: list[dict], varianter: list[Variant]) -> tuple[dict[int, int], list[Variant]]:
    """raekker: DDD's variantliste [{farve, stoerrelse}] i rækkefølge. Returnerer {rækkeindeks: antal} for
    de varianter, der findes, og listen af varianter, som DDD ikke har endnu."""
    idx = {(farve_noegle(r["farve"]), _norm(r["stoerrelse"])): i for i, r in enumerate(raekker)}
    fundet: dict[int, int] = {}
    mangler = []
    for v in varianter:
        i = idx.get((farve_noegle(v.farve), _norm(v.stoerrelse)))
        if i is None:
            mangler.append(v)
        else:
            fundet[i] = fundet.get(i, 0) + v.antal
    return fundet, mangler


def parse_liste(tekster: list[str]) -> list[tuple[int, str]]:
    """DDD's vedligeholdelseslister: '12 - By Brorson' -> (12, 'By Brorson')."""
    ud = []
    for t in tekster:
        m = re.match(r"\s*(\d+)\s*-\s*(.+?)\s*$", t or "")
        if m:
            ud.append((int(m.group(1)), m.group(2)))
    return ud


class Varemodtagelser:
    def __init__(self, data_dir: Path):
        self.db = Database(data_dir / "varemodtagelse.db", SKEMA)
        with self.db.forbindelse() as c:
            if "stoerrelser" not in [r["name"] for r in c.execute("PRAGMA table_info(sortiment)")]:
                c.execute("ALTER TABLE sortiment ADD COLUMN stoerrelser TEXT NOT NULL DEFAULT ''")
            if "opret" not in [r["name"] for r in c.execute("PRAGMA table_info(linje)")]:
                c.execute("ALTER TABLE linje ADD COLUMN opret INTEGER NOT NULL DEFAULT 1")
            for gl in GAMLE_MASKINENAVNE:
                c.execute("UPDATE modtagelse SET maskine=? WHERE lower(trim(maskine))=? AND status IN ('kladde','fejl')",
                          (STANDARD_MASKINE, gl))
                c.execute("UPDATE indstilling SET vaerdi=? WHERE noegle='standard_maskine' AND lower(trim(vaerdi))=?",
                          (STANDARD_MASKINE, gl))

    def varer_paa_vej(self) -> set[tuple[int, str]]:
        """(levnr, lev. varenr. med små bogstaver) på det seneste halve års varemodtagelser. De må ikke slettes i DDD."""
        with self.db.forbindelse() as c:
            return {(r[0], r[1].strip().lower()) for r in c.execute(
                "SELECT DISTINCT m.levnr, l.levvarenr FROM linje l JOIN modtagelse m ON m.id=l.modtagelse_id "
                "WHERE l.levvarenr<>'' AND m.oprettet>=?", (iso(nu() - timedelta(days=182)),))}

    # ---------- indstillinger ----------
    def indstilling(self, noegle: str, standard: str = "") -> str:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT vaerdi FROM indstilling WHERE noegle=?", (noegle,)).fetchone()
        return r["vaerdi"] if r else standard

    def gem_indstilling(self, noegle: str, vaerdi: str) -> None:
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO indstilling VALUES (?,?) ON CONFLICT(noegle) DO UPDATE SET vaerdi=excluded.vaerdi",
                      (noegle, vaerdi))

    # ---------- stamdata fra DDD ----------
    def gem_leverandoerer(self, lev: list[tuple[int, str]]) -> int:
        """Nye leverandører kommer ind som ikke-aktive. Aktiv-markeringen bevares."""
        t = nu_iso()
        with self.db.transaktion() as c:
            for nr, navn in lev:
                if nr <= 0:
                    continue
                c.execute("INSERT INTO leverandoer (nr, navn, aktiv, sidst_set) VALUES (?,?,0,?) "
                          "ON CONFLICT(nr) DO UPDATE SET navn=excluded.navn, sidst_set=excluded.sidst_set", (nr, navn, t))
        return len(lev)

    def gem_liste(self, tabel: str, raekker: list[tuple]) -> None:
        """Rækker er (nr, navn). Sortimenter kan også have størrelserne med: (nr, navn, ["XS", "S", ...])."""
        assert tabel in ("varegruppe", "sortiment", "maskine")
        if not raekker:
            return
        with self.db.transaktion() as c:
            c.execute(f"DELETE FROM {tabel}")
            if tabel == "sortiment":
                c.executemany("INSERT OR REPLACE INTO sortiment (nr, navn, stoerrelser) VALUES (?,?,?)",
                              [(r[0], r[1], "|".join(r[2]) if len(r) > 2 and r[2] else "") for r in raekker if r[0] > 0])
            else:
                c.executemany(f"INSERT OR REPLACE INTO {tabel} (nr, navn) VALUES (?,?)",
                              [(r[0], r[1]) for r in raekker if r[0] > 0])

    def leverandoerer(self, kun_aktive: bool = False) -> list[dict]:
        with self.db.forbindelse() as c:
            sql = "SELECT * FROM leverandoer" + (" WHERE aktiv=1" if kun_aktive else "") + " ORDER BY lower(navn)"
            return [dict(r) for r in c.execute(sql)]

    def leverandoer(self, nr: int) -> dict | None:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT * FROM leverandoer WHERE nr=?", (nr,)).fetchone()
        return dict(r) if r else None

    def saet_aktiv(self, nr: int, aktiv: bool) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE leverandoer SET aktiv=? WHERE nr=?", (1 if aktiv else 0, nr))

    def varegrupper(self) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute("SELECT * FROM varegruppe ORDER BY lower(navn)")]

    def sortimenter(self) -> list[dict]:
        with self.db.forbindelse() as c:
            rk = [dict(r) for r in c.execute("SELECT * FROM sortiment ORDER BY lower(navn)")]
        for r in rk:
            r["str_liste"] = [x for x in (r.get("stoerrelser") or "").split("|") if x]
        return rk

    def maskiner(self) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute("SELECT * FROM maskine ORDER BY nr")]

    # ---------- forslag ----------
    def forslag(self, levnr: int, dessin: str) -> dict:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT varegruppe, sortiment FROM forslag WHERE levnr=? AND ord=?",
                          (levnr, varetype(dessin))).fetchone()
            if not r:  # samme varetype hos en anden leverandør
                r = c.execute("SELECT varegruppe, sortiment FROM forslag WHERE ord=? LIMIT 1",
                              (varetype(dessin),)).fetchone()
        return dict(r) if r else {"varegruppe": None, "sortiment": None}

    def husk(self, levnr: int, dessin: str, varegruppe: int | None, sortiment: int | None) -> None:
        ord_ = varetype(dessin)
        if not ord_ or not varegruppe:
            return
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO forslag VALUES (?,?,?,?) ON CONFLICT(levnr, ord) DO UPDATE SET "
                      "varegruppe=excluded.varegruppe, sortiment=excluded.sortiment",
                      (levnr, ord_, varegruppe, sortiment))

    # ---------- modtagelser ----------
    def ny(self, levnr: int, fakturanr: str, dato: str, af: str, maskine: str = STANDARD_MASKINE) -> int:
        fakturanr = (fakturanr or "").strip()
        if not self.leverandoer(levnr):
            raise Fejl("Vælg en leverandør.")
        if not fakturanr:
            raise Fejl("Skriv faktura- eller følgeseddelnummeret.")
        maskine = self._tjek_maskine(maskine)
        with self.db.forbindelse() as c:
            return c.execute("INSERT INTO modtagelse (levnr, fakturanr, dato, maskine, oprettet, oprettet_af) "
                             "VALUES (?,?,?,?,?,?)", (levnr, fakturanr[:30], dato, (maskine or STANDARD_MASKINE).strip(),
                                                      nu_iso(), af)).lastrowid

    def _tjek_maskine(self, maskine: str) -> str:
        """Kladden skal ajourføres på en maskine, DDD kender (navnet ændres i DDD, fx mask3 -> 'Claude')."""
        maskine = (maskine or "").strip()
        navne = [m["navn"] for m in self.maskiner()]
        if navne and maskine not in navne:
            raise Fejl("Vælg den maskine, kladden skal ajourføres på." if not maskine else
                       f"Maskinen '{maskine}' findes ikke længere i DDD. Vælg en anden.")
        return maskine or STANDARD_MASKINE

    def saet_leverance(self, mid: int, levnr: int, fakturanr: str, dato: str, maskine: str) -> None:
        self._kan_rettes(mid)
        maskine = self._tjek_maskine(maskine)
        fakturanr = (fakturanr or "").strip()
        if not self.leverandoer(levnr):
            raise Fejl("Vælg en leverandør.")
        if not fakturanr:
            raise Fejl("Skriv faktura- eller følgeseddelnummeret.")
        with self.db.forbindelse() as c:
            c.execute("UPDATE modtagelse SET levnr=?, fakturanr=?, dato=?, maskine=? WHERE id=?",
                      (levnr, fakturanr[:30], dato, (maskine or STANDARD_MASKINE).strip(), mid))

    def saet_opret(self, mid: int, noegle: str, ja: bool) -> None:
        """Flueben "Opret som nyt produkt" for én vare (nøgle som i saml_varer)."""
        self._kan_rettes(mid)
        with self.db.forbindelse() as c:
            if noegle.startswith("d:"):
                c.execute("UPDATE linje SET opret=? WHERE modtagelse_id=? AND levvarenr='' AND lower(trim(dessin))=?",
                          (int(ja), mid, noegle[2:]))
            else:
                c.execute("UPDATE linje SET opret=? WHERE modtagelse_id=? AND lower(trim(levvarenr))=?", (int(ja), mid, noegle))

    def saet_maskine(self, mid: int, maskine: str) -> None:
        self._kan_rettes(mid)
        maskine = self._tjek_maskine(maskine)
        with self.db.forbindelse() as c:
            c.execute("UPDATE modtagelse SET maskine=? WHERE id=?", (maskine.strip(), mid))

    def hent(self, mid: int) -> dict | None:
        with self.db.forbindelse() as c:
            m = c.execute("SELECT m.*, l.navn AS levnavn FROM modtagelse m LEFT JOIN leverandoer l ON l.nr=m.levnr "
                          "WHERE m.id=?", (mid,)).fetchone()
            if not m:
                return None
            m = dict(m)
            m["linjer"] = [dict(r) for r in c.execute("SELECT * FROM linje WHERE modtagelse_id=? ORDER BY id", (mid,))]
        return m

    def liste(self, antal: int = 50) -> list[dict]:
        with self.db.forbindelse() as c:
            return [dict(r) for r in c.execute(
                "SELECT m.*, l.navn AS levnavn, (SELECT COALESCE(SUM(antal),0) FROM linje WHERE modtagelse_id=m.id) AS stk "
                "FROM modtagelse m LEFT JOIN leverandoer l ON l.nr=m.levnr ORDER BY m.id DESC LIMIT ?", (antal,))]

    def _kan_rettes(self, mid: int) -> dict:
        m = self.hent(mid)
        if not m:
            raise Fejl("Modtagelsen findes ikke.")
        if m["status"] not in ("kladde", "fejl"):
            raise Fejl("Modtagelsen er sendt til DDD og kan ikke rettes her.")
        return m

    def tilfoej_linjer(self, mid: int, *, levvarenr: str, dessin: str, farver: list[str], stoerrelser: list[str],
                       antal: dict[tuple[str, str], int], kost: str, salg: str,
                       varegruppe: int | None, sortiment: int | None, husk: bool = True, besked: str = "",
                       erstat: str = "", opret: bool = True) -> int:
        """Én vare med et antal pr. (farve, størrelse). Tomme antal springes over. husk=False for forslag fra
        fakturalæsningen: kun det, en person selv har valgt, huskes som varegruppe for varetypen."""
        m = self._kan_rettes(mid)
        levvarenr, dessin = levvarenr.strip(), dessin.strip()
        if not levvarenr and not dessin:
            raise Fejl("Skriv leverandørens varenr. eller dessin.")
        k, s = oere(kost), oere(salg)
        if s <= 0:
            raise Fejl("Salgsprisen mangler.")
        raekker = [(f, st, int(a)) for (f, st), a in antal.items() if a and int(a) > 0]
        if not raekker:
            raise Fejl("Skriv antal ud for mindst én farve/størrelse.")
        with self.db.transaktion() as c:
            if erstat:  # "Ret vare": den gamle vare (nøgle som i saml_varer) fjernes i samme transaktion
                if erstat.startswith("d:"):
                    c.execute("DELETE FROM linje WHERE modtagelse_id=? AND levvarenr='' AND lower(trim(dessin))=?",
                              (mid, erstat[2:]))
                else:
                    c.execute("DELETE FROM linje WHERE modtagelse_id=? AND lower(trim(levvarenr))=?", (mid, erstat))
            for f, st, a in raekker:
                c.execute("INSERT INTO linje (modtagelse_id, levvarenr, dessin, farve, stoerrelse, antal, kost_oere, "
                          "salg_oere, varegruppe, sortiment, status, besked, opret) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (mid, levvarenr, dessin, f.strip(), st.strip(), a, k, s, varegruppe, sortiment,
                           "tjek" if besked else "", besked, int(opret)))
        if husk:
            self.husk(m["levnr"], dessin, varegruppe, sortiment)
        return len(raekker)

    def slet_linje(self, mid: int, lid: int) -> None:
        self._kan_rettes(mid)
        with self.db.forbindelse() as c:
            c.execute("DELETE FROM linje WHERE id=? AND modtagelse_id=?", (lid, mid))

    def slet(self, mid: int) -> None:
        self._kan_rettes(mid)
        with self.db.forbindelse() as c:
            c.execute("DELETE FROM modtagelse WHERE id=?", (mid,))

    def saet_status(self, mid: int, status: str, besked: str = "") -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE modtagelse SET status=?, besked=?, sendt=CASE WHEN ?='i_ddd' THEN ? ELSE sendt END "
                      "WHERE id=?", (status, besked, status, nu_iso(), mid))

    def saet_ean(self, mid: int, fundet: dict[int, tuple[str, str]]) -> None:
        """fundet: {linje_id: (ean, kilde-URL)}"""
        self._kan_rettes(mid)
        with self.db.transaktion() as c:
            for lid, (ean, kilde) in fundet.items():
                c.execute("UPDATE linje SET ean=?, ean_kilde=? WHERE id=? AND modtagelse_id=?", (ean, kilde, lid, mid))

    def fjern_ean(self, mid: int, lid: int) -> None:
        self.saet_ean(mid, {lid: ("", "")})

    def saet_linje(self, lid: int, status: str, besked: str = "") -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE linje SET status=?, besked=? WHERE id=?", (status, besked, lid))
