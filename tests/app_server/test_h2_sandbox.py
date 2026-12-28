from __future__ import annotations

import asyncio
import io
from pathlib import Path
import shutil
import tarfile
import tempfile
import tomllib
from typing import cast

import pytest

from vibe.app_server import _h2_artifact_handoff, _h2_sandbox
from vibe.app_server._h2_connect_broker import H2ConnectBroker
from vibe.app_server._h2_sandbox import (
    AppleContainerH2Sandbox,
    H2SandboxUnavailable,
    _map_path,
    _minimal_config_toml,
    _validate_provider,
    prepare_h2_sandbox,
)
from vibe.core.config.models import ModelConfig, ProviderConfig


@pytest.fixture
def socket_dir():
    directory = Path(tempfile.mkdtemp(prefix="h2s-", dir="/tmp"))
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _model() -> ModelConfig:
    return ModelConfig(name="test-model", provider="test", alias="test-alias")


def _provider(**changes: object) -> ProviderConfig:
    values: dict[str, object] = {
        "name": "test",
        "api_base": "https://api.example.com/v1",
        "api_key_env_var": "TEST_API_KEY",
    }
    values.update(changes)
    return ProviderConfig.model_validate(values)


class _Broker:
    def __init__(self, socket_path: Path) -> None:
        self.socket_path = socket_path
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


def _sandbox(
    tmp_path: Path, *, root: Path | None = None
) -> tuple[AppleContainerH2Sandbox, _Broker]:
    root = root or tmp_path / "sandbox"
    root.mkdir(exist_ok=True)
    config = root / "config.toml"
    config.write_text("config")
    relay = root / "relay.py"
    relay.write_text("relay")
    broker = _Broker(root / "broker.sock")
    sandbox = AppleContainerH2Sandbox(
        container_bin="/usr/local/bin/container",
        image="h2-test:image",
        temp_root=root,
        config_path=config,
        relay_path=relay,
        broker=cast(H2ConnectBroker, broker),
        key_name="TEST_API_KEY",
        key_value="active-secret",
    )
    return sandbox, broker


def test_minimal_config_contains_only_the_active_route() -> None:
    data = tomllib.loads(_minimal_config_toml(_model(), _provider()))

    assert data["active_model"] == "test-alias"
    assert len(data["models"]) == 1
    assert len(data["providers"]) == 1
    assert data["models"][0]["name"] == "test-model"
    assert data["providers"][0]["api_base"] == "https://api.example.com/v1"
    assert data["providers"][0]["api_key_env_var"] == "TEST_API_KEY"
    assert data["enable_telemetry"] is False
    assert data["enable_connectors"] is False
    assert data["enable_mcp"] is False
    assert data["enable_model_catalog"] is False
    assert data["headless_keep_processes"] is False


@pytest.mark.parametrize(
    "provider",
    [
        _provider(api_base="http://api.example.com/v1"),
        _provider(credential_command=["tool", "credential"]),
        _provider(extra_headers={"X-Secret": "value"}),
        _provider(env_http_headers={"X-Project": "PROJECT_ENV"}),
        _provider(api_key_env_var="PATH"),
        _provider(api_key_env_var="VIBE_ACTIVE_MODEL"),
    ],
)
def test_provider_validation_refuses_unsupported_credentials(
    provider: ProviderConfig,
) -> None:
    with pytest.raises(H2SandboxUnavailable):
        _validate_provider(_model(), provider, None)


def test_provider_validation_accepts_one_simple_https_key() -> None:
    assert _validate_provider(_model(), _provider(), None) == (
        "api.example.com",
        443,
        "TEST_API_KEY",
    )


def test_map_path_refuses_a_host_path_outside_the_call_roots(tmp_path: Path) -> None:
    with pytest.raises(H2SandboxUnavailable):
        _map_path("/Users/test/.vibe/config.toml", tmp_path, None)


def test_container_argv_maps_paths_and_scrubs_secrets(tmp_path: Path) -> None:
    sandbox, _ = _sandbox(tmp_path)
    cwd = tmp_path / "work"
    artifact = tmp_path / "artifact"
    (cwd / "harness").mkdir(parents=True)
    artifact.mkdir()
    task = cwd / "task.md"
    task.write_text("task")
    command = [
        "vibex",
        "--prompt-file",
        str(task),
        "--output-dir",
        str(artifact / "export"),
    ]
    env = {
        "VIBE_HOME": "/Users/test/.vibe",
        "VIBE_HARNESS_DIR": str(cwd / "harness"),
        "VIBE_SESSION_LOG_DIR": str(artifact / "sessions"),
        "MISTRAL_API_KEY": "other-secret",
        "HTTPS_PROXY": "http://host-proxy.invalid",
    }

    argv, cli_env = sandbox._argv(
        command, cwd=cwd, env=env, artifact_dir=artifact, name="vibex-h2-test"
    )

    assert argv[argv.index("--network") + 1] == "none"
    assert "--no-dns" in argv
    assert "--read-only" in argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert "/tmp/h2/work/task.md" in argv
    assert "/tmp/h2/artifacts/export" in argv
    assert f"{cwd.resolve()}:/tmp/h2/input:ro" in argv
    assert f"{artifact.resolve()}:/tmp/h2/artifacts:rw" not in argv
    artifact_socket = tmp_path / "sandbox" / "vibex-h2-test.sock"
    assert f"{artifact_socket}:/tmp/h2/artifact.sock:rw" in argv
    assert "type=tmpfs,target=/tmp/h2/artifacts,size=64M" in argv
    assert "/tmp:size=256M" in argv
    assert "active-secret" not in argv
    assert "other-secret" not in argv
    assert "other-secret" not in cli_env.values()
    assert "http://host-proxy.invalid" not in cli_env.values()
    assert cli_env["H2_API_KEY"] == "active-secret"
    assert cli_env["H2_API_KEY_ENV"] == "TEST_API_KEY"
    assert cli_env["H2_HARNESS_DIR"] == "/tmp/h2/work/harness"
    assert cli_env["H2_SESSION_LOG_DIR"] == "/tmp/h2/artifacts/sessions"
    assert cli_env["H2_ARTIFACT_SOCKET"] == "/tmp/h2/artifact.sock"


