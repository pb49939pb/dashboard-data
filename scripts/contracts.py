#!/usr/bin/env python3
"""NHL contracts for Hockey Lab, gathered from several sources and ranked.

For every player on a current NHL roster, find his latest deal and fill in each field (term, cap hit, start season)
from the highest-priority source that has it:

    1. your edits on the site            (applied in the app; always win)
       curated corrections               data/contractFixes.json: cited fixes for deals the sources below get wrong
    2. NHL.com team press releases       official; most teams state the average annual value
    3. ProHockeyRumors                   news reports of signings, incl. depth deals (per-player news feeds)
    4. Wikipedia player articles         term and value for bigger deals
    5. Wikipedia team season pages       term and signing date (and the links to the team's press release)

Every value keeps its source, link and date, and disagreements are kept as alternatives.

    python3 scripts/contracts.py            # weekly: everything (pages are cached in .cache/contracts)
    python3 scripts/contracts.py --recent   # nightly: only the latest ProHockeyRumors news, applied to last run's file
    python3 scripts/contracts.py --apply-fixes   # re-apply data/contractFixes.json to public/hockey/contracts.json

Writes public/hockey/contracts.json (published to Firestore by scripts/publish.mjs, which never drops stored values).
Polite: one request at a time per site with pauses, cached pages reused, and a descriptive User-Agent.
"""
from __future__ import annotations

import gzip
import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
EASTERN = ZoneInfo("America/New_York")
CACHE = Path(os.environ.get("CONTRACT_CACHE", ROOT / ".cache" / "contracts"))
OUT = ROOT / "public" / "hockey" / "contracts.json"
PREV = Path(os.environ.get("PREV_DIR", ROOT / "prev")) / "hockey" / "contracts.json"
UA = {"User-Agent": "hockey-lab-contracts/1.0 (personal, non-commercial research)"}
CAP = {"season": "20262027", "upper": 104_000_000, "source": "PuckPedia (puckpedia.com/teams), checked 2026-10-12"}
PRIORITY = {"Curated correction": 1, "nhl.com": 2, "ProHockeyRumors": 3, "Wikipedia article": 4, "Wikipedia season page": 5}
DELAY = {"en.wikipedia.org": 3.0, "www.nhl.com": 2.0, "www.prohockeyrumors.com": 3.0, "api-web.nhle.com": 0.5}
PAGES = {
    "ANA": "Anaheim Ducks", "BOS": "Boston Bruins", "BUF": "Buffalo Sabres", "CGY": "Calgary Flames", "CAR": "Carolina Hurricanes",
    "CHI": "Chicago Blackhawks", "COL": "Colorado Avalanche", "CBJ": "Columbus Blue Jackets", "DAL": "Dallas Stars", "DET": "Detroit Red Wings",
    "EDM": "Edmonton Oilers", "FLA": "Florida Panthers", "LAK": "Los Angeles Kings", "MIN": "Minnesota Wild", "MTL": "Montreal Canadiens",
    "NSH": "Nashville Predators", "NJD": "New Jersey Devils", "NYI": "New York Islanders", "NYR": "New York Rangers", "OTT": "Ottawa Senators",
    "PHI": "Philadelphia Flyers", "PIT": "Pittsburgh Penguins", "SJS": "San Jose Sharks", "SEA": "Seattle Kraken", "STL": "St. Louis Blues",
    "TBL": "Tampa Bay Lightning", "TOR": "Toronto Maple Leafs", "VAN": "Vancouver Canucks", "VGK": "Vegas Golden Knights",
    "WSH": "Washington Capitals", "WPG": "Winnipeg Jets", "UTA": "Utah Mammoth",
}
MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                      "September", "October", "November", "December"], 1)}
NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
MONEY = r"\$\s?([\d.,]+)\s*(million|MM\b|M\b|K\b)?"
# a term ("three-year contract"), not a span of time ("one year later", "less than one year", "within two years")
TERM = r"(?<!than )(?<!within )(?<!over )(?<!about )\b(one|two|three|four|five|six|seven|eight|[1-8])[- ]year\b(?![- ]?s?\s+(?:later|earlier|ago|after|before|prior|removed|since))(?=(?:[^.]|\.(?=\d)){0,45}?\b(?:contract|extension|deal|pact|ELC)\b)"
SPECULATION = re.compile(r"\b(comparable|could|would|might|may|expects?|expecting|anticipated?|projected|projection|projects?|projecting|pegged|AFP Analytics|estimated?|estimates|predict\w*|will|likely|expected to|asking|seeking|ask|rumou?r|reportedly looking|in line for|similar to|like\s+[A-Z])", re.I)
# Sentences that recall an older deal ("originally signed ... in 2019", "the final year of an eight-year contract"): dated by
# what they say, not by the article's date; dropped when they don't say when
HIST_REJECT = re.compile(r"\b(originally|at the time of signing|inaugural season|last contract|previous contract|prior contract|years ago|"
                         r"entering|is in the|is now in|in the midst of|years? (?:left|remaining)|remaining on|left on|under contract (?:through|until|for)|"
                         r"then re-upped|had signed|was signed to|earned (?:a|an|his)|first and only|first (?:multi-year|NHL|one-way) contract|"
                         r"second (?:multi-year|NHL) contract)\b", re.I)
ORDINAL = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8}
NAME = re.compile(r"\b[A-Z][a-z]+(?:[- ][A-Z][a-z]+)*\s+[A-Z][a-zA-Z'’-]+")

_last: dict[str, float] = {}
fetched = {"network": 0, "cache": 0}
by_host: dict[str, dict] = {}  # for the admin panel's run log


def tally(host: str, kind: str) -> None:
    by_host.setdefault(host, {"requests": 0, "cached": 0, "failed": 0, "retried": 0, "recovered": 0, "gaveUp": 0})[kind] += 1


