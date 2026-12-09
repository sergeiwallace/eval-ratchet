#!/usr/bin/env python3
"""A fake judge model for tests: reads the prompt on stdin and prints one JSON reply.

--verdict V      always reply V (pass, fail, first or second)
--prefer TEXT    pairwise: pick the response holding TEXT; pointwise: pass when it holds TEXT
--cost X         the reply's cost_usd (default 0.0001); --no-cost leaves it out
--log PATH       append each prompt received to PATH as one JSON string per line
--garbage        print something that is not JSON
"""

from __future__ import annotations

import argparse
import json
import re
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verdict")
    ap.add_argument("--prefer")
    ap.add_argument("--cost", type=float, default=0.0001)
    ap.add_argument("--no-cost", action="store_true")
    ap.add_argument("--log")
    ap.add_argument("--garbage", action="store_true")
    args = ap.parse_args()
    prompt = sys.stdin.read()
    if args.log:
        with open(args.log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(prompt) + "\n")
    if args.garbage:
        print("the response looks fine to me")
        return 0
    verdict = args.verdict
    if args.prefer is not None:
        blocks = re.findall(r"Response(?: \d)?:\n<<<\n(.*?)\n>>>", prompt, re.DOTALL)
        if len(blocks) == 2:
            verdict = "first" if args.prefer in blocks[0] else "second"
        else:
            verdict = "pass" if blocks and args.prefer in blocks[0] else "fail"
    reply: dict[str, object] = {"verdict": verdict}
    if not args.no_cost:
        reply["cost_usd"] = args.cost
    print(json.dumps(reply))
    return 0


if __name__ == "__main__":
    sys.exit(main())
