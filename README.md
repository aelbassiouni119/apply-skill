# Apply Skill

Turn a CV or a few sentences about your experience into a shortlist of jobs worth applying for. Compare requirements, prepare tailored drafts and track applications in your assistant.

**Standalone beta · MIT · No dashboard or LinkedIn companion**

## Install with your agent

Copy this into an agent that can install skills from GitHub.

> Install the job-application skill from https://github.com/aelbassiouni119/apply-skill using the folder skills/job-application, including its scripts. Check before replacing an existing copy. Verify that it loads and tell me if I need to restart. Then walk me through one fictional job search. Keep email, uploads and submissions off.

If you downloaded the ZIP, extract it and point your agent at the **skills/job-application** folder instead. Reading a link alone does not install a skill. If your agent lacks an installer, see the manual steps below.

## Try it

After a restart, mention **job-application** in your first request.

> Use job-application. I enjoy building small apps and analysing data. I'm unsure which job titles to search for. Suggest three directions and tell me what I'd do in each.

> Find five junior roles in my chosen direction near Berlin. I can work up to 20 hours a week. Show the original links, evidence of fit and any gaps. Keep related opportunities separate.

> Prepare a CV draft for the second job. Ask about missing facts together. Mark anything you can't verify. Stop before sharing any information.

You can paste job descriptions when browsing is unavailable. Matching by the local scripts uses keywords and rules. Live vacancies, file access and scheduling depend on your assistant. Always verify deadlines and requirements with the employer.

## Privacy and permissions

Start with a redacted CV or a short description. The assistant provider may process what you share. Keep real files, reports and the optional SQLite tracker outside this repository in a private folder. Local records may contain plain text.

- Search requires no mailbox or employer account. Public searches can reveal your search terms.
- Choose whether to save preferences and prepare cover letters. Approving a shortlist does not authorise messages.
- Review each email, recipient and attachment separately. Never paste credentials into chat. Leave delivery manual for the demo.
- Form filling and draft saves can share data with employers. Authorise the specific site and documents first. You handle login and final submission.

## Manual installation

From the extracted repository root on macOS or Linux, for agents that load ~/.agents/skills, run the following. It stops if the destination exists.

```sh
dest="$HOME/.agents/skills/job-application"
mkdir -p "$HOME/.agents/skills" && mkdir "$dest" &&
  cp -R skills/job-application/. "$dest/" &&
  test -f "$dest/SKILL.md" && test -f "$dest/scripts/search.py" &&
  echo "Copied. Reload your agent and check its skill list."
```

For other hosts, import the whole skill folder using the host's supported installer. Remove that folder through your host to uninstall. Review saved data and permissions separately.

## Offline smoke test

Run from the repository root with Python 3.10+ and SQLite. On Windows substitute py -3 for python3. No API key or browser is needed.

```sh
python3 skills/job-application/scripts/search.py examples/profile.json --jobs examples/jobs.json --out private/demo --db private/demo.sqlite
python3 skills/job-application/scripts/career.py --db private/demo.sqlite list
```

Expect four fictional leads from seven records. Results include a static report in private/demo.html and private/demo.json. This checks the scripts independently of agent installation.

Text PDFs require pdftotext or pypdf. Browser-assisted portal preparation requires additional browser tooling. Neither is required for the demo.

## Feedback

Report your agent, operating system, what you tried and where you got stuck. Use fictional examples and remove personal details, access tokens and private links.

Based on Career Skills 1.11.1. See [MIT license](LICENSE).
