"""Review packets are local snapshots. This module has no delivery mechanism."""

import base64
import hashlib
import json
from datetime import date

import choices
import tracker

TEMPLATES = {
    "en": (
        "Application for {title} at {company}",
        "Dear hiring team,",
        "I am applying for the {title} position at {company}.",
        "Thank you for considering my application.",
    ),
    "fr": (
        "Candidature au poste de {title} chez {company}",
        "Bonjour,",
        "Je vous propose ma candidature au poste de {title} chez {company}.",
        "Merci de votre attention.",
    ),
    "es": (
        "Solicitud para {title} en {company}",
        "Estimado equipo de selección:",
        "Me gustaría presentar mi candidatura al puesto de {title} en {company}.",
        "Gracias por considerar mi candidatura.",
    ),
}


def required(data, field):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Missing text field: " + field)
    return value.strip()


def inventory(facts):
    """Inspect provenance without copying excluded claims into a packet."""
    groups = {
        name: [] for name in ("confirmed", "candidate_claim", "inferred", "unsupported")
    }
    for index, item in enumerate(facts["evidence"], 1):
        status = item.get("status", "candidate_claim")
        if status not in groups:
            raise ValueError(f"Unknown evidence status at item {index}")
        if status == "confirmed":
            if item.get("source") not in ("cv", "candidate_confirmation", "project"):
                raise ValueError(
                    "Confirmed evidence requires a CV, candidate confirmation or project source"
                )
            for field in ("term", "statement", "reference"):
                required(item, field)
        groups[status].append(index)
    return groups


def draft(db, job, facts):
    row = db.execute("SELECT listing,status FROM jobs WHERE id=?", (job,)).fetchone()
    if not row or row["status"] in tracker.INACTIVE:
        raise ValueError("Choose an active job ID")
    listing = json.loads(row["listing"])
    choices.require(facts, "tailoring", listing["url"])
    choices.check_exception(facts, listing)
    terms = {
        v.casefold()
        for group in listing["evidence"].values()
        for pair in group.items()
        for v in pair
    }
    proofs = []
    for index in inventory(facts)["confirmed"]:
        item = facts["evidence"][index - 1]
        if required(item, "term").casefold() in terms:
            proofs.append(
                dict(
                    status="confirmed",
                    source=item["source"],
                    term=item["term"],
                    statement=required(item, "statement"),
                    reference=required(item, "reference"),
                )
            )
    if not proofs:
        raise ValueError("Provide confirmed evidence for a matched title or skill")
    template = facts.get("template") or TEMPLATES.get(facts.get("language"))
    if (
        not isinstance(template, (list, tuple))
        or len(template) != 4
        or not all(isinstance(s, str) for s in template)
    ):
        raise ValueError("Provide four template strings for this language")

    def fill(text):
        return text.replace("{title}", listing["title"]).replace(
            "{company}", listing["company"]
        )

    subject, greeting, opening, closing = map(fill, template)
    body = "\n\n".join(
        [
            greeting,
            opening,
            *dict.fromkeys(p["statement"] for p in proofs),
            closing,
            required(facts, "signature"),
        ]
    )
    return dict(
        job=job,
        listing=listing,
        recipient=listing["url"],
        action="application",
        subject=subject,
        body=body,
        evidence=proofs,
        cv_bullets=[
            dict(statement=p["statement"], reference=p["reference"]) for p in proofs
        ],
        pay=facts.get("pay", ""),
        availability=facts.get("availability_statement", facts.get("availability", "")),
        answers=facts.get("answers", {}),
        documents=[],
    )


def snapshot(db, paths):
    packets = []
    seen = set()
    for path in paths:
        packet = json.loads(path.read_text(encoding="utf8"))
        for field in ("recipient", "action", "subject", "body", "pay", "availability"):
            required(packet, field)
        job = packet["job"]
        if type(job) is not int or job in seen:
            raise ValueError("Expected distinct job IDs")
        seen.add(job)
        row = db.execute(
            "SELECT listing,status FROM jobs WHERE id=?", (job,)
        ).fetchone()
        if (
            not row
            or row["status"] in tracker.INACTIVE
            or packet["listing"] != json.loads(row["listing"])
        ):
            raise ValueError("Inactive or changed listing. Prepare a fresh packet.")
        deadline = packet["listing"].get("deadline")
        if deadline and date.fromisoformat(deadline) < date.today():
            raise ValueError("The application deadline has passed")
        if packet["action"] not in ("application", "enquiry") or not isinstance(
            packet["answers"], dict
        ):
            raise ValueError("Check action and answers")
        if not isinstance(packet["evidence"], list) or not packet["evidence"]:
            raise ValueError("Include supporting evidence")
        inventory = tracker.application(db, job).get("inventory", [])
        for proof in packet["evidence"]:
            if proof not in inventory or proof.get("status") != "confirmed":
                raise ValueError("Regenerate the packet from confirmed evidence")

            for field in ("term", "statement", "reference"):
                required(proof, field)
        if packet.get("cv_bullets") != [
            dict(statement=p["statement"], reference=p["reference"])
            for p in packet["evidence"]
        ]:
            raise ValueError(
                "Each CV bullet must match a confirmed statement and reference"
            )
        documents = packet["documents"]
        if not isinstance(documents, list):
            raise ValueError("documents must be an array of local file names")
        files = []
        for name in documents:
            if not isinstance(name, str) or not name:
                raise ValueError("Expected a document file name")
            document = path.parent / name
            if not document.is_file() or not document.stat().st_size:
                raise ValueError("Missing or empty document")
            fingerprint = hashlib.sha256()
            with document.open("rb") as stream:
                for block in iter(lambda: stream.read(65536), b""):
                    fingerprint.update(block)
            files.append(dict(name=name, sha256=fingerprint.hexdigest()))
        packets.append(dict(packet, documents=files))
    content = json.dumps(
        packets, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
    )
    return content, hashlib.sha256(content.encode()).hexdigest()


def retain(db, packet, path, status):
    job = packet["job"]
    previous = tracker.application(db, job).get("materials", [])
    item = dict(at=tracker.now(), stage=status, path=str(path.resolve()), packet=packet)
    if status == "approved":
        item["attachments"] = []
        for attachment in packet["documents"]:
            raw = (path.parent / attachment["name"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != attachment["sha256"]:
                raise ValueError("Attachment changed during approval")
            item["attachments"].append(base64.b64encode(raw).decode("ascii"))
    tracker.update(
        db,
        job,
        materials=[*previous, item],
        inventory=packet["evidence"],
        salary_expectation=packet["pay"],
    )
    tracker._record(db, job, status)


def approve(db, paths, digest):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    content, actual = snapshot(db, paths)
    if digest != actual:
        raise ValueError("Batch differs from review. Review the complete batch again.")
    cursor = db.execute(
        "INSERT OR IGNORE INTO approvals VALUES(?,?,?)",
        (actual, content, tracker.now()),
    )
    if cursor.rowcount:
        for packet, path in zip(json.loads(content), paths):
            retain(db, packet, path, "approved")
