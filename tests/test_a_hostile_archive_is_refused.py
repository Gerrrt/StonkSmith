# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""An archive that decrypts is still not trusted.

age authenticates a ciphertext, not its author. The recipient in ``[BACKUP]
recipients`` is a public key -- that is the design, so it can sit in a config
file and on a machine that is not trusted with the private half -- and anybody
holding it can make an archive that decrypts cleanly with the operator's own
identity. Somebody with write access to a synced backup folder can put one
there, and `backup restore` with no argument picks the newest.

Python's tarfile is the classic way that goes wrong: ``extractall`` on a member
named ``../../.zshrc``, or a symlink followed by a file written through it, puts
bytes wherever the author chose. CVE-2007-4559 is that bug, and it was open for
fifteen years.

So none of this archive is extracted by tarfile. Each name is checked against
three shapes -- the manifest, the config, ``workspaces/<name>/<name>.db`` --
before a byte is read, only regular files are read at all, the manifest has to
vouch for exactly what is present by SHA-256, and a restore writes only into a
new directory under the workspaces. This file builds the archives an attacker
would, encrypts them to the operator's key, and asserts each is refused with
nothing written anywhere.
"""

import datetime as dt
import gzip
import hashlib
import io
import json
import sqlite3
import tarfile
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pyrage
from pyrage import x25519

from stonksmith.etc import backup

NOW = dt.datetime(2026, 12, 5, 20, 0, 0, tzinfo=dt.UTC)


def database() -> bytes:
    """A small, valid database image."""

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE t (x)")
        db.execute("INSERT INTO t VALUES (1)")
        db.commit()
        return db.serialize()


def tarball(entries: list[tarfile.TarInfo | tuple[str, bytes]]) -> bytes:
    """A gzipped tarball built member by member, however hostile."""

    buffer = io.BytesIO()

    with (
        gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as zipped,
        tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        for entry in entries:
            if isinstance(entry, tarfile.TarInfo):
                tar.addfile(tarinfo=entry)
                continue

            name, data = entry
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(tarinfo=info, fileobj=io.BytesIO(data))

    return buffer.getvalue()


def manifest(files: dict[str, bytes], **override: object) -> tuple[str, bytes]:
    """A manifest that vouches for the given files, unless overridden."""

    body: dict[str, object] = {
        "format": backup.FORMAT,
        "created": "20261205T200000Z",
        "files": {
            name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            for name, data in files.items()
        },
        "skipped": [],
    }
    body.update(override)

    return backup.MANIFEST, json.dumps(body).encode()


class HostileArchives(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.workspaces = self.home / "workspaces"
        self.workspaces.mkdir(parents=True)
        self.config = self.home / "stonksmith.conf"
        self.directory = self.home / "backups"
        self.directory.mkdir()

        self.identity = x25519.Identity.generate()
        self.key = self.root / "key.txt"
        self.key.write_text(f"{self.identity}\n")
        self.key.chmod(0o600)

    def plant(self, blob: bytes) -> None:
        """Encrypt a tarball to the operator's public key and leave it as newest."""

        sealed = pyrage.encrypt(blob, [self.identity.to_public()])
        (self.directory / backup.archive_name(at=NOW)).write_bytes(sealed)

    def assert_refused(self, blob: bytes, says: str) -> None:
        self.plant(blob)
        before = sorted(str(p) for p in self.root.rglob("*"))

        report = backup.run_open(
            identity=str(self.key),
            archive="",
            directory=self.directory,
            workspaces=self.workspaces,
            config=self.config,
            write=True,
        )

        self.assertTrue(report.failed, report.lines)
        self.assertIn(says, "\n".join(report.lines))
        self.assertEqual(sorted(str(p) for p in self.root.rglob("*")), before)

    def test_a_parent_directory_name(self) -> None:
        data = database()

        for name in (
            "workspaces/../../escaped.db",
            "workspaces/default/../../../escaped.db",
            "../stonksmith.conf",
            "/etc/stonksmith.conf",
            "workspaces/.hidden/tsp.db",
            "workspaces/default/tsp.sh",
            "workspaces/default/sub/tsp.db",
        ):
            with self.subTest(name=name):
                files = {name: data}
                self.assert_refused(
                    tarball([manifest(files), *files.items()]), "unexpected entry"
                )

    def test_a_symlink_or_a_directory(self) -> None:
        link = tarfile.TarInfo(name="workspaces/default/tsp.db")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        folder = tarfile.TarInfo(name="workspaces/default/tsp.db")
        folder.type = tarfile.DIRTYPE
        hard = tarfile.TarInfo(name="workspaces/default/tsp.db")
        hard.type = tarfile.LNKTYPE
        hard.linkname = "stonksmith.conf"

        for entry in (link, folder, hard):
            with self.subTest(type=entry.type):
                self.assert_refused(tarball([manifest({}), entry]), "unexpected entry")

    def test_a_member_the_manifest_does_not_name(self) -> None:
        files = {"workspaces/default/tsp.db": database()}

        self.assert_refused(
            tarball([manifest({}), *files.items()]), "disagree about what it holds"
        )

    def test_a_member_the_manifest_names_and_is_missing(self) -> None:
        files = {"workspaces/default/tsp.db": database()}

        self.assert_refused(tarball([manifest(files)]), "disagree about what it holds")

    def test_a_member_altered_after_the_manifest(self) -> None:
        files = {"workspaces/default/tsp.db": database()}
        tampered = {"workspaces/default/tsp.db": database() + b"\x00"}

        self.assert_refused(
            tarball([manifest(files), *tampered.items()]), "manifest checksum"
        )

    def test_a_name_twice(self) -> None:
        data = database()
        files = {"workspaces/default/tsp.db": data}

        self.assert_refused(
            tarball([manifest(files), *files.items(), *files.items()]), "twice"
        )

    def test_no_manifest_or_a_wrong_one(self) -> None:
        files = {"workspaces/default/tsp.db": database()}

        for blob, says in (
            (tarball(list(files.items())), "no manifest"),
            (tarball([(backup.MANIFEST, b"{not json"), *files.items()]), "not JSON"),
            (tarball([manifest(files, format=99), *files.items()]), "not format"),
            (
                tarball([manifest(files, created="../../x"), *files.items()]),
                "creation stamp",
            ),
            (b"not a tarball at all", "not a readable tarball"),
        ):
            with self.subTest(says=says):
                self.assert_refused(blob, says)

    def test_too_many_members(self) -> None:
        many = [(f"workspaces/w{i}/t.db", b"") for i in range(backup.MAX_MEMBERS + 1)]

        self.assert_refused(tarball(many), "larger than any backup")

    def test_a_pax_header_cannot_expand_past_the_bound(self) -> None:
        # tarfile reads a PAX header's body before yielding a member, so the
        # bound has to be on the decompressed stream, not on member sizes.
        info = tarfile.TarInfo(name=backup.MANIFEST)
        info.pax_headers = {"comment": "x" * 50_000}
        buffer = io.BytesIO()

        with (
            gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as zipped,
            tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as tar,
        ):
            tar.addfile(tarinfo=info, fileobj=io.BytesIO(b""))

        with patch.object(backup, "MAX_TOTAL_BYTES", 10_000):
            self.assert_refused(buffer.getvalue(), "larger than any backup")

    def test_an_oversized_file_is_refused_before_it_is_read(self) -> None:
        (self.directory / backup.archive_name(at=NOW)).write_bytes(b"\0" * 20_000)

        with (
            patch.object(backup, "MAX_TOTAL_BYTES", 10_000),
            patch.object(Path, "read_bytes", side_effect=AssertionError("read")),
        ):
            report = backup.run_open(
                identity=str(self.key),
                archive="",
                directory=self.directory,
                workspaces=self.workspaces,
                config=self.config,
                write=False,
            )

        self.assertTrue(report.failed)
        self.assertIn("larger than any backup", report.lines[-1])

    def test_a_sqlite_error_cannot_write_to_the_terminal(self) -> None:
        files = {"workspaces/default/tsp.db": database()}
        hostile = sqlite3.DatabaseError("\x1b]0;pwned\x07no such table")

        with patch.object(backup, "_open_image", side_effect=hostile):
            report = backup.check(members=files, workspaces=self.workspaces)

        self.assertTrue(report.failed)
        self.assertFalse(any("\x1b" in line or "\x07" in line for line in report.lines))
        self.assertEqual(backup.printable("a\x1b[2Jb" * 100, limit=5), "a[2Jb")

    def test_a_vouched_for_database_that_is_not_one(self) -> None:
        # Every checksum matches, so only opening it can tell.
        files = {"workspaces/default/tsp.db": b"SQLite format 3\x00" + b"\xff" * 4080}

        self.assert_refused(
            tarball([manifest(files), *files.items()]), "would not restore whole"
        )

    def test_a_manifest_cannot_write_to_the_terminal(self) -> None:
        files = {"workspaces/default/tsp.db": database()}
        self.plant(
            tarball(
                [
                    manifest(files, skipped=["\x1b]0;pwned\x07\x1b[2Jcleared"]),
                    *files.items(),
                ]
            )
        )

        report = backup.run_open(
            identity=str(self.key),
            archive="",
            directory=self.directory,
            workspaces=self.workspaces,
            config=self.config,
            write=False,
        )

        self.assertFalse(report.failed, report.lines)
        self.assertFalse(any("\x1b" in line or "\x07" in line for line in report.lines))
        self.assertIn("[!] Left out when it was made: ]0;pwned[2Jcleared", report.lines)


if __name__ == "__main__":
    unittest.main()
