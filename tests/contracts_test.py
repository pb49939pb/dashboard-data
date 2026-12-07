"""Focused checks for scripts/contracts.py's parsing and deal selection (no network).

    python3 -m unittest tests/contracts_test.py

Each test is a class of rows the scraper used to get wrong; the text is a paraphrase of the kind of sentence that
tripped it, not a copy of any source.
"""
import importlib.util
import json
import sys
import types
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if "requests" not in sys.modules:
    try:
        import requests  # noqa: F401
    except ImportError:  # the parsing doesn't need it
        sys.modules["requests"] = types.ModuleType("requests")
spec = importlib.util.spec_from_file_location("contracts", ROOT / "scripts" / "contracts.py")
C = importlib.util.module_from_spec(spec)
spec.loader.exec_module(C)


def wiki_deal(text, **kw):
    ds = C.article_deals(text, "https://en.wikipedia.org/wiki/X", today=date(2026, 12, 7))
    return ds


class Names(unittest.TestCase):
    def test_initials_match_across_sources(self):
        # the season page's "J. T. Miller" never matched the roster's "J.T. Miller", so his deals were never found
        self.assertEqual(C.norm("J. T. Miller"), C.norm("J.T. Miller"))
        self.assertEqual(C.norm("A. J. Greer"), C.norm("A.J. Greer"))


class Money(unittest.TestCase):
    def test_short_thousands_group_is_a_typo(self):
        # a release wrote "$9,500,00": the cap hit is $9.5M, not $950K
        d = C.deal_from_text("The team agreed to terms with defenseman Seth Jones on an eight-year contract extension ($9,500,00 salary cap hit).")
        self.assertEqual(d["aav"], 9_500_000)

    def test_total_after_per_season_label_is_not_the_aav(self):
        d = C.deal_from_text("The Kings signed winger Taylor Ward to a two-year extension worth $875K per season for a total value of $1.75MM.")
        self.assertEqual(d["aav"], 875_000)

    def test_long_deal_with_aav_sized_number_is_the_aav(self):
        # "an eight-year, $7.25MM contract": $906K a year for eight years is no NHL deal; the writer gave the AAV
        d = C.deal_from_text("Hronek's contract, an eight-year, $7.25MM contract, has a full no-move clause.")
        self.assertEqual(d["aav"], 7_250_000)

    def test_average_annual_salary_is_the_aav(self):
        # "worth $13.25 million" after "average annual salary" is per year (was divided by four)
        d = C.deal_from_text("On August 23, 2023, Matthews signed a four-year contract extension with an average annual salary worth $13.25 million.")
        self.assertEqual(d["aav"], 13_250_000)

    def test_nbsp_in_wikitext_money(self):
        d = wiki_deal("On February 5, 2019, he signed a five-year, $58.17&nbsp;million contract with an average annual value of $11.634&nbsp;million.")[0]
        self.assertEqual(d["aav"], 11_634_000)

    def test_total_divided_by_term(self):
        d = C.deal_from_text("He signed a seven-year, $59.5 million contract extension.")
        self.assertEqual(d["aav"], 8_500_000)


class Seasons(unittest.TestCase):
    def test_through_season_sets_start(self):
        d = C.deal_from_text("The Kings signed Adrian Kempe to a four-year contract extension worth an AAV of $5,500,000 through the 2025-26 season.")
        self.assertEqual((d["start"], d["term"]), (2022, 4))

    def test_month_day_without_year_takes_the_texts_year(self):
        # used to be dated 2031-07-01 from "through the 2031–32 season", so the extension looked like his only deal
        text = ("Reinhart won the Stanley Cup with Florida on June 24, 2024. On July 1, Reinhart signed an eight-year, "
                "$69 million contract extension that keeps him with the Panthers through the 2031–32 season.")
        d = wiki_deal(text)[-1]
        self.assertEqual(d["date"], "2024-07-01")
        self.assertEqual((d["start"], d["term"]), (2024, 8))

    def test_day_month_without_year(self):
        text = "He won the Vezina Trophy on June 26, 2019. On 29 July, he signed an eight-year, $76 million contract extension."
        self.assertEqual(wiki_deal(text)[-1]["date"], "2019-07-29")

    def test_no_future_signing_dates(self):
        text = "He signed an eight-year, $69 million extension that runs until the end of the 2031–32 season."
        self.assertTrue(all(d["date"] <= "2026-12-07" for d in wiki_deal(text)))


