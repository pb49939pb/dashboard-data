import test from "node:test";
import assert from "node:assert/strict";
import * as P from "./golfTour-lib.mjs";
import { update, fresh } from "./golfTour.mjs";

// Made-up players, in the site's markup.
const rd = (x) => `<td class='round'>${x}</td>`;
const row = (name, id, place, final, rounds, total) => `<tr class='finished-card' data-player-name='${name}'> <td>${place}</td>${final == null ? "" : `<td>${final}</td>`}<td class='player'><a href='/profile/${name}'>${name}</a></td><td class='scorecard'><a href='/scorecard/9/${id}'><span>SCORECARD</span><span>CARD</span></a></td><td> </td>${rounds.map(rd).join("")}<td class='total'>${total}</td> </tr>`;
const boardHtml = `<table>${row("Ann", 1, 1, 1, ["-2 <span>F</span>", "E <span>F</span>"], "-2")}${row("Me", 2, 2, "", ["+3 <span>(12)</span>", ""], "+3")}${row("Bo", 3, 3, 2, ["+1 <span>F</span>", "+2 <span>F</span>"], "+3")}${row("Cy", 4, "DNF", null, ["+1 <span>F</span>", ""], "+1")}</table>`;
const nav = `<li data-site-mode='standard' class='x'><a class='d' href='/tour/1'>WEB+</a></li><li data-site-mode='autoputt' class='x'><a class='d' href='/tour/2'>WEB+</a></li>`;
const card = (id, when, name) => `<article class='sgt-event-card'><a href='/tournament/${id}'><span class='event-date'>${when}</span></a><a href='/tournament/${id}' class='event-card-name x'>${name} [WEB+AP]</a><div class='event-card-course y'>Fox &amp; Hound HD</div></article>`;
const page = `<p>January 2, 2027 - January 9, 2027</p><dl class='round-settings'><div><dt>TEES</dt> <dd>Blue</dd></div><div><dt>SLOPE</dt> <dd>138</dd></div><div><dt>RATING</dt> <dd>70.4</dd></div></dl>`;
const holes = (label, f) => `<tr class='r'><td>${label}</td>${Array.from({ length: 18 }, (_, i) => `<td>${f(i)}</td>${i === 8 ? "<td class='highlight'>36</td>" : ""}`).join("")}<td class='highlight'>36</td><td class='highlight'>72</td> `;
const cardHtml = `<h2>ROUND 1</h2><table>${holes("PAR", () => 4)}${holes("INDEX", (i) => i + 1)}${holes("GROSS", (i) => (i < 12 ? 5 : 0))}${holes("NET", () => 4)}</table>`;
const rounds = (list) => JSON.stringify({ table: `<tr><th>EVENT</th></tr>${list.map((r) => `<tr><td><a href='/scorecard/${r[0]}/2'>Old Cup [WEB+AP]</a></td><td>12-01-2026</td><td>${r[1]}</td><td>120</td><td>70.1</td><td>+2.5</td><td>+3</td><td>${r[2]}</td></tr>`).join("")}` });

test("scores and dates", () => {
  assert.deepEqual(["E", "+6", "-2.5", "F", ""].map(P.toPar), [0, 6, -2.5, null, null]);
  assert.deepEqual(["12-07-2026", "ENDS Jan 4, 2027", "January 14, 2027", "soon"].map(P.isoDay), ["2026-12-07", "2027-01-04", "2027-01-14", null]);
});
test("the menu gives the season page for the right putting mode", () => assert.deepEqual(P.tourIds(nav, "autoputt"), { "WEB+": "2" }));
test("leaderboard rows", () => {
  const b = P.board(boardHtml); assert.equal(b.length, 4);
  assert.deepEqual(b[0], { player: "Ann", card: "1", place: 1, final: 1, out: null, rounds: [{ toPar: -2, thru: 18 }, { toPar: 0, thru: 18 }], total: -2 });
  assert.deepEqual([b[1].place, b[1].final, b[1].rounds], [2, null, [{ toPar: 3, thru: 12 }]]); assert.deepEqual([b[3].place, b[3].out, b[3].total], [null, "DNF", 1]);
});
test("where you finished", () => { const o = P.outcome({ active: false }, P.board(boardHtml), "me"); assert.deepEqual([o.place, o.finishers, o.field, o.lead, o.winner, o.tied], [2, 2, 4, -2, "Ann", 2]); });
test("event settings and scorecard", () => {
  assert.deepEqual(P.eventPage(page), { start: "2027-01-02", end: "2027-01-09", rounds: [{ tees: "Blue", slope: 138, rating: 70.4, wind: null, greens: null }] });
  const days = (t) => { const x = P.eventPage(`<p>${t}</p>`); return [x.start, x.end]; };
  assert.deepEqual(days("December 14 - 21, 2026"), ["2026-12-14", "2026-12-21"]); assert.deepEqual(days("August 23 - September 1, 2026"), ["2026-08-23", "2026-09-01"]);
  const [c] = P.scorecard(cardHtml); assert.equal(c.par.length, 18); assert.equal(c.index[17], 18); assert.deepEqual(c.score.slice(11, 13), [5, null]);
});
test("the tour's handicap and ranking", () => {
  assert.deepEqual(P.tourHandicap(`<span>Updated 12-29-2026</span><div class='profile-hcp-value'>+1.2</div>`), { value: 1.2, updated: "2026-12-29" });
  assert.deepEqual(P.ranking("<b>WGR rank</b> 1,283 <b>WGR points</b> 0.6", JSON.stringify({ chartLabels: ["2026-12-29 00:00:08"], chartData: [-1283] })), { rank: 1283, points: 0.6, history: [{ date: "2026-12-29", rank: 1283 }] });
});

