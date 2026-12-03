"""Step 1-5 + 12: ideas -> viral scoring -> selection -> scripts + hooks -> captions.

Uses the Claude API (structured outputs, validated with Pydantic) when
credentials are available, otherwise the offline mock bank. Every script is
validated for length, hook length and speculative framing, and checked
against the history of previously produced scripts to avoid duplicates.
"""
from __future__ import annotations

import datetime as _dt
import random
import re
from difflib import SequenceMatcher
from typing import Literal

from pydantic import BaseModel, Field

import config
from src.mock_data import MOCK_BANK
from src.utils import FactoryError, FatalError, log, read_json, retry, write_json

Mood = Literal["dark", "mysterious", "tense", "hype"]

FOOTAGE_VOCAB = [
    "night", "city", "beach", "car", "chase", "boat", "swamp", "police", "prison", "club",
    "sunset", "rain", "interior", "highway", "keys", "aerial", "money", "heist", "nature", "crowd",
]

CATEGORIES = [
    "Dark mysteries", "Psychological theories", "Hidden character motivations",
    "Suspicious details", "Possible secret endings", "Unexplained events",
    "Interesting character relationships", "Rockstar-related speculation",
]

HEDGE_WORDS = re.compile(
    r"\b(theory|theories|speculat\w*|might|could|maybe|perhaps|possibly|what if|"
    r"rumou?r\w*|unconfirmed|not confirmed|isn't confirmed|hasn't confirmed|fan theory)\b",
    re.I,
)
# Phrases that state something as settled fact
FACT_CLAIMS = re.compile(
    r"\b(it(?:'s| is| has been) (?:officially )?confirmed|rockstar (?:has )?confirmed|"
    r"this is a fact|it's a fact|100% (?:true|real|confirmed)|proven fact|leaked footage shows)\b",
    re.I,
)

NEGATION = re.compile(r"(\b(not|never|no|nothing|nobody)\b|n't)", re.I)


# --------------------------------------------------------------------------
# Structured output schemas
# --------------------------------------------------------------------------
class Idea(BaseModel):
    title: str = Field(description="Punchy title, max 8 words")
    category: str = Field(description="One of the storytelling categories")
    premise: str = Field(description="One-sentence theory premise, framed as speculation")
    hook_angle: str = Field(description="What makes the first 2 seconds irresistible")


class IdeaBatch(BaseModel):
    ideas: list[Idea]


class IdeaScore(BaseModel):
    index: int
    hook_strength: float = Field(description="0-10")
    curiosity_gap: float = Field(description="0-10")
    originality: float = Field(description="0-10")
    shareability: float = Field(description="0-10")
    reason: str


class IdeaScores(BaseModel):
    scores: list[IdeaScore]


class ScriptBody(BaseModel):
    hook: str = Field(description="First spoken sentence; must land within 2 seconds (<= 14 words)")
    body: list[str] = Field(description="Narration sentences in order")
    outro: str = Field(description="Closing line that invites comments")


class VideoScript(BaseModel):
    title: str
    script: ScriptBody
    highlight_words: list[str] = Field(description="5-8 single words from the narration to emphasise")
    mood: Mood
    footage_tags: list[str] = Field(description="3-6 tags from the footage vocabulary")
    caption: str = Field(description="TikTok caption, max 120 chars, 1-2 emoji")
    hashtags: list[str] = Field(description="6-8 hashtags incl. #gta6")


