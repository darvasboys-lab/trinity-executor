"""Explicit, private runtime setup. No credentials or databases are created."""
import argparse
import os
import re
from pathlib import Path



def private_directory(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink: {path}")
    path.mkdir(mode=0o700, exist_ok=True)
    if not path.is_dir() or path.is_symlink():
        raise ValueError(f"Not a real directory: {path}")
    st = path.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PermissionError(f"Directory must be owner-only: {path}")


def initialize(root: Path, users: tuple[str, ...]) -> None:
    if not users or len(set(users)) != len(users) or any(not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", user) for user in users):
        raise ValueError("Provide distinct valid local account aliases")
    # The parent (normally ~/Trinity) must already exist. Avoid changing
    # permissions on existing directories or writing into the strategy tree.
    root = root.expanduser().absolute()
    if root.name != "executor":
        raise ValueError("Runtime root must be named executor")
    if root.parent.is_symlink() or not root.parent.is_dir():
        raise ValueError("Runtime parent must be an existing real directory")
    private_directory(root)
    for name in ("users", "data", "keys", "backups"):
        private_directory(root / name)
    for user in users:
        private_directory(root / "users" / user)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home() / "Trinity" / "executor")
    parser.add_argument("--user", action="append", required=True, help="Local account alias; repeat for each account")
    args = parser.parse_args()
    initialize(args.root, tuple(args.user))
    print(f"Private runtime directories ready: {args.root}")

if __name__ == "__main__":
    main()
