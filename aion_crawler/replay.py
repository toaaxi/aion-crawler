"""La commande `retry` : rejoue la file des échecs, sans jamais revenir sur un refus.

La file (`output/failures.jsonl`) ne fait que grandir. `storage/replays.json` retient, par geste,
jusqu'où elle est déjà traitée et combien de reprises de suite ont échoué.
"""

import json
from datetime import datetime

from .engine import SWITCH
from .model import Failure
from .store import fingerprint

# Après 3 reprises ratées de suite, le geste attend un humain. Un nouvel échec direct le réarme.
MAX_REPLAYS = 3
REPLAYED = {"fetch", "crawl", "feed", "sitemap"}
CLASSES = {kind.value for kind in SWITCH}


def read_queue(store) -> list[dict]:
    try:
        lines = (store.output / "failures.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            entry = {}
        # Une ligne abîmée garde sa place : les numéros de ligne servent de repères.
        entries.append(entry if isinstance(entry, dict) else {})
    return entries


def resume_time(entry) -> float:
    """L'heure avant laquelle le service demande de ne pas revenir (Retry-After)."""
    try:
        return datetime.fromisoformat(entry["time"]).timestamp() + float(entry.get("wait") or 0)
    except (KeyError, TypeError, ValueError):
        return 0


def key_of(entry) -> str:
    return f"{entry['operation']}:{fingerprint(entry['start_url'])}"


class Replay:
    def __init__(self, engine):
        self.engine = engine
        self.store = engine.store
        self.path = self.store.storage / "replays.json"
        self.history = self.store.read(self.path, {})

    def pending(self) -> tuple[dict, dict]:
        """Rend (gestes à rejouer par clé, nombre d'échecs jamais rejoués par classe)."""
        entries = read_queue(self.store)
        pending = {}
        final = {}
        for index, entry in enumerate(entries):
            kind = entry.get("failure_class")
            if entry.get("operation") not in REPLAYED or not entry.get("start_url"):
                # Une recherche ne garde pas sa requête, par discrétion : elle se relance à la main.
                if kind:
                    final[f"{index}"] = "no_url"
                continue
            key = key_of(entry)
            past = self.history.get(key, {})
            done = past.get("read", 0)
            # Une file effacée ou raccourcie à la main repart de zéro.
            if index < done <= len(entries):
                continue
            if kind in CLASSES:
                fresh = index >= past.get("end", 0)
                pending[key] = {"operation": entry["operation"], "url": entry["start_url"],
                                "limit": entry.get("limit") or 10, "reason": entry.get("reason"),
                                "replays": 0 if fresh else past.get("attempts", 0), "not_before": resume_time(entry)}
            else:
                # Refus, accès ou permanent. S'il touche le geste lui-même, rien n'est à rejouer.
                if entry.get("url") == entry["start_url"]:
                    pending.pop(key, None)
                final[f"{key}:{entry.get('url')}"] = kind
        counts = {}
        for kind in final.values():
            counts[kind] = counts.get(kind, 0) + 1
        return pending, counts

    def hold(self, item) -> str:
        """La raison de ne pas rejouer maintenant, ou une chaîne vide."""
        if item["replays"] >= MAX_REPLAYS:
            return f"{MAX_REPLAYS} replays without success, run it by hand"
        if item["not_before"] > self.engine.clock():
            return "the service asked to wait"
        try:
            self.engine.web.check_domain(item["url"])
        except Failure as error:
            return error.reason
        if not self.engine.ready(item["operation"], item["url"]):
            return "no backend ready"
        return ""

    def run(self, limit: int = 20, dry_run: bool = False) -> dict:
        pending, final = self.pending()
        replays = []
        later = []
        for key, item in pending.items():
            row = {"operation": item["operation"], "url": item["url"]}
            reason = self.hold(item) or ("limit of this run reached" if len(replays) >= limit else "")
            if reason:
                later.append(row | {"reason": reason})
            elif dry_run:
                replays.append(row | {"result": "to replay", "reason": item["reason"]})
            else:
                replays.append(row | self._replay(key, item))
        waiting = later or any(row["result"] not in {"recovered", "to replay"} for row in replays)
        return {"status": "partial" if waiting else "ok", "replays": replays, "later": later,
                "never_replayed": final}

    def _replay(self, key, item) -> dict:
        before = len(read_queue(self.store))
        result = self.engine.run(item["operation"], item["url"], item["limit"])
        entries = read_queue(self.store)
        failed = [entry for entry in entries[before:] if entry.get("start_url") and key_of(entry) == key
                  and entry.get("failure_class") in CLASSES]
        self.history[key] = {"read": before, "end": len(entries), "attempts": item["replays"] + 1 if failed else 0}
        self.store.write(self.path, self.history)
        if result["status"] == "failed":
            return {"result": "failed", "reason": f"{result['failure_class']}: {result['reason']}"}
        # Le résultat va sur disque : personne ne lit forcément l'écran d'une tâche planifiée.
        output = self.store.output / "replays" / f"{key.replace(':', '_')}.json"
        self.store.write(output, result)
        row = {"result": "incomplete" if failed or "stopped" in result else "recovered",
               "file": output.relative_to(self.store.root).as_posix()}
        return row | ({"reason": result["stopped"]} if "stopped" in result else {})
