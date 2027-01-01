# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
"""Level-up as tables + engine + one conversation (L1).

The SRD tables (core/leveling/tables.py) settle everything that is not a choice;
the engine (core/nql/leveling.py) applies the growth; ONE model callsite, T121,
talks to the player about the choices the level actually opens and nothing else.
Code validates every choice against the tables and the spell repository, so
there is no model validator and no specialist round. A player who says "you
decide" gets fitting defaults in one turn; a player who steers gets one turn
per exchange. Companions run the same agent autonomously with bounded correction.

Public surface is the one main.py drives: start(), handle_input(text),
is_complete, success, summary, conversation, commit_guard.
"""
import copy
import json
import os
from contextlib import contextmanager, nullcontext
from typing import Any, Dict, List, Optional, Tuple

from core.ai import api_client
from core.leveling import choices as srd_choices
from core.leveling import tables
from core.managers.level_up_manager import LevelUpTurn, _level_up_commit_guard
from core.nql import leveling as nql_leveling
from utils.capture.live_provider_call import LiveProviderCompletedError, get_live_turn_scope
from utils.capture.multi_model_capture import capture_and_fanout, register_callsite
from utils.enhanced_logger import debug, error, info, warning
from utils.provider_errors import classify_provider_error, provider_refusal_line
from utils.file_operations import safe_read_json
from utils.module_path_manager import ModulePathManager

register_callsite("T121", "core/managers/level_up_session.py", 0)

_PROMPT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "prompts", "leveling", "level_up_agent.txt")
_MAX_CORRECTIONS_PER_TURN = 2
_MAX_AGENT_FAILURES = 3
_MAX_UNSETTLED_TURNS = 3
_REFUSED_PLAYER = (". Nothing is on the sheet yet. Tell the player and ask for their choice; "
                   "choose yourself only if they left it to you.")
_ANSWER_AGAIN = ". Answer again with valid choices."
_THE_PLAYERS_SPELLS = ("Give only the spells that the player named, kept or left to you, even when that is fewer than "
                       "the count: the rules then see to the rest. If the player named or kept spells, a \"yes\" or "
                       "\"go on\" does not ask you to add one.")
_SCHEDULED_SCENE_INSTRUCTION = (
    '- For a companion packet with "scene", call the growth advancement or advancing and ground it in the '
    'scene when available. Others may notice and a friend may remark. Omit level numbers and experience '
    'unless the player asks. Narrate in the third person as the DM, never as the one choosing. '
    'Keep the sentence about this companion alone.\n'
)


class _ScheduledTargetChanged(Exception):
    """The target is no longer the same eligible companion."""


def _pick_names(value: Any) -> List[str]:
    return value if isinstance(value, list) else [value]


def _plain_pick(cid: str, value: Any) -> str:
    """A pick as the player reads it before the sheet is written: names, no data."""
    if isinstance(value, dict):
        words = [" ".join(str(value[key]) for key in ("feat", "method", "roll") if value.get(key))]
        rises = value.get("asi") if isinstance(value.get("asi"), dict) else {}  # unchecked beside a feat without one
        words += [f"{str(ability).capitalize()} {rise:+d}" for ability, rise in rises.items() if type(rise) is int]
    else:
        words = _pick_names(value)
    label = cid.removesuffix("_owed").replace("_", " ").capitalize()
    return f"{label}: {', '.join(word for word in words if word) or 'none'}."


# What a character did with the picks of a choice, by the choice's SRD name or its kind; {s} is the plural.
_PICK_WORDS = {
    "fighting_style": "learned the fighting style{s} {names}",
    "expertise": "gained expertise in {names}",
    "skill": "gained proficiency in {names}",
    "Eldritch Invocations": "learned the invocation{s} {names}",
    "Metamagic": "learned the Metamagic option{s} {names}",
    "Languages": "learned the language{s} {names}",
    "Wild Shape Known Forms": "learned the Wild Shape form{s} {names}",
    "Spellbook": "added {names} to the spellbook",
}


def _listed(words: List[Any]) -> str:
    """Names as a sentence lists them (A, B and C), with a straight apostrophe as in every line here.
    A name that holds an "and" itself (Detect Evil and Good) puts a comma before the last one."""
    words = [str(word).replace("\u2019", "'") for word in words]
    last = ", and " if any(" and " in word for word in words) else " and "
    return last.join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _always_prepared_line(names: List[str]) -> str:
    # ASCII, as every line of this conversation is ("Hunter's Mark" is stored with a curly apostrophe).
    listed = " and ".join(name.replace("\u2019", "'") for name in names)
    return f"{listed} {'is' if len(names) == 1 else 'are'} always prepared and {'does' if len(names) == 1 else 'do'} not count"


def _species_changes(sheet: Dict[str, Any], changes: Dict[str, Any],
                     grants: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[str]]:
    """The sheet changes for gained species grants (#1292). A spell joins its level's list (and the
    prepared list when the sheet keeps one); a racialTraits entry records its ability and its free
    cast. A trait joins racialTraits with its text. The per-spell ability and the use count are text:
    no char_schema field holds them (NEQ-SCHEMA-01). Use the saved or staged spellcasting block."""
    out: Dict[str, Any] = {}
    names: List[str] = []
    traits = list(sheet.get("racialTraits") or [])
    known = {t.get("name") for t in traits if isinstance(t, dict)}
    stored = sheet.get("spellcasting") if isinstance(sheet.get("spellcasting"), dict) else None
    pending = changes.get("spellcasting")
    casting = dict(pending or {})
    existing_lists = {**((stored or {}).get("spells") or {}), **(casting.get("spells") or {})}
    lists = copy.deepcopy(existing_lists)
    existing_prepared = casting.get("preparedSpells", (stored or {}).get("preparedSpells"))
    prepared = copy.deepcopy(existing_prepared)
    for grant in grants:
        if grant["kind"] == "spell":
            if stored is None and pending is None:
                warning(f"LEVEL-UP: species spell {grant['name']} not added: the sheet has no spellcasting block",
                        category="level_up")
                continue
            slot = srd_choices.spell_bucket(grant["level"])
            names_at_level = list(lists.get(slot) or [])
            srd_choices.append_spell(names_at_level, grant["name"])
            lists[slot] = names_at_level
            if isinstance(prepared, list):
                srd_choices.append_spell(prepared, grant["name"])
            entry = {"name": "%s (%s)" % (grant["name"], grant["source"]),
                     "description": ("Always prepared. Cast it once without a spell slot and regain that use when "
                                     "you finish a Long Rest; it can also be cast with spell slots of its level. "
                                     "Spellcasting ability: %s." % (grant.get("ability") or "not recorded")),
                     "source": grant["source"]}
        else:
            entry = {"name": grant["name"], "description": grant.get("text") or "", "source": grant["source"]}
        if entry["name"] not in known:
            traits.append(entry)
            known.add(entry["name"])
            names.append(entry["name"])
    if names:
        out["racialTraits"] = traits
    if lists != existing_lists:
        casting["spells"] = lists
    if prepared != existing_prepared:
        casting["preparedSpells"] = prepared
    if casting != (pending or {}):
        out["spellcasting"] = casting
    return out, names


