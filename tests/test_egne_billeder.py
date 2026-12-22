import io
import re
from datetime import date

import pytest
from PIL import Image

from src.butiksdata.egne_billeder import BilledFejl, EgneBilleder
from src.butiksdata.produkter import Produkter, farver
from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
from tests.test_oprydning_valg import side  # noqa: F401
from tests.test_webshop_oprydning import CHROMIUM


def billede(art="JPEG", str_=(1200, 1600), farve="navy", mode="RGB", **k):
    b = io.BytesIO()
    Image.new(mode, str_, farve).save(b, art, **k)
    return b.getvalue()


def liste(dag=1, ekstra=()):
    return Vareliste(date(2026, 12, dag), [
        ListeVare(1, 2, "17003", "viada bluse", "ja", [ListeVariant(e, t, 1, 2, a) for e, t, a in (
            (1, "SORT/S", 0), (2, "SORT/M", 0), (3, "HVID/S", 2), *ekstra)]),
        ListeVare(1, 2, "20", "taske", "ja", [ListeVariant(9, "BRUN", 1, 2, 1)])])


@pytest.fixture
def e(tmp_path):
    p = Produkter(tmp_path)
    p.indlaes(liste())
    return EgneBilleder(tmp_path, p)


def pid(e, varenr="17003"):
    return next(v["id"] for v in e.produkter.liste() if v["varenr"] == varenr)


def test_original_gemmes_uaendret_pr_farve(e):
    data, i = billede(), pid(e)
    a = e.gem(i, "SORT", data)
    assert e.original(a).read_bytes() == data and e.original(a).name == f"1-17003-sort-{a}.jpg"
    assert Image.open(e.vis_fil(a)).size == (750, 1000)
    b = e.gem(i, "HVID", billede("PNG", (300, 300)))
    assert e.original(b).suffix == ".png"
    p = e.produkter.hent(i)
    assert p["billeder"] == [f"e{b}", f"e{a}"]  # farven på lager først
    f = {x["farve"]: x for x in e.pr_farve(p)}
    assert [x["id"] for x in f["SORT"]["egne"]] == [a] and not f["SORT"]["egne"][0]["lille"]
    assert f["HVID"]["egne"][0]["lille"]
    # Billedet følger farven, når varelisten læses igen, også til en ny størrelse
    e.produkter.indlaes(liste(2, [(4, "SORT/L", 1)]))
    f = {x["farve"]: x for x in e.pr_farve(e.produkter.hent(i))}
    assert [x["id"] for x in f["SORT"]["egne"]] == [a] and len(farver(e.produkter.hent(i))["SORT"]) == 3


@pytest.mark.parametrize("art", ["WEBP", "GIF", "TIFF", "HEIF"])
def test_andre_formater_bliver_png_i_fuld_oploesning(e, art):
    b = e.gem(pid(e), "SORT", billede(art, (1300, 900)))
    im = Image.open(e.original(b))
    assert im.format == "PNG" and im.size == (1300, 900)


def test_mobilbillede_vender_rigtigt(e):
    exif = Image.Exif()
    exif[0x0112] = 6
    data = billede(str_=(1600, 1200), exif=exif)
    b = e.gem(pid(e), "SORT", data)
    assert Image.open(e.vis_fil(b)).size == (750, 1000) and e.original(b).read_bytes() == data
    assert e.produkter.hent(pid(e))["egne"][0]["hoejde"] == 1600
    assert not Image.open(e.vis_fil(b)).getexif()
    # Gennemsigtigt billede vises på hvidt
    g = e.gem(pid(e), "SORT", billede("PNG", farve=(0, 0, 0, 0), mode="RGBA"))
    assert Image.open(e.vis_fil(g)).getpixel((5, 5)) == (255, 255, 255)


def test_afviser_andet_end_billeder(e, monkeypatch):
    for data in (b"", b"<svg onload=alert(1)>", b"%PDF-1.4", billede()[:900]):
        with pytest.raises(BilledFejl):
            e.gem(pid(e), "SORT", data)
    with pytest.raises(BilledFejl):
        e.gem(pid(e), "GUL", billede())
    monkeypatch.setattr("src.butiksdata.egne_billeder.MAKS_BYTES", 10)
    with pytest.raises(BilledFejl):
        e.gem(pid(e), "SORT", billede())
    assert e.produkter.hent(pid(e))["egne"] == []


def test_hovedbillede_fjern_fortryd_og_filter(e):
    i = pid(e)
    assert len(e.produkter.liste(billede="mangler")) == 2
    a, b = e.gem(i, "SORT", billede()), e.gem(i, "SORT", billede())
    assert [v["varenr"] for v in e.produkter.liste(billede="mangler")] == ["20"]
    assert e.produkter.foerste_billeder() == {i: f"e{a}"}
    e.hovedbillede(i, b)
    assert e.produkter.hent(i)["billeder"] == [f"e{b}", f"e{a}"]
    e.fjern(i, b)
    assert e.produkter.hent(i)["billeder"] == [f"e{a}"] and e.original(b).is_file()
    e.fjern(i, b, fortryd=True)
    assert e.produkter.hent(i)["billeder"] == [f"e{b}", f"e{a}"]
    with pytest.raises(BilledFejl):  # et billede kan kun rettes fra sin egen vare
        e.fjern(pid(e, "20"), a)


