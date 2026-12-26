"""Appens hovedområder: kasserne på velkomstsiden og menuen i toppen inde i hvert område.

Et område uden 'start' er ikke bygget endnu og vises som "kommer senere".
Hvem der må åbne hvad, står i liv_og_stiil/adgang.py ('roller' bruges ikke længere). 'stier' er de URL-præfikser, der hører til området.
Nye undersider tilføjes ved at udvide 'menu' her.
"""

OMRAADER = [
    {
        "noegle": "dashboard", "navn": "Dashboard",
        "tekst": "Dagens salg i realtid fra kassen: omsætning mod sidste år og dagens bedst sælgende varer.",
        "start": "/dashboard", "roller": ("ejer",), "stier": ("/dashboard",), "menu": [],
    },
    {
        "noegle": "butiksdata", "navn": "DDD Retail",
        "tekst": "Kassesystemet: alle rapporter, varemodtagelse, produkter og oprydning.",
        "start": "/butiksdata", "roller": ("ejer",), "stier": ("/butiksdata", "/rapporter"),
        "menu": [("Rapporter", "/rapporter"), ("Varemodtagelse", "/butiksdata/varemodtagelse"),
                 ("Produkter", "/butiksdata/produkter"), ("Oprydning i DDD", "/butiksdata/oprydning")],
        "under": ("/butiksdata/oprydning/webshop", "/butiksdata/oprydning/produkter"),  # sider med egne undersider, til Tilbage
        # Knapperne på områdets forside. href None = kommer senere.
        "undersider": [
            {"navn": "Rapporter", "tekst": "Alle rapporter samlet: omsætning, salgstal, leverandører, varegrupper og opfyldning.",
             "href": "/rapporter"},
            {"navn": "Varemodtagelse", "tekst": "Opret og modtag varer i DDD.",
             "href": "/butiksdata/varemodtagelse"},
            {"navn": "Produkter", "tekst": "Alle varer fra DDD's vareliste med farver, størrelser, priser og lager.",
             "href": "/butiksdata/produkter"},
            {"navn": "Oprydning i DDD", "tekst": "Fjern varer fra webshoppen, eller slet ubrugte produkter helt i DDD.",
             "href": "/butiksdata/oprydning"},
        ],
    },
    {
        "noegle": "loyalitet", "navn": "Loyalitet",
        "tekst": "Kundeklubben: klippekort, gavekort, kundeaftener og beskeder til kunderne.",
        "start": "/loyalitet", "roller": ("ejer", "personale"), "stier": ("/loyalitet",),
        "menu": [("Kunder", "/loyalitet"), ("Gavekort", "/loyalitet/gavekort"),
                 ("Kundeaftener", "/loyalitet/kundeaftener"), ("QR-kode", "/loyalitet/qr"),
                 ("Wallet-beskeder", "/loyalitet/wallet-beskeder"), ("Opsætning", "/loyalitet/opsaetning")],
    },
    {
        "noegle": "sociale-medier", "navn": "Sociale medier",
        "tekst": "Opslag og stories til Instagram, Facebook, TikTok og Pinterest.",
        "start": "/sociale-medier", "roller": ("ejer", "personale"), "stier": ("/sociale-medier",), "menu": [],
    },
    {
        "noegle": "webshop", "navn": "Webshop",
        "tekst": "Nye produkter, billeder og fokusgrupper på livogstiil.dk.",
        "start": "/webshop", "roller": ("ejer",), "stier": ("/webshop",),
        "menu": [("Nye varer", "/webshop/vedligehold"), ("Find billeder", "/webshop/uden-billeder"), ("Læg i SUMOshop", "/webshop/klar"),
                 ("Varer efter dato", "/webshop/nye"), ("Leverandører", "/webshop/billedsteder")],
        # De tre første er ét forløb. Antallet sættes på i webshop/web.py
        "undersider": [
            {"navn": "1. Nye varer", "tekst": "Varer, der skal gøres klar til webshoppen. Start her om morgenen.", "href": "/webshop/vedligehold"},
            {"navn": "2. Find billeder", "tekst": "Varer uden billede. Find det hos leverandøren, og læg det på varen.", "href": "/webshop/uden-billeder"},
            {"navn": "3. Læg i SUMOshop", "tekst": "Billedet er fundet, men er ikke i webshoppen endnu.", "href": "/webshop/klar"},
            {"navn": "Varer efter dato", "tekst": "Slå op, hvad der er oprettet i dag, de sidste dage eller mellem to datoer.", "href": "/webshop/nye"},
            {"navn": "Leverandører", "tekst": "Hvor billederne ligger hos hver leverandør, og hvem der har login.", "href": "/webshop/billedsteder"},
            {"navn": "Fokusgrupper", "tekst": "Udvalgte varer på forsiden af webshoppen.", "href": None},
        ],
    },
    {
        "noegle": "finans", "navn": "Finans",
        "tekst": "Fakturaer, el-afregninger, kontoudtog og bogføring.",
        "start": "/finans/el", "roller": ("ejer",), "stier": ("/finans",),
        "menu": [("El (Verdo)", "/finans/el"), ("Konti og målere", "/finans/el-indstillinger"),
                 ("e-conomic", "/finans/economic")],
    },
    {
        "noegle": "liv-og-stiil", "navn": "Liv og Stiil",
        "tekst": "Det fælles fundament: brugere, varer, kunder og indstillinger.",
        "start": "/liv-og-stiil", "roller": ("ejer",), "stier": ("/liv-og-stiil", "/brugere", "/indstillinger"),
        "menu": [("Brugere", "/brugere"), ("Billeder", "/indstillinger/billeder")],
        "undersider": [
            {"navn": "Brugere", "tekst": "Opret brugere, og bestem hvad de har adgang til.", "href": "/brugere"},
            {"navn": "Billeder", "tekst": "Skift billederne på forsiden og på områdernes forsider.",
             "href": "/indstillinger/billeder"},
            {"navn": "Integrationer", "tekst": "API-adgange til e-conomic, SUMOshop, DDD, Meta og sms.",
             "href": None},
        ],
    },
]

