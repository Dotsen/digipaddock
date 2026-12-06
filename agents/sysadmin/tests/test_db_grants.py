"""agent-db-grants — per-column SELECT of agent_ro and agent_data on every non-secret column (KD-9620)."""

import importlib.util
import io
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from gate import agent_db_grants as grants

SOURCE = Path(grants.__file__)

STATEMENT = re.compile(
    r"(?P<verb>GRANT|REVOKE) SELECT(?: \((?P<cols>[^)]*)\))? ON (?P<obj>\*\.\*|`(?P<db>\w+)`\.(?:\*|`(?P<table>\w+)`))"
    r" (?:TO|FROM) '(?P<user>\w+)'@'localhost';\Z"
)


class FakeMySQL:
    """The grant tables of MySQL 8 as far as the helper reads and changes them, with MySQL's own rules."""

    def __init__(self, schemas, users=("agent_ro", "agent_data")):
        self.schemas = schemas  # {db: {table: [columns]}}
        self.users = {user: False for user in users}  # user: global SELECT
        self.dbs = set()  # (user, db)
        self.tables = set()  # (user, db, table)
        self.columns = set()  # (user, db, table, column)
        self.executed = []
        self.unreadable = set()  # databases whose information_schema read fails

    def __call__(self, args, stdin):
        if args[:3] == ["-N", "-B", "-e"]:
            return self.read(args[3])
        assert args == ["--force"]
        errors = []
        for line in stdin.splitlines():
            if line.startswith("SET SESSION"):
                continue
            self.executed.append(line)
            error = self.change(line)
            if error:
                errors.append(error)
        return (1 if errors else 0), "", "\n".join(errors)

    def read(self, sql):
        rows = []
        if "information_schema.schemata" in sql:
            rows = [[db] for db in self.schemas]
        elif "information_schema.columns" in sql:
            db = re.search(r"table_schema='(\w+)'", sql).group(1)
            if db in self.unreadable:
                return 1, "", "ERROR 1030 (HY000): Got error from storage engine"
            rows = [
                [t, c]
                for t in sorted(self.schemas.get(db, {}))
                for c in self.schemas[db][t]
            ]
        elif "FROM mysql.user" in sql:
            rows = [[u, "Y" if g else "N"] for u, g in self.users.items()]
        elif "FROM mysql.db" in sql:
            rows = [[u, d] for u, d in sorted(self.dbs)]
        elif "FROM mysql.tables_priv" in sql:
            rows = [[u, d, t] for u, d, t in sorted(self.tables)]
        elif "FROM mysql.columns_priv" in sql:
            rows = [[u, d, t, c] for u, d, t, c in sorted(self.columns)]
        else:
            raise AssertionError(sql)
        return 0, "".join("\t".join(r) + "\n" for r in rows), ""

    def change(self, line):
        m = STATEMENT.match(line)
        assert m, line
        user, db, table = m.group("user"), m.group("db"), m.group("table")
        cols = (
            [c.strip().strip("`") for c in m.group("cols").split(",")]
            if m.group("cols")
            else []
        )
        if m.group("verb") == "GRANT":
            assert cols and table, "the helper grants per column only: " + line
            if table not in self.schemas.get(db, {}):
                return "ERROR 1146 (42S02): Table '%s.%s' doesn't exist" % (db, table)
            if any(c not in self.schemas[db][table] for c in cols):
                return "ERROR 1054 (42S22): Unknown column"
            self.columns.update((user, db, table, c) for c in cols)
            return None
        if m.group("obj") == "*.*":
            self.users[user] = False
            return None
        if cols:
            if any((user, db, table, c) not in self.columns for c in cols):
                return "ERROR 1147 (42000): There is no such grant defined"
            self.columns.difference_update((user, db, table, c) for c in cols)
            return None
        if table:
            if (user, db, table) not in self.tables:
                return "ERROR 1147 (42000): There is no such grant defined"
            self.tables.discard((user, db, table))
            # MySQL: revoking a table privilege takes it from every column of the table too
            self.columns = {g for g in self.columns if g[:3] != (user, db, table)}
            return None
        if (user, db) not in self.dbs:
            return "ERROR 1141 (42000): There is no such grant defined"
        self.dbs.discard((user, db))
        return None

    def visible(self, user):
        return sorted((d, t, c) for u, d, t, c in self.columns if u == user)


