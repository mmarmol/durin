"""LLM-judge for entity absorption.

When auto-absorb is enabled, the refine pass (``refine_dream.run_refine``)
calls :func:`judge_pair` on every alias-overlap candidate that survived the
cross-type filter and the run-scoped quarantine. The judge returns a
verdict (``"same"`` / ``"different"`` / ``"related"`` / ``"unclear"``), a
confidence score (0-100), free-form reasoning, and optionally a proposed
resolution (which page survives a merge, clearer keys, who owns a contested
alias, the typed edge between related pages — see
``durin.memory.pair_resolution``). Refine merges only when
``verdict == "same"`` AND ``confidence >= confidence_threshold``.

Design notes:

- **Adversarial prompt**: alias overlap is treated as input evidence
  (necessary) not as proof (insufficient). The template tells the
  model to default to ``"different"`` when content evidence is thin.
- **Temporal context**: every page block carries ``created_at`` (file
  mtime), ``dream_processed_through`` (cursor), and the page's own
  body. This mitigates self-consistency bias when ``judge_model ==
  dream_model`` — the judge can see
  that two pages observed years apart probably aren't the same
  entity even if alias coincides.
- **Markdown markers**: a ``===MARKER===`` envelope format
  (``===VERDICT===`` / ``===CONFIDENCE===`` / ``===REASONING===`` /
  ``===END===``). Keeps the parser surface consistent.
- **Retry on parse failure**: up to ``max_retries`` (default 2) more
  answers, through the ask-read-ask-again rule every judge shares
  (``durin.utils.reask``). Each retry appends what could not be parsed and
  the exact envelope to use, since most parse failures are format drift the
  model corrects when told (e.g. it wrapped the output in extra prose).
- **Always succeeds OR raises**: the function returns a populated
  :class:`JudgeResult` or raises :class:`JudgeError`. Callers should
  catch and treat a failure as "skip this candidate".
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from durin.memory.entity_page import EntityPage
from durin.memory.pair_resolution import MERGE_VS_RELATE_RULE, RELATION_TYPE_GUIDE

__all__ = [
    "JudgeError",
    "JudgeResult",
    "judge_pair",
]

logger = logging.getLogger(__name__)

LLMInvoke = Callable[..., str]

_TEMPLATE_PATH = (
    Path(__file__).parent.parent / "templates" / "dream" / "absorb_judge.md"
)

# The merge-versus-relate rule and the relation-type guide, shared verbatim
# with the Tier-2 judge (durin.memory.pair_resolution) and injected into the
# template's ``{relation_guide}`` placeholder at render time. Kept as one
# combined constant so the prompt builder and the fingerprint below can never
# compute it differently from each other.
_RELATION_GUIDE = MERGE_VS_RELATE_RULE + RELATION_TYPE_GUIDE

# Envelope extraction. Each block is the text between its marker and the
# next marker (or the end of the reply), so prose between blocks, emphasis
# around a word, a fenced reply, a percent sign or a decimal confidence
# and a missing closing marker all still parse — the model's drift costs
# no extra call. A block that is absent or holds no usable value is still
# an error: the judge never guesses a verdict.
_MARKER_NAMES = ("VERDICT", "CONFIDENCE", "REASONING", "RESOLUTION", "END")
# A marker as judges write it: a name fenced by runs of two or more "=".
_RE_MARKER = re.compile(r"={2,}([A-Za-z]+)={2,}")
_RE_NUMBER = re.compile(r"(\d+(?:\.\d+)?)\s*%?")


def _marker(name: str) -> str | None:
    """The envelope marker a written name stands for, or None.

    Judges slip on the names: a letter dropped (``RESONING``), the name cut
    short (``REASON``), an ``=`` missing from the fence. A name one edit away
    from a marker, or its first four or more letters, still names it when it
    names no other. A name close to none — a marker translated into the
    reply's language — is not guessed at: the reply fails, and the retry
    restates the envelope.
    """
    name = name.upper()
    if name in _MARKER_NAMES:
        return f"==={name}==="
    near = [m for m in _MARKER_NAMES
            if _one_edit_apart(name, m) or (len(name) >= 4 and m.startswith(name))]
    return f"==={near[0]}===" if len(near) == 1 else None


def _one_edit_apart(a: str, b: str) -> bool:
    """True when one insertion, deletion or substitution turns ``a`` into ``b``."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    i = 0
    while i < len(short) and short[i] == long_[i]:
        i += 1
    return short[i:] == long_[i + 1:]


