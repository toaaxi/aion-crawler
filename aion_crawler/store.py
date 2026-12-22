import json
import os
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .model import Failure, Kind


def fingerprint(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, root: Path):
        self.root = root
        self.storage = root / "storage"
        self.output = root / "output"

    @contextmanager
    def exclusive(self):
        # Le système libère le verrou si le processus s'arrête brutalement.
        self.storage.mkdir(parents=True, exist_ok=True)
        with (self.storage / "execution.lock").open("a+b") as lock:
            lock.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Failure(Kind.ACCESS, "storage in use or not accessible") from None
            yield

    def read(self, path: Path, default):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except (ValueError, UnicodeError):
            raise Failure(Kind.PERMANENT, "unreadable local state") from None

    def write(self, path: Path, value) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            try:
                json.dump(value, file, ensure_ascii=False)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            except BaseException:
                file.close()
                temporary.unlink(missing_ok=True)
                raise
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def append(self, name: str, record: dict) -> None:
        self.output.mkdir(parents=True, exist_ok=True)
        path = self.output / f"{name}.jsonl"
        with path.open("a+b") as file:
            # Après une coupure, isole une éventuelle ligne incomplète.
            end = file.seek(0, os.SEEK_END)
            if end:
                file.seek(-1, os.SEEK_END)
                if file.read(1) != b"\n":
                    file.write(b"\n")
            file.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
