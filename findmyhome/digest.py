# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Victor DESSENNE
"""The email: one digest for every enabled site, rendered by hand and sent over SMTP.

f-strings rather than a template engine, under the condition ARCHITECTURE.md sets for reopening
that choice. The safety net it asks for is structural: every scraped value reaches the HTML
through `_e`, and the two `_row` functions are the only places a listing's fields are read. An
escape cannot be remembered in one branch and forgotten in another when there is one branch.
"""

from __future__ import annotations

import html
import smtplib
import ssl
from collections.abc import Sequence
from dataclasses import dataclass
from email.message import EmailMessage

from findmyhome.config import PASSWORD_ENV, Brand, Smtp
from findmyhome.listing import Listing
from findmyhome.store import Changes, PriceChange

_MUTED = "color:#666"
_NEUTRAL = "#33415c"  # the engine's own colour, for a deployment without a brand
# A branded header is a PNG sent inline rather than an SVG or a web font: Gmail renders neither,
# and an inline (CID) image needs no "show images" click.
HEADER_CID = "findmyhome-header"
_TIMEOUT = 30.0

# The look is the deployment's, not the engine's: this repository ships no logo. The overlay is
# the one that already adds private adapters (sites/base.py), with the same rule - absent is
# normal, present but broken is raised (principle 6). Read at call time, so a test can swap it.
BRAND: Brand | None
try:
    from findmyhome_local import BRAND as _private
except ModuleNotFoundError as missing:
    if missing.name != "findmyhome_local":
        raise
    BRAND = None
else:
    BRAND = _private


class DigestError(RuntimeError):
    """The digest could not be delivered. Nothing is recorded when this is raised."""


@dataclass(frozen=True, slots=True)
class Mail:
    subject: str
    text: str
    html: str


def _e(value: object) -> str:
    """The only door into the HTML. Everything on the other side came from someone else's page."""
    return html.escape(str(value))


# Per language: each section's heading with how the subject counts it (singular, plural), in the
# order `_sections` returns its rows, then the loose words. Explicit pairs rather than a plural
# rule: French agrees the adjective too ("nouvelles annonces"), which no `+ "s"` survives.
_SECTIONS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "en": (
        ("New listings", "new", "new"),
        ("Price drops", "price drop", "price drops"),
        ("Price rises", "price rise", "price rises"),
        ("Removed", "removed", "removed"),
    ),
    "fr": (
        ("Nouvelles annonces", "nouvelle annonce", "nouvelles annonces"),
        ("Baisses de prix", "baisse de prix", "baisses de prix"),
        ("Hausses de prix", "hausse de prix", "hausses de prix"),
        ("Retirées", "annonce retirée", "annonces retirées"),
    ),
}
_WORDS: dict[str, dict[str, str]] = {
    "en": {
        "rooms": "rooms",
        "decimal": ".",
        "anomalies": "Anomalies",
        "anomaly": "anomaly",
        "quiet": "Nothing moved.",
        "nothing": "nothing new",
        "footer": "Sent by FindMyHome",
    },
    "fr": {
        "rooms": "pièces",
        "decimal": ",",
        "anomalies": "Anomalies",
        "anomaly": "anomalie",
        "quiet": "Rien n'a bougé.",
        "nothing": "rien de nouveau",
        "footer": "Envoyé par FindMyHome",
    },
}


def _price(value: int | None) -> str | None:
    return None if value is None else f"{value:,} €".replace(",", " ")


def _facts(listing: Listing, words: dict[str, str]) -> str:
    """Whatever is known about a listing, in one line. What is unknown is left out, not invented."""
    surface = None if listing.surface is None else f"{listing.surface:g}"
    if surface is not None:
        surface = surface.replace(".", words["decimal"])
    known = (
        _price(listing.price),
        None if surface is None else f"{surface} m²",
        None if listing.rooms is None else f"{listing.rooms} {words['rooms']}",
        listing.city,
        listing.agency,
        listing.site,
    )
    return " · ".join(fact for fact in known if fact)


def _move(change: PriceChange) -> str:
    return f" ({_price(change.old_price)} → {_price(change.new_price)})"


def _text_row(listing: Listing, note: str, words: dict[str, str]) -> str:
    return f"- {listing.title or listing.url}{note}\n  {_facts(listing, words)}\n  {listing.url}"


def _accent() -> str:
    return _NEUTRAL if BRAND is None else BRAND.accent


def _header() -> str:
    band = f"background:{_accent()};padding:14px 20px"
    if BRAND is None:
        return f"<div style='{band};color:#fff;font:600 22px Georgia,serif'>FindMyHome</div>"
    return (
        f"<div style='{band}'><img src='cid:{HEADER_CID}' alt='{_e(BRAND.alt)}' "
        f"width='{BRAND.width}' height='{BRAND.height}' style='display:block;border:0;"
        "max-width:100%;height:auto;color:#fff;font:22px Georgia,serif'></div>"
    )


def _html_row(listing: Listing, note: str, words: dict[str, str]) -> str:
    photo = (
        ""
        if listing.photo_url is None
        else f'<a href="{_e(listing.url)}"><img src="{_e(listing.photo_url)}" alt="" width="120" '
        'style="border-radius:6px;float:left;margin:0 14px 0 0;max-width:35%"></a>'
    )
    return (
        f'<li style="margin:0 0 20px;overflow:hidden;list-style:none">{photo}'
        f'<a href="{_e(listing.url)}" '
        f'style="color:{_accent()};font-weight:600;text-decoration:none">'
        f"{_e(listing.title or listing.url)}</a>{_e(note)}"
        f'<div style="{_MUTED};margin-top:4px">{_e(_facts(listing, words))}</div></li>'
    )


