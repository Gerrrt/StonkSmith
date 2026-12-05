# Encrypted backups

Every balance, holding and transaction StonkSmith has recorded lives in SQLite
files under `~/.stonksmith/workspaces/`, on one disk. `stonksmithdb backup` makes
an encrypted copy of all of them, and `backup drill` proves the copy can be
restored. The README's
[*Where the data goes*](../README.md#where-the-data-goes) section summarises
this file. Change a claim here and change it there in the same pass.

```bash
uv run stonksmithdb backup keygen ~/stonksmith-backup.key   # once
uv run stonksmithdb backup                                  # nightly, from the agent
uv run stonksmithdb backup list
uv run stonksmithdb backup drill ~/stonksmith-backup.key    # monthly, by hand
uv run stonksmithdb backup restore ~/stonksmith-backup.key  # the day you need it
```

## Setting it up

1. **Make a key pair.** `stonksmithdb backup keygen <file>` writes a new age
   identity, the private half, to `<file>` with mode `0600`. It prints the
   public half, which starts with `age1`, and the lines to paste. It will not
   overwrite a file that is already there.
2. **Put the public key in the config.** The public key is safe to keep there:

   ```ini
   [BACKUP]
   recipients =
       age1...
   ```

3. **Move the private key off the machine.** Put it in a password manager, on
   paper, or on a hardware token, then delete the file. Read
   [*Why public-key encryption*](#why-public-key-encryption) before you skip this
   step.
4. **Run a drill now**, while it is cheap to find out the key is wrong:
   `stonksmithdb backup` and then `stonksmithdb backup drill <key>`.

Until `recipients` is set, `backup` prints that nothing was backed up and exits
`0`. Backups are opt-in, and a nightly step that failed for everybody who had not
opted in would teach people to ignore failures.

## What is in an archive

One file per run, `stonksmith-<UTC stamp>.tar.age`, written owner-only. Inside,
after decryption, is a gzipped tarball holding:

| Member | What |
| --- | --- |
| `workspaces/<workspace>/<broker>.db` | every database in every workspace, not just the current one |
| `stonksmith.conf` | the config, which holds aliases, cost basis, targets and manual holdings |
| `manifest.json` | the format number, the stamp, a SHA-256 and size for every other member, and anything left out |

**Not in it:** the keyring secrets (the Schwab 529 password and the SnapTrade
consumer key). Those live in the macOS Keychain, which has its own backup through
iCloud Keychain or Time Machine, and copying them into a file would undo the
reason they are in the keyring. The Playwright sessions, the rendered briefs and
the regenerable caches are not in it either. A restored install signs in again
once.

**Each database is a consistent snapshot.** It is read through a read-only
SQLite URI with the online backup API, so a run that overlaps a broker's write
still gets a whole database rather than a torn copy. Reading changes nothing
about the live file: no migration, no chmod, no journal. The snapshot is then
rebuilt with `VACUUM` in memory, so the archive does not carry the freed pages
that [`SECURITY.md`](../SECURITY.md) describes.

**No plaintext reaches the disk.** The snapshot, the tarball and the encryption
all happen in memory. Only ciphertext is written, through a `.partial` file that
is renamed into place, so a killed run cannot leave a truncated archive with a
valid name.

**A database that will not read is named and left out.** The rest are still
backed up, the manifest records what was skipped, and the run exits `1`. That
run does not prune either, or a broken database would turn every night into a
partial archive that pushed the last whole one out of the window.

## Where archives go, and how long they stay

```ini
[BACKUP]
directory = ~/.stonksmith/backups
keep_daily = 7
keep_weekly = 4
keep_monthly = 12
```

`directory` defaults to the same disk as the data, which protects against a bad
write or a mistaken `delete` but not against losing the machine. Point it at a
synced folder, such as iCloud Drive or Dropbox, or at an external drive. Because
the archives are encrypted, a cloud folder sees only ciphertext. The path has to
be absolute (`~` is fine), because under launchd the working directory is `/`.

Retention works like restic's `forget`. Each rule keeps the newest archive in
each of its last N days, ISO weeks or months. An archive any rule keeps is kept.
The newest archive is always kept, whatever the numbers say, and all three at
`0` keeps everything. Only files named `stonksmith-<stamp>.tar.age` are ever
deleted, so the directory can hold other files.

## The drill

`backup drill <key> [archive]` does everything a restore does except write. It
finds the newest archive (or the one named), reads the key, decrypts, checks
every member against the manifest, opens every database and runs `PRAGMA
integrity_check`, and parses the config. It prints one line per file, with
counts only, and never prints anything from the portfolio itself:

```text
[*] stonksmith-20261205T233000Z.tar.age: decrypted, 5 files match the manifest
[+] stonksmith.conf: parses, 11 sections
[+] workspaces/default/snaptrade.db: intact, 5 tables, 4,212 rows (live has 4,230)
[+] Drill passed: this key restores this archive.
```

The live count is there to catch an archive that is whole but empty or very old.
It is expected to run a little behind.

**Run it on a schedule you keep, by hand.** The nightly agent deliberately cannot
run it, because the agent does not have the key. That is the point of the design
below. Once a month is enough, and after any change to the key or the recipients.
A backup that has never been restored is a hope, not a backup. The drill is
cheap, and it is the only way to find out the key in the password manager is the
one the archives were made for.

**The key can come from standard input**, so it never has to sit in a file:

```bash
op read "op://Private/StonkSmith backup/identity" | uv run stonksmithdb backup drill -
```

A key file encrypted with `age -p` is recognised and asks for its passphrase. A
key file readable by group or others gets a warning.

## Restoring

`backup restore <key> [archive]` runs the drill and, only if it passes, writes
the archive back. **It overwrites nothing:**

- each workspace comes back as a new workspace, `<workspace>-restored-<stamp>`
- the config comes back beside the live one, as `stonksmith.conf.restored-<stamp>`
- a destination that already exists is refused before anything is written

`stonksmithdb workspace default-restored-<stamp>` switches to the restored
workspace, and `stale`, `audit` and `brief peek` read it like any other. Making
it the live data is a deliberate move by hand: rename the directories, and copy
over whichever config you want.

**On a new machine,** install StonkSmith, run `stonksmithdb` once to set up
`~/.stonksmith`, copy the archive into `~/.stonksmith/backups/` (or set
`directory`), and run `backup restore`. Then replace the empty `default`
workspace with the restored one, copy the restored config over
`stonksmith.conf`, and re-add the keyring secrets with `add creds`.

**Without StonkSmith at all,** the archive is ordinary age and tar:

```bash
age -d -i stonksmith-backup.key stonksmith-<stamp>.tar.age | tar -xz
```

## Why public-key encryption

The obvious design is a symmetric key kept in the Keychain. It fails on the one
day a backup is for. A key kept in the same login keychain as the machine it
backs up is lost along with that machine. It also gives every old archive to
anyone who gets into the login session, and that session can already read every
database in the clear, so the encryption would protect nothing there.

age's X25519 recipients separate the two halves. The machine holds only the
public key, which can encrypt but not decrypt, so the nightly agent needs no
secret and an attacker with the laptop cannot open an archive. The private key
is needed only to restore, so it can live somewhere this machine's failure does
not reach. Several recipients are allowed, and any one of them can decrypt. A
second key kept in a different place, or by someone you trust, is how you avoid
a single point of loss.

## An archive is untrusted input

age authenticates the ciphertext but not the person who made it. The recipient
is a public key, so anyone who has it can build an archive that decrypts cleanly
with your identity. Anyone who can write to a synced backup folder can put one
there, and `restore` with no argument picks the newest.

So nothing in an archive is trusted because it decrypted:

- **No member is extracted by tarfile.** Every name must be one of three shapes:
  `manifest.json`, `stonksmith.conf`, or `workspaces/<name>/<name>.db`. Each
  name must start with a letter or digit, which rules out `..` and hidden files
  by construction. Only regular files are read, so symlinks, hard links and
  directories are refused. CVE-2007-4559 is what this avoids.
- **The member count and total size are bounded** before any content is read.
- **The manifest must name exactly the members present**, and each member must
  match its SHA-256.
- **Each database is opened in SQLite's defensive mode with the schema
  untrusted**, so a crafted view or trigger cannot call functions while the
  drill counts rows.
- **Manifest text is stripped to printable characters** before it is printed, so
  an escape sequence cannot reach the terminal.
- **A restore writes only into new directories** under the workspaces, with
  names checked above, and never over anything.

What this does not stop is a well-formed forged archive. It would restore as a
plausible-looking extra workspace beside the real data. The drill's live row
counts are the cue that something is wrong, and nothing is replaced without a
deliberate step by hand. If that matters to you, keep `directory` somewhere only
you can write. [`SECURITY.md`](../SECURITY.md#a-backup-proves-what-it-holds-not-who-made-it)
lists this as an accepted risk.

`tests/test_a_backup_restores_with_its_key_alone.py` pins the round trip, the
drill and the refusals. `tests/test_a_hostile_archive_is_refused.py` builds the
archives an attacker would, encrypts them to the operator's key, and checks that
each one is refused with nothing written.
