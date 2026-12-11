"""Companion EPISODE extraction (callsite T108).

Turns full-fidelity encounter text into attributed canonical-episode content:
a headline, a shared-truth summary, entity tags, and salient facts each
attributed to a PRESENT companion. This is the empirically-validated capture that
recovers the attachment beats the DM-perspective T018 summary drops (a companion's
quiet gift, joke, fear, tender gesture) -- WITH correct attribution.

Design rules honored:
- Reads full-fidelity text, not the lossy summary.
- Model PARSES; code RECONCILES: a salient fact is kept only if its companion is in
  the present set (name -> identity id); a merely-mentioned absent companion gets
  nothing. The EpisodeStore is the final sanitizing/validating gate.
- Best-effort / fail-open: any failure returns None; a location close still happens.
- Always on at the call site; model bound via the T108 registry.
"""

from __future__ import annotations

import json
import math
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

import model_config
from core.ai import api_client
from core.combat.invocation import InvocationSupersededError
from utils.capture.live_provider_call import LiveProviderSuperseded
from core.ai import history_markers
from core.npc.episode_store import VALID_SALIENT_KINDS
from core.npc.relationship_store import record_store_health
from utils.capture.multi_model_capture import register_callsite

TASK_ID = "T108"
PROMPT_VERSION = "npc-episode-extract/v1"

register_callsite(TASK_ID, "core/npc/episode_extraction.py", 40)

# Client-side validation shape (also converted for Gemini response_schema).
EXTRACTION_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["headline", "canonicalSummary", "intensity", "entityTags", "salientFacts"],
    "properties": {
        "headline": {"type": "string"},
        "canonicalSummary": {"type": "string"},
        "intensity": {"type": "number"},
        "entityTags": {"type": "array", "items": {"type": "string"}},
        "salientFacts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["npc", "kind", "oneLine"],
                "properties": {
                    "npc": {"type": "string"},
                    "kind": {"type": "string"},
                    "oneLine": {"type": "string"},
                    "objectLabel": {"type": "string"},
                },
            },
        },
    },
}

_SYSTEM = """You extract a CANONICAL episode from a raw scene of tabletop play, plus the PER-COMPANION personal beats it contains. Present companions are listed; only they can be the subject of a salient fact.

Produce:
- headline: a short label for what happened here.
- canonicalSummary: the shared, factual account of the scene, third person. Only what the text supports. This is the DM-agreed truth; do not embellish or invent.
- intensity: 0..1, how emotionally weighty this scene is (a near-death or betrayal is high; idle travel is low).
- entityTags: short lowercase anchors for later recall (e.g. "wizard", "boss:vheshk", "wishing well").
- salientFacts: the SPECIFIC, personal, character-defining beats a plot summary drops -- a gesture, habit, joke, fear shown, tender act, gift, vow, near-death. Each: {npc, kind, oneLine, objectLabel?}.

STRICT RULES:
- Use ONLY what is explicitly in the text. Never invent a trait, motive, nickname, or number.
- Attribute each salient fact to the EXACT present companion who DID it.
- PRESENCE GUARD: only companions who are physically present and acting get facts. If a companion is merely MENTIONED or talked ABOUT (not present), do NOT create a fact for them.
- kind is one of: {kinds}.
- oneLine is a concrete detail with attribution intact. Ignore generic combat/plot beats for salientFacts (those live in canonicalSummary).

Present companions: {companions}. Player: {player}.
Return ONLY JSON matching the requested shape."""


# Summaries the game writes into history; extraction reads play, not summaries.
_SUMMARY_MARKERS = (
    history_markers.LOCATION_SUMMARY,
    history_markers.CHRONICLE,
    history_markers.ROLLING_SUMMARY,
)


def flatten_scene(messages: Sequence[Mapping[str, Any]]) -> str:
    """Flatten raw play messages to DM/Player dialogue, skipping already-compressed
    summary blocks (the game's summary markers). A player line is the player's own
    words (#449); an engine note or marker is not a player line."""
    lines: List[str] = []
    for message in messages:
        message = dict(message)
        if history_markers.is_marker(message, *_SUMMARY_MARKERS):
            continue
        role = message.get("role")
        content = message.get("content", "") or ""
        if role == "assistant":
            narration = content
            if content.strip().startswith("{"):
                try:
                    narration = json.loads(content).get("narration", content)
                except (ValueError, TypeError):
                    narration = content
            if narration:
                lines.append("Dungeon Master: %s" % narration)
        elif role == "user":
            words = history_markers.player_input(message)
            if words:
                lines.append("Player: %s" % words)
    return "\n\n".join(lines)


def _build_messages(scene_text: str, companion_names: Sequence[str], player_name: str) -> List[Dict[str, str]]:
    system = (
        _SYSTEM.replace("{kinds}", ", ".join(sorted(VALID_SALIENT_KINDS)))
        .replace("{companions}", ", ".join(companion_names) or "(none)")
        .replace("{player}", player_name or "the player")
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "Scene:\n\n%s" % scene_text},
    ]


def _completion_kwargs(provider: str, config: Mapping[str, Any]) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {"model": config["model"]}
    for key, value in config.items():
        if key != "model":
            kwargs[key] = value
    if provider == "gemini":
        kwargs["response_schema"] = model_config.convert_to_gemini_schema(EXTRACTION_RESPONSE_SCHEMA)
        kwargs["response_format"] = None
    elif provider == "lmstudio":
        kwargs["response_format"] = None
    else:  # openai / legacy
        kwargs["response_format"] = {"type": "json_object"}
    # Temperature intentionally omitted: luna|low rejects temperature != 1, and
    # extraction does not need low-temperature determinism.
    return kwargs


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an integer too large for a float
        return False


