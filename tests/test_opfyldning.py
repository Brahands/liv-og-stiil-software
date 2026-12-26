import re
from datetime import date, timedelta

from fastapi.testclient import TestClient

from src.config import hent_indstillinger
from src.rapporter.live import LiveSalg, i_dag
from src.rapporter.opfyldning import Opfyldning, noegle


class FalskeProdukter:
    """Kun det, opfyldningslisten læser: variant og produkt i produkter.db."""
    def __init__(self, tmp_path):
        from src.db import Database
        self.db = Database(tmp_path / "p.db", """
CREATE TABLE produkt (id INTEGER PRIMARY KEY, levnr INTEGER, varenr TEXT, dessin TEXT);
CREATE TABLE variant (edbnr INTEGER PRIMARY KEY, produkt_id INTEGER, nr INTEGER, tekst TEXT, antal INTEGER);
INSERT INTO produkt VALUES (1, 67, '20811', 'Bymilo bluse');
INSERT INTO variant VALUES (101, 1, 2, 'Sort / M', 3), (102, 1, 1, 'Sort / S', 0);
""")


def test_liste_og_flueben(tmp_path):
    live = LiveSalg(tmp_path)
    d = date(2026, 12, 23)
    live.gem_linjer(d, [
        dict(edbnr=101, varenr="20811", tekst="Bymilo bluse", antal=2, beloeb=600),
        dict(edbnr=102, varenr="20811", tekst="Bymilo bluse", antal=1, beloeb=300),
        dict(edbnr=None, varenr="", tekst="ny vare i dag", antal=1, beloeb=100),
        dict(edbnr=103, varenr="X", tekst="Returneret", antal=1, beloeb=100),
        dict(edbnr=103, varenr="X", tekst="Returneret", antal=-1, beloeb=-100),
    ])
    live.gem_linjer(d + timedelta(days=1), [dict(edbnr=101, varenr="20811", tekst="Bymilo bluse", antal=1, beloeb=300)])
    o = Opfyldning(live, FalskeProdukter(tmp_path), lambda: {67: "b.young"})
    varer = o.liste(d)
    assert [v["navn"] for v in varer] == ["Bymilo bluse", "ny vare i dag"] or [v["navn"] for v in varer] == ["ny vare i dag", "Bymilo bluse"]
    bluse = next(v for v in varer if v["navn"] == "Bymilo bluse")
    assert bluse["leverandoer"] == "b.young" and bluse["antal"] == 3
    assert [(x["variant"], x["antal"], x["lager"]) for x in bluse["varianter"]] == [("Sort / S", 1, 0), ("Sort / M", 2, 3)]
    o.saet(d, noegle(101, "", ""), True, "Brian")
    o.saet(d, noegle(102, "", ""), True, "Brian")
    varer = o.liste(d)
    assert varer[-1]["navn"] == "Bymilo bluse" and varer[-1]["faerdig"]  # færdige varer nederst
    dage = o.dage(date(2026, 12, 26))
    assert [(x["dato"], x["linjer"], x["fyldt"]) for x in dage] == [(d + timedelta(days=1), 1, 0), (d, 3, 2)]
    o.saet(d, noegle(102, "", ""), False)
    assert o.dage(date(2026, 12, 26))[1]["fyldt"] == 1


def test_siden(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")
    i_gaar = i_dag() - timedelta(days=1)
    app.state.live.gem_linjer(i_gaar, [dict(edbnr=None, varenr="A1", tekst="Bluse", antal=2, beloeb=600)])
    app.state.live.gem_linjer(i_gaar - timedelta(days=3), [dict(edbnr=None, varenr="B2", tekst="Bukser", antal=1, beloeb=900)])

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    with TestClient(app) as c:  # butikspersonale må bruge listen
        r = c.get("/rapporter/opfyldning")
        c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord", "videre": "/"})
        r = c.get("/rapporter/opfyldning")
        assert r.status_code == 200 and "Bluse" in r.text and "(i går)" in r.text and "0 af 1 fyldt op" in r.text
        assert c.get("/rapporter/leverandoer").status_code == 403
        r = c.post("/rapporter/opfyldning/flueben", data={"csrf": csrf(r.text), "dato": i_gaar.isoformat(),
                                                           "noegle": "va1|bluse", "til": "1"},
                   headers={"X-Requested-With": "fetch"})
        assert r.json() == {"ok": True, "til": True}
        r = c.get("/rapporter/opfyldning")
        assert "checked" in r.text and "færdig" in r.text
        r = c.get(f"/rapporter/opfyldning?dato={(i_gaar - timedelta(days=3)).isoformat()}")
        assert "Bukser" in r.text and "Bluse" not in r.text
