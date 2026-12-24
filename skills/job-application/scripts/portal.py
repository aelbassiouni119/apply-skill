"""Prepare isolated, review-only portal sessions. Never dispatch applications."""

import json
import os
import re
import subprocess
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import candidate
import choices
import tracker
import workflow

CONTACT = {
    "name",
    "first_name",
    "last_name",
    "email",
    "phone",
    "city",
    "country",
    "portfolio",
    "linkedin",
}
FILES = {"cv", "letter"}


def checked_url(value, local=False):
    if not isinstance(value, str) or any(c.isspace() or c == "\\" for c in value):
        raise ValueError("Invalid portal URL")
    url = urlsplit(value)
    if (
        not url.hostname
        or url.username is not None
        or url.fragment
        or url.query
        or url.port == 0
    ):
        raise ValueError(
            "Use a direct portal URL without credentials, query or fragment"
        )
    if local:
        if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port:
            raise ValueError("The fixture runner accepts loopback only")
    elif url.scheme != "https":
        raise ValueError("Use an exact HTTPS portal URL")
    if url.hostname.lower().rstrip(".").split(".")[-2:] == ["linkedin", "com"]:
        raise ValueError("LinkedIn remains manual")
    return url


# Only explicit, non-final navigation labels. Unknown locales need manual review.
NEXT_LABELS = {
    "Next",
    "Continue",
    "Review",
    "Review application",
    "Suivant",
    "Continuer",
    "Vérifier",
    "Siguiente",
    "Continuar",
    "Revisar",
    "Weiter",
    "Überprüfen",
}


def draft_policy(route, step, used, local):
    """Only explicitly authorised, separate draft endpoints may receive data."""
    draft = step["draft"]
    if (
        route.get("allow_drafts") is not True
        or not isinstance(draft, dict)
        or set(draft) - {"url", "redirects", "fields", "csrf"}
    ):
        raise ValueError("Approve the exact draft protocol separately")
    page = checked_url(route["url"], local)
    hops = draft.get("redirects")
    if not isinstance(hops, list) or not 1 <= len(hops) <= 4:
        raise ValueError("Map one to four draft redirect destinations")
    for index, url in enumerate([draft.get("url"), *hops]):
        endpoint = checked_url(url, local)
        path = endpoint.path
        if (
            (endpoint.scheme, endpoint.netloc) != (page.scheme, page.netloc)
            or not re.fullmatch(r"/[A-Za-z0-9_/-]+", path)
            or "//" in path
            or path in used
            or re.search(
                r"(^|[-_/])(submit|apply|finalize|send|publish)([-_/]|$)", path, re.I
            )
        ):
            raise ValueError("Use distinct same-origin draft and review paths")
        if index == 0 and not re.search(r"(^|[-_/])drafts?([-_/]|$)", path, re.I):
            raise ValueError("Choose a dedicated draft endpoint")
        used.add(path)
    fields = draft.get("fields")
    if (
        not isinstance(fields, dict)
        or not fields
        or len(set(fields.values())) != len(fields)
    ):
        raise ValueError("Map each draft field once")
    approved = set(route.get("fields", [])) | set(route.get("questions", []))
    if not set(fields.values()) <= approved:
        raise ValueError("Unapproved draft field")
    names = list(fields)
    if "csrf" in draft:
        names.append(draft["csrf"])
    if len(set(names)) != len(names) or any(
        not isinstance(name, str)
        or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,79}", name)
        or re.search(
            "submit|action|finalize|consent|signature|password|__proto__|constructor",
            name,
            re.I,
        )
        for name in names
    ):
        raise ValueError("Invalid draft field name")


