"""Public job board reader and local shortlist builder. Python 3.10+."""

import argparse
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from datetime import date
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, build_opener
from xml.etree.ElementTree import ParseError

import benchmark
import career_context as cv
import choices
import fit
import local_data
import preferences
import tracker
import validation

BOARDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "lever-eu": "https://api.eu.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "p", "li", "div", "td", "tr", "h2", "h3"):
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def plain(s):
    parser = PlainText()
    parser.feed(unescape(s or ""))
    return " ".join(parser.parts).strip()


def normalize(provider, company, payload):
    rows = payload if provider.startswith("lever") else payload["jobs"]
    for row in rows:
        if row.get("isListed") is False:
            continue
        categories = row.get("categories") or {}
        location = row.get("location") or categories.get("location") or ""
        if isinstance(location, dict):
            location = location.get("name", "")
        yield dict(
            company=company,
            title=row.get("title") or row.get("text"),
            location=location,
            remote=str(row.get("workplaceType")).lower() == "remote"
            or row.get("isRemote") is True,
            description=(
                row.get("descriptionPlain")
                or row.get("descriptionText")
                or plain(row.get("description") or row.get("content"))
            )
            + "".join(
                "\n"
                + (str(section["text"]) + ":\n" if section.get("text") else "")
                + plain(section.get("content"))
                for section in row.get("lists") or []
            ),
            url=row.get("absolute_url") or row.get("hostedUrl") or row.get("jobUrl"),
            source=provider,
            reliability="employer",
            pay=benchmark.lever_pay(row.get("salaryRange")),
        )


def fetch(spec):
    provider, token = spec.split(":", 1)
    if (
        provider not in BOARDS
        or not re.fullmatch(r"[\w.-]+", token)
        or token in (".", "..")
    ):
        raise ValueError("Expected provider:board-name")
    with build_opener(NoRedirect).open(
        BOARDS[provider].format(token), timeout=15
    ) as response:
        raw = response.read(12_000_001)
    if len(raw) > 12_000_000:
        raise ValueError("Board exceeded 12 MB")
    return list(normalize(provider, token, json.loads(raw)))


def clean(text):
    return " ".join(
        "".join(
            ch
            for ch in unicodedata.normalize("NFKD", text.casefold())
            if not unicodedata.combining(ch)
        ).split()
    )


def hits(words, text):
    return [
        w
        for w in words
        if w.strip()
        and re.search(r"(?<![\w+#])" + re.escape(clean(w)) + r"(?![\w+#])", clean(text))
    ]


def key(url):
    if any(c.isspace() or ord(c) < 32 or c == chr(92) for c in url):
        raise ValueError("Malformed URL")
    p = urlsplit(url)
    _ = p.port
    if p.scheme != "https" or not p.hostname or p.username is not None:
        raise ValueError("Expected an HTTPS listing")
    params = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
    ]
    return urlunsplit(
        (
            "https",
            p.netloc.lower().removesuffix(":443"),
            p.path.rstrip("/"),
            urlencode(sorted(params)),
            p.fragment,
        )
    )


def distance(origin, target):
    a, b, c, d = map(math.radians, [*origin, *target])
    if not (
        abs(a) <= math.pi / 2
        and abs(c) <= math.pi / 2
        and abs(b) <= math.pi
        and abs(d) <= math.pi
    ):
        raise ValueError("Coordinates must be [latitude, longitude]")
    h = (
        math.sin((c - a) / 2) ** 2
        + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    )
    return 12742 * math.asin(min(1, math.sqrt(h)))


