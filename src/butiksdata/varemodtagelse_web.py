"""Siderne til varemodtagelse i DDD. Ejere og personale (fx fra kontorets maskine i butikken).
Robotten kører i baggrunden på MSI'en; siden viser status, mens den arbejder."""
from __future__ import annotations

import logging
import json
import threading
from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from ..config import Indstillinger
from ..db import DK
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .robot import LoginKraevet, RobotFejl, url_kilde
from .vare_robot import VareResultat, VareRobot
from .varemodtagelse import STANDARD_MASKINE, STATUS_TEKST, Fejl, Varemodtagelser, kr_tekst, saml_varer

log = logging.getLogger(__name__)

STANDARD_FAKTOR = 2.5      # som DDD's faktor 250 og "Opret produkter" i Sitoo-portalen
MIN_BRUTTOAVANCE = 30.0    # % - under det spørger siden, om prisen er rigtig (som i Sitoo-portalen)

router = APIRouter(prefix="/butiksdata/varemodtagelse",
                   dependencies=[Depends(kraev_rolle("ejer", "personale")), Depends(tjek_csrf)])
STI = "/butiksdata/varemodtagelse"


class VaremodtagelseTjeneste:
    def __init__(self, ind: Indstillinger, vm: Varemodtagelser | None = None, robot: VareRobot | None = None):
        self.vm = vm or Varemodtagelser(ind.data_dir)
        self.robot = robot or VareRobot(ind.ddd_chrome_profil, ind.ddd_butik_id, bruger=ind.ddd_bruger, kode=ind.ddd_kode,
                                        tilladt=not ind.er_test or ind.ddd_i_test, url=url_kilde(ind))
        self.arbejder = threading.Lock()
        self.ai_noegle = ind.anthropic_noegle
        self.robot.sidemappe = Path(ind.data_dir) / "ddd-sider"
        self.faktura_mappe = Path(ind.data_dir) / "fakturaer"
        self.laeser: set[int] = set()  # modtagelser, hvis faktura AI'en læser lige nu
        from ..integrationer.postkasse import Postkasse
        from .faktura_indbakke import FakturaIndbakke
        self.indbakke = FakturaIndbakke(self.vm, ind.data_dir, Postkasse(
            ind.graph_tenant_id, ind.graph_client_id, ind.graph_client_secret, ind.faktura_postkasse,
            ind.faktura_mappe), ind.anthropic_noegle)
        self.indbakke_laas = threading.Lock()
        from .varekatalog import Varekatalog
        self.katalog = Varekatalog(None)
        self.webshop = None  # WebshopRobot: sætter webshop-fluebenene på nye varer efter varemodtagelsen
        self.indbakke.katalog = self.katalog

    def saet_produkter(self, produkter) -> None:
        """Produktkataloget (DDD's vareliste) bruges til "Find produkt" og til at se, om en vare findes i DDD."""
        self.katalog.p = produkter

    def _i_baggrund(self, fn) -> bool:
        if not self.arbejder.acquire(blocking=False):
            return False

        def koer():
            try:
                fn()
            except Exception:  # noqa: BLE001
                log.exception("Varemodtagelses-robotten fejlede")
            finally:
                self.arbejder.release()
        threading.Thread(target=koer, daemon=True).start()
        return True

    @property
    def koerer(self) -> bool:
        return self.arbejder.locked()

    # ---------- stamdata ----------
    def opdater_stamdata(self) -> None:
        self.vm.gem_indstilling("stamdata_status", "Henter fra DDD ...")
        try:
            d = self.robot.hent_stamdata()
        except (LoginKraevet, RobotFejl) as e:
            self.vm.gem_indstilling("stamdata_status", f"Fejl: {e}")
            return
        self.vm.gem_leverandoerer(d["leverandoerer"])
        self.vm.gem_liste("varegruppe", d["varegrupper"])
        self.vm.gem_liste("sortiment", d["sortimenter"])
        self.vm.gem_liste("maskine", d.get("maskiner") or [])
        self.vm.gem_indstilling("stamdata_status", f"Hentet {datetime.now(DK):%d-%m-%Y %H:%M}: "
                                f"{len(d['leverandoerer'])} leverandører, {len(d['varegrupper'])} varegrupper, "
                                f"{len(d['sortimenter'])} sortimenter "
                                f"({sum(1 for x in d['sortimenter'] if len(x) > 2 and x[2])} med størrelser).")

    # ---------- EAN ----------
    def butikker(self) -> list[str]:
        from .ean_opslag import STANDARD_BUTIKKER
        t = self.vm.indstilling("ean_butikker")
        return [x.strip() for x in t.splitlines() if x.strip()] if t else list(STANDARD_BUTIKKER)

    def find_ean(self, mid: int) -> str:
        """Slår leverandørens EAN op på nettet for linjer uden EAN. Bruges kun, hvis robotten opretter varen."""
        from .ean_opslag import find_ean
        m = self.vm.hent(mid)
        fundet, varer = {}, 0
        for vare in saml_varer(m["linjer"]):
            for farve in (vare.farver or [""]):
                linjer = [v for v in vare.varianter if v.farve == farve and v.linje_id]
                mangler = [v for v in linjer if not next(l for l in m["linjer"] if l["id"] == v.linje_id)["ean"]]
                if not mangler:
                    continue
                varer += 1
                res = find_ean(f"{m['levnavn'] or ''} {vare.dessin}".strip(), vare.levvarenr, farve,
                               [v.stoerrelse for v in mangler], self.butikker())
                for v in mangler:
                    if v.stoerrelse in res:
                        fundet[v.linje_id] = res[v.stoerrelse]
        if fundet:
            self.vm.saet_ean(mid, fundet)
        return (f"Fandt EAN til {len(fundet)} linje(r)." if fundet else "Fandt ingen EAN-numre.") + \
            (" Tjek kilden, før du sender." if fundet else "") if varer else "Alle linjer har allerede EAN."

    # ---------- faktura (PDF) ----------
    def faktura_info(self, mid: int) -> dict:
        t = self.vm.indstilling(f"faktura_{mid}")
        d = json.loads(t) if t else {}
        d["laeser"] = mid in self.laeser
        return d

    def start_faktura(self, mid: int, pdf: bytes, filnavn: str) -> None:
        if mid in self.laeser:
            raise Fejl("Fakturaen bliver allerede læst.")
        self.vm._kan_rettes(mid)
        self.faktura_mappe.mkdir(parents=True, exist_ok=True)
        (self.faktura_mappe / f"{mid}.pdf").write_bytes(pdf)
        self.laeser.add(mid)
        self.vm.gem_indstilling(f"faktura_{mid}", json.dumps({"fil": filnavn, "status": "Læser fakturaen ..."}))
        threading.Thread(target=self.laes_faktura, args=(mid, pdf, filnavn), daemon=True).start()

    def laes_faktura(self, mid: int, pdf: bytes, filnavn: str) -> None:
        """Læser PDF'en med AI og lægger varerne som linjer, der skal tjekkes, før de sendes til DDD."""
        from .faktura_ai import AiFejl, laes
        info: dict = {"fil": filnavn}
        try:
            f = laes(pdf, self.ai_noegle, self.vm.varegrupper(), self.vm.sortimenter())
            from .faktura_indbakke import laeg_i_modtagelse
            linjer, stk, adv = laeg_i_modtagelse(self.vm, mid, f)
            info.update(status=f"Læst: {len(f.varer)} varer, {linjer} linjer, {stk} stk. "
                               f"({f.leverandoer} faktura {f.fakturanr} {f.dato}).", advarsler=adv)
        except (AiFejl, Fejl) as e:
            info.update(status=f"Fejl: {e}", fejl=True)
        except Exception as e:  # noqa: BLE001
            log.exception("Fakturalæsning %s fejlede", mid)
            info.update(status=f"Uventet fejl: {e}", fejl=True)
        finally:
            self.vm.gem_indstilling(f"faktura_{mid}", json.dumps(info, ensure_ascii=False))
            self.laeser.discard(mid)

    # ---------- faktura-indbakke ----------
    def tjek_indbakke(self) -> str:
        if not self.indbakke_laas.acquire(blocking=False):
            return "Indbakken bliver allerede tjekket."
        try:
            return self.indbakke.hent_nye()
        finally:
            self.indbakke_laas.release()

    # ---------- send ----------
    def send(self, mid: int) -> None:
        m = self.vm.hent(mid)
        varer = saml_varer(m["linjer"])
        self.vm.saet_status(mid, "koerer", "Robotten arbejder i DDD ...")
        for l in m["linjer"]:
            self.vm.saet_linje(l["id"], "", "")

        def fremdrift(r: VareResultat):
            mangler = {(v.farve, v.stoerrelse) for v in (r.mangler or [])}
            for v in r.vare.varianter:
                if v.linje_id:
                    if r.status == "fejl":
                        self.vm.saet_linje(v.linje_id, "fejl", r.besked)
                    elif (v.farve, v.stoerrelse) in mangler:
                        self.vm.saet_linje(v.linje_id, "mangler", "Farve/størrelse findes ikke på varen i DDD")
                    else:
                        self.vm.saet_linje(v.linje_id, "ok", "Oprettet og i kladden" if r.status == "oprettet"
                                           else "I kladden")
        try:
            res = self.robot.modtag(m["levnr"], m["fakturanr"], date.fromisoformat(m["dato"]), varer,
                                    m["maskine"], fremdrift)
        except (LoginKraevet, RobotFejl) as e:
            self.vm.saet_status(mid, "fejl", str(e))
            return
        except Exception as e:  # noqa: BLE001
            log.exception("Varemodtagelse %s fejlede", mid)
            self.vm.saet_status(mid, "fejl", f"Uventet fejl: {e}")
            return
        fejl = [r for r in res if r.status == "fejl"]
        delvis = [r for r in res if r.status == "delvis"]
        web = self._webshop_flueben(m["levnr"], [r.vare for r in res if r.status == "oprettet"])
        if fejl or len(res) < len(varer):
            self.vm.saet_status(mid, "fejl", (fejl[0].besked if fejl else "Robotten nåede ikke alle varer.")
                                + " De varer, der nåede ind, ligger i DDD's kladde." + web)
        else:
            self.vm.saet_status(mid, "i_ddd", f"{sum(r.vare.stk for r in res)} stk. ligger i DDD's kladde. "
                                + (f"{len(delvis)} vare(r) mangler farver/størrelser. " if delvis else "")
                                + "Ajourfør varemodtagelsen i DDD." + web)

    def _webshop_flueben(self, levnr: int, nye: list) -> str:
        """Brian: nye varer skal have webshop-fluebenene, også på hver farve/størrelse. Køres efter varemodtagelsen
        i en ny DDD-session (Vedligeholdelse, Katalogvarer). Returnerer en tekst til status."""
        if not nye:
            return ""
        if self.webshop is None:
            return " OBS: webshop-fluebenene på de nye varer er ikke tjekket. Sæt dem i DDD."
        from .webshop_robot import KatalogVare
        sat = []
        try:
            self.webshop.saet_alle_til([KatalogVare(levnr, int(v.varegruppe or 0), v.levvarenr, v.dessin) for v in nye],
                                       lambda v, f: sat.append(v.navn))
        except Exception as e:  # noqa: BLE001
            log.warning("Webshop-flueben på nye varer fejlede: %s", e)
            mangler = len(nye) - len(sat)
            return f" OBS: webshop-fluebenene mangler på {mangler} ny(e) vare(r): {e} Sæt dem i DDD."
        return f" Webshop-fluebenene er sat på {len(sat)} ny(e) vare(r)."


