# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0

"""What a module build is built on, taken once when it starts (#2018).

A build reads the provider, the story-first arm, the names of the people in
the party, the party's level and, on Local/Custom, the endpoint's URL and
model through the readers below. Inside a build they return the values taken
at its start, so a setting changed while the build runs applies to the next
build; outside a build they return the live value, as before. A credential
stays paired with the endpoint it was configured for: the Local/Custom key
is taken with its URL and model, held in memory only.

Not frozen, on purpose: the game files the stitcher and publication read
(world_registry.json, party_tracker.json), the OpenAI and Gemini keys (their
endpoints never change), and the learned Local/Custom rate (only a waiting
deadline). The DM_* profiles are fixed tables, selected by the frozen
provider.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass(frozen=True)
class BuildInputs:
    provider: str
    story_first: bool
    party_names: tuple
    party_level: int = 1
    local_base_url: str = None
    local_model: str = None
    # In memory only: never in a repr, log, record or message.
    local_api_key: str = field(default=None, repr=False)


_current = ContextVar("neq_build_inputs", default=None)


def _live_party_names():
    """One name for each person who is in the party now: the heroes and their
    companions, by the name on the sheet where it can be read. [] without a party."""
    from utils.encoding_utils import safe_json_load
    from utils.module_path_manager import ModulePathManager

    try:
        tracker = safe_json_load("party_tracker.json") or {}
        rows = [*(tracker.get("partyMembers") or []), *(tracker.get("partyNPCs") or [])]
        sheets = ModulePathManager((tracker.get("module") or "").replace(" ", "_") or None)
    except Exception:
        return []
    names = {}
    for row in rows:
        name = row.get("name") if isinstance(row, dict) else row
        if not isinstance(name, str) or not name.strip():
            continue
        try:
            sheet = safe_json_load(sheets.get_character_path(name))
        except Exception:
            sheet = None
        written = sheet.get("name") if isinstance(sheet, dict) else None
        name = (written if isinstance(written, str) and written.strip() else name).strip()
        names.setdefault(name.casefold(), name)
    return list(names.values())


def _live_story_first():
    from core.generators.story_first.settings import story_first_enabled

    return story_first_enabled()


def _live_party_level():
    """The level that fights use; 1 without a party."""
    from core.generators.combat_builder import _get_party_level

    level = _get_party_level()
    return min(max(level, 1), 20) if type(level) is int else 1


def take_build_inputs():
    import model_config

    provider = model_config.get_provider()
    base_url = model = api_key = None
    if provider == "lmstudio":
        endpoint = model_config.get_local_endpoint()
        base_url, model = endpoint.get("base_url"), endpoint.get("model")
        api_key = endpoint.get("api_key")
    return BuildInputs(
        provider=provider,
        story_first=_live_story_first(),
        party_names=tuple(_live_party_names()),
        party_level=_live_party_level(),
        local_base_url=base_url,
        local_model=model,
        local_api_key=api_key,
    )


@contextmanager
def build_inputs(preset=None):
    """Take the inputs at a build's start; a nested build keeps the outer ones.
    ``preset``: inputs already taken (#2021: by the turn that starts a job)."""
    current = _current.get()
    if current is not None:
        yield current
        return
    token = _current.set(preset if preset is not None else take_build_inputs())
    try:
        yield _current.get()
    finally:
        _current.reset(token)


def current_build_inputs():
    return _current.get()


def build_provider():
    inputs = _current.get()
    if inputs is not None:
        return inputs.provider
    import model_config

    return model_config.get_provider()


def build_story_first():
    inputs = _current.get()
    return inputs.story_first if inputs is not None else _live_story_first()


def build_party_names():
    """Who is in the party: nobody else in a new adventure bears one of these names,
    and the numbers of its creatures are for so many."""
    inputs = _current.get()
    if inputs is not None:
        return list(inputs.party_names)
    return _live_party_names()


def build_levels():
    """(lowest, highest) level of an adventure for which nobody names a level: it
    starts at the party's own. One above would meet the game's own warning that
    the place is beyond them."""
    inputs = _current.get()
    level = inputs.party_level if inputs is not None else _live_party_level()
    return level, min(level + 2, 20)


def build_levels_line():
    """What a page with a field for the wish says about the level."""
    low, high = build_levels()
    made_for = f"levels {low} to {high}" if low < high else f"level {low}"
    return f"This adventure will be made for {made_for}. If you want another level, name it in the text above."


def request_local_endpoint():
    """The Local/Custom endpoint for one request: live, or inside a build that
    started on Local/Custom the URL, model and key it started with."""
    inputs = _current.get()
    if inputs is not None and inputs.provider == "lmstudio":
        return {"base_url": inputs.local_base_url, "api_key": inputs.local_api_key,
                "model": inputs.local_model}
    import model_config

    return model_config.get_local_endpoint()
