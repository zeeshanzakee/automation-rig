"""Owner-only, central usage. UTC day of latest attempt state. Writes to stdout only."""
import argparse
import csv
import json
import sys

from engine.observability import central_observability, _METRICS, _AGENTS
from engine.registry import ROOT


def daily_report(root=ROOT, *, days=7, agent=None):
    if agent is not None and agent not in _AGENTS | {"unattributed"}:
        raise ValueError("unknown_agent")
    data = central_observability(root, days=days)
    metadata = {k: data[k] for k in ("usage_status", "from_utc", "through_utc", "event_watermark")}
    metadata["window_conflicts_excluded"] = data["conflicting_attempts"]
    rows = []
    for day in data["daily"]:
        entries = [("all", day["overall"]), *sorted(day["agents"].items())]
        for name, group in entries:
            if agent is not None and name != agent:
                continue
            row = dict(day_utc=day["day_utc"], agent=name)
            for key in ("attempts", "succeeded", "failed", "incomplete", "unpaired_terminal",
                        "subscription_attempts", "unknown_cost_attempts"):
                row[key] = group[key]
            for field, metric in group["metrics"].items():
                row[field + "_known"] = metric["known_total"]
                row[field + "_missing"] = metric["unknown_attempts"]
            row["cost_by_currency"] = group["cost_by_currency"]
            rows.append(row)
    return dict(**metadata, rows=rows)


def write_csv(report, stream):
    meta = {k: v for k, v in report.items() if k != "rows"}
    fields = [*meta, "day_utc", "agent", "attempts", "succeeded", "failed", "incomplete", "unpaired_terminal",
              "subscription_attempts", "unknown_cost_attempts",
              *(m + s for m in _METRICS for s in ("_known", "_missing")), "cost_by_currency"]
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    if not report["rows"]:
        writer.writerow(meta)
    for row in report["rows"]:
        writer.writerow({**meta, **row, "cost_by_currency": json.dumps(row["cost_by_currency"], sort_keys=True)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", default=7, type=int)
    parser.add_argument("--agent", choices=sorted(_AGENTS | {"unattributed"}))
    parser.add_argument("--format", choices=("json", "csv"), default="json")
    args = parser.parse_args()
    report = daily_report(days=args.days, agent=args.agent)
    if args.format == "csv":
        write_csv(report, sys.stdout)
    else:
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
