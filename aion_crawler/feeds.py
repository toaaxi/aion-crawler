"""Lecture des flux RSS ou Atom et des plans de site (sitemap), avec la bibliothèque standard."""

import re
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from .model import Failure, Kind
from .web import MAX_BYTES, clean, decode_body, public_url, too_large

FEED_TYPES = {"application/rss+xml", "application/atom+xml"}


def parse_xml(content: bytes, max_bytes: int = MAX_BYTES):
    if content[:2] == b"\x1f\x8b":
        content = decode_body(content, "gzip", max_bytes)
    content = content.lstrip()
    if len(content) > max_bytes:
        raise too_large(max_bytes)
    # Une entité déclarée peut gonfler la mémoire. Un flux public n'en a pas besoin.
    if b"<!ENTITY" in content.replace(b"\0", b""):
        raise Failure(Kind.PERMANENT, "XML file with entities, rejected for safety")
    try:
        return ElementTree.fromstring(content)
    except (ElementTree.ParseError, ValueError, LookupError):
        raise Failure(Kind.PERMANENT, "no readable feed or sitemap at this address") from None


def local(node) -> str:
    """Le nom de la balise sans son espace de noms."""
    return node.tag.rsplit("}", 1)[-1].lower() if isinstance(node.tag, str) else ""


def child_text(node, *names) -> str:
    for name in names:
        for child in node:
            if local(child) == name:
                text = " ".join("".join(child.itertext()).split())
                if text:
                    return text
    return ""


def plain(value: str) -> str:
    """Le texte d'un résumé, souvent écrit en HTML dans le flux."""
    if "<" in value:
        value = BeautifulSoup(value, "html.parser").get_text(" ")
    return clean(" ".join(value.split()))


def iso_date(value: str) -> str:
    try:
        return parsedate_to_datetime(value).isoformat()
    except (ValueError, TypeError, IndexError):
        # Une date Atom est déjà au format ISO.
        return clean(value)[:40]


def item_link(node) -> str:
    fallback = ""
    for child in node:
        if local(child) != "link":
            continue
        href = child.get("href")
        if href is None:
            if child.text and child.text.strip():
                return child.text.strip()
        elif child.get("rel", "alternate") == "alternate":
            return href.strip()
        else:
            fallback = fallback or href.strip()
    if fallback:
        return fallback
    for child in node:
        if local(child) == "guid" and child.get("isPermaLink", "true") == "true":
            return (child.text or "").strip()
    return ""


def parse_feed(content: bytes, base: str, limit: int, max_bytes: int = MAX_BYTES) -> dict:
    root = parse_xml(content, max_bytes)
    if local(root) not in {"rss", "rdf", "feed"}:
        raise Failure(Kind.PERMANENT, "this XML file is not an RSS or Atom feed")
    channel = next((node for node in root if local(node) == "channel"), root)
    items = []
    for node in root.iter():
        if len(items) >= limit:
            break
        if local(node) not in {"item", "entry"}:
            continue
        link = item_link(node)
        if not link:
            continue
        try:
            url = public_url(urljoin(base, link))
        except (Failure, ValueError):
            continue
        items.append({"url": url, "title": plain(child_text(node, "title")),
                      "excerpt": plain(child_text(node, "description", "summary", "content", "encoded"))[:400],
                      "date": iso_date(child_text(node, "pubdate", "published", "updated", "date"))})
    return {"title": plain(child_text(channel, "title")), "results": items}


def announced_feed(soup: BeautifulSoup, base: str) -> str:
    """L'adresse du premier flux qu'une page HTML annonce dans son en-tête."""
    for tag in soup.select("link[href][type]"):
        if "alternate" in (tag.get("rel") or []) and tag["type"].lower().strip() in FEED_TYPES:
            return public_url(urljoin(base, tag["href"]))
    raise Failure(Kind.PERMANENT, "this page announces no RSS or Atom feed")


def parse_sitemap(content: bytes, max_bytes: int = MAX_BYTES) -> tuple[bool, list[dict]]:
    """Rend (index ou non, entrées). Un index cite d'autres plans de site."""
    root = parse_xml(content, max_bytes)
    kind = local(root)
    if kind not in {"urlset", "sitemapindex"}:
        raise Failure(Kind.PERMANENT, "this XML file is not a sitemap")
    entries = []
    for node in root:
        if local(node) not in {"url", "sitemap"}:
            continue
        try:
            entries.append({"url": public_url(re.sub(r"\s", "", child_text(node, "loc"))),
                            "date": clean(child_text(node, "lastmod"))[:40]})
        except Failure:
            continue
    return kind == "sitemapindex", entries
