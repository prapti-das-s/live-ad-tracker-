"use strict";
// Reads data/report.md and data/suggested_schedule.json and draws the dashboard.
// No libraries, no build step.

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

// Escape text before putting it in the page (ad text could contain HTML).
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
// Turn **bold** into <strong> (after escaping).
function inline(s) { return esc(s).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>"); }

// Split a markdown table row into cells.
function cells(line) { return line.split("|").slice(1, -1).map(c => c.trim()); }

// Read report.md into plain objects.
function parseReport(md) {
  const generated = (md.match(/^Generated: (.*)$/m) || [])[1] || "";
  const sections = [];
  let cur = null;
  for (const line of md.split("\n")) {
    if (line.startsWith("## ")) { cur = { title: line.slice(3).trim(), lines: [] }; sections.push(cur); }
    else if (cur) cur.lines.push(line);
  }
  const competitors = [];
  let timing = [];
  for (const s of sections) {
    if (s.title === "Timing (inferred)") { timing = s.lines; continue; }
    const c = { name: s.title, empty: s.lines.some(l => l.includes("No ads tracked yet")), stats: {}, weekdays: [], topAds: [] };
    let mode = "", header = false;
    for (const l of s.lines) {
      const bullet = l.match(/^- (.+?): (.+)$/);
      if (bullet) { c.stats[bullet[1]] = bullet[2]; continue; }
      if (l.startsWith("**")) { mode = l.includes("weekday") ? "weekday" : "top"; header = false; continue; }
      if (!l.startsWith("|") || l.startsWith("|---")) continue;
      if (!header) { header = true; continue; }  // skip the table's header row
      const r = cells(l);
      if (mode === "weekday") c.weekdays.push({ day: r[0], n: Number(r[1]) || 0 });
      if (mode === "top") c.topAds.push({ id: r[0], days: r[1], status: r[2], headline: r[3], text: r[4] });
    }
    competitors.push(c);
  }
  return { generated, competitors, timing };
}

function statBox(label, value) { return `<div class="stat"><b>${esc(value ?? "-")}</b><span>${esc(label)}</span></div>`; }

function competitorCard(c) {
  if (c.empty) return `<section class="card"><h2>${esc(c.name)}</h2><p class="empty">No ads tracked yet.</p></section>`;
  const max = Math.max(1, ...c.weekdays.map(d => d.n));
  const bars = c.weekdays.map(d =>
    `<div class="bar-col"><span class="bar-count">${d.n}</span><div class="bar" style="height:${Math.round(d.n / max * 100)}%"></div></div>`).join("");
  const labels = c.weekdays.map(d => `<span class="bar-label">${esc(d.day)}</span>`).join("");
  const rows = c.topAds.map(a =>
    `<tr><td>${esc(a.id)}</td><td>${esc(a.days)}</td><td><span class="pill ${esc(a.status)}">${esc(a.status)}</span></td><td>${esc(a.headline)}</td><td>${esc(a.text)}</td></tr>`).join("");
  const s = c.stats;
  return `<section class="card">
    <h2>${esc(c.name)}</h2>
    <div class="stats">
      ${statBox("Active ads", s["Active ads"])}
      ${statBox("Median longevity (days)", s["Median ad longevity (days)"])}
      ${statBox("Longest running (days)", s["Longest running ad (days)"])}
      ${statBox("Creative groups", (s["Creative groups"] || "").split(" ")[0])}
    </div>
    <p class="schedule-note">${esc(((s["Creative groups"] || "").match(/\((.*)\)/) || ["", ""])[1].replace(/^l/, "L"))}</p>
    <h4>Launches by weekday</h4>
    <div class="bars" role="img" aria-label="Launches by weekday">${bars}</div>
    <div class="labels">${labels}</div>
    <h4>Top surviving ads</h4>
    <div class="table-wrap"><table>
      <thead><tr><th>Ad ID</th><th>Days</th><th>Status</th><th>Headline</th><th>Text</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>
  </section>`;
}

// "Timing (inferred)": first paragraph is the disclaimer, shown in a highlighted box.
function timingCard(lines) {
  let html = "", list = [], first = true;
  const flush = () => { if (list.length) { html += `<ul>${list.map(i => `<li>${inline(i)}</li>`).join("")}</ul>`; list = []; } };
  for (const l of lines) {
    if (!l.trim()) { flush(); continue; }
    if (l.startsWith("- ")) { list.push(l.slice(2)); continue; }
    flush();
    if (l.startsWith("**")) html += `<h4>${inline(l.replace(/\*\*/g, ""))}</h4>`;
    else if (first) { html += `<p class="disclaimer">${inline(l)}</p>`; first = false; }
    else html += `<p class="schedule-note">${inline(l)}</p>`;
  }
  flush();
  return `<section class="card"><h2>Timing (inferred)</h2>${html}</section>`;
}

function schedulePanel(sc) {
  const d = sc.recommended_days || {}, h = sc.recommended_hours || {};
  const days = d.status === "ok" && d.days.length
    ? `<div class="chips">${d.days.map(x => `<span class="chip">${esc(x.day)} <small>${x.launches} launches seen</small></span>`).join("")}</div>`
    : `<p class="notice">Days: not enough data yet.</p>`;
  const hours = h.status === "ok" && h.hours.length
    ? `<div class="chips">${h.hours.map(x => `<span class="chip">${esc(x.hour)} <small>${x.launches} launches seen</small></span>`).join("")}</div>`
    : `<p class="notice">Hours: not enough data yet. ${h.hours_prior ?? 0} hour-level launches seen so far; an hour is only suggested after at least ${sc.min_launches_per_hour} launches in that hour.</p>`;
  return `<section class="card">
    <h2>Suggested launch schedule</h2>
    <h4>Best days to launch</h4>${days}
    <h4>Best hours to launch</h4>${hours}
    <p class="schedule-note">Times are in ${esc(sc.timezone)}. Based on when competitors launch most.</p>
  </section>`;
}

function lastUpdated(sc, report) {
  const iso = sc && sc.generated_at;
  if (iso) {
    return new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kolkata" }) + " IST";
  }
  return report.generated || "unknown";
}

async function load() {
  const app = document.getElementById("app");
  try {
    const [mdRes, scRes] = await Promise.all([
      fetch("data/report.md", { cache: "no-store" }),
      fetch("data/suggested_schedule.json", { cache: "no-store" })]);
    if (!mdRes.ok || !scRes.ok) throw new Error("data files not found");
    const report = parseReport(await mdRes.text());
    const sc = await scRes.json();
    document.getElementById("updated").textContent = lastUpdated(sc, report);
    app.innerHTML = schedulePanel(sc)
      + `<div class="grid">${report.competitors.map(competitorCard).join("")}</div>`
      + timingCard(report.timing);
  } catch (err) {
    app.innerHTML = `<p class="notice">Could not load the data files (${esc(err.message)}). If you opened index.html directly from your computer, run <code>python -m http.server</code> inside the dashboard folder and open http://localhost:8000.</p>`;
    document.getElementById("updated").textContent = "unknown";
  }
}

if (typeof document !== "undefined") load();
if (typeof module !== "undefined") module.exports = { parseReport };
