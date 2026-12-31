# Try an MRI review

With the local app running, open [the interactive demo](http://127.0.0.1:8000/static/demo.html). The demo uses two fictional MRI orders and two fictional office checklists.

## A one-minute walkthrough

1. Open **Case 001**. The patient says a copy was sent. The packet contains only the order. Select a quote beside a field to see its source.
2. Select **View follow-up** to see what Office A would request. Close it and switch to **Office B**. The same order passes that office’s checklist without the report.
3. Return to **Office A**. Suppose the report just arrived. Select **Mark received**, **Save edits**, **Approve** and **Download JSON**. Open **History** to see who reviewed which version.
4. Try **Case 002**. A previous visit’s imaging site is mentioned, but the current site is unknown. Choose a fictional facility and save.

Approval means the reviewer checked the paperwork. Nothing is sent to an insurer. Each case and office keeps its own changes until you reset the demo or reload the tab.

## What runs where

The guest demo runs entirely in the browser. You can change the document inventory and choose a sample facility. The other fields show how the offline extractor read the original note. The JSON tab shows the original structured order. A download contains the approved edits and carries both `synthetic: true` and `simulation: true`.

The [signed-in app](http://127.0.0.1:8000/) uses the same review interface. It accepts custom synthetic notes or order JSON, allows corrections to every field and calls the configured backend for each decision. The guest demo never reads a signed-in session and makes no live model calls. For the earlier AWS runs, see [the run history](RUN_HISTORY.md).

## Make an offline copy

From the repository root, with the project environment active, run the following commands.

```sh
python scripts/build_demo.py
python -m pytest -q tests/test_demo.py
```

Open `build/demo/index.html` directly in a browser. This single file includes the interface and sample data. It works with the network disconnected.

Rebuild after changing the synthetic notes, orders, extractor, checklists or review interface. The builder runs the offline Python extractor and saves the checklist results for every combination of case, office, attachments and facility presence. The tests compare those results with signed-in service responses.

If Playwright WebKit is installed, run `python -m pytest -q scripts/check_demo.py` to exercise the portable file on desktop and mobile. The [original browser walkthrough](../scripts/browser_walkthrough.py) tests the signed-in app separately.
