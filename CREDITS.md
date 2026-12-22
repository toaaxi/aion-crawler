# Credits

AION Crawler relies on open source tools and on third-party services. This repository does not copy their source code. They are installed separately and keep their own licenses.

## Direct dependencies

| Package | License | Copyright | Role |
|---|---|---|---|
| [Beautiful Soup](https://www.crummy.com/software/BeautifulSoup/) (`beautifulsoup4`) | MIT | Leonard Richardson | text and links of an HTML page |
| [httpx2](https://pypi.org/project/httpx2/) | BSD-3-Clause | Encode OSS Ltd, Pydantic Services Inc. and contributors | HTTP requests |
| [Protego](https://github.com/scrapy/protego) | BSD-3-Clause | Protego developers | robots.txt |
| [tomli](https://github.com/hukkin/tomli), Python 3.10 only | MIT | Taneli Hukkinen | `config.toml` |
| [Crawlee for Python](https://github.com/apify/crawlee-python), optional | Apache-2.0 | 2023 Apify Technologies s.r.o. | the `crawl` command |
| [pytest](https://pytest.org), development only | MIT | Holger Krekel and others | tests |

The code also accepts [httpx](https://github.com/encode/httpx) (BSD-3-Clause, Encode OSS Ltd) when it is already installed.

The packages that these tools install carry permissive licenses (MIT, BSD, Apache-2.0, PSF-2.0) in the versions checked. These licenses are compatible with Apache-2.0.

## External tool

- [Agent-Reach](https://github.com/Panniantong/agent-reach), MIT license. The `search` command runs it as a separate program, if you installed it. It is not a Python dependency of this package.

## Third-party services

You use them with your own account, under their own terms.

- [Exa](https://exa.ai): answers the searches that go through Agent-Reach. It receives the query. No account needed.
- [Firecrawl](https://firecrawl.dev): backup for `search`. Key: `FIRECRAWL_API_KEY`.
- [Apify](https://apify.com): the only path for social networks, and used for nothing else. Token: `APIFY_TOKEN`. Actor used: `apify/cheerio-scraper`.

AION Crawler is an independent project. The owners of these tools and services do not sponsor or endorse it.
