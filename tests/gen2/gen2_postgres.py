"""A throwaway Postgres for tests, so the queue runs against the real SKIP LOCKED."""
import getpass
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path


def _bin(name: str) -> str:
    candidates = sorted(Path("/usr/lib/postgresql").glob(f"*/bin/{name}"))
    found = shutil.which(name) or (str(candidates[-1]) if candidates else None)
    if found is None:
        raise FileNotFoundError(name)
    return found


class TempPostgres:
    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="pula-gen2-pg-")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

    @property
    def url(self) -> str:
        return f"postgresql+psycopg://{getpass.getuser()}@127.0.0.1:{self.port}/postgres"

    def start(self) -> None:
        env = {**os.environ, "LC_ALL": "C.UTF-8"}
        subprocess.run([_bin("initdb"), "-D", self.dir, "-A", "trust", "-E", "UTF8"], check=True,
                       capture_output=True, env=env)
        subprocess.run([_bin("pg_ctl"), "-D", self.dir, "-w", "-l", f"{self.dir}/log", "-o",
                        f"-p {self.port} -k {self.dir} -c listen_addresses=127.0.0.1 -c fsync=off", "start"],
                       check=True, capture_output=True, env=env)

    def stop(self) -> None:
        subprocess.run([_bin("pg_ctl"), "-D", self.dir, "-m", "immediate", "stop"], capture_output=True,
                       check=False)
        shutil.rmtree(self.dir, ignore_errors=True)


def available() -> bool:
    try:
        _bin("initdb")
    except FileNotFoundError:
        return False
    return True
