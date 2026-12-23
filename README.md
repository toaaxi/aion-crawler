<img src="docs/logo.svg" alt="AION logo" width="96" align="right">

# AION Crawler

[![tests](https://github.com/toaaxi/aion-crawler/actions/workflows/tests.yml/badge.svg)](https://github.com/toaaxi/aion-crawler/actions/workflows/tests.yml) [![license](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**AION Crawler is an open source command-line web crawler in Python that reads public web pages, searches the web, crawls a site, and reads RSS feeds and sitemaps, with failover for search and crawl and strict respect for robots.txt.**

It is made for developers, creators and AI agents who need clean text from public pages, and who prefer a clear refusal to a sneaky workaround. Output is Markdown or JSON.

> Version 0.1, early stage. The interface can still change. Read [what is tested and what is not](#what-is-tested-and-what-is-not).

[Version française](README.fr.md) · [Architecture](docs/architecture.md) · [Contributing](CONTRIBUTING.md) · [Credits](CREDITS.md)

## What it does

- **Failover and failback.** If a backend fails, the next one takes over. When the first one works again, it becomes the main one again. In practice, failover applies to `search`, and to `crawl` when Crawlee is missing or fails.
- **Circuit breaker.** A backend that fails 3 times in a row rests for 10 minutes. Then one single call checks its health.
- **Retries with backoff.** 2, 4, then 8 seconds, plus a random delay. `Retry-After` is obeyed.
- **Resume.** An interrupted crawl continues with the same command. Pages already read come from the local cache.
- **Failure queue.** Failed jobs are saved. `retry` replays the outages, and never a refusal.
- **Polite by design.** robots.txt, 1 request per second per host at most, an honest User-Agent. No setting can turn this off.
- **Self-diagnosis.** `doctor` shows what works, what is missing and how to enable it. It never prints a key.

## Quick start in 60 seconds

You need Python 3.10 or newer and Git. The package is not on PyPI yet, so you install it from the source.

```bash
git clone https://github.com/toaaxi/aion-crawler.git
cd aion-crawler
python -m venv .venv
```

Activate the environment: `.venv\Scripts\activate` on Windows, `source .venv/bin/activate` on macOS or Linux. Then:

```bash
python -m pip install -e ".[crawlee]"
python -m aion_crawler fetch https://example.com
```

Real output:

```markdown
## Example Domain

<https://example.com/> · `http_simple`

This domain is for use in documentation examples without needing permission. This is not a service; avoid relying on it for testing and monitoring purposes.
```

No account and no API key are needed to fetch, crawl, read a feed or read a sitemap.

## Commands

| Command | What it does | Backends, in order |
|---|---|---|
| `fetch <url>` | read one public page as clean text | `http_simple`; `apify` for social networks only |
| `search "<query>"` | find public links for a query | `agent_reach`, then `firecrawl` |
| `crawl <url> --max-pages N` | read the pages of one site | `crawlee`, then `http_simple`; `apify` for social networks only |
| `feed <url> --max-items N` | read an RSS or Atom feed, or the feed that a page announces | `http_simple` |
| `sitemap <url> --max-items N` | list the pages of a site from its sitemap | `http_simple` |
| `retry [--dry-run]` | replay the failure queue | those of the original command |
| `doctor` | show the state of each backend | none, no network |

Add `--format json` to any command for machine-readable output. Every answer has a `status`: `ok`, `partial` or `failed`. A failure also has a `failure_class` and a `reason`. Exit codes: `0` success, `1` failure, `2` partial result or wrong usage, `130` interrupted.

The examples below are real outputs, shortened where you see `[...]`.

### Get a page as JSON

```console
$ python -m aion_crawler fetch https://example.com --format json
{
  "status": "ok",
  "pages": [
    {
      "url": "https://example.com/",
      "title": "Example Domain",
      "text": "This domain is for use in documentation examples [...]",
      "links": [],
      "backend": "http_simple"
    }
  ]
}
```

### Search the web without an API key

This command needs [Agent-Reach](https://github.com/Panniantong/agent-reach) 1.6 or newer on your machine. It uses the Exa search engine without an account. Your query is sent to Exa.

```console
$ python -m aion_crawler search "what is robots.txt"
## Search · agent_reach

- Robots.txt Introduction and Guide | Google Search Central [...] · <https://developers.google.com/search/docs/[...]>
  # Introduction to robots.txt A robots.txt file tells search engine crawlers which URLs the crawler can access on your site. [...]
- Robots.txt - Glossary | MDN · <https://developer.mozilla.org/en-US/docs/Glossary/Robots.txt>
[...]
```

### Crawl a site

```console
$ python -m aion_crawler crawl https://books.toscrape.com --max-pages 3
## All products | Books to Scrape - Sandbox

<https://books.toscrape.com/> · `crawlee`

A Light in the ...
£51.77
In stock
[...]
Crawl ok · 72 pending · 0 skipped.
```

### List the pages of a site from its sitemap

```console
$ python -m aion_crawler sitemap https://learn.microsoft.com --max-items 3
## Sitemap · http_simple

- <https://learn.microsoft.com/en-us/previous-versions/sql/sql-server-2012/ms187184(v=sql.110)> · 2021-10-21
- <https://learn.microsoft.com/en-us/previous-versions/sql/sql-server-2012/ms127002(v=sql.110)> · 2021-10-21
- <https://learn.microsoft.com/en-us/previous-versions/sql/sql-server-2012/cc284904(v=sql.110)> · 2021-10-21

Incomplete list: the limit was reached, or a sitemap could not be read.
```

### Ask what works on your machine

Here, on a machine without Agent-Reach and without any key:

```console
$ python -m aion_crawler doctor
AION Crawler 0.1 · Python 3.12.0 · Windows · storage writable

Commands
  [ok] fetch
  [--] search
  [ok] crawl
  [ok] feed
  [ok] sitemap

Backends
  [ok] http_simple  ready     fetch, crawl, feed, sitemap
  [--] agent_reach  missing   search
       Why: Agent-Reach was not found.
       Fix: Install Agent-Reach 1.6 or newer (https://github.com/Panniantong/agent-reach). [...]
  [ok] crawlee      ready     crawl
  [--] firecrawl    missing   search
       Why: FIRECRAWL_API_KEY is not set.
       Fix: Set the environment variable FIRECRAWL_API_KEY (Firecrawl account needed).
[...]
```

### Get a refusal, not a workaround

```console
$ python -m aion_crawler fetch https://www.linkedin.com/company/example
**Failed (refusal)**: this domain needs the Apify backend, which is not available
```

## Backends and failover

| Backend | Used for | Needs | Tested against the real service |
|---|---|---|---|
| `http_simple` | fetch, crawl, feed, sitemap | nothing | yes |
| `crawlee` | crawl | the `crawlee` extra ([Crawlee for Python](https://github.com/apify/crawlee-python)) | yes |
| `agent_reach` | search | Agent-Reach 1.6 or newer | yes, on Windows |
| `firecrawl` | search | `FIRECRAWL_API_KEY` | no, simulated only |
| `apify` | fetch and crawl, for social networks only | `APIFY_TOKEN` | no, simulated only |

```mermaid
flowchart TD
    A[Request] --> B{Public URL, host not refused,<br/>robots.txt allows it?}
    B -- no --> R[Refusal: stop, saved in the failure queue]
    B -- yes --> C{In the cache?}
    C -- yes --> P[Page]
    C -- no --> D{Backend present and<br/>circuit breaker closed?}
    D -- no --> N[Next backend]
    D -- yes --> E[Call the backend]
    E -- success --> P
    E -- the site says no --> R
    E -- the site is slow or down --> S[Retry after 2, 4, 8 s<br/>never switch backend]
    S -- still down --> Q[Failure queue, replayed by retry]
    E -- the backend itself fails --> T[Retry if temporary]
    T -- still failing --> N
    N --> D
    N -- no backend left --> Q
```

What happens for each kind of failure:

| Failure (`failure_class`) | Example | New attempts | Next backend | Replayed by `retry` |
|---|---|---|---|---|
| `transient`, from the backend | API timeout, API 503 | 3 | yes | yes |
| `quota` of a backend | API 402, API 429 without delay | 0 | yes | yes |
| `machine`, a local error | a tool does not start | 0 | yes | yes |
| `transient`, from the site | 429, 503, timeout | 3 | **no** | yes |
| `refusal` by the site | 401, 402, 403, 451, CAPTCHA | 0 | **no** | **never** |
| `refusal` by robots.txt | `Disallow` | 0 | **no** | **never** |
| `access` | a key is refused by an API | 0 | no | no |
| `permanent` | 404, unreadable format | 0 | no | no |

Why not switch when the site itself is slow? The next backend can come from another IP address. That would be a way around the limit of the site.

This has a consequence. Every failure that `http_simple` can see comes from the site or from your own network, so `http_simple` never hands over to another backend. A `fetch` has retries and the failure queue, not a second backend.

The order of the backends is in [`config.toml`](config.toml). Keys are read from environment variables only. To point to an Agent-Reach installed elsewhere, set `AION_AGENT_REACH_PYTHON` to the path of its Python interpreter.

## What it refuses, always

These rules are in the code. No option turns them off.

- It obeys robots.txt, for every backend.
- It sends 1 request per second per host at most, or fewer if robots.txt asks for it.
- It introduces itself as `AIONCrawler/0.1`. It does not imitate a browser.
- It does not solve CAPTCHAs and does not pass challenge pages.
- It does not log in, and does not read pages behind a login.
- It does not read private addresses, even in a disguised form such as `0x7f.0.0.1`.
- It does not change IP address, cookies or browser fingerprint to pass a block.
- When a site refuses access, the whole host stays refused, 7 days by default, on every backend, cache included.
- LinkedIn, Instagram, TikTok, Facebook, Messenger, X and Threads go through the Apify API only, with your own token. Without it, the answer is a refusal.

You remain responsible for your use: the terms of the sites, copyright, and privacy law such as the GDPR.

**Site owners:** to keep this crawler away, add this to your robots.txt:

```
User-agent: AIONCrawler
Disallow: /
```

## Run it without supervision

`retry` replays only the outages, waits when a service asked for it, gives up after 3 failed replays in a row, and writes each recovered result in `output/replays/`. You can run it from cron or the Windows Task Scheduler:

```bash
python -m aion_crawler retry
```

It exits with `0` when nothing is left and `2` when some jobs remain.

## FAQ

### How do I crawl a website with Python and respect robots.txt?

Run `python -m aion_crawler crawl https://example.com --max-pages 20`. AION Crawler checks robots.txt before each page, obeys `Disallow` and `Crawl-delay`, and there is no option to skip it.

### How do I turn a web page into clean text for an LLM?

Run `python -m aion_crawler fetch <url>`. You get the title, the URL and the main text, without menus, scripts or footers. The text is plain: tables, bold and nested lists are not kept as Markdown.

### Can I search the web from the command line without an API key?

Yes, if Agent-Reach is installed. The `search` command then uses Exa without an account. Exa can limit this free access. The backup, Firecrawl, needs a key.

### What is failover in web scraping?

Failover means that a second tool takes over when the first one fails. Failback means that the first one comes back once it works again. AION Crawler does both for `search`, and for `crawl` when Crawlee is missing or fails. It never does it because a site is down or refuses.

### What is a circuit breaker in a crawler?

It is a switch that stops calls to a failing tool for a while. Here, 3 failures in a row open it for 10 minutes. Then one call tests the tool.

### How do I resume an interrupted crawl?

Run the same command again. The queue is on disk after every page.

### How do I list all the URLs of a website?

Run `python -m aion_crawler sitemap <url> --max-items 1000`. It finds the sitemap in robots.txt, or tries `/sitemap.xml`. It reads 10 sitemap files at most and tells you when the list is incomplete.

### How do I read an RSS feed from the command line?

Run `python -m aion_crawler feed <url>`. You can give the address of the feed, or of a page that announces one.

### Can it bypass Cloudflare or solve CAPTCHAs?

No, and it never will. A challenge page is a refusal.

### Can it scrape LinkedIn, Instagram or TikTok?

Only through the Apify API with your own token, one public page at a time. This path is tested with simulated answers only. Many social pages need a login or JavaScript, so expect refusals. Check the terms of each site first.

### Does it run JavaScript?

No. It reads the HTML that the server sends. For pages built in the browser, use Crawlee with Playwright directly.

### Can an AI agent such as Claude Code or Codex use it?

Yes. That is a main use. JSON output, stable exit codes and `doctor` let an agent know what happened. [`AGENTS.md`](AGENTS.md) and [`llms.txt`](llms.txt) are written for agents.

### Where does my data go?

Pages, cache and logs stay on your disk, in `storage/` and `output/`. A search query goes to Exa through Agent-Reach, or to Firecrawl. A page read through `apify` goes through Apify. There is no telemetry in AION Crawler.

## Compared with Crawlee, Scrapy and Firecrawl

These projects are larger and more mature. AION Crawler uses Crawlee for its `crawl` command.

| | AION Crawler | [Crawlee for Python](https://github.com/apify/crawlee-python) | [Scrapy](https://docs.scrapy.org/en/latest/) | [Firecrawl](https://github.com/firecrawl/firecrawl) |
|---|---|---|---|---|
| What it is | small command-line tool | crawling library | crawling framework | hosted API, can be self-hosted |
| License | Apache-2.0 | Apache-2.0 | BSD-3-Clause | mainly AGPL-3.0 |
| robots.txt | always on | [optional](https://crawlee.dev/python/docs/guides/respect-robots-txt-file), off by default in 1.11 | [setting](https://docs.scrapy.org/en/latest/topics/settings.html#robotstxt-obey), on in new projects | [on by default](https://github.com/firecrawl/firecrawl#readme) |
| JavaScript pages | no | yes, with Playwright | with add-ons | yes |
| Proxy rotation | no, by choice | yes | with add-ons | see its documentation |
| Resume a crawl | yes | [yes](https://crawlee.dev/python/docs/examples/resuming-paused-crawl) | [yes, with `JOBDIR`](https://docs.scrapy.org/en/latest/topics/jobs.html) | see its documentation |
| Switch between providers | yes, for search | not its purpose | not its purpose | not its purpose |
| Large scale | no, 1 page at a time | yes | yes | yes |

- Choose **Crawlee** for JavaScript pages or a custom crawler in Python.
- Choose **Scrapy** for large and structured extraction.
- Choose **Firecrawl** for a managed API with rich Markdown.
- Choose **AION Crawler** for a small, polite tool with a backup for search.

Sources read in December 2026: the linked pages, and the code of Crawlee 1.11.8 for its default value.

## What is tested and what is not

- Tested: Windows 11 with Python 3.12, 115 offline tests, and real calls to example.com, books.toscrape.com, quotes.toscrape.com, learn.microsoft.com and rssboard.org.
- Tested by GitHub Actions on each change: the offline tests, on Linux, macOS and Windows, with Python 3.10 and 3.12. On Linux and macOS, no real web call has been made yet.
- Not tested: the real Firecrawl and Apify services. Their backends are tested with simulated answers only.

Known limits:

- The cache does not expire. Delete `storage/cache/` to read a page again.
- `feed` and `sitemap` have one backend, so they have no failover.
- A response larger than 10 MB is stopped, before and after decompression. Set `[limits] response_mb` in `config.toml`, from 1 to 100.
- Private addresses in a URL are refused, but a public name that points to a private address is not detected. Do not offer this tool as a service to people you do not trust.
- If robots.txt redirects to another host name, the answer is a refusal. Give the final address, for example with `www.`.

## Roadmap

- Cache expiry.
- A second search backend without a key.
- A crawl that starts from the sitemap.
- A contact address in the User-Agent, chosen by each user.
- Public GitHub search and video metadata, two things that Agent-Reach already does.

## Author

Created by **Sam AION**.

- TikTok: https://www.tiktok.com/@sam.aion
- Instagram: https://www.instagram.com/sam.aionn/

## License

[Apache-2.0](LICENSE). Keep the [`NOTICE`](NOTICE) file when you redistribute. Third-party tools are listed in [`CREDITS.md`](CREDITS.md). To cite the project, use [`CITATION.cff`](CITATION.cff). The AION name and the logo in [`docs/logo.svg`](docs/logo.svg) are not covered by this license.
