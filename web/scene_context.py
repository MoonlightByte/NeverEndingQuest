"""Typed visual context and one character reference sheet for a scene image.

Ported from the hosted scene context (owner-approved server-to-public flow,
2026-12-10), under the public rules:

- Who may be drawn comes from typed state only: the tracker's partyMembers
  (the player; a picture only from an uploaded avatar) and partyNPCs, the
  engine's person occupants present at this place minus hostiles and this
  move's escorts, and in a fight the enemies of the typed initiative
  projection (the initiative bar's own list) under the bar's names. In a
  fight, a companion, a person present or an enemy whose typed
  participation is hidden, unaware or departed is left out (the player is
  always drawn). The narration is sent as the scene, but no text in it
  decides who is drawn.
- Numbered copies of one foe (the same art and the same typed displayName,
  "Goblin" and "Goblin_2") share one cell, labelled with that name.
- Portraits are found under the page's own file names (party/media.ts)
  through web.media_paths, so module art and the shipped art are both found.
- Every portrait goes on one labelled reference sheet (owner, 2026-12-10)
  in place of up to six separate reference images.
"""
import base64
import io
import json
import math
import os
import re

from web.media_paths import resolve_file_within, resolve_media_path, safe_name

STYLE = ('Ultra-realistic professional photography, highly detailed natural textures, '
         'high resolution, cinematic quality, believable anatomy and materials. '
         'Dark fantasy realism, weathered adventuring gear, muted earthy colors with '
         'selective highlights. No illustration, painting, text, UI, or collage.')

CAST_MAX = 16             # people named in the visual context, in priority order
SHEET_MAX_EDGE = 2048     # the sheet's long edge, within the image input limits
CELL_MAX = 512            # a portrait cell is square, CELL_MIN..CELL_MAX pixels
CELL_MIN = 256
LABEL_HEIGHT = 44         # the name strip under each portrait
CELL_GUTTER = 6           # space kept around each portrait inside its cell
SHEET_BACKGROUND = (24, 24, 24)
LABEL_COLOUR = (240, 240, 240)
PORTRAIT_MAX_BYTES = 8_000_000
PORTRAIT_MAX_PIXELS = 16_000_000
NAME_MAX = 60

# web/static as the portrait and media routes resolve it: beside this package,
# not under the working directory (they differ in the desktop build).
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')

ROLE_PLAYER = 'player'
ROLE_COMPANION = 'companion'
ROLE_PRESENT = 'present'
ROLE_ENEMY = 'enemy'


def scene_lighting(world_conditions):
    """Use the game clock, not a portrait's lighting or stale weather prose."""
    clock = world_conditions.get('time')
    match = re.fullmatch(r'([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?', str(clock or '').strip())
    if match:
        hour = int(match[1])
        period = ('night' if hour < 6 or hour >= 18 else
                  'morning' if hour < 10 else 'daytime' if hour < 16 else 'late afternoon')
        return {'source': 'game_clock', 'clock': match[0], 'period': period,
                'guidance': ('Night outside: no daylight or sunlit sky. Use only established lamps, fire or moonlight; '
                             'do not invent a full moon.' if period == 'night' else
                             period.capitalize() + ' outside: natural daylight, not night or an invented sunset. '
                             'Festival lanterns can be lit without turning the scene into night.')}
    cycle = str(world_conditions.get('dayNightCycle') or '').strip().lower()
    if cycle in ('day', 'night'):
        return {'source': 'day_night_cycle', 'period': cycle,
                'guidance': 'Use ' + cycle + ' exterior lighting; exact hour is unknown.'}
    return {'source': 'unknown', 'period': None,
            'guidance': 'Time is unspecified. Follow explicit scene lighting; do not invent a sunrise, sunset or moon phase.'}


def read_object(root, relative):
    """A JSON object inside root (2 MB at most), or {}."""
    path = resolve_file_within(str(root), relative)
    try:
        if not path or os.path.getsize(path) > 2_000_000:
            return {}
        with open(path, encoding='utf-8') as handle:
            obj = json.load(handle)
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def stem(name):
    return re.sub(r'[^a-z0-9_-]', '', re.sub(r'\s+', '_', str(name).lower()))


