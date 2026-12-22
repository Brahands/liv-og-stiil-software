import re

from fastapi.testclient import TestClient

from src.config import hent_indstillinger
from src.sociale_medier import feed_blok


def _log_ind(app, brugernavn):
    c = TestClient(app)
    side = c.get("/login").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', side).group(1)
    c.post("/login", data={"csrf": csrf, "brugernavn": brugernavn, "kodeord": "hemmeligt-kodeord", "videre": "/"})
    return c


def test_forsiden_viser_facebook_og_instagram(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    app.state.brugere.opret("ejer", "Brian Hansen", "ejer", "hemmeligt-kodeord")
    with TestClient(app) as _:
        assert TestClient(app).get("/sociale-medier", follow_redirects=False).status_code == 303
        r = _log_ind(app, "ejer").get("/sociale-medier").text
        assert "https://www.facebook.com/livogstiil.dk/" in r and "https://www.instagram.com/livogstiil/" in r
        assert r.index("sm-facebook") < r.index("sm-instagram")  # Facebook til venstre
        assert 'href="/sociale-medier"' in _log_ind(app, "ejer").get("/").text


def test_feed_blok_til_min_side_er_ren_html():
    h = feed_blok(None)
    assert "Instagram" in h and "Facebook" in h
    assert "<script" not in h and "<iframe" not in h
