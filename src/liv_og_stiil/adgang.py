"""Adgang pr. punkt.

Hvert område er delt op i punkter (fx "Varemodtagelse" eller "Slet kunde"). En bruger er enten
administrator og må alt, eller har en profil (en gemt samling af punkter) plus eventuelle punkter,
der er lagt til eller taget fra netop den bruger.

Punkter med kun_admin=True kan ikke gives til andre end administratorer: opsætning, oprydning og
brugeradministration.

Hvilket punkt en side hører til, afgøres af dens adresse: reglerne i REGLER prøves oppefra, og den
første, der passer, bestemmer punktet. Et områdes forside (fx /butiksdata) må alle, der har mindst ét
punkt i området, åbne. En beskyttet adresse, som ingen regel dækker, kræver administrator.
"""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Punkt:
    noegle: str
    omraade: str
    navn: str
    kun_admin: bool = False
    tekst: str = ""


PUNKTER = [
    Punkt("dashboard.alt", "dashboard", "Dashboard", tekst="Dagens omsætning og avance."),
    Punkt("butiksdata.salg", "butiksdata", "Daglige salgstal", tekst="Omsætning og bruttoavance dag for dag."),
    Punkt("butiksdata.rapporter", "butiksdata", "Hent rapporter fra DDD", tekst="Robotten og upload af PDF'er fra DDD."),
    Punkt("butiksdata.varemodtagelse", "butiksdata", "Varemodtagelse", tekst="Opret og modtag varer, fakturaindbakke."),
    Punkt("butiksdata.produkter", "butiksdata", "Produkter og produktbilleder"),
    Punkt("butiksdata.oprydning", "butiksdata", "Oprydning i DDD", kun_admin=True),
    Punkt("butiksdata.opsaetning", "butiksdata", "Robot og indbakke-opsætning", kun_admin=True),
    Punkt("rapporter.leverandoer", "butiksdata", "Leverandørrapport"),
    Punkt("rapporter.varegruppe", "butiksdata", "Varegrupperapport"),
    Punkt("rapporter.lev_vgr", "butiksdata", "Leverandør-varegrupperapport"),
    Punkt("rapporter.opfyldning", "butiksdata", "Opfyldningsliste",
          tekst="Gårsdagens solgte varer med lager og flueben, når de er fyldt op."),
    Punkt("rapporter.omsaetning", "butiksdata", "Omsætning", tekst="Dag, måned, kvartal og regnskabsår til dato mod sidste år."),
    Punkt("rapporter.udskrifter", "butiksdata", "Udskrifter", tekst="Kommer senere."),
    Punkt("loyalitet.kunder", "loyalitet", "Kunder og stempler", tekst="Find og opret kunder, giv klip."),
    Punkt("loyalitet.gavekort", "loyalitet", "Gavekort", tekst="Se og indløs gavekort."),
    Punkt("loyalitet.gavekort_annuller", "loyalitet", "Annullér gavekort"),
    Punkt("loyalitet.kundeaftener", "loyalitet", "Kundeaftener"),
    Punkt("loyalitet.qr", "loyalitet", "QR-kode og plakat"),
    Punkt("loyalitet.slet_kunde", "loyalitet", "Slet kunde"),
    Punkt("loyalitet.wallet_besked", "loyalitet", "Wallet-beskeder", tekst="Send en nyhed til alle Wallet-kort."),
    Punkt("loyalitet.opsaetning", "loyalitet", "Opsætning: Wallet-kort, testkunder og udbakke", kun_admin=True),
    Punkt("sociale-medier.alt", "sociale-medier", "Sociale medier"),
    Punkt("webshop.vedligehold", "webshop", "Nye varer", tekst="Morgenens liste over varer, der skal gøres klar."),
    Punkt("webshop.uden_billeder", "webshop", "Find billeder"),
    Punkt("webshop.klar", "webshop", "Læg i SUMOshop"),
    Punkt("webshop.tekster", "webshop", "Tekstforslag", tekst="Varetekster til webshoppen."),
    Punkt("webshop.nye", "webshop", "Varer efter dato"),
    Punkt("webshop.billedsteder", "webshop", "Leverandører", kun_admin=True,
          tekst="Hvor billederne hentes hos hver leverandør."),
    Punkt("finans.el", "finans", "El-afregninger"),
    Punkt("finans.economic", "finans", "e-conomic"),
    Punkt("finans.opsaetning", "finans", "Konti og målere, sletning af afregninger", kun_admin=True),
    Punkt("liv-og-stiil.brugere", "liv-og-stiil", "Brugere",
          tekst="Se brugerne og opret nye. Kun administratorer kan rette dem."),
    Punkt("liv-og-stiil.admin", "liv-og-stiil", "Profiler, billeder og integrationer", kun_admin=True),
]
EFTER_NOEGLE = {p.noegle: p for p in PUNKTER}
KAN_TILDELES = [p for p in PUNKTER if not p.kun_admin]

# Områdernes forsider: åbne for alle med mindst ét punkt i området
FORSIDER = {"/butiksdata": "butiksdata", "/rapporter": "butiksdata", "/webshop": "webshop",
            "/finans": "finans", "/sociale-medier": "sociale-medier", "/liv-og-stiil": "liv-og-stiil"}

