"use strict";

// A bounded rehearsal, isolated from the API. No sign-in, free-text intake,
// stored data or model calls. Each case/office pair has its own review history.
const state = { draft: null, busy: false, lastExport: null };
const sessions = new Map();
const reviewer = "Demo reviewer";
const ui = createReview({ state, demo: true, facilities: DEMO.facilities, save, decide, download });

function renderCase() {
  // Keep saved reviews separate when comparing offices, including the
  // description in the selector after the original gap has been resolved.
  const current = state.draft;
  for (const option of $("case-select").options) {
    const draft = sessions.get(current.office + "/" + option.value);
    const order = DEMO.cases[option.value].order;
    const report = (draft?.attachments ?? order.attachments).includes("report");
    const facility = draft ? draft.fields.facility.value : order.facility;
    let label = "Complete packet";
    if (draft && !draft.attachments.includes("order")) label = "Missing order";
    else if (!report) label = "Missing report";
    else if (!facility) label = "Facility unknown";
    if (draft?.status === "approved") label = "Approved";
    if (draft?.status === "rejected") label = "Rejected";
    option.textContent = "Case " + option.value + " · " + label;
  }
  ui.render();
}

function check(draft) {
  const mask = Number(draft.attachments.includes("order")) +
    2 * Number(draft.attachments.includes("report")) + 4 * Number(Boolean(draft.fields.facility.value));
  const outcome = DEMO.cases[draft.caseId].checks[draft.office][mask];
  draft.findings = outcome.findings.map((index) => DEMO.messages[index]);
  draft.blocking = draft.findings.some((finding) => finding.blocking);
  draft.follow_up = DEMO.messages[outcome.follow_up] ?? null;
  draft.can_approve = draft.status === "pending_review" && !draft.blocking;
  draft.can_export = draft.status === "approved" && draft.approved_version === draft.version && !draft.blocking;
}

function record(draft, action) {
  const at = new Date().toISOString();
  draft.audit.push({ office: draft.office, action, reviewer, version: draft.version, at });
  return at;
}

function newCase(caseId, office) {
  const sample = DEMO.cases[caseId];
  const draft = {
    caseId, office, draft_id: `demo-${office}-${caseId}`, version: 1, status: "pending_review",
    is_current: true, fields: structuredClone(sample.fields), attachments: [...sample.attachments],
    source: sample.source, order: sample.order, report_statement: sample.report_statement,
    policy: DEMO.policies[office], form_locations: DEMO.locations, audit: [], approved_version: null,
  };
  record(draft, "created");
  check(draft);
  return draft;
}

function selectCase(caseId, office) {
  const key = office + "/" + caseId;
  if (!sessions.has(key)) sessions.set(key, newCase(caseId, office));
  state.draft = sessions.get(key);
  state.lastExport = null;
  $("case-select").value = caseId;
  $("office-select").value = office;
  renderCase();
  $("status").textContent = `Case ${caseId}, ${state.draft.policy.title}. ${state.draft.blocking ? "Review required." : "Checklist complete."}`;
}

function confirmChange(reset, action) {
  $("confirm-title").textContent = reset ? "Reset the demo?" : "Discard unsaved edits?";
  $("confirm-copy").textContent = reset ? "This clears all edits, approvals and history for both cases in this tab." :
    "Save your edits first to keep them when switching cases or offices.";
  $("confirm-action").textContent = reset ? "Reset demo" : "Discard edits";
  $("confirm-action").onclick = () => {
    $("confirm").close();
    action();
  };
  $("confirm").showModal();
}

function switchCase() {
  const caseId = $("case-select").value;
  const office = $("office-select").value;
  if (!ui.pendingEdits().dirty) return selectCase(caseId, office);
  $("case-select").value = state.draft.caseId;
  $("office-select").value = state.draft.office;
  confirmChange(false, () => selectCase(caseId, office));
}

function save(edits) {
  const draft = state.draft;
  if (!edits.dirty) return;
  if (Object.hasOwn(edits.fields, "facility")) {
    const value = edits.fields.facility;
    if (value !== null && !DEMO.facilities.includes(value)) return;
    draft.fields.facility = {
      value, origin: "human_edit", status: value ? "human" : "unknown", evidence: null, alternatives: [],
    };
  }
  draft.attachments = edits.inventory;
  draft.version += 1;
  draft.status = "pending_review";
  draft.approved_version = null;
  draft.reviewed_at = null;
  state.lastExport = null;
  record(draft, "edited");
  check(draft);
  renderCase();
  $("status").textContent = `Version ${draft.version} saved. ${draft.blocking ? "Items still missing." : "Ready for review."}`;
}

function decide(action) {
  const draft = state.draft;
  if (draft.status !== "pending_review" || ui.pendingEdits().dirty) return;
  if (action === "approve" && !draft.can_approve) return;
  draft.status = action === "approve" ? "approved" : "rejected";
  draft.approved_version = action === "approve" ? draft.version : null;
  draft.reviewed_at = record(draft, draft.status);
  check(draft);
  renderCase();
  $("status").textContent = `Version ${draft.version} ${draft.status}.`;
  if (draft.can_export) $("download").focus({ preventScroll: true });
}

function download() {
  const draft = state.draft;
  if (!draft.can_export || ui.pendingEdits().dirty || draft.approved_version !== draft.version) return;
  const values = (keys) => Object.fromEntries(keys.filter((k) => draft.fields[k].value !== null)
    .map((k) => [k, draft.fields[k].value]));
  const document = {
    export_format: "prior-auth-desk.mri-request.v1", synthetic: true, simulation: true,
    form_reference: DEMO.reference,
    fields: values(Object.keys(DEMO.locations)), form_locations: DEMO.locations,
    local_metadata: { ...values(["order_id", "patient_id"]), attachments: draft.attachments },
    review: {
      office: draft.office, draft_id: draft.draft_id, version: draft.version, status: draft.status,
      reviewed_by_self_reported: reviewer, reviewed_at: draft.reviewed_at,
      policy_id: draft.policy.policy_id, exported_at: new Date().toISOString(),
    },
    disclaimer: "Browser simulation with synthetic data. Approval applies only to this draft. Nothing has been submitted.",
  };
  saveJSON(document);
  record(draft, "exported");
  state.lastExport = document;
  ui.render();
  $("status").textContent = "Synthetic JSON prepared for download.";
}

$("help").onclick = () => $("guide").showModal();
$("reset").onclick = () => confirmChange(true, () => {
  sessions.clear();
  ui.clear();
  selectCase("001", "office-a");
  $("status").textContent = "Demo reset to the original case.";
});
$("case-select").addEventListener("change", switchCase);
$("office-select").addEventListener("change", switchCase);
selectCase("001", "office-a");
