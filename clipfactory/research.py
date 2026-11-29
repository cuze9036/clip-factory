"""Research: the tool learns how the best clippers work, from YouTube itself, in the background.

Every week (and with `!research`) it:
1. searches YouTube for clipping tutorials / editing-for-retention advice and for the most-viewed Shorts of the
   niche it clips (GTA 6 first), keeping the most-watched results;
2. lets Gemini watch each video (once; the findings are kept) and write down concrete, checkable rules: the
   hook in the first seconds, on-screen text, captions, pacing and cuts, length, crop, sound, titles, posting;
   for a viral Short: exactly what it does that works;
3. has the free AI merge everything into at most 15 rules, each with how many videos back it;
4. saves it in data/learning/research.md (to read) + research.json, and adds the rules to every AI prompt that
   picks moments, plans edits and writes titles (next to the daily study's lessons from our own views).
"""
import datetime as dt
import json

from . import config, db, llm, notify
from .util import iso, utcnow

AREAS = ("hook", "on_screen_text", "captions", "pacing", "length", "crop", "audio", "titles", "posting", "moments")

WATCH_TUTORIAL = """You are studying a YouTube video about making short-form clips (TikTok / Reels / Shorts) for
clipping campaigns and creators. Watch it and write down the concrete, checkable advice it gives about how to
make clips that get views. Only what the video actually says or shows; skip generic motivation and sponsor parts.

Return JSON only:
{{"rules": [{{"area": one of {areas}, "rule": "one short, concrete instruction an editor can follow",
              "why": "the reason given, short"}}],
  "dont": ["things it says to avoid, short"],
  "summary": "one sentence"}}
At most 12 rules."""

WATCH_EXAMPLE = """This is one of the most-viewed Shorts about {topic}. Watch it closely and explain exactly what it
does that keeps people watching. Be concrete (seconds, words, positions), not generic.

Return JSON only:
{{"rules": [{{"area": one of {areas}, "rule": "what it does, written as an instruction to copy it",
              "why": "why that works"}}],
  "dont": [],
  "summary": "one sentence: the format of this Short"}}
At most 8 rules."""

MERGE = """You keep the editing rulebook of an automated clipping tool (short vertical clips, US audience, paid per
1,000 views). Below: rules found in YouTube clipping tutorials and in viral Shorts of our niche, each with how many
videos gave it, plus the current rulebook. Merge them into at most 15 rules the tool's AI must follow when it picks
moments, plans the edit and writes titles. Prefer rules several videos agree on; drop vague ones ("be creative");
keep numbers (seconds, words). Plain short English.

Return JSON only:
{{"rules": [{{"area": one of {areas}, "rule": "...", "backed_by": number of videos}}],
  "summary": "2 sentences for the owner: what the best clippers do that we should copy"}}

Current rulebook:
{current}

Found:
{found}
"""


def _cfg():
    return config.section("research")


def folder():
    d = config.data_dir() / "learning" / "research"
    d.mkdir(parents=True, exist_ok=True)
    return d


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


def _items(d, key, n):
    out = []
    for x in (d.get(key) or [])[:n]:
        if isinstance(x, dict) and str(x.get("rule") or "").strip():
            area = str(x.get("area") or "").strip().lower().replace(" ", "_")
            out.append({"area": area if area in AREAS else "other", "rule": str(x["rule"]).strip()[:220],
                        "why": str(x.get("why") or "").strip()[:200],
                        "backed_by": int(x["backed_by"]) if str(x.get("backed_by", "")).isdigit() else 1})
    return out


def _validate_watch(d):
    if not isinstance(d, dict) or not isinstance(d.get("rules"), list):
        raise llm.Invalid("no rules")
    return {"rules": _items(d, "rules", 12), "dont": [str(x)[:160] for x in (d.get("dont") or [])[:8]],
            "summary": str(d.get("summary") or "")[:300]}


def _validate_merge(d):
    if not isinstance(d, dict) or not isinstance(d.get("rules"), list):
        raise llm.Invalid("no rules")
    out = {"rules": _items(d, "rules", 15), "summary": str(d.get("summary") or "").strip()[:500]}
    llm.require_english(" ".join(r["rule"] for r in out["rules"]))
    return out


