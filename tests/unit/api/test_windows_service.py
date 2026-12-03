"""Regression tests for the Windows service host."""

from __future__ import annotations

import ast
from pathlib import Path

_SERVICE_SOURCE = Path(__file__).resolve().parents[3] / "src" / "api" / "windows_service.py"


def test_windows_service_does_not_log_shutdown_event() -> None:
    """The service must not use the failing Event Manager shutdown log call."""
    tree = ast.parse(_SERVICE_SOURCE.read_text(encoding="utf-8"))
    messages = [
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "LogInfoMsg"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "servicemanager"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ]

    assert messages == ["VAOS Core API service is starting"]
