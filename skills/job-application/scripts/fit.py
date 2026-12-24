"""Conservative requirement checks. A text hit is never proof of proficiency."""

import re
from datetime import date

import career_context as cv
import timing

LEVELS = ("junior", "mid", "senior", "lead")
SENIOR = (
    r"junior|entry[- ]level|debutant|principiante",
    r"mid[- ]level|intermediaire|intermedio",
    r"senior|sr|sénior|confirme|experimentado",
    r"lead|principal|staff engineer",
)
PERCENT = re.compile(
    r"(?<![\d.,])(\d{1,3})\s*%?(?:\s*(?:[-–—]|to|bis|a)\s*(\d{1,3}))?\s*%"
)
CONTEXT = r"working student|werkstudent(?:in)?|availability|available|workload|fte|commitment|pensum|beschaftigungsgrad|arbeitspensum|taux d.occupation|activite|disponibilite|disponibilidad|occupation|work rate|work schedule|workload percentage|jornada|dedicacion|temps de travail|employment|working time|position|work time|stelle"
WORDS = {
    word: i
    for line in (
        "zero one two three four five six seven eight nine ten",
        "zero un deux trois quatre cinq six sept huit neuf dix",
        "cero uno dos tres cuatro cinco seis siete ocho nueve diez",
        "null ein zwei drei vier funf sechs sieben acht neun zehn",
    )
    for i, word in enumerate(line.split())
}
YEARS = re.compile(
    r"\b(\d{1,2}(?:\.\d+)?|"
    + "|".join(WORDS)
    + r")\s*(?:\+|[-–]\s*\d{1,2})?\s*(?:years?|yrs?|ans?|annees?|anos?|jahre[n]?)\b"
)
MONTHS = {
    word: index
    for language in (
        "january february march april may june july august september october november december",
        "janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre",
        "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
        "januar februar marz april mai juni juli august september oktober november dezember",
    )
    for index, word in enumerate(language.split(), 1)
}
MONTH = "(?:" + "|".join(MONTHS) + ")"
START = re.compile(
    r"\b(?:start(?:ing)?(?: date)?|starts|beginning|debut|prise de poste|entree en fonction|inicio|incorporacion|eintritt|beginn|arbeitsbeginn|stellenantritt|startdatum)\s*(?:on|from|le|el|am|ab|prevu|is)?\s*[:\-]?\s*"
    r"(\d{4}-\d\d-\d\d|\d{2}\.\d{2}\.\d{4}|\d{1,2}(?:er|\.)? (?:de )?"
    + MONTH
    + r" (?:de )?\d{4}|"
    + MONTH
    + r" \d{1,2},? \d{4})\b"
)


def start_date(value):
    if "-" in value:
        return date.fromisoformat(value).isoformat()
    if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", value):
        day, month, year = map(int, value.split("."))
        return date(year, month, day).isoformat()
    numbers = re.findall(r"\d+", value)
    month = next(MONTHS[w] for w in value.split() if w in MONTHS)
    return date(int(numbers[1]), month, int(numbers[0])).isoformat()


OPTIONAL = r"\b(?:preferred|optional|a plus|von vorteil|desirable|nice to have|ideally|souhaite[e]?s?|atout|facultatif|deseable|preferible|wunschenswert)\b"


def workload(title, description):
    for value in (description, title):
        for match in PERCENT.finditer(value):
            before = value[: match.start()].rstrip(" :(-")
            after = value[match.end() :].lstrip(" )-")
            if re.match(
                r"(?:remote|teletravail|remoto|home office|travel|bonus|commission|equity|performance|improvement|growth|increase|paid|coverage|of)\b",
                after,
            ):
                continue
            if re.search(
                r"(?:remote|teletravail|remoto|bonus|travel|commission|equity|performance|improvement|growth|increase)(?: by| rate| allowance)?$",
                before,
            ):
                continue
            context = re.search(
                r"(?:" + CONTEXT + r")(?: of| de| at| von)?$", before
            ) or re.match(r"(?:" + CONTEXT + r")\b", after)
            if (
                not context
                and value != title
                and (before or after)
                and not re.fullmatch(r"[\s.()]*", before + after)
            ):
                continue
            lo, hi = int(match[1]), int(match[2] or match[1])
            if 0 < lo <= hi <= 100:
                return [lo, hi]
    if re.search(
        r"\b(?:full[- ]time|temps plein|jornada completa|vollzeit)\b",
        title + " " + description,
    ):
        return [100, 100]


