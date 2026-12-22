"""Fundament: billeder, som ejeren selv kan skifte (forsiden og topbilledet på hvert områdes forside).

Hvert billede har en plads ("slot"). Uploadede billeder gemmes i data/billeder/<slot>.jpg.
Uden upload bruges standardbilledet fra src/static.
"""
import io
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from PIL import Image, ImageOps, UnidentifiedImageError

from .. import omraader
from ..web import besked, skabeloner, tjek_csrf, vis
from .brugere import kraev_rolle

STATIC = Path(__file__).resolve().parent.parent / "static"
STANDARD = "velkomst.jpg"
MAKS_BYTES = 25 * 1024 * 1024
MAKS_SIDE = 2400  # px; større billeder skaleres ned, så siden loader hurtigt på telefonen


def pladser() -> list[dict]:
    """Forsiden plus ét billede pr. område, der har en forside med knapper."""
    p = [{"slot": "velkomst", "navn": "Forsiden", "tekst": "Billedet til venstre på velkomstsiden.",
          "standard": STANDARD}]
    for o in omraader.OMRAADER:
        if o.get("undersider"):
            p.append({"slot": f"omraade-{o['noegle']}", "navn": o["navn"],
                      "tekst": f"Billedet på forsiden af {o['navn']}.", "standard": o.get("billede") or STANDARD})
    return p


def _plads(slot: str) -> dict:
    for p in pladser():
        if p["slot"] == slot:
            return p
    raise HTTPException(404, "Ukendt billede.")


class Billeder:
    def __init__(self, data_dir: Path):
        self.mappe = data_dir / "billeder"
        self.mappe.mkdir(parents=True, exist_ok=True)

    def fil(self, slot: str) -> Path:
        return self.mappe / f"{slot}.jpg"

    def eget(self, slot: str) -> bool:
        return self.fil(slot).is_file()

    def sti(self, slot: str) -> Path:
        return self.fil(slot) if self.eget(slot) else STATIC / _plads(slot)["standard"]

    def url(self, slot: str) -> str:
        """URL med versionsnummer, så browseren henter det nye billede, så snart det er skiftet."""
        try:
            v = int(self.sti(slot).stat().st_mtime)
        except (OSError, HTTPException):
            return f"/static/{STANDARD}"
        return f"/billede/{slot}?v={v}"

    def gem(self, slot: str, data: bytes) -> None:
        """Gemmer et uploadet billede som JPEG. Billedet læses og gemmes på ny, så kun rene billeddata
        kommer med (ingen GPS-data fra telefonen), og det drejes rigtigt."""
        _plads(slot)
        if len(data) > MAKS_BYTES:
            raise ValueError("Billedet er for stort (højst 25 MB).")
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
        except (UnidentifiedImageError, OSError) as e:
            raise ValueError("Filen er ikke et billede, appen kan læse (brug JPG, PNG eller WEBP).") from e
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((MAKS_SIDE, MAKS_SIDE))
        tmp = self.fil(slot).with_suffix(".tmp")
        im.save(tmp, "JPEG", quality=88)
        tmp.replace(self.fil(slot))

    def nulstil(self, slot: str) -> None:
        _plads(slot)
        self.fil(slot).unlink(missing_ok=True)


router = APIRouter()


def _billeder(request: Request) -> Billeder:
    return request.app.state.billeder


@router.get("/billede/{slot}")
def billede(slot: str, request: Request, bruger=Depends(kraev_rolle())):
    return FileResponse(_billeder(request).sti(slot), headers={"Cache-Control": "private, max-age=31536000"})


@router.get("/liv-og-stiil")
def omraade_forside(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    return vis(request, "omraade_forside.html", omraade=omraader.aktuelt("/liv-og-stiil"))


@router.get("/indstillinger/billeder")
def billedside(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    b = _billeder(request)
    liste = [{**p, "url": b.url(p["slot"]), "eget": b.eget(p["slot"])} for p in pladser()]
    ikon = request.app.state.appikon
    return vis(request, "fundament/billeder.html", pladser=liste, appikon_eget=ikon.eget(), appikon_version=ikon.version())


@router.post("/indstillinger/billeder/{slot}", dependencies=[Depends(tjek_csrf)])
async def upload(slot: str, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    form = await request.form()
    fil = form.get("billede")
    if not hasattr(fil, "read"):
        besked(request, "Vælg et billede først.", "fejl")
        return RedirectResponse("/indstillinger/billeder", 303)
    try:
        _billeder(request).gem(slot, await fil.read())
        besked(request, f"Billedet til {_plads(slot)['navn']} er skiftet.")
    except ValueError as e:
        besked(request, str(e), "fejl")
    return RedirectResponse("/indstillinger/billeder", 303)


@router.post("/indstillinger/billeder/{slot}/nulstil", dependencies=[Depends(tjek_csrf)])
def nulstil(slot: str, request: Request, bruger=Depends(kraev_rolle("ejer"))):
    _billeder(request).nulstil(slot)
    besked(request, f"{_plads(slot)['navn']} bruger nu standardbilledet igen.")
    return RedirectResponse("/indstillinger/billeder", 303)


def registrer(app) -> None:
    """Gør billederne tilgængelige for skabelonerne som billede_url('velkomst')."""
    app.state.billeder = Billeder(app.state.ind.data_dir)
    skabeloner.env.globals["billede_url"] = app.state.billeder.url
