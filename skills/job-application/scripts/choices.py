"""Private task-specific intake and per-vacancy limits. No UI or network I/O."""

import os
from copy import deepcopy
from datetime import date

import tracker

SEARCH = {
    "roles": "Which roles are you targeting?",
    "goals": "What would you like to gain from this role?",
    "locations": "Where could you work?",
    "commute": "What commute would you prefer, and what is the limit?",
    "allow_remote": "Should remote roles be included?",
    "remote_eligibility": "Where are you eligible to work remotely?",
    "workload": "What workload do you prefer and which limits are firm?",
    "max_hours": "Is there a hard weekly hour limit?",
    "exceptions": "Any one-off workload exceptions for specific vacancies?",
    "available_from": "When could you start?",
    "regular_availability": "Which days and times usually work?",
    "examination_periods": "Any temporary availability constraints?",
    "skills": "Which skills should guide matching?",
    "proficiency": "Which skills are independent, AI-assisted or coursework only?",
}
PAY = {
    "pay": "What expectation may be shared?",
    "negotiation.negotiable": "Is your expectation flexible?",
    "salary.currency": "Which currency?",
    "salary.period": "What pay period?",
    "salary_basis": "What workload is that amount based on?",
    "salary.hard_min": "Is there a private hard minimum?",
}
DOCUMENTS = {
    "documents.letter": "When should I prepare a cover letter?",
    "language": "Which language should I use?",
    "documents.tone": "What tone do you prefer?",
    "documents.length": "How long should the letter be?",
    "documents.layout": "Which layout do you prefer?",
}
COMMUNICATION = {
    "permissions.email": "What may I do with email?",
    "permissions.monitor": "Which specific application threads may I monitor, if any?",
}
TASKS = {
    "search": SEARCH,
    "salary": PAY,
    "documents": DOCUMENTS,
    "communication": COMMUNICATION,
    "application": {
        **DOCUMENTS,
        "signature": "What name may I use?",
        "availability_statement": "What availability may I share?",
    },
}
OPTIONS = {
    "documents.letter": ["required", "useful", "always", "never", "ask"],
    "permissions.email": ["disabled", "draft", "review"],
    "documents.tone": ["standard", "formal", "direct"],
    "documents.length": ["short", "standard"],
    "documents.layout": ["paragraphs", "bullets"],
}
PRIVATE_ACTIONS = {"application_email", "enquiry", "recruiter", "follow_up", "mailbox"}


def migrate(profile):
    result = deepcopy(profile)
    policy = result.setdefault("permissions", {})
    policy.setdefault("email", "disabled")
    for action in ("enquiry", "recruiter", "follow_up"):
        policy.setdefault(action, False)
    policy["submission"] = False
    return result


def require(profile, action, url=None):
    """Denials override all grants. External grants also require route checks."""
    policy = profile.get("permissions", {})
    denied = set(os.environ.get("CAREER_DENY", "").replace(",", " ").split())
    denied.update(policy.get("deny", []))
    denied.update(policy.get("deny_at", {}).get(url, []))
    if (
        action == "submission"
        or action in denied
        or "*" in denied
        or policy.get(action, True) is not True
        or (
            action in PRIVATE_ACTIONS
            and action not in ("mailbox", "application_email")
            and policy.get(action) is not True
        )
    ):
        raise ValueError("Permission disabled for " + action)


def workload_for(profile, url):
    exception = profile.get("exceptions", {}).get(url)
    if not exception or date.fromisoformat(exception["expires"]) < date.today():
        return profile
    if set(exception) - {"max_hours", "max_percent", "expires"} or not {
        "max_hours",
        "max_percent",
    }.intersection(exception):
        raise ValueError("Check the workload exception")
    if "max_hours" in exception:
        hours = exception["max_hours"]
        if type(hours) not in (float, int) or not 0 < hours <= 168:
            raise ValueError("Check exception hours")
        profile = dict(profile, max_hours=hours)
    if "max_percent" not in exception:
        return profile
    limit = exception["max_percent"]
    if type(limit) not in (float, int) or not 0 < limit <= 100:
        raise ValueError("Check the workload exception")
    updated = dict(profile, max_percent=limit)
    if profile.get("workload"):
        prefs = updated["workload"] = profile["workload"].copy()
        for key in ("preferred_max_percent", "hard_max_percent"):
            if key in prefs:
                prefs[key] = limit
    return updated


def get(data, key):
    for field in key.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(field)
    return data


