/* NeoDev 2026 local security UI — offline-first, no external resources. */
"use strict";

const state = {
  cameras: [],
  selected: new Set(),
  layout: 1,
  fullscreenCamera: null,
  vault: {},
  connectivity: {},
  health: {},
  detection: {},
  refreshTimer: null,
  recordingPoll: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function esc(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/* ---------------- Connectivity (internet vs local vs camera) ---------------- */

function renderConnectivity() {
  const c = state.connectivity;
  const dot = $("#conn-dot");
  const label = $("#conn-label");
  const detail = $("#conn-detail");
  if (!c.state) {
    dot.className = "dot";
    label.textContent = "Checking connection…";
    detail.textContent = "";
    return;
  }
  dot.className = "dot " + (c.state === "online" ? "online" : "offline");
  const names = {
    online: "Online",
    local_network_only: "Local network only — no internet",
    disconnected: "Disconnected — local mode",
    offline_mode: "Offline mode",
  };
  label.textContent = names[c.state] || c.state;
  detail.textContent = c.message || "";
}

/* ---------------- Navigation ---------------- */

function showPage(id) {
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === `page-${id}`));
  $$("nav button[data-page]").forEach((b) =>
    b.classList.toggle("active", b.dataset.page === id)
  );
  if (id === "recordings") loadRecordings();
  if (id === "events") loadEvents();
  if (id === "cameras") renderCameraFormsList();
  if (id === "settings") renderSettings();
}

/* ---------------- Status / health ---------------- */

async function refreshStatus() {
  try {
    const status = await api("/api/status");
    state.connectivity = status.connectivity || {};
    state.vault = status.vault || {};
    state.health = status.health || {};
    state.detection = status.detection || {};
    renderConnectivity();
    renderDashboard(status);
    state.cameras = status.cameras || [];
    renderLiveGrid();
    renderVaultBanner();
  } catch (err) {
    $("#dashboard-error").textContent = `Local server unreachable: ${err.message}`;
  }
}

function renderDashboard(status) {
  const h = status.health || {};
  $("#stat-app").textContent = h.application || "—";
  $("#stat-cameras").textContent = `${h.cameras_connected ?? 0} / ${h.cameras_total ?? 0} connected`;
  $("#stat-vault").textContent = h.vault || "—";
  $("#stat-encryption").textContent = h.encryption || "—";
  $("#stat-recording").textContent = h.recording_service || "—";
  $("#stat-storage").textContent = formatBytes(h.storage_free_bytes);
  $("#stat-detection").textContent = h.detection || "—";
  $("#stat-lastrec").textContent = h.last_successful_recording_at || "—";
  $("#stat-lastrec").title = h.last_successful_recording_at || "";
  const det = status.detection || {};
  const detEl = $("#detection-note");
  if (det.active) {
    detEl.className = "banner ok";
    detEl.textContent = "Local detection is active (on-device model, no cloud inference).";
  } else if (det.available) {
    detEl.className = "banner";
    detEl.textContent = `Local detection model loaded but not active. ${det.error || ""}`;
  } else {
    detEl.className = "banner";
    detEl.textContent = `Detection is unavailable: ${det.error || "local pipeline not present."} No detections are being claimed.`;
  }
  const vaultNote = $("#vault-note");
  if (!status.vault?.vault_exists) {
    vaultNote.className = "banner bad";
    vaultNote.textContent =
      "No encrypted vault yet. Create one on the Recordings page before recording — recordings are stored encrypted on this computer only.";
  } else if (!status.vault?.vault_unlocked) {
    vaultNote.className = "banner";
    vaultNote.textContent =
      "Vault is locked. Unlock it locally (Recordings page) to record and to play/download recordings.";
  } else {
    vaultNote.className = "banner ok";
    vaultNote.textContent = "Vault unlocked. Recording, search, playback, and download work fully offline.";
  }
}

function renderVaultBanner() {
  const el = $("#vault-banner");
  if (!el) return;
  if (state.vault.vault_exists && !state.vault.vault_unlocked) {
    el.style.display = "block";
    el.textContent = "Encrypted vault locked — unlock on the Recordings page to record or access recordings.";
  } else {
    el.style.display = "none";
  }
}