# (mønster, punkt). Prøves oppefra; det mest specifikke skal stå først.
REGLER = [(re.compile(m), p) for m, p in [
    (r"^/butiksdata/varemodtagelse/indbakke/opsaetning", "butiksdata.opsaetning"),
    (r"^/butiksdata/varemodtagelse", "butiksdata.varemodtagelse"),
    (r"^/butiksdata/salg", "butiksdata.salg"),
    (r"^/butiksdata/robot", "butiksdata.opsaetning"),
    (r"^/butiksdata/(rapporter|hent|scan|arkiv|upload)", "butiksdata.rapporter"),
    (r"^/butiksdata/produkter", "butiksdata.produkter"),
    (r"^/butiksdata/(oprydning|webshop-oprydning)", "butiksdata.oprydning"),
    (r"^/rapporter/leverandoer", "rapporter.leverandoer"),
    (r"^/rapporter/varegruppe", "rapporter.varegruppe"),
    (r"^/rapporter/lev-vgr", "rapporter.lev_vgr"),
    (r"^/rapporter/opfyldning", "rapporter.opfyldning"),
    (r"^/rapporter/omsaetning", "rapporter.omsaetning"),
    (r"^/loyalitet/kunde/[^/]+/slet", "loyalitet.slet_kunde"),
    (r"^/loyalitet/gavekort/[^/]+/annuller", "loyalitet.gavekort_annuller"),
    (r"^/loyalitet/(kunde|soeg|scan|koeb)(/|$)", "loyalitet.kunder"),
    (r"^/loyalitet/?$", "loyalitet.kunder"),
    (r"^/loyalitet/gavekort", "loyalitet.gavekort"),
    (r"^/loyalitet/kundeaftener", "loyalitet.kundeaftener"),
    (r"^/loyalitet/(qr|plakat)", "loyalitet.qr"),
    (r"^/loyalitet/(wallet-beskeder|wallet/besked)", "loyalitet.wallet_besked"),
    (r"^/loyalitet/(opsaetning|udbakke|wallet)", "loyalitet.opsaetning"),
    (r"^/sociale-medier/", "sociale-medier.alt"),
    (r"^/webshop/nye", "webshop.nye"),
    (r"^/webshop/uden-billeder", "webshop.uden_billeder"),
    (r"^/webshop/(vedligehold|laes)", "webshop.vedligehold"),
    (r"^/webshop/klar", "webshop.klar"),
    (r"^/webshop/tekster", "webshop.tekster"),
    (r"^/webshop/billedsteder", "webshop.billedsteder"),
    (r"^/dashboard(/|$)", "dashboard.alt"),
    (r"^/finans/el/[^/]+/slet", "finans.opsaetning"),
    (r"^/finans/el-indstillinger", "finans.opsaetning"),
    (r"^/finans/el(/|$)", "finans.el"),
    (r"^/finans/economic", "finans.economic"),
    (r"^/brugere/profiler", "liv-og-stiil.admin"),
    (r"^/brugere(/|$)", "liv-og-stiil.brugere"),
    (r"^/(liv-og-stiil|indstillinger)(/|$)", "liv-og-stiil.admin"),
]]

ADMIN = "admin"  # særlig profilværdi: administrator, må alt

STANDARDPROFILER = {
    "Ejer": [p.noegle for p in KAN_TILDELES],
    "Butikspersonale": ["butiksdata.varemodtagelse", "rapporter.opfyldning", "loyalitet.kunder", "loyalitet.gavekort",
                        "loyalitet.kundeaftener", "loyalitet.qr"],
    "Sociale medier": ["sociale-medier.alt"],
    "Webshop": ["webshop.vedligehold", "webshop.uden_billeder", "webshop.klar", "webshop.tekster", "webshop.nye",
                "sociale-medier.alt"],
    "Bogholder": ["finans.el", "finans.economic"],
}


def punkt_for(sti: str) -> str | None:
    """Punktet, en adresse hører til. 'omraade:<nøgle>' for et områdes forside. None hvis ingen regel passer."""
    sti = sti.rstrip("/") or "/"
    if sti in FORSIDER:
        return "omraade:" + FORSIDER[sti]
    for m, p in REGLER:
        if m.search(sti):
            return p
    return None


def har(punkter: frozenset, sti: str, admin: bool, ubeskyttet: bool = False) -> bool:
    """Må en bruger med disse punkter åbne adressen? ubeskyttet=True: siden kræver kun login,
    hvis ingen regel dækker den (fx velkomstsiden)."""
    if admin:
        return True
    p = punkt_for(sti)
    if p is None:
        return ubeskyttet
    if p.startswith("omraade:"):
        omr = p.removeprefix("omraade:")
        return any(EFTER_NOEGLE[n].omraade == omr for n in punkter)
    return p in punkter


def rens(noegler) -> list[str]:
    """Kun kendte punkter, der må tildeles, i fast rækkefølge."""
    s = set(noegler)
    return [p.noegle for p in KAN_TILDELES if p.noegle in s]


def grupperet(punkter=None) -> list[tuple[str, list[Punkt]]]:
    """Punkterne grupperet pr. område i menuens rækkefølge, til flueben-skemaer."""
    from .. import omraader
    punkter = KAN_TILDELES if punkter is None else punkter
    navne = {o["noegle"]: o["navn"] for o in omraader.OMRAADER}
    ud = []
    for o in omraader.OMRAADER:
        liste = [p for p in punkter if p.omraade == o["noegle"]]
        if liste:
            ud.append((navne[o["noegle"]], liste))
    return ud
