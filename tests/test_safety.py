"""Adresses privées, domaines sociaux, taille des réponses, caractères de contrôle, et bascule avec les vraies voies."""

import gzip
import zlib

import pytest

from aion_crawler.backends import HttpSimple, search_results
from aion_crawler.crawlee_backend import Crawlee
from aion_crawler.engine import load_config
from aion_crawler.model import Failure, Kind
from aion_crawler.web import Web, decode_body, httpx, page_from_html, public_link, public_url
from helpers import CONFIG, ROOT, SITE, Backend, local_engine, page, service

PRIVATE = ["http://0x7f.0.0.1/", "http://0xa9.254.169.254/", "http://0X7F.1/", "http://127.0.0.0x1/", "http://127.1/",
           "http://0177.0.0.1/", "http://2130706433/", "http://exemple.1/", "http://127.0.0.1/", "http://169.254.169.254/",
           "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://[64:ff9b::7f00:1]/", "http://[64:ff9b:1::7f00:1]/",
           "http://[2002:7f00:1::]/", "http://[::7f00:1]/", "http://[fec0::1]/"]


def html(text, **headers):
    return httpx.Response(200, text=text, headers={"Content-Type": "text/html", **headers})


def redirect_to(target, hosts):
    def handler(request):
        hosts.append(request.url.host)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"Location": target})
    return handler


@pytest.mark.parametrize("target", PRIVATE)
def test_adresse_privee_refusee_en_direct_et_apres_redirection(setup, target):
    with pytest.raises(Failure) as error:
        public_url(target)
    assert error.value.kind == Kind.REFUSAL
    hosts = []
    engine = local_engine(setup, redirect_to(target, hosts))
    assert engine.run("fetch", ROOT)["failure_class"] == "refusal"
    assert set(hosts) == {"example.test"}


def test_adresse_publique_acceptee():
    for target in ("http://8.8.8.8/", "http://[2606:4700::1111]/", "https://0x.org/", "https://1.example.com/",
                   "https://3com.example/", "https://xn--bcher-kva.example/"):
        assert public_url(target) == target


@pytest.mark.parametrize("target", ["https://www.threads.com/@a", "https://fb.watch/abc", "https://www.messenger.com/t/a",
                                    "https://scontent.cdninstagram.com/x.jpg"])
def test_redirection_vers_un_reseau_social_jamais_lue(setup, target):
    hosts = []
    result = local_engine(setup, redirect_to(target, hosts)).run("fetch", ROOT)
    assert result["reason"] == "this domain needs the Apify backend"
    assert set(hosts) == {"example.test"}


def test_reponse_trop_grosse_arretee_en_route(setup):
    sent = []

    def endless():
        while True:
            sent.append(1)
            yield b"a" * 100_000

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=endless(), headers={"Content-Type": "text/html"})

    engine = local_engine(setup, handler)
    engine.web.max_bytes = 1_000_000
    assert engine.run("fetch", ROOT) == {"status": "failed", "failure_class": "permanent", "reason": "response larger than 1 MB"}
    # La lecture s'arrête au premier morceau de trop.
    assert len(sent) == 11


def test_bombe_de_decompression_arretee(setup):
    bomb = gzip.compress(b"a" * 50_000_000)
    assert len(bomb) < 100_000

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=iter([bomb]), headers={"Content-Type": "text/html", "Content-Encoding": "gzip"})

    assert local_engine(setup, handler).run("fetch", ROOT)["reason"] == "response larger than 10 MB"


def test_reponse_compressee_lue(setup):
    raw = SITE.encode()
    bare = zlib.compressobj(wbits=-15)
    for encoding, body in (("gzip", gzip.compress(raw)), ("deflate", zlib.compress(raw)),
                           ("deflate", bare.compress(raw) + bare.flush()), ("", raw),
                           ("gzip", gzip.compress(raw[:20]) + gzip.compress(raw[20:]))):
        assert decode_body(body, encoding, 1_000_000) == raw
    for encoding, body in (("br", raw), ("gzip, gzip", raw), ("gzip", b"pas du gzip")):
        with pytest.raises(Failure):
            decode_body(body, encoding, 1_000_000)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        assert request.headers["Accept-Encoding"] == "gzip, deflate"
        return httpx.Response(200, content=iter([gzip.compress(raw)]),
                              headers={"Content-Type": "text/html", "Content-Encoding": "gzip"})

    assert local_engine(setup, handler).run("fetch", ROOT)["pages"][0]["title"] == "Accueil"