def _blocks(raw: str) -> dict[str, str]:
    """``{marker: text after it up to the next marker}``, keyed by the marker
    each written name stands for (:func:`_marker`); a name that stands for
    none is no boundary, so its text stays in the block it follows.

    The LAST copy of a marker wins: a model that restates the envelope (the
    retry note shows it) answers after the restatement, and reading the
    placeholder instead of the answer would be worse than a parse error. A
    repeated marker left blank is a stutter, not an answer, so it never
    erases what an earlier copy carried.
    """
    found = [(m, name) for m in _RE_MARKER.finditer(raw)
             if (name := _marker(m.group(1))) is not None]
    out: dict[str, str] = {}
    for k, (m, name) in enumerate(found):
        end = found[k + 1][0].start() if k + 1 < len(found) else len(raw)
        text = raw[m.end():end]
        if name in out and not text.strip():
            continue
        out[name] = text
    return out



def _prose_before_envelope(raw: str) -> str:
    """The text in front of the first envelope marker, or "" when the reply
    opens with the envelope."""
    for m in _RE_MARKER.finditer(raw):
        if _marker(m.group(1)) is not None:
            return raw[:m.start()].strip()
    return ""


_VALID_VERDICTS = frozenset({"same", "different", "related", "unclear"})

# Maximum characters of the page's to_markdown() serialization included in
# the judge prompt. Free-text body can grow unboundedly; attributes/relations
# are typically small and always included in full before the cap applies.
_PAGE_BUDGET_CHARS = 6000


class JudgeError(Exception):
    """Raised when the judge LLM call or output parsing fails after retries.

    ``kind`` tells the caller what failed: ``"parse"`` — the model answered
    but not in the envelope (a property of this pair and prompt, worth
    remembering); ``"provider"`` — the call itself failed or the provider
    returned an error after its own retries (a property of the moment, not
    of the pair).
    """

    def __init__(self, message: str, *, kind: str = "parse") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class JudgeResult:
    """One LLM-judge decision for a candidate entity pair.

    ``verdict`` is one of ``"same"`` / ``"different"`` / ``"related"`` /
    ``"unclear"`` — ``related`` means two distinct identities where one is a
    part, version or specialization of the other.
    ``confidence`` is the model's self-reported certainty 0-100; the
    dispatcher's threshold check is the operational gate.
    ``reasoning`` is the model's free-form justification (1-3 sentences
    per the prompt), recorded in the absorb commit body so
    ``durin memory history`` shows why the merge happened.
    """

    verdict: str
    confidence: int
    reasoning: str
    # The judge's proposed resolution as parsed JSON (``survivor``,
    # ``renames``, ``alias_moves``, ``relation``), or None when it proposed
    # none or the block was unreadable. Never required: a verdict stands on
    # its own, and the caller validates the proposal before using it.
    proposal: dict | None = None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def judge_pair(
    canonical: EntityPage,
    absorbed: EntityPage,
    shared_aliases: list[str],
    *,
    llm_invoke: LLMInvoke,
    model: str | None = None,
    max_retries: int = 2,
    canonical_ref: str | None = None,
    absorbed_ref: str | None = None,
    canonical_mtime: datetime | None = None,
    absorbed_mtime: datetime | None = None,
) -> JudgeResult:
    """Ask the LLM whether two entity pages describe the same identity.

    Returns a :class:`JudgeResult` or raises :class:`JudgeError`. Never
    raises for non-judge reasons (LLM exceptions are caught and
    rewrapped as ``JudgeError`` so the caller has a single failure
    mode).

    ``canonical_ref`` / ``absorbed_ref`` default to ``"<type>:<name>"``
    when omitted; the dispatcher always passes the canonical refs to
    keep the prompt accurate.

    ``canonical_mtime`` / ``absorbed_mtime`` are the file modification
    timestamps used to build the temporal context block. ``None`` falls
    back to "unknown" (the prompt still works without them, just with
    less signal).
    """
    prompt = _build_prompt(
        canonical=canonical,
        absorbed=absorbed,
        shared_aliases=shared_aliases,
        canonical_ref=canonical_ref or f"{canonical.type}:{canonical.name}",
        absorbed_ref=absorbed_ref or f"{absorbed.type}:{absorbed.name}",
        canonical_mtime=canonical_mtime,
        absorbed_mtime=absorbed_mtime,
    )

    # Both ``LLMResponse``-returning and legacy str-returning ``llm_invoke``
    # shapes are accepted. The judge consumes the text; token usage is not
    # carried into ``memory.dream.end`` (the absorb judge runs after the dream
    # pass and emits its own ``memory.absorb.judged`` event).
    from durin.memory.llm_invoke import LLMResponse as _LLMResponse
    from durin.memory.llm_invoke import parse_failure_reporter
    from durin.utils.reask import UnreadableError, ask_until_readable

    total = max_retries + 1
    calls = 0

    def ask(error: Exception | None) -> tuple[str, str | None]:
        nonlocal calls
        calls += 1
        # Tell the model what could not be parsed instead of re-sending the
        # same prompt blind: most parse failures are format drift (prose
        # around the envelope, a float confidence, a missing closing marker),
        # which the model corrects when told. Appended at call time, so the
        # template fingerprint — the judge identity the verdict cache keys
        # on — is unchanged.
        attempt_prompt = prompt if error is None else prompt + _RETRY_FEEDBACK.format(error=error)
        try:
            response = llm_invoke(attempt_prompt, model=model)
        except Exception as exc:  # noqa: BLE001
            # The provider already applied its own retry policy; repeating
            # the call here would only multiply a dead key or an outage.
            logger.warning("absorb_judge LLM call failed (attempt %d/%d): %s", calls, total, exc)
            raise JudgeError(
                f"absorb_judge failed after {calls} attempt(s): {exc}", kind="provider",
            ) from exc
        text = response.text if isinstance(response, _LLMResponse) else str(response)
        finish = getattr(response, "finish_reason", None)
        if finish == "error":
            # The provider reports failure as a response whose text is its
            # error message; parsing it would look like format drift.
            logger.warning("absorb_judge provider error (attempt %d/%d): %s", calls, total, text[:200])
            raise JudgeError(
                f"absorb_judge failed after {calls} attempt(s): provider error: {text[:200]}",
                kind="provider",
            )
        return text, finish

    source = (f"{canonical_ref or f'{canonical.type}:{canonical.name}'}|"
              f"{absorbed_ref or f'{absorbed.type}:{absorbed.name}'}")
    report = parse_failure_reporter("absorb_judge", source)

    def refused(raw: str, finish: str | None, error: Exception, attempt: int) -> None:
        logger.warning("absorb_judge parse failed (attempt %d/%d): %s", attempt, total, error)
        # The same event the other dream passes emit on format drift, so a
        # night of failing envelopes shows up in telemetry, not only in a log
        # file nobody reads.
        report(raw, finish, error, attempt)

    try:
        return ask_until_readable(
            ask, _parse_response, unreadable=JudgeError, attempts=total, on_unreadable=refused)
    except UnreadableError as exc:
        raise JudgeError(
            f"absorb_judge failed after {exc.attempts} attempt(s): {exc.error}", kind="parse",
        ) from None


