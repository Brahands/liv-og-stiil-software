"""Brandguidens farver, skrifter og logo til PDF'er og billeder (plakat, gavekort, delebillede)."""
from pathlib import Path

from PIL import Image
from reportlab.lib.colors import HexColor
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

MAPPE = Path(__file__).resolve().parent.parent / "static" / "pdf"

SORT = HexColor("#1E1D1C")
OFFWHITE = HexColor("#F6F2EC")
CHAMPAGNE = HexColor("#E8DCC4")
SANDBEIGE = HexColor("#DCD0BF")
GREIGE = HexColor("#BBAE9B")
TAUPE = HexColor("#A8998C")
DAEMPET = HexColor("#6E665D")
ROED = HexColor("#9E3B36")

RGB = {"sort": (30, 29, 28), "offwhite": (246, 242, 236), "champagne": (232, 220, 196),
       "sandbeige": (220, 208, 191), "greige": (187, 174, 155), "daempet": (110, 102, 93)}

LOGO_SORT = MAPPE / "logo-sort.png"
LOGO_CHAMPAGNE = MAPPE / "logo-champagne.png"
with Image.open(LOGO_SORT) as _im:
    LOGO_FORHOLD = _im.height / _im.width

SKRIFTER = {
    "Serif": "CormorantGaramond-Regular.ttf",
    "Serif-Medium": "CormorantGaramond-Medium.ttf",
    "Serif-Kursiv": "CormorantGaramond-Italic.ttf",
    "Jost": "Jost-Regular.ttf",
    "Jost-Light": "Jost-Light.ttf",
}

_registreret = False


def registrer_skrifter() -> None:
    global _registreret
    if _registreret:
        return
    for navn, fil in SKRIFTER.items():
        pdfmetrics.registerFont(TTFont(navn, str(MAPPE / fil)))
    _registreret = True


def caps(c, tekst: str, x: float, y: float, stoerrelse: float = 8, afstand: float = 2.2, farve=SORT, font="Jost") -> None:
    """Centreret tekst med store bogstaver og luft mellem tegnene, som i brandguiden."""
    tekst = tekst.upper()
    bredde = pdfmetrics.stringWidth(tekst, font, stoerrelse) + afstand * (len(tekst) - 1)
    c.saveState()
    t = c.beginText(x - bredde / 2, y)
    t.setFont(font, stoerrelse)
    t.setCharSpace(afstand)
    t.setFillColor(farve)
    t.textOut(tekst)
    c.drawText(t)
    c.restoreState()


def pil_font(fil: str, stoerrelse: int):
    from PIL import ImageFont
    return ImageFont.truetype(str(MAPPE / fil), stoerrelse)
