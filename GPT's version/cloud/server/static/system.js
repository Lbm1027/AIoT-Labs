"use strict";

const el = id => document.getElementById(id);
const readKey = new URL(location.href).searchParams.get("key");
const dirNames = {L: "Left", C: "Center", R: "Right"};
const nice = value => typeof value === "string" ? value.replaceAll("_", " ") : "—";
const measure = (value, unit = "") => Number.isFinite(value) ? value.toLocaleString() + unit : "—";
const field = (id, value) => { el(id).textContent = value; };
const setBusy = (id, state) => { el(id).disabled = state; };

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

function boardView(raw, error) {
  const s = raw && (raw.watch || raw);
  const settings = raw && (raw.settings || raw);
  const connected = el("connection");
  connected.dataset.state = s ? "online" : "offline";
  connected.textContent = s ? (s.simulated || raw.simulated ? "Simulator online" : "Board online") : "Unavailable";
  field("board-message", error || "");
  for (const dir of ["L", "C", "R"]) field("sensor-" + dir, measure(s?.distances?.[dir], " mm"));
  field("cue", nice(s?.local_haptic));
  field("range", measure(s?.range_mm ?? settings?.range_mm, " mm"));
  const quiet = s?.quiet ?? settings?.quiet;
  field("quiet", quiet == null ? "—" : quiet ? "On" : "Off");
  field("link", s?.link_ok == null ? "—" : s.link_ok ? "Connected" : "Unavailable");
  const faults = s?.faults ? [...s.faults] : [];
  if (s?.motor_ok === false) faults.push("right motor");
  field("faults", !s ? "—" : faults.length ? faults.join(", ") : "None reported");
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
  field("data-message", data.events.length ? "" : "No telemetry received. Waiting for the primary board.");
  field("updated", "Updated " + new Date().toLocaleTimeString());
}

let loadingStatus = false, loadingEvents = false;
async function refreshStatus() {
  if (loadingStatus) return;
  loadingStatus = true;
  try { boardView((await api("/control/status")).msg); }
  catch (error) { boardView(null, error.message); }
  finally { loadingStatus = false; }
}
async function refreshEvents() {
  if (loadingEvents) return;
  loadingEvents = true;
  try { dataView(await api("/system/data")); }
  catch (error) { field("data-message", "Telemetry refresh failed. " + error.message); }
  finally { loadingEvents = false; }
}
async function refresh() {
  await Promise.all([refreshEvents(), refreshStatus()]);
}

el("controls").addEventListener("submit", async event => {
  event.preventDefault();
  const text = el("command").value.trim();
  if (!text) return;
  setBusy("send", true);
  field("command-result", "Waiting for board acknowledgement…");
  try {
    const result = await api("/control/command", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({text})
    });
    if (result.command.name === "get_status") {
      boardView(result.msg);
      field("command-result", "Board status received.");
    } else {
      field("command-result", "Board acknowledged " + nice(result.command.name) + " · " + JSON.stringify(result.msg));
      await refreshStatus();
    }
  } catch (error) { field("command-result", error.message); }
  finally { setBusy("send", false); }
});

let recorder = null;
const voice = el("record");
voice.addEventListener("click", async () => {
  if (recorder && recorder.state === "recording") { recorder.stop(); return; }
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    field("voice-message", "Microphone recording needs localhost or HTTPS and a supported browser. You can type a command here.");
    return;
  }
  setBusy("record", true);
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({audio: true});
    const type = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"].find(t => MediaRecorder.isTypeSupported(t));
    if (!type) throw new Error("This browser has no supported audio recording format.");
    recorder = new MediaRecorder(stream, {mimeType: type, audioBitsPerSecond: 24000});
    const chunks = [];
    recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
    const limit = setTimeout(() => { if (recorder?.state === "recording") recorder.stop(); }, 7000);
    recorder.onstop = async () => {
      clearTimeout(limit);
      stream.getTracks().forEach(track => track.stop());
      setBusy("record", true);
      voice.textContent = "Record voice";
      field("voice-message", "Transcribing on the server…");
      try {
        const clip = new Blob(chunks, {type});
        if (clip.size > 64 * 1024) throw new Error("Recording is too large. Record a shorter command.");
        const data = await api("/control/transcribe", {method: "POST", body: clip, headers: {"Content-Type": type}});
        el("command").value = data.text;
        field("voice-message", "Check the transcript, then send it to the board.");
      } catch (error) { field("voice-message", error.message); }
      finally { recorder = null; setBusy("record", false); }
    };
    recorder.start();
    voice.textContent = "Stop recording";
    field("voice-message", "Recording a short command…");
  } catch (error) {
    if (stream) stream.getTracks().forEach(track => track.stop());
    recorder = null;
    field("voice-message", error.message);
  } finally { setBusy("record", false); }
});

el("refresh").addEventListener("click", refresh);
el("control-key")?.addEventListener("change", refreshStatus);
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 8000);
