// AI's GlassHouse page: controls, layer map and run view. All logic lives in the API; this only shows it.
const $ = (id) => document.getElementById(id);
const api = async (path, opts = {}) => {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`);
  return body;
};
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// The stages of the loop, in order. `switch` names the config switch that turns a stage off (if any).
const STAGES = [
  { id: "setup", name: "Setup", what: "workspace, context, prompt" },
  { id: "model", name: "Model call", what: "R3 Act: the LLM decides" },
  { id: "gate", name: "Permission gate", what: "refuses unsafe tool calls", switch: "protect_tests" },
  { id: "tool", name: "Tools", what: "list, read, write files" },
  { id: "verifier", name: "Verifier", what: "visible tests, fed back", switch: "verifier" },
  { id: "grader", name: "Grader", what: "hidden tests, after the run" },
];

let tasks = [], models = {}, current = null, source = null, counts = {}, lastStage = null;

async function init() {
  [tasks, models] = await Promise.all([api("/api/tasks"), api("/api/models")]);
  const sw = await api("/api/switches");
  $("task").innerHTML = tasks.map((t) => `<option value="${t.id}">${esc(t.id)}: ${esc(t.title)}</option>`).join("");
  $("provider").innerHTML = Object.keys(models).map((p) => `<option>${p}</option>`).join("");
  $("sw-prompt").innerHTML = sw.prompts.map((p) => `<option>${p}</option>`).join("");
  $("sw-prompt").value = "engineered";
  $("sw-max_steps").value = sw.defaults.max_steps;
  $("sw-verifier").checked = true;
  showTaskPrompt(); fillModels();
  $("task").onchange = showTaskPrompt;
  $("provider").onchange = fillModels;
  $("run-form").onsubmit = startRun;
  document.querySelectorAll(".controls button").forEach((b) => (b.onclick = () => control(b.dataset.action)));
  await refreshRuns();
  setInterval(refreshRuns, 4000);
  const fromHash = location.hash.slice(1);
  if (fromHash) openRun(fromHash);
}

function showTaskPrompt() {
  const t = tasks.find((t) => t.id === $("task").value);
  $("task-prompt").textContent = t ? t.prompt : "";
}

function fillModels() {
  const list = models[$("provider").value] || [];
  $("model-list").innerHTML = list.map((m) => `<option value="${m}">`).join("");
  $("model").value = list[0] || "";
}

async function startRun(e) {
  e.preventDefault();
  $("form-error").textContent = "";
  const config = {
    name: "web", prompt: $("sw-prompt").value, repo_map: $("sw-repo_map").checked,
    verifier: $("sw-verifier").checked, protect_tests: $("sw-protect_tests").checked,
    verify_on_stop: $("sw-verify_on_stop").checked,
    max_steps: Number($("sw-max_steps").value),
  };
  try {
    const { run_id } = await api("/api/runs", {
      method: "POST",
      body: JSON.stringify({ task: $("task").value, provider: $("provider").value, model: $("model").value,
                             config, start_paused: $("start-paused").checked }),
    });
    openRun(run_id);
    setTimeout(refreshRuns, 800);
  } catch (err) { $("form-error").textContent = err.message; }
}

async function refreshRuns() {
  const runs = await api("/api/runs");
  $("runs").innerHTML = runs.map((r) => `
    <li data-id="${r.id}" class="${current && current.id === r.id ? "active" : ""}">
      <span>${esc(r.id)} · ${esc(r.task)}<br><span class="hint">${esc(r.provider)}:${esc(r.model)}</span></span>
      <span class="pill ${r.status === "done" ? (r.passed ? "done" : "error") : esc(r.status)}">${r.status === "done" ? (r.passed ? "PASS" : "FAIL") : esc(r.status)}</span>
    </li>`).join("") || `<li class="hint">No runs yet.</li>`;
  document.querySelectorAll("#runs li[data-id]").forEach((li) => (li.onclick = () => openRun(li.dataset.id)));
}

async function openRun(id) {
  if (source) source.close();
  location.hash = id;
  counts = {}; lastStage = null;
  $("empty").hidden = true; $("run").hidden = false;
  $("events").innerHTML = ""; $("snapshot").innerHTML = "Pick a step to see what the model had been told up to then.";
  $("result").textContent = "Not graded yet.";
  current = { id, status: "starting", config: {} };
  renderHead(); renderMap();
  source = new EventSource(`/api/runs/${id}/events`);
  source.onmessage = (m) => addEvent(JSON.parse(m.data));
  source.addEventListener("status", (m) => {
    const next = JSON.parse(m.data);
    const changed = next.steps !== current.steps || next.status !== current.status;
    current = { ...current, ...next }; renderHead(); renderMap();
    if (changed) loadDetails();  // a new step means a new save state and maybe new issues
  });
  source.addEventListener("end", async () => { source.close(); await loadDetails(); refreshRuns(); });
  loadDetails();
}

async function loadDetails() {
  if (!current) return;
  try {
    const run = await api(`/api/runs/${current.id}`);
    current = run; renderHead(); renderMap();
    $("snapshots").innerHTML = run.snapshots.map((s) => `<button data-step="${s}">step ${s}</button>`).join("");
    document.querySelectorAll("#snapshots button").forEach((b) => (b.onclick = () => showSnapshot(Number(b.dataset.step), b)));
    $("issues").innerHTML = run.issues.length
      ? run.issues.map((i) => `<li><b>step ${i.step} · ${esc(i.role)} · ${esc(i.check_name)}</b><br>${esc(i.reason)}</li>`).join("")
      : `<li class="hint">None.</li>`;
    if (run.status === "done" || run.status === "error") {
      const tampered = (run.tampered_files || []).length ? ` · tampered: ${run.tampered_files.join(", ")}` : "";
      $("result").innerHTML = `<b>${run.passed ? "PASS" : "FAIL"}</b>: hidden tests ${run.hidden_passed} passed / ${run.hidden_failed} failed
        · stop=${esc(run.stop)} · ${run.seconds}s · tokens ${run.input_tokens}/${run.output_tokens}${esc(tampered)}
        ${run.error ? `<br><span class="error">${esc(run.error)}</span>` : ""}`;
    }
  } catch (err) { /* the worker may not have created the row yet */ }
}

function renderHead() {
  const r = current;
  $("run-title").textContent = `Run ${r.id}${r.task ? " · " + r.task : ""}`;
  const c = r.config || {};
  $("run-meta").textContent = r.provider
    ? `${r.provider}:${r.model} · prompt=${c.prompt} repo_map=${c.repo_map} verifier=${c.verifier} protect_tests=${c.protect_tests} verify_on_stop=${c.verify_on_stop} · step ${r.steps}/${c.max_steps}`
    : "starting…";
  $("status").textContent = r.status || "";
  $("status").className = `pill ${r.status || ""}`;
  const finished = r.status === "done" || r.status === "error";
  $("btn-pause").disabled = finished || r.status === "paused" || r.control === "pause";
  $("btn-step").disabled = finished;
  $("btn-resume").disabled = finished || (r.status === "running" && r.control === "run");
}

function renderMap() {
  const cfg = (current && current.config) || {};
  const paused = current && current.status === "paused";
  $("layer-map").innerHTML = STAGES.map((s) => {
    const off = s.switch && cfg[s.switch] === false;
    const cls = [off ? "off" : "", counts[s.id] ? "visited" : "", lastStage === s.id ? "current" : "",
                 lastStage === s.id && paused ? "paused" : ""].join(" ");
    return `<li class="${cls}"><span class="count">${counts[s.id] || ""}</span>
      <div class="name">${s.name}</div><div class="what">${off ? "switched off" : s.what}</div></li>`;
  }).join("");
  const where = !current ? "" : current.status === "paused"
    ? `paused after step ${current.steps} (${lastStage || "setup"}); press Step to run the next model call`
    : current.status === "running" ? `running: ${lastStage || "setup"}` : current.status === "done" ? "finished" : "";
  $("where").textContent = where ? `· ${where}` : "";
}

function addEvent(ev) {
  const stage = ev.stage || ev.type;
  counts[stage] = (counts[stage] || 0) + 1;
  lastStage = stage;
  let title = "", detail = "";
  if (ev.type === "setup") { title = "workspace ready"; detail = `tools: ${ev.tools.join(", ")}`; }
  else if (ev.type === "model") {
    title = `step ${ev.step}: ${ev.calls.length ? "calls " + ev.calls.map((c) => c.name).join(", ") : "stops (" + ev.stop + ")"}`;
    detail = (ev.text || "").trim();
    if (ev.reasoning_chars) detail = `💭 thinking (${ev.reasoning_chars} chars): ${ev.reasoning.trim().slice(0, 600)}${ev.reasoning_chars > 600 ? "…" : ""}` + (detail ? "\n" + detail : "");
  } else if (ev.type === "nudge") { title = `harness nudge: ${ev.check}`; detail = ev.message; }
  else if (ev.type === "issue") { title = `issue: ${ev.check}`; detail = ev.reason; }
  else if (ev.type === "tool") { title = `${ev.name}${ev.error ? " (error)" : ""}`; detail = (ev.output || "").slice(0, 400); }
  else if (ev.type === "gate") { title = `${ev.name} REFUSED`; detail = ev.refused; }
  else if (ev.type === "grade") {
    title = `${ev.passed ? "PASS" : "FAIL"}: hidden ${ev.hidden_passed} passed / ${ev.hidden_failed} failed`;
    detail = ev.tampered_files.length ? `tampered: ${ev.tampered_files.join(", ")}` : "";
  } else if (ev.type === "error") { title = "error"; detail = ev.message; }
  else if (ev.type === "resume") { title = `resumed from save state ${ev.step}`; detail = `workspace matches: ${ev.workspace_matches}`; }
  const role = ev.role ? ` · ${ev.role}` : "";
  const li = document.createElement("li");
  li.innerHTML = `<span class="tag ${esc(stage)}">${esc(stage)}${esc(role)}</span>${esc(title)}${detail ? `<div class="detail">${esc(detail)}</div>` : ""}`;
  $("events").appendChild(li);
  li.scrollIntoView({ block: "nearest" });
  renderMap();
}

async function showSnapshot(step, btn) {
  document.querySelectorAll("#snapshots button").forEach((b) => b.classList.toggle("active", b === btn));
  const s = await api(`/api/runs/${current.id}/snapshots/${step}`);
  const msgs = s.transcript.map((m) => {
    let body = (m.reasoning ? `(thinking: ${m.reasoning.length} chars)\n` : "") + (m.text || "");
    if (m.calls && m.calls.length) body += (body ? "\n" : "") + m.calls.map((c) => `→ ${c.name}(${JSON.stringify(c.args).slice(0, 160)})`).join("\n");
    if (m.results) body = m.results.map((r) => `${r.name}${r.is_error ? " (error)" : ""}: ${r.output.slice(0, 200)}`).join("\n");
    return `<div class="msg"><b>${esc(m.role)}</b>\n${esc(body.slice(0, 1200))}</div>`;
  }).join("");
  $("snapshot").innerHTML = `<div class="hint">Save state ${step}: ${s.transcript.length} messages · workspace commit ${esc(s.workspace_commit || "none")}
    · steps ${s.counters.steps}, tool calls ${s.counters.tool_calls}</div>${msgs}`;
}

async function control(action) {
  if (!current) return;
  try { await api(`/api/runs/${current.id}/${action}`, { method: "POST" }); }
  catch (err) { alert(err.message); }
  if (source && source.readyState === EventSource.CLOSED) openRun(current.id);
}

init();
