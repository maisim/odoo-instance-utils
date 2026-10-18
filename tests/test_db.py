"""Tests for the ``db`` verbs: argv builders, database inspection, and the CLI."""

from __future__ import annotations

import json
from types import SimpleNamespace

from click.testing import CliRunner

from odoo_instance_utils import db
from odoo_instance_utils.cli.cli_db import db_group

# ── argv builders ─────────────────────────────────────────────────────────


def test_backup_argv_includes_the_filestore_by_default():
    """Attachments travel with the database: a report rendering needs them."""
    assert db.backup_argv("acme_prod", "/tmp/a.zip") == [
        "click-odoo-backupdb",
        "--format",
        "zip",
        "--filestore",
        "acme_prod",
        "/tmp/a.zip",
    ]


def test_backup_argv_can_omit_the_filestore():
    argv = db.backup_argv("acme_prod", "/tmp/a.zip", filestore=False)
    assert "--no-filestore" in argv
    assert "--filestore" not in argv


def test_backup_argv_forwards_the_config():
    argv = db.backup_argv("d", "/tmp/a.zip", config="/etc/odoo/odoo.conf")
    assert argv[argv.index("-c") + 1] == "/etc/odoo/odoo.conf"


def test_drop_argv_is_idempotent():
    assert db.drop_argv("acme_dev") == ["click-odoo-dropdb", "--if-exists", "acme_dev"]


def test_restore_argv_neutralizes_a_copy_by_default():
    argv = db.restore_argv("acme_dev", "/tmp/a.zip")
    assert argv[0] == "click-odoo-restoredb"
    assert "--neutralize" in argv
    assert "--copy" in argv
    assert argv[-2:] == ["acme_dev", "/tmp/a.zip"]


def test_restore_argv_can_skip_neutralization():
    assert "--neutralize" not in db.restore_argv("d", "s", neutralize=False)


# ── database inspection, against a fake environment ───────────────────────


class _RecordSet(list):
    def mapped(self, field):
        return [getattr(record, field) for record in self]

    def __getattr__(self, name):
        # An Odoo recordset of one record proxies field access to that record.
        if len(self) == 1:
            return getattr(self[0], name)
        raise AttributeError(name)


class _Model:
    """Just enough of an Odoo model to answer ``search`` on one field."""

    def __init__(self, records):
        self._records = records

    def search(self, domain, limit=None):
        field, _operator, value = domain[0]
        hits = [record for record in self._records if getattr(record, field) == value]
        return _RecordSet(hits[:limit] if limit else hits)


class _Cursor:
    def __init__(self, dbname, server_version):
        self.dbname = dbname
        self._server_version = server_version

    def execute(self, query):
        assert query == "SHOW server_version"

    def fetchone(self):
        return (self._server_version,)

    def commit(self):
        return None


class _Params:
    def __init__(self, value):
        self._value = value

    def sudo(self):
        return self

    def get_param(self, key):
        assert key == "database.is_neutralized"
        return self._value

    def commit(self):
        return None


class _Users:
    _fields = {"login": None, "password": None, "totp_secret": None}


class _Admin:
    def __init__(self):
        self.login = "admin"
        self.written = {}

    def write(self, values):
        self.written.update(values)


class _Env:
    """A subscriptable stand-in for an Odoo environment."""

    def __init__(self, *, neutralized, totp):
        self.cr = _Cursor("acme_prod", "15.4")
        self.admin = _Admin()
        self._modules = _Model(
            [
                SimpleNamespace(name="base", state="installed", latest_version="16.0"),
                SimpleNamespace(name="sale_management", state="installed", latest_version="16.0"),
                SimpleNamespace(name="crm", state="uninstalled", latest_version="16.0"),
            ]
        )
        self._crons = _Model(
            [
                SimpleNamespace(name="base.autovacuum_job", active=True),
                SimpleNamespace(name="sale.send_pending", active=False),
            ]
        )
        self._neutralized = neutralized
        fields = dict(_Users._fields)
        if not totp:
            fields.pop("totp_secret")
        self._users = SimpleNamespace(_fields=fields)

    def __getitem__(self, name):
        return {
            "ir.module.module": self._modules,
            "ir.cron": self._crons,
            "ir.config_parameter": _Params(self._neutralized),
            "res.users": self._users,
        }[name]

    def ref(self, xmlid):
        assert xmlid == "base.user_admin"
        return self.admin


