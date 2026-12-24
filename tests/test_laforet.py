# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Victor DESSENNE
"""The La Forêt adapter, offline, on pruned captures of real pages.

What the site does that shapes these tests: one flat sitemap of ~28,000 listings, slugs that give
away the town but never the postcode, a `viewItem` analytics event carrying every field as JSON,
and a plain 404 for a listing that is gone.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from findmyhome.config import Search
from findmyhome.fetch import Fetcher, FetchError
from findmyhome.sites.laforet import SITEMAP, Laforet

FIXTURES = Path(__file__).resolve().parent / "fixtures"

HOUSE = "https://www.laforet.com/agence-immobiliere/evergreen/acheter/north-haverbrook/maison-4-pieces-50000001"
FLAT_RENT = (
    "https://www.laforet.com/agence-immobiliere/springfield/louer/springfield/appartement-3-pieces-50000002"
)
NATIONAL = "https://www.laforet.com/acheter/la-foret-fouesnant/maison-5-pieces-52868639"
PARKING = "https://www.laforet.com/agence-immobiliere/sevres/acheter/paris-03/parking-53079569"
EVERGREEN_HOUSE = "https://www.laforet.com/agence-immobiliere/evergreen/acheter/evergreen/maison-5-pieces-52000001"
SMALL_HOUSE = (
    "https://www.laforet.com/agence-immobiliere/springfield/acheter/springfield/maison-3-pieces-52000002"
)

SEARCH = Search(
    transaction="sale",
    kinds=("house",),
    cities=("Springfield", "Évergreen"),
    price_max=450000,
    surface_min=80,
    rooms_min=4,
)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def offline() -> Iterator[Fetcher]:
    """A fetcher that serves the sitemap fixture and 404s the rest: no test touches the network."""

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow: /acheter/rechercher?*")
        if str(request.url) == SITEMAP:
            return httpx.Response(200, text=fixture("laforet-sitemap.xml"))
        return httpx.Response(404)

    with Fetcher(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _: None,
        delay=0.0,
        retries=0,
    ) as fetcher:
        yield fetcher


@pytest.fixture
def laforet(offline: Fetcher) -> Laforet:
    return Laforet(offline, SEARCH)


# -- discover ---------------------------------------------------------------


def test_discover_reads_the_listing_urls_from_the_sitemap(laforet: Laforet) -> None:
    urls = list(laforet.discover())
    assert len(urls) == 4, "each <url> also has an <image:loc>: photos are not listings"
    assert HOUSE in urls and NATIONAL in urls


def test_a_sitemap_we_cannot_read_is_a_failure_not_an_empty_market(offline: Fetcher) -> None:
    site = Laforet(offline, SEARCH)
    site.sitemap = "https://www.laforet.com/storage/sitemaps/missing.xml"
    with pytest.raises(FetchError):
        list(site.discover())


# -- prefilter --------------------------------------------------------------


def test_a_matching_slug_is_downloaded(laforet: Laforet) -> None:
    assert laforet.prefilter(EVERGREEN_HOUSE)


def test_another_town_is_read_off_the_slug(laforet: Laforet) -> None:
    assert not laforet.prefilter(HOUSE)  # North Haverbrook, not Springfield nor Évergreen


def test_the_wrong_kind_and_too_few_rooms_are_read_off_the_slug(laforet: Laforet) -> None:
    assert not laforet.prefilter(PARKING)
    assert not laforet.prefilter(SMALL_HOUSE)


def test_a_rental_slug_is_refused_by_a_sale_search(laforet: Laforet) -> None:
    assert not laforet.prefilter(FLAT_RENT.replace("appartement", "maison"))


def test_without_a_city_criterion_the_town_never_rejects(offline: Fetcher) -> None:
    """The slug carries no postcode: a postcode-only search cannot be prefiltered on location,
    and a listing the slug cannot place must be downloaded, not dropped."""
    by_postcode = Laforet(offline, Search(transaction="sale", postcodes=("12360",)))
    assert by_postcode.prefilter(HOUSE)


def test_a_url_the_slug_rule_cannot_read_is_downloaded(laforet: Laforet) -> None:
    assert laforet.prefilter("https://www.laforet.com/bien/something-new")


# -- parse ------------------------------------------------------------------


def test_parse_extracts_the_fields_of_a_real_listing(laforet: Laforet) -> None:
    listing = laforet.parse(HOUSE, fixture("laforet-house-4-rooms.html"))
    assert listing is not None
    assert listing.site == "laforet"
    assert listing.ref == "50000001"
    assert listing.title == "Achat maison NORTH HAVERBROOK - 4 pièce(s) - 89 m² - 283 000 €"
    assert listing.price == 283000
    assert listing.surface == 89
    assert listing.rooms == 4
    assert listing.city == "North Haverbrook"
    assert listing.postcode == "12360"
    assert listing.agency == "Evergreen"
    assert listing.photo_url is not None and listing.photo_url.endswith("50000001a.jpg")
    assert listing.transaction == "sale"
    assert listing.kind == "house"


def test_a_rental_keeps_its_decimal_surface_and_monthly_price(laforet: Laforet) -> None:
    listing = laforet.parse(FLAT_RENT, fixture("laforet-flat-rent.html"))
    assert listing is not None
    assert listing.transaction == "rent"
    assert listing.kind == "flat"
    assert listing.surface == 57.3
    assert listing.price == 880


def test_a_listing_sold_by_the_network_has_no_agency(laforet: Laforet) -> None:
    """`national` is the network's own desk, not an agency name worth printing."""
    listing = laforet.parse(NATIONAL, fixture("laforet-house-national-agency.html"))
    assert listing is not None
    assert listing.agency is None
    assert listing.postcode == "29940"


def test_a_page_without_the_view_item_event_is_none(laforet: Laforet) -> None:
    assert laforet.parse(HOUSE, "<html><head><title>Laforêt</title></head></html>") is None


def test_the_adapter_is_registered() -> None:
    from findmyhome.sites.base import SITES

    assert SITES["laforet"] is Laforet
