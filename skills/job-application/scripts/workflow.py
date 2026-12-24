"""Local shortlist execution and a separate one-message application email gate."""

import hashlib
import json
import os
import re
import secrets
import smtplib
import ssl
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage

import candidate
import choices
import tracker


def digest(data):
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def overview(rows):
    submitted = [r for r in rows if r["application"].get("submitted_on")]

    def reached(row, states):
        return any(event["status"] in states for event in row["history"])

    responses = sum(
        reached(r, {"interview_scheduled", "rejected", "offer_received"})
        for r in submitted
    )
    pending = actions = 0
    for r in rows:
        app = r["application"]
        if r["status"] in tracker.INACTIVE or app.get("submitted_on"):
            continue
        stage = app.get("workflow", {}).get("stage")
        if r["status"] in ("discovered", "reviewed"):
            continue
        if app.get("portal") or app.get("email_review", {}).get("stage") in (
            "prepared",
            "deferred",
        ):
            actions += 1
        elif stage == "approval" or r["status"] == "documents_prepared":
            pending += 1
        elif (
            stage in ("manual", "authentication", "information", "uncertain", "sent")
            or app.get("blockers")
            or app.get("manual_task")
            or app.get("permission_needed")
            or r["status"]
            in (
                "awaiting_user_information",
                "awaiting_authentication",
                "upload_blocked",
                "approved",
            )
        ):
            actions += 1
    return dict(
        submitted=len(submitted),
        interviews=sum(reached(r, {"interview_scheduled"}) for r in rows),
        pending_approvals=pending,
        outstanding_actions=actions,
        response_rate=round(100 * responses / len(submitted), 1) if submitted else None,
    )


def address(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9._+%-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", value
    ):
        raise ValueError("Confirm a single delivery email address")
    return value


def send_email(message, config):
    """Only the reviewed public payload goes to an explicitly mapped recipient."""
    mail = EmailMessage()
    mail["From"] = address(config["sender"])
    mail["To"] = address(message["recipient"])
    for header in ("Cc", "Bcc"):
        if message.get(header.lower()):
            mail[header] = ", ".join(address(a) for a in message[header.lower()])
    mail["Subject"] = message["subject"]
    mail.set_content(message["body"])
    mail.add_attachment(
        message["cv"].encode("utf8"),
        maintype="text",
        subtype="plain",
        filename="CV.txt",
        params={"charset": "utf-8"},
    )
    with smtplib.SMTP_SSL(
        config["host"], 465, context=ssl.create_default_context(), timeout=20
    ) as server:
        server.login(config["username"], os.environ["CAREER_SMTP_PASSWORD"])
        if server.send_message(mail):
            raise RuntimeError("Delivery refused")


def public_payload(packet, recipient):
    answers = "\n".join(f"{q}\n{v}" for q, v in packet["answers"].items())
    body = "\n\n".join(x for x in (packet["body"], answers) if x)
    if "\n" in packet["subject"] or "\r" in packet["subject"]:
        raise ValueError("Check the subject for invalid characters")
    return dict(
        recipient=recipient, subject=packet["subject"], body=body, cv=packet["cv"]
    )


def allowed(row, policy, mode, live):
    if not live and mode != "autonomous":
        return
    if (
        not policy.get("expires")
        or date.fromisoformat(policy["expires"]) < date.today()
    ):
        raise ValueError("Renew the dated permission")
    if type(policy.get("max_per_day")) is not int or policy["max_per_day"] < 1:
        raise ValueError("Specify a positive daily limit")
    for key, value in (("companies", row["company"]), ("roles", row["title"])):
        if not isinstance(policy.get(key), list) or value not in policy[key]:
            raise ValueError("Outside approved " + key)
    if row["url"] not in policy.get("recipients", {}):
        raise ValueError("Confirm the employer route for this URL")
    if mode == "autonomous" and policy.get("autonomous") is not True:
        raise ValueError("Explicit autonomous permission required")
    if live and (
        policy.get("delivery") != "email" or policy.get("allow_email") is not True
    ):
        raise ValueError("No explicit email permission")


