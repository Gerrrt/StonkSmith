# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""
Encrypted backups of every workspace, and the drill that proves one restores.

**Public-key encryption, so the machine that makes a backup cannot read one.**
Each archive is encrypted with age (through pyrage) to the X25519 recipients in
``[BACKUP] recipients``. A recipient is a public key: it is safe in the config,
in a public repository, and on the machine the nightly agent runs on. The
matching identity -- the private half -- is needed only to restore, and the
point of the design is that it lives somewhere else: a password manager, a
printout, a hardware token.

That is why this is not a Keychain-backed symmetric key, which was the obvious
alternative. A key kept in the same login keychain as the machine it backs up
is lost with that machine, which is the one day a backup is for. It also hands
every old archive to anybody who gets the login session -- and that session is
already the one place every database is readable in the clear, so the backup
would add nothing to protect and a copy of the key to lose.

**The archive is ordinary age.** ``age -d -i key.txt stonksmith-....tar.age |
tar -xz`` restores one without StonkSmith installed at all, which matters for
a backup in a way it does not for anything else here: the tool may be the thing
that is gone.

**No plaintext is written outside a workspace.** Each database is copied with
SQLite's online backup API into memory -- a consistent snapshot even mid-write,
which a file copy is not -- rebuilt there with VACUUM so the archive does not
carry the freed pages SECURITY.md describes, and serialised. The tarball is
built, encrypted, decrypted and checked in memory. The drill never touches the
disk; a restore writes only into a new workspace directory.

**A restore never overwrites.** Every workspace comes back as a new one named
``<workspace>-restored-<stamp>``, and the config beside the live one with the
same suffix. Switching to it is ``workspace <name>``; replacing the live data
is a deliberate move by hand, not a side effect of a typo.

