import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def launch(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "extensions" / "launch.py"
    spec = importlib.util.spec_from_file_location("launch_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("DATABASE_URL", "postgresql://private-db/profile?sslmode=require")
    monkeypatch.setenv("LITELLM_MASTER_KEY", "sk-test-only")
    return module


@pytest.mark.parametrize("profile", ["shared-service", "dedicated-service", "delegated-user"])
def test_profiles_execute_native_cli_only_after_secret_validation(launch, monkeypatch, profile):
    monkeypatch.setenv("AUTHENTICATION_SCENARIO", profile)
    monkeypatch.setenv("OBO_CLIENT_SECRET", "test-only")
    calls = []
    monkeypatch.setattr(launch.os, "execvp", lambda *args: calls.append(args))
    launch.main()
    assert calls[0][0] == "litellm"
    assert "test-only" not in repr(calls)


@pytest.mark.parametrize("name,value", [
    ("DATABASE_URL", ""),
    ("DATABASE_URL", "sqlite:///local.db"),
    ("LITELLM_MASTER_KEY", ""),
    ("LITELLM_MASTER_KEY", "not-a-native-master-key"),
])
def test_missing_or_invalid_durable_secrets_never_execute(launch, monkeypatch, name, value):
    monkeypatch.setenv("AUTHENTICATION_SCENARIO", "shared-service")
    monkeypatch.setenv(name, value)
    calls = []
    monkeypatch.setattr(launch.os, "execvp", lambda *args: calls.append(args))
    with pytest.raises(RuntimeError):
        launch.main()
    assert not calls


def test_delegated_secret_file_failure_has_no_workload_fallback(launch, monkeypatch):
    monkeypatch.setenv("AUTHENTICATION_SCENARIO", "delegated-user")
    monkeypatch.delenv("OBO_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("OBO_CLIENT_SECRET_FILE", str(Path(__file__).parent / "nonexistent-secret"))
    calls = []
    monkeypatch.setattr(launch.os, "execvp", lambda *args: calls.append(args))
    with pytest.raises(RuntimeError, match="unavailable"):
        launch.main()
    assert not calls
