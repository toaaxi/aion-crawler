import json
from pathlib import Path

import pytest

from aion_crawler.__main__ import DEFAULT_ROOT, main
from aion_crawler.backends import AgentReach, Apify, Firecrawl, HttpSimple
from aion_crawler.crawlee_backend import Crawlee
from aion_crawler.engine import Engine, load_chains, load_config
from aion_crawler.model import Failure, Kind
from aion_crawler.store import Store, fingerprint
from aion_crawler.web import USER_AGENT, Web, check_reply, check_status, httpx, social_domain
from helpers import CONFIG, ROOT, SITE, Backend, lines, local_engine, page, service, site_handler


def test_repli_et_attentes_doublees(setup):
    calls = []
    error = Failure(Kind.TRANSIENT, "panne simulée")
    engine = service(setup, [Backend("http_simple", [error] * 4, calls), Backend("apify", [page()], calls)],
                     jitter=lambda: 0.25)
    result = engine.run("fetch", ROOT)
    assert result["pages"][0]["backend"] == "apify"
    assert calls == [("http_simple", ROOT)] * 4 + [("apify", ROOT)]
    assert setup[1].waits == [2.25, 4.25, 8.25]
    assert [row["attempts"] for row in lines(setup[0], "log") if row["backend"] == "http_simple"] == [1, 2, 3, 4]


def test_disjoncteur_sur_disque_et_retour_au_principal(setup):
    calls = []
    primary = Backend("http_simple", [Failure(Kind.QUOTA, "quota simulé")] * 3 + [page(ROOT + "six")], calls)
    backup = Backend("apify", [page(ROOT + name) for name in ("un", "deux", "trois", "quatre", "cinq")], calls)
    engine = service(setup, [primary, backup])
    for name in ("un", "deux", "trois"):
        assert engine.run("fetch", ROOT + name)["pages"][0]["backend"] == "apify"
    state = setup[0].read(setup[0].storage / "backend_state.json", {})["http_simple"]
    assert state["failures"] == 3
    assert state["open_until"] == setup[1].now() + 600
    engine = service(setup, [primary, backup])
    assert engine.run("fetch", ROOT + "quatre")["pages"][0]["backend"] == "apify"
    setup[1].sleep(599)
    assert engine.run("fetch", ROOT + "cinq")["pages"][0]["backend"] == "apify"
    setup[1].sleep(1)
    assert engine.run("fetch", ROOT + "six")["pages"][0]["backend"] == "http_simple"
    assert [name for name, url in calls if url.endswith(("quatre", "cinq", "six"))] == ["apify", "apify", "http_simple"]
    assert any(row["result"] == "health_ok" for row in lines(setup[0], "log"))


def test_refus_robots_termine_sans_repli(setup):
    calls = []

    def robots(request):
        assert request.url.path == "/robots.txt"
        assert request.headers["User-Agent"] == USER_AGENT
        return httpx.Response(200, text="User-agent: AIONCrawler\nDisallow: /priv*\nAllow: /prive/public$")

    engine = service(setup, [Backend("http_simple", [], calls), Backend("apify", [], calls)], robots)
    result = engine.run("fetch", ROOT + "prive")
    assert result["failure_class"] == "refusal"
    assert calls == []
    assert lines(setup[0], "failures")[0]["url"] == ROOT + "prive"


@pytest.mark.parametrize("kind", [Kind.ACCESS, Kind.REFUSAL, Kind.PERMANENT])
def test_arret_sans_repli_sur_erreur_terminale(setup, kind):
    calls = []
    engine = service(setup, [Backend("http_simple", [Failure(kind, "arrêt simulé")], calls), Backend("apify", [], calls)])
    assert engine.run("fetch", ROOT)["failure_class"] == kind.value
    assert calls == [("http_simple", ROOT)]


