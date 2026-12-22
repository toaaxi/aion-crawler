import ipaddress
import math
import os
import re
import time
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, quote, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup
from protego import Protego

try:
    import httpx
except ModuleNotFoundError as error:
    if error.name != "httpx":
        raise
    import httpx2 as httpx

from .model import Failure, Kind, Page
from .store import Store, fingerprint

USER_AGENT = "AIONCrawler/0.1"
# Réseaux sociaux et leurs domaines courts ou de contenu : voie Apify seule.
SOCIAL = ("linkedin.com", "lnkd.in", "licdn.com", "instagram.com", "instagr.am", "cdninstagram.com",
          "tiktok.com", "facebook.com", "fb.com", "fb.me", "fb.watch", "messenger.com",
          "x.com", "twitter.com", "t.co", "threads.net", "threads.com")
KEYS = ("FIRECRAWL_API_KEY", "APIFY_TOKEN")
REDIRECTS = {301, 302, 303, 307, 308}
BLOCK_DAYS = 7
# Taille permise d'une réponse, compressée puis ouverte. Réglable dans config.toml.
MAX_BYTES = 10_000_000
# Plages IPv6 qui mènent à une adresse IPv4 (NAT64, 6to4, IPv4 compatible) ou au réseau du site (fec0::).
TUNNELS = tuple(ipaddress.ip_network(network) for network in
                ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "::/96", "fec0::/10"))
CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
AUTH_PARAM = re.compile(r"(?:^|[_-])(?:token|secret|password|signature|api[_-]?key|credential|auth|session)(?:$|[_-])", re.I)
LOGIN_PATH = re.compile(r"/(?:log[-_]?in|sign[-_]?in|connexion|checkpoint|captcha)(?:[/.]|$)", re.I)
CHALLENGE_TITLE = re.compile(r"^(?:just a moment|attention required|access denied|robot check|security check|captcha|vérification de sécurité)\b", re.I)
CHALLENGE_FORM = "#challenge-form, #cf-challenge-running, form[action*='captcha']"
CHALLENGE_SCAN = 512_000
LOGIN_TITLE = re.compile(r"^(?:log in|sign in|login|connexion|se connecter)(?:\b|$)", re.I)


def secret_values():
    return tuple(value for key in KEYS if (value := os.environ.get(key)))


def redact(value: str) -> str:
    for secret in secret_values():
        value = value.replace(secret, "[hidden]")
        value = value.replace(quote(secret, safe=""), "[hidden]")
    return value


def clean(value: str) -> str:
    """Un texte lu en ligne, sans clé ni caractère de contrôle : un terminal exécute ceux qui suivent \\x1b."""
    return redact(CONTROLS.sub("", value))


def numeric_host(host: str) -> bool:
    """Vrai pour une adresse IPv4 déguisée : 0x7f.0.0.1, 127.1 ou 0177.0.0.1. Le système sait la lire."""
    labels = host.lower().split(".")
    return bool(re.fullmatch(r"\d+|0x", labels[-1])) or any(re.fullmatch(r"0x[0-9a-f]+", label) for label in labels)


def public_url(value: str) -> str:
    try:
        if any(ord(char) < 33 for char in value) or "\\" in value:
            raise ValueError
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            raise ValueError
        url = httpx.URL(value).copy_with(fragment=None)
        host = url.host.rstrip(".")
        if not host or "%" in host or (url.port is not None and not 0 < url.port < 65536):
            raise ValueError
        # Laisse les noms DNS publics et les adresses globales explicites.
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if "." not in host or host.endswith((".localhost", ".local", ".internal", ".onion")):
                raise ValueError from None
            if numeric_host(host):
                raise ValueError from None
        else:
            if not address.is_global or address.is_multicast or any(address in network for network in TUNNELS):
                raise ValueError
        if redact(unquote(str(url))) != unquote(str(url)):
            raise ValueError
        if any(AUTH_PARAM.search(key) for key, _ in parse_qsl(parts.query, keep_blank_values=True)):
            raise ValueError
        if url.host != host:
            url = url.copy_with(host=host)
        if not parts.path:
            url = url.copy_with(raw_path=b"/" + (b"?" + url.query if url.query else b""))
        return str(url)
    except (ValueError, httpx.InvalidURL):
        raise Failure(Kind.REFUSAL, "a public URL without credentials is required") from None


