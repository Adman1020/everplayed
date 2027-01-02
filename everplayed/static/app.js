// Everplayed's page. Plain JavaScript, no build step.
const page = document.getElementById("page"), header = document.querySelector("header"), tip = document.getElementById("tip");

// ---- small helpers ----
class Safe extends String {}
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const put = v => Array.isArray(v) ? v.map(put).join("") : v instanceof Safe ? v : v === false ? "" : esc(v);
/** Template whose values are escaped unless they are html`` themselves. */
const html = (parts, ...values) => new Safe(parts.reduce((out, p, i) => out + put(values[i - 1]) + p));
const link = (path, params = {}) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null));
  return "#/" + path + (q.size ? "?" + q : "");
};

async function api(path, options = {}) {
  if (options.body && !(options.body instanceof FormData)) {
    options.body = JSON.stringify(options.body);
    options.headers = { "Content-Type": "application/json" };
  }
  let r;
  try { r = await fetch("/api/" + path, options); } catch { throw new Error("Can't reach Everplayed. Is it running?"); }
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && !["login", "session"].includes(path)) { door(); throw new Error("Sign in first."); }
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Check what you entered and try again.");
  return data;
}
const post = (path, body) => api(path, { method: "POST", body });
const get = (path, params = {}) => api(path + link("", params).slice(2));

