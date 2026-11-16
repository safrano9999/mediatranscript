from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from .config import Settings, load_config
from .db import JobStore
from .pipeline import JobManager


def main() -> None:
    load_config()
    mode = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if mode not in {"serve", "stdio", "migrate"}:
        raise SystemExit("Usage: mediatranscript [serve|stdio|migrate]")
    settings = Settings.from_environment()
    logging.basicConfig(level=getattr(logging, settings.log_level, logging.INFO), format="%(asctime)s %(levelname)s %(message)s")
    store = JobStore(settings.db_path, settings.data_dir)
    store.migrate()
    store.recover_interrupted()
    store.prune(settings.retention_days)
    if mode == "migrate":
        return
    manager = JobManager(store, settings)
    if mode == "stdio":
        from .server import create_server
        create_server(manager).run(transport="stdio", show_banner=False)
        return
    settings.validate_bearer()
    gateway = Path.cwd() / "node_modules" / "supergateway" / "dist" / "index.js"
    if not gateway.is_file():
        raise SystemExit("Run npm ci to install the pinned Supergateway runtime")
    os.environ["SUPERGATEWAY_API_KEY"] = settings.bearer
    os.execvp("node", [
        "node", str(gateway), "--stdio", "mediatranscript stdio",
        "--outputTransport", "streamableHttp", "--stateful", "--sessionTimeout", "300000",
        "--host", settings.host, "--port", str(settings.port),
        "--streamableHttpPath", "/mcp", "--healthEndpoint", "/health", "--logLevel", "info",
    ])


if __name__ == "__main__":
    main()
