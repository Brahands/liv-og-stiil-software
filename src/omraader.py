"""Appens hovedområder: kasserne på velkomstsiden og menuen i toppen inde i hvert område.

Et område uden 'start' er ikke bygget endnu og vises som "kommer senere".
'roller' er de roller, der må åbne området. 'stier' er de URL-præfikser, der hører til området.
Nye undersider tilføjes ved at udvide 'menu' her.
"""

OMRAADER = [
    {
        "noegle": "liv-og-stiil", "navn": "Liv og Stiil",
        "tekst": "Det fælles fundament: brugere, varer, kunder og indstillinger.",
        "start": "/brugere", "roller": ("ejer",), "stier": ("/brugere",),
        "menu": [("Brugere", "/brugere")],
    },
    {
        "noegle": "sociale-medier", "navn": "Sociale medier",
        "tekst": "Opslag og stories til Instagram, Facebook, TikTok og Pinterest.",
        "start": None, "roller": ("ejer", "personale"), "stier": ("/sociale-medier",), "menu": [],
    },
    {
        "noegle": "loyalitet", "navn": "Loyalitet",
        "tekst": "Kundeklubben: klippekort, gavekort, kundeaftener og beskeder til kunderne.",
        "start": "/loyalitet", "roller": ("ejer", "personale"), "stier": ("/loyalitet",),
        "menu": [("Kunder", "/loyalitet"), ("Gavekort", "/loyalitet/gavekort"),
                 ("Kundeaftener", "/loyalitet/kundeaftener"), ("QR-kode", "/loyalitet/qr"),
                 ("Udbakke", "/loyalitet/udbakke"), ("Wallet", "/loyalitet/wallet")],
    },
    {
        "noegle": "webshop", "navn": "Webshop",
        "tekst": "Varer og fokusgrupper på livogstiil.dk.",
        "start": None, "roller": ("ejer", "personale"), "stier": ("/webshop",), "menu": [],
    },
    {
        "noegle": "butiksdata", "navn": "DDD Retail",
        "tekst": "Kassesystemet: daglige salgstal, rapporter og varemodtagelse.",
        "start": "/butiksdata", "roller": ("ejer",), "stier": ("/butiksdata",),
        "menu": [("Daglige salgstal", "/butiksdata/salg"), ("DDD-rapporter", "/butiksdata/rapporter"),
                 ("Varemodtagelse", "/butiksdata/varemodtagelse")],
        # Knapperne på områdets forside. href None = kommer senere.
        "undersider": [
            {"navn": "Daglige salgstal", "tekst": "Omsætning og bruttoavance dag for dag fra kassen.",
             "href": "/butiksdata/salg"},
            {"navn": "DDD-rapporter", "tekst": "Robotten, der henter rapporter fra DDD, og upload af PDF'er.",
             "href": "/butiksdata/rapporter"},
            {"navn": "Varemodtagelse", "tekst": "Opret og modtag varer i DDD.",
             "href": "/butiksdata/varemodtagelse"},
        ],
    },
    {
        "noegle": "finans", "navn": "Finans",
        "tekst": "Fakturaer, el-afregninger, kontoudtog og bogføring. Kun for ejere.",
        "start": "/finans/el", "roller": ("ejer",), "stier": ("/finans",),
        "menu": [("El (Verdo)", "/finans/el"), ("Konti og målere", "/finans/el-indstillinger")],
    },
]


def synlige(bruger) -> list[dict]:
    """Områderne til velkomstsiden. Et område, brugeren ikke har adgang til, vises ikke."""
    if not bruger:
        return []
    return [o for o in OMRAADER if bruger["rolle"] in o["roller"]]


def aktuelt(sti: str) -> dict | None:
    for o in OMRAADER:
        if any(sti == s or sti.startswith(s + "/") for s in o["stier"]):
            return o
    return None


def menupunkt_valgt(sti: str, href: str, menu: list) -> bool:
    """Det længste menupunkt, der matcher stien, er det valgte."""
    match = [h for _, h in menu if sti == h or sti.startswith(h + "/")]
    return bool(match) and max(match, key=len) == href
