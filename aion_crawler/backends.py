import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from .feeds import announced_feed, parse_feed, parse_sitemap
from .model import Failure, Kind, Page
from .store import fingerprint
from .web import (challenge, check_reply, check_status, check_target, clean, domain_key, page_from_html,
                  public_url, retry_after)

# Un index de plans de site peut en citer des milliers. Après 10 fichiers lus, la liste est dite tronquée.
MAX_SITEMAPS = 10


def json_reply(response, *, replay=True):
    check_status(response.status_code, replay=replay, wait=retry_after(response.headers.get("Retry-After", "")))
    try:
        return response.json()
    except ValueError:
        raise Failure(Kind.PERMANENT, "unreadable API answer") from None


def search_results(items) -> list[dict]:
    if not isinstance(items, list):
        raise Failure(Kind.PERMANENT, "unknown result format")
    results = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        try:
            url = public_url(item["url"])
            check_target(url, "search")
        except Failure:
            continue
        extract = " ".join(str(item.get("description") or item.get("text") or "").split())
        results[url] = {"url": url, "title": clean(" ".join(str(item.get("title") or "").split())),
                        "excerpt": clean(extract)[:400]}
    return list(results.values())


class HttpSimple:
    """Lecture locale avec httpx et BeautifulSoup.

    Elle ne passe jamais la main : toute panne qu'elle voit vient du site ou du réseau local.
    Une autre voie n'y changerait rien, ou contournerait la limite du site.

    Elle ne cherche pas : l'API de recherche de Wikipédia est sous /w/, que le robots.txt
    de fr.wikipedia.org interdit. Une voie qui ne peut pas respecter robots.txt ne sert pas.
    """

    name = "http_simple"
    missing = enable = ""

    def __init__(self, web):
        self.web = web

    def available(self) -> bool:
        return True

    def fetch(self, url: str) -> Page:
        url, response = self.web.download(url, self.name)
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower().strip()
        if content_type == "text/plain":
            text = clean(response.text).strip()
            if not text:
                raise Failure(Kind.PERMANENT, "page without public text")
            return Page(url, "", text, [])
        if content_type not in {"text/html", "application/xhtml+xml", ""}:
            raise Failure(Kind.PERMANENT, "unsupported page format")
        return page_from_html(url, response.content)

    crawl = fetch

    def feed(self, url: str, limit: int) -> dict:
        """Lit un flux RSS ou Atom, ou le premier flux annoncé par une page HTML."""
        final, response = self.web.download(url, self.name)
        if re.match(rb"\s*<(?:!doctype\s+html|html)", response.content.removeprefix(b"\xef\xbb\xbf"), re.I):
            soup = BeautifulSoup(response.content, "html.parser")
            if challenge(soup):
                raise Failure(Kind.REFUSAL, "challenge page", domain=domain_key(final))
            final, response = self.web.download(announced_feed(soup, final), self.name)
        return parse_feed(response.content, final, limit, self.web.max_bytes)

    def sitemap(self, url: str, limit: int) -> dict:
        """Liste les pages d'un plan de site. L'adresse d'une page suffit : robots.txt annonce le plan."""
        if urlsplit(url).path.lower().endswith((".xml", ".xml.gz")):
            waiting = [url]
        else:
            waiting = self.web.sitemaps(url, self.name)
        seen = set()
        pages = {}
        problem = None
        while waiting and len(seen) < MAX_SITEMAPS and len(pages) < limit:
            source = waiting.pop(0)
            if source in seen:
                continue
            seen.add(source)
            try:
                _, response = self.web.download(source, self.name)
                index, entries = parse_sitemap(response.content, self.web.max_bytes)
            except Failure as error:
                if error.domain:
                    raise
                problem = problem or error
                continue
            if index:
                waiting.extend(entry["url"] for entry in entries)
            else:
                pages.update((entry["url"], entry) for entry in entries)
        if problem and not pages:
            raise problem
        items = [{"url": entry["url"], "title": "", "excerpt": "", "date": entry["date"]}
                 for entry in pages.values()]
        return {"results": items[:limit], "truncated": bool(waiting or problem or len(items) > limit)}


# Lance Agent-Reach par son Python. Le dossier courant sort du chemin de recherche des modules.
LAUNCH = ("import sys; sys.path[:] = [path for path in sys.path if path]; "
          "from agent_reach.cli import main; sys.exit(main())")


def launcher_pythons(launcher: Path) -> list[Path]:
    """Les Python cités par un lanceur .cmd ou .bat. Le lanceur est lu, jamais exécuté."""
    try:
        text = launcher.read_text(encoding="utf-8", errors="replace")[:20_000]
    except OSError:
        return []
    found = re.findall(r'"([^"\r\n]*python[\d.]*\.exe)"|([^\s"]*python[\d.]*\.exe)', text, re.I)
    return [Path(os.path.expandvars((quoted or bare).replace("%~dp0", str(launcher.parent) + os.sep)))
            for quoted, bare in found]


