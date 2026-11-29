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


def transcript(video_id, max_chars=30000):
    """What is said in a YouTube video (its English subtitles, auto ones too), or "" (no login, no API key)."""
    import re
    import tempfile
    from pathlib import Path
    from yt_dlp import YoutubeDL
    # yt-dlp fetches the subtitle file itself (YouTube refuses the plain subtitle link without its extra tokens)
    with tempfile.TemporaryDirectory() as d:
        opts = {"quiet": True, "noprogress": True, "skip_download": True, "writesubtitles": True,
                "ignoreerrors": True,   # YouTube sometimes says "too many requests": that video is tried next run
                "writeautomaticsub": True, "subtitleslangs": ["en", "en-orig"],
                "subtitlesformat": "vtt/srv3/json3/best", "outtmpl": str(Path(d) / "%(id)s.%(ext)s")}
        with YoutubeDL(opts) as y:
            y.download([f"https://www.youtube.com/watch?v={video_id}"])
        files = sorted(Path(d).glob(f"{video_id}*"), key=lambda p: (".en." not in p.name, p.name))
        for f in files:
            raw = f.read_text(encoding="utf-8", errors="replace")
            if f.suffix == ".json3":
                import json as _json
                ev = _json.loads(raw).get("events") or []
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
    return ""


TRANSCRIPT = """\n\nYou can't see the video here: this is everything said in it (its subtitles), titled {title!r}:
{text}"""


def watch(video, kind, topic=""):
    """One video, once; its findings are kept in data/learning/research/<id>.json.
    A tutorial is read from its subtitles by the free AI (cheap, no Gemini quota); a Short is watched by Gemini."""
    f = folder() / f"{video['id']}.json"
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            pass
    if kind == "tutorial":
        text = transcript(video["id"])
        if not text:
            raise RuntimeError("no English subtitles")
        found, _ = llm.complete_json("research", WATCH_TUTORIAL.format(areas=list(AREAS)).replace(
            "Watch it and write", "Read it and write") + TRANSCRIPT.format(title=video.get("title", ""), text=text),
            _validate_watch)
    else:
        end = min(float(video.get("duration") or 60), 90)
        found, _ = llm.complete_json("research", WATCH_EXAMPLE.format(areas=list(AREAS), topic=topic or "this niche"),
                                     _validate_watch, video={"url": f"https://www.youtube.com/watch?v={video['id']}",
                                                             "start": 0, "end": max(5, end), "fps": 1})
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
    import time
    found, watched, failed = [], 0, 0
    for v, kind, topic in picked[:cfg.get("max_videos", 18)]:
        for attempt in range(2):   # Gemini says "busy" often: one more try after a pause
            try:
                r = watch(v, kind, topic)
                watched += 1
                found += [{**x, "from": kind, "video": v["title"][:60]} for x in r["rules"]]
                break
            except Exception as e:
                if attempt == 0 and any(w in str(e) for w in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED",
                                                              "no LLM provider")):
                    time.sleep(cfg.get("busy_wait_s", 95))   # the router rests a busy provider for 90 s
                    continue
                failed += 1
                db.log(None, f"Research: couldn't study {v['title'][:60]!r} ({str(e)[:120]})", "warn")
                break
        time.sleep(cfg.get("pause_s", 8))   # spread the calls: the free quota counts per minute
    picked_n = len(picked[:cfg.get("max_videos", 18)])
    # most videos failed (AI busy / out of quota): try again in a few hours instead of a week
    from .util import utcnow as _now
    done = watched >= max(1, picked_n // 2)
    db.kv_set("research_last_run", iso(_now() if done else
                                       _now() - dt.timedelta(days=cfg.get("every_days", 7)) + dt.timedelta(hours=3)))
    if not found:
        return "🔎 Research: no videos could be studied this time (the AI was busy); trying again in 3 hours."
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
