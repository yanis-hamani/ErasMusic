const presets = {
  quick: { events: 10000, eventsPerSecond: 1000, virtualUsers: 100, clickProbability: 0.25, conversionProbability: 0.10, duplicateProbability: 0, malformedProbability: 0, seed: 42 },
  normal: { events: 150000, eventsPerSecond: 5000, virtualUsers: 500, clickProbability: 0.30, conversionProbability: 0.15, duplicateProbability: 0, malformedProbability: 0, seed: 42 },
  stress: { events: 600000, eventsPerSecond: 15000, virtualUsers: 1000, clickProbability: 0.30, conversionProbability: 0.15, duplicateProbability: 0, malformedProbability: 0, seed: 42 },
};

const activeStatuses = new Set(["pending", "running", "stopping"]);
const form = document.querySelector("#load-form");
const startButton = document.querySelector("#start-button");
const stopButton = document.querySelector("#stop-button");
const runPanel = document.querySelector("#run-panel");
const runContent = document.querySelector("#run-content");
const emptyState = document.querySelector("#empty-state");
const historyBody = document.querySelector("#history-body");
let displayedRunId = null;

function grafanaUrl(run = null) {
  const base = `${window.location.protocol}//${window.location.hostname}:3000/d/erasmusic-analytics/erasmusic-analytics`;
  if (!run) return base;

  const startedAt = Date.parse(run.startedAt || run.createdAt);
  const finishedAt = Date.parse(run.finishedAt);
  const params = new URLSearchParams({
    "var-load_test_id": run.id,
    from: Number.isNaN(startedAt) ? "now-15m" : String(Math.max(0, startedAt - 60_000)),
    to: Number.isNaN(finishedAt) ? "now" : String(finishedAt + 60_000),
  });
  return `${base}?${params.toString()}`;
}

document.querySelectorAll("[data-grafana-general]").forEach((link) => { link.href = grafanaUrl(); });

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try { message = (await response.json()).detail || message; } catch (_) { /* no body */ }
    throw new Error(message);
  }
  return response.json();
}

function showToast(message) {
  const toast = document.querySelector("#toast");
  toast.textContent = message;
  toast.classList.add("visible");
  window.setTimeout(() => toast.classList.remove("visible"), 3200);
}

function formatNumber(value) { return new Intl.NumberFormat().format(Math.round(value || 0)); }
function formatDuration(seconds) {
  if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)}s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${Math.round(seconds % 60)}s`;
}
function shortId(id) { return `${id.slice(0, 8)}…`; }
function titleCase(value) { return value.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase()); }

function formPayload() {
  const data = new FormData(form);
  return {
    events: Number(data.get("events")),
    eventsPerSecond: Number(data.get("eventsPerSecond")),
    virtualUsers: Number(data.get("virtualUsers")),
    clickProbability: Number(data.get("clickProbability")),
    conversionProbability: Number(data.get("conversionProbability")),
    duplicateProbability: Number(data.get("duplicateProbability")),
    malformedProbability: Number(data.get("malformedProbability")),
    seed: Number(data.get("seed")),
  };
}

function applyPreset(name) {
  Object.entries(presets[name]).forEach(([key, value]) => { document.querySelector(`#${key}`).value = value; });
  document.querySelectorAll(".preset").forEach((button) => button.classList.toggle("active", button.dataset.preset === name));
}

document.querySelectorAll(".preset").forEach((button) => button.addEventListener("click", () => applyPreset(button.dataset.preset)));

form.addEventListener("input", () => document.querySelectorAll(".preset").forEach((button) => button.classList.remove("active")));
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  startButton.disabled = true;
  try {
    const run = await api("/api/load-tests", { method: "POST", body: JSON.stringify(formPayload()) });
    displayedRunId = run.id;
    renderRun(run);
    showToast(`Load test ${shortId(run.id)} accepted`);
    await refresh();
  } catch (error) {
    showToast(error.message);
  } finally {
    startButton.disabled = false;
  }
});