def tj(request: Request) -> VaremodtagelseTjeneste:
    return request.app.state.varemodtagelse


def _tilbage(sti: str = STI):
    return RedirectResponse(sti, 303)


@router.get("")
def oversigt(request: Request):
    t = tj(request)
    return vis(request, "butiksdata/vm_oversigt.html", modtagelser=t.vm.liste(), status_tekst=STATUS_TEKST,
               leverandoerer=t.vm.leverandoerer(kun_aktive=True), maskiner=t.vm.maskiner(),
               standard_maskine=_standard_maskine(t), i_dag=datetime.now(DK).date().isoformat(),
               koerer=t.koerer, stamdata_status=t.vm.indstilling("stamdata_status"))


def _standard_maskine(t: VaremodtagelseTjeneste) -> str:
    from .varemodtagelse import STANDARD_MASKINE
    return t.vm.indstilling("standard_maskine", STANDARD_MASKINE)


@router.post("/ny")
async def ny(request: Request):
    form = await request.form()
    try:
        mid = tj(request).vm.ny(int(form.get("levnr") or 0), str(form.get("fakturanr") or ""),
                                str(form.get("dato") or datetime.now(DK).date().isoformat()),
                                request.state.bruger["navn"], str(form.get("maskine") or ""))
    except Fejl as e:
        besked(request, str(e), "fejl")
        return _tilbage()
    return _tilbage(f"{STI}/{mid}")


