"""The disk that holds the copies of a check: copies that share their data, free space and locks."""

from __future__ import annotations

import os
import shutil
import stat
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from hel.check.settings import CheckError

if sys.platform != "win32":  # There HEL must still say that it needs macOS or Linux.
    import fcntl

GB = 10**9
KEPT_FREE = 5 * GB  # next to all folders that a check needs at the same time
LEAST_FREE = 2 * GB  # while a check runs, because agents and other programs write too
WATCH_S = 0.5
BLOCK = 4096  # the least space that a file takes
FICLONE = 0x40049409  # Linux: let one file share the data of another
CLONE_NOOWNERCOPY = 2  # macOS: files that root copies belong to root, as with shutil


class DiskFull(CheckError):
    """The check ends like after Ctrl-C."""


def copy_file(source: str, target: str) -> None:
    """shutil.copy2, but the new file shares its data with the old one if the disk can do that. A
    change of one never changes the other."""
    if not _clone(source, target):
        # Another check can have found the same free space and copy at the same time.
        require_space(os.path.dirname(target))
        shutil.copy2(source, target)


def copy_tree(
    source: Path, target: Path, copy_function: Callable[[str, str], object] = copy_file
) -> None:
    """Copy a folder of HEL with everything in it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    # On macOS one call copies the whole folder, 7 times faster than a call for each file. If it
    # fails, it leaves nothing behind.
    if sys.platform != "darwin" or not _clone(str(source), str(target)):
        shutil.copytree(source, target, symlinks=True, copy_function=copy_function)


def _clone(source: str, target: str) -> bool:
    """Copy-on-write, for a file or on macOS also for a folder. False if it is not possible."""
    if sys.platform == "darwin":
        import ctypes  # Some builds of Python for Linux do not have it.

        paths = os.fsencode(source), os.fsencode(target)
        if ctypes.CDLL(None).clonefile(*paths, CLONE_NOOWNERCOPY):
            return False
        # The call leaves out the bits that let a program run as its owner, and the times of
        # folders.
        _keep_special_bits(os.stat(source).st_mode, target)
        for folder, _, files in os.walk(source):
            place = target + folder[len(source) :]
            for name in files:
                mode = os.lstat(os.path.join(folder, name)).st_mode
                _keep_special_bits(mode, os.path.join(place, name))
            times = os.stat(folder)
            os.utime(place, ns=(times.st_atime_ns, times.st_mtime_ns))
        return True
    with suppress(OSError), open(source, "rb") as old, open(target, "wb") as new:
        fcntl.ioctl(new, FICLONE, old.fileno())
        shutil.copystat(source, target)
        return True
    return False


def _keep_special_bits(mode: int, target: str) -> None:
    if stat.S_ISREG(mode) and mode & (stat.S_ISUID | stat.S_ISGID):
        os.chmod(target, stat.S_IMODE(mode))


def try_copy_on_write(file: Path, home: Path) -> tuple[bool, bool]:
    """Whether it works from the disk of this file to the one of ``home``, and inside ``home``. The
    name of a system or of a disk does not tell."""
    folder = home / "try"
    folder.mkdir()
    first, second = folder / "first", folder / "second"
    from_there = _clone(str(file), str(first))
    if not from_there:
        shutil.copyfile(file, first)
    inside = _clone(str(first), str(second))
    return from_there, inside


def folder_size(
    folder: Path, leave_out: Callable[[str, list[str]], list[str]] = lambda *_: []
) -> int:
    """The space that an ordinary copy of this folder takes. ``leave_out`` as in copytree."""
    size = 0
    for parent, names, files in os.walk(folder):
        gone = set(leave_out(parent, names + files))
        names[:] = [name for name in names if name not in gone]
        for name in (*names, *(name for name in files if name not in gone)):
            with suppress(FileNotFoundError):  # The user goes on working.
                size += -(-os.lstat(os.path.join(parent, name)).st_size // BLOCK) * BLOCK
    return size


def room_for_copies(home: Path, size: int, needed: int) -> int:
    """How many more copies of this size the disk can hold. Stop if it is fewer than ``needed``."""
    free = shutil.disk_usage(home).free
    room = (free - KEPT_FREE) // max(size, 1)
    if room < needed:
        copies = f"{needed} copies" if needed > 1 else "one copy"
        # The parts add up to the sum, because KEPT_FREE is not rounded.
        parts = f"{gb(needed * size, up=True)} for {copies} of the project, and " if size else ""
        raise CheckError(
            f"Too little space for the copies of a check: {home.parent} has {gb(free)} free, and "
            f"HEL needs at least {gb(needed * size + KEPT_FREE, up=True)} there: {parts}"
            f"{gb(KEPT_FREE)} that stay free for everything else. Free some space, or set "
            "XDG_CACHE_HOME to a folder on another disk. Nothing was run."
        )
    return room


def require_space(folder: str | Path) -> None:
    """Ask this often while something writes into a copy."""
    free = shutil.disk_usage(folder).free
    if free < LEAST_FREE:
        raise DiskFull(
            f"The disk that holds the copies of the check is nearly full: {gb(free)} is free, and "
            f"HEL ends a check below {gb(LEAST_FREE)}."
        )


def gb(size: int, *, up: bool = False) -> str:
    """Never more free space than there is, and never less need."""
    return f"{(size + (GB // 10 - 1 if up else 0)) // (GB // 10) / 10} GB"


def lock(path: Path) -> int | None:
    """The system gives the lock back when this process ends in any way. None when another check
    has it, or when this disk has no locks. Then nobody can tell which checks still run."""
    with suppress(OSError):
        # On NFS, Linux gives this lock only for a file that is open for writing.
        opened = os.open(path, os.O_RDWR)
        try:
            fcntl.flock(opened, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return opened
        except OSError:
            os.close(opened)
    return None
