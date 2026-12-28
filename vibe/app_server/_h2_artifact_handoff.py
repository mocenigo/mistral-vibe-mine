"""Host side of the artifact handoff from a disposable Apple Container probe.

The probe container never gets a writable bind mount of the host artifact
directory. It gets one dedicated Unix socket; when the probe exits, the relay
inside the container streams a tar of its artifacts over that socket. This
module receives the stream into a file and, only after the container has
terminated, extracts it with ``extract_artifacts``.

The probe is treated as malicious: the socket is owner-only and accepts one
connection, the upload is size-capped and streamed to disk, and extraction
allows only regular files and directories below the destination, never
following a symlink on either side. Nothing here logs payload contents.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import socket
import stat
import tarfile

# Hard cap on the tar stream a probe may push; the relay sends far less.
_MAX_UPLOAD_BYTES = 80 * 1024 * 1024
# ``finish`` waits at most this long for the one upload. The container is
# already gone when ``finish`` runs, so its socket reaches EOF quickly.
_DEFAULT_FINISH_TIMEOUT_S = 15.0
# Per-read idle cap in the upload handler, so a stuck peer cannot hold it.
_DEFAULT_IO_TIMEOUT_S = 30.0
_CHUNK_BYTES = 64 * 1024
_SOCKET_MODE = 0o600
_FILE_MODE = 0o600
_DIR_MODE = 0o700


class H2ArtifactError(RuntimeError):
    """The artifact handoff or extraction broke a safety rule."""


class H2ArtifactReceiver:
    """Receives one tar stream from a probe container over a Unix socket."""

    def __init__(
        self,
        *,
        finish_timeout_s: float = _DEFAULT_FINISH_TIMEOUT_S,
        io_timeout_s: float = _DEFAULT_IO_TIMEOUT_S,
    ) -> None:
        self._finish_timeout_s = finish_timeout_s
        self._io_timeout_s = io_timeout_s
        self._server: asyncio.AbstractServer | None = None
        self._socket_path: Path | None = None
        self._socket_id: tuple[int, int] | None = None
        self._archive_path: Path | None = None
        self._handlers: set[asyncio.Task[None]] = set()
        self._upload_task: asyncio.Task[None] | None = None
        self._done = asyncio.Event()
        self._result: Path | None = None
        self._error: H2ArtifactError | None = None
        self._finished = False
        self._finished_error: H2ArtifactError | None = None
        self._closed = False

    async def start(self, socket_path: Path, archive_path: Path) -> None:
        """Listen on ``socket_path``; the one upload lands in ``archive_path``."""
        if self._server is not None or self._closed:
            raise H2ArtifactError("H2ArtifactReceiver is already started")
        path = Path(socket_path)
        _remove_stale_socket(path)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(os.fspath(path))
            # Owner-only from the moment the socket file exists.
            os.chmod(path, _SOCKET_MODE)
            info = os.lstat(path)
            sock.listen(socket.SOMAXCONN)
            sock.setblocking(False)
            server = await asyncio.start_unix_server(self._on_connection, sock=sock)
        except OSError as exc:
            sock.close()
            path.unlink(missing_ok=True)
            raise H2ArtifactError(f"cannot listen on {path}: {exc.strerror}") from exc
        self._socket_id = (info.st_dev, info.st_ino)
        self._server = server
        self._socket_path = path
        self._archive_path = Path(archive_path)

    async def finish(self) -> Path:
        """Wait, bounded, for the one upload; close the listener; return it."""
        if self._finished:
            if self._finished_error is not None:
                raise self._finished_error
            if self._result is None:
                raise H2ArtifactError("artifact upload did not complete")
            return self._result
        if self._server is None:
            raise H2ArtifactError("H2ArtifactReceiver is not running")
        try:
            await asyncio.wait_for(self._done.wait(), timeout=self._finish_timeout_s)
        except TimeoutError as exc:
            error = H2ArtifactError(
                f"no complete artifact upload within {self._finish_timeout_s}s"
            )
            self._finished = True
            self._finished_error = error
            raise error from exc
        self._finished = True
        await self._stop_listener()
        if self._error is not None:
            self._finished_error = self._error
            raise self._error
        if self._result is None:
            error = H2ArtifactError("artifact upload did not complete")
            self._finished_error = error
            raise error
        return self._result

    async def aclose(self) -> None:
        """Stop the listener and any active handler; safe to call twice."""
        if self._closed:
            return
        self._closed = True
        handlers = list(self._handlers)
        self._handlers.clear()
        self._upload_task = None
        for task in handlers:
            task.cancel()
        if handlers:
            await asyncio.gather(*handlers, return_exceptions=True)
        await self._stop_listener()
        if self._archive_path is not None:
            _partial_path(self._archive_path).unlink(missing_ok=True)

    def _on_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if self._closed or self._upload_task is not None:
            # One upload only; extra or late connections are dropped at once.
            writer.close()
            return
        task = asyncio.create_task(self._receive(reader, writer))
        self._upload_task = task
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)

    async def _receive(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        archive = self._archive_path
        if archive is None:
            writer.close()
            return
        tmp = _partial_path(archive)
        replaced = False
        try:
            received = 0
            fd = os.open(
                tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, _FILE_MODE
            )
            with os.fdopen(fd, "wb") as out:
                while True:
                    chunk = await asyncio.wait_for(
                        reader.read(_CHUNK_BYTES), timeout=self._io_timeout_s
                    )
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > _MAX_UPLOAD_BYTES:
                        raise H2ArtifactError(
                            f"artifact upload exceeds {_MAX_UPLOAD_BYTES} bytes"
                        )
                    out.write(chunk)
            os.chmod(tmp, _FILE_MODE)
            os.replace(tmp, archive)
            replaced = True
            _check_archive(archive)
        except asyncio.CancelledError:
            tmp.unlink(missing_ok=True)
            self._error = H2ArtifactError("artifact upload cancelled")
            raise
        except (H2ArtifactError, OSError, TimeoutError, tarfile.TarError) as exc:
            tmp.unlink(missing_ok=True)
            if replaced:
                archive.unlink(missing_ok=True)
            if isinstance(exc, H2ArtifactError):
                self._error = exc
            else:
                reason = type(exc).__name__
                self._error = H2ArtifactError(f"artifact upload failed: {reason}")
        else:
            self._result = archive
        finally:
            self._done.set()
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, ConnectionError):
                pass

    async def _stop_listener(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            await server.wait_closed()
        self._unlink_socket()

    def _unlink_socket(self) -> None:
        path, self._socket_path = self._socket_path, None
        if path is None:
            return
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return
        if (
            self._socket_id is not None
            and (info.st_dev, info.st_ino) == self._socket_id
        ):
            path.unlink(missing_ok=True)


def _remove_stale_socket(path: Path) -> None:
    """Unlink a stale socket at ``path``; refuse to clobber anything else."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode):
        raise H2ArtifactError(f"refusing to replace non-socket file: {path}")
    path.unlink()


