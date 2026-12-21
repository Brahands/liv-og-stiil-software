"""Siderne til varemodtagelse i DDD. Ejere og personale (fx fra kontorets maskine i butikken).
Robotten kører i baggrunden på MSI'en; siden viser status, mens den arbejder."""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from ..config import Indstillinger
from ..db import DK
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .robot import LoginKraevet, RobotFejl
from .vare_robot import VareResultat, VareRobot
from .varemodtagelse import STATUS_TEKST, Fejl, Varemodtagelser, saml_varer

log = logging.getLogger(__name__)

router = APIRouter(prefix="/butiksdata/varemodtagelse",
                   dependencies=[Depends(kraev_rolle("ejer", "personale")), Depends(tjek_csrf)])
STI = "/butiksdata/varemodtagelse"


class VaremodtagelseTjeneste:
    def __init__(self, ind: Indstillinger, vm: Varemodtagelser | None = None, robot: VareRobot | None = None):
        self.vm = vm or Varemodtagelser(ind.data_dir)
        self.robot = robot or VareRobot(ind.ddd_chrome_profil, ind.ddd_butik_id, bruger=ind.ddd_bruger, kode=ind.ddd_kode)
        self.arbejder = threading.Lock()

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
                                f"{len(d['sortimenter'])} sortimenter.")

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
        if fejl or len(res) < len(varer):
            self.vm.saet_status(mid, "fejl", (fejl[0].besked if fejl else "Robotten nåede ikke alle varer.")
                                + " De varer, der nåede ind, ligger i DDD's kladde.")
        else:
            self.vm.saet_status(mid, "i_ddd", f"{sum(r.vare.stk for r in res)} stk. ligger i DDD's kladde. "
                                + (f"{len(delvis)} vare(r) mangler farver/størrelser. " if delvis else "")
                                + "Ajourfør varemodtagelsen i DDD.")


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


@router.get("/{mid}")
def modtagelse(request: Request, mid: int):
    t = tj(request)
    m = t.vm.hent(mid)
    if not m:
        besked(request, "Modtagelsen findes ikke.", "fejl")
        return _tilbage()
    return vis(request, "butiksdata/vm_modtagelse.html", m=m, varer=saml_varer(m["linjer"]) if m["linjer"] else [],
               varegrupper=t.vm.varegrupper(), sortimenter=t.vm.sortimenter(), maskiner=t.vm.maskiner(),
               status_tekst=STATUS_TEKST, koerer=t.koerer,
               vg_navn={g["nr"]: g["navn"] for g in t.vm.varegrupper()},
               so_navn={s["nr"]: s["navn"] for s in t.vm.sortimenter()})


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
            sortiment=int(form.get("sortiment") or 0) or None)
        besked(request, f"{n} linje(r) er lagt i modtagelsen.")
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
