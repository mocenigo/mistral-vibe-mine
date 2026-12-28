from __future__ import annotations

import asyncio
from collections.abc import Mapping
import io
import ipaddress
import os
from pathlib import Path
import platform
import re
import shutil
import tempfile
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlsplit
import uuid

from vibe.app_server._h2_connect_broker import H2ConnectBroker

if TYPE_CHECKING:
    from vibe.app_server._h2_artifact_handoff import H2ArtifactReceiver
    from vibe.core.config.models import ModelConfig, ProviderConfig

_IMAGE_ENV = "VIBEX_H2_CONTAINER_IMAGE"
_DEFAULT_IMAGE = "mistral-vibex-h2:local"
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_RESERVED_ENV = {
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "VIBEX_MODE",
    "VIBE_HOME",
    "VIBE_HARNESS_DIR",
    "VIBE_SESSION_LOG_DIR",
}


class H2SandboxUnavailable(RuntimeError):
    """No safe whole-process sandbox is available for an H2 run."""


class H2Sandbox(Protocol):
    """A prepared boundary that owns every confined headless call."""

    async def run(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout_seconds: float,
        artifact_dir: Path | None = None,
    ) -> tuple[str, str, int | None]: ...

    async def aclose(self) -> None: ...


def _cli_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
    }
    if extra:
        env.update(extra)
    return env


async def _run_cli(
    argv: list[str], *, env: dict[str, str], timeout_seconds: float = 15
) -> tuple[str, str, int]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=timeout_seconds
        )
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise H2SandboxUnavailable(
            f"Container command timed out: {argv[1] if len(argv) > 1 else argv[0]}"
        ) from None
    return (
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
        proc.returncode or 0,
    )