def agent_reach_commands() -> list[list[str]]:
    """Les façons de lancer Agent-Reach, dans l'ordre d'essai. Aucune ne passe par cmd.exe.

    1. Le Python donné par AION_AGENT_REACH_PYTHON.
    2. Le Python courant, si le paquet agent_reach y est installé.
    3. Le Python du lanceur trouvé dans le PATH : cité dans un .cmd, ou voisin de l'exécutable.
    4. L'exécutable lui-même.
    """
    pythons = []
    direct = []
    chosen = os.environ.get("AION_AGENT_REACH_PYTHON", "").strip()
    if chosen:
        pythons.append(Path(chosen).expanduser())
    if importlib.util.find_spec("agent_reach"):
        pythons.append(Path(sys.executable))
    found = shutil.which("agent-reach")
    if found:
        launcher = Path(found)
        if launcher.suffix.lower() in {".cmd", ".bat"}:
            # cmd.exe interprète les arguments : une requête pourrait y lancer une commande.
            pythons.extend(launcher_pythons(launcher))
        else:
            pythons.extend(launcher.resolve().parent / name for name in ("python.exe", "python3", "python"))
            direct.append([str(launcher)])
    commands = [[str(path), "-c", LAUNCH] for path in dict.fromkeys(pythons) if path.is_file()]
    return commands + direct


class AgentReach:
    """Recherche web sans compte ni clé, par le moteur `exa` d'Agent-Reach.

    Le moteur est nommé dans chaque appel. Agent-Reach ne peut donc pas choisir une voie
    qui passe par un navigateur ou par un compte.
    """

    name = "agent_reach"
    engine = "exa"
    missing = "Agent-Reach was not found"
    enable = ("Install Agent-Reach 1.6 or newer (https://github.com/Panniantong/agent-reach). If it is installed "
              "elsewhere, set AION_AGENT_REACH_PYTHON to the Python interpreter that runs it.")

    def __init__(self):
        self.command = None

    def _run(self, *args):
        allowed = {"path", "pathext", "systemroot", "windir", "comspec", "temp", "tmp", "userprofile", "home"}
        env = {key: value for key, value in os.environ.items() if key.lower() in allowed}
        env["PYTHONUTF8"] = "1"
        return subprocess.run([*self.command, *args], env=env, capture_output=True, stdin=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace", timeout=25, check=False)

    def _can_search(self) -> bool:
        """Lit la liste des voies d'Agent-Reach, sans réseau. Vrai si la recherche web sans compte y est."""
        try:
            channels = json.loads(self._run("channels").stdout)["channels"]
            actions = next(channel for channel in channels if channel["name"] == "web")["actions"]
            return any(action["name"] == "search" and self.engine in action["backends"] for action in actions)
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, StopIteration):
            return False

    def available(self) -> bool:
        for command in agent_reach_commands():
            self.missing = "Agent-Reach was found, but it does not start or has no account-free web search"
            self.command = command
            if self._can_search():
                return True
        self.command = None
        return False

    def search(self, query: str) -> list[dict]:
        try:
            completed = self._run("web", "search", "--backend", self.engine, "--limit", "10", "--timeout", "18",
                                  "--", query)
        except subprocess.TimeoutExpired:
            raise Failure(Kind.TRANSIENT, "Agent-Reach timeout") from None
        except OSError:
            # L'outil local ne se lance plus : panne de la machine, la voie suivante prend le relais.
            raise Failure(Kind.MACHINE, "Agent-Reach does not start") from None
        try:
            data = json.loads(completed.stdout)
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            if completed.returncode != 0:
                raise Failure(Kind.MACHINE, "Agent-Reach stopped without an answer") from None
            raise Failure(Kind.PERMANENT, "unreadable Agent-Reach output") from None
        if data.get("ok") is True and data.get("backend") == self.engine:
            return search_results(data.get("items"))
        error = data.get("error") or {}
        code = error.get("code") if isinstance(error, dict) else None
        if code in {"BAD_INPUT", "NEED_SETUP"}:
            # Cette version n'offre pas, ou plus, la recherche sans compte : la voie suivante prend le relais.
            raise Failure(Kind.PERMANENT, "Agent-Reach has no account-free search", unavailable=True)
        if code in {"PLATFORM_BLOCKED", "NEED_LOGIN"}:
            kind = Kind.REFUSAL if code == "PLATFORM_BLOCKED" else Kind.ACCESS
            raise Failure(kind, "Agent-Reach public access refused")
        if code in {"RATE_LIMITED", "BUSY"}:
            raise Failure(Kind.QUOTA, "Agent-Reach limit reached")
        if code in {"TIMEOUT", "UPSTREAM_BROKEN"}:
            raise Failure(Kind.TRANSIENT, "Agent-Reach service interrupted")
        raise Failure(Kind.PERMANENT, "unknown Agent-Reach answer")


