"""Opt-in local recurring discovery and private notifications. No email delivery."""

import argparse
import json
import os
import time
from datetime import date
from pathlib import Path

import search
import tracker
import workflow


def tick(args):
    profile = json.loads(args.profile.read_text(encoding="utf8"))
    today = date.today()
    with tracker.connect(args.db) as db:
        known = {r["url"] for r in db.execute("SELECT url FROM jobs")}
    argv = [str(args.profile), "--db", str(args.db), "--out", str(args.out / "latest")]
    for field in ("board", "jobs", "cities", "vectors"):
        values = getattr(args, field)
        for value in values if isinstance(values, list) else [values] if values else []:
            argv.extend(["--" + field, str(value)])
    failed = search.main(argv)
    with tracker.connect(args.db) as db:
        new = [r for r in tracker.records(db) if r["url"] not in known]
        if new:
            alert = [
                dict(id=r["id"], title=r["title"], company=r["company"], url=r["url"])
                for r in new
            ]
            search.write_private(
                args.out / f"new-{time.time_ns()}.json",
                json.dumps(alert, ensure_ascii=False, indent=2),
            )
            print(f"{len(new)} new vacancies. See private notifications.", flush=True)
        if args.batch_days and not failed:
            last = db.execute("SELECT day FROM runs WHERE name='workflow'").fetchone()
            if (
                not last
                or (today - date.fromisoformat(last[0])).days >= args.batch_days
            ):
                report = workflow.run(db, profile)
                search.write_private(
                    args.out / f"batch-{today}.json",
                    json.dumps(report, ensure_ascii=False, indent=2),
                )
                db.execute(
                    "INSERT OR REPLACE INTO runs VALUES('workflow',?)",
                    (today.isoformat(),),
                )
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path)
    parser.add_argument("--db", type=Path, default=Path("private/career.sqlite"))
    parser.add_argument("--out", type=Path, default=Path("private/notices"))
    parser.add_argument("--jobs", action="append", default=[])
    parser.add_argument("--board", action="append", default=[])
    parser.add_argument("--cities")
    parser.add_argument("--vectors")
    parser.add_argument(
        "--every-hours", type=int, help="Stay running with this discovery interval"
    )
    parser.add_argument(
        "--batch-days",
        type=int,
        help="Generate a consolidated local review at this cadence",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not (args.jobs or args.board) or any(
        n is not None and n < 1 for n in (args.every_hours, args.batch_days)
    ):
        parser.error("Provide sources and positive intervals")
    if args.dry_run:
        print(
            f"{len(args.jobs)} imports, {len(args.board)} boards, hours={args.every_hours}, batch days={args.batch_days}. No requests or writes."
        )
        return 0
    while True:
        try:
            code = tick(args)
        except (OSError, ValueError, SystemExit) as exc:
            print("Discovery failed:", exc, flush=True)
            code = 2
        if not args.every_hours:
            return code
        time.sleep(args.every_hours * 3600)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        pass
