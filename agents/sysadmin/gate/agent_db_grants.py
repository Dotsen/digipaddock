#!/usr/bin/python3
"""agent-db-grants: the agents' MySQL reads on a target — every column of the product databases but the secret ones.

    agent-db-grants apply [--verbose]    bring the grants to the rule, then check them (the timer's run)
    agent-db-grants check                read-only: the violations of the rule, exit 1 when there is one
    agent-db-grants plan                 read-only: the statements apply would run

target_setup.sh installs it as /usr/local/libexec/agent-db-grants, writes its list (``CONFIG``) and runs it from
``agent-db-grants.timer`` once a minute, so a table or a column a migration adds is readable within a minute, with no
change of the inventory. Two MySQL users follow one rule: ``agent_ro`` (the sysadmin's gate, ``--mysql-db``) and
``agent_data`` (kd-data, ``--data-dbs``):

- a user's databases are those of its list; in each of them it holds ``SELECT`` on every column of every table and
  view, except a column whose name says it holds a secret (``SECRET_COLUMN``) and the deployment's own hidden ones
  (``hidden``, ``<db>.<table>.<column>``);
- the grants are per column only: a whole table or database is never granted (MySQL does not take a column away
  from a table or database grant), so a column a migration adds stays closed until this rule has looked at it;
- the change is a difference: missing columns are granted, extra ones revoked, a table or database grant on a
  product database revoked, the grants on a database no longer in the list revoked. A run over an unchanged schema
  runs no statement. Revoking ``SELECT`` on a whole table takes its column grants away too (MySQL), so a table moving
  from a table grant to column grants gets the revoke and its column grant as two adjacent statements;
- a database of the list that is missing or cannot be read is skipped: its grants stay as they are, the others
  are still brought to the rule, and the exit code is 1 (the timer unit's journal shows it);
- the system schemas are not touched (``agent_ro`` keeps its ``performance_schema``); a grant there is a violation
  for ``check``, as is a global ``SELECT``.

Exit 0 — the grants follow the rule; 1 — a violation or a MySQL error (each on stderr); 2 — a usage or list error.
A run that changes nothing prints nothing (the timer stays quiet in the journal).
Python 3.6+ and stdlib only: the targets include AlmaLinux 8 with the system Python 3.6."""

import fcntl
import json
import re
import subprocess
import sys
import time

CONFIG = "/etc/agent-ro-gate/db-grants.json"
LOCK = "/run/agent-db-grants.lock"
MYSQL = ("mysql", "--defaults-file=/etc/mysql/debian.cnf")
SAFE_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
TIMEOUT = 50
USERS = ("agent_ro", "agent_data")
# a column whose name says it holds a secret: passwords and their hashes, API keys, tokens, cookies, salts, one-time
# codes, a push subscription's auth secret. The gate's SECRET_COLUMN (the SQLite read profile) is the same text.
SECRET_COLUMN = re.compile(
    r"password|passwd|pwd|secret|token|cookie|api_?key|auth_?key|priv(ate)?_?key|credential|validator|salt|"
    r"(^|_)pass(_|$)|(^|_)t?otp(_|$)|^auth$",
    re.ASCII | re.I,
)
SYSTEM = frozenset(("mysql", "information_schema", "performance_schema", "sys"))
KEEP_DB = {
    "agent_ro": frozenset(("performance_schema",))
}  # a database grant the gate's own reads rely on
NAME = re.compile(r"[A-Za-z0-9_]+\Z", re.ASCII)
HIDDEN = re.compile(r"[A-Za-z0-9_]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+\Z", re.ASCII)


class ConfigError(Exception):
    pass


