// The Insights page. app.js loads this when the page is opened and passes in its helpers.
const KINDS = {
  music: { label: "Music", thing: "artist", things: "artists", plays: "play", href: (w, link) => link("artist", { name: w.name }) },
  tv: { label: "TV", thing: "show", things: "shows", plays: "episode", href: (w, link) => link("show", { id: w.show_id }) },
  movie: { label: "Films", thing: "film", things: "films", plays: "film", href: (w, link) => link("item", { id: w.item_id }) },
};
const sunday = new Date(2023, 0, 1);  // a Sunday, to get day names in the reader's language
const weekday = (n, style) => new Date(sunday.getTime() + (n + 1) * 864e5).toLocaleDateString(undefined, { weekday: style });
const month = (n, style) => new Date(2023, n - 1, 1).toLocaleDateString(undefined, { month: style });
const hour = h => new Date(2023, 0, 1, h).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
const day = d => { const [y, m, n] = d.split("-").map(Number); return new Date(y, m - 1, n); };
const full = d => day(d).toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" });
const short = d => day(d).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

const kept = new Map();  // what each page last showed, so going back to it is quick

export async function insights(q, { page, html, Safe, link, get, num, count, art, seg, span, periodMenu, chart, date, pointName }) {
  const totals = await get("totals");
  const type = KINDS[q.type] ? q.type : ["music", "tv", "movie"].find(k => totals[k]) || "music", k = KINDS[type];
  const here = location.hash;
  page.innerHTML = html`<div class="bar">${seg(Object.entries(KINDS).map(([id, v]) => [id, v.label]), type,
    id => link("insights", { type: id, period: q.period }), "Type")}${periodMenu(q.period || "", totals.first)}</div><div id="insights"><p class="soft" role="status">Looking through your history…</p></div>`;
  document.getElementById("period").onchange = e => { location.hash = link("insights", { type, period: e.target.value }); };
  const back = history.state?.insights, old = kept.get(here);
  const s = back && old ? old : await get("insights", { type, ...span(q.period) }), box = document.getElementById("insights");
  kept.set(here, s);
  if (!box || location.hash !== here) return;  // another page was opened meanwhile
  if (!s.plays) { box.innerHTML = html`<p class="soft">Nothing with a date here for this period.</p>`; return; }

  const then = on => link("", { type, on }), on = (d, text) => html`<a href="${then(d)}">${text}</a>`;
  const name = w => html`<a href="${k.href(w, link)}">${w.name}</a>`;
  const plays = n => count(n, k.plays);

  /** A grid of squares, darker for more, with the numbers in a table underneath. Cells: [row][column] = {n, tip, on}, or null where there's
   * no such day. `on` is the date a square opens, and `dates` is the one each row does. */
  const grid = (rows, columns, cells, label, every = 1, dates = null) => {
    const row = (r, y) => dates ? on(dates[y], r) : r;
    const most = Math.max(1, ...cells.flat().map(c => c?.n || 0));
    // Square root, so one huge day doesn't make every other one look empty.
    const step = n => n ? Math.max(1, Math.ceil(Math.sqrt(n / most) * 5)) : 0;
    return html`<div class="heat" role="${dates ? "group" : "img"}" aria-label="${label}" style="--columns:${columns.length}"><span></span>${columns.map((c, i) => html`<span class="top">${i % every ? "" : c}</span>`)}
      ${rows.map((r, y) => html`<span class="side">${row(r, y)}</span>${cells[y].map(c => c?.on && c.n ? html`<a class="s${step(c.n)}" href="${then(c.on)}" data-tip="${c.tip}" aria-label="${c.tip}" tabindex="-1"></a>` : c ? html`<i class="s${step(c.n)}" data-tip="${c.tip}"></i>` : html`<b></b>`)}`)}</div>
      <div class="key soft small">Fewer${[0, 1, 2, 3, 4, 5].map(n => html`<i class="s${n}"></i>`)}More</div>
      <details><summary>Show as a table</summary><div class="scroll"><table><thead><tr><th></th>${columns.map(c => html`<th>${c}</th>`)}</tr></thead>
      <tbody>${rows.map((r, y) => html`<tr><th>${row(r, y)}</th>${cells[y].map(c => html`<td>${c?.on && c.n ? on(c.on, num(c.n)) : c ? num(c.n) : ""}</td>`)}</tr>`)}</tbody></table></div></details>`;
  };

  const calendar = () => {
    const found = Object.fromEntries(s.calendar.map(c => [c.date, c.plays])), at = d => found[d] || 0, two = n => String(n).padStart(2, "0");
    const first = s.calendar[0].date, last = s.calendar.at(-1).date;
    if (s.long) {
      const years = [];
      for (let y = +first.slice(0, 4); y <= +last.slice(0, 4); y++) years.push(y);
      const months = [...Array(12).keys()].map(m => m + 1);
      return grid(years, months.map(m => month(m, "short")), years.map(y => months.map(m => {
        const d = `${y}-${two(m)}`;
        return d < first || d > last ? null : { n: at(d), on: d, tip: `${month(m, "long")} ${y}: ${plays(at(d))}` };
      })), "Plays in each month of each year", 1, years);
    }
    const rows = [], days = [...Array(31).keys()].map(d => d + 1);
    for (let d = new Date(day(first).getFullYear(), day(first).getMonth(), 1); d <= day(last); d.setMonth(d.getMonth() + 1)) rows.push([d.getFullYear(), d.getMonth() + 1]);
    const many = rows[0][0] !== rows.at(-1)[0];
    return grid(rows.map(([y, m]) => month(m, "short") + (many && (m === 1 || m === rows[0][1] && y === rows[0][0]) ? ` ${y}` : "")), days, rows.map(([y, m]) => days.map(n => {
      const d = `${y}-${two(m)}-${two(n)}`;
      return n > new Date(y, m, 0).getDate() || d < first || d > last ? null : { n: at(d), on: d, tip: `${full(d)}: ${plays(at(d))}` };
    })), "Plays on each day", 5, rows.map(([y, m]) => `${y}-${two(m)}`));
  };

  const when = () => {
    const sums = s.hours.map(h => h.reduce((a, b) => a + b, 0)), byHour = [...Array(24).keys()].map(h => s.hours.reduce((a, d) => a + d[h], 0));
    const top = a => a.indexOf(Math.max(...a));
    return html`<section><h2>When you ${type === "music" ? "listen" : "watch"}</h2>
      <p class="soft">Mostly on ${weekday(top(sums), "long")}s, and most often around ${hour(top(byHour))}.${s.timed < s.plays * 0.95 && ` Based on the ${num(s.timed)} plays with a known time.`}</p>
      ${grid(s.hours.map((_, d) => weekday(d, "short")), byHour.map((_, h) => h), s.hours.map((row, d) => row.map((n, h) => ({ n, tip: `${weekday(d, "long")}, ${hour(h)} to ${hour((h + 1) % 24)}: ${plays(n)}` }))),
        "Plays by day of the week and hour", 3)}</section>`;
  };

  const r = s.records, record = (title, value, text) => html`<div class="record"><h3>${title}</h3><strong>${value}</strong><span class="soft small">${text}</span></div>`;
  const records = [
    r.busiest_day && r.busiest_day.plays > 1 && record("Busiest day", on(r.busiest_day.date, plays(r.busiest_day.plays)), full(r.busiest_day.date)),
    r.streak && record("Longest streak", count(r.streak.days, "day"), `${short(r.streak.from)} to ${short(r.streak.to)}`),
    r.binge && r.binge.plays > 2 && record(type === "tv" ? "Biggest binge" : "Most of one artist in a day", name(r.binge.what), html`${plays(r.binge.plays)} on ${on(r.binge.date, full(r.binge.date))}`),
    r.repeat && r.repeat.plays > 2 && record("On repeat", html`<a href="${link("item", { id: r.repeat.what.item_id })}">${r.repeat.what.name}</a>`, html`${r.repeat.what.artist}, ${count(r.repeat.plays, "time")} on ${on(r.repeat.date, full(r.repeat.date))}`),
    r.comeback && record("Longest break before coming back", name(r.comeback.what), `${short(r.comeback.from)}, then not until ${short(r.comeback.to)}`),
    r.rewatched && record("Watched most", name(r.rewatched.what), count(r.rewatched.plays, "time")),
  ].filter(Boolean);

  const label = d => d.length === 4 ? d : q.period?.length === 4 ? month(+d.slice(5), "short") : pointName(d, true);
  const most = Math.max(...s.chapters.map(c => c.plays));
  const chapters = type !== "movie" && s.chapters.length > 2 && html`<section><h2>${s.long ? "Year by year" : "Month by month"}</h2><ol class="chapters">${s.chapters.filter(c => c.plays).reverse().map(c => html`<li>
    <span class="label">${on(c.date, label(c.date))}</span>${art(c.top.image, c.top.name, type !== "music")}
    <div class="what"><span>${name(c.top)} <span class="soft small">${num(c.top.plays)}</span></span>${c.track && html`<span class="soft small">Top song: <a href="${link("item", { id: c.track.item_id })}">${c.track.name}</a> by ${c.track.artist}</span>`}</div>
    <div class="meter" title="${plays(c.plays)}"><span><i style="width:${(c.plays / most * 100).toFixed(1)}%"></i></span>${num(c.plays)}</div></li>`)}</ol></section>`;

  /** Small columns for one favourite. They share a scale, so they can be compared. */
  const peak = Math.max(1, ...(s.favourites || []).flatMap(f => f.over_time));
  const spark = f => html`<div class="spark" role="group" aria-label="${f.name}: ${f.over_time.map((n, i) => `${label(s.chapters[i].date)} ${n}`).join(", ")}">${f.over_time.map((n, i) =>
    n ? html`<a href="${k.href(f, (path, params) => link(path, { ...params, period: s.chapters[i].date }))}" tabindex="-1" aria-label="${f.name}, ${label(s.chapters[i].date)}: ${plays(n)}" data-tip="${f.name}, ${label(s.chapters[i].date)}: ${plays(n)}"><i style="height:${Math.max(3, n / peak * 100).toFixed(1)}%"></i></a>`
      : html`<span data-tip="${f.name}, ${label(s.chapters[i].date)}: ${plays(0)}"></span>`)}</div>
    <div class="ends soft small"><span>${label(s.chapters[0].date)}</span><span>${label(s.chapters.at(-1).date)}</span></div>`;
  const favourites = s.favourites && s.chapters.length > 2 && html`<section><h2>Your favourites over time</h2><p class="soft">${plays(0).replace(/^\S+ /, "").replace(/^./, c => c.toUpperCase())} ${s.long ? "each year" : "each month"}, all to the same scale.</p>
    <div class="sparks">${s.favourites.map(f => html`<div><div class="who">${name(f)}<span class="soft small">${num(f.plays)}</span></div>${spark(f)}</div>`)}</div></section>`;

  const list = (rows, text) => html`<ul class="plays">${rows.map(w => html`<li>${art(w.image, w.name, type !== "music")}<div class="what"><span>${name(w)}</span><span class="soft small">${text(w)}</span></div></li>`)}</ul>`;
  const discoveries = s.discoveries.length > 0 && html`<section><h2>New to you</h2><p class="soft">${type === "tv" ? "Shows you first watched" : "Artists you first played"} in this period, most played first.</p>
    ${list(s.discoveries, w => `${plays(w.plays)}, first on ${date(w.first)}`)}</section>`;
  const now = new Date(), two = n => String(n).padStart(2, "0"), today = `${two(now.getMonth() + 1)}-${two(now.getDate())}`;
  const past = s.on_this_day.length > 0 && html`<section><h2>On this day</h2><ul class="plays">${s.on_this_day.map(y => html`<li><span class="label">${on(`${y.year}-${today}`, y.year)}</span>${art(y.top.image, y.top.name, type !== "music")}
    <div class="what"><span>${name(y.top)}</span><span class="soft small">${y.plays === y.top.plays ? plays(y.plays) : `${num(y.top.plays)} of ${plays(y.plays)} that day`}</span></div></li>`)}</ul></section>`;

  box.innerHTML = html`<dl class="facts"><div><dt>${type === "movie" ? "Films watched" : type === "tv" ? "Episodes watched" : "Plays"}</dt><dd>${num(s.plays)}</dd></div>
      <div><dt>Different ${k.things}</dt><dd>${num(s.different)}</dd></div>
      ${q.period && type !== "movie" && html`<div><dt>New ${k.things}</dt><dd>${num(s.new)}</dd></div>`}
      <div><dt>Days with a play</dt><dd>${num(s.active_days)}</dd></div></dl>
    <section><h2>${s.long ? "Every month" : "Every day"}</h2>${calendar()}</section>
    ${records.length > 0 && html`<section><h2>Records</h2><div class="records">${records}</div></section>`}
    ${s.timed > 0 && when()}${chapters}${favourites}
    ${type !== "movie" && s.chapters.length > 2 && html`<section><h2>${type === "tv" ? "Shows you watched" : "Artists you played"} for the first time</h2><div id="fresh"></div></section>`}
    ${type === "movie" && s.chapters.length > 1 && html`<section><h2>${s.long ? "Films each year" : "Films each month"}</h2><div id="films"></div></section>`}
    ${s.decades?.length > 1 && html`<section><h2>When your films were made</h2><div id="decades"></div></section>`}
    <div class="two">${discoveries}${past}</div>`;
  const fresh = document.getElementById("fresh"), films = document.getElementById("films"), decades = document.getElementById("decades");
  if (fresh) chart(fresh, s.chapters.map(c => ({ date: c.date, plays: c.new })), `new ${k.thing}`, p => then(p.date));
  if (films) chart(films, s.chapters.map(c => ({ date: c.date, plays: c.plays })), "film", p => then(p.date));
  if (decades) chart(decades, s.decades.map(d => ({ date: `${d.decade}s`, plays: d.plays })), "film");
  // Going back returns to the same place on the page.
  if (back) scrollTo(0, back);
  box.onclick = e => { if (e.target.closest("a")) history.replaceState({ insights: scrollY }, ""); };
}