def get(url: str, max_age_days: float | None, as_json: bool = False, params: dict | None = None):
    """GET with a disk cache (max_age_days None = keep forever) and per-site pauses. Returns None on failure."""
    full = url + ("?" + urllib.parse.urlencode(params) if params else "")
    path = CACHE / (hashlib.sha1(full.encode()).hexdigest() + ".gz")
    if path.exists() and (max_age_days is None or time.time() - path.stat().st_mtime < max_age_days * 86400):
        fetched["cache"] += 1
        tally(urllib.parse.urlparse(url).netloc, "cached")
        text = gzip.open(path, "rt").read()
        return json.loads(text) if as_json else text
    host = urllib.parse.urlparse(url).netloc
    def give_up():
        if attempt:
            tally(host, "retried"); tally(host, "gaveUp")
        return None
    attempt = 0
    for attempt in range(4):
        wait = DELAY.get(host, 2.0) - (time.time() - _last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        _last[host] = time.time()
        try:
            r = requests.get(full, headers=UA, timeout=45)
        except requests.RequestException:
            tally(host, "requests"); tally(host, "failed")
            time.sleep(5 * (attempt + 1)); continue
        if r.status_code == 429 or r.status_code >= 500:
            tally(host, "requests"); tally(host, "failed")  # rate-limited or server error: wait and retry
            time.sleep(int(r.headers.get("Retry-After", 20)) + 10 * attempt); continue
        tally(host, "requests")
        if r.status_code != 200:
            tally(host, "failed")
            return give_up()
        fetched["network"] += 1
        if attempt:
            tally(host, "retried"); tally(host, "recovered")  # failed at first, fine on a retry
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt") as f:
            f.write(r.text)
        if not as_json and "charset" not in r.headers.get("Content-Type", "").lower():
            r.encoding = "utf-8"  # no charset given: requests assumes Latin-1 and turns every dash into "â"
        return r.json() if as_json else r.text
    return give_up()


def norm(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b([a-z])\.\s*(?=[a-z]\b)", r"\1", s)  # initials: Wikipedia's "J. T. Miller" is the NHL's "J.T. Miller"
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", "", s.replace("-", " "))).strip()


def strip_markup(s: str) -> str:
    s = re.sub(r"<ref[^>]*/>|<ref.*?</ref>", "", s, flags=re.S)
    s = re.sub(r"\{\{efn.*?\}\}", "", s, flags=re.S)
    s = re.sub(r"<sup>.*?</sup>", "", s, flags=re.S)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    s = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", s)
    s = re.sub(r"'''?|<[^>]+>", "", s)
    return html.unescape(s).replace("\xa0", " ").strip()  # "$58.17&nbsp;million"


def money(num: str, unit: str | None) -> float:
    num = num.rstrip(".,")
    if "," in num:
        # thousands groups are three digits; a release's typo ("$9,500,00") drops one: pad the short group
        head, *groups = num.split(",")
        num = head + "".join(g.split(".")[0].ljust(3, "0")[:3] + ("." + g.split(".")[1] if "." in g else "") for g in groups)
    v = float(num)
    return v * 1e6 if unit and unit.lower().startswith("m") else v * 1e3 if unit and unit.lower() == "k" else v


def deal_from_text(text: str, following: str = "") -> dict | None:
    """Term and cap hit from one passage: 'a three-year contract extension with an average annual value of $3.2 million',
    'signed a two-year, $1.55MM deal'. Returns {term, aav, ext, elc, start} or None."""
    m = re.search(TERM, text, re.I)
    if not m:
        if re.search(r"entry[- ]level (?:contract|deal)", text, re.I) and re.search(r"\bsign", text, re.I):
            return {"term": None, "aav": None, "ext": False, "elc": True, "start": None}
        return None
    term = NUM.get(m.group(1).lower()) or int(m.group(1))
    # read the cap hit, "extension" and "entry-level" from the sentence that states this term only: a passage can cover
    # two deals (Wikipedia: "signed a three-year entry-level contract ... On September 15, 2026, ... an eight-year,
    # $84 million extension, carrying an average annual value of $10.5 million")
    a0 = max(text.rfind(". ", 0, m.start()), text.rfind("\n", 0, m.start())) + 1
    ends = [i for i in (text.find(". ", m.end()), text.find("\n", m.end())) if i >= 0]
    full, cut = text, (min(ends) + 1 if ends else len(text))
    # what follows the sentence, up to the next contract length (a later "six years worth $12.9MM" is someone's projection)
    after = (full[cut:cut + 500] + " " + following[:500]).strip()  # following: the article text after this sentence (news posts)
    nxt = re.search(TERM, after, re.I) or re.search(r"\b(?:one|two|three|four|five|six|seven|eight|[1-8])[- ]years?\b", after, re.I)
    after = after[: nxt.start()] if nxt else after
    text, m = full[a0:cut], re.search(TERM, full[a0:cut], re.I)
    # "per season for a total value of $1.75MM": the label belongs to a number before it, not to the total after it
    aav = re.search(r"(?:average annual (?:value|salary)|annual salary|AAV|cap hit|annual average|per season|per year|annually)(?:(?!total|worth a|over )[^$]){0,30}" + MONEY, text, re.I) \
        or re.search(MONEY + r"[^.$]{0,20}(?:AAV|cap hit|per season|per year|a season|a year|annually|average annual value)", text, re.I)
    v = None
    if aav:
        v = money(aav.group(1), aav.group(2))
    else:
        tot = re.match(r",?\s+(?:[a-z-]+\s+)?" + MONEY, text[m.end():], re.I) \
            or re.search(r"(?:worth|valued at|totaling|totalling|for)\s+(?:a total of\s+)?" + MONEY, text[m.end():m.end() + 120], re.I)  # "two-year, $1.55MM" / "worth $800,000"
        if tot:
            total = money(tot.group(1), tot.group(2).replace("MM", "M") if tot.group(2) else ("M" if "MM" in text[m.end():m.end() + 20] else None))
            v = total / term
            if term >= 5 and v < 1_500_000 and 1_500_000 <= total <= 21_000_000:
                v = total  # "an eight-year, $7.25MM contract": no deal that long pays under $1.5M a year; the writer gave the AAV
    # the season the deal runs through ("through the 2031–32 season", "through 2030-31"): its last season
    thr = re.search(r"\b(?:through|thru|until|expires? (?:after|following)|runs? to)\s+(?:the\s+(?:end of the\s+)?)?(20\d\d)[–-](?:20)?\d\d\b", text, re.I)
    end = int(thr.group(1)) if thr else None
    if v is None:  # the cap hit is often its own sentence ("Not yet official, it will carry an AAV worth $13MM")
        later = re.search(r"(?:average annual value|AAV|cap hit|annual average)[^$.]{0,30}" + MONEY, after, re.I)
        if later:
            v = money(later.group(1), later.group(2))
    if v is not None and not 500_000 <= v <= 21_000_000:
        v = None
    st = re.search(r"(?:begin|begins|began|beginning|start|starts|starting|kicks? in|effective|through)[^.]{0,30}?(20\d\d)[–-](?:20)?\d\d(?:\s+season)?\b", text, re.I)  # "season" optional: "which will begin in 2026–27."
    # an explicit range: "(2026-27 to 2033-34)", "2026-27 through 2033-34"
    rng = re.search(r"\b(20\d\d)[–-](?:20)?\d\d\s+(?:to|through|thru|–|-)\s+(20\d\d)[–-](?:20)?\d\d\b", full)
    # entry-level only when it's said of this deal ("a three-year, entry-level contract"), not anywhere in the passage
    # (a Wikipedia paragraph often covers the entry-level deal and a later extension together)
    near = text[max(0, m.start() - 40):m.end() + 60].lower()
    elc = re.search(r"entry[- ]level", near) is not None and "extension" not in near and term <= 3
    reported = re.search(r"expected to (?:sign|agree)|not yet official|reportedly|is set to sign|nearing (?:a|an) ", full + " " + after, re.I) is not None
    start = int(st.group(1)) if st and "through" not in st.group(0).lower() else int(rng.group(1)) if rng and int(rng.group(2)) - int(rng.group(1)) + 1 == term else None
    if start is None and end:
        start = end - term + 1
    return {"term": term, "aav": int(round(v, -3)) if v else None, "ext": "extension" in text.lower(), "reported": reported,
            "elc": elc, "start": start}


# ---------------- Source 5: Wikipedia team season pages ----------------
def season_title(team: str, season: str) -> str:
    y = int(season[:4])
    name = PAGES[team]
    if team == "UTA":
        name = "Arizona Coyotes" if y < 2024 else "Utah Hockey Club" if y == 2024 else "Utah Mammoth"
    return f"{y}–{str(y + 1)[2:]} {name} season"


def wikitext(title: str, max_age: float | None) -> str:
    d = get("https://en.wikipedia.org/w/api.php", max_age, as_json=True,
            params={"action": "parse", "page": title, "prop": "wikitext", "format": "json", "formatversion": 2, "redirects": 1})
    return (d or {}).get("parse", {}).get("wikitext", "") if d else ""


def parse_date(cell: str) -> str | None:
    m = re.search(r"\{\{\s*(?:start )?date\s*\|\s*(\d{4})\s*\|\s*(\d{1,2})\s*\|\s*(\d{1,2})", cell, re.I)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    m = re.search(r"([A-Z][a-z]+)\s+(\d{1,2}),\s+(\d{4})", strip_markup(cell))
    if m and m.group(1) in MONTHS:
        return date(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2))).isoformat()
    return None


