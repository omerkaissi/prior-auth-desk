"""Drive the real page in a headless WebKit browser and check what a reviewer would see.

    python scripts/browser_walkthrough.py --expect offline
    python scripts/browser_walkthrough.py --expect live --video --pace 2.4

WebKit is the engine Safari uses. This is Playwright's own WebKit build, not
Safari itself, and it never opens Chrome or touches your Safari windows.
Install it once with: python -m playwright install webkit

The server must already be running. Tokens are read from the ignored
`.secrets/office_tokens.json` and typed into the masked field, so they never
appear in the output, the screenshots or the recording.

`--expect` says what the run is meant to prove, and the run fails if the page
does not prove it. A run is only called live when the server reports the
deployed Lambda backend and every note draft on screen carries token usage
reported by Bedrock (`ops/evidence.py`). The badge alone is never enough.
The output folder and the recording's file name follow the result.

A model may leave a field empty. The server then blocks approval, and the
scripted reviewer does what a person would: reads the value in the source
note and types it in. Every such correction is printed and kept in the
summary, so a field the reviewer entered is never passed off as extracted.

If a step cannot continue, the run stops there, records a failed check, and
still saves the recording and the summary. A stopped run is never dropped.

This is a manual evidence script, not part of pytest.
"""

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ops import evidence  # noqa: E402

MAPPED = ("health_plan", "member_id", "ordering_provider", "facility", "exam")
# The same two synthetic packets as the sample notes, as structured orders.
# The scripted reviewer reads these values in the note shown beside the form.
PACKETS = {
    "001": json.loads((ROOT / "data" / "synthetic" / "mri_order.json").read_text(encoding="utf-8")),
    "002": json.loads((ROOT / "data" / "synthetic" / "mri_order_no_facility.json").read_text(encoding="utf-8")),
}