class Sentences(unittest.TestCase):
    def test_quote_and_heading_end_a_sentence(self):
        # a quotation's closing mark or a section heading used to glue unrelated text to the deal sentence
        text = ('He said "you don\'t want to look back now." In the playoffs he had two assists in five games.\n\n'
                '====Florida Panthers (2025–present)====\nOn July 28, 2021, Jones signed an eight-year, $76 million contract extension.')
        ds = wiki_deal(text)
        self.assertEqual(len(ds), 1)
        self.assertEqual(ds[0]["aav"], 9_500_000)
        self.assertTrue(ds[0]["quote"].startswith("On July 28, 2021"))

    def test_undated_sentence_takes_the_narratives_date(self):
        text = ("On July 22, 2022, he was traded to the Florida Panthers. He signed an eight-year, $76 million contract "
                "before being traded to the Panthers.")
        d = wiki_deal(text)[-1]
        self.assertEqual((d["date"], d["term"], d["aav"]), ("2022-07-22", 8, 9_500_000))

    def test_latin1_mojibake_is_repaired(self):
        page = "RALEIGH, N.C. \u00e2\u0080\u0093 The team re-signed forward Jack Drury to a two-year contract."
        self.assertIn("N.C. \u2013 The team", C.release_text(page))

    def test_release_body_is_decoded_as_json(self):
        page = '<script>{"articleBody":"EDMONTON, AB \\u2014 The Oilers signed Connor McDavid to a two-year contract extension (2026-27 to 2027-28) with an AAV of $12.5 million.","x":1}</script>'
        text = C.release_text(page)
        self.assertIn("EDMONTON, AB — The Oilers", text)
        self.assertNotIn("Ã", text)


