"""Fundament: ikonet, når appen lægges på hjemmeskærmen (iPhone, iPad, Android og PC), og manifestet til det.

Standardikonet tegnes af koden: sort baggrund, logoet i champagne og LOYALTY under (Brian 22-12-2026).
Personalets genveje har deres eget ikon med PORTAL eller DASHBOARD under logoet (Brian 23-12-2026).
Ejeren kan skifte det under Liv og Stiil > Billeder; et eget ikon gemmes i data/billeder/app-ikon.png.
Ikonerne er offentlige, fordi telefonen henter dem uden login.
"""
import io
import json
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from ..web import besked, tjek_csrf
from .brugere import kraev_rolle

PDF = Path(__file__).resolve().parent.parent / "static" / "pdf"
SORT = (30, 29, 28)
CHAMPAGNE = (232, 220, 196)
SIDE = 1024
STOERRELSER = (180, 192, 512, 1024)
MAKS_BYTES = 25 * 1024 * 1024


VARIANTER = {"loyalty": "LOYALTY", "portal": "PORTAL", "dashboard": "DASHBOARD"}


def tegn_standard(tekst: str = "LOYALTY") -> Image.Image:
    """Sort firkant med logoet og LOYALTY. Alt holdes inden for den midterste cirkel (80 %), så Android
    kan klippe ikonet rundt, og iPhone kan runde hjørnerne, uden at noget forsvinder."""
    im = Image.new("RGB", (SIDE, SIDE), SORT)
    with Image.open(PDF / "logo-champagne.png") as logo:
        logo = logo.convert("RGBA")
        bredde = int(SIDE * 0.66)
        logo = logo.resize((bredde, round(logo.height * bredde / logo.width)), Image.LANCZOS)
    stoerrelse, luft = 58, 22
    font = ImageFont.truetype(str(PDF / "Jost-Light.ttf"), stoerrelse)
    d = ImageDraw.Draw(im)
    tegn_b = [d.textlength(t, font=font) for t in tekst]
    tekst_b = sum(tegn_b) + luft * (len(tekst) - 1)
    mellem = 70
    hoejde = logo.height + mellem + stoerrelse
    y = (SIDE - hoejde) // 2
    im.paste(logo, ((SIDE - logo.width) // 2, y), logo)
    x, ty = (SIDE - tekst_b) / 2, y + logo.height + mellem
    for t, b in zip(tekst, tegn_b):
        d.text((x, ty), t, font=font, fill=CHAMPAGNE)
        x += b + luft
    return im


class Appikon:
    def __init__(self, data_dir: Path):
        self.mappe = data_dir / "billeder"
        self.mappe.mkdir(parents=True, exist_ok=True)
        self.fil = self.mappe / "app-ikon.png"
        self._cache: dict = {}

    def eget(self) -> bool:
        return self.fil.is_file()

    def version(self) -> int:
        return int(self.fil.stat().st_mtime) if self.eget() else 0

    def _original(self, variant: str = "loyalty") -> Image.Image:
        if variant != "loyalty":
            return tegn_standard(VARIANTER[variant])
        if self.eget():
            with Image.open(self.fil) as im:
                return im.convert("RGB")
        return tegn_standard()

    def png(self, side: int = SIDE, variant: str = "loyalty") -> bytes:
        """loyalty er kundernes ikon (kan skiftes under Billeder); portal og dashboard er personalets."""
        if side not in STOERRELSER or variant not in VARIANTER:
            raise HTTPException(404)
        noegle = (side, self.version(), variant)
        if noegle not in self._cache:
            im = self._original(variant).resize((side, side), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "PNG")
            self._cache = {k: v for k, v in self._cache.items() if k[1] == self.version()}
            self._cache[noegle] = buf.getvalue()
        return self._cache[noegle]

    def gem(self, data: bytes) -> None:
        """Et uploadet billede beskæres til en firkant fra midten og gemmes som 1024 x 1024 PNG."""
        if len(data) > MAKS_BYTES:
            raise ValueError("Billedet er for stort (højst 25 MB).")
        try:
            im = Image.open(io.BytesIO(data))
            im.load()
        except (UnidentifiedImageError, OSError) as e:
            raise ValueError("Filen er ikke et billede, appen kan læse (brug PNG eller JPG).") from e
        im = ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"), (SIDE, SIDE), Image.LANCZOS)
        tmp = self.fil.with_suffix(".tmp")
        im.save(tmp, "PNG")
        tmp.replace(self.fil)

    def nulstil(self) -> None:
        self.fil.unlink(missing_ok=True)


def manifest(navn: str, start: str, omfang: str, version: int, kort_navn: str = "Liv & Stiil", ikon: str = "app-ikon") -> Response:
    data = {
        "name": navn, "short_name": kort_navn, "id": start, "start_url": start, "scope": omfang,
        "display": "standalone", "background_color": "#1E1D1C", "theme_color": "#1E1D1C", "lang": "da",
        "icons": [{"src": f"/{ikon}-{s}.png?v={version}", "sizes": f"{s}x{s}", "type": "image/png", "purpose": "any"}
                  for s in (192, 512)]
                 + [{"src": f"/{ikon}-512.png?v={version}", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
    }
    return Response(json.dumps(data, ensure_ascii=False), media_type="application/manifest+json",
                    headers={"Cache-Control": "no-cache"})


router = APIRouter()


def _ikon(request: Request) -> Appikon:
    return request.app.state.appikon


@router.get("/app-ikon-{side:int}.png")
def ikon(side: int, request: Request):
    return Response(_ikon(request).png(side), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/app-ikon-{variant}-{side:int}.png")
def personale_ikon(variant: str, side: int, request: Request):
    if variant == "loyalty":
        raise HTTPException(404)
    return Response(_ikon(request).png(side, variant), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/app-ikon.png")
def hent_ikon(request: Request):
    """Til at downloade ikonet."""
    return Response(_ikon(request).png(SIDE), media_type="image/png",
                    headers={"Content-Disposition": 'attachment; filename="liv-og-stiil-ikon.png"'})


@router.get("/manifest.webmanifest")
def personale_manifest(request: Request):
    """Til medarbejderne: genvejen åbner velkomstsiden (første gang skal man logge ind i genvejen)."""
    return manifest("Liv & Stiil Portal", "/", "/", _ikon(request).version(), kort_navn="Liv & Stiil Portal",
                    ikon="app-ikon-portal")


@router.get("/dashboard.webmanifest")
def dashboard_manifest(request: Request):
    """Egen genvej, der åbner Dashboard direkte (dagens omsætning). Ligger uden for /dashboard, så den kan hentes uden login."""
    return manifest("Liv & Stiil Dashboard", "/dashboard", "/", _ikon(request).version(), kort_navn="Dashboard",
                    ikon="app-ikon-dashboard")


@router.post("/indstillinger/billeder/app-ikon", dependencies=[Depends(tjek_csrf)])
async def upload(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    fil = (await request.form()).get("billede")
    if not hasattr(fil, "read"):
        besked(request, "Vælg et billede først.", "fejl")
    else:
        try:
            _ikon(request).gem(await fil.read())
            besked(request, "App-ikonet er skiftet. Telefoner, der allerede har genvejen, beholder det gamle ikon, til genvejen lægges ned igen.")
        except ValueError as e:
            besked(request, str(e), "fejl")
    return RedirectResponse("/indstillinger/billeder#app-ikon", 303)


@router.post("/indstillinger/billeder/app-ikon/nulstil", dependencies=[Depends(tjek_csrf)])
def nulstil(request: Request, bruger=Depends(kraev_rolle("ejer"))):
    _ikon(request).nulstil()
    besked(request, "App-ikonet er standardikonet igen.")
    return RedirectResponse("/indstillinger/billeder#app-ikon", 303)


def registrer(app) -> None:
    app.state.appikon = Appikon(app.state.ind.data_dir)
