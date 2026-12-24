"""One local SQLite workspace per candidate."""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone

STATES = (
    "discovered",
    "reviewed",
    "shortlisted",
    "documents_prepared",
    "approved",
    "awaiting_user_information",
    "awaiting_authentication",
    "upload_blocked",
    "submitted",
    "interview_scheduled",
    "rejected",
    "offer_received",
    "withdrawn",
    "dismissed",
)
PROTECTED = {"submitted", "approved", "documents_prepared"}
INACTIVE = {
    "submitted",
    "interview_scheduled",
    "rejected",
    "offer_received",
    "withdrawn",
    "dismissed",
    "confirmation_pending",
}
ALIASES = {"saved": "shortlisted", "new": "discovered"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError("Use a direct database path")
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        with db:
            tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            expected = {
                "jobs": ["id", "url", "listing", "status", "first_seen", "last_seen"],
                "events": ["job", "status", "at"],
                "runs": ["name", "day"],
                "applications": ["job", "data"],
                "approvals": ["digest", "content", "approved_at"],
            }
            if tables and (
                tables
                not in (
                    set(expected),
                    set(expected) - {"applications"},
                    set(expected) - {"applications", "approvals"},
                )
                or any(
                    [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
                    != expected[table]
                    for table in tables
                )
            ):
                raise ValueError("Not a Career Skills workspace")
            if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1, 2):
                raise ValueError("Unknown workspace version")
            db.executescript(
                """
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS applications(job INTEGER PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs(
                    id INTEGER PRIMARY KEY, url TEXT UNIQUE, listing TEXT, status TEXT,
                    first_seen TEXT, last_seen TEXT);
                CREATE TABLE IF NOT EXISTS events(
                    job INTEGER, status TEXT, at TEXT);
                CREATE TABLE IF NOT EXISTS runs(name TEXT PRIMARY KEY, day TEXT);
                CREATE TABLE IF NOT EXISTS approvals(
                    digest TEXT PRIMARY KEY, content TEXT, approved_at TEXT);
                UPDATE jobs SET status='discovered' WHERE status='new';
                UPDATE jobs SET status='shortlisted' WHERE status='saved';
                UPDATE jobs SET status='confirmation_pending' WHERE status='applied';
                PRAGMA user_version=2;
                COMMIT;
            """
            )
            yield db
    finally:
        db.close()


def ingest(db, rows, canonical):
    stamp = now()
    for row in rows:
        url = canonical(row["url"])
        listing = json.dumps(dict(row, url=url), ensure_ascii=False)
        cursor = db.execute(
            "INSERT OR IGNORE INTO jobs(url,listing,status,first_seen,last_seen) VALUES(?,?,'discovered',?,?)",
            (url, listing, stamp, stamp),
        )
        if cursor.rowcount:
            db.execute(
                "INSERT INTO events VALUES(?,'discovered',?)", (cursor.lastrowid, stamp)
            )
        else:
            db.execute(
                "UPDATE jobs SET listing=?,last_seen=? WHERE url=?",
                (listing, stamp, url),
            )
    states = {r["url"]: r["status"] for r in db.execute("SELECT url,status FROM jobs")}
    return [
        dict(row, status=states[canonical(row["url"])])
        for row in rows
        if states[canonical(row["url"])] not in INACTIVE
    ]


def application(db, job):
    row = db.execute("SELECT data FROM applications WHERE job=?", (job,)).fetchone()
    return json.loads(row[0]) if row else {}


def update(db, job, **fields):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    if (
        type(job) is not int
        or not db.execute("SELECT 1 FROM jobs WHERE id=?", (job,)).fetchone()
    ):
        raise ValueError("Unknown job ID")
    data = application(db, job)
    data.update(fields)
    db.execute(
        "INSERT OR REPLACE INTO applications VALUES(?,?)",
        (job, json.dumps(data, ensure_ascii=False)),
    )


def _record(db, job, status):
    if db.execute(
        "UPDATE jobs SET status=? WHERE id=? AND status<>?", (status, job, status)
    ).rowcount:
        db.execute("INSERT INTO events VALUES(?,?,?)", (job, status, now()))


def change(db, job, status):
    if not isinstance(status, str):
        raise ValueError("Invalid status")
    status = ALIASES.get(status, status)
    if status not in STATES or status in PROTECTED:
        raise ValueError(
            "Use draft, approve or confirm-submission for protected states"
        )
    update(db, job)
    _record(db, job, status)


def confirm(db, job, path, checked):
    """Require a human-inspected text receipt tied to this job. No provider calls."""
    if not checked:
        raise ValueError("Inspect the original confirmation before recording it")
    update(db, job)
    row = db.execute("SELECT url,status FROM jobs WHERE id=?", (job,)).fetchone()
    raw = path.read_bytes()
    receipt = json.loads(raw.decode("utf8"))
    if (
        not isinstance(receipt, dict)
        or receipt.get("url") != row["url"]
        or receipt.get("result") != "submitted"
    ):
        raise ValueError("Receipt must confirm submission for this exact vacancy URL")
    submitted = date.fromisoformat(receipt["submitted_on"])
    reference = receipt.get("confirmation_id")
    if (
        submitted > date.today()
        or not isinstance(reference, str)
        or not reference.strip()
    ):
        raise ValueError("Check submission date and employer confirmation ID")
    evidence = path.parent / receipt["evidence_file"]
    content = evidence.read_bytes()
    if evidence.resolve() == path.resolve() or reference.strip() not in content.decode(
        "utf8"
    ):
        raise ValueError("Confirmation ID missing from separate text evidence")
    proof = dict(
        confirmation_id=reference.strip(),
        evidence_sha256=hashlib.sha256(content).hexdigest(),
        evidence_file=str(evidence.resolve()),
        checked_at=now(),
    )
    if application(db, job).get("submission"):
        raise ValueError("A submission is already recorded")
    if db.execute(
        "SELECT 1 FROM applications WHERE data LIKE ?",
        ("%" + proof["evidence_sha256"] + "%",),
    ).fetchone():
        raise ValueError("Confirmation evidence already used")
    update(db, job, submitted_on=submitted.isoformat(), submission=proof, blockers=[])
    _record(db, job, "submitted")


def records(db, private=False):
    applications = {
        r["job"]: json.loads(r["data"])
        for r in db.execute("SELECT * FROM applications")
    }
    histories = {}
    for event in db.execute("SELECT * FROM events ORDER BY rowid"):
        histories.setdefault(event["job"], []).append(dict(event))
    return [
        dict(
            json.loads(row["listing"]),
            application={
                k: v
                for k, v in applications.get(row["id"], {}).items()
                if private
                or k
                in (
                    "next_action",
                    "blockers",
                    "submitted_on",
                    "salary_expectation",
                    "portal",
                    "manual_task",
                    "permission_needed",
                )
            },
            id=row["id"],
            status=row["status"],
            first_seen=row["first_seen"],
            last_seen=row["last_seen"],
            history=histories[row["id"]],
        )
        for row in db.execute("SELECT * FROM jobs ORDER BY last_seen DESC,id")
    ]