@router.get("/leverandoerer")
def leverandoerer(request: Request):
    t = tj(request)
    return vis(request, "butiksdata/vm_leverandoerer.html", leverandoerer=t.vm.leverandoerer(), koerer=t.koerer,
               butikker="\n".join(t.butikker()),
               stamdata_status=t.vm.indstilling("stamdata_status"))


@router.post("/leverandoerer/{nr}")
async def leverandoer_aktiv(request: Request, nr: int):
    form = await request.form()
    tj(request).vm.saet_aktiv(nr, form.get("aktiv") == "1")
    return _tilbage(f"{STI}/leverandoerer#l{nr}")


@router.post("/stamdata")
async def stamdata(request: Request):
    t = tj(request)
    if t._i_baggrund(t.opdater_stamdata):
        besked(request, "Robotten henter leverandører, varegrupper, sortimenter og maskiner fra DDD. Opdatér siden om lidt.")
    else:
        besked(request, "Robotten arbejder allerede. Prøv igen om lidt.", "fejl")
    return _tilbage(f"{STI}/leverandoerer")


# ---------- faktura-indbakke ----------
@router.get("/indbakke")
def indbakke(request: Request, alle: int = 0, valgt: int = 0):
    t = tj(request)
    from .faktura_indbakke import STATUS_TEKST as FS
    alle_lev = t.vm.leverandoerer()
    lev = {l["nr"]: l["navn"] for l in alle_lev}
    fk = t.indbakke.hent(valgt) if valgt else None
    fakturaer = t.indbakke.liste(bool(alle))
    if fk and fk["id"] not in {f["id"] for f in fakturaer} and fk["status"] != "ukendt":
        fakturaer.insert(0, fk)  # en behandlet faktura, der åbnes fra et link, vises stadig
    return vis(request, "butiksdata/vm_indbakke.html", fakturaer=fakturaer, alle=alle, lev=lev,
               ukendte=t.indbakke.ukendte(), filter_aktiv=t.indbakke.filter_aktiv, antal_regler=len(t.indbakke.regler()),
               fstatus=FS, status=t.vm.indstilling("indbakke_status"), klar=t.indbakke.postkasse.klar,
               postkasse=t.indbakke.postkasse.postkasse, mappe=t.indbakke.postkasse.mappe, har_ai=bool(t.ai_noegle),
               fk=fk, data=t.indbakke.til_visning(fk) if fk else None,
               leverandoerer=[l for l in alle_lev if l["aktiv"] or (fk and l["nr"] == fk["levnr"])],
               varegrupper=t.vm.varegrupper(), sortimenter=t.vm.sortimenter(), maskiner=t.vm.maskiner(),
               standard_maskine=STANDARD_MASKINE, standard_faktor=STANDARD_FAKTOR, min_ba=MIN_BRUTTOAVANCE)


