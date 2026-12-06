"""Command-line entry point; the offline demo never imports the GUI."""

import argparse
import json
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Plan tyre collection routes with capacity and daily time limits."
    )
    parser.add_argument(
        "--demo", action="store_true", help="run the synthetic offline example without an API key"
    )
    parser.add_argument(
        "--output", type=Path, help="write demo route JSON to this file instead of standard output"
    )
    args = parser.parse_args(argv)
    if args.output and not args.demo:
        parser.error("--output is available with --demo")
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
    try:
        from .gui import run_gui
    except ImportError:
        parser.error('The desktop interface needs the GUI extra: pip install -e ".[gui]"')
    return run_gui()