def _provider_origin(provider: ProviderConfig) -> tuple[str, int]:
    try:
        parsed = urlsplit(provider.api_base)
        host = parsed.hostname
        port = parsed.port or 443
    except ValueError as exc:
        raise H2SandboxUnavailable(f"Invalid active provider URL: {exc}") from exc
    if parsed.scheme != "https" or not host:
        raise H2SandboxUnavailable("H2 probes require an HTTPS active provider.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise H2SandboxUnavailable(
            "H2 provider URLs cannot contain credentials, query, or fragment."
        )
    host = host.rstrip(".").lower()
    if host in {"localhost", "host.container.internal"}:
        raise H2SandboxUnavailable("Loopback provider origins are not supported by H2.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host, port
    if address.is_loopback or address.is_unspecified or address.is_link_local:
        raise H2SandboxUnavailable("Loopback provider origins are not supported by H2.")
    return host, port


def _validate_provider(
    model: ModelConfig, provider: ProviderConfig, client_certificate: object | None
) -> tuple[str, int, str]:
    if model.requires is not None:
        raise H2SandboxUnavailable(
            "The active model is plan-locked; H2 refuses to run it."
        )
    if client_certificate is not None:
        raise H2SandboxUnavailable(
            "H2 does not forward client certificates into probes."
        )
    if (
        provider.uses_credential_command
        or provider.uses_vertex
        or provider.uses_bedrock
    ):
        raise H2SandboxUnavailable(
            "The active provider needs a credential flow H2 does not forward."
        )
    if (
        provider.extra_headers
        or provider.env_http_headers
        or provider.project_id
        or provider.region
    ):
        raise H2SandboxUnavailable(
            "The active provider needs headers or region data H2 does not forward. "
            "Use a simple HTTPS provider with one API-key environment variable."
        )
    from vibe.utils.api_keys import provider_uses_cli_oidc

    if provider_uses_cli_oidc(provider):
        raise H2SandboxUnavailable("H2 does not forward Mistral OIDC credentials.")
    key_name = provider.api_key_env_var
    if (
        not _ENV_NAME.fullmatch(key_name)
        or key_name.upper() in _RESERVED_ENV
        or key_name.upper().startswith(("VIBE_", "H2_"))
    ):
        raise H2SandboxUnavailable(
            "The active provider must name one non-reserved API-key environment variable."
        )
    host, port = _provider_origin(provider)
    return host, port, key_name


def _minimal_config_toml(model: ModelConfig, provider: ProviderConfig) -> str:
    from vibe.utils.toml_writer import dump_toml

    model_data = model.model_dump(mode="json", exclude_none=True)
    model_data.pop("requires", None)
    provider_data = provider.model_dump(
        mode="json",
        exclude_none=True,
        exclude={
            "browser_auth_base_url",
            "browser_auth_api_base_url",
            "browser_auth_allow_origin_rewrite",
            "credential_command",
            "env_http_headers",
            "extra_headers",
        },
    )
    data = {
        "active_model": model.alias,
        "models": [model_data],
        "providers": [provider_data],
        "enable_telemetry": False,
        "enable_connectors": False,
        "enable_mcp": False,
        "enable_model_catalog": False,
        "experimental_enable_remote_plugins": False,
        "experimental_enable_registry_skills": False,
        "headless_keep_processes": False,
    }
    output = io.BytesIO()
    dump_toml(data, output)
    return output.getvalue().decode("utf-8")


def _map_path(value: str, cwd: Path, artifact_dir: Path | None) -> str:
    path = Path(value).resolve()
    roots = [(cwd.resolve(), Path("/tmp/h2/work"))]
    if artifact_dir is not None:
        roots.append((artifact_dir.resolve(), Path("/tmp/h2/artifacts")))
    for root, target in roots:
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        return str(target / relative) if relative.parts else str(target)
    raise H2SandboxUnavailable(
        f"Refusing to expose host path outside the call workspace: {value}"
    )


class AppleContainerH2Sandbox:
    """Whole-call confinement using Apple Container and a CONNECT broker."""

    def __init__(
        self,
        *,
        container_bin: str,
        image: str,
        temp_root: Path,
        config_path: Path,
        relay_path: Path,
        broker: H2ConnectBroker,
        key_name: str,
        key_value: str,
    ) -> None:
        self._container_bin = container_bin
        self._image = image
        self._temp_root = temp_root
        self._config_path = config_path
        self._relay_path = relay_path
        self._broker = broker
        self._key_name = key_name
        self._key_value = key_value
        self._active: set[str] = set()
        self._cleanups: set[asyncio.Task[None]] = set()
        self._closed = False

    def _call_env(
        self, env: dict[str, str], cwd: Path, artifact_dir: Path | None
    ) -> dict[str, str]:
        allowed_vibe = {
            "VIBEX_MODE",
            "VIBE_HOME",
            "VIBE_HARNESS_DIR",
            "VIBE_SESSION_LOG_DIR",
        }
        for key in env:
            if key.startswith("VIBE_") and key not in allowed_vibe:
                raise H2SandboxUnavailable(
                    f"Refusing to forward environment variable {key}"
                )
        call_env = {"H2_API_KEY_ENV": self._key_name, "H2_API_KEY": self._key_value}
        if harness_dir := env.get("VIBE_HARNESS_DIR"):
            call_env["H2_HARNESS_DIR"] = _map_path(harness_dir, cwd, artifact_dir)
        if session_dir := env.get("VIBE_SESSION_LOG_DIR"):
            call_env["H2_SESSION_LOG_DIR"] = _map_path(session_dir, cwd, artifact_dir)
        return call_env

    def _argv(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        artifact_dir: Path | None,
        name: str,
    ) -> tuple[list[str], dict[str, str]]:
        if not command or command[0] != "vibex":
            raise H2SandboxUnavailable("Apple Container H2 calls must execute 'vibex'.")
        if not cwd.is_dir() or cwd.is_symlink():
            raise H2SandboxUnavailable("The call workspace must be a real directory.")
        if artifact_dir is not None and (
            not artifact_dir.is_dir() or artifact_dir.is_symlink()
        ):
            raise H2SandboxUnavailable(
                "The artifact directory must be a real directory."
            )
        if artifact_dir is not None:
            cwd_resolved = cwd.resolve()
            artifact_resolved = artifact_dir.resolve()
            if (
                cwd_resolved == artifact_resolved
                or cwd_resolved in artifact_resolved.parents
                or artifact_resolved in cwd_resolved.parents
            ):
                raise H2SandboxUnavailable(
                    "Workspace and artifact roots must not overlap."
                )

        mapped = [command[0]]
        for argument in command[1:]:
            mapped.append(
                _map_path(argument, cwd, artifact_dir)
                if argument.startswith("/")
                else argument
            )
        call_env = self._call_env(env, cwd, artifact_dir)
        if artifact_dir is not None:
            call_env["H2_ARTIFACT_SOCKET"] = "/tmp/h2/artifact.sock"
        argv = [
            self._container_bin,
            "run",
            "--name",
            name,
            "--network",
            "none",
            "--no-dns",
            "--read-only",
            "--tmpfs",
            "/tmp:size=256M",
            "--memory",
            "2g",
            "--cap-drop",
            "ALL",
            "--init",
        ]
        for key in sorted(call_env):
            argv += ["-e", key]
        mounts = [
            (self._relay_path, "/tmp/h2/relay.py", "ro"),
            (self._config_path, "/tmp/h2/config.toml", "ro"),
            (self._broker.socket_path, "/tmp/h2/broker.sock", "rw"),
            (cwd.resolve(), "/tmp/h2/input", "ro"),
        ]
        if artifact_dir is not None:
            mounts.append((
                self._temp_root / f"{name}.sock",
                "/tmp/h2/artifact.sock",
                "rw",
            ))
        for source, target, mode in mounts:
            if ":" in str(source):
                raise H2SandboxUnavailable(
                    "Container mount sources cannot contain ':'."
                )
            argv += ["-v", f"{source}:{target}:{mode}"]
        if artifact_dir is not None:
            argv += ["--mount", "type=tmpfs,target=/tmp/h2/artifacts,size=64M"]
        argv += [self._image, "python", "/tmp/h2/relay.py", "--", *mapped]
        return argv, _cli_env(call_env)

    async def _remove_container(self, name: str) -> None:
        _, stderr, returncode = await _run_cli(
            [self._container_bin, "rm", "-f", name], env=_cli_env()
        )
        if returncode and "no such" not in stderr.lower():
            raise H2SandboxUnavailable(
                f"Failed to remove probe container {name}: {stderr.strip()[:500]}"
            )
        self._active.discard(name)

    def _cleanup(self, name: str) -> asyncio.Task[None]:
        task = asyncio.create_task(self._remove_container(name))
        self._cleanups.add(task)
        task.add_done_callback(self._cleanups.discard)
        return task

    async def _reap_cli(self, proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        try:
            await asyncio.wait_for(proc.communicate(), timeout=5)
        except TimeoutError:
            proc.kill()
            await proc.wait()

    async def run(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout_seconds: float,
        artifact_dir: Path | None = None,
    ) -> tuple[str, str, int | None]:
        if self._closed:
            raise H2SandboxUnavailable("The H2 sandbox is closed.")
        name = f"vibex-h2-{uuid.uuid4().hex[:12]}"
        argv, cli_env = self._argv(
            command, cwd=cwd, env=env, artifact_dir=artifact_dir, name=name
        )
        receiver: H2ArtifactReceiver | None = None
        if artifact_dir is not None:
            from vibe.app_server._h2_artifact_handoff import H2ArtifactReceiver

            receiver = H2ArtifactReceiver()
            try:
                await receiver.start(
                    self._temp_root / f"{name}.sock", self._temp_root / f"{name}.tar"
                )
            except Exception as exc:
                await receiver.aclose()
                raise H2SandboxUnavailable(
                    f"H2 artifact receiver setup failed: {exc}"
                ) from exc
        self._active.add(name)
        proc: asyncio.subprocess.Process | None = None
        completed = False
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self._temp_root,
                env=cli_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=timeout_seconds
                )
            except TimeoutError:
                return "", "", None
            completed = True
            return (
                stdout.decode("utf-8", errors="replace"),
                stderr.decode("utf-8", errors="replace"),
                proc.returncode,
            )
        finally:
            await self._finish_call(name, proc, receiver, completed, artifact_dir)

    async def _extract_call_artifacts(
        self, receiver: H2ArtifactReceiver, artifact_dir: Path
    ) -> None:
        from vibe.app_server._h2_artifact_handoff import extract_artifacts

        try:
            archive = await receiver.finish()
            extract_artifacts(archive, artifact_dir)
        except Exception as exc:
            raise H2SandboxUnavailable(f"H2 artifact handoff failed: {exc}") from exc

    async def _finish_call(
        self,
        name: str,
        proc: asyncio.subprocess.Process | None,
        receiver: H2ArtifactReceiver | None,
        completed: bool,
        artifact_dir: Path | None,
    ) -> None:
        removed = False
        try:
            cleanup = self._cleanup(name)
            await asyncio.shield(cleanup)
            removed = True
        finally:
            try:
                if proc is not None:
                    await self._reap_cli(proc)
            finally:
                if receiver is not None:
                    try:
                        if completed and removed and artifact_dir is not None:
                            await self._extract_call_artifacts(receiver, artifact_dir)
                    finally:
                        await receiver.aclose()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        errors: list[str] = []
        for name in list(self._active):
            try:
                await self._remove_container(name)
            except Exception as exc:
                errors.append(str(exc))
        if self._cleanups:
            results = await asyncio.gather(*self._cleanups, return_exceptions=True)
            errors.extend(
                str(result) for result in results if isinstance(result, Exception)
            )
        await self._broker.aclose()
        shutil.rmtree(self._temp_root, ignore_errors=True)
        if errors:
            raise H2SandboxUnavailable("; ".join(errors))


async def prepare_h2_sandbox(
    *,
    model: ModelConfig,
    provider: ProviderConfig,
    client_certificate: object | None = None,
) -> H2Sandbox:
    """Prepare a verified macOS VM boundary or refuse before run artifacts."""
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise H2SandboxUnavailable(
            "H2 probes currently require Apple Container on arm64 macOS; "
            "this platform refuses them."
        )
    host, port, key_name = _validate_provider(model, provider, client_certificate)
    from vibe.utils.api_keys import resolve_api_key

    key_value = await asyncio.to_thread(resolve_api_key, key_name, allow_oidc=False)
    if not key_value:
        raise H2SandboxUnavailable(
            f"The active provider credential {key_name} could not be resolved."
        )
    container_bin = shutil.which("container")
    if container_bin is None:
        raise H2SandboxUnavailable(
            "Apple Container CLI is not installed; H2 probes remain refused."
        )
    image = os.environ.get(_IMAGE_ENV, _DEFAULT_IMAGE)
    for args in (["system", "status"], ["image", "inspect", image]):
        _, stderr, returncode = await _run_cli([container_bin, *args], env=_cli_env())
        if returncode:
            raise H2SandboxUnavailable(
                f"H2 container preflight failed for {image}: {stderr.strip()[:500]}"
            )

    temp_root = Path(tempfile.mkdtemp(prefix="vibex-h2-", dir="/tmp"))
    broker = H2ConnectBroker()
    try:
        config_path = temp_root / "config.toml"
        config_path.write_text(_minimal_config_toml(model, provider), encoding="utf-8")
        os.chmod(config_path, 0o600)
        relay_path = Path(__file__).with_name("_h2_container_relay.py")
        if not relay_path.is_file():
            raise H2SandboxUnavailable("The H2 container relay is missing.")
        await broker.start(temp_root / "broker.sock", host, port)
    except Exception as exc:
        await broker.aclose()
        shutil.rmtree(temp_root, ignore_errors=True)
        if isinstance(exc, H2SandboxUnavailable):
            raise
        raise H2SandboxUnavailable(f"H2 sandbox setup failed: {exc}") from exc
    return AppleContainerH2Sandbox(
        container_bin=container_bin,
        image=image,
        temp_root=temp_root,
        config_path=config_path,
        relay_path=relay_path,
        broker=broker,
        key_name=key_name,
        key_value=key_value,
    )


__all__ = ["H2Sandbox", "H2SandboxUnavailable", "prepare_h2_sandbox"]
