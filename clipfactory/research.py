"""Research: the tool learns how the best clippers work, from YouTube and the web, in the background.

Every few days (and with `!research`) it:
1. searches YouTube for clipping tutorials and editing-for-retention / algorithm advice (2-40 min) and reads
   each one from its English subtitles with the free AI (no Gemini quota);
2. searches YouTube for the most-viewed Shorts of the niche it clips (GTA 6 first, plus streamer / podcast
   clips) and lets Gemini watch each one (<= 90 s), with its title, views and top comments;
3. searches the web (Bing) for articles and guides on hooks, retention, captions, titles and the Shorts /
   Reels / TikTok algorithms and has the free AI read each one;
4. every source is studied once, ever (data/learning/research/<id>.json), so each run adds new ones;
5. Gemini, thinking hard, then analyses EVERYTHING studied so far (all runs) into the playbook: up to 25 rules
   with how many sources back each, hook formulas, title formulas, never-do's and niche notes;
6. saves data/learning/research.md (to read) + research.json, and adds the rules, hooks and titles to every
   AI prompt that picks moments, plans edits and writes titles (next to the daily study's own lessons).
A long run happens in a background thread, so the pipeline keeps working meanwhile.
"""
import datetime as dt
import hashlib
import json
import re
import threading
import time

from . import config, db, llm, notify
from .util import iso, utcnow

AREAS = ("hook", "on_screen_text", "captions", "pacing", "length", "crop", "audio", "titles", "posting", "moments",
         "algorithm")

WATCH_TUTORIAL = """You are studying a YouTube video about making short-form clips (TikTok / Reels / Shorts) for
clipping campaigns and creators. Read it and write down the concrete, checkable advice it gives about how to
make clips that get views. Only what the video actually says or shows; skip generic motivation and sponsor parts.
Keep numbers (seconds, words, sizes, percentages) exactly as given.

Return JSON only:
{{"rules": [{{"area": one of {areas}, "rule": "one short, concrete instruction an editor can follow",
              "why": "the reason given, short"}}],
  "hooks": ["hook lines or hook formulas it gives as examples, short"],
  "titles": ["title formulas or example titles it recommends, short"],
  "dont": ["things it says to avoid, short"],
  "summary": "one sentence"}}
At most 12 rules."""

WATCH_EXAMPLE = """This is one of the most-viewed Shorts about {topic} ({views:,} views, titled {title!r}).
Watch it closely and explain exactly what it does that keeps people watching: the first 2 seconds, the text on
screen (words, position, size, colour), captions, cuts and pacing, zooms, sound, length, the ending / loop.
Be concrete (seconds, words, positions), not generic.{comments}

Return JSON only:
{{"rules": [{{"area": one of {areas}, "rule": "what it does, written as an instruction to copy it",
              "why": "why that works"}}],
  "hooks": ["its hook (the first words / text), as a reusable formula"],
  "titles": ["its title as a reusable formula"],
  "dont": [],
  "summary": "one sentence: the format of this Short"}}
At most 8 rules."""

READ_ARTICLE = """You are studying a web article about short-form video (TikTok / Reels / Shorts): hooks,
retention, editing, captions, titles, posting or the platforms' algorithms. Write down its concrete, checkable
advice for making clips that get views. Only what the article actually says; keep its numbers and data; skip ads,
generic motivation and anything about long videos only. If it has nothing useful, return empty lists.

Return JSON only:
{{"rules": [{{"area": one of {areas}, "rule": "one short, concrete instruction an editor can follow",
              "why": "the reason or data given, short"}}],
  "hooks": ["hook formulas it gives, short"],
  "titles": ["title formulas it gives, short"],
  "dont": ["things it says to avoid, short"],
  "summary": "one sentence"}}
At most 12 rules.

The article ({title!r}, {url}):
{text}"""