class LevelUpSession:
    def __init__(self, character_name, current_level, new_level, *, accepted_history=None, player_input=None,
                 scheduled_scene=None, scheduled_target_is_current=None):
        self.character_name = character_name
        self.current_level = current_level
        self.requested_level = new_level
        self.conversation: List[Dict[str, str]] = []
        self.is_complete = False
        self.success = False
        self.summary = ""
        self._entry_input = player_input
        self._accepted_history = accepted_history or []
        self._scope = None
        self._sheet: Optional[Dict[str, Any]] = None
        self._loaded: Optional[Dict[str, Any]] = None  # the sheet as read; the commit expects it on disk
        self._path: Optional[str] = None
        self._settled: Optional[tables.Settled] = None
        self._choices: Dict[str, Any] = {}
        self._features_text: Dict[str, str] = {}
        self._spells = srd_choices.spells()
        self._gift_spells: Optional[List[Dict[str, Any]]] = None
        self._short: Optional[List[str]] = None  # the last answer's prepared list, when it is only too short
        self._short_told = False  # the player's guide has been told once that spells are missing
        self._last_turn: Optional[LevelUpTurn] = None
        self.is_player = False
        self._failures = 0
        self._unsettled_turns = 0  # player turns in a row that ended without a settled answer
        self._refusal_text = None  # #442: an account refusal's line ends the session
        self._committed = False
        self._scheduled_scene = scheduled_scene
        self._scheduled_target_is_current = scheduled_target_is_current

    @property
    def committed_companion_id(self):
        if self._committed and not self.is_player:
            from core.nql.genesis import character_id

            return character_id(self._loaded)
        return None

    @property
    def provider_refused(self):
        return self._refusal_text is not None

    # ---- surface -------------------------------------------------------------
    @contextmanager
    def commit_guard(self):
        with _level_up_commit_guard(self._scope):
            if self._scheduled_scene is not None:
                from utils.transient_filesystem import raise_if_save_stopped
                from web.shared_state import raise_if_launcher_shutdown

                raise_if_launcher_shutdown()
                raise_if_save_stopped()
            yield

    @contextmanager
    def _scheduled_sheet_guard(self):
        with self.commit_guard():
            if not self._scheduled_target_is_current():
                raise _ScheduledTargetChanged()
            yield

    def start(self) -> LevelUpTurn:
        return self._guarded(self._start)

    def handle_input(self, user_input) -> LevelUpTurn:
        return self._guarded(lambda: self._handle_input(user_input))

    def _guarded(self, step) -> LevelUpTurn:
        """One level-up step. An unexpected error ends this level-up as a narrated
        line instead of ending the game loop (#539); supersession and a read-only
        save stop go through as before (#654)."""
        from core.combat.invocation import InvocationSupersededError
        from utils.capture.live_provider_call import LiveProviderSuperseded
        from utils.transient_filesystem import ReadOnlySaveStop
        try:
            return step()
        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
            raise
        except _ScheduledTargetChanged:
            return self._not_applied()
        except Exception as exc:
            error(f"LEVEL-UP: {self.character_name} step failed: {exc}", exception=exc, category="level_up")
            if self._committed:
                if self._scheduled_scene is not None:
                    return self._terminal("complete", "")
                return self._terminal("complete", f"{self.character_name} is now level "
                                      f"{self._settled.new_level}; the summary could not be built.")
            return self._not_applied()

    def _not_applied(self) -> LevelUpTurn:
        return self._terminal("not_applied", "Your level-up has not been applied: the rules could not "
                              f"read part of {self.character_name}'s sheet. Nothing changed; the game "
                              "goes on, and the level-up can be asked for again.")

    def _start(self) -> LevelUpTurn:
        self._scope = get_live_turn_scope()
        if self._scheduled_scene is not None:
            with self.commit_guard():
                pass
        party = safe_read_json("party_tracker.json") or {}
        module_name = str(party.get("module", "")).replace(" ", "_")
        from updates.update_character_info import normalize_character_name

        self._path = ModulePathManager(module_name).get_character_path(normalize_character_name(self.character_name))
        self._sheet = safe_read_json(self._path)
        if not self._sheet:
            self.is_player = any(normalize_character_name(name) == normalize_character_name(self.character_name)
                                 for name in party.get("partyMembers") or [])
            return self._terminal("not_applied", f"Your level-up has not been applied: no sheet for {self.character_name}.")
        self.is_player = self._sheet.get("character_type") == "player"
        if self._scheduled_target_is_current is not None and not self._scheduled_target_is_current():
            return self._not_applied()
        # The sheet as loaded is what the commit expects on disk. A legacy feature
        # name the SRD tables miss is named once by T125 (typed srd_name) before
        # the level is settled; the names ride in this level-up's commit (V4).
        self._loaded = self._sheet
        from core.leveling import feature_names
        named = feature_names.name_features(self._sheet, scope=self._scope,
                                            live_selected="advisory" if self._scope is not None else None)
        if named.error:
            # #1229: an account refusal at T125 ends on its account line, as T121's does.
            self._refusal_text = named.refusal
            return self._terminal("not_applied", named.refusal or (
                                  "Your level-up has not been applied: the rules could not read "
                                  f"{self.character_name}'s older feature names. Nothing changed; ask to level up "
                                  "again later."))
        self._sheet = named.sheet
        check = tables.eligibility(self._sheet, self.requested_level)
        if not check.ok:
            return self._terminal("not_applied", f"Your level-up has not been applied: {check.reason}.")
        self._settled = tables.settle(self._sheet, check.new_level)
        opening = self._entry_input if isinstance(self._entry_input, str) and self._entry_input.strip() else None
        if opening:
            self.conversation.append({"role": "user", "content": opening})
        return self._turn()

    def _handle_input(self, user_input) -> LevelUpTurn:
        self.conversation.append({"role": "user", "content": str(user_input)})
        return self._turn()

    # ---- one agent turn ---------------------------------------------------------
    def _turn(self) -> LevelUpTurn:
        corrections: List[str] = []
        refused: List[str] = []  # the choices whose pick the rules refused in this turn
        turned_down: List[str] = []  # those of the last answer
        short: Optional[Dict[str, Any]] = None  # this turn's last prepared list that is only too short
        for _ in range(_MAX_CORRECTIONS_PER_TURN + 1):
            with self.commit_guard():
                pass
            answer = self._ask_agent(corrections, bool(turned_down))
            if answer is None and self._refusal_text and short and not self.is_player:
                break
            if answer is None and self._refusal_text:
                # #442: retrying cannot help an account refusal.
                return self._terminal("not_applied", self._refusal_text)
            if answer is None:
                if not self.is_player:
                    continue
                self._failures += 1
                if self._failures >= _MAX_AGENT_FAILURES:
                    return self._terminal("not_applied", "Your level-up has not been applied: the level-up guide could "
                                          "not be reached. Nothing changed; ask to level up again later.")
                return self._interview("I could not reach the level-up rules just now. Say 'retry' to try again.")
            self._failures = 0
            if answer.get("abort") is True:
                return self._terminal("not_applied", (str(answer.get("narration") or "").strip() or
                                      "Understood, we will leave the level-up for later.") +
                                      " Your level-up has not been applied; nothing on your sheet changed.")
            choices = answer.get("choices")
            features = answer.get("features")
            raw_narration = answer.get("narration")
            if not self.is_player and (not isinstance(choices, (dict, type(None)))
                                       or not isinstance(features, (dict, type(None)))):
                continue
            if self._scheduled_scene is not None and (
                not isinstance(raw_narration, str) or not raw_narration.strip()
            ):
                continue
            problems, turned_down = self._take_choices(choices or {})
            refused.extend(cid for cid in turned_down if cid not in refused)
            for name, text in (features or {}).items():
                if isinstance(text, str) and text.strip():
                    self._features_text[str(name)] = text.strip()
            narration = str(raw_narration or "").strip()
            if self._short is not None:
                asked = short is not None or self._short_told
                short = {"prepared_spells": self._short, "narration": narration}
                self._short_told = self.is_player
                if asked and len(problems) == 1:
                    # The guide was told, and only this list is still too short: a companion's is taken; a
                    # player's becomes the proposal when it is the last open choice; else the guide is
                    # asking the player for the rest.
                    problems = []
                    others = [c for c in self._effective_points() if c["id"] != "prepared_spells"]
                    if not self.is_player or (answer.get("done") is True
                                              and all(c["id"] in self._choices for c in others)):
                        self._choices["prepared_spells"] = self._short
            if problems:
                corrections = problems
                continue
            if answer.get("done") is True and self._all_settled():
                if self.is_player and refused:
                    return self._propose(narration, refused)
                turn = self._commit(narration)
                if self.is_player or turn.kind != "interview":
                    return turn
                continue
            missing = [c["id"] for c in self._effective_points() if c["id"] not in self._choices]
            if answer.get("done") is True and missing:
                corrections, turned_down = [f"not done: these choices are still open: {', '.join(missing)}"], []
                continue
            if self.is_player:
                self._unsettled_turns = 0
                return self._interview(narration or "What would you like to do?")
        if not self.is_player:
            if short:
                # Every new level is worth more than a full list: never drop it for this alone.
                self._choices.setdefault("prepared_spells", short["prepared_spells"])
                if self._all_settled():
                    turn = self._commit(short["narration"])
                    if turn.kind != "interview":
                        self._refusal_text = None  # the level is there; the next call tells of the account
                        return turn
            return self._terminal("not_applied", self._refusal_text or "")
        return self._unsettled("I could not settle your choices from that; tell me plainly what you pick, "
                               "or say 'you decide' and I will choose for you.")

    def _propose(self, narration: str, refused: List[str]) -> LevelUpTurn:
        """The guide closed the level-up in a turn in which the rules refused a pick. What stands in its
        place is the guide's own choice, so the player sees it and answers before anything is written."""
        picks = [_plain_pick(cid, self._choices[cid]) for cid in refused if cid in self._choices]
        point = next((c for c in self._settled.choice_points if c["id"] == "prepared_spells"), None)
        if point and "prepared_spells" in refused and "prepared_spells" in self._choices:
            chosen, need = len(self._choices["prepared_spells"]), self._prepared_need(point)
            picks += [f"{chosen} of {need} chosen."] if chosen < need else []
        text = " ".join(part for part in [narration, *picks, "Nothing is on your sheet yet. Say yes, or tell me "
                                          "what you want instead."] if part)
        # The guide reads what the player read, so a plain "yes" has something to answer.
        self.conversation[-1] = {"role": "assistant", "content": json.dumps({"narration": text, "actions": []})}
        return self._unsettled(text)

    def _unsettled(self, narration: str) -> LevelUpTurn:
        """Keep the talk open, but not for ever: after some such turns in a row it ends with nothing written."""
        self._unsettled_turns += 1
        if self._unsettled_turns >= _MAX_UNSETTLED_TURNS:
            return self._terminal("not_applied", "Your level-up has not been applied: I could not settle your "
                                  "choices. Nothing changed; ask to level up again later.")
        return self._interview(narration)

    def _ask_agent(self, corrections: List[str], pick_refused: bool = False) -> Optional[Dict[str, Any]]:
        from core.combat.invocation import InvocationSupersededError
        from model_config import MODEL_PROVIDER, resolve_callsite_config
        from utils.capture.live_provider_call import LiveProviderSuperseded
        from utils.transient_filesystem import ReadOnlySaveStop

        with open(_PROMPT, "r", encoding="utf-8") as handle:
            system = handle.read()
        packet = self._packet()
        if self._scheduled_scene is not None:
            system += _SCHEDULED_SCENE_INSTRUCTION
            packet["scene"] = self._scheduled_scene
        messages = [{"role": "system", "content": system},
                    {"role": "system", "content": "LEVEL-UP PACKET\n" + json.dumps(packet, ensure_ascii=True)}]
        messages.extend(self.conversation[-12:])
        if corrections:
            messages.append({"role": "system", "content": "The rules refused part of your last answer: "
                             + "; ".join(corrections)
                             + (_REFUSED_PLAYER if self.is_player and pick_refused else _ANSWER_AGAIN)})
        cfg = resolve_callsite_config("T121", MODEL_PROVIDER, 0)
        try:
            response = capture_and_fanout(
                "T121", api_client.create_completion, _live_selected="required", _detached_scope=self._scope,
                _request_provider=MODEL_PROVIDER, messages=messages, model=cfg["model"], temperature=0.7,
                response_format={"type": "json_object"},
                **{k: v for k, v in cfg.items() if k != "model"})
            raw = response.choices[0].message.content
        except (LiveProviderSuperseded, InvocationSupersededError, ReadOnlySaveStop):
            raise
        except Exception as exc:  # transport already reissued; a completed failure ends this turn
            error(f"LEVEL-UP: agent call failed: {exc}", category="level_up")
            if isinstance(exc, LiveProviderCompletedError):
                refusal = classify_provider_error(exc)
                self._refusal_text = provider_refusal_line(refusal, "level_up")
            return None
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            debug(f"LEVEL-UP: agent answer was not JSON: {str(raw)[:200]}", category="level_up")
            return {"narration": "", "choices": {}, "done": False}
        if not self.is_player and not isinstance(parsed, dict):
            return None
        self.conversation.append({"role": "assistant", "content": json.dumps({"narration": parsed.get("narration", ""), "actions": []})})
        return parsed if isinstance(parsed, dict) else {}

    # ---- packet ------------------------------------------------------------------
    def _packet(self) -> Dict[str, Any]:
        s, sheet = self._settled, self._sheet
        casting = sheet.get("spellcasting") if isinstance(sheet.get("spellcasting"), dict) else {}
        points = []
        gifts: List[Dict[str, Any]] = []
        for point in self._effective_points():
            p = {k: v for k, v in point.items()
                 if k not in ("source", "subclass", "spell_grant", "spell_grant_order")}
            if point.get("source"):
                p["options"] = self._spell_options(point)
            if point["kind"] == "prepared_spells":
                gifts = self._gifts()
            if point["id"] in self._choices:
                p["settled"] = self._choices[point["id"]]
            if point["kind"] == "prepared_spells" and self.is_player:
                p["hand_in"] = _THE_PLAYERS_SPELLS
            points.append(p)
        return {
            "mode": "player" if self.is_player else "companion",
            "character": {
                "name": sheet.get("name"), "class": sheet.get("class"), "subclass": s.subclass,
                "race": sheet.get("race"), "level": s.new_level - 1, "new_level": s.new_level,
                "abilities": sheet.get("abilities"), "feats": sheet.get("feats"),
                "features": [f.get("name") for f in sheet.get("classFeatures") or [] if isinstance(f, dict)],
                "cantrips": (casting.get("spells") or {}).get("cantrips"),
                "prepared_spells": self._split_gifts(casting.get("preparedSpells"), gifts)[0],
                "known_spells": {k: self._split_gifts(v, gifts)[0] for k, v in (casting.get("spells") or {}).items()
                                 if k != "cantrips"},
                **({"always_prepared": _always_prepared_line([gift["name"] for gift in gifts]) + "."} if gifts else {}),
            },
            "settled_by_the_rules": {
                "proficiency_bonus": s.proficiency_bonus, "hit_die": f"d{s.hit_die}", "fixed_hp_gain": s.hp_gain_fixed,
                "new_features": s.features, "spell_slots_max": {k: v for k, v in s.slot_targets.items() if v},
                "pools": {k: v.max for k, v in s.pools.items()}, "cantrips_known": s.spell_counts["cantrips"],
                "prepared_spells": s.spell_counts["prepared"],
            },
            "choice_points": points,
        }

    def _known_cantrips(self):
        return ((self._sheet.get("spellcasting") or {}).get("spells") or {}).get("cantrips") or []

    def _spell_options(self, point: Dict[str, Any]) -> List[str]:
        cls = self._settled.cls
        if point["kind"] == "cantrips":
            level_ok = lambda lvl: lvl == 0
            seen = {self._spells.get(n.strip().lower(), {}).get("name") for n in self._known_cantrips()}
        else:
            top = max([int(k[5:]) for k, v in self._settled.slot_targets.items() if v] or [0])
            level_ok = lambda lvl: 1 <= lvl <= top
            seen = {gift["name"] for gift in self._gifts()}
        out = []
        for entry in self._spells.values():
            name = entry.get("name")
            if name in seen or not level_ok(int(entry.get("level", -1))):
                continue
            if cls.capitalize() not in (entry.get("classes") or []):
                continue
            seen.add(name)
            out.append(f"{name} ({entry.get('level')})")
        return sorted(out)

    # ---- spells that are always prepared ---------------------------------------------
    def _gifts(self) -> List[Dict[str, Any]]:
        """The spells this character always has prepared from a feat, the class or the species."""
        if self._gift_spells is None:
            from core.leveling.creation_picks import creation_picks, recover_feat_spell_bindings
            sheet, picks = copy.deepcopy(self._sheet), None
            if self._path:
                recover_feat_spell_bindings(sheet, self._path)  # a sheet saved before feats carried their spells
                picks = creation_picks(self._path)
            self._gift_spells = srd_choices.always_prepared_spells(
                sheet, self._settled.cls, self._settled.new_level, picks)
        return self._gift_spells

    @staticmethod
    def _split_gifts(names: Any, gifts: List[Dict[str, Any]]) -> Tuple[Any, List[Dict[str, Any]]]:
        """(the list without the always prepared spells, those of them that stood in it)"""
        if not gifts or not isinstance(names, list):
            return names, []
        keys = [srd_choices.spell_key(name) if isinstance(name, str) else None for name in names]
        kept = [name for name, key in zip(names, keys) if all(gift["key"] != key for gift in gifts)]
        return kept, [gift for gift in gifts if gift["key"] in keys]

    # ---- validation ----------------------------------------------------------------
    @staticmethod
    def _grant_point(point: Dict[str, Any], accepted: Dict[str, Any]) -> Dict[str, Any]:
        used = {srd_choices.spell_key(name) for cid, value in accepted.items() if cid != point["id"]
                for name in _pick_names(value)}
        options = [name for name in point["options"] if srd_choices.spell_key(name) not in used]
        return dict(point, options=options, count=min(point["count"], len(options)))

    def _effective_points(self) -> List[Dict[str, Any]]:
        raw = self._settled.choice_points
        accepted = {p["id"]: self._choices[p["id"]] for p in raw
                    if p.get("spell_grant") and p["id"] in self._choices}
        points = []
        for point in raw:
            if point.get("spell_grant"):
                point = self._grant_point(point, accepted)
                if not point["count"]:
                    continue
            if not srd_choices.empty_required(point):
                points.append(point)
        return points

    def _stage_grants(self, points: List[Dict[str, Any]], draft: Dict[str, Any]
                      ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """Release requested replacements together, then validate narrow grants first."""
        # Subclass regeneration can move a point in the interview packet.
        ranked = sorted(points, key=lambda point: (len(point["options"]), point["spell_grant_order"]))
        held = {p["id"]: self._choices[p["id"]] for p in ranked if p["id"] in self._choices}
        proposed = {p["id"]: draft[p["id"]] for p in ranked if p["id"] in draft}
        problems = {}
        while True:
            accepted = {cid: value for cid, value in held.items() if cid not in proposed}
            for point in ranked:
                cid = point["id"]
                if cid not in proposed:
                    continue
                effective = self._grant_point(point, accepted)
                if effective["count"]:
                    ok, why = self._check_choice(effective, proposed[cid])
                    if ok:
                        accepted[cid] = proposed[cid]
                        continue
                    problems[cid] = f"{cid}: {why}"
                else:
                    problems[cid] = f"{cid!r} is not a choice this level opens"
                # Recheck the batch with the rejected proposal's prior answer restored.
                del proposed[cid]
                break
            else:
                break
        while True:
            # A release can raise another point's required count. Clear its short answer.
            invalid = []
            for point in ranked:
                cid = point["id"]
                if cid in accepted:
                    effective = self._grant_point(point, accepted)
                    if not effective["count"] or not self._check_choice(effective, accepted[cid])[0]:
                        invalid.append(cid)
            if not invalid:
                return accepted, problems
            for cid in invalid:
                del accepted[cid]

    def _take_choices(self, choices: Dict[str, Any]) -> Tuple[List[str], List[str]]:
        """Record the valid picks. Returns (corrections for the guide, the ids whose pick was refused);
        an id this level does not open is corrected, but no pick of the player's was refused."""
        problems: List[str] = []
        refused: List[str] = []
        self._short = None
        by_id = {c["id"]: c for c in self._settled.choice_points}
        subclass_point = by_id.get("subclass")
        subclass = choices.get("subclass")
        # Open the subclass choices first, then record answers in reply order.
        if (subclass_point and subclass != self._settled.subclass
                and self._check_choice(subclass_point, subclass)[0]):
            self._set_subclass(subclass)
            by_id = {c["id"]: c for c in self._settled.choice_points}
        grants = [point for point in by_id.values() if point.get("spell_grant")]
        staged, grant_problems = self._stage_grants(grants, choices)
        grant_ids = {point["id"] for point in grants}
        for cid in grant_ids & self._choices.keys():
            if cid in staged:
                self._choices[cid] = staged[cid]
            else:
                del self._choices[cid]
        by_id = {p["id"]: p for p in self._effective_points()}
        for cid, value in choices.items():
            if cid in grant_ids:
                if cid in grant_problems:
                    problems.append(grant_problems[cid])
                    refused.append(cid)
                elif cid in staged:
                    self._choices[cid] = staged[cid]
                continue
            point = by_id.get(cid)
            if point is None:
                problems.append(f"{cid!r} is not a choice this level opens")
                continue
            gifts: List[Dict[str, Any]] = []
            if point["kind"] == "prepared_spells":
                value, gifts = self._split_gifts(value, self._gifts())
            ok, why = self._check_choice(point, value)
            if ok and point["kind"] == "prepared_spells":
                why = self._too_few(point, value, gifts)
                if why:
                    ok, self._short = False, value
            if ok:
                self._choices[cid] = value
            else:
                problems.append(f"{cid}: {why}")
                refused.append(cid)
        return problems, refused

    def _set_subclass(self, subclass: str) -> None:
        s = self._settled
        s.subclass = subclass
        s.features = tables.features_for(s.cls, subclass, s.new_level)
        for point in s.choice_points:
            if point.get("subclass"):
                self._choices.pop(point["id"], None)
        points = [point for point in s.choice_points if not point.get("subclass")]
        after_subclass = next(i for i, point in enumerate(points) if point["kind"] == "subclass") + 1
        projected = dict(self._sheet, subclass=subclass)
        own_points = []
        for point in srd_choices.data_choice_points(projected, s.cls, s.new_level):
            if not point.get("subclass"):
                continue
            if point["kind"] == "skill" and point["id"] == "bonus_proficiencies":
                point["count"] = min(point["count"], len(point["options"]))
                if not point["count"]:
                    continue
            own_points.append(point)
        points[after_subclass:after_subclass] = own_points
        s.choice_points = points

    def _check_choice(self, point: Dict[str, Any], value: Any) -> Tuple[bool, str]:
        kind = point["kind"]
        cls = self._settled.cls
        if kind == "hit_points":
            if not isinstance(value, dict) or value.get("method") not in ("fixed", "roll"):
                return False, "hit_points must be {method: fixed} or {method: roll, roll: N}"
            if value["method"] == "roll":
                try:
                    tables.hp_gain(self._sheet, cls, "roll", value.get("roll"))
                except ValueError as exc:
                    return False, str(exc)
            return True, ""
        if kind in ("asi_or_feat", "epic_boon", "subclass", "fighting_style", "expertise", "skill", "other_named"):
            return srd_choices.check_pick(point, value, self._sheet, cls, self._settled.new_level)
        if kind in ("cantrips", "prepared_spells"):
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                return False, f"{kind} must be a list of spell names"
            names = [v.strip() for v in value]
            if len(set(n.lower() for n in names)) != len(names):
                return False, "a spell is listed twice"
            if len(names) > int(point["count"]):
                return False, f"at most {point['count']} spells"
            top = max([int(k[5:]) for k, v in self._settled.slot_targets.items() if v] or [0])
            if kind == "cantrips":
                known = {srd_choices.spell_key(n) for n in self._known_cantrips()}
                keys = [srd_choices.spell_key(n) for n in names]
                if len(set(keys)) != len(keys) or known.intersection(keys):
                    return False, "choose distinct new cantrips"
            for name in names:
                entry = self._spells.get(name.lower())
                if entry is None:
                    return False, f"{name!r} is not an SRD spell"
                if cls.capitalize() not in (entry.get("classes") or []):
                    return False, f"{name!r} is not a {cls} spell"
                lvl = int(entry.get("level", -1))
                if kind == "cantrips" and lvl != 0:
                    return False, f"{name!r} is not a cantrip"
                if kind == "prepared_spells" and not 1 <= lvl <= top:
                    return False, f"{name!r} is level {lvl}; you can prepare up to level {top}"
            return True, ""
        return False, f"unknown choice kind {kind!r}"

    def _prepared_need(self, point: Dict[str, Any]) -> int:
        return min(int(point["count"]), len(self._spell_options(point)))

    def _too_few(self, point: Dict[str, Any], names: List[str], gifts: List[Dict[str, Any]]) -> str:
        """What is missing when a valid prepared list has fewer spells than the level gives, else "". A
        shorter list that already stands as the player's own choice (see _propose) is not refused again."""
        need = self._prepared_need(point)
        own = self._choices.get(point["id"])
        if len(names) >= need or (own is not None and {srd_choices.spell_key(name) for name in names}
                                  == {srd_choices.spell_key(name) for name in own}):
            return ""
        return f"{len(names)} of {need} chosen; " + (
            _always_prepared_line([gift["name"] for gift in gifts]) if gifts else f"{need - len(names)} more to choose")

    def _all_settled(self) -> bool:
        return all(c["id"] in self._choices for c in self._effective_points())

    # ---- commit ------------------------------------------------------------------
    def _commit(self, narration: str) -> LevelUpTurn:
        from updates.update_character_info import (
            _get_character_update_lock, commit_character_sheet, prepare_character_delta, repair_character_data,
            wait_for_sheet_lease)

        s, sheet = self._settled, self._sheet
        cls = s.cls
        # 1. numbers from the tables
        hp_choice = self._choices.get("hit_points") or {"method": "fixed"}
        abilities = dict(sheet.get("abilities") or {})
        feats = list(sheet.get("feats") or [])
        extra_features: List[Dict[str, Any]] = []
        skill_times: Dict[str, int] = {}
        by_id = {c["id"]: c for c in self._effective_points()}
        picked = {cid: value for cid, value in self._choices.items() if cid in by_id}
        new_subclass = picked.get("subclass")
        if s.new_level == tables.tables()["classes"][cls].get("subclass_level"):
            for point in s.choice_points:
                if point["id"] not in by_id and srd_choices.subclass_record_choice(point):
                    label = str(point.get("feature") or point.get("name"))
                    extra_features.append({"name": f"{label}:", "description": self._features_text.get(label, ""),
                                           "source": f"{sheet.get('class')} level {s.new_level}", "srd_name": None})
        for cid, value in picked.items():
            point = by_id[cid]
            kind = point.get("kind")
            if kind in ("asi_or_feat", "epic_boon"):
                name = value.get("feat") if isinstance(value, dict) else value
                increases = value.get("asi") if isinstance(value, dict) else None
                rule = srd_choices.feat_rule(name) if name else None
                if isinstance(increases, dict) and not name:
                    abilities, _ = tables.apply_asi(abilities, increases)
                elif rule is not None:
                    # #424: the increase the feat declares (Grappler, an Epic Boon, an ASI named as a feat)
                    abilities, _ = srd_choices.apply_feat_increase(abilities, rule, increases, name)
                if name and name != "Ability Score Improvement":
                    feats.append({"name": name, "description": self._features_text.get(name, ""),
                                  "source": f"{sheet.get('class')} level {s.new_level}"})
                    # #891: a feat with its own use (Magic Initiate) starts full.
                    from core.nql.resources import add_feat_usage as _add_feat_usage
                    _add_feat_usage({"feats": feats[-1:]})
            elif kind == "fighting_style":
                for name in (value if isinstance(value, list) else [value]):
                    extra_features.append({"name": f"Fighting Style: {name}",
                                           "description": self._features_text.get(name, self._features_text.get(f"Fighting Style: {name}", "")),
                                           "source": f"{sheet.get('class')} level {s.new_level}"})
            elif kind == "expertise":
                for name in (value if isinstance(value, list) else [value]):
                    skill_times[str(name).lower().replace(" ", "_")] = 2
            elif kind in ("skill", "other_named"):
                picks = _pick_names(value)
                opened_here = new_subclass and point.get("subclass")
                if point.get("spell_grant") == "book" and not point.get("subclass"):
                    continue  # the spellbook lists them; the class's own Spellcasting feature is no second record
                if kind == "skill":
                    for name in picks:
                        skill_times.setdefault(str(name).lower().replace(" ", "_"), 1)
                    if not opened_here:
                        continue
                label = str(point.get("feature") or point.get("name"))
                source_level = point.get("owed_level", s.new_level)
                note = {"name": f"{label}: {', '.join(picks)}" if picks else label,
                        "description": self._features_text.get(label, "") or f"Chosen: {', '.join(picks)}.",
                        "source": f"{sheet.get('class')} level {source_level}"}
                if opened_here or point.get("owed_level"):
                    note["srd_name"] = None
                extra_features.append(note)
        # #1045: this level's gain uses the Constitution after this level's increase,
        # and a higher modifier adds the difference for every earlier level.
        gain, _ = tables.hp_gain(dict(sheet, abilities=abilities), cls, hp_choice.get("method", "fixed"),
                                 hp_choice.get("roll"))
        rolled, con = hp_choice.get("method") == "roll", tables.modifier(abilities.get("constitution"))
        base = hp_choice["roll"] if rolled else s.hp_gain_fixed
        gains = [f"{base} {'from the roll' if rolled else 'for the level'}"]
        if con:
            gains.append(f"{con} for Constitution")
        if gain > base + con:
            gains.append(f"{gain - base - con} because a level gives at least 1")
        earlier = tables.con_increase_hp(sheet.get("abilities"), abilities, s.new_level - 1)
        if earlier:
            gain += earlier
            gains.append(f"{earlier} for the higher Constitution on earlier levels")
        changes: Dict[str, Any] = {"level": s.new_level, "abilities": abilities,
                                   "exp_required_for_next_level": s.exp_required_for_next_level}
        # Facts only: level, scores, and which skills carry proficiency or
        # expertise. The engine derives the totals when the growth is applied
        # (core/nql/leveling -> core/nql/stats).
        if skill_times:
            from core.nql import stats as nql_stats
            skills = sheet.get("skills")
            listed = isinstance(skills, list)
            # A list names the proficient skills and is written back whole (the
            # merge replaces it), so it keeps every stored name (#769).
            skills = list(skills) if listed else dict(skills) if isinstance(skills, dict) else {}
            expertise = list(sheet.get(nql_stats.EXPERTISE_FIELD) or [])
            for key, times in skill_times.items():
                stored = next((k for k in skills if nql_stats.skill_id(k) == nql_stats.skill_id(key)), None)
                if stored is None:
                    if listed:
                        skills.append(nql_stats._display(nql_stats.skill_id(key) or key))
                    else:
                        skills[key] = 0  # a new proficiency; the engine writes the bonus
                if times == 2:
                    display = nql_stats._display(nql_stats.skill_id(key) or key)
                    if display not in expertise:
                        expertise.append(display)
            if not listed or skills != sheet.get("skills"):
                changes["skills"] = skills
            if expertise != list(sheet.get(nql_stats.EXPERTISE_FIELD) or []):
                changes[nql_stats.EXPERTISE_FIELD] = expertise
        if feats != (sheet.get("feats") or []):
            changes["feats"] = feats
        chosen_subclass = new_subclass or s.subclass
        if chosen_subclass and chosen_subclass != sheet.get("subclass"):
            changes["subclass"] = chosen_subclass
        if new_subclass:
            # the chosen subclass's features at this level join the gained list
            s.features = tables.features_for(cls, chosen_subclass, s.new_level)
        # #858: the typed per-level hit point bonuses (species trait, subclass feature)
        # from the SRD hp_bonuses table, after the hit die minimum.
        from core.leveling.creation_picks import creation_picks
        picks = creation_picks(self._path)
        for bonus_name, amount in tables.hp_bonuses_gained(sheet, cls, chosen_subclass, s.new_level, picks):
            gain += amount
            gains.append(f"{amount} for {bonus_name}")
        # 2. features: new ones with the agent's text, pools resized from the table.
        # A pool's maximum can follow an ability (Bardic Inspiration: Charisma), so
        # the pools are read with the scores after this level's increase; the rest
        # that refreshes a pool is the table row in effect at the new level (#704).
        pools = tables.use_pools_at(cls, s.new_level, abilities)
        existing = {f.get("name"): f for f in sheet.get("classFeatures") or [] if isinstance(f, dict)}
        # A stored feature is matched by its SRD identity: the typed srd_name T125
        # gave a decorated legacy name ("Channel Divinity (2/rest)"), else its
        # whole name (keyword validation V4).
        def stored_name(name):
            key = tables._feature_key(name)
            for stored, feature in existing.items():
                if tables._feature_key(feature) == key:
                    return stored
            return None
        feature_updates: List[Dict[str, Any]] = []
        for name in s.features:
            if stored_name(name) or name in ("Ability Score Improvement", "Subclass feature"):
                continue
            entry = {"name": name, "description": self._features_text.get(name, f"{name} (gained at level {s.new_level})."),
                     "source": f"{sheet.get('class')} level {s.new_level}"}
            pool = next((p for key, p in pools.items() if tables.pool_key(key) == tables.pool_key(name)), None)
            if pool is not None:
                entry["usage"] = pool.usage()
            feature_updates.append(entry)
        for name, pool in pools.items():
            feature = existing.get(stored_name(name))
            if feature is None:
                continue
            name = feature.get("name")
            usage = feature.get("usage") if isinstance(feature.get("usage"), dict) else {}
            stored_max = usage.get("max") if type(usage.get("max")) is int else 0
            current = usage.get("current") if type(usage.get("current")) is int else stored_max
            # Uses grow by what the maximum grew; refreshOn and shortRestRegain are
            # rewritten from the new level's row even when the maximum is unchanged.
            updated = pool.usage(min(pool.max, current + max(0, pool.max - stored_max)))
            if updated != usage:
                feature_updates.append({"name": name, "usage": updated})
        feature_updates.extend(extra_features)
        if feature_updates:
            changes["classFeatures"] = feature_updates
        # 3. spells
        casting = sheet.get("spellcasting") if isinstance(sheet.get("spellcasting"), dict) else None
        spell_changes: Dict[str, Any] = {}
        spell_grants = [value for cid, value in picked.items() if by_id[cid].get("spell_grant")]
        if casting:
            # Pact slots move as one set to the new level's slot level (#704,
            # H4-Q4 a); the growth below then finds the table's count in place.
            pact = copy.deepcopy(casting.get("spellSlots")) if isinstance(casting.get("spellSlots"), dict) else None
            if pact is not None and tables.move_pact_slots(pact, cls, s.new_level):
                spell_changes["spellSlots"] = pact
        cantrips = picked.get("cantrips")
        if isinstance(cantrips, list) and (casting or (spell_grants and cantrips)):
            spells = copy.deepcopy((casting or {}).get("spells") or {})
            known = list(spells.get("cantrips") or [])
            for name in cantrips:
                if name not in known:
                    known.append(name)
            spells["cantrips"] = known
            spell_changes["spells"] = spells
        for value in spell_grants:
            if "spells" not in spell_changes:
                spell_changes["spells"] = copy.deepcopy((casting or {}).get("spells") or {})
            spells = spell_changes["spells"]
            for name in _pick_names(value):
                entry = srd_choices.spell(name)
                bucket = srd_choices.spell_bucket(entry["level"])
                listed = list(spells.get(bucket) or [])
                srd_choices.append_spell(listed, entry["name"])
                spells[bucket] = listed
        prepared = picked.get("prepared_spells")
        if isinstance(prepared, list) and (casting is not None or "spells" in spell_changes):
            spell_changes["preparedSpells"] = list(prepared)
        # What a feat, the class or the species keeps prepared stays beside the class's own picks, and one
        # an earlier level-up dropped comes back. A sheet that keeps no prepared list stays without one.
        kept_list = spell_changes.get("preparedSpells", (casting or {}).get("preparedSpells") or None)
        back: List[Dict[str, Any]] = []
        if casting is not None and isinstance(kept_list, list) and self._gifts():
            full = list(kept_list)
            buckets = copy.deepcopy(spell_changes.get("spells") or casting.get("spells") or {})
            for gift in self._gifts():
                srd_choices.append_spell(full, gift["name"])
                at_level = list(buckets.get(srd_choices.spell_bucket(gift["level"])) or [])
                srd_choices.append_spell(at_level, gift["name"])
                buckets[srd_choices.spell_bucket(gift["level"])] = at_level
            stored = casting.get("preparedSpells")
            if stored and isinstance(stored, list):
                held = self._split_gifts(stored, self._gifts())[1]
                back = [gift for gift in self._gifts()  # a species spell of this level is told with the species
                        if gift not in held and (gift["since"] < s.new_level or gift["source"] == "class")]
            if full != spell_changes.get("preparedSpells", stored):
                spell_changes["preparedSpells"] = full
            if buckets != (casting.get("spells") or {}):
                spell_changes["spells"] = buckets
        if spell_changes:
            changes["spellcasting"] = spell_changes
        # 3b. species grants at this character level (#1292): typed from the creation archive, else a gap
        species_grants, species_gap = tables.species_grants_gained(sheet, picks, s.new_level)
        species_names: List[str] = []
        if species_gap:
            info(f"LEVEL-UP: {self.character_name}: not typed: species grants at level {s.new_level} "
                 f"({species_gap['where']})", category="level_up")
        if species_grants:
            species_changes, species_names = _species_changes(sheet, changes, species_grants)
            changes.update(species_changes)
        # 4. prepare (typed totals, level-up path), then engine growth, then commit atomically
        from updates.update_character_info import load_schema  # noqa: WPS433
        schema = load_schema()
        role = "player" if self.is_player else "npc"
        with self.commit_guard():
            pass
        _, prepared, checks = prepare_character_delta(repair_character_data(copy.deepcopy(sheet)), changes, role,
                                                      schema, self.character_name)
        if not checks.get("schema_valid"):
            return self._interview(f"Your level-up has not been applied: {checks.get('error_message')}. Say 'retry'.")
        growth = nql_leveling.grow(prepared, gain, s.slot_targets)
        if not growth.ok:
            return self._interview(f"Your level-up has not been applied: {growth.reason}. Say 'retry'.")
        after = growth.sheet
        # #760: a saved old-shape Fighting Style is recorded as "Fighting Style: <name>" at this
        # player-visible step.
        from core.leveling import fighting_style
        style_record: Dict[str, Any] = {}
        style_notes = fighting_style.canonicalize(after, style_record,
                                                  source="core.managers.level_up_session._commit")
        style_moved = bool((style_record.get("fighting_style") or {}).get("moved_from"))
        for note in style_notes:
            info(f"LEVEL-UP: {self.character_name}: {note}", category="level_up")
        # A level can change armor class (a Fighting Style, Draconic Resilience, a higher Dexterity), so it is
        # projected in this commit, as after any other sheet change.
        from core.nql import armor_class, startup_rows
        projection = armor_class.project(after)
        if projection.applied:
            after = projection.sheet
        else:
            warning(f"LEVEL-UP: {self.character_name} armor class not re-projected ({projection.reason})",
                    category="level_up")
        # Item C: the engine's attack rows follow the new level (proficiency, the Martial Arts die). One
        # engine call, outside the locks; the rows ride in the same commit, and the level-up commits either way.
        refreshed = startup_rows.refresh_rows(after, armor_class.PROJECTION_LOCATION)
        if not refreshed.get("refreshed"):
            warning(f"LEVEL-UP: {self.character_name} attack rows not refreshed ({refreshed.get('reason')})",
                    category="level_up")
        # #1253: a busy sheet waits under the level-up's scope (with a status line); it never refuses.
        with _get_character_update_lock(os.path.basename(self._path)[:-5]), \
                wait_for_sheet_lease(self._path, self.character_name, scope=self._scope):
            from updates.update_character_info import create_character_backup
            with self.commit_guard() if self._scheduled_scene is not None else nullcontext():
                create_character_backup(self._path)
            sheet_guard = self._scheduled_sheet_guard if self._scheduled_target_is_current else self.commit_guard
            if not commit_character_sheet(self._path, after, commit_guard=sheet_guard,
                                          expected_before=self._loaded if self._loaded is not None else sheet):
                error(f"LEVEL-UP: {self.character_name} sheet write returned false", category="level_up")
                return self._not_applied()
            self._committed = True
        info(f"LEVEL-UP: {self.character_name} -> level {s.new_level} ({_listed(gains)}); engine ops {growth.operations}",
             category="level_up")
        if self._scheduled_scene is not None:
            return self._terminal("complete", narration)
        summary = self._summary(after, gain, gains, picked, by_id, species_names)
        for gift in back:
            whose, gives, who = (("Your", "gives you", "you pick") if self.is_player else
                                 (f"{self.character_name}'s", "gives", f"{self.character_name} picks"))
            summary += (f" {whose} {gift['source']} also {gives} {_listed([gift['name']])}: it is always prepared "
                        f"and is not one of the spells {who}.")
        if style_moved:
            summary += " The sheet now records the fighting style %s." % style_record["fighting_style"]["style"]
        text = (narration + " " if narration else "") + summary
        return self._terminal("complete", text)

    def _summary(self, after: Dict[str, Any], gain: int, gains: List[str], picked: Dict[str, Any],
                 points: Dict[str, Dict[str, Any]], species_names: List[str]) -> str:
        """What this level changed, in plain words: read from the sheet before and the sheet just written."""
        s, before, name = self._settled, self._sheet, self.character_name
        who, has, whose = ("You", "have", "Your") if self.is_player else (name, "has", f"{name}'s")
        points_now = "" if after["hitPoints"] == after["maxHitPoints"] else f" of {after['maxHitPoints']}"
        bits = [f"{name} is now level {s.new_level}.",
                f"{who} {has} {after['hitPoints']}{points_now} hit points now, {gain} more than before "
                f"({_listed(gains)})."]

        def moved(label: str, was: Any, now: Any) -> None:
            if type(now) is int and type(was) is int and now != was:
                bits.append(f"{whose} {label} is {now} now, {'up' if now > was else 'down'} from {was}.")
        bits.append(f"{whose} proficiency bonus is +{s.proficiency_bonus}.")
        moved("armor class", before.get("armorClass"), after.get("armorClass"))
        old = before.get("spellcasting") if isinstance(before.get("spellcasting"), dict) else {}
        casting = after.get("spellcasting") if isinstance(after.get("spellcasting"), dict) else {}
        pools = casting.get("spellSlots") if isinstance(casting.get("spellSlots"), dict) else {}
        slots = []
        for key, target in s.slot_targets.items():
            pool = pools.get(key)
            if (target and isinstance(pool, dict)
                    and type(pool.get("current")) is int and type(pool.get("max")) is int):
                slots.append(f"{pool['current']} of {pool['max']} level {key[5:]}")
        if slots:
            bits.append(f"{who} {has} {_listed(slots)} spell slots ready.")
        if picked.get("subclass"):
            bits.append(f"{who} chose the subclass {picked['subclass']}.")
        new = [f for f in s.features if f not in ("Ability Score Improvement", "Subclass feature")]
        if new:
            bits.append(f"{who} gained {_listed(new)}.")
        for pool in s.pools:
            was, now = [(tables.pool_feature(at.get("classFeatures"), pool) or {}).get("usage") for at in (before, after)]
            if isinstance(was, dict) and isinstance(now, dict):
                moved(f"{pool} maximum", was.get("max"), now.get("max"))
        for cid, point in points.items():
            if cid not in picked:
                continue
            value, kind, label = picked[cid], point["kind"], point.get("name")
            if kind in ("asi_or_feat", "epic_boon"):
                feat = value.get("feat") if isinstance(value, dict) else value
                if feat and feat != "Ability Score Improvement":
                    bits.append(f"{who} gained the feat {feat}.")
                for ability, score in after["abilities"].items():
                    moved(ability.capitalize(), before["abilities"].get(ability), score)
            elif kind == "cantrips":
                had = {srd_choices.spell_key(n) for n in (old.get("spells") or {}).get("cantrips") or []}
                learned = [n for n in (casting.get("spells") or {}).get("cantrips") or []
                           if srd_choices.spell_key(n) not in had]
                if learned:
                    bits.append(f"{who} learned the cantrip{'s' * (len(learned) > 1)} {_listed(learned)}.")
            elif kind == "prepared_spells":
                # The spells that are always prepared stand on the sheet's list beside these.
                kept = [srd_choices.spell(n)["name"] for n in value if n in (casting.get("preparedSpells") or [])]
                if kept:
                    bits.append(f"{who} prepared {_listed(kept)}.")
            elif kind not in ("hit_points", "subclass") and _pick_names(value):
                names = _pick_names(value)
                words = _PICK_WORDS.get(label) or _PICK_WORDS.get(kind) or "chose {names} for {label}"
                bits.append(f"{who} " + words.format(s="s" * (len(names) > 1), names=_listed(names),
                                                     label=label or point.get("feature")) + ".")
        if species_names:
            bits.append(f"{whose} species now gives {_listed(species_names)}.")
        return " ".join(bits)

    # ---- turns ---------------------------------------------------------------------
    def _interview(self, narration: str) -> LevelUpTurn:
        self._last_turn = LevelUpTurn("interview", narration)
        return self._last_turn

    def _terminal(self, kind: str, narration: str) -> LevelUpTurn:
        self.is_complete = True
        self.success = kind == "complete"
        self.summary = f"Level Up: {narration}" if self.success else narration
        self._last_turn = LevelUpTurn(kind, narration)
        return self._last_turn