def rank(profile, jobs, vectors=None, comparables=()):
    jobs = [
        (
            dict(j, description=plain(j["description"]))
            if isinstance(j.get("description"), str)
            and re.search(r"<(?:li|br|p|div|td|tr)\b", j["description"], re.I)
            else j
        )
        for j in jobs
    ]
    choices.require(profile, "discovery")
    base_profile = profile
    seen = {key(u) for u in profile.get("applied_urls", [])}
    output = []
    aliases = profile.get("aliases", {})
    for j in jobs:
        try:
            validation.listing(j)
            if "arrangement" in j:
                j = dict(j, remote=j["arrangement"] == "remote")
            url = key(j["url"])
            profile = choices.workload_for(base_profile, url)
            title = j["title"]
            if url in seen or (
                j.get("deadline") and date.fromisoformat(j["deadline"]) < date.today()
            ):
                continue
            role_terms = cv.concepts(profile["roles"], title, clean, aliases)
            roles = list(role_terms)
            adjacent = (
                cv.concepts(profile.get("adjacent_roles", []), title, clean, aliases)
                if not roles
                else {}
            )
            skill_terms = cv.concepts(
                profile.get("skills", []),
                title + " " + j.get("description", ""),
                clean,
                aliases,
            )
            skills = list(skill_terms)
            if cv.concepts(
                profile.get("exclude_titles", []), title, clean, aliases
            ) or not (roles or adjacent or len(skills) >= 2):
                continue
            km = None
            issues = []
            loc = j.get("location") or ""
            if j.get("remote") is True:
                if not profile.get("allow_remote", bool(profile.get("remote"))):
                    continue
                if j.get("eligible_here") is False:
                    continue
                if j.get("eligible_here") is not True:
                    issues.append("Confirm remote eligibility")
                where = "Remote · " + (loc or "region unspecified")
            elif (
                profile.get("origin")
                and j.get("coords")
                and (profile.get("radius_km") is not None or profile.get("commute"))
            ):
                km = distance(profile["origin"], j["coords"])
                if profile.get("radius_km") is not None and km > profile["radius_km"]:
                    continue
                where = f"{loc} · {km:.1f} km"
            else:
                where = loc or "Location unknown"
                if not hits(profile.get("locations", []), loc):
                    issues.append("Check location")
                elif profile.get("radius_km") is not None:
                    issues.append("Check distance")
            hours = j.get("min_hours")
            if hours is None:
                hours = fit.weekly_hours(clean(j.get("description", "")))
                if hours is not None:
                    j = dict(j, min_hours=hours)
            if profile.get("max_hours") is not None:
                if hours is None:
                    issues.append("Verify hours")
                elif hours > profile["max_hours"]:
                    issues.append("Above hours limit")
            if roles and not any(
                clean(x) not in {"git", "github", "html", "css"} for x in skills
            ):
                issues.append("Limited skill evidence")
            if not roles:
                issues.append("Adjacent role")
            if j.get("review"):
                issues.append(str(j["review"]))
            assessment, flags, conflicts = fit.assess(profile, j, skills, clean)
            issues.extend(flags)
            if "Above hours limit" in issues:
                conflicts.append("Above hours limit")
            preferences.evaluate(profile, j, assessment, km, issues, conflicts)
            related = (
                local_data.related(
                    vectors,
                    profile["roles"] + profile.get("skills", []),
                    title + " " + j.get("description", ""),
                    clean,
                )
                if vectors
                else None
            )
            seen.add(url)
            output.append(
                dict(
                    description=j.get("description", ""),
                    language=j.get("language"),
                    **(
                        {"exception": profile["exceptions"][url]}
                        if profile is not base_profile
                        else {}
                    ),
                    **(
                        {
                            key: j[key]
                            for key in ("motivation_field", "email_required")
                            if key in j
                        }
                    ),
                    screening_questions=j.get("screening_questions", []),
                    cover_letter=j.get("cover_letter", "optional"),
                    personal_step=j.get("personal_step"),
                    adjacent_roles=list(adjacent),
                    assessment=assessment,
                    conflicts=conflicts,
                    related=related,
                    deadline=j.get("deadline"),
                    title=title,
                    company=j["company"],
                    url=url,
                    location=where,
                    hours=hours,
                    skills=skills,
                    roles=roles,
                    checks=issues,
                    evidence={"titles": role_terms or adjacent, "skills": skill_terms},
                    source=j.get("source", "import"),
                    pay=j.get("pay", ""),
                )
            )
            preferences.explain(profile, j, output[-1], clean)
        except (AttributeError, KeyError, ValueError, TypeError) as exc:
            print(
                "Skipped incomplete or invalid listing:",
                ascii(str(exc)),
                file=sys.stderr,
            )
    benchmark.compare(
        output, [*jobs, *comparables], clean, key, profile.get("salary", {})
    )
    return sorted(
        output,
        key=lambda x: (
            bool(x["conflicts"]),
            -len(x["goal_matches"]),
            preferences.ORDER[x["fit"]],
            bool(x["checks"]),
            not x["roles"],
            -len(x["skills"]),
            -(x["related"] or {}).get("cosine", 0),
            x["title"],
        ),
    )