def test_file_des_echecs_apres_epuisement(setup):
    calls = []
    quota = Failure(Kind.QUOTA, "quota simulé")
    engine = service(setup, [Backend("http_simple", [quota], calls), Backend("apify", [quota], calls)])
    assert engine.run("fetch", ROOT)["status"] == "failed"
    [record] = lines(setup[0], "failures")
    assert record["failure_class"] == "quota" and record["target"] == fingerprint(ROOT)
    assert record["url"] == ROOT and record["time"] and record["backend"] == "engine"


def test_cache_persistant_et_fragments(setup):
    calls = []
    first = service(setup, [Backend("http_simple", [page()], calls)])
    second = service(setup, [])
    assert first.run("fetch", ROOT.rstrip("/"))["status"] == "ok"
    assert second.run("fetch", ROOT + "#section")["pages"][0]["text"] == "Texte"
    assert calls == [("http_simple", ROOT)]
    assert len(list((setup[0].storage / "cache").glob("*.json"))) == 1


def test_cache_revient_aux_regles_apres_expiration(setup):
    engine = service(setup, [Backend("http_simple", [page()], [])])
    assert engine.run("fetch", ROOT)["status"] == "ok"
    setup[1].sleep(86_400)
    engine = service(setup, [], lambda request: httpx.Response(200, text="User-agent: *\nDisallow: /"))
    assert engine.run("fetch", ROOT)["failure_class"] == "refusal"


def test_redirection_verifie_robots_et_cadence(setup):
    requests = []

    def handler(request):
        requests.append((str(request.url), setup[1].now()))
        assert request.headers["User-Agent"] == USER_AGENT
        assert "cookie" not in request.headers
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /secret", headers={"Set-Cookie": "id=test"})
        return httpx.Response(302, headers={"Location": "/secret"})

    engine = service(setup, [], handler)
    engine.backends["http_simple"] = HttpSimple(engine.web)
    assert engine.run("fetch", ROOT)["failure_class"] == "refusal"
    assert requests == [(ROOT + "robots.txt", 10_000), (ROOT, 10_001)]


def test_reprise_apres_coupure(setup):
    calls = []
    child = ROOT + "suite"
    first = service(setup, [Backend("crawlee", [page(links=[child]), KeyboardInterrupt()], calls)])
    with pytest.raises(KeyboardInterrupt):
        first.run("crawl", ROOT, 2)
    resumed = service(setup, [Backend("crawlee", [page(child)], calls)])
    result = resumed.run("crawl", ROOT, 2)
    assert result["status"] == "ok"
    assert [row["url"] for row in result["pages"]] == [ROOT, child]
    assert calls == [("crawlee", ROOT), ("crawlee", child), ("crawlee", child)]


def test_refus_social_avant_toute_requete_sans_apify(setup):
    calls = []

    def unexpected(request):
        pytest.fail("aucune requête attendue")

    engine = service(setup, [Backend("http_simple", [], calls)], unexpected)
    assert engine.run("fetch", "https://www.linkedin.com/company/example")["failure_class"] == "refusal"
    assert calls == []


def test_social_seulement_apify(setup):
    calls = []
    target = "https://www.facebook.com/example"
    engine = service(setup, [Backend("http_simple", [], calls), Backend("apify", [page(target)], calls)])
    assert engine.run("fetch", target)["pages"][0]["backend"] == "apify"
    assert calls == [("apify", target)]


def test_firecrawl_recherche_et_secret(setup, monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "TEST-FIRECRAWL-KEY")

    def handler(request):
        assert request.headers["Authorization"] == "Bearer TEST-FIRECRAWL-KEY"
        assert "scrapeOptions" not in json.loads(request.content)
        return httpx.Response(200, json={"success": True, "data": {"web": [
            {"url": ROOT, "title": "TEST-FIRECRAWL-KEY"}, {"url": "https://tiktok.com/x"},
        ]}})

    engine = service(setup, [], handler)
    engine.backends["firecrawl"] = Firecrawl(engine.web)
    result = engine.run("search", "exemple")
    assert result["results"] == [{"url": ROOT, "title": "[hidden]", "excerpt": ""}]
    assert "TEST-FIRECRAWL-KEY" not in json.dumps(lines(setup[0], "log"))


