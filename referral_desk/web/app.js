"use strict";

// The office token lives only in this client's memory. The server resolves
// the office and verifies every edit, approval and export. There is no fallback
// from an API error to the separate, synthetic demo.
const state = {
  token: null, reviewer: "", office: null, draft: null, lastExport: null,
  busy: false, epoch: 0, controller: new AbortController(),
};
const ui = createReview({ state, save: saveEdits, decide: review, download });

async function api(method, path, body) {
  const epoch = state.epoch;
  const headers = { Accept: "application/json", "X-Office-Token": state.token };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    signal: state.controller.signal, cache: "no-store",
  });
  const data = await response.json().catch(() => null);
  if (epoch !== state.epoch) throw new DOMException("Office changed.", "AbortError");
  if (!response.ok || !data) {
    const detail = data?.error;
    const error = new Error(detail?.message || `No usable response from the server (HTTP ${response.status}).`);
    error.code = detail?.code;
    throw error;
  }
  return data;
}

function refresh() {
  for (const control of document.querySelectorAll("#session-form input, #sign-in, #intake-panel input, #intake-panel button, #source-input")) {
    control.disabled = state.busy;
  }
  // Switching office is available even during a long-running extraction.
  ui.refresh();
}

async function run(label, task) {
  if (state.busy) return;
  const epoch = state.epoch;
  state.busy = true;
  $("alert").hidden = true;
  $("status").textContent = label;
  $("status").classList.add("busy");
  refresh();
  try {
    await task();
  } catch (error) {
    if (epoch === state.epoch && error.name !== "AbortError") {
      $("alert").textContent = error.code ? `${error.message} (${error.code})` : error.message;
      $("alert").hidden = false;
    }
  } finally {
    if (epoch === state.epoch) {
      state.busy = false;
      $("status").textContent = "";
      $("status").classList.remove("busy");
      refresh();
    }
  }
}

function renderSession() {
  const signedIn = state.office !== null;
  $("office-badge").textContent = signedIn ? state.office.name : "";
  $("session-panel").hidden = signedIn;
  $("session-nav").hidden = !signedIn;
  $("intake-panel").hidden = !signedIn;
  $("intake-form").hidden = Boolean(state.draft);
  $("new-order").hidden = !state.draft;
  $("review-title").hidden = !state.draft;
}

function clearSession() {
  state.epoch += 1;
  state.controller.abort();
  state.controller = new AbortController();
  state.token = state.office = state.draft = state.lastExport = null;
  state.reviewer = "";
  state.busy = false;
  $("session-form").reset();
  $("token-input").value = $("reviewer-input").value = "";
  $("intake-form").reset();
  $("source-input").value = "";
  $("sample-buttons").replaceChildren();
  $("status").textContent = $("alert").textContent = "";
  $("alert").hidden = true;
  $("status").classList.remove("busy");
  ui.clear();
  renderSession();
  refresh();
}

async function signIn(event) {
  event.preventDefault();
  const token = $("token-input").value;
  const reviewer = $("reviewer-input").value.trim();
  if (!reviewer) {
    $("reviewer-input").focus();
    $("alert").textContent = "Enter a reviewer label.";
    $("alert").hidden = false;
    return;
  }
  await run("Checking the office token…", async () => {
    const epoch = state.epoch;
    state.token = token;
    $("token-input").value = "";
    $("reviewer-input").value = "";
    try {
      const office = await api("GET", "/api/session");
      const samples = await api("GET", "/api/samples");
      renderSamples(samples);
      state.office = office;
      state.reviewer = reviewer;
      renderSession();
    } catch (error) {
      if (epoch === state.epoch) state.token = null;
      throw error;
    }
  });
  if (state.office) $("source-input").focus();
}

function startIntake() {
  if (state.draft && ui.pendingEdits().dirty && !window.confirm("Discard unsaved changes to this draft?")) return false;
  state.draft = state.lastExport = null;
  ui.clear();
  $("intake-form").reset();
  $("alert").hidden = true;
  renderSession();
  $("source-input").focus();
  return true;
}

function renderSamples(samples) {
  const buttons = [];
  for (const sample of samples) {
    for (const kind of ["note", "json"]) {
      const button = el("button", { type: "button", text: `Sample ${sample.id} · ${kind === "note" ? "note" : "JSON"}` });
      button.title = sample.title;
      button.addEventListener("click", () => {
        if (!startIntake()) return;
        $("source-input").value = sample[kind];
        document.querySelector(`input[name="input-kind"][value="${kind}"]`).checked = true;
        $("intake-order").checked = sample.attachments.includes("order");
        $("intake-report").checked = sample.attachments.includes("report");
      });
      buttons.push(button);
    }
  }
  $("sample-buttons").replaceChildren(...buttons);
}

async function prepareDraft(event) {
  event.preventDefault();
  const body = {
    input_kind: document.querySelector('input[name="input-kind"]:checked').value,
    text: $("source-input").value,
    attachments: ["order", "report"].filter((key) => $("intake-" + key).checked),
    reviewer: state.reviewer,
  };
  await run("Preparing the draft…", async () => {
    state.draft = await api("POST", "/api/drafts", body);
    state.lastExport = null;
    $("intake-form").reset();
    renderSession();
    ui.render();
    window.scrollTo(0, 0);
    $("review-title").focus({ preventScroll: true });
  });
}

async function saveEdits(edits) {
  const draft = state.draft;
  const body = { base_version: draft.version, fields: edits.fields, reviewer: state.reviewer };
  if (edits.inventoryChanged) body.attachments = edits.inventory;
  await run("Saving a new version and rechecking…", async () => {
    state.draft = await api("PUT", `/api/drafts/${encodeURIComponent(draft.draft_id)}`, body);
    state.lastExport = null;
    ui.render();
  });
}

async function review(action) {
  const draft = state.draft;
  await run(action === "approve" ? "Recording the approval…" : "Recording the rejection…", async () => {
    state.draft = await api("POST", `/api/drafts/${encodeURIComponent(draft.draft_id)}/review`, {
      version: draft.version, action, reviewer: state.reviewer,
    });
    ui.render();
  });
}

async function download() {
  const draft = state.draft;
  await run("Preparing the approved file…", async () => {
    const result = await api("POST", `/api/drafts/${encodeURIComponent(draft.draft_id)}/export`, {
      version: draft.version, reviewer: state.reviewer,
    });
    state.lastExport = result.export;
    state.draft = result.draft;
    saveJSON(result.export);
    ui.render();
    $("export-details").open = true;
  });
}

$("session-form").addEventListener("submit", signIn);
$("sign-out").addEventListener("click", () => { clearSession(); $("token-input").focus(); });
$("intake-form").addEventListener("submit", prepareDraft);
$("new-order").addEventListener("click", startIntake);
$("open-demo").append(icon("arrow"));
window.addEventListener("pagehide", clearSession);
window.addEventListener("pageshow", (event) => { if (event.persisted) clearSession(); });
renderSession();
fetch("/api/mode", { cache: "no-store" })
  .then((response) => response.json())
  .then((mode) => {
    $("mode-badge").textContent = mode.label;
    $("mode-badge").classList.toggle("badge-live", mode.live === true);
  })
  .catch(() => { $("mode-badge").textContent = "Mode unknown · server unreachable"; });