# Bound requirement qualifiers to their own clause. A list such as
# "Python and SQL are required" still shares one predicate.
NEGATED = re.compile(
    r"\b(?:no minimum of|not (?:required|mandatory|necessary|needed|essential|a requirement)|"
    r"(?:is|are)n['’]t (?:required|mandatory|necessary|needed)|"
    r"(?:do not|don['’]t) (?:require|need)|"
    r"keine voraussetzung|kein muss|nicht (?:erforderlich|vorausgesetzt|notwendig|zwingend|erwartet|verlangt)|"
    r"kein(?:e|en|er)? (?:mindestens )?(?=(?:\d+|\w+) jahr)|"
    r"pas (?:requis|obligatoire|necessaire)|no (?:se requiere|es obligatorio|es necesario))\b"
)
PREDICATE = re.compile(
    r"\b(?:requires?|required|mandatory|necessary|needed|preferred|optional|mindestens|"
    r"erforderlich|vorausgesetzt|notwendig|erwartet|verlangt|wunschenswert)\b"
)


def requirement_clauses(text):
    for clause in re.split(r"\b(?:but|whereas|aber|jedoch|sondern|mais|pero)\b", text):
        start = 0
        predicates = list(PREDICATE.finditer(clause))
        # Avoid repeatedly rescanning the whole listing for long skill lists.
        last_predicate = predicates[-1].start() if predicates else -1
        for sep in re.finditer(r",\s*|\b(?:and|und|et|y|or|oder)\s+", clause):
            if YEARS.match(clause, sep.end()) or (
                last_predicate >= sep.end()
                and PREDICATE.search(clause, start, sep.start())
            ):
                yield clause[start : sep.start()]
                start = sep.end()
        yield clause[start:]


def experience(text, terms, aliases, clean):
    for sentence in re.split(r"[;!?\n]|(?<!\d)\.|\.(?!\d)", text):
        if YEARS.search(sentence):
            for clause in requirement_clauses(sentence):
                if not NEGATED.search(clause):
                    yield from clause_experience(clause, terms, aliases, clean)


def clause_experience(text, terms, aliases, clean):
    for match in YEARS.finditer(text):
        before = text[: match.start()][-80:]
        after = text[match.end() :][:80]
        if re.search(r"\b(?:up to|max(?:imum)?|hasta|moins de)\s*$", before):
            continue
        context = before + " " + after
        # Prefer skills immediately following the duration. Stop at another requirement.
        scope = re.split(r"\b(?:and|or|et|y|und)\s+(?=\d)|,", after)[0]
        found = cv.concepts(terms, scope, clean, aliases)
        if not found:
            found = cv.concepts(terms, before.split(",")[-1], clean, aliases)
        if not found and not re.search(
            r"experien|erfahrung|working with|using|minimum|requir|at least|mindestens|requis",
            context,
        ):
            continue
        years = WORDS[match[1]] if match[1] in WORDS else float(match[1])
        if years and not re.search(
            r"founded|company history|in business|since our founding", context
        ):
            yield years, list(found), bool(re.search(OPTIONAL, context))


def percentage(job, clean):
    if "min_percent" in job:
        return [job["min_percent"], job.get("max_percent", job["min_percent"])]
    description = job.get("description", "")
    previous = ""
    for section in re.split(r"[\n•·|;]|(?<=\w)\.\s+|(?<=%)\.\s+", description):
        part = clean(section).strip(" -*()[].")
        part = re.sub(
            r"^(?:job details|details|key facts|position details|stelleninformationen)\s*:\s*",
            "",
            part,
        )
        excluded = re.search(
            r"\b(?:remote|teletravail|bonus|performance|commission|equity|travel|improvement|growth)\b",
            previous,
        )
        if part:
            previous = part
        if not excluded and PERCENT.fullmatch(part) and (span := workload("", part)):
            return span
    return workload(clean(job["title"]), clean(description))


