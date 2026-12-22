"""Tekster på varerne i SUMOshop: beskrivelse, meta-titel og meta-beskrivelse.

Claude (Anthropic) skriver et forslag ud fra varens TEKSTDATA i SUMOshop (navn, mærke, farver, størrelser og den
beskrivelse, der står der i forvejen). Billeder sendes aldrig til AI: DK Companys vilkår forbyder det.

En person læser forslaget, retter det og trykker Acceptér. Først da sendes teksterne til SUMOshop. Før hver ændring
gemmes de gamle tekster, så ændringen kan lægges tilbage med "Fortryd".

Skrivning: PUT /restapi/commodity/{id} med kun de felter, der ændres. Testet på vare 332849 den 22-12-2026 med
metadescription (svar 200, status "1"). Testmiljøet skriver aldrig i SUMOshop, medmindre SUMOSHOP_SKRIV_I_TEST=1.
"""
from __future__ import annotations

import html
import json
import re
from collections.abc import Callable

import httpx

from ..db import Database, nu_iso
from ..integrationer.sumoshop import SHOP, SumoFejl, SumoShop

MODEL = "claude-opus-5-5"
FELTER = ("description", "metatitle", "metadescription")
NAVNE = {"description": "Beskrivelse", "metatitle": "Meta-titel", "metadescription": "Meta-beskrivelse"}
GRAENSER = {"metatitle": (0, 60), "metadescription": (120, 155)}  # tegn, som Google viser dem
TILLADTE_TAGS = {"p", "br", "strong", "b", "em", "i", "ul", "ol", "li"}

SKEMA_DB = """
CREATE TABLE IF NOT EXISTS forslag (
    sumo_id INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    metatitle TEXT NOT NULL,
    metadescription TEXT NOT NULL,
    noter TEXT NOT NULL DEFAULT '[]',
    lavet TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'forslag',  -- forslag | godkendt
    godkendt TEXT,
    godkendt_af TEXT
);
CREATE TABLE IF NOT EXISTS aendring (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sumo_id INTEGER NOT NULL,
    tid TEXT NOT NULL,
    bruger TEXT NOT NULL,
    foer TEXT NOT NULL,   -- JSON: teksterne i SUMOshop lige før ændringen
    efter TEXT NOT NULL,  -- JSON: kun de felter, der blev sendt
    fortrudt TEXT
);
CREATE INDEX IF NOT EXISTS aendring_vare ON aendring(sumo_id);
"""

AI_SKEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["description", "metatitle", "metadescription", "usikkerheder"],
    "properties": {
        "description": {"type": "string"},
        "metatitle": {"type": "string"},
        "metadescription": {"type": "string"},
        "usikkerheder": {"type": "array", "items": {"type": "string"}},
    },
}

SYSTEM = """Du skriver produkttekster til webshoppen livogstiil.dk for Liv & Stiil, en butik med dametøj i Randers.
Du får varens data fra webshoppen som JSON. Skriv på dansk.

Under "fra_kassesystemet" står leverandøren fra butikkens kassesystem. Det er som regel mærket (fx Kaffe, b.young),
men ikke hvis det er et samlenavn som "Multi brand". "farve_og_stoerrelse" er skrevet som FARVE/STØRRELSE.

Regler:
- Brug KUN fakta, der står i dataene: navn, mærke, farve, materiale, kategori og den beskrivelse,
  der står der i forvejen. Opfind aldrig pasform, længde, ærmer, halsudskæring, detaljer, vaskeanvisning eller
  materialer. Er noget uklart eller mangler, så skriv det i "usikkerheder" i stedet for at gætte.
- Teksterne må ALDRIG nævne, at oplysninger mangler, eller bede kunden spørge i butikken. Det hører kun til i
  "usikkerheder". Er der kun navn, mærke og farve, så skriv en kort beskrivelse med det, der er kendt.
- Skriv ikke noget om mærkets land, historie eller stil, og beskriv ikke farven ud over dens navn. Må du antage noget,
  så lad det blive ude af teksterne.
- Nævn ALDRIG størrelser i teksterne. Webshoppen viser selv dem, der er på lager, og de skifter.
- Tonen er varm, enkel og konkret, som en dygtig ekspedient. Ingen overdrivelser, ingen udråbstegn, ingen emojis.
- description: HTML med 2-3 korte afsnit i <p>. Første afsnit siger, hvad varen er. Andet giver et enkelt forslag
  til, hvad den kan styles med. Til sidst et afsnit med de kendte fakta, fx
  "<p>Farve: Dark Sapphire<br>Materiale: 95 % bomuld, 5 % elastan</p>".
  Faktaafsnittet har kun de linjer, der er kendt.
  Kun tags: p, br, strong.
- metatitle: højst 60 tegn. Form: "<varens navn> – <farve> | Liv & Stiil". Udelad farven, hvis den ikke er kendt,
  eller hvis titlen ellers bliver for lang.
- metadescription: 120-155 tegn. Konkret om netop denne vare, nævn mærket og Liv & Stiil. Ingen generiske
  sætninger som "kig forbi og se det store udvalg".
"""