@router.post("/indbakke/upload")
async def indbakke_upload(request: Request):
    """PDF-faktura uploadet i hånden: lægges i indbakken og læses af AI'en som en faktura fra postkassen."""
    import uuid
    form = await request.form()
    t = tj(request)
    fil = form.get("pdf")
    data = await fil.read() if fil is not None and hasattr(fil, "read") else b""
    if not data.startswith(b"%PDF"):
        besked(request, "Vælg fakturaen som PDF-fil.", "fejl")
        return _tilbage(f"{STI}/indbakke")
    if len(data) > 30 * 1024 * 1024:
        besked(request, "PDF'en er for stor (over 30 MB).", "fejl")
        return _tilbage(f"{STI}/indbakke")
    fid = t.indbakke.tilfoej("upload:" + uuid.uuid4().hex, "", request.state.bruger["navn"], "Uploadet i appen",
                             getattr(fil, "filename", "") or "faktura.pdf", data)
    levnr = int(form.get("levnr") or 0) or None
    if levnr:
        with t.indbakke.db.forbindelse() as c:
            c.execute("UPDATE faktura SET levnr=? WHERE id=?", (levnr, fid))
    if not t.ai_noegle:
        besked(request, "PDF'en er gemt, men der er ingen AI-nøgle, så den kan ikke læses.", "fejl")
    else:
        def laes():
            try:
                t.indbakke.laes(fid)
            except Exception:  # noqa: BLE001
                log.exception("Fakturalæsning fejlede")
        threading.Thread(target=laes, daemon=True).start()
        besked(request, "Fakturaen læses nu. Det tager typisk et minut eller to. Siden opdaterer sig selv.")
    return _tilbage(f"{STI}/indbakke?valgt={fid}#faktura")


# ---------- Excel-import ----------
def _excel_mappe(t: "VaremodtagelseTjeneste") -> Path:
    return t.faktura_mappe.parent / "excel"


def _excel_hent(t, token: str) -> tuple[dict, bytes] | None:
    import re as _re
    if not _re.fullmatch(r"[0-9a-f]{32}", token or ""):
        return None
    m = _excel_mappe(t)
    try:
        return json.loads((m / f"{token}.json").read_text(encoding="utf-8")), (m / f"{token}.bin").read_bytes()
    except OSError:
        return None


@router.get("/excel")
def excel(request: Request):
    t = tj(request)
    return vis(request, "butiksdata/vm_excel.html", leverandoerer=t.vm.leverandoerer(kun_aktive=True), ark=None)


@router.post("/excel")
async def excel_upload(request: Request):
    import uuid
    form = await request.form()
    t = tj(request)
    fil = form.get("fil")
    data = await fil.read() if fil is not None and hasattr(fil, "read") else b""
    if not data:
        besked(request, "Vælg Excel-arket (.xlsx eller .csv).", "fejl")
        return _tilbage(f"{STI}/excel")
    if len(data) > 20 * 1024 * 1024:
        besked(request, "Filen er for stor (over 20 MB).", "fejl")
        return _tilbage(f"{STI}/excel")
    token = uuid.uuid4().hex
    m = _excel_mappe(t)
    m.mkdir(parents=True, exist_ok=True)
    (m / f"{token}.bin").write_bytes(data)
    (m / f"{token}.json").write_text(json.dumps({"filnavn": getattr(fil, "filename", "") or "ark.xlsx",
                                                 "levnr": int(form.get("levnr") or 0) or None,
                                                 "kort": None}, ensure_ascii=False), encoding="utf-8")
    return _tilbage(f"{STI}/excel/{token}")


@router.get("/excel/{token}")
def excel_vis(request: Request, token: str):
    from . import excel_import as X
    t = tj(request)
    h = _excel_hent(t, token)
    if not h:
        besked(request, "Arket findes ikke længere. Upload det igen.", "fejl")
        return _tilbage(f"{STI}/excel")
    meta, data = h
    fejl, varer, adv, hoved, kort, rk, hi = "", [], [], [], {}, [], 0
    try:
        rk = X.laes_ark(data, meta["filnavn"])
        hi = X.find_hoved(rk)
        hoved = rk[hi]
        husket = json.loads(t.vm.indstilling(f"excel_kort:{meta['levnr']}", "{}")) if meta.get("levnr") else {}
        kort = meta.get("kort") or X.foreslaa(hoved, husket)
        varer, adv = X.byg_varer(rk, hi, kort)
    except X.Fejl as e:
        fejl = str(e)
    if varer:
        fundet = t.katalog.findes(meta.get("levnr"), [v.levvarenr.lower() or "d:" + v.dessin.lower() for v in varer])
    else:
        fundet = {}
    return vis(request, "butiksdata/vm_excel.html", leverandoerer=t.vm.leverandoerer(kun_aktive=True), ark=meta,
               token=token, fejl=fejl, varer=varer, advarsler=adv, hoved=hoved, kort=kort, felter=X.FELTER,
               matrix=[hoved[i] for i in X.str_kolonner(hoved)] if hoved and kort.get("str") is None else [],
               eksempel=rk[hi + 1:hi + 9] if rk else [], fundet=fundet, katalog_klar=t.katalog.klar,
               maskiner=t.vm.maskiner(), standard_maskine=_standard_maskine(t), i_dag=datetime.now(DK).date().isoformat(),
               stk=sum(v.stk for v in varer))