def visual(record):
    # Never forward secrets, future plot, hidden motives, inventory or full sheets.
    fields = ('name', 'race', 'species', 'class', 'appearance', 'physicalDescription', 'description')
    result = {k: str(record[k])[:1600] for k in fields if record.get(k)}
    equipment = record.get('equipment', [])
    if isinstance(equipment, list):
        result['worn_or_held'] = [str(x.get('name', ''))[:100] for x in equipment
                                 if isinstance(x, dict) and x.get('equipped')][:12]
    return result


def display_name(name):
    """One line of at most NAME_MAX characters: no control characters."""
    text = ' '.join(''.join(c if c.isprintable() else ' ' for c in str(name)).split())
    return text[:NAME_MAX]


# ---------- portrait file names: the page's rules (party/media.ts) ----------

def _loose(name):
    return re.sub(r'\s+', '_', name.lower()).replace("'", '')


def _strict(name):
    return re.sub(r'[^a-z0-9]', '_', name.lower())


def _spaces(name):
    return re.sub(r'\s+', '_', name.lower())


def _unique(values):
    seen = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return seen


def portrait_path(root, module, name, role):
    """The portrait file the pages would show for this person, or None.

    The player: an uploaded avatar in web/static/portraits only (the page's
    playerThumbCandidates); no class picture stands in for one. A companion
    or a person present: media/npcs under the page's names, full size first
    (resolve_media_path, so it falls back to media/monsters as the page
    does). An enemy: media/monsters under its monster type and the page's
    singular/plural retry."""
    if role == ROLE_PLAYER:
        from utils.data_root import portrait_directory
        directory = portrait_directory(root, STATIC_DIR)
        for filename in _unique([_loose(name) + '.png', _strict(name) + '.png', _spaces(name) + '.png']):
            path = resolve_file_within(directory, filename)
            if path:
                return path
        return None
    modules_dir = os.path.join(root, 'modules')
    static_media = os.path.join(STATIC_DIR, 'media')
    if role == ROLE_ENEMY:
        base = _spaces(name)
        alternate = base[:-1] if base.endswith('s') else base + 's'
        media_type, stems = 'monsters', _unique([base, alternate])
        suffixes = ('.jpg', '.png', '_thumb.jpg', '_thumb.png')
    else:
        media_type, stems = 'npcs', _unique([_loose(name), _spaces(name), stem(name)])
        suffixes = ('.jpg', '.png', '.jpeg', '_thumb.jpg', '_thumb.png')
    for file_stem in stems:
        for suffix in suffixes:
            path = resolve_media_path(media_type, file_stem + suffix, module, modules_dir, static_media)
            if path:
                return path
    return None


def _load_portrait(path):
    """An RGB copy of a portrait within the size caps, or None."""
    from PIL import Image
    try:
        if os.path.getsize(path) > PORTRAIT_MAX_BYTES:
            return None
        # Only the two formats the game's art uses: a file named .jpg cannot
        # bring in another decoder (an EPS file would run Ghostscript).
        with Image.open(path, formats=('PNG', 'JPEG')) as image:
            if image.width * image.height > PORTRAIT_MAX_PIXELS:
                return None
            image = image.convert('RGB')
            image.thumbnail((CELL_MAX, CELL_MAX))  # held at most a cell's size until drawn
            return image
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


# ---------- the typed cast ----------

def _escort_ids():
    """This move's escorts (#1869): a traveller with the party, not a person
    of the place, as the turn's PRESENT HERE block leaves them out."""
    try:
        from core.ai.action_handler import load_current_transition_checkpoint, transition_escort_ids
        return set(transition_escort_ids(load_current_transition_checkpoint()))
    except Exception:
        return set()


def _present_people(party, root):
    try:
        from core.nql import occupants
        return occupants.present_people(party, root=root)
    except Exception:
        return []


# A typed fight's participation (sceneFacts.participants) that the player
# cannot see: such a person or enemy is never drawn, even while present.
UNSEEN_PARTICIPATION = ('hidden', 'unaware', 'departed')


