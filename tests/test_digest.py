# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Victor DESSENNE
"""The email: what it says, what it escapes, and what it refuses to send.

The rendering is a pure function, so most of this file reads values off a string. The one property
worth more than the rest is the escaping: every field in this email came from someone else's HTML.
"""

from __future__ import annotations

import os
import smtplib
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeServer

from findmyhome import digest
from findmyhome.config import Brand, Smtp
from findmyhome.digest import HEADER_CID, DigestError, is_quiet, render, send
from findmyhome.listing import Listing
from findmyhome.store import Changes, PriceChange

SMTP = Smtp(
    host="smtp.test",
    port=587,
    sender="findmyhome@test",
    recipients=("me@test",),
    password="hunter2",
)


def listing(ref: str = "1", price: int | None = 419800, **fields: Any) -> Listing:
    return Listing(
        site=fields.pop("site", "orpi"),
        url=f"https://orpi.test/listing/{ref}",
        ref=ref,
        title=fields.pop("title", "House with a garden"),
        price=price,
        surface=fields.pop("surface", 87.34),
        rooms=fields.pop("rooms", 5),
        city=fields.pop("city", "Springfield"),
        postcode="12345",
        agency=fields.pop("agency", "Acme Immo"),
        photo_url=fields.pop("photo_url", "https://cdn.test/1.jpg"),
        transaction="sale",
        kind="house",
    )


def changes(**fields: Any) -> Changes:
    return Changes(
        site=fields.pop("site", "orpi"),
        new=fields.pop("new", []),
        price_changes=fields.pop("price_changes", []),
        removed=fields.pop("removed", []),
        anomaly=fields.pop("anomaly", None),
    )


# -- what the digest says ---------------------------------------------------


def test_a_run_with_nothing_to_say_is_quiet() -> None:
    assert is_quiet([changes()])


def test_an_anomaly_alone_is_never_quiet() -> None:
    """`send_when_empty` is about a calm market, not about a scraper that stopped answering."""
    assert not is_quiet([changes(anomaly="orpi: 0 listings found")])


def test_the_sections_appear_only_when_they_have_something_in_them() -> None:
    mail = render([changes(new=[listing()])])
    assert "New listings" in mail.html
    assert "Removed" not in mail.html
    assert "Price" not in mail.html


def test_price_drops_come_before_price_rises() -> None:
    """The reason the email gets opened goes first."""
    mail = render(
        [
            changes(
                price_changes=[
                    PriceChange(listing("up"), 400000, 420000),
                    PriceChange(listing("down"), 400000, 380000),
                ]
            )
        ]
    )
    assert mail.text.index("Price drops") < mail.text.index("Price rises")


def test_the_subject_summarises_what_moved() -> None:
    mail = render([changes(new=[listing("1"), listing("2")], removed=[listing("3")])])
    assert "2 new" in mail.subject
    assert "1 removed" in mail.subject


def test_the_subject_counts_a_single_change_in_the_singular() -> None:
    mail = render([changes(price_changes=[PriceChange(listing(), 400000, 380000)])])
    assert "1 price drops" not in mail.subject
    assert "1 price drop" in mail.subject


def test_every_listing_carries_its_link_and_its_site() -> None:
    mail = render([changes(new=[listing()])])
    assert "https://orpi.test/listing/1" in mail.html
    assert "orpi" in mail.text


def test_an_unknown_field_is_not_invented() -> None:
    """An adapter that found no surface must not produce a listing that claims one."""
    mail = render([changes(new=[listing(surface=None, price=None)])])
    assert "None" not in mail.text
    assert "None" not in mail.html


def test_the_html_escapes_what_the_sites_wrote() -> None:
    """Every field here came from someone else's HTML. This is the one that must never fail."""
    mail = render([changes(new=[listing(title='<script>alert("x")</script>', agency="Foo & Bar")])])
    assert "<script>" not in mail.html
    assert "&lt;script&gt;" in mail.html
    assert "Foo &amp; Bar" in mail.html