MERGE = """You keep the editing playbook of an automated clipping tool: it cuts short vertical clips (9:16,
Shorts / Reels / TikTok) from streams, podcasts and game footage for a US audience and is paid per 1,000 views.
Below is everything it has studied: {n_tut} YouTube tutorials, {n_ex} of the niche's most-viewed Shorts and
{n_web} web articles, each with the rules found in it. Think it through carefully:
- which advice many sources agree on (count them), which is backed by data or by the viral Shorts themselves,
- which is outdated, contradicted, vague ("be creative") or not something an automated editor can do
  (it cannot film, do voice-overs or hand-animate; it can cut, crop, caption, add text, zoom, sound effects,
  pick moments and write titles),
- what is specific to the niches studied ({topics}).
Then write the playbook. Plain short English, concrete, keep numbers (seconds, words, sizes).

Return JSON only:
{{"summary": "3 sentences for the owner: what the best clippers do that the tool should copy",
  "rules": [{{"area": one of {areas}, "rule": "one concrete instruction", "backed_by": number of sources}}],
  "hooks": ["hook formulas with a short example, best first"],
  "titles": ["title formulas with a short example, best first"],
  "dont": ["things that kill views, short"],
  "niche": [{{"topic": "one of the niches", "tip": "what works there"}}]}}
At most 25 rules (most important first), 10 hooks, 10 titles, 10 dont, 8 niche tips.

Studied so far:
{found}
"""

TUTORIAL_QUERIES = [
    "how to make viral clips clipping tutorial", "clipping campaigns how to get views whop",
    "whop clipping tutorial earnings", "content rewards clipping tutorial", "how to clip streamers for tiktok",
    "how to clip podcasts into viral shorts", "short form video editing retention hook tips",
    "youtube shorts algorithm explained", "how to get more views on youtube shorts",
    "instagram reels algorithm how to get views", "tiktok algorithm how to go viral", "viral hooks short form video",
    "how to write titles for youtube shorts", "tiktok captions style editing tutorial", "capcut viral edit tutorial",
    "how to edit gaming clips for tiktok", "gta 6 clipping how to make money", "how top clippers edit streamer clips",
    "retention editing techniques short form", "why your shorts get no views", "youtube shorts analytics retention",
    "best time to post shorts tiktok reels", "faceless clipping channel how to grow", "opus clip vs manual clipping",
]
WEB_QUERIES = [
    "short form video hook formulas examples", "youtube shorts retention tips", "tiktok captions best practices",
    "clipping campaigns guide how clippers make money", "instagram reels algorithm ranking signals",
    "youtube shorts algorithm how it works", "how to clip streamers tiktok guide", "viral title formulas short videos",
    "tiktok watch time completion rate tips", "short form video editing pacing jump cuts",
    "best length for youtube shorts data", "gta 6 content trends tiktok shorts",
]
EXAMPLE_QUERIES = ["{t} shorts", "{t} edit #shorts", "{t} funny moments #shorts", "{t} reaction #shorts"]
EXTRA_NICHES = ["streamer clips", "podcast clips"]   # the formats clipping campaigns pay for most
SKIP_SITES = re.compile(r"(youtube\.com|youtu\.be|\.youtube|tiktok\.com|instagram\.com|facebook\.com|meta\.com|"
                        r"reddit\.com|x\.com|twitter\.com|pinterest\.|linkedin\.com|quora\.com|amazon\.|bing\.com|"
                        r"microsoft\.com|duckduckgo\.com|google\.|apple\.com|wikipedia\.org|britannica\.com|"
                        r"merriam-webster|dictionary|steampowered|rockstargames\.com|clevelandclinic)", re.I)
# never open adult / junk sites, whatever a search engine returns
JUNK = re.compile(r"(porn|xxx|sex|xvideo|xhamster|nude|onlyfans|escort|casino|betting|hentai)", re.I)
# a useful article is about short-form video: its title or address says so
ON_TOPIC = re.compile(r"(short|reel|tiktok|clip|hook|retention|viral|caption|edit|algorithm|title|creator|"
                      r"engagement|watch.?time|views)", re.I)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")


class RateLimited(Exception):
    pass


def _cfg():
    return config.section("research")


def folder():
    d = config.data_dir() / "learning" / "research"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _busy(e):
    s = str(e)
    return any(w in s for w in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "no LLM provider", "Too Many"))


