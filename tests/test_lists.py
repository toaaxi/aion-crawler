"""Recherche par Agent-Reach, flux RSS ou Atom, plans de site. Tout est simulé, hors réseau."""

import gzip
import json
import os
from subprocess import CompletedProcess

import pytest

from aion_crawler import backends
from aion_crawler.backends import AgentReach, agent_reach_commands
from aion_crawler.model import Failure
from aion_crawler.feeds import parse_xml
from aion_crawler.web import httpx
from helpers import ROOT, local_engine

RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>Journal</title><link>https://example.test/</link>
<item><title>Un</title><link>https://example.test/un</link><description>&lt;p&gt;Bonjour &lt;b&gt;à tous&lt;/b&gt;&lt;/p&gt;</description>
<pubDate>Tue, 10 Jun 2025 08:00:00 GMT</pubDate></item>
<item><title>Local</title><link>http://127.0.0.1/secret</link></item>
<item><title>Deux</title><guid>https://example.test/deux</guid></item></channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><title>Atome</title>
<entry><title>Un</title><link rel="edit" href="/edit"/><link href="/un"/><updated>2025-06-10T08:00:00Z</updated>
<summary>Résumé</summary></entry></feed>"""
CHANNELS = {"channels": [{"name": "web", "actions": [{"name": "search", "backends": ["exa"]}]}]}


def site(files, hits=None):
    """Un site simulé : chemin -> contenu, ou statut HTTP."""
    def handler(request):
        if hits is not None:
            hits.append(request.url.path)
        found = files.get(request.url.path, 404)
        if isinstance(found, int):
            return httpx.Response(found)
        return httpx.Response(200, content=found if isinstance(found, bytes) else found.encode("utf-8"))
    return handler


def urlset(*names):
    rows = "".join(f"<url><loc>{ROOT}{name}</loc><lastmod>2025-06-10</lastmod></url>" for name in names)
    return f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>'


def index(*names):
    rows = "".join(f"<sitemap><loc>{ROOT}{name}</loc></sitemap>" for name in names)
    return f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</sitemapindex>'


def test_flux_rss(setup):
    result = local_engine(setup, site({"/rss": RSS})).run("feed", ROOT + "rss", 20)
    assert result["status"] == "ok" and result["title"] == "Journal"
    # L'adresse privée est écartée.
    assert result["results"] == [
        {"url": ROOT + "un", "title": "Un", "excerpt": "Bonjour à tous", "date": "2025-06-10T08:00:00+00:00"},
        {"url": ROOT + "deux", "title": "Deux", "excerpt": "", "date": ""}]


def test_flux_atom_annonce_par_une_page(setup):
    html = "<!doctype html><html><head><link rel='alternate' type='application/atom+xml' href='/atom'></head></html>"
    result = local_engine(setup, site({"/": html, "/atom": ATOM})).run("feed", ROOT, 20)
    assert result["results"] == [{"url": ROOT + "un", "title": "Un", "excerpt": "Résumé", "date": "2025-06-10T08:00:00Z"}]


def test_flux_garde_les_memes_regles(setup):
    hits = []
    engine = local_engine(setup, site({"/robots.txt": "User-agent: *\nDisallow: /rss", "/rss": RSS, "/ferme": 403}, hits))
    assert engine.run("feed", ROOT + "rss")["failure_class"] == "refusal" and hits == ["/robots.txt"]
    assert engine.run("feed", "https://www.tiktok.com/rss")["failure_class"] == "refusal" and hits == ["/robots.txt"]
    # Un refus du site vaut pour tout le domaine, comme pour une page.
    assert engine.run("feed", ROOT + "ferme")["failure_class"] == "refusal"
    assert engine.run("sitemap", ROOT)["reason"].startswith("domain refused")


def test_xml_dangereux_ou_illisible_refuse():
    bomb = '<!DOCTYPE x [<!ENTITY a "aaaa">]><rss>&a;</rss>'
    for content in (bomb.encode(), bomb.encode("utf-16"), b"pas du XML", b"\x1f\x8babime"):
        with pytest.raises(Failure):
            parse_xml(content)


def test_plan_de_site_annonce_par_robots(setup):
    files = {"/robots.txt": f"User-agent: *\nDisallow:\nSitemap: {ROOT}index.xml",
             "/index.xml": index("un.xml", "absent.xml", "deux.xml.gz"),
             "/un.xml": urlset("a", "b"), "/deux.xml.gz": gzip.compress(urlset("b", "c").encode())}
    result = local_engine(setup, site(files)).run("sitemap", ROOT + "page", 100)
    assert [row["url"] for row in result["results"]] == [ROOT + "a", ROOT + "b", ROOT + "c"]
    # Un plan manquant ne se cache pas.
    assert result["truncated"] is True and result["results"][0]["date"] == "2025-06-10"


def test_plan_de_site_par_defaut_et_limite(setup):
    hits = []
    engine = local_engine(setup, site({"/sitemap.xml": urlset("a", "b", "c")}, hits))
    result = engine.run("sitemap", ROOT, 2)
    assert len(result["results"]) == 2 and result["truncated"] is True
    assert hits == ["/robots.txt", "/sitemap.xml"]
    assert engine.run("sitemap", ROOT, 3)["truncated"] is False


def test_index_sans_fin_borne_a_10_fichiers(setup):
    hits = []
    names = [f"{number}.xml" for number in range(40)]
    files = {"/sitemap.xml": index(*names)} | {f"/{name}": index("sitemap.xml") for name in names}
    result = local_engine(setup, site(files, hits)).run("sitemap", ROOT, 100)
    assert result["truncated"] is True and len(hits) == 11


def fake_agent_reach(folder, monkeypatch, channels=CHANNELS):
    """Un faux Python d'Agent-Reach : il note ses arguments et rend une réponse fixe."""
    python = folder / "venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    calls = []

    def run(command, **options):
        calls.append(command)
        assert options.get("shell") is None and "APIFY_TOKEN" not in options["env"]
        if command[-1] == "channels":
            return CompletedProcess(command, 0, json.dumps(channels), "")
        items = [{"url": ROOT, "title": "Exemple", "text": "Un\n  extrait"}, {"url": "https://www.instagram.com/x"}]
        return CompletedProcess(command, 0, json.dumps({"ok": True, "backend": "exa", "items": items}), "")

    monkeypatch.setattr(backends.subprocess, "run", run)
    monkeypatch.setattr(backends.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(backends.shutil, "which", lambda name: None)
    monkeypatch.delenv("AION_AGENT_REACH_PYTHON", raising=False)
    monkeypatch.setenv("APIFY_TOKEN", "TEST-APIFY-KEY")
    return python, calls


@pytest.mark.skipif(os.name != "nt", reason="les lanceurs .cmd n'existent que sous Windows")
def test_agent_reach_lit_le_lanceur_cmd_sans_l_executer(setup, tmp_path, monkeypatch):
    python, calls = fake_agent_reach(tmp_path, monkeypatch)
    launcher = tmp_path / "agent-reach.cmd"
    launcher.write_text('@echo off\nREM agent-reach.exe est abîmé\n"%DOSSIER_TEST%\\venv\\Scripts\\python.exe" -c "x" %*\n',
                        encoding="utf-8")
    monkeypatch.setenv("DOSSIER_TEST", str(tmp_path))
    monkeypatch.setattr(backends.shutil, "which", lambda name: str(launcher))
    engine = local_engine(setup, site({}), [AgentReach()])
    question = 'a" & calc.exe & "'
    result = engine.run("search", question)
    assert result["results"] == [{"url": ROOT, "title": "Exemple", "excerpt": "Un extrait"}]
    assert all(command[0] == str(python) for command in calls)
    # La requête reste un seul argument, après « -- ».
    assert calls[-1][-2:] == ["--", question.strip()]


def test_agent_reach_par_variable_puis_par_voisin(tmp_path, monkeypatch):
    python, _ = fake_agent_reach(tmp_path, monkeypatch)
    assert agent_reach_commands() == []
    assert AgentReach().available() is False
    monkeypatch.setenv("AION_AGENT_REACH_PYTHON", str(python))
    assert [command[0] for command in agent_reach_commands()] == [str(python)]
    assert AgentReach().available() is True
    monkeypatch.delenv("AION_AGENT_REACH_PYTHON")
    launcher = python.parent / "agent-reach.exe"
    launcher.write_bytes(b"")
    monkeypatch.setattr(backends.shutil, "which", lambda name: str(launcher))
    # Le Python voisin passe avant l'exécutable, qui peut être abîmé.
    assert [command[0] for command in agent_reach_commands()] == [str(python.resolve()), str(launcher)]


def test_agent_reach_sans_recherche_publique_est_indisponible(tmp_path, monkeypatch):
    python, _ = fake_agent_reach(tmp_path, monkeypatch, {"channels": [{"name": "web", "actions": []}]})
    monkeypatch.setenv("AION_AGENT_REACH_PYTHON", str(python))
    backend = AgentReach()
    assert backend.available() is False
    assert "no account-free web search" in backend.missing
