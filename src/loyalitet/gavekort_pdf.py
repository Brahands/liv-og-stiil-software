"""Gavekortet som PDF (A6 på tværs) med logo, kundens navn, beløb og unikt nummer."""
import io
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from ..db import dansk_tid

NAVY = HexColor("#12425D")
SAND = HexColor("#F4EFE8")
LOGO = Path(__file__).resolve().parent.parent / "static" / "logo.png"
BREDDE, HOEJDE = 148 * mm, 105 * mm


def lav_pdf(g) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(BREDDE, HOEJDE))
    c.setTitle(f"Gavekort {g['kode']} - Liv & Stiil")

    c.setFillColor(SAND)
    c.rect(0, 0, BREDDE, HOEJDE, stroke=0, fill=1)
    c.setStrokeColor(NAVY)
    c.setLineWidth(1.2)
    c.roundRect(5 * mm, 5 * mm, BREDDE - 10 * mm, HOEJDE - 10 * mm, 4 * mm, stroke=1, fill=0)
    c.setLineWidth(0.4)
    c.roundRect(7 * mm, 7 * mm, BREDDE - 14 * mm, HOEJDE - 14 * mm, 3 * mm, stroke=1, fill=0)

    # Logo (hvid baggrund i et afrundet felt)
    lb, lh = 56 * mm, 56 * mm * 740 / 1400
    c.setFillColor(HexColor("#FFFFFF"))
    c.roundRect((BREDDE - lb) / 2 - 2 * mm, HOEJDE - 12 * mm - lh, lb + 4 * mm, lh + 3 * mm, 2 * mm, stroke=0, fill=1)
    c.drawImage(str(LOGO), (BREDDE - lb) / 2, HOEJDE - 11 * mm - lh, lb, lh, mask="auto")

    c.setFillColor(NAVY)
    y = HOEJDE - 16 * mm - lh
    c.setFont("Times-Italic", 11)
    c.drawCentredString(BREDDE / 2, y, f"Hej {g['navn']}, her er dit gavekort fra Liv & Stiil")
    c.drawCentredString(BREDDE / 2, y - 5 * mm, "via din klippekortordning")

    c.setFont("Times-Bold", 30)
    c.drawCentredString(BREDDE / 2, y - 18 * mm, f"{g['beloeb_oere'] // 100} kr")

    c.setFont("Helvetica-Bold", 13)
    c.drawCentredString(BREDDE / 2, y - 27 * mm, g["kode"])
    c.setFont("Helvetica", 8)
    c.drawCentredString(BREDDE / 2, 11 * mm,
                        f"Gyldigt til {dansk_tid(g['udloeber'], True)}. Kan bruges én gang i butikken. Vis kortet ved kassen.")

    if g["status"] != "aktiv":
        c.saveState()
        c.translate(BREDDE / 2, HOEJDE / 2)
        c.rotate(18)
        c.setFillColor(HexColor("#B00020"))
        c.setFont("Helvetica-Bold", 34)
        c.drawCentredString(0, 0, "BRUGT" if g["status"] == "indloest" else "ANNULLERET")
        c.restoreState()

    c.showPage()
    c.save()
    return buf.getvalue()