def season_signings(team: str, season: str, cur: str) -> list[dict]:
    title = season_title(team, season)
    w = wikitext(title, None if season < cur else 7)
    out = []
    for sec in ("Signings", "Free agents", "Free agency"):
        m = re.search(r"^===*\s*" + sec + r"\s*=*=\s*$", w, re.M)
        if not m:
            continue
        body = w[m.end():]
        t0 = body.find("{|"); t1 = body.find("|}", t0)
        if t0 < 0 or t1 < 0:
            continue
        table = body[t0:t1]
        header = re.search(r"\n!(.*?)\n\|-", table, re.S)
        cols = [strip_markup(c).lower() for c in re.split(r"!!|\n!", header.group(1))] if header else []
        col = lambda *ns: next((i for i, c in enumerate(cols) if any(n in c for n in ns)), None)
        cd, cp, ct, cteam = col("date"), col("player"), col("term", "length"), col("team")
        if cp is None:
            continue
        for row in re.split(r"\n\|-[^\n]*", table)[1:]:
            cells = [c.strip() for c in re.split(r"\n\||\|\|", "\n" + row.strip()) if c.strip() and not c.strip().startswith("!")]
            if len(cells) <= cp:
                continue
            if sec != "Signings" and (cteam is None or cteam >= len(cells) or not re.match(r"\s*from\b", strip_markup(cells[cteam]), re.I)):
                continue  # a player leaving: his new team's page has the deal
            link = re.search(r"\[\[([^|\]]+)(?:\|([^\]]+))?\]\]", cells[cp])
            sort = re.search(r"\{\{sortname\|([^|}]+)\|([^|}]+)(?:\|([^|}]+))?", cells[cp], re.I)
            if link:
                article, shown = link.group(1).strip(), (link.group(2) or link.group(1)).strip()
            elif sort:
                shown = f"{sort.group(1)} {sort.group(2)}"; article = sort.group(3) or shown
            else:
                continue
            tm = re.search(r"(\d)\s*-?\s*year", strip_markup(cells[ct]) if ct is not None and ct < len(cells) else "", re.I)
            out.append({"source": "Wikipedia season page", "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
                        "name": re.sub(r"\s*\(.*?\)", "", shown), "article": article, "team": team,
                        "date": parse_date(cells[cd]) if cd is not None and cd < len(cells) else None,
                        "term": int(tm.group(1)) if tm else None, "aav": None, "ext": "extension" in row.lower(), "start": None, "elc": "entry-level" in row.lower(),
                        "releases": re.findall(r"url=(https?://www\.nhl\.com/[^\s|}]+)", row)})
    return out


# ---------------- Source 4: Wikipedia player articles ----------------
def articles(titles: list[str]) -> dict[str, str]:
    out = {}
    for i in range(0, len(titles), 50):
        batch = titles[i:i + 50]
        d = get("https://en.wikipedia.org/w/api.php", 7, as_json=True, params={
            "action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main", "format": "json",
            "formatversion": 2, "redirects": 1, "titles": "|".join(batch)})
        if not d:
            continue
        q = d["query"]
        back = {x["to"]: x["from"] for x in q.get("normalized", []) + q.get("redirects", [])}
        back = {k: back.get(v, v) for k, v in back.items()}
        for p in q.get("pages", []):
            if "revisions" in p:
                out[back.get(p["title"], p["title"])] = p["revisions"][0]["slots"]["main"]["content"]
    return out


def is_bio(text: str | None) -> bool:
    return bool(text) and "infobox ice hockey" in text.lower() and "may refer to" not in text[:3000]


DATE_RX = re.compile(r"\b(?:([A-Z][a-z]+)\s+(\d{1,2}),\s+(\d{4})|(\d{1,2})\s+([A-Z][a-z]+)\s+(\d{4}))")


# sentence ends, including after a closing quote ('... look back now." In the following series'), and line breaks
# (a section heading or a new paragraph is never part of the sentence before it)
SENT_SPLIT = re.compile(r"(?<=[a-z0-9)%])[.!?][\"”’]?\s+(?=[A-Z\"“])|\s*\n+\s*")
MONTH_DAY = re.compile(r"\b(?:(" + "|".join(MONTHS) + r")\s+(\d{1,2})\b(?!,?\s+\d{4})|(\d{1,2})\s+(" + "|".join(MONTHS) + r")\b(?!,?\s+\d{4}))")


def article_deals(text: str, url: str, today: date | None = None) -> list[dict]:
    """Deals in a Wikipedia article's prose, each dated by the sentence's own date (or the last one before it)."""
    today = today or date.today()
    # sections that never hold his NHL deals, and do mention relatives' and others' ("his brother Colin ... signed ...")
    cut = re.search(r"^==+\s*(?:Personal life|Personal|Family|International play|International|Career statistics|Awards|Records|See also|References)\b", text, re.M | re.I)
    text = text[:cut.start()] if cut else text
    plain = strip_markup(re.sub(r"<ref.*?(?:</ref>|/>)", "", text, flags=re.S))
    out, last_date, dated_at = [], None, -9
    for i, sent in enumerate(SENT_SPLIT.split(plain)):
        dm = DATE_RX.search(sent)
        md = None if dm else MONTH_DAY.search(sent)
        if dm:
            mo, dd, yy = (dm.group(1), dm.group(2), dm.group(3)) if dm.group(1) else (dm.group(5), dm.group(4), dm.group(6))
            if mo in MONTHS:
                last_date, dated_at = date(int(yy), MONTHS[mo], int(dd)).isoformat(), i
        elif md and last_date:
            # "On July 1, Reinhart signed ...": the year is the one the text was already in (the next one if the month is earlier)
            ld = date.fromisoformat(last_date)
            try:
                guess = date(ld.year, MONTHS[md.group(1) or md.group(4)], int(md.group(2) or md.group(3)))  # "July 1" / "29 July"
            except ValueError:
                guess = None
            if guess:
                if guess < ld:
                    guess = guess.replace(year=ld.year + 1)
                last_date, dated_at = guess.isoformat(), i
        d = deal_from_text(sent)
        if not d or EUROPE.search(sent):
            continue
        # years the sentence mentions as when something happened, not as the season the deal runs through
        bare = re.sub(r"\b(?:through|thru|until|expires?|ends?|runs? to)\s+(?:the\s+)?(?:end of the\s+)?20\d\d(?:[–-](?:20)?\d\d)?", "", sent, flags=re.I)
        # (a season, "returned in 2021–22 on a six-year deal", is not when he signed)
        y = [x for x in re.findall(r"\b(20[0-3]\d)\b(?![–-](?:20)?\d\d)", bare) if int(x) <= today.year]
        # no date of its own: the narrative's date so far ("On July 22, 2022, Tkachuk was traded ... Tkachuk signed an
        # eight-year, $76 million contract before being traded"), unless it names a different year
        # (only right after a dated sentence: articles aren't always told in order)
        near = last_date and i - dated_at <= 2
        # (years after the narrative's are draft picks or seasons to come: "two first-round picks (2026 and 2028)")
        when = last_date if (dm or (md and last_date)) or (near and (not y or min(y) >= last_date[:4])) or (last_date and y and last_date[:4] in y) \
            else (f"{y[0]}-07-01" if y else None)
        if when and when > today.isoformat():
            continue  # a date in the future is a misread season ("through the 2031–32 season"), never a signing
        if when:
            out.append({"source": "Wikipedia article", "url": url, "date": when, "quote": sent.strip()[:240], **d})
    return out


