import re
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.butiksdata.artikelrapport import laes_pdf
from src.butiksdata.lager import Butiksdata
from src.config import hent_indstillinger
from src.rapporter import leverandoer as lr

ARTIKLER = Path(__file__).parent / "data" / "ddd_leverandoer_katalog_2026-11.pdf"


@pytest.fixture(scope="module")
def rapport():
    return laes_pdf(ARTIKLER.read_bytes())  # langsom: læses én gang


@pytest.fixture
def bd(tmp_path, rapport):
    bd = Butiksdata(tmp_path / "data", None, None)
    bd.gem_artikelrapport(rapport)
    return bd


def test_niveauer_summer_til_i_alt(bd):
    lev = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), "lev")
    vgr = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), "vgr")
    art = lr.lav(bd.db, date(2026, 11, 5), date(2026, 11, 20), "artikel")  # dage inde i måneden = hele måneden
    assert lev.maaneder == ["2026-11"] and lev.sidste_dato == "2026-11-30" and not lev.manglende
    assert lev.i_alt.tal["netto"] == vgr.i_alt.tal["netto"] == art.i_alt.tal["netto"]
    assert abs(lev.i_alt.tal["netto"] - 331478) <= 1005 and lev.i_alt.tal["ulag_ant"] == 6669
    assert 1900 < len(art.linjer) <= 2009  # linjer med samme leverandør, varegruppe og tekst lægges sammen
    assert [li.tal["netto"] for li in lev.linjer] == sorted((li.tal["netto"] for li in lev.linjer), reverse=True)


def test_filter_og_sortering(bd):
    alle = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), "lev")
    en = alle.linjer[0].lev
    kun = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), "artikel", lev=en, sorter="afsaetning")
    assert {li.lev for li in kun.linjer} == {en}
    assert kun.i_alt.tal["netto"] == alle.linjer[0].tal["netto"]
    assert kun.linjer[0].tal["afsaetning"] == max(li.tal["afsaetning"] for li in kun.linjer)
    op = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), "lev", sorter="navn", faldende=False)
    assert [li.navn.lower() for li in op.linjer] == sorted(li.navn.lower() for li in op.linjer)
    cash = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), "artikel", soeg="CASHMER")
    assert cash.linjer and all("cashmer" in li.navn.lower() for li in cash.linjer)


def test_flere_maaneder_og_manglende(bd):
    r = lr.lav(bd.db, date(2026, 10, 1), date(2026, 12, 20))
    assert r.maaneder == ["2026-11"] and r.manglende == ["2026-10", "2026-12"]
    assert lr.maaneder_i(date(2026, 11, 15), date(2027, 2, 1)) == ["2026-11", "2026-12", "2027-01", "2027-02"]


def test_siden(tmp_path, monkeypatch, rapport):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    app.state.ddd.bd.gem_artikelrapport(rapport)
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    with TestClient(app) as p:
        r = p.get("/rapporter")
        p.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord", "videre": "/"})
        assert p.get("/rapporter/leverandoer").status_code == 403

    with TestClient(app) as c:
        r = c.get("/rapporter")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "brian", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/rapporter"})
        assert 'href="/rapporter/leverandoer"' in r.text
        r = c.get("/rapporter/leverandoer?fra=2026-11-01&til=2026-11-30")
        assert r.status_code == 200 and "Leverandørrapport" in r.text and "I alt" in r.text
        r = c.get("/rapporter/leverandoer?fra=2026-11-01&til=2026-11-30&niveau=artikel&sorter=ba&ret=op")
        assert "ch26i146" in r.text
        r = c.get("/rapporter/leverandoer?fra=2026-10-01&til=2026-11-30")
        assert "10-2026" in r.text  # oktober mangler
        r = c.get("/rapporter/leverandoer.csv?fra=2026-11-01&til=2026-11-30&niveau=artikel")
        assert r.headers["content-type"].startswith("text/csv") and r.text.count("\n") > 1900


def test_krydsrapport(bd):
    lev = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), "lev")
    vgr = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), "vgr")
    for niveau, flade in (("levvgr", lev), ("vgrlev", vgr)):
        r = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), niveau)
        assert r.i_alt.tal["netto"] == flade.i_alt.tal["netto"]
        # Overlinjerne er de samme som i den flade rapport, og underlinjerne summer til dem
        assert sorted(o.tal["netto"] for o, _ in r.grupper) == sorted(li.tal["netto"] for li in flade.linjer)
        for o, under in r.grupper:
            assert sum(li.tal["netto"] for li in under) == o.tal["netto"]
        assert [o.tal["netto"] for o, _ in r.grupper] == sorted((o.tal["netto"] for o, _ in r.grupper), reverse=True)
    en_vgr = vgr.linjer[0].vgr
    r = lr.lav(bd.db, date(2026, 11, 1), date(2026, 11, 30), "vgrlev", vgr=en_vgr)
    assert len(r.grupper) == 1 and r.i_alt.tal["netto"] == vgr.linjer[0].tal["netto"]
    assert {li.vgr for li in r.linjer} == {en_vgr} and len({li.lev for li in r.linjer}) == len(r.linjer)


def test_tre_rapportsider(tmp_path, monkeypatch, rapport):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    app.state.ddd.bd.gem_artikelrapport(rapport)
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    with TestClient(app) as c:
        r = c.get("/rapporter")
        c.post("/login", data={"csrf": re.search(r'name="csrf" value="([^"]+)"', r.text).group(1),
                               "brugernavn": "brian", "kodeord": "hemmeligt-kodeord", "videre": "/rapporter"})
        r = c.get("/rapporter")
        assert 'href="/rapporter/varegruppe"' in r.text and 'href="/rapporter/lev-vgr"' in r.text
        r = c.get("/rapporter/varegruppe?fra=2026-11-01&til=2026-11-30")
        assert "<h1>Varegrupperapport</h1>" in r.text and "varegrupper." in r.text
        assert 'value="lev"' not in r.text.split('name="niveau"')[1].split("</select>")[0]
        r = c.get("/rapporter/lev-vgr?fra=2026-11-01&til=2026-11-30")
        assert "Leverandør-varegrupperapport" in r.text and 'class="gruppe"' in r.text and "kombinationer" in r.text
        r = c.get("/rapporter/lev-vgr?fra=2026-11-01&til=2026-11-30&niveau=vgrlev&vgr=212")
        assert r.text.count('class="gruppe"') == 1
        r = c.get("/rapporter/lev-vgr.csv?fra=2026-11-01&til=2026-11-30")
        assert r.text.startswith("\ufeffLeverandør;Varegruppe;") and "I alt" in r.text
        assert c.get("/rapporter/varegruppe.csv?fra=2026-11-01&til=2026-11-30").status_code == 200