def _fact_shape_ok(raw: Any) -> bool:
    if not isinstance(raw, Mapping):
        return False
    if not all(isinstance(raw.get(key), str) for key in ("npc", "kind", "oneLine")):
        return False
    label = raw.get("objectLabel")
    return label is None or isinstance(label, str)


def reply_shape_problem(payload: Mapping[str, Any]) -> Optional[str]:
    """#2307: the first field of a decoded reply whose shape the game cannot use,
    else None. Typed checks only, before any field is read for storage.

    The headline must be non-blank text. A field the game reads that is present
    and not null must have the extraction shape: text for canonicalSummary, a
    finite number for intensity, a list of text for entityTags, and a list of
    facts each with text npc, kind and oneLine and an objectLabel that is text
    or null. A missing or null optional field keeps its default and a key the
    game does not read is ignored, as before. Which facts are kept (a present
    companion, a listed kind, a non-blank line) is still decided below."""
    headline = payload.get("headline")
    if not isinstance(headline, str) or not headline.strip():
        return "headline"
    summary = payload.get("canonicalSummary")
    if summary is not None and not isinstance(summary, str):
        return "canonicalSummary"
    intensity = payload.get("intensity")
    if intensity is not None and not _finite_number(intensity):
        return "intensity"
    tags = payload.get("entityTags")
    if tags is not None and (not isinstance(tags, list) or not all(isinstance(t, str) for t in tags)):
        return "entityTags"
    facts = payload.get("salientFacts")
    if facts is not None and (not isinstance(facts, list) or not all(_fact_shape_ok(f) for f in facts)):
        return "salientFacts"
    return None


def extract_episode(
    scene_text: str,
    present_companions: Sequence[Mapping[str, str]],
    *,
    player_name: str = "",
    provider: Optional[str] = None,
    completion_fn: Callable[..., Any] = api_client.create_completion,
    capture_fn: Callable[..., Any] = None,
    advisory_scope: Any = None,
    call_authority_check: Optional[Callable[[], bool]] = None,
) -> Optional[Dict[str, Any]]:
    """Extract canonical-episode content from a scene. Returns commit-ready kwargs
    (minus coordinates) or None on failure. present_companions: [{'name','id'}, ...].
    """
    if not scene_text.strip() or not present_companions:
        return None
    prov = provider or model_config.get_provider()
    config = model_config.resolve_callsite_config(TASK_ID, prov)
    names = [c["name"] for c in present_companions if c.get("name")]
    name_to_id = {c["name"]: c.get("id") for c in present_companions if c.get("name")}
    name_to_id_ci = {c["name"].casefold(): c.get("id") for c in present_companions if c.get("name")}

    messages = _build_messages(scene_text, names, player_name)
    capture = capture_fn or (lambda task_id, fn, **kw: fn(**kw))

    try:
        response = capture(
            TASK_ID,
            completion_fn,
            _request_provider=prov,
            _live_selected="advisory" if advisory_scope is not None else None,
            _detached_scope=advisory_scope,
            # #2305: a parent-only check the transport observes; never sent.
            **({"_live_authority_check": call_authority_check}
               if call_authority_check is not None else {}),
            messages=messages,
            **_completion_kwargs(prov, config),
        )
        payload = json.loads(response.choices[0].message.content or "{}")
    except (LiveProviderSuperseded, InvocationSupersededError):
        raise
    except Exception as error:  # noqa: BLE001 - fail-open by design
        record_store_health("episode_extraction_failed", detail=str(error))
        return None
    if not isinstance(payload, Mapping):
        record_store_health("episode_extraction_invalid", detail="response is not an object")
        return None
    # #2307: a reply of the wrong shape is a failed extraction: nothing of it
    # is stored and the caller goes on without this memory.
    problem = reply_shape_problem(payload)
    if problem is not None:
        record_store_health("episode_extraction_invalid", detail="unusable field: %s" % problem)
        return None

    # Reconcile by code: keep only facts for PRESENT companions, map name -> id.
    facts: List[Dict[str, Any]] = []
    for raw in payload.get("salientFacts", []) or []:
        if not isinstance(raw, Mapping):
            continue
        npc = (raw.get("npc") or "").strip()
        kind = raw.get("kind")
        one_line = (raw.get("oneLine") or "").strip()
        actor_id = name_to_id.get(npc) or name_to_id_ci.get(npc.casefold())
        if actor_id is None or kind not in VALID_SALIENT_KINDS or not one_line:
            continue  # absent/mentioned companion, or malformed -> drop (present-guard)
        fact: Dict[str, Any] = {
            "kind": kind,
            "subject": {"label": npc, "id": actor_id},
            "oneLine": one_line,
        }
        obj_label = (raw.get("objectLabel") or "").strip()
        if obj_label:
            fact["object"] = {"label": obj_label}
        facts.append(fact)

    witness_ids = [c["id"] for c in present_companions if c.get("id")]
    return {
        "headline": (payload.get("headline") or "").strip(),
        "canonical_summary": (payload.get("canonicalSummary") or "").strip(),
        "salient_facts": facts,
        "entity_tags": [str(t).strip() for t in (payload.get("entityTags") or []) if str(t).strip()],
        "witness_ids": witness_ids,
        "intensity": payload.get("intensity", 0.0),
        "prompt_version": PROMPT_VERSION,
    }
