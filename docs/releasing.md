# Releasing, deploying, and the database

For whoever publishes a version of the core or puts it on a site, person or AI agent.

## Rules

1. **This repository is public.** Before every push, `python3 tools/check_public.py --strict` must exit with 0
   (`tools/test.sh` runs it). No password, key, token or hash, not even in a test, a comment or a search
   pattern. Known secrets it must look for go in a private file (see the tool's help).
2. **Production needs the owner's "go"** for that action, in the conversation. A "go" covers that action only.
   Read-only checks need none.
3. **No SQL that changes data or schema** in production outside a release.
4. **No silent change of behaviour:** a test, and a CHANGELOG line.
5. If something unexpected shows up, stop and report. Never weaken a test or a check to go on.
6. Records that name hosts go to the site's private repository, never here.
7. Never copy `tools/`, snapshots or backups into the docroot: everything there is served on the web.

**Placeholders** used in the documentation; each site keeps the values in its own repository:

| Placeholder | Meaning |
|---|---|
| `<SERVER>` | SSH alias of the web and database server, admin user |
| `<WEB_SSH>` | SSH login of the Unix user who owns the docroot |
| `<WEBROOT>` | the docroot, a git checkout of the host's repository |
| `<BRIDGE_USER>`, `<BRIDGE_DIR>` | user and folder of the bridge and the averages |
| `<PI>` (`<PI_B49>`, `<PI_B52>`), `<PI_DIR>` | SSH alias (root) of an edge, and its install folder |
| `<HTPASSWD>` | password file of the control pages |
| `<SITE_URL>` | public address of the website |

**SSH.** A server may block bursts of logins, and edges may be reached through it: use one multiplexed
connection, or leave a few seconds between commands. Every `ssh` starts a new shell: variables and `trap` do not
carry over, so send a block as one call: `ssh <login> 'bash -s' <<'EOF'` … `EOF`.

## Versions

`vMAJOR.MINOR.PATCH`. MAJOR: a [contract](architecture.md#contracts) changes and sites must change. MINOR: a feature, or
a refactoring with a production impact. PATCH: a fix.

## Publish a version

1. `tools/test.sh` passes; `main` is pushed and its CI is green.
2. The version is in `src/smartcampus_ems/__init__.py`. The CHANGELOG has its section, with a
   **Production impact**: migrations (names), restart of the edges, bridge, web, changes asked from the sites.
3. `git tag -a vX.Y.Z -m "X.Y.Z"`, then push the tag. Wait for green CI first: a pushed tag is not moved.

A fix needed in production is made here and released as a PATCH, never edited under a site's `EMS/core/`.

## Put it on a site

In the site's repository:

```bash
git -C EMS/core fetch --tags && git -C EMS/core checkout vX.Y.Z && git add EMS/core
```

Read the CHANGELOG since the version in place, make the changes it asks, run the site's tests, commit, push. Then,
with the owner's "go", use the site's own deploy script. For a site on one computer, that is all:
copy its code and databases aside, deploy, check the readings and the pages.

### Before (read-only)

- No command waiting: no `pending` row in `ems_commands`, none scheduled, none from the last hour.
- No car charging, no manual setpoint that a restart would disturb. If there is one, say so when asking for the "go".
- Readings of every site less than 2 minutes old.
- Written down: the commit in place (the way back), `override.yaml` and `pilot.yaml` of each edge, the
  number of errors in its journal.
- If the web changes: `python3 tools/web_snapshot.py --urls <list> take <SITE_URL> snap/before`, with `EMS_WEB_AUTH`
  set in the terminal of the person who has the password.
- If the web changes a lot: serve the old and the new code side by side on the same database, away from the public
  address, and compare them with `web_snapshot.py … pair`: only what the release changes may differ.
- If there is a migration or a stop of the bridge: a quiet moment, no command queued meanwhile, and backups (below).

### Order

Only the parts the CHANGELOG names, in this order; the way back is the reverse.

1. **Database**: `sql/mysql/apply.sh … --dry-run` lists exactly the expected migrations (exit 2 when there are any); then for real.
2. **Bridge**: `deploy/push_server.sh`, then the restart as root. Keep it short: telemetry is lost meanwhile.
3. **Edges**, one at a time: `deploy/push_pi.sh … --dry-run`, checked by `deploy/check_dry_run.py` with
   `--expect` for the files the release changes; then for real. `config/config.yaml`, `config/*.local.yaml` and
   `data/` of an edge are never overwritten. The push refuses to delete a file of `src/`: a release that removes
   or renames one needs a plan (this is why `drivers/eem_ma371.py` still exists beside its map).
4. **Web**: pull, then `git submodule update --init`.

If an `ssh` fails right after the copy to an edge, the files are new but the collector still runs the old code: wait a
minute, then `systemctl restart smartcampus-ems`.

### After

- **Edge**: every device answers, readings less than 2 minutes old, no minute missing around the restart, no new
  error, strategy running, `override.yaml` and `pilot.yaml` unchanged.
- **Web**, at once: the control pages answer 401 without a login, and files under `EMS/core/` 403 or 404. If not, go back
  at once. PHP keeps resolved paths for 2 minutes: wait 3, then take `snap/after` and compare; only what the
  release changes may differ.
- **Whole path, without moving a device**: « Mode rapide » on, then off. Its commands (`_ems`, `burst`) go from
  `pending` to `done` within about 10 s (`failed` if `realtime` is off on the edge: the path works too).
- **Bridge**: `push_server.sh --check` answers `identical`; the next averages (every 15 min) have no error.
- Record it in the site's repository: date, versions, what was checked, the way back.

### Way back

Move the pin back (`git revert` of its commit) and deploy the same way. The database needs nothing: old code
works with the new schema.

## Database policy (MySQL)

- **Ownership.** The core owns the `ems_*` tables. A site may add rows, never columns or tables.
- **Names.** New migrations: `ems-NNNN-short-name.sql`, from `0100`: unique among the `NNN_…` names of the sites, which
  share the folder of stamps. The older ones keep their names, which the stamps on the
  server refer to. Never rename or edit a migration once applied anywhere, not even a comment: add a new one.
  Core migrations run before those of a site.
- **Expand, then contract.** A release only adds (table, nullable column, index on a small table), so that old code
  still works. Dropping, renaming or narrowing waits for a later release, once no deployed code uses the old
  form, with the owner's approval.
- **Can run twice.** MySQL 8.0 has no `ADD COLUMN IF NOT EXISTS`: test `information_schema.COLUMNS` and prepare the
  statement, as in `migrations/ems-0100-catalogue.sql`.
- **Never `ALTER` `ems_readings` or its averages in a release.** MySQL would copy tens of millions of rows, could
  fill the disk, and would hold up inserts. It needs its own plan (new table, backfill, swap).
- **`ems_latest`** is kept by triggers on `ems_readings`: any change to how readings are inserted keeps it up to date, with a test.
- After applying a migration in production, add its name to `sql/mysql/production_stamps.txt`.
- **SQLite** has the same table and column names, so that the same queries work.

### Backups before a migration

The day before, `ems_readings` alone (long); just before, all the rest. Not on the disk of the database, and not in `/tmp`.

```bash
set -o pipefail
mysqldump --defaults-extra-file="$F" --single-transaction --quick --no-tablespaces \
  <database> ems_readings | gzip > "$D/ems_readings.sql.gz" && echo DUMP-OK
mysqldump --defaults-extra-file="$F" --single-transaction --no-tablespaces --triggers \
  --ignore-table=<database>.ems_readings <database> | gzip > "$D/db-without-raw.sql.gz" && echo DUMP-OK
for f in "$D"/*.sql.gz; do gzip -t "$f" && zcat "$f" | tail -1; done
```

A backup is valid only with `DUMP-OK` and a last line `-- Dump completed`. Add `--routines` or `--events` if
the database has any.

### Credentials

Only in an option file of mode 600, made for the operation and deleted when the shell ends; never on a command
line, never printed. Build it and use it in one `ssh` call. As `<BRIDGE_USER>`, from the bridge's configuration:

```bash
umask 077; F=$(mktemp); trap 'rm -f "$F"' EXIT
<BRIDGE_DIR>/.venv/bin/python - "$F" <<'PY'
import sys, yaml
d = yaml.safe_load(open("<BRIDGE_DIR>/config.yaml"))["db"]
def q(v):  # option-file value: \ doubled, quoted with " or '
    v = str(v).replace("\\", "\\\\")
    if '"' not in v: return '"%s"' % v
    if "'" not in v: return "'%s'" % v
    sys.exit("a database setting contains both quote characters")
open(sys.argv[1], "w").write("[client]\nuser=%s\npassword=%s\nhost=%s\n"
                             % (q(d["user"]), q(d["pass"]), q(d.get("host", "localhost"))))
PY
mysql --defaults-extra-file="$F" -N -e "SELECT 1"     # → 1
```
