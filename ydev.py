"""Factorio mod checks for one trusted source tree at a time."""
import argparse
import json
import os
from pathlib import Path
import sys
from checks import fast, metadata, read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("level", choices=("fast", "data", "integration"))
    parser.add_argument("project", type=Path, help="repository root or mod directory")
    parser.add_argument("--suite", type=Path, help="trusted JSON test plan")
    parser.add_argument("--strict", action="store_true", help="fail on warnings, including legacy shutdown")
    parser.add_argument("--game", default=os.getenv("FACTORIO_ROOT"), help="Factorio installation root")
    parser.add_argument("--pool", type=Path, action="append", default=[], help="trusted dependency directory")
    parser.add_argument("--case", help="select a single named game profile")
    parser.add_argument("--keep", action="store_true", help="retain successful profiles and raw dumps")
    parser.add_argument("--mcp", default=os.getenv("FACTORIO_MCP"), help="factorio_mcp checkout")
    parser.add_argument("--node", default=os.getenv("FACTORIO_NODE", "node"))
    parser.add_argument("--timeout", type=int, default=180, help="seconds per game startup")
    args = parser.parse_args()
    root = args.project.resolve()
    src = root if (root / "info.json").exists() else root / "mod"
    info = metadata(src)
    suite = json.loads(read(args.suite)) if args.suite else {}
    if suite.get("mod", info["name"]) != info["name"]:
        parser.error("suite targets a different mod")
    if unknown := suite.keys() - {"mod", "tests", "fixtures", "overlay", "exclude", "cases"}:
        parser.error(f"unknown suite fields: {unknown}")
    if args.level == "fast":
        if args.case:
            parser.error("--case is for game levels")
        fast(root, src, info, suite, args.strict)
    else:
        from lab import run_case
        if not args.game or (args.level == "integration" and not args.mcp):
            parser.error("game levels require --game, integration also requires --mcp")
        cases = suite.get("cases", {"base": {}})
        if not cases or (args.case and args.case not in cases):
            parser.error(f"expected a case from {list(cases)}")
        for name, case in cases.items():
            if not args.case or args.case == name:
                print("RUN", name, flush=True)
                run_case(root, src, info, suite, case, args)
                print("PASS", name)
    print("PASS", args.level, info["name"])


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"FAIL {error}", file=sys.stderr)
        sys.exit(1)
