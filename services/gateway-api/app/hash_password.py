"""Print an argon2 hash for ANALYST_PASSWORD_HASH / MANAGER_PASSWORD_HASH.

    uv run python -m app.hash_password      # prompts; the password is never echoed or stored
"""

from getpass import getpass

from app.auth import hash_password


def main() -> None:
    first = getpass("Password: ")
    if len(first) < 12:
        raise SystemExit("use at least 12 characters")
    if getpass("Again: ") != first:
        raise SystemExit("passwords do not match")
    print(hash_password(first))


if __name__ == "__main__":
    main()
