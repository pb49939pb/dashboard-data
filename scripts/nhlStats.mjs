// Every row of an NHL stats API list (api.nhle.com/stats/rest/...), a page at a time.
// The API stopped honoring limit=-1 in November 2026: it now returns at most 100 rows whatever the limit, with the
// true count in `total`. Reading one page left most skaters' official assists, points and games played frozen at
// their last full read (Points < Goals + Assists, B304 and later), goalie starts and official GP counted from 100
// game logs (B305, B320) and shooting hands known for ~200 players (B352). This walks `start` in pages of 100 on a
// stable sort and checks the count against `total`; a page that fails, or a short total, throws, so callers keep
// their stored values exactly as they did when the one request failed.
const UA = { "user-agent": "pat-dashboard (personal, low volume)" };
const plainGet = async (url) => { const r = await fetch(url, { headers: UA }); if (!r.ok) throw new Error(`${r.status} ${url}`); return r.json(); };

/** A sort the API accepts for this list, so pages don't overlap or skip rows. */
function stableSort(url) {
  const byGame = /[?&]isGame=true/.test(url);
  const id = /\/team\//.test(url) ? "teamId" : "playerId";
  return JSON.stringify([...(byGame ? [{ property: "gameId", direction: "ASC" }] : []), { property: id, direction: "ASC" }]);
}

/** { data, total } with every row. get(url) fetches JSON (the caller's own, to keep its pacing and retries). */
export async function nhlStatsAll(url, get = plainGet, { pageSize = 100, maxPages = 400 } = {}) {
  const bare = url.replace(/([?&])(limit|start)=[^&]*&?/g, "$1").replace(/[?&]$/, "");
  const sep = bare.includes("?") ? "&" : "?";
  const sort = /[?&]sort=/.test(bare) ? "" : `&sort=${encodeURIComponent(stableSort(bare))}`;
  const data = []; let total = null;
  for (let page = 0; page < maxPages; page++) {
    const d = await get(`${bare}${sep}start=${page * pageSize}&limit=${pageSize}${sort}`);
    if (!Array.isArray(d?.data)) throw new Error(`NHL stats: no rows (${bare})`);
    total ??= Number(d.total);
    data.push(...d.data);
    if (!d.data.length || data.length >= total) break;
  }
  if (!Number.isFinite(total) || data.length < total) throw new Error(`NHL stats: ${data.length} of ${total} rows (${bare})`);
  return { data, total };
}
