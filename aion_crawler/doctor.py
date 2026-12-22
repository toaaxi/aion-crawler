"""La commande `doctor` : l'état de chaque voie, sans réseau et sans jamais montrer une clé.

Ses textes disent comment installer l'outil.
"""

import platform
from tempfile import TemporaryFile

from . import __version__
from .engine import CHAINS, LISTS
from .replay import Replay
from .web import local_time


def writable(folder) -> bool:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with TemporaryFile(dir=folder):
            return True
    except OSError:
        return False


def way_report(engine, name) -> dict:
    """Une voie : ready, paused (disjoncteur ouvert), on trial (prochain appel = contrôle de santé) ou missing."""
    backend = engine.backends[name]
    known = {**CHAINS, **LISTS}
    row = {"backend": name, "operations": [operation for operation in known if name in known[operation]]}
    if not engine._available(name):
        return row | {"state": "missing", "reason": backend.missing, "enable": backend.enable}
    state = engine.states.get(name, {})
    until = engine.paused_until(name)
    if until:
        return row | {"state": "paused", "failures": state["failures"], "until": local_time(until)}
    return row | {"state": "on trial" if state.get("failures", 0) >= 3 else "ready", "failures": state.get("failures", 0)}


def diagnose(engine) -> dict:
    store = engine.store
    ways = [way_report(engine, name) for name in engine.backends]
    operations = {operation: engine.ready(operation) for operation in {**CHAINS, **LISTS}}
    disk = writable(store.storage) and writable(store.output)
    pending, final = Replay(engine).pending()
    clock = engine.clock()
    blocked = [{"domain": domain, "until": local_time(until) if until < 1e11 else "?"}
               for domain in engine.web.blocked if (until := engine.web.blocked_until(domain)) > clock]
    if not disk or not any(operations.values()):
        status = "failed"
    else:
        status = "ok" if all(operations.values()) else "partial"
    return {"status": status, "version": __version__, "python": platform.python_version(),
            "system": platform.system(), "storage": "writable" if disk else "not writable",
            "operations": operations, "backends": ways, "refused_domains": blocked,
            "queue": {"to_replay": len(pending), "never_replayed": sum(final.values())}}


def render(report) -> str:
    out = [f"AION Crawler {report['version']} · Python {report['python']} · {report['system']} · "
           f"storage {report['storage']}", "", "Commands"]
    out += [f"  {'[ok]' if ready else '[--]'} {operation}" for operation, ready in report["operations"].items()]
    out += ["", "Backends"]
    for way in report["backends"]:
        mark = {"ready": "[ok]", "missing": "[--]"}.get(way["state"], "[..]")
        line = f"  {mark} {way['backend']:<12} {way['state']:<9} {', '.join(way['operations'])}"
        if way["state"] == "paused":
            line += f" · {way['failures']} failures in a row, next try after {way['until']}"
        out.append(line)
        if way["state"] == "missing":
            out += [f"       Why: {way['reason']}.", f"       Fix: {way['enable']}"]
    queue = report["queue"]
    out += ["", f"Failure queue: {queue['to_replay']} to replay (run: retry), {queue['never_replayed']} for a human."]
    for row in report["refused_domains"]:
        out.append(f"Refused domain: {row['domain']} until {row['until']}. The site said no. Do not work around it.")
    return "\n".join(out)
