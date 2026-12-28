"""Tests for the host-side artifact handoff from a disposable probe container."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import io
import os
from pathlib import Path
import shutil
import stat
import tarfile
import tempfile
import time

import pytest

from vibe.app_server import _h2_artifact_handoff
from vibe.app_server._h2_artifact_handoff import (
    H2ArtifactError,
    H2ArtifactReceiver,
    extract_artifacts,
)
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
    directory = Path(tempfile.mkdtemp(prefix="h2a-", dir="/tmp"))
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _tar_bytes(build: Callable[[tarfile.TarFile], None]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w|") as tar:
        build(tar)
    return buffer.getvalue()


def _archive(
    tmp_path: Path, name: str, build: Callable[[tarfile.TarFile], None]
) -> Path:
    path = tmp_path / name
    path.write_bytes(_tar_bytes(build))
    return path


def _add_dir(tar: tarfile.TarFile, name: str) -> None:
    info = tarfile.TarInfo(name)
    info.type = tarfile.DIRTYPE
    tar.addfile(info)


def _add_file(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))


def _add_link(tar: tarfile.TarFile, name: str, target: str, kind: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = target
    tar.addfile(info)


def _add_special(tar: tarfile.TarFile, name: str, kind: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.type = kind
    tar.addfile(info)


async def _upload(socket_path: Path, payload: bytes) -> None:
    _reader, writer = await asyncio.open_unix_connection(str(socket_path))
    try:
        writer.write(payload)
        await writer.drain()
    except (ConnectionError, OSError):
        pass
    writer.close()
    try:
        await writer.wait_closed()
    except (ConnectionError, OSError):
        pass


@pytest.mark.asyncio
async def test_upload_then_extract_nested_artifacts(
    tmp_path: Path, socket_dir: Path
) -> None:
    receiver = H2ArtifactReceiver()
    socket_path = socket_dir / "artifacts.sock"
    archive_path = tmp_path / "artifact.tar"
    await receiver.start(socket_path, archive_path)
    assert stat.S_IMODE(os.lstat(socket_path).st_mode) == 0o600

    def build(tar: tarfile.TarFile) -> None:
        _add_dir(tar, ".")
        _add_dir(tar, "docs")
        _add_file(tar, "docs/readme.md", b"# hello\n")
        _add_file(tar, "top.txt", b"top level\n")

    payload = _tar_bytes(build)
    reader1, writer1 = await asyncio.open_unix_connection(str(socket_path))
    writer1.write(payload[:64])
    await writer1.drain()
    # A second connection while the one upload is active is closed at once.
    reader2, writer2 = await asyncio.open_unix_connection(str(socket_path))
    assert await asyncio.wait_for(reader2.read(16), timeout=2) == b""
    writer2.close()
    writer1.write(payload[64:])
    await writer1.drain()
    writer1.close()
    await writer1.wait_closed()

    result = await receiver.finish()
    assert result == archive_path
    assert archive_path.read_bytes() == payload
    assert not socket_path.exists()

    dest = tmp_path / "out"
    extract_artifacts(archive_path, dest)
    assert (dest / "top.txt").read_bytes() == b"top level\n"
    assert (dest / "docs" / "readme.md").read_bytes() == b"# hello\n"
    assert stat.S_IMODE(os.lstat(dest / "top.txt").st_mode) == 0o600
    assert stat.S_IMODE(os.lstat(dest / "docs").st_mode) == 0o700
    await receiver.aclose()


def test_extract_rejects_symlink_member(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "secret.txt"
    target.write_bytes(b"do not touch\n")

    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "safe.txt", b"ok\n")
        _add_link(tar, "link", str(target), tarfile.SYMTYPE)

    archive = _archive(tmp_path, "evil.tar", build)
    dest = tmp_path / "out"
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, dest)
    assert not (dest / "link").exists()
    assert target.read_bytes() == b"do not touch\n"


def test_extract_rejects_hardlink_member(tmp_path: Path) -> None:
    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "a.txt", b"aaa\n")
        _add_link(tar, "b.txt", "a.txt", tarfile.LNKTYPE)

    archive = _archive(tmp_path, "hardlink.tar", build)
    dest = tmp_path / "out"
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, dest)
    assert not (dest / "b.txt").exists()


def test_extract_rejects_absolute_member(tmp_path: Path) -> None:
    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "/abs.txt", b"nope\n")

    archive = _archive(tmp_path, "abs.tar", build)
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, tmp_path / "out")
    assert not Path("/abs.txt").exists()


def test_extract_rejects_parent_traversal(tmp_path: Path) -> None:
    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "../escape.txt", b"nope\n")

    archive = _archive(tmp_path, "escape.tar", build)
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, tmp_path / "out")
    assert not (tmp_path.parent / "escape.txt").exists()


@pytest.mark.parametrize("kind", [tarfile.FIFOTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE])
def test_extract_rejects_special_members(tmp_path: Path, kind: bytes) -> None:
    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "ok.txt", b"ok\n")
        _add_special(tar, "special", kind)

    archive = _archive(tmp_path, "special.tar", build)
    dest = tmp_path / "out"
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, dest)
    assert not (dest / "special").exists()


def test_extract_rejects_excess_member_bytes(tmp_path: Path) -> None:
    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "big.bin", b"x" * 64)

    archive = _archive(tmp_path, "big.tar", build)
    dest = tmp_path / "out"
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, dest, max_bytes=16)
    assert not (dest / "big.bin").exists()


def test_extract_rejects_excess_member_count(tmp_path: Path) -> None:
    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "a", b"1")
        _add_file(tar, "b", b"2")
        _add_file(tar, "c", b"3")

    archive = _archive(tmp_path, "many.tar", build)
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, tmp_path / "out", max_files=2)


def test_extract_rejects_duplicate_paths(tmp_path: Path) -> None:
    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "a.txt", b"one\n")
        _add_file(tar, "a.txt", b"two\n")

    archive = _archive(tmp_path, "dup.tar", build)
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, tmp_path / "out")


def test_extract_rejects_destination_symlink_component(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "sub").symlink_to(outside)

    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "sub/file.txt", b"payload\n")

    archive = _archive(tmp_path, "dest-link.tar", build)
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, dest)
    assert list(outside.iterdir()) == []
    assert (dest / "sub").is_symlink()


def test_extract_rejects_destination_symlink_at_file(tmp_path: Path) -> None:
    target = tmp_path / "target.txt"
    target.write_bytes(b"original\n")
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "top.txt").symlink_to(target)

    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "top.txt", b"payload\n")

    archive = _archive(tmp_path, "file-link.tar", build)
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, dest)
    assert target.read_bytes() == b"original\n"
    assert (dest / "top.txt").is_symlink()


def test_extract_rejects_symlinked_archive(tmp_path: Path) -> None:
    def build(tar: tarfile.TarFile) -> None:
        _add_file(tar, "ok.txt", b"ok\n")

    real = _archive(tmp_path, "real.tar", build)
    link = tmp_path / "link.tar"
    link.symlink_to(real)
    dest = tmp_path / "out"
    with pytest.raises(H2ArtifactError):
        extract_artifacts(link, dest)
    assert not any(dest.iterdir())


def test_extract_rejects_malformed_archive(tmp_path: Path) -> None:
    archive = tmp_path / "noise.tar"
    archive.write_bytes(b"this is not a tar stream, just noise" * 8)
    with pytest.raises(H2ArtifactError):
        extract_artifacts(archive, tmp_path / "out")


@pytest.mark.asyncio
async def test_finish_without_upload_fails_within_bounded_wait(
    tmp_path: Path, socket_dir: Path
) -> None:
    receiver = H2ArtifactReceiver(finish_timeout_s=0.3)
    socket_path = socket_dir / "a.sock"
    archive_path = tmp_path / "a.tar"
    await receiver.start(socket_path, archive_path)
    started = time.monotonic()
    with pytest.raises(H2ArtifactError):
        await receiver.finish()
    assert time.monotonic() - started < 5
    assert not archive_path.exists()
    await receiver.aclose()
    assert not socket_path.exists()


@pytest.mark.asyncio
async def test_finish_rejects_oversized_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, socket_dir: Path
) -> None:
    monkeypatch.setattr(_h2_artifact_handoff, "_MAX_UPLOAD_BYTES", 1024)
    receiver = H2ArtifactReceiver(finish_timeout_s=5)
    socket_path = socket_dir / "big.sock"
    archive_path = tmp_path / "big.tar"
    await receiver.start(socket_path, archive_path)
    upload = asyncio.create_task(_upload(socket_path, b"x" * 4096))
    with pytest.raises(H2ArtifactError):
        await receiver.finish()
    await upload
    assert not archive_path.exists()
    assert not Path(str(archive_path) + ".part").exists()
    await receiver.aclose()


@pytest.mark.asyncio
async def test_finish_rejects_malformed_upload(
    tmp_path: Path, socket_dir: Path
) -> None:
    receiver = H2ArtifactReceiver(finish_timeout_s=5)
    socket_path = socket_dir / "bad.sock"
    archive_path = tmp_path / "bad.tar"
    await receiver.start(socket_path, archive_path)
    await _upload(socket_path, b"definitely not a tar stream, just noise" * 4)
    with pytest.raises(H2ArtifactError):
        await receiver.finish()
    assert not archive_path.exists()
    await receiver.aclose()


@pytest.mark.asyncio
async def test_aclose_without_upload_is_clean_and_idempotent(
    tmp_path: Path, socket_dir: Path
) -> None:
    receiver = H2ArtifactReceiver()
    socket_path = socket_dir / "idle.sock"
    archive_path = tmp_path / "idle.tar"
    await receiver.start(socket_path, archive_path)
    await receiver.aclose()
    await receiver.aclose()
    assert not socket_path.exists()
    with pytest.raises(H2ArtifactError):
        await receiver.finish()
    assert not archive_path.exists()


@pytest.mark.asyncio
async def test_aclose_terminates_an_active_idle_upload(
    tmp_path: Path, socket_dir: Path
) -> None:
    receiver = H2ArtifactReceiver()
    socket_path = socket_dir / "active.sock"
    await receiver.start(socket_path, tmp_path / "active.tar")
    reader, writer = await asyncio.open_unix_connection(str(socket_path))
    await asyncio.sleep(0.01)

    await asyncio.wait_for(receiver.aclose(), timeout=1)

    assert await asyncio.wait_for(reader.read(), timeout=1) == b""
    assert not socket_path.exists()
    writer.close()