def test_agent_reach_nomme_son_moteur_sans_compte(setup, monkeypatch):
    from subprocess import CompletedProcess

    backend = AgentReach()
    monkeypatch.setattr(backend, "available", lambda: True)

    def run(*args):
        assert args[:4] == ("web", "search", "--backend", "exa")
        return CompletedProcess([], 1, '{"ok":false,"error":{"code":"BAD_INPUT"}}', "")

    monkeypatch.setattr(backend, "_run", run)

    def unexpected(request):
        pytest.fail("aucune requête attendue")

    engine = service(setup, [backend], unexpected)
    engine.backends["http_simple"] = HttpSimple(engine.web)
    assert engine.run("search", "exemple") == {"status": "failed", "failure_class": "permanent",
                                               "reason": "Agent-Reach has no account-free search"}


def test_apify_interruption_ne_relance_pas_un_acteur_incertain(setup, monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "TEST-APIFY-KEY")
    posts = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(404)
        posts.append(json.loads(request.content))
        assert request.headers["Authorization"] == "Bearer TEST-APIFY-KEY"
        raise httpx.ReadTimeout("coupure simulée", request=request)

    engine = service(setup, [], handler)
    engine.backends["apify"] = Apify(engine.web)
    assert engine.run("fetch", ROOT)["failure_class"] == "transient"
    assert engine.run("fetch", ROOT)["failure_class"] == "access"
    assert len(posts) == 1
    assert posts[0]["respectRobotsTxtFile"] and posts[0]["maxRequestRetries"] == 0
    assert posts[0]["linkSelector"] == "" and "followRedirect = false" in posts[0]["preNavigationHooks"]


def test_crawlee_utilise_transport_local(setup):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        assert request.headers["User-Agent"] == USER_AGENT
        return httpx.Response(200, text="<html><title>Test</title><body>Texte local</body></html>",
                              headers={"Content-Type": "text/html"})

    engine = service(setup, [], handler)
    backend = Crawlee(engine.web)
    if not backend.available():
        pytest.skip("option Crawlee absente")
    engine.backends["crawlee"] = backend
    result = engine.run("crawl", ROOT, 1)
    assert result["status"] == "ok" and result["pages"][0]["backend"] == "crawlee"


def test_403_du_site_est_un_refus_sans_repli(setup):
    calls = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(403)

    engine = service(setup, [Backend("apify", [page()], calls)], handler)
    engine.backends["http_simple"] = HttpSimple(engine.web)
    assert engine.run("fetch", ROOT)["failure_class"] == "refusal"
    assert calls == []


def test_429_du_site_attend_sans_basculer(setup):
    calls = []
    hits = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits.append(setup[1].now())
        return httpx.Response(429, headers={"Retry-After": "5"})

    engine = service(setup, [Backend("apify", [page()], calls)], handler)
    engine.backends["http_simple"] = HttpSimple(engine.web)
    result = engine.run("fetch", ROOT)
    assert result["failure_class"] == "transient"
    assert len(hits) == 4 and calls == []
    assert setup[1].waits[-3:] == [5, 5, 8]
    assert "http_simple" not in setup[0].read(setup[0].storage / "backend_state.json", {})


def test_429_d_une_api_sans_retry_after_est_un_quota():
    from aion_crawler.web import check_status

    with pytest.raises(Failure) as error:
        check_status(429)
    assert error.value.kind == Kind.QUOTA
    with pytest.raises(Failure) as error:
        check_status(429, wait=3)
    assert error.value.kind == Kind.TRANSIENT and error.value.switch