@router.post("/excel/{token}")
async def excel_gem(request: Request, token: str):
    from . import excel_import as X
    form = await request.form()
    t = tj(request)
    h = _excel_hent(t, token)
    if not h:
        besked(request, "Arket findes ikke længere. Upload det igen.", "fejl")
        return _tilbage(f"{STI}/excel")
    meta, data = h
    meta["levnr"] = int(form.get("levnr") or 0) or meta.get("levnr")
    kort = {f: (int(form.get(f"k_{f}")) if str(form.get(f"k_{f}") or "").isdigit() else None) for f in X.FELTER}
    meta["kort"] = kort
    (_excel_mappe(t) / f"{token}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    if form.get("handling") != "indlaes":
        return _tilbage(f"{STI}/excel/{token}#kort")
    try:
        rk = X.laes_ark(data, meta["filnavn"])
        hi = X.find_hoved(rk)
        varer, _ = X.byg_varer(rk, hi, kort)
        if not varer:
            raise Fejl("Der er ingen varer med antal i arket.")
        mid = t.vm.ny(int(meta["levnr"] or 0), str(form.get("fakturanr") or ""), str(form.get("dato") or ""),
                      request.state.bruger["navn"], str(form.get("maskine") or ""))
    except Fejl as e:
        besked(request, str(e), "fejl")
        return _tilbage(f"{STI}/excel/{token}#indlaes")
    hoved = rk[hi]
    t.vm.gem_indstilling(f"excel_kort:{meta['levnr']}", json.dumps(
        {f: hoved[i] for f, i in kort.items() if i is not None and i < len(hoved)}, ensure_ascii=False))
    fundet = t.katalog.findes(meta["levnr"], [v.levvarenr.lower() or "d:" + v.dessin.lower() for v in varer])
    linjer, sprunget = 0, []
    for v in varer:
        try:
            linjer += t.vm.tilfoej_linjer(mid, levvarenr=v.levvarenr, dessin=v.dessin, farver=[], stoerrelser=[],
                                          antal=v.antal, kost=kr_tekst(v.kost_oere), salg=kr_tekst(v.salg_oere),
                                          varegruppe=t.vm.forslag(meta["levnr"], v.dessin).get("varegruppe"),
                                          sortiment=None, husk=False, besked="Fra Excel-arket", opret=False)
        except Fejl as e:
            sprunget.append(f"{v.levvarenr or v.dessin}: {e}")
            continue
        if v.ean and (v.levvarenr.lower() or "d:" + v.dessin.lower()) not in fundet:
            m = t.vm.hent(mid)
            from .varemodtagelse import ean_gyldig
            nye = {l["id"]: (v.ean[(l["farve"], l["stoerrelse"])], "Excel-ark") for l in m["linjer"]
                   if l["levvarenr"] == v.levvarenr and l["dessin"] == v.dessin
                   and ean_gyldig(v.ean.get((l["farve"], l["stoerrelse"]), ""))}
            if nye:
                t.vm.saet_ean(mid, nye)
    t.vm.saet_aktiv(int(meta["levnr"]), True)
    besked(request, f"Arket er lagt i kladden: {linjer} linjer. Sæt flueben ved de nye varer, der skal oprettes, og tryk Send til DDD."
           + (" Sprunget over: " + "; ".join(sprunget) if sprunget else ""), "fejl" if sprunget else "ok")
    return _tilbage(f"{STI}/{mid}#kladde")


@router.get("/indbakke/opsaetning")
def indbakke_opsaetning(request: Request):
    t = tj(request)
    regler = {r["levnr"]: r for r in t.indbakke.regler()}
    lev = [l for l in t.vm.leverandoerer() if l["aktiv"] or l["nr"] in regler]
    return vis(request, "butiksdata/vm_indbakke_opsaetning.html", leverandoerer=lev, regler=regler,
               filter_aktiv=t.indbakke.filter_aktiv)


@router.post("/indbakke/opsaetning")
async def indbakke_opsaetning_gem(request: Request):
    form = await request.form()
    regler = {}
    for k in form.keys():
        if k.startswith("modtag_"):
            nr = int(k[7:])
            regler[nr] = (str(form.get(f"adresser_{nr}") or ""), str(form.get(f"kendetegn_{nr}") or ""))
    tj(request).indbakke.gem_regler(regler, form.get("filter") == "1")
    besked(request, f"Opsætningen er gemt: {len(regler)} leverandør(er) sender fakturaer, der læses.")
    return _tilbage(f"{STI}/indbakke/opsaetning")


@router.post("/indbakke/{fid}/godkend")
async def indbakke_godkend(request: Request, fid: int):
    form = await request.form()
    levnr = int(form.get("levnr") or 0)
    t = tj(request)
    if not t.vm.leverandoer(levnr):
        besked(request, "Vælg en leverandør.", "fejl")
        return _vis(fid)
    t.vm.saet_aktiv(levnr, True)
    threading.Thread(target=t.indbakke.godkend_afsender, args=(fid, levnr), daemon=True).start()
    besked(request, "Afsenderen er godkendt for leverandøren, og bilaget læses nu. Opdatér siden om et minut.")
    return _vis(fid)


@router.post("/indbakke/tjek")
def indbakke_tjek(request: Request):
    t = tj(request)
    threading.Thread(target=t.tjek_indbakke, daemon=True).start()
    besked(request, "Postkassen tjekkes nu. Opdatér siden om lidt.")
    return _tilbage(f"{STI}/indbakke")


@router.get("/indbakke/{fid}")
def indbakke_bilag(request: Request, fid: int):
    return _tilbage(f"{STI}/indbakke?valgt={fid}#faktura")


def _vis(fid: int):
    return _tilbage(f"{STI}/indbakke?valgt={fid}#faktura")


def _laes_rettelser(form) -> tuple[list[dict], str | None]:
    """Formularen med varerne -> liste til FakturaIndbakke.gem_rettelser."""
    from .varemodtagelse import oere
    varer = []
    try:
        for i in range(int(form.get("antal_varer") or 0)):
            p = f"v{i}_"
            st = [x.strip() for x in str(form.get(p + "str") or "").split("|")]
            antal = {}
            for j in range(int(form.get(p + "nf") or 0)):
                farve = str(form.get(f"{p}f{j}") or "").strip().upper()
                for k, x in enumerate(st):
                    v = str(form.get(f"{p}a{j}_{k}") or "").strip()
                    if v:
                        antal[(farve, x)] = antal.get((farve, x), 0) + int(v)
            varer.append({"levvarenr": str(form.get(p + "levvarenr") or ""), "dessin": str(form.get(p + "dessin") or ""),
                          "kost_oere": oere(form.get(p + "kost")), "salg_oere": oere(form.get(p + "salg")),
                          "varegruppe": int(form.get(p + "varegruppe") or 0) or None,
                          "sortiment": int(form.get(p + "sortiment") or 0) or None, "stoerrelser": st, "antal": antal,
                          "opret": form.get(p + "opret") == "1"})
    except (ValueError, Fejl) as e:
        return [], f"Et tal kunne ikke læses: {e}"
    return varer, None


@router.post("/indbakke/{fid}/gem")
async def indbakke_gem(request: Request, fid: int):
    import asyncio
    form = await request.form()
    t = tj(request)
    varer, fejl = _laes_rettelser(form)
    if fejl:
        besked(request, fejl, "fejl")
        return _vis(fid)
    levnr = int(form.get("levnr") or 0) or None
    try:
        from .varemodtagelse import oere
        t.indbakke.gem_rettelser(fid, levnr, str(form.get("fakturanr") or ""), str(form.get("dato") or ""),
                                 oere(form.get("fragt")) / 100, varer)
        if form.get("handling") != "indlaes":
            besked(request, "Ændringerne er gemt.")
            return _vis(fid)
        if not levnr:
            raise Fejl("Vælg leverandøren i DDD.")
        mid = await asyncio.to_thread(
            t.indbakke.indlaes, fid, levnr, str(form.get("fakturanr") or ""), str(form.get("dato") or ""),
            str(form.get("maskine") or STANDARD_MASKINE), request.state.bruger["navn"])
    except Fejl as e:
        besked(request, str(e), "fejl")
        return _vis(fid)
    t.vm.saet_aktiv(levnr, True)
    besked(request, "Fakturaen er indlæst som varemodtagelse. Tjek den, og tryk Send til DDD.")
    return _tilbage(f"{STI}/{mid}")


@router.get("/indbakke/{fid}/pdf")
def indbakke_pdf(request: Request, fid: int):
    from fastapi.responses import Response
    data = tj(request).indbakke.pdf(fid)
    if not data:
        besked(request, "PDF'en findes ikke.", "fejl")
        return _tilbage(f"{STI}/indbakke")
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{fid}.pdf"'})


@router.post("/indbakke/{fid}/indlaes")
async def indbakke_indlaes(request: Request, fid: int):
    form = await request.form()
    t = tj(request)
    try:
        import asyncio
        mid = await asyncio.to_thread(
            t.indbakke.indlaes, fid, int(form.get("levnr") or 0), str(form.get("fakturanr") or ""),
            str(form.get("dato") or ""), str(form.get("maskine") or STANDARD_MASKINE),
            request.state.bruger["navn"])
    except Fejl as e:
        besked(request, str(e), "fejl")
        return _vis(fid)
    t.vm.saet_aktiv(int(form.get("levnr") or 0), True)
    besked(request, "Fakturaen er indlæst som varemodtagelse. Tjek linjerne, og tryk Send til DDD.")
    return _tilbage(f"{STI}/{mid}")


@router.post("/indbakke/{fid}/slet")
async def indbakke_slet(request: Request, fid: int):
    import asyncio
    t = tj(request)
    await asyncio.to_thread(t.indbakke.slet, fid,
                            request.state.bruger["navn"])
    besked(request, "Bilaget er slettet fra indbakken.")
    return _tilbage(f"{STI}/indbakke")


@router.post("/indbakke/{fid}/fortryd")
def indbakke_fortryd(request: Request, fid: int):
    tj(request).indbakke.fortryd(fid)
    besked(request, "Bilaget er tilbage i indbakken.")
    return _vis(fid)


@router.post("/indbakke/{fid}/laes")
def indbakke_laes(request: Request, fid: int):
    threading.Thread(target=tj(request).indbakke.laes_igen, args=(fid,), daemon=True).start()
    besked(request, "Bilaget læses igen. Opdatér siden om et minut.")
    return _vis(fid)


@router.get("/{mid}")
def modtagelse(request: Request, mid: int):
    t = tj(request)
    m = t.vm.hent(mid)
    if not m:
        besked(request, "Modtagelsen findes ikke.", "fejl")
        return _tilbage()
    varer = saml_varer(m["linjer"]) if m["linjer"] else []
    ret_data = [_ret_data(v) for v in varer]
    fundet = t.katalog.findes(m["levnr"], [r["noegle"] for r in ret_data])
    for r in ret_data:
        r["findes"] = r["noegle"] in fundet
    linjer_pr_vare = {}
    for l in m["linjer"]:
        linjer_pr_vare.setdefault(l["levvarenr"].strip().lower() or "d:" + l["dessin"].strip().lower(), []).append(l)
    return vis(request, "butiksdata/vm_modtagelse.html", m=m, varer=varer, ret_data=ret_data, linjer_pr_vare=linjer_pr_vare,
               leverandoerer=t.vm.leverandoerer(kun_aktive=True), katalog_klar=t.katalog.klar,
               varegrupper=t.vm.varegrupper(), sortimenter=t.vm.sortimenter(), maskiner=t.vm.maskiner(),
               status_tekst=STATUS_TEKST, koerer=t.koerer, faktura=t.faktura_info(mid), har_ai=bool(t.ai_noegle),
               vg_navn={g["nr"]: g["navn"] for g in t.vm.varegrupper()},
               so_navn={s["nr"]: s["navn"] for s in t.vm.sortimenter()},
               standard_faktor=STANDARD_FAKTOR, min_ba=MIN_BRUTTOAVANCE)


def _ret_data(v) -> dict:
    """En vare som data til "Ret vare" og oversigten pr. vare (pris, faktor og bruttoavance)."""
    farver = list(dict.fromkeys(x.farve for x in v.varianter))
    stoerrelser = list(dict.fromkeys(x.stoerrelse for x in v.varianter))
    salg_ex = v.salg_oere / 1.25
    return {"noegle": v.levvarenr.strip().lower() or "d:" + v.dessin.strip().lower(), "levvarenr": v.levvarenr,
            "dessin": v.dessin, "kost": kr_tekst(v.kost_oere), "salg": kr_tekst(v.salg_oere),
            "faktor": f"{v.salg_oere / v.kost_oere:.2f}".replace(".", ",") if v.kost_oere else "",
            "ba": round((salg_ex - v.kost_oere) / salg_ex * 100, 1) if salg_ex and v.kost_oere else None,
            "varegruppe": v.varegruppe, "sortiment": v.sortiment, "farver": farver, "stoerrelser": stoerrelser,
            "antal": {f"{x.farve}|{x.stoerrelse}": x.antal for x in v.varianter}, "stk": v.stk}


@router.post("/{mid}/leverance")
async def leverance(request: Request, mid: int):
    form = await request.form()
    try:
        tj(request).vm.saet_leverance(mid, int(form.get("levnr") or 0), str(form.get("fakturanr") or ""),
                                      str(form.get("dato") or ""), str(form.get("maskine") or ""))
        besked(request, "Leverancen er gemt.")
    except (Fejl, ValueError) as e:
        besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}")


