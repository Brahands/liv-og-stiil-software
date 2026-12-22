"""Udgiv.bat: produktionen får præcis testens version, data sikkerhedskopieres, og fortryd virker."""
import json
import sqlite3
import subprocess

import pytest

from scripts import udgiv


def _git(mappe, *a):
    subprocess.run(["git", "-C", str(mappe), *a], check=True, capture_output=True)


@pytest.fixture
def miljoer(tmp_path, monkeypatch):
    origin, prod, test = tmp_path / "origin.git", tmp_path / "prod", tmp_path / "test"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    _git(tmp_path, "clone", "-q", str(origin), str(prod))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        _git(prod, "config", k, v)
    (prod / "a.txt").write_text("v1")
    _git(prod, "add", "."); _git(prod, "commit", "-qm", "v1"); _git(prod, "push", "-q", "origin", "HEAD:main")
    _git(tmp_path, "clone", "-q", str(origin), str(test))
    (prod / ".env").write_text("PORT=8870\n")
    (test / ".env").write_text("MILJOE=test\nPORT=8871\n")
    (prod / "data").mkdir()
    with sqlite3.connect(prod / "data" / "loyalitet.db") as c:
        c.execute("CREATE TABLE t (x)"); c.execute("INSERT INTO t VALUES (1)")
    genstart = []
    monkeypatch.setattr(udgiv, "stop", lambda m, p: genstart.append(("stop", p)))
    monkeypatch.setattr(udgiv, "start", lambda m, p: genstart.append(("start", p)))
    monkeypatch.setattr("builtins.input", lambda *_: "j")
    return origin, prod, test, genstart


def test_ny_kode_naar_test_men_ikke_produktion_foer_udgiv(tmp_path, miljoer, monkeypatch):
    origin, prod, test, genstart = miljoer
    ny = tmp_path / "ny"
    _git(tmp_path, "clone", "-q", str(origin), str(ny))
    _git(ny, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "v2")
    _git(ny, "push", "-q", "origin", "HEAD:main")

    udgiv.opdater_test(test)
    assert udgiv.version(test)[0] != udgiv.version(prod)[0]
    assert genstart == [("stop", 8871), ("start", 8871)]

    udgiv.udgiv(prod, test)
    assert udgiv.version(prod)[0] == udgiv.version(test)[0]
    kopi = next((prod / "data" / "udgivelser").glob("*/udgivelse.json"))
    assert json.loads(kopi.read_text())["databaser"] == ["loyalitet.db"]
    assert (kopi.parent / "loyalitet.db").exists()

    # Data ændres efter udgivelsen; fortryd sætter koden tilbage men beholder data (svar: nej til data, ja til fortryd)
    with sqlite3.connect(prod / "data" / "loyalitet.db") as c:
        c.execute("INSERT INTO t VALUES (2)")
    svar = iter(["n", "j"])
    monkeypatch.setattr(udgiv, "ja", lambda _t: next(svar) == "j")
    udgiv.fortryd(prod)
    assert udgiv.git(prod, "log", "-1", "--format=%s") == "v1"
    with sqlite3.connect(prod / "data" / "loyalitet.db") as c:
        assert c.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 2


def test_udgiv_naegter_i_testmappen(miljoer):
    _, _, test, _ = miljoer
    with pytest.raises(SystemExit, match="testmiljøet"):
        udgiv.udgiv(test, test)


def test_produktion_uden_git_bliver_klon_ved_foerste_udgivelse(tmp_path, miljoer):
    origin, prod, test, _ = miljoer
    import shutil
    shutil.rmtree(prod / ".git")
    (prod / "a.txt").write_text("kopieret i hånden")
    udgiv.udgiv(prod, test)  # samme commit som test: intet skiftes, men mappen er nu en klon
    assert (prod / ".git").exists() and (prod / "a.txt").read_text() == "kopieret i hånden"
    assert (prod / "data" / "loyalitet.db").exists() and (prod / ".env").exists()


def test_start_venter_paa_autostart_loekken(tmp_path, monkeypatch):
    """Løkken skriver autostart.aktiv, når den genstarter appen: så startes der ikke en app nummer to."""
    import importlib
    u = importlib.reload(udgiv)  # de rigtige start/stop, ikke fixturens
    (tmp_path / "data").mkdir()
    runder = {"n": 0}

    def sov(_s):
        runder["n"] += 1
        if runder["n"] == 3:
            (tmp_path / "data" / "autostart.aktiv").write_text("nu")

    monkeypatch.setattr(u.time, "sleep", sov)
    monkeypatch.setattr(u, "port_svarer", lambda p: runder["n"] >= 6)
    monkeypatch.setattr(u.subprocess, "Popen", lambda *a, **k: pytest.fail("må ikke starte en app mere"))
    u.start(tmp_path, 8870)
