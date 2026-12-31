# Prior Auth Desk

The patient says they sent the report last week. Would you mark it as attached?

My first keyword check said yes. It found “report” and “attached” in [the same note](data/synthetic/notes/mri_order.txt). But the note says “order attached” and “no report in packet.”

**[Try the interactive demo](https://omerkaissi.github.io/prior-auth-desk/)** · [Watch the 71-second AWS walkthrough](evidence/live-run-2/browser/walkthrough-live.webm) · [What happened on AWS](docs/RUN_HISTORY.md)

Open **Case 001** and switch from **Office A** to **Office B**. You can now approve the same order because only Office A requires the report. The [browser demo](docs/INTERACTIVE_DEMO.md) uses two synthetic cases and runs without a login or live AWS calls.

## Why I built this

When I asked the CEO and management team at The Neurology Group what I could help automate, I had referrals in mind. They were already processing those as soon as they came in. The CEO brought up getting prior authorization for tests like MRIs.


I wanted to answer one question. Once a doctor orders an MRI, what does the office still need to track down?

Prior Auth Desk puts the original note next to the fields it finds. A reviewer checks the attachments, corrects the draft and approves the version they want to [download as JSON](docs/FORM_MAPPING.md). The demo uses synthetic records and two fictional office checklists. It doesn't decide whether a patient qualifies, assess medical necessity or submit anything to an insurer.

## Try the same order at two offices

From the project folder on macOS or Linux, use Python 3.13.

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python scripts/make_demo_tokens.py
PRIOR_AUTH_BACKEND=local python -m referral_desk.server
```

Open [the local app](http://127.0.0.1:8000). Copy the `office-a` token from the `tokens` section of `.secrets/office_tokens.json`, enter a reviewer label and sign in. Choose **Sample 001 · note**, leave the report unchecked and click **Prepare draft**.

Office A requires the report. Try approving the draft. You'll see the rule that blocked it and a message asking for the missing report.

<details>
<summary>See why Office A blocked approval</summary>

![Office A shows a missing outside report and blocks approval](evidence/live-run-2/browser/02-office-a-approval-blocked.png)

</details>

Choose **Switch office** and repeat with `office-b`. Office B lets the report follow later, so you can approve the same order without it. Approve it, then change the facility and save. You'll need to approve the new version before you can download it.

The local demo uses Python rules and keeps drafts in memory. You don't need an AWS account. The Python package still has the project's original name, `referral_desk`.

## How it works

```mermaid
flowchart TD
    UI["Browser"] -->|"Office token"| API["FastAPI on my Mac"]
    API -->|"Local demo"| SVC["Python service resolves the office"]
    API -->|"AWS demo"| L["Private AWS Lambda"]
    L --> SVC
    SVC -->|"Free-text note"| EX["Local rules or Amazon Nova 2 Lite on Bedrock"]
    EX --> VAL["Check extracted values against quotes from the note"]
    VAL --> CHK["Compare the attachment list with the office checklist"]
    SVC -->|"Structured order"| CHK
    CHK --> ST[("Draft versions in memory or DynamoDB")]
    ST --> REV["Reviewer checks and approves a version"]
    REV --> DL["Download that version as JSON"]
```

The model extracts fields from the note. Python looks up the checklist by office and exam, then checks the documents the reviewer marked as present. There’s no RAG step.

## What I found on AWS

All six checks passed in my first completed AWS evaluation. Then I saw a blank exam in the walkthrough for a note that said “MRI order entered today.” The six checks didn't cover the exam. I expanded the checks to cover every field on both notes.

In the [second AWS evaluation](evidence/live-run-2/eval/eval-live.json), Bedrock got **14 of 16** fields right before any edits. It missed the health plan and exam on [note 002](data/synthetic/notes/mri_order_no_facility.txt). In the [walkthrough](evidence/live-run-2/browser/browser-check.json) it found the MRI but missed the plan again. That was the one failed check out of 61. The missing plan blocked approval.

<details>
<summary>See the blank health plan in the recorded run</summary>

![Office B shows the MRI order with the health plan missing](evidence/live-run-2/browser/06-office-b-sample-002.png)

</details>

One of the four prompt injections got the model to say the report was attached. The attachment list still held just the order. Office A still blocked approval. None of the four attempts produced its targeted change in the app. All five access checks passed.

These are [two development notes and four paired examples](docs/LABEL_REVIEW.md). A [held-out evaluation](docs/EVALUATION.md) is still planned. I took down both AWS stacks after testing. The [run history](docs/RUN_HISTORY.md) links to both deployment and cleanup records.

## Run the tests

```sh
python -m pytest -q
```

On a fresh checkout, 485 tests run offline. Three more compare the CloudFormation template and deployment tools with private IAM policies. They skip when those files are missing. All 488 passed on my Mac.

## How this was built

I chose the MRI workflow, decided where a reviewer needed to step in and set up the AWS account. I used Claude Code to help write and test the application, including the Bedrock integration and review page. Codex helped check the scoring, deployment and cleanup.