def inspect_job(db, row, profile, live):
    mode = profile.get("mode", "research")
    app = row["application"]
    previous = app.get("workflow", {})
    if mode == "research":
        return dict(
            stage="research", action=row.get("recommendation", "Review listing")
        )
    if previous.get("stage") in ("sent", "uncertain"):
        return previous
    if app.get("portal"):
        return dict(
            stage="manual",
            questions=["Review the portal session before considering another route"],
        )
    if any(
        event["status"] in ("submitted", "applied", "confirmation_pending")
        for event in row.get("history", [])
    ):
        return dict(
            stage="manual", questions=["Check past submission before reopening"]
        )
    if row.get("deadline") and date.fromisoformat(row["deadline"]) < date.today():
        return dict(stage="manual", questions=["Check the expired deadline"])
    stage, questions = candidate.concerns(row, profile)
    if questions:
        return dict(stage=stage, questions=questions)
    policy = profile["permissions"]
    allowed(row, policy, mode, live)
    recipient = policy.get("recipients", {}).get(row["url"], row["url"])
    if live:
        address(recipient)
        if "host_mail" in policy:
            host = policy["host_mail"]
            if (
                not isinstance(host, dict)
                or not isinstance(host.get("route"), str)
                or not host["route"].strip()
            ):
                raise ValueError("Confirm host account and route")
            address(host.get("sender"))
        elif not isinstance(policy.get("smtp"), dict):
            raise ValueError("Configure the sender and SMTP relay")
        else:
            address(policy["smtp"].get("sender"))
            if not policy["smtp"].get("host"):
                raise ValueError("Confirm SMTP relay")
        if not row.get("description"):
            raise ValueError("Verify the original vacancy description")
    packet, questions = candidate.tailor(db, row, profile)
    if questions:
        return dict(stage="information", questions=questions)
    message = public_payload(packet, recipient)
    listing = json.loads(
        db.execute("SELECT listing FROM jobs WHERE id=?", (row["id"],)).fetchone()[0]
    )
    scope = [
        mode,
        policy,
        packet["language"],
        packet["availability"],
        packet["pay"],
        packet["evidence"],
    ]
    fingerprint = digest([listing, scope, message, live])
    if (
        previous.get("stage") == "simulated"
        and previous.get("fingerprint") == fingerprint
    ):
        return previous
    return dict(
        stage="ready" if mode == "autonomous" else "approval",
        fingerprint=fingerprint,
        payload=message,
        language=packet["language"],
        editorial=packet["editorial"],
        answers=packet["answers"],
        pay=packet["pay"],
        availability=packet["availability"],
        evidence=packet["evidence"],
    )


def email(
    db, profile, job, approve=None, reject=None, defer=None, batch=None, *, adapter=None
):
    """An attempted decision consumes its review even if current policy refuses it."""
    try:
        return _email(db, profile, job, approve, reject, defer, batch, adapter=adapter)
    except ValueError:
        previous = tracker.application(db, job).get("email_review", {})
        if previous.get("token") and previous["token"] in (approve, reject, defer):
            tracker.update(db, job, email_review=dict(stage="invalidated"))
            db.commit()
        raise