function formatBytes(n) {
  if (!n) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = Number(n);
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(i ? 1 : 0)} ${units[i]} free`;
}

function formatWhen(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString();
}

/* ---------------- Live monitoring ---------------- */

function visibleCameras() {
  if (state.fullscreenCamera) {
    return state.cameras.filter((c) => c.camera_id === state.fullscreenCamera);
  }
  const selected = state.cameras.filter((c) => state.selected.has(c.camera_id));
  const cap = state.layout === 0 ? state.cameras.length : state.layout;
  const list = selected.length ? selected : state.cameras;
  return list.slice(0, cap || list.length);
}

function gridClass(count) {
  if (count <= 1) return "cols-1";
  if (count === 2) return "cols-2";
  if (count <= 9) return "cols-3";
  return "cols-4";
}

function statusBadge(cam) {
  const mock = cam.is_mock ? '<span class="badge mock">MOCK / DEMO</span> ' : "";
  return `${mock}<span class="badge ${esc(cam.status)}">${esc(cam.status)}</span>`;
}

function renderLiveGrid() {
  const grid = $("#live-grid");
  const cams = visibleCameras();
  grid.className = `grid ${gridClass(cams.length)}`;
  if (!state.cameras.length) {
    grid.innerHTML = `<div class="tile"><div class="overlay"><strong>No cameras configured</strong><span>Add one on the Cameras page.</span></div></div>`;
    return;
  }
  grid.innerHTML = cams.map((cam) => tileHtml(cam)).join("");
  wireTiles();
}

function tileHtml(cam) {
  const live = ["live", "starting", "reconnecting"].includes(cam.status);
  const img = live && cam.has_frame
    ? `<img class="stream" src="/api/cameras/${encodeURIComponent(cam.camera_id)}/stream?t=${Date.now()}" alt="${esc(cam.name)} live footage">`
    : `<div class="overlay">
         <strong>${esc(cam.status === "disconnected" || cam.status === "error" ? "Camera unavailable" : "Camera not streaming")}</strong>
         <span>${esc(cam.last_error || (cam.is_mock ? "Mock camera — press Start to see demo footage." : "Press Start to open the real camera stream."))}</span>
       </div>`;
  return `<div class="tile" data-camera="${esc(cam.camera_id)}">
    ${img}
    <div class="bar">
      <strong>${esc(cam.name)}</strong>
      ${statusBadge(cam)}
      <span class="badge">${esc(cam.connection_label)}</span>
      <span style="margin-left:auto"></span>
      <button data-action="start">Start</button>
      <button data-action="stop">Stop</button>
      <button data-action="fullscreen">${state.fullscreenCamera === cam.camera_id ? "Exit full screen" : "Full screen"}</button>
    </div>
  </div>`;
}

function wireTiles() {
  $$("#live-grid .tile").forEach((tile) => {
    const id = tile.dataset.camera;
    tile.querySelector('[data-action="start"]')?.addEventListener("click", () => cameraAction(id, "start"));
    tile.querySelector('[data-action="stop"]')?.addEventListener("click", () => cameraAction(id, "stop"));
    tile.querySelector('[data-action="fullscreen"]')?.addEventListener("click", () => toggleFullscreen(id));
    const img = tile.querySelector("img.stream");
    if (img) {
      img.addEventListener("error", () => {
        img.outerHTML = `<div class="overlay"><strong>Stream interrupted</strong><span>The server will report the real camera state on refresh.</span></div>`;
      });
    }
  });
}

async function cameraAction(id, action) {
  try {
    await api(`/api/cameras/${encodeURIComponent(id)}/${action}`, { method: "POST", body: "{}" });
    await refreshStatus();
  } catch (err) {
    alert(`Camera ${action} failed: ${err.message}`);
  }
}

function toggleFullscreen(id) {
  state.fullscreenCamera = state.fullscreenCamera === id ? null : id;
  renderLiveGrid();
}

function renderCameraPicker() {
  const wrap = $("#camera-picker");
  wrap.innerHTML = state.cameras.map((cam) => `
    <label style="flex-direction:row;align-items:center;gap:6px;color:var(--text)">
      <input type="checkbox" data-pick="${esc(cam.camera_id)}" ${state.selected.has(cam.camera_id) ? "checked" : ""}>
      ${esc(cam.name)} <span class="badge">${esc(cam.connection_label)}</span>${cam.is_mock ? ' <span class="badge mock">MOCK</span>' : ""}
    </label>`).join("");
  $$("[data-pick]").forEach((box) => {
    box.addEventListener("change", () => {
      if (box.checked) state.selected.add(box.dataset.pick);
      else state.selected.delete(box.dataset.pick);
      renderLiveGrid();
    });
  });
}

async function startSelected() {
  for (const cam of visibleCameras()) {
    try { await api(`/api/cameras/${encodeURIComponent(cam.camera_id)}/start`, { method: "POST", body: "{}" }); }
    catch (err) { console.warn(err.message); }
  }
  await refreshStatus();
}

async function stopSelected() {
  for (const cam of visibleCameras()) {
    try { await api(`/api/cameras/${encodeURIComponent(cam.camera_id)}/stop`, { method: "POST", body: "{}" }); }
    catch (err) { console.warn(err.message); }
  }
  await refreshStatus();
}

/* ---------------- Vault + recordings ---------------- */

async function createVault() {
  const password = $("#vault-password").value;
  const enableRecovery = $("#vault-recovery").checked;
  try {
    const res = await api("/api/vault/create", {
      method: "POST",
      body: JSON.stringify({ password, enable_recovery: enableRecovery }),
    });
    $("#vault-password").value = "";
    if (res.recovery_key_hex) {
      alert(
        "Vault created. Save this recovery key somewhere safe — it is shown once and never stored by the app:\n\n" +
        res.recovery_key_hex
      );
    } else {
      alert("Encrypted vault created and unlocked on this computer.");
    }
    await refreshStatus();
    await loadRecordings();
  } catch (err) {
    alert(`Create vault failed: ${err.message}`);
  }
}

async function unlockVault() {
  const password = $("#vault-password").value;
  try {
    await api("/api/vault/unlock", {
      method: "POST",
      body: JSON.stringify({ password }),
    });
    $("#vault-password").value = "";
    await refreshStatus();
    await loadRecordings();
  } catch (err) {
    alert(`Unlock failed: ${err.message}`);
  }
}

async function lockVault() {
  try {
    await api("/api/vault/lock", { method: "POST", body: "{}" });
    await refreshStatus();
  } catch (err) {
    alert(err.message);
  }
}

async function loadRecordings() {
  const q = $("#rec-search")?.value || "";
  const cam = $("#rec-camera")?.value || "";
  const tbody = $("#recordings-body");
  const note = $("#recordings-note");
  try {
    const res = await api(
      `/api/recordings/search?q=${encodeURIComponent(q)}&camera_id=${encodeURIComponent(cam)}&page=1&page_size=100`
    );
    const items = res.items || [];
    note.textContent = items.length
      ? `${res.total} recording(s) found locally (source: ${esc(res.source || "index")}). Playback uses the existing encrypted vault; downloads are validated exports.`
      : "No recordings match. Recordings appear here after a successful local recording.";
    tbody.innerHTML = items.map((r) => `
      <tr>
        <td>${formatWhen(r.timestamp || r.created_at)}</td>
        <td>${esc((r.recording_id || "").slice(0, 12))}…</td>
        <td>${esc(r.camera_id || `camera_${r.camera_index ?? ""}`)}</td>
        <td>${r.duration_seconds ? Number(r.duration_seconds).toFixed(1) + "s" : "—"}</td>
        <td>${formatBytes(r.file_size || r.plaintext_size)}</td>
        <td>${(r.tags || []).map((t) => `<span class="badge">${esc(t)}</span>`).join(" ") || "—"}</td>
        <td>
          <button data-play="${esc(r.recording_id)}">Play</button>
          <button data-download="${esc(r.recording_id)}">Download</button>
        </td>
      </tr>`).join("");
    $$("#recordings-body [data-play]").forEach((b) =>
      b.addEventListener("click", () => playRecording(b.dataset.play)));
    $$("#recordings-body [data-download]").forEach((b) =>
      b.addEventListener("click", () => {
        window.location.href = `/api/recordings/${encodeURIComponent(b.dataset.download)}/download`;
      }));
  } catch (err) {
    tbody.innerHTML = "";
    note.textContent = `Recordings unavailable: ${err.message}`;
  }
  await loadSessions();
}

async function loadSessions() {
  const el = $("#sessions-list");
  if (!el) return;
  try {
    const res = await api("/api/recordings/sessions");
    const sessions = res.sessions || [];
    el.innerHTML = sessions.length
      ? sessions.map((s) => `
        <div class="card">
          <div class="label">Recording session</div>
          <div class="value">${esc(s.status)} — ${esc(s.camera_id)}</div>
          <div class="sub">Started ${formatWhen(s.started_at)}${s.finished_at ? ` · finished ${formatWhen(s.finished_at)}` : " · running…"}
          ${s.recording_id ? `<br>Recording id ${esc(s.recording_id.slice(0, 12))}…` : ""}
          ${s.error ? `<br>${esc(s.error)}` : ""}</div>
        </div>`).join("")
      : `<p>No recording sessions yet.</p>`;
  } catch {
    el.innerHTML = "<p>Recording sessions unavailable.</p>";
  }
}

function playRecording(id) {
  const player = $("#player");
  player.src = `/api/recordings/${encodeURIComponent(id)}/play`;
  player.style.display = "block";
  player.scrollIntoView({ behavior: "smooth" });
}

async function startRecording() {
  const cameraId = $("#record-camera").value;
  const duration = Number($("#record-duration").value || 10);
  if (!cameraId) {
    alert("Configure/select a camera first.");
    return;
  }
  try {
    const session = await api(`/api/cameras/${encodeURIComponent(cameraId)}/record`, {
      method: "POST",
      body: JSON.stringify({ duration_seconds: duration }),
    });
    alert(
      session.status === "running"
        ? `Recording started for ${duration}s (session ${session.session_id}). It encrypts into the local vault when finished.`
        : `Recording session: ${session.status}`
    );
    await loadSessions();
  } catch (err) {
    alert(`Recording not started: ${err.message}`);
  }
}

/* ---------------- Events / cameras / settings ---------------- */

async function loadEvents() {
  const el = $("#events-list");
  try {
    const res = await api("/api/detections");
    const det = res.detection || {};
    $("#events-detection-note").textContent = det.active
      ? "Local detection active. Events below come from the on-device model."
      : `Detection unavailable — ${det.error || "no local pipeline."} No events are fabricated.`;
    const events = res.events || [];
    el.innerHTML = events.length
      ? events.map((e) => `
        <div class="card">
          <div class="label">${esc(e.kind)} · ${formatWhen(e.timestamp)}</div>
          <div class="value">${esc(e.camera_id)}</div>
          <div class="sub">${esc(e.detail || "")}${e.recording_id ? `<br>Recording ${esc(e.recording_id.slice(0, 12))}…` : ""}</div>
        </div>`).join("")
      : `<p>No detection events yet. ${det.active ? "" : "Detection must be active (local model) before events appear."}</p>`;
    const errs = res.errors || [];
    $("#events-errors").innerHTML = errs.length
      ? `<div class="banner bad">${errs.map(esc).join("<br>")}</div>` : "";
  } catch (err) {
    el.innerHTML = `<p>Events unavailable: ${esc(err.message)}</p>`;
  }
}

function renderCameraFormsList() {
  const el = $("#cameras-list");
  el.innerHTML = state.cameras.length
    ? state.cameras.map((cam) => `
      <div class="card">
        <div class="label">${esc(cam.connection_label)}${cam.is_mock ? " · MOCK / DEMO" : ""}</div>
        <div class="value">${esc(cam.name)}</div>
        <div class="sub">${esc(cam.camera_id)} · ${esc(cam.status)} · ${cam.width}×${cam.height} @ ${cam.fps}fps${cam.group ? ` · group: ${esc(cam.group)}` : ""}${cam.last_error ? `<br>${esc(cam.last_error)}` : ""}</div>
        <div style="display:flex;gap:8px;margin-top:10px;flex-wrap:wrap">
          <button data-edit="${esc(cam.camera_id)}">Edit</button>
          <button data-del="${esc(cam.camera_id)}" class="danger">Delete</button>
          <button data-record="${esc(cam.camera_id)}">Record ${""}10s</button>
        </div>
      </div>`).join("")
    : "<p>No cameras. Add one below.</p>";
  $$("#cameras-list [data-edit]").forEach((b) =>
    b.addEventListener("click", () => fillCameraForm(b.dataset.edit)));
  $$("#cameras-list [data-del]").forEach((b) =>
    b.addEventListener("click", () => deleteCamera(b.dataset.del)));
  $$("#cameras-list [data-record]").forEach((b) =>
    b.addEventListener("click", () => quickRecord(b.dataset.record)));
  fillCameraSelects();
}

function fillCameraSelects() {
  const opts = state.cameras.map((c) =>
    `<option value="${esc(c.camera_id)}">${esc(c.name)} (${esc(c.connection_label)})</option>`).join("");
  $("#record-camera").innerHTML = opts;
  $("#rec-camera").innerHTML = `<option value="">All cameras</option>` + opts;
}

function fillCameraForm(id) {
  const cam = state.cameras.find((c) => c.camera_id === id);
  if (!cam) return;
  $("#cam-id").value = cam.camera_id;
  $("#cam-name").value = cam.name;
  $("#cam-kind").value = cam.kind;
  $("#cam-index").value = cam.device_index;
  $("#cam-url").value = cam.source_url || "";
  $("#cam-bridge-host").value = cam.bridge_host || "";
  $("#cam-bridge-port").value = cam.bridge_port || "";
  $("#cam-width").value = cam.width;
  $("#cam-height").value = cam.height;
  $("#cam-fps").value = cam.fps;
  $("#cam-group").value = cam.group || "";
  $("#cam-enabled").checked = cam.enabled !== false;
}

async function saveCamera(event) {
  event.preventDefault();
  const payload = {
    camera_id: $("#cam-id").value.trim(),
    name: $("#cam-name").value.trim(),
    kind: $("#cam-kind").value,
    device_index: Number($("#cam-index").value || 0),
    source_url: $("#cam-url").value.trim(),
    bridge_host: $("#cam-bridge-host").value.trim(),
    bridge_port: Number($("#cam-bridge-port").value || 0),
    width: Number($("#cam-width").value || 1280),
    height: Number($("#cam-height").value || 720),
    fps: Number($("#cam-fps").value || 30),
    group: $("#cam-group").value.trim(),
    enabled: $("#cam-enabled").checked,
  };
  if (!payload.camera_id) {
    alert("Camera ID is required.");
    return;
  }
  try {
    await api("/api/cameras", { method: "POST", body: JSON.stringify(payload) });
    await refreshStatus();
    renderCameraFormsList();
    renderCameraPicker();
    alert("Camera saved locally. Press Start on Live to open its real stream.");
  } catch (err) {
    alert(`Save failed: ${err.message}`);
  }
}

async function deleteCamera(id) {
  if (!confirm(`Delete camera ${id}? Its recordings stay in the vault.`)) return;
  try {
    await api(`/api/cameras/${encodeURIComponent(id)}`, { method: "DELETE" });
    state.selected.delete(id);
    await refreshStatus();
    renderCameraFormsList();
    renderCameraPicker();
  } catch (err) {
    alert(err.message);
  }
}

async function quickRecord(id) {
  $("#record-camera").value = id;
  await startRecording();
}

function renderSettings() {
  const h = state.health || {};
  $("#settings-health").innerHTML = `
    <p>Application: ${esc(h.application || "—")}</p>
    <p>Vault: ${esc(h.vault || "—")} · Encryption: ${esc(h.encryption || "—")}</p>
    <p>Storage: ${esc(h.storage || "—")} (${formatBytes(h.storage_free_bytes)} free)</p>
    <p>Recording service: ${esc(h.recording_service || "—")}</p>
    <p>Last successful recording: ${formatWhen(h.last_successful_recording_at)}</p>
    <p>Detection: ${esc(h.detection || "—")}</p>
    ${(h.details || []).map((d) => `<p class="muted">${esc(d)}</p>`).join("")}
    <p class="muted">Power note: recording stops during a total power outage without backup power (UPS). After power returns, restart the app; the vault and index recover automatically, and interrupted staged recordings are discarded rather than shown as valid.</p>`;
}

/* ---------------- Wiring ---------------- */

function init() {
  $$("nav button[data-page]").forEach((b) =>
    b.addEventListener("click", () => showPage(b.dataset.page)));

  $("#layout-select").addEventListener("change", (e) => {
    state.layout = Number(e.target.value);
    renderLiveGrid();
  });
  $("#btn-start-selected").addEventListener("click", startSelected);
  $("#btn-stop-selected").addEventListener("click", stopSelected);
  $("#btn-refresh").addEventListener("click", refreshStatus);

  $("#btn-create-vault").addEventListener("click", createVault);
  $("#btn-unlock-vault").addEventListener("click", unlockVault);
  $("#btn-lock-vault").addEventListener("click", lockVault);

  $("#btn-search-recordings").addEventListener("click", loadRecordings);
  $("#rec-search").addEventListener("keydown", (e) => { if (e.key === "Enter") loadRecordings(); });
  $("#btn-record").addEventListener("click", startRecording);
  $("#btn-refresh-sessions").addEventListener("click", loadSessions);

  $("#camera-form").addEventListener("submit", saveCamera);
  $("#btn-new-camera").addEventListener("click", () => $("#camera-form").reset());

  refreshStatus().then(() => {
    renderCameraPicker();
    renderCameraFormsList();
    state.refreshTimer = setInterval(refreshStatus, 5000);
  });
}

document.addEventListener("DOMContentLoaded", init);