# ---------------- Source 2: NHL.com team press releases ----------------
def release_text(page: str) -> str:
    """The release's text: the JSON-LD articleBody, decoded as JSON (unicode_escape on UTF-8 bytes turned every dash and
    accent into mojibake, 'EDMONTON, AB Ã¢ÂÂ The Edmonton Oilers'), else the page with tags removed."""
    m = re.search(r'"articleBody":"((?:[^"\\]|\\.)*)"', page, re.S)
    body = None
    if m:
        try:
            body = json.loads('"' + m.group(1) + '"')
        except ValueError:
            body = m.group(1).encode().decode("unicode_escape", "ignore").encode("latin-1", "ignore").decode("utf-8", "ignore")
    text = html.unescape(body if body is not None else re.sub(r"<[^>]+>", " ", page))
    if re.search("[\u00c2\u00c3\u00e2][\u0080-\u00bf]", text):  # UTF-8 read as Latin-1 (pages cached before the fix)
        try:
            text = text.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    text = re.sub(r"([a-z.])[\"“](?=[A-Z])", r"\1. ", text)  # 'extension."Since joining' -> two sentences
    return " ".join(text.replace("*", "").replace("\\", " ").split())


def release_deal(url: str) -> dict | None:
    page = get(url, None)  # a press release doesn't change
    if not page:
        return None
    text = release_text(page)
    for para in re.split(r"(?<=[a-z0-9)])\.\s+(?=[A-Z])", text)[:6]:  # the deal is in the opening lines
        d = deal_from_text(para)
        if d:
            dm = re.search(r'"datePublished":"(\d{4}-\d\d-\d\d)', page)
            return {"source": "nhl.com", "url": url, "date": dm.group(1) if dm else None, "quote": para[:240], **d}
    return None


# ---------------- Source 3: ProHockeyRumors ----------------
def phr_slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s.replace(".", "").replace("'", "")).strip("-")


def phr_items(url: str, max_age: float) -> list[dict]:
    x = get(url, max_age)
    if not x:
        return []
    items = []
    for it in re.findall(r"<item>(.*?)</item>", x, re.S):
        title = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", re.search(r"<title>(.*?)</title>", it, re.S).group(1)))
        link = re.search(r"<link>(.*?)</link>", it).group(1)
        # the day it was posted in North American Eastern time: feeds stamp posts in UTC, so an evening post carried the
        # next day's date and the Inside Scoop showed a report dated tomorrow (Kucherov, Nov 4, 2026)
        pub_at = parsedate_to_datetime(re.search(r"<pubDate>(.*?)</pubDate>", it).group(1))
        pub = (pub_at.astimezone(EASTERN) if pub_at.tzinfo else pub_at).date().isoformat()
        body = re.search(r"<content:encoded><!\[CDATA\[(.*?)\]\]>", it, re.S)
        raw = body.group(1) if body else ""
        if not raw:  # Blogger and other feeds put the article in <description>, escaped or in CDATA
            dm = re.search(r"<description>(.*?)</description>", it, re.S)
            raw = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", dm.group(1))) if dm else ""
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw)).split())
        text = re.sub(r"\s+([.,;:])", r"\1", text)  # "Lucas Raymond . The deal" (left by removed links)
        items.append({"title": title, "url": link, "date": pub, "text": text})
    return items


OTHERS: set[str] = set()      # every rostered player's full name (normalized), filled in main()
OTHER_LAST: set[str] = set()  # and last names, for possessives ("Marchenko's")
EUROPE = re.compile(r"\b(SHL|KHL|Liiga|DEL|Swiss|Switzerland|Sweden|Swedish|Finland|Finnish|Czech|Extraliga|Germany|German|National League|overseas|Europe|European)\b", re.I)


def deal_date(text: str, item_date: str, d: dict) -> str | None:
    """When a deal in a news sentence was signed: the article's date, unless the sentence says otherwise. Sets d["start"]
    for 'the final year of an eight-year contract'. None when it recalls an older deal without saying when."""
    day = date.fromisoformat(item_date)
    season = day.year if day.month >= 7 else day.year - 1  # the season the article is about
    # where he is in the deal: 'the final year of an eight-year contract', 'entering the final season of',
    # 'in year two of', 'the penultimate season of', 'entering its fourth season': the deal started seasons ago
    nth = "final|last|penultimate|" + "|".join(ORDINAL)
    of_deal = r" of (?:an? |his |the |this )?(?:[\w$.,()-]+ ){0,4}?(?:contract|deal|extension|pact|ELC)\b"  # not "final season of RFA eligibility"
    m = re.search(r"\b(" + nth + r") (?:year|season|campaign)" + of_deal, text, re.I) \
        or re.search(r"\b(?:in |entering )?year (one|two|three|four|five|six|seven|eight|[1-8])" + of_deal, text, re.I) \
        or re.search(r"\bentering (?:its|his|the) (" + nth + r") (?:year|season)\b", text, re.I)
    if m and d.get("term"):
        w = m.group(1).lower()
        k = d["term"] if w in ("final", "last") else d["term"] - 1 if w == "penultimate" else ORDINAL.get(w) or NUM.get(w) or int(w)
        # "entering" before the season starts (in the summer) is about the coming season
        d["start"] = season - k + 1
        return f"{d['start'] - (1 if d.get('ext') else 0)}-07-01" if d["start"] < season else item_date
    m = re.search(r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2}),\s+(20\d\d)", text)
    if m:
        when = date(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))
        if when < day - timedelta(days=60):
            return when.isoformat()
    # "signed with New York in June 2025", "In 2024, the Blackhawks signed ...", "back in 2019"
    m = re.search(r"\b(?:in|back in|signed in|during|of)\s+(?:(" + "|".join(MONTHS) + r")\s+)?(20\d\d)\b(?![–-])", text, re.I)
    if m and int(m.group(2)) <= day.year:
        when = date(int(m.group(2)), MONTHS.get((m.group(1) or "").capitalize(), 7), 1)
        if when < day - timedelta(days=60):
            return when.isoformat()
    # "signed before the 2021-22 campaign"
    m = re.search(r"\b(?:before|prior to|ahead of) the (20\d\d)[–-](?:20)?\d\d (?:season|campaign)\b", text, re.I)
    if m and int(m.group(1)) < season:
        d["start"] = int(m.group(1))
        return f"{m.group(1)}-07-01"
    if re.search(r"\b(?:last|this past) (?:summer|offseason|off-season)\b", text, re.I):
        return f"{day.year if day.month >= 9 else day.year - 1}-07-01"  # written in November: this year's; in May: last year's
    if re.search(r"\bfor this season\b|\bwhich began this season\b", text, re.I) and d.get("term"):
        d["start"] = season  # "a one-year, $1MM contract for this season", written in March
        return item_date
    if HIST_REJECT.search(text):
        return None
    return item_date


SIGN_TITLE = re.compile(r"\b(?:re-)?(?:sign|signs|signing|extend|extends|extension|agree|agrees|ink|inks|contract|deal|terms)\b", re.I)
# a signing told as news ("have signed", "announced", "agreed to terms"), as opposed to a recap of a deal in a post
# about something else ("Anaheim then re-upped him on a two-year extension")
ANNOUNCE = re.compile(r"\b(?:have|has|’ve|'ve)\s+(?:re-)?(?:signed|inked|extended|agreed|come to terms|re-upped)\b|\bannounced?\b|\bagreed? to terms\b|"
                      r"\breportedly signing\b|\bofficial\b|\bper (?:a )?team (?:release|announcement)\b|\bteam release\b", re.I)


