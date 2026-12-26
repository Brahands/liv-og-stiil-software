import re
from datetime import date, timedelta

from fastapi.testclient import TestClient

from src.butiksdata.lager import Butiksdata
from src.config import hent_indstillinger
from src.rapporter import omsaetning as om


def fyld(bd, fra: date, til: date, netto2: int = 10000_00, netto1: int = 9000_00, ba: int = 4000_00):
    with bd.db.forbindelse() as c:
        d = fra
        while d <= til:
            c.execute("INSERT OR REPLACE INTO dagsrapport (dato, lukket, netto1_oere, netto2_oere, antal, vareforbrug_oere, "
                      "bruttoavance_oere, gavekort_udstedt_oere, gavekort_indloest_oere, kilde, opdateret) "
                      "VALUES (?,0,?,?,10,0,?,0,0,'test','x')", (d.isoformat(), netto1, netto2, ba))
            d += timedelta(days=1)


def test_perioder_og_sidste_aar(tmp_path):
    bd = Butiksdata(tmp_path / "data", None, None)
    fyld(bd, date(2025, 7, 1), date(2026, 6, 30), netto2=100_00)
    fyld(bd, date(2026, 7, 1), date(2026, 12, 25), netto2=110_00)
    ps = {p.navn: p for p in om.beregn(bd.db, date(2026, 12, 25))}
    fy = ps["Regnskabsår til dato"]
    assert (fy.fra, fy.sa_fra, fy.sa_til) == (date(2026, 7, 1), date(2025, 7, 1), date(2025, 12, 25))
    assert fy.tal == 178 * 110_00 and fy.sa == 178 * 100_00 and fy.indeks == 110 and fy.mangler == 0
    assert fy.sa_hele == 365 * 100_00
    m = ps["Måned til dato"]
    assert m.tal == 25 * 110_00 and m.sa == 25 * 100_00 and m.sa_hele == 31 * 100_00
    assert ps["Kvartal til dato"].fra == date(2026, 10, 1) and ps["Halvår til dato"].fra == date(2026, 7, 1)
    dag = ps["Dagen"]
    assert dag.sa_fra == date(2025, 12, 26) and dag.sa_fra.weekday() == date(2026, 12, 25).weekday()
    assert round(m.ba_pct, 1) == round(4000 / (9000 / 1.25) * 100, 1)
    mm = om.maaned_for_maaned(bd.db, date(2026, 12, 25))
    assert [x["maaned"] for x in mm][:1] == ["jul. 2026"] and mm[5]["igang"] and mm[6]["i_aar"] is None
    assert mm[5]["akk"] == fy.tal and mm[5]["akk_sa"] == fy.sa
    netto1 = {p.navn: p for p in om.beregn(bd.db, date(2026, 12, 25), "netto1")}
    assert netto1["Dagen"].tal == 9000_00


def test_siden(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    i_gaar = date.today() - timedelta(days=1)
    fyld(app.state.ddd.bd, i_gaar - timedelta(days=800), i_gaar)
    with TestClient(app) as c:
        r = c.get("/rapporter")
        c.post("/login", data={"csrf": re.search(r'name="csrf" value="([^"]+)"', r.text).group(1),
                               "brugernavn": "brian", "kodeord": "hemmeligt-kodeord", "videre": "/rapporter"})
        r = c.get("/rapporter/omsaetning")
        assert r.status_code == 200 and "Regnskabsår til dato" in r.text and "+0,0 %" in r.text
        assert "Regnskabsåret måned for måned" in r.text
        r = c.get("/rapporter/omsaetning?dato=2026-01-15&maal=netto1")
        assert "15. januar 2026" in r.text and "9.000 kr" in r.text
