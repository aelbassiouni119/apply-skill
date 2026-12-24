"""Validate local search settings and vacancy fields before matching."""

import math


def numeric(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def point(coords):
    if coords is not None and not (
        isinstance(coords, list)
        and len(coords) == 2
        and numeric(coords[0], -90, 90)
        and numeric(coords[1], -180, 180)
    ):
        raise ValueError("Expected [latitude, longitude] in decimal degrees")


def words(values):
    return isinstance(values, list) and all(
        isinstance(v, str) and v.strip() for v in values
    )


def profile(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    for field in (
        "roles",
        "skills",
        "locations",
        "exclude_titles",
        "applied_urls",
        "skill_vocabulary",
        "adjacent_roles",
        "industries",
        "responsibilities",
    ):
        if not words(data.get(field, [])):
            raise ValueError(f"{field} must be a list of nonempty strings")
    if not isinstance(data.get("allow_remote", False), bool):
        raise ValueError("allow_remote must be a boolean")
    aliases = data.get("aliases", {})
    if not isinstance(aliases, dict) or not all(
        k.strip() and words(v) for k, v in aliases.items()
    ):
        raise ValueError("Expected alias names mapped to lists of variants")
    preferences(data)
    constraints(data, True)
    point(data.get("origin"))
    for field, limit in [("max_hours", 168), ("radius_km", math.inf)]:
        if field in data and not numeric(data[field], 0, limit):
            raise ValueError(f"Invalid {field}")


def listing(data):
    if not words([data.get(k) for k in ("company", "title", "url")]):
        raise ValueError("Expected company, title and URL")
    for field in ("description", "location", "pay", "review", "source"):
        if not isinstance(data.get(field, ""), str):
            raise ValueError(f"Expected text for {field}")
    for field in ("remote", "eligible_here"):
        if field in data and not isinstance(data[field], bool):
            raise ValueError(f"Expected boolean for {field}")
    if "min_hours" in data and not numeric(data["min_hours"], 0, 168):
        raise ValueError("Invalid minimum hours")
    if not words(data.get("screening_questions", [])) or data.get(
        "cover_letter", "optional"
    ) not in ("required", "optional", "omit"):
        raise ValueError("Check screening questions and letter policy")
    if "email_required" in data and type(data["email_required"]) is not bool:
        raise ValueError("Invalid email requirement")
    for field in ("language", "personal_step", "motivation_field"):
        if field in data and not words([data[field]]):
            raise ValueError("Expected text for " + field)
    metadata(data)
    constraints(data, False)
    point(data.get("coords"))


def constraints(data, candidate):
    from datetime import date

    import fit

    for field in (
        ("max_percent", "full_time_hours", "experience_years")
        if candidate
        else ("min_percent", "max_percent", "min_years")
    ):
        upper = 168 if field == "full_time_hours" else 100
        if field in data and not numeric(data[field], 0, upper):
            raise ValueError("Invalid " + field)
    if data.get("full_time_hours", 1) == 0:
        raise ValueError("Full-time hours must be positive")
    if not candidate and (
        "max_percent" in data
        and "min_percent" not in data
        or data.get("min_percent", 1) > data.get("max_percent", 100)
    ):
        raise ValueError("Expected an ordered workload range")
    field = "available_from" if candidate else "start_date"
    if data.get(field) is not None and (
        not isinstance(data[field], str)
        or date.fromisoformat(data[field]).isoformat() != data[field]
    ):
        raise ValueError("Use YYYY-MM-DD for " + field)
    if "seniority" in data and data["seniority"] not in fit.LEVELS:
        raise ValueError("Expected junior, mid, senior or lead")
    field = "skill_years" if candidate else "required_years"
    values = data.get(field, {})
    if not isinstance(values, dict) or not all(
        k.strip() and numeric(v, 0, 100) for k, v in values.items()
    ):
        raise ValueError("Expected skill names mapped to years")
    if candidate:
        modes = data.get("proficiency", {})
        if not isinstance(modes, dict) or not all(
            k.strip() and v in ("independent", "assisted", "studied")
            for k, v in modes.items()
        ):
            raise ValueError(
                "Expected skill names mapped to independent, assisted or studied"
            )


def preferences(data):
    import re
    from datetime import date

    if not words(data.get("goals", [])):
        raise ValueError("Expected a list of career goals")
    links = data.get("transferable", {})
    if not isinstance(links, dict) or not all(
        k.strip() and words(v) for k, v in links.items()
    ):
        raise ValueError("Expected destination skills mapped to transferable skills")
    sections = {
        "workload": (
            "preferred_min_percent",
            "preferred_max_percent",
            "hard_min_percent",
            "hard_max_percent",
            "flexible",
        ),
        "commute": ("preferred_max_km", "hard_max_km"),
        "remote": ("preferred", "required"),
        "availability": ("preferred_from", "hard_from"),
        "salary": ("currency", "period", "preferred_min", "hard_min"),
    }
    for section, fields in sections.items():
        settings = data.get(section, {})
        if not isinstance(settings, dict) or set(settings) - set(fields):
            raise ValueError("Invalid settings for " + section)
        if (
            section == "salary"
            and settings
            and (
                not re.fullmatch("[A-Z]{3}", settings.get("currency", ""))
                or settings.get("period")
                not in ("hour", "day", "week", "month", "year")
            )
        ):
            raise ValueError("Salary requires currency and period")
        for name, value in settings.items():
            if value is None or name in ("currency", "period"):
                continue
            if name == "flexible":
                valid = isinstance(value, bool)
            elif section == "remote":
                valid = value in ("onsite", "hybrid", "remote")
            elif section == "availability":
                valid = (
                    isinstance(value, str)
                    and date.fromisoformat(value).isoformat() == value
                )
            else:
                valid = numeric(value, 0, 100 if section == "workload" else math.inf)
            if not valid:
                raise ValueError("Invalid " + name)
    w = data.get("workload", {})
    for prefix in ("preferred", "hard"):
        low = w.get(prefix + "_min_percent")
        high = w.get(prefix + "_max_percent")
        if low is not None and high is not None and low > high:
            raise ValueError("Reversed workload range")


def metadata(data):
    from datetime import date

    if data.get("hemisphere", "north") not in ("north", "south"):
        raise ValueError("Expected north or south hemisphere")
    requirements = data.get("requirements", {})
    if not isinstance(requirements, dict) or not all(
        k.strip() and v in ("mandatory", "preferred", "stack", "learnable")
        for k, v in requirements.items()
    ):
        raise ValueError("Invalid skill requirements")
    if data.get("arrangement", "onsite") not in ("onsite", "hybrid", "remote"):
        raise ValueError("Invalid arrangement")
    if (
        "remote" in data
        and "arrangement" in data
        and data["remote"] != (data["arrangement"] == "remote")
    ):
        raise ValueError("Inconsistent remote fields")
    for field in ("country", "region", "career_stage", "industry", "specialisation"):
        if field in data and not words([data[field]]):
            raise ValueError("Invalid " + field)
    if data.get("reliability", "unknown") not in (
        "employer",
        "verified",
        "unknown",
        "low",
    ):
        raise ValueError("Invalid source reliability")
    if (
        "published" in data
        and date.fromisoformat(data["published"]).isoformat() != data["published"]
    ):
        raise ValueError("Use YYYY-MM-DD for published")
