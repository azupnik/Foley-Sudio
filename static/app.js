/* Foley Studio — frontend (czysty JS, bez bibliotek) */
"use strict";

const $ = (sel) => document.querySelector(sel);
const state = {
  status: null,
  project: null,
  start: 0,
  end: 0,
  gains: {},            // vid -> dB
  exportSel: {},        // "start|end" -> vid  (po jednym wariancie na fragment)
  pollTimer: null,
  playSelRAF: null,
  preview: null,        // { kind: "variant"|"original", vid, window_start, window_end, segment_start, segment_end }
  lastVariantPreview: null,
  variantSig: {},       // vid -> sygnatura ostatniego renderu
  marker: null,         // znacznik akcentu (czas w filmie, s) — dla ElevenLabs
};
const EL = "elevenlabs";
// dB: o ile szczyt akcentu (głośność chwilowa 400 ms) ma być nad otoczeniem przy „dopasuj do otoczenia”.
// Punkt startowy do korekty suwakiem (w scenie z kilofem z There Will Be Blood prawdziwe uderzenie było +2,3 dB).
const ACCENT_OVER_AMBIENCE = 6;

/* ───────────── narzędzia ───────────── */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {},
    ...opts,
    body: opts.body && !(opts.body instanceof FormData) ? JSON.stringify(opts.body) : opts.body,
  });
  let data = null;
  try { data = await res.json(); } catch { /* brak treści */ }
  if (!res.ok) {
    const detail = data && data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : res.statusText;
    throw new Error(detail);
  }
  return data;
}

