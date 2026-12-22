"""Markér alle, fjern alle og valget af antal, prøvet i en rigtig browser mod appens egne sider."""
import re
import threading
import time
from datetime import date

import pytest

from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
from src.config import hent_indstillinger
from tests.test_varesletning import FalskRobot
from tests.test_webshop_oprydning import CHROMIUM

pytestmark = pytest.mark.skipif(not CHROMIUM, reason="kræver Chromium")


@pytest.fixture
def side(tmp_path, monkeypatch):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from src.app import lav_app
    for navn, v in (("DATA_DIR", str(tmp_path / "data")), ("TESTTILSTAND", "1")):
        monkeypatch.setenv(navn, v)
    app = lav_app(hent_indstillinger())
    app.state.webshop_oprydning.robot = FalskRobot()
    app.state.varemodtagelse.vm.gem_leverandoerer([(4, "Bubetti")])
    p = app.state.produkter
    # 1200 udsolgte varer, én på lager og 25, der kan slettes helt
    p.indlaes(Vareliste(date(2026, 12, 22), [
        *(ListeVare(4, 219, f"{n:04d}", f"sko {n}", "ja", [ListeVariant(1000 + n, "SORT/36", 1, 2, int(n == 1200))]) for n in range(1201)),
        *(ListeVare(4, 219, f"T{n:02d}", f"tom {n}", "", []) for n in range(25))]))
    for v in p.liste(4)[:3]:
        p.saet_web(v["id"], "nej")
    with p.db.forbindelse() as c:
        c.execute("UPDATE produkt SET web='ja' WHERE web='' AND dessin LIKE 'sko%'")
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    srv = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    adr = f"http://127.0.0.1:{srv.servers[0].sockets[0].getsockname()[1]}"
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=CHROMIUM)
        s = b.new_page(base_url=adr)
        s.goto("/login")
        s.fill("[name=brugernavn]", "brian")
        s.fill("[name=kodeord]", "hemmeligt-kodeord")
        s.keyboard.press("Enter")
        s.wait_for_url(re.compile("(?<!login)$"))
        yield s, app, monkeypatch
        b.close()
    srv.should_exit = True


def test_marker_alle_og_fjern_enkelte(side):
    s, app, mp = side
    w = app.state.webshop_oprydning
    s.goto("/butiksdata/oprydning/webshop/leverandoer/4?lager=alle")
    assert s.locator("#antalvalg option:not([disabled])").all_inner_texts() == ["1"]
    s.click("#alle")
    assert s.locator("[name=vare]:checked").count() == 1
    mp.setattr(w, "loft", lambda: 1_000_000)
    s.reload()
    assert "1198 varer med webshop-flueben" in s.inner_text("body") and s.locator("[name=vare]").count() == 1198
    s.click("#alle")
    assert s.locator("[name=vare]:checked").count() == 1197  # ikke dem uden flueben og ikke den på lager
    s.locator("[name=vare]:checked").first.uncheck()
    assert s.inner_text("#valgt") == "1196 varer valgt" and s.is_enabled("#slet")
    s.select_option("#antalvalg", "5")
    assert s.is_disabled("#slet")  # flere valgt end tilladt
    s.click("#alle")
    assert s.inner_text("#valgt") == "5 varer valgt"
    s.click("#ingen")
    assert s.inner_text("#valgt") == "Ingen varer valgt" and s.is_disabled("#slet")
    # Alle varerne når frem til serveren, også når der er over 1000
    s.select_option("#antalvalg", "1000000")
    s.click("#alle")
    s.click("#slet")
    kald = []
    mp.setattr(w, "ryd_op", lambda levnr, navn, ids, antal, af: kald.append((len(ids), antal)) or 1)
    s.click("#ja")
    s.wait_for_url("**/koersel/1")
    assert kald == [(1197, 1197)]


def test_sletning_marker_alle(side):
    s, app, mp = side
    mp.setattr(app.state.varesletning, "loft", lambda: 1_000_000)
    s.goto("/butiksdata/oprydning/produkter")
    assert s.inner_text("#alle") == "Markér alle 25"
    s.click("#alle")
    s.locator("[name=vare]").nth(3).uncheck()
    s.click("#slet")
    assert "disse 24 varer" in s.inner_text("#sikker-tekst") and s.is_visible("#sikker-tid")
    s.click("#ja")
    s.wait_for_url("**/produkter/1")
    assert len(app.state.varesletning.job(1)["varer"]) == 24


