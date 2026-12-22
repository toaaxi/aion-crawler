import asyncio
import logging

from .model import Failure, Kind
from .web import page_from_html


class Crawlee:
    name = "crawlee"
    missing = "The optional package crawlee is not installed"
    enable = 'Run: python -m pip install -e ".[crawlee]"'

    def __init__(self, web):
        self.web = web

    def available(self) -> bool:
        try:
            from crawlee.crawlers import BeautifulSoupCrawler
        except (ImportError, OSError):
            return False
        return BeautifulSoupCrawler is not None

    def crawl(self, url):
        # Le moteur possède la file persistante. Crawlee analyse une page à la fois.
        try:
            return asyncio.run(self._crawl(url))
        except Failure:
            raise
        except Exception:
            # Crawlee lui-même est en panne, pas le site : http_simple prend le relais.
            raise Failure(Kind.MACHINE, "Crawlee stopped") from None

    async def _crawl(self, url):
        from crawlee import ConcurrencySettings, HttpHeaders
        from crawlee.crawlers import BeautifulSoupCrawler
        from crawlee.http_clients import HttpClient, HttpCrawlingResult
        from crawlee.storage_clients import MemoryStorageClient

        web = self.web
        errors = []

        class Response:
            def __init__(self, response):
                self.status_code = response.status_code
                self.headers = HttpHeaders(dict(response.headers))
                self.http_version = response.http_version
                self.content = response.content

            async def read(self):
                return self.content

        class PublicClient(HttpClient):
            def __init__(self):
                super().__init__(persist_cookies_per_session=False)

            async def crawl(self, request, **kwargs):
                try:
                    final, response = await asyncio.to_thread(web.download, request.url, Crawlee.name)
                except Failure as error:
                    errors.append(error)
                    raise
                request.loaded_url = final
                return HttpCrawlingResult(http_response=Response(response))

            async def send_request(self, *args, **kwargs):
                raise Failure(Kind.REFUSAL, "extra Crawlee request blocked")

            def stream(self, *args, **kwargs):
                raise Failure(Kind.REFUSAL, "extra Crawlee request blocked")

            async def cleanup(self):
                pass

        crawler = BeautifulSoupCrawler(
            parser="html.parser", http_client=PublicClient(), storage_client=MemoryStorageClient(),
            max_requests_per_crawl=1, max_request_retries=0, max_session_rotations=0,
            use_session_pool=False, retry_on_blocked=False, configure_logging=False,
            concurrency_settings=ConcurrencySettings(min_concurrency=1, max_concurrency=1, desired_concurrency=1),
        )
        pages = []

        @crawler.router.default_handler
        async def handler(context):
            try:
                pages.append(page_from_html(context.request.loaded_url or url, context.soup))
            except Failure as error:
                errors.append(error)
                raise

        @crawler.failed_request_handler
        async def failed(context, error):
            errors.append(error)

        logger = logging.getLogger("crawlee")
        level = logger.level
        logger.setLevel(logging.CRITICAL + 1)
        try:
            await crawler.run([url])
        finally:
            logger.setLevel(level)
        if pages:
            return pages[0]
        if errors and isinstance(errors[0], Failure):
            raise errors[0]
        if errors and isinstance(errors[0], (TimeoutError, asyncio.TimeoutError)):
            raise Failure(Kind.TRANSIENT, "Crawlee timeout")
        raise Failure(Kind.PERMANENT, "Crawlee returned no page", unavailable=True)