def watch(video, kind, topic=""):
    """Gemini watches one video once; its findings are kept in data/learning/research/<id>.json."""
    f = folder() / f"{video['id']}.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            pass
    end = min(float(video.get("duration") or 600), _cfg().get("max_watch_s", 1200))
    prompt = (WATCH_TUTORIAL.format(areas=list(AREAS)) if kind == "tutorial" else
              WATCH_EXAMPLE.format(areas=list(AREAS), topic=topic or "this niche"))
    found, _ = llm.complete_json("research", prompt, _validate_watch, video={
        "url": f"https://www.youtube.com/watch?v={video['id']}", "start": 0, "end": max(5, end),
        "fps": 1 if kind == "example" else 0.2})
    found = {**found, "video": {k: video.get(k) for k in ("id", "title", "views", "channel")}, "kind": kind,
             "at": iso(utcnow())}
    f.write_text(json.dumps(found, indent=1, ensure_ascii=False), encoding="utf-8")
    return found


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


def run(send=True):
    cfg = _cfg()
    jobs = [(q, "tutorial", "") for q in cfg.get("tutorial_queries") or []]
    for t in topics():
        jobs += [(f"{t} shorts", "example", t), (f"{t} edit #shorts", "example", t)]
    picked, seen = [], set()
    for q, kind, topic in jobs:
        try:
            results = search(q, 10)
        except Exception as e:
            db.log(None, f"Research: YouTube search failed for {q!r} ({str(e)[:100]})", "warn")
            continue
        if kind == "tutorial":   # real lessons, not 30-second teasers or 3-hour streams
            results = [v for v in results if 120 <= (v["duration"] or 0) <= 2400]
        else:                    # the niche's most-watched Shorts
            results = [v for v in results if 0 < (v["duration"] or 0) <= 90]
        for v in results[:cfg.get("per_query", 3)]:
            if v["id"] not in seen:
                seen.add(v["id"])
                picked.append((v, kind, topic))
    found, watched = [], 0
    for v, kind, topic in picked[:cfg.get("max_videos", 18)]:
        try:
            r = watch(v, kind, topic)
            watched += 1
            found += [{**x, "from": kind, "video": v["title"][:60]} for x in r["rules"]]
        except Exception as e:
            db.log(None, f"Research: couldn't watch {v['title'][:60]!r} ({str(e)[:120]})", "warn")
    db.kv_set("research_last_run", iso(utcnow()))
    if not found:
        return "🔎 Research: no videos could be watched this time (Gemini busy or YouTube search failed)."
    old = current()
    merged, _ = llm.complete_json("research_merge", MERGE.format(
        areas=list(AREAS), current=json.dumps(old.get("rules") or [], ensure_ascii=False),
        found=json.dumps(found, ensure_ascii=False)[:30000]), _validate_merge)
    total = (old.get("videos") or 0) + watched
    data = {**merged, "videos": total, "updated": iso(utcnow())}
    d = config.data_dir() / "learning"
    (d / "research.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    md = [f"# How the best clippers do it ({total} YouTube videos studied, updated {data['updated'][:10]})", "",
          merged["summary"], ""]
    for area in AREAS + ("other",):
        rs = [r for r in merged["rules"] if r["area"] == area]
        if rs:
            md.append(f"## {area.replace('_', ' ').title()}")
            md += [f"- {r['rule']} (from {r['backed_by']} video(s))" for r in rs]
            md.append("")
    md.append("## Videos studied")
    md += [f"- {v['title']} ({v['channel']}, {v['views']:,} views)" for v, _, _ in picked[:cfg.get("max_videos", 18)]]
    (d / "research.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    msg = (f"🔎 **Research** · watched {watched} YouTube video(s) about clipping and {', '.join(topics())} Shorts.\n"
           f"{merged['summary']}\n" + "\n".join(f"• {r['rule']}" for r in merged["rules"][:8])
           + "\nFull rulebook: data\\learning\\research.md (the AI follows it for every new clip).")
    if send:
        notify.send("insights", msg[:1900])
    db.log(None, f"Research done: {watched} videos, {len(merged['rules'])} rules")
    return msg[:1900]


def block():
    rules = current().get("rules") or []
    if not rules:
        return ""
    return ("\n\nHow the best clippers do it (studied from YouTube, follow it):\n"
            + "\n".join(f"- [{r['area'].replace('_', ' ')}] {r['rule']}" for r in rules[:15]))


def due():
    last = db.kv_get("research_last_run")
    from .util import parse_iso
    return not last or utcnow() - parse_iso(last) >= dt.timedelta(days=_cfg().get("every_days", 7))
