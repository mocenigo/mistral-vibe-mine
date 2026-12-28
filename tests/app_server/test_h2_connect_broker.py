from __future__ import annotations

import asyncio
from pathlib import Path
import shutil
import socket
import stat
import tempfile

import pytest

from vibe.app_server import _h2_connect_broker
from vibe.app_server._h2_connect_broker import H2ConnectBroker
from vibe.utils.platform import is_windows

pytestmark = pytest.mark.skipif(is_windows(), reason="POSIX Unix sockets")


@pytest.fixture(autouse=True)
def _isolated_vibe_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scrub live-session vars and point every VIBE_* path at a temp dir."""
    for name in (
        "VIBEX_MODE",
        "VIBEX_ENTRYPOINT",
        "VIBE_SESSION",
        "VIBE_APP_SERVER_CMD",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VIBE_HOME", str(tmp_path / "vibe-home"))
    monkeypatch.setenv("VIBE_SESSION_LOG_DIR", str(tmp_path / "session-logs"))
    monkeypatch.setenv("VIBE_HARNESS_DIR", str(tmp_path / "harness"))


@pytest.fixture
def socket_dir():
    # Short, under /tmp: a Unix socket path must fit in 104 bytes on macOS.
    directory = Path(tempfile.mkdtemp(prefix="h2b-", dir="/tmp"))
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


class _EchoUpstream:
    """Local TCP echo server that counts accepted connections."""

    def __init__(self):
        self.connections = 0
        self.server = None

    async def start(self, host="127.0.0.1"):
        self.server = await asyncio.start_server(self._handle, host, 0)
        return self.server.sockets[0].getsockname()[1]

    async def _handle(self, reader, writer):
        self.connections += 1
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    async def aclose(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()


async def _start_broker(socket_dir: Path, host: str, port: int):
    broker = H2ConnectBroker()
    socket_path = socket_dir / "broker.sock"
    await broker.start(socket_path, host, port)
    return broker, socket_path


async def _request(socket_path: Path, head: bytes):
    reader, writer = await asyncio.open_unix_connection(str(socket_path))
    writer.write(head)
    await writer.drain()
    response = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
    return reader, writer, response


@pytest.mark.asyncio
async def test_allowed_connect_relays_bytes_and_closes_cleanly(socket_dir):
    echo = _EchoUpstream()
    port = await echo.start()
    broker, socket_path = await _start_broker(socket_dir, "127.0.0.1", port)
    try:
        assert broker.socket_path == socket_path
        assert stat.S_IMODE(socket_path.stat().st_mode) == 0o600
        reader, writer, response = await _request(
            socket_path,
            f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: h\r\n\r\n".encode(),
        )
        assert response.startswith(b"HTTP/1.1 200")
        assert echo.connections == 1
        writer.write(b"ping")
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(4), timeout=5) == b"ping"
        writer.close()
        # The client half-close propagates: the tunnel ends with EOF, not a hang.
        assert await asyncio.wait_for(reader.read(), timeout=5) == b""
    finally:
        await broker.aclose()
        await echo.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "authority",
    ["localhost:{port}", "LOCALHOST:{port}", "LocalHost.:{port}", "localhost.:{port}"],
)
async def test_connect_authority_allows_case_and_trailing_dot(socket_dir, authority):
    echo = _EchoUpstream()
    port = await echo.start("localhost")
    broker, socket_path = await _start_broker(socket_dir, "LOCALHOST.", port)
    try:
        head = f"CONNECT {authority.format(port=port)} HTTP/1.1\r\n\r\n".encode()
        reader, writer, response = await _request(socket_path, head)
        assert response.startswith(b"HTTP/1.1 200")
        writer.write(b"x")
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(1), timeout=5) == b"x"
        writer.close()
    finally:
        await broker.aclose()
        await echo.aclose()


_REJECTED_REQUEST_LINES = [
    "CONNECT evil.example:{port} HTTP/1.1",  # wrong host
    "CONNECT 127.0.0.1:1 HTTP/1.1",  # wrong port
    "CONNECT 127.0.0.1:{port}/path HTTP/1.1",  # path
    "CONNECT 127.0.0.1:{port}?q=1 HTTP/1.1",  # query
    "CONNECT 127.0.0.1:{port}#f HTTP/1.1",  # fragment
    "CONNECT user@127.0.0.1:{port} HTTP/1.1",  # userinfo
    "CONNECT 127.0.0.1:abc HTTP/1.1",  # non-numeric port
    "CONNECT 127.0.0.1: HTTP/1.1",  # empty port
    "CONNECT 127.0.0.1:0 HTTP/1.1",  # port out of range
    "CONNECT 127.0.0.1:99999 HTTP/1.1",  # port out of range
    "CONNECT :{port} HTTP/1.1",  # empty host
    "CONNECT 127.0.0.1\t:{port} HTTP/1.1",  # control character
    "CONNECT  127.0.0.1:{port} HTTP/1.1",  # double space
    "CONNECT 127.0.0.1:{port} HTTP/1.0",  # wrong version
    "GET http://127.0.0.1:{port}/ HTTP/1.1",  # plain HTTP forward proxy
    "GET / HTTP/1.1",  # origin-form, not CONNECT
    "POST http://example.com/ HTTP/1.1",  # absolute-form, not CONNECT
]


@pytest.mark.asyncio
@pytest.mark.parametrize("request_line", _REJECTED_REQUEST_LINES)
async def test_rejected_requests_get_403_without_upstream_contact(
    socket_dir, request_line
):
    echo = _EchoUpstream()
    port = await echo.start()
    broker, socket_path = await _start_broker(socket_dir, "127.0.0.1", port)
    try:
        head = f"{request_line.format(port=port)}\r\nHost: h\r\n\r\n".encode()
        reader, writer, response = await _request(socket_path, head)
        assert response.startswith(b"HTTP/1.1 403")
        writer.close()
        assert echo.connections == 0
    finally:
        await broker.aclose()
        await echo.aclose()


@pytest.mark.asyncio
async def test_oversized_request_head_is_dropped_without_upstream_contact(socket_dir):
    echo = _EchoUpstream()
    port = await echo.start()
    broker, socket_path = await _start_broker(socket_dir, "127.0.0.1", port)
    try:
        reader, writer = await asyncio.open_unix_connection(str(socket_path))
        writer.write(
            f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nX-Pad: ".encode()
            + b"a" * (16 * 1024)
        )
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), timeout=5)
        assert b"200" not in data
        assert echo.connections == 0
        writer.close()
    finally:
        await broker.aclose()
        await echo.aclose()


@pytest.mark.asyncio
async def test_handshake_timeout_closes_idle_connection(socket_dir, monkeypatch):
    monkeypatch.setattr(_h2_connect_broker, "_HANDSHAKE_TIMEOUT_S", 0.2)
    echo = _EchoUpstream()
    port = await echo.start()
    broker, socket_path = await _start_broker(socket_dir, "127.0.0.1", port)
    try:
        reader, writer = await asyncio.open_unix_connection(str(socket_path))
        assert await asyncio.wait_for(reader.read(), timeout=5) == b""
        assert echo.connections == 0
        writer.close()
    finally:
        await broker.aclose()
        await echo.aclose()


@pytest.mark.asyncio
async def test_upstream_refused_gets_502(socket_dir):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    broker, socket_path = await _start_broker(socket_dir, "127.0.0.1", port)
    try:
        head = f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode()
        reader, writer, response = await _request(socket_path, head)
        assert response.startswith(b"HTTP/1.1 502")
        writer.close()
    finally:
        await broker.aclose()


@pytest.mark.asyncio
async def test_aclose_stops_listener_terminates_handlers_and_removes_socket(socket_dir):
    echo = _EchoUpstream()
    port = await echo.start()
    broker, socket_path = await _start_broker(socket_dir, "127.0.0.1", port)
    reader, writer, response = await _request(
        socket_path, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode()
    )
    assert response.startswith(b"HTTP/1.1 200")
    assert echo.connections == 1

    await broker.aclose()
    await broker.aclose()  # idempotent

    assert not socket_path.exists()
    # The active tunnel was terminated: the client sees EOF.
    assert await asyncio.wait_for(reader.read(), timeout=5) == b""
    writer.close()
    # The listener is gone: new connections to the path fail.
    with pytest.raises(OSError):
        await asyncio.open_unix_connection(str(socket_path))
    await echo.aclose()