def schemas():
    return {
        "shop": {
            "orders": ["id", "status", "total"],
            "users": ["id", "email", "password_hash", "api_token"],
            "push_subscriptions": ["id", "endpoint", "auth", "p256dh"],
            "proxies": ["id", "endpoint_url", "phone"],
        },
        "archive": {"old_orders": ["id", "total"]},
        "other": {"t": ["id"]},
    }


@pytest.fixture
def config(tmp_path):
    def write(users=None, hidden=()):
        path = tmp_path / "db-grants.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "users": users
                    or {"agent_data": ["shop", "archive"], "agent_ro": ["shop"]},
                    "hidden": list(hidden),
                }
            ),
            encoding="utf-8",
        )
        return str(path)

    return write


def run(mysql, config, verb="apply", *extra, lock=None):
    out, err = io.StringIO(), io.StringIO()
    code = grants.main(
        [verb, *extra],
        mysql=mysql,
        out=out,
        err=err,
        config=config,
        lock=lock or str(Path(config).with_name("lock")),
    )
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize(
    "column", ["auth", "AUTH", "password_hash", "api_token", "auth_key", "otp", "salt"]
)
def test_secret_columns_by_name_include_a_push_subscriptions_auth(column):
    assert grants.is_secret("db", "t", column, set())


@pytest.mark.parametrize(
    "column",
    ["author", "auth_method", "oauth_provider", "endpoint", "p256dh", "endpoint_url"],
)
def test_a_name_with_auth_inside_stays_visible(column):
    assert not grants.is_secret("db", "t", column, set())


def test_every_non_secret_column_is_granted_per_column_and_a_second_run_changes_nothing(
    config,
):
    mysql = FakeMySQL(schemas())
    path = config(hidden=["shop.proxies.phone"])
    code, out, err = run(mysql, path)
    assert code == 0, err
    assert mysql.visible("agent_data") == [
        ("archive", "old_orders", "id"),
        ("archive", "old_orders", "total"),
        ("shop", "orders", "id"),
        ("shop", "orders", "status"),
        ("shop", "orders", "total"),
        ("shop", "proxies", "endpoint_url"),
        ("shop", "proxies", "id"),
        ("shop", "push_subscriptions", "endpoint"),
        ("shop", "push_subscriptions", "id"),
        ("shop", "push_subscriptions", "p256dh"),
        ("shop", "users", "email"),
        ("shop", "users", "id"),
    ]
    assert [g[1:] for g in mysql.visible("agent_ro")] == [
        g[1:] for g in mysql.visible("agent_data") if g[0] == "shop"
    ]
    assert all(line.startswith("GRANT SELECT (") for line in mysql.executed)
    assert not mysql.tables and not mysql.dbs
    done = len(mysql.executed)
    code, out, err = run(mysql, path)
    assert (code, out, err) == (0, "", "")
    assert len(mysql.executed) == done  # an unchanged schema: not one GRANT or REVOKE
    assert run(mysql, path, "check")[0] == 0


def test_moving_from_table_grants_keeps_every_read_until_its_own_revoke(config):
    mysql = FakeMySQL(schemas())
    mysql.tables = {("agent_data", "shop", "orders"), ("agent_data", "shop", "users")}
    mysql.dbs = {("agent_data", "archive")}
    code, out, err = run(mysql, config(users={"agent_data": ["shop", "archive"]}))
    assert code == 0, err
    lines = mysql.executed
    first_revoke = next(i for i, line in enumerate(lines) if line.startswith("REVOKE"))
    # what had no table grant is granted before anything is revoked
    assert all(line.startswith("GRANT") for line in lines[:first_revoke])
    assert any("`push_subscriptions`" in line for line in lines[:first_revoke])
    # a table grant goes together with its column grants (MySQL), so its columns are granted the very next statement
    for table, cols in (
        ("orders", "`id`, `status`, `total`"),
        ("users", "`id`, `email`"),
    ):
        at = lines.index(
            "REVOKE SELECT ON `shop`.`%s` FROM 'agent_data'@'localhost';" % table
        )
        assert lines[
            at + 1
        ] == "GRANT SELECT (%s) ON `shop`.`%s` TO 'agent_data'@'localhost';" % (
            cols,
            table,
        )
    # the database grant goes after its columns are granted
    db_revoke = lines.index(
        "REVOKE SELECT ON `archive`.* FROM 'agent_data'@'localhost';"
    )
    assert db_revoke > lines.index(
        "GRANT SELECT (`id`, `total`) ON `archive`.`old_orders` TO 'agent_data'@'localhost';"
    )
    assert not mysql.tables and not mysql.dbs
    assert ("shop", "users", "api_token") not in mysql.visible("agent_data")
    assert (
        run(mysql, config(users={"agent_data": ["shop", "archive"]}), "check")[0] == 0
    )