def public_link(base: str, link: str) -> str:
    """Un lien lu dans une page, une redirection, un flux ou un robots.txt. Illisible (http://[zz]/) : refus, pas de plantage."""
    try:
        target = urljoin(base, link)
    except ValueError:
        raise Failure(Kind.REFUSAL, "a public URL without credentials is required") from None
    return public_url(target)


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").rstrip(".").lower()


def social_domain(url: str) -> str | None:
    host = host_of(url)
    return next((domain for domain in SOCIAL if host == domain or host.endswith("." + domain)), None)


def domain_key(url: str) -> str:
    """Le domaine qui compte pour la cadence et pour un refus de site."""
    return social_domain(url) or host_of(url).removeprefix("www.")


def local_time(seconds: float) -> str:
    # Passe par UTC : sous Windows, l'heure locale directe échoue sur une petite valeur.
    return datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def check_target(url: str, backend: str) -> None:
    if social_domain(url) and backend != "apify":
        raise Failure(Kind.REFUSAL, "this domain needs the Apify backend")
    if LOGIN_PATH.search(unquote(urlsplit(url).path)):
        raise Failure(Kind.REFUSAL, "login or challenge URL")


def retry_after(value: str) -> float:
    try:
        return max(0, int(value))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                return 0
            return max(0, (date - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0


def check_status(status: int, *, wait: float = 0, replay: bool = True, site: str = "") -> None:
    """Classe un statut HTTP.

    site : le domaine du site visé quand la réponse vient de lui. Vide pour l'API d'une voie.
    """
    if 200 <= status < 300:
        return
    reason = f"HTTP {status}"
    if site and status in {401, 402, 403, 451}:
        # Un 403 d'un site est un refus pour tout le site, sur toutes les voies.
        # Un 402 du site (accès payant, « pay per crawl ») est aussi un refus, jamais un quota.
        raise Failure(Kind.REFUSAL, reason, domain=site)
    if status in {401, 403, 407, 451}:
        raise Failure(Kind.ACCESS, reason)
    if status == 402:
        raise Failure(Kind.QUOTA, reason)
    if site and (status in {408, 425, 429} or 500 <= status < 600):
        # Le site ralentit ou tombe : nouveaux essais espacés, sans bascule ni disjoncteur.
        raise Failure(Kind.TRANSIENT, reason, replay=replay, wait=wait, switch=False)
    if status == 429 and not wait:
        # Un 429 d'une API sans Retry-After est un quota.
        raise Failure(Kind.QUOTA, reason)
    if status in {408, 425, 429} or 500 <= status < 600:
        raise Failure(Kind.TRANSIENT, reason, replay=replay, wait=wait)
    raise Failure(Kind.PERMANENT, reason)


def challenge(html) -> bool:
    """Vrai pour une page de vérification : CAPTCHA, « Just a moment », formulaire de défi."""
    if not isinstance(html, BeautifulSoup):
        html = BeautifulSoup(html[:CHALLENGE_SCAN], "html.parser")
    title = html.title.get_text(" ", strip=True) if html.title else ""
    return bool(CHALLENGE_TITLE.search(title) or html.select_one(CHALLENGE_FORM))


def check_reply(url: str, status: int, body, wait: float = 0) -> None:
    """Classe la réponse du site visé. Le corps se lit avant le statut."""
    if 200 <= status < 300:
        return
    if challenge(body):
        # Une page de défi en 503 ou en 429 reste un refus, jamais une panne.
        raise Failure(Kind.REFUSAL, "challenge page", domain=domain_key(url))
    check_status(status, wait=wait, site=domain_key(url))


def too_large(limit: int) -> Failure:
    return Failure(Kind.PERMANENT, f"response larger than {limit / 1_000_000:g} MB")


def decode_body(raw: bytes, encoding: str, limit: int) -> bytes:
    """Ouvre un corps gzip ou deflate sans jamais dépasser la limite en mémoire."""
    names = [name for part in encoding.split(",") if (name := part.strip().lower()) not in {"", "identity"}]
    if not names:
        return raw
    if len(names) > 1 or names[0] not in {"gzip", "x-gzip", "deflate"}:
        raise Failure(Kind.PERMANENT, "unsupported response compression")
    # 47 : en-tête gzip ou zlib. -15 : deflate brut, que certains serveurs envoient.
    for window in (47, -15):
        body = b""
        rest = raw
        try:
            while rest:
                opener = zlib.decompressobj(window)
                body += opener.decompress(rest, limit + 1 - len(body))
                if len(body) > limit:
                    raise too_large(limit)
                rest = opener.unused_data
        except zlib.error:
            if not body:
                continue
        return body
    raise Failure(Kind.PERMANENT, "unreadable compressed content")


class Web:
    def __init__(self, store: Store, *, client=None, clock=time.time, sleep=time.sleep, block_days=BLOCK_DAYS,
                 max_bytes=MAX_BYTES):
        self.store = store
        self.max_bytes = max_bytes
        self.clock = clock
        self.sleep = sleep
        self.client = client
        self.rules = {}
        self.rate_path = store.storage / "pace.json"
        self.last = store.read(self.rate_path, {})
        self.block_path = store.storage / "refused_domains.json"
        self.blocked = store.read(self.block_path, {})
        if not isinstance(self.blocked, dict):
            raise Failure(Kind.PERMANENT, "unreadable local state")
        self.block_seconds = block_days * 86400

    def blocked_until(self, domain: str) -> float:
        entry = self.blocked.get(domain)
        if entry is None:
            return 0
        try:
            return float(entry["time"]) + self.block_seconds
        except (TypeError, KeyError, ValueError):
            # Entrée abîmée : le refus reste, par prudence.
            return math.inf

    def check_domain(self, url: str) -> None:
        """Refuse un domaine qui a refusé l'accès, pendant la durée réglée dans config.toml."""
        domain = domain_key(url)
        if self.clock() < self.blocked_until(domain):
            entry = self.blocked[domain] if isinstance(self.blocked[domain], dict) else {}
            raise Failure(Kind.REFUSAL, f"domain refused since {str(entry.get('date', '?'))[:10]} "
                                        f"({entry.get('reason', 'refused by the site')})", domain=domain)

    def block(self, domain: str, reason: str) -> bool:
        """Note le domaine refusé, avec la date. Faux s'il est déjà refusé : la durée ne s'allonge pas."""
        if self.clock() < self.blocked_until(domain):
            return False
        self.blocked[domain] = {"date": local_time(self.clock()), "time": self.clock(), "reason": reason}
        self.store.write(self.block_path, self.blocked)
        return True

    def pace(self, url: str, interval=1.0) -> None:
        domain = domain_key(url)
        last = self.last.get(domain)
        if last is not None:
            remaining = interval - max(0, self.clock() - last)
            if remaining > 0:
                self.sleep(remaining)
        self.last[domain] = self.clock()
        self.store.write(self.rate_path, self.last)

    def request(self, method: str, url: str, *, backend=None, interval=1.0, replay=True, timeout=15, **kwargs):
        """backend : nom de la voie quand la requête vise le site lui-même. None pour l'API d'une voie."""
        if backend is not None:
            # Avant toute requête vers un site, redirections comprises : domaine social, connexion, domaine refusé.
            check_target(url, backend)
            self.check_domain(url)
        self.pace(url, interval)
        kwargs["headers"] = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate", **kwargs.get("headers", {})}
        try:
            if self.client is not None:
                self.client.cookies.clear()
                return self.receive(self.client, method, url, **kwargs)
            with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
                return self.receive(client, method, url, **kwargs)
        except httpx.RequestError as error:
            if "location header" in str(error).lower():
                # Selon la version de Python, httpx lit l'adresse de redirection avant nous.
                raise Failure(Kind.REFUSAL, "redirect to an invalid address") from None
            # Un délai dépassé du site parle du site : nouveaux essais, sans bascule ni disjoncteur.
            raise Failure(Kind.TRANSIENT, "network request interrupted", replay=replay,
                          switch=backend is None) from None

    def receive(self, client, method: str, url: str, **kwargs):
        """Lit la réponse par morceaux, et s'arrête dès qu'elle dépasse la taille permise."""
        with client.stream(method, url, **kwargs) as response:
            raw = bytearray()
            for chunk in response.iter_raw():
                raw += chunk
                if len(raw) > self.max_bytes:
                    raise too_large(self.max_bytes)
            body = decode_body(bytes(raw), response.headers.get("Content-Encoding", ""), self.max_bytes)
            # Le corps est ouvert : ces en-têtes ne le décrivent plus.
            stale = {"content-encoding", "content-length", "transfer-encoding"}
            headers = [(key, value) for key, value in response.headers.multi_items() if key.lower() not in stale]
            version = response.extensions.get("http_version", b"HTTP/1.1")
            return httpx.Response(response.status_code, headers=headers, content=body, request=response.request,
                                  extensions={"http_version": version})

    def robots(self, url: str, backend: str) -> float:
        check_target(url, backend)
        self.check_domain(url)
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        now = self.clock()
        cached = self.rules.get(origin)
        if cached is None or not 0 <= now - cached[0] < 86400:
            path = self.store.storage / "robots" / f"{fingerprint(origin)}.json"
            entry = self.store.read(path, None)
            if entry is None or not 0 <= now - entry["time"] < 86400:
                entry = {"time": now, "rules": self.read_robots(origin, backend)}
                self.store.write(path, entry)
            cached = (entry["time"], Protego.parse(entry["rules"]))
            self.rules[origin] = cached
        rules = cached[1]
        if not rules.can_fetch(url, USER_AGENT):
            raise Failure(Kind.REFUSAL, "robots.txt disallows this URL")
        delay = rules.crawl_delay(USER_AGENT) or 0
        rate = rules.request_rate(USER_AGENT)
        if rate and rate.requests > 0:
            delay = max(delay, rate.seconds / rate.requests)
        if not math.isfinite(delay) or delay > 60:
            raise Failure(Kind.REFUSAL, "robots.txt asks for a pace slower than the limit")
        return max(1.0, delay)

    def sitemaps(self, url: str, backend: str) -> list[str]:
        """Les plans de site annoncés par robots.txt, sinon l'adresse d'usage /sitemap.xml."""
        self.robots(url, backend)
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        found = []
        for link in self.rules[origin][1].sitemaps:
            try:
                found.append(public_link(origin, link))
            except (Failure, ValueError):
                continue
        return found or [origin + "/sitemap.xml"]

    def read_robots(self, origin: str, backend: str) -> str:
        url = origin + "/robots.txt"
        for _ in range(6):
            response = self.request("GET", url, backend=backend)
            if response.status_code in {404, 410}:
                return ""
            if response.status_code not in REDIRECTS:
                check_reply(url, response.status_code, response.content,
                            retry_after(response.headers.get("Retry-After", "")))
                prefix = response.text.lstrip()[:100].casefold()
                if prefix.startswith(("<!doctype html", "<html")) or len(response.content) > 512_000:
                    raise Failure(Kind.REFUSAL, "unreadable robots.txt")
                if redact(response.text) != response.text:
                    raise Failure(Kind.REFUSAL, "robots.txt contains a sensitive value")
                return response.text
            url = redirect(response, url)
            if host_of(url) != host_of(origin) or LOGIN_PATH.search(urlsplit(url).path):
                raise Failure(Kind.REFUSAL, "robots.txt redirects outside the domain")
        raise Failure(Kind.REFUSAL, "too many robots.txt redirects")

    def download(self, url: str, backend: str):
        for _ in range(6):
            interval = self.robots(url, backend)
            response = self.request("GET", url, backend=backend, interval=interval)
            if response.status_code not in REDIRECTS:
                check_reply(url, response.status_code, response.content,
                            retry_after(response.headers.get("Retry-After", "")))
                return url, response
            url = redirect(response, url)
        raise Failure(Kind.PERMANENT, "too many redirects")


def redirect(response, url: str) -> str:
    location = response.headers.get("Location")
    if not location:
        raise Failure(Kind.PERMANENT, "redirect without a destination")
    return public_link(url, location)


def page_from_html(url: str, html: bytes | str | BeautifulSoup) -> Page:
    soup = html if isinstance(html, BeautifulSoup) else BeautifulSoup(html, "html.parser")
    title = " ".join(soup.title.get_text(" ").split()) if soup.title else ""
    if challenge(soup):
        # Le site se défend contre les robots : refus pour tout le domaine.
        raise Failure(Kind.REFUSAL, "challenge page", domain=domain_key(url))
    if LOGIN_TITLE.search(title) or soup.select_one("input[type='password']"):
        # Une page derrière une connexion : refus pour cette URL seulement.
        raise Failure(Kind.REFUSAL, "login page")
    links = [tag["href"] for tag in soup.select("a[href]", limit=500)]
    for tag in soup.select("script, style, nav, header, footer, aside, noscript, template, [hidden]"):
        tag.decompose()
    main = soup.select_one("main, article, [role='main']") or soup.body or soup
    text = clean("\n".join(" ".join(line.split()) for line in main.stripped_strings))
    if not text:
        raise Failure(Kind.PERMANENT, "page without public text")
    return Page(url, clean(title), text, clean_links(url, links))


def clean_links(url: str, links: list[str]) -> list[str]:
    clean = {}
    for link in links:
        try:
            target = public_link(url, link)
            if not LOGIN_PATH.search(unquote(urlsplit(target).path)):
                clean[target] = None
        except (Failure, ValueError):
            continue
    return list(clean)
