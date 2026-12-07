// node --test scripts/capTable.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { buildCapTable, expiryAt, ELC_HIT } from "./capTable.mjs";

const contracts = { season: "20262027", builtAt: "2026-12-06T00:00:00Z", players: [
  { id: 1, name: "Star", team: "DET", born: "1997-03-01", status: "signed", start: 2024, end: 2029, term: 6, aav: 9_000_000 },
  { id: 2, name: "Kid", team: "DET", born: "2006-01-01", status: "signed", start: 2025, end: 2027, term: 3, aav: null, elc: true },
  { id: 3, name: "Depth", team: "DET", born: "1995-01-01", status: "signed", start: 2026, end: 2026, term: 1, aav: null },
  { id: 4, name: "Farm", team: "DET", born: "1998-01-01", status: "signed", start: 2026, end: 2027, term: 2, aav: 2_000_000 },
  { id: 5, name: "Extended", team: "DET", born: "2002-01-01", status: "signed", start: 2023, end: 2026, term: 4, aav: 900_000,
    next: { start: 2027, end: 2032, term: 6, aav: 7_000_000, elc: false } },
  { id: 6, name: "Unsigned", team: "DET", born: "2003-01-01", status: "expired?", start: 2023, end: 2025, term: 3, aav: 925_000, elc: true },
  { id: 7, name: "Traded", team: "TOR", born: "1990-01-01", status: "signed", start: 2026, end: 2026, term: 1, aav: 1_000_000 },
] };
const rosters = { DET: [[1, "C"], [2, "D"], [3, "L"], [5, "R"], [7, "C"], [8, "G"]], TOR: [] };
const d = buildCapTable(contracts, rosters, { now: new Date("2026-12-07T00:00:00Z") });
const P = (id) => d.players.find((p) => p.id === id);

test("shape and flags", () => {
  assert.deepEqual(d.years, [2026, 2027, 2028, 2029, 2030, 2031, 2032, 2033]);
  assert.equal(d.clauses, false); assert.equal(d.buyouts, false);
  assert.equal(d.ceiling[2026], 104_000_000);
});
test("cap hits by season, past seasons and RFA/UFA", () => {
  assert.deepEqual(P(1).hits.slice(0, 5), [9e6, 9e6, 9e6, 9e6, null]);
  assert.deepEqual(P(1).past, [[2024, 9e6], [2025, 9e6]]);
  assert.equal(P(1).expiry, "UFA"); assert.equal(P(1).s, "NHL");
  assert.equal(P(2).hits[0], ELC_HIT); assert.equal(P(2).est, "elc"); assert.equal(P(2).expiry, "RFA");
  assert.equal(P(3).hits[0], null); assert.equal(P(3).est, "unknown");
});
test("an extension extends the hits and endLast", () => {
  assert.equal(P(5).end, 2026); assert.equal(P(5).endLast, 2032);
  assert.equal(P(5).hits[0], 900_000); assert.equal(P(5).hits[1], 7e6); assert.equal(P(5).hits[6], 7e6);
  assert.equal(P(5).expLast, "UFA");
});
test("minors, unsigned, traded and unknown roster players", () => {
  assert.equal(P(4).s, "Minor");
  assert.equal(P(6).hits[0], null); assert.deepEqual(P(6).lastDeal, { end: 2025, expiry: "RFA" });
  assert.equal(P(7).team, "DET"); // the roster feed wins over the list's team
  assert.equal(P(8).est, "unknown"); assert.equal(P(8).s, "NHL");
});
test("team count: roster in full, minors above the burial amount, unreported at the league minimum", () => {
  const T = d.teams.DET[2026];
  const expect = 9e6 + ELC_HIT + 850_000 /* Depth */ + (2e6 - 1_225_000) /* Farm */ + 900_000 + 1e6 /* Traded */ + 850_000 /* #8 */;
  assert.equal(T.all, expect);
  assert.deepEqual(T.est.sort(), [2, 3, 8]);
  assert.equal(d.teams.DET[2027].all, 9e6 + ELC_HIT + 2e6 + 7e6); // next season: signed deals only
});
test("expiry from age", () => {
  assert.equal(expiryAt("2001-05-01", 2026, false), "RFA"); // 26 in 2027 -> RFA
  assert.equal(expiryAt("2000-05-01", 2026, false), "UFA"); // 27 in 2027 -> UFA
});