def load_config(path):
    """{"users": {user: [db, …]}, "hidden": {"db.table.column", …}} from the list target_setup.sh writes."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ConfigError("%s: %s" % (path, exc))
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ConfigError("%s: expected schema_version 1" % path)
    users = data.get("users")
    if not isinstance(users, dict) or set(users) - set(USERS):
        raise ConfigError("%s: users: an object of %s" % (path, ", ".join(USERS)))
    for user, dbs in users.items():
        if not isinstance(dbs, list) or not all(
            isinstance(db, str) and NAME.match(db) and db not in SYSTEM for db in dbs
        ):
            raise ConfigError("%s: users.%s: a list of database names" % (path, user))
    hidden = data.get("hidden", [])
    if not isinstance(hidden, list) or not all(
        isinstance(h, str) and HIDDEN.match(h) for h in hidden
    ):
        raise ConfigError("%s: hidden: a list of <db>.<table>.<column>" % path)
    return {
        "users": {user: list(dbs) for user, dbs in users.items()},
        "hidden": set(hidden),
    }


def is_secret(db, table, column, hidden):
    return (
        bool(SECRET_COLUMN.search(column)) or "%s.%s.%s" % (db, table, column) in hidden
    )


def wanted(db, schema, hidden):
    """({table: [columns to grant]}, {table: [hidden columns]}, [tables skipped: a name that is not plain])."""
    want, secret, skipped = {}, {}, []
    for table, columns in schema.items():
        if not NAME.match(table) or not all(NAME.match(c) for c in columns):
            skipped.append(table)
            continue
        want[table] = [c for c in columns if not is_secret(db, table, c, hidden)]
        secret[table] = [c for c in columns if is_secret(db, table, c, hidden)]
    return want, {t: c for t, c in secret.items() if c}, skipped


# --- statements: every name in them is plain (NAME), the callers check it first
def _cols(columns):
    return ", ".join("`%s`" % c for c in columns)


def grant_columns(user, db, table, columns):
    return "GRANT SELECT (%s) ON `%s`.`%s` TO '%s'@'localhost';" % (
        _cols(columns),
        db,
        table,
        user,
    )


def revoke_columns(user, db, table, columns):
    return "REVOKE SELECT (%s) ON `%s`.`%s` FROM '%s'@'localhost';" % (
        _cols(columns),
        db,
        table,
        user,
    )


def revoke_table(user, db, table):
    return "REVOKE SELECT ON `%s`.`%s` FROM '%s'@'localhost';" % (db, table, user)


def revoke_database(user, db):
    return "REVOKE SELECT ON `%s`.* FROM '%s'@'localhost';" % (db, user)


def revoke_global(user):
    return "REVOKE SELECT ON *.* FROM '%s'@'localhost';" % user


class Grants(object):
    """A user's SELECT grants as mysql.user, mysql.db, mysql.tables_priv and mysql.columns_priv hold them."""

    def __init__(self):
        self.exists = False
        self.global_select = False
        self.dbs = set()
        self.tables = set()  # (db, table) with SELECT on the whole table
        self.columns = {}  # (db, table): {column}


def plan_database(user, db, want, grants):
    """The statements that bring one database of the user's list to ``want``, in their safe order."""
    have = {table: cols for (d, table), cols in grants.columns.items() if d == db}
    whole = sorted(table for (d, table) in grants.tables if d == db)
    out = []
    for table in sorted(
        want
    ):  # 1. what is missing, where no table grant is there to strip it again
        if table in whole:
            continue
        add = [c for c in want[table] if c not in have.get(table, set())]
        if add:
            out.append(grant_columns(user, db, table, add))
    for table in whole:  # 2. a table grant goes (with its column grants: MySQL), the columns come back at once
        if NAME.match(table):
            out.append(revoke_table(user, db, table))
            if want.get(table):
                out.append(grant_columns(user, db, table, want[table]))
    for table in sorted(have):  # 3. what is extra: secret now, dropped, renamed
        if table in whole or not NAME.match(table):
            continue
        extra = sorted(
            c
            for c in have[table]
            if c not in set(want.get(table, ())) and NAME.match(c)
        )
        if extra:
            out.append(revoke_columns(user, db, table, extra))
    if db in grants.dbs:  # 4. a database grant last: until here it kept the reads going
        out.append(revoke_database(user, db))
    return out


def plan_outside(user, listed, grants):
    """The statements that take away the user's grants on product databases outside its list."""
    out = []
    if grants.global_select:
        out.append(revoke_global(user))
    for db in sorted(grants.dbs):
        if db not in listed and db not in SYSTEM and NAME.match(db):
            out.append(revoke_database(user, db))
    for db, table in sorted(grants.tables):
        if (
            db not in listed
            and db not in SYSTEM
            and NAME.match(db)
            and NAME.match(table)
        ):
            out.append(revoke_table(user, db, table))
    for (db, table), cols in sorted(grants.columns.items()):
        if db in listed or db in SYSTEM or not (NAME.match(db) and NAME.match(table)):
            continue
        plain = sorted(c for c in cols if NAME.match(c))
        if plain:
            out.append(revoke_columns(user, db, table, plain))
    return out


