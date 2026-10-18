"""
``odoo-instance db`` — database backups, restores and inspection.

The commands here are unit verbs that work on one database: nothing about
environments, transports or archives belongs in them. The higher layers wrap
them — ``pyinfra-odoo`` as operations, ``odoo-foundry`` for the orchestration.
"""

from __future__ import annotations

import json
import os
import subprocess

import click

from odoo_instance_utils.cli._guards import require_odoo as _require_odoo
from odoo_instance_utils.db import (
    backup_argv,
    database_info,
    drop_argv,
    reset_admin_password,
    restore_argv,
)


@click.group("db")
def db_group():
    """Database backup, restore and inspection."""
    pass


def _run(argv: list[str]) -> None:
    """Run one of the ``click-odoo-contrib`` tools and let its output through.

    + argv: the command to run, as built by :mod:`odoo_instance_utils.db`.

    Output is not captured: these tools report progress on a dump or a restore
    that can take minutes, and swallowing it would leave the operator blind.
    """
    try:
        subprocess.run(argv, check=True)
    except FileNotFoundError as exc:
        raise click.ClickException(
            f"{argv[0]} is not installed; it comes with click-odoo-contrib"
        ) from exc
    except subprocess.CalledProcessError as exc:
        raise click.ClickException(f"{argv[0]} failed with exit code {exc.returncode}") from exc


@db_group.command("backup")
@click.argument("database")
@click.argument("destination", type=click.Path(dir_okay=False))
@click.option(
    "--no-filestore",
    is_flag=True,
    default=False,
    help="Dump the database only, leaving attachments behind",
)
@click.option(
    "--config",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Odoo configuration file, when the tool cannot find one by itself",
)
def backup_database(database, destination, no_filestore, config):
    """Write a zip backup of DATABASE, filestore included, to DESTINATION."""
    _run(
        backup_argv(
            database,
            destination,
            config=config,
            filestore=not no_filestore,
        )
    )


@db_group.command("restore")
@click.argument("database")
@click.argument("source", type=click.Path(exists=True))
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Drop an existing DATABASE first, filestore included; without it, an existing database stops the restore",
)
@click.option(
    "--no-neutralize",
    is_flag=True,
    default=False,
    help="Leave outgoing mail and scheduled actions enabled - a copy of production never should",
)
@click.option(
    "--config",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Odoo configuration file, when the tool cannot find one by itself",
)
def restore_database(database, source, force, no_neutralize, config):
    """Replace DATABASE with the backup in SOURCE, filestore included."""
    if force:
        _run(drop_argv(database, config=config))
    _run(
        restore_argv(
            database,
            source,
            config=config,
            neutralize=not no_neutralize,
        )
    )


@db_group.command("info")
@click.pass_context
def database_status(ctx):
    """Print what Odoo knows about the connected database, as JSON."""
    _require_odoo(ctx)
    info = database_info(ctx.obj["odoo_env"])
    click.echo(json.dumps(info, indent=2, sort_keys=True))


@db_group.command("reset-admin")
@click.option(
    "--password-env",
    default="ADMIN_PASSWORD",
    show_default=True,
    help="Environment variable holding the password to set; never an argument, so it stays out of the process list and the shell history",
)
@click.pass_context
def reset_admin(ctx, password_env):
    """Set the admin password from the environment, and clear its TOTP."""
    _require_odoo(ctx)
    password = os.environ.get(password_env)
    if not password:
        raise click.ClickException(f"{password_env} is not set")
    login = reset_admin_password(ctx.obj["odoo_env"], password)
    click.echo(f"admin password reset for {login!r}")