def _active_encounter(world, root):
    """The active encounter record, or {} (no fight, or unreadable)."""
    encounter_id = world.get('activeCombatEncounter')
    if not isinstance(encounter_id, str) or not safe_name('encounter_' + encounter_id + '.json'):
        return {}
    return read_object(root, 'modules/encounters/encounter_' + encounter_id + '.json')


def _participant_rows(encounter):
    scene = encounter.get('sceneFacts')
    rows = scene.get('participants') if isinstance(scene, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _damaged_id(value):
    """A combatantId that is there but not a string: a damaged record."""
    return value is not None and not isinstance(value, str)


def _unseen(encounter):
    """What of this fight the player cannot see, from typed fields only:
    'combatants', the ids whose sceneFacts participation is hidden, unaware
    or departed; 'occupants', those creatures' occupantId; 'names', the exact
    names of those creatures that carry no occupantId; 'all_names', the names
    of all of them. A creature row whose combatantId is damaged (not a string)
    counts as unseen. An unseen participant row with no creature row stands
    for itself by its own occupantId or displayName. Empty for a legacy fight
    (no participation)."""
    rows = [row for row in _participant_rows(encounter) if isinstance(row.get('combatantId'), str)
            and row.get('participation') in UNSEEN_PARTICIPATION]
    combatants = {row['combatantId'] for row in rows}
    unseen = {'combatants': combatants, 'occupants': set(), 'names': set(), 'all_names': set()}

    def add(name, occupant_id):
        name = name if isinstance(name, str) and name else None
        if name:
            unseen['all_names'].add(name)
        if isinstance(occupant_id, str):
            unseen['occupants'].add(occupant_id)
        elif name:
            unseen['names'].add(name)

    creatures = encounter.get('creatures')
    creatures = [c for c in creatures if isinstance(c, dict)] if isinstance(creatures, list) else []
    for creature in creatures:
        combatant_id = creature.get('combatantId')
        if _damaged_id(combatant_id) or combatant_id in combatants:
            add(creature.get('name'), creature.get('occupantId'))
    with_rows = {c.get('combatantId') for c in creatures if isinstance(c.get('combatantId'), str)}
    for row in rows:
        if row['combatantId'] not in with_rows:
            add(row.get('displayName'), row.get('occupantId'))
    return unseen


def _hidden_person(occupant_id, name, unseen):
    """Whether this person (a companion or someone present) is unseen in the
    fight: their occupantId is an unseen creature's, or, where no occupantId
    links the two, their exact name is an unseen creature's (as main.py
    _present_non_party matches a creature by exact name or occupant id)."""
    if isinstance(occupant_id, str):
        return occupant_id in unseen['occupants'] or name in unseen['names']
    return name in unseen['all_names']


def _revealed_enemies(encounter, unseen):
    """The enemies the initiative bar shows now (the typed projection), less
    any whose participation is hidden, unaware or departed or whose
    combatantId is damaged."""
    if not encounter:
        return []
    try:
        from core.managers.combat_state import initiative_ui_projection
        combatants = initiative_ui_projection(encounter)
    except Exception:
        return []
    if not isinstance(combatants, list):
        return []
    return [actor for actor in combatants
            if isinstance(actor, dict) and isinstance(actor.get('name'), str) and actor['name'].strip()
            and actor.get('type') in ('monster', 'enemy') and not _damaged_id(actor.get('combatantId'))
            and actor.get('combatantId') not in unseen['combatants']]


def _display_names(encounter):
    """sceneFacts.participants displayName by combatantId: the stat block's
    own name, which numbered copies share ("Goblin" for "Goblin_2")."""
    return {row['combatantId']: row['displayName'] for row in _participant_rows(encounter)
            if isinstance(row.get('combatantId'), str)
            and isinstance(row.get('displayName'), str) and row['displayName'].strip()}


def typed_people(party, root):
    """(name, role, sheet stems, fallback record, art name, shared name) in
    priority order: the player (always), companions, people present (not
    hostile, not this move's escorts), then the fight's revealed enemies under
    the name the initiative bar shows (their art is found by monster type,
    and the shared name is their typed displayName). In a fight, a companion,
    a person present or an enemy whose participation is hidden, unaware or
    departed is left out. Nothing here reads prose."""
    world = party.get('worldConditions') or {}
    encounter = _active_encounter(world, root)
    unseen = _unseen(encounter)
    people = []
    for name in party.get('partyMembers') or []:
        if isinstance(name, str) and name.strip():
            people.append((name, ROLE_PLAYER, (), {}, name, None))
    companion_ids = set()
    for npc in party.get('partyNPCs') or []:
        npc = {'name': npc} if isinstance(npc, str) else npc
        if isinstance(npc, dict) and isinstance(npc.get('name'), str) and npc['name'].strip():
            if isinstance(npc.get('occupantId'), str):
                companion_ids.add(npc['occupantId'])
            if _hidden_person(npc.get('occupantId'), npc['name'], unseen):
                continue
            people.append((npc['name'], ROLE_COMPANION, (), npc, npc['name'], None))
    escorts = _escort_ids()
    for occupant in _present_people(party, root):
        occupant_id = occupant.get('id')
        name = occupant.get('name')
        if not isinstance(name, str) or not name.strip() or occupant.get('attitude') == 'hostile':
            continue
        if occupant_id in escorts or occupant_id in companion_ids or _hidden_person(occupant_id, name, unseen):
            continue
        id_stem = str(occupant_id or '').rsplit('/', 1)[-1]
        people.append((name, ROLE_PRESENT, (id_stem,) if id_stem else (), {'name': name}, name, None))
    shared_names = _display_names(encounter)
    for actor in _revealed_enemies(encounter, unseen):
        monster_type = actor.get('monsterType')
        art = monster_type if isinstance(monster_type, str) and monster_type.strip() else actor['name']
        people.append((actor['name'], ROLE_ENEMY, (), actor, art, shared_names.get(actor.get('combatantId'))))
    return people


def _sheet_record(root, module_dir, name, role, stems, art):
    from utils.encoding_utils import normalize_character_name
    for sheet_stem in _unique(list(stems) + [normalize_character_name(name)]):
        if safe_name(sheet_stem + '.json'):
            sheet = read_object(root, 'characters/' + sheet_stem + '.json')
            if sheet:
                return sheet
    if role == ROLE_ENEMY and module_dir:
        return read_object(module_dir, 'monsters/' + stem(art) + '.json')
    return {}


# ---------- the reference sheet ----------

def sheet_layout(count):
    """(columns, rows, cell) for count portraits: the largest square cell
    within CELL_MAX and a SHEET_MAX_EDGE sheet; fewer columns win a tie."""
    best = None
    for columns in range(1, count + 1):
        rows = math.ceil(count / columns)
        cell = min(CELL_MAX, SHEET_MAX_EDGE // columns, SHEET_MAX_EDGE // rows - LABEL_HEIGHT)
        if best is None or cell > best[2]:
            best = (columns, rows, cell)
    return best


def _label_font():
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=22)
    except TypeError:  # Pillow 10.0: the fixed bitmap font only
        return ImageFont.load_default()


def _fit_label(draw, text, font, width):
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + '...', font=font) > width:
        text = text[:-1]
    return text.rstrip() + '...'


