"""Re-render the report from the archived metrics without re-running anything.

    python -m bench.render

The benchmark writes docs/checks/metrics.json once; this module rebuilds
docs/bench-report.md and docs/bench-report.html from it, so extra archived
evidence (for example the tuning runs under docs/checks/tune-*.log) can be
folded into the report without repeating the measurement.
"""

from __future__ import annotations

import json
import sys

from . import config, report


def main(argv: list[str] | None = None) -> int:
    metrics_path = config.CHECKS_DIR / "metrics.json"
    if not metrics_path.exists():
        print("missing docs/checks/metrics.json, run python -m bench.run first")
        return 2
    results = json.loads(metrics_path.read_text(encoding="utf-8"))
    markdown = report.build_markdown(results)
    config.DOCS_DIR.mkdir(parents=True, exist_ok=True)
    (config.DOCS_DIR / "bench-report.md").write_text(markdown, encoding="utf-8")
    (config.DOCS_DIR / "bench-report.html").write_text(report.build_html(results, markdown), encoding="utf-8")
    print("report re-rendered: docs/bench-report.md, docs/bench-report.html")
    print("evidence folded from: docs/checks/metrics.json and docs/checks/tune-*.log")
    return 0


if __name__ == "__main__":
    sys.exit(main())
