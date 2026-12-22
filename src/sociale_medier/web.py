"""Området Sociale medier. Forsiden viser Facebook og Instagram i fuld bredde."""
from fastapi import APIRouter, Depends, Request

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import vis
from . import kort_html

router = APIRouter(prefix="/sociale-medier", dependencies=[Depends(kraev_rolle("ejer", "personale"))])


@router.get("")
def forside(request: Request):
    return vis(request, "sociale_medier/forside.html", kort=kort_html())
