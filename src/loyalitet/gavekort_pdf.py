"""Gavekortet som PDF (A6 på tværs) i brandguidens design: logo, kundens navn, beløb og unikt nummer."""
import io

from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from ..db import dansk_tid
from .brand import (DAEMPET, GREIGE, LOGO_FORHOLD, LOGO_SORT, OFFWHITE, ROED, SANDBEIGE, SORT, caps,
                    registrer_skrifter)

BREDDE, HOEJDE = 148 * mm, 105 * mm


def lav_pdf(g) -> bytes:
    registrer_skrifter()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(BREDDE, HOEJDE))
    c.setTitle(f"Gavekort {g['kode']} - Liv & Stiil")

    c.setFillColor(OFFWHITE)
    c.rect(0, 0, BREDDE, HOEJDE, stroke=0, fill=1)
    # Sandbeige bånd i bunden med nummer og gyldighed
    c.setFillColor(SANDBEIGE)
    c.rect(0, 0, BREDDE, 22 * mm, stroke=0, fill=1)
    c.setStrokeColor(GREIGE)
    c.setLineWidth(0.5)
    c.rect(6 * mm, 6 * mm, BREDDE - 12 * mm, HOEJDE - 12 * mm, stroke=1, fill=0)

    lb = 40 * mm
    lh = lb * LOGO_FORHOLD
    c.drawImage(str(LOGO_SORT), (BREDDE - lb) / 2, HOEJDE - 13 * mm - lh, lb, lh, mask="auto")

    y = HOEJDE - 19 * mm - lh
    caps(c, "Gavekort", BREDDE / 2, y, 7.5, 2.6, DAEMPET)
    c.setFillColor(SORT)
    c.setFont("Serif-Kursiv", 12)
    c.drawCentredString(BREDDE / 2, y - 8 * mm, f"Hej {g['navn']}, her er dit gavekort fra Liv & Stiil")
    c.drawCentredString(BREDDE / 2, y - 13 * mm, "via din klippekortordning")
    c.setFont("Serif-Medium", 34)
    c.drawCentredString(BREDDE / 2, y - 27 * mm, f"{g['beloeb_oere'] // 100} kr.")

    c.setFillColor(SORT)
    c.setFont("Jost", 12)
    c.drawCentredString(BREDDE / 2, 13.5 * mm, g["kode"])
    caps(c, f"Gyldigt til {dansk_tid(g['udloeber'], True)} · Bruges én gang · Vis kortet ved kassen",
         BREDDE / 2, 9 * mm, 5.5, 1.2, DAEMPET, "Jost-Light")

    if g["status"] != "aktiv":
        c.saveState()
        c.translate(BREDDE / 2, HOEJDE / 2)
        c.rotate(15)
        c.setFillColor(ROED)
        c.setFont("Jost", 30)
        c.drawCentredString(0, 0, "BRUGT" if g["status"] == "indloest" else "ANNULLERET")
        c.restoreState()

    c.showPage()
    c.save()
    return buf.getvalue()