def test_container_argv_refuses_unmapped_paths_and_vibe_overrides(
    tmp_path: Path,
) -> None:
    sandbox, _ = _sandbox(tmp_path)
    cwd = tmp_path / "work"
    cwd.mkdir()

    with pytest.raises(H2SandboxUnavailable):
        sandbox._argv(
            ["vibex", "--prompt-file", "/Users/test/.vibe/config.toml"],
            cwd=cwd,
            env={},
            artifact_dir=None,
            name="vibex-h2-test",
        )
    with pytest.raises(H2SandboxUnavailable):
        sandbox._argv(
            ["vibex"],
            cwd=cwd,
            env={"VIBE_APP_SERVER_CMD": "host-command"},
            artifact_dir=None,
            name="vibex-h2-test",
        )


@pytest.mark.asyncio
async def test_prepare_refuses_an_unsupported_platform(monkeypatch) -> None:
    monkeypatch.setattr(_h2_sandbox.platform, "system", lambda: "Linux")

    with pytest.raises(H2SandboxUnavailable):
        await prepare_h2_sandbox(model=_model(), provider=_provider())


@pytest.mark.asyncio
async def test_timeout_removes_the_exact_container_and_closes(
    tmp_path: Path, monkeypatch
) -> None:
    sandbox, broker = _sandbox(tmp_path)
    cwd = tmp_path / "work"
    cwd.mkdir()
    commands: list[list[str]] = []
    removals: list[list[str]] = []

    class _Process:
        pid = 123
        returncode: int | None = None

        def __init__(self) -> None:
            self.calls = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            self.calls += 1
            if self.calls == 1:
                await asyncio.sleep(60)
            self.returncode = 0
            return b"", b""

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            return self.returncode or 0

    process = _Process()

    async def fake_spawn(*argv: str, **kwargs: object) -> _Process:
        commands.append(list(argv))
        return process

    async def fake_cli(
        argv: list[str], *, env: dict[str, str], timeout_seconds: float = 15
    ) -> tuple[str, str, int]:
        removals.append(argv)
        return "", "", 0

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    monkeypatch.setattr(_h2_sandbox, "_run_cli", fake_cli)

    result = await sandbox.run(["vibex"], cwd=cwd, env={}, timeout_seconds=0.01)

    assert result == ("", "", None)
    name = commands[0][commands[0].index("--name") + 1]
    assert removals == [["/usr/local/bin/container", "rm", "-f", name]]
    assert not sandbox._active

    await sandbox.aclose()
    assert broker.closed
    assert not (tmp_path / "sandbox").exists()


@pytest.mark.asyncio
async def test_completed_call_extracts_only_after_container_removal(
    tmp_path: Path, monkeypatch, socket_dir: Path
) -> None:
    sandbox, broker = _sandbox(tmp_path, root=socket_dir)
    cwd = tmp_path / "work"
    artifact = tmp_path / "artifact"
    cwd.mkdir()
    artifact.mkdir()
    commands: list[list[str]] = []
    events: list[str] = []
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w|") as archive:
        data = b'{"cost_usd": 0.0}'
        member = tarfile.TarInfo("export/export.json")
        member.size = len(data)
        archive.addfile(member, io.BytesIO(data))
    payload = output.getvalue()

    class _Process:
        pid = 123
        returncode: int | None = None

        async def communicate(self) -> tuple[bytes, bytes]:
            mount = next(
                argument
                for argument in commands[0]
                if argument.endswith(":/tmp/h2/artifact.sock:rw")
            )
            socket_path = Path(mount.split(":", 1)[0])
            _, writer = await asyncio.open_unix_connection(str(socket_path))
            writer.write(payload)
            await writer.drain()
            writer.close()
            await writer.wait_closed()
            self.returncode = 0
            return b"ok", b""

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            return self.returncode or 0

    process = _Process()

    async def fake_spawn(*argv: str, **kwargs: object) -> _Process:
        commands.append(list(argv))
        return process

    async def fake_cli(
        argv: list[str], *, env: dict[str, str], timeout_seconds: float = 15
    ) -> tuple[str, str, int]:
        events.append("remove")
        return "", "", 0

    original_extract = _h2_artifact_handoff.extract_artifacts

    def tracked_extract(archive: Path, dest: Path) -> None:
        events.append("extract")
        original_extract(archive, dest)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    monkeypatch.setattr(_h2_sandbox, "_run_cli", fake_cli)
    monkeypatch.setattr(_h2_artifact_handoff, "extract_artifacts", tracked_extract)

    result = await sandbox.run(
        ["vibex", "--output-dir", str(artifact / "export")],
        cwd=cwd,
        env={"VIBE_SESSION_LOG_DIR": str(artifact / "sessions")},
        timeout_seconds=1,
        artifact_dir=artifact,
    )

    assert result == ("ok", "", 0)
    assert events == ["remove", "extract"]
    assert (artifact / "export" / "export.json").read_bytes() == b'{"cost_usd": 0.0}'
    await sandbox.aclose()
    assert broker.closed