def render(rows, offline, errors):
    label = "Imported listings" if offline else "Board search"
    conflicts = sum(bool(row.get("conflicts")) for row in rows)
    parts = [
        """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Career skills · Shortlist</title>
<style>body{max-width:790px;margin:6vh auto;padding:0 5%;font:16px/1.55 system-ui;color:#162e35;background:#f5f6f2}
article{padding:20px 24px;background:white;border-radius:12px;margin:16px 0;border:1px solid #dfe5e0}
small{font-weight:700;letter-spacing:.09em;color:#12604e}h1{font-size:36px;letter-spacing:-1px;margin:6px 0}
h2{font-size:21px;margin:6px 0}a{color:#164944}p{margin:6px 0}strong{color:#954214}</style>""",
        f"<small>CAREER SKILLS / {date.today()}</small><h1>{len(rows)} leads · {conflicts} with conflicts</h1>",
        f"<p>{label} · {errors} source errors · Check requirements before applying.</p>",
    ]
    for r in rows:
        company, title, loc, pay, url = [
            escape(str(r[k])) for k in ("company", "title", "location", "pay", "url")
        ]
        status = escape(" · ".join(r["checks"]))
        if r.get("conflicts"):
            status = "Conflict — " + status
        details = r.get("assessment", {})
        if "workload" in details:
            loc += " · " + "–".join(
                dict.fromkeys(f"{v:g}%" for v in details["workload"])
            )
        if "start_window" in details:
            loc += " · " + escape(details["start_window"]["wording"])
        market = (
            "<p>"
            + escape(" · ".join([r["fit"].capitalize(), r["recommendation"]]))
            + "</p>"
        )
        market += "".join(
            "<p>" + escape(line) + "</p>" for line in r["explanation"][1:]
        )
        if r.get("salary_minimum"):
            market += "<p>Private minimum · " + escape(r["salary_minimum"]) + "</p>"
        for peer in r.get("benchmarks", []):
            links = " ".join(
                f'<a href="{escape(link)}">{i}</a>'
                for i, link in enumerate(peer["sources"], 1)
            )
            market += f'<p>Advertised median · {escape(peer["summary"])} · Sources {links}</p>'
        evidence = escape(
            ", ".join(
                f"{k} → {v}"
                for group in r["evidence"].values()
                for k, v in group.items()
            )
        )
        if pair := r.get("related"):
            evidence += escape(
                f" · {pair['target']} ≈ {pair['listing']} ({pair['cosine']})"
            )
        hours = (
            "Hours unknown" if r["hours"] is None else f"Minimum {r['hours']} h/week"
        )
        parts.append(
            f'<article><small>{company}</small><h2><a href="{url}">{title} ↗</a></h2>'
            f"<p>{loc} · {hours} {pay}</p><p>Keywords found: {evidence}</p>"
            f'<strong>{status or "Review requirements"}</strong>{market}</article>'
        )
    return "".join(parts) + "</html>"


