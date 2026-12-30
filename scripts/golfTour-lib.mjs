// Reads Simulator Golf Tour pages (simulatorgolftour.com). Pure: text in, data out. Tested in golfTour.test.mjs.
// The site has no data feed: its own pages load small pieces of HTML, and these functions pick the numbers out of them.
const ENT = { amp: "&", lt: "<", gt: ">", quot: '"', nbsp: " ", "#39": "'", "#039": "'" };
export const text = (h) => String(h ?? "").replace(/<(script|style)\b.*?<\/\1>/gs, " ").replace(/<[^>]*>/g, " ").replace(/&(#?\w+);/g, (m, k) => ENT[k] ?? m).replace(/\s+/g, " ").trim();
const cells = (row) => [...row.matchAll(/<t[dh]\b.*?<\/t[dh]>/gs)].map((m) => text(m[0]));
/** "+6", "E" or "-2" as a number. Null for anything else. */
export const toPar = (s) => { const t = String(s ?? "").trim(); return t === "E" ? 0 : /^[+-]?\d+(\.\d+)?$/.test(t) ? +t : null; };
/** "12-27-2026" or "Dec 28, 2026" as "2026-12-27". */
export const isoDay = (s) => {
  const a = String(s ?? "").match(/(\d{1,2})-(\d{1,2})-(\d{4})/); if (a) return `${a[3]}-${a[1].padStart(2, "0")}-${a[2].padStart(2, "0")}`;
  const b = String(s ?? "").match(/([A-Z][a-z]{2})[a-z]* (\d{1,2}), (\d{4})/), m = b ? "JanFebMarAprMayJunJulAugSepOctNovDec".indexOf(b[1]) / 3 + 1 : 0;
  return m >= 1 && Number.isInteger(m) ? `${b[3]}-${String(m).padStart(2, "0")}-${b[2].padStart(2, "0")}` : null;
};
/** The tour's page in the site menu for one mode ("autoputt" or "standard"). It always points at the current season. */
export function tourIds(html, mode) {
  const out = {};
  for (const m of html.matchAll(/data-site-mode='(\w+)'[^>]*>\s*<a [^>]*href='\/tour\/(\d+)'[^>]*>(.*?)<\/a>/gs)) if (m[1] === mode) out[text(m[3])] ??= m[2];
  return out;
}
/** A season's events, newest first. */
export function events(html) {
  return html.split(/<article class='sgt-event-card'>/).slice(1).map((c) => {
    const id = c.match(/\/tournament\/(\d+)/)?.[1], pick = (k) => text(c.match(new RegExp(`class='${k}[^']*'[^>]*>(.*?)</`, "s"))?.[1]), when = pick("event-date");
    return id && { id, name: eventName(pick("event-card-name")), course: pick("event-card-course"), end: isoDay(when), active: /ends/i.test(when) };
  }).filter(Boolean);
}
export const eventName = (s) => text(s).replace(/\s*\[[^\]]*\]\s*$/, "");

/** Leaderboard rows in the site's order. `place` is among everyone; `final` only among those who finished every round. */
export function board(html) {
  return [...html.matchAll(/<tr class='([^']*)' data-player-name='([^']*)'>(.*?)<\/tr>/gs)].map((m) => {
    const c = cells(m[3]), at = c.findIndex((x) => /^SCORECARD/.test(x)), player = text(m[2]), rest = c.slice(at + 1), total = toPar(rest.at(-1));
    if (at < 1) return null;
    const rounds = rest.slice(0, -1).map((x) => { const r = x.match(/^(E|[+-]\d+) ?(F|\((\d+)\))?$/); return r && { toPar: toPar(r[1]), thru: r[2] === "F" ? 18 : r[3] ? +r[3] : null }; }).filter(Boolean);
    const place = /^\d+$/.test(c[0]) ? +c[0] : null, final = /^\d+$/.test(c[1]) ? +c[1] : null, out = /^(DNF|DQ|WD|MC|CUT)$/i.test(c[0]) ? c[0].toUpperCase() : null;
    return { player, card: m[3].match(/\/scorecard\/\d+\/(\d+)/)?.[1] || null, place, final, out, rounds, total };
  }).filter(Boolean);
}
/** An event page: name, course, dates and each round's tees, slope and rating. */
export function eventPage(html) {
  // "December 27, 2026 - January 4, 2027", "August 23 - September 1, 2026" or "December 14 - 21, 2026"
  const MONTH = "(?:January|February|March|April|May|June|July|August|September|October|November|December)", d = text(html).match(new RegExp(`(${MONTH}) (\\d{1,2})(?:, (\\d{4}))? - (?:(${MONTH}) )?(\\d{1,2}), (\\d{4})`)), rounds = [];
  const dates = d && [null, `${d[1]} ${d[2]}, ${d[3] || d[6]}`, `${d[4] || d[1]} ${d[5]}, ${d[6]}`];
  for (const block of html.split(/<dl class='round-settings'>/).slice(1)) {
    const s = Object.fromEntries([...block.split("</dl>")[0].matchAll(/<dt>(.*?)<\/dt>\s*<dd>(.*?)<\/dd>/gs)].map((m) => [text(m[1]).toLowerCase(), text(m[2])]));
    if (!s.tees && !s.slope) continue;
    rounds.push({ tees: s.tees || null, slope: +s.slope || null, rating: +s.rating || null, wind: s.wind || null, greens: s.greens || null });
  }
  return { start: isoDay(dates?.[1]), end: isoDay(dates?.[2]), rounds };
}
const table = (json) => { const j = JSON.parse(json); return { ...j, rows: [...String(j.table).matchAll(/<tr\b.*?<\/tr>/gs)].map((m) => ({ html: m[0], c: cells(m[0]) })) }; };
/** The player's rounds on one tour, from the profile. Dates are the event's first day, not the day it was played. */
export function playerRounds(json) {
  return table(json).rows.map(({ html, c }) => {
    const m = html.match(/\/scorecard\/(\d+)\/(\d+)/); if (!m || c.length < 8) return null;
    return { event: m[1], card: m[2], name: eventName(c[0]), date: isoDay(c[1]), round: +c[2], slope: +c[3] || null, rating: +c[4] || null, diff: toPar(c[5]), toPar: toPar(c[7]) };
  }).filter((r) => r && r.toPar != null);
}
/** World ranking now, and by week. The site charts it as negative numbers so that better is higher. */
export function ranking(summary, details) {
  const f = text(summary), rank = f.match(/WGR rank ([\d,]+)/i)?.[1], points = f.match(/WGR points ([\d.]+)/i)?.[1], d = JSON.parse(details);
  const history = (d.chartLabels || []).map((l, i) => ({ date: String(l).slice(0, 10), rank: Math.abs(d.chartData[i]) })).filter((x) => x.rank);
  return { rank: rank ? +rank.replace(/,/g, "") : null, points: points ? +points : null, history };
}
/** The tour's handicap. Its "+1.2" is 1.2 over scratch, not a "plus" handicap: it is the average of the results used. */
export function tourHandicap(html) { const m = html.match(/profile-hcp-value'>\s*([+-]?[\d.]+|E)/); return m ? { value: toPar(m[1]), updated: isoDay(text(html).match(/Updated ([\d-]+)/)?.[1]) } : null; }
/** Hole by hole, one entry per round. Holes not played yet are null. */
export function scorecard(html) {
  return html.split(/ROUND \d+<\/h2>/).slice(1).map((b, i) => {
    const row = (name) => { const r = b.split("<tr ").find((x) => text(`<tr ${x}`).startsWith(name)); return r ? [...r.matchAll(/<td\b(.*?)<\/td>/gs)].filter((m) => !/highlight/.test(m[1])).slice(1, 19).map((m) => { const v = text(`<td${m[1]}`); return /^\d+$/.test(v) && +v > 0 ? +v : null; }) : []; };
    return { round: i + 1, par: row("PAR"), index: row("INDEX"), score: row("GROSS") };
  }).filter((r) => r.par.length === 18 && r.par.every(Boolean) && r.score.some(Boolean));
}

const same = (a, b) => String(a).toLowerCase() === String(b).toLowerCase();
/** One event as kept in the history. */
export function outcome(ev, rows, player) {
  const me = rows.find((r) => same(r.player, player)); if (!me) return null;
  const done = rows.filter((r) => r.final != null), lead = rows.find((r) => r.place === 1);
  return { place: me.place, final: me.final, out: me.out, total: me.total, finishers: done.length, field: rows.length, lead: lead?.total ?? null, winner: ev.active ? null : lead?.player ?? null, tied: rows.filter((r) => r.place != null && r.total === me.total).length };
}