def phr_deals(name: str, items: list[dict]) -> list[dict]:
    """Deals in news posts, only from sentences that name the player (roundup posts cover many players). A deal dated by
    the post itself (not by what the sentence says) must come from a post about his signing, or be told as news."""
    last = norm(name).split()[-1]
    out = []
    for it in items:
        sents = re.split(r"(?<=[a-z0-9)])\.\s+(?=[A-Z])", it["text"])
        signing_post = bool(re.search(r"\b" + re.escape(last) + r"s?\b", norm(it.get("title", "")))) and SIGN_TITLE.search(it.get("title", "")) is not None
        for si, sent in enumerate(sents):
            ns = norm(sent)
            at = re.search(r"\b" + re.escape(last) + r"s?\b", ns)  # a whole word: "Reilly" is not in "O'Reilly"
            if not at or EUROPE.search(sent):
                continue
            # another rostered player named before him is the sentence's subject ("Durzi signed a four-year ... too high
            # for Spence"; "signed forward Travis Boyd to a one-year ..., forward Dakota Mermis ...")
            if any(re.search(r"\b" + re.escape(l) + r"s?\b", ns[:at.start()]) for l in OTHER_LAST if l != last and l not in norm(name).split()):
                continue
            # "X are expected to sign Y to a seven-year extension, Friedman reports": an insider-reported agreement, not a guess
            if re.search(r"\b(?:report|according to|Friedman|LeBrun|Seravalli|Dreger|McKenzie|Pagnotta|Johnston)", sent, re.I):
                sent = re.sub(r"\b(are|is) expected to (sign|agree to terms with|ink|finalize)\b", r"\1 reportedly signing", sent)
            sp = SPECULATION.search(sent)
            part = sent[:sp.start()] if sp else sent  # "signed a one-year deal for $12MM, where he will exceed $15MM" -> the fact only
            d = deal_from_text(part, ". ".join(sents[si + 1:si + 4]))  # the cap hit is often in the next sentence
            if d and d.get("term") is None and not re.search(r"entry", it.get("title", ""), re.I) and not ANNOUNCE.search(part):
                continue  # "beyond his entry-level contract, this is the longest ...": a mention, not the deal
            if d and re.search(r"\bsign|extension|agree|inked|deal|contract\b", part, re.I):
                when = deal_date(part, it["date"], d)
                if when is None or (when == it["date"] and not d.get("start") and not signing_post and not ANNOUNCE.search(part)):
                    continue
                if when != it["date"]:
                    d = {**d, "ext": False} if "extension" not in part.lower() else d
                # a sentence that also names another NHL player ("... like Tim Stützle and his eight-year deal",
                # "Marchenko's six-year extension") is about someone else's deal, or comparing
                ns = norm(sent)
                if any(o in ns for o in OTHERS if o != norm(name)) or any(f"{l}s " in ns.replace("’", "").replace("'", "") for l in OTHER_LAST if l != last):
                    continue
                out.append({"source": "ProHockeyRumors", "url": it["url"], "date": when, "quote": part[:240], **d})
                break
        else:
            # a post about his signing that names him in the title, then says "has signed the center to a five-year,
            # $22.5MM contract": the deal in its opening sentences, when they name no other player
            if signing_post and not SPECULATION.search(it["title"]):
                for si, sent in enumerate(sents[:5]):
                    ns = norm(sent)
                    if any(re.search(r"\b" + re.escape(l) + r"s?\b", ns) for l in OTHER_LAST if l != last and l not in norm(name).split()):
                        continue
                    sp = SPECULATION.search(sent)
                    part = sent[:sp.start()] if sp else sent
                    d = deal_from_text(part, ". ".join(sents[si + 1:si + 4]))
                    if d and re.search(r"\bsign|extension|agree|inked\b", part, re.I) and not HIST_REJECT.search(part):
                        out.append({"source": "ProHockeyRumors", "url": it["url"], "date": it["date"], "quote": part[:240], **d})
                        break
    return out


# ---------------- Combine ----------------
def start_season(d: dict) -> tuple[int, bool]:
    if d.get("start"):
        return d["start"], False
    day = date.fromisoformat(d["date"])
    # a multi-year deal signed from November to February is an extension whatever the sentence calls it (free agents
    # and holdouts sign by October; mid-season signings of more than a year are teams locking up their own players)
    ext = d.get("ext") or (day.month in (11, 12, 1, 2) and (d.get("term") or 0) >= 2 and not d.get("elc"))
    start = day.year + (1 if ext and day.month >= 7 else 0)
    if not ext and day.month <= 2:
        start = day.year - 1
    return start, day.month >= 9 or day.month <= 2


ELC_MAX = 1_200_000  # entry-level cap hits top out near $1M (plus a little room for CBA changes)


def elc_years(born: str | None, signed: str) -> int | None:
    """Entry-level contract length by age at signing (CBA): 18-21 -> 3, 22-23 -> 2, 24+ -> 1."""
    if not born:
        return None
    b, s_ = date.fromisoformat(born), date.fromisoformat(signed)
    age = s_.year - b.year - ((s_.month, s_.day) < (b.month, b.day))
    return 3 if age <= 21 else 2 if age <= 23 else 1


def summarize(deals: list[dict], cur_start: int, player: dict | None = None, games=None) -> dict | None:
    """The newest deal in `deals`, its fields filled from the highest-priority source that reported it. player and
    games (see resolve) let an entry-level deal before it be read with its slides."""
    if not deals:
        return None
    latest = max(deals, key=lambda d: (d["date"], -PRIORITY[d["source"]]))
    day = date.fromisoformat(latest["date"])
    same = [d for d in deals if abs((date.fromisoformat(d["date"]) - day).days) <= 150 and d["term"] == latest["term"]]
    same.sort(key=lambda d: PRIORITY[d["source"]])
    pick = lambda f: next((d for d in same if d.get(f)), None)
    t, a, s = pick("term"), pick("aav"), pick("start")
    start, guessed = start_season(s or latest)
    # Called an "extension" but signed after his previous deal had already run out (an RFA re-signing in
    # September, say): it covers the season about to start, not the next one.
    older = [d for d in deals if date.fromisoformat(d["date"]) < day - timedelta(days=150) and d.get("term")]
    if not (s and s.get("start")) and older:
        prev = summarize(older, cur_start, player, games)  # the deal before, resolved by the same rules
        if prev["elc"] and player and games is not None:
            prev = adjust_elc({**prev, "born": player.get("born")}, games(), cur_start)  # when it really ran out
        prev_end = prev["end"]
        season = day.year if day.month >= 7 else day.year - 1  # the season under way (or about to start) when he signed
        if latest.get("ext") and 7 <= day.month <= 10 and prev_end < day.year:  # a re-signing after it ran out (summer, or a holdout)
            start = day.year
        elif prev_end >= season and not latest.get("elc") and not 7 <= day.month <= 8:
            # his previous deal still covered the season he signed in: whatever the sentence called it, this one is an
            # extension and starts the season after ("Barkov signed an eight-year contract" in October 2021 -> 2022-23).
            # Not in July or August: that's free agency, and a deal "still running" then is more often a misread one.
            start, guessed = max(start, season + 1), False
    out = {"term": t["term"], "signed": latest["date"], "start": start, "end": start + t["term"] - 1, "startGuessed": guessed,
           "elc": t["term"] <= 3 and any(d.get("elc") for d in same), "reported": all(d.get("reported") for d in same), "aav": None, "src": {"term": {"source": t["source"], "url": t["url"], "date": t["date"]}}, "alts": []}
    if a and out["elc"] and a["aav"] > ELC_MAX:
        a = None  # an extension's cap hit picked up by the entry-level deal: leave it to the ELC default
    if a:
        out["aav"] = a["aav"]
        out["src"]["aav"] = {"source": a["source"], "url": a["url"], "date": a["date"], "quote": a.get("quote")}
        out["alts"] = [{"source": d["source"], "aav": d["aav"], "url": d["url"]} for d in same if d.get("aav") and d is not a and abs(d["aav"] - a["aav"]) > 25_000]
    out["_day"] = day
    return out


