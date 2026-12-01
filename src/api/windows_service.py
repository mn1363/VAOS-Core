"""Windows Service host for the VAOS ASGI application."""

from __future__ import annotations

import logging
import os
import sys
from importlib import import_module
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import servicemanager  # type: ignore[import-untyped]
import win32service  # type: ignore[import-untyped]
import win32serviceutil  # type: ignore[import-untyped]


class VaosApiService(win32serviceutil.ServiceFramework):  # type: ignore[misc]
    """Run Uvicorn under the Windows Service Control Manager."""

    _svc_name_ = "VAOSApi"
    _svc_display_name_ = "VAOS Core API"
    _svc_description_ = "VAOS Core authenticated architecture decision API."

    def __init__(self, args: list[str]) -> None:
        super().__init__(args)
        self._server: Any = None
        self._stop_requested = False

    def SvcStop(self) -> None:
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        self._stop_requested = True
        if self._server is not None:
            self._server.should_exit = True

    def SvcShutdown(self) -> None:
        self.SvcStop()

    def SvcDoRun(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        os.chdir(repo_root)
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        program_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
        vaos_root = program_data / "VAOS"
        log_dir = vaos_root / "logs"
        credential_file = vaos_root / "secrets" / "api-credentials.json"
        os.environ.pop("VAOS_API_CREDENTIALS", None)
        os.environ["VAOS_API_CREDENTIALS_FILE"] = str(credential_file)
        os.environ["VAOS_LOG_DIR"] = str(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_dir / "api-service.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
            handlers=[handler],
            force=True,
        )
        servicemanager.LogInfoMsg("VAOS Core API service is starting")
        try:
            import uvicorn

            app = import_module("src.api.main").app

            config = uvicorn.Config(
                app, host="127.0.0.1", port=8000, log_config=None, access_log=False
            )
            self._server = uvicorn.Server(config)
            if not self._stop_requested:
                self._server.run()
            servicemanager.LogInfoMsg("VAOS Core API service stopped")
        except Exception:
            logging.getLogger(__name__).exception("VAOS Core API service failed")
            raise


if __name__ == "__main__":
    win32serviceutil.HandleCommandLine(VaosApiService)
