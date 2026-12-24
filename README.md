# FindMyHome

One digest email of the property listings matching your criteria, aggregated from the websites of
small estate agencies, instead of manually doing the rounds of a dozen different interfaces.

The email only contains what moved: **new listings, price drops, price rises, removals**.
The goal is to stop opening any site at all until an email flags something.

> **Status: it works end to end**, for two sites (Orpi, La Forêt). `findmyhome run` reads the
> sitemaps, downloads the listings that can match, stores them and emails what moved. The second
> adapter went in without touching the core, which is what the design promised. The design itself — principles,
> pipeline, adapter contract, data model — lives in [ARCHITECTURE.md](ARCHITECTURE.md).

## How it behaves

Seven principles arbitrate the project's decisions ([all seven](ARCHITECTURE.md#principles)).
Three of them are visible in daily use:

- **Polite by default** — `robots.txt` obeyed, one request per second per domain, honest
  `User-Agent`. No anti-bot circumvention, ever.
- **Sitemaps, not search pages** — several sites disallow their search endpoints, so adapters
  enter through the sitemap.
- **A broken scraper never looks like an empty market** — zero listings after N on the previous
  run is reported as an anomaly, not treated as removals.

## Installation

No installation at all, if you have [uv](https://docs.astral.sh/uv/):

```bash
uvx --from git+https://github.com/vdessenn/FindMyHome findmyhome --version
```

Standalone binary (no Python required): see the artefacts produced by `make binary`, or
[the releases](https://github.com/vdessenn/FindMyHome/releases) once there are any.

Docker image, the production channel:

```bash
docker build -t findmyhome:latest .
docker run --rm \
  -v /srv/findmyhome:/data \
  -e FINDMYHOME_SMTP_PASSWORD \
  findmyhome:latest run
```

## Configuration

```bash
cp config.example.toml config.toml   # git-ignored
```

Search criteria, enabled sites and SMTP settings live in `config.toml`;
[`config.example.toml`](config.example.toml) documents every key with neutral values.

The digest is written in English by default; `[digest] language = "fr"` writes it in French —
subject, section headings and labels, in both the HTML and the plain-text body. The listings
themselves stay as the sites published them.

**The SMTP password never appears in it**: it comes from the `FINDMYHOME_SMTP_PASSWORD`
environment variable (see `.env.example`). The repository is public — no secret is ever
committed.

How often it runs is not part of the configuration: that belongs to the scheduler (cron, systemd,
a Docker timer). The program behaves identically started by hand or by a machine.

### Checking that it still runs

`send_when_empty = false` means a quiet day sends nothing, so silence on its own cannot tell a
calm market from a scraper that stopped:

```bash
findmyhome healthcheck --max-age 48
```

Exit 0 when every enabled site was collected inside that window. Exit 1 — naming the sites on
stderr — when one is stale, carries an error from its last run, or was never collected at all.
Point a watchdog at the exit code: it reports there rather than by email on purpose, so it still
works when SMTP is what broke. It never writes to the database.

## Scope

**In**: one complete adapter, the whole pipeline, SQLite, an HTML email with photo previews,
`--dry-run`, and a documented example configuration.

**Out, and why**:

- Headless browser → no site has been confirmed as requiring JavaScript. To be added the day an
  adapter needs it, behind the same `Site` contract.
- Scoring and keyword exclusions → hard filters first; we will see what the real noise looks like.
- Multiple searches, web UI, push notifications → not asked for.
- Downloading photos → the email points at the site's images, no attachments.

## Contributing

The pipeline, the adapter contract and the data model are described in
[ARCHITECTURE.md](ARCHITECTURE.md). Adding a site should mean one file in `sites/`, one entry in
the config, and nothing else. [CONTRIBUTING.md](CONTRIBUTING.md) covers the crawling rules a
pull request has to honour, and the copyright assignment dual licensing depends on.

## License

AGPL-3.0-only — see [LICENSE](LICENSE). Running your own copy triggers no obligation; modifying
it and offering it to others does. A commercial licence is available for cases the AGPL does not
suit: [LICENSING.md](LICENSING.md).
