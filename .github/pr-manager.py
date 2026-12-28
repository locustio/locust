#!/usr/bin/env python3
import json
import re
import subprocess

prs = json.loads(
    subprocess.check_output(
        "gh pr list --state open --limit 1000 --json number,title,body,headRefName",
        shell=True,
    )
)
count = 0
for pr in prs:
    text = " ".join([pr["title"] or "", pr["body"] or "", pr["headRefName"] or ""])
    author_association = (
        subprocess.check_output(
            f'gh api repos/locustio/locust/pulls/{pr["number"]} --jq ".author_association"', shell=True
        )
        .decode("utf-8")
        .strip()
    )
    if author_association != "FIRST_TIME_CONTRIBUTOR":
        continue
    rules = [
        (
            ["claude", "codex", "chatgpt", "copilot", "bard", "cursor", "gemini", "devin"],
            "First time contributors can't submit AI generated PRs, because it is too hard to review and it is too easy to create weird bugs or add niche contributions that complicate the code base. See https://docs.locust.io/en/latest/developing-locust.html#pr-rules.",
        ),
        (
            [r"(?s)^.{2000,}$"],
            "Title + description of PRs must be less than 2000 characters long and written by a human. There is no need to specify every change in the description, that is what the diff and commit messages are for. See https://docs.locust.io/en/latest/developing-locust.html#pr-rules",
        ),
    ]
    for r in rules:
        for pattern in r[0]:
            if re.search(pattern, text, re.IGNORECASE):
                print(f"MATCH: #{pr['number']} {pr['title']} https://github.com/locustio/locust/pull/{pr['number']}")
                reason = r[1] if pattern.startswith("(?s)^.{2000,}$") else f"{r[1]}  (matched '{pattern}')"
                print(reason)
                subprocess.run(f'gh pr comment {pr["number"]} -b "{reason}"', shell=True, check=True)
                subprocess.run(f"gh pr close {pr['number']}", shell=True, check=True)

                count += 1
                break

print(f"Total matches: {count}")
