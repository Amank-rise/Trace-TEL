"""Prepare persistent Docker data volumes, then run the API as tracetel."""
from __future__ import annotations

import os
import pwd
from pathlib import Path


DATA_PATHS = (
    Path("/app/data/vault"),
    Path("/app/data/analytical"),
    Path("/app/data/reports"),
    Path("/app/data/keys"),
)


def main() -> None:
    account = pwd.getpwnam("tracetel")
    if os.geteuid() != account.pw_uid:
        raise RuntimeError("Docker entrypoint must run as the unprivileged tracetel user.")

    for data_path in DATA_PATHS:
        data_path.mkdir(parents=True, exist_ok=True)
        if (
            data_path.stat().st_uid != account.pw_uid
            or not os.access(data_path, os.R_OK | os.W_OK | os.X_OK)
        ):
            raise RuntimeError(
                f"Docker data volume {data_path} must be owned and accessible by tracetel "
                f"(uid {account.pw_uid})."
            )

    os.environ["HOME"] = account.pw_dir
    os.environ["USER"] = account.pw_name
    os.environ["LOGNAME"] = account.pw_name

    os.execvp(
        "uvicorn",
        [
            "uvicorn",
            "app.main:app",
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
            "--workers",
            "1",
            "--limit-concurrency",
            "32",
            "--timeout-keep-alive",
            "5",
        ],
    )


if __name__ == "__main__":
    main()
