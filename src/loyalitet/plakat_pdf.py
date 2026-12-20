"""A4-plakat til butikken med QR-kode til tilmeldingssiden."""
import io

import qrcode
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .gavekort_pdf import LOGO, NAVY, SAND

B, H = A4


def _qr(url: str) -> ImageReader:
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=20, border=1)
    q.add_data(url)
    q.make(fit=True)
    img = q.make_image(fill_color="#12425D", back_color="white").get_image()
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return ImageReader(buf)


def lav_plakat(url: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Bliv medlem - Liv & Stiil kundeklub")

    c.setFillColor(SAND)
    c.rect(0, 0, B, H, stroke=0, fill=1)
    c.setStrokeColor(NAVY)
    c.setLineWidth(2)
    c.rect(10 * mm, 10 * mm, B - 20 * mm, H - 20 * mm, stroke=1, fill=0)
    c.setLineWidth(0.6)
    c.rect(13 * mm, 13 * mm, B - 26 * mm, H - 26 * mm, stroke=1, fill=0)

    # Logo
    lb = 110 * mm
    lh = lb * 740 / 1400
    c.drawImage(str(LOGO), (B - lb) / 2, H - 22 * mm - lh, lb, lh, mask="auto")

    c.setFillColor(NAVY)
    y = H - 34 * mm - lh
    c.setFont("Times-Bold", 34)
    c.drawCentredString(B / 2, y, "Bliv medlem af")
    c.drawCentredString(B / 2, y - 13 * mm, "vores kundeklub")
    c.setFont("Times-Italic", 17)
    c.drawCentredString(B / 2, y - 25 * mm, "og få et gavekort på 350 kr")

    # Tre trin
    trin = [("1", "Scan koden", "med din telefon"),
            ("2", "Få 1 klip", "for hver 350 kr"),
            ("3", "10 klip = 350 kr", "som gavekort")]
    ty = y - 50 * mm
    bredde = (B - 40 * mm) / 3
    for i, (nr, linje1, linje2) in enumerate(trin):
        cx = 20 * mm + bredde * i + bredde / 2
        c.setFillColor(NAVY)
        c.circle(cx, ty + 4 * mm, 7 * mm, stroke=0, fill=1)
        c.setFillColor(white)
        c.setFont("Times-Bold", 18)
        c.drawCentredString(cx, ty + 1.8 * mm, nr)
        c.setFillColor(NAVY)
        c.setFont("Helvetica-Bold", 12)
        c.drawCentredString(cx, ty - 9 * mm, linje1)
        c.setFont("Helvetica", 11)
        c.drawCentredString(cx, ty - 14.5 * mm, linje2)

    # QR-kode i hvidt felt
    q = 82 * mm
    qy = 42 * mm
    c.setFillColor(white)
    c.roundRect((B - q) / 2 - 6 * mm, qy - 6 * mm, q + 12 * mm, q + 12 * mm, 5 * mm, stroke=0, fill=1)
    c.drawImage(_qr(url), (B - q) / 2, qy, q, q)

    c.setFillColor(NAVY)
    c.setFont("Helvetica", 10)
    c.drawCentredString(B / 2, qy - 13 * mm, url.replace("https://", "").replace("http://", ""))
    c.setFont("Helvetica", 9)
    c.drawCentredString(B / 2, 20 * mm, "Gratis at være med. Du kan altid afmelde dig og slette dine oplysninger igen.")

    c.showPage()
    c.save()
    return buf.getvalue()
