# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Prompt text with marked in-play-build blocks (#2065, D-HOSTED-1).

A prompt file marks the text that describes building a new adventure during
play. A block is a line that is exactly OPEN, the lines it holds, and a line
that is exactly CLOSE; a span is SPAN_OPEN ... SPAN_CLOSE inside one line.
Where in-play builds are allowed (no gateway) only the markers are removed,
so the text is the file's text as read before the markers existed. On a
hosted world each block and span is removed with its content. One copy of
each file serves both.
"""

import re

OPEN = "<<IN-PLAY-BUILD>>"
CLOSE = "<</IN-PLAY-BUILD>>"
SPAN_OPEN = "<<IN-PLAY-BUILD:>>"
SPAN_CLOSE = "<</IN-PLAY-BUILD:>>"
_SPAN = re.compile(re.escape(SPAN_OPEN) + "(.*?)" + re.escape(SPAN_CLOSE))
_PUZZLE_PREFIXES = ("On a grounded local solve, send resolvePuzzle ", "Require resolvePuzzle with only puzzleId ")
_SEARCH_LINE = "  searchHere: {}\n"
_RULE_PROMPTS = {
    "@XP={": "prompts/system_prompt_compressed.txt",
    "### EVENT XP\n": "prompts/system_prompt.txt",
    "@XP_VALIDATION={": "prompts/validation/validation_prompt_compressed.txt",
    "## EVENT XP VALIDATION\n": "prompts/validation/validation_prompt.txt",
}


def _puzzle_line(line):
    return line.removeprefix("  puzzle: ").startswith(_PUZZLE_PREFIXES)


def with_puzzle_rule(messages):
    """Insert the local puzzle rule into the request's existing XP section."""
    for index, message in enumerate(messages):
        if message.get("role") != "system":
            continue
        prompt = message["content"]
        for heading, path in _RULE_PROMPTS.items():
            if heading not in prompt:
                continue
            try:
                with open(path, encoding="utf-8") as file:
                    lines = file.read().splitlines()
                position = next(i for i, line in enumerate(lines) if _puzzle_line(line))
            except (OSError, UnicodeError, StopIteration):
                return messages
            anchor = lines[position - 1] + "\n"
            if anchor not in prompt:
                continue
            content = prompt.replace(anchor, anchor + lines[position] + "\n", 1)
            return [*messages[:index], dict(message, content=content), *messages[index + 1:]]
    return messages


def with_search_action(messages):
    """Restore both signatures from the active template on the request copy only."""
    for index, message in enumerate(messages):
        if message.get("role") != "system":
            continue
        prompt = message.get("content", "")
        for heading, path in _RULE_PROMPTS.items():
            if heading not in prompt:
                continue
            try:
                with open(path, encoding="utf-8") as file:
                    lines = file.readlines()
            except (OSError, UnicodeError):
                return messages
            # The following section survives both hosted and local build filtering.
            anchors = ["".join(lines[i + 1:i + 4]) for i, line in enumerate(lines) if line == _SEARCH_LINE]
            if _SEARCH_LINE in prompt or len(anchors) != 2 or any(prompt.count(a) != 1 for a in anchors):
                return messages
            for anchor in anchors:
                prompt = prompt.replace(anchor, _SEARCH_LINE + anchor, 1)
            return [*messages[:index], dict(message, content=prompt), *messages[index + 1:]]
    return messages


class PromptBlockError(ValueError):
    """A prompt file's build markers are unbalanced, nested or misplaced."""


def apply_blocks(text, builds_allowed):
    """``text`` with its build blocks and spans kept (markers removed) or
    removed whole. Raises PromptBlockError on an unbalanced or nested block
    or span."""
    lines = text.split("\n")
    out = []
    inside = False
    for number, line in enumerate(lines, 1):
        if line == OPEN:
            if inside:
                raise PromptBlockError("nested block at line %d" % number)
            inside = True
            continue
        if line == CLOSE:
            if not inside:
                raise PromptBlockError("close without open at line %d" % number)
            inside = False
            continue
        if OPEN in line or CLOSE in line:
            raise PromptBlockError("block marker inside a line at line %d" % number)
        if inside and not builds_allowed:
            continue
        rest = _SPAN.sub("", line)
        if SPAN_OPEN in rest or SPAN_CLOSE in rest:
            raise PromptBlockError("unbalanced span at line %d" % number)
        if builds_allowed:
            line = _SPAN.sub(lambda match: match.group(1), line)
        else:
            line = rest
        out.append(line)
    if inside:
        raise PromptBlockError("block not closed")
    return "\n".join(out)


def load_prompt(path):
    """The prompt file at ``path`` (text mode, as before), its build blocks
    applied by the one rule (utils.provider_gateway.in_play_builds_allowed)."""
    from utils.provider_gateway import in_play_builds_allowed

    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    # The main prompt is found in history by its first 50 characters
    # (ensure_main_system_prompt; conversation_utils reads the raw file for
    # them), so no marker may sit there in any prompt file.
    for marker in (OPEN, CLOSE, SPAN_OPEN, SPAN_CLOSE):
        at = text.find(marker)
        if 0 <= at < 50:
            raise PromptBlockError("a build marker in the first 50 characters")
    # Keep the durable conversation prompt at baseline. The owning request
    # re-inserts only the rules backed by its frozen local context.
    text = "".join(line for line in text.splitlines(keepends=True)
                   if line != _SEARCH_LINE and not _puzzle_line(line))
    return apply_blocks(text, in_play_builds_allowed())