def resolve(player: dict, deals: list[dict], cur_start: int, games=None) -> dict:
    """His current deal (and a signed extension that starts later, as `next`). games: a function returning his NHL
    games by season, for entry-level deals (see adjust_elc)."""
    elc_dates = sorted(d["date"] for d in deals if d.get("elc") and d.get("date"))
    for d in deals:
        # an entry-level deal with no stated length gets the CBA length for his age; only the first one he signed
        # (a later "entry-level" mention is a news recap, and an extension is never entry-level)
        if d.get("elc") and not d.get("term") and d.get("date") and not d.get("ext") and d["date"] == elc_dates[0]:
            d["term"], d["termFromAge"] = elc_years(player.get("born"), d["date"]), True
    row = {**player, "term": None, "signed": None, "start": None, "end": None, "aav": None, "status": "unknown",
           "startGuessed": False, "elc": False, "src": {}, "alts": []}
    deals = [d for d in deals if d.get("date") and d.get("term")]
    if player.get("born"):
        b = date.fromisoformat(player["born"])
        deals = [d for d in deals if d["date"] >= date(b.year + 17, 1, 1).isoformat()]  # nobody signs an NHL deal before 17
    main = summarize(deals, cur_start, player, games)
    if not main:
        return row
    nxt = None
    if main["start"] > cur_start:
        # an extension that hasn't started: this season is still played on the deal before it. That deal is the
        # current one even when its seasons look short (an entry-level deal that slid is checked below); an
        # extension is never shown as the deal he's playing on now.
        before = [d for d in deals if date.fromisoformat(d["date"]) < main["_day"] - timedelta(days=30)]
        cur = summarize(before, cur_start, player, games)
        if cur:
            main, nxt = cur, main
    main.pop("_day", None)
    row.update(main, status="signed" if main["end"] >= cur_start else "expired?")
    if games is not None and row.get("elc"):
        adjust_elc(row, games(), cur_start)
    if nxt:
        nxt.pop("_day", None)
        row["next"] = {k: nxt.get(k) for k in ("term", "signed", "start", "end", "aav", "elc", "reported", "src")}
    return row


def memo(fn):
    """fn(), called at most once."""
    box = []
    return lambda: box[0] if box else (box.append(fn()) or box[0])


def nhl(url: str, max_age: float = 0.5):
    return get(f"https://api-web.nhle.com/v1/{url}", max_age, as_json=True)


def nhl_games(pid: int) -> dict[int, int]:
    """NHL regular-season games played by season (start year), from the player's NHL.com page data."""
    d = nhl(f"player/{pid}/landing", 7) or {}
    out: dict[int, int] = {}
    for s in d.get("seasonTotals", []):
        if s.get("leagueAbbrev") == "NHL" and s.get("gameTypeId") == 2:
            y = int(str(s["season"])[:4])
            out[y] = out.get(y, 0) + (s.get("gamesPlayed") or 0)
    return out


def age_on(born: str, day: date) -> int:
    b = date.fromisoformat(born)
    return day.year - b.year - ((day.month, day.day) < (b.month, b.day))


def adjust_elc(row: dict, games: dict[int, int] | None, cur_start: int) -> dict:
    """The seasons an entry-level deal really covers, by the CBA's rules and his NHL games (public NHL stats):
    - signed late in a season (March to June) and played NHL games that season: that season was the deal's first ("burned");
    - the 'slide': a player 18 or 19 (as of September 15) who plays fewer than 10 NHL games in a season doesn't use up
      that year; the deal is pushed back a season, at most twice. Only finished seasons count.
    Sets start/end (term unchanged) and `slid` (seasons pushed back)."""
    if not row.get("elc") or not row.get("start") or not row.get("term") or games is None or row.get("src", {}).get("term", {}).get("source") == "Curated correction":
        return row
    start = row["start"]
    signed = date.fromisoformat(row["signed"]) if row.get("signed") else None
    if signed and 3 <= signed.month <= 6 and start == signed.year and games.get(signed.year - 1, 0) > 0:
        start = signed.year - 1
        row["startGuessed"] = False
    slid = 0
    if row.get("born"):
        s = start + (1 if start != row["start"] else 0)  # a burned season was played, it doesn't slide
        while slid < 2 and s < cur_start and age_on(row["born"], date(s, 9, 15)) <= 19 and games.get(s, 0) < 10:
            slid, s = slid + 1, s + 1
    row.update(start=start + slid, end=start + slid + row["term"] - 1)
    if slid:
        row["slid"] = slid
    if row.get("status") in ("signed", "expired?"):
        row["status"] = "signed" if row["end"] >= cur_start else "expired?"
    return row