def violations(user, listed, schemas, grants, hidden):
    """What breaks the rule in the user's grants: [line, …]; a database whose schema was not read is not judged."""
    found = []
    if grants.global_select:
        found.append("%s: SELECT on *.*" % user)
    for db in sorted(grants.dbs):
        if db not in KEEP_DB.get(user, ()):
            found.append("%s: SELECT on the whole database %s" % (user, db))
    for db, table in sorted(grants.tables):
        found.append("%s: SELECT on the whole table %s.%s" % (user, db, table))
    for (db, table), cols in sorted(grants.columns.items()):
        if db not in listed:
            found.append(
                "%s: %s.%s: columns of a database outside the list: %s"
                % (user, db, table, " ".join(sorted(cols)))
            )
            continue
        secret = sorted(c for c in cols if is_secret(db, table, c, hidden))
        if secret:
            found.append(
                "%s: %s.%s: SECRET columns granted: %s"
                % (user, db, table, " ".join(secret))
            )
        schema = schemas.get(db)
        if schema is not None:
            stale = sorted(c for c in cols if c not in schema.get(table, ()))
            if stale:
                found.append(
                    "%s: %s.%s: grants of columns that are gone: %s"
                    % (user, db, table, " ".join(stale))
                )
    for db in listed:
        schema = schemas.get(db)
        if schema is None:
            continue
        want, _, _ = wanted(db, schema, hidden)
        for table in sorted(want):
            missing = [
                c
                for c in want[table]
                if c not in grants.columns.get((db, table), set())
            ]
            if missing:
                found.append(
                    "%s: %s.%s: %d columns not granted"
                    % (user, db, table, len(missing))
                )
    return found


class Run(object):
    """One run over MySQL: reads, statements, what it saw and did."""

    def __init__(self, mysql, out, err):
        self.mysql = mysql
        self.out = out
        self.err = err
        self.failed = False

    def error(self, line):
        self.failed = True
        self.err.write("agent-db-grants: %s\n" % line)

    def query(self, sql):
        """The rows of one read (tab-separated), or None when MySQL refused it."""
        code, stdout, stderr = self.mysql(["-N", "-B", "-e", sql], None)
        if code != 0:
            self.error("MySQL: %s" % (stderr.strip() or "exit code %d" % code))
            return None
        return [line.split("\t") for line in stdout.splitlines() if line]

    def grants(self):
        """{user: Grants} of both users, or None when a read failed."""
        users = "', '".join(USERS)
        where = "Host='localhost' AND User IN ('%s')" % users
        rows = [
            self.query("SELECT User, Select_priv FROM mysql.user WHERE %s" % where),
            self.query(
                "SELECT User, Db FROM mysql.db WHERE %s AND Select_priv='Y'" % where
            ),
            self.query(
                "SELECT User, Db, Table_name FROM mysql.tables_priv WHERE %s "
                "AND FIND_IN_SET('Select', Table_priv)" % where
            ),
            self.query(
                "SELECT User, Db, Table_name, Column_name FROM mysql.columns_priv WHERE %s "
                "AND FIND_IN_SET('Select', Column_priv)" % where
            ),
        ]
        if any(r is None for r in rows):
            return None
        found = {user: Grants() for user in USERS}
        for row in rows[0]:
            if len(row) == 2 and row[0] in found:
                found[row[0]].exists = True
                found[row[0]].global_select = row[1] == "Y"
        for row in rows[1]:
            if len(row) == 2 and row[0] in found:
                found[row[0]].dbs.add(row[1])
        for row in rows[2]:
            if len(row) == 3 and row[0] in found:
                found[row[0]].tables.add((row[1], row[2]))
        for row in rows[3]:
            if len(row) == 4 and row[0] in found:
                found[row[0]].columns.setdefault((row[1], row[2]), set()).add(row[3])
        return found

    def schemas(self, dbs):
        """{db: {table: [columns in their order]} or None (missing, unreadable)}."""
        present = self.query("SELECT schema_name FROM information_schema.schemata")
        present = None if present is None else {row[0] for row in present}
        found = {}
        for db in dbs:
            if present is None:
                found[db] = None
                continue
            if db not in present:
                self.error("no database %s: its grants stay as they are" % db)
                found[db] = None
                continue
            rows = self.query(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema='%s' ORDER BY table_name, ordinal_position" % db
            )
            if rows is None:
                self.error("database %s not read: its grants stay as they are" % db)
                found[db] = None
                continue
            tables = {}
            for row in rows:
                if len(row) == 2:
                    tables.setdefault(row[0], []).append(row[1])
            found[db] = tables
        return found

    def execute(self, label, statements):
        """One batch of statements; a statement MySQL refuses does not stop the next ones (--force)."""
        if not statements:
            return
        sql = "SET SESSION lock_wait_timeout=10;\n" + "\n".join(statements) + "\n"
        code, _, stderr = self.mysql(["--force"], sql)
        if code != 0:
            self.error("%s: %s" % (label, stderr.strip() or "exit code %d" % code))


