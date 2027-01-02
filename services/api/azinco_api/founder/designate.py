"""Name the one Founder account. Run by the operator with the schema owner's credentials:

    docker compose ... run --rm migrate python -m azinco_api.founder.designate --email <address>

The account must exist, be confirmed and have MFA switched on. A second designation is refused
unless `--replace` is given. Replacing the Founder removes the stored records: they are bound to
the earlier account and could not be decrypted by the new one.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from azinco_api.core.config import get_settings


class DesignationError(RuntimeError):
    pass


async def designate(email: str, *, replace: bool = False) -> None:
    engine = create_async_engine(get_settings().database_url(migrator=True))
    try:
        async with engine.begin() as c:
            user = (
                (
                    await c.execute(
                        text(
                            "SELECT id, status::text AS status, mfa_enabled "
                            "FROM app.auth_find_user(:e)"
                        ),
                        {"e": email},
                    )
                )
                .mappings()
                .one_or_none()
            )
            if user is None or user["status"] != "active":
                raise DesignationError("no active account with this e-mail address")
            if not user["mfa_enabled"]:
                raise DesignationError("this account must switch on MFA first")
            current = await c.scalar(text("SELECT user_id FROM app.founder FOR UPDATE"))
            if current == user["id"]:
                return
            if current is not None:
                if not replace:
                    raise DesignationError("a Founder is already designated (see --replace)")
                await c.execute(text("DELETE FROM app.founder_records"))
                await c.execute(text("DELETE FROM app.founder"))
            await c.execute(
                text("INSERT INTO app.founder (user_id) VALUES (:u)"), {"u": user["id"]}
            )
            await c.execute(
                text(
                    "SELECT audit.append_event(NULL, 'system', NULL, 'founder.designated', "
                    "'user', CAST(:u AS text), NULL, '{}'::jsonb)"
                ),
                {"u": str(user["id"])},
            )
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Designate the Founder account.")
    p.add_argument("--email", required=True)
    p.add_argument("--replace", action="store_true", help="also deletes the stored records")
    args = p.parse_args(argv)
    try:
        asyncio.run(designate(args.email, replace=args.replace))
    except DesignationError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    print("Founder account designated.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
