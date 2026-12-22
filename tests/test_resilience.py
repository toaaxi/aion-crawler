"""Bascule, retour au principal, reprise, file des échecs et diagnostic. Tout est simulé, hors réseau."""

import json

import pytest

from aion_crawler.__main__ import main, render
from aion_crawler.backends import Apify, Firecrawl, HttpSimple
from aion_crawler.doctor import diagnose
from aion_crawler.model import Failure, Kind
from aion_crawler.replay import Replay
from aion_crawler.web import httpx
from helpers import ROOT, SITE, Backend, lines, local_engine, page, service

FOUND = [{"url": ROOT, "title": "", "excerpt": ""}]
CHAIN = {"fetch": ("http_simple", "apify"), "search": ("agent_reach", "firecrawl"), "crawl": ("crawlee", "http_simple")}


def no_network(request):
    pytest.fail("aucune requête attendue")


def answer(operation, number):
    return FOUND if operation == "search" else page(f"{ROOT}{number}")


def way(result):
    return result.get("backend") or result["pages"][0]["backend"]


@pytest.mark.parametrize("kind", [Kind.TRANSIENT, Kind.QUOTA, Kind.MACHINE])
@pytest.mark.parametrize("operation", ["fetch", "search", "crawl"])
def test_bascule_puis_retour_pour_chaque_commande(setup, operation, kind):
    first, second = CHAIN[operation]
    calls = []
    error = Failure(kind, "panne simulée")
    # Un échec transitoire a droit à 3 nouveaux essais. Un quota ou une panne de la machine, à aucun.
    tries = 4 if kind == Kind.TRANSIENT else 1
    primary = Backend(first, [error] * (3 * tries + 1) + [answer(operation, 5)], calls)
    backup = Backend(second, [answer(operation, number) for number in range(5)], calls)
    engine = service(setup, [primary, backup])

    def run(number):
        calls.clear()
        return way(engine.run(operation, f"{ROOT}{number}", 1)), [name for name, _ in calls].count(first)

    # Bascule : la voie principale tombe 3 fois, le secours répond à chaque fois.
    assert [run(number) for number in range(3)] == [(second, tries)] * 3
    # Disjoncteur ouvert : la voie principale n'est plus appelée.
    assert run(3) == (second, 0)
    # Contrôle de santé raté après 10 minutes : un seul appel, puis 10 minutes de pause de plus.
    setup[1].sleep(600)
    assert run(4) == (second, 1)
    assert engine.paused_until(first) == setup[1].now() + 600
    # Contrôle de santé réussi : la voie redevient principale, le compteur revient à zéro.
    setup[1].sleep(600)
    assert run(5) == (first, 1)
    assert engine.states[first] == {"failures": 0, "open_until": 0}
    assert lines(setup[0], "log")[-1]["result"] == "health_ok"


def test_toutes_les_voies_en_pause_puis_retour(setup):
    quota = Failure(Kind.QUOTA, "quota simulé")
    calls = []
    engine = service(setup, [Backend("http_simple", [quota] * 3 + [page()], calls), Backend("apify", [quota] * 3, calls)])
    for _ in range(3):
        assert engine.run("fetch", ROOT)["failure_class"] == "quota"
    assert engine.run("fetch", ROOT)["reason"] == "circuit breaker open" and len(calls) == 6
    assert not engine.ready("fetch")
    setup[1].sleep(600)
    assert way(engine.run("fetch", ROOT)) == "http_simple"


def test_crawl_bascule_en_route_puis_revient(setup):
    names = ["a", "b", "c"]
    quota = Failure(Kind.QUOTA, "quota simulé")
    calls = []
    primary = Backend("crawlee", [page(links=[ROOT + name for name in names]), quota, page(ROOT + "b"), page(ROOT + "c")], calls)
    engine = service(setup, [primary, Backend("http_simple", [page(ROOT + "a")], calls)])
    result = engine.run("crawl", ROOT, 4)
    assert result["status"] == "ok"
    assert [row["backend"] for row in result["pages"]] == ["crawlee", "http_simple", "crawlee", "crawlee"]


def flaky_site(broken, hits):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits.append(request.url.path)
        if request.url.path in broken:
            return httpx.Response(broken[request.url.path], headers=broken.get("headers", {}))
        return httpx.Response(200, text=SITE, headers={"Content-Type": "text/html"})
    return handler


def test_retry_rejoue_une_panne_et_jamais_un_refus(setup):
    broken = {"/a": 503, "/absente": 404}
    hits = []
    handler = flaky_site(broken, hits)
    engine = local_engine(setup, handler)
    assert engine.run("fetch", ROOT + "a")["failure_class"] == "transient"
    assert engine.run("fetch", ROOT + "absente")["failure_class"] == "permanent"
    assert engine.run("fetch", "https://www.linkedin.com/in/x")["failure_class"] == "refusal"
    hits.clear()
    plan = Replay(engine).run(dry_run=True)
    assert [(row["url"], row["result"]) for row in plan["replays"]] == [(ROOT + "a", "to replay")]
    assert plan["never_replayed"] == {"permanent": 1, "refusal": 1} and hits == []
    broken.clear()
    # Une nouvelle exécution lit la file sur disque.
    result = Replay(local_engine(setup, handler)).run()
    assert result["status"] == "ok" and result["replays"][0]["result"] == "recovered"
    assert json.loads((setup[0].root / result["replays"][0]["file"]).read_text(encoding="utf-8"))["pages"]
    assert hits == ["/a"]
    again = Replay(local_engine(setup, handler)).run()
    assert again["replays"] == [] and again["status"] == "ok" and hits == ["/a"]


