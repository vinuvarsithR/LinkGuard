"""LinkGuard's accounts from the command line, for whoever runs the LinkGuard computer. It is the way back in when the only
admin forgot their password and email is not set up.

  python -m team.cli people                      who has an account
  python -m team.cli link EMAIL                  make a link for choosing a new password
  python -m team.cli admin EMAIL [--name NAME]   make this person an admin, with a new account if they have none
  python -m team.cli logins-off                  delete all accounts (scans, schedules and connections stay)

It works while LinkGuard is running. In Docker:  docker exec -it CONTAINER python -m team.cli people
"""
from __future__ import annotations

import argparse
import sys

from .common import Problem, clean_email, iso, plural


def _link(team, port: int, token: str, until: float) -> str:
    return (f"Open this link in a browser and choose a password. It works once, until {iso(until)}:\n"
            f"{team.public_url() or f'http://localhost:{port}'}/?invite={token}")


def people(team, args, port: int):
    for u in team.accounts.list():
        state = "switched off" if u["disabled"] else "active" if u["password"] else "invited, has not joined yet"
        print(f"{u['email']:40} {u['role']:9} {state:28} {u['name']}")
    if not team.accounts.any():
        print("There are no accounts.")


def link(team, args, port: int):
    u = team.accounts.by_email(clean_email(args.email))
    if not u:
        raise Problem(f"{args.email} has no account. See all accounts with: python -m team.cli people")
    token, until = team.accounts.new_link(u["id"])
    team.db.log("Command line", "user.link", f"Made a link for {u['name']} to choose a password")
    print(_link(team, port, token, until))


def admin(team, args, port: int):
    email = clean_email(args.email)
    u = team.accounts.by_email(email)
    if u:
        u = team.accounts.update(u["id"], role="admin", disabled=False)
        print(f"{u['name']} is an admin now.")
    else:
        u, *_ = team.accounts.add(args.name or email.split("@")[0], email, "admin")
        print(f"Made an admin account for {email}.")
    team.db.log("Command line", "user.role", f"Made {u['name']} ({email}) an admin")
    if not u["password"]:
        print(_link(team, port, *team.accounts.new_link(u["id"])))


def logins_off(team, args, port: int):
    n = len(team.accounts.list())
    if not n:
        raise Problem("There are no accounts.")
    if not args.yes and input(f"This deletes {plural(n, 'account')}. Type yes to go on: ").strip().lower() != "yes":
        raise Problem("Nothing was changed.")
    team.db.run("DELETE FROM users")
    team.db.log("Command line", "user.removed", f"Deleted all accounts ({n})")
    print("All accounts are deleted.")
    if team.gate.login_required():
        print("This server still needs a login, because other computers can reach it. Start LinkGuard again: its console then "
              "shows a code for making the first admin account.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m team.cli", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(required=True, metavar="COMMAND")
    for do, name in ((people, "people"), (link, "link"), (admin, "admin"), (logins_off, "logins-off")):
        p = sub.add_parser(name)
        p.set_defaults(do=do)
        if do in (link, admin):
            p.add_argument("email")
        if do is admin:
            p.add_argument("--name", default="")
        if do is logins_off:
            p.add_argument("--yes", action="store_true", help="do not ask")
    args = ap.parse_args(argv)
    import server                      # knows the settings and where the workspace is
    try:
        args.do(server.team, args, server.PORT)
    except Problem as e:
        print(e.detail, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