def main() -> None:
    if "--apply-fixes" in sys.argv:  # re-apply data/contractFixes.json to the last built list, no fetching
        write(json.loads(OUT.read_text()))
        print("applied curated corrections to", OUT)
        return
    recent = "--recent" in sys.argv
    cur = str(nhl("club-schedule-season/DET/now")["currentSeason"])
    cur_start = int(cur[:4])
    teams = sorted(t["teamAbbrev"]["default"] for t in nhl("standings/now")["standings"])
    rosters = {}
    for t in teams:
        r = nhl(f"roster/{t}/current") or {}
        for grp in ("forwards", "defensemen", "goalies"):
            for p in r.get(grp, []):
                rosters[p["id"]] = {"id": p["id"], "name": f"{p['firstName']['default']} {p['lastName']['default']}", "team": t,
                                    "pos": p.get("positionCode"), "born": p.get("birthDate")}
    print(f"{len(rosters)} players on current NHL rosters")
    OTHERS.update(norm(p["name"]) for p in rosters.values())
    OTHER_LAST.update(norm(p["name"]).split()[-1] for p in rosters.values() if len(norm(p["name"]).split()[-1]) > 3)
    # last run: the stored copy (restored from Firestore), or a newer full build committed as model/contracts.json
    cands = [json.loads(p.read_text()) for p in (PREV, ROOT / "model" / "contracts.json", OUT) if p.exists()]
    prev = max(cands, key=lambda c: c.get("builtAt", "")) if cands else None  # the latest full build wins

    if recent:  # nightly: just apply the latest signing news to last run's list
        if not prev:
            print("no previous contracts file; run the full job first"); return
        items = phr_items("https://www.prohockeyrumors.com/feed", 0.4) + phr_items("https://www.prohockeyrumors.com/category/transactions/feed", 0.4)
        by_id = {p["id"]: p for p in prev["players"]}
        n = 0
        for pid, p in rosters.items():
            ds = phr_deals(p["name"], [it for it in items if norm(p["name"]).split()[-1] in norm(it["title"])])
            old = by_id.get(pid)
            if ds and (not old or not old.get("signed") or ds[0]["date"] > old["signed"]):
                new = resolve(p, ds, cur_start, memo(lambda pid=pid: nhl_games(pid))); n += 1
                if old and old.get("status") == "signed" and (new.get("start") or 0) > cur_start and (old.get("start") or 0) <= cur_start:
                    # an extension in the news: this season's deal stays, the extension goes alongside it
                    old.update(team=p["team"], next={k: new.get(k) for k in ("term", "signed", "start", "end", "aav", "elc", "reported", "src")})
                else:
                    by_id[pid] = new
            elif old:
                old.update(team=p["team"])  # trades: keep the deal, update the team
        for pid in set(by_id) - set(rosters):
            by_id[pid]["onRoster"] = False
        prev.update(players=sorted(by_id.values(), key=lambda r: (r["team"], r["name"])), asOf=date.today().isoformat(),
                    newsAt=datetime.now(timezone.utc).isoformat())  # builtAt stays the full build's time
        write(prev)
        print(f"recent: {len(items)} news items, {n} contracts updated")
        return

    # Source 5: team season pages (2019-20 on covers every deal that can still be running)
    seasons = [f"{y}{y + 1}" for y in range(2019, cur_start + 1)]
    signings = [x for s in seasons for t in PAGES for x in (season_signings(t, s, cur) if not (t == "SEA" and s < "20212022") else [])]
    by_name: dict[str, list[dict]] = {}
    for x in signings:
        by_name.setdefault(norm(x["name"]), []).append(x)
    print(f"Wikipedia season pages: {len(signings)} signings")

    # Source 4: player articles (try the linked title, then disambiguations)
    titles = {pid: [x["article"] for x in by_name.get(norm(p["name"]), [])[-1:]] + [p["name"], f"{p['name']} (ice hockey)",
              f"{p['name']} (ice hockey, born {str(p.get('born') or '')[:4]})"] for pid, p in rosters.items()}
    texts = {}
    for k in range(4):
        want = sorted({t[k] for pid, t in titles.items() if k < len(t) and not is_bio(texts.get(pid))})
        got = articles(want)
        for pid, t in titles.items():
            if k < len(t) and not is_bio(texts.get(pid)) and is_bio(got.get(t[k])):
                texts[pid] = got[t[k]]; titles[pid] = [t[k]]
    print(f"Wikipedia articles: {len(texts)} players")

    players, counts = [], {"nhl.com": 0, "ProHockeyRumors": 0}
    for i, (pid, p) in enumerate(sorted(rosters.items(), key=lambda kv: (kv[1]["team"], kv[1]["name"]))):
        url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(titles[pid][0].replace(" ", "_")) if pid in texts else None
        deals = [x for x in by_name.get(norm(p["name"]), []) if x["date"] and x["term"]]
        deals += article_deals(texts.get(pid, ""), url) if url else []
        cand = resolve(p, deals, cur_start)
        # Source 2: the team's press release for the latest deal (linked from the season page)
        if cand["signed"]:
            for x in deals:
                if x["source"] == "Wikipedia season page" and x["date"] and abs((date.fromisoformat(x["date"]) - date.fromisoformat(cand["signed"])).days) <= 150:
                    for u in x.get("releases", [])[:2]:
                        d = release_deal(u)
                        if d:
                            deals.append({**d, "date": d["date"] or x["date"]}); counts["nhl.com"] += 1
                            break
        # Source 3: ProHockeyRumors, when the cap hit is still missing or the deal may be newer than what we know
        games = memo(lambda pid=pid: nhl_games(pid))
        cand = resolve(p, deals, cur_start, games)
        # (also when the deal ends this season, or the best we have is an extension: the news may have the deal he's on)
        if not cand["aav"] or cand["status"] != "signed" or (cand["end"] or 0) <= cur_start or (cand["start"] or 0) > cur_start:
            items = phr_items(f"https://www.prohockeyrumors.com/players/{phr_slug(p['name'])}/feed", 7)
            ds = phr_deals(p["name"], items)
            if not ds and items and cand["signed"] and items[-1]["date"] > cand["signed"]:
                for page in (2, 3):  # older news, back to the signing
                    more = phr_items(f"https://www.prohockeyrumors.com/players/{phr_slug(p['name'])}/feed?paged={page}", 7)
                    ds = phr_deals(p["name"], more)
                    if ds or not more or more[-1]["date"] <= cand["signed"]:
                        break
            if ds:
                deals += ds; counts["ProHockeyRumors"] += 1
        players.append(resolve(p, deals, cur_start, games))
        if i % 100 == 99:
            print(f"  {i + 1}/{len(rosters)} players ({fetched['network']} pages fetched, {fetched['cache']} from cache)")

    # players on no current roster (long-term injured reserve, say) whose deal still runs: kept from the last run
    have = {r["id"] for r in players}
    for r in (prev or {}).get("players", []):
        if r.get("id") not in have and r.get("status") == "signed" and (r.get("end") or 0) >= cur_start:
            players.append({**r, "onRoster": False})
    block = (prev or {}).get("block", [])
    out = {"asOf": date.today().isoformat(), "builtAt": datetime.now(timezone.utc).isoformat(), "season": cur, "cap": CAP, "priority": PRIORITY,
           "sources": {"term": "NHL.com team releases, ProHockeyRumors, Wikipedia (CC BY-SA)", "aav": "NHL.com team releases, ProHockeyRumors, Wikipedia (CC BY-SA)",
                       "rosters": "NHL api-web.nhle.com current rosters"},
           "players": players, "block": block}
    write(out)
    signed = [r for r in players if r["status"] == "signed"]
    by_src = {}
    for r in signed:
        if r["aav"]:
            by_src[r["src"]["aav"]["source"]] = by_src.get(r["src"]["aav"]["source"], 0) + 1
    print(f"{len(signed)}/{len(players)} with a current deal; {sum(by_src.values())} with a cap hit {by_src}; pages: {fetched}")


def clean(out: dict) -> dict:
    """Rows a deal can't look like: entry-level is 3 years or less with a cap hit near $1M. (The nightly path starts
    from the stored copy, which may still hold an extension's cap hit on the entry-level row from an older build.)"""
    for r in out.get("players", []):
        if r.get("elc") and (r.get("term") or 0) > 3:
            r["elc"] = False
        if r.get("elc") and (r.get("aav") or 0) > ELC_MAX:
            r["aav"] = None
            r.get("src", {}).pop("aav", None)
            r["alts"] = []
        if (r.get("next") or {}).get("elc") and (r["next"].get("term") or 0) > 3:
            r["next"]["elc"] = False
    return out


TRACKED = ("team", "status", "term", "start", "end", "aav", "elc")
TRACKING_FROM = "2026-10-14"  # first day first-observed dates were recorded; anything older is reconstructed


def provenance(out: dict) -> dict:
    """Point-in-time history for every contract row (audit A4), against the copy we're about to replace:
    firstObservedAt (when this pipeline first saw the deal; rows older than tracking are marked reconstructed),
    lastSeenAt (this run), and history: the previous values, with when they stopped being current, whenever a
    tracked field changes. A correction never erases what we believed before."""
    today = date.today().isoformat()
    try:
        prev = {r["id"]: r for r in json.loads(OUT.read_text()).get("players", [])}
    except Exception:
        prev = {}
    for r in out.get("players", []):
        p = prev.get(r["id"])
        key = lambda x: {k: x.get(k) for k in TRACKED} | {"next": {k: (x.get("next") or {}).get(k) for k in ("start", "end", "aav", "term")} if x.get("next") else None}
        r["firstObservedAt"] = (p or {}).get("firstObservedAt") or (TRACKING_FROM if p else today)
        if p and not p.get("firstObservedAt"):
            r["provenance"] = "reconstructed: seen before first-observed dates were tracked"
        elif p and p.get("provenance"):
            r["provenance"] = p["provenance"]
        r["lastSeenAt"] = today
        hist = list((p or {}).get("history") or [])
        if p and key(p) != key(r):
            hist.append({**key(p), "currentFrom": p.get("lastChangedAt") or p.get("firstObservedAt") or TRACKING_FROM, "replacedOn": today})
            r["lastChangedAt"] = today
        elif p and p.get("lastChangedAt"):
            r["lastChangedAt"] = p["lastChangedAt"]
        if hist:
            r["history"] = hist[-10:]
    return out


