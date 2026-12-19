import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.config import hent_indstillinger
from src.finans.verdo import VerdoFejl, csv_kassekladde, laes_pdf, laes_tekst, oere, posteringer

PDF = Path(__file__).parent / "data" / "verdo_2026-10.pdf"


@pytest.fixture
def ind(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    return hent_indstillinger()


def test_tal():
    assert oere("1.070,06") == 107006
    assert oere("-3.381,15") == -338115
    assert oere("9,00") == 900


def test_laes_faktura_okt_2026():
    f = laes_pdf(PDF.read_bytes())
    assert f.fakturanr == "45903" and f.total == 281767
    assert str(f.betalingsdato) == "2026-11-02" and str(f.fakturadato) == "2026-10-15"
    st, stue = f.opgoerelser
    assert st.maalernr == "29414700" and st.kwh == 728.84 and st.beloeb == 123851 and st.aconto_betalt == 122172
    assert st.difference == 1679 and st.elafgift == 292 and st.minimumsafgift == 292
    assert stue.maalernr == "29414731" and stue.difference == -61883
    assert [a.beloeb for a in f.acontoer] == [141214, 199857]
    assert f.oevrige == 900 and f.kontrolsum() == f.total


def test_bogfoering_som_excel_arket():
    f = laes_pdf(PDF.read_bytes())
    p = posteringer(f)
    el = [x for x in p if x.konto == "3420"]
    # Samme som arket: efterregulering + ny aconto pr. måler, plus gebyr
    assert [x.beloeb for x in el] == [142893, 137974, 900]
    assert sum(x.beloeb for x in el) == f.total
    assert all(x.modkonto == "6750" and x.momskode == "I25" for x in el)
    godt = [x for x in p if x.konto == "6911"]
    assert len(godt) == 1 and godt[0].modkonto == "3425" and godt[0].beloeb == 292 + 428
    # Med minimumsafgift
    assert [x for x in posteringer(f, {"refunder_minimumsafgift": "1"}) if x.konto == "6911"][0].beloeb == 1440
    csv = csv_kassekladde(p)
    assert "02-11-2026;Verdo 45903 el Houmeden 6 st. th.;3420;6750;1428,93;I25" in csv


def test_afviser_forkerte_tal():
    from src.finans.verdo import pdf_tekst
    tekst = pdf_tekst(PDF.read_bytes()).replace("Din samlede pris: 2.817,67", "Din samlede pris: 2.817,68")
    with pytest.raises(VerdoFejl, match="går ikke op"):
        laes_tekst(tekst)
    with pytest.raises(VerdoFejl):
        laes_tekst("En helt anden faktura")


def test_flow_i_browseren(ind):
    from src.app import lav_app
    app = lav_app(ind)
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    with TestClient(app) as p:  # personale må ikke se Finans
        r = p.get("/finans/el")
        p.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord", "videre": "/"})
        assert p.get("/finans/el").status_code == 403

    with TestClient(app) as c:
        r = c.get("/finans/el")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "brian", "kodeord": "hemmeligt-kodeord", "videre": "/finans/el"})
        assert "El-afregninger fra Verdo" in r.text
        r = c.post("/finans/el/upload", data={"csrf": csrf(r.text)},
                   files={"pdf": ("verdo.pdf", PDF.read_bytes(), "application/pdf")})
        assert "Verdo faktura 45903" in r.text and "2.817,67" in r.text and "1.428,93" in r.text
        fid = int(re.search(r"/finans/el/(\d+)/kassekladde.csv", r.text).group(1))
        assert "1428,93" in c.get(f"/finans/el/{fid}/kassekladde.csv").text
        assert c.get(f"/finans/el/{fid}/pdf").content.startswith(b"%PDF")
        r = c.post("/finans/el/upload", data={"csrf": csrf(r.text)},
                   files={"pdf": ("igen.pdf", PDF.read_bytes(), "application/pdf")})
        assert "allerede indlæst" in r.text
        r = c.post(f"/finans/el/{fid}/bogfoert", data={"csrf": csrf(r.text), "bogfoert": "1"})
        assert "Markeret som bogført" in r.text
        r = c.post("/finans/el-indstillinger", data={"csrf": csrf(r.text), "konto_el": "3420", "konto_bank": "5820",
                                                     "momskode_el": "I25", "konto_elafgift": "6911", "konto_refusion": "3425",
                                                     "maaler_29414700": "Butik st. th."})
        assert "gemt" in r.text
        r = c.get(f"/finans/el/{fid}")
        assert "5820" in r.text and "Butik st. th." in r.text


DATA = Path(__file__).parent / "data"


def test_gammelt_layout_okt_2025():
    f = laes_pdf((DATA / "verdo_2025-10.pdf").read_bytes())
    assert f.layout == "før juni 2026" and f.fakturanr == "6742326" and f.total == 551412
    st, stue = f.opgoerelser
    assert (st.aftalenr, st.maalernr, st.kwh, st.beloeb, st.aconto_betalt) == ("3021599", "29414700", 884, 187425, 130639)
    assert stue.maalernr == "29414731" and stue.difference == 60828
    # Verdo: "Elektricitetsafgift ekskl. minimumsafgift 1.415,53", "Heraf minimumsafgift 7,91"
    assert st.elafgift + stue.elafgift == 141553 and st.minimumsafgift + stue.minimumsafgift == 791
    assert [a.maalernr for a in f.acontoer] == ["29414700", "29414731"]
    el = [p.beloeb for p in posteringer(f) if p.konto == "3420"]
    assert el == [255107, 295405, 900]  # samme som Excel-arket


def test_udbetaling_og_maanedsfaktura():
    f = laes_pdf((DATA / "verdo_2026-05_udbetaling.pdf").read_bytes())
    assert f.total == -344363 and not f.acontoer and f.kontrolsum() == f.total
    f = laes_pdf((DATA / "verdo_2026-06.pdf").read_bytes())
    assert f.layout == "fra juni 2026" and f.total == 165596
    assert [o.aconto_betalt for o in f.opgoerelser] == [0, 0] and len(f.acontoer) == 2


def test_excel_udskrift_afvises():
    with pytest.raises(VerdoFejl, match="Excel"):
        laes_pdf((DATA / "excel_udskrift.pdf").read_bytes())