@router.get("/{mid}/soeg")
def soeg(request: Request, mid: int, q: str = "", levnr: int = 0):
    """Find produkt: varer i produktkataloget (DDD's vareliste) til JS på siden."""
    t = tj(request)
    if len(q.strip()) < 2:
        return {"varer": []}
    lev = {l["nr"]: l["navn"] for l in t.vm.leverandoerer()}
    vg = {g["nr"]: g["navn"] for g in t.vm.varegrupper()}
    ud = []
    for p in t.katalog.soeg(q, levnr or None):
        ud.append({"id": p["id"], "varenr": p["varenr"], "dessin": p["dessin"], "levnr": p["levnr"],
                   "levnavn": lev.get(p["levnr"], str(p["levnr"])), "vgr": p["vgr"], "vgrnavn": vg.get(p["vgr"], ""),
                   "kost": kr_tekst(p["kost_oere"]), "salg": kr_tekst(p["salg_oere"]), "lager": p["lager"],
                   "farver": p["farver"], "stoerrelser": p["stoerrelser"],
                   "varianter": [{"edbnr": v["edbnr"], "farve": v["farve"], "str": v["str"], "lager": v["antal"]}
                                 for v in p["varianter"]]})
    return {"varer": ud}


@router.post("/{mid}/fra-katalog")
async def fra_katalog(request: Request, mid: int):
    """Antal på en vare, der findes i DDD. Ligger varen i kladden i forvejen, lægges antallene sammen."""
    form = await request.form()
    t = tj(request)
    p = t.katalog.hent(int(form.get("pid") or 0))
    m = t.vm.hent(mid)
    if not p or not m:
        besked(request, "Varen findes ikke i kataloget.", "fejl")
        return _tilbage(f"{STI}/{mid}")
    if p["levnr"] != m["levnr"]:
        besked(request, "Varen er fra en anden leverandør end leverancen.", "fejl")
        return _tilbage(f"{STI}/{mid}#find")
    antal: dict[tuple[str, str], int] = {}
    try:
        for v in p["varianter"]:
            n = str(form.get(f"a_{v['edbnr']}") or "").strip()
            if n and int(n) > 0:
                antal[(v["farve"], v["str"])] = antal.get((v["farve"], v["str"]), 0) + int(n)
    except ValueError:
        besked(request, "Antal skal være hele tal.", "fejl")
        return _tilbage(f"{STI}/{mid}#find")
    noegle = p["noegle"]
    erstat = ""
    for l in m["linjer"]:
        if (l["levvarenr"].strip().lower() or "d:" + l["dessin"].strip().lower()) == noegle:
            antal[(l["farve"], l["stoerrelse"])] = antal.get((l["farve"], l["stoerrelse"]), 0) + l["antal"]
            erstat = noegle
    try:
        n = t.vm.tilfoej_linjer(mid, levvarenr=p["varenr"], dessin=p["dessin"], farver=[], stoerrelser=[], antal=antal,
                                kost=str(form.get("kost") or kr_tekst(p["kost_oere"])),
                                salg=str(form.get("salg") or kr_tekst(p["salg_oere"])),
                                varegruppe=p["vgr"] or None, sortiment=None, husk=False, erstat=erstat, opret=False)
        besked(request, f"{p['dessin'] or p['varenr']}: {sum(antal.values())} stk. ligger i kladden.")
    except Fejl as e:
        besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}#kladde")