def test_retry_s_arrete_apres_3_reprises_et_se_rearme(setup):
    hits = []
    engine = local_engine(setup, flaky_site({"/a": 503}, hits))
    engine.run("fetch", ROOT + "a")
    for _ in range(3):
        assert Replay(engine).run()["replays"][0]["result"] == "failed"
    hits.clear()
    result = Replay(engine).run()
    assert result["status"] == "partial" and hits == []
    assert result["later"][0]["reason"] == "3 replays without success, run it by hand"
    engine.run("fetch", ROOT + "a")
    assert len(Replay(engine).run(dry_run=True)["replays"]) == 1


def test_retry_respecte_l_attente_et_un_domaine_refuse(setup):
    broken = {"/a": 429, "headers": {"Retry-After": "120"}}
    hits = []
    engine = local_engine(setup, flaky_site(broken, hits))
    assert engine.run("fetch", ROOT + "a")["failure_class"] == "transient" and hits == ["/a"]
    assert Replay(engine).run()["later"][0]["reason"] == "the service asked to wait"
    setup[1].sleep(120)
    broken["/b"] = 403
    assert engine.run("fetch", ROOT + "b")["failure_class"] == "refusal"
    hits.clear()
    later = Replay(engine).run()["later"]
    assert later[0]["reason"].startswith("domain refused") and hits == []


def test_retry_reprend_un_crawl_par_son_depart(setup):
    broken = {"/a": 503}
    hits = []
    handler = flaky_site(broken, hits)
    first = local_engine(setup, handler).run("crawl", ROOT, 3)
    assert first["status"] == "partial" and first["pending"] == 1
    assert lines(setup[0], "failures")[0]["start_url"] == ROOT
    broken.clear()
    hits.clear()
    result = Replay(local_engine(setup, handler)).run()
    assert result["replays"][0] | {"file": ""} == {"operation": "crawl", "url": ROOT, "result": "recovered", "file": ""}
    # Seule la page manquante est relue : les autres viennent du cache.
    assert hits == ["/a"]


def test_retry_attend_une_voie_prete(setup):
    quota = Failure(Kind.QUOTA, "quota simulé")
    engine = service(setup, [Backend("http_simple", [quota] * 3 + [page()], [])], chains={"fetch": ["http_simple"]})
    for _ in range(3):
        engine.run("fetch", ROOT)
    assert Replay(engine).run()["later"][0]["reason"] == "no backend ready"
    setup[1].sleep(600)
    assert Replay(engine).run()["replays"][0]["result"] == "recovered"


def test_doctor_dit_l_etat_et_jamais_la_cle(setup, monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "TEST-FIRECRAWL-KEY")
    quota = Failure(Kind.QUOTA, "quota simulé")
    engine = service(setup, [Backend("agent_reach", [quota] * 3, []), Backend("crawlee", [], [])], no_network)
    for made in (Firecrawl(engine.web), HttpSimple(engine.web), Apify(engine.web)):
        engine.backends[made.name] = made
    monkeypatch.setattr(Firecrawl, "search", lambda self, query: FOUND)
    for _ in range(3):
        engine.run("search", "exemple")
    engine.web.block("example.org", "HTTP 403")
    report = diagnose(engine)
    states = {row["backend"]: row["state"] for row in report["backends"]}
    assert states == {"agent_reach": "paused", "crawlee": "ready", "firecrawl": "ready",
                      "http_simple": "ready", "apify": "missing"}
    assert report["status"] == "ok" and report["refused_domains"][0]["domain"] == "example.org"
    for text in (render(report, "markdown"), render(report, "json")):
        assert "TEST-FIRECRAWL-KEY" not in text and "APIFY_TOKEN" in text
    setup[1].sleep(600)
    assert {row["backend"]: row["state"] for row in diagnose(engine)["backends"]}["agent_reach"] == "on trial"


def test_cli_doctor_et_retry_sur_un_dossier_neuf(tmp_path, capsys, monkeypatch):
    for key in ("FIRECRAWL_API_KEY", "APIFY_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("aion_crawler.backends.agent_reach_commands", lambda: [])
    assert main(["doctor", "--root", str(tmp_path)]) == 2
    out = capsys.readouterr().out
    assert "[ok] fetch" in out and "[ok] http_simple" in out and "[--] search" in out and "AION_AGENT_REACH_PYTHON" in out
    assert main(["retry", "--root", str(tmp_path)]) == 0
    assert "Nothing to replay." in capsys.readouterr().out