def search(query, n=8):
    """YouTube search results [{id, title, views, duration, channel}], most-viewed first (no login, no API key)."""
    from yt_dlp import YoutubeDL
    with YoutubeDL({"quiet": True, "noprogress": True, "extract_flat": True, "skip_download": True}) as y:
        info = y.extract_info(f"ytsearch{n}:{query}", download=False)
    out = []
    for e in (info or {}).get("entries") or []:
        if not e or not e.get("id"):
            continue
        out.append({"id": e["id"], "title": e.get("title") or "", "views": e.get("view_count") or 0,
                    "duration": e.get("duration") or 0, "channel": e.get("channel") or e.get("uploader") or ""})
    return sorted(out, key=lambda v: -v["views"])


def _ok_result(url, title):
    from urllib.parse import urlparse
    host = urlparse(url).netloc
    return (url.startswith("http") and not SKIP_SITES.search(host) and not JUNK.search(url + " " + title)
            and bool(ON_TOPIC.search(url + " " + title)))


def web_search(query, n=6):
    """Web results [{url, title}]: DuckDuckGo opened in a private headless browser (no login, no cookies);
    Bing's plain page when that fails. Social, dictionary, adult and off-topic sites are dropped."""
    from urllib.parse import quote_plus, unquote
    try:
        from . import whop_page
        page = whop_page.render(f"https://html.duckduckgo.com/html/?q={quote_plus(query)}&kl=us-en", all_links=True)
        _, _, tail = page.partition("\n\nLinks on the page:\n")
        urls = [unquote(u.split("uddg=")[1].split("&")[0]) for u in tail.splitlines() if "uddg=" in u]
        out = [{"url": u, "title": u.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")[:100]}
               for u in dict.fromkeys(urls)]
        out = [x for x in out if _ok_result(x["url"], x["title"])]
        if out:
            return out[:n]
    except Exception:
        pass
    return _bing(query, n)


def _bing(query, n=6):
    """Web results [{url, title}] from Bing's public results page (no login, no API key)."""
    import base64
    import html
    from urllib.parse import parse_qs, urlparse
    import requests
    r = requests.get("https://www.bing.com/search", params={"q": query, "setlang": "en", "cc": "us", "adlt": "strict"},
                     headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}, timeout=25)
    out = []
    for blk in r.text.split('<li class="b_algo"')[1:]:
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
        if not m:
            continue
        url = html.unescape(m.group(1))
        if "bing.com/ck/" in url:   # Bing's click link: the real address is base64 in u=a1...
            u = (parse_qs(urlparse(url).query).get("u") or [""])[0]
            try:
                url = base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode() if u.startswith("a1") else ""
            except (ValueError, UnicodeDecodeError):
                url = ""
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        if _ok_result(url, title):
            out.append({"url": url, "title": title})
    return out[:n]


def _items(d, key, n):
    out = []
    for x in (d.get(key) or [])[:n]:
        if isinstance(x, dict) and str(x.get("rule") or "").strip():
            area = str(x.get("area") or "").strip().lower().replace(" ", "_")
            out.append({"area": area if area in AREAS else "other", "rule": str(x["rule"]).strip()[:240],
                        "why": str(x.get("why") or "").strip()[:200],
                        "backed_by": int(x["backed_by"]) if str(x.get("backed_by", "")).isdigit() else 1})
    return out


def _strs(d, key, n, size=180):
    return [str(x).strip()[:size] for x in (d.get(key) or [])[:n] if str(x).strip() and not isinstance(x, dict)]


def _validate_watch(d):
    if not isinstance(d, dict) or not isinstance(d.get("rules"), list):
        raise llm.Invalid("no rules")
    return {"rules": _items(d, "rules", 12), "hooks": _strs(d, "hooks", 6), "titles": _strs(d, "titles", 6),
            "dont": _strs(d, "dont", 8, 160), "summary": str(d.get("summary") or "")[:300]}