def run_mysql(args, stdin):
    """(exit code, stdout, stderr) of the mysql client as MySQL's root (debian.cnf), on a fixed PATH."""
    try:
        proc = subprocess.run(
            list(MYSQL) + list(args),
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=TIMEOUT,
            env={"PATH": SAFE_PATH, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return proc.returncode, proc.stdout, proc.stderr


def main(argv, mysql=run_mysql, out=None, err=None, config=CONFIG, lock=LOCK):
    out = out or sys.stdout
    err = err or sys.stderr
    verb = argv[0] if argv else ""
    if (
        verb not in ("apply", "check", "plan")
        or argv[1:] not in ([], ["--verbose"])
        or (argv[1:] and verb != "apply")
    ):
        err.write("usage: agent-db-grants apply [--verbose] | check | plan\n")
        return 2
    verbose = argv[1:] == ["--verbose"]
    try:
        conf = load_config(config)
    except ConfigError as exc:
        err.write("agent-db-grants: %s\n" % exc)
        return 2
    started = time.time()
    with open(lock, "a") as handle:
        fcntl.flock(
            handle.fileno(), fcntl.LOCK_EX
        )  # the timer and target_setup.sh never run it at once
        run = Run(mysql, out, err)
        users = conf["users"]
        hidden = conf["hidden"]
        dbs = sorted({db for listed in users.values() for db in listed})
        schemas = run.schemas(dbs)
        grants = run.grants()
        if grants is None:
            return 1  # nothing is known of the grants: nothing changes
        for user in sorted(users):
            if not grants[user].exists:
                run.error("no MySQL user %s@localhost" % user)
        if verb != "check":
            batches = []
            for user in sorted(users):
                if not grants[user].exists:
                    continue
                for db in users[user]:
                    if schemas[db] is None:
                        continue
                    want, secret, skipped = wanted(db, schemas[db], hidden)
                    batches.append(
                        (
                            "%s %s" % (user, db),
                            plan_database(user, db, want, grants[user]),
                        )
                    )
                    for table in skipped:
                        err.write(
                            "agent-db-grants: %s %s.%s skipped: a name that is not plain\n"
                            % (user, db, table)
                        )
                    if verbose:
                        for table in sorted(secret):
                            out.write(
                                "%s %s.%s hidden: %s\n"
                                % (user, db, table, " ".join(secret[table]))
                            )
                batches.append(
                    (
                        "%s outside its list" % user,
                        plan_outside(user, set(users[user]), grants[user]),
                    )
                )
            if verb == "plan":
                for _, statements in batches:
                    for line in statements:
                        out.write(line + "\n")
                return 1 if run.failed else 0
            changed = False
            for label, statements in batches:
                if statements:
                    changed = True
                    out.write("%s: %d statements\n" % (label, len(statements)))
                    run.execute(label, statements)
            if changed:
                grants = run.grants()
                if grants is None:
                    return 1
        found = []
        for user in sorted(users):
            if grants[user].exists:
                found.extend(
                    violations(user, set(users[user]), schemas, grants[user], hidden)
                )
        for line in found:
            err.write("agent-db-grants: violation: %s\n" % line)
        if verb == "check" or verbose:
            counts = ", ".join(
                "%s %d columns"
                % (user, sum(len(c) for c in grants[user].columns.values()))
                for user in sorted(users)
            )
            out.write(
                "%s: %s in %s (%.1f s)\n"
                % (
                    "violations: %d" % len(found) if found else "ok",
                    counts or "no users",
                    " ".join(dbs) or "no databases",
                    time.time() - started,
                )
            )
        return 1 if found or run.failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
