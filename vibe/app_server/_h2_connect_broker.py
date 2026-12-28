"""Strict host-side HTTP CONNECT broker for ADR 0026 Apple Container probes.

A probe container runs with ``--network none`` and reaches this broker only
through one bind-mounted Unix socket. The broker accepts a single CONNECT
authority — the configured provider host/port — connects upstream itself, and
then relays bytes verbatim, so TLS stays end-to-end: the broker never
terminates TLS and never sees API keys. Everything else (plain HTTP
forward-proxy requests, other origins, malformed authorities) gets a small
403 and no upstream connection. Nothing here logs headers, credentials, or
payloads.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import stat

# A CONNECT request head is one request line plus a few header lines; anything
# larger is dropped instead of buffered.
_MAX_REQUEST_BYTES = 8 * 1024
# Bound on the client sending its request head and on connecting upstream.
_HANDSHAKE_TIMEOUT_S = 10.0
_RELAY_CHUNK_BYTES = 64 * 1024
_DEFAULT_CONNECT_PORT = 443
_MAX_PORT = 65535
_MAX_PORT_DIGITS = 5
_REQUEST_LINE_PARTS = 3
_SPACE = 0x20
_DEL = 0x7F

_FORBIDDEN_RESPONSE = (
    b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
)
_BAD_GATEWAY_RESPONSE = (
    b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
)
_CONNECT_OK_RESPONSE = b"HTTP/1.1 200 Connection Established\r\n\r\n"


def _normalize_host(host: str) -> str:
    """The only host normalization: lowercase, drop trailing DNS dots."""
    return host.rstrip(".").lower()


def _has_control_char(text: str) -> bool:
    """True for any control character or DEL; a plain space is not one."""
    return any(ord(ch) < _SPACE or ord(ch) == _DEL for ch in text)


def _split_authority(target: str) -> tuple[str, str] | None:
    """Split an authority into host and port text; None if the shape is off."""
    if target.startswith("["):
        end = target.find("]")
        if end < 0:
            return None
        rest = target[end + 1 :]
        if rest and not rest.startswith(":"):
            return None
        return target[1:end], rest[1:] if rest else ""
    if target.count(":") > 1:
        return None
    host, sep, port_text = target.partition(":")
    if sep and not port_text:
        return None
    return host, port_text


def _parse_port(port_text: str) -> int | None:
    """A missing port is the CONNECT default; a present one must be in range."""
    if not port_text:
        return _DEFAULT_CONNECT_PORT
    if len(port_text) > _MAX_PORT_DIGITS or not port_text.isdigit():
        return None
    port = int(port_text)
    return port if 1 <= port <= _MAX_PORT else None


def _parse_authority(target: str) -> tuple[str, int] | None:
    """Parse a CONNECT authority-form target into ``(host, port)``.

    ``None`` for anything malformed: userinfo, path, query, fragment, control
    characters, a bare IPv6 literal, or a bad port.
    """
    if not target or _has_control_char(target) or any(ch in target for ch in "@/?#"):
        return None
    split = _split_authority(target)
    if split is None:
        return None
    host, port_text = split
    port = _parse_port(port_text)
    normalized = _normalize_host(host) if host else ""
    if port is None or not normalized:
        return None
    return normalized, port


async def _pump(
    source: asyncio.StreamReader, destination: asyncio.StreamWriter
) -> None:
    """Relay one direction until EOF, then half-close the other side."""
    try:
        while data := await source.read(_RELAY_CHUNK_BYTES):
            destination.write(data)
            await destination.drain()
    finally:
        try:
            destination.write_eof()
        except (OSError, RuntimeError):
            pass


def _remove_stale_socket(path: Path) -> None:
    """Unlink a stale socket at ``path``; refuse to clobber anything else."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode):
        raise OSError(f"refusing to replace non-socket file: {path}")
    path.unlink()


class H2ConnectBroker:
    """CONNECT-only relay from one Unix socket to one configured upstream."""

    def __init__(self) -> None:
        self._socket_path: Path | None = None
        self._server: asyncio.AbstractServer | None = None
        self._handlers: set[asyncio.Task[None]] = set()
        self._host = ""
        self._port = 0

    @property
    def socket_path(self) -> Path:
        """The Unix socket path this broker listens on."""
        if self._socket_path is None:
            raise RuntimeError("H2ConnectBroker.start() has not run")
        return self._socket_path

    async def start(self, socket_path: Path, host: str, port: int) -> None:
        """Listen on ``socket_path``; allow CONNECT only to ``host:port``."""
        if self._server is not None:
            raise RuntimeError("H2ConnectBroker is already started")
        normalized_host = _normalize_host(host)
        if not normalized_host or not 1 <= port <= _MAX_PORT:
            raise ValueError(f"invalid upstream authority {host!r}:{port}")
        path = Path(socket_path)
        _remove_stale_socket(path)
        server: asyncio.AbstractServer | None = None
        try:
            server = await asyncio.start_unix_server(
                self._on_connection, path=str(path), limit=_MAX_REQUEST_BYTES
            )
            os.chmod(path, 0o600)
        except BaseException:
            if server is not None:
                server.close()
                await server.wait_closed()
            path.unlink(missing_ok=True)
            raise
        self._socket_path = path
        self._server = server
        self._host = normalized_host
        self._port = port

    async def aclose(self) -> None:
        """Stop the listener, terminate active handlers, remove the socket."""
        server, self._server = self._server, None
        handlers = list(self._handlers)
        self._handlers.clear()
        # Handlers first: on 3.12 wait_closed() also waits for active
        # connections, so closing the listener before cancelling them hangs.
        for task in handlers:
            task.cancel()
        if handlers:
            await asyncio.gather(*handlers, return_exceptions=True)
        if server is not None:
            server.close()
            await server.wait_closed()
        if self._socket_path is not None:
            self._socket_path.unlink(missing_ok=True)

    def _on_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.create_task(self._handle(reader, writer))
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            if not await self._read_request(reader, writer):
                return
            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(self._host, self._port),
                    timeout=_HANDSHAKE_TIMEOUT_S,
                )
            except (OSError, TimeoutError):
                writer.write(_BAD_GATEWAY_RESPONSE)
                await writer.drain()
                return
            writer.write(_CONNECT_OK_RESPONSE)
            await writer.drain()
            pumps = [
                asyncio.create_task(_pump(reader, upstream_writer)),
                asyncio.create_task(_pump(upstream_reader, writer)),
            ]
            await asyncio.gather(*pumps, return_exceptions=True)
        except (
            OSError,
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            pass
        finally:
            writers = [w for w in (upstream_writer, writer) if w is not None]
            for w in writers:
                w.close()
            await asyncio.gather(
                *(w.wait_closed() for w in writers), return_exceptions=True
            )

    async def _read_request(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> bool:
        """Read and validate the head; 403 anything but an allowed CONNECT."""
        try:
            head = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), timeout=_HANDSHAKE_TIMEOUT_S
            )
        except (
            OSError,
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            return False
        try:
            line = head.split(b"\r\n", 1)[0].decode("ascii")
        except UnicodeDecodeError:
            line = ""
        parts = line.split(" ")
        allowed = (
            len(parts) == _REQUEST_LINE_PARTS
            and parts[0] == "CONNECT"
            and parts[2] == "HTTP/1.1"
            and not _has_control_char(line)
            and _parse_authority(parts[1]) == (self._host, self._port)
        )
        if not allowed:
            writer.write(_FORBIDDEN_RESPONSE)
            await writer.drain()
        return allowed
