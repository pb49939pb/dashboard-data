// Every row of an NHL stats API list (api.nhle.com/stats/rest/...), a page at a time.
// The API stopped honoring limit=-1 in November 2026: it now returns at most 100 rows whatever the limit, with the
// true count in `total`. Reading one page left most skaters' official assists, points and games played frozen at
// their last full read (Points < Goals + Assists, B304 and later), goalie starts and official GP counted from 100
// game logs (B305, B320) and shooting hands known for ~200 players (B352). This walks `start` in pages of 100 on a
// stable sort and checks the count against `total`; a page that fails, or a short total, throws, so callers keep
// their stored values exactly as they did when the one request failed.
const UA = { "user-agent": "pat-dashboard (personal, low volume)" };
const plainGet = async (url) => { const r = await fetch(url, { headers: UA }); if (!r.ok) throw new Error(`${r.status} ${url}`); return r.json(); };

// Since mid-December 2026 the API answers only the query shapes nhl.com itself sends; anything else is a 400
// "Unsupported request (SEASON | PARAM | GAME_OR_PLAYER_ID ...)", which most callers caught as "keep last night's":
//   isAggregate, isGame, sort, start, limit, cayenneExp, in that order; a sort; limit 1..100 (no -1);
//   cayenneExp "gameTypeId=G and seasonId<=S and seasonId>=S", or 'gameDate<="D2 23:59:59" and gameDate>="D1" and
//   gameTypeId=G' (season and dates can't be combined); no playerId/gameId filters; a list stops at 10,000 rows
//   (total says 10000 and later pages are empty), so game-by-game lists that big are read in date windows.
// Callers keep writing the old form (…?isAggregate=false&isGame=true&cayenneExp=seasonId=S%20and%20gameTypeId=2);
// canonical() rewrites it.
const CAP = 10_000;

/** A sort the API accepts for this list, so pages don't overlap or skip rows. */
function stableSort(url) {
  const byGame = /[?&]isGame=true/.test(url);
  const id = /\/team\//.test(url) ? "teamId" : "playerId";
  return JSON.stringify([...(byGame ? [{ property: "gameId", direction: "ASC" }] : []), { property: id, direction: "ASC" }]);
}

/** The old-style URL -> { base, isAggregate, isGame, sort, season, gameType }. */
export function parseStatsUrl(url) {
  const u = new URL(url), q = u.searchParams, exp = q.get("cayenneExp") || "";
  const season = exp.match(/seasonId\s*(?:<=|>=|=)\s*(\d{8})/)?.[1] ?? null;
  const gameType = Number(exp.match(/gameTypeId\s*=\s*(\d)/)?.[1] ?? 2);
  if (/playerId|gameId/.test(exp)) throw new Error(`NHL stats: the API no longer filters by player or game (${url})`);
  if (!season) throw new Error(`NHL stats: no season in ${url}`);
  return { base: `${u.origin}${u.pathname}`, isAggregate: q.get("isAggregate") === "true", isGame: q.get("isGame") === "true",
    sort: q.get("sort") || stableSort(url), season, gameType };
}

/** One page in the API's required shape. dates = [from, to] (YYYY-MM-DD) replaces the season. */
export function canonical(p, start, limit, dates = null) {
  const exp = dates ? `gameDate<="${dates[1]} 23:59:59" and gameDate>="${dates[0]}" and gameTypeId=${p.gameType}`
    : `gameTypeId=${p.gameType} and seasonId<=${p.season} and seasonId>=${p.season}`;
  return `${p.base}?isAggregate=${p.isAggregate}&isGame=${p.isGame}&sort=${encodeURIComponent(p.sort)}&start=${start}&limit=${limit}&cayenneExp=${encodeURIComponent(exp)}`;
}

async function readAll(p, get, pageSize, maxPages, dates) {
  const data = []; let total = null;
  for (let page = 0; page < maxPages; page++) {
    const d = await get(canonical(p, page * pageSize, pageSize, dates));
    if (!Array.isArray(d?.data)) throw new Error(`NHL stats: no rows (${p.base} ${p.season} ${dates || ""})`);
    total ??= Number(d.total);
    if (total >= CAP) return { capped: true };
    data.push(...d.data);
    if (!d.data.length || data.length >= total) break;
  }
  if (!Number.isFinite(total) || data.length < total) throw new Error(`NHL stats: ${data.length} of ${total} rows (${p.base} ${p.season} ${dates || ""})`);
  return { data, total };
}

const iso = (d) => d.toISOString().slice(0, 10);

/** { data, total } with every row. get(url) fetches JSON (the caller's own, to keep its pacing and retries). */
export async function nhlStatsAll(url, get = plainGet, { pageSize = 100, maxPages = 400 } = {}) {
  const p = parseStatsUrl(url);
  const whole = await readAll(p, get, pageSize, maxPages, null);
  if (!whole.capped) return whole;
  if (!p.isGame) throw new Error(`NHL stats: ${p.base} ${p.season} has ${CAP}+ rows`);
  // game-by-game rows for a whole season: two-week windows (halved if one still hits the cap), this season's games only
  const y = Number(p.season.slice(0, 4)), last = new Date(Math.min(Date.now(), Date.UTC(y + 1, 6, 31)));
  const data = []; let d0 = new Date(Date.UTC(y, 8, 1));
  while (d0 <= last) {
    let span = 14, got;
    for (;;) {
      const d1 = new Date(Math.min(+last, +d0 + (span - 1) * 864e5));
      got = await readAll(p, get, pageSize, maxPages, [iso(d0), iso(d1)]);
      if (!got.capped) { d0 = new Date(+d1 + 864e5); break; }
      if (span === 1) throw new Error(`NHL stats: one day of ${p.base} has ${CAP}+ rows`);
      span = Math.max(1, span >> 1);
    }
    data.push(...got.data.filter((r) => String(r.gameId ?? "").slice(0, 4) === p.season.slice(0, 4)));
  }
  return { data, total: data.length };
}
