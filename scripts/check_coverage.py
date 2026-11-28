"""Enforce the separately requested core line and branch coverage thresholds."""

import json
import sys
from pathlib import Path

totals = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["totals"]
line = 100 * totals["covered_lines"] / max(1, totals["num_statements"])
branch = 100 * totals["covered_branches"] / max(1, totals["num_branches"])
print(f"Core line coverage: {line:.2f}% (required 90%)")
print(f"Core branch coverage: {branch:.2f}% (required 80%)")
raise SystemExit(0 if line >= 90 and branch >= 80 else 1)
