from __future__ import annotations

import argparse
import os
import sys

from .solver import TurnstileError, TurnstileSolver, solve


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="turnstile-solve",
        description="Cloudflare Turnstile token solver",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("TS_BASE_URL"),
        help="site origin, e.g. https://example.com",
    )
    parser.add_argument(
        "--site-key",
        default=os.environ.get("TS_SITE_KEY"),
        help="turnstile sitekey",
    )
    parser.add_argument(
        "--web-page",
        default=None,
        help="page url hosting the widget (defaults to --base-url)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=False,
        help="run chrome headless (default: off)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=90.0,
        help="solve timeout in seconds (default: 90)",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=1,
        help="how many tokens to print (default: 1)",
    )
    parser.add_argument(
        "--keep-alive",
        action="store_true",
        help="reuse one warm browser for all tokens",
    )
    parser.add_argument(
        "--server",
        action="store_true",
        help="run http server instead of the cli",
    )
    parser.add_argument("--host", default="127.0.0.1", help="http server host")
    parser.add_argument("--port", type=int, default=8000, help="http server port")
    parser.add_argument("--debug", action="store_true", help="verbose logs")
    return parser


def run_cli(args: argparse.Namespace) -> int:
    if not args.base_url or not args.site_key:
        print("error: --base-url and --site-key are required", file=sys.stderr)
        return 2

    page_url = args.web_page or args.base_url

    if not args.keep_alive and args.count <= 1:
        try:
            token = solve(
                site_key=args.site_key,
                page_url=page_url,
                headless=args.headless,
                timeout=args.timeout,
            )
        except TurnstileError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(token)
        return 0

    solver = TurnstileSolver(
        site_key=args.site_key,
        page_url=page_url,
        headless=args.headless,
        timeout=args.timeout,
        debug=args.debug,
    )
    try:
        solver.start()
        for index in range(args.count):
            try:
                token = solver.get_token()
            except TurnstileError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            print(token, flush=True)
            if args.debug:
                print(f"[{index}] len={len(token)}", file=sys.stderr, flush=True)
    finally:
        solver.stop()
    return 0


def run_server(args: argparse.Namespace) -> int:
    import importlib
    import pathlib

    import uvicorn

    root = pathlib.Path(__file__).resolve().parent.parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    app = importlib.import_module("server").app
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.server:
        return run_server(args)
    return run_cli(args)


if __name__ == "__main__":
    raise SystemExit(main())