def _validate_merge(d):
    if not isinstance(d, dict) or not isinstance(d.get("rules"), list) or not d["rules"]:
        raise llm.Invalid("no rules")
    niche = [{"topic": str(x.get("topic") or "")[:40], "tip": str(x.get("tip") or "").strip()[:220]}
             for x in (d.get("niche") or [])[:8] if isinstance(x, dict) and str(x.get("tip") or "").strip()]
    out = {"rules": _items(d, "rules", 25), "hooks": _strs(d, "hooks", 10, 200), "titles": _strs(d, "titles", 10, 200),
           "dont": _strs(d, "dont", 10, 200), "niche": niche, "summary": str(d.get("summary") or "").strip()[:700]}
    llm.require_english(" ".join(r["rule"] for r in out["rules"]))
    return out


class _Log:
    """Catches yt-dlp's warnings, so "Too Many Requests" on subtitles stops this run's subtitle downloads."""
    def __init__(self):
        self.lines = []

    def debug(self, m):
        pass

    def info(self, m):
        pass

    def warning(self, m):
        self.lines.append(str(m))

    def error(self, m):
        self.lines.append(str(m))


def transcript(video_id, max_chars=30000):
    """What is said in a YouTube video (its English subtitles, auto ones too), or "" (no login, no API key).
    Raises RateLimited when YouTube says "too many requests"."""
    import tempfile
    from pathlib import Path
    from yt_dlp import YoutubeDL
    # yt-dlp fetches the subtitle file itself (YouTube refuses the plain subtitle link without its extra tokens)
    with tempfile.TemporaryDirectory() as d:
        log = _Log()
        opts = {"quiet": True, "noprogress": True, "skip_download": True, "writesubtitles": True,
                "ignoreerrors": True, "logger": log,
                "writeautomaticsub": True, "subtitleslangs": ["en", "en-orig"],
                "subtitlesformat": "vtt/srv3/json3/best", "outtmpl": str(Path(d) / "%(id)s.%(ext)s")}
        with YoutubeDL(opts) as y:
            y.download([f"https://www.youtube.com/watch?v={video_id}"])
        files = sorted(Path(d).glob(f"{video_id}*"), key=lambda p: (".en." not in p.name, p.name))
        for f in files:
            raw = f.read_text(encoding="utf-8", errors="replace")
            if f.suffix == ".json3":
                ev = json.loads(raw).get("events") or []
                text = " ".join("".join(s.get("utf8", "") for s in e.get("segs") or []) for e in ev)
            else:   # vtt / srv3: drop timings, tags and the repeated rolling lines of auto captions
                lines, last = [], ""
                for ln in raw.splitlines():
                    ln = re.sub(r"<[^>]+>", "", ln).strip()
                    if not ln or "-->" in ln or ln.startswith(("WEBVTT", "Kind:", "Language:")) or ln == last:
                        continue
                    lines.append(ln)
                    last = ln
                text = " ".join(lines)
            text = re.sub(r"\s+", " ", text).strip()
            if len(text) > 200:
                return text[:max_chars]
        if any("429" in x or "Too Many Requests" in x for x in log.lines):
            raise RateLimited("YouTube: too many requests for subtitles")
    return ""


def top_comments(video_id, n=25):
    """The most-liked comments of a video (what viewers react to), or []."""
    from yt_dlp import YoutubeDL
    try:
        with YoutubeDL({"quiet": True, "noprogress": True, "skip_download": True, "getcomments": True,
                        "ignoreerrors": True, "logger": _Log(),
                        "extractor_args": {"youtube": {"max_comments": [str(n), "0", "0"],
                                                       "comment_sort": ["top"]}}}) as y:
            info = y.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False) or {}
    except Exception:
        return []
    cs = sorted(info.get("comments") or [], key=lambda c: -(c.get("like_count") or 0))
    return [re.sub(r"\s+", " ", c.get("text") or "")[:160] for c in cs[:n] if c.get("text")]


def listen(video_id, max_s=1200):
    """When YouTube won't give subtitles: download the audio (first 20 min) and let Whisper (the GPU) write it down."""
    import tempfile
    from pathlib import Path
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import download_range_func
    from . import transcribe
    with tempfile.TemporaryDirectory() as d:
        opts = {"quiet": True, "noprogress": True, "format": "bestaudio[ext=m4a]/bestaudio/best",
                "outtmpl": str(Path(d) / "a.%(ext)s"), "logger": _Log(),
                "download_ranges": download_range_func(None, [(0, max_s)])}
        with YoutubeDL(opts) as y:
            y.download([f"https://www.youtube.com/watch?v={video_id}"])
        files = list(Path(d).glob("a.*"))
        if not files:
            return ""
        segs = transcribe.segments(files[0], translate=True)
    return re.sub(r"\s+", " ", " ".join(x["text"] for x in segs)).strip()[:30000]


