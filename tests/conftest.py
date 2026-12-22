"""Testene må aldrig bruge maskinens egne indstillinger. På MSI'en ville de ellers læse .env med de rigtige nøgler og
bruge standardmapperne (Brians kassebilag i OneDrive og C:\\SaClient)."""
import pytest

from src import config


@pytest.fixture(autouse=True)
def uden_maskinens_indstillinger(monkeypatch):
    monkeypatch.setattr(config, "ROD", config.ROD / "findes-ikke")  # ingen .env
    monkeypatch.setattr(config, "_mappe", lambda vaerdi, standard: config.Path(vaerdi) if vaerdi else None)


@pytest.fixture(autouse=True)
def ingen_leverandoersider(monkeypatch):
    """Et nyt billedsted bliver ellers læst på nettet med det samme."""
    from src.butiksdata.leverandoerbilleder import Leverandoerbilleder
    monkeypatch.setattr(Leverandoerbilleder, "_laes", lambda self, vaert, side: None)