def weekly_hours(text):
    """Only exact weekly amounts or explicit minima, never upper bounds."""
    matches = list(
        re.finditer(
            r"(?<![\d.,])([1-9]\d{0,2})\s*(?:hours?|hrs?|h|heures?|stunden|horas?)\s*(?:/|per |a |par |pro |por )\s*(?:week|semaine|woche|semana)\b",
            text,
        )
    )
    if len(matches) != 1:
        return None
    m = matches[0]
    prefix = re.split(r"[.;!?]", text[: m.start()])[-1]
    if re.search(
        r"(?:[-–—]|\d+\s+(?:and|or|et|a|und|y)|\b(?:to|bis|up to|at most|maximum|max|jusqu.a|hasta|bis zu|under|less than|about|around))\s*:?\s*$|\b(?:not|optional|preferred)\b",
        prefix,
    ):
        return None
    if re.match(r"\s*(?:maximum|preferred|optional|or less)\b", text[m.end() :]):
        return None
    hours = int(m[1])
    return hours if hours <= 168 else None


DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
DAY_NAMES = {
    word: day
    for names in (
        "monday tuesday wednesday thursday friday saturday sunday",
        "montag dienstag mittwoch donnerstag freitag samstag sonntag",
        "lundi mardi mercredi jeudi vendredi samedi dimanche",
        "lunes martes miercoles jueves viernes sabado domingo",
    )
    for word, day in zip(names.split(), DAYS)
}
DAY = r"\b(?:" + "|".join(DAY_NAMES) + r")s?\b"


def weekday(word):
    return DAY_NAMES.get(word) or DAY_NAMES.get(word.removesuffix("s"))


def check_weekdays(profile, text, clean, info, warn):
    required = []
    for clause in re.split(r"[.;!?]", text):
        if re.search(
            OPTIONAL + r"|\b(?:not|no|nicht|pas|interviews?|appointments?)\b", clause
        ):
            continue
        match = re.search(
            r"\b(?:available|availability|must work|work required|verfugbar|disponibles?|disponibilidad)\s+(?:(?:on|every|les|le|am|los|el)\s+)?("
            + DAY
            + r"(?:(?:,\s*|\s+)(?:(?:and|und|et|y|&)\s+)?"
            + DAY
            + r")*)",
            clause,
        )
        if not match:
            continue
        schedule = match[1]
        if re.match(
            r"\s*(?:(?:or|oder|ou|o|through|until|to|bis|au)\b|[-–—/])",
            clause[match.end() :],
        ):
            continue
        required.extend(weekday(word) for word in re.findall(DAY, schedule))
    if not required:
        return
    info["required_weekdays"] = list(dict.fromkeys(required))
    days = profile.get("regular_availability")
    if isinstance(days, dict):
        days = days.get("weekdays")
    available = (
        {weekday(clean(w)) if isinstance(w, str) else None for w in days}
        if isinstance(days, list)
        else {None}
    )
    known = None not in available
    missing = [d for d in info["required_weekdays"] if not known or d not in available]
    info["weekday_fit"] = (
        "unknown" if not known else "conflict" if missing else "confirmed"
    )
    if missing:
        warn(
            ("Unavailable on " if known else "Confirm availability on ")
            + ", ".join(missing),
            known,
        )