def steps_for(route, documents, local=False):
    if "steps" not in route:
        return []
    steps = route["steps"]
    if not isinstance(steps, list) or not 2 <= len(steps) <= 12:
        raise ValueError("Use one to eleven form steps followed by review")
    used = {
        urlsplit(url).path
        for url in [
            route.get("url"),
            route.get("login_url"),
            *route.get("uploads", {}).values(),
        ]
        if url
    }
    headings = set()
    assigned = []
    for i, step in enumerate(steps):
        final = i == len(steps) - 1
        if not isinstance(step, dict):
            raise ValueError("Invalid portal step")
        heading = step.get("heading")
        if (
            not isinstance(heading, str)
            or not heading.strip()
            or len(heading) > 120
            or any(not c.isprintable() for c in heading)
        ):
            raise ValueError("Each step needs its exact visible heading")
        key = " ".join(heading.casefold().split())
        if key in headings:
            raise ValueError("Repeated portal heading")
        headings.add(key)
        if final:
            if set(step) != {"heading", "review"} or step["review"] is not True:
                raise ValueError("End with a review heading and no action")
            continue
        if (
            set(step) - {"heading", "next", "form_id", "documents", "draft"}
            or step.get("next") not in NEXT_LABELS
        ):
            raise ValueError("Use a supported navigation label")
        if "form_id" in step and (
            not isinstance(step["form_id"], str) or not step["form_id"].strip()
        ):
            raise ValueError("Invalid form ID")
        if "draft" in step:
            draft_policy(route, step, used, local)
        files = step.get("documents", [])
        if not isinstance(files, list):
            raise ValueError("Specify document types per step")
        assigned.extend(files)
    if sorted(assigned) != sorted(documents) or len(assigned) != len(set(assigned)):
        raise ValueError("Assign each approved document to exactly one step")
    for i, step in enumerate(steps):
        if "draft" in step and any(
            doc not in route.get("uploads", {})
            for earlier in steps[: i + 1]
            for doc in earlier.get("documents", [])
        ):
            raise ValueError("Native file selections cannot survive a page change")
    return steps


def provider_for(url):
    """A supported origin is a hint. The browser must also inspect the page."""
    endpoint = checked_url(url)
    if endpoint.port not in (None, 443):
        return None
    host = endpoint.hostname
    if host.endswith(".myworkdayjobs.com") or host.endswith(".myworkdaysite.com"):
        return "Workday"
    if host in {
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "job-boards.eu.greenhouse.io",
        "boards.eu.greenhouse.io",
    }:
        return "Greenhouse"
    if host in {"jobs.lever.co", "jobs.eu.lever.co"}:
        return "Lever"
    return None


def automatic_route(row, profile, existing, share, local):
    # This invocation authorises only the selected listing and chosen disclosures.
    url = row["url"]
    checked_url(url, local)
    provider = None if local else provider_for(url)
    if not local and not provider:
        raise ValueError("Unsupported portal host. Verify the listing manually")
    scope = set(("name", "email") if share is None else share)
    if not scope or scope - (CONTACT | FILES | {"answers"}):
        raise ValueError("Choose approved contact fields, answers, cv or letter")
    route = dict(
        url=url,
        company=row["company"],
        title=row["title"],
        allow_fill=True,
        expires=date.today().isoformat(),
        fields=sorted(scope & CONTACT),
        documents=sorted(scope & FILES),
        questions=(
            [item["question"] for item in profile.get("screening", [])]
            if "answers" in scope
            else []
        ),
    )
    if existing is not None:
        if (
            not isinstance(existing, dict)
            or existing.get("url") != url
            or existing.get("steps")
        ):
            raise ValueError("Use the existing mapped portal route without --auto")
        for key in ("fields", "documents", "questions"):
            route[key] = [v for v in route[key] if v in existing.get(key, [])]
        for key in ("company", "title", "allow_fill", "expires"):
            route[key] = existing.get(key)
        route["uploads"] = {
            k: v
            for k, v in existing.get("uploads", {}).items()
            if k in route["documents"]
        }
    return route, provider