def test_taille_reglable(setup, tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(CONFIG, encoding="utf-8")
    assert load_config(config)["max_bytes"] == 10_000_000
    config.write_text(CONFIG + "[limits]\nresponse_mb = 2\n", encoding="utf-8")
    assert load_config(config)["max_bytes"] == 2_000_000
    config.write_text(CONFIG + "[limits]\nresponse_mb = 0\n", encoding="utf-8")
    with pytest.raises(Failure):
        load_config(config)
    assert Web(setup[0]).max_bytes == 10_000_000


def test_caracteres_de_controle_retires(setup):
    danger = "a\x1b]0;pirate\x07b\x9b31mc\x00d\x7fe"
    expected = "a]0;pirateb31mcde"
    # Aussi quand la page les écrit en code HTML.
    result = page_from_html(ROOT, f"<title>{danger}\n suite</title><body><p>{danger}</p><p>&#27;[2J fin</p></body>")
    assert result.title == expected + " suite"
    assert "\x1b" not in result.text and result.text.startswith(expected + "\n") and result.text.endswith("[2J fin")
    [found] = search_results([{"url": ROOT, "title": danger, "description": danger}])
    assert (found["title"], found["excerpt"]) == (expected, expected)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=f"ligne\t{danger}\nfin", headers={"Content-Type": "text/plain; charset=utf-8"})

    assert local_engine(setup, handler).run("fetch", ROOT)["pages"][0]["text"] == f"ligne\t{expected}\nfin"


# La bascule, avec le vrai code des voies locales.
@pytest.mark.parametrize("status", ["connexion", 404, 429, 500, "image"])
def test_http_simple_ne_passe_jamais_la_main(setup, status):
    calls = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if status == "connexion":
            raise httpx.ConnectError("réseau coupé", request=request)
        if status == "image":
            return httpx.Response(200, content=b"x", headers={"Content-Type": "image/png"})
        return httpx.Response(status)

    engine = local_engine(setup, handler, [Backend("apify", [page()], calls)])
    for operation in ("fetch", "crawl"):
        assert engine.run(operation, ROOT)["status"] == "failed"
    assert calls == [] and "http_simple" not in engine.states


@pytest.mark.parametrize("trouble", ["absent", "en panne"])
def test_crawl_passe_de_crawlee_a_http_simple(setup, monkeypatch, trouble):
    crawlers = pytest.importorskip("crawlee.crawlers")
    if trouble == "absent":
        monkeypatch.setitem(__import__("sys").modules, "crawlee.crawlers", None)
    else:
        async def crash(self, *args, **kwargs):
            raise RuntimeError("panne interne")

        monkeypatch.setattr(crawlers.BeautifulSoupCrawler, "run", crash)

    def handler(request):
        return httpx.Response(404) if request.url.path == "/robots.txt" else html(SITE)

    engine = service(setup, [], handler)
    engine.backends |= {"crawlee": Crawlee(engine.web), "http_simple": HttpSimple(engine.web)}
    result = engine.run("crawl", ROOT, 1)
    assert result["status"] == "ok" and result["pages"][0]["backend"] == "http_simple"
    if trouble == "en panne":
        assert engine.states["crawlee"]["failures"] == 1


@pytest.mark.parametrize("target", ["http://256.1.1.1/", "http://[zz]/", None])
def test_redirection_illisible_refusee_sans_nouvel_essai(setup, target):
    """Sous Python 3.10, httpx lit l'adresse de redirection avant nous et lève sa propre erreur (cas None)."""
    hosts = []

    def handler(request):
        if target is None and request.url.path != "/robots.txt":
            hosts.append(request.url.host)
            raise httpx.RemoteProtocolError("Invalid URL in location header: bad.", request=request)
        return redirect_to(target, hosts)(request)

    result = local_engine(setup, handler).run("fetch", ROOT)
    assert result["failure_class"] == "refusal"
    assert set(hosts) == {"example.test"}


def test_lien_illisible_ne_plante_rien():
    with pytest.raises(Failure) as error:
        public_link(ROOT, "http://[zz]/")
    assert error.value.kind == Kind.REFUSAL
    assert public_link(ROOT, "/ok") == public_url(ROOT.rstrip("/") + "/ok")
