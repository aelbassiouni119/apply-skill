"""Start windows retain wording. Never assign an unstated year or hemisphere."""

import calendar
import re
from datetime import date

START_CUE = re.compile(
    r"\b(?:starts?|starting|beginning|debut|prise de poste|entree en fonction|"
    r"inicio|incorporacion|eintritt|beginn|arbeitsbeginn|stellenantritt|startdatum)\b"
)
APPLICATION = re.compile(
    r"\b(?:applications?|apply|applying|deadline|bewerbungen?|bewerben|bewerbungsfrist|"
    r"bewerbungsbeginn|bewerbungsstart|candidatures?|postuler|solicitudes|postular)\b"
)


def start_candidates(description, clean):
    """Prefer a stated job start over a bare urgency or month fragment."""
    explicit, fallback = [], []
    for raw in re.split(r"[\n•;|]|(?<=[!?])\s+|(?<=[a-zA-Z])\.\s+", description):
        raw = raw.strip(" \t-*")
        if APPLICATION.search(clean(raw)):
            # A single sentence may contain both recruiting and employment dates.
            # Keep the original characters of each candidate, including date accents.
            parts = re.split(r"(?<=\d{2})\.\s+|,\s+(?=\D)|\s+[–—]\s+", raw)
        else:
            parts = [raw]
        for part in parts:
            text = clean(part)
            if not text:
                continue
            if APPLICATION.search(text):
                # "Applications start" concerns recruitment. A separate job
                # subject in the same clause can still specify the start.
                subject = re.search(
                    r"\b(?:job|role|position|stelle|arbeitsbeginn|stellenantritt|eintritt|startdatum)\b",
                    text,
                )
                if not subject:
                    continue
                text = text[subject.start() :]
                if APPLICATION.search(text) or not START_CUE.search(text):
                    continue
            cue = START_CUE.search(text) or re.search(r"\bab\b", text)
            target = explicit if cue and cue[0] != "ab" else fallback
            target.append((raw, text, cue))
    yield from explicit
    yield from fallback


def window(job, clean, months, month_pattern, exact, parse_exact):
    def result(kind, raw, first=None, last=None):
        return dict(kind=kind, wording=raw, earliest=first, latest=last)

    if "start_date" in job:
        day = job["start_date"]
        return result("fixed", day, day, day)
    for raw, text, cue in start_candidates(job.get("description", ""), clean):
        if re.search(
            r"immediately or by agreement|flexible start(?:ing)? date|start date flexible|by agreement|nach vereinbarung|a convenir|fecha flexible",
            text,
        ):
            return result("flexible", raw)
        if found := exact.search(text):
            try:
                day = parse_exact(found[1])
                return result("fixed", raw, day, day)
            except ValueError:
                return result("invalid", raw)
        if re.search(
            r"\b(?:as soon as possible|immediate start|immediately|asap|des que possible|inicio inmediato|ab sofort)\b",
            text,
        ):
            return result("immediate", raw)
        value = text[cue.end() :].lstrip(" :-") if cue else text
        value = re.sub(r"^(?:date|on|from|le|el|am|ab|prevu|is|in)\b[\s:-]*", "", value)
        month = re.match(
            r"(?:(mid[- ]?|mitte |mi-|mediados de ))?("
            + month_pattern
            + r")(?: (?:de )?(\d{4}))?\b",
            value,
        )
        if (
            month
            and (cue or month[1] or month[3])
            and (cue or not value[month.end() :].strip(" ."))
        ):
            year = int(month[3]) if month[3] else None
            m = months[month[2]]
            lo, hi = (
                (11, 20) if month[1] else (1, calendar.monthrange(year or 2000, m)[1])
            )
            if year:
                return result(
                    "month",
                    raw,
                    date(year, m, lo).isoformat(),
                    date(year, m, hi).isoformat(),
                )
            return result("year_unknown", raw, f"--{m:02}-{lo:02}", f"--{m:02}-{hi:02}")
        season = re.match(
            r"(summer|ete|sommer|verano|winter|hiver|invierno|spring|printemps|fruhling|primavera|autumn|fall|automne|herbst|otono) (\d{4})\b",
            value,
        )
        if season:
            year = int(season[2])
            if job.get("hemisphere") and 1 <= year < 9999:
                start = next(
                    m
                    for m, names in (
                        (3, "spring printemps fruhling primavera"),
                        (6, "summer ete sommer verano"),
                        (9, "autumn fall automne herbst otono"),
                        (12, "winter hiver invierno"),
                    )
                    if season[1] in names.split()
                )
                if job["hemisphere"] == "south":
                    start = (start + 5) % 12 + 1
                end = (start + 1) % 12 + 1
                end_year = year + int(end < start)
                return result(
                    "season_local",
                    raw,
                    date(year, start, 1).isoformat(),
                    date(
                        end_year, end, calendar.monthrange(end_year, end)[1]
                    ).isoformat(),
                )
            # Calendar-year envelope only until local season dates are confirmed.
            return result("season", raw, f"{year:04}-01-01", f"{year:04}-12-31")


def assess(profile, interval, warn):
    pref = profile.get("availability", {})
    hard = pref.get("hard_from") or profile.get("available_from")
    preferred = pref.get("preferred_from")
    if not interval:
        if hard or preferred:
            warn("Confirm start date")
        return "unknown"
    kind = interval["kind"]
    if kind not in ("fixed", "month", "season_local"):
        warn(
            {
                "invalid": "Verify invalid start date",
                "immediate": "Confirm immediate availability",
                "season": "Clarify season and local dates",
                "flexible": "Agree on start date",
                "year_unknown": "Clarify start year",
            }[kind]
        )
        return "negotiable"
    first, last = interval["earliest"], interval["latest"]
    # Bounds are for comparison. Only an explicit day is a single start date.
    span = first if kind == "fixed" else f"{first} to {last}"
    if hard and last < hard:
        label = "Starts" if kind == "fixed" else "Start window"
        warn(f"{label} {span} before availability {hard}", True)
        return "conflict"
    if hard and first < hard:
        warn(f"Clarify start within {first} to {last} against availability {hard}")
        return "negotiable"
    if preferred and first < preferred:
        warn(f"Discuss preferred start from {preferred}")
        return "stretch" if last < preferred else "negotiable"
    if not hard and not preferred:
        warn(f"Confirm availability for {span}")
        return "unknown"
    return "ideal"
