// The NHL stats REST API (api.nhle.com/stats/rest) now returns at most 100 rows per request and ignores limit=-1
// (found 2026-12-07: the current season's skater summary came back as 100 of 807 rows, so the monthly age-of-scoring
// table had 30 teams, official scoring covered 100 skaters and quality starts 100 goalie games). statsAll pages through
// with start/limit=100 in a stable order (playerId or teamId, then gameId for game logs) until it has `total` rows.
//   const d = await statsAll(url, (u) => fetch(u, { headers }).then((r) => r.json()));  // { data, total }
const PAGE = 100;

export function statsSort(url) {
  const by = /\/team\//.test(url) ? "teamId" : "playerId";
  return [{ property: by, direction: "ASC" }, ...(/isGame=true/.test(url) ? [{ property: "gameId", direction: "ASC" }] : [])];
}

/** Every row of a stats REST query. getJson(url) resolves to the parsed response ({ data, total }) or throws. */
export async function statsAll(url, getJson, { pause = 0 } = {}) {
  const base = url.replace(/([?&])(?:limit|start)=[^&]*/g, "$1").replace(/&&+/g, "&").replace(/\?&/, "?").replace(/[?&]$/, "");
  const q = (s) => `${base}${base.includes("?") ? "&" : "?"}${/[?&]sort=/.test(base) ? "" : `sort=${encodeURIComponent(JSON.stringify(statsSort(base)))}&`}start=${s}&limit=${PAGE}`;
  const first = await getJson(q(0));
  const data = [...(first?.data || [])], total = Number.isFinite(first?.total) ? first.total : data.length;
  for (let s = PAGE; s < total; s += PAGE) {
    if (pause) await new Promise((r) => setTimeout(r, pause));
    const page = await getJson(q(s));
    const rows = page?.data || [];
    data.push(...rows);
    if (rows.length < PAGE) break;
  }
  return { data, total };
}