def build(db, row, profile, local=False, auto=False, share=None):
    if profile.get("mode", "research") not in ("assisted", "batch", "autonomous"):
        raise ValueError("Research mode cannot fill applications")
    choices.require(profile, "portal_fill", row["url"])
    choices.check_exception(profile, row)
    letter = candidate.letter_policy(profile, row)
    app = row["application"]
    if (
        row["status"]
        not in (
            "shortlisted",
            "awaiting_authentication",
            "awaiting_user_information",
            "upload_blocked",
        )
        or app.get("submitted_on")
        or app.get("workflow", {}).get("stage") in ("sent", "uncertain")
        or any(
            e["status"] in ("submitted", "applied", "confirmation_pending")
            for e in row["history"]
        )
    ):
        raise ValueError("Select an active, unsubmitted shortlisted job")
    if row.get("deadline") and date.fromisoformat(row["deadline"]) < date.today():
        raise ValueError("Application deadline has passed")
    if (
        app.get("manual_task")
        or app.get("permission_needed")
        or app.get("blockers")
        or "Above hours limit" in row.get("checks", [])
        or row.get("conflicts")
        or row.get("personal_step")
    ):
        raise ValueError("Resolve existing blockers and personal steps first")
    routes = profile["permissions"].get("portals", {})
    route = routes.get(row["url"])
    provider = None
    if auto:
        if row["url"] in routes and route is None:
            raise ValueError("Check existing portal permissions")
        route, provider = automatic_route(row, profile, route, share, local)
    elif share is not None:
        raise ValueError("Use --share only with --auto")
    if not isinstance(route, dict) or route.get("allow_fill") is not True:
        raise ValueError("No form permission for this exact vacancy")
    if route.get("company") != row["company"] or route.get("title") != row["title"]:
        raise ValueError("Employer or title changed. Verify the portal route.")
    page = checked_url(route["url"], local)
    login = route.get("login_url")
    if login:
        login_page = checked_url(login, local)
        if login_page.netloc != page.netloc or login_page.path == page.path:
            raise ValueError("Use a separate same-origin authentication endpoint")
    if date.fromisoformat(route["expires"]) < date.today():
        raise ValueError("Portal permission expired")
    documents = route.get("documents", [])
    if not isinstance(documents, list) or not set(documents) <= FILES:
        raise ValueError("Choose cv or letter documents")
    if documents:
        choices.require(profile, "upload", row["url"])
    if any("draft" in step for step in route.get("steps", [])):
        choices.require(profile, "save_draft", row["url"])
    if "letter" in documents and (
        letter == "never"
        or (row.get("motivation_field") and row.get("cover_letter") != "required")
    ):
        raise ValueError("Remove the duplicate or disabled letter from this route")
    if row.get("cover_letter") == "required" and "letter" not in documents:
        raise ValueError("Confirm permission for the required cover letter")
    uploads = route.get("uploads", {})
    if not isinstance(uploads, dict) or not set(uploads) <= set(documents):
        raise ValueError("Unexpected upload route")
    for endpoint in uploads.values():
        target = checked_url(endpoint, local)
        if target.netloc != page.netloc or target.path == page.path:
            raise ValueError("Use a separate same-origin file upload endpoint")
    fields = route.get("fields", [])
    if not isinstance(fields, list) or not set(fields) <= CONTACT:
        raise ValueError("Unknown contact field")
    contact = profile.get("portal_contact", {})
    values = {
        key: contact[key]
        for key in fields
        if key in contact and isinstance(contact[key], str) and contact[key].strip()
    }
    labels = route.get("labels", {})
    if not isinstance(labels, dict) or not all(
        isinstance(k, str) and k.strip() and v in set(fields + documents)
        for k, v in labels.items()
    ):
        raise ValueError("Only map approved contact and document labels")
    language = row.get("language") or profile.get("language")
    answers = {}
    if profile["permissions"].get("share_answers") is True:
        for question in route.get("questions", []):
            if text := candidate.answer(profile, question, row["url"], language):
                answers[question] = text
    contents = {}
    if documents or (
        row.get("motivation_field") in route.get("questions", [])
        and profile["permissions"].get("share_answers") is True
    ):
        # This route has its own exact disclosure list. Do not copy email answers,
        # internal salary bounds or profile metadata into the browser.
        target = dict(
            row,
            screening_questions=[],
            cover_letter="required" if "letter" in documents else "omit",
        )
        packet, missing = candidate.tailor(
            db,
            target,
            dict(
                profile,
                pay="Withheld",
                availability_statement="Withheld",
                negotiation={},
            ),
        )
        if missing:
            raise ValueError("Check the confirmed document evidence")
        if (
            row.get("motivation_field") in route.get("questions", [])
            and profile["permissions"].get("share_answers") is True
        ):
            answers.setdefault(
                row["motivation_field"], packet["answers"][row["motivation_field"]]
            )
        contents = {key: packet["cv" if key == "cv" else "body"] for key in documents}
    plan = dict(
        id=row["id"],
        auto=auto,
        provider=provider,
        url=route["url"],
        steps=steps_for(route, documents, local),
        login_url=login,
        form_id=route.get("form_id"),
        values=values,
        answers=answers,
        labels=labels,
        documents=contents,
        uploads=uploads,
    )
    for step in plan["steps"]:
        if "draft" in step and not set(step["draft"]["fields"].values()) <= set(
            values
        ) | set(answers):
            raise ValueError("Confirm all mapped draft answers before starting")
    plan["revision"] = workflow.digest([plan, row.get("description"), row["url"]])
    previous = app.get("portal", {})
    if previous.get("attempts"):
        raise ValueError(
            "Inspect the previous draft or upload before starting another session"
        )
    return plan