def intake(profile, task, brief=None, documents=None, resume=False, show_all=False):
    result = inventory(profile, task, brief, documents, resume)
    if task == "search" and not show_all:
        primary = {"roles", "locations", "workload"}
        if "max_hours" in result["known"] or any(
            get(data, "max_percent") is not None for data in (profile, brief)
        ):
            primary.remove("workload")
        questions = result["questions"]
        result["questions"] = {k: v for k, v in questions.items() if k in primary}
        result["more_available"] = len(questions) > len(result["questions"])
    return result


def inventory(profile, task, brief=None, documents=None, resume=False):
    """Summarise permitted facts. File observations never update authority."""
    known, questions = {}, {}
    for key, prompt in TASKS[task].items():
        value = get(profile, key)
        if key.startswith("salary.") and profile.get("pending_salary"):
            value = get(profile["pending_salary"], key.split(".")[1])
        if task != "communication" and get(brief, key) is not None:
            value = get(brief, key)
        if key == "exceptions" and not (
            profile.get("exceptions")
            or (brief or {}).get("exceptions")
            or profile.get("max_hours")
            or profile.get("workload")
        ):
            continue
        if (
            key in ("documents.length", "documents.layout")
            and known.get("documents.letter") == "never"
        ):
            continue
        if value not in (None, "", [], {}) or (
            key == "permissions.monitor" and value == {}
        ):
            known[key] = value
        elif resume or key not in profile.get("skipped", []):
            questions[key] = dict(
                prompt=prompt, optional=key != "roles", choices=OPTIONS.get(key, [])
            )
    if task in ("application", "documents", "search"):
        claims = [
            dict(
                term=item.get("term"),
                source=item.get("source"),
                reference=item.get("reference"),
            )
            for section in ("education", "experience", "projects", "evidence")
            for item in profile.get(section, [])
            if item.get("status") == "confirmed" and item.get("reference")
        ]
        if claims:
            known["confirmed_evidence"] = claims
    return dict(
        task=task,
        known=known,
        unverified_document_terms=documents or [],
        questions=questions,
    )


def revise(profile, task, updates):
    data = deepcopy(profile)
    skipped = set(data.get("skipped", []))
    for key, value in updates.items():
        if key not in TASKS[task]:
            raise ValueError("Unexpected field for this task")
        if value is None:
            if key == "roles":
                raise ValueError("Supply at least one role")
            skipped.add(key)
            continue
        if key in OPTIONS and value not in OPTIONS[key]:
            raise ValueError("Invalid choice for " + key)
        skipped.discard(key)
        target = data
        for part in key.split(".")[:-1]:
            target = target.setdefault(part, {})
        target[key.split(".")[-1]] = value
    if task == "salary":
        salary = {**data.pop("pending_salary", {}), **data.pop("salary", {})}
        if salary:
            if salary.get("currency") and salary.get("period"):
                data["salary"] = salary
            else:
                data["pending_salary"] = salary
    if "language" in updates and updates["language"]:
        data["languages"] = list(
            dict.fromkeys([*data.get("languages", []), updates["language"]])
        )
    if task in ("salary", "search"):
        import validation

        validation.profile(data)
    data["skipped"] = sorted(skipped)
    return data


def monitor(db, profile, events):
    """Import authorised thread metadata from a local mailbox adapter."""
    require(profile, "mailbox")
    grants = profile.get("permissions", {}).get("monitor", {})
    if not grants:
        raise ValueError("No authorised application threads")
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    count = 0
    for row in tracker.records(db, private=True):
        grant = grants.get(row["url"])
        if not grant or date.fromisoformat(grant["expires"]) < date.today():
            continue
        require(profile, "mailbox", row["url"])
        app = row["application"]
        seen = app.get("mail_ids", [])
        history = app.get("activity", [])
        for event in events:
            if (
                not grant.get("thread")
                or not grant.get("sender")
                or event.get("thread") != grant["thread"]
                or event.get("sender") != grant["sender"]
                or event.get("kind")
                not in ("interview", "reply", "offer", "rejection", "receipt")
                or not isinstance(event.get("id"), str)
                or not event["id"]
                or event["id"] in seen
            ):
                continue
            seen.append(event["id"])
            history.append(dict(stage="inbox_" + event["kind"], at=tracker.now()))
            count += 1
        if seen:
            tracker.update(db, row["id"], mail_ids=seen, activity=history)
    return count


def check_exception(profile, row):
    if row.get("exception") and (
        profile.get("exceptions", {}).get(row["url"]) != row["exception"]
        or workload_for(profile, row["url"]) is profile
    ):
        raise ValueError("Workload exception changed or expired. Refresh the listing")