def test_leverandoerens_billedside(e):
    p = e.produkter.hent(pid(e))
    assert e.soeg_adresse(p, "SORT", "Bubetti") == "https://www.google.com/search?udm=2&q=Bubetti+17003+viada+bluse+SORT"
    e.gem_billedsider({1: "https://billeder.dk/{farve}?q={varenr}&n={navn}"})
    p["varenr"] = "20806528-26"
    assert e.soeg_adresse(p, "OFF/HVID&Å", "x") == "https://billeder.dk/OFF%2FHVID%26%C3%85?q=20806528&n=viada%20bluse"
    for a in ("javascript:alert(1)", "billeder.dk", "https://", "https://{navn}.dk/", "https://[x.dk"):
        with pytest.raises(BilledFejl):
            e.gem_billedsider({1: a})
    assert e.billedsider({})[1].startswith("https://billeder.dk")
    e.gem_billedsider({1: ""})
    assert e.billedsider({1: "Bubetti"}) == {}
    assert e.soeg_adresse(p, "SORT", "b.young") == "https://assets.dkcompany.com/?styleCodes=20806528"


SLIP = """([el, b64, navn]) => { const d = new DataTransfer();
  d.items.add(new File([Uint8Array.from(atob(b64), c => c.charCodeAt(0))], navn, {type: 'image/png'}));
  const n = el.matches('.indsaet') ? new ClipboardEvent('paste', {clipboardData: d, bubbles: true, cancelable: true})
                                   : new DragEvent('drop', {dataTransfer: d, bubbles: true, cancelable: true});
  el.dispatchEvent(n); }"""


@pytest.mark.skipif(not CHROMIUM, reason="kræver Chromium")
def test_i_browseren(side, tmp_path):  # noqa: F811
    import base64
    s, app, _ = side
    app.state.produkter.indlaes(Vareliste(date(2026, 12, 23), liste().varer))
    b64 = base64.b64encode(billede("PNG")).decode()
    s.goto("/butiksdata/produkter?soeg=17003&billede=mangler")
    s.click(".varelinje summary")
    s.locator(".farvefelt").nth(1).wait_for()
    assert s.locator(".farvefelt").evaluate_all("x => x.map(y => y.dataset.farve)") == ["HVID", "SORT"]
    s.locator(".billedfelt").first.evaluate(f"(el, a) => ({SLIP})([el, ...a])", [b64, "a.png"])
    s.locator("figure img").wait_for()
    assert s.locator(".farvefelt").first.locator("figure").count() == 1
    assert "/billede/e" in s.locator("summary > img").get_attribute("src")
    s.locator(".indsaet").first.evaluate(f"(el, a) => ({SLIP})([el, ...a])", [b64, "b.png"])
    s.locator("figure").nth(1).wait_for()
    stier = []
    for n, d in (("c.webp", billede("WEBP", (400, 500))), ("d.jpg", b"ikke et billede"), ("e.jpg", billede())):
        (tmp_path / n).write_bytes(d)
        stier.append(str(tmp_path / n))
    with s.expect_file_chooser() as fc:
        s.locator(".billedfelt").nth(1).click(position={"x": 20, "y": 20})
    fc.value.set_files(stier)
    s.wait_for_function("document.querySelectorAll('.farvefelt')[1].querySelectorAll('figure').length == 2 && !document.querySelector('.arbejder')")
    assert "d.jpg blev ikke gemt" in s.inner_text("[role=alert]") and s.locator(".billedadvarsel").count() == 1
    if skaerm := __import__("os").environ.get("SKAERM"):
        s.set_viewport_size({"width": 1200, "height": 1300})
        s.locator(".varelinje").screenshot(path=skaerm)
    assert s.get_by_text("Søg billede på Google").count() == 2
    s.locator(".farvefelt").nth(1).get_by_text("Gør til hovedbillede").click()
    s.wait_for_function("!document.querySelector('[role=alert]')")
    s.get_by_text("Fjern", exact=True).first.click()
    s.get_by_text("Fortryd").click()
    s.wait_for_function("document.querySelectorAll('figure').length == 4")
    s.goto(f"/butiksdata/produkter/{pid(app.state.egne_billeder)}")
    s.locator("figure").nth(3).wait_for()
    varen = s.url
    s.goto("/butiksdata/produkter/billedsider")
    s.fill("#adr_1", "https://billeder.dk/?q={varenr}")
    if skaerm:
        s.screenshot(path=skaerm.replace(".png", "-sider.png"))
    s.get_by_role("button", name="Gem").click()
    s.get_by_text("Billedsiderne er gemt").wait_for()
    s.goto(varen)
    assert s.get_by_text("Find billede hos").first.get_attribute("href") == "https://billeder.dk/?q=17003"
    src = s.locator("figure a").first.get_attribute("href")
    r = s.request.get(src)
    assert r.ok and "attachment" in r.headers["content-disposition"] and re.search(r"17003", r.headers["content-disposition"])
    assert s.request.post(s.url + "/billeder", multipart={"farve": "SORT"}).status == 400  # uden csrf
