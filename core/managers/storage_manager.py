# SPDX-FileCopyrightText: 2024 MoonlightByte
# SPDX-License-Identifier: Fair-Source-1.0
# License: See LICENSE file in the repository root
# This software is subject to the terms of the Fair Source License.

"""
NeverEndingQuest Core Engine - Storage Manager
Copyright (c) 2024 MoonlightByte
Licensed under Fair Source License 1.0

This software is free for non-commercial and educational use.
Commercial competing use is prohibited for 2 years from release.
See LICENSE file for full terms.
"""

# ============================================================================
# STORAGE_MANAGER.PY - PLAYER STORAGE SYSTEM WITH ATOMIC FILE PROTECTION
# ============================================================================
# 
# ARCHITECTURE ROLE: Player Storage Management Layer
# 
# This module implements a safe, atomic player storage system that allows
# players to create and manage storage containers at specific locations.
# All operations use backup/restore patterns to ensure data integrity.
# 
# KEY RESPONSIBILITIES:
# - Manage player-created storage containers
# - Execute atomic inventory transfers between characters and storage
# - Provide backup/restore functionality for all file operations
# - Validate all operations against schemas
# - Maintain storage persistence across sessions and modules
# 
# SAFETY FEATURES:
# - Atomic file operations with automatic rollback
# - Character file backup before inventory modifications
# - Storage file backup before any changes
# - Schema validation for all data structures
# - Full operation rollback on any failure
# 
# STORAGE DESIGN:
# - Central player_storage.json repository
# - Location-tied storage containers
# - Player-initiated storage creation only
# - Party-accessible storage by default
# ============================================================================

import json
import os
import copy
import shutil
import threading
import uuid
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple
from pathlib import Path
import jsonschema
from utils.encoding_utils import safe_json_load, safe_json_dump, sanitize_dict
from utils.module_path_manager import ModulePathManager
from utils.file_operations import safe_read_json, safe_write_json
from core.nql import ammunition as nql_ammunition, storage as nql_storage
from core.validation.character_validator import AICharacterValidator
from utils.character_sheet_contract import repair_required_ammunition_field
from utils.enhanced_logger import debug, info, warning, error, set_script_name

# Set script name for logging
set_script_name(__name__)

_STAGED_STORAGE_LOCK = threading.RLock()


def _storage_contents_message(containers: List[Dict[str, Any]]) -> str:
    """The DM's storage listing, the same on the direct and staged paths (#1612)."""
    return "Storage contains: %s" % json.dumps(containers, ensure_ascii=False)


