"""Testmiljø og produktion kører side om side på MSI'en. Testen må aldrig ramme rigtige kunder eller DDD."""
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.butiksdata.robot import DddRobot, RobotFejl
from src.butiksdata.tjeneste import DddHentning
from src.config import hent_indstillinger


@pytest.fixture
def test_ind(tmp_path, monkeypatch):
    for n in ("TESTTILSTAND", "DDD_KASSEBILAG", "SACLIENT_MAPPE", "DDD_I_TEST", "FAKTURA_POSTKASSE"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BASE_URL", "http://test")
    monkeypatch.setenv("MILJOE", "test")
    monkeypatch.setenv("TESTTILSTAND", "0")  # selv hvis nogen glemmer det, sender testen ikke rigtigt
    return hent_indstillinger()


def test_testmiljoe_sender_aldrig_og_bruger_ikke_produktionens_mapper(test_ind):
    assert test_ind.er_test and test_ind.testtilstand
    assert test_ind.ddd_kassebilag is None and test_ind.saclient_mappe is None
    assert test_ind.faktura_postkasse == ""  # fakturamails i info@ er produktionens


def test_produktion_er_standard(tmp_path, monkeypatch):
    monkeypatch.delenv("MILJOE", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert not hent_indstillinger().er_test


def test_robot_arbejder_ikke_i_ddd_fra_test(test_ind):
    h = DddHentning(test_ind)
    assert not h.robot.tilladt
    with pytest.raises(RobotFejl, match="testmiljøet"):
        h.robot._browser(None)
    # Den automatiske morgenkørsel springes over, også hvis robotten står til
    h.saet_robot(True)
    h.bestil_artikel = lambda *a: pytest.fail("robotten må ikke køre af sig selv i test")
    h.hent = lambda *a, **k: pytest.fail("robotten må ikke køre af sig selv i test")
    h.tik(datetime(2026, 12, 21, 7, 0))


def test_robot_i_test_kun_med_vilje(test_ind, monkeypatch):
    monkeypatch.setenv("DDD_I_TEST", "1")
    assert DddHentning(hent_indstillinger()).robot.tilladt
    assert DddRobot(Path("x")).tilladt  # robotten er tilladt som standard (produktion, ddd_opsaet.bat)


def test_testbaand_og_wallet_maerkes(test_ind):
    from src.app import lav_app
    app = lav_app(test_ind)
    with TestClient(app) as c:
        assert "TESTMILJØ" in c.get("/login").text
        assert "TESTMILJØ" in c.get("/k/tilmeld").text
    assert app.state.wallet._google_klasse_id().endswith("_test")