def _sections(runs: Sequence[Changes]) -> list[list[tuple[Listing, str]]]:
    """Each section's rows, in the order of `_SECTIONS`. Drops before rises: the reason this email
    gets opened comes first."""
    moves = [change for run in runs for change in run.price_changes]
    return [
        [(found, "") for run in runs for found in run.new],
        [(m.listing, _move(m)) for m in moves if m.is_drop],
        [(m.listing, _move(m)) for m in moves if not m.is_drop],
        [(gone, "") for run in runs for gone in run.removed],
    ]


def _anomalies(runs: Sequence[Changes]) -> list[str]:
    return [run.anomaly for run in runs if run.anomaly is not None]


def is_quiet(runs: Sequence[Changes]) -> bool:
    """True when there is nothing to say at all.

    An anomaly is something to say even when the market did not move: `send_when_empty` is about a
    calm market, never about a scraper that stopped answering (principle 6).
    """
    return not _anomalies(runs) and not any(_sections(runs))


def _count(number: int, singular: str, plural: str) -> str:
    return f"{number} {singular if number == 1 else plural}"


def render(runs: Sequence[Changes], language: str = "en") -> Mail:
    """The digest as a subject and two bodies. Pure: it neither reads nor sends anything."""
    words = _WORDS[language]
    h2 = f"font-size:17px;margin:28px 0 12px;padding-left:10px;border-left:4px solid {_accent()}"
    sections = [
        (heading, singular, plural, rows)
        for (heading, singular, plural), rows in zip(
            _SECTIONS[language], _sections(runs), strict=True
        )
        if rows
    ]
    anomalies = _anomalies(runs)
    text: list[str] = []
    body: list[str] = []

    for heading, _, _, rows in sections:
        text.append(
            f"{heading}\n{'=' * len(heading)}\n" + "\n".join(_text_row(*row, words) for row in rows)
        )
        body.append(
            f"<h2 style='{h2}'>{heading}</h2><ul style='padding:0;margin:0'>"
            + "".join(_html_row(*row, words) for row in rows)
            + "</ul>"
        )
    if anomalies:
        heading = words["anomalies"]
        text.append(
            f"{heading}\n{'=' * len(heading)}\n" + "\n".join(f"- {note}" for note in anomalies)
        )
        body.append(
            f"<h2 style='{h2}'>{heading}</h2><ul>"
            + "".join(f"<li>{_e(note)}</li>" for note in anomalies)
            + "</ul>"
        )

    counts = [_count(len(rows), singular, plural) for _, singular, plural, rows in sections]
    if anomalies:
        counts.append(_count(len(anomalies), words["anomaly"], words["anomalies"].lower()))
    summary = ", ".join(counts) or words["nothing"]
    sites = len(runs)
    return Mail(
        subject=f"FindMyHome: {summary}",
        text="\n\n".join(text) or words["quiet"],
        html=(
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'></head>"
            "<body style='margin:0;background:#f4f4f2;font-family:system-ui,-apple-system,"
            "Segoe UI,Roboto,sans-serif;font-size:15px;line-height:1.45;color:#222'>"
            # The preheader: what the inbox shows next to the subject, instead of the first heading.
            f"<div style='display:none;max-height:0;overflow:hidden'>{summary}</div>"
            "<div style='max-width:600px;margin:0 auto;background:#fff'>"
            + _header()
            + "<div style='padding:4px 20px 20px'>"
            + ("".join(body) or f"<p>{words['quiet']}</p>")
            + f"</div><p style='{_MUTED};font-size:12px;padding:12px 20px;margin:0;"
            f"border-top:1px solid #eee'>{words['footer']} · {sites} site"
            f"{'' if sites == 1 else 's'}</p></div></body></html>"
        ),
    )


def _server(smtp: Smtp) -> smtplib.SMTP:
    # smtplib's own default context checks neither the certificate nor the host name: without
    # this one, anyone on the path could present any certificate and read the password.
    context = ssl.create_default_context()
    if smtp.tls == "implicit":
        # Encrypted before the first command, and STARTTLS on it is an error, not an upgrade.
        return smtplib.SMTP_SSL(smtp.host, smtp.port, timeout=_TIMEOUT, context=context)
    server = smtplib.SMTP(smtp.host, smtp.port, timeout=_TIMEOUT)
    server.starttls(context=context)
    return server


def send(smtp: Smtp, mail: Mail) -> None:
    """Deliver the digest, or raise `DigestError`.

    Raising is what lets the caller record nothing: a digest that did not leave must be reported
    again on the next run, and the database is what decides whether it will be.
    """
    if not smtp.recipients:
        raise DigestError("[smtp] to: no recipient is configured")
    if smtp.password is None:
        # ponytail: the login is the `from` address. Add an [smtp] username key the day a provider
        # wants a different one - most want exactly this.
        raise DigestError(f"{PASSWORD_ENV} is not set, so the digest cannot be sent")

    message = EmailMessage()
    message["Subject"] = mail.subject
    message["From"] = smtp.sender
    message["To"] = ", ".join(smtp.recipients)
    message.set_content(mail.text)
    message.add_alternative(mail.html, subtype="html")
    if BRAND is not None:
        html_part = message.get_body(("html",))
        assert html_part is not None  # just added above
        html_part.add_related(BRAND.header, "image", "png", cid=f"<{HEADER_CID}>")

    try:
        with _server(smtp) as server:
            server.login(smtp.sender, smtp.password)
            server.send_message(message)
    except (smtplib.SMTPException, OSError) as error:
        raise DigestError(f"{smtp.host}:{smtp.port}: {error}") from error