TRANSCRIPT = """\n\nYou can't see the video here: this is everything said in it (its subtitles), titled {title!r}:
{text}"""


def _key(url):
    return "web_" + hashlib.sha1(url.encode()).hexdigest()[:16]


def _cached(sid):
    f = folder() / f"{sid}.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return None


def _save(sid, found):
    (folder() / f"{sid}.json").write_text(json.dumps(found, indent=1, ensure_ascii=False), encoding="utf-8")
    return found


def watch(video, kind, topic=""):
    """One video, once; its findings are kept in data/learning/research/<id>.json.
    A tutorial is read from its subtitles by the free AI (cheap, no Gemini quota); a Short is watched by Gemini."""
    old = _cached(video["id"])
    if old:
        return old
    if kind == "tutorial":
        try:
            text = transcript(video["id"])
        except RateLimited:
            text = ""
        if not text and _cfg().get("whisper_fallback", True):   # no subtitles / YouTube refused: listen to it
            text = listen(video["id"])
        if len(text) < 200:
            raise RuntimeError("nothing said in it could be read")
        found, _ = llm.complete_json("research", WATCH_TUTORIAL.format(areas=list(AREAS))
                                     + TRANSCRIPT.format(title=video.get("title", ""), text=text), _validate_watch)
    else:
        cs = top_comments(video["id"]) if _cfg().get("read_comments", True) else []
        comments = ("\nIts most-liked comments (what viewers react to):\n" + "\n".join(f"- {c}" for c in cs)
                    if cs else "")
        end = min(float(video.get("duration") or 60), 90)
        prompt = WATCH_EXAMPLE.format(areas=list(AREAS), topic=topic or "this niche", views=int(video.get("views") or 0),
                                      title=video.get("title", ""), comments=comments)
        try:
            if not _gemini_free():
                raise llm.LLMError("gemini: 429 (today's research share is used; kept for the analysis)")
            found, _ = llm.complete_json("research", prompt, _validate_watch, video={
                "url": f"https://www.youtube.com/watch?v={video['id']}", "start": 0, "end": max(5, end), "fps": 1})
            db.kv_set(_gem_key(), (db.kv_get(_gem_key()) or 0) + 1)
        except llm.LLMError as e:
            if not _busy(e):
                raise
            # Gemini out of quota: the free AI reads the Short instead (its title, what is said, its comments)
            try:
                said = transcript(video["id"])
            except RateLimited:
                said = ""
            if not said and not cs:
                raise
            found, _ = llm.complete_json("research", prompt.replace(
                "Watch it closely and explain", "You can't see it: from its title, what is said and its comments, "
                "work out") + (f"\n\nWhat is said in it: {said[:4000]}" if said else ""), _validate_watch)
    return _save(video["id"], {**found, "video": {k: video.get(k) for k in ("id", "title", "views", "channel")},
                               "kind": kind, "topic": topic, "at": iso(utcnow())})


def _gem_key():
    return "research_gemini:" + utcnow().date().isoformat()


def _gemini_free():
    """Gemini's free quota is small: research watches at most `gemini_shorts_per_day` Shorts a day, so the
    pipeline's own video work and the playbook analysis always have some left."""
    return (db.kv_get(_gem_key()) or 0) < _cfg().get("gemini_shorts_per_day", 8)


def read_article(item):
    """One web article, once (data/learning/research/web_<hash>.json); the free AI reads it."""
    sid = _key(item["url"])
    old = _cached(sid)
    if old:
        return old
    from . import webpage
    page = webpage.read(item["url"])
    text = page["text"]
    if len(text.split()) < 150:
        raise RuntimeError("page too short / unreadable")
    found, _ = llm.complete_json("research", READ_ARTICLE.format(areas=list(AREAS), title=page.get("title") or "",
                                                                 url=item["url"], text=text[:20000]), _validate_watch)
    return _save(sid, {**found, "article": {"url": item["url"], "title": (page.get("title") or item["title"])[:120]},
                       "kind": "article", "at": iso(utcnow())})