@pytest.mark.network
def test_reseau_example_com(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = Store(tmp_path)
    web = Web(store)
    engine = Engine(store, web, [HttpSimple(web)], chains={"fetch": ["http_simple"]})
    result = engine.run("fetch", "https://example.com")
    assert result["status"] == "ok" and "Example Domain" in result["pages"][0]["title"]


def test_cli_aide_et_config(capsys):
    with pytest.raises(SystemExit) as result:
        main(["--help"])
    assert result.value.code == 0
    out = capsys.readouterr().out
    assert "{fetch,search,crawl,feed,sitemap,retry,doctor}" in out and "--root" in out
    assert load_chains(DEFAULT_ROOT / "config.toml")["crawl"][0] == "crawlee"


# Point 1 : une voie qui ne peut pas respecter robots.txt ne sert pas.
def test_http_simple_ne_cherche_plus_sur_wikipedia(setup, tmp_path):
    assert not hasattr(HttpSimple, "search")
    assert "http_simple" not in load_chains(DEFAULT_ROOT / "config.toml")["search"]
    config = tmp_path / "config.toml"
    config.write_text(CONFIG.replace('search = ["agent_reach"]', 'search = ["agent_reach", "http_simple"]'),
                      encoding="utf-8")
    with pytest.raises(Failure) as error:
        load_chains(config)
    assert error.value.kind == Kind.PERMANENT

    def unexpected(request):
        pytest.fail("aucune requête attendue")

    engine = service(setup, [], unexpected)
    engine.backends["http_simple"] = HttpSimple(engine.web)
    assert engine.run("search", "exemple")["reason"] == "no backend available"


# Point 2 : un refus du site arrête le crawl et vaut pour tout le domaine.
@pytest.mark.parametrize("status", [401, 403, 451])
def test_refus_du_site_arrete_le_crawl_et_note_le_domaine(setup, status):
    hits = []
    handler = site_handler(hits, status)
    result = local_engine(setup, handler).run("crawl", ROOT, 5)
    assert result["status"] == "partial"
    assert [row["url"] for row in result["pages"]] == [ROOT]
    assert result["stopped"] == f"domain example.test refused (HTTP {status})"
    assert hits == ["/", "/a"]
    refused = setup[0].read(setup[0].storage / "refused_domains.json", {})["example.test"]
    assert refused["reason"] == f"HTTP {status}" and refused["date"].startswith("19")
    # Exécutions suivantes : refus sans aucune requête, cache compris.
    later = local_engine(setup, handler)
    assert later.run("fetch", ROOT)["failure_class"] == "refusal"
    assert later.run("fetch", ROOT + "b")["failure_class"] == "refusal"
    assert later.run("crawl", ROOT, 5)["failure_class"] == "refusal"
    assert hits == ["/", "/a"]
    # Après 7 jours (valeur par défaut), le domaine redevient lisible.
    setup[1].sleep(7 * 86400)
    assert later.run("fetch", ROOT + "b")["status"] == "ok"


def test_disallow_robots_reste_un_refus_par_url(setup):
    hits = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /a")
        hits.append(request.url.path)
        return httpx.Response(200, text=SITE, headers={"Content-Type": "text/html"})

    result = local_engine(setup, handler).run("crawl", ROOT, 5)
    assert [row["url"] for row in result["pages"]] == [ROOT, ROOT + "b"]
    assert result["status"] == "partial" and "stopped" not in result
    assert hits == ["/", "/b"]
    assert not (setup[0].storage / "refused_domains.json").exists()


def test_duree_du_refus_reglable(setup, tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(CONFIG, encoding="utf-8")
    assert load_config(config)["refusal_days"] == 7
    assert load_config(DEFAULT_ROOT / "config.toml")["refusal_days"] == 7
    config.write_text(CONFIG + "[refusal]\ndomain_days = 2\n", encoding="utf-8")
    assert load_config(config)["refusal_days"] == 2
    for bad in ("0", "true", '"7"', "400"):
        config.write_text(CONFIG + f"[refusal]\ndomain_days = {bad}\n", encoding="utf-8")
        with pytest.raises(Failure):
            load_config(config)
    store, clock = setup
    web = Web(store, clock=clock.now, sleep=clock.sleep, block_days=2)
    assert web.block("example.test", "HTTP 403") and not web.block("example.test", "HTTP 403")
    with pytest.raises(Failure) as error:
        web.check_domain(ROOT + "page")
    assert error.value.kind == Kind.REFUSAL and error.value.domain == "example.test"
    clock.sleep(2 * 86400)
    web.check_domain(ROOT + "page")


# Point 3 : un 5xx ou un délai du site attend, sans bascule ni disjoncteur.
@pytest.mark.parametrize("reply", ["503", "délai"])
def test_panne_du_site_ni_bascule_ni_disjoncteur(setup, reply):
    calls = []
    hits = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits.append(request.url.path)
        if reply == "délai":
            raise httpx.ReadTimeout("délai simulé", request=request)
        return httpx.Response(503, text="<html><title>Maintenance</title><body>Revenez plus tard</body></html>")

    result = local_engine(setup, handler, [Backend("apify", [page()], calls)]).run("fetch", ROOT)
    assert result["failure_class"] == "transient"
    assert len(hits) == 4 and calls == []
    assert setup[1].waits[-3:] == [2, 4, 8]
    assert "http_simple" not in setup[0].read(setup[0].storage / "backend_state.json", {})


def test_page_de_defi_en_503_est_un_refus(setup):
    calls = []
    hits = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits.append(request.url.path)
        return httpx.Response(503, text="<html><head><title>Just a moment...</title></head><body>Défi</body></html>")

    result = local_engine(setup, handler, [Backend("apify", [page()], calls)]).run("fetch", ROOT)
    assert result["failure_class"] == "refusal" and result["reason"] == "challenge page"
    assert hits == ["/"] and calls == []
    assert "example.test" in setup[0].read(setup[0].storage / "refused_domains.json", {})


def test_panne_de_l_api_d_une_voie_bascule_et_compte(setup, monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "TEST-FIRECRAWL-KEY")
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(503)

    calls = []
    found = [{"url": ROOT, "title": "", "excerpt": ""}]
    engine = service(setup, [Backend("agent_reach", [found], calls)], handler,
                     chains={"search": ["firecrawl", "agent_reach"]})
    engine.backends["firecrawl"] = Firecrawl(engine.web)
    result = engine.run("search", "exemple")
    assert result["backend"] == "agent_reach" and hosts == ["api.firecrawl.dev"] * 4
    assert setup[0].read(setup[0].storage / "backend_state.json", {})["firecrawl"]["failures"] == 1


def test_statuts_du_site_et_des_api():
    for status, site, kind, switch in ((503, "", Kind.TRANSIENT, True), (503, "example.test", Kind.TRANSIENT, False),
                                       (408, "example.test", Kind.TRANSIENT, False), (403, "", Kind.ACCESS, True)):
        with pytest.raises(Failure) as error:
            check_status(status, site=site)
        assert (error.value.kind, error.value.switch) == (kind, switch)
    with pytest.raises(Failure) as error:
        check_status(403, site="example.test")
    assert error.value.kind == Kind.REFUSAL and error.value.domain == "example.test"


# Point 4 : la racine ne dépend pas du dossier courant.
def test_racine_independante_du_dossier_courant(tmp_path, monkeypatch, capsys):
    import aion_crawler.__main__ as cli

    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    assert DEFAULT_ROOT == Path(cli.__file__).resolve().parent.parent
    assert (DEFAULT_ROOT / "config.toml").is_file()
    racine = tmp_path / "root"
    ailleurs = tmp_path / "ailleurs"
    racine.mkdir()
    ailleurs.mkdir()
    monkeypatch.chdir(ailleurs)
    assert main(["--format", "json", "--root", str(racine), "fetch", "https://fb.me/x"]) == 1
    assert json.loads(capsys.readouterr().out)["failure_class"] == "refusal"
    assert (racine / "output" / "failures.jsonl").is_file()
    # Sans --root : la racine vient du paquet, jamais du dossier courant.
    paquet = tmp_path / "paquet"
    paquet.mkdir()
    (paquet / "config.toml").write_text((DEFAULT_ROOT / "config.toml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(cli, "DEFAULT_ROOT", paquet)
    assert main(["crawl", "https://www.fb.me/x", "--max-pages", "1"]) == 1
    assert "Failed (refusal)" in capsys.readouterr().out
    assert (paquet / "output" / "failures.jsonl").is_file()
    assert list(ailleurs.iterdir()) == []
    # Paquet installé loin du projet : aucune écriture à côté du code.
    monkeypatch.setattr(cli, "DEFAULT_ROOT", ailleurs)
    assert main(["fetch", "https://example.com/"]) == 1
    assert "--root" in capsys.readouterr().out
    assert list(ailleurs.iterdir()) == []


# Point 5 : domaines sociaux courts, vérifiés avant toute requête, redirections comprises.
@pytest.mark.parametrize("target", ["https://lnkd.in/abc", "https://media.licdn.com/x.jpg", "https://fb.com/x",
                                    "https://fb.me/x", "https://instagr.am/p/x", "https://x.com/a",
                                    "https://twitter.com/a", "https://t.co/abc", "https://www.threads.net/@a",
                                    "https://www.threads.com/@a", "https://fb.watch/abc", "https://www.messenger.com/t/a",
                                    "https://scontent.cdninstagram.com/x.jpg"])
def test_domaines_sociaux_courts_sans_apify(setup, target):
    calls = []

    def unexpected(request):
        pytest.fail("aucune requête attendue")

    assert social_domain(target)
    engine = service(setup, [Backend("http_simple", [], calls)], unexpected)
    assert engine.run("fetch", target)["failure_class"] == "refusal"
    assert calls == []


def test_402_du_site_refus_sans_bascule_402_d_api_quota():
    # Un 402 du site visé (accès payant) ne doit jamais basculer vers une autre voie.
    with pytest.raises(Failure) as site:
        check_reply("https://exemple.test/page", 402, "<html><title>Paiement requis</title></html>")
    assert site.value.kind == Kind.REFUSAL and site.value.domain == "exemple.test"
    with pytest.raises(Failure) as api:
        check_status(402)
    assert api.value.kind == Kind.QUOTA


def test_redirection_vers_un_domaine_social_refusee_avant_la_requete(setup):
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"Location": "https://lnkd.in/abc"})

    engine = local_engine(setup, handler)
    result = engine.run("fetch", ROOT)
    assert result["failure_class"] == "refusal" and result["reason"] == "this domain needs the Apify backend"
    with pytest.raises(Failure):
        engine.web.request("GET", "https://www.fb.com/robots.txt", backend="http_simple")
    assert set(hosts) == {"example.test"}
    assert not (setup[0].storage / "refused_domains.json").exists()


# Classe « machine » (citée par AGENTS.md) : bascule, sans nouvel essai à l'identique.
def test_classe_machine_bascule_sans_nouvel_essai(setup, monkeypatch):
    assert "machine" in (DEFAULT_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    backend = AgentReach()
    monkeypatch.setattr(backend, "available", lambda: True)

    def crash(*args):
        raise OSError("exécutable absent")

    monkeypatch.setattr(backend, "_run", crash)
    calls = []
    found = [{"url": ROOT, "title": "", "excerpt": ""}]
    engine = service(setup, [backend, Backend("firecrawl", [found], calls)])
    result = engine.run("search", "exemple")
    assert result["backend"] == "firecrawl" and setup[1].waits == []
    assert setup[0].read(setup[0].storage / "backend_state.json", {})["agent_reach"]["failures"] == 1
    assert [row["failure_class"] for row in lines(setup[0], "log") if row["backend"] == "agent_reach"] == ["machine"]
