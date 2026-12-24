# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Victor DESSENNE
"""The La Forêt adapter — the second site, and the one that checks principle 1 held.

It went in without touching the core. Three things about the site shaped it.

One flat sitemap lists every listing in the country, ~28,000 URLs, so the prefilter carries the
whole cost of politeness: without it a daily run would ask for ten thousand pages.

The slugs give away the transaction, the town, the kind and the rooms, but never the postcode.

Each listing page pushes a `viewItem` analytics event that names every field as JSON - steadier
than the markup around it, for the same reason as Orpi's block. A listing that is gone answers a
plain 404, which the core already reads as "no longer there".
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit
from xml.etree import ElementTree

from selectolax.lexbor import LexborHTMLParser

from findmyhome.config import Search
from findmyhome.fetch import Fetcher, FetchError
from findmyhome.listing import Listing, Transaction

NAME = "laforet"
BASE_URL = "https://www.laforet.com"
SITEMAP = f"{BASE_URL}/storage/sitemaps/produits.xml"
_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"

# The site's vocabulary mapped onto the configuration's, slug form: `Local commercial` in the
# analytics event and `local-commercial` in the URL are the same word once lowered and dashed.
_KINDS = {
    "maison": "house",
    "appartement": "flat",
    "terrain": "land",
    "immeuble": "building",
    "bureau": "office",
    "local-commercial": "premises",
    "fonds-de-commerce": "business",
    "parking": "parking",
    "box": "parking",
    "chambre": "room",
}
_TRANSACTIONS: dict[str, Transaction] = {"acheter": "sale", "louer": "rent"}

# .../acheter/<town>/<kind>[-<n>-piece(s)]-<id>, with or without the agency prefix.
_SLUG = re.compile(r"/(acheter|louer)/([^/]+)/([a-z-]+?)(?:-(\d+)-pieces?)?-(\d+)$")
_DATALAYER = re.compile(r"dataLayer\.push\(\.\.\.(\[.*?\])\);", re.S)


def _meta(tree: LexborHTMLParser, prop: str) -> str | None:
    node = tree.css_first(f'meta[property="{prop}"]')
    return None if node is None else node.attributes.get("content")


def _kind(word: str) -> str:
    slug = word.lower().replace(" ", "-")
    return _KINDS.get(slug, slug)


def _view_item(html: str) -> dict[str, Any] | None:
    """The page's `viewItem` event, or None when the page is not a listing."""
    for found in _DATALAYER.finditer(html):
        try:
            events = json.loads(found.group(1))
        except json.JSONDecodeError:
            continue
        for event in events:
            if isinstance(event, dict) and event.get("event") == "viewItem":
                return event
    return None


def _agency(html: str) -> str | None:
    for found in _DATALAYER.finditer(html):
        slug = re.search(r'"agencySlug":"([^"]*)"', found.group(1))
        # `national` is the network's own desk, not an agency anyone would recognise.
        if slug and slug.group(1) not in ("", "national"):
            return slug.group(1).replace("-", " ").title()
    return None


class Laforet:
    """laforet.com. Inherits nothing: `Site` is a Protocol, and mypy checks the shape."""

    name = NAME
    base_url = BASE_URL

    def __init__(self, fetcher: Fetcher, search: Search) -> None:
        self.fetcher = fetcher
        self.search = search
        self.sitemap = SITEMAP

    def discover(self) -> Iterable[str]:
        body = self.fetcher.fetch(self.sitemap)
        if body is None:
            # Not "nothing is for sale": we know nothing, and that is an anomaly (principle 6).
            raise FetchError(f"{self.sitemap}: no sitemap, so no listings could be discovered")
        # `url/loc` only: each <url> also carries an <image:loc>, the listing's photo, which a
        # namespace-blind match on "loc" doubles the list with - 27,000 photos sent to `parse`.
        root = ElementTree.fromstring(body)
        return [node.text.strip() for node in root.iterfind(f"{_NS}url/{_NS}loc") if node.text]

    def prefilter(self, url: str) -> bool:
        """The search criteria, applied to what the URL alone gives away.

        The town is only used when the search names towns. `Search` places a listing by postcode
        *or* town, and the slug never carries the postcode: a town read here could reject a
        listing its postcode would have let in.
        """
        found = _SLUG.search(urlsplit(url).path)
        if found is None:
            return True  # a page skipped in silence is the one failure that leaves no trace
        transaction, town, kind, rooms, _ = found.groups()
        # ponytail: with both towns and postcodes in the search, a listing whose postcode is
        # listed but whose town is not gets dropped here. Acceptable while postcodes only repeat
        # the towns; the fix is a town -> postcode map from the site's `*-villes.xml` sitemaps.
        partial = Listing(
            site=NAME,
            url=url,
            rooms=int(rooms) if rooms else None,
            city=town if self.search.cities else None,
            transaction=_TRANSACTIONS[transaction],
            kind=_kind(kind),
        )
        return self.search.matches(partial)

    def parse(self, url: str, html: str) -> Listing | None:
        item = _view_item(html)
        if item is None or not item.get("itemId"):
            return None
        tree = LexborHTMLParser(html)
        price, size, rooms = item.get("itemPrice"), item.get("itemSize"), item.get("itemRoomsNb")
        city, postcode = item.get("itemCity"), item.get("itemZipcode")
        return Listing(
            site=self.name,
            url=url,
            ref=str(item["itemId"]),
            title=_meta(tree, "og:title"),
            price=price if isinstance(price, int) else None,
            surface=float(size) if isinstance(size, int | float) else None,
            rooms=rooms if isinstance(rooms, int) else None,
            city=city.title() if isinstance(city, str) and city else None,
            postcode=postcode if isinstance(postcode, str) and postcode else None,
            agency=_agency(html),
            photo_url=_meta(tree, "og:image"),
            transaction=_TRANSACTIONS.get(str(item.get("transactionType", ""))),
            kind=_kind(str(item["itemType"])) if item.get("itemType") else None,
        )