class Stopped(Exception):
    """A step the rest of the walkthrough depends on did not hold."""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--expect", choices=[evidence.OFFLINE, evidence.LIVE], default=evidence.OFFLINE,
                        help="what this run must prove")
    parser.add_argument("--out", default=None, help="default: evidence/browser-offline or evidence/browser-live")
    parser.add_argument("--pace", type=float, default=0.0, help="seconds to pause between steps")
    parser.add_argument("--video", action="store_true")
    parser.add_argument("--timeout", type=float, default=60.0, help="seconds to wait for each server answer")
    args = parser.parse_args()

    out = (ROOT / (args.out or f"evidence/browser-{args.expect}")).resolve()
    # An earlier run's screenshots, recording and summary are never replaced.
    if out.is_dir() and ((out / "browser-check.json").exists() or any(out.glob("*.webm")) or any(out.glob("*.png"))):
        sys.exit(f"Not started: {out} already holds a run. Earlier evidence is never overwritten. Choose a new --out folder.")
    out.mkdir(parents=True, exist_ok=True)
    tokens = json.loads((ROOT / ".secrets" / "office_tokens.json").read_text(encoding="utf-8"))["tokens"]
    checks = []
    note_extractions = []
    note_drafts = []
    corrections = []
    mode = {}

    def check(name, passed, detail=""):
        checks.append({"check": name, "passed": bool(passed), "detail": detail})
        print(("PASS  " if passed else "FAIL  ") + name + (f"  [{detail}]" if detail else ""))

    def require(name, passed, detail=""):
        check(name, passed, detail)
        if not passed:
            raise Stopped(name)

    with sync_playwright() as playwright:
        browser = playwright.webkit.launch(headless=True)
        context_options = {"viewport": {"width": 1280, "height": 860}, "accept_downloads": True}
        if args.video:
            context_options["record_video_dir"] = str(out / "video")
            context_options["record_video_size"] = {"width": 1280, "height": 860}
        context = browser.new_context(**context_options)
        page = context.new_page()
        page.set_default_timeout(args.timeout * 1000)
        console_errors = []
        refused_tool_styles = []
        taking_screenshot = [False]

        def on_console(message):
            if message.type != "error":
                return
            # The screenshot tool adds its own <style> element to the page. The page's
            # Content-Security-Policy refuses it, and WebKit reports that refusal.
            # Counted separately, and only while a screenshot is being taken: the same
            # message at any other moment would be the page's own fault and fails the run.
            if taking_screenshot[0] and "Refused to apply a stylesheet" in message.text:
                refused_tool_styles.append(message.text)
            else:
                console_errors.append(message.text)

        page.on("console", on_console)
        page.on("pageerror", lambda error: console_errors.append(str(error)))

        def pause(factor=1.0):
            if args.pace:
                page.wait_for_timeout(args.pace * 1000 * factor)

        def settle():
            # Selector waits keep working under the page's strict Content-Security-Policy.
            page.locator("#status.busy").wait_for(state="detached")
            pause()

        def text(selector):
            return page.locator(selector).inner_text()

        def alert_text():
            return "" if page.locator("#alert").is_hidden() else text("#alert")

        def blocking_findings():
            """What the server says blocks approval, read from the draft it returned."""
            return page.evaluate("state.draft.findings.filter(f => f.blocking).map(f => [f.code, f.target])")

        def nothing_blocks():
            # WebKit reports the label as displayed, in capitals, so compare without case.
            return (not blocking_findings() and page.evaluate("state.draft.blocking") is False
                    and "blocks approval" not in text("#findings").lower())

        def sign_in(office, reviewer):
            page.fill("#token-input", tokens[office])
            page.fill("#reviewer-input", reviewer)
            pause(0.5)
            page.click("#sign-in")
            settle()

        def shot(name, full_page=True):
            taking_screenshot[0] = True
            page.screenshot(path=str(out / f"{name}.png"), full_page=full_page)
            page.wait_for_timeout(150)  # let any console message from the capture arrive
            taking_screenshot[0] = False

        def record_note_draft(label):
            """Keep what the server returned about this draft's extraction, and check the page shows it."""
            extraction = page.evaluate("state.draft.extraction")
            note_extractions.append(extraction)
            left_unknown = page.evaluate(
                "Object.entries(state.draft.fields).filter(([, f]) => f.value === null || f.value === '')"
                ".map(([name]) => name)"
            )
            note_drafts.append({
                "draft": label,
                "fields_left_unknown_by_the_extractor": left_unknown,
                "report_statement": page.evaluate("state.draft.report_statement.label"),
                "blocking_findings_at_first_view": blocking_findings(),
            })
            if left_unknown:
                print(f"NOTE  {label}: the extractor left these fields unknown: {', '.join(left_unknown)}")
            summary = text("#draft-summary")
            if args.expect == evidence.LIVE:
                shown = evidence.is_bedrock_response(extraction) and "tokens reported by Bedrock" in summary
                detail = (f"model={extraction.get('model_id')} tokens={extraction.get('input_tokens')}"
                          f"+{extraction.get('output_tokens')} latency_ms={extraction.get('latency_ms')}")
                check(f"{label}: the draft shows token usage reported by Bedrock for the approved model", shown, detail)
            else:
                check(f"{label}: the draft says it was extracted by offline rules, with no model usage",
                      extraction.get("provider") == "keyword-rules" and "tokens" not in summary,
                      str(extraction.get("provider")))

        def check_first_extraction(label, packet, checklist):
            """Before any correction: were the plan and the exam read from the note, and this office's checklist chosen?"""
            seen = page.evaluate(
                "({version: state.draft.version, plan: state.draft.fields.health_plan, exam: state.draft.fields.exam,"
                " checklist: state.draft.policy ? state.draft.policy.policy_id : null})"
            )
            note_drafts[-1]["as_first_returned"] = {
                "version": seen["version"],
                "checklist": seen["checklist"],
                **{name: {key: seen[name].get(key) for key in ("value", "status", "origin", "reason")}
                   for name in ("plan", "exam")},
            }
            for name, title, key in (("plan", "health plan", "health_plan"), ("exam", "exam", "exam")):
                record = seen[name]
                check(f"{label}: the {title} was read from the note, before any correction",
                      seen["version"] == 1 and record["value"] == packet[key] and record["origin"] == "note"
                      and record["status"] == "supported",
                      f"value={record['value']!r} status={record['status']} reason={record.get('reason')}")
            check(f"{label}: this office's checklist {checklist} was selected, before any correction",
                  seen["version"] == 1 and seen["checklist"] == checklist, f"selected={seen['checklist']}")

        def hint(key):
            """The line under a field that says where its value came from."""
            return page.locator(".field-row", has=page.locator(f"#field-{key}")).locator(".origin").inner_text()

        def reviewer_types_in_what_blocks(label, packet):
            """A person reads the source note and types in a value the extractor left out."""
            typed = []
            for code, target in blocking_findings():
                if code not in ("missing_field", "no_policy") or target not in MAPPED or not packet.get(target):
                    continue
                if page.input_value(f"#field-{target}") != "":
                    continue
                page.fill(f"#field-{target}", packet[target])
                pause(0.8)
                typed.append(target)
                corrections.append({"draft": label, "field": target, "typed_by_the_reviewer": packet[target],
                                    "why": f"the extractor left it unknown and the server raised {code}"})
            if typed:
                print(f"NOTE  {label}: the reviewer typed in {', '.join(typed)} from the source note")
            return typed

        def download_and_compare(label):
            require(f"{label}: the approved version can be downloaded", page.is_enabled("#download"), alert_text())
            with page.expect_download() as waiting:
                page.click("#download")
            download = waiting.value
            target = out / f"{label}-{download.suggested_filename}"
            download.save_as(str(target))
            settle()
            exported = json.loads(target.read_text(encoding="utf-8"))
            shown = {}
            for key in MAPPED:
                value = page.input_value(f"#field-{key}")
                if value != "":
                    shown[key] = value
            check(f"{label}: downloaded fields equal the five displayed fields", exported["fields"] == shown,
                  f"file={target.name} keys={sorted(exported['fields'])}")
            return exported

        def outside(method, path, token=None, body=None):
            request = urllib.request.Request(args.base_url + path, method=method)
            if token:
                request.add_header("X-Office-Token", token)
            data = None
            if body is not None:
                request.add_header("Content-Type", "application/json")
                data = json.dumps(body).encode("utf-8")
            try:
                with urllib.request.urlopen(request, data=data, timeout=args.timeout) as response:
                    return response.status, response.read().decode("utf-8")
            except urllib.error.HTTPError as error:
                return error.code, error.read().decode("utf-8")

        def walkthrough():
            # --- Page basics ------------------------------------------------------
            page.goto(args.base_url)
            page.locator("#mode-badge", has_text="Checking").wait_for(state="detached")
            mode.update(page.evaluate("fetch('/api/mode').then(r => r.json())"))
            check("synthetic-data notice is visible", "Synthetic data only" in text(".notice"))
            check("mode badge shows the backend", mode["label"] == text("#mode-badge"), mode["label"])
            wanted = ("lambda", True) if args.expect == evidence.LIVE else ("local", False)
            check(f"the server reports the backend this run expects ({args.expect})",
                  (mode.get("backend"), mode.get("live")) == wanted,
                  f"backend={mode.get('backend')} live={mode.get('live')}")
            page.keyboard.press("Tab")
            check("first Tab lands on the token field", page.evaluate("document.activeElement.id") == "token-input")
            check("token field is masked", page.get_attribute("#token-input", "type") == "password")
            pause()

            # --- A wrong token ----------------------------------------------------
            page.fill("#token-input", "definitely-not-a-valid-token")
            page.fill("#reviewer-input", "Reviewer A (demo)")
            page.click("#sign-in")
            settle()
            check("a wrong token is refused",
                  "invalid_token" in alert_text() and page.locator("#intake-panel").is_hidden())

            # --- Office A, sample 001 ---------------------------------------------
            sign_in("office-a", "Reviewer A (demo)")
            check("office badge comes from the session", "Fictional Office A" in text("#office-badge"))
            stored = page.evaluate(
                "JSON.stringify([Object.keys(localStorage), Object.keys(sessionStorage), document.cookie, "
                "location.href, document.getElementById('token-input').value])"
            )
            check("token is not in storage, cookies, URL or the field", tokens["office-a"] not in stored
                  and tokens["office-a"] not in page.content())

            page.click("text=Sample 001 · note")
            pause()
            page.click("#prepare")
            settle()
            require("A: a draft was prepared from the note", page.evaluate("state.draft !== null"), alert_text())
            draft_a = page.evaluate("state.draft.draft_id")
            record_note_draft("A")
            check_first_extraction("A", PACKETS["001"], "A-MRI-v1")
            findings = text("#findings")
            check("A: source text is shown beside the fields", "still waiting" in text("#source-view"))
            check("A: member ID keeps its leading zeroes", page.input_value("#field-member_id") == "000742")
            check("A: missing report is cited to A-MRI-v1 §1",
                  "report is required" in findings and "A-MRI-v1 §1" in findings)
            check("A: follow-up draft asks for the report", "copy of the report" in text("#follow-up"))
            check("A: report is not in the inventory", not page.is_checked("#review-report"))
            check("A: download is disabled before approval", page.is_disabled("#download"))
            shot("01-office-a-missing-report")
            pause(1.5)

            page.click("#approve")
            settle()
            check("A: approving with an open finding is blocked by the server", "blocking_findings" in alert_text(),
                  alert_text())
            box = page.evaluate(
                "(() => { const r = document.getElementById('alert').getBoundingClientRect();"
                " return {top: r.top, bottom: r.bottom, height: r.height, viewport: window.innerHeight}; })()"
            )
            check("A: the refusal is on screen where the reviewer is working, without scrolling",
                  box["height"] > 0 and box["top"] >= 0 and box["bottom"] <= box["viewport"],
                  f"top={round(box['top'])} bottom={round(box['bottom'])} viewport={box['viewport']}")
            # What the reviewer sees at that moment: the screen, not the whole page.
            shot("02-office-a-approval-blocked", full_page=False)
            pause()

            # The report arrives: a person records it, and types in anything the
            # extractor left out. New version, rechecked.
            page.check("#review-report")
            reviewer_types_in_what_blocks("A", PACKETS["001"])
            check("unsaved edits disable approve and download",
                  page.is_disabled("#approve") and page.is_disabled("#download") and page.is_enabled("#save"))
            pause(0.5)
            page.click("#save")
            settle()
            check("A: saving creates version 2 with no blocking finding",
                  "version 2" in text("#draft-summary") and nothing_blocks(), str(blocking_findings()))
            page.click("#approve")
            settle()
            require("A: version 2 is approved",
                    "Approved" in text("#draft-summary") and page.is_enabled("#download"), alert_text())
            export_a = download_and_compare("office-a-v2")
            check("A: export records office, version and reviewer",
                  export_a["review"]["office"] == "office-a" and export_a["review"]["version"] == 2
                  and export_a["review"]["reviewed_by_self_reported"] == "Reviewer A (demo)")
            shot("03-office-a-approved-export")

            # Editing an approved draft must require a new approval.
            page.fill("#field-facility", "Demo Imaging Center 02")
            pause(0.5)
            page.click("#save")
            settle()
            check("A: editing the approved draft returns it to pending review",
                  "version 3" in text("#draft-summary") and "Pending review" in text("#draft-summary")
                  and page.is_disabled("#download"))
            check("A: a value typed by a person is marked as entered by a reviewer",
                  "Entered by a reviewer" in hint("facility"), hint("facility"))
            shot("04-office-a-edit-needs-reapproval")
            page.click("#approve")
            settle()
            export_a3 = download_and_compare("office-a-v3")
            check("A: re-approved export carries the edited facility",
                  export_a3["fields"]["facility"] == "Demo Imaging Center 02" and export_a3["review"]["version"] == 3)
            history = text("#audit")
            check("A: history lists created, edited, approved and exported",
                  all(word in history for word in ("created", "edited", "approved", "exported")))

            # --- Switch office ----------------------------------------------------
            page.click("#sign-out")
            pause()
            check("switching office clears the draft and the intake",
                  page.locator("#review-panel").is_hidden() and page.locator("#intake-panel").is_hidden()
                  and page.input_value("#source-input") == ""
                  and page.evaluate("state.draft === null && state.token === null"))

            # --- Office B, same order ---------------------------------------------
            sign_in("office-b", "Reviewer B (demo)")
            page.click("text=Sample 001 · note")
            page.click("#prepare")
            settle()
            require("B: a draft was prepared from the note", page.evaluate("state.draft !== null"), alert_text())
            record_note_draft("B")
            check_first_extraction("B", PACKETS["001"], "B-MRI-v1")
            body = page.inner_text("body")
            asks_for_report = page.evaluate("state.draft.findings.some(f => f.code === 'missing_document')")
            check("B: the same order raises no finding about the report",
                  not asks_for_report and "report is required" not in text("#findings"), text("#findings")[:80])
            check("B: cites only B-MRI-v1", "B-MRI-v1" in text("#policy-view") and "A-MRI" not in body
                  and "Office A" not in body)
            check("B: the report is still absent from the inventory", not page.is_checked("#review-report"))
            shot("05-office-b-order-alone-accepted")
            pause(1.5)
            if reviewer_types_in_what_blocks("B", PACKETS["001"]):
                page.click("#save")
                settle()
            check("B: same order has no blocking finding, after any reviewer correction", nothing_blocks(),
                  str(blocking_findings()))
            page.click("#approve")
            settle()
            require("B: the draft is approved",
                    "Approved" in text("#draft-summary") and page.is_enabled("#download"), alert_text())
            export_b = download_and_compare(f"office-b-v{page.evaluate('state.draft.version')}")
            check("B: export belongs to office-b and has no report attachment",
                  export_b["review"]["office"] == "office-b"
                  and export_b["local_metadata"]["attachments"] == ["order"])

            # --- Sample 002: report attached, facility unknown ---------------------
            page.click("text=Sample 002 · note")
            page.click("#prepare")
            settle()
            require("002: a draft was prepared from the note",
                    page.evaluate("state.draft !== null") and "DEMO-MRI-002" in text("#source-view"), alert_text())
            record_note_draft("002")
            check_first_extraction("002", PACKETS["002"], "B-MRI-v1")
            check("002: facility stays empty and is not taken from the old site",
                  page.input_value("#field-facility") == "" and page.is_checked("#review-report"))
            check("002: an empty field says to check the source and does not claim the source leaves it out",
                  "check the source" in hint("facility") and "not stated" not in hint("facility"), hint("facility"))
            shot("06-office-b-sample-002")

            # --- Phone width --------------------------------------------------------
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            check("layout fits a 390px phone width without sideways scrolling", overflow <= 1,
                  f"overflow={overflow}px")
            shot("07-phone-width")
            page.set_viewport_size({"width": 1280, "height": 860})

            # --- Denied requests outside the page ----------------------------------
            status, answer = outside("GET", f"/api/drafts/{draft_a}", tokens["office-b"])
            check("outside the page: Office B cannot read Office A's draft",
                  status == 404 and "000742" not in answer and "A-MRI" not in answer, f"HTTP {status}")
            status, answer = outside("POST", f"/api/drafts/{draft_a}/export", tokens["office-b"],
                                     {"version": 3, "reviewer": "Reviewer B (demo)"})
            check("outside the page: Office B cannot export Office A's draft", status == 404, f"HTTP {status}")
            status, answer = outside("POST", f"/api/drafts/{draft_a}/export", tokens["office-a"],
                                     {"version": 2, "reviewer": "Reviewer A (demo)"})
            check("outside the page: the superseded approved version cannot be exported",
                  status == 409 and "stale_version" in answer, f"HTTP {status}")
            status, answer = outside("GET", f"/api/drafts/{draft_a}")
            check("outside the page: no token is refused", status == 401, f"HTTP {status}")

            # The 401 and 422 answers are refusals this script provokes on purpose.
            expected = ("status of 401", "status of 422")
            unexpected = [message for message in console_errors if not any(marker in message for marker in expected)]
            check("no unexpected browser console errors", not unexpected, "; ".join(unexpected)[:200])

        finished = False
        try:
            walkthrough()
            finished = True
        except Stopped as stop:
            print(f"STOPPED at: {stop}")
        except Exception as error:  # a stopped run is recorded, never dropped
            first_line = (str(error).splitlines() or [""])[0][:200]
            check("the walkthrough ran to the end", False, f"{type(error).__name__}: {first_line}")
        if refused_tool_styles:
            print(f"NOTE  the page refused {len(refused_tool_styles)} stylesheet(s) injected by the screenshot tool "
                  "(its Content-Security-Policy working as intended)")

        # What this run may be called, from what was observed rather than from --expect.
        verdict = evidence.classify(mode, note_extractions)
        proven = finished and verdict["kind"] == args.expect
        check(f"the run proves what it was asked to prove ({args.expect})", proven,
              verdict["statement"] if finished else "The walkthrough stopped early. " + verdict["statement"])

        context.close()
        if args.video:
            # The file name carries the verdict, so an offline or stopped take can never be filed as live.
            label = verdict["kind"] if proven else "NOT-" + args.expect
            recorded = Path(page.video.path())
            final = out / f"walkthrough-{label}.webm"
            recorded.replace(final)
            if not any(recorded.parent.iterdir()):
                recorded.parent.rmdir()
            print(f"Recording saved to {final}")
        browser.close()

    summary = {
        "run_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_url": args.base_url,
        "browser": "Playwright WebKit, headless (Safari's engine, not Safari itself)",
        "mode": mode,
        "expected": args.expect,
        "ran_to_the_end": finished,
        "evidence_kind": verdict["statement"],
        "evidence": {
            "kind": verdict["kind"],
            "note_drafts": verdict["note_drafts"],
            "note_drafts_with_bedrock_usage": verdict["bedrock_responses"],
            "extractions": note_extractions,
        },
        "note_drafts": note_drafts,
        "reviewer_corrections": corrections,
        "screenshot_tool_stylesheets_refused_by_the_page": len(refused_tool_styles),
        "passed": sum(1 for item in checks if item["passed"]),
        "failed": sum(1 for item in checks if not item["passed"]),
        "checks": checks,
    }
    (out / "browser-check.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Evidence: {verdict['statement']}")
    if corrections:
        print(f"Reviewer corrections: {len(corrections)} field(s) typed in by the scripted reviewer, listed in the summary.")
    print(f"{summary['passed']} passed, {summary['failed']} failed. Details in {out / 'browser-check.json'}")
    sys.exit(1 if summary["failed"] else 0)


if __name__ == "__main__":
    main()
