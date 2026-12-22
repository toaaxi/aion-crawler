import argparse
import json
import sys
from pathlib import Path

from .model import Failure, Kind

# Le dossier du projet, celui de config.toml. Il ne dépend pas du dossier courant.
DEFAULT_ROOT = Path(__file__).resolve().parent.parent

HEADINGS = {"search": "Search", "feed": "Feed", "sitemap": "Sitemap"}

EPILOG = """\
examples:
  python -m aion_crawler doctor
  python -m aion_crawler fetch https://example.com
  python -m aion_crawler search "robots.txt parser" --format json
  python -m aion_crawler crawl https://quotes.toscrape.com --max-pages 5

exit codes: 0 success, 1 failure, 2 partial result or wrong usage, 130 interrupted.
"""


def positive_int(raw):
    try:
        number = int(raw)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError("a positive whole number is required")
    return number


def parser():
    """L'aide, les résultats et les motifs sont en anglais."""
    root = argparse.ArgumentParser(
        prog="python -m aion_crawler", epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Polite web crawler with failover for search and crawl. Reads public pages only and obeys robots.txt.")
    commands = root.add_subparsers(dest="operation", required=True)

    def shared(command, default):
        command.add_argument("--format", choices=("markdown", "json"), default=default or "markdown",
                             help="output format (default: markdown)")
        command.add_argument("--root", metavar="FOLDER", default=default,
                             help="folder of config.toml, storage/ and output/ (default: the project folder)")

    shared(root, None)
    for name, description, argument in (
        ("fetch", "read one public page as clean text", "url"),
        ("search", "find public links for a query", "query"),
        ("crawl", "read the pages of one site, and resume after an interruption", "url"),
        ("feed", "read an RSS or Atom feed, or the feed that a page announces", "url"),
        ("sitemap", "list the pages of a site from its sitemap", "url"),
        ("retry", "replay the failure queue, never a refusal", None),
        ("doctor", "show the state of each backend, what is missing and how to enable it", None),
    ):
        command = commands.add_parser(name, help=description, description=description)
        shared(command, argparse.SUPPRESS)
        if argument:
            command.add_argument("value", metavar=argument)
        if name == "crawl":
            command.add_argument("--max-pages", dest="limit", type=positive_int, default=10, metavar="N",
                                 help="stop after N pages (default: 10)")
        elif name in {"feed", "sitemap", "retry"}:
            number = {"feed": 20, "sitemap": 100, "retry": 20}[name]
            command.add_argument("--max-items", dest="limit", type=positive_int, default=number, metavar="N",
                                 help=f"stop after N items (default: {number})")
        if name == "retry":
            command.add_argument("--dry-run", action="store_true", help="show what would be replayed, without doing it")
    return root


def render_replay(result):
    lines = [f"## Failure queue replay · {result['status']}"]
    for row in result["replays"]:
        detail = " · ".join(str(row[key]) for key in ("reason", "file") if row.get(key))
        lines.append(f"- {row['result']} · {row['operation']} <{row['url']}>" + (f" · {detail}" if detail else ""))
    lines += [f"- later · {row['operation']} <{row['url']}> · {row['reason']}" for row in result["later"]]
    if len(lines) == 1:
        lines.append("Nothing to replay.")
    if result["never_replayed"]:
        counts = ", ".join(f"{kind} {count}" for kind, count in result["never_replayed"].items())
        lines.append(f"\nNever replayed, for a human to read: {counts}.")
    return "\n".join(lines)


def render(result, format_name):
    if format_name == "json":
        return json.dumps(result, indent=2, ensure_ascii=False)
    if result["status"] == "failed" and "reason" in result:
        return f"**Failed ({result['failure_class']})**: {result['reason']}"
    if "backends" in result:
        from .doctor import render as render_doctor

        return render_doctor(result)
    if "replays" in result:
        return render_replay(result)
    sections = []
    if "results" in result:
        heading = HEADINGS[result["operation"]]
        sections.append(f"## {heading} · {result.get('title') or result['backend']}")
        items = []
        for row in result["results"]:
            line = " · ".join(filter(None, (row["title"], f"<{row['url']}>", row.get("date"))))
            items.append(f"- {line}" + (f"\n  {row['excerpt']}" if row["excerpt"] else ""))
        sections.append("\n".join(items) or "No result.")
        if result.get("truncated"):
            sections.append("Incomplete list: the limit was reached, or a sitemap could not be read.")
    for page in result.get("pages", []):
        sections.append(f"## {page['title'] or 'Page'}\n\n<{page['url']}> · `{page['backend']}`\n\n{page['text']}")
    if "pending" in result:
        sections.append(f"Crawl {result['status']} · {result['pending']} pending · {result['skipped']} skipped.")
    if "stopped" in result:
        sections.append(f"Stopped: {result['stopped']}.")
    return "\n\n".join(sections)


def project_root(raw) -> Path:
    """La racine vient de --root, sinon du dossier du paquet. Jamais du dossier courant."""
    root = Path(raw).expanduser().resolve() if raw else DEFAULT_ROOT
    if not root.is_dir():
        raise Failure(Kind.PERMANENT, "root folder not found")
    if raw is None and not (root / "config.toml").is_file():
        # Paquet installé hors du dossier du projet : on n'écrit pas à côté du code.
        raise Failure(Kind.PERMANENT, "config.toml not found next to the package, use --root")
    return root


def execute(args):
    from .backends import AgentReach, Apify, Firecrawl, HttpSimple
    from .crawlee_backend import Crawlee
    from .doctor import diagnose
    from .engine import Engine, load_config
    from .replay import Replay
    from .store import Store
    from .web import Web

    root = project_root(args.root)
    store = Store(root)
    config = load_config(root / "config.toml")

    def engine():
        web = Web(store, block_days=config["refusal_days"], max_bytes=config["max_bytes"])
        backends = [HttpSimple(web), AgentReach(), Crawlee(web), Firecrawl(web), Apify(web)]
        return Engine(store, web, backends, chains=config["chains"])

    if args.operation == "doctor":
        # Lecture seule, sans verrou : le diagnostic marche aussi pendant un crawl.
        return diagnose(engine())
    with store.exclusive():
        if args.operation == "retry":
            return Replay(engine()).run(args.limit, args.dry_run)
        return engine().run(args.operation, args.value, getattr(args, "limit", 10))


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = execute(args)
    except KeyboardInterrupt:
        print("Interrupted. Run the same command to resume the crawl.", file=sys.stderr)
        return 130
    except Failure as error:
        result = {"status": "failed", "failure_class": error.kind.value, "reason": error.reason}
    except ImportError:
        result = {"status": "failed", "failure_class": Kind.PERMANENT.value, "reason": "missing Python dependency"}
    except OSError:
        # Disque plein, droits ou panne du disque : la machine locale ne suit pas.
        result = {"status": "failed", "failure_class": Kind.MACHINE.value, "reason": "cannot access local storage"}
    output = render(result, args.format)
    # Garde une sortie lisible sur une console Windows sans UTF-8.
    encoding = sys.stdout.encoding or "utf-8"
    print(output.encode(encoding, errors="backslashreplace").decode(encoding))
    return {"ok": 0, "failed": 1, "partial": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