def assess(profile, job, matched, clean):
    title = clean(job["title"])
    text = clean(job.get("description", ""))
    aliases = profile.get("aliases", {})
    checks, conflicts = [], []
    info = {}

    def warn(message, conflict=False):
        checks.append(message)
        if conflict:
            conflicts.append(message)

    check_weekdays(profile, text, clean, info, warn)
    pct = percentage(job, clean)
    if pct:
        info["workload"] = pct
        low, high = pct
        limit = profile.get("max_percent")
        if "max_hours" in profile and "full_time_hours" in profile:
            limit = min(
                limit if limit is not None else 100,
                100 * profile["max_hours"] / profile["full_time_hours"],
            )
        if limit is None and not profile.get("workload"):
            warn(f"Verify workload: {low:g}% minimum")
        elif limit is not None and low > limit:
            warn(f"Workload {low:g}% exceeds {limit:g}% limit", True)
        elif limit is not None and high > limit:
            warn(f"Confirm lower workload in {low:g}–{high:g}% range")
    elif "max_percent" in profile:
        if job.get("min_hours") is not None and "full_time_hours" in profile:
            if (
                job["min_hours"]
                > profile["full_time_hours"] * profile["max_percent"] / 100
            ):
                warn("Weekly hours exceed workload limit", True)
        else:
            warn("Verify workload percentage")

    interval = timing.window(job, clean, MONTHS, MONTH, START, start_date)
    if interval:
        info["start_window"] = interval
        if interval["kind"] == "fixed":
            info["start_date"] = interval["earliest"]
    info["availability_fit"] = timing.assess(profile, interval, warn)

    level = job.get("seniority")
    if not level:
        for index in reversed(range(len(LEVELS))):
            if re.search(r"\b(?:" + SENIOR[index] + r")\b", title):
                level = LEVELS[index]
                break
    if not level and re.search(
        r"\b(?:senior[- ]level|senior (?:experience|profile|developer|engineer)|profil senior|nivel senior)\b",
        text,
    ):
        level = "senior"
    if level:
        info["seniority"] = level
        candidate = profile.get("seniority")
        if candidate and LEVELS.index(level) > LEVELS.index(candidate):
            warn(f"Seniority gap: {level} vs {candidate}", True)
        elif not candidate and level in ("senior", "lead"):
            warn(f"Check {level} seniority")

    def lookup(field, term):
        values = profile.get(field, {})
        for key, value in values.items():
            if clean(key) == clean(term):
                return value
        # Require a whole concept alias. React alone does not establish React Native.
        for key, variant in cv.concepts(list(values), term, clean, aliases).items():
            if clean(variant) == clean(term):
                return values[key]

    terms = list(
        dict.fromkeys(
            [
                *matched,
                *profile.get("skill_years", {}),
                *profile.get("proficiency", {}),
                *profile.get("skill_vocabulary", []),
                *cv.SKILLS,
            ]
        )
    )
    requirements = [
        (value, [key], False) for key, value in job.get("required_years", {}).items()
    ]
    if "min_years" in job:
        requirements.append((job["min_years"], [], False))
    explicit = {clean(key) for key in job.get("required_years", {})}
    for duration, skills, optional in experience(
        title + ". " + text, terms, aliases, clean
    ):
        if skills:
            remaining = [s for s in skills if clean(s) not in explicit]
            if remaining:
                requirements.append((duration, remaining, optional))
        elif "min_years" not in job:
            requirements.append((duration, [], optional))
    required = set()
    for duration, skills, optional in requirements:
        for skill in skills or [None]:
            if skill:
                required.add(skill)
            actual = (
                lookup("skill_years", skill)
                if skill
                else profile.get("experience_years")
            )
            label = skill or "Experience"
            info.setdefault("experience", []).append(
                dict(skill=skill, years=duration, preferred=optional)
            )
            if actual is None or actual < duration:
                kind = "preferred" if optional else "minimum"
                gap = "unverified" if actual is None else f"{actual:g} documented"
                warn(
                    f"{label}: {duration:g} years {kind}, {gap}",
                    actual is not None and not optional,
                )

    for skill in sorted(set(matched) | required):
        mode = lookup("proficiency", skill)
        if mode:
            info.setdefault("proficiency", {})[skill] = mode
        if mode in ("assisted", "studied"):
            label = "AI-assisted" if mode == "assisted" else "studied only"
            warn(f"{skill}: {label}, verify independent proficiency")
        elif not mode and skill in required:
            warn(f"{skill}: verify independent proficiency")
    return info, list(dict.fromkeys(checks)), conflicts