def _email(
    db, profile, job, approve, reject, defer, batch, preview_only=False, adapter=None
):
    """One exact application email. Batch selection never enters this gate."""
    profile = dict(profile, _active_batch=batch)
    candidate.validate(profile)
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    rows = tracker.records(db, private=True)
    row = next((r for r in rows if r["id"] == job), None)
    if (
        not row
        or row["status"] != "shortlisted"
        or profile.get("mode", "research") == "research"
    ):
        raise ValueError("Select one active shortlisted application")
    app = row["application"]
    if app.get("submitted_on") or app.get("workflow", {}).get("stage") in (
        "sent",
        "uncertain",
    ):
        raise ValueError("Check previous delivery against employer evidence")
    choices.require(profile, "application_email", row["url"])
    policy = profile["permissions"]
    mode = policy.get("email", "disabled")
    if mode not in ("draft", "review"):
        raise ValueError("Email disabled")
    result = inspect_job(db, row, profile, mode == "review")
    if "payload" not in result or result["stage"] not in (
        "ready",
        "approval",
        "simulated",
    ):
        raise ValueError("Resolve application blockers before email review")
    payload = result["payload"]
    payload["recipient"] = address(payload["recipient"])
    edits = profile.get("email_edits", {}).get(row["url"], {})
    if set(edits) - {"body", "subject", "cc", "bcc"}:
        raise ValueError("Unsupported email edits")
    for key in ("body", "subject"):
        if key in edits:
            if not isinstance(edits[key], str) or not edits[key].strip():
                raise ValueError("Empty email field")
            payload[key] = edits[key]
    if "\n" in payload["subject"] or "\r" in payload["subject"]:
        raise ValueError("Invalid subject")
    for key in ("cc", "bcc"):
        values = edits.get(key, [])
        if not isinstance(values, list):
            raise ValueError("Expected an address list")
        payload[key] = [address(v) for v in values]
    recipients = [payload["recipient"], *payload["cc"], *payload["bcc"]]
    if len(set(map(str.lower, recipients))) != len(recipients):
        raise ValueError("Duplicate recipient")
    host = policy.get("host_mail")
    route = host if isinstance(host, dict) else policy.get("smtp", {})
    payload.update(
        purpose="application",
        transport="host" if host is not None else "smtp",
        route=route.get("route" if host is not None else "host"),
        sender=route.get("sender"),
        attachments=[
            dict(
                name="CV.txt",
                preview=payload["cv"],
                sha256=hashlib.sha256(payload["cv"].encode("utf8")).hexdigest(),
            )
        ],
    )
    fingerprint = digest([payload, result["fingerprint"], profile])
    review = app.get("email_review", {})
    history = app.get("activity", [])
    now = datetime.now(timezone.utc)
    actions = [v for v in (approve, reject, defer) if v is not None]
    if preview_only:
        return dict(payload, stage="draft")
    if not actions:
        token = secrets.token_urlsafe(24) if mode == "review" else None
        expiry = (now + timedelta(minutes=30)).isoformat()
        history.append(dict(stage="email_prepared", at=tracker.now()))
        tracker.update(
            db,
            job,
            activity=history,
            email_review=dict(
                fingerprint=fingerprint, token=token, expires=expiry, stage="prepared"
            ),
        )
        return dict(
            payload,
            stage="draft",
            token=token,
            expires=expiry,
            choices=["edit", "approve once", "reject", "defer"] if token else ["edit"],
        )
    if (
        len(actions) != 1
        or mode != "review"
        or not actions[0]
        or actions[0] != review.get("token")
        or review.get("fingerprint") != fingerprint
        or now >= datetime.fromisoformat(review["expires"])
    ):
        raise ValueError("Expired or changed email. Review the exact message again")
    if reject or defer:
        stage = "rejected" if reject else "deferred"
        history.append(dict(stage="email_" + stage, at=tracker.now()))
        tracker.update(db, job, activity=history, email_review=dict(stage=stage))
        return dict(stage=stage)
    config = policy.get("smtp", {})
    if host is not None:
        if (
            adapter is None
            or getattr(adapter, "route", None) != host["route"]
            or getattr(adapter, "sender", None) != host["sender"]
            or not callable(getattr(adapter, "send", None))
        ):
            raise ValueError("Require the reviewed host account and sender")
    elif adapter is not None:
        raise ValueError("Host delivery not authorised")
    elif (
        not config.get("username")
        or not os.environ.get("CAREER_SMTP_PASSWORD")
        or config["host"] != os.environ.get("CAREER_SMTP_HOST")
    ):
        raise ValueError("Configure the reviewed SMTP relay and credentials")
    today = date.today().isoformat()
    if (
        sum(
            r["application"].get("workflow", {}).get("attempted") == today for r in rows
        )
        >= policy["max_per_day"]
    ):
        raise ValueError("Daily permission limit reached")
    history.extend(
        [
            dict(stage="email_approved", at=tracker.now()),
            dict(stage="uncertain", at=tracker.now()),
        ]
    )
    result.update(
        stage="uncertain",
        attempted=today,
        approval=fingerprint,
        at=tracker.now(),
        questions=["Check the employer receipt before any retry"],
    )
    tracker.update(
        db, job, workflow=result, email_review=dict(stage="consumed"), activity=history
    )
    db.commit()
    try:
        if host is None:
            send_email(payload, config)
        elif adapter.send(payload) is not True:
            return dict(stage="uncertain", questions=result["questions"])
    except (OSError, ValueError, RuntimeError, KeyError, smtplib.SMTPException):
        return dict(stage="uncertain", questions=result["questions"])
    db.execute("BEGIN IMMEDIATE")
    result.update(stage="sent", questions=["Verify employer confirmation"])
    history = tracker.application(db, job)["activity"]
    history.append(dict(stage="sent", at=tracker.now()))
    tracker.update(db, job, workflow=result, activity=history)
    return dict(stage="sent", questions=result["questions"])


