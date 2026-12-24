"""Manage a private Career Skills workspace."""

import argparse
import json
import os
import sqlite3
from datetime import date
from pathlib import Path

import application_queue
import candidate
import choices
import materials
import tracker
import workflow


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("private/career.sqlite"))
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("overview", help="Show progress and response metrics")
    flow = actions.add_parser(
        "run", help="Review shortlisted applications or execute an authorised selection"
    )
    flow.add_argument("profile", type=Path)
    flow.add_argument("--ids", nargs="+", type=int)
    flow.add_argument("--batch", help="Name of this private answer batch")
    flow.add_argument("--confirm", help="Exact selection digest")
    flow.add_argument(
        "--execute", action="store_true", help="Use a predefined autonomous policy"
    )
    flow.add_argument(
        "--live",
        action="store_true",
        help="Retired. Use email PROFILE ID for individual review",
    )
    onboard = actions.add_parser(
        "onboard", help="Summarise known facts and unanswered questions for one task"
    )
    onboard.add_argument("profile", type=Path)
    onboard.add_argument("task", choices=choices.TASKS)
    onboard.add_argument(
        "--brief", type=Path, help="Current structured brief, read only"
    )
    onboard.add_argument("--document", type=Path, action="append", default=[])
    onboard.add_argument(
        "--responses", type=Path, help="Apply confirmed private answers"
    )
    onboard.add_argument(
        "--all", action="store_true", help="Show every relevant optional setting"
    )
    onboard.add_argument("--resume", action="store_true")
    answers = actions.add_parser(
        "answers", help="View, forget or export private routine answers"
    )
    answers.add_argument("profile", type=Path)
    operation = answers.add_mutually_exclusive_group()
    operation.add_argument("--forget", type=int, help="One-based answer number")
    operation.add_argument("--export", type=Path)
    migrate = actions.add_parser(
        "migrate", help="Write a separate profile with conservative defaults"
    )
    migrate.add_argument("profile", type=Path)
    migrate.add_argument("output", type=Path)
    inbox = actions.add_parser(
        "inbox", help="Import authorised local thread metadata only"
    )
    inbox.add_argument("profile", type=Path)
    inbox.add_argument("events", type=Path)
    mail = actions.add_parser(
        "email", help="Preview one application email or act on a current review"
    )
    mail.add_argument("profile", type=Path)
    mail.add_argument("id", type=int)
    mail.add_argument("--batch")
    decision = mail.add_mutually_exclusive_group()
    for flag in ("approve-once", "reject", "defer"):
        decision.add_argument("--" + flag, metavar="TOKEN")
    remember = actions.add_parser(
        "remember",
        help="Merge confirmed routine answers from private JSON into a profile",
    )
    remember.add_argument("profile", type=Path)
    remember.add_argument("answers", type=Path)
    forms = actions.add_parser(
        "portal",
        help="Preview or fill explicitly permitted browser forms. Never submits.",
    )
    forms.add_argument("profile", type=Path)
    forms.add_argument("--batch")
    forms.add_argument("--ids", type=int, nargs="+", required=True)
    forms.add_argument(
        "--fill", action="store_true", help="Open a visible review session"
    )
    forms.add_argument(
        "--auto",
        action="store_true",
        help="Detect the portal and steps for these shortlisted URLs. With --fill share name and email unless overridden.",
    )
    forms.add_argument(
        "--share",
        nargs="+",
        help="Replace the automatic disclosure list with specific contact fields, cv, letter or answers",
    )
    audit = actions.add_parser(
        "inventory", help="Group evidence by review status and list item numbers"
    )
    audit.add_argument("facts", type=Path)
    actions.add_parser("list", help="List tracked jobs and IDs")
    queue = actions.add_parser(
        "queue", help="Group active applications by who can act next"
    )
    for command in (queue,):
        command.add_argument(
            "--facts",
            type=Path,
            help="Check local packet readiness against confirmed evidence",
        )
    queue.add_argument(
        "--prepare",
        type=Path,
        metavar="DIR",
        help="Draft all ready applications locally, without sending",
    )
    queue.add_argument(
        "--json", action="store_true", help="Print grouped queue as JSON"
    )
    mark = actions.add_parser("mark", help="Record a status, never sends anything")
    mark.add_argument("id", type=int)
    mark.add_argument("status", choices=(*tracker.STATES, *tracker.ALIASES))
    note = actions.add_parser(
        "update",
        help="Update a private plan including manual_task or permission_needed",
    )
    note.add_argument("id", type=int)
    note.add_argument("file", type=Path)
    confirm = actions.add_parser(
        "confirm-submission", help="Record an inspected employer receipt"
    )
    confirm.add_argument("id", type=int)
    confirm.add_argument("receipt", type=Path)
    confirm.add_argument("--checked", action="store_true", required=True)
    show = actions.add_parser(
        "show", help="Inspect one private application and retained packets"
    )
    show.add_argument("id", type=int)
    draft = actions.add_parser("draft", help="Create an editable application packet")
    draft.add_argument("id", type=int)
    draft.add_argument("facts", type=Path)
    draft.add_argument("output", type=Path)
    for name in ("review", "approve"):
        command = actions.add_parser(name)
        command.add_argument("packets", type=Path, nargs="+")
        if name == "approve":
            command.add_argument(
                "--confirm", required=True, help="Full digest from human review"
            )
    init = actions.add_parser("init", help="Create a minimal private profile")
    init.add_argument("--role", action="append", required=True)
    init.add_argument("--skill", action="append", default=[])
    init.add_argument("--remote", action="store_true")
    export = actions.add_parser(
        "export", help="Copy tracker and approval history to private JSON"
    )
    export.add_argument("output", type=Path)
    delete = actions.add_parser("delete", help="Delete all records from this workspace")
    delete.add_argument("--confirm", required=True, choices=["DELETE"])
    args = parser.parse_args(argv)

    def read(path):
        return json.loads(path.read_text(encoding="utf8"))

    def display(data):
        print(json.dumps(data, indent=2, ensure_ascii=False))

    if args.action in ("onboard", "migrate", "answers"):
        import search

        data = read(args.profile)
        if args.action == "onboard":
            import career_context

            if args.responses:
                data = choices.revise(data, args.task, read(args.responses))
                candidate.validate(data)
                search.write_private(
                    args.profile, json.dumps(data, indent=2, ensure_ascii=False)
                )
            docs = [
                dict(
                    source=path.name,
                    terms=list(career_context.extract(path, data, search.clean)),
                )
                for path in args.document
            ]
            display(
                choices.intake(
                    data,
                    args.task,
                    read(args.brief) if args.brief else None,
                    docs,
                    args.resume,
                    args.all,
                )
            )
            return
        if args.action == "answers":
            entries = data.get("screening", [])
            if args.forget is not None:
                if not 1 <= args.forget <= len(entries):
                    raise ValueError("Unknown answer number")
                entries.pop(args.forget - 1)
                search.write_private(
                    args.profile, json.dumps(data, indent=2, ensure_ascii=False)
                )
                print(
                    "Removed from profile. Review previously prepared copies separately."
                )
                return
            if not args.export:
                display([dict(entry, number=i) for i, entry in enumerate(entries, 1)])
                return
            output, value = args.export, entries
        else:
            output, value = args.output, choices.migrate(data)
        with output.open("x", encoding="utf8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
        return
    if args.action == "remember":
        import search

        data = json.loads(args.profile.read_text(encoding="utf8"))
        incoming = json.loads(args.answers.read_text(encoding="utf8"))
        if not isinstance(incoming, list) or not incoming:
            raise ValueError("Supply a list of confirmed routine answers")
        entries = data.setdefault("screening", [])

        def identity(entry):
            return (
                entry["question"].strip(),
                "profile" if entry["scope"] == "*" else entry["scope"],
                entry.get("language", data.get("language")),
            )

        for entry in incoming:
            if entry.get("confirmed") is not True or entry.get("routine") is not True:
                raise ValueError("Only confirmed routine answers may be reused")
            entry.setdefault("source", "candidate_confirmation")
            entry.setdefault("confirmed_on", date.today().isoformat())
            materials.required(entry, "source")
            materials.required(entry, "confirmed_on")
            if entry["scope"].startswith("batch:"):
                entry["urls"] = sorted(set(search.key(url) for url in entry["urls"]))
            elif entry["scope"] not in ("*", "profile"):
                entry["scope"] = search.key(entry["scope"])
            entries[:] = [old for old in entries if identity(old) != identity(entry)]
            entries.append(entry)
        candidate.validate(data)
        search.write_private(
            args.profile, json.dumps(data, indent=2, ensure_ascii=False)
        )
        print(len(incoming), "routine answers saved privately")
        return
    if args.action == "inventory":
        print(
            json.dumps(
                materials.inventory(json.loads(args.facts.read_text(encoding="utf8"))),
                indent=2,
            )
        )
        return
    if args.action == "init":
        if not all(t.strip() for t in args.role + args.skill):
            parser.error("Enter nonempty roles and skills")
        args.db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = args.db.parent / "profile.json"
        with target.open("x", encoding="utf8") as file:
            json.dump(
                dict(
                    candidate.defaults(),
                    roles=args.role,
                    skills=args.skill,
                    allow_remote=args.remote,
                ),
                file,
                ensure_ascii=False,
                indent=2,
            )
        print("Edit", target, "then run search.py with --db", args.db)
        return
    facts = None
    if args.action == "queue" and args.facts:
        facts = json.loads(args.facts.read_text(encoding="utf8"))
        materials.inventory(facts)
    if not args.db.is_file():
        parser.error("Run search.py with --db first")
    if args.action == "portal":
        import portal

        report = portal.run(
            args.db,
            json.loads(args.profile.read_text(encoding="utf8")),
            args.ids,
            args.fill,
            auto=args.auto,
            share=args.share,
            batch=args.batch,
            profile_path=args.profile,
        )
        display(
            dict(
                applications=report, clarifications=portal.clarification_groups(report)
            )
            if args.fill
            else report
        )
        return
    with tracker.connect(args.db) as db:
        if args.action == "overview":
            print(
                json.dumps(
                    workflow.overview(tracker.records(db, private=True)), indent=2
                )
            )
        elif args.action == "email":
            display(
                workflow.email(
                    db,
                    read(args.profile),
                    args.id,
                    approve=args.approve_once,
                    reject=args.reject,
                    defer=args.defer,
                    batch=args.batch,
                )
            )
        elif args.action == "inbox":
            data = read(args.profile)
            choices.require(data, "mailbox")
            if not data.get("permissions", {}).get("monitor"):
                raise ValueError("Monitoring disabled")
            print(
                choices.monitor(db, data, read(args.events)),
                "relevant updates recorded",
            )
        elif args.action == "run":
            data = json.loads(args.profile.read_text(encoding="utf8"))
            report = workflow.run(
                db,
                data,
                args.ids,
                args.confirm,
                args.execute,
                args.live,
                batch=args.batch,
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif args.action == "queue":
            groups = application_queue.entries(db, facts, args.prepare)
            if args.json:
                print(json.dumps(groups, ensure_ascii=False, indent=2))
            else:
                for category, items in groups.items():
                    print(f"{category.title()} ({len(items)})")
                    for item in items:
                        line = " · ".join(
                            str(item[k])
                            for k in (
                                "id",
                                "company",
                                "title",
                                "deadline",
                                "action",
                                "detail",
                            )
                            if item[k]
                        )
                        print(
                            "  " + "".join(c if c.isprintable() else " " for c in line)
                        )
                print("Local preparation only. Nothing sent.")
        elif args.action == "export":
            db.execute("BEGIN")
            data = dict(
                version=2,
                jobs=tracker.records(db, private=True),
                approvals=[dict(r) for r in db.execute("SELECT * FROM approvals")],
                runs=[dict(r) for r in db.execute("SELECT * FROM runs")],
            )
            with args.output.open("x", encoding="utf8") as out:
                json.dump(data, out, ensure_ascii=False, indent=2)
        elif args.action == "delete":
            db.execute("PRAGMA secure_delete=ON")
            for table in ("jobs", "events", "approvals", "runs", "applications"):
                db.execute("DELETE FROM " + table)
            print(
                "Workspace records cleared. Remove exports, reports, drafts and profiles separately."
            )
        elif args.action == "update":
            fields = json.loads(args.file.read_text(encoding="utf8"))
            if (
                not isinstance(fields, dict)
                or not fields
                or set(fields)
                - {
                    "next_action",
                    "blockers",
                    "salary_expectation",
                    "permission_needed",
                    "manual_task",
                }
            ):
                raise ValueError(
                    "Expected plan fields such as blockers, manual_task or permission_needed"
                )
            if not isinstance(fields.get("blockers", []), list) or not all(
                isinstance(x, str)
                for x in [
                    *fields.get("blockers", []),
                    fields.get("manual_task", ""),
                    fields.get("permission_needed", ""),
                    fields.get("next_action", ""),
                    fields.get("salary_expectation", ""),
                ]
            ):
                raise ValueError("Use text and an array of text blockers")
            tracker.update(db, args.id, **fields)
        elif args.action == "show":
            row = next(
                (r for r in tracker.records(db, private=True) if r["id"] == args.id),
                None,
            )
            if not row:
                raise ValueError("Unknown ID")
            print(json.dumps(row, ensure_ascii=False, indent=2))
        elif args.action == "confirm-submission":
            tracker.confirm(db, args.id, args.receipt, args.checked)
            print("Recorded existing submission. Nothing sent.")
        elif args.action == "draft":
            db.execute("BEGIN IMMEDIATE")
            facts = json.loads(args.facts.read_text(encoding="utf8"))
            row = next(
                (r for r in tracker.records(db, True) if r["id"] == args.id), None
            )
            if not row:
                raise ValueError("Unknown job ID")
            result = candidate.local_packet(db, row, facts)
            with args.output.open("x", encoding="utf8") as out:
                json.dump(result, out, ensure_ascii=False, indent=2)
            materials.retain(db, result, args.output, "documents_prepared")
            print("Review and edit", args.output)
        elif args.action == "review":
            content, digest = materials.snapshot(db, args.packets)
            print(content)
            print(
                "Check every claim, recipient, disclosure and original attachment. Review digest:",
                digest,
            )
        elif args.action == "approve":
            materials.approve(db, args.packets, args.confirm)
            print("Recorded local approval. Nothing sent.")
        elif args.action == "mark":
            tracker.change(db, args.id, args.status)
        elif args.action == "list":
            for r in tracker.records(db):
                print(
                    r["id"], r["status"], r["company"], r["title"], r["url"], sep="\t"
                )


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        sqlite3.Error,
    ) as exc:
        raise SystemExit(str(exc))