class News(unittest.TestCase):
    def setUp(self):
        C.OTHERS.clear(); C.OTHER_LAST.clear()
        for n in ("Artem Zub", "Sean Durzi", "Jordan Spence", "Ryan O'Reilly", "Mike Reilly", "Laurent Brossoit", "Will Cuylle"):
            C.OTHERS.add(C.norm(n)); C.OTHER_LAST.add(C.norm(n).split()[-1])

    def item(self, text, day="2026-09-27"):
        return [{"title": "t", "url": "https://www.prohockeyrumors.com/x.html", "date": day, "text": text}]

    def test_entering_final_season_is_an_old_deal(self):
        ds = C.phr_deals("Artem Zub", self.item("Defenseman Artem Zub is entering the final season of a four-year, $18.4MM deal."))
        self.assertEqual(len(ds), 1)
        d = ds[0]
        self.assertEqual(d["start"], 2023)
        self.assertLess(d["date"], "2026-01-01")

    def test_final_season_of_eligibility_is_not_a_deal_position(self):
        ds = C.phr_deals("Artem Zub", self.item("In his final season of RFA eligibility, Ottawa tendered Zub a qualifying offer and the sides agreed to a three-year, $13.6MM deal.", "2025-07-01"))
        self.assertTrue(all(d.get("start") != 2023 for d in ds))

    def test_recap_without_a_date_is_dropped(self):
        ds = C.phr_deals("Artem Zub", self.item("Zub is now in the midst of a four-year, $18.4MM deal with the Senators."))
        self.assertEqual(ds, [])

    def test_capitalized_in_year(self):
        ds = C.phr_deals("Laurent Brossoit", self.item("In 2024, the Chicago Blackhawks signed Brossoit to a two-year, $6.6MM contract in free agency.", "2026-11-26"))
        self.assertEqual(ds[0]["date"][:4], "2024")

    def test_last_name_must_be_a_whole_word(self):
        ds = C.phr_deals("Mike Reilly", self.item("O'Reilly is in year one of a three-year entry-level contract that pays him $936K annually."))
        self.assertEqual(ds, [])

    def test_other_player_named_first_is_the_subject(self):
        ds = C.phr_deals("Jordan Spence", self.item("Durzi signed a four-year, $24MM contract extension in 2024, but that AAV is too high for Spence."))
        self.assertEqual(ds, [])

    def test_recap_in_a_post_about_something_else_is_dropped(self):
        ds = C.phr_deals("Artem Zub", self.item("Ottawa then re-upped Zub on a two-year, $4.4MM extension a few days before free agency opened.", "2025-11-26"))
        self.assertEqual(ds, [])

    def test_signing_post(self):
        it = [{"title": "Senators Sign Artem Zub To Two-Year Extension", "url": "u", "date": "2026-06-26",
               "text": "The Senators have signed defenseman Artem Zub to a two-year, $4.4MM extension, the team announced."}]
        d = C.phr_deals("Artem Zub", it)[0]
        self.assertEqual((d["date"], d["term"], d["aav"]), ("2026-06-26", 2, 2_200_000))

    def test_signing_post_that_says_the_center(self):
        it = [{"title": "Predators Sign Artem Zub To Five-Year Deal", "url": "u", "date": "2026-06-28",
               "text": "Nashville wasted little time. Reports say Nashville has signed the center to a five-year, $22.5MM contract."}]
        d = C.phr_deals("Artem Zub", it)[0]
        self.assertEqual((d["term"], d["aav"]), (5, 4_500_000))

    def test_expectation_is_not_a_deal(self):
        ds = C.phr_deals("Will Cuylle", self.item("Baugh expects the Rangers and Cuylle to agree on a three-year, $10MM contract."))
        self.assertEqual(ds, [])


def deal(day, term, aav=None, ext=False, start=None, source="Wikipedia article", elc=False):
    return {"source": source, "url": "u", "date": day, "term": term, "aav": aav, "ext": ext, "start": start, "elc": elc, "quote": "q"}


class Selection(unittest.TestCase):
    P = {"id": 1, "name": "A B", "team": "FLA", "pos": "C", "born": "1995-01-01"}

    def test_in_season_signing_with_a_running_deal_is_an_extension(self):
        # "signed an eight-year contract" in October while his old deal still covered that season: starts the next one
        r = C.resolve(self.P, [deal("2016-01-08", 6, 5_900_000), deal("2021-10-09", 8, 10_000_000)], 2026)
        self.assertEqual((r["start"], r["end"]), (2022, 2029))

    def test_extension_goes_next_to_the_current_deal(self):
        # an extension that starts next season is never shown as the deal he's playing on
        r = C.resolve(self.P, [deal("2023-07-01", 4, 5_000_000), deal("2026-09-07", 8, 9_000_000, ext=True)], 2026)
        self.assertEqual((r["start"], r["end"], r["aav"]), (2023, 2026, 5_000_000))
        self.assertEqual((r["next"]["start"], r["next"]["end"]), (2027, 2034))

    def test_elc_burned_and_slid(self):
        young = {**self.P, "born": "2005-12-10"}
        # signed in April and played NHL games that season: that season was year one
        r = C.resolve(young, [deal("2025-04-01", 3, 950_000, elc=True)], 2026, lambda: {2024: 2, 2025: 82})
        self.assertEqual((r["start"], r["end"]), (2024, 2026))
        # signed at 18, then two seasons with under ten NHL games: pushed back twice
        r = C.resolve(young, [deal("2024-07-10", 3, 950_000, elc=True)], 2026, lambda: {2024: 0, 2025: 3, 2026: 20})
        self.assertEqual((r["start"], r["end"], r["slid"], r["status"]), (2026, 2028, 2, "signed"))


    def test_no_deal_before_seventeen(self):
        # a birth date ("born June 28, 2006") taken as the date of the entry-level sentence after it
        young = {**self.P, "born": "2006-06-28"}
        r = C.resolve(young, [deal("2006-06-28", 3, elc=True), deal("2024-07-02", 3, 950_000, elc=True)], 2026)
        self.assertEqual(r["signed"], "2024-07-02")

    def test_extension_after_expired_deal_starts_now(self):
        # an "extension" signed in July after his previous deal ran out covers the season about to start
        r = C.resolve(self.P, [deal("2020-07-01", 3, 900_000, elc=True), deal("2024-07-01", 2, 2_100_000, ext=True),
                               deal("2026-07-16", 6, 6_750_000, ext=True)], 2026)
        self.assertEqual((r["start"], r["end"]), (2026, 2031))

    def test_midseason_multiyear_signing_starts_next_season(self):
        r = C.resolve(self.P, [deal("2025-01-03", 3, 1_567_000)], 2026)
        self.assertEqual((r["start"], r["end"]), (2025, 2027))


