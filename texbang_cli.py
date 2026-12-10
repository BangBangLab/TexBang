#!/usr/bin/env python3
"""TexBang administrative CLI: initialize admin, mint email invites, inspect users, backup DB."""

from __future__ import annotations

import argparse
import getpass
from pathlib import Path
import sys
import time
from urllib.parse import quote

from texbang.auth_service import AuthError, DEFAULT_INVITE_TTL_HOURS
from texbang.container import get_context
from texbang.paths import backups_dir


def _cmd_init_admin(args: argparse.Namespace) -> int:
    ctx = get_context()
    email = args.email or input("Admin email: ").strip()
    name = args.name or input("Display name: ").strip()
    password = args.password
    if not password:
        password = getpass.getpass("Password (at least 8 chars): ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            print("Error: passwords do not match.", file=sys.stderr)
            return 1
    try:
        user = ctx.auth.bootstrap_admin(email, name, password)
    except AuthError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Created admin {user.display_name} <{user.email}> (id={user.id})")
    return 0


def _cmd_invite(args: argparse.Namespace) -> int:
    ctx = get_context()
    try:
        raw_token, invite = ctx.auth.create_invite(
            args.email, role=args.role, ttl_hours=args.ttl_hours
        )
    except AuthError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    path = f"/register?token={quote(raw_token, safe='')}"
    base = (args.base_url or "http://127.0.0.1:8450").rstrip("/")
    print(f"Invited {invite.email} as {invite.role} (expires in {args.ttl_hours}h)")
    print(f"Registration URL: {base}{path}")
    return 0


def _cmd_list_users(_args: argparse.Namespace) -> int:
    ctx = get_context()
    users = ctx.auth.list_users()
    if not users:
        print("No users registered yet. Run `init-admin` first.")
        return 0
    for user in users:
        print(f"{user.id}  {user.role:6s}  {user.status:8s}  {user.email:32s}  {user.display_name}")
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    ctx = get_context()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    dest = Path(args.output) if args.output else (backups_dir() / f"texbang-{stamp}.db")
    written = ctx.db.backup_to(dest)
    print(f"Backup written to {written}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="texbang", description="TexBang lab administration CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-admin", help="Create the initial lab administrator account")
    p_init.add_argument("--email", default="")
    p_init.add_argument("--name", default="")
    p_init.add_argument("--password", default="")
    p_init.set_defaults(func=_cmd_init_admin)

    p_inv = sub.add_parser("invite", help="Generate a one-time email-bound registration link")
    p_inv.add_argument("--email", required=True)
    p_inv.add_argument("--role", choices=("member", "admin"), default="member")
    p_inv.add_argument("--ttl-hours", type=int, default=DEFAULT_INVITE_TTL_HOURS)
    p_inv.add_argument("--base-url", default="http://127.0.0.1:8450")
    p_inv.set_defaults(func=_cmd_invite)

    p_ls = sub.add_parser("list-users", help="List registered lab users")
    p_ls.set_defaults(func=_cmd_list_users)

    p_bk = sub.add_parser("backup", help="Create an online SQLite database backup")
    p_bk.add_argument("--output", default="")
    p_bk.set_defaults(func=_cmd_backup)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
