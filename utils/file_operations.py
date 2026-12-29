#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
Atomic file operations module for safe JSON file handling.
Prevents data corruption by using temporary files and atomic renames.
Cross-platform compatible (Windows/Unix).
"""

# ============================================================================
# FILE_OPERATIONS.PY - DATA PERSISTENCE ABSTRACTION LAYER
# ============================================================================
# 
# ARCHITECTURE ROLE: Data Management Layer - Atomic File Operations
# 
# This module implements our "Data Integrity Above All" principle by providing
# atomic file operations with comprehensive error handling, backup mechanisms,
# and cross-platform compatibility for all game data persistence.
# 
# KEY RESPONSIBILITIES:
# - Atomic file read/write operations with locking mechanisms
# - Automatic backup creation and restoration capabilities
# - UTF-8 encoding with special character sanitization
# - Cross-platform file locking (Windows/Unix compatibility)
# - Graceful error handling with detailed logging
# 
# ATOMIC OPERATION STRATEGY:
# 1. Create temporary file with .tmp extension
# 2. Write data to temporary file
# 3. Atomic rename from .tmp to target filename
# 4. Automatic cleanup on failure
# 5. Backup creation before overwriting existing files
# 
# FILE LOCKING MECHANISM:
# - Installation-owned runtime locks prevent concurrent modification
# - OS ownership releases automatically when a process exits
# - Platform-specific locking strategies
# - Cancellable ownership polling without abandoning pending writes
# 
# ARCHITECTURAL INTEGRATION:
# - Used by all modules requiring file persistence
# - Integrates with ModulePathManager for path resolution
# - Supports the module-centric file organization
# - Enables reliable state management across the system
# 
# DESIGN PATTERNS:
# - Template Method: Consistent file operation pipeline
# - Strategy Pattern: Platform-specific locking mechanisms
# - Proxy Pattern: Transparent atomic operations
# 
# This module ensures that all file operations maintain data integrity
# even under failure conditions, supporting our reliability requirements.
# ============================================================================

import json
import hashlib
import os
import shutil
import stat
import time
import threading
import logging
from typing import Any, Dict, Optional
from pathlib import Path
from contextlib import nullcontext
from utils.capture.live_provider_call import LiveProviderSuperseded
from utils.module_refresh_lock import RUNTIME_LOCKS_DIR
from utils.path_transaction_lock import path_transaction_lock
from utils.transient_filesystem import (
    ON_READ_ONLY_FAIL,
    ON_READ_ONLY_STOP,
    LockContention,
    ReadOnlySaveStop,
    ReplaceContention,
    check_on_read_only,
    is_transient_filesystem_error,
    raise_if_save_stopped,
    record_save_stop,
    replace_target_is_read_only,
)

# Set up logging
logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)

class FileLockError(Exception):
    """Raised when unable to acquire file lock"""
    pass


def _restore_owner_write_bit(path: str) -> None:
    """Give the game's own backup file back its owner write bit.

    On Windows this clears only READONLY. A missing file is left to the copy.
    """
    try:
        mode = os.stat(path).st_mode
    except FileNotFoundError:
        return
    if not mode & stat.S_IWRITE:
        os.chmod(path, stat.S_IMODE(mode) | stat.S_IWRITE)



def atomic_lock_paths(filepath):
    """Return the canonical file and its shared transaction lock target."""
    canonical = os.path.normcase(os.path.abspath(os.path.normpath(os.fspath(filepath))))
    runtime_lock_target = os.path.join(
        RUNTIME_LOCKS_DIR, "atomic", hashlib.sha256(os.fsencode(canonical)).hexdigest()
    )
    return canonical, runtime_lock_target


class AtomicFileWriter:
    """Handles atomic file writing with automatic backups and locking"""
    
    def __init__(self, max_retries: int = 3, retry_delay: float = 0.1):
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        self.lock_files = {}
    
    def acquire_lock(self, filepath: str, timeout=None, *, commit_guard=None,
                     check_save_stop: bool = False, wait_reporter=None) -> Optional[int]:
        """Wait for OS ownership; timeout is retained only for API compatibility.

        While another thread or another copy of the game holds the lock, the
        wait is reported (LockContention, #803). ``check_save_stop`` lets a
        recorded read-only stop end it; ``wait_reporter`` replaces the status
        line for a caller outside a live turn.
        """
        canonical, runtime_lock_target = atomic_lock_paths(filepath)
        key = (os.getpid(), threading.get_ident(), canonical)
        contention = LockContention(
            filepath, check_save_stop=check_save_stop, wait_reporter=wait_reporter
        )
        try:
            while True:
                if commit_guard is not None:
                    with commit_guard():
                        pass
                ownership = path_transaction_lock(
                    runtime_lock_target, suffix=".lock",
                    timeout_seconds=self.retry_delay, poll_seconds=self.retry_delay,
                )
                try:
                    acquired = ownership.__enter__()
                except OSError as exc:
                    if not is_transient_filesystem_error(exc):
                        raise
                    contention.tick()
                    time.sleep(self.retry_delay)
                    continue
                if acquired is None:
                    ownership.__exit__(None, None, None)
                    contention.tick()
                    continue
                try:
                    if commit_guard is not None:
                        with commit_guard():
                            pass
                    self.lock_files.setdefault(key, []).append(ownership)
                except BaseException:
                    ownership.__exit__(None, None, None)
                    raise
                logger.debug("Acquired lock for %s", canonical)
                return 1
        finally:
            contention.finish()

    def release_lock(self, filepath: str):
        """Release only this thread's ownership, retaining the advisory inode."""
        canonical = os.path.normcase(os.path.abspath(os.path.normpath(os.fspath(filepath))))
        key = (os.getpid(), threading.get_ident(), canonical)
        stack = self.lock_files.get(key)
        if not stack:
            return
        ownership = stack.pop()
        if not stack:
            del self.lock_files[key]
        ownership.__exit__(None, None, None)
        logger.debug("Released lock for %s", canonical)
    
    def create_backup(self, filepath: str) -> Optional[str]:
        """Create backup of existing file"""
        if not os.path.exists(filepath):
            return None

        backup_path = f"{filepath}.bak"
        try:
            # copy2 copies a read-only source's mode onto the .bak, and copy2
            # onto that .bak then fails for good, even after the player
            # clears the target (issue #654). Clear a stale one.
            _restore_owner_write_bit(backup_path)
            shutil.copy2(filepath, backup_path)
            # The next write, once the target is cleared, must not meet the
            # read-only .bak this copy just made.
            _restore_owner_write_bit(backup_path)
            logger.debug(f"Created backup: {backup_path}")
            return backup_path
        except Exception as e:
            logger.error(f"Error creating backup for {filepath}: {e}")
            raise
    
    def write_json(self, filepath: str, data: Dict[str, Any], 
                   create_backup: bool = True, acquire_lock: bool = True,
                   *, commit_guard=None, on_read_only: str = ON_READ_ONLY_STOP,
                   retry_replace: bool = True) -> bool:
        """
        Atomically write JSON data to file with optional backup and locking.

        Args:
            filepath: Path to the JSON file
            data: Dictionary to write as JSON
            create_backup: Whether to create a backup before writing
            acquire_lock: Whether to use file locking
            retry_replace: False for optional mirrors that must yield on contention.
            on_read_only: For a read-only target, "stop" (the default) raises
                ReadOnlySaveStop and the session stops; "raise" and "fail"
                return False instead of waiting, for a caller that handles
                False ("fail" only for a file that is not game state)

        Returns:
            True if successful, False otherwise
        """
        filepath = str(filepath)  # Handle Path objects
        on_read_only = check_on_read_only(on_read_only)
        stop_on_read_only = on_read_only == ON_READ_ONLY_STOP
        if on_read_only != ON_READ_ONLY_FAIL:
            # No game state is written after a read-only save stopped the
            # session.
            raise_if_save_stopped()
        temp_path = f"{filepath}.tmp"
        backup_path = None
        lock_acquired = False
        contention = ReplaceContention(
            filepath, check_save_stop=on_read_only != ON_READ_ONLY_FAIL
        )

        try:
            dir_path = os.path.dirname(filepath)
            if dir_path:
                os.makedirs(dir_path, exist_ok=True)
            # Acquire lock if requested
            if acquire_lock:
                print(f"DEBUG: [FILE_OPS] Attempting to acquire lock for {filepath}")
                self.acquire_lock(
                    filepath, commit_guard=commit_guard,
                    check_save_stop=on_read_only != ON_READ_ONLY_FAIL,
                )
                lock_acquired = True
                print(f"DEBUG: [FILE_OPS] Lock acquired successfully")
            
            # Create backup if requested and file exists
            if create_backup and os.path.exists(filepath):
                backup_path = self.create_backup(filepath)
            
            # Ensure directory exists
            dir_path = os.path.dirname(filepath)
            if dir_path:  # Only create directory if dirname is not empty
                os.makedirs(dir_path, exist_ok=True)
            
            # Write to temporary file
            with open(temp_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write('\n')  # Add newline at end of file
                f.flush()
                # Force write to disk
                try:
                    os.fsync(f.fileno())
                except:
                    # fsync might not work on all systems, that's OK
                    pass
            
            # Replace the target in one filesystem operation. In particular,
            # never unlink first on Windows: a crash in that gap loses the
            # only committed copy of the JSON document.
            # Windows can transiently refuse the rename (WinError 5/32) while
            # an antivirus scan, indexer, or reader briefly holds the
            # destination. One such blip must not fail the write - a live
            # acceptance run lost an entire combat to a single WinError 5
            # here. Retry sharing contention patiently; nonretryable errors
            # still follow the existing error path below. A read-only target
            # is not contention: waiting cannot clear it, so the save stops
            # the session, or returns False for a caller that passed
            # on_read_only="raise" or "fail" (issue #654). The wait is reported
            # and, during a live turn, shown on screen (#653 item 6).
            while True:
                try:
                    with commit_guard() if commit_guard is not None else nullcontext():
                        os.replace(temp_path, filepath)
                    break
                except (PermissionError, OSError) as replace_error:
                    winerror = getattr(replace_error, "winerror", None)
                    if not retry_replace or winerror not in (5, 32):
                        raise
                    if winerror == 5 and replace_target_is_read_only(filepath):
                        if stop_on_read_only:
                            record_save_stop(filepath)
                            logger.warning(
                                "Stopping: the save to %s cannot finish, "
                                "the file is read-only (WinError 5)", filepath
                            )
                            raise ReadOnlySaveStop(filepath) from replace_error
                        logger.warning(
                            "Not retrying the write to %s: the file is "
                            "read-only (WinError 5)", filepath
                        )
                        raise
                    contention.tick(winerror)
            # Suppress success messages - only log errors
            # logger.info(f"Successfully wrote {filepath}")
            
            return True

        except (LiveProviderSuperseded, ReadOnlySaveStop):
            raise
        except Exception as e:
            logger.error(f"Error writing {filepath}: {e}")
            
            # Atomic replace leaves the original authoritative on every
            # pre-commit failure. Re-copying the backup over that intact file
            # would introduce a second, non-atomic corruption window.
            
            return False
            
        finally:
            contention.finish()
            if os.path.exists(temp_path) and (lock_acquired or not acquire_lock):
                try:
                    os.unlink(temp_path)
                except OSError as exc:
                    logger.warning("Could not clean temporary file %s: %s", temp_path, exc)
            # Always release lock
            if lock_acquired:
                self.release_lock(filepath)
    
    def read_json(self, filepath: str, acquire_lock: bool = False, *,
                  open_file=None, quiet=False) -> Optional[Dict[str, Any]]:
        """
        Safely read JSON file with optional locking.
        
        Args:
            filepath: Path to the JSON file
            acquire_lock: Whether to use file locking for read
            
        Returns:
            Dictionary containing JSON data, or None if error
        """
        filepath = str(filepath)
        lock_acquired = False
        
        try:
            # Acquire lock if requested (usually not needed for reads)
            if acquire_lock:
                self.acquire_lock(filepath)
                lock_acquired = True
            
            if open_file is None and not os.path.exists(filepath):
                if not quiet:
                    logger.warning(f"File not found: {filepath}")
                return None
            
            with (open_file or open)(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
                # Suppress success messages - only log errors
                # logger.debug(f"Successfully read {filepath}")
                return data
                
        except json.JSONDecodeError as e:
            if not quiet:
                logger.error(f"Invalid JSON in {filepath}: {e}")
            return None
        except Exception as e:
            if not quiet:
                logger.error(f"Error reading {filepath}: {e}")
            return None
        finally:
            if lock_acquired:
                self.release_lock(filepath)
    
    def cleanup_lock_files(self):
        """Drain only contexts owned by the calling process and thread."""
        owner = (os.getpid(), threading.get_ident())
        for key in list(self.lock_files):
            if key[:2] == owner:
                while key in self.lock_files:
                    self.release_lock(key[2])

# Global instance for convenience
atomic_writer = AtomicFileWriter()

# Convenience functions
def safe_write_json(filepath: str, data: Dict[str, Any], 
                   create_backup: bool = True, acquire_lock: bool = True,
                   *, commit_guard=None, on_read_only: str = ON_READ_ONLY_STOP) -> bool:
    """Atomically write JSON data to file"""
    return atomic_writer.write_json(filepath, data, create_backup, acquire_lock,
                                    commit_guard=commit_guard,
                                    on_read_only=on_read_only)

def safe_read_json(filepath: str, acquire_lock: bool = False, *,
                   open_file=None, quiet=False) -> Optional[Dict[str, Any]]:
    """Safely read JSON file"""
    if open_file is None and not quiet:
        return atomic_writer.read_json(filepath, acquire_lock)
    return atomic_writer.read_json(filepath, acquire_lock, open_file=open_file, quiet=quiet)

def cleanup_locks():
    """Clean up any remaining lock files"""
    atomic_writer.cleanup_lock_files()

# Example usage and migration guide
if __name__ == "__main__":
    # Test atomic write
    test_data = {"test": "data", "number": 42}
    
    print("Testing atomic file operations...")
    
    # Write test
    if safe_write_json("test_atomic.json", test_data):
        print("[OK] Write successful")
    else:
        print("[ERROR] Write failed")
    
    # Read test
    read_data = safe_read_json("test_atomic.json")
    if read_data == test_data:
        print("[OK] Read successful")
    else:
        print("[ERROR] Read failed")
    
    # Cleanup test file
    if os.path.exists("test_atomic.json"):
        os.unlink("test_atomic.json")
    if os.path.exists("test_atomic.json.bak"):
        os.unlink("test_atomic.json.bak")
    
    print("\nMigration guide:")
    print("Replace:")
    print('  with open("file.json", "w") as f:')
    print('      json.dump(data, f, indent=2)')
    print("\nWith:")
    print('  safe_write_json("file.json", data)')
    print("\nOr import and use:")
    print('  from utils.file_operations import safe_write_json, safe_read_json')