class Fixes(unittest.TestCase):
    def doc(self, **row):
        base = {"id": 7, "name": "A B", "team": "FLA", "term": 3, "signed": "2019-09-25", "start": 2019, "end": 2021, "aav": 7_000_000,
                "status": "expired?", "elc": False, "src": {"term": {"source": "Wikipedia article"}, "aav": {"source": "Wikipedia article"}}, "alts": []}
        return {"season": "20262027", "players": [{**base, **row}]}

    FIX = {"id": 7, "name": "A B", "team": "FLA", "term": 8, "start": 2022, "end": 2029, "aav": 9_500_000, "elc": False,
           "signed": "2022-07-22", "checked": "2026-12-07", "url": "https://en.wikipedia.org/wiki/A_B", "date": "2026-12-07", "quote": "signed an eight-year contract"}

    def test_fix_replaces_a_stale_deal(self):
        r = C.apply_fixes(self.doc(), [self.FIX])["players"][0]
        self.assertEqual((r["start"], r["end"], r["aav"], r["status"]), (2022, 2029, 9_500_000, "signed"))
        self.assertEqual(r["src"]["aav"]["source"], "Curated correction")

    def test_newer_deal_from_the_sources_wins(self):
        r = C.apply_fixes(self.doc(signed="2027-03-01", start=2026, end=2030, term=5, status="signed"), [self.FIX])["players"][0]
        self.assertEqual(r["term"], 5)

    def test_newer_extension_goes_next(self):
        r = C.apply_fixes(self.doc(signed="2027-03-01", start=2030, end=2037, term=8, aav=11_000_000, status="signed"), [self.FIX])["players"][0]
        self.assertEqual((r["start"], r["next"]["start"], r["next"]["aav"]), (2022, 2030, 11_000_000))

    def test_fix_adds_a_missing_player(self):
        out = C.apply_fixes(self.doc(), [{**self.FIX, "id": 9, "name": "C D", "team": "VGK"}])
        r = next(p for p in out["players"] if p["id"] == 9)
        self.assertEqual((r["team"], r["onRoster"], r["status"]), ("VGK", False, "signed"))

    def test_fixes_file_is_well_formed(self):
        path = ROOT / "data" / "contractFixes.json"
        fixes = json.loads(path.read_text())["fixes"]
        ids = [f["id"] for f in fixes]
        self.assertEqual(len(ids), len(set(ids)), "one fix per player")
        for f in fixes:
            self.assertTrue(f.get("url", "").startswith("https://"), f["name"])
            self.assertNotIn("capwages", json.dumps(f).lower(), f["name"])
            if f.get("term") and f.get("start") is not None and f.get("end") is not None:
                self.assertEqual(f["end"] - f["start"] + 1, f["term"], f["name"])


if __name__ == "__main__":
    unittest.main()