# ---------------------------------------------------------------------------
# Prompt building
# ---------------------------------------------------------------------------


def _build_prompt(
    *,
    canonical: EntityPage,
    absorbed: EntityPage,
    shared_aliases: list[str],
    canonical_ref: str,
    absorbed_ref: str,
    canonical_mtime: datetime | None,
    absorbed_mtime: datetime | None,
) -> str:
    """Assemble the judge prompt from the template + page blocks."""
    template = _load_template()
    page_a_block = _render_page_block(canonical, mtime=canonical_mtime)
    page_b_block = _render_page_block(absorbed, mtime=absorbed_mtime)
    return template.format(
        shared_aliases=", ".join(shared_aliases) if shared_aliases else "(none)",
        ref_a=canonical_ref,
        ref_b=absorbed_ref,
        page_a_block=page_a_block,
        page_b_block=page_b_block,
        relation_guide=_RELATION_GUIDE,
    )


def _load_template() -> str:
    """Extract the fenced template body from absorb_judge.md.

    The .md file is a doc that describes the template and embeds it
    inside a ``` block. We grab the largest fenced block to avoid
    accidentally formatting docs prose.
    """
    text = _TEMPLATE_PATH.read_text(encoding="utf-8")
    matches = re.findall(r"```(?:[a-z]*)\n(.*?)\n```", text, re.DOTALL)
    if not matches:
        raise JudgeError(
            f"absorb_judge template at {_TEMPLATE_PATH} has no fenced block"
        )
    return max(matches, key=len)


def _render_page_block(page: "EntityPage", *, mtime: datetime | None) -> str:
    """Render the WHOLE page for the judge — the canonical serialization, not a
    curated field subset. A new entity field is visible by default (the safe
    direction); only the free-text body is size-capped."""
    created = (
        mtime.astimezone(timezone.utc).isoformat()
        if mtime is not None
        else "(unknown)"
    )
    md = page.to_markdown()
    if len(md) > _PAGE_BUDGET_CHARS:
        md = md[:_PAGE_BUDGET_CHARS] + "\n…(truncated)"
    return f"- File last modified: {created}\n\n{md}"


