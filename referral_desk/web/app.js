"use strict";

// Prior Auth Desk · browser client.
// The office token lives only in `state.token`. It is never written to
// browser storage, cookies or the URL. Every decision shown here is made
// again by the server.

const FIELDS = [
  ["health_plan", "Health plan"],
  ["member_id", "Member ID"],
  ["ordering_provider", "Ordering provider"],
  ["facility", "Imaging facility"],
  ["exam", "Exam"],
  ["order_id", "Order ID"],
  ["patient_id", "Internal patient ID"],
];
const STATUS_LABELS = {
  pending_review: "Pending review",
  approved: "Approved",
  rejected: "Rejected",
  superseded: "Superseded",
};

const state = {
  token: null,
  reviewer: "",
  office: null,
  draft: null,
  samples: [],
  lastExport: null,
  busy: false,
  epoch: 0,
  controller: new AbortController(),
};

const $ = (id) => document.getElementById(id);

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

// --- Server calls -------------------------------------------------------------

async function api(method, path, body) {
  const epoch = state.epoch;
  const headers = { Accept: "application/json" };
  if (state.token) headers["X-Office-Token"] = state.token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: state.controller.signal,
    cache: "no-store",
  });
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  if (epoch !== state.epoch) {
    // The office changed while this was in flight. Drop the answer.
    const stale = new Error("The office changed.");
    stale.name = "AbortError";
    throw stale;
  }
  if (!response.ok) {
    const detail = data && data.error ? data.error : {};
    const failure = new Error(detail.message || `The request failed (${response.status}).`);
    failure.code = detail.code || `http_${response.status}`;
    throw failure;
  }
  return data;
}

async function run(label, task) {
  if (state.busy) return;
  state.busy = true;
  $("alert").hidden = true;
  $("status").textContent = label;
  $("status").classList.add("busy");
  refreshActions();
  try {
    await task();
    $("status").textContent = "";
  } catch (error) {
    $("status").textContent = "";
    if (error.name !== "AbortError") {
      $("alert").textContent = error.code ? `${error.message} (${error.code})` : error.message;
      $("alert").hidden = false;
    }
  } finally {
    state.busy = false;
    $("status").classList.remove("busy");
    refreshActions();
  }
}

// --- Session ------------------------------------------------------------------

function clearSession() {
  state.epoch += 1;
  state.controller.abort();
  state.controller = new AbortController();
  state.token = null;
  state.office = null;
  state.reviewer = "";
  state.draft = null;
  state.samples = [];
  state.lastExport = null;
  $("token-input").value = "";
  $("source-input").value = "";
  $("intake-order").checked = false;
  $("intake-report").checked = false;
  $("sample-buttons").replaceChildren();
  $("alert").hidden = true;
  renderSession();
  renderDraft();
}

function renderSession() {
  const signedIn = state.office !== null;
  $("office-badge").textContent = signedIn ? `Office: ${state.office.name}` : "Not signed in";
  $("office-badge").classList.toggle("badge-muted", !signedIn);
  $("token-input").disabled = signedIn;
  $("reviewer-input").disabled = signedIn;
  $("sign-in").hidden = signedIn;
  $("sign-out").hidden = !signedIn;
  $("intake-panel").hidden = !signedIn;
}

async function signIn(event) {
  event.preventDefault();
  const token = $("token-input").value;
  const reviewer = $("reviewer-input").value.trim();
  await run("Checking the office token…", async () => {
    state.token = token;
    try {
      state.office = await api("GET", "/api/session");
    } catch (error) {
      state.token = null;
      throw error;
    }
    state.reviewer = reviewer;
    $("token-input").value = "";
    state.samples = await api("GET", "/api/samples");
    renderSamples();
    renderSession();
    $("source-input").focus();
  });
}

function renderSamples() {
  const buttons = [];
  for (const sample of state.samples) {
    for (const kind of ["note", "json"]) {
      const button = el("button", { type: "button", text: `Sample ${sample.id} · ${kind === "note" ? "note" : "JSON"}` });
      button.title = sample.title;
      button.addEventListener("click", () => {
        $("source-input").value = sample[kind];
        document.querySelector(`input[name="input-kind"][value="${kind}"]`).checked = true;
        $("intake-order").checked = sample.attachments.includes("order");
        $("intake-report").checked = sample.attachments.includes("report");
        $("status").textContent = `Loaded ${sample.title}.`;
      });
      buttons.push(button);
    }
  }
  $("sample-buttons").replaceChildren(...buttons);
}

// --- Intake -------------------------------------------------------------------