const num = n => Number(n).toLocaleString();
const count = (n, one, many = one + "s") => `${num(n)} ${n === 1 ? one : many}`;
const date = (s, o = { day: "numeric", month: "short", year: "numeric" }) => new Date(s * 1000).toLocaleDateString(undefined, o);
const clock = s => new Date(s * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
const moment = s => `${date(s)}, ${clock(s)}`;
const dayName = s => {
  const d = new Date(s * 1000).toDateString(), now = new Date();
  if (d === now.toDateString()) return "Today";
  if (d === new Date(now - 864e5).toDateString()) return "Yesterday";
  return date(s, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
};
const ep = p => p.season == null || p.episode == null ? "" : `S${p.season} E${p.episode}`;

const art = (image, name, tall) => html`<div class="art ${tall ? "tall" : ""}" aria-hidden="true">${
  image ? html`<img src="${image}" alt="" loading="lazy">` : [...(name || "?")][0].toUpperCase()}</div>`;
// A picture that won't load falls back to a plain tile.
page.addEventListener("error", e => { if (e.target.tagName === "IMG") e.target.remove(); }, true);

const seg = (items, current, href, label) => html`<div class="seg" role="group" aria-label="${label}">${items.map(([id, text]) =>
  html`<a href="${href(id)}" ${id === current ? new Safe('aria-current="true"') : ""}>${text}</a>`)}</div>`;

// ---- pieces ----
function playRow(p, { showDate = false, artist = true, undate = false } = {}) {
  const [name, line] = p.kind === "track"
    ? [html`<a href="${link("item", { id: p.item_id })}">${p.title}</a>`,
       html`${artist ? html`<a href="${link("artist", { name: p.artist })}">${p.artist}</a>` : p.album}`]
    : p.kind === "movie" ? [html`<a href="${link("item", { id: p.item_id })}">${p.title}</a>`, html`${p.year || "Film"}`]
    : [html`<a href="${link("show", { id: p.show_id })}">${p.show}</a>`,
       html`<a href="${link("item", { id: p.item_id })}">${[ep(p), p.title].filter(Boolean).join(" · ")}</a>`];
  return html`<li>${art(p.image, p.kind === "episode" ? p.show : p.title, p.kind !== "track")}
    <div class="what"><span>${name}</span><span class="soft small">${line}</span></div>
    ${p.undated ? html`<span class="soft small">Date unknown</span>`
      : html`<time datetime="${new Date(p.played_at * 1000).toISOString()}">${showDate ? moment(p.played_at) : clock(p.played_at)}</time>`}
    ${undate && !p.undated && html`<button data-undate="${p.id}" title="Keep it as watched, but forget when">Date is wrong</button>`}
    <button data-remove="${p.id}" aria-label="Remove this play of ${p.title}" title="Remove this play">✕</button></li>`;
}

/** Fills `box` with plays, page by page. */
async function playList(box, params, { days = true, limit = 50, ...row } = {}) {
  let before = null, last = null;
  box.innerHTML = html`<div></div><button class="more" hidden>Show more</button>`;
  const [list, more] = box.children;
  const load = async () => {
    more.disabled = true;
    const got = await get("history", { ...params, limit, before });
    let out = "", open = false;
    for (const p of got.plays) {
      const day = days ? dayName(p.played_at) : "";
      if (!open || day !== last) {
        out += (open ? "</ul>" : "") + (days && day !== last ? html`<h2 class="day">${day}</h2>` : "") + `<ul class="plays">`;
        open = true; last = day;
      }
      out += playRow(p, { showDate: !days, ...row });
    }
    list.insertAdjacentHTML("beforeend", out + (open ? "</ul>" : ""));
    before = got.next;
    more.hidden = !before; more.disabled = false;
    return got.plays.length;
  };
  more.onclick = () => load().catch(fail);
  return load();
}
page.addEventListener("click", async e => {
  const b = e.target.closest("[data-undate]");
  if (!b || !confirm("Keep this as watched, but on an unknown date?")) return;
  try { await post(`plays/${b.dataset.undate}/undate`); route(); } catch (err) { alert(err.message); }
});
page.addEventListener("click", async e => {
  const b = e.target.closest("[data-remove]");
  if (!b || !confirm("Remove this play from your history?")) return;
  try { await api("plays/" + b.dataset.remove, { method: "DELETE" }); b.closest("li").remove(); } catch (err) { alert(err.message); }
});

const RANK = {
  artist: { label: "Artists", href: r => link("artist", { name: r.name }), sub: () => "" },
  album: { label: "Albums", href: r => link("album", { name: r.name, artist: r.artist }), sub: r => r.artist },
  track: { label: "Tracks", href: r => link("item", { id: r.item_id }), sub: r => r.artist },
  movie: { label: "Films", href: r => link("item", { id: r.item_id }), sub: r => r.year || "" },
  show: { label: "TV shows", href: r => link("show", { id: r.show_id }), sub: () => "" },
};
function ranking(rows, by) {
  if (!rows.length) return html`<p class="soft">Nothing here for this period.</p>`;
  const most = rows[0].plays, k = RANK[by];
  return html`<ol class="rank">${rows.map((r, i) => html`<li><span class="n">${i + 1}</span>${art(r.image, r.name, by === "movie" || by === "show")}
    <div class="what"><a href="${k.href(r)}">${r.name}</a><span class="soft small">${k.sub(r)}</span></div>
    <div class="meter" title="${count(r.plays, "play")}"><span><i style="width:${(r.plays / most * 100).toFixed(1)}%"></i></span>${num(r.plays)}</div></li>`)}</ol>`;
}

const pointName = (d, long) => {
  const [y, m, day] = d.split("-").map(Number), t = new Date(y, (m || 1) - 1, day || 1);
  return !m ? d : t.toLocaleDateString(undefined, day ? { day: "numeric", month: "short", ...(long && { year: "numeric" }) }
    : { month: "short", year: "numeric" });
};
/** Columns of plays over time: hover or tab for values, table underneath. */
function chart(box, points, noun = "play", href = null) {
  if (!points.length) { box.innerHTML = html`<p class="soft">No plays in this period.</p>`; return; }
  box.innerHTML = html`<div class="chart"></div><details><summary>Show as a table</summary><div class="scroll"><table>
    <thead><tr><th>When</th><th>${noun[0].toUpperCase() + noun.slice(1)}s</th></tr></thead><tbody>${[...points].reverse().map(p =>
      html`<tr><td>${pointName(p.date, true)}</td><td>${num(p.plays)}</td></tr>`)}</tbody></table></div></details>`;
  const plot = box.firstElementChild, H = 210, top = 10, foot = 24;
  const max = Math.max(...points.map(p => p.plays), 1);
  const unit = 10 ** Math.floor(Math.log10(max)), step = Math.max(1, [0.25, 0.5, 1, 2.5].map(s => s * unit).find(s => max / s <= 4 && s % 1 === 0) || Math.ceil(max / 4));
  const ceil = Math.ceil(max / step) * step, y = v => top + (H - top - foot) * (1 - v / ceil);
  const draw = () => {
    const W = plot.clientWidth;
    if (!W) return;
    const left = 12 + String(num(ceil)).length * 7, slot = (W - left) / points.length;
    const w = Math.min(24, Math.max(1, slot - 2)), r = Math.min(4, w / 2);
    let out = "";
    for (let v = 0; v <= ceil; v += step)
      out += `<line class="grid" x1="${left}" x2="${W}" y1="${y(v)}" y2="${y(v)}"/><text x="${left - 8}" y="${y(v) + 4}" text-anchor="end">${num(v)}</text>`;
    const every = Math.ceil(76 / slot);
    points.forEach((p, i) => {
      const x = left + i * slot + (slot - w) / 2, h = y(0) - y(p.plays), c = Math.min(r, h), name = pointName(p.date, true);
      const open = href && p.plays ? `a href="${esc(href(p))}"` : `g tabindex="0" role="img"`;
      out += `<${open} aria-label="${esc(name)}: ${count(p.plays, noun)}" data-tip="${esc(name)}: ${count(p.plays, noun)}">
        <rect class="hit" x="${left + i * slot}" y="${top}" width="${slot}" height="${H - top - foot}"/>
        ${h ? `<path class="col" d="M${x} ${y(0)}v${-(h - c)}q0 ${-c} ${c} ${-c}h${w - 2 * c}q${c} 0 ${c} ${c}v${h - c}z"/>` : ""}</${open[0]}>`;
      if (i % every === 0 && left + i * slot + 60 <= W)
        out += `<text x="${left + i * slot}" y="${H - 6}">${esc(pointName(p.date))}</text>`;
    });
    plot.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="group" aria-label="${esc(noun)}s over time">${out}</svg>`;
  };
  draw();
  new ResizeObserver(draw).observe(plot);
}
const showTip = e => {
  const g = e.target.closest?.("[data-tip]");
  tip.hidden = !g;
  if (!g) return;
  tip.textContent = g.dataset.tip;
  const b = g.getBoundingClientRect(), w = tip.offsetWidth;
  tip.style.left = Math.max(8, Math.min(innerWidth - w - 8, b.left + b.width / 2 - w / 2)) + "px";
  tip.style.top = Math.max(8, b.top - 30) + "px";
};
for (const t of ["pointerover", "pointerdown", "focusin"]) document.addEventListener(t, showTip);
addEventListener("scroll", () => { tip.hidden = true; }, { passive: true });

/** "2025", "April 2025" or "Saturday 12 April 2025", from a year, month or day. */
const periodName = v => {
  const [y, m, d] = v.split("-").map(Number);
  return !m ? v : new Date(y, m - 1, d || 1).toLocaleDateString(undefined, d ? { weekday: "long", day: "numeric", month: "long", year: "numeric" } : { month: "long", year: "numeric" });
};
/** The year, month or day before or after. */
const beside = (v, step) => {
  const [y, m, d] = v.split("-").map(Number), t = m ? new Date(y, m - 1 + (d ? 0 : step), d ? d + step : 1) : new Date(y + step, 0, 1);
  return [t.getFullYear(), m && two(t.getMonth() + 1), d && two(t.getDate())].filter(Boolean).join("-");
};
const PERIODS = [["", "All time"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["365", "Last 12 months"]];
const thisYear = new Date().getFullYear();
/** Period menu value to API dates. */
const two = n => String(n).padStart(2, "0");
const span = v => !v ? {} : v.length === 4 ? { from: `${v}-01-01`, to: `${v}-12-31` }
  : v.length === 7 ? { from: `${v}-01`, to: `${v}-${two(new Date(+v.slice(0, 4), +v.slice(5), 0).getDate())}` }
  : v.length === 10 ? { from: v, to: v }
  : { from: Math.floor(new Date().setHours(0, 0, 0, 0) / 1000) - (v - 1) * 86400 };
const periodMenu = (value, first) => {
  const years = [];
  for (let y = thisYear; y >= (first ? new Date(first * 1000).getFullYear() : thisYear); y--) years.push([String(y), String(y)]);
  if (value && ![...PERIODS, ...years].some(([v]) => v === value)) years.unshift([value, periodName(value)]);
  return html`<select id="period" aria-label="Period">${[...PERIODS, ...years].map(([v, t]) =>
    html`<option value="${v}" ${v === value ? new Safe("selected") : ""}>${t}</option>`)}</select>`;
};

/** Any one play of something, for its name and picture. */
const onePlay = async filter => (await get("history", { ...filter, limit: 1 })).plays[0] || (await get("history", { ...filter, limit: 1, undated: true })).plays[0];

/** Page for one artist, album, show, film or track. */
async function thing({ title, sub, image, credit, tall, filter, noun, lists, row }, q) {
  const [all, now] = await Promise.all([get("totals", filter), get("totals", { ...filter, ...span(q.period) })]);
  if (!all.plays) { page.innerHTML = html`<h1>${title}</h1><p class="soft">You have no plays of this.</p>`; return; }
  page.innerHTML = html`<div class="hero">${art(image, title, tall)}<div><h1>${title}</h1><p class="soft">${sub}</p>${credit && html`<p class="soft small">Picture: ${credit.url ? html`<a href="${credit.url}" target="_blank" rel="noopener">${credit.name}</a>` : credit.name}</p>`}</div></div>
    <dl class="facts"><div><dt>${noun[1]}</dt><dd>${num(all.plays)}</dd></div>
      ${all.first && html`<div><dt>First ${noun[0]}</dt><dd>${date(all.first)}</dd></div><div><dt>Last ${noun[0]}</dt><dd>${date(all.last)}</dd></div>`}
      ${all.undated > 0 && html`<div><dt>Date unknown</dt><dd>${num(all.undated)}</dd></div>`}</dl>
    <div class="bar"><h2 style="margin:0;flex:1">Over time</h2>${periodMenu(q.period || "", all.first)}</div>
    <div id="chart"></div><div class="two" id="lists"></div><h2>${count(now.plays - (q.period ? 0 : all.undated), "play")}</h2><div id="plays"></div>
    ${!q.period && all.undated > 0 && html`<h2>Watched, date unknown</h2><div id="undated"></div>`}`;
  document.getElementById("period").onchange = e => { location.hash = link(q.path, { ...q, path: "", period: e.target.value }); };
  const when = { ...filter, ...span(q.period) };
  chart(document.getElementById("chart"), (await get("timeline", when)).points);
  document.getElementById("lists").innerHTML = html`${await Promise.all((lists || []).map(async by =>
    html`<section><h2>${RANK[by].label}</h2>${ranking((await get("top/" + by, { ...when, limit: 10 })).filter(r => r.name), by)}</section>`))}`;
  await playList(document.getElementById("plays"), when, { days: false, limit: 25, ...row });
  const undated = document.getElementById("undated");
  if (undated) await playList(undated, { ...filter, undated: true }, { days: false, limit: 25, ...row });
}

/** The year and month menus on the history page, with arrows either side once one is chosen. */
function when(on, all, type) {
  const now = new Date(), today = `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`, first = all.first ? new Date(all.first * 1000).getFullYear() : thisYear;
  const years = [], year = on.slice(0, 4), pick = (v, is) => is ? new Safe("selected") : "";
  for (let y = thisYear; y >= first; y--) years.push(String(y));
  if (on && !years.includes(year)) years.push(year);
  const arrow = (step, mark, text) => {
    const to = beside(on, step), past = step < 0 ? +to.slice(0, 4) >= first : to <= today.slice(0, to.length);
    return past ? html`<a class="button" href="${link("", { type, on: to })}" aria-label="${text}: ${periodName(to)}" title="${periodName(to)}">${mark}</a>` : html`<button disabled aria-label="${text}">${mark}</button>`;
  };
  return html`<div class="when" role="group" aria-label="Date">${on && arrow(-1, "‹", "Earlier")}<select id="year" aria-label="Year"><option value="">Any date</option>${years.map(y =>
      html`<option ${pick(y, y === year)}>${y}</option>`)}</select><select id="month" aria-label="Month" ${on ? "" : new Safe("hidden")}><option value="">All months</option>${[...Array(12).keys()].map(m => {
      const v = two(m + 1);
      return html`<option value="-${v}" ${pick(v, v === on.slice(5, 7))} ${`${year}-${v}` > today.slice(0, 7) ? new Safe("disabled") : ""}>${new Date(2023, m, 1).toLocaleDateString(undefined, { month: "long" })}</option>`;
    })}</select>${on && arrow(1, "›", "Later")}</div>`;
}

// ---- pages ----
const pages = {
  async ""(q) {
    const on = /^\d{4}(-\d\d){0,2}$/.test(q.on || "") ? q.on : "";
    const [all, s, some] = await Promise.all([get("totals"), get("status"), on && get("totals", span(on))]), t = some || all;
    if (!all.plays && !SOURCES.some(([k]) => s[k].connected)) {
      page.innerHTML = html`<div class="hero"><div><h1>Nothing recorded yet</h1><p class="soft">Connect Spotify, Plex, Jellyfin or Emby and your plays will appear here by themselves. You can also bring in your older history.</p>
        <a class="button" href="#/settings">Connect a service</a></div></div>`;
      return;
    }
    page.innerHTML = html`${notices(s)}<div class="bar">${seg([["", "All"], ["music", "Music"], ["movie", "Films"], ["tv", "TV"]], q.type || "",
      type => link("", { type, on }), "Type")}${when(on, all, q.type)}</div>${on && html`<h1 class="${on.length === 10 ? "on oneday" : "on"}">${periodName(on)}</h1>`}
      <dl class="facts"><div><dt>Tracks played</dt><dd>${num(t.music)}</dd></div><div><dt>Films watched</dt><dd>${num(t.movie)}</dd></div>
      <div><dt>Episodes watched</dt><dd>${num(t.tv)}</dd></div>${!on && t.first && html`<div><dt>Since</dt><dd>${date(t.first)}</dd></div>`}</dl>
      ${!on && t.undated > 0 && ["", "movie", "tv"].includes(q.type || "") && html`<p class="soft small">Includes ${num(t.undated)} films and episodes <a href="${link("undated")}">watched on an unknown date</a>.</p>`}
      ${on.length === 4 && t.plays > 0 && html`<p class="small"><a class="button" href="${link("insights", { type: q.type, period: on })}">Insights for ${on}</a></p>`}<div id="plays"></div>`;
    const go = v => { location.hash = link("", { type: q.type, on: v }); }, year = document.getElementById("year"), month = document.getElementById("month");
    year.onchange = () => go(year.value);
    month.onchange = () => go(year.value + month.value);
    const box = document.getElementById("plays");
    if (!await playList(box, { type: q.type, ...span(on) })) box.innerHTML = on ? html`<p class="soft">Nothing ${{ music: "listened to", movie: "watched", tv: "watched" }[q.type] || "played"} then.</p>` : html`<p class="soft">No plays yet. New ones appear a few minutes after you finish them.</p>`;
  },

  async undated() {
    page.innerHTML = html`<h1>Watched, date unknown</h1><p class="soft">You've seen these, but nothing says when. They count in your all-time totals and rankings, and not in any day, month or year. If a service later gives the date, it's filled in.</p><div id="plays"></div>`;
    const box = document.getElementById("plays");
    if (!await playList(box, { undated: true }, { days: false })) box.innerHTML = html`<p class="soft">There are none.</p>`;
  },

  async top(q, by = "artist") {
    if (!RANK[by]) by = "artist";
    const t = await get("totals"), rows = await get("top/" + by, { ...span(q.period), limit: q.limit || 50 });
    page.innerHTML = html`<div class="bar">${seg(Object.entries(RANK).map(([k, v]) => [k, v.label]), by,
      k => link("top/" + k, { period: q.period }), "What to rank")}${periodMenu(q.period || "", t.first)}</div>${ranking(rows, by)}
      ${rows.length >= (q.limit || 50) && rows.length < 500 && html`<p></p><a class="button" href="${link("top/" + by, { period: q.period, limit: 500 })}">Show more</a>`}`;
    document.getElementById("period").onchange = e => { location.hash = link("top/" + by, { period: e.target.value }); };
  },

  /** Kept in its own file, and only fetched when it's opened. */
  async insights(q) {
    const { insights } = await import("./insights.js" + new URL(import.meta.url).search);
    await insights(q, { page, html, Safe, link, get, num, count, date, art, seg, span, periodMenu, chart, pointName });
  },

  async artist(q) {
    const filter = { artist: q.name, type: "music" }, [best] = await get("top/artist", { artist: q.name, limit: 1 });
    await thing({ title: best?.name || q.name, sub: "Artist", image: best?.image, credit: best?.image_credit, filter, noun: ["listen", "Listens"],
      lists: ["track", "album"], row: { artist: false } }, q);
  },
  async album(q) {
    const filter = { album: q.name, artist: q.artist, type: "music" }, [best] = await get("top/album", { album: q.name, artist: q.artist, limit: 1 });
    await thing({ title: q.name, sub: html`Album by <a href="${link("artist", { name: q.artist })}">${q.artist}</a>`, image: best?.image, credit: best?.image_credit, filter,
      noun: ["listen", "Listens"], lists: ["track"], row: { artist: false } }, q);
  },
  async show(q) {
    const filter = { show_id: q.id }, p = await onePlay(filter);
    await thing({ title: p?.show || "TV show", sub: "TV show", image: p?.image, credit: p?.image_credit, tall: true, filter, noun: ["watched", "Episodes watched"] }, q);
  },
  async item(q) {
    const filter = { item_id: q.id }, p = await onePlay(filter);
    if (!p) throw new Error("That isn't in your history.");
    const sub = p.kind === "track" ? html`Track by <a href="${link("artist", { name: p.artist })}">${p.artist}</a>${p.album && html`, from <a href="${link("album", { name: p.album, artist: p.artist })}">${p.album}</a>`}`
      : p.kind === "movie" ? `Film${p.year ? `, ${p.year}` : ""}` : html`${ep(p)} of <a href="${link("show", { id: p.show_id })}">${p.show}</a>`;
    await thing({ title: p.title, sub, image: p.image, credit: p.image_credit, tall: p.kind !== "track", filter,
      noun: p.kind === "track" ? ["listen", "Listens"] : ["watched", "Times watched"], row: { undate: p.kind !== "track" } }, q);
  },

  async search(q) {
    document.querySelector("#find input").value = q.q || "";
    const found = q.q ? await get("search", { q: q.q }) : {};
    const hrefs = { artists: RANK.artist, albums: RANK.album, tracks: RANK.track, shows: RANK.show, movies: RANK.movie,
      episodes: { label: "Episodes", href: r => link("item", { id: r.item_id }), sub: r => `${r.show} ${ep(r)}` } };
    const groups = Object.entries(found).filter(([, rows]) => rows.length);
    page.innerHTML = html`<h1>Results for “${q.q}”</h1>${groups.length ? html`<div class="two">${groups.map(([k, rows]) => html`<section><h2>${hrefs[k].label}</h2>
      <ul class="plays">${rows.map(r => html`<li><div class="what"><a href="${hrefs[k].href(r)}">${r.name}</a><span class="soft small">${hrefs[k].sub(r)}</span></div>
      <time>${count(r.plays, "play")}${r.last ? `, last ${date(r.last)}` : ", date unknown"}</time></li>`)}</ul></section>`)}</div>` : html`<p class="soft">Nothing in your history matches that.</p>`}`;
  },

  settings,
};

const SOURCES = [["spotify", "Spotify isn't"], ["plex", "Plex isn't"], ["plex_account", "Your Plex account history isn't"], ["plex_shared", "Some shared Plex servers aren't"], ["jellyfin", "Jellyfin isn't"], ["emby", "Emby isn't"],
  ["listenbrainz", "ListenBrainz isn't"], ["simkl", "Simkl isn't"]];
const notices = s => html`${Object.entries(s.cloud).map(([, c]) => c.connected && c.error && html`<p class="notice"><strong>Backups to ${c.label} have stopped.</strong> ${c.error} <a href="#/settings">Open settings</a></p>`)}${SOURCES.map(([k, name]) => s[k].connected && (s[k].error
  ? html`<p class="notice"><strong>${name} being recorded.</strong> ${s[k].error} Since ${moment(s[k].failing_since)}. <a href="#/settings">Open settings</a></p>`
  : s[k].renew_soon && html`<p class="notice"><strong>Sign in to Spotify again before ${date(s[k].sign_in_ends)}.</strong> Spotify ends every sign-in after 180 days. <a href="#/settings">Open settings</a></p>`))}`;

// ---- installing as an app ----
let install = null;  // Chrome's offer to install, kept until the person asks for it
const installed = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone;
const showInstall = () => {
  const box = document.getElementById("install");
  if (!box) return;
  box.innerHTML = installed() ? html`<p class="soft">You're using the app.</p>`
    : install ? html`<p class="soft">Puts Everplayed on your home screen and opens it like any other app.</p><button class="go">Install Everplayed</button>`
    : !isSecureContext ? html`<p class="soft">Browsers only install apps from an https address, and this one is http. Open Everplayed through https, such as a reverse proxy or Tailscale, and an install button appears here. <a href="https://github.com/Adman1020/everplayed#install-as-an-app" target="_blank" rel="noopener">How to do this</a></p>`
    : html`<p class="soft">In Chrome, open the ⋮ menu and choose “Add to Home screen”, then “Install”. On an iPhone, use Share, then “Add to Home Screen”. If you've already installed it, open it from there.</p>`;
  const b = box.querySelector("button");
  if (b) b.onclick = async () => { const offer = install; install = null; await offer.prompt(); await offer.userChoice; showInstall(); };
};
addEventListener("beforeinstallprompt", e => { e.preventDefault(); install = e; showInstall(); });
addEventListener("appinstalled", () => { install = null; showInstall(); });
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

// ---- settings ----
const out = (url, text) => html`<a href="${url}" target="_blank" rel="noopener">${text}</a>`;
/** How to make your own app with each cloud service. */
const CLOUD = {
  google: { id: "Web app link", button: "Connect Google Drive", steps: [
    html`On a computer, open ${out("https://script.google.com/home/projects/create", "a new Google script")} and name it Everplayed.`,
    html`Replace everything in <strong>Code.gs</strong> with this:<textarea readonly rows="4" aria-label="Code.gs"></textarea><button type="button" data-copy>Copy</button>`,
    html`Open Project Settings (the cog) and tick <strong>Show "appsscript.json" manifest file in editor</strong>. Go back to the editor, open that file and replace everything in it with this:<textarea readonly rows="4" aria-label="appsscript.json"></textarea><button type="button" data-copy>Copy</button>`,
    "Save both files. Press Deploy, then New deployment. Next to “Select type”, press the cog and choose Web app. Set “Execute as” to Me and “Who has access” to Anyone, then press Deploy.",
    "Press Authorise access. Google warns that it hasn't checked this app, because it's yours. Choose Advanced, then Go to Everplayed, and allow it.",
    "Copy the web app's link and paste it here. “Anyone” is safe: the script ignores requests without the secret key inside it, so don't share the script."] },
  onedrive: { id: "Application (client) ID", steps: [
    html`In ${out("https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade", "Microsoft Entra")}, choose New registration. Microsoft may ask you to open a free Azure account first.`,
    "Name it Everplayed, which becomes the folder's name, and choose “Personal Microsoft accounts only”.",
    "Under Authentication, turn on “Allow public client flows”.",
    "Copy the Application (client) ID from the Overview page here."] },
  dropbox: { id: "App key", steps: [
    html`In the ${out("https://www.dropbox.com/developers/apps/create", "Dropbox App Console")}, create an app with Scoped access and App folder. Its name becomes the folder's name.`,
    html`Under Permissions, tick <code>files.content.write</code>, <code>files.content.read</code> and <code>files.metadata.read</code>, then Submit.`,
    "Copy the App key from the Settings tab here."] },
};
/** Alert services: which boxes each shows, as [label, example, optional]. */
const ALERTS = {
  ntfy: { name: "ntfy", menu: "ntfy (free phone app)", help: "Install the ntfy app and subscribe to a topic with a name nobody would guess.",
    url: ["Topic address", "https://ntfy.sh/a-topic-name-nobody-would-guess"], token: ["Access token, if your server needs one", "", true] },
  pushover: { name: "Pushover", help: html`Your user key is on your <a href="https://pushover.net" target="_blank" rel="noopener">Pushover page</a>. Create an application there called Everplayed to get its API token.`,
    token: ["Application API token"], to: ["User key"] },
  telegram: { name: "Telegram", help: "Create a bot with @BotFather to get its token, then send your bot a message so it's allowed to reply. @userinfobot tells you your chat ID.",
    token: ["Bot token"], to: ["Chat ID", "123456789"] },
  discord: { name: "Discord", help: "In a channel's settings, choose Integrations, then Webhooks.", url: ["Webhook address", "https://discord.com/api/webhooks/…"] },
  slack: { name: "Slack", help: "Create an incoming webhook for the channel you want.", url: ["Webhook address", "https://hooks.slack.com/services/…"] },
  gotify: { name: "Gotify", help: "Create an application in Gotify to get its token.", url: ["Server address", "http://192.168.1.10:8070"], token: ["Application token"] },
  webhook: { name: "a webhook", menu: "Home Assistant or another webhook", help: "Receives JSON with a title, a message and an event.",
    url: ["Webhook address", "http://192.168.1.10:8123/api/webhook/everplayed"] },
};
let timer;
async function settings() {
  const [s, tokens, marked] = await Promise.all([get("status"), get("tokens"), get("marked")]);
  const sp = s.spotify, px = s.plex, direct = s.redirect_uri.startsWith("https://");
  const clouds = Object.entries(s.cloud);
  const synced = c => c.error ? html`<span class="bad">${c.error}</span>` : c.ok_at ? `Last checked ${moment(c.ok_at)}.` : "";
  const state = c => !c.connected ? "Not connected" : c.error ? html`<span class="bad">Not working</span>` : c.ok_at ? `Recording. Last checked ${moment(c.ok_at)}` : "Connected. First check starting";
  page.innerHTML = html`<h1>Settings</h1>${notices(s)}
  <h2>Connections</h2>
  <section class="card" id="spotify"><div class="state"><h3>Spotify</h3><span class="soft small">${state(sp)}</span></div>
    <p class="soft">Records the music you play on any device. Podcasts aren't included, because Spotify doesn't share them.${sp.sign_in_ends && ` Sign in again by ${date(sp.sign_in_ends)}.`}</p>
    ${sp.connected && html`<div class="bar"><button data-check="spotify">Check now</button><button data-off="spotify">Disconnect</button></div>`}
    <details ${sp.connected ? "" : new Safe("open")}><summary>${sp.connected ? "Sign in again" : "Set up"}</summary>
    <ol class="steps">
      <li>In the <a href="https://developer.spotify.com/dashboard" target="_blank" rel="noopener">Spotify developer dashboard</a>, create an app. Any name will do. Choose Web API, and add this redirect URI:<br><code>${s.redirect_uri}</code></li>
      <li>Copy the app's Client ID here and sign in.</li>
      ${!direct && html`<li>Spotify then sends you to a page that won't load. That's expected. Copy its whole address and paste it below.</li>`}
    </ol>
    <form class="stack" id="sp1"><label>Client ID<input name="client_id" required value="${sp.client_id}" autocomplete="off"></label><button class="go">Sign in to Spotify</button></form>
    ${!direct && html`<p></p><form class="stack" id="sp2"><label>Address of the page that didn't load<input name="url" required placeholder="http://127.0.0.1:8484/spotify/callback?code=…" autocomplete="off"></label><button>Finish signing in</button></form>`}
    </details></section>
  <section class="card" id="plex"><div class="state"><h3>Plex</h3><span class="soft small">${px.connected || !s.plex_account.connected && !s.plex_shared.connected ? state(px) : "Recording without your own server"}</span></div>
    <p class="soft">Records music, films and TV from a Plex server you own, including plays from before today that the server remembers. If you don't own one, it can record what you watch on other people's.</p>
    <div class="bar">${px.connected && html`<button data-check="plex">Check now</button>`}<button id="plexin" class="${px.signed_in ? "" : "go"}">${px.signed_in ? "Sign in again" : "Sign in to Plex"}</button>${(px.signed_in || px.connected) && html`<button data-off="plex">Disconnect</button>`}</div>
    <div id="plexmore"></div><div id="plexother"></div>
    <details id="plexdirect"><summary>Connect by address instead</summary><p class="soft">Use this if your server isn't found after signing in.</p>
    <form class="stack" id="plexaddress"><label>Server address<input name="address" required autocomplete="off" placeholder="http://192.168.1.10:32400"></label>
      <label>Plex token (only if asked for)<input name="token" type="password" autocomplete="off"></label><button>Connect</button></form></details></section>
  <section class="card" id="jellyfin"><div class="state"><h3>Jellyfin and Emby</h3>${!s.jellyfin.connected && !s.emby.connected && html`<span class="soft small">Not connected</span>`}</div>
    <p class="soft">Records the films, TV and music you play. You don't need to own the server. For plays before today, only the latest of each item.</p>
    ${[["jellyfin", "Jellyfin"], ["emby", "Emby"]].map(([k, name]) => s[k].connected && html`<div class="state"><strong>${name}</strong><span class="soft small">${state(s[k])}</span></div>
      <p class="soft small">${s[k].username} on ${s[k].name}</p>${s[k].error && html`<p class="bad">${s[k].error}</p>`}
      <div class="bar"><button data-check="${k}">Check now</button><button data-off="${k}">Disconnect</button></div>`)}
    <details ${s.jellyfin.connected || s.emby.connected ? "" : new Safe("open")}><summary>${s.jellyfin.connected || s.emby.connected ? "Sign in again, or connect the other one" : "Set up"}</summary>
    <form class="stack" id="jellyform"><label>Server address<input name="address" required autocomplete="off" placeholder="http://192.168.1.10:8096"></label>
      <label>Username<input name="username" required autocomplete="off"></label><label>Password<input name="password" type="password" autocomplete="off"></label>
      <p class="soft small">Your password is used once to sign in, and isn't saved.</p><button class="go">Connect</button></form></details></section>
  <h2>Alerts</h2>
  <section class="card" id="alerts"><div class="state"><h3>Tell me if recording stops</h3><span class="soft small">${s.alerts.error ? html`<span class="bad">${s.alerts.error}</span>` : s.alerts.kind ? `On, using ${ALERTS[s.alerts.kind].name}` : "Off"}</span></div>
    <p class="soft">You get a message when a connection has failed for 30 minutes, straight away if a sign-in ends, and again when it recovers. You're also reminded before your Spotify sign-in runs out.</p>
    ${s.alerts.kind && html`<div class="bar"><button id="noalerts">Turn off</button></div>`}
    <details ${s.alerts.kind ? "" : new Safe("open")}><summary>${s.alerts.kind ? "Change" : "Set up"}</summary>
    <form class="stack" id="alertform"><label>Send to<select name="kind">${Object.entries(ALERTS).map(([k, v]) => html`<option value="${k}">${v.menu || v.name}</option>`)}</select></label>
      <p class="soft small" id="alerthelp"></p>
      ${["url", "token", "to"].map(n => html`<label><span></span><input name="${n}" autocomplete="off"></label>`)}<button>Send a test and turn on</button></form></details></section>
  <h2>Bring in older history</h2>
  <p class="soft">Import as many as you like, in any order. The same play from two services is counted once, and importing again adds only what's new.</p>
  <section class="card"><h3>From a file</h3><p class="soft">Choose a ZIP, JSON or CSV file. These work:</p>
    <ul class="steps soft"><li>Spotify: “Extended streaming history” from your account's privacy page. It can take up to 30 days to arrive.</li><li>Trakt: Settings, Data, Export.</li><li>ListenBrainz: Settings, Export data.</li><li>Last.fm: a CSV made by an export tool.</li>
      <li>Netflix: “Download all” at the bottom of your <a href="https://www.netflix.com/viewingactivity" target="_blank" rel="noopener">viewing activity</a>, or the full copy of your information from Netflix, which has exact times.</li>
      <li>Prime Video: the Prime Video data you request from Amazon.</li>
      <li>Your own list: a CSV with <code>date</code>, <code>type</code> (movie, episode or track) and <code>title</code> columns. Add <code>show</code>, <code>season</code> and <code>episode</code> for TV, and <code>artist</code> for music. If you don't know when, put <code>unknown</code> as the date.</li></ul>
    <p class="soft small">Netflix and Prime Video don't say what you finished, so anything played for only a few minutes is left out. Repeat these to stay up to date.</p>
    <form class="stack" id="file"><label>File<input type="file" name="file" required accept=".zip,.json,.jsonl,.csv"></label><label>Your profile, if the file has several (Netflix, Prime Video)<input name="profile" autocomplete="off"></label><button>Import file</button></form><div class="job" id="job-file" role="status"></div></section>
  <section class="card"><h3>From ListenBrainz</h3><form class="stack" id="lb"><label>Username<input name="user" required autocomplete="off"></label><p class="soft small" id="lbok" hidden>✓ Username found and saved</p>
    <div class="bar" style="margin:0"><button class="go">Import</button><button type="button" id="lbchange" hidden>Change username</button></div></form>
    <label class="tick" id="lbsync" hidden><input type="checkbox" ${s.listenbrainz.connected ? new Safe("checked") : ""}><span><strong>Keep in sync</strong><span class="soft small">Checks for new listens every 15 minutes.</span><span class="small">${synced(s.listenbrainz)}</span></span></label><div class="job" id="job-lb" role="status"></div></section>
  <section class="card"><h3>From Last.fm</h3><p class="soft">Needs an API key. Since December 2026 Last.fm may only let Pro accounts read history this way. If yours is refused, use a CSV file.</p>
    <form class="stack" id="fm"><label>Username<input name="user" required autocomplete="off"></label><label>API key<input name="key" required autocomplete="off"></label><button>Import</button></form><div class="job" id="job-fm" role="status"></div></section>
  <section class="card"><h3>From Simkl</h3>${s.simkl.connected && html`<div class="state"><strong>Kept in sync</strong><span class="soft small">Checked once a day, as Simkl asks</span></div><p class="small">${synced(s.simkl)}</p><div class="bar"><button data-check="simkl">Check now</button><button data-off="simkl">Stop syncing</button></div>`}<p class="soft">Imports your films and TV, then keeps them in sync. Create an app in <a href="https://simkl.com/settings/developer/" target="_blank" rel="noopener">Simkl's developer settings</a> and enter its client ID.</p>
    <form class="stack" id="simkl"><label>Client ID<input name="client_id" required autocomplete="off"></label><button>Sign in and import</button></form><div id="simklcode"></div><div class="job" id="job-simkl" role="status"></div></section>
  ${marked.length > 0 && html`<h2>Dates that look wrong</h2>
  <section class="card" id="marked"><p class="soft">These were ticked off as watched several at a time, so the date is when that was done, not when you watched them. Choose “Date unknown” to keep them in your all-time totals without crowding one day. Any that you'd already watched before are removed, so they don't count twice.</p>
    <ul class="plays">${marked.slice(0, 50).map(g => html`<li><div class="what"><span>${moment(g.at)}</span><span class="soft small">${num(g.plays)}: ${g.names.slice(0, 4).join(", ")}${g.names.length > 4 && ` and ${g.names.length - 4} more`}</span></div>
      <button data-marked="${g.id}">Date unknown</button></li>`)}</ul>
    ${marked.length > 1 && html`<div class="bar"><button id="allmarked">Do this for all ${num(marked.reduce((n, g) => n + g.plays, 0))}</button></div>`}</section>`}
  <h2>Pictures</h2>
  <section class="card" id="artwork"><label class="tick"><input type="checkbox" ${s.artwork.on ? new Safe("checked") : ""}><span><strong>Find missing pictures</strong>
    <span class="soft small">Looks in your Plex library first, then asks Plex, MusicBrainz, the Cover Art Archive, Wikimedia Commons and TVmaze. They see the names of artists, albums, films and shows, but never when you played them. Copies are kept on your server.</span>
    <span class="small">${num(s.artwork.found)} found.${s.artwork.on && s.artwork.waiting > 0 ? ` ${num(s.artwork.waiting)} still to look up, most played first.` : ""}${s.artwork.on && s.artwork.error ? ` ${s.artwork.error}` : ""}</span></span></label></section>
  <h2>Install as an app</h2>
  <section class="card" id="install"></section>
  <h2>Other apps</h2>
  <section class="card"><p class="soft">Give each app its own token to read your history or send plays. Apps that let you set a ListenBrainz server can use <code>${location.origin}</code> with a token. <a href="/docs" target="_blank">API reference</a></p>
    ${tokens.length > 0 && html`<table><thead><tr><th>App</th><th>Last used</th><th></th></tr></thead><tbody>${tokens.map(t => html`<tr><td>${t.name}</td><td>${t.last_used ? date(t.last_used) : "Never"}</td><td><button data-token="${t.id}">Delete</button></td></tr>`)}</tbody></table><p></p>`}
    <form class="stack" id="token"><label>App name<input name="name" required maxlength="60" autocomplete="off"></label><button>Create token</button></form><div id="newtoken"></div></section>
  <h2>Backups</h2>
  <section class="card" id="cloud"><h3>To the cloud</h3>
<p class="soft">Sends a full backup every night to storage you already have. It keeps the last 7 days and one from each of the last 6 months. You set up your own connection once, so nothing depends on anyone else. It can only see the files it puts there.</p>
    ${clouds.map(([k, c]) => html`${c.connected && html`<div class="state"><strong>${c.label}</strong><span class="soft small">${c.running ? "Backing up now…" : c.error ? html`<span class="bad">Not working</span>` : c.ok_at ? `Last backup ${moment(c.ok_at)}` : "Waiting for something to back up"}</span></div>
      <p class="soft small">In ${c.place}${c.count ? `: ${count(c.count, "backup")}, the latest ${Math.max(1, Math.round(c.size / 1e6))} MB` : ""}.</p>${c.error && !c.running && html`<p class="bad">${c.error}</p>`}
      <div class="bar"><button data-cloudnow="${k}" ${c.running ? new Safe("disabled") : ""}>Back up now</button><button data-off="cloud_${k}">Disconnect</button></div>`}
    <details class="cloudset"><summary>${c.connected ? `Set up ${c.label} again` : `Set up ${c.label}`}</summary>
      <ol class="steps">${CLOUD[k].steps.map(t => html`<li>${t}</li>`)}</ol>
      <form class="stack" data-cloud="${k}"><label>${CLOUD[k].id}<input name="client_id" required value="${c.client_id}" autocomplete="off"></label>
        <button class="go">${CLOUD[k].button || `Sign in to ${c.label}`}</button></form><div class="cloudstep"></div></details>`)}</section>
  <section class="card"><h3>To a file</h3><p class="soft">One ZIP with everything, in open formats (CSV, JSON and SQLite), and a guide to what's in it. It has none of your passwords or sign-ins.</p>
    <div class="bar"><a class="button" href="/api/backup">Download a backup</a></div>
    <details><summary>Restore from a backup</summary><p class="soft">Only into a new, empty Everplayed, so nothing can be overwritten.</p>
    <form class="stack" id="restore"><label>Backup file<input type="file" name="file" required accept=".zip"></label><button>Restore</button></form></details></section>
  <h2>Your data</h2>
  <section class="card"><p class="soft">Everything is in one database file. A copy is also made every night on this server, and the last 14 are kept in the <code>backups</code> folder next to it.${s.last_backup && ` Last backup: ${s.last_backup}.`}</p>
    <div class="bar"><a class="button" href="/api/export?format=csv">Download as CSV</a><a class="button" href="/api/export?format=json">Download as JSON</a></div></section>
  <section class="card"><h3>Password</h3><form class="stack" id="pw"><label>Current password<input type="password" name="current" required autocomplete="current-password"></label><label>New password<input type="password" name="password" required minlength="8" autocomplete="new-password"></label><button>Change password</button></form>
    <div class="bar"><button id="out">Sign out</button></div></section>
  ${s.log.length > 0 && html`<h2>Activity</h2><div class="card scroll"><table><tbody>${s.log.map(l => html`<tr><td class="soft">${moment(l.at)}</td><td>${l.source}</td><td>${l.message}</td></tr>`)}</tbody></table></div>`}
  <p class="soft small">Version ${s.build === "dev" ? "dev" : html`<a href="https://github.com/Adman1020/everplayed/commit/${s.build}" target="_blank" rel="noopener">${s.build}</a>`}</p>`;

  showInstall();
  const el = id => document.getElementById(id);
  const form = (id, work) => { const f = el(id); if (f) f.onsubmit = e => { e.preventDefault(); act(f.querySelector("button"), () => work(Object.fromEntries(new FormData(f)), f)); }; };
  el("artwork").querySelector("input").onchange = async e => { await post("artwork", { on: e.target.checked }).catch(x => alert(x.message)); settings(); };
  form("sp1", async v => {
    const tab = direct ? null : open("", "_blank");
    try { const { url } = await post("spotify/start", v); if (tab) tab.location = url; else location.href = url; } catch (e) { tab?.close(); throw e; }
  });
  form("plexaddress", async v => { await post("plex/address", v); settings(); });
  form("sp2", async v => { await post("spotify/finish", v); settings(); });
  form("file", async (_, f) => { await post("import/file", new FormData(f)); f.reset(); await watch(); });
  form("restore", async (_, f) => { const got = await post("restore", new FormData(f)); alert(`Restored ${count(got.plays, "play")}. Now connect your services again.`); settings(); });
  for (const b of page.querySelectorAll("[data-cloudnow]")) b.onclick = () => act(b, async () => { await post(`cloud/${b.dataset.cloudnow}/now`); settings(); });
  const google = page.querySelector("form[data-cloud=google]").closest("details");
  google.ontoggle = async () => {
    const boxes = google.querySelectorAll("textarea");
    if (!google.open || boxes[0].value) return;
    try { const got = await get("cloud/google/script"); boxes[0].value = got.code; boxes[1].value = got.manifest; } catch (e) { alert(e.message); }
  };
  for (const b of google.querySelectorAll("[data-copy]")) b.onclick = () => {
    const text = b.previousElementSibling;
    text.select();  // the newer way to copy only works over https
    b.textContent = document.execCommand("copy") ? "Copied" : "Press Ctrl+C to copy";
    setTimeout(() => { b.textContent = "Copy"; }, 2500);
  };
  for (const f of page.querySelectorAll("form[data-cloud]")) f.onsubmit = e => { e.preventDefault(); act(f.querySelector("button"), async () => {
    const k = f.dataset.cloud, box = f.nextElementSibling, name = s.cloud[k].label;
    box.innerHTML = "";
    const got = await post(`cloud/${k}/start`, Object.fromEntries(new FormData(f)));
    if (got.done) return settings();
    box.innerHTML = got.paste
      ? html`<p></p><ol class="steps"><li><a href="${got.url}" target="_blank" rel="noopener">Open ${name}</a> and allow your app.</li><li>Copy the code it shows and paste it here.</li></ol>
        <form class="stack"><label>Code from ${name}<input name="code" required autocomplete="off"></label><button class="go">Finish</button></form>`
      : html`<p></p><ol class="steps"><li>Copy this code: <code>${got.code}</code></li><li><a href="${got.url}" target="_blank" rel="noopener">Open ${name}</a>, enter it and sign in.</li></ol><p class="soft" role="status">Waiting for you to finish. This page carries on by itself.</p>`;
    const done = async code => (await post(`cloud/${k}/finish`, { code })).signed_in && (settings(), true), paste = box.querySelector("form");
    if (paste) paste.onsubmit = e2 => { e2.preventDefault(); act(paste.querySelector("button"), () => done(paste.code.value)); };
    else wait(got.every * 1000 + 500, () => done(""));
  }); };
  if (clouds.some(([, c]) => c.running) && !s.import.running) wait(3000, async () => !Object.values((await get("status")).cloud).some(c => c.running) && (settings(), true));
  form("jellyform", async v => { await post("jellyfin/connect", v); settings(); });
  form("alertform", async v => { await post("alerts", v); settings(); });
  const alertFields = () => {
    const f = el("alertform"), a = ALERTS[f.kind.value];
    el("alerthelp").innerHTML = a.help;
    for (const n of ["url", "token", "to"]) {
      const box = f[n], [label, hint, optional] = a[n] || [];
      box.parentElement.hidden = box.disabled = !label;
      box.required = !!label && !optional;
      box.value = "";
      box.placeholder = hint || "";
      box.type = n === "token" ? "password" : "text";
      box.previousElementSibling.textContent = label || "";
    }
  };
  el("alertform").kind.onchange = alertFields;
  alertFields();
  if (el("noalerts")) el("noalerts").onclick = e => act(e.target, async () => { await api("alerts", { method: "DELETE" }); settings(); });
  form("lb", async v => { await post("import/listenbrainz", v); lockUser(v.user.trim()); await watch(); });
  form("fm", async v => { await post("import/lastfm", v); await watch(); });
  form("simkl", async v => {
    const got = await post("import/simkl/start", v);
    el("simklcode").innerHTML = html`<p></p><p>Open <a href="${got.url}" target="_blank" rel="noopener">Simkl</a> and approve the code <code>${got.code}</code>. The import starts by itself.</p>`;
    wait(5000, async () => (await post("import/simkl/check")).signed_in && (el("simklcode").innerHTML = "", watch(), true));
  });
  form("token", async (v, f) => {
    const { token } = await post("tokens", v);
    f.reset();
    el("newtoken").innerHTML = html`<p></p><p>Copy this token now. It won't be shown again.</p><code>${token}</code>`;
  });
  form("pw", async (v, f) => { await post("password", v); f.reset(); alert("Password changed."); });
  el("out").onclick = async () => { await post("logout"); door(); };
  el("plexin").onclick = e => {
    const tab = open("", "_blank");
    act(e.target, async () => {
      try { const { url } = await post("plex/start"); tab ? tab.location = url : location.href = url; } catch (err) { tab?.close(); throw err; }
      el("plexmore").innerHTML = html`<p>Waiting for you to approve the sign-in in the Plex tab.</p>`;
      wait(2500, async () => (await get("plex/pin")).signed_in && (settings(), true));
    });
  };
  for (const b of page.querySelectorAll("[data-check]")) b.onclick = () => act(b, async () => { await post(b.dataset.check + "/check"); settings(); });
  for (const b of page.querySelectorAll("[data-off]")) b.onclick = () => confirm("Disconnect? New plays stop being recorded. Your history stays.") && act(b, async () => { await api("connections/" + b.dataset.off, { method: "DELETE" }); settings(); });
  for (const b of page.querySelectorAll("[data-marked]")) b.onclick = () => act(b, async () => { await post("marked", { ids: [b.dataset.marked] }); settings(); });
  if (el("allmarked")) el("allmarked").onclick = e => confirm("Set all of these to “date unknown”?") && act(e.target, async () => { await post("marked", { ids: marked.map(g => g.id) }); settings(); });
  for (const b of page.querySelectorAll("[data-token]")) b.onclick = () => confirm("Delete this token? The app using it will stop working.") && act(b, async () => { await api("tokens/" + b.dataset.token, { method: "DELETE" }); settings(); });

  // Each import shows its progress and result in the card it was started from.
  const PLACES = ["file", "lb", "fm", "simkl"];
  const job = () => {
    const now = s.import;
    for (const place of PLACES) {
      const box = el("job-" + place), j = now.place === place ? now : s.last_imports[place];
      if (!box) return;
      for (const b of el(place).querySelectorAll("button:not([type=button])")) b.disabled = !!now.running;
      if (!j) continue;
      const done = j.total ? Math.min(100, j.read / j.total * 100) : null;
      box.innerHTML = j.running
        ? html`<p><strong>Importing${place === "file" ? ` ${j.name}` : ""}…</strong> ${j.read ? `${num(j.read)}${j.total ? ` of ${num(j.total)}` : ""} read, ${num(j.new)} new so far.` : "Reading your history."}</p>
          <progress max="100" ${done === null ? "" : new Safe(`value="${done}"`)} aria-label="Import progress"></progress><p class="soft small">You can leave this page. It carries on by itself.</p>`
        : j.error ? html`<p class="bad"><strong>Import stopped${j.at ? `, ${moment(j.at)}` : ""}.</strong> ${j.error}</p>`
        : html`<p><strong>✓ Imported${place === "file" ? ` ${j.name}` : ""}${j.at ? `, ${moment(j.at)}` : ""}.</strong> ${count(j.new, "new play")}, ${num(j.merged)} matched to plays you already had, ${num(j.known)} imported before, ${num(j.skipped)} skipped.</p>
          ${j.skipped > 0 && html`<p class="soft small">Skipped entries had no usable date, were podcasts, or weren't played for long enough. A film watched in several sittings counts once.</p>`}${(j.notes || []).map(n => html`<p class="small">${n}</p>`)}`;
    }
  };
  const refresh = async () => { const got = await get("status"); s.import = got.import; s.last_imports = got.last_imports; job(); return !s.import.running; };
  // Once an import is done, show the syncing it turned on.
  const finish = async () => { const done = await refresh(); if (done) for (const [box, c] of [["lb", "listenbrainz"], ["simkl", "simkl"]]) if (s.import.place === box && !s[c].connected && !s.import.error) { settings(); break; } return done; };
  const watch = async () => { if (!await finish()) wait(1200, finish); };
  job();
  if (s.import.running) wait(1200, finish);

  /** A username that worked is kept and locked until "Change" is pressed. */
  const lockUser = user => {
    const f = el("lb"), box = f.user;
    box.value = user || "";
    box.readOnly = !!user;
    f.querySelector(".go").textContent = user ? "Check for new listens" : "Import";
    el("lbok").hidden = el("lbchange").hidden = el("lbsync").hidden = !user;
  };
  lockUser(s.listenbrainz_user);
  el("lbsync").querySelector("input").onchange = async e => {
    e.target.disabled = true;
    try { await post("sync/listenbrainz", { on: e.target.checked }); } catch (x) { alert(x.message); }
    settings();
  };
  el("lbchange").onclick = () => { lockUser(""); el("lb").user.focus(); };
  if (px.signed_in) plexOther(s, el("plexother")).catch(e => { el("plexother").innerHTML = html`<p class="bad">${e.message}</p>`; });
  if (px.signed_in || px.connected) plexOptions(px, el("plexmore"), s.plex_account.connected || s.plex_shared.connected).catch(e => { el("plexmore").innerHTML = html`<p class="bad">${e.message}</p>`; });
}

/** Recording without owning the server: the account's own history, and servers shared by others. */
async function plexOther(s, box) {
  const shared = await get("plex/shared"), a = s.plex_account, b = s.plex_shared;
  const line = c => !c.connected ? "" : c.error ? html`<span class="bad">${c.error}</span>` : c.ok_at ? `Last checked ${moment(c.ok_at)}.` : "First check starting.";
  const tick = (name, id, on, title, text, more) => html`<label class="tick"><input type="checkbox" name="${name}" value="${id}" ${on ? new Safe("checked") : ""}>
    <span><strong>${title}</strong><span class="soft small">${text}</span><span class="small">${more}</span></span></label>`;
  box.innerHTML = html`<h3 class="gap">${s.plex.connected ? "On other people's servers" : "If you don't own a server"}</h3>
    ${tick("history", "", a.connected, "Your Plex account's watch history",
      "Films and TV you watch on any server, including older ones. Needs “Sync My Watch State and Ratings” turned on in your Plex account settings.",
      html`${line(a)}${a.connected && a.ok_at && !a.error && !a.has_plays && html` <span class="bad">Nothing found yet. Check that setting is on.</span>`}`)}
    ${shared.map(v => tick("shared", v.id, v.on, v.name, "Shared with you. Music, films and TV you play on it. For plays before today, only the latest of each item.", ""))}
    ${shared.length > 0 && html`<p class="small">${line(b)}</p>`}`;
  for (const t of box.querySelectorAll("input")) t.onchange = async () => {
    const all = box.querySelectorAll("input");
    box.querySelector(".oops")?.remove();
    all.forEach(x => { x.disabled = true; });
    box.insertAdjacentHTML("beforeend", html`<p class="soft wait" role="status">${t.checked ? "Connecting and reading your history. The first time can take a few minutes." : "Turning off."}</p>`);
    try {
      await (t.name === "history" ? post("plex/history", { on: t.checked }) : post("plex/shared", { id: t.value, on: t.checked }));
      if (box.isConnected) settings();
    } catch (e) {
      t.checked = !t.checked;
      all.forEach(x => { x.disabled = false; });
      box.querySelector(".wait").remove();
      box.insertAdjacentHTML("beforeend", html`<p class="bad oops" role="alert">${e.message}</p>`);
    }
  };
}

async function plexOptions(px, box, elsewhere) {
  if (!px.connected) {
    const servers = await get("plex/servers");
    box.innerHTML = servers.length ? html`<form class="stack"><label>Server<select name="id">${servers.map(v => html`<option value="${v.id}">${v.name}</option>`)}</select></label>
      <label>Address, if it can't be found by itself<input name="address" placeholder="http://192.168.1.10:32400"></label><button class="go">Use this server</button></form>`
      : "";
    if (!servers.length && !elsewhere) {
      const me = await get("plex/who");
      box.innerHTML = html`<p class="notice"><strong>Plex says ${me.name} doesn't own a server.</strong> If that's right, choose what to record below. If you do own one, it may be linked to a different Plex account. Connect by its address and Everplayed will check.</p>`;
      document.getElementById("plexdirect").open = true;
    }
    const f = box.querySelector("form");
    if (f) f.onsubmit = e => { e.preventDefault(); act(f.querySelector("button"), async () => { await post("plex/server", Object.fromEntries(new FormData(f))); settings(); }); };
    return;
  }
  const people = await get("plex/accounts");
  box.innerHTML = html`<p class="soft small">Server: ${px.server}</p>${people.length > 1 && html`<label style="justify-items:start">Whose plays to record<select>${people.map(a =>
    html`<option value="${a.id}" ${a.id === px.account ? new Safe("selected") : ""}>${a.name}</option>`)}</select></label>`}`;
  const pick = box.querySelector("select");
  if (pick) pick.onchange = () => act(pick, async () => { await post("plex/account", { id: +pick.value }); await post("plex/check"); settings(); });
}

/** Run something from a button; problems show under it. */
async function act(button, work) {
  button.disabled = true;
  button.parentElement.querySelector(".oops")?.remove();
  try { await work(); } catch (e) { button.insertAdjacentHTML("afterend", html`<p class="bad oops" role="alert">${e.message}</p>`); }
  button.disabled = !!button.closest("section")?.querySelector("progress");
}
/** Repeat until `done` returns true or the page changes. */
function wait(ms, done) {
  clearInterval(timer);
  timer = setInterval(async () => {
    try { if (await done()) clearInterval(timer); } catch (e) { clearInterval(timer); alert(e.message); }
  }, ms);
}

// ---- signing in ----
async function door() {
  const s = await api("session").catch(fail);
  if (!s) return;
  if (s.signed_in) { header.hidden = false; return route(); }
  header.hidden = true;
  page.innerHTML = html`<form class="door stack"><img src="/static/icon.svg" alt="" width="52" height="52"><h1>${s.set_up ? "Everplayed" : "Welcome to Everplayed"}</h1>
    ${!s.set_up && html`<p class="soft">Choose a password to keep your history private.</p>`}
    <label>Password<input type="password" name="password" required minlength="${s.set_up ? 1 : 8}" autocomplete="${s.set_up ? "current" : "new"}-password" autofocus></label>
    <button class="go">${s.set_up ? "Sign in" : "Set password"}</button></form>`;
  const f = page.querySelector("form");
  f.onsubmit = e => { e.preventDefault(); act(f.querySelector("button"), async () => { await post(s.set_up ? "login" : "setup", { password: f.password.value }); door(); }); };
}

const fail = e => { page.innerHTML = html`<div class="card"><h1>Something went wrong</h1><p>${e.message}</p><button>Try again</button></div>`; page.querySelector("button").onclick = route; };

async function route() {
  clearInterval(timer);
  tip.hidden = true;
  if (location.pathname === "/spotify/callback") {
    const url = location.href;
    history.replaceState(null, "", "/#/settings");
    try { await post("spotify/finish", { url }); } catch (e) { alert(e.message); }
  }
  const [path, query] = location.hash.replace(/^#\/?/, "").split("?"), [name, arg] = path.split("/");
  const q = { ...Object.fromEntries(new URLSearchParams(query)), path };
  for (const a of document.querySelectorAll("nav a")) a.toggleAttribute("aria-current", a.hash.slice(2).split("/")[0] === name);
  if (name !== "search") document.querySelector("#find input").value = "";
  scrollTo(0, 0);
  try { await (pages[name] || pages[""])(q, arg); } catch (e) { if (!header.hidden) fail(e); }
}
document.getElementById("find").onsubmit = e => { e.preventDefault(); const q = e.target.q.value.trim(); if (q) location.hash = link("search", { q }); };
addEventListener("hashchange", () => { if (!header.hidden) route(); });
door();
