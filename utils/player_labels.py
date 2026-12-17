# SPDX-FileCopyrightText: 2026 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root

"""Edition wording only. Commands and lifecycle decisions use typed IDs."""


def restart_button_label(local_suffix=""):
    """A self-contained label in another edition can omit the local object."""
    return "Reset" + local_suffix


def combat_recovery_notice():
    return f"Combat recovery needs attention -- Load or {restart_button_label()}"


def web_pause_notice():
    return f"Gameplay is paused. Choose Load, {restart_button_label()}, or Exit."
