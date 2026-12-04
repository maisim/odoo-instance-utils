"""
Database backup, restore and inspection.

The heavy lifting is delegated to ``click-odoo-contrib``, which ships
``click-odoo-backupdb``, ``click-odoo-dropdb`` and ``click-odoo-restoredb``:
reimplementing them would duplicate a maintained tool and drift from it. This
module builds their command lines, and reads what Odoo knows about a database
so callers never have to assemble the SQL themselves.

Nothing here reads or writes a file, and nothing runs a command: the builders
return argv lists that the caller executes, which is what keeps them testable
and lets ``pyinfra-odoo`` and ``odoo-foundry`` reuse them unchanged.
"""

from __future__ import annotations

from typing import Any


def _config_args(config: str | None) -> list[str]:
    """Return the ``-c`` pair for *config*, or nothing when it is unset."""
    return ["-c", str(config)] if config else []


def backup_argv(
    database: str,
    destination: str,
    *,
    config: str | None = None,
    filestore: bool = True,
) -> list[str]:
    """Build the ``click-odoo-backupdb`` command that writes *destination*.

    + database: name of the database to dump.
    + destination: path of the zip to write, on the machine running the command.
    + config: Odoo configuration file, when the tool cannot find one by itself.
    + filestore: include the filestore, so attachments travel with the database.
      A database restored without it has records pointing at files that are not
      there, which is exactly what breaks a report rendering.
    """
    argv = ["click-odoo-backupdb", "--format", "zip"]
    argv.append("--filestore" if filestore else "--no-filestore")
    argv += _config_args(config)
    argv += [database, str(destination)]
    return argv


def drop_argv(database: str, *, config: str | None = None) -> list[str]:
    """Build the ``click-odoo-dropdb`` command for *database*.

    + database: name of the database to drop.
    + config: Odoo configuration file, when the tool cannot find one by itself.

    ``--if-exists`` because a restore replaces a database that may not be there
    yet. Dropping is the only step that also removes the filestore: restoring
    over a leftover one nests the new filestore inside the old directory.
    """
    return ["click-odoo-dropdb", "--if-exists", *_config_args(config), database]


def restore_argv(
    database: str,
    source: str,
    *,
    config: str | None = None,
    neutralize: bool = True,
) -> list[str]:
    """Build the ``click-odoo-restoredb`` command restoring *source* into *database*.

    + database: name of the database to restore into.
    + source: path of the archive to restore, or a ``click-odoo-backupdb``
      folder.
    + config: Odoo configuration file, when the tool cannot find one by itself.
    + neutralize: run Odoo's neutralization afterwards. Keep it on unless the
      copy is meant to send mail and run scheduled actions, which a copy of
      production never is.

    ``--copy`` resets the database UUID, so the restored database is not the
    production database as far as Odoo is concerned.
    """
    argv = ["click-odoo-restoredb"]
    if neutralize:
        argv.append("--neutralize")
    argv.append("--copy")
    argv += _config_args(config)
    argv += [database, str(source)]
    return argv


def database_info(env: Any) -> dict[str, Any]:
    """Return what Odoo knows about the connected database, as JSON-able values.

    + env: a connected Odoo environment (``click_odoo``'s ``env``).

    This is both what an archive carries so a restore can refuse an
    incompatible one, and what proves a restore worked: a neutralized copy has
    its crons off and its flag set.
    """
    modules = env["ir.module.module"]
    installed = modules.search([("state", "=", "installed")])
    base = modules.search([("name", "=", "base")], limit=1)

    env.cr.execute("SHOW server_version")
    server_version = env.cr.fetchone()[0]

    # `get_param` returns a string: "False" is truthy in Python, so it is read
    # back rather than cast.
    neutralized = (
        env["ir.config_parameter"].sudo().get_param("database.is_neutralized") or ""
    ).lower() in ("1", "true")

    return {
        "database": env.cr.dbname,
        "server_version": server_version,
        "base_version": base.latest_version if base else None,
        "is_neutralized": neutralized,
        "installed_modules": sorted(installed.mapped("name")),
        "active_crons": sorted(env["ir.cron"].search([("active", "=", True)]).mapped("name")),
    }


def reset_admin_password(env: Any, password: str) -> str:
    """Set the admin password and clear its TOTP, returning the login.

    + env: a connected Odoo environment.
    + password: plaintext password to set. It is never logged nor returned.

    Both halves matter on a restored database. The password hash that comes
    with a production copy is production's, so the copy would not be reachable
    with the copy's own credentials; and an admin whose second factor belongs
    to someone else's phone locks the operator out of the very copy they made.
    """
    admin = env.ref("base.user_admin")
    values: dict[str, Any] = {"password": password}
    if "totp_secret" in env["res.users"]._fields:
        values["totp_secret"] = False
    admin.write(values)
    env.cr.commit()
    return admin.login