class TeksterFejl(Exception):
    pass


class Afvist(TeksterFejl):
    """SUMOshop sagde klart nej, så intet er ændret."""


def ren(v) -> str:
    """SUMOshop sender beskrivelsen pakket ind i <![CDATA[...]]>."""
    t = str(v or "").strip()
    m = re.fullmatch(r"<!\[CDATA\[(.*)\]\]>", t, re.S)
    return (m.group(1) if m else t).strip()


def rens_html(t: str) -> str:
    """Kun simple tags, uden attributter. Alt andet escapes, så teksten kan vises sikkert på siden."""
    dele = re.split(r"(<[^>]*>)", t or "")
    ud = []
    for d in dele:
        m = re.fullmatch(r"<\s*(/?)\s*([a-zA-Z0-9]+)[^>]*?(/?)\s*>", d)
        if m and m.group(2).lower() in TILLADTE_TAGS:
            tag = m.group(2).lower()
            ud.append(f"<{m.group(1)}{tag}>" if tag != "br" else "<br>")
        else:
            ud.append(html.escape(html.unescape(d), quote=False))
    return "".join(ud).strip()


def til_tekst(t: str) -> str:
    """HTML -> almindelig tekst, til AI'en og til at sammenligne."""
    t = re.sub(r"<\s*br\s*/?>|</p>", "\n", t or "", flags=re.I)
    return re.sub(r"[ \t]+", " ", html.unescape(re.sub(r"<[^>]+>", "", t))).strip()


def _ens(a: str, b: str) -> bool:
    return " ".join(til_tekst(ren(a)).split()) == " ".join(til_tekst(ren(b)).split())


def advarsler(felter: dict) -> list[str]:
    ud = []
    for f, (mn, mx) in GRAENSER.items():
        n = len(felter.get(f) or "")
        if n > mx:
            ud.append(f"{NAVNE[f]} er {n} tegn. Google viser kun omkring {mx}.")
        elif n < mn:
            ud.append(f"{NAVNE[f]} er kun {n} tegn. {mn}-{mx} er bedst.")
    return ud


_VARE_FELTER = ("title", "description", "metatitle", "metakeywords")
_VARIANT = re.compile(r"colou?r|farve|size|str", re.I)
_NAVNE = re.compile(r"categor|section|sektion|kategori|brand|maerke|mærke", re.I)


def _til_ai(vare: dict, ddd: dict | None = None) -> str:
    """Kun varens tekstdata: navn, tekster, farver/størrelser (uden antal) og navne på mærke, kategorier og sektioner.
    Priser, lager, datoer, id'er og billeder kommer aldrig med (felterne er valgt ud, ikke sorteret fra)."""
    ud: dict = {}
    for f in _VARE_FELTER:
        if str(vare.get(f) or "").strip():
            ud[f] = til_tekst(ren(vare[f]))
    for k, v in vare.items():  # navne, aldrig id'er
        if _NAVNE.search(str(k)) and not re.search(r"id$|_id|ids", str(k), re.I):
            navne = [x for x in (v if isinstance(v, list) else [v]) if isinstance(x, str) and x.strip()]
            navne += [str(x.get("title") or x.get("name") or "") for x in (v if isinstance(v, list) else [v]) if isinstance(x, dict)]
            if navne := [n.strip() for n in navne if n.strip()]:
                ud[k] = navne
    varianter = []
    for i in vare.get("items") or []:
        if isinstance(i, dict):
            v = {k: str(x).strip() for k, x in i.items() if _VARIANT.search(str(k)) and isinstance(x, str) and x.strip()}
            if v and v not in varianter:
                varianter.append(v)
    if varianter:
        ud["varianter"] = varianter[:60]
    if ddd:
        ud["fra_kassesystemet"] = ddd
    return json.dumps(ud, ensure_ascii=False)[:12000]


