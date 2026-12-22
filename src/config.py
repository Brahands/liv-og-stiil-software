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


def _sikr_secret_key(sti: Path) -> None:
    """Laver selv en lang hemmelig nøgle og gemmer den i .env, hvis der ikke er sat en."""
    if os.environ.get("SECRET_KEY", "skift-mig") not in ("", "skift-mig") or not sti.exists():
        return
    import secrets
    ny = secrets.token_urlsafe(48)
    linjer = sti.read_text(encoding="utf-8").splitlines()
    linjer = [l for l in linjer if not l.strip().startswith("SECRET_KEY=")] + [f"SECRET_KEY={ny}"]
    sti.write_text("\n".join(linjer) + "\n", encoding="utf-8")
    os.environ["SECRET_KEY"] = ny


STANDARD_KASSEBILAG = r"C:\Users\brian\OneDrive\Liv og Stiil\Bogføringsbilag Liv og Stiil\DdD\DdD Kasse bilag"


def _mappe(vaerdi: str | None, standard: str) -> Path | None:
    """En mappe fra .env. Uden værdi bruges standardstien på MSI'en, men kun hvis den findes."""
    if vaerdi:
        return Path(vaerdi)
    if not standard:
        return None
    return Path(standard) if os.name == "nt" and Path(standard).is_dir() else None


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
    ddd_hent_kl: str
    ddd_butik_id: str
    ddd_kassebilag: Path | None
    saclient_mappe: Path | None
    ddd_chrome_profil: Path
    advarsel_mail: str
    ddd_bruger: str
    ddd_kode: str
    ddd_url: str
    anthropic_noegle: str = ""
    faktura_postkasse: str = ""
    faktura_mappe: str = "Faktura"
    sumoshop_bruger: str = ""
    sumoshop_noegle: str = ""
    economic_app_token: str = ""
    economic_aftale_token: str = ""
    miljoe: str = "produktion"   # "test" eller "produktion" (MILJOE i .env)
    ddd_live_url: str = "https://se.dddbackoffice.com"  # robottens anden DDD-maskine, kun til dagens tal (livesalg.py)
    ddd_i_test: bool = False     # DDD_I_TEST=1: robotten må arbejde i DDD fra testmiljøet
    sumoshop_skriv_i_test: bool = False  # SUMOSHOP_SKRIV_I_TEST=1: testmiljøet må ændre tekster i SUMOshop

    @property
    def er_test(self) -> bool:
        return self.miljoe == "test"


def hent_indstillinger() -> Indstillinger:
    _laes_env_fil(ROD / ".env")
    _sikr_secret_key(ROD / ".env")
    e = os.environ.get
    miljoe = "test" if e("MILJOE", "produktion").strip().lower() == "test" else "produktion"
    # I test bruges standardmapperne på MSI'en aldrig af sig selv: testen må ikke skrive i Brians OneDrive-bilag
    # eller tage rapporter fra produktionens SaClient. De kan sættes med vilje i testens .env.
    def std(sti: str) -> str:
        return "" if miljoe == "test" else sti
    return Indstillinger(
        base_url=e("BASE_URL", "http://localhost:8870").rstrip("/"),
        port=int(e("PORT", "8870")),
        secret_key=e("SECRET_KEY", "udvikling-ikke-hemmelig"),
        data_dir=Path(e("DATA_DIR", str(ROD / "data"))),
        testtilstand=miljoe == "test" or e("TESTTILSTAND", "1") != "0",  # testmiljøet sender aldrig rigtigt
        gatewayapi_token=e("GATEWAYAPI_TOKEN", ""),
        gatewayapi_url=e("GATEWAYAPI_URL", "https://messaging.gatewayapi.eu/mobile/single"),
        sms_afsender=e("SMS_AFSENDER", "Liv & Stiil"),
        mail_fra=e("MAIL_FRA", "info@livogstiil.dk"),
        mail_svar_til=e("MAIL_SVAR_TIL", "anette@livogstiil.dk"),
        graph_tenant_id=e("GRAPH_TENANT_ID", ""),
        graph_client_id=e("GRAPH_CLIENT_ID", ""),
        graph_client_secret=e("GRAPH_CLIENT_SECRET", ""),
        slet_inaktive_efter_maaneder=int(e("SLET_INAKTIVE_EFTER_MAANEDER", "24")),
        ddd_hent_kl=e("DDD_HENT_KL", "06:15"),
        ddd_butik_id=e("DDD_BUTIK_ID", "125001"),
        ddd_kassebilag=_mappe(e("DDD_KASSEBILAG"), std(STANDARD_KASSEBILAG)),
        saclient_mappe=_mappe(e("SACLIENT_MAPPE"), std(r"C:\SaClient")),
        ddd_chrome_profil=Path(e("DDD_CHROME_PROFIL", str(Path(e("DATA_DIR", str(ROD / "data"))) / "ddd-chrome"))),
        advarsel_mail=e("ADVARSEL_MAIL", ""),
        ddd_bruger=e("DDD_BRUGER", ""),
        ddd_kode=e("DDD_KODE", ""),
        ddd_url=e("DDD_URL", "https://dddbackoffice.com"),
        anthropic_noegle=e("ANTHROPIC_API_KEY", ""),
        # Test henter aldrig fakturaer fra den rigtige postkasse (den ville flytte mailene til Behandlet for produktionen)
        faktura_postkasse=e("FAKTURA_POSTKASSE", "" if miljoe == "test" else e("MAIL_FRA", "info@livogstiil.dk")),
        faktura_mappe=e("FAKTURA_MAPPE", "Faktura"),
        sumoshop_bruger=e("SUMOSHOP_BRUGER", ""),
        sumoshop_noegle=e("SUMOSHOP_NOEGLE", ""),
        economic_app_token=e("ECONOMIC_APP_SECRET_TOKEN", ""),
        economic_aftale_token=e("ECONOMIC_AGREEMENT_GRANT_TOKEN", ""),
        miljoe=miljoe,
        ddd_live_url=e("DDD_LIVE_URL", "https://se.dddbackoffice.com"),
        ddd_i_test=e("DDD_I_TEST", "0") == "1",
        sumoshop_skriv_i_test=e("SUMOSHOP_SKRIV_I_TEST", "0") == "1",
    )
