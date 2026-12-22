"""Sociale medier: Instagram og Facebook (TikTok og Pinterest senere).

Indtil appen har adgang til Metas API, viser området to store kort med links til profilerne.
feed_blok() leverer det samme indhold til kundernes Min side (aftalt med Loyalitet):
færdig HTML, kun læsning, ingen kundedata, ingen scripts eller iframes fra tredjepart.
"""
from markupsafe import escape

PROFILER = [
    {"noegle": "facebook", "navn": "Facebook", "konto": "Liv & Stiil",
     "url": "https://www.facebook.com/livogstiil.dk/",
     "tekst": "Nyheder, kundeaftener og dagens inspiration fra butikken."},
    {"noegle": "instagram", "navn": "Instagram", "konto": "@livogstiil",
     "url": "https://www.instagram.com/livogstiil/",
     "tekst": "Dagens sæt, reels og stories med de nyeste varer."},
]

IKONER = {
    "instagram": '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="5"/>'
                 '<circle cx="12" cy="12" r="4.2"/><circle cx="17.3" cy="6.7" r="1" class="fyld"/></svg>',
    "facebook": '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9.5"/>'
                '<path d="M13.4 20.5v-7h2.3l.4-2.7h-2.7V9.1c0-.8.3-1.3 1.4-1.3h1.4V5.4a18 18 0 0 0-2-.1c-2 0-3.4 1.2-3.4 3.5v2H8.5v2.7h2.3v7"/></svg>',
}


def kort_html(lille: bool = False) -> str:
    """De to profilkort: Facebook til venstre, Instagram til højre (under hinanden på mobil)."""
    dele = []
    for p in PROFILER:
        dele.append(
            f'<a class="sm-kort sm-{p["noegle"]}" href="{escape(p["url"])}" target="_blank" rel="noopener">'
            f'<span class="sm-ikon">{IKONER[p["noegle"]]}</span>'
            f'<span class="sm-navn">{escape(p["navn"])}</span>'
            f'<span class="sm-konto">{escape(p["konto"])}</span>'
            + ("" if lille else '<img class="sm-logo" src="/static/logo-sort.svg" alt="Liv &amp; Stiil">')
            + f'<span class="sm-tekst">{escape(p["tekst"])}</span>'
            f'<span class="sm-knap">Følg os på {escape(p["navn"])} &#8599;</span></a>'
        )
    return f'<div class="sm-gitter{" sm-lille" if lille else ""}">{"".join(dele)}</div>'


def feed_blok(app=None) -> str:
    """Indholdet til kortet "Følg med hos Liv & Stiil" på Min side. Kaldes ved hver sidevisning: intet netværk."""
    return kort_html(lille=True)
