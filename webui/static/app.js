"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const el = (tag, props = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  for (const k of kids) e.append(k);
  return e;
};

async function api(path, opts = {}) {
  const r = await fetch(path, {
    credentials: "same-origin",
    ...opts,
    headers: { "X-WifiGre": "1", "Content-Type": "application/json", ...(opts.headers || {}) },
  });
  if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

function say(node, text, kind = "") {
  node.textContent = text;
  node.className = node.className.replace(/\b(ok|bad)\b/g, "").trim() + (kind ? " " + kind : "");
}

let state = null;
const cards = {};   // id -> card element

// ------------------------------------------------------------------ choices
function choices(box, name, options, current) {
  box.replaceChildren();
  for (const o of options) {
    const input = el("input", { type: "radio", name, value: String(o.value),
                                checked: String(o.value) === String(current), disabled: !!o.disabled });
    const label = el("label", { className: "choice" + (o.disabled ? " disabled" : ""), title: o.title || "" },
                     input, el("span", { textContent: o.label }));
    box.append(label);
  }
}
const picked = (card, name) => {
  const i = card.querySelector(`input[name="${name}"]:checked`);
  return i ? i.value : null;
};

// ------------------------------------------------------------------ channel helpers
function channelList(caps, band, dfs) {
  return Object.entries(caps.channels)
    .map(([ch, c]) => ({ ch: Number(ch), ...c }))
    .filter(c => c.band === band && !c.disabled && (dfs || !c.radar))
    .sort((a, b) => a.ch - b.ch);
}
function usableHop(caps, preset, custom, dfs) {
  const chans = preset === "custom" ? custom : state.presets[preset].channels;
  return chans.filter(ch => {
    const c = caps.channels[ch];
    return c && !c.disabled && (dfs || !c.radar);
  });
}
function parseCustom(text) {
  return text.split(/[\s,]+/).filter(Boolean).map(Number).filter(n => Number.isInteger(n));
}

// ------------------------------------------------------------------ radio card
function buildCard(r) {
  const card = $("#radio-template").content.firstElementChild.cloneNode(true);
  card.dataset.id = r.id;
  const a = r.adapter, c = r.config, id = r.id;
  const caps = a ? a.caps : { bands: [], channels: {}, ht40: {}, vht: {} };

  $(".r-title", card).textContent = c.name || (a ? `${a.driver} adapter` : "Adapter");
  $(".r-ident", card).textContent = a
    ? `MAC ${a.mac} · ${a.driver} · ${a.bus} · ${a.phy} · interface ${a.iface}`
    : `MAC ${id.match(/../g).join(":")}`;
  const badges = $(".r-badges", card);
  for (const b of ["2.4", "5"]) {
    badges.append(el("span", { className: "badge " + (caps.bands.includes(b) ? "yes" : "no"),
                               textContent: `${b} GHz ${caps.bands.includes(b) ? "✓" : "✗"}` }));
  }
  if (a) {
    if (caps.ht40["2.4"] || caps.ht40["5"]) badges.append(el("span", { className: "badge yes", textContent: "40 MHz" }));
    if (caps.vht["5"]) badges.append(el("span", { className: "badge yes", textContent: "80 MHz" }));
    if (!caps.monitor) badges.append(el("span", { className: "badge no", textContent: "no monitor mode" }));
  }

  $(".r-name", card).value = c.name;
  choices($(".r-mode", card), `${id}-mode`, [
    { value: "fixed", label: "Fixed channel" }, { value: "hop", label: "Hop across channels" }], c.mode);
  choices($(".r-band", card), `${id}-band`, ["2.4", "5"].map(b => ({
    value: b, label: `${b} GHz`, disabled: !caps.bands.includes(b),
    title: caps.bands.includes(b) ? "" : "Not supported by this adapter" })), c.band);
  choices($(".r-preset", card), `${id}-preset`,
    Object.entries(state.presets).map(([k, p]) => ({ value: k, label: p.label })), c.preset);
  $(".r-custom", card).value = (c.custom || []).join(", ");
  $(".r-dwell", card).value = c.dwell_ms;
  choices($(".r-width", card), `${id}-width`, [20, 40, 80].map(w => ({
    value: w, label: `${w} MHz`,
    disabled: (w === 40 && !(caps.ht40["2.4"] || caps.ht40["5"])) || (w === 80 && !caps.vht["5"]),
  })), c.width);
  choices($(".r-dfs", card), `${id}-dfs`, [
    { value: "off", label: "Off – skip radar channels" }, { value: "on", label: "On – include radar channels" }],
    c.dfs ? "on" : "off");
  choices($(".r-frames", card), `${id}-frames`, [
    { value: "mgmt", label: "Management only (beacons, probes, Remote ID, deauth) – lowest bandwidth" },
    { value: "mgmt+data", label: "Management + data (recommended)" },
    { value: "all", label: "All, including control frames (ACK/RTS/CTS) – highest bandwidth" }], c.frames);

  const refresh = () => refreshForm(card, r, caps, c);
  card.addEventListener("change", refresh);
  card.addEventListener("input", e => { if (e.target.matches(".r-dwell, .r-custom")) refresh(); });
  $(".r-apply", card).addEventListener("click", () => applyRadio(card, r));
  $(".r-start", card).addEventListener("click", () => action(card, id, "start"));
  $(".r-stop", card).addEventListener("click", () => action(card, id, "stop"));
  $(".r-logs-btn", card).addEventListener("click", () => toggleLogs(card, id));

  if (!r.present) {
    $(".r-absent", card).hidden = false;
    card.classList.add("absent");
    for (const i of card.querySelectorAll(".r-form input, .r-form select, .r-form button:not(.r-logs-btn), .r-start, .r-stop")) i.disabled = true;
  }
  refreshForm(card, r, caps, c, true);
  return card;
}

function refreshForm(card, r, caps, c, initial = false) {
  const id = r.id;
  const mode = picked(card, `${id}-mode`);
  const band = picked(card, `${id}-band`) || c.band;
  const dfs = picked(card, `${id}-dfs`) === "on";
  $(".r-fixed", card).hidden = mode !== "fixed";
  $(".r-hop", card).hidden = mode !== "hop";

  // Channel dropdown for the chosen band and radar setting.
  const sel = $(".r-channel", card);
  const keep = initial ? c.channel : Number(sel.value);
  const list = channelList(caps, band, dfs);
  sel.replaceChildren(...list.map(ch => el("option", {
    value: ch.ch, textContent: `${ch.ch}  (${ch.freq} MHz)${ch.radar ? " · radar" : ""}${ch.no_ir ? " · passive" : ""}`,
    selected: ch.ch === keep })));
  if (!list.length) sel.append(el("option", { textContent: "no usable channels", value: "" }));

  // 80 MHz needs 5 GHz.
  const w80 = card.querySelector(`input[name="${id}-width"][value="80"]`);
  if (w80 && caps.vht["5"]) w80.disabled = mode === "fixed" && band === "2.4";

  // Hop summary.
  const preset = picked(card, `${id}-preset`);
  $(".r-custom-wrap", card).hidden = preset !== "custom";
  const dwell = Number($(".r-dwell", card).value);
  $(".r-dwell-out", card).textContent = dwell;
  if (mode === "hop" && preset) {
    const use = usableHop(caps, preset, parseCustom($(".r-custom", card).value), dfs);
    const cycle = (use.length * dwell / 1000).toFixed(1);
    $(".r-hop-note", card).textContent = use.length
      ? `${use.length} usable channel${use.length > 1 ? "s" : ""} (${use.join(", ")}); one full cycle ≈ ${cycle} s, each channel is watched ${use.length ? Math.round(100 / use.length) : 0}% of the time.`
      : "No usable channels in this set for this adapter (check band support, country and the radar setting).";
  }
}

function readForm(card, r) {
  const id = r.id;
  return {
    name: $(".r-name", card).value.trim(),
    enabled: true,
    mode: picked(card, `${id}-mode`),
    band: picked(card, `${id}-band`) || r.config.band,
    channel: Number($(".r-channel", card).value || r.config.channel),
    width: Number(picked(card, `${id}-width`)),
    preset: picked(card, `${id}-preset`),
    custom: parseCustom($(".r-custom", card).value),
    dwell_ms: Number($(".r-dwell", card).value),
    dfs: picked(card, `${id}-dfs`) === "on",
    frames: picked(card, `${id}-frames`),
  };
}

async function applyRadio(card, r) {
  const msg = $(".r-msg", card);
  say(msg, "Applying… (the radio restarts; the onboard adapter takes ~10 s)");
  try {
    const res = await api(`/api/radio/${r.id}`, { method: "POST", body: JSON.stringify(readForm(card, r)) });
    r.config = res.config;
    $(".r-title", card).textContent = res.config.name || $(".r-title", card).textContent;
    say(msg, "Applied and running.", "ok");
  } catch (e) { say(msg, e.message, "bad"); }
  poll();
}

async function action(card, id, verb) {
  const msg = $(".r-msg", card);
  say(msg, verb === "stop" ? "Stopping…" : "Starting…");
  try { await api(`/api/radio/${id}/${verb}`, { method: "POST" }); say(msg, verb === "stop" ? "Stopped." : "Started.", "ok"); }
  catch (e) { say(msg, e.message, "bad"); }
  poll();
}

async function toggleLogs(card, id) {
  const pre = $(".r-logs", card), btn = $(".r-logs-btn", card);
  if (!pre.hidden) { pre.hidden = true; btn.textContent = "Show log"; return; }
  try { pre.textContent = (await api(`/api/radio/${id}/logs`)).logs || "(no log lines)"; }
  catch (e) { pre.textContent = e.message; }
  pre.hidden = false; btn.textContent = "Hide log";
}

function updateStatus(card, r) {
  const unit = $(".r-unit", card);
  const running = r.unit === "active";
  unit.textContent = !r.present ? "absent" : !r.configured ? "not configured" : r.unit;
  unit.className = "pill r-unit " + (running ? "on" : r.unit === "activating" ? "mid" : "off");
  const s = r.stats;
  $(".r-rate", card).textContent = running && s
    ? `${s.stale ? "stale · " : ""}ch ${s.channel || "?"} · ${s.rx_ps} frames/s heard · ${s.sent_ps} sent/s · ${s.kbps} kbit/s`
    : "";
}

// ------------------------------------------------------------------ global + polling
async function poll() {
  let s;
  try { s = await api("/api/state"); } catch { return; }
  const first = !state;
  state = s;
  if (first) {
    const sel = $("#country");
    const list = s.countries.includes(s.country) ? s.countries : [s.country, ...s.countries];
    sel.replaceChildren(...list.map(c => el("option", { value: c, textContent: c, selected: c === s.country })));
    $("#gre-dest").value = s.gre.dest;
    for (const i of document.querySelectorAll('input[name="transport"]')) i.checked = i.value === (s.gre.transport || "gre");
  }
  $("#reg").textContent = `Radio regulatory domain now: ${s.reg_country || "?"}${s.reg_country === "00" ? " (world default – press Apply global settings)" : ""}`;
  const box = $("#radios");
  const seen = new Set();
  for (const r of s.radios) {
    seen.add(r.id);
    let card = cards[r.id];
    if (!card || card.dataset.present !== String(r.present)) {
      const fresh = buildCard(r);
      fresh.dataset.present = String(r.present);
      card ? card.replaceWith(fresh) : box.append(fresh);
      card = cards[r.id] = fresh;
    }
    updateStatus(card, r);
  }
  for (const id of Object.keys(cards)) if (!seen.has(id)) { cards[id].remove(); delete cards[id]; }
  if (!s.radios.length) box.replaceChildren(el("p", { className: "card", textContent: "No Wi-Fi adapters found." }));
}

function fmtUptime(s) {
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? `${d}d ${h}h` : `${h}h ${m}m`;
}

async function pollHealth() {
  let h;
  try { h = await api("/api/health"); } catch { return; }
  const box = $("#health");
  const row = (k, v, cls = "") => el("div", { className: "h-row " + cls }, el("span", { textContent: k }), el("b", { textContent: v }));
  const t = h.temp_c, warn = t >= 80 ? "bad" : t >= 70 ? "mid" : "";
  const flags = h.throttled ? h.throttled.flags : [];
  const now = flags.filter(f => f.endsWith("now"));
  box.replaceChildren(
    el("div", { className: "h-title", textContent: h.model.replace("Raspberry Pi", "Pi") }),
    row("Temp", t == null ? "?" : `${t} °C`, warn),
    row("CPU", h.cpu_percent == null ? "?" : `${h.cpu_percent}%`),
    row("Memory", `${h.memory.used_mb} / ${h.memory.total_mb} MB`),
    row("SD free", `${h.disk.free_gb} / ${h.disk.total_gb} GB`, h.disk.percent > 90 ? "bad" : ""),
    row("Power", `${h.power.estimated ? "≈ " : ""}${h.power.watts} W${h.power.estimated ? " est." : ""}`),
    row("USB Wi-Fi", `${h.usb.adapters} (≈${h.usb.est_amps} / ${h.usb.budget_amps} A)`, h.usb.over_budget ? "bad" : ""),
    row("Supply", now.length ? now.join(", ") : flags.length ? "OK now (issue earlier)" : "OK", now.length ? "bad" : flags.length ? "mid" : ""),
    row("Uptime", fmtUptime(h.uptime_s)),
  );
  box.title = (h.power.estimated ? "Pi 4 has no power sensor: power is an estimate (board + USB adapters). " : "")
    + (h.core_volts ? `Core ${h.core_volts} V. ` : "") + (flags.length ? "Flags: " + flags.join(", ") : "");
}

async function saveGlobal() {
  const msg = $("#global-msg");
  say(msg, "Applying… (enabled radios restart)");
  try {
    const r = await api("/api/global", { method: "POST",
      body: JSON.stringify({ country: $("#country").value, gre_dest: $("#gre-dest").value.trim(),
                             transport: (document.querySelector('input[name="transport"]:checked') || {}).value || "gre" }) });
    say(msg, r.ok ? "Applied." : "Saved with errors: " + r.errors.join("; "), r.ok ? "ok" : "bad");
  } catch (e) { say(msg, e.message, "bad"); }
  poll();
}

async function restartAll() {
  const msg = $("#global-msg");
  say(msg, "Restarting radios…");
  try { const r = await api("/api/restart-all", { method: "POST" }); say(msg, r.ok ? "Restarted." : r.errors.join("; "), r.ok ? "ok" : "bad"); }
  catch (e) { say(msg, e.message, "bad"); }
  poll();
}

async function importConfig(file) {
  const msg = $("#global-msg");
  try {
    const body = JSON.parse(await file.text());
    if (!confirm("Replace the current configuration with this file? Radios restart.")) return;
    const r = await api("/api/import", { method: "POST", body: JSON.stringify(body) });
    say(msg, r.ok ? "Imported and applied." : "Imported with errors: " + r.errors.join("; "), r.ok ? "ok" : "bad");
    for (const id of Object.keys(cards)) { cards[id].remove(); delete cards[id]; }
    state = null;
  } catch (e) { say(msg, "Import failed: " + e.message, "bad"); }
  poll();
}

document.addEventListener("DOMContentLoaded", () => {
  $("#save-global").addEventListener("click", saveGlobal);
  $("#restart-all").addEventListener("click", restartAll);
  $("#export").addEventListener("click", () => { location.href = "/api/export"; });
  $("#import").addEventListener("change", e => { if (e.target.files[0]) importConfig(e.target.files[0]); e.target.value = ""; });
  $("#logout").addEventListener("click", async () => {
    await fetch("/logout", { method: "POST", headers: { "X-WifiGre": "1" }, credentials: "same-origin" });
    location.href = "/login";
  });
  const dlg = $("#pw-dialog");
  $("#password").addEventListener("click", () => { say($("#pw-msg"), ""); $("#pw-form").reset(); dlg.showModal(); });
  $("#pw-save").addEventListener("click", async e => {
    e.preventDefault();
    try {
      await api("/api/password", { method: "POST",
        body: JSON.stringify({ current: $("#pw-current").value, new: $("#pw-new").value }) });
      dlg.close(); say($("#global-msg"), "Password changed.", "ok");
    } catch (err) { say($("#pw-msg"), err.message, "bad"); }
  });
  poll(); pollHealth();
  setInterval(poll, 3000);
  setInterval(pollHealth, 5000);
});