# ---------------------------------------------------------------------------
# Output parsing
# ---------------------------------------------------------------------------


def _parse_response(raw: str) -> JudgeResult:
    """Extract verdict / confidence / reasoning from the markdown markers.

    Raises :class:`JudgeError` if any block is missing or malformed.
    Tolerates: extra prose around and between the blocks, case variation,
    emphasis or code fences around a value, a confidence written as a
    percentage or as a fraction of one, a missing ``===END===`` after the
    reasoning, reasoning written as prose before the envelope instead of in
    its block, a marker repeated blank, and a marker name misspelled, cut
    short or short-fenced (:func:`_marker`).
    """
    if not raw or not isinstance(raw, str):
        raise JudgeError("empty or non-string LLM response")
    blocks = _blocks(raw)

    verdict_block = blocks.get("===VERDICT===")
    if verdict_block is None:
        raise JudgeError("missing ===VERDICT=== block")
    # The verdict is the block's first line reduced to its letters: emphasis
    # and a trailing period are tolerated, prose is not — "not the same,
    # different" or an echoed "same | different | unclear" must fail rather
    # than read as ``same`` and merge two entities.
    first_line = next((ln for ln in verdict_block.splitlines() if ln.strip()), "")
    verdict = re.sub(r"[^a-z]", "", first_line.lower())
    if verdict not in _VALID_VERDICTS:
        raise JudgeError(
            f"invalid verdict {first_line.strip()!r}; expected one of {sorted(_VALID_VERDICTS)}"
        )

    confidence_block = blocks.get("===CONFIDENCE===")
    if confidence_block is None:
        raise JudgeError("missing ===CONFIDENCE=== block")
    number = _RE_NUMBER.search(confidence_block)
    if number is None:
        raise JudgeError("non-integer confidence: no number in the block")
    value = float(number.group(1))
    if "." in number.group(1) and value <= 1.0:
        value *= 100.0
    confidence = int(round(value))
    if not 0 <= confidence <= 100:
        raise JudgeError(f"confidence {confidence} out of [0, 100]")

    reasoning_block = blocks.get("===REASONING===")
    if reasoning_block is None:
        # Judges that investigate often argue the case in prose and then write
        # the envelope without its REASONING block: that prose is the reasoning.
        reasoning_block = _prose_before_envelope(raw)
        if not reasoning_block:
            raise JudgeError("missing ===REASONING=== / ===END=== block")
    reasoning = reasoning_block.strip().strip("`").strip()
    if not reasoning:
        raise JudgeError("empty reasoning block")

    return JudgeResult(
        verdict=verdict,
        confidence=confidence,
        reasoning=reasoning,
        proposal=_parse_proposal(blocks.get("===RESOLUTION===")),
    )



def _parse_proposal(block: str | None) -> dict | None:
    """The optional ``===RESOLUTION===`` block as a dict, or None.

    Tolerates a code fence and prose around the object; anything that is not
    a JSON object (or an empty one) is None — a proposal is advisory, so an
    unreadable one never fails the verdict."""
    import json

    if not block:
        return None
    start = block.find("{")
    if start < 0:
        return None
    try:
        # raw_decode reads exactly one object and ignores what follows it (a
        # closing fence, an echoed note) instead of failing on trailing text.
        data, _ = json.JSONDecoder().raw_decode(block[start:])
    except ValueError:
        return None
    return data if isinstance(data, dict) and data else None


_RETRY_FEEDBACK = (
    "\n\nYour previous reply could not be parsed ({error}). Reply again using "
    "exactly this envelope and nothing else:\n"
    "===VERDICT===\n<same|different|related|unclear>\n===CONFIDENCE===\n<integer 0-100>\n"
    "===REASONING===\n<your reasoning>\n===RESOLUTION===\n<JSON object or {{}}>\n"
    "===END===\n"
)


def judge_template_fingerprint() -> str:
    """Stable short hash of the judge prompt template AND the shared relation
    guidance it injects into ``{relation_guide}``.

    Verdict-cache key component: a change to either means every cached
    verdict was produced by a different judge, so all pairs re-judge. The
    guidance is included on purpose — it is not literally part of the
    template file, so a template-only hash would let an edit to the shared
    text rest silently on a stale prompt."""
    import hashlib

    payload = _load_template() + _RELATION_GUIDE
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