class Firecrawl:
    name = "firecrawl"
    missing = "FIRECRAWL_API_KEY is not set"
    enable = "Set the environment variable FIRECRAWL_API_KEY (Firecrawl account needed)."

    def __init__(self, web):
        self.web = web

    def available(self) -> bool:
        return bool(os.environ.get("FIRECRAWL_API_KEY", "").strip())

    def search(self, query: str) -> list[dict]:
        response = self.web.request("POST", "https://api.firecrawl.dev/v2/search",
                                    headers={"Authorization": "Bearer " + os.environ["FIRECRAWL_API_KEY"]},
                                    json={"query": query, "sources": ["web"], "limit": 10, "highlights": False})
        data = json_reply(response)
        if isinstance(data, dict) and data.get("success") is True and isinstance(data.get("data"), dict):
            return search_results(data["data"].get("web"))
        raise Failure(Kind.PERMANENT, "unknown Firecrawl search format")


class Apify:
    name = "apify"
    missing = "APIFY_TOKEN is not set"
    enable = ("Only needed for social networks. Set the environment variable APIFY_TOKEN "
              "(Apify account needed).")
    endpoint = "https://api.apify.com/v2/actors/apify~cheerio-scraper/run-sync-get-dataset-items"

    def __init__(self, web):
        self.web = web

    def available(self) -> bool:
        return bool(os.environ.get("APIFY_TOKEN", "").strip())

    def fetch(self, url: str) -> Page:
        interval = self.web.robots(url, self.name)
        marker = self.web.store.storage / "apify" / f"{fingerprint(url)}.json"
        if self.web.store.read(marker, {}).get("uncertain"):
            raise Failure(Kind.ACCESS, "uncertain Apify run, check it by hand")
        self.web.pace(url, interval)
        self.web.store.write(marker, {"uncertain": True})
        response = self.web.request("POST", self.endpoint, replay=False, timeout=50,
                                    headers={"Authorization": "Bearer " + os.environ["APIFY_TOKEN"]},
                                    params={"timeout": 40, "limit": 1}, json=self._input(url))
        if response.status_code < 500 and response.status_code != 408:
            self.web.store.write(marker, {"uncertain": False})
        rows = json_reply(response, replay=response.status_code == 429)
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            raise Failure(Kind.REFUSAL, "Apify does not confirm a public page")
        row = rows[0]
        if row.get("url") != url:
            raise Failure(Kind.REFUSAL, "Apify changed the requested URL")
        status = row.get("status")
        html = row.get("html")
        if not isinstance(status, int):
            raise Failure(Kind.PERMANENT, "Apify gave no page status")
        if 300 <= status < 400:
            raise Failure(Kind.REFUSAL, "Apify redirect stopped")
        # Ce statut et ce corps viennent du site visé, lus par Apify.
        check_reply(url, status, html if isinstance(html, str) else "")
        if not isinstance(html, str):
            raise Failure(Kind.PERMANENT, "Apify gave no content")
        return page_from_html(url, html)

    crawl = fetch

    @staticmethod
    def _input(url: str) -> dict:
        # L'Acteur traite une seule URL vérifiée localement. Le moteur gère les liens.
        hooks = """[async (_context, options) => {
            options.followRedirect = false;
            options.useHeaderGenerator = false;
            options.http2 = false;
            options.insecureHTTPParser = false;
            options.retry = {limit: 0};
            options.throwHttpErrors = false;
            options.cookieJar = undefined;
            options.headers = {'User-Agent': 'AIONCrawler/0.1'};
            await new Promise(resolve => setTimeout(resolve, 1000));
        }]"""
        page = """async ({request, response, body}) => ({
            url: request.loadedUrl || request.url,
            status: response.statusCode,
            html: String(body).slice(0, 1000000)
        })"""
        return {"startUrls": [{"url": url}], "linkSelector": "", "maxPagesPerCrawl": 1,
                "maxResultsPerCrawl": 1, "maxConcurrency": 1, "maxRequestRetries": 0,
                "pageLoadTimeoutSecs": 15, "pageFunctionTimeoutSecs": 10,
                "respectRobotsTxtFile": True, "proxyConfiguration": {"useApifyProxy": False},
                "preNavigationHooks": hooks, "pageFunction": page}
