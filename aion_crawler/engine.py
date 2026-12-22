import random
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .model import Failure, Kind, Page
from .store import Store, fingerprint
from .web import BLOCK_DAYS, MAX_BYTES, domain_key, host_of, public_url, redact, social_domain

RETRIES = (2, 4, 8)
COOLDOWN = 600
# La bascule vaut seulement pour ces classes.
SWITCH = {Kind.TRANSIENT, Kind.QUOTA, Kind.MACHINE}
CHAINS = {
    "fetch": ["http_simple", "apify"],
    # http_simple ne cherche pas : l'API de Wikipédia est interdite par son robots.txt.
    "search": ["agent_reach", "firecrawl"],
    "crawl": ["crawlee", "http_simple", "apify"],
}
# Une seule voie sait lire un flux ou un plan de site. Rien à régler dans config.toml.
LISTS = {"feed": ["http_simple"], "sitemap": ["http_simple"]}


def load_config(path: Path) -> dict:
    """Lit config.toml : les chaînes de voies, la durée d'un refus en jours, la taille permise d'une réponse."""
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
        chains = data["chains"]
    except FileNotFoundError:
        return {"chains": CHAINS, "refusal_days": BLOCK_DAYS, "max_bytes": MAX_BYTES}
    except (ValueError, KeyError):
        raise Failure(Kind.PERMANENT, "unreadable config.toml") from None
    if not isinstance(chains, dict) or set(chains) != set(CHAINS):
        raise Failure(Kind.PERMANENT, "config.toml must define the three chains")
    for operation, names in chains.items():
        if (not isinstance(names, list) or not names or
                any(not isinstance(name, str) or name not in CHAINS[operation] for name in names) or
                len(names) != len(set(names))):
            raise Failure(Kind.PERMANENT, "backends in config.toml do not support the operation")
    refusal = data.get("refusal", {})
    days = refusal.get("domain_days", BLOCK_DAYS) if isinstance(refusal, dict) else None
    # Au moins un jour : le réglage change la durée du refus, jamais le refus lui-même.
    if isinstance(days, bool) or not isinstance(days, (int, float)) or not 1 <= days <= 365:
        raise Failure(Kind.PERMANENT, "refusal length in config.toml must be 1 to 365 days")
    limits = data.get("limits", {})
    size = limits.get("response_mb", MAX_BYTES / 1_000_000) if isinstance(limits, dict) else None
    if isinstance(size, bool) or not isinstance(size, (int, float)) or not 1 <= size <= 100:
        raise Failure(Kind.PERMANENT, "response size in config.toml must be 1 to 100 MB")
    return {"chains": chains, "refusal_days": days, "max_bytes": int(size * 1_000_000)}


def load_chains(path: Path) -> dict:
    return load_config(path)["chains"]