@router.post("/{mid}/opret-alle")
async def opret_alle(request: Request, mid: int):
    """Flueben i "Opret som nyt produkt" ved alle varer i kladden, der ikke findes i produktkataloget."""
    t = tj(request)
    m = t.vm.hent(mid)
    if m:
        noegler = list(dict.fromkeys(l["levvarenr"].strip().lower() or "d:" + l["dessin"].strip().lower() for l in m["linjer"]))
        fundet = t.katalog.findes(m["levnr"], noegler)
        try:
            for n in noegler:
                if n not in fundet:
                    t.vm.saet_opret(mid, n, True)
        except Fejl as e:
            besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}#kladde")


@router.post("/{mid}/opret")
async def opret_flueben(request: Request, mid: int):
    form = await request.form()
    try:
        tj(request).vm.saet_opret(mid, str(form.get("noegle") or ""), form.get("ja") == "1")
    except Fejl as e:
        besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}#kladde")


@router.get("/{mid}/forslag")
def forslag(request: Request, mid: int, dessin: str = ""):
    m = tj(request).vm.hent(mid)
    return tj(request).vm.forslag(m["levnr"], dessin) if m else {}


@router.post("/{mid}/vare")
async def vare(request: Request, mid: int):
    form = await request.form()
    farver = [f.strip() for f in str(form.get("farver") or "").split(",") if f.strip()] or [""]
    stoerrelser = [s.strip() for s in str(form.get("stoerrelser") or "").split(",") if s.strip()] or [""]
    antal = {}
    for fi, f in enumerate(farver):
        for si, s in enumerate(stoerrelser):
            v = str(form.get(f"antal_{fi}_{si}") or "").strip()
            if v:
                try:
                    antal[(f, s)] = int(v)
                except ValueError:
                    besked(request, f"'{v}' er ikke et antal.", "fejl")
                    return _tilbage(f"{STI}/{mid}")
    try:
        n = tj(request).vm.tilfoej_linjer(
            mid, levvarenr=str(form.get("levvarenr") or ""), dessin=str(form.get("dessin") or ""),
            farver=farver, stoerrelser=stoerrelser, antal=antal, kost=str(form.get("kost") or ""),
            salg=str(form.get("salg") or ""), varegruppe=int(form.get("varegruppe") or 0) or None,
            sortiment=int(form.get("sortiment") or 0) or None, erstat=str(form.get("erstat") or "").strip())
        besked(request, f"{n} linje(r) er {'rettet' if form.get('erstat') else 'lagt i modtagelsen'}.")
    except Fejl as e:
        besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}")


