// Golf Sim's Tournaments tab: copies the owner's Simulator Golf Tour results into Firestore (golf-tour.yml, about hourly).
// Who and which tours come from apps/golf/users/{uid}/tour/config { player, mode, tours: [] }, never from this public repo,
// and the log only has counts. Writes tour/summary and one tour/event-{id} per event (leaderboard, settings, own cards).
// Gentle on purpose: one request at a time with a pause, finished events are read once, and the profile only when something changed.
import { openStore } from "./store.mjs";
import * as P from "./golfTour-lib.mjs";

const SITE = "https://simulatorgolftour.com", DAY = 86400000, PAUSE = +(process.env.TOUR_PAUSE ?? 700);
let asked = 0;
async function get(path, mode) {
  if (asked++) await new Promise((r) => setTimeout(r, PAUSE));
  const r = await fetch(SITE + path, { headers: { cookie: `sgt_site_mode=${mode === "autoputt" ? 2 : 1}`, "user-agent": "golf-sim-dashboard (personal, about hourly)" }, signal: AbortSignal.timeout(30000) });
  if (!r.ok) throw new Error(`the tour site answered ${r.status}`);
  return r.text();
}

/** Copied under 45 minutes ago. Runs you start by hand always go ahead. */
export const fresh = (prev, now = Date.now(), event = process.env.GITHUB_EVENT_NAME) => event !== "workflow_dispatch" && !!prev?.checkedAt && now - prev.checkedAt < 45 * 60000;

