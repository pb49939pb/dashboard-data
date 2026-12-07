// The public cap table (2026-12-07, replaces the CapWages import): every NHL contract we know of from the free
// contracts list (scripts/contracts.py: NHL.com releases, ProHockeyRumors, Wikipedia) and each team's cap count,
// in the shape the site has read since October (per player cap hit by season, deal end, RFA/UFA at the end,
// entry-level flag, roster status; per team what counts against the cap).
//
// What it can't know (the site says so where it matters):
//   - clauses (no-trade / no-move): the free sources don't list them reliably, so `clauses: false`
//   - buyouts, retained salary and LTIR: not in the free sources; team totals leave them out
//   - injured reserve vs. the active roster: the NHL roster feed lists both; a signed player on no NHL roster is
//     counted as in the minors (only the part above the league minimum + $375K counts)
//   - a cap hit no source has reported: counted at the league minimum in the team total (every NHL contract is at
//     least that) and listed in `est`, so the site can call the team's count a lower bound
// RFA/UFA at the end of a deal is estimated from age (entry-level or 26 and younger on July 1 -> RFA).
//
//   node scripts/capTable.mjs     reads public/hockey/contracts.json and public/hockey/injuries.json (current.rosters)
//                                 writes public/hockey/capTable.json (published by publish.mjs as hockey/capTable, public)
// Prints counts only: this repository and its Actions logs are public.
import { readFile, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";

export const CEILING = { 2026: 104_000_000 }; // season start year -> upper limit (SEASON_RULES in hockey-web/lab.js)
export const LEAGUE_MIN = { 2026: 850_000 };
export const ELC_HIT = 1_025_000; // an entry-level deal without a reported cap hit (VAL.eloCap in hockey-web/lab.js)
const buriedAt = (y) => (LEAGUE_MIN[y] ?? LEAGUE_MIN[2026]) + 375_000;
const minAt = (y) => LEAGUE_MIN[y] ?? LEAGUE_MIN[2026];
const num = (v) => (v === null || v === undefined || v === "" || !Number.isFinite(Number(v)) ? null : Number(v));

/** RFA or UFA when a deal ending after season `end` runs out (estimated from age on July 1 after it). */
export function expiryAt(born, end, elc) {
  if (elc) return "RFA";
  const by = born ? Number(String(born).slice(0, 4)) : null;
  if (!by || !end) return null;
  return end + 1 - by <= 26 ? "RFA" : "UFA";
}

/** contracts.json rows + the NHL's current rosters -> the cap table document. */
export function buildCapTable(contracts, rosters, { now = new Date() } = {}) {
  const y0 = Number(String(contracts.season || "").slice(0, 4)) || (now.getUTCMonth() >= 6 ? now.getUTCFullYear() : now.getUTCFullYear() - 1);
  const years = Array.from({ length: 8 }, (_, i) => y0 + i);
  const onRoster = new Map(); // id -> team (the NHL's current rosters, injured players included)
  for (const [t, list] of Object.entries(rosters || {})) for (const [id] of list) onRoster.set(Number(id), t);
  const players = [], seen = new Set();
  for (const r of contracts.players || []) {
    const id = num(r.id); if (!id || seen.has(id)) continue; seen.add(id);
    const team = onRoster.get(id) ?? r.team ?? null;
    const start = num(r.start), end = num(r.end), aav = num(r.aav), signed = r.status === "signed" && end != null && end >= y0;
    const elc = !!r.elc && !(num(r.term) > 3);
    const hit = aav ?? (elc ? ELC_HIT : null), est = aav == null;
    const nx = r.next && num(r.next.start) > (end ?? y0) ? r.next : null;
    const hits = years.map((y) => {
      if (signed && y >= (start ?? y0) && y <= end) return hit;
      if (nx && y >= num(nx.start) && y <= num(nx.end)) return num(nx.aav);
      return null;
    });
    const expiry = signed ? expiryAt(r.born, end, elc) : null;
    const endLast = nx ? num(nx.end) : signed ? end : null;
    const row = { id, name: r.name || undefined, pos: r.pos || undefined, team, s: !team ? null : onRoster.has(id) ? "NHL" : signed ? "Minor" : null,
      hits, end: signed ? end : null, endLast, expiry, expLast: nx ? expiryAt(r.born, num(nx.end), !!nx.elc) : expiry, clause: null, elc,
      from: signed ? start ?? undefined : undefined, est: signed && est ? (elc ? "elc" : "unknown") : undefined };
    if (signed && start != null && start < y0 && hit != null) row.past = Array.from({ length: y0 - start }, (_, i) => [start + i, hit]);
    if (!signed && end != null && end < y0) row.lastDeal = { end, expiry: expiryAt(r.born, end, elc) };
    if (!signed && !row.lastDeal && !onRoster.has(id)) continue; // no deal and no roster spot: not part of any team's cap
    players.push(row);
  }
  // roster players the contracts list doesn't have at all (a call-up, a signing it hasn't caught yet)
  for (const [id, t] of onRoster) if (!seen.has(id)) players.push({ id, team: t, s: "NHL", hits: years.map(() => null), end: null, endLast: null, expiry: null, expLast: null, clause: null, elc: false, est: "unknown" });

  const teams = {};
  for (const t of Object.keys(rosters || {})) teams[t] = {};
  for (const [i, y] of years.entries()) {
    for (const t of Object.keys(teams)) teams[t][y] = { players: 0, buyouts: 0, retained: 0, all: 0, ltir: 0, retainedN: 0, overlapAlt: 0, overlaps: [], n: 0, unverified: [], est: [], estAmt: 0 };
    for (const p of players) {
      const T = teams[p.team]?.[y]; if (!T) continue;
      let h = p.hits[i];
      if (h == null) {
        // this season: a roster player whose cap hit no source reported counts at least the league minimum
        if (i !== 0 || p.s !== "NHL" || p.lastDeal) continue;
        h = minAt(y); T.est.push(p.id); T.estAmt += h;
      } else if (p.est === "elc" || p.est === "unknown") { T.est.push(p.id); T.estAmt += h; }
      const counted = i === 0 && p.s === "Minor" ? Math.max(0, h - buriedAt(y)) : h;
      T.players += counted; T.all += counted; if (counted > 0) T.n++;
    }
  }
  const body = { years, players, teams };
  const version = createHash("sha1").update(JSON.stringify(body)).digest("hex").slice(0, 12);
  return {
    source: "contracts", version, importedAt: contracts.builtAt || now.toISOString(), builtAt: now.toISOString(), contractsAt: contracts.newsAt || contracts.builtAt || null,
    clauses: false, buyouts: false,
    method: "Cap hits and terms from the contracts list (NHL.com team releases, ProHockeyRumors, Wikipedia); team totals count every signed player at his cap hit, a player on no NHL roster only above the league minimum + $375K, and a roster player with no reported cap hit at the league minimum. Clauses, buyouts, retained salary and LTIR aren't in these sources. RFA/UFA at a deal's end is estimated from age (26 and younger, or entry-level, -> RFA).",
    years, ceiling: Object.fromEntries(years.map((y) => [y, CEILING[y] ?? null])), buriedAt: Object.fromEntries(years.map((y) => [y, buriedAt(y)])), players, teams,
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const read = (p) => readFile(p, "utf8").then(JSON.parse, () => null);
  // tonight's contract news if it ran, else last night's stored list (restore.mjs); tonight's rosters (injuries.mjs)
  const contracts = (await read("public/hockey/contracts.json")) || (await read(`${process.env.PREV_DIR || "prev"}/hockey/contracts.json`)), inj = await read("public/hockey/injuries.json");
  const rosters = inj?.current?.rosters;
  if (!contracts?.players?.length || !rosters || Object.keys(rosters).length < 32) {
    console.log(`cap table: not built (contracts ${contracts?.players?.length ?? 0} rows, rosters for ${Object.keys(rosters || {}).length} teams); last night's is kept`);
    process.exit(0);
  }
  const doc = buildCapTable(contracts, rosters);
  const y = doc.years[0], known = doc.players.filter((p) => p.hits[0] != null && !p.est).length, est = doc.players.filter((p) => p.est).length;
  await writeFile("public/hockey/capTable.json", JSON.stringify(doc));
  console.log(`cap table ${y}: ${doc.players.length} players (${known} reported cap hits, ${est} estimated or unknown), ${Object.keys(doc.teams).length} teams`);
}
