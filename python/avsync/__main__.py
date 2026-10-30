"""CLI used by the panel: python -m avsync --master A1 < sequence.json
                          python -m avsync --link-plan < {"seq", "cameraGroups", "recorderIds"}

Writes one JSON object per line to stdout: {"progress": ...} lines while
working, then a final {"result": ...} or {"error": ...}.
"""
import argparse
import json
import sys
import traceback

from .engine import analyze
from .linkplan import plan_links


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--master", help="master track id, e.g. A1 or V1")
    ap.add_argument("--link-plan", action="store_true", help="plan linking synced recorder audio")
    ap.add_argument("--input", help="sequence JSON file (default: stdin)")
    args = ap.parse_args()

    def emit(obj):
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()

    try:
        data = json.load(open(args.input) if args.input else sys.stdin)
        if args.link_plan:
            emit({"result": plan_links(data["seq"], data["cameraGroups"], data["recorderIds"])})
            return
        if not args.master:
            ap.error("--master is required")
        seq = data
        result = analyze(seq, args.master, lambda msg, done, total: emit(
            {"progress": {"message": msg, "done": done, "total": total}}))
        emit({"result": result})
    except Exception as e:
        emit({"error": str(e), "trace": traceback.format_exc()})
        sys.exit(1)


if __name__ == "__main__":
    main()
