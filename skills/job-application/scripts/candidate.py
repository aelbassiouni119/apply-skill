"""Private onboarding and evidence-based editorial choices."""

import re
from datetime import date

import choices
import materials

MODES = ("research", "assisted", "batch", "autonomous")


def defaults():
    return dict(
        mode="research",
        signature="",
        language="",
        languages=[],
        education=[],
        experience=[],
        projects=[],
        evidence=[],
        proficiency={},
        citizenship=[],
        work_permits=[],
        available_from=None,
        availability_statement="",
        availability={},
        examination_periods=[],
        pay="",
        negotiation={},
        industries=[],
        responsibilities=[],
        goals=[],
        screening=[],
        permissions=dict(
            submission=False,
            autonomous=False,
            allow_email=False,
            delivery="simulate",
            recipients={},
            expires=None,
            max_per_day=0,
            companies=[],
            roles=[],
            share_answers=False,
        ),
    )


def confirmed(item):
    return (
        item.get("status") == "confirmed"
        and item.get("source") in ("cv", "project", "candidate_confirmation")
        and bool(item.get("reference", "").strip())
    )


def validate(profile):
    if profile.get("mode", "research") not in MODES:
        raise ValueError("Unknown workflow mode")
    materials.inventory(dict(profile, evidence=profile.get("evidence", [])))
    for period in profile.get("examination_periods", []):
        if date.fromisoformat(period["from"]) > date.fromisoformat(period["to"]):
            raise ValueError("Check examination dates")
    for entry in profile.get("screening", []):
        for field in ("question", "answer", "scope"):
            materials.required(entry, field)
        if (
            entry.get("confirmed_on")
            and date.fromisoformat(entry["confirmed_on"]) > date.today()
        ):
            raise ValueError("Future answer confirmation")
        if entry["scope"].startswith("batch:") and (
            not entry["scope"][6:]
            or not isinstance(entry.get("urls"), list)
            or not entry["urls"]
        ):
            raise ValueError("Batch answers need a batch name and exact vacancy URLs")
        if entry.get("expires"):
            date.fromisoformat(entry["expires"])
    if not isinstance(profile.get("permissions", {}), dict):
        raise ValueError("Invalid permissions")


def answer(profile, question, url, language):
    # Only exact, explicitly reusable routine answers. No inference from identity fields.
    if re.search(
        r"\b(?:nda|consent|newsletter|talent pool|data reuse|signature|attest|certify|citizenship|disability|visa|work permit|work authori[sz]ation)\b",
        question,
        re.I,
    ):
        return None
    matches = {}
    for item in profile.get("screening", []):
        scope = item["scope"]
        if (
            item["question"].strip() != question.strip()
            or item.get("language", profile.get("language")) != language
        ):
            continue
        if scope == url:
            level = 3
        elif (
            profile.get("_active_batch")
            and scope == "batch:" + profile["_active_batch"]
            and url in item["urls"]
        ):
            level = 2
        elif scope in ("*", "profile"):
            level = 1
        else:
            continue
        if item.get("expires") and date.fromisoformat(item["expires"]) < date.today():
            continue
        if item.get("confirmed") is not True or item.get("routine") is not True:
            continue
        if (scope == "profile" or scope.startswith("batch:")) and not (
            item.get("source") and item.get("confirmed_on")
        ):
            continue
        matches.setdefault(level, set()).add(item["answer"].strip())
    if matches and len(matches[max(matches)]) == 1:
        return matches[max(matches)].pop()


def letter_policy(profile, row):
    prefs = profile.get("documents", {})
    mode = prefs.get("decisions", {}).get(row["url"], prefs.get("letter", "useful"))
    if mode not in choices.OPTIONS["documents.letter"]:
        raise ValueError("Check the cover letter preference")
    requested = row.get("cover_letter", "optional")
    if requested == "omit":
        return "never"
    if mode == "ask" or (requested == "required" and mode == "never"):
        raise ValueError("Decide whether to prepare the cover letter for this vacancy")
    if requested == "required":
        return "always"
    return mode


def salary(profile, row):
    policy = profile.get("negotiation", {})
    if policy.get("suggest") is True:
        low, high = policy.get("minimum"), policy.get("maximum")
        if (
            type(low) not in (int, float)
            or type(high) not in (int, float)
            or not 0 < low <= high
        ):
            raise ValueError("Confirm the salary suggestion range")
        for group in row.get("benchmarks", []):
            value = group.get("recommended_expectation")
            if value and (group["currency"], group["period"]) == (
                policy.get("currency"),
                policy.get("period"),
            ):
                return f"{group['currency']} {max(low,min(value,high)):g}/{group['period']}"
    return profile.get("pay", "")