stopButton.addEventListener("click", async () => {
  if (!displayedRunId) return;
  stopButton.disabled = true;
  try {
    const run = await api(`/api/load-tests/${displayedRunId}/stop`, { method: "POST" });
    renderRun(run);
    showToast("Stop requested — draining queued messages");
  } catch (error) {
    showToast(error.message);
  } finally {
    stopButton.disabled = false;
  }
});

function renderRun(run) {
  displayedRunId = run.id;
  runPanel.classList.remove("empty");
  emptyState.hidden = true;
  runContent.hidden = false;
  const isActive = activeStatuses.has(run.status);
  const percent = Math.min(100, run.requestedEvents ? (run.producedEvents / run.requestedEvents) * 100 : 0);
  document.querySelector("#run-label").textContent = isActive ? "Current experiment" : "Latest experiment";
  document.querySelector("#run-title").textContent = `Load test ${shortId(run.id)}`;
  const status = document.querySelector("#run-status");
  status.textContent = run.status;
  status.className = `status ${run.status}`;
  document.querySelector("#progress-copy").textContent = `${formatNumber(run.producedEvents)} / ${formatNumber(run.requestedEvents)} acknowledged`;
  document.querySelector("#progress-percent").textContent = `${percent.toFixed(1)}%`;
  document.querySelector("#progress-bar").style.width = `${percent}%`;
  document.querySelector("#produced-metric").textContent = formatNumber(run.producedEvents);
  document.querySelector("#stored-metric").textContent = formatNumber(run.storedEvents);
  document.querySelector("#rate-metric").textContent = `${formatNumber(run.actualEventsPerSecond)}/s`;
  document.querySelector("#elapsed-metric").textContent = formatDuration(run.elapsedSeconds);
  document.querySelector("#event-counts").innerHTML = Object.entries(run.eventCounts || {}).length
    ? Object.entries(run.eventCounts).sort().map(([name, count]) => `<span class="count-chip">${titleCase(name)} <strong>${formatNumber(count)}</strong></span>`).join("")
    : '<span class="count-chip">Waiting for acknowledgements…</span>';
  const error = document.querySelector("#run-error");
  error.hidden = !run.error;
  error.textContent = run.error || "";
  stopButton.hidden = !isActive;
  stopButton.disabled = run.status === "stopping";
  document.querySelector("#grafana-run-link").href = grafanaUrl(run);
  startButton.disabled = isActive;
}

function renderHistory(runs) {
  if (!runs.length) {
    historyBody.innerHTML = '<tr><td colspan="8" class="loading">No experiments yet.</td></tr>';
    return;
  }
  historyBody.innerHTML = runs.map((run) => {
    const faults = `${Math.round(run.duplicateProbability * 100)}% dup · ${Math.round(run.malformedProbability * 100)}% bad`;
    return `<tr>
      <td><span class="table-status">${run.status}</span></td>
      <td><strong>${shortId(run.id)}</strong><br><small>${new Date(run.createdAt).toLocaleString()}</small></td>
      <td>${formatNumber(run.producedEvents)} / ${formatNumber(run.requestedEvents)}</td>
      <td>${formatNumber(run.storedEvents)}</td>
      <td>${formatNumber(run.eventsPerSecond)}/s</td>
      <td>${formatDuration(run.elapsedSeconds)}</td>
      <td>${faults}</td>
      <td><a class="table-link" href="${grafanaUrl(run)}" target="_blank" rel="noreferrer">Grafana ↗</a></td>
    </tr>`;
  }).join("");
}

async function refresh() {
  try {
    const { runs } = await api("/api/load-tests?limit=20");
    renderHistory(runs);
    const active = runs.find((run) => activeStatuses.has(run.status));
    if (active) renderRun(active);
    else if (displayedRunId) {
      const selected = runs.find((run) => run.id === displayedRunId);
      if (selected) renderRun(selected);
    } else if (runs.length) renderRun(runs[0]);
    else startButton.disabled = false;
  } catch (error) {
    showToast(`Unable to refresh: ${error.message}`);
  }
}

document.querySelector("#refresh-button").addEventListener("click", refresh);
refresh();
window.setInterval(refresh, 1000);