def clarification_groups(outcomes):
    groups = {}
    for job, item in outcomes.items():
        if item["stage"] not in (
            "information",
            "authentication",
            "blocked",
            "upload_blocked",
        ):
            continue
        personal = {c["question"] for c in item.get("consents", [])}
        reason = item.get("reason") or {
            "authentication": "Sign in privately",
            "upload_blocked": "Check the upload",
        }.get(item["stage"], "Required portal information")
        for question in item.get("missing") or [reason]:
            # Never merge personal consent or login decisions across employers.
            key = (
                question,
                job if question in personal or item["stage"] != "information" else None,
            )
            group = groups.setdefault(key, dict(question=question, jobs=[]))
            group["jobs"].append(
                dict(
                    id=job,
                    company=item.get("company"),
                    reason=reason,
                    step=item.get("step"),
                    next_action="Resolve in this employer's window",
                )
            )
    return list(groups.values())


def save(path, job, event):
    with tracker.connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        app = tracker.application(db, job)
        current = db.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()
        if (
            not current
            or current[0]
            not in (
                "shortlisted",
                "awaiting_authentication",
                "awaiting_user_information",
                "upload_blocked",
            )
            or app.get("submitted_on")
            or app.get("workflow", {}).get("stage") in ("sent", "uncertain")
        ):
            raise ValueError("Application state changed during preparation")
        previous = app.get("portal", {})
        attempts = previous.get("attempts", [])
        if event["stage"] == "preparing" and attempts:
            raise ValueError("Inspect the previous draft or upload")
        if event["stage"] in ("uploading", "saving"):
            if event["kind"] in attempts:
                raise ValueError("Duplicate draft or upload blocked")
            attempts.append(event["kind"])
        state = dict(event, attempts=attempts, at=tracker.now())
        if event["stage"] == "review":
            state["next_action"] = "Awaiting human submission"
        elif event.get("missing"):
            state["next_action"] = " · ".join(event["missing"])
        elif event["stage"] == "authentication":
            state["next_action"] = "Sign in privately"
        elif event["stage"] == "upload_blocked":
            state["next_action"] = "Inspect the attachment before retrying"
        activity = app.get("activity", [])
        for kind in set(event.get("uploaded", [])) - set(previous.get("uploaded", [])):
            activity.append(dict(stage="uploaded", document=kind, at=state["at"]))
        activity.append(
            dict(
                stage="portal_" + event["stage"], at=state["at"], step=event.get("step")
            )
        )
        tracker.update(db, job, portal=state, activity=activity)
        status = {
            "authentication": "awaiting_authentication",
            "information": "awaiting_user_information",
            "upload_blocked": "upload_blocked",
        }.get(event["stage"])
        if status:
            tracker.change(db, job, status)
        elif event["stage"] == "review":
            if current[0] in (
                "awaiting_authentication",
                "awaiting_user_information",
                "upload_blocked",
            ):
                tracker.change(db, job, "shortlisted")