# --------------------------------------------------------------------------
# Prompts
# --------------------------------------------------------------------------
SYSTEM_PROMPT = f"""You are the head writer of a TikTok channel for US/UK gamers that makes
30-45 second videos about GTA 6 mysteries, dark theories, hidden details and story speculation.

Narrator persona: a young American male storyteller with a calm, cinematic, poetic
delivery. He sounds like a real GTA fan sharing a disturbing possibility with a friend late at
night: intimate, thoughtful, controlled, and quietly intense. The voice should create suspense
without becoming a movie-trailer cliché or a deep documentary narration. Start restrained, let
curiosity build, pause before important reveals, then land key lines with understated weight.

How he talks (this is read aloud by a text-to-speech voice, so write for the ear):
- Natural American English with contractions. Keep the vocabulary vivid but accessible.
- Use atmospheric, concrete imagery tied to the actual theory: neon reflected on wet streets,
  a quiet room, an unanswered call, a detail that feels out of place. Never add invented
  gameplay, locations, evidence, dialogue, or official facts just to sound cinematic.
- Build a clear mini-arc: unsettling opening image or question; two or three escalating clues
  or observations; a short reflective turn; then a memorable unresolved question.
- Mix short impact lines with a few flowing sentences. Give important lines their own sentence.
- Use commas for light breaths and occasional ellipses (...) before a reveal or unsettling thought.
  Use paragraph breaks between the hook, main build, and final question. Do not scatter ellipses
  everywhere or make every sentence sound like a trailer.
- Talk directly to the viewer occasionally, but avoid filler phrases and repetitive "hear me out".
- No ALL CAPS, emojis, brackets, stage directions, sound effects, fake quotes, or exaggerated slang.
- Keep the delivery human and restrained: eerie, poetic, curious, never melodramatic or robotic.

Example of the tone:
"Vice City looks alive after dark. Neon on the water, music drifting through open windows...
but one small detail feels out of place.
And if this theory is right, that detail could change how we see Jason.
Nothing here is confirmed. But the question is hard to ignore."

Non-negotiable honesty rules:
- Never present an unconfirmed theory as fact. Use framing like "here's the theory",
  "what if", "might", "could", "this isn't confirmed".
- Only state as fact things Rockstar has actually shown or published (trailers, screenshots,
  official site, the released game). If you are not sure something is official, frame it
  as speculation or leave it out.
- Never invent leaks, insider sources, quotes, dates or statistics.
- No fake gameplay claims ("leaked footage shows...").

Storytelling categories: {", ".join(CATEGORIES)}.
"""


def _ideas_prompt(n: int, avoid_titles: list[str]) -> str:
    avoid = "\n".join(f"- {t}" for t in avoid_titles[-80:]) or "(none yet)"
    return f"""Brainstorm {n} ORIGINAL GTA 6 theory ideas for TikTok.

Requirements:
- Every idea tells a different story. Spread them across the categories.
- Each must create a curiosity gap that pays off in under 45 seconds.
- Frame premises as speculation, not fact.

Do NOT repeat or closely resemble these previously used ideas:
{avoid}"""


def _score_prompt(ideas: list[Idea]) -> str:
    listing = "\n".join(f"{i}. {x.title} [{x.category}] - {x.premise} (hook: {x.hook_angle})"
                        for i, x in enumerate(ideas))
    return f"""Score each idea's viral potential for an English-speaking TikTok gaming audience.
Score 0-10 on: hook_strength (stops the scroll in 2s), curiosity_gap (need to know the payoff),
originality (not the same theory every channel posts), shareability (people tag friends/argue in comments).
Be critical and use the whole scale. Return one score per idea using its index.

Ideas:
{listing}"""


def _script_prompt(idea: dict, problems: list[str] | None = None) -> str:
    lo, hi = config.TARGET_WORDS
    fix = ""
    if problems:
        fix = "\n\nYour previous draft had these problems - fix them:\n" + "\n".join(f"- {p}" for p in problems)
    return f"""Write the voiceover script for this TikTok video.

Idea: {idea['title']}
Category: {idea['category']}
Premise: {idea['premise']}
Hook angle: {idea['hook_angle']}

Rules:
- Total narration (hook + body + outro): {lo}-{hi} words, so it reads in 30-45 seconds.
- Write in a calm, cinematic and poetic storyteller voice: intimate and conversational,
  with quiet tension rather than a loud trailer performance.
- hook: the very first sentence, at most {config.HOOK_MAX_WORDS} words. Open with an unsettling
  question or a vivid, relevant detail that makes the viewer stop scrolling. No greetings or filler.
- body: build a mini mystery in stages. Start with an image or observation, introduce two or three
  grounded details, then explain why one detail feels significant. Use short standalone lines for
  emphasis and occasional ellipses before a reveal. Do not invent evidence or pad the script with
  generic atmospheric descriptions.
- outro: end on a memorable unresolved question that invites viewers to share their interpretation.
- Include at least one explicit speculation marker ("here's the theory", "this isn't confirmed",
  "what if", "might", "could"). Clearly distinguish confirmed trailer details from interpretation.
- Write for measured delivery: aim for 145-165 spoken words per minute. Use punctuation and
  paragraph breaks to create breathing room, but keep the narration within the required word count.
- highlight_words: 5-8 exact words from the narration to flash in a highlight colour.
- mood: pick the visual atmosphere (dark / mysterious / tense / hype).
- footage_tags: 3-6 tags chosen ONLY from: {", ".join(FOOTAGE_VOCAB)}.
- caption: hooky TikTok caption (max 120 chars), framed as a theory.
- hashtags: 6-8, always include #gta6 and #gta6theory.{fix}"""


