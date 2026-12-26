import io
import re

from fastapi.testclient import TestClient
from PIL import Image

from src.config import hent_indstillinger
from src.omraader import tilbage


def _log_ind(app, brugernavn):
    c = TestClient(app)
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
    c.post("/login", data={"csrf": csrf, "brugernavn": brugernavn, "kodeord": "hemmeligt-kodeord", "videre": "/"})
    return c


def _csrf(side: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', side).group(1)


def _jpg(farve=(200, 10, 10)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (3000, 1500), farve).save(b, "PNG")
    return b.getvalue()


def test_ejer_skifter_og_nulstiller_billeder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    app.state.brugere.opret("ejer", "Brian", "ejer", "hemmeligt-kodeord")
    app.state.brugere.opret("anne", "Anne", "personale", "hemmeligt-kodeord")
    with TestClient(app):
        ejer = _log_ind(app, "ejer")
        forside = ejer.get("/").text
        assert 'class="velkomst-gitter"' in forside and "/billede/velkomst?v=" in forside

        side = ejer.get("/indstillinger/billeder").text
        assert "Forsiden" in side and "DDD Retail" in side and "/indstillinger/billeder/omraade-butiksdata" in side
        assert "&larr; Tilbage" in side or "← Tilbage" in side

        r = ejer.post("/indstillinger/billeder/velkomst", data={"csrf": _csrf(side)},
                      files={"billede": ("ny.png", _jpg(), "image/png")})
        assert r.status_code == 200 and "er skiftet" in r.text
        fil = tmp_path / "billeder" / "velkomst.jpg"
        assert fil.is_file() and max(Image.open(fil).size) == 2400
        assert ejer.get("/billede/velkomst").content == fil.read_bytes()

        r = ejer.post("/indstillinger/billeder/velkomst", data={"csrf": _csrf(r.text)},
                      files={"billede": ("x.png", b"ikke et billede", "image/png")})
        assert "ikke et billede" in r.text

        r = ejer.post("/indstillinger/billeder/velkomst/nulstil", data={"csrf": _csrf(r.text)})
        assert not fil.exists() and "standardbilledet igen" in r.text
        assert ejer.get("/indstillinger/billeder/findes-ikke").status_code in (404, 405)

        r = ejer.get("/liv-og-stiil").text
        assert 'href="/indstillinger/billeder"' in r and "/billede/omraade-liv-og-stiil?v=" in r
        # DDD-forsiden bruger sit eget billede
        assert "/billede/omraade-butiksdata?v=" in ejer.get("/butiksdata").text

        personale = _log_ind(app, "anne")
        assert personale.get("/indstillinger/billeder").status_code == 403
        assert TestClient(app).get("/billede/velkomst", follow_redirects=False).status_code == 303


def test_tilbage_gaar_et_skridt_op():
    assert tilbage("/") is None
    assert tilbage("/butiksdata") == "/"
    assert tilbage("/butiksdata/salg") == "/rapporter"  # alle rapporter ligger under Rapporter i DDD Retail
    assert tilbage("/butiksdata/salg/2026-12") == "/butiksdata/salg"
    assert tilbage("/rapporter") == "/butiksdata" and tilbage("/rapporter/omsaetning") == "/rapporter"
    assert tilbage("/loyalitet") == "/"
    assert tilbage("/loyalitet/gavekort") == "/loyalitet"
    assert tilbage("/loyalitet/kunde/12") == "/loyalitet"
    assert tilbage("/liv-og-stiil") == "/"
    assert tilbage("/indstillinger/billeder") == "/liv-og-stiil"
    assert tilbage("/finans/el-indstillinger") == "/finans/el"