function tc(t) {
  if (t == null || isNaN(t)) return "—";
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${String(m).padStart(2, "0")}:${s.toFixed(2).padStart(5, "0")}`;
}
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const round3 = (x) => Math.round(x * 1000) / 1000;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const segKey = (s, e) => `${round3(s)}|${round3(e)}`;

let toastTimer;
function toast(msg, isErr = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast show" + (isErr ? " err" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.className = "toast"), isErr ? 6000 : 2800);
}
function setMsg(el, text, kind = "") { el.textContent = text || ""; el.className = "msg " + kind; }

/* ───────────── status i ustawienia ───────────── */
async function loadStatus() {
  state.status = await api("/api/status");
  const s = state.status;
  const pill = $("#tokenPill");
  pill.textContent = s.hf_token_set ? "token ✓" : "brak tokenu";
  pill.className = "pill " + (s.hf_token_set ? "ok" : "bad");
  $("#tokenStatus").textContent = s.hf_token_set ? `Ustawiony: ${s.hf_token_masked}` : "Token nie jest ustawiony.";

  const env = [];
  env.push(row(!!s.ffmpeg.ffmpeg, "ffmpeg", s.ffmpeg.ffmpeg || "nie znaleziono w PATH"));
  env.push(row(!!s.ffmpeg.ffprobe, "ffprobe", s.ffmpeg.ffprobe || "nie znaleziono w PATH"));
  env.push(row(!!s.gradio_client, "gradio_client", s.gradio_client || "nie zainstalowany"));
  env.push(row(s.hf_token_set, "HF_TOKEN", s.hf_token_set ? s.hf_token_masked : "brak — wklej wyżej albo w pliku .env"));
  env.push(row(s.elevenlabs_key_set, "ELEVENLABS_API_KEY", s.elevenlabs_key_set ? "ustawiony (.env)" : "brak — dopisz w .env i uruchom serwer ponownie"));
  env.push(row(s.gemini.available, "GEMINI_API_KEY", s.gemini.available
    ? `ustawiony (.env) · model ${s.gemini.model}, zapasowe: ${(s.gemini.fallback || []).join(", ") || "brak"}`
    : "brak — dopisz w .env i uruchom serwer ponownie"));
  $("#envStatus").innerHTML = env.join("");
  function row(ok, name, val) { return `<div class="${ok ? "ok" : "bad"}">${ok ? "✓" : "✗"} <b>${name}</b>: ${esc(val)}</div>`; }

  const warns = [];
  if (!s.ffmpeg.ffmpeg || !s.ffmpeg.ffprobe) warns.push("Nie znaleziono FFmpeg — zainstaluj go i uruchom serwer ponownie (instrukcja w README).");
  if (!s.gradio_client) warns.push("Brak pakietu gradio_client — uruchom: pip install -r requirements.txt");
  if (!s.hf_token_set) warns.push("Brak HF_TOKEN — ustaw go w ⚙ Ustawieniach albo w pliku .env, żeby korzystać ze swojego limitu GPU.");
  $("#envWarnings").innerHTML = warns.map((w) => `<div>${esc(w)}</div>`).join("");

  const sel = $("#modelSelect");
  const prev = sel.value;
  sel.innerHTML = s.models.map((m) => `<option value="${m.key}" ${m.available ? "" : "disabled"}>${esc(m.label)}${
    m.kind === "hf" ? ` — ${esc(m.space_id)}` : ""}${m.available ? "" : " (brak klucza w .env)"}</option>`).join("");
  if (prev) sel.value = prev;
  $("#apiButtons").innerHTML = s.models.filter((m) => m.kind === "hf").map((m) =>
    `<button type="button" class="btn small" data-api="${m.key}">Pokaż API: ${esc(m.label)}</button>`).join("");
  $("#suggestBtn").disabled = !s.gemini.available;
  $("#suggestBtn").title = s.gemini.available ? "Gemini obejrzy zaznaczony fragment (bez dźwięku) i zaproponuje opis"
    : "Brak GEMINI_API_KEY w .env";
  onModelChange();
}

function currentModel() {
  return state.status?.models.find((m) => m.key === $("#modelSelect").value);
}
function onModelChange() {
  const m = currentModel();
  if (!m) return;
  const isEL = m.key === EL;
  $("#negField").classList.toggle("hidden", !m.supports_negative_prompt);
  $("#negInput").value = m.default_negative_prompt || "";
  $("#advancedBox").classList.toggle("hidden", isEL);
  document.querySelectorAll(".el-only").forEach((el) => el.classList.toggle("hidden", !isEL));
  $("#stepsInput").placeholder = m.default_steps ?? "";
  $("#cfgInput").placeholder = m.default_cfg ?? "";
  $("#seedInput").disabled = !m.supports_seed;
  $("#seedInput").placeholder = m.supports_seed ? "losowy" : "brak w tym Space";
  $("#promptHint").textContent = isEL ? "(wymagany — ElevenLabs nie widzi obrazu; po angielsku)"
    : "(opcjonalnie, najlepiej po angielsku)";
  $("#modelNotes").textContent = isEL ? m.notes : `${m.notes || ""} Endpoint: ${m.api_name}`;
  updateSelectionUI();
}

/* ───────────── znacznik akcentu (ElevenLabs) ───────────── */
function setMarker(t) {
  state.marker = t == null || isNaN(t) ? null : round3(clamp(t, 0, duration()));
  updateMarkerUI();
}

function updateMarkerUI() {
  if (!state.project) return;
  const line = $("#tlAccent");
  const hint = $("#markerHint");
  const inp = $("#markerInput");
  if (state.marker == null) {
    line.classList.add("hidden");
    if (document.activeElement !== inp) inp.value = "";
    hint.innerHTML = "Przewiń na klatkę kontaktu (←/→ klatka po klatce) i naciśnij <kbd>M</kbd>. Bez znacznika dźwięk zaczyna się z początkiem fragmentu.";
    hint.className = "hint";
    return;
  }
  line.classList.remove("hidden");
  line.style.left = (state.marker / duration()) * 100 + "%";
  if (document.activeElement !== inp) inp.value = state.marker.toFixed(3);
  const inside = state.marker >= state.start - 1e-3 && state.marker <= state.end + 1e-3;
  hint.textContent = inside
    ? `Atak dźwięku wyląduje w ${tc(state.marker)} (${(state.marker - state.start).toFixed(2)} s od początku fragmentu).`
    : "Znacznik jest poza zaznaczonym fragmentem — przesuń go albo zmień zaznaczenie.";
  hint.className = "hint" + (inside ? "" : " warn");
}

/* ───────────── podpowiedź Gemini ───────────── */
async function suggest() {
  const btn = $("#suggestBtn");
  btn.disabled = true;
  $("#suggestInfo").textContent = "Gemini ogląda fragment (bez dźwięku)…";
  $("#suggestions").innerHTML = "";
  try {
    const r = await api(`/api/projects/${state.project.id}/suggest`, {
      method: "POST", body: { start: state.start, end: state.end, n: 3 },
    });
    state.project.suggestions = [...(state.project.suggestions || []), r];
    renderSuggestions(r);
  } catch (err) {
    $("#suggestInfo").textContent = "";
    $("#suggestions").innerHTML = `<div class="msg err">${esc(err.message)}</div>`;
  } finally {
    btn.disabled = !state.status.gemini.available;
  }
}

function renderSuggestions(r) {
  const box = $("#suggestions");
  if (!r) { box.innerHTML = ""; $("#suggestInfo").textContent = ""; return; }
  $("#suggestInfo").textContent = `${r.model} · ${r.elapsed} s · fragment ${tc(r.start)}–${tc(r.end)}`;
  box.innerHTML = (r.scene ? `<div class="sugg-scene">${esc(r.scene)}</div>` : "") + r.suggestions.map((s, i) => `
    <div class="sugg" data-i="${i}" title="Kliknij, żeby wstawić opis">
      <span class="kind ${s.kind}">${s.kind === "tlo" ? "tło" : "akcent"}</span>
      <div class="txt"><div class="p">${esc(s.prompt)}</div><div class="why">${esc(s.why)}</div></div>
      ${s.moment != null ? `<button type="button" class="btn small at" data-at="${i}"
        title="Przewiń tutaj i ustaw znacznik — sprawdź na klatce, czasy Gemini bywają przesunięte">⌖ ~${tc(r.start + s.moment)}</button>` : ""}
    </div>`).join("");
  box.querySelectorAll(".sugg").forEach((el) => {
    el.onclick = (e) => {
      const s = r.suggestions[+el.dataset.i];
      if (e.target.dataset.at != null) {
        const t = r.start + s.moment;
        $("#mainVideo").pause();
        $("#mainVideo").currentTime = t;
        setMarker(t);
        toast("Znacznik ustawiony z podpowiedzi — sprawdź klatkę (←/→) i popraw klawiszem M");
        return;
      }
      $("#promptInput").value = s.prompt;
      if (currentModel()?.key === EL) $("#loopInput").checked = s.kind === "tlo";
      box.querySelectorAll(".sugg").forEach((x) => x.classList.toggle("picked", x === el));
    };
  });
}

function lastSuggestionForSelection() {
  const list = state.project?.suggestions || [];
  return [...list].reverse().find((r) => segKey(r.start, r.end) === segKey(state.start, state.end)) || null;
}

/* ───────────── projekty ───────────── */
async function refreshProjectList() {
  const list = await api("/api/projects");
  const sel = $("#projectSelect");
  sel.innerHTML = `<option value="">Projekty (${list.length})…</option>` +
    list.map((p) => `<option value="${p.id}">${esc(p.name)} · ${tc(p.duration)} · ${p.variants} war.</option>`).join("");
}

async function openProject(pid) {
  const p = await api(`/api/projects/${pid}`);
  state.project = p;
  state.variantSig = {};
  state.exportSel = {};
  $("#batches").innerHTML = "";
  localStorage.setItem("foley.project", pid);
  $("#uploadSection").classList.add("hidden");
  $("#workspace").classList.remove("hidden");
  $("#projectName").textContent = p.name;

  const v = $("#mainVideo");
  v.src = `/media/${p.id}/${p.preview}?t=${p.created}`;
  const info = p.info;
  const vi = info.video;
  $("#videoMeta").textContent = `${tc(info.duration)} · ${vi.width}×${vi.height} · ${vi.fps} fps · ${vi.codec}${vi.hdr ? " HDR" : ""} · ${info.has_audio ? "audio: " + info.audio.codec : "bez audio"}`;
  $("#tlTotal").textContent = tc(info.duration);

  // domyślne zaznaczenie: ostatnia seria albo pierwsze 3 s
  const last = p.batches[p.batches.length - 1];
  if (last) { state.start = last.start; state.end = last.end; }
  else { state.start = 0; state.end = Math.min(info.duration, 3); }
  state.marker = last && last.model === EL ? (last.marker ?? null) : null;
  updateSelectionUI();
  renderSuggestions(lastSuggestionForSelection());
  resetPreview();
  renderVariants();
  renderExports();
  schedulePoll();
}

/* ───────────── wgrywanie ───────────── */
function uploadFile(file) {
  const prog = $("#uploadProgress");
  const bar = prog.querySelector(".bar");
  const label = prog.querySelector(".label");
  prog.classList.remove("hidden");
  bar.style.width = "0%";
  label.textContent = "Wysyłanie…";
  const fd = new FormData();
  fd.append("file", file);
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/projects");
  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) {
      const pct = Math.round((e.loaded / e.total) * 100);
      bar.style.width = pct + "%";
      label.textContent = pct < 100 ? `Wysyłanie… ${pct}%` : "Analiza pliku i przygotowanie podglądu (FFmpeg)…";
    }
  };
  xhr.onload = async () => {
    prog.classList.add("hidden");
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch { /* */ }
    if (xhr.status >= 200 && xhr.status < 300) {
      await refreshProjectList();
      openProject(data.id);
    } else {
      toast(data.detail || "Błąd wgrywania", true);
    }
  };
  xhr.onerror = () => { prog.classList.add("hidden"); toast("Błąd połączenia z serwerem", true); };
  xhr.send(fd);
}

/* ───────────── zaznaczenie fragmentu ───────────── */
const duration = () => state.project?.info.duration || 0;
const fps = () => state.project?.info.video.fps || 25;

function setSelection(start, end, seekTo = null) {
  const d = duration();
  start = clamp(start, 0, d);
  end = clamp(end, 0, d);
  if (end < start) [start, end] = [end, start];
  state.start = round3(start);
  state.end = round3(end);
  updateSelectionUI();
  if (seekTo != null) $("#mainVideo").currentTime = seekTo;
}

function updateSelectionUI() {
  if (!state.project) return;
  const d = duration();
  const { start, end } = state;
  $("#tlRegion").style.left = (start / d) * 100 + "%";
  $("#tlRegion").style.width = ((end - start) / d) * 100 + "%";
  $("#tlHandleStart").style.left = (start / d) * 100 + "%";
  $("#tlHandleEnd").style.left = (end / d) * 100 + "%";
  if (document.activeElement !== $("#startInput")) $("#startInput").value = start.toFixed(2);
  if (document.activeElement !== $("#endInput")) $("#endInput").value = end.toFixed(2);
  $("#startInput").max = $("#endInput").max = d.toFixed(2);
  $("#startTc").textContent = tc(start);
  $("#endTc").textContent = tc(end);
  const len = end - start;
  $("#selLength").textContent = len.toFixed(2) + " s";
  const m = currentModel();
  const minSeg = state.status?.min_segment || 1;
  let warn = "";
  if (len < minSeg) warn = `min. ${minSeg} s`;
  else if (m && len > m.recommended_max_duration) warn = `dłuższy niż zalecane ${m.recommended_max_duration} s`;
  const w = $("#selWarn");
  w.textContent = warn;
  w.className = "tc" + (warn ? " warn" : "");
  $("#genSummary").innerHTML = m && m.key === EL
    ? `Fragment: <b>${tc(start)}</b> → <b>${tc(end)}</b> (${len.toFixed(2)} s). ElevenLabs dostaje tylko opis; ` +
      (state.marker != null ? `atak dźwięku trafi w <b>${tc(state.marker)}</b>.` : "dźwięk zacznie się z początkiem fragmentu.")
    : `Fragment: <b>${tc(start)}</b> → <b>${tc(end)}</b> (${len.toFixed(2)} s). Do modelu trafi tylko obraz z tego przedziału, bez dźwięku.`;
  updateMarkerUI();
  $("#generateBtn").disabled = len < minSeg;
  const n = parseInt($("#numVariants").value, 10) || 1;
  $("#generateBtn").textContent = `✨ Generuj ${n} ${n === 1 ? "propozycję" : n < 5 ? "propozycje" : "propozycji"}`;
}

function timeFromX(clientX) {
  const r = $("#tlTrack").getBoundingClientRect();
  return clamp((clientX - r.left) / r.width, 0, 1) * duration();
}

function initTimeline() {
  const track = $("#tlTrack");
  const video = $("#mainVideo");
  const dragHandle = (handle, which) => {
    handle.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      e.stopPropagation();
      handle.setPointerCapture(e.pointerId);
      handle.classList.add("drag");
      video.pause();
      const move = (ev) => {
        const t = timeFromX(ev.clientX);
        if (which === "start") setSelection(Math.min(t, state.end), state.end, Math.min(t, state.end));
        else setSelection(state.start, Math.max(t, state.start), Math.max(t, state.start));
      };
      const up = () => {
        handle.classList.remove("drag");
        handle.removeEventListener("pointermove", move);
        handle.removeEventListener("pointerup", up);
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", up);
    });
  };
  dragHandle($("#tlHandleStart"), "start");
  dragHandle($("#tlHandleEnd"), "end");

  // klik / przeciąganie po ścieżce = przewijanie; Shift+przeciąganie = nowe zaznaczenie
  track.addEventListener("pointerdown", (e) => {
    if (e.target.classList.contains("tl-handle")) return;
    track.setPointerCapture(e.pointerId);
    const t0 = timeFromX(e.clientX);
    const selecting = e.shiftKey;
    if (!selecting) video.currentTime = t0;
    const move = (ev) => {
      const t = timeFromX(ev.clientX);
      if (selecting) setSelection(t0, t, t);
      else video.currentTime = t;
    };
    const up = () => {
      track.removeEventListener("pointermove", move);
      track.removeEventListener("pointerup", up);
    };
    track.addEventListener("pointermove", move);
    track.addEventListener("pointerup", up);
  });

  const updatePlayhead = () => {
    if (state.project) $("#tlPlayhead").style.left = (video.currentTime / duration()) * 100 + "%";
  };
  video.addEventListener("timeupdate", updatePlayhead);
  video.addEventListener("seeked", updatePlayhead);
  const rafLoop = () => { if (!video.paused) updatePlayhead(); requestAnimationFrame(rafLoop); };
  requestAnimationFrame(rafLoop);

  $("#startInput").addEventListener("change", (e) => setSelection(parseFloat(e.target.value) || 0, state.end, parseFloat(e.target.value) || 0));
  $("#endInput").addEventListener("change", (e) => setSelection(state.start, parseFloat(e.target.value) || 0, parseFloat(e.target.value) || 0));
  $("#setStartBtn").onclick = () => setSelection(video.currentTime, Math.max(video.currentTime, state.end));
  $("#setEndBtn").onclick = () => setSelection(Math.min(state.start, video.currentTime), video.currentTime);
  $("#frameBackBtn").onclick = () => stepFrame(-1);
  $("#frameFwdBtn").onclick = () => stepFrame(1);
  $("#playSelBtn").onclick = playSelection;
  $("#setMarkerBtn").onclick = () => { setMarker(video.currentTime); updateSelectionUI(); };
  $("#clearMarkerBtn").onclick = () => { setMarker(null); updateSelectionUI(); };
  $("#markerInput").addEventListener("change", (e) => {
    const t = parseFloat(e.target.value);
    setMarker(isNaN(t) ? null : t);
    if (!isNaN(t)) video.currentTime = t;
    updateSelectionUI();
  });
}

function stepFrame(dir, seconds = null) {
  const v = $("#mainVideo");
  v.pause();
  v.currentTime = clamp(v.currentTime + (seconds ?? 1 / fps()) * dir, 0, duration());
}

function playSelection() {
  const v = $("#mainVideo");
  cancelAnimationFrame(state.playSelRAF);
  v.currentTime = state.start;
  v.play();
  const tick = () => {
    if (v.paused) return;
    if (v.currentTime >= state.end) {
      if ($("#loopSel").checked) { v.currentTime = state.start; }
      else { v.pause(); v.currentTime = state.end; return; }
    }
    state.playSelRAF = requestAnimationFrame(tick);
  };
  state.playSelRAF = requestAnimationFrame(tick);
}

function initShortcuts() {
  document.addEventListener("keydown", (e) => {
    if (!state.project) return;
    const tag = (e.target.tagName || "").toLowerCase();
    if (["input", "textarea", "select"].includes(tag) || $("#settingsDialog").open) return;
    if (e.key === " " && ["button", "video", "audio", "a"].includes(tag)) return; // natywna obsługa
    const v = $("#mainVideo");
    switch (e.key) {
      case " ": e.preventDefault(); v.paused ? v.play() : v.pause(); break;
      case "i": case "I": $("#setStartBtn").click(); break;
      case "o": case "O": $("#setEndBtn").click(); break;
      case "p": case "P": playSelection(); break;
      case "m": case "M":
        setMarker(v.currentTime);
        updateSelectionUI();
        if (currentModel()?.key !== EL) toast("Znacznik akcentu działa dla ElevenLabs — wybierz to źródło w kroku 2");
        break;
      case "ArrowLeft": e.preventDefault(); stepFrame(-1, e.shiftKey ? 1 : null); break;
      case "ArrowRight": e.preventDefault(); stepFrame(1, e.shiftKey ? 1 : null); break;
      default: return;
    }
  });
}

/* ───────────── generowanie ───────────── */
async function generate() {
  const m = currentModel();
  const body = {
    model: m.key,
    start: state.start,
    end: state.end,
    prompt: $("#promptInput").value,
    negative_prompt: m.supports_negative_prompt ? $("#negInput").value : "",
    num_variants: clamp(parseInt($("#numVariants").value, 10) || 3, 1, 8),
  };
  const seed = $("#seedInput").value.trim();
  if (seed !== "" && m.supports_seed) body.seed = parseInt(seed, 10);
  const steps = $("#stepsInput").value.trim();
  if (steps !== "") body.steps = parseInt(steps, 10);
  const cfg = $("#cfgInput").value.trim();
  if (cfg !== "" && m.key !== EL) body.cfg = parseFloat(cfg);
  if (m.key === EL) {
    delete body.steps; delete body.seed;
    if (!body.prompt.trim()) {
      setMsg($("#genMsg"), "ElevenLabs nie widzi obrazu — wpisz opis dźwięku albo kliknij „Podpowiedz opis”.", "err");
      return;
    }
    body.marker = state.marker;
    body.loop = $("#loopInput").checked;
    const dur = $("#soundDurInput").value.trim();
    if (dur !== "") body.sound_duration = parseFloat(dur);
    const inf = $("#influenceInput").value.trim();
    if (inf !== "") body.influence = parseFloat(inf);
  }

  $("#generateBtn").disabled = true;
  setMsg($("#genMsg"), "Wysyłanie do kolejki…");
  try {
    await api(`/api/projects/${state.project.id}/generate`, { method: "POST", body });
    setMsg($("#genMsg"), "Dodano do kolejki. Warianty pojawiają się poniżej, gdy są gotowe.", "ok");
    await reloadProject();
  } catch (err) {
    setMsg($("#genMsg"), err.message, "err");
  } finally {
    updateSelectionUI();
  }
}

async function regenerate(bid) {
  try {
    await api(`/api/projects/${state.project.id}/batches/${bid}/regenerate`, { method: "POST" });
    toast("Nowa pula propozycji w kolejce");
    await reloadProject();
  } catch (err) { toast(err.message, true); }
}

async function reloadProject() {
  if (!state.project) return;
  state.project = await api(`/api/projects/${state.project.id}`);
  renderVariants();
  renderExports();
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(state.pollTimer);
  const pending = state.project?.variants.some((v) => v.status === "queued" || v.status === "running");
  if (pending) state.pollTimer = setTimeout(reloadProject, 2000);
}

/* ───────────── lista wariantów ───────────── */
function renderVariants() {
  const p = state.project;
  const box = $("#batches");
  const done = p.variants.filter((v) => v.status === "done").length;
  $("#variantsCount").textContent = p.variants.length ? `${done}/${p.variants.length} gotowych` : "";
  renderMarkers();

  if (!p.batches.length) {
    box.innerHTML = `<div class="empty">Tu pojawią się wygenerowane warianty. Generowanie jednego trwa zwykle 10–60 s (plus kolejka na Hugging Face).</div>`;
    return;
  }
  box.querySelector(".empty")?.remove();

  const batches = [...p.batches].sort((a, b) => b.no - a.no);
  const seen = new Set();
  batches.forEach((b, idx) => {
    let el = box.querySelector(`[data-batch="${b.id}"]`);
    if (!el) {
      el = document.createElement("div");
      el.className = "batch";
      el.dataset.batch = b.id;
      const m = state.status.models.find((x) => x.key === b.model);
      el.innerHTML = `
        <div class="batch-head">
          <div>
            <div class="batch-title">Seria #${b.no} · ${esc(m ? m.label : b.model)}</div>
            <div class="batch-meta">${tc(b.start)} → ${tc(b.end)} (${(b.end - b.start).toFixed(2)} s)
              · ${b.prompt ? `<span class="prompt">„${esc(b.prompt)}”</span>` : "bez promptu"}
              ${b.model === EL
                ? ` · ${b.marker != null ? `znacznik ${tc(b.marker)}` : "od początku fragmentu"}
                    · influence ${b.influence ?? "0.3 / 0.6 / 0.9"} · długość ${b.sound_duration ? b.sound_duration + " s" : "auto"}${b.loop ? " · tło (pętla)" : ""}`
                : `${b.negative_prompt ? ` · bez: ${esc(b.negative_prompt)}` : ""} · kroki ${b.steps} · CFG ${b.cfg}`}</div>
          </div>
          <div class="inline gap">
            <button class="btn small" data-act="select-range">⌖ Zaznacz fragment</button>
            <button class="btn small primary-outline" data-act="regen">↻ Generuj ponownie</button>
          </div>
        </div>
        <div class="variants"></div>`;
      el.querySelector('[data-act="regen"]').onclick = () => regenerate(b.id);
      el.querySelector('[data-act="select-range"]').onclick = () => setSelection(b.start, b.end, b.start);
    }
    // kolejność: najnowsze na górze
    if (box.children[idx] !== el) box.insertBefore(el, box.children[idx] || null);
    seen.add(b.id);

    const vbox = el.querySelector(".variants");
    p.variants.filter((v) => v.batch_id === b.id).sort((a, c) => a.index - c.index).forEach((v, vi) => {
      const sig = `${v.status}|${v.wav}|${v.error}|${v.lufs}`;
      let card = vbox.querySelector(`[data-vid="${v.id}"]`);
      if (!card || state.variantSig[v.id] !== sig) {
        const fresh = variantCard(v);
        if (card) card.replaceWith(fresh); else vbox.insertBefore(fresh, vbox.children[vi] || null);
        card = fresh;
        state.variantSig[v.id] = sig;
      }
      const isSel = state.exportSel[segKey(v.start, v.end)] === v.id;
      card.classList.toggle("selected", isSel);
      const chk = card.querySelector('[data-act="export"]');
      if (chk) chk.checked = isSel;
      card.classList.toggle("playing", state.preview?.kind === "variant" && state.preview?.vid === v.id);
    });
    // usunięte warianty
    vbox.querySelectorAll("[data-vid]").forEach((c) => {
      if (!p.variants.some((v) => v.id === c.dataset.vid)) c.remove();
    });
  });
  box.querySelectorAll("[data-batch]").forEach((el) => { if (!seen.has(el.dataset.batch)) el.remove(); });
}

function variantCard(v) {
  const card = document.createElement("div");
  card.className = "variant";
  card.dataset.vid = v.id;
  const statusTxt = { queued: "w kolejce", running: "generowanie…", done: "gotowe", error: "błąd" }[v.status];
  const seed = v.model === EL
    ? `influence ${v.influence}${v.attack_in_file != null ? ` · atak ${Math.round(v.attack_in_file * 1000)} ms od początku pliku → na znaczniku` : ""}`
    : v.seed != null ? `seed ${v.seed}` : "seed losowy";
  const gain = state.gains[v.id] ?? 0;
  const pid = state.project.id;
  card.innerHTML = `
    <div class="v-head">
      <div>
        <div class="v-title">Wariant ${v.index}</div>
        <div class="v-sub">${seed}${v.elapsed ? ` · ${v.elapsed} s` : ""}</div>
      </div>
      <span class="badge ${v.status}">${statusTxt}</span>
    </div>
    ${v.status === "done" ? `
      <audio controls preload="none" src="/media/${pid}/${v.wav}"></audio>
      <div class="v-gain">Głośność
        <input type="range" min="-30" max="18" step="0.5" value="${gain}" data-act="gain">
        <span class="val">${gain > 0 ? "+" : ""}${gain.toFixed(1)} dB</span>
      </div>
      <div class="v-loud">Głośność wariantu: ${v.lufs != null ? v.lufs + " LUFS" : "cisza / brak"}
        · <a href="#" data-act="match">dopasuj do otoczenia</a></div>
      <div class="v-actions">
        <button class="btn small primary-outline" data-act="preview">▶ Z obrazem</button>
        <a class="btn small" href="/api/projects/${pid}/variants/${v.id}/wav" download>⬇ WAV</a>
        <label class="check"><input type="checkbox" data-act="export"> Do eksportu</label>
        <button class="btn small ghost danger" data-act="delete" title="Usuń wariant">🗑</button>
      </div>` : ""}
    ${v.status === "error" ? `
      <div class="v-error">${esc(v.error)}</div>
      <div class="v-actions">
        <button class="btn small" data-act="retry">↻ Ponów</button>
        <button class="btn small ghost danger" data-act="delete">🗑</button>
      </div>` : ""}`;

  const q = (a) => card.querySelector(`[data-act="${a}"]`);
  if (v.status === "done") {
    const range = q("gain");
    const val = card.querySelector(".v-gain .val");
    range.oninput = () => {
      state.gains[v.id] = parseFloat(range.value);
      val.textContent = `${range.value > 0 ? "+" : ""}${parseFloat(range.value).toFixed(1)} dB`;
    };
    range.onchange = () => { if (state.preview?.vid === v.id) previewVariant(v.id); renderExportList(); };
    q("match").onclick = async (e) => {
      e.preventDefault();
      try {
        const r = await api(`/api/projects/${state.project.id}/loudness?start=${v.start}&end=${v.end}`);
        const ref = r.around;
        // Akcent (ElevenLabs ze znacznikiem): szczyt uderzenia ACCENT_OVER_AMBIENCE dB nad otoczeniem.
        // Tło i wyniki video-to-audio: średnia głośność wariantu = głośność otoczenia.
        const accent = v.model === EL && v.marker != null && v.lufs_peak != null;
        const own = accent ? v.lufs_peak : v.lufs;
        if (ref == null || own == null) { toast("Brak dźwięku w otoczeniu albo w wariancie — ustaw głośność ręcznie.", true); return; }
        const target = accent ? ref + ACCENT_OVER_AMBIENCE : ref;
        const g = clamp(Math.round((target - own) * 2) / 2, -30, 18);
        state.gains[v.id] = g;
        range.value = g;
        range.oninput();
        toast(accent
          ? `Otoczenie: ${ref} LUFS → szczyt uderzenia ${ACCENT_OVER_AMBIENCE} dB wyżej → ${g > 0 ? "+" : ""}${g} dB`
          : `Otoczenie: ${ref} LUFS → wzmocnienie ${g > 0 ? "+" : ""}${g} dB`);
        if (state.preview?.vid === v.id) previewVariant(v.id);
        renderExportList();
      } catch (err) { toast(err.message, true); }
    };
    q("preview").onclick = () => previewVariant(v.id);
    const chk = q("export");
    chk.checked = state.exportSel[segKey(v.start, v.end)] === v.id;
    chk.onchange = () => {
      const k = segKey(v.start, v.end);
      if (chk.checked) state.exportSel[k] = v.id;
      else if (state.exportSel[k] === v.id) delete state.exportSel[k];
      renderVariants();
      renderExportList();
    };
  }
  if (v.status === "error") {
    q("retry").onclick = async () => {
      try { await api(`/api/projects/${state.project.id}/variants/${v.id}/retry`, { method: "POST" }); await reloadProject(); }
      catch (err) { toast(err.message, true); }
    };
  }
  const del = q("delete");
  if (del) del.onclick = async () => {
    if (!confirm("Usunąć ten wariant?")) return;
    try {
      await api(`/api/projects/${state.project.id}/variants/${v.id}`, { method: "DELETE" });
      for (const k of Object.keys(state.exportSel)) if (state.exportSel[k] === v.id) delete state.exportSel[k];
      await reloadProject();
    } catch (err) { toast(err.message, true); }
  };
  return card;
}

function renderMarkers() {
  const d = duration();
  const seen = new Map();
  state.project.batches.forEach((b) => seen.set(segKey(b.start, b.end), b));
  $("#tlMarkers").innerHTML = [...seen.values()].map((b) =>
    `<div class="tl-marker" title="Fragment z serii #${b.no}: ${tc(b.start)}–${tc(b.end)} (kliknij, żeby zaznaczyć)"
      data-s="${b.start}" data-e="${b.end}" style="left:${(b.start / d) * 100}%;width:${((b.end - b.start) / d) * 100}%"></div>`).join("");
  $("#tlMarkers").querySelectorAll(".tl-marker").forEach((m) => {
    m.onclick = () => setSelection(parseFloat(m.dataset.s), parseFloat(m.dataset.e), parseFloat(m.dataset.s));
  });
}

/* ───────────── podgląd z obrazem ───────────── */
function mixParams() {
  return {
    mode: document.querySelector('input[name="mixMode"]:checked').value,
    fade_ms: parseFloat($("#fadeInput").value) || 0,
    original_db_in_mix: parseFloat($("#origDbInput").value) || 0,
  };
}

function resetPreview() {
  state.preview = null;
  state.lastVariantPreview = null;
  const pv = $("#previewVideo");
  pv.removeAttribute("src");
  pv.load();
  $("#previewEmpty").classList.remove("hidden");
  $("#previewCaption").textContent = "";
  $("#miniRegion").style.width = "0";
  $("#previewOrigBtn").disabled = true;
  $("#previewBackBtn").disabled = true;
}

async function previewVariant(vid) {
  const v = state.project.variants.find((x) => x.id === vid);
  if (!v) return;
  $("#previewCaption").textContent = "Renderowanie podglądu…";
  try {
    const r = await api(`/api/projects/${state.project.id}/variants/${vid}/preview`, {
      method: "POST", body: { ...mixParams(), gain_db: state.gains[vid] ?? 0 },
    });
    showPreview({ kind: "variant", vid, ...r },
      `Seria #${v.batch_no}, wariant ${v.index} — fragment ${tc(v.start)}–${tc(v.end)} (fioletowy pasek), okno ${tc(r.window_start)}–${tc(r.window_end)}`);
    state.lastVariantPreview = vid;
    renderVariants();
  } catch (err) {
    $("#previewCaption").textContent = "";
    toast(err.message, true);
  }
}

