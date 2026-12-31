"""Build a portable browser demo from the two synthetic orders. No API or AWS access.

    python scripts/build_demo.py

The FastAPI site uses the same files directly. The standalone HTML includes
only the demo entry point, the shared review UI and synthetic scenarios.
"""

import base64
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from referral_desk.checks import run_checks  # noqa: E402
from referral_desk.extraction import KeywordExtractor  # noqa: E402
from referral_desk.service import FORM_LOCATIONS, FORM_REFERENCE  # noqa: E402

WEB = ROOT / "referral_desk" / "web"
FIXTURES = ROOT / "data" / "synthetic"
SAMPLES = {"001": "mri_order", "002": "mri_order_no_facility"}
OFFICES = ("office-a", "office-b")
FACILITIES = ("Demo Imaging Center 01", "Demo Imaging Center 02")
OUTPUT = ROOT / "build" / "demo" / "index.html"


def make_catalog():
    """Capture every reachable checklist result instead of reimplementing rules in JS.

    The only changes allowed in the guest demo are receipt of either document
    and a choice of fictional imaging facility. The signed-in app remains
    fully editable and asks the server to recheck every version.
    """
    cases, policies, messages = {}, {}, []
    extractor = KeywordExtractor()

    def message_index(value):
        if value not in messages:
            messages.append(value)
        return messages.index(value)

    for case_id, stem in SAMPLES.items():
        text = (FIXTURES / "notes" / f"{stem}.txt").read_text(encoding="utf-8")
        order = json.loads((FIXTURES / f"{stem}.json").read_text(encoding="utf-8"))
        result = extractor.extract(text)
        fields = result["fields"]
        if any(record["value"] != order.get(key) for key, record in fields.items()):
            raise ValueError(f"Check synthetic case {case_id} before rebuilding the demo.")
        statement = result["report_statement"]
        checks = {}
        for office in OFFICES:
            checks[office] = {}
            for mask in range(8):
                attachments = [key for bit, key in enumerate(("order", "report")) if mask & (1 << bit)]
                site = FACILITIES[0] if mask & 4 else None
                records = {**fields, "facility": {"value": site, "status": "human" if site else "unknown"}}
                policy, findings, follow_up = run_checks(office, records, attachments, statement)
                policies[office] = policy
                checks[office][mask] = {
                    "findings": [message_index(finding) for finding in findings],
                    "follow_up": message_index(follow_up) if follow_up else None,
                }
        cases[case_id] = {
            "source": {"kind": "note", "text": text},
            "order": order,
            "fields": fields,
            "attachments": order["attachments"],
            "report_statement": statement,
            "checks": checks,
        }
    return {
        "cases": cases,
        "facilities": FACILITIES,
        "policies": policies,
        "messages": messages,
        "locations": FORM_LOCATIONS,
        "reference": FORM_REFERENCE,
    }


def catalog_script():
    # Also safe when embedded inside a script tag in the portable file.
    payload = json.dumps(make_catalog(), ensure_ascii=False, indent=2).replace("<", r"\u003c")
    return "// Generated from synthetic fixtures by scripts/build_demo.py.\nconst DEMO = " + payload + ";\n"


def _hash(content):
    digest = hashlib.sha256(content.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def standalone_html(catalog):
    """Bundle from an explicit allowlist. The portable page cannot call any API."""
    html = (WEB / "demo.html").read_text(encoding="utf-8")
    css = (WEB / "styles.css").read_text(encoding="utf-8")
    icon = base64.b64encode((WEB / "favicon.svg").read_bytes()).decode("ascii")
    html = html.replace('"favicon.svg"', f'"data:image/svg+xml;base64,{icon}"')
    html = html.replace('<link rel="stylesheet" href="styles.css">', f"<style>{css}</style>")
    hashes = []
    for name in ("demo-data.js", "review.js", "demo.js"):
        script = catalog if name == "demo-data.js" else (WEB / name).read_text(encoding="utf-8")
        if "</script" in script.lower():
            raise ValueError(f"Cannot inline {name} safely.")
        html = html.replace(f'<script src="{name}"></script>', f"<script>{script}</script>")
        hashes.append(_hash(script))
    policy = (
        "default-src 'none'; img-src data:; base-uri 'none'; form-action 'none'; "
        f"connect-src 'none'; style-src {_hash(css)}; script-src {' '.join(hashes)}"
    )
    start = html.index('content="', html.index('http-equiv="Content-Security-Policy"')) + len('content="')
    end = html.index('"', start)
    return html[:start] + policy + html[end:]


def main():
    catalog = catalog_script()
    (WEB / "demo-data.js").write_text(catalog, encoding="utf-8")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(standalone_html(catalog), encoding="utf-8")
    print(f"Built {OUTPUT.relative_to(ROOT)} with two synthetic cases and two fictional checklists.")


if __name__ == "__main__":
    main()