def test_the_photo_is_a_thumbnail_the_email_can_do_without() -> None:
    mail = render([changes(new=[listing()])])
    assert 'src="https://cdn.test/1.jpg"' in mail.html
    assert "alt=" in mail.html
    assert "House with a garden" in mail.text, "the text part never depends on an image"


def test_the_anomaly_names_the_site_and_says_nothing_was_removed() -> None:
    mail = render([changes(anomaly="orpi: 0 listings found, 7 on the previous successful run")])
    assert "Anomalies" in mail.html
    assert "orpi" in mail.text


# -- sending ----------------------------------------------------------------


def test_send_builds_a_multipart_message(smtp_server: type[FakeServer]) -> None:
    send(SMTP, render([changes(new=[listing()])]))
    (message,) = smtp_server.sent
    assert message["To"] == "me@test"
    assert message["From"] == "findmyhome@test"
    assert message.get_body(("plain",)) is not None, "a text part, for the mobile preview"
    assert message.get_body(("html",)) is not None


def test_send_starts_tls_on_the_submission_port(smtp_server: type[FakeServer]) -> None:
    send(SMTP, render([changes(new=[listing()])]))
    assert smtp_server.started_tls
    assert smtp_server.logged_in == [("findmyhome@test", "hunter2")]


def test_an_implicit_tls_connection_is_not_upgraded(smtp_server: type[FakeServer]) -> None:
    import dataclasses

    send(dataclasses.replace(SMTP, port=4650, tls="implicit"), render([changes(new=[listing()])]))
    assert not smtp_server.started_tls, "already encrypted; STARTTLS on it is an error"
    assert smtp_server.opened == [("smtp.test", 4650)]


@pytest.mark.parametrize("tls", ["starttls", "implicit"])
def test_the_server_certificate_is_verified(smtp_server: type[FakeServer], tls: str) -> None:
    """The password crosses this connection: an unverified certificate hands it to anyone."""
    import dataclasses
    import ssl

    send(dataclasses.replace(SMTP, tls=tls), render([changes(new=[listing()])]))
    (context,) = smtp_server.contexts
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname


def test_a_missing_password_is_refused_before_connecting(smtp_server: type[FakeServer]) -> None:
    import dataclasses

    with pytest.raises(DigestError, match="FINDMYHOME_SMTP_PASSWORD"):
        send(dataclasses.replace(SMTP, password=None), render([changes(new=[listing()])]))
    assert smtp_server.opened == [], "no point opening a connection we cannot authenticate"


def test_a_refused_delivery_is_a_digest_error_not_an_smtplib_one(
    smtp_server: type[FakeServer],
) -> None:
    """The caller has to be able to catch it and roll the database back."""
    smtp_server.failure = smtplib.SMTPRecipientsRefused({})
    with pytest.raises(DigestError):
        send(SMTP, render([changes(new=[listing()])]))


# -- in French --------------------------------------------------------------


def test_every_language_the_config_accepts_has_its_labels() -> None:
    from findmyhome.config import LANGUAGES
    from findmyhome.digest import _SECTIONS, _WORDS

    assert set(_SECTIONS) == set(_WORDS) == set(LANGUAGES)


def test_the_digest_speaks_french_in_both_bodies() -> None:
    mail = render([changes(new=[listing()], removed=[listing("2")])], "fr")
    for body in (mail.text, mail.html):
        assert "Nouvelles annonces" in body
        assert "Retirées" in body
        assert "5 pièces" in body
        assert "87,34 m²" in body
        assert "New listings" not in body


def test_the_french_subject_agrees_in_number() -> None:
    one = render([changes(new=[listing()], anomaly="orpi: 0 annonce")], "fr")
    two = render([changes(new=[listing("1"), listing("2")], removed=[listing("3")])], "fr")
    assert one.subject == "FindMyHome: 1 nouvelle annonce, 1 anomalie"
    assert two.subject == "FindMyHome: 2 nouvelles annonces, 1 annonce retirée"


def test_a_quiet_french_digest_says_so_in_french() -> None:
    mail = render([changes()], "fr")
    assert mail.subject == "FindMyHome: rien de nouveau"
    assert mail.text == "Rien n'a bougé."