async function prepareDraft(event) {
  event.preventDefault();
  const attachments = [];
  if ($("intake-order").checked) attachments.push("order");
  if ($("intake-report").checked) attachments.push("report");
  const body = {
    input_kind: document.querySelector('input[name="input-kind"]:checked').value,
    text: $("source-input").value,
    attachments,
    reviewer: state.reviewer,
  };
  await run("Preparing the draft…", async () => {
    state.draft = await api("POST", "/api/drafts", body);
    state.lastExport = null;
    renderDraft();
    $("review-title").scrollIntoView({ behavior: "smooth", block: "start" });
  });
}

// --- Review -------------------------------------------------------------------

function originText(record) {
  if (record.status === "conflict") {
    return [`Conflict · the source gives ${record.alternatives.join(" and ")}. Enter the correct value.`, true];
  }
  if (record.status === "unverified") {
    return ["Discarded · a proposed value did not match the source text.", true];
  }
  if (record.status === "human") return ["Entered by a reviewer.", false];
  if (record.status === "unknown") {
    // An empty field means nothing was extracted. It does not mean the source
    // leaves the value out: the extractor may have missed it.
    return [record.origin === "human_edit" ? "Cleared by a reviewer." : "Unknown · check the source.", false];
  }
  if (record.origin === "order_json") return ["From the order file.", false];
  return [`From the note: “${record.evidence}”`, false];
}

function inventoryFromReview() {
  const draft = state.draft;
  const others = draft.attachments.filter((label) => label !== "order" && label !== "report");
  const inventory = [];
  if ($("review-order").checked) inventory.push("order");
  if ($("review-report").checked) inventory.push("report");
  return inventory.concat(others);
}

function pendingEdits() {
  const draft = state.draft;
  const fields = {};
  for (const [key] of FIELDS) {
    const input = $(`field-${key}`);
    const value = input.value.trim() === "" ? null : input.value;
    const changed = value !== draft.fields[key].value;
    input.classList.toggle("changed", changed);
    if (changed) fields[key] = value;
  }
  const inventory = inventoryFromReview();
  const inventoryChanged = inventory.slice().sort().join("|") !== draft.attachments.slice().sort().join("|");
  return { fields, inventory, inventoryChanged, dirty: Object.keys(fields).length > 0 || inventoryChanged };
}

function refreshActions() {
  const draft = state.draft;
  for (const id of ["sign-in", "sign-out", "prepare"]) $(id).disabled = state.busy;
  if (!draft) return;
  const { dirty } = pendingEdits();
  const editable = draft.is_current;
  $("save").disabled = state.busy || !editable || !dirty;
  $("approve").disabled = state.busy || !editable || dirty || draft.status !== "pending_review";
  $("reject").disabled = state.busy || !editable || dirty || draft.status !== "pending_review";
  $("download").disabled = state.busy || dirty || !draft.can_export;
  let hint = "";
  if (dirty) hint = "You have unsaved edits. Save them as a new version before approving or downloading.";
  else if (draft.status === "pending_review" && draft.blocking) hint = "Open findings block approval. The server checks this again.";
  else if (draft.status === "pending_review") hint = "Ready for a person to approve or reject.";
  else if (draft.can_export) hint = "This approved version can be downloaded. Any edit will require a new approval.";
  else if (draft.status === "rejected") hint = "Rejected. Edit the draft to start a new version.";
  $("action-hint").textContent = hint;
}

