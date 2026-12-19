# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
NeverEndingQuest Core Engine - Status Manager
Copyright (c) 2024 MoonlightByte
Licensed under Fair Source License 1.0

This software is free for non-commercial and educational use.
Commercial competing use is prohibited for 2 years from release.
See LICENSE file for full terms.
"""

"""
Status Manager for NeverEndingQuest

This module provides a centralized way to manage and display status messages
throughout the application, giving users feedback about what the system is doing.
"""

import threading
# ============================================================================
# STATUS_MANAGER.PY - USER INTERFACE LAYER - REAL-TIME FEEDBACK
# ============================================================================
# 
# ARCHITECTURE ROLE: User Interface Layer - Status and Progress Management
# 
# This module implements real-time user feedback and status tracking using
# the Observer Pattern. It provides immediate visual feedback for all system
# operations, enhancing user experience during AI processing delays.
# 
# KEY RESPONSIBILITIES:
# - Real-time status updates with colored console output
# - Progress tracking for long-running operations
# - Error state visualization and user notifications
# - Callback-based status reporting from subsystems
# - Graceful handling of interrupted operations
# 
# STATUS CATEGORIES:
# - Processing: AI model interactions and data processing
# - Validation: Schema compliance and rule checking
# - File Operations: Reading, writing, and backup operations
# - Combat: Turn-based combat state and action resolution
# - Error States: Detailed error reporting with recovery suggestions
# 
# VISUAL FEEDBACK SYSTEM:
# - Color-coded status messages (Green/Yellow/Red)
# - Progress indicators for multi-step operations
# - Contextual error messages with actionable information
# - Clear completion confirmations
# 
# ARCHITECTURAL INTEGRATION:
# - Used throughout the system for operation feedback
# - Integrates with all major subsystems (DM, combat, file ops)
# - Provides consistent user experience across all interactions
# - Implements our user-centric design philosophy
# 
# DESIGN PATTERNS:
# - Observer Pattern: Status change notifications
# - Singleton Pattern: Centralized status management
# - Strategy Pattern: Different feedback for different operation types
# 
# This module ensures users always understand system state and progress,
# maintaining engagement during complex AI-driven operations.
# ============================================================================

import time
from typing import Optional, Callable

class InternalProgress(str):
    """Keep the original string through callbacks, wait overlays and restores."""

    internal_progress: bool = True


def _log_progress(message):
    if isinstance(message, InternalProgress):
        # Log outside the status lock. A log failure must never strand input.
        try:
            from utils.enhanced_logger import file_only
            file_only(message, category="progress")
        except Exception:
            pass


class StatusManager:
    """Manages status messages for the NeverEndingQuest system"""
    
    def __init__(self):
        self._status = "Ready for input"
        self._is_processing = False
        self._lock = threading.Lock()
        self._status_callback = None
        self._compression_callback = None  # For compression progress events
        # One publication: (message, is_processing, wait, seq), replaced whole
        # under the lock (#1271). ``wait`` is the typed in-flight model call
        # record, or None.
        self._published = (self._status, self._is_processing, None, 0)
        self._detail_callback = None
        self._resume_message = None
        
    def set_callback(self, callback: Callable[[str, bool], None]):
        """Set a callback function to be called when status changes
        
        Args:
            callback: Function that takes (status_message, is_processing) as arguments
        """
        self._status_callback = callback

    def set_detail_callback(self, callback: Callable[[tuple], None]):
        """Set a callback that receives each whole publication tuple
        (message, is_processing, wait, seq) (#1271). It runs inside the status
        lock, which is not reentrant: it must never call back into this
        manager."""
        self._detail_callback = callback

    def get_callbacks(self):
        """The callbacks to restore when a frontend fails to take ownership."""
        return self._status_callback, self._detail_callback

    def _publish(self, message, is_processing, wait, detail_only=False):
        # Caller holds self._lock.
        seq = self._published[3] + 1
        self._published = (message, is_processing, wait if is_processing else None, seq)
        if self._status_callback and not detail_only:
            self._status_callback(message, is_processing)
        if self._detail_callback:
            self._detail_callback(self._published)

    def update_status(self, message: str, is_processing: bool = True,
                      at_input_boundary: bool = False, owner_scope=None, wait=None,
                      *, expected_sequence=None, toolkit_wait=False, resume_message=None):
        """Update the current status message

        Args:
            message: The status message to display
            is_processing: Whether the system is currently processing (disables input)
            at_input_boundary: True ONLY when the GAME THREAD itself is parking
                for player input (the readline implementations). That moment is
                authoritatively an open-input boundary even while the outer
                turn scope is still non-QUIESCENT - combat and other sub-loops
                legitimately await player input mid-scope. Async callers (e.g.
                the combat manager's early completion signal) must NOT pass it;
                their premature un-processing stays rejected by the scope guard.
            owner_scope: Optional captured lifecycle scope that owns this
                publication (a level-up operation's scope). It is checked INSIDE
                the status lock, in the same status->scope order the ready guard
                below already uses, so a lifecycle owner that seals the scope and
                then publishes through this same lock is always final: a stale
                owner's line can only precede it, never follow it. Absent = the
                ordinary unowned publication, byte-identical to before (#323).
            wait: Optional typed record of the model call that owns this
                processing status (#1271); dropped when not processing.
            resume_message: Progress to resume under the next wait in place of
                a transient notice. Any newer status supersedes it.
            expected_sequence: Replace only this publication if it is still current.
            toolkit_wait: A detached module build's wait line (#2015). It is
                omitted while Load or Reset owns the game, and after one hands
                this process over to a restart.
        """
        _log_progress(message)
        with self._lock:
            if expected_sequence is not None and self._published[3] != expected_sequence:
                return False
            if toolkit_wait:
                from utils.capture.live_provider_call import build_status_withheld

                if build_status_withheld():
                    return False
            if owner_scope is not None and owner_scope.is_superseded():
                return False
            if not is_processing:
                try:
                    from utils.capture.live_provider_call import get_live_turn_scope

                    scope = get_live_turn_scope()
                    if scope is not None and (
                        scope.is_superseded()
                        or (not at_input_boundary and scope.phase != "QUIESCENT")
                    ):
                        return False
                except ImportError:
                    pass
            self._resume_message = resume_message
            self._status = message
            self._is_processing = is_processing
            self._publish(message, is_processing, wait)
        return True

    def update_progress(self, message: str) -> bool:
        return self.update_status(InternalProgress(message), True)

    def publish_wait(self, wait) -> bool:
        """Publish the typed wait on the underlying processing status
        (#1271). Only the detail callback hears it, so console and headless
        output are unchanged. Refused when not processing or superseded."""
        with self._lock:
            if not self._is_processing:
                return False
            try:
                from utils.capture.live_provider_call import get_live_turn_scope

                scope = get_live_turn_scope()
                if scope is not None and scope.is_superseded():
                    return False
            except ImportError:
                pass
            if wait is not None and self._resume_message is not None:
                self._status = self._resume_message
                self._resume_message = None
            self._publish(self._status, True, wait, detail_only=True)
        return True

    def get_status_detail(self) -> tuple:
        """The current publication: (message, is_processing, wait, seq)."""
        with self._lock:
            return self._published
                
    def get_status(self) -> tuple[str, bool]:
        """Get the current status and processing state
        
        Returns:
            Tuple of (status_message, is_processing)
        """
        with self._lock:
            return self._status, self._is_processing
            
    def set_ready(self, at_input_boundary: bool = False):
        """Set status to ready for input"""
        self.update_status("Enter your command:", False,
                           at_input_boundary=at_input_boundary)
    
    def set_compression_callback(self, callback: Callable[[str, dict], None]):
        """Set a callback for compression progress events
        
        Args:
            callback: Function that takes (event_type, data) as arguments
        """
        self._compression_callback = callback
    
    def emit_compression_event(self, event_type: str, data: dict):
        """Emit a compression progress event
        
        Args:
            event_type: Type of event ('compression_start', 'compression_progress', 'compression_complete')
            data: Event data dictionary
        """
        if self._compression_callback:
            try:
                self._compression_callback(event_type, data)
            except:
                pass  # Silently ignore callback errors
        
    def is_processing(self) -> bool:
        """Check if the system is currently processing"""
        with self._lock:
            return self._is_processing

    # --- Background startup-welcome channel (issue #214, D-214-4=A) -------
    # A SEPARATE presentational status for the off-thread startup welcome,
    # mirroring the compression-progress channel. It shows honest motion
    # ("The DM is recalling your journey...") WITHOUT driving the global
    # input-locking is_processing flag a foreground turn uses.

    def set_welcome_callback(self, callback: Callable[[str], None]):
        self._welcome_callback = callback

    def emit_welcome_event(self, message: str, kind: Optional[str] = None):
        """``kind`` (#1422 F4) is "opening_scene" or "resume" when known."""
        _log_progress(message)
        callback = getattr(self, "_welcome_callback", None)
        if callback:
            try:
                if kind is None:
                    callback(message)
                else:
                    callback(message, kind=kind)
            except Exception:
                pass  # presentational only; never affects gameplay

# Global status manager instance
status_manager = StatusManager()


def wait_payload(wait, now=None):
    """The status event's ``wait`` object for a stored record (#1271), or None.

    A record holds monotonic anchors (startedAt, lastActivityAt, retryUntil);
    the durations are taken here, at send time, so a reconnect sees fresh
    values. Every field is the server's own typed state."""
    if not isinstance(wait, dict):
        return None
    now = time.monotonic() if now is None else now

    def since(anchor):
        return max(0, int((now - anchor) * 1000)) if isinstance(anchor, (int, float)) else None

    until = wait.get("retryUntil")
    return {
        **({"retryingTurn": True} if wait.get("retryingTurn") else {}),
        # The turn's reply is already on screen: this wait is its finishing work.
        **({"afterReply": True} if wait.get("afterReply") else {}),
        "kind": "provider_call",
        "purpose": wait.get("purpose"),
        "taskId": wait.get("taskId"),
        "provider": wait.get("provider"),
        "providerName": wait.get("providerName"),
        "attempt": wait.get("attempt"),
        "maxAttempts": wait.get("maxAttempts"),
        "elapsedMs": since(wait.get("startedAt")) or 0,
        "phase": wait.get("phase"),
        "lastActivityMs": since(wait.get("lastActivityAt")),
        "retryInMs": max(0, int((until - now) * 1000)) if isinstance(until, (int, float)) else None,
    }

# --- Input-poll lifecycle pump hook (issue #214) ---------------------------
# The blocking input adapters (WebInput.readline / HeadlessInput.readline)
# poll their queue every 0.5s ON THE GAME THREAD. Registering a pump here
# lets the game thread service the off-thread welcome lifecycle (lease
# renewal, handback apply/discard, quiescence) between polls without fake
# player input. Absent hook = zero behavior change.
_input_poll_hook = None


def set_input_poll_hook(hook):
    global _input_poll_hook
    _input_poll_hook = hook


def run_input_poll_hook():
    hook = _input_poll_hook
    if hook is None:
        return
    try:
        hook()
    except Exception:
        # The pump must never break the input loop; failures surface through
        # the lifecycle's own terminal handling, not the adapter.
        pass

# Convenience functions for common status updates
def status_processing_ai():
    """Set status for AI processing"""
    status_manager.update_progress("Processing AI response...")

def status_validating():
    """Set status for response validation"""
    status_manager.update_progress("Validating response format...")

def status_retrying(attempt: int, max_attempts: int = None):
    """Set status for retry attempts"""
    if max_attempts is None:
        message = f"Retrying response (attempt {attempt})..."
    else:
        message = f"Retrying response (attempt {attempt}/{max_attempts})..."
    status_manager.update_progress(message)

def status_transitioning_location():
    """Set status for location transition"""
    status_manager.update_progress("Transitioning location...")

def status_loading_location():
    """Set status for loading location data"""
    status_manager.update_progress("Loading location data...")

def status_generating_summary():
    """Set status for generating adventure summary"""
    status_manager.update_progress("Generating adventure summary...")

def status_wrapping_up_combat():
    """Set status while the combat summary is written (#454)"""
    status_manager.update_progress("Wrapping up the battle...")

def status_updating_journal():
    """Set status for updating journal"""
    status_manager.update_progress("Updating journal entry...")

def status_compressing_history():
    """Set status for compressing conversation history"""
    status_manager.update_progress("Compressing conversation history...")

def status_initializing_combat():
    """Set status for combat initialization"""
    status_manager.update_progress("Initializing encounter...")

def status_processing_combat():
    """Set status for combat processing"""
    status_manager.update_progress("Processing combat round...")

def status_updating_character():
    """Set status for character updates"""
    status_manager.update_progress("Updating character info...")

def status_processing_levelup():
    """Set status for level up processing"""
    status_manager.update_progress("Processing level up...")

def status_updating_party():
    """Set status for party tracker updates"""
    status_manager.update_progress("Updating party tracker...")

def status_updating_plot():
    """Set status for plot updates"""
    status_manager.update_progress("Updating plot progression...")

def status_advancing_time():
    """Set status for time advancement"""
    status_manager.update_progress("Advancing world time...")

def status_saving():
    """Set status for saving data"""
    status_manager.update_progress("Saving game state...")

def status_loading():
    """Set status for loading data"""
    status_manager.update_progress("Loading module data...")

def status_ready(at_input_boundary: bool = False):
    """Set status to ready"""
    status_manager.set_ready(at_input_boundary=at_input_boundary)

def status_busy():
    """Set generic busy status"""
    status_manager.update_progress("System busy...")

# Global function to set the status callback
def set_status_callback(callback: Callable[[str, bool], None]):
    """Set the global status callback function
    
    Args:
        callback: Function that takes (status_message, is_processing) as arguments
    """
    status_manager.set_callback(callback)

def set_detail_callback(callback: Callable[[tuple], None]):
    """Set the global whole-publication callback (#1271); see
    StatusManager.set_detail_callback."""
    status_manager.set_detail_callback(callback)

def set_compression_callback(callback: Callable[[str, dict], None]):
    """Set the global compression callback function
    
    Args:
        callback: Function that takes (event_type, data) as arguments
    """
    status_manager.set_compression_callback(callback)
