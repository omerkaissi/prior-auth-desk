"use strict";

// Shared by the signed-in client and the self-contained, synthetic demo.
// Only fixed interface markup goes into templates. Values, quotes, checklist
// text, error messages and reviewers are always inserted as plain text.
const $ = (id) => document.getElementById(id);
const FIELDS = [
  ["patient_id", "Patient ID"], ["order_id", "Order ID"], ["health_plan", "Health plan"],
  ["member_id", "Member ID"], ["ordering_provider", "Ordering provider"],
  ["exam", "Exam"], ["facility", "Facility"],
];
const STATUS_LABELS = { pending_review: "Pending review", approved: "Approved", rejected: "Rejected", superseded: "Superseded" };

function el(tag, options = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(options)) {
    if (name === "class") node.className = value;
    else if (name === "text") node.textContent = value;
    else node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
}

const PATHS = {
  flask: "M8 3h8m-6 0v8l-6 9a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1l-6-9V3M7.5 15h9M7 19h10m-9-2h8",
  help: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM9 9a3 3 0 0 1 6 0c0 2-3 2-3 4m0 4h.01",
  reset: "M3 4v6h6M3 10a9 9 0 1 1 2 8",
  folder: "M3 7h18v12a1 1 0 0 1-1 1H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h5l3 3",
  office: "M2 21h20M4 21V3h12v9h4v9m-12-14h1m3 0h.2M8 11h1m3 0h.2M9 21v-5h3v5",
  down: "m6 9 6 6 6-6",
  note: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Zm0 0v6h6M8 12h8m-8 4h8",
  scan: "M8 3H5a2 2 0 0 0-2 2v3m13-5h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3m8 0h3a2 2 0 0 0 2-2v-3",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 6v6l4 2",
  clip: "M21 10 11 20A6 6 0 0 1 2.5 11.5L13 1.8a4.4 4.4 0 0 1 6 6.4L8.6 18a2.3 2.3 0 0 1-3.2-3.3L15 5.6",
  quote: "M5 19c4-2 6-5 6-9a4 4 0 1 0-4 4h1q-1 2-4 4ZM15 19c4-2 6-5 6-9a4 4 0 1 0-4 4h1q-1 2-4 4Z",
  tick: "m6 12 4 4 8-8",
  missing: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 7v6m0 4h.01",
  warning: "M10.3 4.3 1.8 19A1.4 1.4 0 0 0 3 21h18a1.4 1.4 0 0 0 1.2-2L13.7 4.3a2 2 0 0 0-3.4 0ZM12 10v4m0 3h.01",
  arrow: "M3 12h17m-6-6 6 6-6 6",
  checklist: "m2 6 2 2 3-4m-5 9 2 2 3-4m-5 9 2 2 3-4M11 6h11m-11 7h11m-11 7h11",
  lock: "M5 10h14v11H5ZM8 10V7a4 4 0 0 1 8 0v3",
  shield: "M12 2c3 2 6 3 9 3v6c0 5-4 9-9 11-5-2-9-6-9-11V5c3 0 6-1 9-3ZM8 12l3 3 5-6",
  close: "m6 6 12 12M6 18 18 6",
  download: "M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5",
  edit: "m4 16 13-13 4 4L8 20l-5 1Zm10-10 4 4",
};

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", "icon i-" + name);
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", PATHS[name]);
  svg.append(path);
  return svg;
}

function originText(record) {
  if (record.status === "conflict") return "Conflict · the source gives " + record.alternatives.join(" and ") + ". Enter the correct value.";
  if (record.status === "unverified") return "Discarded · a proposed value did not match the source text.";
  if (record.status === "human") return "Entered by a reviewer.";
  if (record.status === "unknown") return record.origin === "human_edit" ? "Cleared by a reviewer." : "Unknown · check the source.";
  if (record.origin === "order_json") return "From the order file.";
  return "From the note: “" + record.evidence + "”";
}