def current():
    try:
        return json.loads((config.data_dir() / "learning" / "research.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"rules": [], "summary": "", "videos": 0}


def topics():
    """The niches to study: the running campaigns' topics (GTA 6 first), from config otherwise."""
    from . import campaigns
    t = [c["topic"] for c in campaigns.all_campaigns() if campaigns.lane_state(c) == "running" and c.get("topic")]
    return list(dict.fromkeys(t + list(_cfg().get("topics") or ["GTA 6"])))[:3]


def studied():
    """Everything studied so far, every run: [{kind, title, views, topic, rules, hooks, titles, dont}]."""
    out = []
    for f in sorted(folder().glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if not d.get("rules") and not d.get("hooks"):
            continue
        src = d.get("video") or d.get("article") or {}
        out.append({"kind": d.get("kind") or "tutorial", "title": src.get("title") or "",
                    "views": src.get("views") or 0, "channel": src.get("channel") or "",
                    "url": src.get("url") or (f"https://www.youtube.com/watch?v={src['id']}" if src.get("id") else ""),
                    "topic": d.get("topic") or "", "rules": d.get("rules") or [], "hooks": d.get("hooks") or [],
                    "titles": d.get("titles") or [], "dont": d.get("dont") or []})
    return out


def _corpus(sources, max_chars):
    """All studied sources as compact text for the analysis (biggest sources first, cut at max_chars)."""
    parts = []
    for s in sorted(sources, key=lambda s: (s["kind"] != "example", -(s["views"] or 0))):
        head = f"## {s['kind']}: {s['title'][:80]}" + (f" ({s['views']:,} views)" if s["views"] else "")
        body = [f"- [{r['area']}] {r['rule']}" + (f" ({r['why']})" if r.get("why") else "") for r in s["rules"]]
        body += [f"- hook: {h}" for h in s["hooks"]] + [f"- title: {t}" for t in s["titles"]]
        body += [f"- avoid: {x}" for x in s["dont"]]
        parts.append("\n".join([head] + body))
    text, out = 0, []
    for p in parts:
        if text + len(p) > max_chars:
            break
        out.append(p)
        text += len(p) + 2
    return "\n\n".join(out)


def analyse(sources):
    """Gemini (thinking) analyses everything studied into the playbook; the free AI if Gemini can't."""
    n = {k: sum(1 for s in sources if s["kind"] == k) for k in ("tutorial", "example", "article")}
    tops = ", ".join(topics() + EXTRA_NICHES)
    last = None
    for size in (_cfg().get("analyse_chars", 160000), 30000):   # Gemini reads it all; a small model gets the top
        prompt = MERGE.format(areas=list(AREAS), n_tut=n["tutorial"], n_ex=n["example"], n_web=n["article"],
                              topics=tops, found=_corpus(sources, size))
        for attempt in range(2):
            try:
                return llm.complete_json("research_merge", prompt, _validate_merge)
            except llm.LLMError as e:
                last = e
                if attempt == 0 and _busy(e):
                    time.sleep(_cfg().get("busy_wait_s", 95))
                    continue
                break
    raise last


def _plan(cfg):
    """What to study this run: sources not studied yet, most-viewed first, capped per kind."""
    done = {f.stem for f in folder().glob("*.json")}
    tut, ex, web = [], [], []
    seen = set()
    for q in cfg.get("tutorial_queries") or TUTORIAL_QUERIES:
        try:
            rs = [v for v in search(q, 15) if 120 <= (v["duration"] or 0) <= 2400]
        except Exception as e:
            db.log(None, f"Research: YouTube search failed for {q!r} ({str(e)[:100]})", "warn")
            continue
        new = [v for v in rs if v["id"] not in done and v["id"] not in seen][:cfg.get("per_query", 4)]
        seen.update(v["id"] for v in new)
        tut += [(v, "tutorial", "") for v in new]
    for t in topics() + list(cfg.get("extra_niches") or EXTRA_NICHES):
        for q in EXAMPLE_QUERIES:
            try:
                rs = [v for v in search(q.format(t=t), 15) if 0 < (v["duration"] or 0) <= 90]
            except Exception:
                continue
            new = [v for v in rs if v["id"] not in done and v["id"] not in seen][:cfg.get("per_query", 4)]
            seen.update(v["id"] for v in new)
            ex += [(v, "example", t) for v in new]
    for q in cfg.get("web_queries") or WEB_QUERIES:
        try:
            rs = web_search(q, 8)
        except Exception as e:
            db.log(None, f"Research: web search failed for {q!r} ({str(e)[:100]})", "warn")
            continue
        new = [w for w in rs if _key(w["url"]) not in done and w["url"] not in seen][:cfg.get("per_web_query", 3)]
        seen.update(w["url"] for w in new)
        web += new
    tut.sort(key=lambda x: -x[0]["views"])
    ex.sort(key=lambda x: -x[0]["views"])
    return (tut[:cfg.get("max_tutorials", 35)], ex[:cfg.get("max_shorts", 20)], web[:cfg.get("max_articles", 30)])


def _study_all(items, fn, label, cfg, stop_after_busy=3):
    """Studies each item (one retry when the AI is busy); stops a kind once it keeps being refused."""
    ok, refused = 0, 0
    for it in items:
        for attempt in range(2):
            try:
                fn(it)
                ok += 1
                refused = 0
                break
            except RateLimited as e:
                db.log(None, f"Research: {e}; the rest of the {label} wait for the next run", "warn")
                return ok, True
            except Exception as e:
                if attempt == 0 and _busy(e):
                    time.sleep(cfg.get("busy_wait_s", 95))   # the router rests a busy provider for 90 s
                    continue
                name = (it[0]["title"] if isinstance(it, tuple) else it.get("title") or it.get("url", ""))[:60]
                db.log(None, f"Research: couldn't study {name!r} ({str(e)[:120]})", "warn")
                refused = refused + 1 if _busy(e) else 0
                break
        if refused >= stop_after_busy:   # out of quota for today: don't hammer it
            db.log(None, f"Research: the AI keeps refusing; the rest of the {label} wait for the next run", "warn")
            return ok, True
        time.sleep(cfg.get("pause_s", 8))   # spread the calls: the free quotas count per minute
    return ok, False


def run(send=True):
    cfg = _cfg()
    tut, ex, web = _plan(cfg)
    n_tut, cut1 = _study_all(tut, lambda x: watch(*x), "tutorials", cfg)
    n_ex, cut2 = _study_all(ex, lambda x: watch(*x), "Shorts", cfg)
    n_web, cut3 = _study_all(web, read_article, "articles", cfg)
    new = n_tut + n_ex + n_web
    # cut short (quota / rate limit) or mostly failed: go on in a few hours instead of waiting days
    planned = len(tut) + len(ex) + len(web)
    again = planned > 0 and ((cut1 or cut2 or cut3) or new < max(1, planned // 2))
    every = cfg.get("every_days", 3)
    db.kv_set("research_last_run", iso(utcnow() - dt.timedelta(days=every) + dt.timedelta(hours=3) if again
                                       else utcnow()))
    sources = studied()
    if not sources:
        return "🔎 Research: nothing could be studied this time (the AI or YouTube was busy); trying again in 3 hours."
    if not new and current().get("rules") and str(current().get("analysed_by", "")).startswith("gemini"):
        return "🔎 Research: nothing new to study right now (YouTube / AI limits); the rulebook stays as it is."
    merged, by = analyse(sources)
    if not by.startswith("gemini") and any(p["type"] == "gemini" for p in llm.providers()):
        again = True   # Gemini was out of quota: it does the analysis again in a few hours
        db.kv_set("research_last_run", iso(utcnow() - dt.timedelta(days=every) + dt.timedelta(hours=3)))
    counts = {k: sum(1 for s in sources if s["kind"] == k) for k in ("tutorial", "example", "article")}
    data = {**merged, "videos": counts["tutorial"] + counts["example"], "articles": counts["article"],
            "sources": len(sources), "analysed_by": by, "updated": iso(utcnow())}
    d = config.data_dir() / "learning"
    (d / "research.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    (d / "research.md").write_text(playbook_md(data, sources), encoding="utf-8")
    msg = (f"🔎 **Research** · {len(sources)} sources studied so far ({counts['tutorial']} YouTube tutorials, "
           f"{counts['example']} viral Shorts, {counts['article']} web articles; {new} new this run). "
           f"Analysed by {by.split(' ')[0]}.\n{merged['summary']}\n"
           + "\n".join(f"• {r['rule']}" for r in merged["rules"][:8])
           + "\nFull playbook: data\\learning\\research.md (the AI follows it for every new clip).")
    if again:
        msg += "\nSome sources waited (YouTube / AI limits): the next part runs in about 3 hours by itself."
    if send:
        notify.send("insights", msg[:1900])
    db.log(None, f"Research done: {new} new sources, {len(sources)} in all, {len(merged['rules'])} rules ({by})")
    return msg[:1900]


def playbook_md(data, sources):
    md = ["# Clipping playbook: how the best clippers do it",
          f"Studied {data['sources']} sources: {data['videos']} YouTube videos (tutorials + viral Shorts) and "
          f"{data['articles']} web articles. Analysed by {data.get('analysed_by', 'AI')}, updated "
          f"{data['updated'][:10]}.", "", data["summary"], ""]
    md.append("## Rules (the AI follows these for every clip)")
    for area in AREAS + ("other",):
        rs = [r for r in data["rules"] if r["area"] == area]
        if rs:
            md.append(f"### {area.replace('_', ' ').title()}")
            md += [f"- {r['rule']} (backed by {r['backed_by']} source(s))" for r in rs]
            md.append("")
    for key, title in (("hooks", "Hook formulas"), ("titles", "Title formulas"), ("dont", "Never do")):
        if data.get(key):
            md += [f"## {title}"] + [f"- {x}" for x in data[key]] + [""]
    if data.get("niche"):
        md.append("## Niche notes")
        md += [f"- **{x['topic']}**: {x['tip']}" for x in data["niche"]] + [""]
    for kind, title in (("example", "Viral Shorts watched"), ("tutorial", "Tutorials read"),
                        ("article", "Web articles read")):
        rows = sorted([s for s in sources if s["kind"] == kind], key=lambda s: -(s["views"] or 0))
        if rows:
            md.append(f"## {title} ({len(rows)})")
            md += [f"- {s['title'][:90]}" + (f" ({s['channel']}, {s['views']:,} views)" if s["views"] else "")
                   + (f" {s['url']}" if kind == "article" else "") for s in rows]
            md.append("")
    return "\n".join(md) + "\n"


_lock = threading.Lock()


def start(send=True):
    """Runs the research in a background thread (it takes a while); False if one is already running."""
    if not _lock.acquire(blocking=False):
        return False

    def go():
        try:
            run(send=send)
        except Exception as e:
            db.kv_set("research_last_run", iso(utcnow()))
            db.log(None, f"Research failed: {str(e)[:200]}", "warn")
        finally:
            _lock.release()
    threading.Thread(target=go, name="research", daemon=True).start()
    return True


def running():
    return _lock.locked()


def block():
    data = current()
    rules = data.get("rules") or []
    if not rules:
        return ""
    out = ("\n\nHow the best clippers do it (studied from YouTube and the web, follow it):\n"
           + "\n".join(f"- [{r['area'].replace('_', ' ')}] {r['rule']}" for r in rules[:25]))
    if data.get("hooks"):
        out += "\nHook formulas that work: " + " | ".join(data["hooks"][:5])
    if data.get("titles"):
        out += "\nTitle formulas that work: " + " | ".join(data["titles"][:5])
    if data.get("dont"):
        out += "\nNever: " + "; ".join(data["dont"][:6])
    return out


def due():
    last = db.kv_get("research_last_run")
    from .util import parse_iso
    return not last or utcnow() - parse_iso(last) >= dt.timedelta(days=_cfg().get("every_days", 3))