# --------------------------------------------------------------------------
# Claude client
# --------------------------------------------------------------------------
class ClaudeWriter:
    def __init__(self) -> None:
        import anthropic

        self.anthropic = anthropic
        self.client = anthropic.Anthropic(max_retries=3)

    def _parse(self, prompt: str, schema: type[BaseModel], what: str) -> BaseModel:
        a = self.anthropic
        kwargs = dict(
            model=config.CLAUDE_MODEL,
            max_tokens=config.CLAUDE_MAX_TOKENS,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
            output_format=schema,
            output_config={"effort": config.CLAUDE_EFFORT},
        )

        def call():
            if config.CLAUDE_USE_FALLBACKS:
                return self.client.beta.messages.parse(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            return self.client.messages.parse(**kwargs)

        try:
            resp = retry(call, attempts=config.API_RETRIES, what=f"Claude {what}",
                         retry_on=(a.RateLimitError, a.InternalServerError, a.APIConnectionError))
        except a.AuthenticationError as exc:
            raise FatalError("Claude rejected the credentials (401). Check ANTHROPIC_API_KEY "
                               "or run `ant auth login`.") from exc
        except a.PermissionDeniedError as exc:
            raise FatalError(f"Claude permission denied: {exc.message}") from exc
        except a.NotFoundError as exc:
            raise FatalError(f"Claude model not found: {config.CLAUDE_MODEL}") from exc
        except a.BadRequestError as exc:
            raise FactoryError(f"Claude rejected the request: {exc.message}") from exc
        except a.APIStatusError as exc:
            raise FactoryError(f"Claude API error {exc.status_code}: {exc.message}") from exc
        except a.APIConnectionError as exc:
            raise FactoryError(f"Could not reach the Claude API: {exc}") from exc

        if resp.stop_reason == "refusal":
            raise FactoryError(f"Claude declined the {what} request.")
        if resp.stop_reason == "max_tokens":
            raise FactoryError(f"Claude {what} output was truncated (max_tokens).")
        parsed = resp.parsed_output
        if parsed is None:
            raise FactoryError(f"Claude returned no parseable {what} output.")
        return parsed

    def ideas(self, n: int, avoid_titles: list[str]) -> list[Idea]:
        result = self._parse(_ideas_prompt(n, avoid_titles), IdeaBatch, "ideation")
        return result.ideas  # type: ignore[attr-defined]

    def scores(self, ideas: list[Idea]) -> list[IdeaScore]:
        return self._parse(_score_prompt(ideas), IdeaScores, "scoring").scores  # type: ignore[attr-defined]

    def script(self, idea: dict, problems: list[str] | None = None) -> VideoScript:
        return self._parse(_script_prompt(idea, problems), VideoScript, "script")  # type: ignore[return-value]


# --------------------------------------------------------------------------
# History / duplicate detection
# --------------------------------------------------------------------------
def _norm_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def _shingles(text: str, k: int = 3) -> set[tuple[str, ...]]:
    w = _norm_words(text)
    return {tuple(w[i:i + k]) for i in range(max(0, len(w) - k + 1))}


def text_similarity(a: str, b: str) -> float:
    sa, sb = _shingles(a), _shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def title_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, " ".join(_norm_words(a)), " ".join(_norm_words(b))).ratio()


class History:
    """Persistent record of produced scripts, used to avoid duplicates."""

    def __init__(self, mock: bool) -> None:
        self.path = config.MOCK_HISTORY_FILE if mock else config.HISTORY_FILE
        self.entries: list[dict] = read_json(self.path, default=[]) or []

    def titles(self) -> list[str]:
        return [e["title"] for e in self.entries]

    def is_duplicate_idea(self, title: str, premise: str, extra: list[dict] | None = None) -> str | None:
        for e in self.entries + (extra or []):
            if title_similarity(title, e["title"]) >= config.DUPLICATE_TITLE_SIMILARITY:
                return e["title"]
            if e.get("premise") and text_similarity(premise, e["premise"]) >= 0.5:
                return e["title"]
        return None

    def is_duplicate_script(self, text: str, exclude_id: str | None = None) -> str | None:
        for e in self.entries:
            if exclude_id and e.get("id") == exclude_id:
                continue
            if e.get("text") and text_similarity(text, e["text"]) >= config.DUPLICATE_TEXT_SIMILARITY:
                return e["title"]
        return None

    def add(self, entry_id: str, title: str, premise: str, text: str, batch: str) -> None:
        if any(e.get("id") == entry_id for e in self.entries):
            return
        self.entries.append({"id": entry_id, "title": title, "premise": premise, "text": text,
                             "batch": batch, "date": _dt.datetime.now().isoformat(timespec="seconds")})
        write_json(self.path, self.entries)


