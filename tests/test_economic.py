import re

import httpx
import pytest
from fastapi.testclient import TestClient

from src.config import hent_indstillinger
from src.integrationer.economic import API, Economic, EconomicFejl


def klient(svar):
    sete = []

    def handler(req: httpx.Request):
        sete.append(req)
        return svar(req)
    return httpx.Client(transport=httpx.MockTransport(handler)), sete


def test_nøgler_i_headere_og_aftale():
    k, sete = klient(lambda r: httpx.Response(200, json={"company": {"name": "Liv & Stil ApS"}, "agreementNumber": 123}))
    e = Economic("app", "aftale", k)
    assert e.om_aftalen() == {"firma": "Liv & Stil ApS", "aftalenummer": 123, "app": ""}
    r = sete[0]
    assert r.headers["X-AppSecretToken"] == "app" and r.headers["X-AgreementGrantToken"] == "aftale"
    assert "app" not in str(r.url) and r.method == "GET"


def test_sider_foelges():
    def svar(r):
        if "skippages=1" in str(r.url):
            return httpx.Response(200, json={"collection": [{"accountNumber": 2}], "pagination": {}})
        return httpx.Response(200, json={"collection": [{"accountNumber": 1}],
                                         "pagination": {"nextPage": f"{API}/accounts?skippages=1&pagesize=1000"}})
    k, _ = klient(svar)
    assert [x["nummer"] for x in Economic("a", "b", k).konti()] == [1, 2]


def test_fejl_uden_nøgler_og_afvist():
    with pytest.raises(EconomicFejl, match="mangler"):
        Economic("", "", httpx.Client()).om_aftalen()
    k, _ = klient(lambda r: httpx.Response(401))
    with pytest.raises(EconomicFejl, match="afviste") as fejl:
        Economic("hemmelig-app", "hemmelig-aftale", k).om_aftalen()
    assert "hemmelig" not in str(fejl.value)
    k, _ = klient(lambda r: httpx.Response(200, json={"collection": [], "pagination": {"nextPage": "https://andet.dk/x"}}))
    with pytest.raises(EconomicFejl, match="anden adresse"):
        Economic("a", "b", k).konti()


def test_side_uden_nøgler(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    monkeypatch.setenv("ECONOMIC_APP_SECRET_TOKEN", "")
    monkeypatch.setenv("ECONOMIC_AGREEMENT_GRANT_TOKEN", "")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    with TestClient(app) as c:
        r = c.get("/finans/economic")
        csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
        r = c.post("/login", data={"csrf": csrf, "brugernavn": "brian", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/finans/economic"})
        assert "Nøglerne mangler" in r.text


def falsk_economic(req: httpx.Request):
    sti = req.url.path
    if sti == "/journals":
        return httpx.Response(200, json={"collection": [{"journalNumber": 13, "name": "Corpay - Fakturaer (300.000 - 399.999)"}]})
    if sti == "/journals/13/entries":
        v = lambda n: {"voucherNumber": n, "self": f"{API}/journals/13/vouchers/2026-{n}"}  # noqa: E731
        return httpx.Response(200, json={"collection": [
            {"entryType": "supplierInvoice", "date": "2026-12-18", "amount": -8800.0, "text": "Woden ", "voucher": v(300034),
             "supplier": {"supplierNumber": 14}, "contraAccount": {"accountNumber": 9900}, "supplierInvoiceNumber": "362207",
             "dueDate": "2027-01-17", "currency": {"code": "DKK"}},
            {"entryType": "supplierInvoice", "date": "2026-12-21", "amount": 1618.44, "text": "DK Company", "voucher": v(300039),
             "supplier": {"supplierNumber": 1}, "contraAccount": {"accountNumber": 1310}, "contraVatAccount": {"vatCode": "I25"},
             "supplierInvoiceNumber": "9477100", "currency": "DKK"}]})
    if sti == "/suppliers":
        return httpx.Response(200, json={"collection": [{"supplierNumber": 14, "name": "Woden A/S"}, {"supplierNumber": 1, "name": "DK COMPANY"}]})
    if sti == "/accounts":
        return httpx.Response(200, json={"collection": [{"accountNumber": 9900, "name": "Analyse/fejlkonto"},
                                                        {"accountNumber": 1310, "name": "Varekøb m/moms"}]})
    if sti == "/journals/13/vouchers/2026-300034/attachment/file":
        assert req.method == "GET"
        if req.headers.get("Accept") == "application/pdf":  # som det rigtige e-conomic
            return httpx.Response(406)
        return httpx.Response(200, content=b"%PDF-1.4 woden")
    if sti == "/journals/13/vouchers/2026-300039/attachment/file":
        return httpx.Response(404)
    return httpx.Response(500)


def test_kladde_og_bilag():
    k, _ = klient(falsk_economic)
    e = Economic("a", "b", k)
    assert e.kladder() == [{"nummer": 13, "navn": "Corpay - Fakturaer (300.000 - 399.999)"}]
    l = e.kladde_linjer(13)
    assert [x["bilag"] for x in l] == [300034, 300039] and l[1]["moms"] == "I25" and l[0]["modkonto"] == 9900
    assert e.bilag_pdf(l[0]["bilag_link"]).startswith(b"%PDF")
    with pytest.raises(EconomicFejl):
        e.bilag_pdf("https://andet.dk/journals/13/vouchers/1")


def test_kladde_side_og_pdf(tmp_path, monkeypatch):
    import io
    import zipfile
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    monkeypatch.setenv("ECONOMIC_APP_SECRET_TOKEN", "a")
    monkeypatch.setenv("ECONOMIC_AGREEMENT_GRANT_TOKEN", "b")
    from src.app import lav_app
    from src.finans import web as finans_web
    monkeypatch.setattr(finans_web, "economic", lambda request: Economic("a", "b", httpx.Client(transport=httpx.MockTransport(falsk_economic))))
    app = lav_app(hent_indstillinger())
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    with TestClient(app) as c:
        r = c.get("/finans/economic")
        csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
        r = c.post("/login", data={"csrf": csrf, "brugernavn": "brian", "kodeord": "hemmeligt-kodeord", "videre": "/finans/economic"})
        assert "Corpay - Fakturaer" in r.text and "/finans/economic/kladde/13" in r.text
        r = c.get("/finans/economic/kladde/13")
        assert "Woden A/S" in r.text and "Analyse/fejlkonto" in r.text and "1 linje står på en fejlkonto" in r.text
        assert "Netto 7.181,56 kr" in r.text
        r = c.get("/finans/economic/kladde/13/bilag/300034.pdf")
        assert r.content.startswith(b"%PDF") and "inline" in r.headers["content-disposition"]
        assert "attachment" in c.get("/finans/economic/kladde/13/bilag/300034.pdf?hent=1").headers["content-disposition"]
        assert c.get("/finans/economic/kladde/13/bilag/300039.pdf").status_code == 404
        assert c.get("/finans/economic/kladde/13/bilag/999.pdf").status_code == 404
        z = zipfile.ZipFile(io.BytesIO(c.get("/finans/economic/kladde/13/bilag.zip").content))
        assert sorted(z.namelist()) == ["300034 Woden.pdf", "bilag uden PDF.txt"]