class StorageManager:
    """Manages player storage with atomic file protection"""
    
    def __init__(self, *, ensure_storage: bool = True):
        """Initialize storage manager"""
        debug("INITIALIZATION: Starting StorageManager", category="storage_operations")
        self.storage_file = "player_storage.json"
        self.schema_file = "schemas/storage_action_schema.json"
        # Get current module from party tracker for consistent path resolution
        try:
            party_tracker = safe_json_load("party_tracker.json")
            current_module = party_tracker.get("module", "").replace(" ", "_") if party_tracker else None
            self.path_manager = ModulePathManager(current_module)
            debug(f"INITIALIZATION: Module path manager initialized for module: {current_module}", category="storage_operations")
        except Exception as e:
            warning(f"INITIALIZATION: Could not load party tracker, using default", category="storage_operations")
            self.path_manager = ModulePathManager()  # Fallback to reading from file
        self.character_validator = AICharacterValidator()
        if ensure_storage:
            self._ensure_storage_file_exists()

    @staticmethod
    def _initial_storage_data(timestamp: str) -> Dict[str, Any]:
        return {
            "version": "1.0.0",
            "lastUpdated": timestamp,
            "playerStorage": [],
        }
        
    def _ensure_storage_file_exists(self):
        """Ensure player storage file exists with proper structure"""
        if not os.path.exists(self.storage_file):
            initial_data = {
                "version": "1.0.0",
                "lastUpdated": datetime.now().isoformat(),
                "playerStorage": []
            }
            if safe_write_json(self.storage_file, initial_data):
                info(f"FILE_OP: Created new storage file: {self.storage_file}", category="file_operations")
            else:
                error(f"FILE_OP: Failed to create storage file: {self.storage_file}", category="file_operations")
            
    def _create_backup(self, file_path: str) -> str:
        """Create a timestamped backup of a file"""
        if not os.path.exists(file_path):
            return None
            
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup_path = f"{file_path}.backup_{timestamp}"
        shutil.copy2(file_path, backup_path)
        return backup_path
        
    def _restore_backup(self, original_path: str, backup_path: str):
        """Restore a file from backup"""
        if backup_path and os.path.exists(backup_path):
            shutil.copy2(backup_path, original_path)
            os.remove(backup_path)
            
    def _cleanup_backup(self, backup_path: str):
        """Remove backup file after successful operation"""
        if backup_path and os.path.exists(backup_path):
            os.remove(backup_path)
            
    def _validate_storage_operation(self, operation: Dict[str, Any]) -> bool:
        """Validate storage operation against schema"""
        try:
            if os.path.exists(self.schema_file):
                schema = safe_json_load(self.schema_file)
                jsonschema.validate(operation, schema)
            return True
        except (jsonschema.ValidationError, Exception) as e:
            error(f"VALIDATION: Storage operation validation failed", exception=e, category="storage_operations")
            return False
            
    def _find_item_in_character(self, character_data: Dict[str, Any], item_name: str, quantity: int) -> Tuple[bool, int, Dict[str, Any]]:
        """Find and validate item in character inventory"""
        # #366: the typed ammunition row is the stock first, as the engine
        # transaction takes it; a read-only view for the checks below.
        found = nql_ammunition.declared_row(character_data, item_name)
        if found is not None:
            row = found[1]
            view = {"item_name": row["name"], "quantity": row["quantity"], "item_type": "ammunition"}
            return row["quantity"] >= quantity, row["quantity"], view
        equipment = character_data.get("equipment", [])
        
        for item in equipment:
            if item.get("item_name") == item_name:
                available_quantity = item.get("quantity", 1)
                if available_quantity >= quantity:
                    return True, available_quantity, item
                else:
                    return False, available_quantity, item
                    
        return False, 0, None
        
    def _remove_item_from_character(self, character_data: Dict[str, Any], item_name: str, quantity: int) -> bool:
        """Remove item from character inventory"""
        equipment = character_data.get("equipment", [])
        
        for i, item in enumerate(equipment):
            if item.get("item_name") == item_name:
                current_quantity = item.get("quantity", 1)
                if current_quantity >= quantity:
                    if current_quantity == quantity:
                        # Remove item completely
                        equipment.pop(i)
                    else:
                        # Reduce quantity
                        item["quantity"] = current_quantity - quantity
                    return True
                    
        return False
        
    def _add_item_to_character(self, character_data: Dict[str, Any], item_data: Dict[str, Any], quantity: int):
        """Add item to character inventory"""
        equipment = character_data.get("equipment", [])
        
        # Check if item already exists in inventory
        for item in equipment:
            if item.get("item_name") == item_data["item_name"]:
                item["quantity"] = item.get("quantity", 1) + quantity
                return
                
        # Add new item to inventory
        new_item = item_data.copy()
        new_item["quantity"] = quantity
        equipment.append(new_item)
        
    def _validate_character_before_write(self, character_data: Dict[str, Any], before: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Run the contract repair and AI validation on the in-memory sheet,
        so the character and storage files can be written together (#391).
        Provider failure keeps the deterministic repairs (fail-open, as before)."""
        repaired, _repair_changes = repair_required_ammunition_field(character_data)
        result = self.character_validator.validate_and_correct_character_smart_with_result(repaired, before=before)
        if not result.success:
            warning(
                f"Character validation failed open before storage write: {result.error or 'validation unavailable'}",
                category="storage_operations",
            )
        return result.data

    def _find_storage_at_location(self, location_id: str) -> List[Dict[str, Any]]:
        """Find all storage containers at a specific location"""
        storage_data = safe_read_json(self.storage_file)
        if not storage_data:
            return []
        return [
            storage for storage in storage_data.get("playerStorage", [])
            if storage.get("locationId") == location_id
        ]
        
    def _get_location_info(self, location_description: str) -> Tuple[str, str, str, str]:
        """Get location information from description"""
        # This is a simplified implementation
        # In practice, this would use AI or lookup tables to map descriptions to IDs
        
        # For now, get current location from party tracker
        try:
            party_data = safe_json_load("party_tracker.json")
            current_location_id = party_data.get("worldConditions", {}).get("currentLocationId", "UNKNOWN")
            current_location_name = party_data.get("worldConditions", {}).get("currentLocation", "Unknown Location")
            current_area_id = party_data.get("worldConditions", {}).get("currentAreaId", "UNKNOWN")
            current_area_name = party_data.get("worldConditions", {}).get("currentArea", "Unknown Area")
            
            return current_location_id, current_location_name, current_area_id, current_area_name
        except:
            return "UNKNOWN", "Unknown Location", "UNKNOWN", "Unknown Area"
            
    def create_storage(self, operation: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new storage container"""
        debug(f"STATE_CHANGE: Creating storage for character '{operation.get('character')}'", category="storage_operations")
        
        if not self._validate_storage_operation(operation):
            return {"success": False, "error": "Invalid storage operation"}
            
        storage_backup = None
        
        try:
            # Create backup of storage file
            storage_backup = self._create_backup(self.storage_file)
            if storage_backup:
                debug(f"FILE_OP: Created backup: {storage_backup}", category="file_operations")
            
            # Load current storage data
            storage_data = safe_read_json(self.storage_file)
            if not storage_data:
                storage_data = {"playerStorage": []}
            
            # Get location information
            location_id, location_name, area_id, area_name = self._get_location_info(
                operation.get("location_description", "")
            )
            
            # Generate unique storage ID
            storage_id = f"storage_{uuid.uuid4().hex[:8]}"
            
            # Create storage entry
            new_storage = {
                "id": storage_id,
                "deviceType": operation["storage_type"],
                # #373: an empty name is unnamed, as on the staged path below.
                "deviceName": operation.get("storage_name") or f"{operation['storage_type'].title()} at {location_name}",
                "locationId": location_id,
                "locationName": location_name,
                "areaId": area_id,
                "areaName": area_name,
                "contents": [],
                "createdBy": operation["character"],
                "createdDate": datetime.now().isoformat(),
                "accessibility": "party",
                "lastAccessed": datetime.now().isoformat(),
                "accessLog": [
                    {
                        "character": operation["character"],
                        "action": "create",
                        "timestamp": datetime.now().isoformat()
                    }
                ]
            }
            
            # Add to storage data
            storage_data["playerStorage"].append(new_storage)
            storage_data["lastUpdated"] = datetime.now().isoformat()
            
            # Save updated storage data
            if not safe_write_json(self.storage_file, storage_data):
                raise Exception("Failed to save storage data")
            
            # Clean up backup
            self._cleanup_backup(storage_backup)
            
            info(f"SUCCESS: Created {operation['storage_type']} '{new_storage['deviceName']}' with ID {storage_id}", category="storage_operations")
            
            return {
                "success": True,
                "storage_id": storage_id,
                "message": f"Created {operation['storage_type']} at {location_name}"
            }
            
        except Exception as e:
            # Restore backup on failure
            if storage_backup:
                self._restore_backup(self.storage_file, storage_backup)
                warning(f"FAILURE: Storage creation failed, restored backup", category="storage_operations")
                
            error(f"FAILURE: Failed to create storage - {str(e)}", category="storage_operations")
            return {"success": False, "error": f"Failed to create storage: {str(e)}"}
            
    def store_item(self, operation: Dict[str, Any]) -> Dict[str, Any]:
        """Store an item in a storage container"""
        item_desc = operation.get("item_name", "multiple items") if "item_name" in operation else "multiple items"
        debug(f"STATE_CHANGE: Character '{operation.get('character')}' storing {item_desc}", category="storage_operations")
        
        if not self._validate_storage_operation(operation):
            return {"success": False, "error": "Invalid storage operation"}
            
        character_backup = None
        storage_backup = None
        
        try:
            # Get character file path
            character_file = self.path_manager.get_character_path(operation["character"])
            debug(f"FILE_OP: Loading character from {character_file}", category="file_operations")
            
            # Load character data
            character_data = safe_read_json(character_file)
            character_before = copy.deepcopy(character_data) if character_data else None
            if not character_data:
                raise Exception(f"Could not load character data for {operation['character']}")
            
            # Handle both single item and multi-item operations
            items_to_store = []
            if "items" in operation:
                # Multi-item operation
                for item_info in operation["items"]:
                    has_item, available_quantity, item_data = self._find_item_in_character(
                        character_data, item_info["item_name"], item_info["quantity"]
                    )
                    if not has_item:
                        raise Exception(f"Character does not have {item_info['item_name']}")
                    if available_quantity < item_info["quantity"]:
                        raise Exception(f"Character only has {available_quantity} {item_info['item_name']}, requested {item_info['quantity']}")
                    items_to_store.append((item_info["item_name"], item_info["quantity"], item_data))
            else:
                # Single item operation
                has_item, available_quantity, item_data = self._find_item_in_character(
                    character_data, operation["item_name"], operation["quantity"]
                )
                if not has_item:
                    raise Exception(f"Character does not have {operation['item_name']}")
                if available_quantity < operation["quantity"]:
                    raise Exception(f"Character only has {available_quantity} {operation['item_name']}, requested {operation['quantity']}")
                items_to_store.append((operation["item_name"], operation["quantity"], item_data))

            # Equipment changes belong to the character tool, before ownership moves.
            # (The engine also refuses to place a worn item; this early check keeps
            # the DM-facing facts contract without touching any file.)
            equipped_items = [
                {"item_name": item_data["item_name"], "quantity": quantity, "equipped": True}
                for name, quantity, item_data in items_to_store
                if item_data.get("equipped") is True
            ]
            if equipped_items:
                return {
                    "success": False,
                    "error_code": "equipment_prerequisite",
                    "error": "Selected items are still equipped; no items were stored",
                    "facts": {"character": operation["character"], "items": equipped_items},
                }

            # Back up before any write, including implicit container creation.
            character_backup = self._create_backup(character_file)
            storage_backup = self._create_backup(self.storage_file)

            # Get or create storage
            storage_id = operation.get("storage_id")
            if not storage_id:
                # Create new storage first
                create_operation = {
                    "action": "create_storage",
                    "character": operation["character"],
                    "storage_type": operation.get("storage_type", "chest"),
                    "location_description": operation.get("location_description", "")
                }
                if "storage_name" in operation:
                    create_operation["storage_name"] = operation["storage_name"]
                create_result = self.create_storage(create_operation)
                if not create_result["success"]:
                    raise Exception(f"Failed to create storage: {create_result['error']}")
                storage_id = create_result["storage_id"]
                
            # Load storage data
            storage_data = safe_read_json(self.storage_file)
            if not storage_data:
                storage_data = {"playerStorage": []}
            
            # Find the storage container
            storage_container = None
            for storage in storage_data["playerStorage"]:
                if storage["id"] == storage_id:
                    storage_container = storage
                    break
                    
            if not storage_container:
                raise Exception(f"Storage container {storage_id} not found")
                
            # The engine moves the stock (core/nql/storage.py): it checks stock,
            # worn state and location, commits once, and both records below are
            # rewritten from its custody facts. No quantity is computed here.
            outcome = nql_storage.transact(character_data, storage_data, storage_container, operation,
                                           reserved=nql_storage.held_ids_on_disk())
            if not outcome.ok:
                raise Exception(outcome.reason)
            character_data = outcome.character
            storage_container.clear()
            storage_container.update(outcome.container)
            stored_item_names = [f"{quantity} {item_name}" for item_name, quantity in outcome.moved]
                
            # Update access log
            storage_container["lastAccessed"] = datetime.now().isoformat()
            if "items" in operation:
                # Multi-item log entry
                storage_container["accessLog"].append({
                    "character": operation["character"],
                    "action": "store_items",
                    "items": [{"item": name, "quantity": qty} for name, qty, _ in items_to_store],
                    "timestamp": datetime.now().isoformat()
                })
            else:
                # Single item log entry
                storage_container["accessLog"].append({
                    "character": operation["character"],
                    "action": "store_item",
                    "item": operation["item_name"],
                    "quantity": operation["quantity"],
                    "timestamp": datetime.now().isoformat()
                })
            
            # Validate the debited sheet in memory (#391): the model validation
            # runs before either file is touched, so the character and the
            # container are written back to back instead of ~20 s apart.
            character_data = self._validate_character_before_write(character_data, before=character_before)

            # Save updated character data
            if not safe_write_json(character_file, character_data):
                raise Exception("Failed to save character data")
            
            # Save updated storage data
            if not safe_write_json(self.storage_file, storage_data):
                raise Exception("Failed to save storage data")
            
            # Clean up backups
            self._cleanup_backup(character_backup)
            self._cleanup_backup(storage_backup)
            
            # Create success message
            if "items" in operation:
                message = f"Stored {', '.join(stored_item_names)} in {storage_container['deviceName']}"
            else:
                message = f"Stored {operation['quantity']} {operation['item_name']} in {storage_container['deviceName']}"
            
            info(f"SUCCESS: {message}", category="storage_operations")
            
            return {
                "success": True,
                "message": message
            }
            
        except Exception as e:
            # Restore backups on failure
            if character_backup:
                self._restore_backup(character_file, character_backup)
            if storage_backup:
                self._restore_backup(self.storage_file, storage_backup)
            
            error(f"FAILURE: Failed to store item - {str(e)}", category="storage_operations")    
            return {"success": False, "error": f"Failed to store item: {str(e)}"}
            
    def retrieve_item(self, operation: Dict[str, Any]) -> Dict[str, Any]:
        """Retrieve an item from a storage container"""
        item_desc = operation.get("item_name", "multiple items") if "item_name" in operation else "multiple items"
        debug(f"STATE_CHANGE: Character '{operation.get('character')}' retrieving {item_desc}", category="storage_operations")
        
        if not self._validate_storage_operation(operation):
            return {"success": False, "error": "Invalid storage operation"}
            
        character_backup = None
        storage_backup = None
        
        try:
            # Get character file path
            character_file = self.path_manager.get_character_path(operation["character"])
            
            # Create backups
            character_backup = self._create_backup(character_file)
            storage_backup = self._create_backup(self.storage_file)
            
            # Load data
            character_data = safe_read_json(character_file)
            character_before = copy.deepcopy(character_data) if character_data else None
            if not character_data:
                raise Exception(f"Could not load character data for {operation['character']}")
            storage_data = safe_read_json(self.storage_file)
            if not storage_data:
                storage_data = {"playerStorage": []}
            
            # Find storage container
            storage_container = None
            for storage in storage_data["playerStorage"]:
                if storage["id"] == operation["storage_id"]:
                    storage_container = storage
                    break
                    
            if not storage_container:
                raise Exception(f"Storage container {operation['storage_id']} not found")
                
            # Handle both single item and multi-item operations
            items_to_retrieve = []
            if "items" in operation:
                # Multi-item operation
                for item_info in operation["items"]:
                    # Find item in storage and validate availability
                    stored_item = None
                    for item in storage_container["contents"]:
                        if item.get("item_name") == item_info["item_name"]:
                            stored_item = item
                            break
                            
                    if not stored_item:
                        raise Exception(f"{item_info['item_name']} not found in storage")
                        
                    available_quantity = nql_storage.stored_quantity(storage_container["contents"], stored_item)
                    if available_quantity < item_info["quantity"]:
                        raise Exception(f"Storage only has {available_quantity} {item_info['item_name']}, requested {item_info['quantity']}")
                        
                    items_to_retrieve.append((item_info["item_name"], item_info["quantity"], stored_item))
            else:
                # Single item operation
                stored_item = None
                for item in storage_container["contents"]:
                    if item.get("item_name") == operation["item_name"]:
                        stored_item = item
                        break
                        
                if not stored_item:
                    raise Exception(f"{operation['item_name']} not found in storage")
                    
                available_quantity = nql_storage.stored_quantity(storage_container["contents"], stored_item)
                if available_quantity < operation["quantity"]:
                    raise Exception(f"Storage only has {available_quantity} {operation['item_name']}, requested {operation['quantity']}")
                    
                items_to_retrieve.append((operation["item_name"], operation["quantity"], stored_item))
            
            # The engine moves the stock back (core/nql/storage.py); see store_item.
            outcome = nql_storage.transact(character_data, storage_data, storage_container, operation,
                                           reserved=nql_storage.held_ids_on_disk())
            if not outcome.ok:
                raise Exception(outcome.reason)
            character_data = outcome.character
            storage_container.clear()
            storage_container.update(outcome.container)
            retrieved_item_names = [f"{quantity} {item_name}" for item_name, quantity in outcome.moved]
            
            # Update access log
            storage_container["lastAccessed"] = datetime.now().isoformat()
            if "items" in operation:
                # Multi-item log entry
                storage_container["accessLog"].append({
                    "character": operation["character"],
                    "action": "retrieve_items",
                    "items": [{"item": name, "quantity": qty} for name, qty, _ in items_to_retrieve],
                    "timestamp": datetime.now().isoformat()
                })
            else:
                # Single item log entry
                storage_container["accessLog"].append({
                    "character": operation["character"],
                    "action": "retrieve_item",
                    "item": operation["item_name"],
                    "quantity": operation["quantity"],
                    "timestamp": datetime.now().isoformat()
                })
            
            # Validate the credited sheet in memory (#391) before both writes.
            character_data = self._validate_character_before_write(character_data, before=character_before)

            # Save updated character data
            if not safe_write_json(character_file, character_data):
                raise Exception("Failed to save character data")
            
            # Save updated storage data
            if not safe_write_json(self.storage_file, storage_data):
                raise Exception("Failed to save storage data")
            
            # Clean up backups
            self._cleanup_backup(character_backup)
            self._cleanup_backup(storage_backup)
            
            # Generate success message
            if "items" in operation:
                message = f"Retrieved {', '.join(retrieved_item_names)} from {storage_container['deviceName']}"
            else:
                message = f"Retrieved {operation['quantity']} {operation['item_name']} from {storage_container['deviceName']}"
            
            info(f"SUCCESS: {message}", category="storage_operations")
            
            return {
                "success": True,
                "message": message
            }
            
        except Exception as e:
            # Restore backups on failure
            if character_backup:
                self._restore_backup(character_file, character_backup)
            if storage_backup:
                self._restore_backup(self.storage_file, storage_backup)
            
            error(f"FAILURE: Failed to retrieve item - {str(e)}", category="storage_operations")
            return {"success": False, "error": f"Failed to retrieve item: {str(e)}"}

    def prepare_staged_operation(
        self,
        operation: Dict[str, Any],
        operation_id: str,
        base_sheets=None,
        reserved_ids=None,
    ) -> Dict[str, Any]:
        """Freeze one travel-owned storage mutation before its first write.

        #1567: ``base_sheets`` maps a path to an earlier travel sibling's frozen
        value (the storage file or a character sheet), which this sibling is
        frozen on instead of the disk; ``reserved_ids`` are the item ids those
        earlier siblings hold, so a new id steps past them as it does past disk."""
        operation = _create_with_items_as_store(operation)
        if not self._validate_storage_operation(operation):
            raise ValueError("invalid storage operation")
        action = operation.get("action")
        if action not in {"create_storage", "store_item", "retrieve_item", "view_storage"}:
            raise ValueError("unsupported storage operation")

        timestamp = datetime.now().isoformat()
        base_storage = base_sheets(self.storage_file) if base_sheets else None
        if base_storage is not None:
            # The earlier sibling's after is on disk by the time this applies.
            storage_exists = True
            storage_before = copy.deepcopy(base_storage)
        else:
            storage_exists = os.path.exists(self.storage_file)
            storage_before = safe_read_json(self.storage_file) if storage_exists else None
        if storage_exists and not isinstance(storage_before, dict):
            raise RuntimeError("player storage is unreadable")
        storage_working = copy.deepcopy(
            storage_before
            if storage_exists
            else self._initial_storage_data(timestamp)
        )
        storage_working.setdefault("playerStorage", [])
        character_path = None
        character_before = None
        character_after = None

        if action == "view_storage":
            location_id = operation.get("location_id")
            visible = [
                item
                for item in storage_working.get("playerStorage", [])
                if not location_id or item.get("locationId") == location_id
            ]
            return {
                "kind": "storageInteraction",
                "operation_id": operation_id,
                "operation": copy.deepcopy(operation),
                "status": "staged",
                "storage": None,
                "character": None,
                "message": _storage_contents_message(visible),
                "validation": {"status": "not_applicable"},
            }

        def new_container():
            location_id, location_name, area_id, area_name = self._get_location_info(
                operation.get("location_description", "")
            )
            storage_id = operation.get("storage_id") or "storage_%s" % operation_id.split("-")[0]
            return {
                "id": storage_id,
                "deviceType": operation.get("storage_type", "chest"),
                "deviceName": operation.get("storage_name")
                or "%s at %s"
                % (operation.get("storage_type", "chest").title(), location_name),
                "locationId": location_id,
                "locationName": location_name,
                "areaId": area_id,
                "areaName": area_name,
                "contents": [],
                "createdBy": operation.get("character"),
                "createdDate": timestamp,
                "accessibility": "party",
                "lastAccessed": timestamp,
                "accessLog": [
                    {
                        "character": operation.get("character"),
                        "action": "create",
                        "timestamp": timestamp,
                    }
                ],
            }

        if action == "create_storage":
            container = new_container()
            if any(
                item.get("id") == container["id"]
                for item in storage_working["playerStorage"]
            ):
                raise RuntimeError("staged storage identity already exists")
            storage_working["playerStorage"].append(container)
            message = "Created %s at %s" % (
                container["deviceType"],
                container["locationName"],
            )
        else:
            character_path = self.path_manager.get_character_path(operation["character"])
            base_character = base_sheets(character_path) if base_sheets else None
            character_before = (
                copy.deepcopy(base_character) if base_character is not None
                else safe_read_json(character_path)
            )
            if not isinstance(character_before, dict):
                raise RuntimeError("storage character is unavailable")
            character_after = copy.deepcopy(character_before)
            storage_id = operation.get("storage_id")
            container = next(
                (
                    item
                    for item in storage_working["playerStorage"]
                    if item.get("id") == storage_id
                ),
                None,
            )
            if action == "store_item" and container is None and not storage_id:
                container = new_container()
                storage_working["playerStorage"].append(container)
            if container is None:
                raise ValueError("referenced storage container does not exist")

            requested = operation.get("items")
            if not isinstance(requested, list):
                requested = [
                    {
                        "item_name": operation.get("item_name"),
                        "quantity": operation.get("quantity"),
                    }
                ]
            for item_request in requested:
                item_name = item_request.get("item_name")
                quantity = item_request.get("quantity")
                if not isinstance(item_name, str) or not isinstance(quantity, int) or quantity <= 0:
                    raise ValueError("storage item and quantity must be exact")
            # The engine stages the move (core/nql/storage.py): same transaction
            # as the immediate path, applied to the working copies.
            outcome = nql_storage.transact(character_after, storage_working, container, operation,
                                           request_id="storage:%s" % operation_id,
                                           reserved=nql_storage.held_ids_on_disk() | set(reserved_ids or ()))
            if not outcome.ok:
                if outcome.worn_items:
                    raise ValueError("selected items are still equipped")
                raise ValueError(outcome.reason)
            character_after = outcome.character
            container.clear()
            container.update(outcome.container)
            moved_names = ["%s %s" % (quantity, item_name) for item_name, quantity in outcome.moved]

            event_action = "store_items" if action == "store_item" else "retrieve_items"
            container["lastAccessed"] = timestamp
            container.setdefault("accessLog", []).append(
                {
                    "character": operation["character"],
                    "action": event_action,
                    "items": copy.deepcopy(requested),
                    "timestamp": timestamp,
                }
            )
            verb = "Stored" if action == "store_item" else "Retrieved"
            preposition = "in" if action == "store_item" else "from"
            message = "%s %s %s %s" % (
                verb,
                ", ".join(moved_names),
                preposition,
                container["deviceName"],
            )

            validator = AICharacterValidator()
            validation = validator.validate_and_correct_character_smart_with_result(
                character_after,
                before=character_before,
                max_attempts=1,
            )
            character_after = validation.data
            validation_record = {
                "status": "accepted" if validation.success else "attempted_unavailable",
                "fallback": not validation.success,
            }

        storage_working["lastUpdated"] = timestamp
        return {
            "kind": "storageInteraction",
            "operation_id": operation_id,
            "operation": copy.deepcopy(operation),
            "status": "staged",
            "storage": {
                "path": self.storage_file,
                "before_exists": storage_exists,
                "before": copy.deepcopy(storage_before),
                "after": storage_working,
            },
            "character": (
                {
                    "path": character_path,
                    "before": character_before,
                    "after": character_after,
                }
                if character_path
                else None
            ),
            "message": message,
            "validation": (
                validation_record
                if character_path
                else {"status": "not_applicable"}
            ),
        }

    @staticmethod
    def apply_staged_operation(receipt: Dict[str, Any]) -> str:
        """Converge the exact staged character/storage values without replay."""
        storage_target = receipt.get("storage")
        character_target = receipt.get("character")
        if storage_target is None and character_target is None:
            return "committed"
        with _STAGED_STORAGE_LOCK:
            targets = [
                target
                for target in (character_target, storage_target)
                if isinstance(target, dict)
            ]
            states = []
            for target in targets:
                exists = os.path.exists(target["path"])
                # #2608: the receipt comes from the checkpoint, whose writer cleans text; a sheet can hold the
                # raw character (Hunter's Mark with a curly apostrophe).
                current = sanitize_dict(safe_read_json(target["path"])) if exists else None
                before_exists = target.get("before_exists", True)
                if current == target["after"] and exists:
                    states.append("after")
                elif current == target.get("before") and exists == before_exists:
                    states.append("before")
                else:
                    return "blocked_conflict"
            for target, state in zip(targets, states):
                if state == "before" and not safe_write_json(
                    target["path"], copy.deepcopy(target["after"])
                ):
                    raise RuntimeError("staged storage target write failed")
            for target in targets:
                if safe_read_json(target["path"]) != target["after"]:
                    raise RuntimeError("staged storage target verification failed")
        return "committed"
            
    def view_storage(self, location_id: str = None) -> Dict[str, Any]:
        """View storage containers at a location"""
        try:
            storage_data = safe_read_json(self.storage_file)
            if not storage_data:
                storage_data = {"playerStorage": []}
            
            if location_id:
                # Get storage at specific location
                location_storage = self._find_storage_at_location(location_id)
            else:
                # Get all storage
                location_storage = storage_data.get("playerStorage", [])
                
            storage_info = []
            for storage in location_storage:
                storage_info.append({
                    "id": storage["id"],
                    "name": storage["deviceName"],
                    "type": storage["deviceType"],
                    "location": storage["locationName"],
                    "contents": storage["contents"],
                    "created_by": storage["createdBy"],
                    "last_accessed": storage["lastAccessed"]
                })
                
            return {
                "success": True,
                "storage": storage_info,
                "count": len(storage_info),
                "message": _storage_contents_message(location_storage),
            }
            
        except Exception as e:
            return {"success": False, "error": f"Failed to view storage: {str(e)}"}
            
    def get_storage_at_location(self, location_id: str) -> List[Dict[str, Any]]:
        """Get all storage containers at a specific location"""
        try:
            return self._find_storage_at_location(location_id)
        except:
            return []

# Convenience functions for external use
def get_storage_manager() -> StorageManager:
    """Get storage manager instance"""
    return StorageManager()

def _create_with_items_as_store(operation: Dict[str, Any]) -> Dict[str, Any]:
    """A create_storage that names items is a store into a new container
    (#377): the existing create-then-store path, where the engine moves the
    stock. A plain create is returned unchanged."""
    if (isinstance(operation, dict) and operation.get("action") == "create_storage"
            and (operation.get("items") or operation.get("item_name"))):
        operation = dict(operation, action="store_item")
        operation.pop("storage_id", None)
    return operation

def execute_storage_operation(operation: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a storage operation"""
    manager = get_storage_manager()
    operation = _create_with_items_as_store(operation)
    
    action = operation.get("action")
    
    if action == "create_storage":
        return manager.create_storage(operation)
    elif action == "store_item":
        return manager.store_item(operation)
    elif action == "retrieve_item":
        return manager.retrieve_item(operation)
    elif action == "view_storage":
        location_id = operation.get("location_id")
        return manager.view_storage(location_id)
    else:
        return {"success": False, "error": f"Unknown storage action: {action}"}