def _partial_path(archive_path: Path) -> Path:
    return archive_path.with_name(archive_path.name + ".part")


def _check_archive(archive_path: Path) -> None:
    """Fail unless ``archive_path`` is a complete uncompressed tar stream."""
    fd = os.open(archive_path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as raw, tarfile.open(fileobj=raw, mode="r|") as tar:
        for _member in tar:
            pass


def extract_artifacts(
    archive_path: Path,
    dest_dir: Path,
    *,
    max_bytes: int = 64 * 1024 * 1024,
    max_files: int = 4096,
) -> None:
    """Extract a probe artifact tar below ``dest_dir``.

    Only regular files and directories are allowed. Symlinks, hardlinks,
    devices, FIFOs, absolute paths, ``..`` traversal, and duplicate paths are
    rejected, as are more than ``max_files`` members or ``max_bytes`` of file
    data. No source or destination symlink is ever followed.
    """
    archive = Path(archive_path)
    dest = Path(dest_dir)
    if max_files < 1 or max_bytes < 0:
        raise H2ArtifactError("max_files and max_bytes must be positive")
    _ensure_dest_dir(dest)
    seen: set[tuple[str, ...]] = set()
    total_bytes = 0
    members = 0
    try:
        fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise H2ArtifactError(f"cannot open artifact archive: {exc.strerror}") from exc
    try:
        with os.fdopen(fd, "rb") as raw, tarfile.open(fileobj=raw, mode="r|") as tar:
            for member in tar:
                members += 1
                if members > max_files:
                    raise H2ArtifactError(f"archive has more than {max_files} members")
                parts = _member_parts(member.name)
                if not parts:
                    if not member.isdir():
                        raise H2ArtifactError("archive member has an empty path")
                    continue
                if parts in seen:
                    raise H2ArtifactError(f"duplicate archive path: {'/'.join(parts)}")
                seen.add(parts)
                if member.isdir():
                    _make_dir(dest, parts)
                elif member.isreg():
                    total_bytes = _extract_file(
                        tar, member, dest, parts, total_bytes, max_bytes
                    )
                else:
                    raise H2ArtifactError(
                        f"unsupported archive member type: {'/'.join(parts)}"
                    )
    except tarfile.TarError as exc:
        raise H2ArtifactError("malformed artifact archive") from exc
    except OSError as exc:
        raise H2ArtifactError(
            f"cannot extract artifact archive: {exc.strerror}"
        ) from exc


def _member_parts(name: str) -> tuple[str, ...]:
    """Split a member name into relative parts; reject absolute or escaping."""
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise H2ArtifactError(f"absolute archive path: {name!r}")
    parts = tuple(part for part in name.split("/") if part not in {"", "."})
    if ".." in parts:
        raise H2ArtifactError(f"archive path escapes the destination: {name!r}")
    return parts


def _ensure_dest_dir(dest: Path) -> None:
    """Create ``dest`` if missing; refuse a symlink anywhere along it."""
    missing: list[Path] = []
    current = dest
    while True:
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            missing.append(current)
            current = current.parent
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise H2ArtifactError(f"destination is not a real directory: {dest}")
        break
    for path in reversed(missing):
        os.mkdir(path, _DIR_MODE)
        os.chmod(path, _DIR_MODE)


def _checked_path(dest: Path, parts: tuple[str, ...]) -> Path:
    """Resolve a member path below ``dest`` without following symlinks.

    Missing intermediate directories are created; any existing symlink
    component is rejected, so no later write can follow it.
    """
    current = dest
    for depth, part in enumerate(parts):
        current /= part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            if depth < len(parts) - 1:
                os.mkdir(current, _DIR_MODE)
                os.chmod(current, _DIR_MODE)
                continue
            break
        if stat.S_ISLNK(info.st_mode):
            raise H2ArtifactError(
                f"destination component is a symlink: {'/'.join(parts[: depth + 1])}"
            )
    return current


def _make_dir(dest: Path, parts: tuple[str, ...]) -> None:
    path = _checked_path(dest, parts)
    os.mkdir(path, _DIR_MODE)
    os.chmod(path, _DIR_MODE)


def _extract_file(
    tar: tarfile.TarFile,
    member: tarfile.TarInfo,
    dest: Path,
    parts: tuple[str, ...],
    total_bytes: int,
    max_bytes: int,
) -> int:
    """Write one regular member via a temp file plus ``os.replace``."""
    source = tar.extractfile(member)
    if source is None:
        raise H2ArtifactError(f"cannot read archive member: {'/'.join(parts)}")
    if total_bytes + member.size > max_bytes:
        raise H2ArtifactError(f"archive holds more than {max_bytes} bytes of file data")
    path = _checked_path(dest, parts)
    tmp = path.with_name(f".{path.name}.h2-{os.getpid()}.tmp")
    written = 0
    try:
        fd = os.open(
            tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, _FILE_MODE
        )
        with os.fdopen(fd, "wb") as out:
            while chunk := source.read(_CHUNK_BYTES):
                written += len(chunk)
                if total_bytes + written > max_bytes:
                    raise H2ArtifactError(
                        f"archive holds more than {max_bytes} bytes of file data"
                    )
                out.write(chunk)
        os.chmod(tmp, _FILE_MODE)
        # Replaces a pre-existing destination entry instead of following it.
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return total_bytes + written