def run(db, profile, ids=None, confirm=None, execute=False, live=False, batch=None):
    if live:
        raise ValueError("Use email PROFILE ID for a separate single-message review")
    profile = dict(profile, _active_batch=batch)
    candidate.validate(profile)
    mode = profile.get("mode", "research")
    if mode == "research" and (confirm or execute or live):
        raise ValueError("Research mode only recommends vacancies")
    if execute and mode != "autonomous":
        raise ValueError("Use an exact approval digest in assisted or batch mode")
    if confirm and mode == "autonomous":
        raise ValueError("Autonomous execution requires --execute")
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    rows = tracker.records(db, private=True)
    eligible = [
        r
        for r in rows
        if r["status"] not in tracker.INACTIVE
        and not r["application"].get("submitted_on")
        and (mode == "research" or r["status"] not in ("discovered", "reviewed"))
    ]
    if ids is not None:
        if (
            not ids
            or len(ids) != len(set(ids))
            or set(ids) - {r["id"] for r in eligible}
        ):
            raise ValueError("Select distinct active shortlist IDs")
        eligible = [r for r in eligible if r["id"] in ids]
    eligible.sort(key=lambda r: (r.get("deadline") or "9999-12-31", r["id"]))
    items = []
    for row in eligible:
        try:
            result = inspect_job(db, row, profile, live)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            result = dict(stage="information", questions=[str(exc)])
        items.append(
            dict(
                result,
                id=row["id"],
                company=row["company"],
                title=row["title"],
                url=row["url"],
            )
        )
    ready = [i for i in items if i["stage"] in ("approval", "ready")]
    token = digest([(i["id"], i["fingerprint"]) for i in ready]) if ready else None
    if confirm is not None and (
        not confirm or confirm != token or (mode == "assisted" and len(ready) != 1)
    ):
        raise ValueError(
            "Review the exact selection again. Assisted approvals require one application."
        )
    today = date.today().isoformat()
    used = sum(
        r["application"].get("workflow", {}).get("attempted") == today for r in rows
    )
    policy = profile.get("permissions", {})
    dispatch = bool(confirm or execute)
    eligible_by_id = {r["id"]: r for r in eligible}
    for item in items:
        if item["stage"] in ("research", "sent", "uncertain", "simulated"):
            continue
        job = item["id"]
        if eligible_by_id[job].get("email_required"):
            item["delivery_action"] = (
                "Prepare a separate email review"
                if policy.get("email") in ("draft", "review")
                else "Email disabled"
            )
        if dispatch and item in ready:
            if mode == "autonomous" and used >= policy["max_per_day"]:
                item.update(
                    stage="information", questions=["Daily permission limit reached"]
                )
            else:
                item.update(
                    stage="simulated", approval=confirm or "policy", at=tracker.now()
                )
                if mode == "autonomous":
                    used += 1
                    item["attempted"] = today
        if item["stage"] == "simulated" and eligible_by_id[job].get("email_required"):
            item["next_action"] = item["delivery_action"]
            if policy.get("email") in ("draft", "review"):
                try:
                    preview = _email(
                        db, profile, job, None, None, None, batch, preview_only=True
                    )
                    item["draft"] = {
                        k: v
                        for k, v in preview.items()
                        if k not in ("token", "choices", "expires")
                    }
                    item["next_action"] = "Review this application email separately"
                except ValueError as exc:
                    item.update(stage="information", questions=[str(exc)])
        if item.get("questions"):
            item["next_action"] = item["questions"][0]
        history = tracker.application(db, job).get("activity", [])
        if dispatch and item in ready and item["stage"] == "simulated":
            history.append(
                dict(
                    stage="batch_approved" if confirm else "simulation_authorised",
                    at=tracker.now(),
                )
            )
        if not history or history[-1]["stage"] != item["stage"]:
            history.append(dict(stage=item["stage"], at=tracker.now()))
        tracker.update(db, job, workflow=item, activity=history)
    questions = defaultdict(list)
    for item in items:
        for question in item.get("questions", []):
            questions[question].append(item["id"])
    clarifications = {}
    for item in items:
        for reason in item.get("questions", []):
            exact = reason.removeprefix(
                "Confirm a routine answer or handle personally · "
            )
            group = clarifications.setdefault(exact, dict(question=exact, jobs=[]))
            group["jobs"].append(
                dict(
                    id=item["id"],
                    company=item["company"],
                    reason=reason,
                    next_action=item.get("next_action", reason),
                )
            )
    summary = dict(Counter(i["stage"] for i in items))
    return dict(
        mode=mode,
        confirmed_submissions=sum(
            bool(r["application"].get("submitted_on")) for r in rows
        ),
        delivery="simulation",
        reviewed=len(items),
        counts=summary,
        questions=dict(questions),
        clarifications=list(clarifications.values()),
        items=items,
        approval_digest=(
            token
            if not dispatch
            and (mode == "batch" or mode == "assisted" and len(ready) == 1)
            else None
        ),
    )


def detail(db, job):
    """Return review fields only, never attachment bytes or provenance files."""
    app = tracker.application(db, job)
    task = app.get("workflow", {})
    packet = (app.get("materials") or [{}])[-1].get("packet", {})
    cv = task.get("payload", {}).get("cv") or "\n".join(
        b["statement"] for b in packet.get("cv_bullets", [])
    )
    return dict(
        cv=cv,
        answers=task.get("answers", packet.get("answers", {})),
        salary=task.get("pay", app.get("salary_expectation", "")),
        body=task.get("payload", {}).get("body", packet.get("body", "")),
        action=task.get("stage", ""),
        questions=task.get("questions", []),
        activity=app.get("activity", []),
    )
