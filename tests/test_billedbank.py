import io
import os
import zipfile
from datetime import date

import pytest

from src.butiksdata.billedbank import Billedbank
from src.butiksdata.egne_billeder import BilledFejl, EgneBilleder
from src.butiksdata.produkter import Produkter
from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
from tests.test_egne_billeder import billede
from tests.test_oprydning_valg import side  # noqa: F401
from tests.test_webshop_oprydning import CHROMIUM

NAVNE = {67: "B.Young", 70: "Kaffe", 9: "Södahl"}
ID = "a" * 32


def liste():
    def vare(lev, nr, navn, *v):
        return ListeVare(lev, 2, nr, navn, "ja", [ListeVariant(e, t, 1, 2, a) for e, t, a in v])
    return Vareliste(date(2026, 12, 23), [
        vare(67, "20808332", "pandina capri", (1, "BURNT RUSSET/S", 2), (2, "OLIVINE/S", 0), (3, "BLACK/S", 1)),
        vare(67, "20806528-26", "pamila", (4, "FIG/S", 1)),
        vare(70, "10511212", "niel", (5, "BLACK/S", 1)),
        vare(70, "10511213", "udsolgt", (6, "BLACK/S", 0)),
        vare(9, "20808332", "dug", (7, "FIG", 1))])


def pakke(*navne, **filer):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for i, n in enumerate(navne):
            z.writestr(n, billede(str_=(1200, 1800), farve=(i * 40 % 255, 60, 90)))
        for n, d in filer.items():
            z.writestr(n.replace("__", "."), d)
    return b.getvalue()


@pytest.fixture
def b(tmp_path):
    p = Produkter(tmp_path)
    p.indlaes(liste())
    return Billedbank(tmp_path, EgneBilleder(tmp_path, p))


def ind(b, data):
    for i in range(0, len(data), 5000):
        b.modtag(ID, i, data[i:i + 5000])
    return b.indlaes(ID, NAVNE)


def test_mangler_og_link(b):
    m = b.mangler(NAVNE)
    assert [(x["varenr"], x["farver"]) for x in m] == [("20806528-26", ["FIG"]), ("20808332", ["BURNT RUSSET", "BLACK"]), ("10511212", ["BLACK"])]
    assert [x["adresse"] for x in b.links(m)] == [
        "https://assets.dkcompany.com/?styleCodes=20806528&styleCodes=20808332&styleCodes=10511212&type=PACK&perspective=FRONT"]
    assert b.adresse(["1"], "2") == "https://assets.dkcompany.com/?styleCodes=1-2"


def test_zip_til_farver_og_husker_koden(b):
    r = ind(b, pakke("20808332_191530_100.jpg", "20808332_80001_100.jpg", "20808332_80001_200.jpg", "x/10511212_80001_100.JPG",
                     "10511212_7_100.jpg", "99999999_1_100.jpg", "../../20806528_5_100.jpg", "liste.txt", **{"10511212_8_100__jpg": b"nej"}))
    assert r == {"billeder": 6, "varer": 3, "ukendte": 1, "fejl": 1}
    assert not list(b.mappe.glob("*.del")) and not list(b.mappe.parent.parent.glob("*.jpg"))
    pid = {m["varenr"]: m["id"] for m in b.mangler(NAVNE)}
    assert b.links(b.mangler(NAVNE)) == []  # alle venter på et valg
    assert all(not v["foreslaaet"] for f in b.forslag(b.mangler(NAVNE)) for v in f["valg"])
    p = pid["20808332"]
    # Kun farver og koder, der findes, bliver gemt. Begge vinkler følger med
    assert b.gem_valg([(p, "BLACK", "80001"), (p, "GUL", "80001"), (p, "BURNT RUSSET", "9"), (99, "BLACK", "80001")], NAVNE) == 1
    v = b.produkter.hent(p)
    assert len(v["egne"]) == 2 and all(e["edb"] == {3} for e in v["egne"])
    f = {x["varenr"]: x["valg"] for x in b.forslag(b.mangler(NAVNE))}
    assert f["10511212"] == [{"farve": "BLACK", "foreslaaet": "80001"}]
    assert f["20808332"] == [{"farve": "BURNT RUSSET", "foreslaaet": ""}]
    assert b.gem_valg([(p, "BURNT RUSSET", "191530")], NAVNE) == 1
    assert not (b.mappe / str(p)).exists() and b.vis_fil(p, "191530") is None
    b.ryd(pid["10511212"])
    assert [x["varenr"] for x in b.forslag(b.mangler(NAVNE))] == ["20806528-26"]


def test_afviser_daarlige_filer(b, monkeypatch):
    for data in (b"ikke en zip", pakke("20808332_1_100.jpg")[:-40]):
        with pytest.raises(BilledFejl):
            ind(b, data)
        assert not list(b.mappe.glob("*.del"))
    for fil_id, start in (("../../x", 0), ("A" * 32, 0), (ID, 5)):
        with pytest.raises(BilledFejl):
            b.modtag(fil_id, start, b"x")
    with pytest.raises(BilledFejl):
        b.indlaes("../x", NAVNE)
    monkeypatch.setattr("src.butiksdata.billedbank.MAKS_ZIP", 10)
    with pytest.raises(BilledFejl):
        b.modtag(ID, 0, b"x" * 11)


@pytest.mark.skipif(not CHROMIUM, reason="kræver Chromium")
def test_i_browseren(side, tmp_path):  # noqa: F811
    s, app, _ = side
    app.state.varemodtagelse.vm.gem_leverandoerer(list(NAVNE.items()))
    app.state.produkter.indlaes(liste())
    zf = tmp_path / "billedbank.zip"
    zf.write_bytes(pakke("20808332_191530_100.jpg", "20808332_80001_100.jpg", "10511212_80001_100.jpg", "10511212_7_100.jpg",
                         fyld__bin=os.urandom(9 * 1024 * 1024)))  # over et stykke
    s.goto("/butiksdata/produkter")
    s.get_by_text("Hent billeder fra DK Company").click()
    assert "3 varer på lager mangler" in s.inner_text("main")
    s.set_input_files("#zipfil", str(zf))
    s.locator(".farvevalg").nth(2).wait_for()
    assert "4 billeder til 2 varer" in s.inner_text("main") and s.is_disabled("#gemvalg")
    s.locator(".farvevalg").nth(0).locator("img").nth(0).click()
    s.locator(".farvevalg").nth(1).locator("img").nth(1).click()
    assert s.inner_text("#antalvalgt") == "2 farver valgt"
    if skaerm := os.environ.get("SKAERM"):
        s.set_viewport_size({"width": 1200, "height": 900})
        s.screenshot(path=skaerm, full_page=True)
    s.click("#gemvalg")
    s.get_by_text("2 farver har fået billede").wait_for()
    assert s.locator(".farvevalg").count() == 1 and s.locator(".farvevalg input:checked").get_attribute("value") == "80001"
    s.get_by_text("Fjern forslagene til varen").click()
    s.get_by_text("De ventende billeder til varen er fjernet").wait_for()
    assert "2 varer på lager mangler" in s.inner_text("main")