def test_a_new_table_reads_at_the_next_run_and_its_secret_column_never(config):
    mysql = FakeMySQL(schemas())
    path = config()
    run(mysql, path)
    mysql.schemas["shop"]["visibility_orders"] = ["id", "store_id", "api_token"]
    code, out, err = run(mysql, path)
    assert code == 0, err
    assert mysql.executed[-2:] == [
        "GRANT SELECT (`id`, `store_id`) ON `shop`.`visibility_orders` TO 'agent_data'@'localhost';",
        "GRANT SELECT (`id`, `store_id`) ON `shop`.`visibility_orders` TO 'agent_ro'@'localhost';",
    ]
    assert ("shop", "visibility_orders", "api_token") not in mysql.visible("agent_data")
    # a column a migration adds: granted when its name is plain, never when it is a secret
    mysql.schemas["shop"]["orders"] += ["courier", "webhook_secret"]
    run(mysql, path)
    assert ("shop", "orders", "courier") in mysql.visible("agent_ro")
    assert ("shop", "orders", "webhook_secret") not in mysql.visible("agent_ro")


def test_what_became_secret_dropped_or_left_the_list_is_revoked(config):
    mysql = FakeMySQL(schemas())
    run(mysql, config())
    mysql.columns.add(
        ("agent_data", "other", "t", "id")
    )  # a database no longer in the list
    mysql.users["agent_data"] = True  # a global SELECT
    del mysql.schemas["shop"]["orders"]  # a dropped table
    mysql.schemas["shop"]["users"].remove("email")  # a dropped column
    code, out, err = run(mysql, config(hidden=["shop.proxies.phone"]))
    assert code == 0, err
    visible = mysql.visible("agent_data")
    assert not any(t == "orders" for _, t, _ in visible)
    assert ("shop", "users", "email") not in visible and (
        "shop",
        "proxies",
        "phone",
    ) not in visible
    assert not any(d == "other" for d, _, _ in visible)
    assert mysql.users["agent_data"] is False
    assert run(mysql, config(hidden=["shop.proxies.phone"]), "check")[0] == 0


def test_a_missing_or_unreadable_database_keeps_its_grants_and_fails_the_run(config):
    mysql = FakeMySQL(schemas())
    path = config()
    run(mysql, path)
    before = [g for g in mysql.visible("agent_data") if g[0] == "archive"]
    del mysql.schemas["archive"]
    mysql.schemas["shop"]["fresh"] = ["id"]
    code, out, err = run(mysql, path)
    assert code == 1 and "no database archive" in err
    assert [
        g for g in mysql.visible("agent_data") if g[0] == "archive"
    ] == before  # nothing taken away
    assert ("shop", "fresh", "id") in mysql.visible(
        "agent_data"
    )  # the other database went on
    mysql.schemas["archive"] = {"old_orders": ["id", "total"]}
    mysql.unreadable.add("shop")
    mysql.schemas["archive"]["new"] = ["id"]
    code, out, err = run(mysql, path)
    assert code == 1 and "database shop not read" in err
    assert ("archive", "new", "id") in mysql.visible("agent_data")
    assert ("shop", "fresh", "id") in mysql.visible("agent_data")


def test_a_statement_mysql_refuses_does_not_stop_the_other_databases(config):
    mysql = FakeMySQL(schemas())
    real = mysql.change

    def refuse_shop(line):
        return (
            "ERROR 1205 (HY000): Lock wait timeout exceeded"
            if "`shop`" in line
            else real(line)
        )

    mysql.change = refuse_shop
    code, out, err = run(mysql, config(users={"agent_data": ["shop", "archive"]}))
    assert code == 1 and "agent_data shop: ERROR 1205" in err
    assert ("archive", "old_orders", "id") in mysql.visible("agent_data")