def test_vareopslag(side):
    """Knappen på Produkter åbner opslaget hen over listen, og Opdatér nu henter tallene."""
    from src.butiksdata.webshop_robot import VARIANT_FELTER, Bevaegelser
    s, app, mp = side
    p, w = app.state.produkter, app.state.webshop_oprydning
    p.indlaes(Vareliste(date(2026, 12, 23), [ListeVare(4, 219, "19161", "viksa blazer", "ja", [
        ListeVariant(9000 + i, t, 1, 2, i % 2) for i, t in enumerate(("SAND/XS", "BLACK/XS", "SAND/S", "BLACK/S"))])]))
    tal = {"felter": {"Lagerbeløb (DKK)": "2035,00"}, "bevaegelser": {n: {q: ["39", "18467,48"] for q in (
        "Måned", "År til dato", "Varens levetid")} for n in ("Køb", "Salg")}, "varianter": [
            {"Farve": f, "Størrelse": st, **dict.fromkeys(VARIANT_FELTER, ""), "Levetid Køb": "" if st == "XXL" else "1"}
            for f in ("BLACK", "SAND") for st in ("XS", "S", "XXL")]}
    w.robot.slaa_op = lambda varer, modtag, fejl: [time.sleep(0.5), *(modtag(v, Bevaegelser(2, date(2025, 9, 11), date(2026, 11, 13), None, None, tal)) for v in varer)]
    s.goto("/butiksdata/produkter?soeg=viksa")
    s.click("[data-opslag]")
    s.wait_for_selector("#opslag form")
    assert "ikke hentet fra DDD endnu" in s.inner_text("#opslag") and not s.locator(".varelinje details[open]").count()
    s.click("#opslag form button")
    s.wait_for_selector("text=Senest opdateret fra DDD", timeout=9000)
    assert "2035,00 kr." in s.inner_text("#opslag") and "13-11-2026" in s.inner_text("#opslag")
    s.click("#opslag summary")
    kolonne = lambda n: s.locator(f"#opslag .varianter tr td:nth-child({n})").all_inner_texts()  # noqa: E731
    assert kolonne(2) == ["XS", "XS", "S", "S", "XXL", "XXL"] and s.locator("#opslag .uhandlet").count() == 2
    s.click("#opslag-luk")
    s.select_option("#sorter", "farve")
    s.wait_for_url("**sorter=farve**")
    s.click("[data-opslag]")
    s.wait_for_selector("#opslag .varianter", state="attached")
    s.click("#opslag summary")
    assert kolonne(1) == ["BLACK"] * 3 + ["SAND"] * 3


def test_vaelg_flere_leverandoerer(side):
    s, app, mp = side
    w, p = app.state.webshop_oprydning, app.state.produkter
    app.state.varemodtagelse.vm.gem_leverandoerer([(4, "Bubetti"), (7, "Alfred & Co"), (8, "Biederlack")])
    p.indlaes(Vareliste(date(2026, 12, 23), [ListeVare(n, 219, f"{i}", f"vare {i}", "ja", [ListeVariant(9000 + n * 10 + i, "SORT", 1, 2, 0)])
                                            for n in (7, 8) for i in range(3)]))
    s.goto("/butiksdata/oprydning/webshop")
    assert s.locator("[name=lev]:not([disabled])").count() == 0  # først én vare
    mp.setattr(w, "loft", lambda: 1_000_000)
    s.reload()
    s.fill("#find", "al")
    s.click("#alle")
    s.fill("#find", "")
    s.check("#lev8")
    assert s.inner_text("#slet") == "Ryd op hos 2 leverandører" and s.inner_text("#valgt") == "2 leverandører valgt med 6 varer"
    s.click("#slet")
    assert "Alfred & Co: 3 varer" in s.inner_text("#sikker") and "6 varer er ikke læst endnu" in s.inner_text("#sikker")
    kald = []
    mp.setattr(w, "ryd_op", lambda levnr, navn, ids, antal, af: kald.append((levnr, navn, len(ids), antal)) or 1)
    s.click("#ja")
    s.wait_for_url("**/koersel/1")
    assert kald == [(0, "2 leverandører: Alfred & Co, Biederlack", 6, 6)]
