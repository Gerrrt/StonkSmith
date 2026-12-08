# Copyright (c) 2026 Gerrrt
# Licensed under the MIT License

"""A backup opens with its key, opens with nothing else, and restores whole.

Every database StonkSmith keeps lived in one place, on one disk, with no copy.
The obvious fix -- copy the files somewhere -- has three ways to be wrong that
all pass a test which only checks that a file appeared: a copy taken mid-write
is torn, a copy in a synced folder is the whole portfolio in the clear, and a
backup nobody has ever restored is a hope rather than a backup. The usual way to
find out about the third is on the day it is needed.

So this pins the round trip rather than the write. An archive is made from a
real workspace, is unreadable without the identity and readable with it, passes
the drill, and restores into a new workspace whose databases hold what the live
ones did -- while the live files are left byte for byte as they were. A second
backup made the same second is refused rather than written over the first, a
restore refuses a destination that exists, and a run that left a database out
does not prune, so a broken database cannot push the last whole backup out of
the window.

The last class runs `stonksmithdb backup` in a subprocess against an invented
home and compares every file before and after, the way the read-only commands
are checked: the archive is the only thing a backup may add.
"""

import datetime as dt
import io
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from pyrage import passphrase, x25519

from config_isolation import UserConfigMixin
from home_isolation import isolated_home_env
from stonksmith.etc import backup
from stonksmith.etc.config import BackupSettings, get_backup
from stonksmith.etc.demo import seed_home, write_history
from stonksmith.etc.stonksmithdb import STATE_ONLY_COMMANDS, StonkSmithDBMenu

NOW = dt.datetime(2026, 12, 5, 20, 0, 0, tzinfo=dt.UTC)

#: A value that only exists inside the databases, to look for in the archive.
MARKER = "ZZ-PLAINTEXT-MARKER-4417"


def write_db(path: Path, rows: int = 3, marker: str = MARKER) -> None:
    """A small database with a recognisable value in it."""

    path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE accounts (id INTEGER PRIMARY KEY, name TEXT)")
        db.executemany(
            "INSERT INTO accounts (name) VALUES (?)",
            [(f"{marker}-{i}",) for i in range(rows)],
        )
        db.commit()