def ddd_opslag(produkter, leverandoernavne: Callable[[], dict]) -> Callable[[int], dict]:
    """sumo_id -> fakta fra DDD: leverandør (som regel mærket), leverandørens varenr., navn og farver/størrelser."""
    def opslag(sumo_id: int) -> dict:
        with produkter.db.forbindelse() as c:
            rs = c.execute("SELECT p.levnr, p.varenr, p.dessin, v.tekst FROM sumo_variant k JOIN variant v ON v.edbnr=k.edbnr "
                           "JOIN produkt p ON p.id=v.produkt_id WHERE k.sumo_id=? ORDER BY v.nr", (int(sumo_id),)).fetchall()
        if not rs:
            return {}
        navne = leverandoernavne()
        ud = {"leverandoer": navne.get(rs[0]["levnr"], ""), "leverandoerens_varenr": rs[0]["varenr"], "navn": rs[0]["dessin"],
              "farve_og_stoerrelse": list(dict.fromkeys(r["tekst"] for r in rs))}
        return {k: v for k, v in ud.items() if v}
    return opslag


def ai_forslag(vare: dict, noegle: str, ddd: dict | None = None) -> dict:
    try:
        import anthropic
    except ImportError as e:
        raise TeksterFejl("Python-pakken 'anthropic' mangler. Kør start.bat igen, så den installeres.") from e
    if not noegle:
        raise TeksterFejl("Der er ingen AI-nøgle. Skriv ANTHROPIC_API_KEY=sk-ant-... i .env på MSI'en og genstart appen.")
    client = anthropic.Anthropic(api_key=noegle, timeout=300)
    try:
        with client.beta.messages.stream(
            model=MODEL,
            max_tokens=8000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": AI_SKEMA}},
            messages=[{"role": "user", "content": "Varens data:\n" + _til_ai(vare, ddd) + "\n\nSkriv teksterne."}],
        ) as s:
            svar = s.get_final_message()
    except anthropic.AuthenticationError as e:
        raise TeksterFejl("AI-nøglen blev afvist af Anthropic. Tjek ANTHROPIC_API_KEY i .env.") from e
    except anthropic.RateLimitError as e:
        raise TeksterFejl("Anthropic har for travlt lige nu. Prøv igen om lidt.") from e
    except anthropic.APIStatusError as e:
        raise TeksterFejl(f"Fejl fra Anthropic ({e.status_code}): {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise TeksterFejl("Kunne ikke få forbindelse til Anthropic.") from e
    if svar.stop_reason in ("refusal", "max_tokens"):
        raise TeksterFejl("AI'en gav ikke et brugbart forslag. Prøv igen.")
    try:
        return json.loads(next((b.text for b in svar.content if b.type == "text"), ""))
    except ValueError as e:
        raise TeksterFejl("AI'en svarede ikke med gyldige data.") from e


class SumoSkriv:
    """Det eneste sted, appen ændrer en vare i SUMOshop. Kun tekstfelterne i FELTER."""

    def __init__(self, bruger: str, noegle: str, klient: httpx.Client | None = None):
        self._login = (bruger, noegle)
        self._klient = klient or httpx.Client(timeout=60, follow_redirects=False)

    def ret(self, vare_id: int, felter: dict) -> None:
        if not felter or set(felter) - set(FELTER):
            raise TeksterFejl("Kun beskrivelse, meta-titel og meta-beskrivelse må ændres.")
        try:
            r = self._klient.put(f"{SHOP}/restapi/commodity/{int(vare_id)}", auth=self._login, json=felter,
                                 headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise TeksterFejl(f"Webshoppen svarer ikke ({type(e).__name__}). Teksterne kan være ændret alligevel. "
                              "Tjek varen, og brug Fortryd om nødvendigt.") from e
        try:
            svar = r.json()
        except ValueError:
            svar = None
        svar = svar if isinstance(svar, dict) else {}
        if r.status_code == 200 and str(svar.get("status")) == "1":
            return
        grund = f"(svar {r.status_code}: {str(svar.get('message') or r.text)[:200]})"
        if 400 <= r.status_code < 500 or (r.status_code == 200 and "status" in svar):
            raise Afvist(f"SUMOshop ændrede ikke varen {grund}.")
        raise TeksterFejl(f"SUMOshop svarede med en fejl {grund}. Teksterne kan være ændret alligevel. "
                          "Tjek varen, og brug Fortryd om nødvendigt.")


class Produkttekster:
    def __init__(self, data_dir, sumo: SumoShop, skriv: SumoSkriv | None, noegle: str = "",
                 ai: Callable[..., dict] = ai_forslag, ddd: Callable[[int], dict] | None = None):
        self.db = Database(data_dir / "produkttekster.db", SKEMA_DB)
        self.sumo, self.skriv, self.noegle, self.ai, self.ddd = sumo, skriv, noegle, ai, ddd

    @property
    def kan_skrive(self) -> bool:
        return self.skriv is not None and self.sumo.klar

    # --- læs ---
    def status(self, sumo_ider) -> dict[int, str]:
        """sumo_id -> "mangler" | "forslag" | "godkendt"."""
        ider = [int(i) for i in sumo_ider]
        kendt = {}
        with self.db.forbindelse() as c:
            for i in range(0, len(ider), 500):
                del_ = ider[i:i + 500]
                for r in c.execute(f"SELECT sumo_id, status FROM forslag WHERE sumo_id IN ({','.join('?' * len(del_))})", del_):
                    kendt[r["sumo_id"]] = r["status"]
        return {i: kendt.get(i, "mangler") for i in ider}

    def forslag(self, sumo_id: int) -> dict | None:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT * FROM forslag WHERE sumo_id=?", (int(sumo_id),)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["noter"] = json.loads(d["noter"])
        return d

    def aendringer(self, sumo_id: int, antal: int = 5) -> list[dict]:
        with self.db.forbindelse() as c:
            rs = c.execute("SELECT * FROM aendring WHERE sumo_id=? ORDER BY id DESC LIMIT ?", (int(sumo_id), antal)).fetchall()
        return [{**dict(r), "foer": json.loads(r["foer"]), "efter": json.loads(r["efter"])} for r in rs]

    def vare(self, sumo_id: int) -> dict:
        v = self.sumo.vare(int(sumo_id))
        if v is None:
            raise TeksterFejl("Varen findes ikke i SUMOshop.")
        return v

    def nuvaerende(self, vare: dict) -> dict:
        return {f: ren(vare.get(f)) for f in FELTER}

    # --- skriv ---
    def lav_forslag(self, sumo_id: int) -> dict:
        vare = self.vare(sumo_id)
        r = self.ai(vare, self.noegle, self.ddd(sumo_id) if self.ddd else None)
        felter = {"description": rens_html(str(r.get("description") or "")),
                  "metatitle": " ".join(str(r.get("metatitle") or "").split()),
                  "metadescription": " ".join(str(r.get("metadescription") or "").split())}
        if not all(felter.values()):
            raise TeksterFejl("AI'en gav et forslag med tomme felter. Prøv igen.")
        noter = [str(x).strip() for x in r.get("usikkerheder") or [] if str(x).strip()]
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO forslag (sumo_id, description, metatitle, metadescription, noter, lavet, status) "
                      "VALUES (?,?,?,?,?,?, 'forslag') ON CONFLICT(sumo_id) DO UPDATE SET description=excluded.description, "
                      "metatitle=excluded.metatitle, metadescription=excluded.metadescription, noter=excluded.noter, "
                      "lavet=excluded.lavet, status='forslag', godkendt=NULL, godkendt_af=NULL",
                      (int(sumo_id), *felter.values(), json.dumps(noter, ensure_ascii=False), nu_iso()))
        return self.forslag(sumo_id)

    def accepter(self, sumo_id: int, felter: dict, bruger: str) -> list[str]:
        """Sender de rettede tekster til SUMOshop. Returnerer navnene på de felter, der blev ændret."""
        if not self.kan_skrive:
            raise TeksterFejl("Denne kopi af appen må ikke ændre noget i SUMOshop (testmiljø eller manglende adgang).")
        nye = {f: (rens_html(felter[f]) if f == "description" else " ".join(str(felter[f]).split()))
               for f in FELTER if str(felter.get(f) or "").strip()}
        foer = self.nuvaerende(self.vare(sumo_id))
        send = {f: v for f, v in nye.items() if not _ens(v, foer[f])}
        if send:
            with self.db.forbindelse() as c:  # kopien gemmes, FØR noget ændres
                aid = c.execute("INSERT INTO aendring (sumo_id, tid, bruger, foer, efter) VALUES (?,?,?,?,?)",
                                (int(sumo_id), nu_iso(), bruger, json.dumps(foer, ensure_ascii=False),
                                 json.dumps(send, ensure_ascii=False))).lastrowid
            try:
                self.skriv.ret(sumo_id, send)
            except Afvist:  # ved alle andre fejl kan varen være ændret, og så skal kopien blive liggende
                with self.db.forbindelse() as c:
                    c.execute("DELETE FROM aendring WHERE id=?", (aid,))
                raise
            efter = self.nuvaerende(self.vare(sumo_id))
            forkert = [NAVNE[f] for f, v in send.items() if not _ens(v, efter[f])]
            if forkert:
                raise TeksterFejl("SUMOshop svarede ok, men " + " og ".join(forkert).lower()
                                  + " står ikke som sendt. Tjek varen, og brug Fortryd om nødvendigt.")
        with self.db.forbindelse() as c:
            c.execute("INSERT INTO forslag (sumo_id, description, metatitle, metadescription, lavet, status, godkendt, godkendt_af) "
                      "VALUES (?,?,?,?,?, 'godkendt', ?, ?) ON CONFLICT(sumo_id) DO UPDATE SET description=excluded.description, "
                      "metatitle=excluded.metatitle, metadescription=excluded.metadescription, status='godkendt', "
                      "godkendt=excluded.godkendt, godkendt_af=excluded.godkendt_af",
                      (int(sumo_id), nye.get("description", foer["description"]), nye.get("metatitle", foer["metatitle"]),
                       nye.get("metadescription", foer["metadescription"]), nu_iso(), nu_iso(), bruger))
        return [NAVNE[f] for f in send]

    def fortryd(self, aendring_id: int, bruger: str, sumo_id: int | None = None) -> int:
        """Lægger de gamle tekster tilbage. Returnerer varens sumo_id. Kun den nyeste ændring på varen kan fortrydes,
        ellers ville en ældre kopi overskrive en nyere rettelse."""
        if not self.kan_skrive:
            raise TeksterFejl("Denne kopi af appen må ikke ændre noget i SUMOshop (testmiljø eller manglende adgang).")
        with self.db.forbindelse() as c:
            r = c.execute("SELECT * FROM aendring WHERE id=?", (int(aendring_id),)).fetchone()
        if not r:
            raise TeksterFejl("Ændringen findes ikke.")
        if sumo_id is not None and r["sumo_id"] != int(sumo_id):
            raise TeksterFejl("Ændringen hører til en anden vare.")
        if r["fortrudt"]:
            raise TeksterFejl("Ændringen er allerede fortrudt.")
        with self.db.forbindelse() as c:
            nyeste = c.execute("SELECT MAX(id) FROM aendring WHERE sumo_id=? AND fortrudt IS NULL", (r["sumo_id"],)).fetchone()[0]
        if nyeste != r["id"]:
            raise TeksterFejl("Kun den nyeste ændring kan fortrydes. Fortryd den først.")
        foer, efter = json.loads(r["foer"]), json.loads(r["efter"])
        self.skriv.ret(r["sumo_id"], {f: foer[f] for f in efter})
        with self.db.forbindelse() as c:
            c.execute("UPDATE aendring SET fortrudt=? WHERE id=?", (nu_iso(), r["id"]))
            c.execute("UPDATE forslag SET status='forslag', godkendt=NULL, godkendt_af=NULL WHERE sumo_id=?", (r["sumo_id"],))
        return r["sumo_id"]


__all__ = ["ddd_opslag", "Produkttekster", "SumoSkriv", "TeksterFejl", "SumoFejl", "FELTER", "NAVNE", "advarsler", "ren", "rens_html"]
