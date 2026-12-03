"""One tar in place of hundreds of copies.

Harbor builds the solver's image from environment/ only, so node3 puts copies of data/ and tools/ there.
Sci2Env compares the approved commit with the PR head through GitHub's compare API, which lists at most
300 files, and treats a list that long as "cannot tell": the approval is dropped. When the copies would
reach that limit, node3 writes one tar per folder (environment/node3_data.tar) and the Dockerfile unpacks
it with ADD: the solver sees the same files in the same places.

The tar is not compressed and everything in it that is not content is fixed, so it has the same bytes on
every machine and a re-run changes nothing. Nobody can look into it on GitHub; the static rule
``data-archive`` checks that it holds exactly the files of its folder.
"""

from __future__ import annotations

import tarfile
from pathlib import Path, PurePosixPath

COMPARE_LIMIT = 300  # files GitHub's compare API returns; Sci2Env's same_materials() gives up at this many
NODE3_FILES = 12  # what node3 adds besides the copies of data/ and tools/ (at most)
GITHUB_FILE_LIMIT = 100 * 1024 * 1024
MTIME = 946684800  # 2000-01-01 UTC (zip tools refuse dates before 1980)


def too_many(copies: int) -> bool:
    """Would a write-back of this many copies reach the limit?"""
    return copies + NODE3_FILES >= COMPARE_LIMIT


def to_pack(counts: dict[str, int], environment: Path) -> set[str]:
    """Which folders become a tar. ``counts``: folder -> copies to add under environment/. Never where the
    expert already decided how the data enters the image (an own Dockerfile, or an own copy of the folder)."""
    if not too_many(sum(counts.values())) or (environment / "Dockerfile").exists():
        return set()
    return {name for name, n in counts.items() if n > 1 and not (environment / name).exists()}


def write_tar(path: Path, files: dict[str, Path]) -> None:
    """``files``: name inside the tar -> source file."""
    folders = {str(parent) for name in files for parent in PurePosixPath(name).parents} - {"."}
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as tar:
        for name in sorted(folders):
            info = tarfile.TarInfo(name)
            info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, MTIME
            tar.addfile(info)
        for name, f in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = f.stat().st_size, file_mode(f), MTIME
            with f.open("rb") as fh:
                tar.addfile(info, fh)


def file_mode(f: Path) -> int:
    """Git keeps only the executable bit, so nothing else is carried over."""
    return 0o755 if f.stat().st_mode & 0o100 else 0o644


def read_tar(path: Path) -> dict[str, bytes]:
    """Name -> content. Raises tarfile.TarError if there is anything but files and folders in it."""
    with tarfile.open(path) as tar:
        odd = [m.name for m in tar if not (m.isfile() or m.isdir())]
        if odd:
            raise tarfile.TarError(f"{odd[0]} is neither a file nor a folder")
        return {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}


def unpack(path: Path, dst: Path) -> None:
    """What ``ADD x.tar dst`` does, for the host sandbox (files and folders only)."""
    with tarfile.open(path) as tar:
        for m in tar:
            name = PurePosixPath(m.name)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError(f"{path.name}: {m.name} points outside the folder")
            if m.isfile():
                out = dst / name
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(tar.extractfile(m).read())
                out.chmod(m.mode & 0o755 | 0o600)
