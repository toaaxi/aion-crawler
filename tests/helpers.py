"""Outils communs aux tests : horloge simulée, voies simulées, site simulé. Aucun accès au réseau."""

import json

from aion_crawler.backends import HttpSimple
from aion_crawler.engine import Engine
from aion_crawler.model import Page
from aion_crawler.web import Web, httpx

ROOT = "https://example.test/"
SITE = ("<html><head><title>Accueil</title></head><body><main>Texte "
        "<a href='/a'>a</a> <a href='/b'>b</a></main></body></html>")
CONFIG = '[chains]\nfetch = ["http_simple"]\nsearch = ["agent_reach"]\ncrawl = ["crawlee"]\n'


class Clock:
    def __init__(self):
        self.value = 10_000.0
        self.waits = []

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.value += seconds


class Backend:
    def __init__(self, name, results, calls):
        self.name = name
        self.results = iter(results)
        self.calls = calls

    def available(self):
        return True

    def fetch(self, url):
        self.calls.append((self.name, url))
        result = next(self.results)
        if isinstance(result, BaseException):
            raise result
        return result

    crawl = fetch
    search = fetch


def page(url=ROOT, links=None):
    return Page(url, "Titre", "Texte", links or [])


def lines(store, file):
    return [json.loads(line) for line in (store.output / f"{file}.jsonl").read_text(encoding="utf-8").splitlines()]


def streamed(handler):
    """Rend chaque réponse simulée en morceaux, comme un vrai réseau."""
    def reply(request):
        response = handler(request)
        if not response.is_stream_consumed:
            return response
        headers = [(key, value) for key, value in response.headers.items() if key != "content-length"]
        return httpx.Response(response.status_code, headers=headers, content=iter([response.content]))
    return reply


def service(setup, backends, handler=None, *, chains=None, jitter=lambda: 0):
    store, clock = setup

    def only_robots(request):
        assert request.url.path == "/robots.txt"
        return httpx.Response(200, text="User-agent: *\nDisallow:")

    client = httpx.Client(transport=httpx.MockTransport(streamed(handler or only_robots)))
    web = Web(store, client=client, clock=clock.now, sleep=clock.sleep)
    return Engine(store, web, backends, chains=chains, clock=clock.now, sleep=clock.sleep, jitter=jitter)


def site_handler(hits, status_a=403):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits.append(request.url.path)
        if request.url.path == "/a":
            return httpx.Response(status_a)
        return httpx.Response(200, text=SITE, headers={"Content-Type": "text/html"})
    return handler


def local_engine(setup, handler, backends=()):
    engine = service(setup, list(backends), handler)
    engine.backends["http_simple"] = HttpSimple(engine.web)
    return engine
