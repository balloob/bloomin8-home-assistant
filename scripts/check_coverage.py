"""Check the Home Assistant quality scale coverage thresholds."""

import json
from pathlib import Path
import sys


failures = []
report = json.load(sys.stdin)["files"]
for path in sorted(Path("custom_components/bloomin8_eink_canvas").rglob("*.py")):
    if path.as_posix() not in report:
        failures.append(f"{path} is missing from the coverage report")
        continue
    stats = report[path.as_posix()]["summary"]
    covered = stats["covered_lines"]
    total = stats["num_statements"]
    if covered * 100 <= total * 95:
        failures.append(f"{path} has {covered}/{total} statements covered. More than 95% is required.")
    if path.name == "config_flow.py" and (stats["missing_lines"] or stats["missing_branches"]):
        failures.append(f"{path} requires full statement and branch coverage.")

if failures:
    sys.exit("\n".join(failures))
