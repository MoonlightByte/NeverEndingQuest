# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0

"""Pure deterministic compilers for the story-first generation path."""

from __future__ import annotations

import copy
import itertools
import re
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from core.combat.boss_budget import rating_for
from core.generators.location_prefixes import location_prefix
from utils.xp import normalize_authored_cr


ASCII_TYPOGRAPHY_REPLACEMENTS = MappingProxyType(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
    }
)


class GraphEmbeddingError(ValueError):
    """Bounded, prose-free failure category for deterministic grid embedding."""

    _REASONS = frozenset({"search_budget_exhausted", "non_embeddable"})

    def __init__(self, edges: Iterable[Tuple[str, str]], reason: str):
        if reason not in self._REASONS:
            raise ValueError("invalid graph embedding error reason")
        self.edges = tuple(sorted(set(tuple(sorted(edge)) for edge in edges)))
        self.reason = reason
        super().__init__(reason)


_GRID_DELTAS = ((0, -1), (1, 0), (0, 1), (-1, 0))


def _local_graph_edges(adjacency: Mapping[str, Set[str]]) -> List[Tuple[str, str]]:
    return sorted(
        (source, target)
        for source in sorted(adjacency)
        for target in sorted(adjacency[source])
        if source < target
    )


def compile_grid_embedding(
    connections: Mapping[str, Iterable[str]], max_states: int = 250_000
) -> Dict[str, Tuple[int, int]]:
    """Deterministically embed one small undirected graph as an induced grid graph."""
    adjacency = {
        str(node): {str(target) for target in targets}
        for node, targets in connections.items()
    }
    nodes = sorted(adjacency)
    if not nodes:
        raise GraphEmbeddingError((), "non_embeddable")
    edges = _local_graph_edges(adjacency)
    if any(node in targets for node, targets in adjacency.items()):
        raise GraphEmbeddingError(edges, "non_embeddable")
    if any(
        target not in adjacency or node not in adjacency[target]
        for node, targets in adjacency.items()
        for target in targets
    ):
        raise GraphEmbeddingError(edges, "non_embeddable")
    excessive = [node for node in nodes if len(adjacency[node]) > 4]
    if excessive:
        incident = [edge for edge in edges if set(edge) & set(excessive)]
        raise GraphEmbeddingError(incident, "non_embeddable")
    reached = {nodes[0]}
    frontier = [nodes[0]]
    while frontier:
        source = frontier.pop()
        for target in sorted(adjacency[source] - reached):
            reached.add(target)
            frontier.append(target)
    if reached != set(nodes):
        raise GraphEmbeddingError(edges, "non_embeddable")

    positions: Dict[str, Tuple[int, int]] = {nodes[0]: (0, 0)}
    occupied = {(0, 0)}
    visited_states = 0
    search_budget_exhausted = False
    solved: Optional[Dict[str, Tuple[int, int]]] = None

    def adjacent_cells(position: Tuple[int, int]) -> Set[Tuple[int, int]]:
        x, y = position
        return {(x + dx, y + dy) for dx, dy in _GRID_DELTAS}

    def still_has_capacity() -> bool:
        placed = set(positions)
        for node, position in positions.items():
            remaining_neighbors = len(adjacency[node] - placed)
            free_neighbors = sum(
                candidate not in occupied for candidate in adjacent_cells(position)
            )
            if remaining_neighbors > free_neighbors:
                return False
        return True

    def search() -> bool:
        nonlocal search_budget_exhausted, solved, visited_states
        visited_states += 1
        if visited_states > max_states:
            search_budget_exhausted = True
            return False
        if len(positions) == len(nodes):
            solved = dict(positions)
            return True
        placed = set(positions)
        frontier_nodes = [
            node for node in nodes if node not in placed and adjacency[node] & placed
        ]
        if not frontier_nodes:
            return False
        node = min(
            frontier_nodes,
            key=lambda item: (
                -len(adjacency[item] & placed),
                -len(adjacency[item]),
                item,
            ),
        )
        placed_neighbors = sorted(adjacency[node] & placed)
        candidates = adjacent_cells(positions[placed_neighbors[0]])
        for neighbor in placed_neighbors[1:]:
            candidates &= adjacent_cells(positions[neighbor])
        ordered = sorted(
            (candidate for candidate in candidates if candidate not in occupied),
            key=lambda point: (abs(point[0]) + abs(point[1]), point[1], point[0]),
        )
        for candidate in ordered:
            if any(
                (
                    (abs(candidate[0] - position[0]) + abs(candidate[1] - position[1]))
                    == 1
                )
                != (other in adjacency[node])
                for other, position in positions.items()
            ):
                continue
            positions[node] = candidate
            occupied.add(candidate)
            if still_has_capacity() and search():
                return True
            occupied.remove(candidate)
            positions.pop(node)
        return False

    if not search() or solved is None:
        raise GraphEmbeddingError(
            edges,
            (
                "search_budget_exhausted"
                if search_budget_exhausted
                else "non_embeddable"
            ),
        )
    min_x = min(point[0] for point in solved.values())
    min_y = min(point[1] for point in solved.values())
    return {
        node: (position[0] - min_x + 1, position[1] - min_y + 1)
        for node, position in sorted(solved.items())
    }


