"""Prepare persistent Docker data volumes, then run the service as tracetel."""
from __future__ import annotations

import os
import pwd
import subprocess
from pathlib import Path


DATA_PATHS = (
    Path("/app/data/vault"),
    Path("/app/data/analytical"),
    Path("/app/data/reports"),
    Path("/app/data/keys"),
)


def _set_owner(path: Path, uid: int, gid: int) -> None:
    os.chown(path, uid, gid)
    if path.is_dir():
        for root, directories, files in os.walk(path):
            for name in directories:
                os.chown(Path(root) / name, uid, gid)
            for name in files:
                os.chown(Path(root) / name, uid, gid)


def main() -> None:
    if os.geteuid() != 0:
        raise RuntimeError("Docker data-volume initialization requires the container entrypoint to run as root.")

    account = pwd.getpwnam("tracetel")
    for data_path in DATA_PATHS:
        data_path.mkdir(parents=True, exist_ok=True)
        _set_owner(data_path, account.pw_uid, account.pw_gid)

    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    os.environ["HOME"] = account.pw_dir
    os.environ["USER"] = account.pw_name
    os.environ["LOGNAME"] = account.pw_name

    subprocess.run(
        ["python", "-m", "alembic", "-c", "/app/backend/alembic.ini", "upgrade", "head"],
        check=True,
    )
    os.execvp(
        "uvicorn",
        ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"],
    )


if __name__ == "__main__":
    main()
