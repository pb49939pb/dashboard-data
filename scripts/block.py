"""Trade block from hockey news: players who've requested a trade or that insiders report are in trade talks.

Reads RSS feeds that allow it (ProHockeyRumors league and team feeds, NHL Trade Rumors, which quotes the insiders'
posts on X and TV, and Daily Faceoff), finds sentences that tie a trade request or trade talks to a named player, and
keeps a running list in public/hockey/contracts.json ("block"). Entries you added by hand are never touched. An entry
drops off when it goes quiet (60 days; 120 for a trade request), when a newer report says he's staying, or when he's
traded (his team changes).

    python scripts/block.py
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import contracts as C  # noqa: E402  (fetching, caching, run logs and the feed parser are shared)

C.DELAY.update({"www.nhltraderumors.me": 3.0, "www.dailyfaceoff.com": 3.0})
SLUG = {t: re.sub(r"[^a-z0-9]+", "-", n.lower().replace(".", "")).strip("-") for t, n in C.PAGES.items()}
FEEDS = [("NHL Trade Rumors", "https://www.nhltraderumors.me/feeds/posts/default?alt=rss&max-results=100"),
         ("Daily Faceoff", "https://www.dailyfaceoff.com/feed"),
         ("ProHockeyRumors", "https://www.prohockeyrumors.com/feed")] + \
        [("ProHockeyRumors", f"https://www.prohockeyrumors.com/category/{s}/feed") for s in SLUG.values()]

REQUEST = re.compile(r"request(?:ed|s|ing)? (?:a |to be )?trade|trade request|asked (?:for a trade|to be traded|out)|wants out\b|wants to be traded|"
                     r"demand(?:ed|s)? a trade|desire to move on|holdout|"
                     # B180 (2026-10-27): "Washington granted Miroshnichenko and his agent permission to seek a trade"
                     r"permission to (?:seek|find|explore|pursue) a (?:trade|deal)|(?:allowed|cleared) to (?:seek|find|explore) a trade", re.I)
TALKS = re.compile(r"trade block|on the block|being shopped|shopping (?:him|the)|listening (?:to|on) offers|fielding (?:calls|offers|interest)|field offers|"
                   r"open to (?:moving|trading|dealing)|exploring (?:a |the )?trade|gauging (?:the )?(?:trade )?(?:market|interest)|made available|"
                   r"is available(?! to the media)|available (?:in|via|for) (?:a )?trade|could be moved|likely to be moved|expected to be moved|trade candidate|"
                   r"trade chip|trade talks|advanced talks|trade discussions|trade conversations|has been floated|on the (?:trade )?market|"
                   # the club looking to move him on without the word "trade" (B292, Burakovsky: "the Senators are exploring a
                   # fresh start for him"; B269, Rust: "will deal if the price is met")
                   r"(?:explor(?:e|es|ed|ing)|seek(?:s|ing)?|look(?:s|ed|ing)? for|find(?:s|ing)?) (?:him |them )?(?:a |an )?(?:fresh start|change of scenery|new home)|"
                   r"will (?:deal|move) (?:him|them) if", re.I)
STAYING = re.compile(r"not (?:available|on the block|being shopped|looking to trade|interested in trading)|no (?:plans|intention) to (?:trade|move)|"
                     r"untouchable|off the table|(?:won['’]?t|will not|is not going to|isn['’]?t going to) be (?:traded|moved|dealt)|not being (?:traded|moved|dealt)|"
                     r"(?:is|isn['’]?t) going nowhere|(?:not|isn['’]?t|aren['’]?t) going anywhere|no (?:intention|plans?) of (?:trading|moving|dealing)|"
                     r"(?:we['’]re|we are|they['’]re|they are) not trading (?:him|you)|rescind|withdr[ae]w (?:his|the) (?:trade )?request|"
                     # the request itself denied (B276, Michkov): "have denied that one has been made", "hasn't requested a trade"
                     r"denie[sd] (?:that )?(?:one|a|any|the) (?:trade )?request|(?:has|have) not (?:formally )?(?:requested|asked for) a trade|"
                     r"(?:hasn['’]?t|haven['’]?t) (?:formally )?(?:requested|asked for) a trade|no formal (?:trade )?request|"
                     r"signed an? (?:[\w-]+ )?extension|agreed to an? (?:[\w-]+ )?extension|"
                     # a new deal with his own team, or the club saying no, ends a request or holdout too (Nikishin, B168)
                     r"(?<!to )(?<!would )(?<!could )\bsign(?:s|ed)? (?:[\w.'’-]+ ){1,3}to an? (?:[\w$.,-]+ ){0,4}(?:contract|deal)\b|holdout (?:is over|ends|ended)|"
                     r"end(?:s|ed)? (?:his|the) holdout|chose not to (?:fulfill|grant|honou?r)|settle[sd]? with\b|(?<!not )(?<!n't )(?<!n’t )(?<!if )\bmatched (?:the |an? |[\w.'’]+['’]s? )?(?:[\w-]+ )?offer sheet|"
                     # "signed a one-year, $3MM deal to remain a Hurricane despite his trade request" (Nikishin, B222)
                     r"(?<!to )(?<!would )(?<!could )\bsign(?:s|ed)? an? (?:[\w$.,-]+ ){0,4}(?:contract|deal) to (?:remain|stay)", re.I)
TRADED = re.compile(r"\b(?:was|has been|had been|got) traded\b|\b(?:have|has|had) (?:officially )?(?:acquired|traded)\b|\bacquired (?!.{0,15}\bif\b)|"
                    r"complete[sd]? (?:a |the )?(?:[\w-]+ )?trade|(?<!be )(?<!to be )\btraded to\b", re.I)
SPECULATIVE = re.compile(r"\b(?:mock|proposed|poll|hot take|could land|ideal|dream|fantasy|what if|should the|predict)", re.I)  # titles: ideas, not reports
INSIDERS = re.compile(r"Friedman|LeBrun|Seravalli|Dreger|McKenzie|Pagnotta|Kypreos|Johnston|Shannon|Murphy|Garrioch|Marek")
CUE_REACH = 90  # a cue belongs to the nearest player named within this many characters
# A cue that doesn't report a request or talks right now (2026-11-04, B222/B232/B244/B248): denied or left open
# ("hasn't requested a trade", "declined to say whether he has requested", "hasn't been involved in any trade talks",
# "if he were to ... field offers"), or about the past ("in 2023 ... he requested a trade", "a half-decade ago",
# "the Quinn Hughes trade talks before Hughes landed in Minnesota").
DENIED = re.compile(r"\b(?:not|never|no|nor|without|whether|if|unless|denie[sd]|deny)\b|n['’]t\b|stop(?:ped|s)? short of", re.I)
PAST = re.compile(r"\b(?:years?|decade|half-decade|seasons?) ago\b|\bbefore (?:he|[A-Z][\w'’-]+) (?:landed|was traded|was dealt|joined|arrived)\b|"
                  r"\bwhile (?:he|[A-Z][\w'’-]+) was (?:a|an|with)\b", re.I)
YEAR = re.compile(r"(?:^|\b(?:back|way back) )in (20\d\d)\b|\bin (20\d\d)\b", re.I)
# A cue that names a rumour rather than reports one (B276, Michkov): "the trade request rumor", "trade request
# speculation", "the 'Michkov wants out of Philly' rumors", "'NHL player wants to be traded' news"; or one the same
# sentence knocks down afterwards ("... thing can be pretty much put to bed", "have denied that one has been made").
RUMOUR = re.compile(r"^\s*(?:rumou?rs?|speculation|chatter|whispers|narrative)\b|^[^.;:!?]{0,25}?['’\"”]\s*(?:rumou?rs?|speculation|chatter|news|thing|narrative|story)\b", re.I)
HYPO_BEFORE = re.compile(r"\b(?:if|unless|should)\b[^.;]{0,60}\b(?:were|was|became|becomes|is ever|ever)\b", re.I)
KNOCKED = re.compile(r"\bput to bed\b|\bnot true\b|\bdenie[sd] (?:that|it|the)|\bshot down\b|\bfalse\b|\bunfounded\b", re.I)


SUBORD = re.compile(r"\b(?:than|now that|unlike|after|since|while)\b", re.I)


def owner(sent: str, cue: re.Match, ms: list[tuple[int, dict]]) -> tuple[int, dict] | None:
    """The player a cue is about: the nearest one named within reach, skipping a name that comes after the cue in a
    side clause ("Strome is a more likely trade candidate than Zach Whitecloud"; "Binnington is the top goalie left on
    the trade market now that Connor Hellebuyck is in New Jersey", B206)."""
    ok = [h for h in ms if not (h[0] > cue.end() and SUBORD.search(sent[cue.end():h[0]]))]
    best = min(ok, key=lambda h: abs(h[0] - cue.start()), default=None)
    return best if best and abs(best[0] - cue.start()) <= CUE_REACH else None


def current_cue(sent: str, pos: int, end: int, name_pos: int, p: dict, today: date | None = None) -> bool:
    """Whether the cue at sent[pos:end], tied to the player named at name_pos, reports something live about him."""
    if DENIED.search(sent[max(0, pos - 45):pos]) or PAST.search(sent):
        return False
    if RUMOUR.search(sent[end:end + 40]) or KNOCKED.search(sent[end:]):
        return False
    if HYPO_BEFORE.search(sent[:pos]):  # "if Kuemper were available, he would instantly become the best netminder on the market"
        return False
    y = (today or date.today()).year
    for m in YEAR.finditer(sent):
        yr = int(m.group(1) or m.group(2))
        if yr < y and (m.start() == 0 or abs(m.start() - pos) < 60):
            return False
    # "Tkachuk had asked out of Ottawa": a request to leave a team he no longer plays for
    after = sent[end:end + 30]
    m = re.match(r"\s*(?:out )?(?:of|from) (?:the )?([A-Z][\w.' ]+)", after)
    if m and p.get("team"):
        ts = teams_in(m.group(1))
        if ts and p["team"] not in ts:
            return False
    return True

# The Inside Scoop (2026-10-18): who reported it and where, which teams each report names, and the player's reported
# trade list (teams on it, teams ruled out, its size), each fact with its quote, date and link so it can be checked.
INSIDER_NAMES = {"Friedman": "Elliotte Friedman", "LeBrun": "Pierre LeBrun", "Seravalli": "Frank Seravalli", "Dreger": "Darren Dreger",
                 "McKenzie": "Bob McKenzie", "Pagnotta": "David Pagnotta", "Kypreos": "Nick Kypreos", "Johnston": "Chris Johnston",
                 "Marek": "Jeff Marek", "Garrioch": "Bruce Garrioch", "Weekes": "Kevin Weekes", "Russo": "Michael Russo", "Kaplan": "Emily Kaplan",
                 "Lavoie": "Renaud Lavoie", "Shannon": "Brian Shannon", "Murphy": "Ryan Murphy", "Wyshynski": "Greg Wyshynski"}
INSIDER_RX = re.compile(r"\b(" + "|".join(INSIDER_NAMES) + r")\b")
VIA = [("X", re.compile(r"\(@\w+\)|\bon X\b|\btweet|\bposted\b|\bX post", re.I)), ("TSN", re.compile(r"\bTSN\b|Insider Trading", re.I)),
       ("Sportsnet", re.compile(r"Sportsnet|32 Thoughts|Saturday Headlines|Hockey Night|Saturday Night Hockey", re.I)), ("The Athletic", re.compile(r"The Athletic", re.I)),
       ("podcast", re.compile(r"podcast|The Sheet|Hello Hockey|Spittin", re.I)), ("radio", re.compile(r"\bradio\b|The Fan\b|\bFAN 590\b|TSN 690", re.I)),
       ("Daily Faceoff", re.compile(r"Daily Faceoff", re.I))]
NICK = {"ANA": "Ducks", "BOS": "Bruins", "BUF": "Sabres", "CGY": "Flames", "CAR": "Hurricanes|Canes", "CHI": "Blackhawks", "COL": "Avalanche|Avs",
        "CBJ": "Blue Jackets", "DAL": "Stars", "DET": "Red Wings", "EDM": "Oilers", "FLA": "Panthers", "LAK": "Kings", "MIN": "Wild", "MTL": "Canadiens|Habs",
        "NSH": "Predators|Preds", "NJD": "Devils", "NYI": "Islanders|Isles", "NYR": "Rangers", "OTT": "Senators|Sens", "PHI": "Flyers", "PIT": "Penguins|Pens",
        "SJS": "Sharks", "SEA": "Kraken", "STL": "Blues", "TBL": "Lightning|Bolts", "TOR": "Maple Leafs|Leafs", "VAN": "Canucks", "VGK": "Golden Knights",
        "WSH": "Capitals|Caps", "WPG": "Jets", "UTA": "Mammoth"}
CITY = {"ANA": "Anaheim", "BOS": "Boston", "BUF": "Buffalo", "CGY": "Calgary", "CAR": "Carolina", "CHI": "Chicago", "COL": "Colorado", "CBJ": "Columbus",
        "DAL": "Dallas", "DET": "Detroit", "EDM": "Edmonton", "FLA": "Florida", "LAK": "Los Angeles|L\\.A\\.", "MIN": "Minnesota", "MTL": "Montreal|Montréal",
        "NSH": "Nashville", "NJD": "New Jersey", "OTT": "Ottawa", "PHI": "Philadelphia|Philly", "PIT": "Pittsburgh", "SJS": "San Jose", "SEA": "Seattle",
        "STL": "St\\. Louis", "TBL": "Tampa Bay|Tampa", "TOR": "Toronto", "VAN": "Vancouver", "VGK": "Vegas", "WSH": "Washington", "WPG": "Winnipeg", "UTA": "Utah"}
TEAM_RX = {t: re.compile(r"\b(?:" + "|".join(x for x in (NICK.get(t), CITY.get(t)) if x) + r")\b") for t in C.PAGES}
CANADA = ["CGY", "EDM", "MTL", "OTT", "TOR", "VAN", "WPG"]
LIST_CUE = re.compile(r"\b(?:(?:his|the|a|[A-Z][a-z]+['’]s) (?:initial |original |current |approved |limited |short )*(?:trade |wish |approved )?list|list of (?:approved |acceptable )?teams|approved teams|no-trade|NTC|waive)\b", re.I)
HYPO = re.compile(r"\bif\b|\bunless\b|\bshould\b|\bwould (?:have|need)|\bcould\b", re.I)
CONTRAST = re.compile(r"\b(?:however|but|while|although|though|whereas)\b", re.I)
INTEREST = re.compile(r"interest(?:ed)?\b|in contact|going hard|pursu(?:e|ing)|circling|kick(?:ed|ing) (?:the )?tires|inquir(?:ed|ing|ies)|called (?:about|on)|"
                      r"pounce|serious about|\btarget(?:ing|s)?\b|in the mix|front-?runner|frontrunner|in on (?:him|Larkin|the)|talks with|discuss(?:ed|ing)? (?:a |the )?(?:trade|deal)|"
                      r"\bin talks\b|sweepstakes|suitor|"
                      # the player's side: "Maple Leafs & Canadiens: Teams That Kucherov Would Consider" (B241)
                      r"would (?:consider|accept|welcome|waive (?:for|to))|open to (?:going to|joining|a move to)", re.I)
OFF_CUE = re.compile(r"\bnot on\b|isn['’]?t on|aren['’]?t on|\bnor\b|does(?: not|n['’]?t) include|(?:hasn['’]?t|has not|haven['’]?t|have not) (?:yet )?(?:opened|expanded|added)|off (?:the|his) list|"
                     r"not (?:one of|included|among)|ruled out|excluded|no Canadian|not .{0,30}\bon (?:his|the) list|still off", re.I)
ON_CUE = re.compile(r"list (?:was|is|includes|included|features|consists of)|on (?:his|the) (?:approved |trade |wish )?list|approved (?:list|teams)? ?(?:includes|of)|"
                    r"willing to (?:waive|go) (?:for|to)|would waive (?:for|to)", re.I)
SIZE = re.compile(r"\b(?:up to |around |about |roughly )?(\d{1,2}|eight|ten|twelve|fifteen)(?:\s*(?:to|-|or)\s*(\d{1,2}))?\s+teams\b", re.I)
# A list of teams he'd block, not teams he'd accept (B307, Rakell: "has Chicago on his 8-team NO list", "on his list of
# eight teams in terms of his 'no' list, not his 'yes' list", "Ottawa is not on Rakell's eight-team no-trade list"):
# a team on it is ruled out, a team not on it is merely not ruled out, and its size isn't the size of his list.
NO_LIST = re.compile(r"\bno[-\s]trade list|['‘’\"“]no['’\"”] list|\bno list\b|\bblock(?:s|ed|ing)? (?:a )?(?:trade|deal|move)", re.I)
WORDS = {"eight": "8", "ten": "10", "twelve": "12", "fifteen": "15"}


def teams_in(text: str, own: str | None = None) -> list[str]:
    return [t for t, rx in TEAM_RX.items() if t != own and rx.search(text)]


def credit(sent: str, around: str) -> tuple[str | None, str | None]:
    """(insider's full name, platform) for a report sentence, from the sentence or the text right around it."""
    m = INSIDER_RX.search(sent) or INSIDER_RX.search(around)
    via = next((v for v, rx in VIA if rx.search(sent) or rx.search(around)), None)
    return (INSIDER_NAMES[m.group(1)] if m else None), via


def list_facts(sent: str, p: dict, it: dict) -> list[dict]:
    """Trade-list facts in one sentence about player p: on / off (teams) and size."""
    if not LIST_CUE.search(sent):
        return []
    own, out = p.get("team"), []
    base = {"date": it["date"], "url": it["url"], "site": it["site"], "quote": " ".join(sent.split())[:260]}
    off = bool(OFF_CUE.search(sent))
    if NO_LIST.search(sent):
        if not off:  # named on his no-trade list: ruled out
            out += [{**base, "kind": "off", "team": t} for t in teams_in(sent, own)]
        return out
        ts = teams_in(sent, own)
        if re.search(r"Canad(?:a|ian)", sent):
            ts = sorted(set(ts) | set(CANADA))
        out += [{**base, "kind": "off", "team": t} for t in ts]
    elif ON_CUE.search(sent) and not HYPO.search(sent):
        head = CONTRAST.split(sent, maxsplit=1)[0]  # "his list was A, B and C, however D and E have called": only A, B, C
        out += [{**base, "kind": "on", "team": t} for t in teams_in(head, own)]
    m = SIZE.search(sent)
    if m and re.search(r"list|teams? (?:he['’]?d|he would)|willing", sent, re.I):
        a = WORDS.get(m.group(1).lower(), m.group(1)); b = WORDS.get((m.group(2) or "").lower(), m.group(2))
        out.append({**base, "kind": "size", "size": f"{a}–{b}" if b else a})
    return out


def candidates() -> dict:
    """norm(name) -> player, from current NHL rosters plus last season's players (unsigned RFAs, holdouts)."""
    out = {}
    try:
        for p in json.loads((C.ROOT / "public" / "hockey" / "players.json").read_text())["players"]:
            out[C.norm(p["name"])] = {"id": p["id"], "name": p["name"], "team": p["team"], "rostered": False}
    except (OSError, KeyError, ValueError):
        pass
    for t in sorted(C.PAGES):
        r = C.nhl(f"roster/{t}/current") or {}
        for grp in ("forwards", "defensemen", "goalies"):
            for p in r.get(grp, []):
                n = f"{p['firstName']['default']} {p['lastName']['default']}"
                out[C.norm(n)] = {"id": p["id"], "name": n, "team": t, "rostered": True}
    return out


def mentions(text: str, by_name: dict, known_last: dict) -> list[tuple[int, dict]]:
    """(position, player) for every full name in the text, and last names of players already named in this item."""
    hits = []
    for m in C.NAME.finditer(text):
        # "Re Connor Hellebuyck", "Wild GM Bill Guerin": drop leading capitalised words until a known name is left (B232)
        # Title case runs on past the name too ("Maple Leafs Inform William Nylander He Won't Be Traded", B354):
        # drop trailing capitalised words as well, keeping the earliest, longest known name
        words = re.sub(r"[’']s$", "", m.group(0)).split()
        found = None
        for i in range(max(1, len(words) - 1)):
            for j in range(len(words), i + 1, -1):
                p = by_name.get(C.norm(re.sub(r"[’']s$", "", " ".join(words[i:j]))))
                if p:
                    found = (i, p); break
            if found:
                break
        if found:
            i, p = found
            at = m.start() + len(" ".join(words[:i])) + (1 if i else 0)
            hits.append((at, p)); known_last[p["name"].split()[-1]] = p
    for last, p in known_last.items():
        for m in re.finditer(r"\b" + re.escape(last) + r"\b", text):
            if not any(q is p and h <= m.start() < h + len(p["name"]) + 1 for h, q in hits):
                hits.append((m.start(), p))
    return hits


def snippet(sent: str, pos: int, width: int = 240) -> str:
    """The part of a long sentence around the cue."""
    a = max(0, pos - width // 2)
    b = min(len(sent), a + width)
    out = " ".join(sent[a:b].split())
    return ("…" if a else "") + out + ("…" if b < len(sent) else "")


def scan(items: list[dict], by_name: dict) -> list[dict]:
    """One signal per (player, item, kind): kind is request / talks / staying / traded."""
    out = []
    for it in items:
        known: dict = {}
        sents = [it["title"]] + re.split(r"(?<=[.!?])\s+(?=[A-Z\"“])|\s+[—–]\s+|\s*https?://\S+\s*|\s#\w+", it["text"])
        spec = bool(SPECULATIVE.search(it["title"]))
        seen: dict = {}
        # sentences; aggregator posts string quoted tweets together, so links, hashtags and " — " end a sentence too
        focus = [p for p in by_name.values() if p["name"] in it["title"]]  # the player an item is about, for "his list" sentences
        for si, sent in enumerate(sents):
            if not sent or len(sent) < 12:
                continue
            ms = mentions(sent, by_name, known)
            around = " ".join(sents[max(0, si - 1): si + 2])
            # trade-list facts: the player named in the sentence, else the one the item is about
            about = list({h[1]["id"]: h[1] for h in ms}.values()) if ms else focus[:1] if re.search(r"\b(?:his|he)\b", sent, re.I) else []
            for p in about:
                for f in list_facts(sent, p, it):
                    out.append({"player": p, "kind": "list", "fact": f})
            # teams reported interested in him (linked teams), from sentences about him that name a team and an interest cue
            if len(about) == 1 and INTEREST.search(sent) and not SPECULATIVE.search(it["title"]):
                for t in teams_in(sent, about[0].get("team")):
                    out.append({"player": about[0], "kind": "link", "team": t, "date": it["date"], "url": it["url"]})
            if not ms:
                continue
            for kind, rx in (("request", REQUEST), ("talks", TALKS), ("staying", STAYING), ("traded", TRADED)):
                if kind == "talks" and spec:
                    continue
                for cue in rx.finditer(sent):
                    pos = cue.start()
                    best = owner(sent, cue, ms)
                    if not best or (kind in ("request", "talks") and not current_cue(sent, pos, cue.end(), best[0], best[1])):
                        continue
                    # background on how he got to his current team ("Burakovsky is in his first season with Ottawa after
                    # being acquired from Chicago", "Ottawa acquired Burakovsky at the 2026 NHL Draft") isn't news that he's
                    # been moved: it ended his entry every time a profile repeated it (B292). A real trade away from his
                    # team also shows up as a team change on the rosters.
                    if kind == "traded" and (PAST.search(sent) or (best[1].get("team") and best[1]["team"] in teams_in(sent))):
                        continue
                    who, via = credit(sent, around)
                    if (best[1]["id"], kind) in seen:
                        # one signal per item; an insider named further down still counts ("Trade Talks Heating Up Around
                        # Blues' Jordan Binnington" ... "according to The Athletic's Chris Johnston", B206)
                        x = seen[(best[1]["id"], kind)]
                        if not x["insider"] and INSIDERS.search(sent):
                            x.update(insider=True, by=x["by"] or who, via=x["via"] or via)
                        continue
                    out.append({"player": best[1], "kind": kind, "site": it["site"], "url": it["url"], "date": it["date"], "title": it["title"],
                                "quote": snippet(sent, pos), "insider": bool(INSIDERS.search(sent)), "by": who, "via": via,
                                "teams": teams_in(sent, best[1].get("team"))})
                    seen[(best[1]["id"], kind)] = out[-1]
    return out


def still_reads(x: dict, p: dict, by_name: dict) -> bool:
    """A stored request/talks report whose quote, read with tonight's rules, still ties that cue to this player."""
    rx = {"request": REQUEST, "talks": TALKS}.get(x.get("kind"))
    q = (x.get("quote") or "").strip("…")
    if not rx or not q:
        return True
    ms = mentions(q, by_name, {p["name"].split()[-1]: p})
    if not ms:
        return True  # the snippet clipped his name off: nothing to re-read
    for cue in rx.finditer(q):
        best = owner(q, cue, ms)
        if best and best[1]["id"] == p["id"] and current_cue(q, cue.start(), cue.end(), best[0], p):
            return True
    return False


def reread_facts(stored: list[dict], p: dict) -> list[dict]:
    """Trade-list facts stored on earlier nights, read again from their quotes with tonight's rules (B307: a team on his
    no-trade list was stored as on his list). A fact whose quote no longer yields anything is dropped."""
    out, seen = [], set()
    for f in stored:
        q = f.get("quote") or ""
        if not q:
            out.append(f); continue
        for g in list_facts(q, p, f):
            k = (g["url"], g["kind"], g.get("team"), g.get("size"))
            if k not in seen:
                seen.add(k); out.append(g)
    return out


def build(prev_block: list[dict], signals: list[dict], by_name: dict, today: date, current: dict | None = None) -> list[dict]:
    """current: player id -> team from the contracts list, for players on no NHL roster (suspended, holdouts, B176)."""
    # entries without "auto" were prefilled by hand when the list started; news about the same player replaces them.
    # (Your own edits on the site live in your account and always win over this list.)
    manual = [b for b in prev_block if not b.get("auto")]
    old = {b["id"]: b for b in prev_block if b.get("auto") and b.get("id")}
    by_id: dict[int, dict] = {}
    facts: dict[int, list] = {}
    links: dict[int, dict] = {}
    for s in signals:
        if s["kind"] == "list":
            facts.setdefault(s["player"]["id"], []).append(s["fact"]); continue
        if s["kind"] == "link":
            links.setdefault(s["player"]["id"], {}).setdefault(s["team"], set()).add((s["url"], s["date"])); continue
        by_id.setdefault(s["player"]["id"], []).append(s)
    team_of = {p["id"]: p for p in by_name.values()}
    out = []
    for pid in set(by_id) | set(old):
        sig, was = by_id.get(pid, []), old.get(pid)
        p0 = team_of.get(pid) or (was and {"id": pid, "name": was["name"], "team": was["team"]})
        # reports stored on earlier nights are read again with tonight's rules, so a misread one leaves (B232)
        srcs = {(x["url"], x["kind"]): x for x in (was or {}).get("sources", []) if not p0 or still_reads(x, p0, by_name)}
        for x in sig:
            srcs[(x["url"], x["kind"])] = {k: x.get(k) for k in ("kind", "site", "url", "date", "title", "quote", "insider", "by", "via", "teams")}
        allsrc = sorted(srcs.values(), key=lambda x: x["date"], reverse=True)
        pos = [x for x in allsrc if x["kind"] in ("request", "talks")]
        if not pos:
            continue
        last_pos = pos[0]["date"]
        ended = max((x["date"] for x in allsrc if x["kind"] in ("staying", "traded")), default="")
        if ended >= last_pos:
            continue  # a report as new as the last one says he's staying, or he's been moved ("holdout ends" names the holdout too)
        # the status comes from what's been reported since the last "staying" report: a request he rescinded, or that
        # ended with a new deal, no longer makes him "requested trade" (Nikishin, Wright, B222)
        pos = [x for x in pos if x["date"] > ended]
        request = any(x["kind"] == "request" for x in pos)
        talks = [x for x in pos if x["kind"] == "talks"]
        if not request and not (len({x["url"] for x in talks}) >= 2 or any(x["insider"] for x in talks)):
            continue  # one passing mention of trade talk isn't enough
        if date.fromisoformat(last_pos) < today - timedelta(days=120 if request else 60):
            continue
        p = team_of.get(pid) or (sig[0]["player"] if sig else {"id": pid, "name": was["name"], "team": was["team"], "rostered": True})
        now_team = p["team"] if p.get("rostered") else (current or {}).get(pid)
        if was and was.get("team") and now_team and now_team != was["team"]:
            continue  # traded since the first report
        first = min(x["date"] for x in pos)
        lead = next(x for x in pos if x["kind"] == ("request" if request else "talks"))
        # trade list: this run's facts merged with what earlier runs found (one per team; the newest report wins)
        tl = {}
        for f in reread_facts(((was or {}).get("tradeList") or {}).get("facts", []), p) + facts.get(pid, []):
            k = f["team"] if f["kind"] in ("on", "off") else "size"
            if k not in tl or f["date"] >= tl[k]["date"]:
                tl[k] = f
        linked = {e["team"]: {**e, "urls": set(e.get("urls") or [])} for e in (was or {}).get("linked") or []}
        hits = {t: set(v) for t, v in links.get(pid, {}).items()}
        for x in pos:
            for t in x.get("teams") or []:
                hits.setdefault(t, set()).add((x["url"], x["date"]))
        for t, v in hits.items():
            if t == p["team"]:
                continue
            e = linked.setdefault(t, {"team": t, "urls": set(), "last": ""})
            for u, d in v:
                e["urls"].add(u); e["last"] = max(e["last"], d)
        for e in linked.values():
            e["n"] = len(e["urls"]); e["urls"] = sorted(e["urls"])[:6]
        out.append({"id": pid, "name": p["name"], "team": p["team"], "auto": True, "status": "requested trade" if request else "in trade talks",
                    "since": first[:7], "firstSeen": first, "lastSeen": last_pos, "reports": len({x["url"] for x in pos}),
                    "note": lead["quote"], "src": lead["url"], "sources": pos[:40],  # the reports the status and count are taken from (since the last "staying" report), so the card's count and the page's list agree
                    "tradeList": {"facts": sorted(tl.values(), key=lambda f: f["date"], reverse=True)} if tl else None,
                    "linked": sorted(linked.values(), key=lambda e: (-e["n"], e["last"]), reverse=False),
                    "unsigned": not p.get("rostered", True)})
    auto_ids = {b["id"] for b in out}
    # a hand-added entry for the same player stays (yours wins); the news entry is dropped
    auto_names = {C.norm(b["name"]) for b in out}
    keep_manual = [m for m in manual if m.get("id") not in auto_ids and C.norm(m.get("name", "")) not in auto_names]
    return keep_manual + sorted(out, key=lambda b: b["lastSeen"], reverse=True) if auto_ids or keep_manual else []


def main() -> None:
    cands = C.OUT if C.OUT.exists() else None
    if not cands:
        print("no contracts file to add the trade block to; run contracts.py first"); return
    c = json.loads(C.OUT.read_text())
    by_name = candidates()
    items = []
    for site, url in FEEDS:
        for it in C.phr_items(url, 0.4):  # plain RSS 2.0, same shape on all three sites
            items.append({**it, "site": site})
    seen, uniq = set(), []
    for it in items:
        if it["url"] not in seen:
            seen.add(it["url"]); uniq.append(it)
    signals = scan(uniq, by_name)
    current = {x["id"]: x["team"] for x in c.get("players", []) if x.get("id") and x.get("team")}
    c["block"] = build(c.get("block", []), signals, by_name, date.today(), current)
    c["blockAt"] = datetime.now(timezone.utc).isoformat()
    C.write(c)
    auto = [b for b in c["block"] if b.get("auto")]
    print(f"{len(uniq)} news items, {len(signals)} signals; trade block: {len(auto)} from news + {len(c['block']) - len(auto)} added by hand")
    for b in auto:
        print(f"  {b['team']} {b['name']}: {b['status']} ({b['reports']} reports, last {b['lastSeen']})")


def run_logged() -> None:
    started = datetime.now(timezone.utc)
    ok, err, notes, health = True, None, {}, []
    try:
        main()
        c = json.loads(C.OUT.read_text()) if C.OUT.exists() else {}
        auto = [b for b in c.get("block", []) if b.get("auto")]
        notes = {"fromNews": len(auto), "requests": sum(b["status"] == "requested trade" for b in auto)}
        for h, v in C.by_host.items():
            if v.get("gaveUp"):
                health.append({"ok": False, "what": f"{h} feeds", "detail": f"{v['gaveUp']} feed(s) couldn't be read; last night's trade block entries are kept"})
    except Exception as e:  # noqa: BLE001
        ok, err = False, repr(e)
        raise
    finally:
        done = datetime.now(timezone.utc)
        import os
        gh = os.environ.get("GITHUB_RUN_ID")
        log = {"job": "trade-block", "ok": ok, "error": err, "startedAt": started.isoformat(), "finishedAt": done.isoformat(),
               "seconds": round((done - started).total_seconds(), 1), "sources": C.by_host, "notes": notes, "health": health,
               "outputs": ["public/hockey/contracts.json (block)"],
               "github": {"run": gh, "url": f"{os.environ.get('GITHUB_SERVER_URL')}/{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/{gh}"} if gh else {"local": True}}
        (C.ROOT / "public" / "admin").mkdir(parents=True, exist_ok=True)
        (C.ROOT / "public" / "admin" / "run-trade-block.json").write_text(json.dumps(log))


if __name__ == "__main__":
    run_logged()