def run(
    path,
    profile,
    ids,
    fill=False,
    local=False,
    auto=False,
    share=None,
    batch=None,
    profile_path=None,
):
    profile = dict(profile, _active_batch=batch)
    candidate.validate(profile)
    started = date.today()
    plans = []
    outcomes = {}
    with tracker.connect(path) as db:
        rows = {r["id"]: r for r in tracker.records(db, private=True)}
        for job in dict.fromkeys(ids):
            try:
                plan = build(db, rows[job], profile, local, auto, share)
            except (TypeError, AttributeError, KeyError, ValueError) as exc:
                outcomes[job] = dict(
                    stage="blocked",
                    company=rows.get(job, {}).get("company"),
                    reason=str(exc),
                )
                continue
            plans.append(plan)
            outcomes[job] = dict(
                stage="preview",
                auto=auto,
                provider=plan["provider"],
                destination=plan["url"],
                steps=[s["heading"] for s in plan["steps"]],
                drafts=[
                    dict(
                        step=s["heading"],
                        url=s["draft"]["url"],
                        redirects=s["draft"]["redirects"],
                        fields=list(s["draft"]["fields"]),
                    )
                    for s in plan["steps"]
                    if "draft" in s
                ],
                fields=list(plan["values"]),
                answers=len(plan["answers"]),
                documents=list(plan["documents"]),
                upload_endpoints=list(plan["uploads"]),
                disclosure="The employer may retain form values, files and saved drafts before final submission.",
            )
    if not fill or not plans:
        return outcomes
    script = Path(__file__).with_name("portal.cjs")
    # Browser gets only the chosen values in a pipe, never the database or profile.
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        in {
            "PATH",
            "HOME",
            "TMPDIR",
            "TEMP",
            "TMP",
            "NODE_PATH",
            "CHROME",
            "PLAYWRIGHT_BROWSERS_PATH",
            "SystemRoot",
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "LANG",
        }
    }
    with subprocess.Popen(
        ["node", str(script)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf8",
        env=env,
    ) as process:

        def reply(data):
            process.stdin.write(json.dumps(data) + "\n")
            process.stdin.flush()

        try:
            for plan in plans:
                save(
                    path, plan["id"], dict(stage="preparing", revision=plan["revision"])
                )
            reply(dict(plans=plans, local=local))
            for line in process.stdout:
                event = json.loads(line)
                job = event["id"]
                if job not in outcomes:
                    raise ValueError("Unexpected portal event")
                if event["stage"] in ("uploading", "saving"):
                    try:
                        current = (
                            dict(
                                json.loads(profile_path.read_text(encoding="utf8")),
                                _active_batch=batch,
                            )
                            if profile_path
                            else profile
                        )
                        choices.require(
                            current,
                            "upload" if event["stage"] == "uploading" else "save_draft",
                            rows[job]["url"],
                        )
                        if current != profile or date.today() != started:
                            raise ValueError("Renew portal permissions")
                        save(path, job, event)
                    except (OSError, ValueError, TypeError, KeyError, AttributeError):
                        reply({"reserved": False})
                    else:
                        reply({"reserved": True})
                else:
                    event.update(company=rows[job]["company"], url=rows[job]["url"])
                    for consent in event.get("consents", []):
                        consent["scope"] = rows[job]["url"]
                    outcomes[job] = event
                    save(path, job, event)
                    print(
                        f"#{job} · {event['stage']} · "
                        + (event.get("step", "") + " · " if event.get("step") else "")
                        + ("Check the private window" if event.get("missing") else ""),
                        flush=True,
                    )
            if process.wait():
                raise ValueError(
                    "Browser session failed. Check Node, Playwright and Chromium."
                )
        finally:
            if process.poll() is None:
                process.terminate()
    return outcomes