const site = (o = {}) => { const log = []; return { log, fetchPage: async (p) => { log.push(p); for (const [k, v] of Object.entries({ "/terms": nav, "/sgt-api/tour/2/events": card(9, "ENDS Jan 9, 2027", "New Cup") + card(8, "Jan 2, 2027", "Skipped"), "/leaderboard/": boardHtml, "/tournament/": page, "/roundsDetail/WEB+AP": rounds([["7", 1, "+3"], ["7", 2, "E"]]), "/wgrDetails": `{"chartLabels":[],"chartData":[]}`, "/wgr": "WGR rank 5 WGR points 1", "/hcpSummary": "", "/indv": cardHtml, ...o })) if (p.includes(k)) return v; throw Error(p); } }; };
const config = { player: "me", tours: ["WEB+"] }, now = Date.parse("2027-01-05T12:00:00Z"), none = async () => null;
test("first run, then a quiet hour, then a finished event", async () => {
  const a = site(), one = await update({ config, prev: null, readEvent: none, fetchPage: a.fetchPage, now });
  assert.deepEqual(one.summary.events.map((e) => [e.id, e.active, e.place]), [["9", true, 2], ["7", false, 2]].sort((x, y) => y[0] - x[0])); assert.equal(one.summary.rounds.length, 2); assert.equal(one.writes[9].cards.length, 1);
  const b = site(), kept = one.writes; one.summary.events.find((e) => e.id === "7").closed = true;
  const two = await update({ config, prev: one.summary, readEvent: async (id) => kept[id], fetchPage: b.fetchPage, now: now + 3600000 });
  assert.deepEqual(b.log, ["/terms", "/sgt-api/tour/2/events", "/sgt-api/leaderboard/9"]); assert.equal(two.summary.events.length, 2);
  const c = site({ "/sgt-api/tour/2/events": card(9, "Jan 9, 2027", "New Cup") }), three = await update({ config, prev: two.summary, readEvent: async (id) => kept[id], fetchPage: c.fetchPage, now: now + 6 * 86400000 });
  const e = three.summary.events.find((x) => x.id === "9"); assert.deepEqual([e.active, e.closed, e.winner], [false, true, "Ann"]); assert.deepEqual(three.summary.active, []);
});
test("a changed site fails instead of wiping what's saved", async () => {
  await assert.rejects(update({ config, prev: null, readEvent: none, fetchPage: site({ "/terms": "<p>new menu</p>" }).fetchPage, now }), /no tours found/);
  const old = { rows: P.board(boardHtml), cards: [], start: "2027-01-02" }, r = await update({ config, prev: { events: [], rounds: [1, 2, 3], profileAt: now }, readEvent: async () => old, fetchPage: site({ "/leaderboard/": "" , "/roundsDetail/WEB+AP": rounds([]) }).fetchPage, now });
  assert.equal(r.writes[9].rows.length, 4);
});
test("a recent copy is skipped, unless you start the run yourself", () => {
  const at = (min) => ({ checkedAt: now - min * 60000 });
  assert.equal(fresh(at(10), now, "workflow_run"), true); assert.equal(fresh(at(50), now, "schedule"), false); assert.equal(fresh(at(10), now, "workflow_dispatch"), false); assert.equal(fresh(null, now, "schedule"), false);
});