export async function update({ config, prev, readEvent, fetchPage = get, now = Date.now() }) {
  const { player, mode = "autoputt", tours: wanted } = config, at = (p) => fetchPage(p, mode), who = `/sgt-api/profile/${encodeURIComponent(player)}`, writes = {}, today = new Date(now).toISOString().slice(0, 10);
  const ids = P.tourIds(await at("/terms"), mode), tours = [], active = [], seen = new Map((prev?.events || []).map((e) => [e.id, e]));
  for (const name of wanted) {
    if (!ids[name]) continue;
    const list = P.events(await at(`/sgt-api/tour/${ids[name]}/events`)); if (!list.length) continue;
    tours.push({ name, id: ids[name], recent: list.slice(0, 6).map(({ id, name, course, end, active }) => ({ id, name, course, end, active })) });
    for (const e of list) { if (e.active) active.push({ ...e, tour: name }); if (seen.has(e.id)) Object.assign(seen.get(e.id), { course: e.course, end: e.end, active: e.active }); }
  }
  if (!tours.length) throw new Error("no tours found: the site's menu or event list may have changed"); // keep the last good copy
  const row = (rows) => { const me = rows.find((r) => r.player.toLowerCase() === player.toLowerCase()); return me ? JSON.stringify([me.out, me.total, me.rounds]) : ""; };

  const played = (rows) => rows.some((r) => r.player.toLowerCase() === player.toLowerCase() && r.rounds.length);

  // This week's leaderboards, every time.
  let changed = false;
  for (const e of active) {
    const rows = P.board(await at(`/sgt-api/leaderboard/${e.id}`)), old = await readEvent(e.id);
    const page = old?.start ? { start: old.start, end: old.end, settings: old.settings } : await at(`/tournament/${e.id}`).then(P.eventPage).then((x) => ({ start: x.start, end: x.end, settings: x.rounds }));
    if (!rows.length && old?.rows?.length) { writes[e.id] = old; continue; }
    if (row(rows) !== row(old?.rows || [])) changed = true;
    writes[e.id] = { id: e.id, name: e.name, course: e.course, tour: e.tour, ...page, active: true, rows, cards: old?.cards || [] };
  }
  // Events that were on last time and have ended: read once more for the final places.
  const ended = [...seen.values()].filter((e) => !e.closed && !active.some((a) => a.id === e.id));

  // Profile: when your row moved, an event closed, or once a day.
  let { rounds = [], ranking = null, handicap = null, profileAt = 0 } = prev || {};
  if (changed || ended.length || !prev || now - profileAt > DAY) {
    const all = [];
    for (const t of wanted) all.push(...P.playerRounds(await at(`${who}/roundsDetail/${encodeURIComponent(t).replace(/%2B/g, "+")}${mode === "autoputt" ? "AP" : ""}`)).map((r) => ({ ...r, tour: t })));
    if (all.length >= rounds.length) rounds = all; // a short answer is a bad one: rounds don't disappear
    const w = P.ranking(await at(`${who}/wgr`), await at(`${who}/wgrDetails`)); if (w.rank || !ranking) ranking = w;
    handicap = P.tourHandicap(await at(`${who}/hcpSummary`)) || handicap; profileAt = now;
  }
  // Every event played: leaderboard, course and own scorecards. Finished ones are only read once.
  for (const id of new Set([...rounds.map((r) => r.event), ...ended.map((e) => e.id), ...active.filter((e) => played(writes[e.id].rows)).map((e) => e.id)])) {
    const mine = rounds.filter((r) => r.event === id), live = active.find((e) => e.id === id), old = seen.get(id); if (old?.closed) continue;
    let ev = writes[id];
    if (!ev) {
      const rows = P.board(await at(`/sgt-api/leaderboard/${id}`)), html = await at(`/tournament/${id}`), page = P.eventPage(html);
      const course = tours.flatMap((t) => t.recent).find((e) => e.id === id)?.course || old?.course || P.text(html.match(/<meta property='og:description' content='([^']*)'/)?.[1]).split(/ [|•·-] /).at(-1) || "";
      ev = writes[id] = { id, name: mine[0]?.name || old?.name, course, tour: mine[0]?.tour || old?.tour, start: page.start, end: page.end, settings: page.rounds, active: false, rows, cards: [] };
    }
    const card = mine[0]?.card || ev.rows.find((r) => r.player.toLowerCase() === player.toLowerCase())?.card;
    if (card && (changed || !live || !ev.cards.length)) { const c = P.scorecard(await at(`/sgt-api/scorecard/${id}/${card}/indv`)); if (c.length >= ev.cards.length) ev.cards = c; }
    seen.set(id, { id, name: ev.name, course: ev.course, tour: ev.tour, start: ev.start, end: ev.end, active: !!live, ...P.outcome(ev, ev.rows, player), closed: !live && !!ev.rows.length && (ev.end || today) < today });
  }
  const events = [...seen.values()].sort((a, b) => String(b.start).localeCompare(String(a.start)) || Number(b.id) - Number(a.id));
  return { summary: { player, mode, tours, active: active.map((e) => e.id), events, rounds, ranking, handicap, profileAt, checkedAt: now }, writes };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const store = await openStore(); if (!store) { console.log("Firestore isn't available (no key, or today's budget is used up): skipped"); process.exit(0); }
  const { getFirestore } = await import("firebase-admin/firestore"), db = getFirestore();
  let failed = 0;
  for (const { path: base } of await db.collection("apps/golf/users").listDocuments()) {
    const config = (await db.doc(`${base}/tour/config`).get()).data(); if (!config?.player || !config.tours?.length) continue;
    try {
      const prev = await store.read(`${base}/tour/summary`); if (fresh(prev)) { console.log("ok: copied less than 45 minutes ago, skipped"); continue; }
      const { summary, writes } = await update({ config, prev, readEvent: (id) => store.read(`${base}/tour/event-${id}`) });
      let n = 0; for (const [id, d] of Object.entries(writes)) if (await store.put(`${base}/tour/event-${id}`, d, {}, { replace: true })) n++;
      await store.put(`${base}/tour/summary`, summary, {}, { replace: true });
      console.log(`ok: ${summary.active.length} events on, ${summary.events.length} played, ${n} event documents changed, ${asked} pages read`);
    } catch (e) { failed++; console.error(`failed: ${e.message}`); } // the last good copy stays up
  }
  process.exit(failed ? 1 : 0);
}