def _fake_env(*, neutralized="True", totp=True):
    return _Env(neutralized=neutralized, totp=totp)


def test_database_info_reads_versions_modules_and_crons():
    info = db.database_info(_fake_env())

    assert info["database"] == "acme_prod"
    assert info["server_version"] == "15.4"
    assert info["base_version"] == "16.0"
    assert info["is_neutralized"] is True
    assert info["installed_modules"] == ["base", "sale_management"]
    assert info["active_crons"] == ["base.autovacuum_job"]


def test_database_info_reads_the_neutralized_flag_as_a_string():
    """``get_param`` returns a string, and ``"False"`` is truthy in Python."""
    assert db.database_info(_fake_env(neutralized="False"))["is_neutralized"] is False
    assert db.database_info(_fake_env(neutralized=None))["is_neutralized"] is False


def test_reset_admin_password_writes_the_password_and_clears_totp():
    env = _fake_env()
    assert db.reset_admin_password(env, "s3cret") == "admin"
    assert env.admin.written == {"password": "s3cret", "totp_secret": False}


def test_reset_admin_password_skips_totp_when_the_field_is_absent():
    env = _fake_env(totp=False)
    db.reset_admin_password(env, "s3cret")
    assert env.admin.written == {"password": "s3cret"}


# ── CLI ───────────────────────────────────────────────────────────────────


def test_backup_runs_the_tool_with_the_filestore(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    monkeypatch.setattr("odoo_instance_utils.cli.cli_db._run", calls.append)

    result = CliRunner().invoke(db_group, ["backup", "acme_prod", str(tmp_path / "a.zip")])

    assert result.exit_code == 0
    assert calls == [db.backup_argv("acme_prod", str(tmp_path / "a.zip"))]


def test_restore_drops_only_when_asked(monkeypatch, tmp_path):
    calls: list[list[str]] = []
    monkeypatch.setattr("odoo_instance_utils.cli.cli_db._run", calls.append)
    archive = tmp_path / "a.zip"
    archive.write_bytes(b"zip")

    # Without --force, an existing database stops the restore: the tool refuses.
    CliRunner().invoke(db_group, ["restore", "acme_dev", str(archive)])
    assert calls == [db.restore_argv("acme_dev", str(archive))]

    calls.clear()
    CliRunner().invoke(db_group, ["restore", "acme_dev", str(archive), "--force"])
    assert calls == [db.drop_argv("acme_dev"), db.restore_argv("acme_dev", str(archive))]


def test_info_prints_json(monkeypatch):
    monkeypatch.setattr("odoo_instance_utils.cli.cli_db._require_odoo", lambda ctx: None)
    monkeypatch.setattr(
        "odoo_instance_utils.cli.cli_db.database_info", lambda env: {"database": "acme_prod"}
    )

    result = CliRunner().invoke(db_group, ["info"], obj={"odoo_env": object()})

    assert result.exit_code == 0
    assert json.loads(result.output) == {"database": "acme_prod"}


def test_reset_admin_takes_the_password_from_the_environment(monkeypatch):
    seen: dict[str, str] = {}
    monkeypatch.setattr("odoo_instance_utils.cli.cli_db._require_odoo", lambda ctx: None)
    monkeypatch.setattr(
        "odoo_instance_utils.cli.cli_db.reset_admin_password",
        lambda env, password: seen.update(password=password) or "admin",
    )
    monkeypatch.setenv("ADMIN_PASSWORD", "s3cret")

    result = CliRunner().invoke(db_group, ["reset-admin"], obj={"odoo_env": object()})

    assert result.exit_code == 0
    assert seen["password"] == "s3cret"
    assert "s3cret" not in result.output


def test_reset_admin_refuses_a_missing_environment_variable(monkeypatch):
    monkeypatch.setattr("odoo_instance_utils.cli.cli_db._require_odoo", lambda ctx: None)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)

    result = CliRunner().invoke(db_group, ["reset-admin"], obj={"odoo_env": object()})

    assert result.exit_code != 0
    assert "ADMIN_PASSWORD is not set" in result.output


def test_a_missing_tool_is_reported_by_name(monkeypatch):
    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr("odoo_instance_utils.cli.cli_db.subprocess.run", missing)

    result = CliRunner().invoke(db_group, ["backup", "acme_prod", "/tmp/a.zip"])

    assert result.exit_code != 0
    assert "click-odoo-backupdb is not installed" in result.output
    assert "click-odoo-contrib" in result.output