**An archive is untrusted input.** age authenticates the ciphertext but not its
author: anybody with the public key -- which is meant to be public -- can make an
archive that decrypts. So every member name is checked against a closed set of
shapes before anything is read, nothing is extracted by tarfile, every byte is
checked against the manifest's SHA-256, and each database is opened in
SQLite's defensive mode with the schema untrusted.
"""

import configparser
import contextlib
import datetime as dt
import getpass
import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import sys
import tarfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

import pyrage
from pyrage import passphrase, x25519

from stonksmith.etc.permissions import OWNER_ONLY_DIR, OWNER_ONLY_FILE, restrict_dir

#: The archive format this writes and the only one it reads. A number rather
#: than the package version, because the two change for different reasons.
FORMAT = 1

#: What an archive is called, and the only files retention will ever delete.
#: The stamp is UTC and sorts as text, so the newest is the last by name --
#: which matters because a copy or a sync rewrites mtimes.
ARCHIVE = re.compile(r"^stonksmith-(?P<stamp>\d{8}T\d{6}Z)\.tar\.age$")
STAMP_FORMAT = "%Y%m%dT%H%M%SZ"

MANIFEST = "manifest.json"
CONFIG_MEMBER = "stonksmith.conf"

#: A workspace or database name an archive may carry. Starts with a letter or
#: digit, so "." and ".." and hidden names are out by construction rather than
#: by a list of exceptions.
SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

#: Bounds on an archive, which is untrusted input. Generous for a portfolio --
#: a decade of nightly snapshots is a few tens of megabytes -- and small enough
#: that a crafted tarball cannot exhaust memory before it is refused.
MAX_MEMBERS = 4096
MAX_TOTAL_BYTES = 2 * 1024**3

#: More than any identity file holds; a read stops here.
MAX_IDENTITY_BYTES = 1024**2

#: The first line of a passphrase-encrypted age file, which is how an identity
#: kept under ``age -p`` is told apart from a plain one.
AGE_HEADER = b"age-encryption.org/v1"


class BackupError(Exception):
    """An archive that cannot be trusted, or an operation that cannot proceed."""


@dataclass
class Report:
    """What a command printed, and whether it should exit non-zero."""

    lines: list[str] = field(default_factory=list)
    failed: bool = False

    def say(self, text: str) -> None:
        """
        Add a line.
        :param text: The line
        """

        self.lines.append(text)

    def fail(self, text: str) -> None:
        """
        Add a line and mark the command failed.
        :param text: The line
        """

        self.lines.append(text)
        self.failed = True


def printable(text: object, limit: int = 200) -> str:
    """
    Text from an archive made safe to print: no control characters, bounded.

    A table name, an integrity-check message or a manifest note can all carry
    an escape sequence, and each would otherwise go straight to a terminal.
    :param text: Anything that came out of an archive
    :param limit: The most characters to keep
    :return: The printable part
    :rtype: str
    """

    return "".join(c for c in str(text) if c.isprintable())[:limit]


def archive_name(at: dt.datetime) -> str:
    """
    The file name an archive made at a moment gets.
    :param at: When, in UTC
    :return: ``stonksmith-<stamp>.tar.age``
    :rtype: str
    """

    return f"stonksmith-{at.strftime(STAMP_FORMAT)}.tar.age"


def stamp_of(name: str) -> dt.datetime | None:
    """
    When an archive was made, read off its name.
    :param name: A file name
    :return: The UTC moment, or None when the name is not an archive's
    :rtype: dt.datetime | None
    """

    match: re.Match[str] | None = ARCHIVE.match(name)

    if match is None:
        return None

    with contextlib.suppress(ValueError):
        return dt.datetime.strptime(match["stamp"], STAMP_FORMAT).replace(tzinfo=dt.UTC)

    return None


def archives(directory: Path) -> list[Path]:
    """
    Every archive in a directory, oldest first.
    :param directory: Where backups go
    :return: The archives, sorted by the stamp in their names
    :rtype: list[Path]
    """

    if not directory.is_dir():
        return []

    return sorted(
        (path for path in directory.iterdir() if stamp_of(path.name) is not None),
        key=lambda path: path.name,
    )


def member_ok(name: str) -> bool:
    """
    Whether an archive member name is one of the three shapes this writes.

    A closed set rather than a sanitiser: anything else is refused, not
    repaired, because repairing a hostile name is how traversal gets in.
    :param name: The member's name
    :return: True for the manifest, the config, or a workspace database
    :rtype: bool
    """

    if name in {MANIFEST, CONFIG_MEMBER}:
        return True

    parts: list[str] = name.split("/")

    return (
        len(parts) == 3
        and parts[0] == "workspaces"
        and all(SEGMENT.match(part) for part in parts[1:])
        and parts[2].endswith(".db")
    )


def snapshot(database: Path) -> bytes:
    """
    A consistent, compacted copy of one database, in memory.

    Opened read-only through a URI, so a backup changes nothing about the file
    it reads -- no migration, no chmod, no journal. The online backup API copies
    a consistent state even with a writer mid-transaction, which a file copy
    does not. The copy is then rebuilt with VACUUM before it is serialised, so
    the archive carries none of the freed pages the live file may still hold.
    :param database: The database file
    :return: The database image
    :rtype: bytes
    """

    source_uri: str = f"{database.resolve().as_uri()}?mode=ro"

    with (
        contextlib.closing(sqlite3.connect(source_uri, uri=True)) as source,
        contextlib.closing(sqlite3.connect(":memory:")) as copy,
    ):
        source.backup(copy)
        copy.execute("VACUUM")
        return copy.serialize()


def collect(workspaces: Path, config: Path) -> tuple[dict[str, bytes], list[str]]:
    """
    Everything a backup carries: every workspace's databases, and the config.

    Every workspace rather than the current one, because a backup that holds
    whichever workspace happened to be selected is not a backup of the tool.
    A database that will not read is named and left out, not allowed to cost
    the rest.
    :param workspaces: The workspaces directory
    :param config: The config file
    :return: (archive member name to bytes, what was left out and why)
    :rtype: tuple[dict[str, bytes], list[str]]
    """

    members: dict[str, bytes] = {}
    skipped: list[str] = []

    if config.is_file():
        members[CONFIG_MEMBER] = config.read_bytes()

    roots: list[Path] = sorted(workspaces.iterdir()) if workspaces.is_dir() else []

    for workspace in (root for root in roots if root.is_dir()):
        for database in sorted(workspace.glob("*.db")):
            name: str = f"workspaces/{workspace.name}/{database.name}"

            if not member_ok(name):
                # Refused here as it would be on the way back in: an archive
                # this tool could not restore is worse than one that says so.
                skipped.append(f"{name}: not a name a restore would accept")
                continue

            try:
                members[name] = snapshot(database=database)

            except sqlite3.Error as e:
                skipped.append(f"{name}: {type(e).__name__}: {e}")

    return members, skipped


def pack(members: dict[str, bytes], created: dt.datetime, skipped: list[str]) -> bytes:
    """
    A gzipped tarball of the members, with a manifest that vouches for each.
    :param members: Member name to bytes
    :param created: When the backup was made
    :param skipped: What was left out, recorded so a restore can say so
    :return: The tarball
    :rtype: bytes
    """

    manifest: dict[str, object] = {
        "format": FORMAT,
        "created": created.strftime(STAMP_FORMAT),
        "files": {
            name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            for name, data in sorted(members.items())
        },
        "skipped": skipped,
    }

    buffer = io.BytesIO()

    # mtime=0 on the gzip header and a fixed member mtime: the archive's only
    # date is the one in its name and manifest, and an identical backup packs
    # to identical bytes.
    with (
        gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as zipped,
        tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        entries: dict[str, bytes] = {
            MANIFEST: json.dumps(manifest, indent=2, sort_keys=True).encode(),
            **members,
        }

        for name, data in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = OWNER_ONLY_FILE
            info.mtime = int(created.timestamp())
            tar.addfile(tarinfo=info, fileobj=io.BytesIO(data))

    return buffer.getvalue()


def _read_members(blob: bytes) -> dict[str, bytes]:
    """
    Read a tarball's members into memory, refusing anything unexpected.

    Never tarfile's extract: names are checked against :func:`member_ok`, only
    regular files are read, and the count and total size are bounded before a
    byte of content is.
    :param blob: The tarball
    :return: Member name to bytes
    :rtype: dict[str, bytes]
    :raises BackupError: On anything a backup of ours would not contain
    """

    found: dict[str, bytes] = {}
    total: int = 0

    try:
        # Decompressed with a bound first, then parsed. tarfile reads a PAX
        # header's body before it yields the member, so a per-member check
        # alone would let compressed metadata expand without limit.
        with gzip.GzipFile(fileobj=io.BytesIO(blob), mode="rb") as zipped:
            plain: bytes = zipped.read(MAX_TOTAL_BYTES + 1)

    except (OSError, EOFError) as e:
        raise BackupError(f"archive is not a readable tarball: {e}") from e

    if len(plain) > MAX_TOTAL_BYTES:
        raise BackupError("archive is larger than any backup this makes")

    try:
        with tarfile.open(fileobj=io.BytesIO(plain), mode="r:") as tar:
            for count, member in enumerate(tar, start=1):
                total += member.size

                if count > MAX_MEMBERS or total > MAX_TOTAL_BYTES:
                    raise BackupError("archive is larger than any backup this makes")

                if not member.isreg() or not member_ok(member.name):
                    raise BackupError(
                        f"archive holds an unexpected entry: {member.name!r}"
                    )

                if member.name in found:
                    raise BackupError(f"archive holds {member.name!r} twice")

                handle = tar.extractfile(member)

                if handle is None:
                    raise BackupError(f"archive entry {member.name!r} has no content")

                found[member.name] = handle.read()

    except (tarfile.TarError, OSError, EOFError) as e:
        raise BackupError(f"archive is not a readable tarball: {e}") from e

    return found


def unpack(blob: bytes) -> tuple[dict[str, bytes], dict[str, object]]:
    """
    Read and verify a decrypted archive.

    The manifest has to name exactly the members present, and each has to hash
    to what the manifest says. A member missing, extra or altered is a refusal,
    not a partial restore.
    :param blob: The decrypted tarball
    :return: (member name to bytes without the manifest, the manifest)
    :rtype: tuple[dict[str, bytes], dict[str, object]]
    :raises BackupError: On a manifest that does not vouch for the contents
    """

    members: dict[str, bytes] = _read_members(blob=blob)
    raw: bytes | None = members.pop(MANIFEST, None)

    if raw is None:
        raise BackupError("archive has no manifest")

    try:
        manifest: object = json.loads(raw)

    # Not only ValueError: nesting too deep for json's stack raises
    # RecursionError, and an archive is anyone's to write -- an age recipient
    # is a public key -- so this has to refuse it like any other bad manifest.
    except (ValueError, RecursionError) as e:
        raise BackupError(f"manifest is not JSON: {e}") from e

    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError(f"manifest is not format {FORMAT}")

    files: object = manifest.get("files")

    if not isinstance(files, dict) or set(files) != set(members):
        raise BackupError("manifest and archive disagree about what it holds")

    for name, data in members.items():
        entry: object = files[name]
        digest: str = hashlib.sha256(data).hexdigest()

        if not isinstance(entry, dict) or entry.get("sha256") != digest:
            raise BackupError(f"{name} does not match its manifest checksum")

    return members, manifest


def seal(blob: bytes, recipients: Iterable[str]) -> bytes:
    """
    Encrypt to every recipient; any one identity can then decrypt.
    :param blob: The plaintext
    :param recipients: age X25519 public keys, ``age1...``
    :return: The age ciphertext
    :rtype: bytes
    :raises BackupError: When there is no recipient, or one will not parse
    """

    keys: list[x25519.Recipient] = []

    for text in recipients:
        try:
            keys.append(x25519.Recipient.from_str(text))

        except pyrage.RecipientError as e:
            raise BackupError(f"recipient {text[:12]}... is not an age key: {e}") from e

    if not keys:
        raise BackupError("no recipients to encrypt to")

    return pyrage.encrypt(blob, keys)


def unseal(blob: bytes, identities: list[x25519.Identity]) -> bytes:
    """
    Decrypt an archive.
    :param blob: The age ciphertext
    :param identities: The private keys to try
    :return: The plaintext tarball
    :rtype: bytes
    :raises BackupError: When no identity opens it
    """

    try:
        return pyrage.decrypt(blob, identities)

    except pyrage.DecryptError as e:
        raise BackupError(
            f"cannot decrypt ({e}); is this the identity for a recipient it was "
            "made for?"
        ) from e


def load_identities(
    source: str,
    ask: Callable[[str], str] = getpass.getpass,
    stdin: BinaryIO | None = None,
) -> tuple[list[x25519.Identity], list[str]]:
    """
    Read age identities from a file, or from standard input for ``-``.

    ``-`` is for a password manager's CLI -- ``op read ... | stonksmithdb backup
    drill -`` -- so the key never has to sit in a file at all. A file encrypted
    with ``age -p`` is recognised by its header and asked a passphrase for.
    :param source: A path, or ``-``
    :param ask: How to ask for a passphrase
    :param stdin: Where ``-`` reads from; the process's stdin by default
    :return: (the identities, warnings worth printing)
    :rtype: tuple[list[x25519.Identity], list[str]]
    :raises BackupError: When nothing usable is found
    """

    warnings: list[str] = []

    if source == "-":
        raw: bytes = (stdin if stdin is not None else sys.stdin.buffer).read(
            MAX_IDENTITY_BYTES
        )

    else:
        path: Path = Path(source).expanduser()

        try:
            with path.open("rb") as handle:
                raw = handle.read(MAX_IDENTITY_BYTES)

            mode: int = stat.S_IMODE(path.stat().st_mode)

        except OSError as e:
            raise BackupError(f"cannot read identity file: {e}") from e

        if mode & 0o077:
            # Warned rather than refused, unlike ssh: a key on a read-only
            # USB stick may report modes this process cannot change.
            warnings.append(
                f"identity file is mode {mode:o}; anybody who can read it can "
                "read every backup"
            )

    if raw.startswith(AGE_HEADER):
        try:
            raw = passphrase.decrypt(raw, ask("Passphrase for the identity: "))

        except pyrage.DecryptError as e:
            raise BackupError("wrong passphrase for the identity file") from e

    identities: list[x25519.Identity] = []

    for line in raw.decode(errors="replace").splitlines():
        text: str = line.strip()

        if not text.startswith("AGE-SECRET-KEY-"):
            continue

        try:
            identities.append(x25519.Identity.from_str(text))

        except pyrage.IdentityError as e:
            raise BackupError(f"identity line will not parse: {e}") from e

    if not identities:
        raise BackupError("no AGE-SECRET-KEY line in the identity")

    return identities, warnings


def write_new(path: Path, data: bytes) -> None:
    """
    Write a file owner-only, and never over one that exists.

    Through a partial file hard-linked into place, so a run killed mid-write
    leaves a ``.partial`` and not a truncated archive with a valid name. A link
    is the publication step because, unlike a rename, it refuses a destination
    that exists at that moment: an ``exists()`` check beforehand only narrows
    the race, and the file it can lose is a private key.

    On a filesystem without hard links (exFAT, some network mounts) the bytes
    are written straight to the destination, opened with ``O_EXCL``. That gives
    up atomicity, never the refusal to overwrite.
    :param path: Where
    :param data: What
    :raises BackupError: When the file already exists
    """

    if path.exists():
        raise BackupError(f"{path} already exists; not overwriting it")

    partial: Path = path.with_name(f".{path.name}.partial")
    descriptor: int = os.open(
        partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, OWNER_ONLY_FILE
    )

    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

        try:
            os.link(partial, path)

        except FileExistsError as e:
            raise BackupError(f"{path} already exists; not overwriting it") from e

        except OSError:
            _write_exclusive(path=path, data=data)

    finally:
        partial.unlink(missing_ok=True)


def _write_exclusive(path: Path, data: bytes) -> None:
    """
    Write a file that must not already exist, without a link.
    :param path: Where
    :param data: What
    :raises BackupError: When the file already exists
    """

    try:
        descriptor: int = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, OWNER_ONLY_FILE
        )

    except FileExistsError as e:
        raise BackupError(f"{path} already exists; not overwriting it") from e

    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def retained(
    stamps: Iterable[dt.datetime], daily: int, weekly: int, monthly: int
) -> set[dt.datetime]:
    """
    Which backups a daily/weekly/monthly policy keeps.

    Each rule keeps the newest backup in each of its last N periods that has
    one, and a backup any rule keeps is kept. The newest backup is always kept,
    whatever the numbers say, and all three at 0 keeps everything -- a policy
    that could delete the only backup is a typo waiting to happen.
    :param stamps: When each backup was made
    :param daily: Days to keep one from
    :param weekly: ISO weeks to keep one from
    :param monthly: Months to keep one from
    :return: The stamps to keep
    :rtype: set[dt.datetime]
    """

    ordered: list[dt.datetime] = sorted(set(stamps), reverse=True)

    if not ordered or not (daily or weekly or monthly):
        return set(ordered)

    keep: set[dt.datetime] = {ordered[0]}
    rules: tuple[tuple[int, Callable[[dt.datetime], object]], ...] = (
        (daily, lambda at: at.date()),
        (weekly, lambda at: at.isocalendar()[:2]),
        (monthly, lambda at: (at.year, at.month)),
    )

    for count, period in rules:
        seen: set[object] = set()

        for at in ordered:
            if len(seen) >= count:
                break

            if period(at) not in seen:
                seen.add(period(at))
                keep.add(at)

    return keep


def prune(directory: Path, daily: int, weekly: int, monthly: int) -> Report:
    """
    Delete the archives the policy does not keep, and nothing else.

    Only names :data:`ARCHIVE` matches are considered, so pointing
    ``[BACKUP] directory`` at a folder with other things in it is safe.
    :param directory: Where backups go
    :param daily: See :func:`retained`
    :param weekly: See :func:`retained`
    :param monthly: See :func:`retained`
    :return: What was removed
    :rtype: Report
    """

    report = Report()
    found: dict[dt.datetime, Path] = {}

    for path in archives(directory=directory):
        at: dt.datetime | None = stamp_of(path.name)

        if at is not None:
            found[at] = path

    keep: set[dt.datetime] = retained(
        stamps=found, daily=daily, weekly=weekly, monthly=monthly
    )

    for at in sorted(set(found) - keep):
        try:
            found[at].unlink()
            report.say(f"[*] Pruned {found[at].name}")

        except OSError as e:
            report.fail(f"[-] Could not prune {found[at].name}: {e}")

    return report


def make(
    workspaces: Path,
    config: Path,
    directory: Path,
    recipients: Iterable[str],
    now: dt.datetime,
) -> tuple[Path, list[str]]:
    """
    Make one encrypted archive.
    :param workspaces: The workspaces directory
    :param config: The config file
    :param directory: Where the archive goes
    :param recipients: Who can open it
    :param now: The moment it is stamped with, UTC
    :return: (the archive written, what was left out)
    :rtype: tuple[Path, list[str]]
    :raises BackupError: When there is nothing to back up, or it cannot be written
    """

    members, skipped = collect(workspaces=workspaces, config=config)

    if not any(name.startswith("workspaces/") for name in members):
        raise BackupError(f"no databases under {workspaces} to back up")

    sealed: bytes = seal(
        blob=pack(members=members, created=now, skipped=skipped),
        recipients=recipients,
    )

    if not directory.exists():
        directory.mkdir(mode=OWNER_ONLY_DIR, parents=True)
        restrict_dir(path=directory)

    target: Path = directory / archive_name(at=now)
    write_new(path=target, data=sealed)

    return target, skipped


def _rows(connection: sqlite3.Connection) -> tuple[int, int]:
    """
    How many tables and rows a database holds.
    :param connection: An open database
    :return: (tables, rows)
    :rtype: tuple[int, int]
    """

    names: list[str] = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
    ]
    rows: int = 0

    for name in names:
        quoted: str = '"' + name.replace('"', '""') + '"'
        # The name came out of sqlite_master and is quoted as an identifier
        # above; there is no value here to bind.
        rows += connection.execute(f"SELECT count(*) FROM {quoted}").fetchone()[0]  # noqa: S608

    return len(names), rows


def _open_image(image: bytes) -> sqlite3.Connection:
    """
    Open a database image in memory, treating it as hostile.

    Defensive mode refuses the writes that can corrupt a database on purpose,
    and an untrusted schema runs no function a view or trigger names.
    :param image: The serialised database
    :return: An open connection; the caller closes it
    :rtype: sqlite3.Connection
    """

    connection: sqlite3.Connection = sqlite3.connect(":memory:")

    try:
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
        connection.deserialize(image)

    except sqlite3.Error:
        connection.close()
        raise

    return connection


def _live_rows(database: Path) -> int | None:
    """
    How many rows the live copy of a database holds, read without changing it.
    :param database: The live file
    :return: The row count, or None when there is no readable live file
    :rtype: int | None
    """

    if not database.is_file():
        return None

    try:
        with contextlib.closing(
            sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
        ) as live:
            return _rows(connection=live)[1]

    except sqlite3.Error:
        return None


def check(members: dict[str, bytes], workspaces: Path) -> Report:
    """
    Open every database in an archive and prove it is whole.

    Counts only: a drill's output goes to a terminal and maybe a log, and
    neither should carry what is in the portfolio.
    :param members: Verified archive members
    :param workspaces: The live workspaces, to compare row counts against
    :return: One line per member
    :rtype: Report
    """

    report = Report()

    for name, data in sorted(members.items()):
        if name == CONFIG_MEMBER:
            parser = configparser.ConfigParser(interpolation=None)

            try:
                parser.read_string(data.decode())
                report.say(f"[+] {name}: parses, {len(parser.sections())} sections")

            except (configparser.Error, UnicodeDecodeError) as e:
                report.fail(f"[-] {name}: does not parse: {type(e).__name__}")

            continue

        try:
            with contextlib.closing(_open_image(image=data)) as copy:
                verdict: str = copy.execute("PRAGMA integrity_check").fetchone()[0]
                tables, rows = _rows(connection=copy)

        except sqlite3.Error as e:
            report.fail(
                f"[-] {name}: will not open: {type(e).__name__}: {printable(e)}"
            )
            continue

        if verdict != "ok":
            report.fail(f"[-] {name}: integrity check says {printable(verdict)}")
            continue

        _, workspace, filename = name.split("/")
        live: int | None = _live_rows(database=workspaces / workspace / filename)
        beside: str = "no live copy" if live is None else f"live has {live:,}"
        report.say(f"[+] {name}: intact, {tables} tables, {rows:,} rows ({beside})")

    return report


def restore(
    members: dict[str, bytes], stamp: str, workspaces: Path, config: Path
) -> list[Path]:
    """
    Write an archive back as new workspaces, and the config beside the live one.

    Nothing existing is overwritten: a destination that exists is refused
    before anything is written.
    :param members: Verified archive members
    :param stamp: The archive's stamp, which names everything restored
    :param workspaces: The workspaces directory
    :param config: The live config file, which is not touched
    :return: What was written
    :rtype: list[Path]
    :raises BackupError: When a destination already exists
    """

    targets: dict[Path, bytes] = {}

    for name, data in members.items():
        if name == CONFIG_MEMBER:
            targets[config.with_name(f"{config.name}.restored-{stamp}")] = data
            continue

        _, workspace, filename = name.split("/")
        targets[workspaces / f"{workspace}-restored-{stamp}" / filename] = data

    clashes: list[str] = sorted(
        str(path.parent if path.suffix == ".db" else path)
        for path in targets
        if path.exists() or (path.suffix == ".db" and path.parent.exists())
    )

    if clashes:
        raise BackupError(f"already restored, not overwriting: {clashes[0]}")

    for path in sorted(targets):
        if not path.parent.exists():
            path.parent.mkdir(mode=OWNER_ONLY_DIR, parents=True)
            restrict_dir(path=path.parent)

        write_new(path=path, data=targets[path])

    return sorted(targets)


def keygen(path: Path, now: dt.datetime) -> str:
    """
    Write a new age identity, owner-only, and return its public key.

    The same layout ``age-keygen`` writes, so the file works with the age CLI.
    It is meant to be moved off this machine once the public key is in the
    config; ``write_new`` refuses to replace one that is already there.
    :param path: Where to write the identity
    :param now: When, for the comment line
    :return: The recipient to put in ``[BACKUP] recipients``
    :rtype: str
    """

    identity: x25519.Identity = x25519.Identity.generate()
    public: str = str(identity.to_public())
    body: str = (
        f"# created: {now.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
        f"# public key: {public}\n"
        f"{identity}\n"
    )
    write_new(path=path.expanduser(), data=body.encode())

    return public


# ---------------------------------------------------------------------------
# The commands, as `stonksmithdb backup` runs them. Each returns a Report and
# prints nothing, so the shell owns the terminal and the tests own the lines.


def run_make(
    recipients: tuple[str, ...],
    directory: Path,
    keep: tuple[int, int, int],
    workspaces: Path,
    config: Path,
    now: dt.datetime,
    may_prune: bool = True,
) -> Report:
    """
    Make tonight's archive, then prune -- but only after a whole backup.

    No recipients is not a failure: backups are opt-in, and a nightly step that
    failed for everybody who had not opted in would teach people to ignore it.
    It is said, every run, so the log shows the step ran and did nothing.

    A run that left a database out does not prune. Otherwise a broken database
    would turn every night into a partial archive that pushed a whole one out
    of the window.
    :param recipients: Who can open it
    :param directory: Where archives go
    :param keep: (daily, weekly, monthly) retention
    :param workspaces: The workspaces directory
    :param config: The config file
    :param now: The moment the archive is stamped with
    :param may_prune: False when [BACKUP] had a refused value. A mistyped
        recipient beside a valid spare still gets a backup, but pruning then
        could delete the last archives the intended key opens, and a refused
        keep_* would prune by a number nobody chose.
    :return: What happened
    :rtype: Report
    """

    report = Report()

    if not recipients:
        report.say(
            "[*] No [BACKUP] recipients set, so nothing was backed up. "
            "`stonksmithdb backup keygen <file>` makes a key."
        )
        return report

    try:
        target, skipped = make(
            workspaces=workspaces,
            config=config,
            directory=directory,
            recipients=recipients,
            now=now,
        )

    except (BackupError, OSError) as e:
        report.fail(f"[-] Backup failed: {e}")
        return report

    for problem in skipped:
        report.fail(f"[-] Left out of the backup: {problem}")

    report.say(
        f"[+] Wrote {target} ({target.stat().st_size:,} bytes, "
        f"{len(recipients)} recipient(s))"
    )

    if report.failed:
        report.say("[*] Not pruning: this backup is incomplete.")
        return report

    if not may_prune:
        report.fail("[-] Not pruning: [BACKUP] has a refused setting; fix it first.")
        return report

    pruned: Report = prune(
        directory=directory, daily=keep[0], weekly=keep[1], monthly=keep[2]
    )
    report.lines.extend(pruned.lines)
    report.failed = report.failed or pruned.failed

    return report


def run_list(directory: Path, now: dt.datetime) -> Report:
    """
    Every archive, newest last, with its age and size.
    :param directory: Where archives go
    :param now: For the age of each
    :return: The listing
    :rtype: Report
    """

    report = Report()
    found: list[Path] = archives(directory=directory)

    if not found:
        report.say(f"[*] No backups in {directory}.")
        return report

    for path in found:
        at: dt.datetime | None = stamp_of(path.name)
        days: int = (now - at).days if at is not None else 0
        report.say(f"    {path.name}  {path.stat().st_size:>12,} bytes  {days}d old")

    report.say(f"[*] {len(found)} backup(s) in {directory}.")
    return report


def pick(argument: str, directory: Path) -> Path:
    """
    The archive a command names, or the newest one.
    :param argument: A path, a file name in the backup directory, or ""
    :param directory: Where archives go
    :return: The archive
    :rtype: Path
    :raises BackupError: When there is none
    """

    if not argument:
        found: list[Path] = archives(directory=directory)

        if not found:
            raise BackupError(f"no backups in {directory}")

        return found[-1]

    named: Path = Path(argument).expanduser()
    candidate: Path = named if named.exists() else directory / argument

    if not candidate.is_file():
        raise BackupError(f"no such backup: {argument}")

    return candidate


def _stamp(manifest: dict[str, object]) -> str:
    """
    The manifest's creation stamp, checked, since it names restored files.
    :param manifest: A verified manifest
    :return: The stamp
    :rtype: str
    :raises BackupError: When it is not one this would have written
    """

    created: object = manifest.get("created")

    if not isinstance(created, str) or not re.fullmatch(r"\d{8}T\d{6}Z", created):
        raise BackupError("manifest has no usable creation stamp")

    return created


def run_open(
    identity: str,
    archive: str,
    directory: Path,
    workspaces: Path,
    config: Path,
    write: bool,
    ask: Callable[[str], str] = getpass.getpass,
) -> Report:
    """
    The drill, and with ``write`` the restore that follows it.

    The drill is everything a restore does short of writing: find the archive,
    read the key, decrypt, verify every checksum, open every database and run
    its integrity check. A drill that passes is a restore that will work with
    that key -- which is the thing nobody knows about a backup until the day
    they need it.
    :param identity: Where the identity is, or ``-`` for stdin
    :param archive: Which archive, or "" for the newest
    :param directory: Where archives go
    :param workspaces: The workspaces directory
    :param config: The live config file
    :param write: Restore after checking, rather than only checking
    :param ask: How to ask for a passphrase
    :return: What happened
    :rtype: Report
    """

    report = Report()

    try:
        path: Path = pick(argument=archive, directory=directory)
        identities, warnings = load_identities(source=identity, ask=ask)

        for warning in warnings:
            report.say(f"[!] {warning}")

        if path.stat().st_size > MAX_TOTAL_BYTES:
            # Before reading: a planted file under the newest name should cost
            # a stat, not the machine's memory.
            raise BackupError(f"{path.name} is larger than any backup this makes")

        members, manifest = unpack(
            blob=unseal(blob=path.read_bytes(), identities=identities)
        )
        stamp: str = _stamp(manifest=manifest)

    except (BackupError, OSError) as e:
        report.fail(f"[-] {e}")
        return report

    report.say(f"[*] {path.name}: decrypted, {len(members)} files match the manifest")

    skipped: object = manifest.get("skipped")

    for problem in skipped if isinstance(skipped, list) else []:
        # The manifest is the archive author's text.
        report.say(f"[!] Left out when it was made: {printable(problem)}")

    checked: Report = check(members=members, workspaces=workspaces)
    report.lines.extend(checked.lines)

    if checked.failed:
        report.fail("[-] Drill failed: this archive would not restore whole.")
        return report

    if not write:
        report.say("[+] Drill passed: this key restores this archive.")
        return report

    try:
        written: list[Path] = restore(
            members=members, stamp=stamp, workspaces=workspaces, config=config
        )

    except (BackupError, OSError) as e:
        report.fail(f"[-] Restore failed: {e}")
        return report

    for done in sorted({p.parent if p.suffix == ".db" else p for p in written}):
        report.say(f"[+] Restored {done}")

    report.say(
        f"[*] Nothing live was changed. `workspace <name>-restored-{stamp}` "
        "switches to a restored workspace."
    )

    return report


def run_keygen(path: str, now: dt.datetime) -> Report:
    """
    Make a key pair, and say what to do with each half.
    :param path: Where to write the identity
    :param now: When
    :return: What happened
    :rtype: Report
    """

    report = Report()

    if not path:
        report.fail("[-] Usage: backup keygen <file for the private key>")
        return report

    try:
        public: str = keygen(path=Path(path), now=now)

    except (BackupError, OSError) as e:
        report.fail(f"[-] {e}")
        return report

    report.say(f"[+] Wrote the private key to {Path(path).expanduser()} (0600).")
    report.say("[*] Add the public key to ~/.stonksmith/stonksmith.conf:")
    report.say("")
    report.say("    [BACKUP]")
    report.say("    recipients =")
    report.say(f"        {public}")
    report.say("")
    report.say(
        "[!] Then move the private key off this machine -- a password manager "
        "or a printout -- and run `backup drill <it>` once to prove it opens "
        "a backup. A key kept beside the data is lost with it."
    )

    return report
