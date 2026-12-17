"""Isolate application startup and support historical tests on synthetic data."""
from functools import wraps
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from starlette.requests import Request


def pytest_configure(config):
    """Redirect the installed app before test imports initialize its stores.

    The main module binds paths during collection, before fixtures run. Its
    bootstrap also copies seed data, so isolate both source and destination.
    Preserve the normal storage behavior for each test's own project root.
    """
    project = Path(__file__).resolve().parents[1]
    sandbox = TemporaryDirectory(prefix="doorks-pytest-")
    config.add_cleanup(sandbox.cleanup)
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    patch.syspath_prepend(str(project))
    for key in ("DOORKS_DATA_DIR", "RENDER_DISK_ROOT", "RENDER_DISK_PATH"):
        patch.delenv(key, raising=False)

    from app.services import storage

    original_repo_dir = storage.get_repo_data_dir
    original_writable_dir = storage.get_writable_data_dir
    project_data = original_repo_dir(project).resolve()

    def repo_dir(project_root):
        path = original_repo_dir(project_root)
        return Path(sandbox.name) if path.resolve() == project_data else path

    def writable_dir(project_root):
        # Preserve writable paths explicitly set by fixtures that use the
        # real code root for assets and templates, e.g. QuickBooks Desktop.
        if storage._persistent_root_from_env():
            return original_writable_dir(project_root)
        if original_repo_dir(project_root).resolve() == project_data:
            return Path(sandbox.name)
        return original_writable_dir(project_root)

    patch.setattr(storage, "get_repo_data_dir", repo_dir)
    patch.setattr(storage, "get_writable_data_dir", writable_dir)


@pytest.fixture
def historical_doorks(monkeypatch, tmp_path):
    """Replay workflows that only existed before the Doorks workspace retired.

    Only a synthetic request in this test's directory may reach the historical
    logic. Keep authentication, roles, flags, active selection and approvals.
    HTTP retirement is tested independently in test_workspace_retirement_603.
    """
    from app.routers import workspaces
    from app.services import moses_actions, workspace_retirement

    def historical_workspace(platform):
        if platform != "doorks":
            workspace_retirement.require_active_workspace(platform)

    def isolate(module, name):
        guard = getattr(module, name)

        @wraps(guard)
        def guarded(request, *args, **kwargs):
            assert not isinstance(request, Request)
            assert Path(request.app.state.data_dir).resolve().is_relative_to(tmp_path.resolve())
            with monkeypatch.context() as scoped:
                scoped.setattr(module, "require_active_workspace", historical_workspace)
                return guard(request, *args, **kwargs)

        monkeypatch.setattr(module, name, guarded)

    isolate(workspaces, "guard")
    isolate(moses_actions, "_guard")
