"""CLI entrypoint for ``python3 -m lgwd.checker``."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from .config import DEFAULT_CONFIG_PATH, DEFAULT_LOCK_PATH, DEFAULT_SOCKET_PATH
from .runner import run_once


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LLMGateway availability checker")
    parser.add_argument(
        "--config",
        default=os.environ.get("LGWD_CHECKER_CONFIG", DEFAULT_CONFIG_PATH),
    )
    parser.add_argument(
        "--socket",
        default=os.environ.get("LGWD_AVAILABILITY_SOCKET", DEFAULT_SOCKET_PATH),
    )
    parser.add_argument(
        "--lock-file",
        default=os.environ.get("LGWD_CHECKER_LOCK", DEFAULT_LOCK_PATH),
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(message)s",
        stream=sys.stderr,
    )
    return run_once(
        config_path=args.config,
        socket_path=args.socket,
        lock_path=args.lock_file,
    )


if __name__ == "__main__":
    raise SystemExit(main())
