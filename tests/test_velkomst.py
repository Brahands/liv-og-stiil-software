import re

from fastapi.testclient import TestClient

from src.config import hent_indstillinger


def _log_ind(app, brugernavn):
    c = TestClient(app)
    side = c.get("/login").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', side).group(1)
    c.post("/login", data={"csrf": csrf, "brugernavn": brugernavn, "kodeord": "hemmeligt-kodeord", "videre": "/"})
    return c


def test_velkomstside_viser_kasser_efter_rolle(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    app.state.brugere.opret("ejer", "Brian Hansen", "ejer", "hemmeligt-kodeord")
    app.state.brugere.opret("anne", "Anne", "personale", "hemmeligt-kodeord")
    with TestClient(app) as _:
        assert "Log ind" in TestClient(app).get("/").text

        ejer = _log_ind(app, "ejer")
        r = ejer.get("/").text
        assert "Liv &amp; Stiil" in r and "Velkommen, Brian" in r
        for navn in ("Liv og Stiil", "Sociale medier", "Loyalitet", "Webshop", "Butiksdata", "Finans"):
            assert navn in r
        assert 'href="/finans/el"' in r and 'href="/loyalitet"' in r

        personale = _log_ind(app, "anne")
        r = personale.get("/").text
        assert 'href="/loyalitet"' in r and "Finans" not in r and 'href="/brugere"' not in r

        # Inde i et område: områdets menu i toppen, og valgt menupunkt markeret
        r = ejer.get("/loyalitet/gavekort").text
        assert 'href="/loyalitet/gavekort" class="valgt"' in r and 'href="/loyalitet" class=""' in r
        assert "/finans/el-indstillinger" not in r
        r = ejer.get("/finans/el-indstillinger").text
        assert 'href="/finans/el-indstillinger" class="valgt"' in r
