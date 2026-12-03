"""Factories for repository access adapters used by bootstrap composition."""

from pathlib import Path

from src.core.config import AppConfig
from src.repository.git import GitRepositoryClient
from src.repository.workspace import FilesystemWorkspaceManager

_DEFAULT_REPOSITORY_WORKSPACE_ROOT = "data/workspaces"
_DEFAULT_GIT_EXECUTABLE = "git"
_DEFAULT_REPOSITORY_TIMEOUT_SECONDS = 300.0


def build_repository_client(config: AppConfig) -> GitRepositoryClient:
    """Construct the configured Git repository client without performing I/O."""
    git_executable = str(config.get("repository.git_executable", _DEFAULT_GIT_EXECUTABLE))
    timeout_seconds = float(
        config.get("repository.timeout_seconds", _DEFAULT_REPOSITORY_TIMEOUT_SECONDS)
    )
    return GitRepositoryClient(git_executable, timeout_seconds=timeout_seconds)


def build_workspace_manager(config: AppConfig) -> FilesystemWorkspaceManager:
    """Construct the configured filesystem workspace manager."""
    root = Path(str(config.get("repository.workspace_root", _DEFAULT_REPOSITORY_WORKSPACE_ROOT)))
    return FilesystemWorkspaceManager(root)
