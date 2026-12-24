"""Compare advertised compensation locally within conservative peer groups."""

import re
from collections import defaultdict
from datetime import date
from statistics import median

import fit
import validation

INTERVALS = {
    "h": "hour",
    "hour": "hour",
    "hourly": "hour",
    "per-hour": "hour",
    "year": "year",
    "annual": "year",
    "yearly": "year",
    "per-year": "year",
    "month": "month",
    "monthly": "month",
    "per-month": "month",
    "week": "week",
    "weekly": "week",
    "per-week": "week",
    "day": "day",
    "daily": "day",
    "per-day": "day",
}
PAY = re.compile(
    r"([A-Z]{3})\s+(\d+(?:\.\d+)?)(?:\s*[-–]\s*(\d+(?:\.\d+)?))?\s*/\s*([a-z-]+)"
)


def lever_pay(value):
    if not isinstance(value, dict):
        return ""
    period = INTERVALS.get(str(value.get("interval")).lower())
    if not period:
        return ""
    text = f"{value.get('currency')} {value.get('min')}-{value.get('max')}/{period}"
    return text if parse(text) else ""


def bounds(text):
    match = PAY.fullmatch(text.strip())
    if not match or match[4] not in INTERVALS:
        return
    low, high = float(match[2]), float(match[3] or match[2])
    if 0 < low <= high < float("inf"):
        return match[1], INTERVALS[match[4]], low, high


def parse(text):
    if limits := bounds(text):
        currency, period, low, high = limits
        return currency, period, low / 2 + high / 2


def compare(rows, jobs, clean, key, salary):
    evidence = {}
    groups = defaultdict(dict)
    targets = {}
    for job in jobs:
        try:
            validation.listing(job)
            url = key(job["url"])
            if (
                job.get("deadline")
                and date.fromisoformat(job["deadline"]) < date.today()
            ):
                continue
            if url in targets or not job.get("location", "").strip():
                continue
            group = (
                clean(job["title"]),
                clean(job["location"]),
                job.get("arrangement") or ("remote" if job.get("remote") else "onsite"),
                *(
                    clean(job.get(k, ""))
                    for k in (
                        "country",
                        "region",
                        "career_stage",
                        "industry",
                        "specialisation",
                    )
                ),
                job.get("seniority"),
                tuple(fit.percentage(job, clean) or []),
                job.get("min_hours"),
            )
            targets.setdefault(url, (group, parse(job.get("pay", ""))))
            if pay := parse(job.get("pay", "")):
                published = job.get("published")
                reliability = job.get("reliability", "unknown")
                if reliability == "low" or (
                    published
                    and not 0
                    <= (date.today() - date.fromisoformat(published)).days
                    <= 365
                ):
                    continue
                evidence[url] = dict(
                    published=published,
                    reliability=reliability,
                    company=job["company"],
                    range=bounds(job["pay"])[2:],
                )
                groups[group][url] = pay
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    for row in rows:
        if salary.get("hard_min") is not None:
            row["salary_minimum"] = (
                f"{salary['currency']} {salary['hard_min']:g}/{salary['period']}"
            )
        if row["url"] not in targets:
            continue
        group, target = targets[row["url"]]
        peers = defaultdict(dict)
        for url, (currency, period, amount) in groups[group].items():
            if url != row["url"] and (not target or target[:2] == (currency, period)):
                peers[currency, period][url] = amount
        for (currency, period), values in sorted(peers.items()):
            if len(values) < 3:
                continue
            mid = median(values.values())
            summary = f"{currency} {mid:g}/{period} · n={len(values)}"
            minimum = min(evidence[u]["range"][0] for u in values)
            maximum = max(evidence[u]["range"][1] for u in values)
            trusted = {
                u: v
                for u, v in values.items()
                if evidence[u]["published"]
                and evidence[u]["reliability"] in ("verified", "employer")
            }
            employers = {clean(evidence[u]["company"]) for u in trusted}
            recommendation = median(trusted.values()) if len(employers) >= 3 else None
            summary += f" · Range {minimum:g}–{maximum:g}"
            if recommendation is not None:
                summary += f" · Suggested {recommendation:g}"
            row.setdefault("benchmarks", []).append(
                dict(
                    currency=currency,
                    period=period,
                    median=mid,
                    observed_range=[minimum, maximum],
                    recommended_expectation=recommendation,
                    sample_size=len(values),
                    source_details={u: evidence[u] for u in values},
                    sources=values,
                    summary=summary,
                    as_of=date.today().isoformat(),
                )
            )