async function previewOriginal() {
  const p = state.preview;
  if (!p) return;
  try {
    const r = await api(`/api/projects/${state.project.id}/preview-original`, {
      method: "POST", body: { start: p.segment_start, end: p.segment_end },
    });
    showPreview({ kind: "original", ...r }, `ORYGINAŁ — to samo okno ${tc(r.window_start)}–${tc(r.window_end)}`);
    renderVariants();
  } catch (err) { toast(err.message, true); }
}

function showPreview(p, caption) {
  state.preview = p;
  const pv = $("#previewVideo");
  pv.src = p.url;
  pv.play().catch(() => {});
  $("#previewEmpty").classList.add("hidden");
  $("#previewCaption").textContent = caption;
  const wd = p.window_end - p.window_start;
  $("#miniRegion").style.left = ((p.segment_start - p.window_start) / wd) * 100 + "%";
  $("#miniRegion").style.width = ((p.segment_end - p.segment_start) / wd) * 100 + "%";
  $("#previewOrigBtn").disabled = false;
  $("#previewBackBtn").disabled = !state.lastVariantPreview;
}

function initPreview() {
  const pv = $("#previewVideo");
  const tick = () => {
    if (state.preview && pv.duration) $("#miniHead").style.left = (pv.currentTime / pv.duration) * 100 + "%";
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
  $("#previewOrigBtn").onclick = previewOriginal;
  $("#previewBackBtn").onclick = () => state.lastVariantPreview && previewVariant(state.lastVariantPreview);
}

/* ───────────── eksport ───────────── */
function renderExportList() {
  const p = state.project;
  const items = Object.values(state.exportSel)
    .map((vid) => p.variants.find((v) => v.id === vid))
    .filter((v) => v && v.status === "done")
    .sort((a, b) => a.start - b.start);
  const box = $("#exportList");
  if (!items.length) {
    box.innerHTML = `<div class="empty small">Zaznacz „Do eksportu” przy wybranym wariancie (po jednym na fragment).</div>`;
  } else {
    box.innerHTML = items.map((v) => {
      const g = state.gains[v.id] ?? 0;
      return `<div class="export-item"><span>Seria #${v.batch_no}, wariant ${v.index} · ${esc(v.model_label)}</span>
        <span class="t">${tc(v.start)}–${tc(v.end)} · ${g > 0 ? "+" : ""}${g} dB</span></div>`;
    }).join("");
  }
  $("#exportBtn").disabled = !items.length;
  return items;
}

function renderExports() {
  renderExportList();
  const ex = [...(state.project.exports || [])].reverse();
  $("#exportsHistory").innerHTML = ex.length ? `<h3>Wyeksportowane</h3>` + ex.map((e) =>
    `<a href="/api/projects/${state.project.id}/exports/${encodeURIComponent(e.file)}" download>⬇ ${esc(e.file)}</a>`).join("") : "";
}

async function exportFilm() {
  const items = renderExportList();
  if (!items.length) return;
  const body = { ...mixParams(), items: items.map((v) => ({ variant_id: v.id, gain_db: state.gains[v.id] ?? 0 })) };
  $("#exportBtn").disabled = true;
  setMsg($("#exportMsg"), "Eksport w toku (obraz kopiowany bez zmian, audio miksowane)…");
  try {
    const { job_id } = await api(`/api/projects/${state.project.id}/export`, { method: "POST", body });
    let job;
    do {
      await new Promise((r) => setTimeout(r, 1000));
      job = await api(`/api/jobs/${job_id}`);
    } while (job.status === "queued" || job.status === "running");
    if (job.status === "error") throw new Error(job.error);
    $("#exportMsg").innerHTML = `Gotowe: <a href="${job.result.url}" download>⬇ ${esc(job.result.file)}</a>`;
    $("#exportMsg").className = "msg ok";
    const a = document.createElement("a");
    a.href = job.result.url; a.download = job.result.file;
    document.body.appendChild(a); a.click(); a.remove();
    await reloadProject();
  } catch (err) {
    setMsg($("#exportMsg"), err.message, "err");
  } finally {
    $("#exportBtn").disabled = false;
  }
}

/* ───────────── ustawienia ───────────── */
function initSettings() {
  const dlg = $("#settingsDialog");
  $("#settingsBtn").onclick = () => { $("#apiOutput").classList.add("hidden"); dlg.showModal(); };
  $("#saveTokenBtn").onclick = async () => {
    try {
      await api("/api/settings/token", { method: "POST", body: { token: $("#tokenInput").value, persist: $("#tokenPersist").checked } });
      $("#tokenInput").value = "";
      await loadStatus();
      toast($("#tokenPersist").checked ? "Token zapisany w .env" : "Token ustawiony (do restartu serwera)");
    } catch (err) { toast(err.message, true); }
  };
  $("#clearTokenBtn").onclick = async () => {
    await api("/api/settings/token", { method: "POST", body: { token: "", persist: $("#tokenPersist").checked } });
    await loadStatus();
    toast("Token usunięty");
  };
  $("#apiButtons").addEventListener("click", async (e) => {
    const key = e.target.dataset.api;
    if (!key) return;
    const out = $("#apiOutput");
    out.classList.remove("hidden");
    out.textContent = "Łączenie ze Space'em…";
    try { out.textContent = (await api(`/api/spaces/${key}/api`)).text; }
    catch (err) { out.textContent = "Błąd: " + err.message; }
  });
}

/* ───────────── start ───────────── */
function initUpload() {
  const dz = $("#dropzone");
  $("#fileInput").onchange = (e) => {
    if (e.target.files[0]) uploadFile(e.target.files[0]);
    e.target.value = "";
  };
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("drag"); }));
  dz.addEventListener("drop", (e) => e.dataTransfer.files[0] && uploadFile(e.dataTransfer.files[0]));
  $("#newProjectBtn").onclick = () => {
    $("#mainVideo").pause();
    $("#workspace").classList.add("hidden");
    $("#uploadSection").classList.remove("hidden");
    $("#projectName").textContent = "";
    state.project = null;
    clearTimeout(state.pollTimer);
    localStorage.removeItem("foley.project");
  };
  $("#projectSelect").onchange = (e) => { if (e.target.value) openProject(e.target.value); e.target.value = ""; };
}

async function main() {
  initUpload();
  initTimeline();
  initShortcuts();
  initPreview();
  initSettings();
  $("#modelSelect").onchange = onModelChange;
  $("#numVariants").oninput = updateSelectionUI;
  $("#generateBtn").onclick = generate;
  $("#suggestBtn").onclick = suggest;
  $("#exportBtn").onclick = exportFilm;
  document.querySelectorAll('input[name="mixMode"]').forEach((r) => r.onchange = () => {
    $("#origDbWrap").classList.toggle("hidden", mixParams().mode !== "mix");
  });

  try { await loadStatus(); } catch (err) { toast("Serwer nie odpowiada: " + err.message, true); return; }
  await refreshProjectList();
  const last = localStorage.getItem("foley.project");
  if (last) { try { await openProject(last); } catch { localStorage.removeItem("foley.project"); } }
}

main();