@router.post("/{mid}/faktura")
async def faktura(request: Request, mid: int):
    form = await request.form()
    fil = form.get("pdf")
    data = await fil.read() if fil is not None and hasattr(fil, "read") else b""
    if not data.startswith(b"%PDF"):
        besked(request, "Vælg fakturaen som PDF-fil.", "fejl")
    elif len(data) > 30 * 1024 * 1024:
        besked(request, "PDF'en er for stor (over 30 MB).", "fejl")
    else:
        try:
            tj(request).start_faktura(mid, data, getattr(fil, "filename", "") or "faktura.pdf")
            besked(request, "Fakturaen læses nu. Det tager typisk et minut eller to.")
        except Fejl as e:
            besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}")


@router.post("/butikker")
async def butikker(request: Request):
    form = await request.form()
    tj(request).vm.gem_indstilling("ean_butikker", str(form.get("butikker") or "").strip())
    besked(request, "Listen over webshops er gemt.")
    return _tilbage(f"{STI}/leverandoerer")


@router.post("/{mid}/find-ean")
async def find_ean_rute(request: Request, mid: int):
    import asyncio
    try:
        besked(request, await asyncio.to_thread(tj(request).find_ean, mid))
    except Fejl as e:
        besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}")


@router.post("/{mid}/linje/{lid}/fjern-ean")
async def fjern_ean(request: Request, mid: int, lid: int):
    try:
        tj(request).vm.fjern_ean(mid, lid)
    except Fejl as e:
        besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}")


@router.post("/{mid}/linje/{lid}/slet")
async def slet_linje(request: Request, mid: int, lid: int):
    try:
        tj(request).vm.slet_linje(mid, lid)
    except Fejl as e:
        besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}")


@router.post("/{mid}/maskine")
async def maskine(request: Request, mid: int):
    form = await request.form()
    try:
        tj(request).vm.saet_maskine(mid, str(form.get("maskine") or ""))
    except Fejl as e:
        besked(request, str(e), "fejl")
    return _tilbage(f"{STI}/{mid}")


@router.post("/{mid}/slet")
async def slet(request: Request, mid: int):
    try:
        tj(request).vm.slet(mid)
        besked(request, "Modtagelsen er slettet i appen. Intet er ændret i DDD.")
        return _tilbage()
    except Fejl as e:
        besked(request, str(e), "fejl")
        return _tilbage(f"{STI}/{mid}")


@router.post("/{mid}/send")
async def send(request: Request, mid: int):
    t = tj(request)
    m = t.vm.hent(mid)
    if not m or not m["linjer"]:
        besked(request, "Der er ingen varer i modtagelsen.", "fejl")
    elif m["status"] not in ("kladde", "fejl"):
        besked(request, "Modtagelsen er allerede sendt.", "fejl")
    elif not t._i_baggrund(lambda: t.send(mid)):
        besked(request, "Robotten arbejder allerede. Prøv igen om lidt.", "fejl")
    else:
        besked(request, "Robotten taster varerne ind i DDD. Siden opdaterer sig selv.")
    return _tilbage(f"{STI}/{mid}")