function renderDraft() {
  const draft = state.draft;
  $("review-panel").hidden = draft === null;
  if (draft === null) return;

  const stateBadge = el("span", {
    class: `state state-${draft.status}`,
    text: STATUS_LABELS[draft.status] || draft.status,
  });
  const extraction = draft.extraction;
  const provider = extraction.model_id || extraction.provider;
  // Token counts exist only when a model really answered this draft. Showing
  // them lets a live draft be told apart from an offline one on the page itself.
  const usage =
    Number.isInteger(extraction.input_tokens) && Number.isInteger(extraction.output_tokens)
      ? ` (${extraction.input_tokens} input + ${extraction.output_tokens} output tokens reported by Bedrock)`
      : "";
  const parts = [
    `Draft ${draft.draft_id}`,
    `version ${draft.version}`,
    draft.policy ? `checklist ${draft.policy.policy_id}` : "no checklist",
    draft.source.kind === "note" ? `extracted by ${provider}${usage}` : "read from order JSON",
  ];
  $("draft-summary").replaceChildren(parts.join(" · "), stateBadge);

  $("source-view").textContent = draft.source.text;
  const statement = draft.report_statement;
  $("report-statement").textContent = statement
    ? `The note's wording about a report was read as “${statement.label.replace("_", " ")}”` +
      (statement.evidence ? ` from “${statement.evidence}”.` : ".") +
      " The inventory below is what counts."
    : "";
  $("review-order").checked = draft.attachments.includes("order");
  $("review-report").checked = draft.attachments.includes("report");
  $("review-order").disabled = !draft.is_current;
  $("review-report").disabled = !draft.is_current;

  const sections = draft.policy
    ? draft.policy.sections.map((section) =>
        el("div", { class: "policy" }, el("b", { text: `${section.policy_id} ${section.section} ` }), section.text))
    : [el("p", { class: "hint", text: "No checklist applies to this exam in this office." })];
  $("policy-view").replaceChildren(...sections);

  const rows = FIELDS.map(([key, label]) => {
    const record = draft.fields[key];
    const where = draft.form_locations[key] ? `Form ${draft.form_locations[key]}` : "Local metadata, not on the form";
    const input = el("input", { id: `field-${key}`, type: "text", maxlength: "120", autocomplete: "off" });
    input.value = record.value === null ? "" : record.value;
    input.disabled = !draft.is_current;
    input.addEventListener("input", refreshActions);
    const [text, flagged] = originText(record);
    return el(
      "div",
      { class: "field-row" },
      el("label", { for: `field-${key}` }, label, el("span", { class: "where", text: where })),
      input,
      el("span", { class: flagged ? "origin flag" : "origin", text }),
    );
  });
  $("fields-form").replaceChildren(...rows);

  const findings = draft.findings.map((finding) => {
    const item = el(
      "li",
      { class: finding.blocking ? "blocking" : "" },
      el("span", { class: "tag", text: finding.blocking ? "Blocks approval" : "Note" }),
      finding.message,
    );
    if (finding.citation) {
      item.append(
        el(
          "p",
          { class: "citation" },
          el("b", { text: `${finding.citation.policy_id} ${finding.citation.section}` }),
          finding.citation.text,
        ),
      );
    }
    return item;
  });
  if (findings.length === 0) {
    findings.push(el("li", { class: "clear", text: "No open findings against this office's checklist." }));
  }
  $("findings").replaceChildren(...findings);

  $("follow-up").textContent = draft.follow_up || "No follow-up is needed for this version.";

  $("audit").replaceChildren(
    ...draft.audit.map((event) =>
      el(
        "li",
        {},
        `Version ${event.version} · ${event.action} by ${event.reviewer} · ${event.office}`,
        el("time", { datetime: event.at, text: new Date(event.at).toLocaleString() }),
      )),
  );

  $("export-details").hidden = state.lastExport === null;
  $("export-view").textContent = state.lastExport === null ? "" : JSON.stringify(state.lastExport, null, 2);
  refreshActions();
}

async function saveEdits() {
  const draft = state.draft;
  const edits = pendingEdits();
  const body = { base_version: draft.version, fields: edits.fields, reviewer: state.reviewer };
  if (edits.inventoryChanged) body.attachments = edits.inventory;
  await run("Saving a new version and rechecking…", async () => {
    state.draft = await api("PUT", `/api/drafts/${encodeURIComponent(draft.draft_id)}`, body);
    state.lastExport = null;
    renderDraft();
  });
}

async function review(action) {
  const draft = state.draft;
  await run(action === "approve" ? "Recording the approval…" : "Recording the rejection…", async () => {
    state.draft = await api("POST", `/api/drafts/${encodeURIComponent(draft.draft_id)}/review`, {
      version: draft.version,
      action,
      reviewer: state.reviewer,
    });
    renderDraft();
  });
}

async function download() {
  const draft = state.draft;
  await run("Preparing the approved file…", async () => {
    const result = await api("POST", `/api/drafts/${encodeURIComponent(draft.draft_id)}/export`, {
      version: draft.version,
      reviewer: state.reviewer,
    });
    state.lastExport = result.export;
    state.draft = result.draft;
    const blob = new Blob([JSON.stringify(result.export, null, 2) + "\n"], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const orderId = result.export.local_metadata.order_id || draft.draft_id;
    const link = el("a", { href: url, download: `prior-auth-${orderId}-v${draft.version}.json` });
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    renderDraft();
    $("export-details").open = true;
  });
}

// --- Start --------------------------------------------------------------------

$("session-form").addEventListener("submit", signIn);
$("sign-out").addEventListener("click", clearSession);
$("intake-form").addEventListener("submit", prepareDraft);
$("save").addEventListener("click", saveEdits);
$("approve").addEventListener("click", () => review("approve"));
$("reject").addEventListener("click", () => review("reject"));
$("download").addEventListener("click", download);
$("review-order").addEventListener("change", refreshActions);
$("review-report").addEventListener("change", refreshActions);

renderSession();
fetch("/api/mode", { cache: "no-store" })
  .then((response) => response.json())
  .then((mode) => {
    $("mode-badge").textContent = mode.label;
    $("mode-badge").classList.toggle("badge-live", mode.live === true);
  })
  .catch(() => {
    $("mode-badge").textContent = "Mode unknown · server unreachable";
  });
