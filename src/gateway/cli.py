"""Admin commands.

python -m gateway.cli create-key --name my-app
"""

import argparse
import asyncio

from .auth import create_api_key
from .config import Settings
from .db import init_db, make_engine, make_sessionmaker


async def _create_key(name: str) -> None:
    engine = make_engine(Settings().database_url)
    await init_db(engine)
    raw = await create_api_key(make_sessionmaker(engine), name)
    await engine.dispose()
    print(f"Created key '{name}'. Save it now, it won't be shown again:\n\n  {raw}\n")


def main() -> None:
    parser = argparse.ArgumentParser(prog="gateway")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-key", help="Create a gateway API key")
    create.add_argument("--name", required=True)
    args = parser.parse_args()

    if args.command == "create-key":
        asyncio.run(_create_key(args.name))


if __name__ == "__main__":
    main()
