"""Fælles web-hjælpere: skabeloner, CSRF-beskyttelse og beskeder til brugeren."""
import json
import secrets
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context

from . import omraader
from .db import dansk_tid

skabeloner = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
skabeloner.env.filters["tid"] = dansk_tid
skabeloner.env.filters["fromjson"] = lambda t: json.loads(t) if t else {}
skabeloner.env.globals["aktuelt_omraade"] = omraader.aktuelt
skabeloner.env.globals["menupunkt_valgt"] = omraader.menupunkt_valgt
skabeloner.env.globals["tilbage"] = omraader.tilbage


@pass_context
def _kan(ctx, href: str) -> bool:
    """Må den indloggede bruger åbne adressen? Bruges til at skjule menupunkter og knapper."""
    return maa(ctx.get("request"), href)


def maa(request, href: str) -> bool:
    from .liv_og_stiil import adgang
    st = getattr(request, "state", None)
    if not href or st is None or not hasattr(st, "punkter"):
        return True
    return adgang.har(st.punkter, href.split("?")[0].split("#")[0], getattr(st, "admin", False), ubeskyttet=True)


skabeloner.env.globals["kan"] = _kan
skabeloner.env.filters["dato"] = lambda v: dansk_tid(v, kun_dato=True)
skabeloner.env.globals["version"] = lambda: version()
skabeloner.env.filters["kr"] = lambda oere: f"{oere / 100:,.0f} kr".replace(",", ".")


ROD = Path(__file__).resolve().parent.parent


def version() -> str:
    """Den kodeversion (git-commit), der kører. Vises i testbåndet, så man kan se, hvad der bliver udgivet."""
    try:
        head = (ROD / ".git" / "HEAD").read_text().strip()
        if head.startswith("ref: "):
            ref = head[5:]
            fil = ROD / ".git" / ref
            if fil.exists():
                return fil.read_text().strip()[:7]
            for linje in (ROD / ".git" / "packed-refs").read_text().splitlines():
                if linje.endswith(" " + ref):
                    return linje[:7]
            return ""
        return head[:7]
    except OSError:
        return ""


def kr_med_oere(oere: int) -> str:
    """134567 -> '1.345,67'"""
    return f"{oere / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


skabeloner.env.filters["kr2"] = kr_med_oere
skabeloner.env.filters["kwh"] = lambda v: f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
skabeloner.env.filters["dkmaaned"] = lambda m: f"{m[5:7]}-{m[:4]}" if m else ""
skabeloner.env.filters["dkdato"] = lambda d: d.strftime("%d-%m-%Y") if hasattr(d, "strftime") else (
    "-".join(reversed(str(d).split("-"))) if d else "")


def csrf_token(request: Request) -> str:
    t = request.session.get("csrf")
    if not t:
        t = secrets.token_urlsafe(32)
        request.session["csrf"] = t
    return t


async def tjek_csrf(request: Request) -> None:
    if request.method != "POST":
        return
    # Under Oprydning i DDD kan der være sat flueben ud for tusindvis af varer. Ellers gælder den normale grænse
    form = await request.form(max_fields=50_000 if request.url.path.startswith("/butiksdata/oprydning") else 1000)
    if not secrets.compare_digest(str(form.get("csrf", "")), request.session.get("csrf", "") or "x"):
        raise HTTPException(400, "Formularen er udløbet. Gå tilbage og prøv igen.")


def besked(request: Request, tekst: str, type_: str = "ok") -> None:
    request.session.setdefault("beskeder", []).append({"tekst": tekst, "type": type_})


def vis(request: Request, navn: str, **kontekst):
    beskeder = request.session.pop("beskeder", [])
    return skabeloner.TemplateResponse(
        request,
        navn,
        {
            "csrf": csrf_token(request),
            "beskeder": beskeder,
            "bruger": getattr(request.state, "bruger", None),
            **kontekst,
        },
    )