class Engine:
    def __init__(self, store: Store, web, backends, *, chains=None, clock=time.time,
                 sleep=time.sleep, jitter=lambda: random.uniform(0, 0.5)):
        self.store = store
        self.web = web
        self.backends = {backend.name: backend for backend in backends}
        self.chains = {**LISTS, **(CHAINS if chains is None else chains)}
        self.clock = clock
        self.sleep = sleep
        self.jitter = jitter
        self.state_path = store.storage / "backend_state.json"
        self.states = store.read(self.state_path, {})
        self.availability = {}

    def event(self, operation, target, backend, result, *, error=None, attempts=0, file="log", extra=None):
        record = {
            # Passe par UTC : sous Windows, l'heure locale directe échoue sur une petite valeur.
            "time": datetime.fromtimestamp(self.clock(), tz=timezone.utc).astimezone().isoformat(),
            "operation": operation, "target": fingerprint(target), "backend": backend,
            "failure_class": error.kind.value if error else None, "attempts": attempts, "result": result,
            "reason": error.reason if error else None,
            "wait": error.wait if error and error.wait else None,
        }
        self.store.append(file, record | (extra or {}))

    def attempt(self, operation, target, name, call, *, probe=False):
        delays = () if probe else RETRIES
        for index in range(len(delays) + 1):
            try:
                value = call()
            except Failure as error:
                retry = (error.kind == Kind.TRANSIENT and error.replay and index < len(delays)
                         and error.wait <= 60)
                self.event(operation, target, name, "retry" if retry else "failed",
                           error=error, attempts=index + 1)
                if not retry:
                    raise
                self.sleep(max(delays[index], error.wait) + self.jitter())
            else:
                self.event(operation, target, name, "health_ok" if probe else "success", attempts=index + 1)
                return value

    def _available(self, name):
        if name not in self.availability:
            backend = self.backends.get(name)
            self.availability[name] = bool(backend and backend.available())
        return self.availability[name]

    def paused_until(self, name) -> float:
        """L'heure de fin de pause d'une voie dont le disjoncteur est ouvert, sinon 0."""
        until = self.states.get(name, {}).get("open_until", 0)
        return until if until > self.clock() else 0

    def ready(self, operation, url="") -> bool:
        """Vrai si une voie au moins peut faire ce geste maintenant."""
        names = self.chains[operation]
        if url and social_domain(url):
            names = [name for name in names if name == "apify"]
        return any(self._available(name) and not self.paused_until(name) for name in names)

    def _save_health(self, name, previous, error=None):
        if error is None:
            state = {"failures": 0, "open_until": 0}
        elif error.kind in SWITCH and error.switch:
            # Seule une panne de la voie elle-même compte. Un 429, un 5xx ou un délai
            # dépassé du site parle du site : il n'ouvre pas le disjoncteur.
            count = previous.get("failures", 0) + 1
            state = {"failures": count, "open_until": self.clock() + COOLDOWN if count >= 3 else 0}
        else:
            return
        self.states[name] = state
        self.store.write(self.state_path, self.states)

    def _chain(self, operation, target, names, *options):
        last_error = Failure(Kind.PERMANENT, "no backend available")
        for name in names:
            if not self._available(name):
                self.event(operation, target, name, "unavailable")
                continue
            state = self.states.get(name, {})
            until = state.get("open_until", 0)
            if until > self.clock():
                last_error = Failure(Kind.TRANSIENT, "circuit breaker open", wait=until - self.clock())
                self.event(operation, target, name, "circuit_open", error=last_error)
                continue
            action = getattr(self.backends[name], operation)
            probe = bool(until or state.get("failures", 0))
            try:
                result = self.attempt(operation, target, name, lambda: action(target, *options), probe=bool(until))
            except Failure as error:
                self._save_health(name, state, error)
                if error.unavailable:
                    self.availability[name] = False
                elif error.kind not in SWITCH or error.wait > 60 or not error.switch:
                    # Bascule seulement pour une panne de la voie : transitoire, quota, machine.
                    raise
                last_error = error
            else:
                self._save_health(name, state)
                if probe and not until:
                    self.event(operation, target, name, "health_ok", attempts=1)
                return name, result
        raise last_error

    def _robots(self, operation, url, backend):
        self.attempt(operation, url, "robots", lambda: self.web.robots(url, backend))

    def _cache_path(self, url):
        return self.store.storage / "cache" / f"{fingerprint(url)}.json"

    def page(self, operation: str, url: str) -> Page:
        url = public_url(url)
        # Un domaine qui a refusé l'accès reste refusé, cache compris.
        self.web.check_domain(url)
        names = self.chains[operation]
        if social_domain(url):
            if "apify" not in names or not self._available("apify"):
                raise Failure(Kind.REFUSAL, "this domain needs the Apify backend, which is not available")
            names = ["apify"]
        policy = "apify" if social_domain(url) else "local"
        return self._noting_refusal(operation, url, lambda: self._page(operation, url, names, policy))

    def _noting_refusal(self, operation, url, call):
        try:
            return call()
        except Failure as error:
            if error.kind == Kind.REFUSAL and error.domain and self.web.block(error.domain, error.reason):
                # Refus du site (401, 403, 451, page de défi) : tout le domaine est noté, avec la date.
                self.event(operation, url, "engine", "domain_refused", error=error)
            raise

    def _page(self, operation, url, names, policy):
        self._robots(operation, url, policy)
        path = self._cache_path(url)
        saved = self.store.read(path, None)
        if saved is not None:
            page = Page(**saved)
            if page.url != url:
                self._robots(operation, page.url, page.backend)
            self.event(operation, url, page.backend, "cache")
            return page
        name, page = self._chain(operation, url, names)
        page.backend = name
        self.store.write(path, asdict(page))
        return page

    def failure(self, operation, target, error, *, limit=None, root=None):
        """Note l'arrêt. La file garde de quoi rejouer le geste : l'URL, la limite, le départ du crawl."""
        self.event(operation, target, "engine", "stopped", error=error)
        extra = {}
        if operation != "search":
            try:
                extra = {"url": public_url(target), "start_url": root or public_url(target), "limit": limit}
            except Failure:
                pass
        self.event(operation, target, "engine", "to_review", error=error, file="failures", extra=extra)

    def run(self, operation: str, value: str, limit: int = 10) -> dict:
        try:
            if operation == "search":
                query = value.strip()
                if not query or redact(query) != query:
                    raise Failure(Kind.REFUSAL, "empty or sensitive search query")
                name, items = self._chain(operation, query, self.chains[operation])
                return {"status": "ok", "backend": name, "operation": operation, "results": items}
            url = public_url(value)
            if operation == "crawl":
                return self.crawl(url, limit)
            if operation in LISTS:
                self.web.check_domain(url)
                name, found = self._noting_refusal(
                    operation, url, lambda: self._chain(operation, url, self.chains[operation], limit))
                return {"status": "ok", "backend": name, "operation": operation, **found}
            return {"status": "ok", "pages": [asdict(self.page(operation, url))]}
        except Failure as error:
            self.failure(operation, value, error, limit=limit)
            return {"status": "failed", "failure_class": error.kind.value, "reason": error.reason}

    def crawl(self, root, limit):
        # Un site qui a refusé l'accès n'est pas parcouru, même pour reprendre un crawl.
        self.web.check_domain(root)
        path = self.store.storage / "crawls" / f"{fingerprint(root)}.json"
        state = self.store.read(path, {"pending": [root], "pages": [], "refused": {}})
        pending = state["pending"]
        done = state["pages"]
        rejected = state["refused"]
        self.store.write(path, state)
        # La tête reste en attente jusqu'à l'écriture du résultat et des liens.
        tried = set()
        deferred = set()
        read = {}
        stop = None
        while pending and len(done) < limit and pending[0] not in tried and len(tried) < limit:
            url = pending[0]
            tried.add(url)
            try:
                page = self.page("crawl", url)
            except Failure as error:
                if url == root and not done:
                    raise
                self.failure("crawl", url, error, limit=limit, root=root)
                if error.kind == Kind.REFUSAL and error.domain == domain_key(root):
                    # Le site refuse l'accès : le crawl de ce site s'arrête. L'URL reste en tête de file.
                    stop = error
                    break
                if error.kind in {Kind.TRANSIENT, Kind.QUOTA, Kind.ACCESS, Kind.MACHINE}:
                    deferred.add(url)
                    pending.append(url)
                else:
                    # Un Disallow de robots.txt ou une page de connexion : refus de cette URL seulement.
                    rejected[url] = error.kind.value
            else:
                done.append(url)
                read[url] = page
                known = set(pending) | set(done) | set(rejected)
                pending.extend(link for link in page.links if link not in known and host_of(link) == host_of(root))
            pending.pop(0)
            self.store.write(path, state)
        pages, omitted = self._crawl_pages(done[:limit], read, root, limit)
        partial = bool(stop or rejected or deferred or omitted or (pending and len(done) < limit) or not pages)
        result = {"status": "partial" if partial else "ok", "pages": pages,
                  "pending": len(pending), "skipped": len(rejected) + omitted}
        if stop:
            result["stopped"] = f"domain {stop.domain} refused ({stop.reason})"
        return result

    def _crawl_pages(self, urls, read, root, limit):
        """Rend les pages lues pendant cette exécution, puis celles du cache des exécutions passées."""
        pages = []
        emitted = set()
        omitted = 0
        for url in urls:
            page = read.get(url)
            if page is None:
                try:
                    page = self.page("crawl", url)
                except Failure as error:
                    self.failure("crawl", url, error, limit=limit, root=root)
                    omitted += 1
                    continue
            if page.url not in emitted:
                pages.append(asdict(page))
                emitted.add(page.url)
        return pages, omitted
