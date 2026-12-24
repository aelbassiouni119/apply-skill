# Apply Skill

Find jobs, compare openings against your experience, tailor your CV and track applications from your AI assistant. Free and open source under the [MIT license](LICENSE).

## Install

Paste this into an agent that supports installing skills from GitHub.

> Install the job-application skill from https://github.com/aelbassiouni119/apply-skill using the entire skills/job-application folder, including scripts. Verify that it loads, then help me start my job search. Ask for missing information and explain permissions as needed.

If your agent needs a restart, reload it and mention **job-application** in a new conversation.

### Manual download

[Download the ZIP](https://github.com/aelbassiouni119/apply-skill/archive/refs/heads/main.zip), extract it and import [skills/job-application](skills/job-application) into your agent. Keep SKILL.md and scripts together.

For macOS or Linux agents that load ~/.agents/skills, run these commands from the extracted repository root. They stop if the destination already exists.

```sh
dest="$HOME/.agents/skills/job-application"
mkdir -p "$HOME/.agents/skills" && mkdir "$dest" &&
  cp -R skills/job-application/. "$dest/" &&
  test -f "$dest/SKILL.md" && test -f "$dest/scripts/search.py" &&
  echo "Copied. Reload your agent and check its skill list."
```

## How it works

Start with a CV, a job link or a description of your experience. If you’re unsure which roles to pursue, the assistant can suggest directions and explain why. Set your location, availability and preferences, then review a shortlist with links and potential gaps.

Choose which applications to prepare. Review the tailored documents and decide whether you want cover letters. The optional local tracker records progress and helps avoid duplicate applications.

## Requirements and privacy

- The skill requires a compatible assistant. Local scripts use Python 3.10+ with SQLite. Text PDFs require pdftotext or pypdf.
- Live searches require web access. You can also paste vacancy text. Optional portal tools require browser support.
- Start with research only. No mailbox or employer login is needed for that. Keep private files and tracker data outside the repository.
- Review each email and its attachments individually. Form filling can disclose information before submission. Authorise uploads separately and submit applications yourself.
