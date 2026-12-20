"""A4-plakat til butikken med QR-kode til tilmeldingssiden, i brandguidens design."""
import io

import qrcode
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .brand import (DAEMPET, GREIGE, LOGO_FORHOLD, LOGO_SORT, OFFWHITE, SANDBEIGE, SORT, caps,
                    registrer_skrifter)

B, H = A4


def _qr(url: str) -> ImageReader:
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=20, border=1)
    q.add_data(url)
    q.make(fit=True)
    img = q.make_image(fill_color="#1E1D1C", back_color="#FFFFFF").get_image()
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return ImageReader(buf)


def lav_plakat(url: str) -> bytes:
    registrer_skrifter()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Bliv medlem - Liv & Stiil kundeklub")

    c.setFillColor(OFFWHITE)
    c.rect(0, 0, B, H, stroke=0, fill=1)
    c.setStrokeColor(GREIGE)
    c.setLineWidth(0.6)
    c.rect(12 * mm, 12 * mm, B - 24 * mm, H - 24 * mm, stroke=1, fill=0)

    lb = 100 * mm
    lh = lb * LOGO_FORHOLD
    c.drawImage(str(LOGO_SORT), (B - lb) / 2, H - 32 * mm - lh, lb, lh, mask="auto")

    y = H - 50 * mm - lh
    caps(c, "Kundeklub", B / 2, y, 10, 4, DAEMPET)
    c.setFillColor(SORT)
    c.setFont("Serif-Medium", 44)
    c.drawCentredString(B / 2, y - 18 * mm, "Bliv medlem")
    c.setFont("Serif-Kursiv", 22)
    c.drawCentredString(B / 2, y - 29 * mm, "og få et gavekort på 350 kr.")

    # Tre trin, adskilt af tynde linjer
    trin = [("Scan koden", "med din telefon"), ("1 klip", "for hver 350 kr."), ("10 klip", "giver 350 kr.")]
    ty = y - 50 * mm
    bredde = (B - 50 * mm) / 3
    for i, (l1, l2) in enumerate(trin):
        cx = 25 * mm + bredde * i + bredde / 2
        c.setFillColor(SORT)
        c.setFont("Serif-Medium", 20)
        c.drawCentredString(cx, ty, l1)
        c.setFont("Jost-Light", 11)
        c.setFillColor(DAEMPET)
        c.drawCentredString(cx, ty - 6.5 * mm, l2)
        if i:
            c.setStrokeColor(GREIGE)
            c.line(25 * mm + bredde * i, ty - 9 * mm, 25 * mm + bredde * i, ty + 6 * mm)

    # QR-kode på et sandbeige felt
    q = 74 * mm
    qy = 50 * mm
    c.setFillColor(SANDBEIGE)
    c.rect((B - q) / 2 - 10 * mm, qy - 10 * mm, q + 20 * mm, q + 20 * mm, stroke=0, fill=1)
    c.drawImage(_qr(url), (B - q) / 2, qy, q, q)

    caps(c, url.replace("https://", "").replace("http://", ""), B / 2, 30 * mm, 7, 1.5, DAEMPET, "Jost-Light")
    c.setFillColor(DAEMPET)
    c.setFont("Jost-Light", 9)
    c.drawCentredString(B / 2, 20 * mm, "Gratis at være med. Du kan altid afmelde dig og slette dine oplysninger igen.")

    c.showPage()
    c.save()
    return buf.getvalue()