def tailor(db, row, profile):
    """Compose only outward-facing text. No private constraints or source references."""
    choices.require(profile, "tailoring", row["url"])
    default = profile.get("language") or row.get("language")
    if not default:
        raise ValueError("Confirm the document language")
    prefs = profile.get("documents", {})
    mode = letter_policy(profile, row)
    language = row.get("language") or default
    if (
        language not in (profile.get("languages") or [default])
        or language not in materials.TEMPLATES
    ):
        raise ValueError("Confirm language and translated evidence for " + language)
    terms = {
        s.casefold()
        for g in row["evidence"].values()
        for pair in g.items()
        for s in pair
    }
    priority = {
        x["skill"].casefold()
        for x in row.get("requirements", [])
        if x["category"] == "mandatory"
    }
    items = []
    for section in ("projects", "experience", "education", "evidence"):
        for item in profile.get(section, []):
            if not confirmed(item) or item.get("language", default) != language:
                continue
            term = materials.required(item, "term").casefold()
            if term not in terms:
                continue
            items.append((term not in priority, section, item))
    items.sort(key=lambda item: item[0])
    facts = dict(
        profile,
        language=language,
        evidence=[x[2] for x in items],
        answers={},
        pay=salary(profile, row),
    )
    facts["availability"] = profile.get(
        "availability_statement", profile.get("availability", "")
    )
    facts.pop("template", None)
    packet = materials.draft(db, row["id"], facts)
    sections = {}
    headings = {
        "en": ["Projects", "Experience", "Education", "Skills"],
        "fr": ["Projets", "Expérience", "Formation", "Compétences"],
        "es": ["Proyectos", "Experiencia", "Formación", "Competencias"],
    }[language]
    labels = dict(zip(("projects", "experience", "education", "evidence"), headings))
    for _, section, item in items:
        sections.setdefault(labels[section], []).append(item["statement"].strip())
    cv = [profile["signature"].strip()]
    for heading, statements in sections.items():
        cv.append(
            heading + "\n" + "\n".join("• " + s for s in dict.fromkeys(statements))
        )
    questions = []
    motivation = row.get("motivation_field")
    if (
        any(q != motivation for q in row.get("screening_questions", []))
        and profile["permissions"].get("share_answers") is not True
    ):
        questions.append("Confirm permission to reuse routine screening answers")
    for question in row.get("screening_questions", []):
        if question == motivation:
            continue
        value = answer(profile, question, row["url"], language)
        if not value:
            questions.append(
                "Confirm a routine answer or handle personally · " + question
            )
        else:
            packet["answers"][question] = value

    if questions:
        return None, questions
    if motivation:
        if not re.search(
            r"motivat|why|pourquoi|por qu[eé]|warum|interest|int[eé]r[eê]t|inter[eé]s",
            motivation,
            re.I,
        ):
            return None, ["Verify the motivation field · " + motivation]
        # Keep the motivation field short, using only confirmed evidence.
        opening = materials.TEMPLATES[language][2].format(
            title=row["title"], company=row["company"]
        )
        statement = items[0][2]["statement"].strip()
        if len(statement) > 500:
            return None, ["Confirm a shorter motivation answer · " + motivation]
        packet["answers"][motivation] = opening + " " + statement
    include = mode == "always" or (
        mode == "useful" and (len(items) > 1 or bool(row.get("goal_matches")))
    )
    if motivation and row.get("cover_letter") != "required":
        include = False
    if include:
        greeting, opening, *details, closing, signature = packet["body"].split("\n\n")
        if prefs.get("length") == "short":
            details = details[:1]
        if prefs.get("layout") == "bullets":
            details = ["\n".join("• " + d for d in details)]
        if prefs.get("tone") == "direct":
            greeting = closing = ""
        elif prefs.get("tone") == "formal":
            greeting = {
                "en": "Dear Members of the Selection Committee,",
                "fr": "Madame, Monsieur,",
                "es": "Estimado comité de selección:",
            }[language]
        packet["body"] = "\n\n".join(
            x for x in [greeting, opening, *details, closing, signature] if x
        )
    packet["language"] = language
    packet["cv"] = "\n\n".join(cv)
    packet["cover_letter"] = bool(include)
    if not include:
        packet["body"] = packet["subject"] + "\n\n" + profile["signature"].strip()
    packet["editorial"] = dict(
        letter=bool(include),
        sections=list(sections),
        projects=sections.get(labels["projects"], []),
        decision=(
            "Required or relevant supporting evidence"
            if include
            else "Brief introduction sufficient"
        ),
    )
    return packet, []


def local_packet(db, row, facts):
    """Use the same preferences in standalone drafting and the optional queue."""
    if "mode" not in facts and "screening" not in facts and "documents" not in facts:
        return materials.draft(db, row["id"], facts)
    if facts.get("mode") == "research":
        raise ValueError("Research only")
    packet, questions = tailor(db, row, facts)
    if questions:
        raise ValueError(" · ".join(questions))
    return packet


def concerns(row, profile):
    choices.check_exception(profile, row)
    app = row["application"]
    if row.get("status") in ("approved", "documents_prepared"):
        return "manual", [
            "Inspect the existing packet before changing delivery workflows"
        ]
    if app.get("manual_task"):
        return "manual", [app["manual_task"]]
    if row["status"] == "awaiting_authentication":
        return "authentication", ["Sign in personally"]
    if row["status"] == "upload_blocked":
        return "manual", ["Resolve the blocked upload"]
    if row.get("personal_step"):
        return "manual", [row["personal_step"]]
    if row.get("conflicts"):
        return "manual", row["conflicts"]
    if row["status"] == "awaiting_user_information":
        return "information", [app.get("next_action") or "Confirm missing information"]
    issues = list(app.get("blockers", []))
    if app.get("permission_needed"):
        issues.append(app["permission_needed"])
    window = row.get("assessment", {}).get("start_window") or {}
    for exam in profile.get("examination_periods", []):
        if (
            window.get("earliest")
            and window["earliest"] <= exam["to"]
            and window["latest"] >= exam["from"]
        ):
            issues.append("Confirm availability during examinations")
    # An adjacent title alone can be worth pursuing when skills and goals overlap.
    for check in row["checks"]:
        if (
            check == "Adjacent role"
            and row.get("goal_matches")
            and len(row["skills"]) >= 2
            and profile["mode"] != "autonomous"
        ):
            continue
        issues.append(check)
    return "information", list(dict.fromkeys(issues))
