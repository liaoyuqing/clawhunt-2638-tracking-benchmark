"""Cross-check archived logs against the generated report.

    python -m bench.verify

Exit code 0 means every formatted number in docs/bench-report.md has an
identical counterpart in docs/checks/bench-*.log, and every negative case
in the archived log passed.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from . import config, report


def parse_log_metrics(path: Path) -> dict:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.search(r"metric ([a-z0-9_]+)=(\S+)", line)
        if match:
            out[match.group(1)] = match.group(2)
    return out


def _table_rows(markdown: str) -> list[list[str]]:
    rows = []
    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        if set(stripped.replace("|", "").strip()) <= set("-: "):
            continue
        rows.append([cell.strip() for cell in stripped.strip("|").split("|")])
    return rows


def _numeric_rows(markdown: str, width: int) -> list[list[str]]:
    pattern = re.compile(r"^\d{1,3}(,\d{3})*$")
    return [row for row in _table_rows(markdown) if row and pattern.match(row[0]) and len(row) == width]


def compare(results: dict, markdown: str) -> list[dict]:
    checks: list[dict] = []
    for item in results["sizes"]:
        size = item["size"]
        written = parse_log_metrics(config.CHECKS_DIR / ("bench-" + str(size) + ".log"))
        for name, key, digits in report.MAIN_COLUMNS + report.DETAIL_COLUMNS:
            checks.append(
                {
                    "size": size,
                    "column": name,
                    "key": key,
                    "log": written.get(key),
                    "report": report.fmt(item["metrics"][key], digits),
                    "pass": written.get(key) == report.fmt(item["metrics"][key], digits),
                }
            )

    main_rows = _numeric_rows(markdown, len(report.MAIN_COLUMNS) + 1)
    detail_rows = _numeric_rows(markdown, len(report.DETAIL_COLUMNS) + 1)
    shard_rows = _numeric_rows(markdown, len(report.SHARD_COLUMNS) + 1)
    sizes = [item["size"] for item in results["sizes"]]
    for index, size in enumerate(sizes):
        metrics = results["sizes"][index]["metrics"]
        for offset, (name, key, digits) in enumerate(report.MAIN_COLUMNS, start=1):
            cell = main_rows[index][offset] if index < len(main_rows) else None
            checks.append(
                {
                    "size": size,
                    "column": "table:" + name,
                    "key": key,
                    "log": cell,
                    "report": report.fmt(metrics[key], digits),
                    "pass": cell == report.fmt(metrics[key], digits),
                }
            )
        for offset, (name, key, digits) in enumerate(report.DETAIL_COLUMNS, start=1):
            cell = detail_rows[index][offset] if index < len(detail_rows) else None
            checks.append(
                {
                    "size": size,
                    "column": "detail:" + name,
                    "key": key,
                    "log": cell,
                    "report": report.fmt(metrics[key], digits),
                    "pass": cell == report.fmt(metrics[key], digits),
                }
            )
        for offset, (name, key, digits) in enumerate(report.SHARD_COLUMNS, start=1):
            cell = shard_rows[index][offset] if index < len(shard_rows) else None
            checks.append(
                {
                    "size": size,
                    "column": "shard:" + name,
                    "key": key,
                    "log": cell,
                    "report": report.fmt(metrics[key], digits),
                    "pass": cell == report.fmt(metrics[key], digits),
                }
            )
    return checks


def negative_summary() -> tuple[int, int]:
    path = config.CHECKS_DIR / "bench-negative.log"
    if not path.exists():
        return (0, 0)
    text = path.read_text(encoding="utf-8")
    passed = len(re.findall(r" case .* result=pass", text))
    failed = len(re.findall(r" case .* result=fail", text))
    return passed, failed


def main(argv: list[str] | None = None) -> int:
    metrics_path = config.CHECKS_DIR / "metrics.json"
    report_path = config.DOCS_DIR / "bench-report.md"
    if not metrics_path.exists():
        print("missing docs/checks/metrics.json, run python -m bench.run first")
        return 2
    if not report_path.exists():
        print("missing docs/bench-report.md, run python -m bench.run first")
        return 2
    results = json.loads(metrics_path.read_text(encoding="utf-8"))
    markdown = report_path.read_text(encoding="utf-8")
    checks = compare(results, markdown)
    failed = [item for item in checks if not item["pass"]]
    passed, bad_cases = negative_summary()

    lines = [
        "verify_report generated_at=" + results["generated_at"],
        "compared_pairs=" + str(len(checks)) + " matched=" + str(len(checks) - len(failed))
        + " mismatched=" + str(len(failed)),
        "negative_cases_passed=" + str(passed) + " failed=" + str(bad_cases),
    ]
    for item in failed:
        lines.append(
            "MISMATCH size=" + str(item["size"]) + " column=" + item["column"]
            + " log=" + str(item["log"]) + " report=" + str(item["report"])
        )
    ok = not failed and bad_cases == 0 and passed > 0
    lines.append("RESULT: " + ("PASS" if ok else "FAIL"))
    text = "\n".join(lines) + "\n"
    (config.CHECKS_DIR / "verify-report.log").write_text(text, encoding="utf-8")
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
