"use strict";

const el = id => document.getElementById(id);
const readKey = new URL(location.href).searchParams.get("key");
const dirNames = {L: "Left", C: "Center", R: "Right"};
const nice = value => typeof value === "string" ? value.replaceAll("_", " ") : "—";
const measure = (value, unit = "") => Number.isFinite(value) ? value.toLocaleString() + unit : "—";
const field = (id, value) => { el(id).textContent = value; };

async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  if (readKey) headers.set("X-Read-Key", readKey);
  const key = el("control-key");
  if (key && path.startsWith("/control/")) headers.set("X-Control-Key", key.value);
  const response = await fetch(path, {...options, headers, cache: "no-store"});
  if (response.status === 413) throw new Error("Recording is too large. Record a shorter command.");
  const data = await response.json();
  if (!response.ok || !data.ok) throw new Error(data.error || "Could not get a reply.");
  return data;
}

function dataView(data) {
  const s = data.summary;
  field("duration", measure(s.walk_duration_sec, " s"));
  field("closest", measure(s.closest_obstacle_mm, " mm"));
  field("warnings", measure(s.total_warning_events));
  field("drops", measure(s.dropoff_flags));
  field("steps", measure(s.estimated_steps));
  field("cadence", measure(s.cadence_steps_per_min, " steps/min"));
  field("gait-message", data.events.length && s.estimated_steps == null ? "More continuous motion samples are needed to estimate gait." : "");
  const session = data.session;
  field("session", session ? session.device + " · Boot " + session.boot + " · " + data.events.length + " recent records" : "");
  if (data.plot) {
    // The Flask plot is generated only from validated numbers and three fixed direction names.
    el("plot").innerHTML = data.plot;
  } else field("plot", "Waiting for a measured distance.");
  const body = el("events");
  body.replaceChildren();
  for (const r of data.events.slice(0, 25)) {
    const row = body.insertRow();
    const seconds = (r.t_ms / 1000).toFixed(1) + " s";
    for (const value of [seconds, dirNames[r.dir] || "—", measure(r.dist_mm, " mm"), nice(r.kind), nice(r.label)]) {
      row.insertCell().textContent = value;
    }
  }
  field("data-message", data.events.length ? "" : "No telemetry received. Waiting for the device.");
  field("updated", "Updated " + new Date().toLocaleTimeString());
}

let loadingStatus = false, loadingEvents = false;
async function refreshEvents() {
  if (loadingEvents) return;
  loadingEvents = true;
  try { dataView(await api("/system/data")); }
  catch (error) { field("data-message", "Telemetry refresh failed. " + error.message); }
  finally { loadingEvents = false; }
}
async function refresh() {
  await refreshEvents();
}

el("refresh").addEventListener("click", refresh);
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 8000);
