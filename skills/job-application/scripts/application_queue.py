"""Derive the next application task from current private state. No delivery code."""

import json
from datetime import date

import candidate
import materials
import tracker

CATEGORIES = ("autonomous", "assisted", "manual")
WAITING = {
    "awaiting_authentication": "Sign in on the employer site",
    "awaiting_user_information": "Supply the missing information",
    "upload_blocked": "Resolve the upload issue",
    "documents_prepared": "Review the packet and approve the exact batch",
}


def classify(db, row, facts=None):
    """Return the next task and, only for a ready item, its in-memory packet."""
    status = row["status"]
    app = row["application"]
    if (
        status in tracker.INACTIVE
        or status in ("discovered", "reviewed")
        or app.get("submitted_on")
    ):
        return None, None
    if row.get("deadline") and date.fromisoformat(row["deadline"]) < date.today():
        return None, None

    def task(category, action, detail="", packet=None):
        return dict(category=category, action=action, detail=detail), packet

    private = tracker.application(db, row["id"])
    workflow = private.get("workflow", {})
    if workflow.get("stage") in ("sent", "uncertain"):
        return task("manual", "Verify the employer receipt before any retry")
    portal = app.get("portal", {})
    if portal:
        if portal["stage"] == "review":
            return task("manual", "Review the prepared form")
        if portal["stage"] == "authentication":
            return task("assisted", "Sign in to the employer portal")
        if portal["stage"] == "information":
            return task(
                "assisted",
                "Check required fields",
                " · ".join(portal.get("missing", [])),
            )
        return task("assisted", "Check the portal session")
    if workflow.get("stage") in (
        "information",
        "authentication",
        "manual",
    ) and workflow.get("questions"):
        return task(
            "manual" if workflow["stage"] == "manual" else "assisted",
            "Review outstanding questions",
            " · ".join(workflow["questions"]),
        )
    if private.get("email_review", {}).get("stage") in ("prepared", "deferred") or (
        row.get("email_required") and workflow.get("stage") == "simulated"
    ):
        return task("assisted", "Review the application email separately")
    if facts and facts.get("mode") == "research":
        return task("manual", "Research only")
    if app.get("manual_task"):
        return task("manual", "Complete the personal step", app["manual_task"])
    if row.get("conflicts") or "Above hours limit" in row["checks"]:
        return task(
            "manual",
            "Decide whether to pursue this conflict",
            (row.get("conflicts") or row["checks"])[0],
        )
    if app.get("permission_needed"):
        return task("assisted", "Grant or decline permission", app["permission_needed"])
    if app.get("blockers"):
        return task("assisted", "Resolve the blocker", " · ".join(app["blockers"]))
    if status in ("approved", "documents_prepared"):
        retained = tracker.application(db, row["id"]).get("materials", [])
        latest = retained[-1]["packet"] if retained else None
        if (
            not latest
            or any(row.get(k) != v for k, v in latest["listing"].items())
            or latest.get("pay") != app.get("salary_expectation")
        ):
            return task("assisted", "Review changes and prepare a fresh packet")
    if status in WAITING:
        return task("assisted", WAITING[status], app.get("next_action", ""))
    if status == "approved":
        return task("manual", "Verify the approved materials and submit personally")
    if any(
        event["status"] in ("approved", "documents_prepared")
        for event in row["history"]
    ):
        return task("assisted", "Review the existing packet before replacing it")
    if row["checks"]:
        return task("assisted", "Clarify the listing requirements", row["checks"][0])
    if not facts:
        return task("assisted", "Provide a confirmed facts file")
    try:
        packet = candidate.local_packet(db, row, facts)
    except ValueError as error:
        return task("assisted", "Check the candidate evidence", str(error))
    if facts.get("mode") in ("assisted", "batch"):
        return task(
            "assisted", "Review the prepared application in the selected workflow"
        )
    for field in ("pay", "availability"):
        value = packet[field]
        if not isinstance(value, str) or not value.strip():
            return task("assisted", "Complete the packet field", field)
    if not isinstance(packet["answers"], dict):
        return task("assisted", "Complete the packet field", "answers")
    return task("autonomous", "Prepare a local packet for review", packet=packet)


def entries(db, facts=None, prepare=None):
    """Re-evaluate under a write lock before creating any packets."""
    if prepare is not None:
        if not facts:
            raise ValueError("--prepare requires --facts")
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
    groups = {name: [] for name in CATEGORIES}
    if not db.in_transaction:
        db.execute("BEGIN")
    rows = tracker.records(db)
    rows.sort(key=lambda row: (row.get("deadline") or "9999-12-31", row["id"]))
    for row in rows:
        task, packet = classify(db, row, facts)
        if not task:
            continue
        entry = {
            key: row.get(key)
            for key in ("id", "company", "title", "url", "deadline", "status")
        }
        entry.update(task)
        if prepare is not None and packet:
            prepare.mkdir(mode=0o700, parents=True, exist_ok=True)
            target = prepare / f"application-{row['id']}.json"
            try:
                with target.open("x", encoding="utf8") as out:
                    json.dump(packet, out, ensure_ascii=False, indent=2)
            except FileExistsError:
                entry.update(
                    category="assisted",
                    action="Inspect the existing output file",
                    detail=str(target),
                )
            else:
                materials.retain(db, packet, target, "documents_prepared")
                entry.update(
                    status="documents_prepared",
                    category="assisted",
                    action=WAITING["documents_prepared"],
                    detail=str(target),
                )
        groups[entry["category"]].append(entry)
    return groups