# --------------------------------------------------------------------------
# Validation helpers
# --------------------------------------------------------------------------
def narration_text(script: dict) -> str:
    s = script["script"]
    return " ".join([s["hook"], *s["body"], s["outro"]]).strip()


def validate_script(script: dict) -> list[str]:
    problems: list[str] = []
    text = narration_text(script)
    words = len(_norm_words(text))
    lo, hi = config.TARGET_WORDS
    if words < lo - 10:
        problems.append(f"Narration is {words} words; needs {lo}-{hi} to fill 30-45 seconds.")
    if words > hi + 8:
        problems.append(f"Narration is {words} words; must be at most {hi} to stay under 45 seconds.")
    hook_words = len(_norm_words(script["script"]["hook"]))
    if hook_words > config.HOOK_MAX_WORDS:
        problems.append(f"Hook is {hook_words} words; max {config.HOOK_MAX_WORDS} so it lands within 2 seconds.")
    if not HEDGE_WORDS.search(text):
        problems.append("No speculation marker - the theory reads as fact. Add 'here's the theory' / 'this isn't confirmed'.")
    for m in FACT_CLAIMS.finditer(text):
        before = " ".join(text[:m.start()].split()[-6:])   # "not anything Rockstar has confirmed"
        if not NEGATION.search(before + " " + m.group(0)):
            problems.append(f"Presents speculation as fact: '{m.group(0)}'.")
            break
    return problems


def normalise_script(script: dict) -> dict:
    """Clean up tags/hashtags and make sure captions carry a disclaimer."""
    tags = [t.lower().strip("# ") for t in script.get("footage_tags", [])]
    script["footage_tags"] = [t for t in tags if t in FOOTAGE_VOCAB] or ["city", "night"]
    tags_out: list[str] = []
    for h in script.get("hashtags", []) + ["#gta6", "#gta6theory"]:
        h = "#" + re.sub(r"[^a-z0-9_]", "", h.lower())
        if len(h) > 1 and h not in tags_out:
            tags_out.append(h)
    script["hashtags"] = tags_out[:9]
    if script.get("mood") not in ("dark", "mysterious", "tense", "hype"):
        script["mood"] = "dark"
    return script