def build_sheet(entries):
    """One JPEG sheet: a grid of equal cells in the given order, each portrait
    fitted without distortion and its name under it. Returns (data URL,
    {width, height, columns, rows, cell}) and writes no file."""
    from PIL import Image, ImageDraw, ImageOps
    columns, rows, cell = sheet_layout(len(entries))
    sheet = Image.new('RGB', (columns * cell, rows * (cell + LABEL_HEIGHT)), SHEET_BACKGROUND)
    draw = ImageDraw.Draw(sheet)
    font = _label_font()
    for index, (name, picture) in enumerate(entries):
        left, top = (index % columns) * cell, (index // columns) * (cell + LABEL_HEIGHT)
        fitted = ImageOps.contain(picture, (cell - 2 * CELL_GUTTER, cell - 2 * CELL_GUTTER))
        sheet.paste(fitted, (left + (cell - fitted.width) // 2, top + (cell - fitted.height) // 2))
        label = _fit_label(draw, name, font, cell - 8)
        box = draw.textbbox((0, 0), label, font=font)
        draw.text((left + (cell - (box[2] - box[0])) // 2 - box[0],
                   top + cell + (LABEL_HEIGHT - (box[3] - box[1])) // 2 - box[1]),
                  label, fill=LABEL_COLOUR, font=font)
    out = io.BytesIO()
    sheet.save(out, 'JPEG', quality=85)
    return ('data:image/jpeg;base64,' + base64.b64encode(out.getvalue()).decode('ascii'),
            {'width': sheet.width, 'height': sheet.height, 'columns': columns, 'rows': rows, 'cell': cell})


def build_scene_context(party, root='.'):
    """(visual context, reference image items, sheet record) for this scene.

    The context is the server's: adventure, place, area, clock, lighting and
    the cast, where each cast member on the sheet carries its sheet_position.
    The reference items are [] (text only) or one input_image: the sheet.
    The sheet record names the cast, the sheet's cell labels in order with the
    names each cell stands for, its size, and who was left off (over
    CAST_MAX, or a portrait that could not be read)."""
    root = os.path.abspath(root)
    module_name = party.get('module', '')
    if not isinstance(module_name, str) or not re.fullmatch(r'[\w -]+', module_name):
        raise ValueError('No active adventure')
    module_dir = os.path.join(root, 'modules', module_name)
    world = party.get('worldConditions') or {}
    # cells: [label, picture, names drawn from it, (art path, shared name)]
    cast, cells, left_off, seen = [], [], [], set()
    for name, role, stems, fallback, art, shared in typed_people(party, root):
        name = display_name(name)
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        if len(cast) >= CAST_MAX:
            left_off.append({'name': name, 'role': role, 'why': 'cast_limit'})
            continue
        sheet = _sheet_record(root, module_dir, name, role, stems, art)
        item = {**visual(sheet or fallback), 'name': name, 'role': role}
        path = portrait_path(root, module_name, art, role)
        shared = display_name(shared) if role == ROLE_ENEMY and shared else ''
        # A numbered copy of a foe already on the sheet (same art, same typed
        # displayName, which every name in the cell starts with) shares its cell.
        cell = next((c for c in cells if path and shared and c[3] == (path, shared)
                     and all(n.startswith(shared) for n in c[2] + [name])), None)
        if cell is not None:
            cell[2].append(name)
            item['sheet_position'] = cells.index(cell) + 1
            cast.append(item)
            continue
        picture = _load_portrait(path) if path else None
        if path and picture is None:
            left_off.append({'name': name, 'role': role, 'why': 'portrait_unreadable'})
        if picture is not None:
            item['sheet_position'] = len(cells) + 1
            cells.append([name, picture, [name], (path, shared)])
        cast.append(item)
    for cell in cells:
        if len(cell[2]) > 1:
            cell[0] = cell[3][1]
    context = {'adventure': module_name.replace('_', ' '),
               'place': world.get('currentLocation'), 'area': world.get('currentArea'),
               'clock': world.get('time'), 'lighting': scene_lighting(world),
               'cast': cast}
    record = {'cast': [item['name'] for item in cast], 'left_off': left_off}
    # CAST_MAX keeps every cell at least CELL_MIN; this holds that bound if
    # it is ever raised, dropping the lowest-priority portraits first.
    while cells and sheet_layout(len(cells))[2] < CELL_MIN:
        cells.pop()
        for item in cast:
            if item.get('sheet_position') == len(cells) + 1:
                del item['sheet_position']
                left_off.append({'name': item['name'], 'role': item['role'], 'why': 'sheet_full'})
    record['on_sheet'] = [cell[0] for cell in cells]
    record['cell_names'] = [list(cell[2]) for cell in cells]
    if not cells:
        return context, [], record
    url, size = build_sheet([(cell[0], cell[1]) for cell in cells])
    record['sheet'] = size
    return context, [{'type': 'input_image', 'image_url': url}], record
