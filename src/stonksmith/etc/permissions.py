# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Owner-only permissions for everything StonkSmith writes.

This lived in ``etc.browser_connection``, where the only way to reach a chmod was
to import Playwright. Page captures were never the only files that needed one:
the account databases hold every balance and account number this tool has ever
recorded, the config holds a SnapTrade client id and a pay grade, the run log
holds whatever the run printed, and the Playwright trace is a DOM recording of a
signed-in brokerage session. None of those layers can import a browser driver.

Every call is best-effort. A filesystem without POSIX permissions -- a Windows
volume, a network mount, a container bind -- must not turn "the balance was
written down" into a failed run. That is a deliberate trade rather than an
oversight: this hardens the common case and is not a guarantee, and SECURITY.md
says so rather than implying otherwise.
"""

import contextlib
import os
import stat
from pathlib import Path

#: A file only its owner may read or write.
OWNER_ONLY_FILE = 0o600

#: A directory only its owner may enter, list or write.
#:
#: The load-bearing one. A directory mode is the only control that reaches a file
#: this tool did not write -- a Playwright trace that Playwright saved, a Chrome
#: profile that Chromium populated, a CDP profile created by a command we only
#: printed. Denying traversal covers all of them without knowing they exist.
OWNER_ONLY_DIR = 0o700


def restrict(path: Path) -> None:
    """
    Make a file owner-readable only.

    Captures are raw markup from a signed-in brokerage session and can contain
    account numbers, balances, and 2FA context; a database holds the same
    history over time. Default permissions follow the process umask, which is
    commonly world-readable.
    :param path: The file to restrict
    """

    # Best-effort: a filesystem without POSIX permissions must not turn a
    # diagnostic capture into a failure.
    with contextlib.suppress(OSError):
        path.chmod(mode=OWNER_ONLY_FILE)


def restrict_dir(path: Path) -> None:
    """
    Make a directory owner-enterable only.

    Separate from ``restrict`` because the mode differs and the reason differs.
    0600 on a directory clears the execute bit, which makes it untraversable by
    its own owner; and a directory is restricted to cover files some other
    program wrote inside it, not to protect the directory itself.
    :param path: The directory to restrict
    """

    with contextlib.suppress(OSError):
        path.chmod(mode=OWNER_ONLY_DIR)


def _checked(path: Path, boundary: Path | None) -> list[Path]:
    """
    Every path whose owner and mode decide what a plugin import runs.

    The file, as written and as resolved. Each directory from the file up to
    ``boundary``, inclusive: whoever can write any one of them can rename the
    checked file or directory away and put their own in its place between the
    check and the import. The directory the file resolves to, when it is a
    symlink. And the ``__pycache__`` beside the file, with its entries for this
    module, because importlib runs a matching .pyc in place of the source.
    :param path: The plugin file
    :param boundary: The trusted root the plugin sits under, or None
    :return: The paths, each once, nearest first
    :rtype: list[Path]
    """

    resolved: Path = path.resolve()
    candidates: list[Path] = [path, resolved]

    for directory in (path.parent, *path.parent.parents):
        candidates.append(directory)

        if boundary is None or directory == boundary:
            break

    else:
        # The file is not under the boundary at all: keep only its own
        # directory, which is what was checked before there was a boundary.
        candidates = [path, resolved, path.parent]

    candidates.append(resolved.parent)

    # The target's own chain, when the boundary holds it -- unsafe_to_run()
    # refuses a target outside it before getting here. A symlink to
    # shared/slot/probe.py is only as safe as shared/, which someone else
    # could otherwise use to swap slot/ out.
    if boundary is not None:
        root: Path = boundary.resolve()

        for directory in resolved.parents:
            candidates.append(directory)

            if directory == root:
                break

    for folder in {path.parent, resolved.parent}:
        cache: Path = folder / "__pycache__"

        if cache.is_dir():
            candidates.append(cache)
            candidates.extend(sorted(cache.glob(f"{path.stem}.*")))

    return list(dict.fromkeys(candidates))


def unsafe_to_run(path: Path, boundary: Path | None = None) -> str | None:
    """
    Why a plugin file must not be executed, or None when it may be.

    The loaders run every broker and module under ``~/.stonksmith``. The
    directory modes above are what is meant to keep anyone else from putting
    code there, and they are best-effort -- so before running a file, check
    what the chmod was supposed to guarantee, the way OpenSSH's StrictModes
    checks ``authorized_keys``: refuse it if anything that decides what the
    import runs is writable by group or others, or owned by someone other than
    the user running StonkSmith. ``_checked()`` says what "anything" is.

    Group *readability* is not refused. A home directory on a shared machine is
    often group-readable by policy, and reading a plugin is not changing it.
    :param path: The plugin file about to be executed
    :param boundary: The trusted root it sits under, ``~/.stonksmith`` for the
        loaders; every directory up to and including it is checked
    :return: The reason to refuse it, or None
    :rtype: str | None
    """

    getuid = getattr(os, "getuid", None)

    # Windows has no owner uid or mode bits to check, and its ACLs are not
    # something a mode test can read. The check is a POSIX hardening.
    if getuid is None:
        return None

    uid: int = getuid()

    # A target outside the trusted root has no chain that ends anywhere
    # trusted, so there is nothing to check it up to. Refused, not checked.
    if boundary is not None and not path.resolve().is_relative_to(boundary.resolve()):
        return f"{path} points outside {boundary}, to {path.resolve()}"

    for candidate in _checked(path=path, boundary=boundary):
        try:
            info = candidate.stat()

        except OSError as e:
            return f"{candidate} could not be checked ({e.strerror})"

        if info.st_uid != uid:
            return f"{candidate} is owned by uid {info.st_uid}, not by you"

        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return (
                f"{candidate} is writable by other users "
                f"(mode {stat.S_IMODE(info.st_mode):o}); chmod go-w it to load it"
            )

    return None