FIXES = Path(os.environ.get("CONTRACT_FIXES", ROOT / "data" / "contractFixes.json"))
FIX_SOURCE = "Curated correction"
DEAL_FIELDS = ("term", "signed", "start", "end", "aav", "elc")


def load_fixes(path: Path = FIXES) -> list[dict]:
    try:
        return json.loads(path.read_text()).get("fixes", [])
    except (OSError, ValueError):
        return []


def apply_fixes(out: dict, fixes: list[dict] | None = None) -> dict:
    """Curated, source-backed corrections (data/contractFixes.json) for deals the scraped sources get wrong. They rank
    above every scraped source and below the owner's edits on the site (applied in the app). A fix gives way when the
    sources find a deal signed after the fix was checked (a new contract; or an extension, which then goes alongside the
    fix as `next`).
    A fix for a player on no roster list (injured reserve) adds his row."""
    fixes = load_fixes() if fixes is None else fixes
    cur_start = int(str(out.get("season", "0"))[:4])
    rows = {r["id"]: r for r in out.get("players", [])}
    for fx in fixes:
        src = {"source": FIX_SOURCE, "url": fx.get("url"), "date": fx.get("date"), "quote": fx.get("quote") or fx.get("note")}
        r = rows.get(fx["id"])
        if r is None:
            r = {"id": fx["id"], "name": fx["name"], "team": fx.get("team"), "pos": fx.get("pos"), "born": fx.get("born"), "onRoster": False,
                 "term": None, "signed": None, "start": None, "end": None, "aav": None, "status": "unknown", "startGuessed": False,
                 "elc": False, "src": {}, "alts": []}
            rows[fx["id"]] = r
            out.setdefault("players", []).append(r)
        scraped = {k: r.get(k) for k in DEAL_FIELDS} | {"reported": r.get("reported", False), "src": r.get("src") or {}}
        # newer: a deal the sources date after the fix was checked (anything signed before then was weighed when it was made)
        newer = bool(scraped["signed"] and scraped["signed"] > max(fx.get("checked") or "", fx.get("signed") or ""))
        if newer and (scraped["start"] or 0) <= cur_start <= (scraped["end"] or 0):
            continue  # the sources found a deal signed since the fix that covers this season: the fix is out of date
        same_deal = scraped["signed"] == fx.get("signed") or (scraped["start"], scraped["term"]) == (fx.get("start"), fx.get("term"))
        r.update({k: fx[k] for k in DEAL_FIELDS if fx.get(k) is not None})
        r["src"] = {"term": dict(src)}
        if fx.get("aav") is not None:
            r["src"]["aav"] = {**src, "url": fx.get("aavUrl") or src["url"], "quote": fx.get("aavQuote") or src["quote"]}
        elif same_deal and scraped["aav"] and scraped["src"].get("aav"):
            r["src"]["aav"] = scraped["src"]["aav"]  # the fix corrects the seasons only: the scraped cap hit stands
        else:
            r["aav"] = None  # the scraped cap hit belonged to another deal
        r.update(startGuessed=False, alts=[], reported=False, curated=True)
        r.pop("slid", None)
        nxt = fx.get("next", "keep")
        if newer and nxt in ("keep", None):
            nxt = scraped  # the sources' newer deal starts after this season: it's the extension
        if nxt is None:
            r.pop("next", None)
        elif nxt == "keep":
            if r.get("next") and (r["next"].get("start") or 0) <= (r.get("end") or 0):
                r.pop("next", None)  # overlaps the corrected deal: it was a misread of it
        else:
            n_src = nxt.get("src") or {"term": {"source": FIX_SOURCE, "url": nxt.get("url"), "date": nxt.get("date"), "quote": nxt.get("quote")}}
            if "src" not in nxt and nxt.get("aav") is not None:
                n_src["aav"] = {"source": FIX_SOURCE, "url": nxt.get("aavUrl") or nxt.get("url"), "date": nxt.get("date"),
                                "quote": nxt.get("aavQuote") or nxt.get("quote")}
            r["next"] = {**{k: nxt.get(k) for k in DEAL_FIELDS}, "reported": bool(nxt.get("reported")), "src": n_src}
        if r.get("end") is not None:
            r["status"] = "signed" if r["end"] >= cur_start else "expired?"
    return out


def tag_deals(out: dict) -> dict:
    """Each cap hit's source records which deal it belongs to (the row's signing date), so a publish that merges over
    the stored copy can drop a cap hit left over from an older deal (scripts/publish.mjs cleanContracts)."""
    for r in out.get("players", []):
        for row in (r, r.get("next") or {}):
            a = (row.get("src") or {}).get("aav")
            if a is not None and row.get("signed"):
                a["deal"] = row["signed"]
    return out


def write(out: dict) -> None:
    out = provenance(tag_deals(clean(apply_fixes(out))))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out))


def run_logged() -> None:
    if "--apply-fixes" in sys.argv:
        return main()  # a local step, not a job run: no run log
    job = "contracts-news" if "--recent" in sys.argv else "contracts"
    started = datetime.now(timezone.utc)
    ok, err, notes, health = True, None, {}, []
    try:
        main()
        if OUT.exists():
            c = json.loads(OUT.read_text())
            ps = c.get("players", [])
            notes = {"players": len(ps), "withCurrentDeal": sum(p.get("status") == "signed" for p in ps),
                     "withCapHit": sum(bool(p.get("aav")) for p in ps if p.get("status") == "signed")}
            deal_share = notes["withCurrentDeal"] / max(1, notes["players"])
            health.append({"ok": deal_share >= 0.9, "what": "Players with a current deal", "detail": f"{notes['withCurrentDeal']} of {notes['players']} ({deal_share:.0%})"})
            health.append({"ok": notes["withCapHit"] >= 0.7 * notes["withCurrentDeal"], "what": "Current deals with a cap hit", "detail": f"{notes['withCapHit']} of {notes['withCurrentDeal']}; the rest show blank until a source or your edit fills them"})
        for h, v in by_host.items():
            if v.get("gaveUp"):
                health.append({"ok": False, "what": f"{h} requests", "detail": f"{v['gaveUp']} gave up after retries; those players keep last week's values"})
    except Exception as e:  # noqa: BLE001 - logged for the admin panel, then re-raised
        ok, err = False, repr(e)
        raise
    finally:
        done = datetime.now(timezone.utc)
        gh = os.environ.get("GITHUB_RUN_ID")
        log = {"job": job, "ok": ok, "error": err, "startedAt": started.isoformat(), "finishedAt": done.isoformat(),
               "seconds": round((done - started).total_seconds(), 1), "sources": by_host, "notes": notes, "health": health,
               "outputs": ["public/hockey/contracts.json"],
               "github": {"run": gh, "url": f"{os.environ.get('GITHUB_SERVER_URL')}/{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/{gh}"} if gh else {"local": True}}
        (ROOT / "public" / "admin").mkdir(parents=True, exist_ok=True)
        (ROOT / "public" / "admin" / f"run-{job}.json").write_text(json.dumps(log))


if __name__ == "__main__":
    run_logged()
