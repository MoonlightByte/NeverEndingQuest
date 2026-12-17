# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Non-interactive first-run bootstrap for headless mode.

The stock entry points dead-end on input('Press Enter to exit...') when
config.py is missing (main.py main(), run_web.py), and the startup wizard
is 10 blocking prompts. Headless mode must never prompt, so this module:

- creates config.py from config_template.py, injecting OPENAI_API_KEY from
  the environment when available;
- prepares an isolated game directory (fixture) by copying the static
  content a cwd-relative engine needs (schemas/, prompts/, data/,
  modules/<module>/);
- seeds a player character + party_tracker.json through the SAME repair /
  validation / save chain the wizard uses, which makes
  startup_required() return False and skips the wizard entirely.

Nothing here imports the engine at module scope: config.py must exist
before engine modules load, so engine imports happen inside functions.
"""

import os
import re
import shutil
import stat
import tempfile

_STATIC_DIRS = ("schemas", "prompts", "data")

# Paths under the static folders that the game writes while it runs. They
# hold this game's state, so refreshing a game dir never touches them.
_GAME_WRITTEN_STATIC = (
    "data/companion_memories",
    "data/companion_memories_compressed",
    "data/bestiary",
    "data/active_pack.json",
    "data/style_templates.json",
)

# #1981 S3 (d): the learned record of response times and its writes'
# temporary files (data/response_times.json.<random>.tmp), this folder's own.
_GAME_WRITTEN_PREFIXES = ("data/response_times.json",)

_RUNTIME_DIRS = (
    # Mirrors the required_dirs list in main.main(), which headless (like
    # web mode) bypasses by calling main_game_loop() directly.
    "modules/conversation_history",
    "modules/campaign_archives",
    "modules/campaign_summaries",
    "modules/backups",
    "modules/logs",
    "modules/encounters",
    "save_games",
    "characters",
    "combat_logs",
)


class BootstrapError(RuntimeError):
    """A non-interactive bootstrap step could not be completed."""


def ensure_config(repo_root):
    """Make sure config.py exists at the repo root. Never prompts.

    Returns one of: 'exists', 'created', 'created_without_key'.
    """
    config_path = os.path.join(repo_root, "config.py")
    if os.path.exists(config_path):
        return "exists"
    template_path = os.path.join(repo_root, "config_template.py")
    if not os.path.exists(template_path):
        raise BootstrapError(
            "config.py is missing and config_template.py was not found at %s"
            % repo_root)
    with open(template_path, "r", encoding="utf-8") as handle:
        contents = handle.read()
    env_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if env_key:
        contents, replaced = re.subn(
            r'^OPENAI_API_KEY\s*=\s*"[^"]*"',
            'OPENAI_API_KEY = "%s"' % env_key,
            contents,
            count=1,
            flags=re.MULTILINE,
        )
        if not replaced:
            raise BootstrapError(
                "could not find the OPENAI_API_KEY line in config_template.py")
    with open(config_path, "w", encoding="utf-8") as handle:
        handle.write(contents)
    try:
        os.chmod(config_path, 0o600)
    except OSError:
        pass
    return "created" if env_key else "created_without_key"


def ensure_runtime_dirs():
    """Create the runtime directories main.main() would have created."""
    for dir_path in _RUNTIME_DIRS:
        os.makedirs(dir_path, exist_ok=True)


def _game_written(rel_path):
    return (any(rel_path == path or rel_path.startswith(path + "/")
                for path in _GAME_WRITTEN_STATIC)
            or rel_path.startswith(_GAME_WRITTEN_PREFIXES))


def _same_bytes(path_a, path_b):
    if os.path.getsize(path_a) != os.path.getsize(path_b):
        return False
    with open(path_a, "rb") as handle_a, open(path_b, "rb") as handle_b:
        return handle_a.read() == handle_b.read()


def _refresh_static_dir(src, dst, name):
    """Copy each file of the repo's static folder that the game dir lacks or
    holds with other bytes (#899). Files only the game dir has, and the
    files the game writes itself, are left as they are.

    Returns the refreshed paths, relative to the game dir.
    """
    refreshed = []
    for directory, dirnames, filenames in os.walk(src):
        rel_dir = os.path.relpath(directory, src).replace(os.sep, "/")
        prefix = name if rel_dir == "." else name + "/" + rel_dir
        dirnames[:] = sorted(
            value for value in dirnames
            if not _game_written(prefix + "/" + value))
        for filename in sorted(filenames):
            rel_path = prefix + "/" + filename
            if _game_written(rel_path):
                continue
            source = os.path.join(directory, filename)
            target = os.path.join(dst, *rel_path.split("/")[1:])
            if os.path.isfile(target) and _same_bytes(source, target):
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            fd, partial = tempfile.mkstemp(
                prefix=".", suffix=".tmp", dir=os.path.dirname(target)
            )
            try:
                try:
                    if os.name == "posix":
                        # An owner-write-masking umask can block copy2's reopen.
                        mode = stat.S_IMODE(os.fstat(fd).st_mode)
                        if not mode & stat.S_IWUSR:
                            os.fchmod(fd, mode | stat.S_IWUSR)
                except BaseException:
                    try:
                        os.close(fd)
                    except OSError:
                        pass  # Preserve the staging error.
                    raise
                else:
                    os.close(fd)
                shutil.copy2(source, partial)
                os.replace(partial, target)
            except BaseException:
                try:
                    try:
                        os.unlink(partial)
                    except PermissionError:
                        # copy2 can carry the source's read-only bit to the temp.
                        os.chmod(partial, stat.S_IWRITE)
                        os.unlink(partial)
                except Exception:
                    pass  # Preserve the error that aborted the refresh.
                raise
            refreshed.append(rel_path)
    return refreshed


def prepare_game_dir(game_dir, repo_root, module=None):
    """Populate an isolated game directory with the static content the
    cwd-relative engine needs. A static folder the game dir already has is
    refreshed file by file from the repo, so later prompt, schema and rules
    fixes reach it (#899); the game's own files are kept.

    Returns the list of copies performed (for logging); a refresh is listed
    as "refreshed <folder>/ (<n> files)".
    """
    game_dir = os.path.abspath(game_dir)
    repo_root = os.path.abspath(repo_root)
    os.makedirs(game_dir, exist_ok=True)
    copied = []
    if game_dir == repo_root:
        return copied
    for name in _STATIC_DIRS:
        src = os.path.join(repo_root, name)
        dst = os.path.join(game_dir, name)
        if os.path.isdir(src) and not os.path.exists(dst):
            ignore = None
            if name == "data":
                def ignore_private_runtime(directory, names):
                    normalized = os.path.normpath(directory).replace("\\", "/")
                    if normalized == os.path.normpath(src).replace("\\", "/"):
                        # #1981 S3 (d): the repo's own learned record is not
                        # this game's.
                        return [value for value in names if value.startswith("response_times.json")]
                    if normalized.endswith("/data/companion_memories"):
                        return [
                            value
                            for value in names
                            if value.endswith((".json", ".lock", ".tmp", ".bak"))
                        ]
                    return []

                ignore = ignore_private_runtime
            shutil.copytree(src, dst, ignore=ignore)
            copied.append(name)
        elif os.path.isdir(src) and os.path.isdir(dst):
            refreshed = _refresh_static_dir(src, dst, name)
            if refreshed:
                copied.append(
                    "refreshed %s/ (%d files)" % (name, len(refreshed)))
    if module:
        dst = os.path.join(game_dir, "modules", module)
        if not os.path.exists(dst):
            # Copy from the repo only when the game dir does not already
            # hold the module (e.g. one just generated there by
            # build-module).
            src = os.path.join(repo_root, "modules", module)
            if not os.path.isdir(src):
                raise BootstrapError(
                    "module %r found in neither %s nor %s"
                    % (module, dst, src))
            shutil.copytree(src, dst)
            copied.append("modules/%s" % module)
    return copied


def run_engine_prechecks():
    """BU-template initialization + calendar migration, as main.main() does.

    Must be called with cwd set to the game directory and config.py present.
    """
    from utils.startup_wizard import initialize_game_files_from_bu
    initialize_game_files_from_bu()
    from utils.calendar_migration import run_calendar_migration
    run_calendar_migration()


def kept_character(character_file, module_name):
    """The hero's name when this folder's game already holds them, else None (#1811).

    A relaunch repeats the flags that started the game, and the saved sheet has
    moved on from the file. It stands: `seed_character` would refuse it as a
    different character. Read from typed fields only.
    """
    import json
    from utils.encoding_utils import safe_json_load
    from utils.module_path_manager import ModulePathManager

    try:
        with open(character_file, "r", encoding="utf-8") as handle:
            name = json.load(handle).get("name")
    except (OSError, ValueError, AttributeError):
        return None  # seed_character words this failure
    party = safe_json_load("party_tracker.json") or {}
    if party.get("module") != module_name or name not in (party.get("partyMembers") or []):
        return None
    return name if os.path.exists(ModulePathManager(module_name).get_character_unified_path(name)) else None


def seed_character(character_file, module_name):
    """Install a pre-made character and point party_tracker at it.

    Runs the character through the wizard's own repair + schema validation
    chain before saving, so a bad seed fails loudly here instead of
    corrupting a session later. On success startup_required() is False and
    the interactive wizard never runs.

    Returns the character's display name.
    """
    import json
    try:
        with open(character_file, "r", encoding="utf-8") as handle:
            character_data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise BootstrapError(
            "could not read character file %s: %s" % (character_file, exc))
    if not isinstance(character_data, dict) or not character_data.get("name"):
        raise BootstrapError(
            "character file %s must be a JSON object with a 'name'"
            % character_file)

    from utils.startup_mechanics import validate_startup_mechanics

    def require_starting_mechanics(sheet, *, ability_scores_only=False):
        valid, validation_error = validate_startup_mechanics(
            sheet, ability_scores_only=ability_scores_only,
        )
        if not valid:
            raise BootstrapError(
                "character file %s failed the starting mechanics check: %s"
                % (character_file, validation_error))

    require_starting_mechanics(character_data, ability_scores_only=True)

    from utils.startup_wizard import (
        auto_fix_character_data,
        startup_mechanics,
        validate_character_with_recovery,
        save_character_to_module,
        update_party_tracker,
    )
    # #1280 / B1: the input record may carry a typed species_key beside the sheet; it is taken out before
    # the schema check (char_schema is frozen, so the saved sheet never carries it) and is the species
    # the engine grants from. Without it startup_mechanics falls back to EXC-COST5-1 on race.
    species_key = character_data.pop("species_key", None)
    intent = {"species_key": species_key, "choices": {}} if isinstance(species_key, str) else None
    character_data = auto_fix_character_data(character_data)
    valid, validation_error = validate_character_with_recovery(
        character_data, mechanics=False)
    if not valid:
        raise BootstrapError(
            "character file %s failed schema validation: %s"
            % (character_file, validation_error))
    # Engine AC projection + SRD level-1 hit points, as the interview
    # applies them at finalize (#531, #532); the notes are logged there.
    character_data, _ = startup_mechanics(character_data, intent=intent)
    # The starting checks read the sheet as the engine left it, in the
    # wizard's order (#797): an authored AC the projection corrects is not
    # refused, and a sheet still wrong after it is.
    require_starting_mechanics(character_data)
    # The kept sheet itself, as the wizard checks it after the projection.
    from jsonschema import ValidationError, validate
    from utils.encoding_utils import safe_json_load
    try:
        validate(character_data, safe_json_load("schemas/char_schema.json"))
    except ValidationError as exc:
        raise BootstrapError(
            "character file %s failed schema validation after the starting "
            "projection: %s" % (character_file, exc.message))
    # Another module's save in a reused folder is reset first, as setup does
    # (#1285). Its lines go to stderr: new-game's stdout is one JSON result.
    import contextlib
    import sys
    from utils.startup_wizard import StartupCancelled, reset_foreign_save
    try:
        with contextlib.redirect_stdout(sys.stderr):
            reset_foreign_save(module_name)
    except StartupCancelled:
        from utils.player_labels import restart_button_label
        raise BootstrapError(f"{restart_button_label()} did not finish, so no game was started")
    # The loader's own form (#1288): the seed reads back equal after the save.
    from utils.encoding_utils import sanitize_dict
    character_data = sanitize_dict(character_data)
    try:
        saved = save_character_to_module(character_data, module_name)
    except FileExistsError as exc:
        raise BootstrapError(str(exc))
    if not saved:
        raise BootstrapError(
            "failed to save character %r into module %r"
            % (character_data.get("name"), module_name))
    if not update_party_tracker(module_name, character_data["name"]):
        raise BootstrapError("failed to update party_tracker.json")
    return character_data["name"]