def write_private(path, text):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf8", dir=path.parent, delete=False
    ) as file:
        temp = Path(file.name)
        try:
            file.write(text)
            file.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--vectors", type=Path, help="Offline word vectors JSON for tie-breaking"
    )
    parser.add_argument("--cv", type=Path, help="Suggest skill terms from a local CV")
    parser.add_argument("--cities", type=Path, help="Private city,lat,lon,aliases CSV")
    parser.add_argument("profile", type=Path)
    parser.add_argument("--jobs", type=Path, action="append", default=[])
    parser.add_argument(
        "--compare-board",
        action="append",
        default=[],
        help="Public provider:board for salary comparisons only",
    )
    parser.add_argument("--board", action="append", default=[])
    parser.add_argument("--out", type=Path, default=Path("matches"))
    parser.add_argument(
        "--db", type=Path, help="Persist matches in this private workspace"
    )
    parser.add_argument(
        "--daily",
        action="store_true",
        help="At most one successful discovery per local day per database, run serially",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview sources without network, reads of candidate data or writes",
    )
    args = parser.parse_args(argv)
    if args.daily and (not args.db or not (args.jobs or args.board)):
        parser.error("--daily requires --db and a discovery source")
    if args.dry_run:
        print(
            f"Would search {len(args.jobs)} files and {len(args.board)+len(args.compare_board)} boards. Tracking: {bool(args.db)}. Daily: {args.daily}"
        )
        return 0
    profile = json.loads(args.profile.read_text(encoding="utf8"))
    choices.require(profile, "discovery")
    validation.profile(profile)
    profile["goals"] = list(
        dict.fromkeys(
            profile.get("goals", [])
            + profile.get("industries", [])
            + profile.get("responsibilities", [])
        )
    )
    inputs = {
        p.resolve()
        for p in [args.profile, args.cities, args.cv, args.vectors, *args.jobs]
        if p
    }
    outputs = [args.out.with_suffix(s) for s in (".suggestions.json", ".html", ".json")]
    if args.db:
        outputs.append(args.db)
    targets = {p.resolve() for p in outputs}
    if inputs & targets or len(targets) != len(outputs):
        parser.error("Choose separate paths for inputs, database and reports")
    if args.cv:
        suggestions = cv.extract(args.cv, profile, clean)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        target = args.out.with_suffix(".suggestions.json")
        write_private(target, json.dumps(suggestions, ensure_ascii=False, indent=2))
        print(
            f"{len(suggestions)} potential skill terms in {target}. Review before adding to skills."
        )
        if not args.jobs and not args.board:
            return 0
    if not isinstance(profile.get("roles"), list) or not any(profile["roles"]):
        parser.error("Include at least one target role")
    if args.daily and args.db.exists():
        with tracker.connect(args.db) as db:
            if db.execute(
                "SELECT 1 FROM runs WHERE name='daily' AND day=?",
                (date.today().isoformat(),),
            ).fetchone():
                print("Already completed today.")
                return 0
    jobs = []
    for path in args.jobs:
        batch = json.loads(path.read_text(encoding="utf8"))
        if not isinstance(batch, list) or not all(isinstance(j, dict) for j in batch):
            parser.error("Expected an array of listings")
        jobs.extend(batch)
    errors = 0
    if not args.jobs and not args.board:
        parser.error("Supply --jobs or --board")
    comparables = []
    discovery_errors = 0
    for board, destination in [(b, jobs) for b in args.board] + [
        (b, comparables) for b in args.compare_board
    ]:
        try:
            destination.extend(fetch(board))
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
            IndexError,
        ) as exc:
            errors += 1
            discovery_errors += int(destination is jobs)
            print(ascii(board.split(":")[0]), ascii(str(exc)), file=sys.stderr)
    if discovery_errors and not args.jobs and discovery_errors == len(args.board):
        parser.error("All sources failed. Previous results unchanged.")
    if args.cities:
        cities = cv.lookup(args.cities, clean)
        if profile.get("city") and not profile.get("origin"):
            profile["origin"] = cities.get(clean(profile["city"]))
            if not profile["origin"]:
                parser.error(
                    "Home city unknown or ambiguous. Supply a region or coordinates."
                )
        for job in jobs:
            if not job.get("coords"):
                job["coords"] = cities.get(clean(job.get("location") or ""))
    if profile.get("radius_km") is not None and not profile.get("origin"):
        parser.error("A radius requires origin coordinates or a city with --cities")
    rows = rank(
        profile,
        jobs,
        local_data.load_vectors(args.vectors, clean) if args.vectors else None,
        comparables,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.db:
        with tracker.connect(args.db) as db:
            rows = tracker.ingest(db, rows, key)
    write_private(
        args.out.with_suffix(".html"),
        render(rows, not (args.board or args.compare_board), errors),
    )
    write_private(
        args.out.with_suffix(".json"), json.dumps(rows, indent=2, ensure_ascii=False)
    )
    if args.daily and not errors:
        with tracker.connect(args.db) as db:
            db.execute(
                "INSERT OR REPLACE INTO runs VALUES('daily',?)",
                (date.today().isoformat(),),
            )
    conflicts = sum(bool(row["conflicts"]) for row in rows)
    print(
        f"Leads: {len(rows)} · Records: {len(jobs)} · Conflicts: {conflicts} · Source errors: {errors}"
    )
    if args.compare_board:
        print(
            f"{len(comparables)} comparison records. {sum(bool(r.get('benchmarks')) for r in rows)} leads with salary benchmarks."
        )
    return int(bool(errors))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        sqlite3.Error,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
        ParseError,
    ) as exc:
        sys.exit(f"Check inputs: {exc}")
