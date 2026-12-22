import re
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from src.butiksdata.finansrapport import laes_pdf
from src.config import hent_indstillinger
from src.db import DK, nu
from src.rapporter.live import LiveSalg

DAG = Path(__file__).parent / "data" / "ddd_finans_2026-12-19.pdf"


def test_live_gem_og_top(tmp_path):
    live = LiveSalg(tmp_path)
    t = nu().astimezone(DK)
    live.gem_trafik(t, dict(brutto=37155, rabat=-5406, retur=-3998, netto=27751, ba=11801.83, ba_pct=49.92,
                            eksp=51, varer=76, indlaest="17:13"))
    r = live.trafik(t.date())
    assert (r["netto_oere"], r["rabat_oere"], r["eksp"], r["indlaest"]) == (2775100, -540600, 51, "17:13")
    live.gem_linjer(t.date(), [
        dict(edbnr=1, varenr="A1", tekst="Bluse", antal=2, beloeb=600),
        dict(edbnr=2, varenr="A1", tekst="Bluse", antal=1, beloeb=300),  # anden farve, samme vare
        dict(varenr="B2", tekst="Bukser", antal=1, beloeb=1200),          # uden edbnr
        dict(edbnr=3, varenr="C3", tekst="Retur", antal=1, beloeb=100),
        dict(edbnr=3, varenr="C3", tekst="Retur", antal=-1, beloeb=-100),  # returneret igen: ikke med
    ])
    top = live.top(t.date(), 10)
    assert [(v["varenr"], v["antal"], v["beloeb"]) for v in top] == [("A1", 3, 90000), ("B2", 1, 120000)]
    assert live.top(t.date(), 10, "beloeb")[0]["varenr"] == "B2"
    assert len(live.top(t.date(), 1)) == 1 and len(live.top(t.date(), 0)) == 2  # 0 = alle
    live.gem_linjer(t.date(), [])  # erstatter dagens linjer
    assert live.top(t.date()) == [] and live.linjer_hentet(t.date())


def test_dashboard_siden(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    with TestClient(app) as p:
        r = p.get("/dashboard")
        p.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord", "videre": "/"})
        assert p.get("/dashboard").status_code == 403

    with TestClient(app) as c:
        r = c.get("/dashboard")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "brian", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/dashboard"})
        assert "Ingen tal fra DDD endnu i dag" in r.text and "Intet salg endnu i dag" in r.text
        t = nu().astimezone(DK)
        app.state.live.gem_trafik(t, dict(brutto=37155, rabat=-5406, retur=-3998, netto=27751, ba=11801.83,
                                          ba_pct=49.92, eksp=51, varer=76, indlaest="17:13"))
        app.state.live.gem_linjer(t.date(), [dict(edbnr=7, varenr="ch26i146", tekst="aura cashmer", antal=2, beloeb=598)])
        sa = laes_pdf(DAG.read_bytes())
        sa.fra = sa.til = t.date() - timedelta(days=364)
        app.state.ddd.bd.gem(sa, "upload", None)
        r = c.get("/dashboard?top=20&efter=beloeb")
        assert "27.751 kr" in r.text and "af 26.242 kr" in r.text and "106 %" in r.text
        assert "kassen sendte sidst kl. 17:13" in r.text and "Top 20 varer" in r.text and "aura cashmer" in r.text
        assert "varebillede-tom" in r.text
        r = c.get("/dashboard?top=alle")
        assert "Alle solgte varer i dag (1)" in r.text and 'value="alle" selected' in r.text  # intet billede endnu
        assert 'href="/dashboard"' in c.get("/").text