def normalize_ascii_typography(value: Any) -> Tuple[Any, int]:
    """Deep-copy one JSON value while replacing only lossless typography."""
    replacements = 0

    def visit(item: Any) -> Any:
        nonlocal replacements
        if isinstance(item, dict):
            return {key: visit(child) for key, child in item.items()}
        if isinstance(item, list):
            return [visit(child) for child in item]
        if not isinstance(item, str):
            return copy.deepcopy(item)
        normalized = []
        for char in item:
            replacement = ASCII_TYPOGRAPHY_REPLACEMENTS.get(char)
            if replacement is None:
                normalized.append(char)
            else:
                normalized.append(replacement)
                replacements += 1
        return "".join(normalized)

    return visit(value), replacements


# How often another drawing of one area is tried, and how far each is searched: together less than one full search.
_WAYS_TRIES, _WAYS_STATES = 100, 2_000


def _without(ways: Mapping[str, Set[str]], gone: Iterable[Tuple[str, str]]) -> Dict[str, Set[str]]:
    gone = set(gone)
    return {
        place: {other for other in others if tuple(sorted((place, other))) not in gone}
        for place, others in ways.items()
    }


def _is_whole(ways: Mapping[str, Set[str]]) -> bool:
    """Every place can be reached from every other one."""
    todo = [next(iter(ways))]
    reached = set(todo)
    while todo:
        new = ways[todo.pop()] - reached
        reached |= new
        todo.extend(new)
    return len(reached) == len(ways)


def _too_many_ways(ways: Mapping[str, Set[str]], order: Mapping[str, int]) -> Tuple[Tuple[str, str], ...]:
    """The fewest ways without which a grid can draw the area; of those the longest jump in the author's order first.
    () when it can be drawn as it is, or when nothing is found within the limit."""
    try:
        compile_grid_embedding(ways)
        return ()
    except GraphEmbeddingError:
        pass
    spare = [way for way in _local_graph_edges(ways) if _is_whole(_without(ways, [way]))]
    spare.sort(key=lambda way: (-abs(order[way[0]] - order[way[1]]), way))
    sets = itertools.chain.from_iterable(
        itertools.combinations(spare, size) for size in range(1, len(spare) + 1)
    )
    for gone in itertools.islice(sets, _WAYS_TRIES):
        try:
            compile_grid_embedding(_without(ways, gone), _WAYS_STATES)  # refuses an area that is no longer whole
            return gone
        except GraphEmbeddingError:
            continue
    return ()


def leave_out_undrawable_ways(binding: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, List[str]]]:
    """(the binding, {area: its ways left out}). A ring of five places, say, has no drawing on a grid (#2577). The map
    is made before the plot and the rooms, so no quest step and no door can name a way yet. Any other fault stays."""
    compiled, left_out = copy.deepcopy(binding), {}
    for area in compiled["areas"]:
        roles = area["locationRoles"]
        order = {role["roleKey"]: number for number, role in enumerate(roles)}
        ways = {role["roleKey"]: set(role["connections"]) for role in roles}
        if len(order) != len(roles) or not all(
            other != place and place in ways.get(other, ()) for place, others in ways.items() for other in others
        ):
            continue  # a place named twice, or a way that one side does not know: asked for again
        gone = _too_many_ways(ways, order)
        if not gone:
            continue
        kept = _without(ways, gone)
        for role in roles:
            role["connections"] = [other for other in role["connections"] if other in kept[role["roleKey"]]]
        left_out[area["areaRoleId"]] = ["-".join(way) for way in gone]
    return compiled, left_out


Place = Tuple[str, str]  # (areaRoleId, roleKey)


def _asker_names(thread: Mapping[str, Any], known: Iterable[str]) -> List[str]:
    """The names in a side thread's hook that may be the one who asks: two capitalised words in a row, once the
    names of creatures, areas and places (``known``) are cut out of it."""
    hook = str(thread["hook"])
    for name in sorted(filter(None, map(str.strip, known)), key=len, reverse=True):
        hook = re.sub(rf"\b{re.escape(name)}(?!\w)", ".", hook, flags=re.IGNORECASE)
    words = [word for word in re.findall(r"[A-Za-z][A-Za-z-]*|[.!?;:,]", re.sub(r"'s\b", "", hook)) if word not in ("The", "A", "An")]
    return list(dict.fromkeys(f"{one} {two}" for one, two in zip(words, words[1:]) if one[0].isupper() and two[0].isupper()))


def _the_road(ways: Mapping[Place, Set[Place]], stops: Iterable[Place]) -> List[Place]:
    """Every place that the party passes when it goes from stop to stop by the shortest way, as the game leads it."""
    stops = list(stops)
    road = stops[:1]
    for goal in stops[1:]:
        came: Dict[Place, Any] = {road[-1]: None}
        todo = [road[-1]]
        for place in todo:
            for other in sorted(ways[place]):
                if other not in came:
                    came[other] = place
                    todo.append(other)
        steps, place = [], goal if goal in came else None
        while place is not None:
            steps.append(place)
            place = came[place]
        road += steps[-2::-1]
    return road


