"""Policy for explicit constraints, soft preferences and career goals."""

import re

import benchmark
import career_context as cv
import fit

ORDER = {"ideal": 0, "negotiable": 1, "unknown": 1, "stretch": 2, "conflict": 3}


def classify(low, high, minimum=None, maximum=None, floor=None, ceiling=None):
    if low is None:
        return "unknown"
    if (floor is not None and high < floor) or (ceiling is not None and low > ceiling):
        return "conflict"
    if (minimum is not None and high < minimum) or (
        maximum is not None and low > maximum
    ):
        return "stretch"
    if any(
        bound is not None and low < bound <= high for bound in (minimum, floor)
    ) or any(bound is not None and low <= bound < high for bound in (maximum, ceiling)):
        return "negotiable"
    return "ideal"


def evaluate(profile, job, info, km, issues, conflicts):
    fits = {}

    def add(name, state):
        fits[name] = state
        if state != "ideal":
            message = f"{name.capitalize()} · {state}"
            issues.append(message)
            if state == "conflict":
                conflicts.append(message)

    if pref := profile.get("workload"):
        pct = info.get("workload")
        if (
            not pct
            and job.get("min_hours") is not None
            and profile.get("full_time_hours")
        ):
            pct = [100 * job["min_hours"] / profile["full_time_hours"], 100]
        state = classify(
            *(pct or [None, None]),
            pref.get("preferred_min_percent"),
            pref.get("preferred_max_percent"),
            pref.get("hard_min_percent"),
            pref.get("hard_max_percent"),
        )
        add("workload", state)
        if state == "stretch" and not pref.get("flexible", True):
            issues.append("Outside preferred schedule · ask before pursuing")
    if pref := profile.get("commute"):
        if job.get("remote"):
            fits["commute"] = "ideal"
        else:
            add(
                "commute",
                classify(
                    km,
                    km,
                    maximum=pref.get("preferred_max_km"),
                    ceiling=pref.get("hard_max_km"),
                ),
            )
    if pref := profile.get("remote"):
        mode = job.get("arrangement") or (
            "remote"
            if job.get("remote")
            else "onsite" if job.get("remote") is False else None
        )
        if not mode:
            add("remote", "unknown")
        elif pref.get("required") and pref["required"] != mode:
            add("remote", "conflict")
        elif pref.get("preferred") and pref["preferred"] != mode:
            add("remote", "negotiable" if mode == "hybrid" else "stretch")
        else:
            fits["remote"] = "ideal"
    if pref := profile.get("salary"):
        amounts = benchmark.bounds(job.get("pay", ""))
        if amounts and amounts[:2] == (pref["currency"], pref["period"]):
            add(
                "salary",
                classify(
                    *amounts[2:],
                    minimum=pref.get("preferred_min"),
                    floor=pref.get("hard_min"),
                ),
            )
        else:
            add("salary", "unknown")
    if profile.get("availability") or profile.get("available_from"):
        fits["availability"] = info["availability_fit"]
    info["preferences"] = fits


CATEGORIES = {
    "learnable": r"learn on the job|can learn|will teach|training provided|formation assuree|lernen|aprender",
    "preferred": r"preferred|nice to have|optional|a plus|souhaite|atout|wunschenswert|deseable",
    "mandatory": r"required|must|mandatory|requirements?|essential|requis|obligatoire|erforderlich|requisito",
    "stack": r"tech stack|our stack|we use|technologies|nous utilisons|wir nutzen|usamos",
}


def explain(profile, job, row, clean):
    raw = job.get("description", "")
    aliases = profile.get("aliases", {})
    known = profile.get("skills", [])
    transferable = {
        "Kotlin": ["Swift", "React Native", "Android", "Flutter"],
        **profile.get("transferable", {}),
    }
    terms = list(
        dict.fromkeys(
            [*known, *profile.get("skill_vocabulary", []), *cv.SKILLS, *transferable]
        )
    )
    categories = dict(job.get("requirements", {}))
    for term in job.get("required_years", {}):
        categories.setdefault(term, "mandatory")
    heading = None
    lines = re.split(r"[\n;•]|(?<=\.)\s+", raw)
    for text in (
        clause for line in lines for clause in fit.requirement_clauses(clean(line))
    ):
        category = next(
            (
                k
                for k, v in CATEGORIES.items()
                if re.search(r"\b(?:" + v + r")\b", text)
            ),
            None,
        )
        if text.endswith(":"):
            heading = category
        if fit.NEGATED.search(text) or "no prior experience" in text:
            category = "preferred"
        if category or heading:
            for term in cv.concepts(terms, text, clean, aliases):
                categories.setdefault(term, category or heading)
    goals = profile.get("goals", [])
    hits = cv.concepts(goals, job["title"] + " " + raw, clean, aliases)
    row["goal_matches"] = list(hits)
    lines = [
        "Matched · " + ", ".join(row["roles"] + row["adjacent_roles"] + row["skills"])
    ]
    if goals:
        lines.append(
            "Goals · " + (", ".join(hits) or "No stated goal found in listing")
        )
    gaps = []
    bridges = []
    details = []

    def matches(term):
        return [
            key
            for key, value in cv.concepts(known, term, clean, aliases).items()
            if clean(value) == clean(term)
        ]

    for skill, category in categories.items():
        direct = matches(skill)
        sources = next(
            (
                values
                for target, values in transferable.items()
                if clean(target) == clean(skill)
            ),
            [],
        )
        related = (
            sorted({item for source in sources for item in matches(source)})
            if not direct
            else []
        )
        label = "listed in profile" if direct else "not documented"
        if category == "learnable":
            label = "can learn on the job"
        if category == "mandatory" and not direct:
            gaps.append(skill)
        if related:
            bridges.extend(related)
            label += (
                " · transferable from " + ", ".join(related) + " (verify proficiency)"
            )
        lines.append(f"{skill} · {category} · {label}")
        details.append(
            dict(
                skill=skill,
                category=category,
                listed=bool(direct),
                transferable=related,
            )
        )
    if gaps:
        row["checks"].append("Mandatory skills unverified · " + ", ".join(gaps))
    row["requirements"] = details
    row["explanation"] = lines
    states = row["assessment"]["preferences"].values()
    row["fit"] = (
        "conflict"
        if row["conflicts"]
        else max(states, key=ORDER.get, default="unknown")
    )
    row["priority"] = ORDER[row["fit"]]
    if row["conflicts"]:
        advice = "Resolve conflicts before applying"
    elif gaps:
        advice = (
            "Ask whether transferable experience qualifies"
            if bridges
            else "Check mandatory gaps before applying"
        )
    elif row["fit"] == "stretch":
        advice = "Consider only if preferences are flexible"
    elif row["checks"]:
        advice = "Clarify flagged points before applying"
    else:
        advice = "Consider applying after verifying the listing"
    row["recommendation"] = advice
