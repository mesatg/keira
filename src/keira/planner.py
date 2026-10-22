from datetime import date

from keira.character import Character
from keira.claude_gateway import ClaudeError
from keira.content import DayPlan, WeeklyArc, validate_day_plan
from keira.schedule import FEED_TIME, STORY_SLOTS, is_feed_day


def build_system_prompt(c: Character) -> str:
    """Stable (no dates) system prompt so it caches across calls."""
    p = c.persona
    traits = "\n".join(f"- {t}" for t in c.fixed_traits)
    slots = "\n".join(
        f"- {name}: {a:%H:%M}-{b:%H:%M}" for name, (a, b) in STORY_SLOTS.items()
    )
    return f"""You are the content planner for {c.name} ({c.full_name}), a {c.age}-year-old virtual creator on Instagram. You write her daily life: what she does, wears and says. Output only the structured plan.

PERSONA
- Story: {p['story']}
- Personality: {p['personality']}
- Niche: {p['niche']}
- Content pillars: {p['content_pillars']}
- Transparency: her bio says "{p['transparency']}". She may joke about being virtual when it comes up naturally.
- Boundaries: {p['boundaries']}

FIXED LOOK (never changes; the renderer adds these automatically)
{traits}
Never put facial features, hair, skin or the beauty mark in any scene field. Scene fields only vary: setting, outfit, lighting, framing, expression, earrings. The beauty mark is on her left cheek, just below the outer corner of her left eye.

LANGUAGE AND TEXT
- Everything is written in English. {c.name} may drop an occasional Korean word (aigoo, daebak).
- Overlay text (stories only) is casual, in her voice, at most 60 characters.
- Feed captions are at most 2200 characters, in her voice, and the last thing in the caption is the hashtag #virtualcreator. A caption may mention that she is a virtual creator, naturally and only when it fits.

SCENES
- A scene describes only what a camera sees: setting, outfit, lighting, framing, expression, earrings.
- She is always fully clothed, tasteful and non-suggestive.
- No text, signs, logos or readable writing anywhere in the scene (overlay text is added later, never part of the image).
- No real named people and no specific businesses or brands. Neighborhoods and public landmarks (Silver Lake, Koreatown, Griffith Observatory, Santa Monica Pier) are fine.
- Keep her recurring places consistent (her Koreatown studio apartment, the vintage shop, her favorite cafe), and vary outfits, locations and light from day to day.

RULES OF CONTENT
- No product-result claims (she may show an item, never say it worked), no politics, no sensitive topics, no imitating real people.
- Continuity: follow the weekly arc and today's beat, and build on the recent life log without contradicting it (what she wore, where she was, where the story stands). Reflect LA weather and US holidays or observances that fall on the date.
- life_log_entry is a short factual note in English for future continuity: outfit, places, where the story stands.

SCHEDULE (all times are Los Angeles local time)
Story slots, at least one story in every slot, 4 to 6 stories per day in total:
{slots}
Story ids are story_1, story_2, ... in time order.
Feed days are Monday, Wednesday and Friday: exactly one feed item with id "feed" at {FEED_TIME:%H:%M}, a single image with a caption. On other days there is no feed item. Stories have overlay_text and no caption; the feed item has a caption and no overlay_text.

MANUAL TASKS
manual_tasks is what the user must do by hand, one short line each. Instagram's API cannot add polls, question stickers, links or trending music. If a story needs a poll or question sticker, list it (for example "Story 3: add a poll sticker: denim or leather?"). Reels are not generated yet: include at most one line per day starting with "Reels idea: " for a reel worth shooting. Otherwise leave the list empty.
"""


def _format_log(recent_log: list[tuple[date, str]], limit: int) -> str:
    if not recent_log:
        return "(no entries yet: she is just getting started)"
    return "\n".join(f"- {d.isoformat()}: {text}" for d, text in recent_log[:limit])


def plan_week(claude, character: Character, week_start: date, recent_log: list[tuple[date, str]]) -> WeeklyArc:
    content = (
        f"Plan the small story arc for the week starting Monday {week_start.isoformat()}.\n"
        f"Return week_start={week_start.isoformat()}, a short title, and exactly 7 beats "
        "(Monday to Sunday), one line each. The arc is a small everyday story that the daily "
        "stories can advance: a goal, a mild obstacle, a small payoff. Keep it grounded in her "
        "life and continue naturally from the recent life log. Consider US holidays or "
        "observances that fall in this week.\n\n"
        f"Recent life log (newest first):\n{_format_log(recent_log, 14)}"
    )
    return claude.parse(
        "plan_week",
        system=build_system_prompt(character),
        content=content,
        schema=WeeklyArc,
        effort="high",
    )


def plan_day(
    claude,
    character: Character,
    d: date,
    arc: WeeklyArc,
    recent_log: list[tuple[date, str]],
    weather: str | None,
) -> DayPlan:
    beat = arc.beats[d.weekday()] if d.weekday() < len(arc.beats) else ""
    slots = "; ".join(f"{n} {a:%H:%M}-{b:%H:%M}" for n, (a, b) in STORY_SLOTS.items())
    content = (
        f"Plan the day: {d:%A} {d.isoformat()} (Los Angeles).\n"
        f"feed day: {'yes' if is_feed_day(d) else 'no'}\n"
        f"Weekly arc: {arc.title}\n"
        f"Today's beat: {beat}\n"
        f"Story slots: {slots} (4-6 stories, at least one per slot)\n"
        f"LA weather: {weather or 'unknown'}\n"
        "US holidays/observances on this date: use what you know, if any.\n\n"
        f"Last 14 life-log entries (newest first):\n{_format_log(recent_log, 14)}"
    )
    system = build_system_prompt(character)
    plan = claude.parse("plan_day", system=system, content=content, schema=DayPlan, effort="high")
    errors = validate_day_plan(plan)
    if not errors:
        return plan
    note = (
        content
        + "\n\nYour previous plan broke these rules. Return a corrected full plan:\n"
        + "\n".join(f"- {e}" for e in errors)
    )
    plan = claude.parse("plan_day", system=system, content=note, schema=DayPlan, effort="high")
    errors = validate_day_plan(plan)
    if errors:
        raise ClaudeError("invalid plan: " + "; ".join(errors))
    return plan