function saveJSON(data) {
  const blob = new Blob([JSON.stringify(data, null, 2) + "\n"], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const name = (data.local_metadata.order_id || data.review.draft_id).replace(/[^a-zA-Z0-9_-]/g, "_");
  const link = el("a", { href: url, download: `prior-auth-${name}-v${data.review.version}.json` });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

// Match the extractor's whitespace-normalized quotes without altering the note.
function highlight(source, quote, kind = "evidence") {
  const view = $("source-view");
  view.replaceChildren();
  const pattern = quote && quote.trim().split(/\s+/).map((s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
  const match = pattern && new RegExp(pattern, "i").exec(source);
  if (!match) {
    view.textContent = source;
    return;
  }
  const mark = el("mark", { class: kind, text: match[0] });
  view.append(source.slice(0, match.index), mark, source.slice(match.index + match[0].length));
  if (view.scrollHeight > view.clientHeight) {
    const delta = mark.getBoundingClientRect().top - view.getBoundingClientRect().top;
    if (delta < 0 || delta > view.clientHeight - 35) view.scrollTop += delta - view.clientHeight / 3;
  }
}

function createReview({ state, demo = false, facilities = [], save, decide, download }) {
  $("review-panel").innerHTML = `
    <div class="workspace">
      <div class="columns">
        <section class="column original" aria-labelledby="source-heading">
          <div class="section-head">
            <h2 id="source-heading" data-icon="note">Source note</h2>
            <div class="segment" id="formats" role="group" aria-label="Original case format">
              <button type="button" id="note-tab" aria-pressed="true">Note</button>
              <button type="button" id="json-tab" aria-pressed="false">JSON</button>
            </div>
          </div>
          <pre id="source-view" tabindex="0" aria-labelledby="source-heading" class="source"></pre>
          <div class="attachments">
            <h3 data-icon="clip">Attachments</h3>
            <label class="attachment">
              <input type="checkbox" id="review-order">
              <span class="attachment-symbol" aria-hidden="true"></span>MRI order
              <span class="receipt"></span>
            </label>
            <label class="attachment">
              <input type="checkbox" id="review-report">
              <span class="attachment-symbol" aria-hidden="true"></span>Outside report
              <span class="receipt"></span>
            </label>
            <p id="extra-docs" class="hint" hidden></p>
          </div>
        </section>
        <section class="column extracted" aria-labelledby="fields-heading">
          <div class="section-head">
            <h2 id="fields-heading" data-icon="scan">Extracted fields</h2>
            <button type="button" class="link" data-icon="clock" data-open="history-dialog">History</button>
          </div>
          <div id="fields-form"></div>
          <div id="feedback" aria-live="polite">
            <ul id="findings"></ul>
            <button type="button" id="show-follow-up" class="link" data-open="follow-dialog">View follow-up</button>
          </div>
        </section>
      </div>
      <div class="action-bar">
        <div class="version">
          <button type="button" class="link" data-icon="checklist" data-open="policy-dialog">View checklist</button>
          <span id="version-number"></span>
          <span id="action-hint" role="status"></span>
        </div>
        <div class="actions">
          <button type="button" id="undo" class="text-button" hidden>Undo edits</button>
          <button type="button" id="reject" class="text-button">Reject</button>
          <button type="button" id="save">Save edits</button>
          <button type="button" id="approve" class="primary" aria-describedby="action-hint">Approve</button>
          <button type="button" id="download" class="primary" data-icon="download" disabled hidden>Download JSON</button>
        </div>
      </div>
    </div>
    <p id="draft-summary" class="hint"></p>
    <details id="export-details" hidden>
      <summary>Last downloaded file</summary>
      <pre id="export-view" class="source" tabindex="0"></pre>
    </details>
    <dialog id="history-dialog" aria-labelledby="history-heading">
      <div class="dialog-heading"><h2 id="history-heading">Review history</h2></div>
      <ol id="audit" class="audit"></ol>
    </dialog>
    <dialog id="policy-dialog" aria-labelledby="policy-heading">
      <div class="dialog-heading"><h2 id="policy-heading">Office checklist</h2></div>
      <div id="policy-view"></div>
      <p id="report-statement" class="fine-print"></p>
    </dialog>
    <dialog id="follow-dialog" aria-labelledby="follow-heading">
      <div class="dialog-heading"><h2 id="follow-heading">Follow-up draft</h2></div>
      <pre id="follow-up" tabindex="0"></pre>
      <p id="copy-status" role="status"></p>
      <div class="dialog-actions">
        <button type="button" data-close>Close</button>
        <button type="button" class="primary" id="copy-follow">Copy draft</button>
      </div>
    </dialog>
    <dialog id="field-dialog" aria-labelledby="field-heading">
      <div class="dialog-heading"><h2 id="field-heading"></h2></div>
      <p id="field-origin"></p>
      <p id="field-mapping" class="fine-print"></p>
    </dialog>`;
  for (const title of document.querySelectorAll("#review-panel .dialog-heading")) {
    title.append(el("button", { type: "button", class: "icon-button", "data-close": "", "aria-label": "Close" }, icon("close")));
  }
  for (const element of document.querySelectorAll("[data-icon]")) element.prepend(icon(element.dataset.icon));
  for (const choice of document.querySelectorAll(".choice")) choice.append(icon("down"));
  for (const button of document.querySelectorAll("[data-open]")) {
    button.addEventListener("click", () => {
      $("copy-status").textContent = "";
      $(button.dataset.open).showModal();
    });
  }
  for (const btn of document.querySelectorAll("[data-close]")) {
    btn.addEventListener("click", () => btn.closest("dialog").close());
  }
  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      const { left, right, top, bottom } = dialog.getBoundingClientRect();
      if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) dialog.close();
    });
  }
  $("show-follow-up").append(icon("arrow"));
  $("copy-follow").addEventListener("click", async () => {
    const draft = state.draft;
    try {
      await navigator.clipboard.writeText($("follow-up").textContent);
      if (draft === state.draft) $("copy-status").textContent = "Draft copied. Nothing has been sent.";
    } catch {
      if (draft !== state.draft) return;
      const range = document.createRange();
      range.selectNodeContents($("follow-up"));
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      $("copy-status").textContent = "The text is selected. Use your device’s Copy command.";
    }
  });

  let showJSON = false;
  let shownDraft = null;
  function displaySource(key) {
    if (!state.draft) return;
    const { source, order, report_statement: statement, fields } = state.draft;
    const json = demo && showJSON;
    const text = json ? JSON.stringify(order, null, 2) : source.text;
    const record = key && fields[key];
    const quote = record && (json && Object.hasOwn(order, key) && record.origin !== "human_edit"
      ? JSON.stringify(key) + ": " + JSON.stringify(order[key]) : record.evidence);
    const fallback = !json && statement?.verified && statement.evidence;
    highlight(text, quote || fallback, quote ? "evidence" : "report");
    if (demo) $("source-heading").lastChild.textContent = json ? "Order JSON" : "Source note";
    $("note-tab").setAttribute("aria-pressed", String(!json));
    $("json-tab").setAttribute("aria-pressed", String(json));
  }
  $("note-tab").onclick = () => { showJSON = false; displaySource(); };
  $("json-tab").onclick = () => { showJSON = true; displaySource(); };
  $("formats").hidden = !demo;
  $("draft-summary").hidden = demo;

  function renderField([key, label]) {
    const draft = state.draft;
    const record = draft.fields[key];
    const fieldId = "field-" + key;
    const originId = "origin-" + key;
    const input = el(demo && key === "facility" ? "select" : "input", {
      id: fieldId, "aria-describedby": originId, autocomplete: "off",
    });
    if (input.tagName === "SELECT") {
      input.add(new Option("Choose a facility", ""));
      for (const site of facilities) input.add(new Option(site, site));
    } else {
      input.type = "text";
      input.maxLength = 120;
      input.readOnly = demo;
      input.placeholder = "Unknown";
    }
    input.value = record.value ?? "";
    input.addEventListener("input", refresh);
    input.addEventListener("change", refresh);
    const origin = originText(record);
    const flag = ["conflict", "unverified", "unknown", "human"].includes(record.status);
    const note = el("span", { id: originId, class: "origin" + (flag ? " flag" : " sr-only"), text: origin });
    const citation = el("button", {
      type: "button", class: "icon-button quote", "aria-label": "View source for " + label, title: "View source for " + label,
    }, icon(record.origin === "human_edit" ? "edit" : "quote"));
    function showCitation() {
      displaySource(key);
      $("field-heading").textContent = label;
      $("field-origin").textContent = origin;
      const location = draft.form_locations[key];
      $("field-mapping").textContent = location ? "Form " + location : "Internal identifier kept in local metadata.";
      $("field-dialog").showModal();
    }
    citation.addEventListener("click", showCitation);
    if (input.readOnly) {
      input.tabIndex = -1;
      input.addEventListener("click", showCitation);
    }
    for (const target of [input, citation]) {
      target.addEventListener("focus", () => displaySource(key));
      target.addEventListener("mouseenter", () => displaySource(key));
      target.addEventListener("mouseleave", () => { if (document.activeElement !== target) displaySource(); });
      target.addEventListener("blur", () => displaySource());
    }
    return el("div", { class: "field-row" },
      el("label", { for: fieldId, text: label }), el("div", { class: "input-group" }, input, citation), note);
  }

  function pendingEdits() {
    const draft = state.draft;
    const fields = {};
    for (const [key] of FIELDS) {
      const input = $("field-" + key);
      const value = input.value.trim() === "" ? null : input.value;
      const changed = value !== draft.fields[key].value;
      input.classList.toggle("changed", changed);
      if (changed) fields[key] = value;
    }
    const inventory = ["order", "report"].filter((key) => $("review-" + key).checked);
    inventory.push(...draft.attachments.filter((item) => item !== "order" && item !== "report"));
    const inventoryChanged = inventory.length !== draft.attachments.length || inventory.some((item) => !draft.attachments.includes(item));
    return { fields, inventory, inventoryChanged, dirty: inventoryChanged || Object.keys(fields).length > 0 };
  }

  function renderFeedback(draft) {
    const findings = $("findings");
    const status = draft.status;
    const names = { report: "Outside report missing", order: "MRI order missing", facility: "Facility needed" };
    const canFollow = Boolean(draft.follow_up);
    const blocks = draft.findings.filter((finding) => finding.blocking);
    const reportOnly = demo && draft.office === "office-a" && blocks.length === 1 &&
      blocks[0].code === "missing_document" && blocks[0].target === "report";
    const tone = status === "rejected" ? "rejected" : blocks.length ? "warning" : "ready";
    const rows = [];
    if (status === "rejected") rows.push(el("li", {}, el("strong", { text: "Draft rejected" }), "Edit and save to start a new review."));
    if (status === "approved") rows.push(el("li", {}, el("strong", { text: "Approved for export" }), "Download the reviewed JSON. Nothing has been submitted."));
    if (!blocks.length && status === "pending_review") {
      const detail = demo && draft.office === "office-b" ? "Office B accepts the order alone. The report and facility can follow later." : "The office checklist is complete. Review the fields before approving.";
      rows.push(el("li", {}, el("strong", { text: "Ready for review" }), detail));
    }
    for (const finding of draft.findings) {
      const isMissing = ["missing_document", "missing_field"].includes(finding.code);
      const heading = finding.blocking ? (isMissing && names[finding.target]) || "Review needed" : "Check the source";
      const message = reportOnly && finding.blocking ? "Office A requires the MRI order and an outside report." : finding.message;
      const item = el("li", {}, el("strong", { text: heading }), message);
      if (finding.citation && (!demo || !reportOnly)) {
        item.append(el("span", { class: "cite", text: ` ${finding.citation.policy_id} ${finding.citation.section}` }));
      }
      if (finding.blocking && !demo) item.append(el("span", { class: "cite", text: " · Blocks approval" }));
      rows.push(item);
    }
    $("feedback").className = tone;
    findings.replaceChildren(...rows);
    $("feedback").querySelector(":scope > svg")?.remove();
    $("feedback").prepend(icon(tone === "ready" ? "tick" : "warning"));
    $("follow-up").textContent = draft.follow_up || "";
    $("show-follow-up").hidden = !canFollow;
  }

  function refresh() {
    const draft = state.draft;
    if (!draft) return;
    const { dirty } = pendingEdits();
    const pending = draft.status === "pending_review";
    const disabled = state.busy || !draft.is_current;
    for (const [key] of FIELDS) $("field-" + key).disabled = disabled;
    for (const key of ["order", "report"]) {
      const input = $("review-" + key);
      const label = input.parentElement;
      input.disabled = disabled;
      label.querySelector(".receipt").textContent = input.checked ? "Received" : "Mark received";
      label.querySelector(".attachment-symbol").replaceChildren(icon(input.checked ? "tick" : "missing"));
      label.title = input.checked ? "Click to mark as missing" : "Click to mark as received";
    }
    $("save").disabled = disabled || !dirty;
    $("save").classList.toggle("primary", dirty);
    $("save").hidden = !pending && !dirty;
    $("undo").hidden = !dirty;
    $("undo").disabled = disabled;
    $("reject").disabled = disabled || dirty || !pending;
    $("reject").hidden = dirty || !pending;
    $("approve").disabled = disabled || dirty || !pending || (demo && !draft.can_approve);
    $("approve").hidden = !pending;
    $("approve").replaceChildren(...(draft.blocking || dirty ? [icon("lock"), "Approve"] : ["Approve"]));
    $("download").disabled = disabled || dirty || !draft.can_export;
    $("download").hidden = !draft.can_export || dirty;
    $("show-follow-up").disabled = dirty || state.busy;
    $("export-details").hidden = dirty || !state.lastExport;
    $("feedback").hidden = dirty;
    $("edit-hint").hidden = !dirty;
    $("action-hint").textContent = dirty ? "Save to recheck the paperwork." :
      draft.status === "rejected" ? "Rejected. Edit this case to start a new review." :
      draft.blocking && pending ? "Resolve the missing items before approval." : STATUS_LABELS[draft.status];
    $("action-hint").className = draft.status === "rejected" && !dirty ? "rejected-hint" : "sr-only";
    $("approve").classList.toggle("blocked", Boolean(draft.blocking));
  }

  const editHint = el("div", { id: "edit-hint", role: "status" }, icon("edit"),
    el("div", {}, el("strong", { text: "Unsaved changes" }), "Save edits to recheck the paperwork. A new version needs a new approval."));
  $("feedback").after(editHint);
  $("undo").addEventListener("click", () => render());
  $("save").addEventListener("click", () => save(pendingEdits()));
  $("approve").addEventListener("click", () => decide("approve"));
  $("reject").addEventListener("click", () => decide("reject"));
  $("download").addEventListener("click", download);
  for (const id of ["review-order", "review-report"]) $(id).addEventListener("change", refresh);

  function clear() {
    shownDraft = null;
    showJSON = false;
    for (const dialog of document.querySelectorAll("#review-panel dialog[open]")) dialog.close();
    for (const id of ["draft-summary", "source-view", "fields-form", "audit", "policy-view", "report-statement",
      "version-number", "follow-up", "copy-status", "findings", "field-origin", "field-heading", "field-mapping",
      "action-hint", "export-view", "extra-docs"]) $(id).replaceChildren();
    $("review-order").checked = $("review-report").checked = false;
    $("export-details").open = false;
    $("review-panel").hidden = true;
  }

  function render() {
    const draft = state.draft;
    if (!draft) return clear();
    if (shownDraft !== draft.draft_id) {
      showJSON = false;
      $("source-view").scrollTop = 0;
    }
    shownDraft = draft.draft_id;
    $("review-panel").hidden = false;
    $("version-number").textContent = "Version " + draft.version;
    if (!demo) {
      const extraction = draft.extraction;
      const provider = extraction.model_id || extraction.provider;
      const usage = Number.isInteger(extraction.input_tokens) && Number.isInteger(extraction.output_tokens)
        ? ` (${extraction.input_tokens} input + ${extraction.output_tokens} output tokens reported by Bedrock)` : "";
      $("draft-summary").textContent = [
        "Draft " + draft.draft_id, "version " + draft.version, draft.policy ? "checklist " + draft.policy.policy_id : "no checklist",
        draft.source.kind === "note" ? "extracted by " + provider + usage : "read from order JSON", STATUS_LABELS[draft.status],
      ].join(" · ");
      $("source-heading").replaceChildren(icon("note"), draft.source.kind === "note" ? "Source note" : "Order JSON");
    }
    displaySource();
    const statement = draft.report_statement;
    $("report-statement").textContent = statement
      ? (statement.evidence ? "The original note says “" + statement.evidence + "”. " : "") +
        "Only the attachment inventory counts as received." : "Only the attachment inventory counts as received.";
    $("review-order").checked = draft.attachments.includes("order");
    $("review-report").checked = draft.attachments.includes("report");
    const extra = draft.attachments.filter((item) => !["order", "report"].includes(item));
    $("extra-docs").hidden = !extra.length;
    $("extra-docs").textContent = extra.length ? "Also received · " + extra.join(", ") : "";
    $("policy-view").replaceChildren(...(draft.policy ? draft.policy.sections.map((section) =>
      el("p", { class: "policy" }, el("strong", { text: section.policy_id + " " + section.section }), section.text))
      : [el("p", { text: "No checklist applies to this exam in this office." })]));
    $("fields-form").replaceChildren(...FIELDS.map(renderField));
    renderFeedback(draft);
    $("audit").replaceChildren(...draft.audit.map((event) => el("li", {},
      el("strong", { text: `Version ${event.version} · ${event.action}` }),
      `${event.reviewer} · ${event.office}`,
      el("time", { datetime: event.at, text: new Date(event.at).toLocaleString() }))));
    const exported = state.lastExport;
    $("export-view").textContent = exported ? JSON.stringify(exported, null, 2) : "";
    if (!exported) $("export-details").open = false;
    refresh();
  }
  return { render, refresh, clear, pendingEdits };
}
