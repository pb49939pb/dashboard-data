// The stats API's required query shape (nhlStats.mjs, Dec 2026) and reading past its 10,000-row cap.
import test from "node:test";
import assert from "node:assert/strict";
import { nhlStatsAll, parseStatsUrl, canonical } from "./nhlStats.mjs";

const A = "https://api.nhle.com/stats/rest/en";

test("old-style URLs are rewritten to the one shape the API accepts", () => {
  const p = parseStatsUrl(`${A}/skater/bios?isAggregate=false&isGame=false&cayenneExp=seasonId=20262027`);
  const u = canonical(p, 100, 100);
  assert.equal(u, `${A}/skater/bios?isAggregate=false&isGame=false&sort=${encodeURIComponent('[{"property":"playerId","direction":"ASC"}]')}&start=100&limit=100&cayenneExp=${encodeURIComponent("gameTypeId=2 and seasonId<=20262027 and seasonId>=20262027")}`);
  const g = parseStatsUrl(`${A}/goalie/summary?isAggregate=false&isGame=true&cayenneExp=seasonId=20252026%20and%20gameTypeId=3`);
  assert.equal(g.gameType, 3);
  assert.match(decodeURIComponent(canonical(g, 0, 100, ["2026-04-01", "2026-04-14"])), /cayenneExp=gameDate<="2026-04-14 23:59:59" and gameDate>="2026-04-01" and gameTypeId=3$/);
  assert.throws(() => parseStatsUrl(`${A}/skater/summary?isGame=true&cayenneExp=seasonId=20262027%20and%20playerId%20in%20(1,2)`), /no longer filters/);
});

test("pages until total, and throws on a short read", async () => {
  const rows = Array.from({ length: 250 }, (_, i) => ({ playerId: i }));
  const get = async (u) => { const q = new URL(u).searchParams, s = +q.get("start"); return { data: rows.slice(s, s + 100), total: 250 }; };
  const r = await nhlStatsAll(`${A}/skater/summary?isAggregate=false&isGame=false&cayenneExp=seasonId=20262027%20and%20gameTypeId=2`, get);
  assert.equal(r.data.length, 250);
  const short = async (u) => ({ data: +new URL(u).searchParams.get("start") ? [] : rows.slice(0, 100), total: 250 });
  await assert.rejects(nhlStatsAll(`${A}/skater/summary?isAggregate=false&isGame=false&cayenneExp=seasonId=20262027`, short), /100 of 250/);
});

test("a game-by-game season at the 10,000-row cap is read in date windows", async () => {
  let windows = 0;
  const get = async (u) => {
    const exp = new URL(u).searchParams.get("cayenneExp");
    if (exp.includes("seasonId")) return { data: [{ gameId: 2026020001 }], total: 10000 };
    windows += +new URL(u).searchParams.get("start") === 0;
    const from = exp.match(/gameDate>="([\d-]+)"/)[1];
    return { data: [{ gameId: 2026020000 + windows, gameDate: from }], total: 1 };
  };
  const r = await nhlStatsAll(`${A}/skater/summary?isAggregate=false&isGame=true&cayenneExp=seasonId=20262027%20and%20gameTypeId=2`, get);
  assert.ok(windows > 3);
  assert.equal(r.data.length, windows);
});
