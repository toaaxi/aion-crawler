# Architecture

How AION Crawler 0.1 works, and why. Everything a user can see is in English. Comments and docstrings in the code are in French.

## Files

| File | Role |
|---|---|
| `aion_crawler/__main__.py` | command line: the 7 commands and the Markdown or JSON output |
| `aion_crawler/engine.py` | failover engine: chains, retries, circuit breaker, cache, resume, failure queue |
| `aion_crawler/backends.py` | the backends `http_simple`, `agent_reach`, `firecrawl` and `apify` |
| `aion_crawler/crawlee_backend.py` | the backend `crawlee` (BeautifulSoupCrawler) |
| `aion_crawler/web.py` | web access and ethics: public URL check, robots.txt, pace, User-Agent, HTTP status, challenge pages |
| `aion_crawler/feeds.py` | RSS, Atom and sitemap parsing with the standard library |
| `aion_crawler/replay.py` | the `retry` command |
| `aion_crawler/doctor.py` | the `doctor` command |
| `aion_crawler/store.py` | disk: atomic JSON, JSONL logs, one-process lock |
| `aion_crawler/model.py` | failure classes (`Kind`), classified failure (`Failure`), page (`Page`) |
| `config.toml` | order of the backends, length of a refusal, size of a response |

## A backend

A backend is a class with:

- `name`, as written in `config.toml`
- `available()`: can it work on this machine?
- `missing` and `enable`: what `doctor` says when it cannot. Never a key.
- one method per operation: `fetch(url)`, `crawl(url)`, `search(query)`, `feed(url, limit)`, `sitemap(url, limit)`

A backend never retries. It raises a classified `Failure`, and the engine decides.

## Failure classes

| Class (`Kind`) | Meaning | Retries | Next backend |
|---|---|---|---|
| `transient` | temporary: timeout, 5xx, 429 with a delay | 3 | yes, if the backend is the cause |
| `quota` | 402 or 429 from the API of a backend | 0 | yes |
| `machine` | a local tool does not start, or the disk fails | 0 | yes |
| `permanent` | 404, unreadable content | 0 | no |
| `access` | a key is refused, or a human check is needed | 0 | no |
| `refusal` | the site or robots.txt says no | 0 | no |

The body is read before the status. A challenge page is a refusal, even with a 503 status.

`Failure.switch` is false when the target site is slow or down. Another backend can come from another IP address, and switching would work around the limit of the site. For the same reason, these failures do not open the circuit breaker.

Every failure that `http_simple` can see comes from the site or the local network, so it never hands over. In practice, failover applies to `search`, and to `crawl` when Crawlee is missing or fails. `apify` serves social networks only. `tests/test_safety.py` checks this with the real local backends.

## Failover and failback

1. Each failure of a backend adds 1 to its counter in `storage/backend_state.json`. The state survives a restart.
2. The third failure in a row opens the circuit breaker for 10 minutes. The backend is skipped.
3. After 10 minutes, one call without retries is the health check.
4. If it works, the counter returns to 0 and the backend is the main one again. If it fails, 10 more minutes.

`tests/test_resilience.py` checks this cycle with simulated backends, for a temporary failure, a quota and a machine failure.

## Refusals

- A robots.txt `Disallow`, or a login page: this URL only. A crawl continues with the other pages.
- 401, 402, 403, 451, or a challenge page: the whole host. It is written in `storage/refused_domains.json` with the date, and refused for 7 days by default, before the cache and before any request. A crawl of this site stops and returns the pages already read.

## Input safety

- `public_url` checks each URL, also after a redirect. It rejects private addresses, IPv4 in disguise (`0x7f.0.0.1`, `127.1`) and the IPv6 ranges that lead to IPv4. It does not resolve DNS names.
- `Web.receive` reads a response in chunks and stops at `[limits] response_mb`, before and after decompression.
- `clean` removes control characters, such as terminal escape codes, and masks keys in every text read online.

## Resume

The state of a crawl is in `storage/crawls/`. It is written after each page. The URL in progress stays in the queue until its result is saved, so a crash loses nothing. The same command continues the crawl. A crawl stays on the host of its start URL.

## The failure queue

`output/failures.jsonl` only grows. Each line keeps the URL, the start of the crawl and the limit. `storage/replays.json` remembers, per job, the last line already handled and the number of failed replays.

`retry` replays a job when all of these are true:

1. Its last failure is `transient`, `quota` or `machine`.
2. The delay asked by the service is over.
3. The host is not refused.
4. At least one backend is ready.
5. Fewer than 3 replays in a row have failed.

A search is not replayed: its query is not stored, for privacy.

## Finding Agent-Reach without `cmd.exe`

`cmd.exe` interprets its arguments, so a search query could start a command. A `.cmd` launcher is therefore read to find its Python interpreter, and never executed. The backend tries, in this order:

1. the interpreter in `AION_AGENT_REACH_PYTHON`
2. the current interpreter, if it has the `agent_reach` package
3. the interpreter named by the `.cmd` launcher, or next to the executable
4. the executable itself

It keeps the first one that answers `channels`, a command without network access. The `exa` engine is named in each call, so Agent-Reach cannot choose a path that opens a browser or an account. The subprocess receives a reduced environment, without any key.

## Crawlee without rotation

Crawlee can rotate sessions and imitate browsers. Here all of this is off: no session pool, no rotation, no retry when blocked. Its HTTP client is replaced by one that goes through `Web.download`, so robots.txt, the pace and the User-Agent apply. The engine keeps the queue.

## Apify without double runs

An Apify run can cost credits. Before the call, the engine writes an "uncertain" marker in `storage/apify/`. If the call is cut, the marker stays and the next attempt stops with the class `access`. Check the run in the Apify console, then delete the marker.

The actor is `apify/cheerio-scraper`, for one URL, without Apify Proxy, without redirects, with the honest User-Agent and `respectRobotsTxtFile`.

## Feeds and sitemaps

- Both go through `Web.download`, with the same rules as `fetch`.
- XML that declares an entity is rejected. The size limit is the one of a response.
- `sitemap` reads 10 files at most and says when the list is incomplete.
- Nothing is cached.

## Secrets

- Keys are read from `FIRECRAWL_API_KEY` and `APIFY_TOKEN` only.
- Their value is masked in every text that is printed or written.
- A URL or a query that contains a key is refused.
- The log stores a fingerprint of the target, not the URL. The failure queue stores the URL, because `retry` needs it.