# -- how it looks ------------------------------------------------------------


def test_the_inbox_preview_shows_the_counts_not_the_first_heading() -> None:
    mail = render([changes(new=[listing()])])
    preheader = mail.html.split("display:none", 1)[1].split("</div>", 1)[0]
    assert "1 new" in preheader


def test_the_html_declares_utf8_and_a_mobile_viewport() -> None:
    """Without them, "m²" and "→" turn to mojibake and phones render a shrunken desktop page."""
    mail = render([changes(new=[listing()])])
    assert "charset='utf-8'" in mail.html
    assert "name='viewport'" in mail.html


def test_the_footer_counts_the_sites_in_the_digest_language() -> None:
    assert "Sent by FindMyHome · 1 site<" in render([changes()]).html
    two = render([changes(), changes(site="laforet")], "fr")
    assert "Envoyé par FindMyHome · 2 sites" in two.html


BRAND = Brand(accent="#123456", header=b"\x89PNG fake", width=295, height=48, alt="Our Homes")


@pytest.fixture
def branded(monkeypatch: pytest.MonkeyPatch) -> Brand:
    """What a deployment with the private overlay looks like. The overlay's import is tested in
    `test_the_brand_comes_from_the_private_overlay`; here only its effect matters."""
    monkeypatch.setattr(digest, "BRAND", BRAND)
    return BRAND


def test_without_a_brand_the_header_is_plain_text_and_nothing_is_attached(
    smtp_server: type[FakeServer],
) -> None:
    """This repository ships no logo: anyone can run the engine, only a deployment carries one."""
    mail = render([changes(new=[listing()])])
    assert ">FindMyHome</div>" in mail.html
    assert "cid:" not in mail.html
    send(SMTP, mail)
    (message,) = smtp_server.sent
    assert not [part for part in message.walk() if part.get_content_maintype() == "image"]


def test_a_brand_header_travels_inside_the_message(
    branded: Brand, smtp_server: type[FakeServer]
) -> None:
    """Gmail renders neither SVG nor web fonts, and blocks remote images by default: the header
    is a PNG attached inline, and the HTML points at it by Content-ID."""
    send(SMTP, render([changes(new=[listing()])]))
    (message,) = smtp_server.sent
    html = message.get_body(("html",))
    assert f"cid:{HEADER_CID}" in html.get_content()
    (image,) = [part for part in message.walk() if part.get_content_type() == "image/png"]
    assert image["Content-ID"] == f"<{HEADER_CID}>"
    assert image.get_content() == branded.header


def test_a_brand_sets_the_colour_and_the_blocked_images_text(branded: Brand) -> None:
    html = render([changes(new=[listing()])]).html
    assert "alt='Our Homes'" in html
    assert html.count(branded.accent) >= 3  # the band, the heading rule, the link
    assert "#33415c" not in html


_PROBE = "import findmyhome.digest as d; print(d.BRAND.alt)"


def _probe(overlay: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Import `digest` in a fresh interpreter with `overlay` as `findmyhome_local`. A subprocess,
    not a reload: reloading `digest` would swap `DigestError` under every other test."""
    package = tmp_path / "findmyhome_local"
    package.mkdir()
    (package / "__init__.py").write_text(overlay)
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    return subprocess.run(
        [sys.executable, "-c", _PROBE], capture_output=True, text=True, env=env, check=False
    )


def test_the_brand_comes_from_the_private_overlay(tmp_path: Path) -> None:
    overlay = (
        "from findmyhome.config import Brand\n"
        "SITES = {}\n"
        "BRAND = Brand(accent='#000', header=b'', width=1, height=1, alt='From the overlay')\n"
    )
    probe = _probe(overlay, tmp_path)
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip() == "From the overlay"


def test_an_overlay_without_a_brand_is_raised_not_swallowed(tmp_path: Path) -> None:
    """Principle 6 on our own code: a deployment that lost its brand must say so, not quietly
    send the neutral header."""
    probe = _probe("SITES = {}\n", tmp_path)
    assert probe.returncode != 0
    assert "BRAND" in probe.stderr
