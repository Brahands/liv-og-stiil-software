"""Indstillinger læses fra miljøvariabler eller en .env-fil i projektmappen."""
import os
from dataclasses import dataclass
from pathlib import Path

ROD = Path(__file__).resolve().parent.parent


def _laes_env_fil(sti: Path) -> None:
    if not sti.exists():
        return
    for linje in sti.read_text(encoding="utf-8").splitlines():
        linje = linje.strip()
        if not linje or linje.startswith("#") or "=" not in linje:
            continue
        noegle, vaerdi = linje.split("=", 1)
        os.environ.setdefault(noegle.strip(), vaerdi.strip())


@dataclass
class Indstillinger:
    base_url: str
    port: int
    secret_key: str
    data_dir: Path
    testtilstand: bool
    gatewayapi_token: str
    gatewayapi_url: str
    sms_afsender: str
    mail_fra: str
    mail_svar_til: str
    graph_tenant_id: str
    graph_client_id: str
    graph_client_secret: str
    slet_inaktive_efter_maaneder: int


def hent_indstillinger() -> Indstillinger:
    _laes_env_fil(ROD / ".env")
    e = os.environ.get
    return Indstillinger(
        base_url=e("BASE_URL", "http://localhost:8870").rstrip("/"),
        port=int(e("PORT", "8870")),
        secret_key=e("SECRET_KEY", "udvikling-ikke-hemmelig"),
        data_dir=Path(e("DATA_DIR", str(ROD / "data"))),
        testtilstand=e("TESTTILSTAND", "1") != "0",
        gatewayapi_token=e("GATEWAYAPI_TOKEN", ""),
        gatewayapi_url=e("GATEWAYAPI_URL", "https://messaging.gatewayapi.eu/mobile/single"),
        sms_afsender=e("SMS_AFSENDER", "Liv & Stiil"),
        mail_fra=e("MAIL_FRA", "info@livogstiil.dk"),
        mail_svar_til=e("MAIL_SVAR_TIL", "anette@livogstiil.dk"),
        graph_tenant_id=e("GRAPH_TENANT_ID", ""),
        graph_client_id=e("GRAPH_CLIENT_ID", ""),
        graph_client_secret=e("GRAPH_CLIENT_SECRET", ""),
        slet_inaktive_efter_maaneder=int(e("SLET_INAKTIVE_EFTER_MAANEDER", "24")),
    )