def test_check_lists_what_breaks_the_rule_and_changes_nothing(config):
    mysql = FakeMySQL(schemas())
    path = config()
    run(mysql, path)
    mysql.columns.add(("agent_ro", "shop", "users", "api_token"))
    mysql.tables.add(("agent_data", "shop", "orders"))
    mysql.dbs.add(("agent_data", "mysql"))
    mysql.schemas["shop"]["fresh"] = ["id"]
    done = len(mysql.executed)
    code, out, err = run(mysql, path, "check")
    assert code == 1 and len(mysql.executed) == done
    assert "agent_ro: shop.users: SECRET columns granted: api_token" in err
    assert "agent_data: SELECT on the whole table shop.orders" in err
    assert "agent_data: SELECT on the whole database mysql" in err
    assert "agent_data: shop.fresh: 1 columns not granted" in err
    assert out.startswith("violations: ")


def test_agent_ro_keeps_its_performance_schema_and_the_system_schemas_are_not_touched(
    config,
):
    mysql = FakeMySQL(schemas())
    mysql.dbs.add(("agent_ro", "performance_schema"))
    path = config()
    code, out, err = run(mysql, path)
    assert code == 0, err
    assert ("agent_ro", "performance_schema") in mysql.dbs
    code, out, err = run(mysql, path, "check")
    assert code == 0 and out.startswith(
        "ok: agent_data 13 columns, agent_ro 11 columns in archive shop ("
    )


def test_plan_prints_the_statements_and_runs_none(config):
    mysql = FakeMySQL(schemas())
    code, out, err = run(mysql, config(), "plan")
    assert code == 0 and mysql.executed == [] and not mysql.columns
    assert (
        "GRANT SELECT (`id`, `email`) ON `shop`.`users` TO 'agent_ro'@'localhost';"
        in out.splitlines()
    )


def test_verbose_names_the_hidden_columns(config):
    mysql = FakeMySQL(schemas())
    code, out, err = run(mysql, config(), "apply", "--verbose")
    assert code == 0
    assert "agent_data shop.users hidden: password_hash api_token" in out
    assert "agent_data shop.push_subscriptions hidden: auth" in out


def test_a_user_that_is_not_there_fails_without_touching_the_other(config):
    mysql = FakeMySQL(schemas(), users=("agent_data",))
    code, out, err = run(mysql, config())
    assert code == 1 and "no MySQL user agent_ro@localhost" in err
    assert mysql.visible("agent_data") and not mysql.visible("agent_ro")


def test_a_table_with_a_name_that_is_not_plain_is_skipped(config):
    mysql = FakeMySQL({"shop": {"we`ird": ["id"], "ok": ["id"]}})
    code, out, err = run(mysql, config(users={"agent_data": ["shop"]}))
    assert "shop.we`ird skipped" in err
    assert mysql.visible("agent_data") == [("shop", "ok", "id")]


@pytest.mark.parametrize(
    "body",
    [
        "{",
        {"schema_version": 2, "users": {}},
        {"schema_version": 1, "users": {"root": ["shop"]}},
        {"schema_version": 1, "users": {"agent_data": ["sh op"]}},
        {"schema_version": 1, "users": {"agent_data": ["mysql"]}},
        {
            "schema_version": 1,
            "users": {"agent_data": ["shop"]},
            "hidden": ["shop.users"],
        },
    ],
)
def test_a_broken_list_runs_nothing(tmp_path, body):
    path = tmp_path / "db-grants.json"
    path.write_text(
        body if isinstance(body, str) else json.dumps(body), encoding="utf-8"
    )
    mysql = FakeMySQL(schemas())
    code, out, err = run(mysql, str(path))
    assert code == 2 and mysql.executed == []


def test_usage():
    assert grants.main(["grant"], mysql=None, out=io.StringIO(), err=io.StringIO()) == 2
    assert (
        grants.main(
            ["check", "--verbose"], mysql=None, out=io.StringIO(), err=io.StringIO()
        )
        == 2
    )


VERMIN = "import sys; from vermin.main import main; sys.argv[0] = 'vermin'; main()"


@pytest.mark.skipif(
    importlib.util.find_spec("vermin") is None,
    reason="vermin not installed (requirements-dev.txt)",
)
def test_the_helper_runs_on_python36():
    proc = subprocess.run(
        [sys.executable, "-c", VERMIN, "--no-tips", str(SOURCE)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    )
    match = re.search(r"Minimum required versions:.*?3\.(\d+)", proc.stdout)
    assert match and int(match.group(1)) <= 6, proc.stdout + proc.stderr