def _held_back(ways: Mapping[Place, Set[Place]], stops: List[Place]) -> Set[Tuple[Place, Place]]:
    """(stop, later stop) for each later one that nobody reaches from the first without passing the earlier one."""
    pairs = set()
    for number, gate in enumerate(stops):
        todo = [stops[0]]
        for place in todo:
            todo += [other for other in sorted(ways[place]) if other != gate and other not in todo]
        pairs.update((gate, later) for later in stops[number + 1:] if later != gate and later not in todo)
    return pairs


def askers_on_the_road(binding: Mapping[str, Any], outline: Mapping[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """(the binding, {side thread: the place that the road now passes}). The one who asks for a side quest often got a
    place at the end of a way that no main step uses, and no player ever heard of the quest (#2577). The road between
    two main steps then goes by that place: R - S with H beside R becomes R - H - S. This comes before the plot and the
    rooms are written, so no text knows the old way. The person stays where the story put them.

    A place stays where it is when it is confined (nobody walks through a closet), when a grid could not draw the area
    any more, when the area would lose its last fork (the party is to have a choice of ways), when the road would then
    miss a place that it passed, or when a new way would lead round a step that the later ones lay behind."""
    settled = copy.deepcopy(dict(binding))
    roles = {(area["areaRoleId"], role["roleKey"]): role for area in settled["areas"] for role in area["locationRoles"]}
    ways = {place: {(place[0], key) for key in role["connections"]} for place, role in roles.items()}
    for link in settled["crossAreaLinks"]:
        one, two = (link["fromAreaRoleId"], link["fromRoleKey"]), (link["toAreaRoleId"], link["toRoleKey"])
        ways[one].add(two)
        ways[two].add(one)
    at = {row["beatId"]: (row["areaRoleId"], row["roleKey"]) for row in settled["beatAnchors"]}
    stops = [at[beat["id"]] for beat in outline["beats"] if not _may_be_left_out(beat)]
    known = [outline["opposition"]["name"], *(brief["name"] for brief in outline["creatureBriefs"]),
             *(area["areaName"] for area in settled["areas"]), *(role["name"] for role in roles.values())]

    def fork(graph: Mapping[Place, Set[Place]], area: str) -> bool:
        return any(len(others) > 2 for place, others in graph.items() if place[0] == area)

    def drawn(graph: Mapping[Place, Set[Place]], area: str) -> bool:
        try:
            compile_grid_embedding({place[1]: {other[1] for other in others if other[0] == area}
                                    for place, others in graph.items() if place[0] == area}, _WAYS_STATES)
            return True
        except GraphEmbeddingError:
            return False

    moved: Dict[str, str] = {}
    for thread in outline["sideThreads"]:
        host = at[thread["anchorBeatId"]]
        homes = [place for place, role in roles.items() if place[0] == host[0] and any(
            re.search(rf"\b{re.escape(name)}\b", f"{role['name']} | {role['storyPurpose']}")
            for name in _asker_names(thread, known))]
        road = _the_road(ways, stops)
        if any(place in road for place in homes):
            continue
        steps = list(zip(road, road[1:]))
        start = road.index(host) if host in road else 0
        # First what is walked from the thread's own step on, then what lies before it, the nearest first.
        for one, two in steps[start:] + steps[:start][::-1]:
            for home, near, far in ((home, *pair) for home in homes for pair in ((one, two), (two, one))):
                if (near[0] != home[0] or far[0] != home[0] or near not in ways[home]
                        or roles[home]["sceneScale"] == "confined"):
                    continue
                tried = {place: set(others) for place, others in ways.items()}
                tried[near].discard(far)
                tried[far].discard(near)
                tried[home].add(far)
                tried[far].add(home)
                if (not drawn(tried, home[0]) or fork(ways, home[0]) and not fork(tried, home[0])
                        or not {home, *road} <= set(_the_road(tried, stops))
                        or not _held_back(ways, stops) <= _held_back(tried, stops)):
                    continue
                ways = tried
                moved[thread["id"]] = f"{home[1]} between {near[1]} and {far[1]}"
                break
            if thread["id"] in moved:
                break
    for place, role in roles.items():
        here = {other[1] for other in ways[place] if other[0] == place[0]}
        if here != set(role["connections"]):
            role["connections"] = [key for key in role["connections"] if key in here] + sorted(here - set(role["connections"]))
    return settled, moved


def compile_redundant_binding_mechanics(
    binding: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, int]]:
    """Resolve only redundant anchor claims and exact duplicate passage records."""
    compiled = copy.deepcopy(binding)
    roles = {
        (area["areaRoleId"], role["roleKey"]): role
        for area in compiled["areas"]
        for role in area["locationRoles"]
    }
    beat_claim_additions = 0
    for anchor in compiled["beatAnchors"]:
        role = roles.get((anchor["areaRoleId"], anchor["roleKey"]))
        if role is not None and anchor["beatId"] not in role["beatIds"]:
            role["beatIds"].append(anchor["beatId"])
            beat_claim_additions += 1

    passages = []
    endpoints_seen = set()
    collapsed_passages = 0
    for link in compiled["crossAreaLinks"]:
        endpoints = tuple(
            sorted(
                (
                    (link["fromAreaRoleId"], link["fromRoleKey"]),
                    (link["toAreaRoleId"], link["toRoleKey"]),
                )
            )
        )
        if endpoints in endpoints_seen:
            collapsed_passages += 1
            continue
        endpoints_seen.add(endpoints)
        passages.append(link)
    compiled["crossAreaLinks"] = passages
    return compiled, {
        "deterministicAnchorBeatClaimAdditions": beat_claim_additions,
        "deterministicExactPassageDuplicatesCollapsed": collapsed_passages,
    }


def compile_area_binding(
    binding: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
    """Assign runtime IDs/coordinates without authoring fictional content."""
    areas: List[Dict[str, Any]] = []
    maps: List[Dict[str, Any]] = []
    beat_locations: Dict[str, str] = {}
    compiled_by_area: Dict[str, Dict[str, Any]] = {}
    location_ids_by_role: Dict[Tuple[str, str], str] = {}

    for area_index, authored in enumerate(binding["areas"]):
        prefix = location_prefix(area_index)  # the shared encoding (#646, D-646-1)
        authored_roles = sorted(
            authored["locationRoles"], key=lambda role: role["roleKey"]
        )
        role_to_location = {
            role["roleKey"]: f"{prefix}{index:02d}"
            for index, role in enumerate(authored_roles, start=1)
        }
        role_positions = compile_grid_embedding(
            {role["roleKey"]: role["connections"] for role in authored_roles}
        )
        for role_key, location_id in role_to_location.items():
            location_ids_by_role[(authored["areaRoleId"], role_key)] = location_id
        stubs = []
        rooms = []
        for role in authored_roles:
            location_id = role_to_location[role["roleKey"]]
            connections = [role_to_location[key] for key in sorted(role["connections"])]
            x, y = role_positions[role["roleKey"]]
            coordinates = f"X{x}Y{y}"
            stubs.append(
                {
                    "locationId": location_id,
                    "name": role["name"],
                    "type": role["type"],
                    "coordinates": coordinates,
                    "connectivity": connections,
                    "areaConnectivity": [],
                    "areaConnectivityId": [],
                    "storyPurpose": role["storyPurpose"],
                    "beatIds": role["beatIds"],
                    "dangerLevel": authored["dangerLevel"],
                }
            )
            rooms.append(
                {
                    "id": location_id,
                    "name": role["name"],
                    "connections": connections,
                    "coordinates": coordinates,
                    "type": role["type"],
                    "purpose": role["storyPurpose"],
                }
            )
        width = max(x for x, _ in role_positions.values())
        height = max(y for _, y in role_positions.values())
        layout = [["   " for _ in range(width)] for _ in range(height)]
        for role_key, (x, y) in role_positions.items():
            layout[y - 1][x - 1] = role_to_location[role_key]
        area_id = authored["areaRoleId"]
        areas.append(
            {
                "areaName": authored["areaName"],
                "areaId": area_id,
                "areaDescription": authored["areaDescription"],
                "areaType": authored["areaType"],
                "dangerLevel": authored["dangerLevel"],
                "recommendedLevel": authored["recommendedLevel"],
                "locations": stubs,
            }
        )
        compiled_by_area[area_id] = areas[-1]
        maps.append(
            {
                "mapName": authored["areaName"],
                "mapId": f"MAP_{area_id}",
                "totalRooms": len(rooms),
                "startRoom": rooms[0]["id"],
                "version": "story-first-v1",
                "notes": "Compiled from model-authored location roles.",
                "rooms": rooms,
                "layout": layout,
            }
        )

    for link in binding["crossAreaLinks"]:
        source_area = link["fromAreaRoleId"]
        target_area = link["toAreaRoleId"]
        source_location = location_ids_by_role[(source_area, link["fromRoleKey"])]
        target_location = location_ids_by_role[(target_area, link["toRoleKey"])]
        source_data = next(
            item
            for item in compiled_by_area[source_area]["locations"]
            if item["locationId"] == source_location
        )
        target_data = next(
            item
            for item in compiled_by_area[target_area]["locations"]
            if item["locationId"] == target_location
        )
        source_data["areaConnectivity"].append(
            compiled_by_area[target_area]["areaName"]
        )
        source_data["areaConnectivityId"].append(target_location)
        target_data["areaConnectivity"].append(
            compiled_by_area[source_area]["areaName"]
        )
        target_data["areaConnectivityId"].append(source_location)

    for anchor in binding["beatAnchors"]:
        beat_locations[anchor["beatId"]] = location_ids_by_role[
            (anchor["areaRoleId"], anchor["roleKey"])
        ]
    return areas, maps, beat_locations


def compile_plot_skeleton(
    outline: Mapping[str, Any],
    beat_locations: Mapping[str, str],
    beat_to_plot: Mapping[str, str],
    thread_to_quest: Mapping[str, str],
) -> Dict[str, Any]:
    """Compile every runtime plot mechanic from already accepted story data."""
    beats = list(outline["beats"])
    forward = {beat_to_plot[beat["id"]]: [] for beat in beats}
    for beat in beats:
        point_id = beat_to_plot[beat["id"]]
        for prerequisite in beat["prerequisites"]:
            forward[beat_to_plot[prerequisite]].append(point_id)

    points = []
    points_by_beat = {}
    for beat in beats:
        beat_id = beat["id"]
        point = {
            "id": beat_to_plot[beat_id],
            "title": "",
            "description": "",
            "location": beat_locations[beat_id],
            "nextPoints": list(forward[beat_to_plot[beat_id]]),
            "status": "not started",
            "plotImpact": "",
            "sideQuests": [],
        }
        points.append(point)
        points_by_beat[beat_id] = point

    for thread in outline["sideThreads"]:
        anchor_beat = thread["anchorBeatId"]
        quest_id = thread_to_quest[thread["id"]]
        projection = compile_side_thread_projection(thread, quest_id)
        points_by_beat[anchor_beat]["sideQuests"].append(
            {
                "id": quest_id,
                "title": projection["title"],
                "description": projection["description"],
                "involvedLocations": [beat_locations[anchor_beat]],
                "status": "not started",
                "plotImpact": "",
            }
        )
    return {
        "plotTitle": "",
        "mainObjective": "",
        "plotPoints": points,
    }


def compile_side_thread_projection(
    thread: Mapping[str, Any], quest_id: str
) -> Dict[str, str]:
    """Project one accepted creative thread into exact runtime prose fields."""
    title, hook = str(thread["title"]), str(thread["hook"])
    # The player reads the description in the journal: what the thread is good for in
    # the main story is told to the DM alone (#2577).
    return {
        "title": title,
        "description": hook,
        "plotHook": f"[{quest_id}] {title}: {hook} Main-story payoff: {thread['mainStoryPayoff']}",
    }


def side_story_count(outline: Mapping[str, Any]) -> int:
    """The side threads, and the beats that become side quests in the end."""
    return len(outline["sideThreads"]) + sum(_may_be_left_out(beat) for beat in outline["beats"])


def foes_without_a_brief(outline: Mapping[str, Any]) -> List[str]:
    """The foes of areas that creatureBriefs does not know, each once."""
    known = {brief["name"].strip().casefold() for brief in outline["creatureBriefs"]}
    names = [area["foe"]["creature"].strip() for area in outline["areas"]]
    return list(dict.fromkeys(name for name in names if name.casefold() not in known))


def settle_foes(outline: Dict[str, Any], level: int) -> None:
    """Each area's foe is a creature of creatureBriefs, spelled as there, and stands at a beat of its own area or at
    none: then the game chooses the place. Never at the entry beat. In place; nothing here loses an outline (#2577)."""
    for name in foes_without_a_brief(outline):
        guards = next(area["foe"]["guards"] for area in outline["areas"] if area["foe"]["creature"].strip() == name)
        outline["creatureBriefs"].append({
            "name": name, "concept": guards, "storyRole": guards,
            "targetCR": normalize_authored_cr(max(0.25, level / 4)),  # an easy foe for one hero of this level
            "requiresSubmergedMovement": False, "requiresUnsupportedSense": False,
        })
    known = {brief["name"].strip().casefold(): brief["name"] for brief in outline["creatureBriefs"]}
    area_of = {beat["id"]: beat["areaRoleId"] for beat in outline["beats"][1:]}
    ids = [beat["id"] for beat in outline["beats"]]
    for area in outline["areas"]:
        foe = area["foe"]
        foe["creature"] = known[foe["creature"].strip().casefold()]
        # The areas are written before the beats have their ids: "B2" is then the second beat.
        number = re.fullmatch(r"B([0-9]{1,3})", foe["beatId"])
        if foe["beatId"] not in ids and number and 1 <= int(number[1]) <= len(ids):
            foe["beatId"] = ids[int(number[1]) - 1]
        if area_of.get(foe["beatId"]) != area["roleId"]:
            foe["beatId"] = ""


def set_strength(outline: Dict[str, Any], level: int, heroes: int) -> None:
    """The targetCR of each creature brief by the place where it is met, for the party as it begins: the story had a foe
    of CR 1 at the first corner, where a hero alone lost more often than won (#2577). The foe of an area gets the rating
    of its fight, the higher one only at the beat of the last fight; one that stands in several areas the lowest of
    them. Whoever else has a brief is never above that. In place."""
    easy, hard = (rating_for(level, heroes, last) for last in (False, True))
    if easy is None:
        return
    height = the_height(outline["beats"])
    met: Dict[str, List[float]] = {}
    for area in outline["areas"]:
        met.setdefault(area["foe"]["creature"], []).append(hard if area["foe"]["beatId"] == height else easy)
    against = outline["opposition"]["name"].strip().casefold()
    for brief in outline["creatureBriefs"]:
        if brief["name"] in met:
            brief["targetCR"] = min(met[brief["name"]])
        else:
            brief["targetCR"] = min(brief["targetCR"], hard if brief["name"].strip().casefold() == against else easy)


def foe_places(outline: Mapping[str, Any], areas: Iterable[Mapping[str, Any]], beat_locations: Mapping[str, str]) -> Dict[str, Dict[str, Any]]:
    """{locationId: the foe that is met there}, one for each area: where its beat is played, else at a place of the area
    without a beat, rather where many ways meet. Never where the party begins (#2577)."""
    entry = beat_locations[outline["beats"][0]["id"]]
    foe_of = {area["roleId"]: area.get("foe") for area in outline["areas"]}
    places = {}
    for area in areas:
        foe = foe_of.get(area["areaId"])
        rooms = [room for room in area["locations"] if room["locationId"] != entry]
        if not foe or not rooms:
            continue
        place = beat_locations.get(foe["beatId"])
        if place not in {room["locationId"] for room in rooms}:
            place = min(rooms, key=lambda room: (bool(room.get("beatIds")), -len(room["connectivity"])))["locationId"]
        places[place] = dict(foe)
    return places


def _may_be_left_out(beat: Mapping[str, Any]) -> bool:
    return bool(beat["optionalTerminal"] and beat["prerequisites"] and not beat["isCrescendo"])


def the_end(beats: Iterable[Mapping[str, Any]]) -> str:
    """The beat that ends the story: the height that none of these beats follows, wherever it is listed, else the last
    of them that nothing follows. What may be left out was often listed after the height, and a right story was refused
    (#2577)."""
    beats = list(beats)
    leads_on = {before for beat in beats for before in beat["prerequisites"]}
    last = [beat for beat in beats if not beat["optionalTerminal"] and beat["id"] not in leads_on]
    heights = [beat for beat in last if beat["isCrescendo"]]
    return (heights or last or beats)[-1]["id"]


def the_height(beats: Iterable[Mapping[str, Any]]) -> str:
    """The beat of the last fight: the height that ends the story. Where a quieter beat follows it, or it is one of
    several, the last height in the list; not the first, as it had been. What may be left out follows no one (#2577)."""
    beats = list(beats)
    heights = [beat["id"] for beat in beats if beat["isCrescendo"]]
    end = the_end(beat for beat in beats if not _may_be_left_out(beat))
    return end if end in heights else heights[-1]


def loose_ends(beats: Iterable[Mapping[str, Any]]) -> Set[str]:
    """The beats that lead nowhere, though they are not the end and may not be left out."""
    beats = list(beats)
    leads_on = {before for beat in beats for before in beat["prerequisites"]}
    return {beat["id"] for beat in beats if not beat["optionalTerminal"] and beat["id"] not in leads_on} - {the_end(beats)}


def drop_spare_beats(outline: Dict[str, Any], wanted: int) -> List[str]:
    """A beat that may be left out ends as a side quest. Where the side threads asked for are all there, it is one too
    many: in 10 of 12 recorded cases it told one of those threads again, and the player would have had the same quest
    twice (#2577). It stays where its area's foe is met, where its area has no beat that leads to it, and where a
    beat would lead nowhere without it. What it finds out goes to the beat before it. In place; returns the ids that went."""
    foes, gone = {area["foe"]["beatId"] for area in outline["areas"]}, []
    for beat in list(outline["beats"]) if len(outline["sideThreads"]) >= wanted else ():
        rest = [row for row in outline["beats"] if row is not beat]
        before = [row for row in rest if row["id"] in beat["prerequisites"] and row["areaRoleId"] == beat["areaRoleId"]]
        if not _may_be_left_out(beat) or beat["id"] in foes or not before or loose_ends(rest):
            continue
        before[-1]["discoveries"] += [found for found in beat["discoveries"] if found not in before[-1]["discoveries"]]
        for thread in outline["sideThreads"]:
            if thread["anchorBeatId"] == beat["id"]:
                thread["anchorBeatId"] = before[-1]["id"]
        outline["beats"].remove(beat)
        gone.append(beat["id"])
    return gone


def threads_off_the_last_step(outline: Dict[str, Any]) -> int:
    """A side thread at the beat that ends the story is found when it is over: it goes to another main beat of the same
    area, else to the beat before the end (#2577). In place; returns how many went."""
    main = [beat for beat in outline["beats"] if not _may_be_left_out(beat)]
    last = next(beat for beat in main if beat["id"] == the_end(main))
    earlier = [beat for beat in main if beat is not last]
    choices = [beat["id"] for beat in earlier if beat["areaRoleId"] == last["areaRoleId"]] or [
        beat["id"] for beat in earlier if beat["id"] in last["prerequisites"]
    ]
    anchored = [thread["anchorBeatId"] for thread in outline["sideThreads"]]
    moved = 0
    for thread in outline["sideThreads"] if choices else ():
        if thread["anchorBeatId"] == last["id"]:
            # The one with the fewest threads, and of those the latest.
            thread["anchorBeatId"] = min(reversed(choices), key=anchored.count)
            anchored.append(thread["anchorBeatId"])
            moved += 1
    return moved


def optional_steps_to_side_quests(
    plot: Mapping[str, Any],
    areas: Iterable[Mapping[str, Any]],
    outline: Mapping[str, Any],
    beat_to_plot: Mapping[str, str],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """A beat that may be left out ends as a side quest: as a main step it would have to be done before the module is
    complete (#2577). Done last of all, on the finished plot: the step has its own place by then, its area was told of
    it, and T100 has written its text for the player. A step that does not fit stays a main step."""
    plot, areas = copy.deepcopy(plot), copy.deepcopy(list(areas))
    rooms = {room["locationId"]: room for area in areas for room in area["locations"]}
    points = plot["plotPoints"]
    taken = {quest["id"] for point in points for quest in point["sideQuests"]}
    free = (ident for ident in (f"SQ{number:03d}" for number in range(1, 1000)) if ident not in taken)
    left_out = {beat_to_plot[beat["id"]]: beat for beat in outline["beats"] if _may_be_left_out(beat)}
    left_out = {row["id"]: left_out[row["id"]] for row in points if row["id"] in left_out and not row["nextPoints"]}
    *_, last = [None, *(row for row in points if row["id"] not in left_out)]
    if last is None or set(last["nextPoints"]) - set(left_out):
        return plot, areas  # the last step leads on
    for ident, beat in left_out.items():
        point = next(row for row in points if row["id"] == ident)
        before = [row for row in points if ident in row["nextPoints"]]
        if not before or any(row is not last and row["nextPoints"] == [ident] for row in before):
            continue  # nothing leads to it, or a main step would lead nowhere
        # Beside the last step it would be found when the story is over.
        host = next((row for row in reversed(before) if row is not last),
                    next((row for row in reversed(points) if last["id"] in row["nextPoints"]), last))
        for row in before:
            row["nextPoints"].remove(ident)
        quest_id = next(free)
        payoff = " ".join(beat["consequences"]) or beat["purpose"]
        told = compile_side_thread_projection(
            {"title": point["title"], "hook": point["description"], "mainStoryPayoff": payoff}, quest_id
        )
        host["sideQuests"] += [
            {
                "id": quest_id,
                "title": told["title"],
                "description": told["description"],
                "involvedLocations": [point["location"]],
                "status": "not started",
                "plotImpact": "",
            },
            *point["sideQuests"],
        ]
        rooms[point["location"]]["plotHooks"].append(told["plotHook"])
        points.remove(point)
    return plot, areas


def treasure_of(level: int) -> Tuple[List[int], int]:
    """(the gold of each purse, the number of healing potions) for one area (#2577).

    Counted in the shipped adventures: 24 gold pieces for each area of level 1 to 2
    and 39 for each of level 3 to 5, coins and goods together; with the potions that
    each hero is given, about two potions for each area in the first and one in the second."""
    gold = 20 + 5 * max(1, level)
    small = 5 * round(gold * 0.4 / 5)
    return [small, gold - small], 2 if level <= 2 else 1


def _is_foe(being: Mapping[str, Any], default: str) -> bool:
    return str(being.get("disposition") or default).casefold() == "hostile"


def place_treasure(
    areas: List[Dict[str, Any]], entry_location_id: str
) -> List[Dict[str, Any]]:
    """Give each area its coins and potions as loot lines, in the words of the shipped
    adventures. Coins lie where a foe is, with or without a friend beside it (a guarded
    prisoner), else where nobody lives; what lies among friendly people alone is theirs. Potions lie where nobody is, else with a foe or a friend, and
    rather in the first places than in the last; coins the other way round.
    An area without such a place leaves its coins to the others. Never where the party
    begins. Only typed facts choose; nothing here can fail a build."""
    placed = copy.deepcopy(areas)
    rooms = []
    for number, area in enumerate(placed):
        for room in area["locations"]:
            if room["locationId"] == entry_location_id:
                continue
            foe = any(_is_foe(being, "hostile") for being in room["monsters"]) or any(
                _is_foe(being, "indifferent") for being in room["npcs"]
            )
            friend = any(not _is_foe(being, "indifferent") for being in room["npcs"])
            rooms.append((number, room, foe, friend))
    given: Dict[str, int] = {}

    def put(area_number: int, line: str, choices: List[Tuple[int, Dict[str, Any], int]]) -> None:
        """``choices``: (area, room, how well it fits; lowest first), the best place first among equals."""
        if not choices:
            return
        _, room, _ = min(
            choices,
            key=lambda choice: (
                choice[0] != area_number, given.get(choice[1]["locationId"], 0), choice[2],
            ),
        )
        given[room["locationId"]] = given.get(room["locationId"], 0) + 1
        room["lootTable"].append(line)

    for number, area in enumerate(placed):
        purses, potions = treasure_of(area["recommendedLevel"])
        for gold in reversed(purses):  # the larger one first: it goes to the better place
            put(number, f"Purse with {gold} gold pieces",
                [(at, room, 0 if foe else 1) for at, room, foe, friend in reversed(rooms) if foe or not friend])
        for _ in range(potions):
            put(number, "Potion of Healing (restores 2d4 + 2 hit points)",
                [(at, room, 1 if foe else 2 if friend else 0) for at, room, foe, friend in rooms])
    return placed


def project_side_threads_to_locations(
    areas: List[Dict[str, Any]],
    outline: Mapping[str, Any],
    beat_locations: Mapping[str, str],
    thread_to_quest: Mapping[str, str],
) -> List[Dict[str, Any]]:
    """Install each accepted thread exactly once at its compiled host location."""
    projected = copy.deepcopy(areas)
    locations = {
        location["locationId"]: location
        for area in projected
        for location in area["locations"]
    }
    for thread in outline["sideThreads"]:
        quest_id = thread_to_quest[thread["id"]]
        canonical = compile_side_thread_projection(thread, quest_id)["plotHook"]
        host_id = beat_locations[thread["anchorBeatId"]]
        if host_id not in locations:
            raise ValueError("side-thread host location is missing")
        for location in locations.values():
            location["plotHooks"] = [
                hook for hook in location["plotHooks"] if hook != canonical
            ]
        locations[host_id]["plotHooks"].append(canonical)
    return projected


def merge_plot_narrative(
    skeleton: Mapping[str, Any], narrative: Mapping[str, Any]
) -> Dict[str, Any]:
    """Overlay only narrative slots onto a detached deterministic skeleton."""
    merged = copy.deepcopy(skeleton)
    narrative_points = list(narrative["plotPoints"])
    if len(merged["plotPoints"]) != len(narrative_points):
        raise ValueError("plot narrative cardinality differs from compiled skeleton")

    merged["plotTitle"] = narrative["plotTitle"]
    merged["mainObjective"] = narrative["mainObjective"]
    for point, authored in zip(merged["plotPoints"], narrative_points):
        for field in ("title", "description", "plotImpact"):
            point[field] = authored[field]
    return merged


def migrate_initial_encounters_to_dm_guidance(
    generated_areas: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], int]:
    """Preserve hypothetical scenes and clear the runtime history ledger."""
    migrated = copy.deepcopy(generated_areas)
    moved_count = 0
    for area in migrated:
        for location in area["locations"]:
            encounters = location.get("encounters", [])
            if encounters:
                guidance = []
                for encounter in encounters:
                    line = f"Potential scene: {encounter['summary'].strip()}"
                    impact = encounter["impact"].strip()
                    if impact:
                        line += f" Possible impact: {impact}"
                    guidance.append(line)
                location["dmInstructions"] = (
                    location["dmInstructions"].rstrip()
                    + "\n\nPOTENTIAL SCENE GUIDANCE (not completed history):\n"
                    + "\n".join(f"- {line}" for line in guidance)
                )
                moved_count += len(encounters)
            location["encounters"] = []
    return migrated, moved_count


def merge_room_instructions(previous: str, reply: str) -> str:
    """Preserve both instruction blocks and converge when a reply is reapplied."""
    from core.generators.module_generator import _contains_whitespace_delimited_text

    if not reply.strip():
        return previous
    if not previous or (
        previous in reply and _contains_whitespace_delimited_text(previous, reply)
    ):
        return reply
    if reply in previous and _contains_whitespace_delimited_text(reply, previous):
        return previous
    return previous + "\n\n" + reply


def preserve_potential_scene_guidance(
    base: str,
    repaired: str,
    generated: str,
    *,
    authored: str | None = None,
    scaling: bool = False,
) -> str:
    """Merge guidance once, taking the scene boundary from stored text only."""
    marker = "POTENTIAL SCENE GUIDANCE (not completed history):"
    body, separator, tail = base.partition(marker)
    reply_body = repaired.rstrip()
    rendered = reply_body + generated
    if not separator:
        # Main keeps the whole rendered reply when there is no stored tail.
        contribution = add_level_scaling_precedence(rendered) if scaling else rendered
        if base and not reply_body:
            contribution = contribution.removeprefix("\n\n")
        return merge_room_instructions(base, contribution)

    # Migration can trim whitespace inside an authored tail. Restore pins
    # those bytes, so keep the legacy result when the original cannot fit.
    legacy_body = rendered.partition(marker)[0].rstrip()
    legacy = legacy_body + "\n\n" + marker + tail
    if scaling:
        legacy = add_level_scaling_precedence(legacy)
    if (authored is None and base == legacy) or (
        authored is not None and marker in authored and authored not in base
    ):
        return legacy

    revised, echo, echoed_tail = repaired.partition(marker)
    if echo:
        repaired = revised.rstrip()
        # An exact echo of the stored tail may be followed by a separate note.
        # With a stored tail, cut an untrusted echo at its first heading as before.
        suffix = echoed_tail.removeprefix(tail)
        if echoed_tail.startswith(tail) and (
            not suffix or suffix[0].isspace()
        ):
            repaired = merge_room_instructions(
                repaired, suffix.partition(marker)[0].removeprefix("\n\n")
            )
        else:
            generated = ""
    # A heading in a guard or level row cannot start another scene tail.
    generated, cutoff, _ = generated.partition(marker)
    if cutoff:
        generated = generated.rstrip()

    if authored is None or marker in authored:
        # With a heading inside authored text, insert before the whole stored
        # block. Inserting at its heading would split the authored instructions.
        additions = ""
        for contribution in (repaired, generated.removeprefix("\n\n")):
            if merge_room_instructions(base, contribution) != base:
                additions = merge_room_instructions(additions, contribution)
        prefix = additions + "\n\n" if additions else ""
        guidance = prefix + base
        return add_level_scaling_precedence(guidance, boundary=len(prefix)) if scaling else guidance

    body = body.removesuffix("\n\n")
    if body == authored.rstrip():
        body = authored
    guidance = merge_room_instructions(body, repaired)
    if guidance:
        guidance = merge_room_instructions(guidance, generated.removeprefix("\n\n"))
    else:
        guidance = generated
    guidance += "\n\n" + marker + tail
    return add_level_scaling_precedence(guidance) if scaling else guidance


def add_level_scaling_precedence(guidance: str, *, boundary: int | None = None) -> str:
    """Make computed level caps authoritative over preserved prose quantities."""
    marker = "POTENTIAL SCENE GUIDANCE (not completed history):"
    rule = (
        "PRECEDENCE: The level-specific roster limits above override any creature "
        "quantities mentioned in the potential scene guidance below."
    )
    if marker not in guidance or rule in guidance:
        return guidance
    if boundary is None:
        boundary = guidance.index(marker)
    return guidance[:boundary] + rule + "\n\n" + guidance[boundary:]


def safe_filename(value: str) -> str:
    """Normalize an accepted display name for a package-local JSON filename."""
    return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")
