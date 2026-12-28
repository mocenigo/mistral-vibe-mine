from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tarfile
import threading

_ROOT = Path("/tmp/h2")
_INPUT = _ROOT / "input"
_WORK = _ROOT / "work"
_HOME = _ROOT / "home"
_BROKER = _ROOT / "broker.sock"
_CONFIG = _ROOT / "config.toml"
_ARTIFACTS = _ROOT / "artifacts"


def _pump(source: socket.socket, destination: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            destination.sendall(data)
        try:
            destination.shutdown(socket.SHUT_WR)
        except OSError:
            pass
    except OSError:
        pass


class _BridgeHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        client = self.request
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as upstream:
            upstream.connect(str(_BROKER))
            thread = threading.Thread(
                target=_pump, args=(upstream, client), daemon=True
            )
            thread.start()
            _pump(client, upstream)
            thread.join(timeout=5)


class _BridgeServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _child_env(proxy_url: str) -> dict[str, str]:
    home = _HOME
    home.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_CONFIG, home / "config.toml")
    os.chmod(home / "config.toml", 0o600)

    session_dir = os.environ.get("H2_SESSION_LOG_DIR", str(_WORK / "sessions"))
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "VIBEX_MODE": "1",
        "VIBE_HOME": str(home),
        "VIBE_SESSION_LOG_DIR": session_dir,
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "ALL_PROXY": proxy_url,
        "NO_PROXY": "",
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "all_proxy": proxy_url,
        "no_proxy": "",
    }
    if harness_dir := os.environ.get("H2_HARNESS_DIR"):
        env["VIBE_HARNESS_DIR"] = harness_dir
    if key_name := os.environ.get("H2_API_KEY_ENV"):
        env[key_name] = os.environ.get("H2_API_KEY", "")
    return env


def _send_artifacts() -> None:
    socket_path = os.environ.get("H2_ARTIFACT_SOCKET")
    if not socket_path:
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(15)
        client.connect(socket_path)
        with client.makefile("wb") as stream:
            with tarfile.open(fileobj=stream, mode="w|") as archive:
                archive.add(_ARTIFACTS, arcname=".")


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "--":
        print("usage: relay.py -- <command> [args...]", file=sys.stderr)
        return 2
    command = argv[1:]
    if not command:
        print("usage: relay.py -- <command> [args...]", file=sys.stderr)
        return 2
    shutil.copytree(_INPUT, _WORK, dirs_exist_ok=True)
    if os.environ.get("H2_ARTIFACT_SOCKET"):
        _ARTIFACTS.mkdir(parents=True, exist_ok=True)

    with _BridgeServer(("127.0.0.1", 0), _BridgeHandler) as server:
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        proxy_url = f"http://127.0.0.1:{port}"
        env = _child_env(proxy_url)
        executable = shutil.which(command[0], path=env["PATH"])
        if executable is None:
            print(f"command not found: {command[0]}", file=sys.stderr)
            return 127
        child = subprocess.Popen(
            [executable, *command[1:]], cwd=_WORK, env=env, start_new_session=True
        )

        def forward(signum: int, _frame: object) -> None:
            try:
                os.killpg(child.pid, signum)
            except ProcessLookupError:
                pass

        signal.signal(signal.SIGTERM, forward)
        signal.signal(signal.SIGINT, forward)
        returncode = 1
        artifact_error = False
        try:
            returncode = child.wait()
        finally:
            if child.poll() is None:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.wait()
            try:
                _send_artifacts()
            except (OSError, tarfile.TarError) as exc:
                artifact_error = True
                print(f"artifact handoff failed: {exc}", file=sys.stderr)
            server.shutdown()
            thread.join(timeout=5)
        return 125 if artifact_error else returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
