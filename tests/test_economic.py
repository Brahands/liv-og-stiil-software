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