# Alle rapporter ligger ét sted: siden /rapporter under DDD Retail (Brian 2026-12-26).
RAPPORTER = {
    "noegle": "butiksdata", "navn": "Rapporter",
    "undersider": [
        {"navn": "Omsætning", "tekst": "Dag, måned, kvartal, halvår og regnskabsår til dato mod sidste år.",
         "href": "/rapporter/omsaetning"},
        {"navn": "Daglige salgstal", "tekst": "Omsætning og bruttoavance dag for dag fra kassen.",
         "href": "/butiksdata/salg"},
        {"navn": "Leverandørrapport", "tekst": "Salg, bruttoavance og lager pr. leverandør, varegruppe eller vare.",
         "href": "/rapporter/leverandoer"},
        {"navn": "Varegrupperapport", "tekst": "De samme tal pr. varegruppe, med varerne i hver gruppe.",
         "href": "/rapporter/varegruppe"},
        {"navn": "Leverandør-varegrupperapport",
         "tekst": "Leverandørerne i en varegruppe, eller varegrupperne hos en leverandør.",
         "href": "/rapporter/lev-vgr"},
        {"navn": "Opfyldningsliste", "tekst": "Gårsdagens solgte varer med farve, størrelse og lager. Sæt flueben, når de er fyldt op.",
         "href": "/rapporter/opfyldning"},
        {"navn": "Hent rapporter fra DDD", "tekst": "Robotten, der henter rapporterne fra DDD, og upload af PDF'er.",
         "href": "/butiksdata/rapporter"},
        {"navn": "Udskrifter", "tekst": "Dagsrapport, månedsrapport og år mod år til print.", "href": None},
    ],
}
# Sider uden for /rapporter, der alligevel hører under menupunktet Rapporter
UNDER_RAPPORTER = ("/butiksdata/salg", "/butiksdata/rapporter", "/butiksdata/hent", "/butiksdata/arkiv",
                   "/butiksdata/upload", "/butiksdata/scan")


def _alias(sti: str) -> str:
    for s in UNDER_RAPPORTER:
        if sti == s or sti.startswith(s + "/"):
            return "/rapporter/_" + sti
    return sti


def synlige(bruger, punkter: frozenset = frozenset(), admin: bool = False) -> list[dict]:
    """Områderne til velkomstsiden. Et område, brugeren ikke har et eneste punkt i, vises ikke.
    Et område, der ikke er bygget endnu, vises kun for administratorer ("kommer senere")."""
    from .liv_og_stiil import adgang
    if not bruger:
        return []
    ud = []
    for o in OMRAADER:
        if admin:
            ud.append(o)
            continue
        if not any(adgang.EFTER_NOEGLE[n].omraade == o["noegle"] for n in punkter):
            continue
        start = o["start"]
        if start and not adgang.har(punkter, start, False):
            start = next((h for _, h in o["menu"] if adgang.har(punkter, h, False)), None)
        ud.append({**o, "start": start})
    return ud


def aktuelt(sti: str) -> dict | None:
    for o in OMRAADER:
        if any(sti == s or sti.startswith(s + "/") for s in o["stier"]):
            return o
    return None


def tilbage(sti: str) -> str | None:
    """Ét skridt op: fra en underside til menupunktet over den, derfra til områdets forside,
    og fra områdets forside til velkomstsiden. None på velkomstsiden."""
    if sti in ("/", ""):
        return None
    o = aktuelt(sti)
    if not o:
        return "/"
    for s in UNDER_RAPPORTER:
        if sti == s:
            return "/rapporter"
        if sti.startswith(s + "/"):
            return s
    menu = [h for h in (*(h for _, h in o["menu"]), *o.get("under", ())) if sti != h and sti.startswith(h + "/")]
    if menu:
        return max(menu, key=len)
    return o["start"] if o.get("start") and sti != o["start"] else "/"


def menupunkt_valgt(sti: str, href: str, menu: list) -> bool:
    """Det længste menupunkt, der matcher stien, er det valgte."""
    sti = _alias(sti)
    match = [h for _, h in menu if sti == h or sti.startswith(h + "/")]
    return bool(match) and max(match, key=len) == href
