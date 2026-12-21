"""Find leverandørens officielle EAN-numre på nettet, før en ny vare oprettes i DDD.

Leverandørerne sætter ikke EAN på fakturaen. Mange danske forhandlere kører Shopify, og Shopify viser
stregkoden pr. variant i produktets JSON (/products/<handle>.json -> variants[].barcode).
Fundet 21-12-2026: Continue 15407 Jessie stripe på fashionbystrand.com (5714015477171 ...).

Et EAN bruges kun, når siden nævner leverandørens varenr., farven passer, størrelsen passer, og
kontrolcifret er gyldigt. Butiksinterne numre (begynder med 2) bruges aldrig.
"""
from __future__ import annotations

import logging
import re
from typing import Callable
from urllib.parse import quote

import httpx

from .varemodtagelse import ean_gyldig, farve_noegle

log = logging.getLogger(__name__)

STANDARD_BUTIKKER = ["fashionbystrand.com", "mollyogmy.dk"]


def _hent_json(url: str) -> dict | None:
    try:
        r = httpx.get(url, timeout=10, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0 (vareopslag)", "Accept": "application/json"})
        return r.json() if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None


def _farve_passer(farve: str, tekst: str) -> bool:
    """Alle ord i farven (uden fyldord) skal stå i teksten: 'Sand w Black stripe' ~ 'Sand w. Black Stripe'."""
    ord_ = set(farve_noegle(farve).split())
    tekst_ord = set(farve_noegle(tekst).split())
    return bool(ord_) and ord_ <= tekst_ord


def find_ean(soegetekst: str, levvarenr: str, farve: str, stoerrelser: list[str], butikker: list[str],
             hent: Callable[[str], dict | None] = _hent_json) -> dict[str, tuple[str, str]]:
    """Returnerer {størrelse: (ean, url)} for de størrelser, der blev fundet."""
    ud: dict[str, tuple[str, str]] = {}
    oensket = {s.strip().upper(): s for s in stoerrelser}
    for butik in butikker:
        butik = re.sub(r"^https?://", "", butik.strip()).strip("/")
        if not butik:
            continue
        sv = hent(f"https://{butik}/search/suggest.json?q={quote(soegetekst)}"
                  f"&resources[type]=product&resources[limit]=10")
        produkter = ((sv or {}).get("resources") or {}).get("results", {}).get("products") or []
        for p in produkter:
            handle = p.get("handle")
            if not handle:
                continue
            pj = (hent(f"https://{butik}/products/{handle}.json") or {}).get("product")
            if not pj:
                continue
            tekst = " ".join(str(pj.get(k) or "") for k in ("title", "body_html", "handle", "tags"))
            if levvarenr and not re.search(rf"(?<!\d){re.escape(levvarenr)}(?!\d)", tekst):
                continue
            url = f"https://{butik}/products/{handle}"
            for v in pj.get("variants") or []:
                valg = [str(v.get(k) or "") for k in ("option1", "option2", "option3")]
                if farve and not (_farve_passer(farve, pj.get("title", "")) or any(_farve_passer(farve, x) for x in valg)):
                    continue
                stoerrelse = next((oensket[x.strip().upper()] for x in valg if x.strip().upper() in oensket), None)
                ean = str(v.get("barcode") or "").strip()
                if stoerrelse and ean_gyldig(ean) and not ean.startswith("2") and stoerrelse not in ud:
                    ud[stoerrelse] = (ean, url)
            if len(ud) == len(oensket):
                return ud
    return ud