def survey(root: Path) -> dict[str, tuple[int, bytes]]:
    """Every file under a directory, with its modification time and contents."""

    return {
        str(path.relative_to(root)): (path.stat().st_mtime_ns, path.read_bytes())
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class Home(unittest.TestCase):
    """A throwaway ~/.stonksmith with two workspaces and a key pair."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.workspaces = self.root / "workspaces"
        self.config = self.root / "stonksmith.conf"
        self.directory = self.root / "backups"
        self.config.write_text("[STONKSMITH]\nworkspace = default\n")
        write_db(self.workspaces / "default" / "tsp.db", rows=3)
        write_db(self.workspaces / "default" / "manual.db", rows=2)
        write_db(self.workspaces / "spare" / "tsp.db", rows=1)

        self.identity = x25519.Identity.generate()
        self.recipient = str(self.identity.to_public())
        self.key = self.root / "key.txt"
        self.key.write_text(f"# a comment\n{self.identity}\n")
        self.key.chmod(0o600)

    def make(self, now: dt.datetime = NOW, keep: tuple[int, int, int] = (7, 4, 12)):
        return backup.run_make(
            recipients=(self.recipient,),
            directory=self.directory,
            keep=keep,
            workspaces=self.workspaces,
            config=self.config,
            now=now,
        )

    def open(self, identity: str | None = None, write: bool = False, archive=""):
        return backup.run_open(
            identity=identity or str(self.key),
            archive=archive,
            directory=self.directory,
            workspaces=self.workspaces,
            config=self.config,
            write=write,
            ask=lambda _: self.fail("asked for a passphrase it did not need"),
        )


class RoundTripTests(Home):
    def test_it_is_ciphertext_on_disk(self) -> None:
        report = self.make()
        self.assertFalse(report.failed, report.lines)

        (archive,) = self.directory.iterdir()
        data = archive.read_bytes()

        self.assertTrue(data.startswith(b"age-encryption.org/v1\n"))
        self.assertNotIn(MARKER.encode(), data)
        self.assertNotIn(b"SQLite format 3", data)
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)

    def test_every_workspace_and_the_config_go_in(self) -> None:
        self.make()
        (archive,) = backup.archives(directory=self.directory)
        members, manifest = backup.unpack(
            blob=backup.unseal(blob=archive.read_bytes(), identities=[self.identity])
        )

        self.assertEqual(
            sorted(members),
            [
                "stonksmith.conf",
                "workspaces/default/manual.db",
                "workspaces/default/tsp.db",
                "workspaces/spare/tsp.db",
            ],
        )
        self.assertEqual(manifest["created"], "20261205T200000Z")
        self.assertEqual(manifest["skipped"], [])

    def test_the_drill_passes_with_the_key(self) -> None:
        self.make()
        report = self.open()

        self.assertFalse(report.failed, report.lines)
        self.assertIn("[+] Drill passed: this key restores this archive.", report.lines)
        self.assertIn(
            "[+] workspaces/default/tsp.db: intact, 1 tables, 3 rows (live has 3)",
            report.lines,
        )

    def test_the_drill_writes_nothing(self) -> None:
        self.make()
        before = survey(self.root)

        self.open()

        self.assertEqual(survey(self.root), before)

    def test_another_key_cannot_open_it(self) -> None:
        self.make()
        stranger = self.root / "stranger.txt"
        stranger.write_text(f"{x25519.Identity.generate()}\n")
        stranger.chmod(0o600)

        report = self.open(identity=str(stranger))

        self.assertTrue(report.failed)
        self.assertIn("cannot decrypt", "\n".join(report.lines))

    def test_any_one_of_several_recipients_opens_it(self) -> None:
        spare = x25519.Identity.generate()
        backup.run_make(
            recipients=(self.recipient, str(spare.to_public())),
            directory=self.directory,
            keep=(1, 0, 0),
            workspaces=self.workspaces,
            config=self.config,
            now=NOW,
        )
        (archive,) = backup.archives(directory=self.directory)

        for key in (self.identity, spare):
            with self.subTest(key=str(key.to_public())[:12]):
                backup.unseal(blob=archive.read_bytes(), identities=[key])

    def test_a_restore_is_new_workspaces_and_changes_nothing_live(self) -> None:
        self.make()
        live = survey(self.workspaces / "default")
        config = self.config.read_bytes()

        report = self.open(write=True)
        self.assertFalse(report.failed, report.lines)

        restored = self.workspaces / "default-restored-20261205T200000Z"
        self.assertEqual(
            sorted(p.name for p in restored.iterdir()), ["manual.db", "tsp.db"]
        )
        self.assertTrue((self.workspaces / "spare-restored-20261205T200000Z").is_dir())
        self.assertEqual(survey(self.workspaces / "default"), live)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertEqual(
            (self.root / "stonksmith.conf.restored-20261205T200000Z").read_bytes(),
            config,
        )
        self.assertEqual(restored.stat().st_mode & 0o777, 0o700)
        self.assertEqual((restored / "tsp.db").stat().st_mode & 0o777, 0o600)

        with closing(sqlite3.connect(restored / "tsp.db")) as db:
            names = [row[0] for row in db.execute("SELECT name FROM accounts")]

        self.assertEqual(names, [f"{MARKER}-{i}" for i in range(3)])

    def test_a_second_restore_overwrites_nothing(self) -> None:
        self.make()
        self.assertFalse(self.open(write=True).failed)
        restored = self.workspaces / "default-restored-20261205T200000Z" / "tsp.db"
        restored.write_bytes(b"edited after the restore")

        report = self.open(write=True)

        self.assertTrue(report.failed)
        self.assertIn("not overwriting", report.lines[-1])
        self.assertEqual(restored.read_bytes(), b"edited after the restore")

    def test_an_archive_can_be_named(self) -> None:
        self.make(now=NOW)
        self.make(now=NOW + dt.timedelta(days=1))
        first = backup.archive_name(at=NOW)

        report = self.open(archive=first)

        self.assertFalse(report.failed, report.lines)
        self.assertIn(f"[*] {first}: decrypted", report.lines[0])
        self.assertTrue(self.open(archive="no-such.tar.age").failed)


class SnapshotTests(Home):
    def test_the_copy_drops_what_was_deleted(self) -> None:
        # The live file keeps a deleted row's bytes in a freed page until a
        # VACUUM; the archive is rebuilt and does not carry them.
        live = self.workspaces / "default" / "tsp.db"

        with closing(sqlite3.connect(live)) as db:
            # Off explicitly: some SQLite builds default it on and zero a
            # deleted cell, which leaves this test nothing to look for.
            db.execute("PRAGMA secure_delete = OFF")
            db.executemany(
                "INSERT INTO accounts (name) VALUES (?)",
                [("GONE-SECRET-" + "x" * 200,) for _ in range(50)],
            )
            db.commit()
            db.execute("DELETE FROM accounts WHERE name LIKE 'GONE-%'")
            db.commit()

        self.assertIn(b"GONE-SECRET-", live.read_bytes())
        self.assertNotIn(b"GONE-SECRET-", backup.snapshot(database=live))

    def test_reading_a_database_changes_nothing_about_it(self) -> None:
        live = self.workspaces / "default" / "tsp.db"
        live.chmod(0o644)
        before = survey(self.workspaces)

        backup.snapshot(database=live)

        self.assertEqual(survey(self.workspaces), before)
        self.assertEqual(live.stat().st_mode & 0o777, 0o644)

    def test_an_unreadable_database_is_named_and_stops_the_prune(self) -> None:
        self.make(now=NOW - dt.timedelta(days=400))
        (self.workspaces / "default" / "broken.db").write_bytes(b"not a database" * 99)

        report = self.make(keep=(1, 0, 0))

        self.assertTrue(report.failed)
        joined = "\n".join(report.lines)
        self.assertIn("Left out of the backup: workspaces/default/broken.db", joined)
        self.assertIn("Not pruning", joined)
        self.assertEqual(len(backup.archives(directory=self.directory)), 2)

    def test_a_workspace_name_a_restore_would_refuse_is_left_out(self) -> None:
        write_db(self.workspaces / ".hidden" / "tsp.db")

        members, skipped = backup.collect(
            workspaces=self.workspaces, config=self.config
        )

        self.assertNotIn("workspaces/.hidden/tsp.db", members)
        self.assertEqual(len(skipped), 1)


class RefusalTests(Home):
    def test_no_recipients_backs_up_nothing_and_says_so(self) -> None:
        report = backup.run_make(
            recipients=(),
            directory=self.directory,
            keep=(7, 4, 12),
            workspaces=self.workspaces,
            config=self.config,
            now=NOW,
        )

        self.assertFalse(report.failed)
        self.assertIn("nothing was backed up", report.lines[0])
        self.assertFalse(self.directory.exists())

    def test_the_same_second_twice_is_refused_not_overwritten(self) -> None:
        self.make()
        (archive,) = backup.archives(directory=self.directory)
        first = archive.read_bytes()

        report = self.make()

        self.assertTrue(report.failed)
        self.assertIn("already exists", report.lines[0])
        self.assertEqual(archive.read_bytes(), first)
        self.assertEqual([p.name for p in self.directory.iterdir()], [archive.name])

    def test_a_file_appearing_after_the_check_is_still_not_overwritten(self) -> None:
        # The race an exists() check cannot close: the destination turns up
        # between the check and the publication. Seen as False here, it is.
        target = self.root / "key.txt"
        before = target.read_bytes()

        with (
            patch.object(Path, "exists", return_value=False),
            self.assertRaises(backup.BackupError),
        ):
            backup.write_new(path=target, data=b"a different key")

        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.root.glob(".*partial")), [])

    def test_without_hard_links_it_still_refuses_to_overwrite(self) -> None:
        unsupported = OSError(95, "Operation not supported")
        fresh = self.root / "fresh.bin"

        with patch.object(backup.os, "link", side_effect=unsupported):
            backup.write_new(path=fresh, data=b"written")

            with (
                patch.object(Path, "exists", return_value=False),
                self.assertRaises(backup.BackupError),
            ):
                backup.write_new(path=fresh, data=b"again")

        self.assertEqual(fresh.read_bytes(), b"written")
        self.assertEqual(fresh.stat().st_mode & 0o777, 0o600)

    def test_no_databases_is_a_failure(self) -> None:
        report = backup.run_make(
            recipients=(self.recipient,),
            directory=self.directory,
            keep=(7, 4, 12),
            workspaces=self.root / "nowhere",
            config=self.config,
            now=NOW,
        )

        self.assertTrue(report.failed)

    def test_no_backups_is_a_failed_drill(self) -> None:
        report = self.open()

        self.assertTrue(report.failed)
        self.assertIn("no backups in", report.lines[0])


class IdentityTests(Home):
    def test_an_identity_can_come_from_stdin(self) -> None:
        found, warnings = backup.load_identities(
            source="-", stdin=io.BytesIO(self.key.read_bytes())
        )

        self.assertEqual([str(key) for key in found], [str(self.identity)])
        self.assertEqual(warnings, [])

    def test_a_passphrase_protected_identity_asks_once(self) -> None:
        sealed = self.root / "sealed.age"
        sealed.write_bytes(passphrase.encrypt(self.key.read_bytes(), "hunter2"))
        sealed.chmod(0o600)
        asked: list[str] = []

        found, _ = backup.load_identities(
            source=str(sealed), ask=lambda prompt: asked.append(prompt) or "hunter2"
        )

        self.assertEqual([str(key) for key in found], [str(self.identity)])
        self.assertEqual(len(asked), 1)

        with self.assertRaises(backup.BackupError):
            backup.load_identities(source=str(sealed), ask=lambda _: "wrong")

    def test_a_readable_key_file_is_warned_about(self) -> None:
        self.key.chmod(0o644)

        _, warnings = backup.load_identities(source=str(self.key))

        self.assertEqual(len(warnings), 1)
        self.assertIn("mode 644", warnings[0])

    def test_a_file_with_no_key_is_refused(self) -> None:
        self.key.write_text("# nothing here\n")

        with self.assertRaises(backup.BackupError):
            backup.load_identities(source=str(self.key))

        with self.assertRaises(backup.BackupError):
            backup.load_identities(source=str(self.root / "absent.txt"))

    def test_keygen_writes_an_owner_only_key_that_opens_a_backup(self) -> None:
        path = self.root / "new" / "key.txt"
        path.parent.mkdir()

        report = backup.run_keygen(path=str(path), now=NOW)
        self.assertFalse(report.failed, report.lines)

        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        text = path.read_text()
        public = next(
            line.split(": ")[1] for line in text.splitlines() if "public key" in line
        )
        self.assertIn(f"        {public}", report.lines)

        self.recipient = public
        self.make()
        self.assertFalse(self.open(identity=str(path)).failed)

    def test_keygen_never_replaces_a_key(self) -> None:
        before = self.key.read_bytes()

        report = backup.run_keygen(path=str(self.key), now=NOW)

        self.assertTrue(report.failed)
        self.assertEqual(self.key.read_bytes(), before)
        self.assertTrue(backup.run_keygen(path="", now=NOW).failed)


class RetentionTests(Home):
    def test_daily_weekly_monthly_keeps_the_newest_in_each(self) -> None:
        stamps = [NOW - dt.timedelta(days=back) for back in range(120)]

        kept = backup.retained(stamps=stamps, daily=3, weekly=2, monthly=3)

        def at(month: int, day: int) -> dt.datetime:
            return dt.datetime(2026, month, day, 20, tzinfo=dt.UTC)

        self.assertEqual(
            kept,
            {
                # Daily: the last three days. 2026-12-05 is a Saturday.
                at(12, 5),
                at(12, 4),
                at(12, 3),
                # Weekly: this ISO week's newest is 12-05; last week's is Sunday.
                at(11, 29),
                # Monthly: December's is 12-05; November's and October's last days.
                at(11, 30),
                at(10, 31),
            },
        )

    def test_the_newest_is_kept_whatever_the_numbers(self) -> None:
        stamps = [NOW, NOW - dt.timedelta(days=1)]

        self.assertEqual(
            backup.retained(stamps=stamps, daily=0, weekly=0, monthly=1), {NOW}
        )
        self.assertEqual(
            backup.retained(stamps=stamps, daily=0, weekly=0, monthly=0), set(stamps)
        )
        self.assertEqual(
            backup.retained(stamps=[], daily=1, weekly=1, monthly=1), set()
        )

    def test_prune_deletes_only_archives(self) -> None:
        self.make(now=NOW - dt.timedelta(days=3))
        self.make(now=NOW)
        bystander = self.directory / "stonksmith-notes.txt"
        bystander.write_text("mine")

        report = backup.prune(directory=self.directory, daily=1, weekly=0, monthly=0)

        self.assertFalse(report.failed)
        self.assertEqual(
            sorted(p.name for p in self.directory.iterdir()),
            [backup.archive_name(at=NOW), "stonksmith-notes.txt"],
        )

    def test_a_whole_backup_prunes(self) -> None:
        self.make(now=NOW - dt.timedelta(days=3))

        report = self.make(keep=(1, 0, 0))

        self.assertIn(
            f"[*] Pruned {backup.archive_name(at=NOW - dt.timedelta(days=3))}",
            report.lines,
        )
        self.assertEqual(len(backup.archives(directory=self.directory)), 1)

    def test_the_listing_names_every_archive(self) -> None:
        self.make(now=NOW - dt.timedelta(days=3))
        self.make(now=NOW)

        report = backup.run_list(directory=self.directory, now=NOW)

        self.assertIn("3d old", report.lines[0])
        self.assertEqual(report.lines[-1], f"[*] 2 backup(s) in {self.directory}.")
        self.assertIn("No backups", backup.run_list(self.root / "x", NOW).lines[0])


class SettingsTests(UserConfigMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.good = str(x25519.Identity.generate().to_public())
        self.config_body = (
            "[BACKUP]\n"
            "recipients =\n"
            f"    {self.good}\n"
            "    age1notakey\n"
            "directory = relative/path\n"
            "keep_daily = 2\n"
            "keep_weekly = lots\n"
            "keep_monthly = 99999\n"
        )
        super().setUp()

    def test_one_bad_value_costs_that_value_and_is_named(self) -> None:
        settings, refused = get_backup()

        self.assertEqual(settings.recipients, (self.good,))
        self.assertEqual(settings.directory, BackupSettings().directory)
        self.assertEqual(settings.keep_daily, 2)
        self.assertEqual(settings.keep_weekly, 4)
        self.assertEqual(settings.keep_monthly, 12)
        self.assertEqual(
            [problem.split()[0] for problem in refused],
            ["recipients", "directory", "keep_weekly", "keep_monthly"],
        )


class HomeDirectorySettingsTests(UserConfigMixin, unittest.TestCase):
    config_body = "[BACKUP]\ndirectory = ~/Backups/StonkSmith\n"

    def test_a_tilde_is_expanded(self) -> None:
        settings, refused = get_backup()

        self.assertEqual(refused, [])
        self.assertEqual(settings.directory, Path.home() / "Backups" / "StonkSmith")


class DefaultSettingsTests(UserConfigMixin, unittest.TestCase):
    def test_the_shipped_defaults_are_the_dataclass_defaults(self) -> None:
        # Two places state the defaults; this keeps them one answer.
        self.assertEqual(get_backup(), (BackupSettings(), []))


class ShellTests(Home):
    """The command's words, and that a refused recipient fails the run."""

    def _run(self, line: str, settings: BackupSettings, refused=()) -> tuple[bool, str]:
        shell = StonkSmithDBMenu.__new__(StonkSmithDBMenu)
        shell.failed = False
        printed: list[str] = []

        with (
            patch(
                "stonksmith.etc.config.get_backup",
                return_value=(settings, list(refused)),
            ),
            patch("stonksmith.etc.paths.ws_path", self.workspaces),
            patch("stonksmith.etc.paths.config_path", self.config),
            patch(
                "builtins.print",
                side_effect=lambda *a: printed.append(" ".join(map(str, a))),
            ),
        ):
            shell.do_backup(line)

        return shell.failed, "\n".join(printed)

    def test_make_list_drill_restore(self) -> None:
        settings = BackupSettings(
            recipients=(self.recipient,), directory=self.directory
        )

        for line, expect in (
            ("", "[+] Wrote "),
            ("list", "1 backup(s)"),
            (f"drill {self.key}", "Drill passed"),
            (f"restore {self.key}", "Nothing live was changed"),
        ):
            with self.subTest(line=line):
                failed, output = self._run(line, settings)
                self.assertFalse(failed, output)
                self.assertIn(expect, output)

    def test_a_refused_recipient_fails_the_run_but_still_backs_up(self) -> None:
        settings = BackupSettings(
            recipients=(self.recipient,), directory=self.directory
        )

        failed, output = self._run("", settings, refused=["recipients line 'x'"])

        self.assertTrue(failed)
        self.assertIn("[-] [BACKUP] recipients line 'x'.", output)
        self.assertEqual(len(backup.archives(directory=self.directory)), 1)

    def test_a_quoted_path_with_a_space_is_one_argument(self) -> None:
        spaced = self.root / "my keys"
        spaced.mkdir()

        failed, output = self._run(f'keygen "{spaced / "k.txt"}"', BackupSettings())

        self.assertFalse(failed, output)
        self.assertTrue((spaced / "k.txt").is_file())

    def test_a_refused_setting_does_not_prune(self) -> None:
        # A mistyped recipient beside a valid spare: the spare gets tonight's
        # archive, but pruning could delete the last ones the meant key opens.
        settings = BackupSettings(
            recipients=(self.recipient,), directory=self.directory, keep_daily=1
        )
        old = NOW - dt.timedelta(days=30)
        self.make(now=old)

        failed, output = self._run("", settings, refused=["recipients line 'x'"])

        self.assertTrue(failed)
        self.assertIn("Not pruning: [BACKUP] has a refused setting", output)
        self.assertIn(
            backup.archive_name(at=old),
            [p.name for p in backup.archives(directory=self.directory)],
        )
        self.assertEqual(len(backup.archives(directory=self.directory)), 2)

    def test_keygen_through_the_shell(self) -> None:
        failed, output = self._run(f"keygen {self.root / 'k2.txt'}", BackupSettings())

        self.assertFalse(failed, output)
        self.assertIn("recipients =", output)

    def test_anything_else_is_usage(self) -> None:
        for line in ("drill", "restore a b c", "list extra", "frobnicate"):
            with self.subTest(line=line):
                failed, output = self._run(line, BackupSettings())
                self.assertTrue(failed)
                self.assertIn("Usage: backup", output)


class TheCommandWritesOnlyTheArchive(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)

        today = dt.datetime.now(tz=dt.UTC).date()
        seed_home(home=self.home, through=today)
        write_history(
            workspace=self.home / ".stonksmith" / "workspaces" / "default",
            through=today,
        )

        identity = x25519.Identity.generate()
        # A space in the path: argv has to reach the command as one argument.
        (self.home / "my keys").mkdir()
        self.key = self.home / "my keys" / "key.txt"
        self.key.write_text(f"{identity}\n")
        self.key.chmod(0o600)
        conf = self.home / ".stonksmith" / "stonksmith.conf"
        # A comment, so a rewrite through configparser would show. [BACKUP] has
        # only recipients, so the shipped keep_* options are there to backfill.
        conf.write_text(
            "# the operator's own note\n"
            + conf.read_text()
            + f"\n[BACKUP]\nrecipients =\n    {identity.to_public()}\n"
        )

    def _stonksmithdb(self, *words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "stonksmith.etc.stonksmithdb", *words],
            env=isolated_home_env(str(self.home)),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_backup_adds_one_archive_and_changes_nothing_else(self) -> None:
        self.assertEqual(STATE_ONLY_COMMANDS, {"alerts", "backup", "wealthfolio"})
        before = survey(self.home)

        done = self._stonksmithdb("backup")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

        after = survey(self.home)
        changed = sorted(
            name
            for name in before.keys() | after.keys()
            if before.get(name) != after.get(name)
        )
        self.assertEqual(len(changed), 1, changed)
        self.assertRegex(
            changed[0], r"^\.stonksmith/backups/stonksmith-\d{8}T\d{6}Z\.tar\.age$"
        )

        before = survey(self.home)

        for words in (("backup", "list"), ("backup", "drill", str(self.key))):
            with self.subTest(words=words):
                done = self._stonksmithdb(*words)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(survey(self.home), before)


if __name__ == "__main__":
    unittest.main()