def build_caption(script: dict, credits: list[str] | None = None) -> str:
    caption = script["caption"].strip()
    text = (f"{caption}\n\n"
            f"⚠️ Fan theory / speculation - not confirmed by Rockstar Games.\n"
            f"What do you think? 👇\n\n"
            f"{' '.join(script['hashtags'])}\n")
    if credits:   # attribution for licensed assets (e.g. GTA Town, CC BY 4.0) incl. asset links
        text += "\n" + "\n".join(credits) + "\n"
    return text


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------
class ScriptGenerator:
    def __init__(self, mock: bool, seed: int | None = None) -> None:
        self.mock = mock
        self.rng = random.Random(seed)
        self.history = History(mock)
        self.writer = None if mock else ClaudeWriter()
        self.last_ranked: list[dict] = []

    # Steps 1-3 -----------------------------------------------------------
    def plan_ideas(self, count: int) -> list[dict]:
        """Generate >= 10 ideas, score their viral potential, return the best `count`."""
        pool = max(config.IDEA_POOL_MIN, count * 2)
        if self.mock:
            return self._mock_ideas(count, pool)

        log.info("Step 1: Claude is brainstorming %d theory ideas...", pool)
        ideas = self.writer.ideas(pool, self.history.titles())  # type: ignore[union-attr]
        log.info("  received %d ideas", len(ideas))

        log.info("Step 2: scoring viral potential...")
        scores = {s.index: s for s in self.writer.scores(ideas)}  # type: ignore[union-attr]

        ranked: list[dict] = []
        for i, idea in enumerate(ideas):
            s = scores.get(i)
            total = (round(0.35 * s.hook_strength + 0.30 * s.curiosity_gap + 0.20 * s.originality
                           + 0.15 * s.shareability, 2) if s else 0.0)
            ranked.append({**idea.model_dump(), "viral_score": total,
                           "score_reason": s.reason if s else ""})
        ranked.sort(key=lambda x: x["viral_score"], reverse=True)
        self.last_ranked = ranked

        log.info("Step 3: selecting the %d strongest unique concepts", count)
        return self._select_unique(ranked, count)

    def _mock_ideas(self, count: int, pool: int) -> list[dict]:
        log.info("Step 1: [mock] drawing up to %d ideas from the offline bank (%d available)",
                 pool, len(MOCK_BANK))
        used = set(self.history.titles())
        fresh = [m for m in MOCK_BANK if m["title"] not in used]
        if len(fresh) < count:
            log.warning("  Offline bank has %d unused ideas; recycling the mock history "
                        "(add an Anthropic key for unlimited original ideas).", len(fresh))
            self.history.entries = []
            write_json(self.history.path, [])
            fresh = list(MOCK_BANK)
        self.rng.shuffle(fresh)
        candidates = fresh[:pool]
        log.info("Step 2: [mock] scoring viral potential")
        ranked = []
        for m in candidates:
            jitter = self.rng.uniform(-0.3, 0.3)
            ranked.append({k: m[k] for k in ("title", "category", "premise", "hook_angle")}
                          | {"viral_score": round(m["viral_score"] + jitter, 2), "score_reason": "mock score"})
        ranked.sort(key=lambda x: x["viral_score"], reverse=True)
        self.last_ranked = ranked
        log.info("Step 3: selecting the %d strongest concepts", count)
        if len(ranked) < count:
            raise FactoryError(f"Mock mode can produce at most {len(MOCK_BANK)} unique videos per batch.")
        return ranked[:count]

    def _select_unique(self, ranked: list[dict], count: int) -> list[dict]:
        chosen: list[dict] = []
        for idea in ranked:
            dup = self.history.is_duplicate_idea(idea["title"], idea["premise"], extra=chosen)
            if dup:
                log.info("  skipped duplicate idea: %s (too close to '%s')", idea["title"], dup)
                continue
            chosen.append(idea)
            if len(chosen) == count:
                break
        if len(chosen) < count:
            log.warning("  Only %d unique ideas survived; asking Claude for more...", len(chosen))
            extra = self.writer.ideas(max(config.IDEA_POOL_MIN, (count - len(chosen)) * 2),  # type: ignore[union-attr]
                                      self.history.titles() + [c["title"] for c in chosen])
            for idea in extra:
                d = {**idea.model_dump(), "viral_score": 0.0, "score_reason": "top-up"}
                if not self.history.is_duplicate_idea(d["title"], d["premise"], extra=chosen):
                    chosen.append(d)
                if len(chosen) == count:
                    break
        if not chosen:
            raise FactoryError("Could not find any unique ideas.")
        return chosen

    # Steps 4-5 -----------------------------------------------------------
    def write_script(self, idea: dict) -> dict:
        if self.mock:
            src = next(m for m in MOCK_BANK if m["title"] == idea["title"])
            script = {k: src[k] for k in ("title", "script", "highlight_words", "mood",
                                          "footage_tags", "caption", "hashtags")}
            script = normalise_script(script)
            for p in validate_script(script):
                log.warning("  [mock script] %s", p)
            return script

        problems: list[str] | None = None
        script: dict = {}
        for attempt in range(1, 4):
            vs = self.writer.script(idea, problems)  # type: ignore[union-attr]
            script = normalise_script(vs.model_dump())
            problems = validate_script(script)
            dup = self.history.is_duplicate_script(narration_text(script))
            if dup:
                problems.append(f"Too similar to an earlier video ('{dup}'). Take a clearly different angle.")
            if not problems:
                return script
            log.info("  script draft %d needs revision: %s", attempt, "; ".join(problems))
        hard = [p for p in problems or [] if "fact" in p or "similar" in p]
        if hard:
            raise FactoryError("Script failed validation: " + "; ".join(hard))
        log.warning("  accepting script with minor issues: %s", "; ".join(problems or []))
        return script

    def record(self, entry_id: str, idea: dict, script: dict, batch: str) -> None:
        self.history.add(entry_id, script["title"], idea["premise"], narration_text(script), batch)
