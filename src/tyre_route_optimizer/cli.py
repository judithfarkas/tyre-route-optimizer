"""Command-line entry point; the offline demo never imports the web server."""

import argparse
import json
from pathlib import Path

DEFAULT_PORT = 8765


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Plan tyre collection routes with capacity and daily time limits. "
        "Without options, the planner opens in your web browser."
    )
    parser.add_argument(
        "--demo", action="store_true", help="run the synthetic offline example without an API key"
    )
    parser.add_argument(
        "--output", type=Path, help="write demo route JSON to this file instead of standard output"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"port for the local web interface (default {DEFAULT_PORT})",
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="start the web interface without opening it"
    )
    args = parser.parse_args(argv)
    if args.output and not args.demo:
        parser.error("--output is available with --demo")
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if args.demo:
        from .demo import run_demo

        try:
            text = json.dumps(run_demo(), indent=2) + "\n"
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(text, encoding="utf-8")
            else:
                print(text, end="")
        except (ValueError, OSError) as error:
            parser.error(str(error))
        return 0
    from .server import serve

    return serve(port=args.port, open_browser=not args.no_browser)
