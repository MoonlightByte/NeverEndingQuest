/**
 * FROZEN SOCKET CONTRACT — extracted from web/web_interface.py (2026-07-16 workflow
 * p4-frontend-inventory: 31 client->server handlers, 56 server->client emits;
 * 2026-08 map-tab workflow added request_map_data/map_data_response; the
 * server sends a spoiler-safe map projection, see types/map.ts).
 * This file is the single source of truth for every socket event the player app uses.
 * Do NOT add events here without verifying the server side exists.
 */

import type { MapDataPayload } from '../types/map'

// ---------- shared shapes ----------
export type MessageType =
  | 'narration'
  | 'user-input'
  | 'system'
  | 'info'
  | 'error'
  | 'startup'
  | 'debug'
  /** #882: composer text offered by the game; never shown in the log. */
  | 'input_suggestion';
export interface GameMessage {
  completed_check?: string;
  type: MessageType;
  content: string;
  timestamp?: string;
  /** Stable server identity used to merge cache/live/reconnect delivery. */
  message_id?: string;
  opening_action?: boolean;
  yield_button?: string;
  /** #1990: on an input_suggestion only; "lost_words" for words given back after a turn the game could not carry out. */
  reason?: string;
}

/** #2577: one deed a quest needs; the label is the author's, the state the engine's. */
export interface QuestPart { label: string; state: 'done' | 'failed' | 'open' }
export interface RequestMeta { request_id?: string }
export interface ResponseMeta { request_id?: string; revision?: number; server_instance_id?: string }

/**
 * Capabilities are additive and optional so a current player can still attach
 * to a server from before the React protocol existed.  In particular, the
 * client must not add a metadata argument to a historically zero-argument
 * event until the server explicitly advertises `request_metadata`.
 */
export interface UiProtocolCapabilities {
  protocol_version?: number;
  request_metadata?: boolean;
  roll_generations_and_receipts?: boolean;
  input_permission?: boolean;
}

export type PlayerDataResponse =
  | {
      dataType: 'stats' | 'inventory' | 'spells';
      data: Record<string, unknown> | null;
      error?: string;
      /** Benign empty state (no character created yet); never an error. */
      notice?: string;
      request_id?: string;
      revision?: number;
      server_instance_id?: string;
    }
  | {
      dataType: 'npcs';
      data: Array<Record<string, unknown>> | null;
      error?: string;
      request_id?: string;
      revision?: number;
      server_instance_id?: string;
    };

// ---------- client -> server (31) ----------
export interface CombatRollPrompt {
  kind: 'combat'; id: string; phase: 'attack' | 'damage' | 'check'; submitted: boolean;
  purposeLabel: string; label?: string; target?: string; mode?: string;
  dice: { count: number; sides: number; name?: string }[]
}

export interface RulesRollPrompt {
  id: string; characterName: string; label: string; faces: number;
  netMode: string; reason: string; submitted: boolean; dc?: number | null;
  dice?: { name: string; count: number; sides: number }[];
}

export type MapArtMode = 'builtin' | 'terrain' | 'illustrated'

export interface ClientEvents {
  confirm_hero_yield: { id: string };
  set_build_art: { build_id: string; mode: MapArtMode };
  submit_check_roll: { id: string; faces: number[] | null; submission?: string };
  // #1750: dice is the tray's typed faces, sent only beside its unchanged sentence.
  user_input: { input: string; setup_prompt?: string; submission?: string; dice?: { sides: number; face: number }[] };
  action: {
    action: 'listSaves' | 'saveGame' | 'restoreGame' | 'deleteSave' | 'nuclearReset' | 'recover_startup_handoff';
    parameters?: Record<string, unknown>;
  };
  start_game: undefined;
  user_exit: undefined;
  request_player_data: { dataType: 'stats' | 'inventory' | 'spells' | 'npcs'; request_id?: string };
  request_location_data: RequestMeta | undefined;
  request_party_data: RequestMeta | undefined;
  request_initiative_data: RequestMeta | undefined;
  request_plot_data: RequestMeta | undefined;
  request_storage_data: RequestMeta | undefined;
  request_ui_snapshot: RequestMeta | undefined;
  request_map_data: RequestMeta | undefined;
  request_npc_saves: { npcName: string };
  request_npc_skills: { npcName: string };
  request_npc_spells: { npcName: string };
  request_npc_inventory: { npcName: string };
  generate_image: { prompt: string; request_id?: string; source_message_id?: string; layout?: 'desktop' | 'mobile' };
  request_module_list: undefined;
  // --- local-edition operator settings (hidden when VITE_EDITION=hosted) ---
  get_companion_voices: undefined;
  set_companion_voices: { enabled: boolean };
  get_model_provider: undefined;
  set_model_provider: { provider: 'legacy' | 'openai' | 'gemini' | 'lmstudio' | 'claude' };
  get_local_endpoint: undefined;
  set_local_endpoint: { base_url: string; api_key?: string; model: string };
  get_openai_key: undefined;
  set_openai_key: { api_key: string };
  get_gemini_key: undefined;
  set_gemini_key: { api_key: string };
  get_claude_key: undefined;
  set_claude_key: { api_key: string };
  test_local_endpoint: { base_url: string; api_key?: string; model?: string };
  // --- operator/toolkit scope: NOT bound in the player app (toolkit page owns these) ---
  start_build: { map_art?: MapArtMode; module_name: string; narrative: string; num_areas: number; locations_per_area: number; per_area_locations?: number[] };
  cancel_build: undefined;
  generate_unified_assets: { module_name: string; assets: unknown[]; options: { overwrite: boolean; generate_images: boolean; generate_descriptions: boolean } };
  test_module_progress: undefined;
  trigger_update: undefined;
}

/**
 * Exact legacy Socket.IO packet arity for every client event.  Keep this table
 * exhaustive: Socket.IO distinguishes `emit("event")` from
 * `emit("event", {})`, and older Flask handlers with no `data` parameter will
 * raise a TypeError when handed the latter.
 */
export const CLIENT_EVENT_ARITY = {
  submit_check_roll: 1,
  confirm_hero_yield: 1,
  user_input: 1,
  action: 1,
  start_game: 0,
  user_exit: 0,
  request_player_data: 1,
  request_location_data: 0,
  request_party_data: 0,
  request_initiative_data: 0,
  request_plot_data: 0,
  request_storage_data: 0,
  request_ui_snapshot: 0,
  request_map_data: 0,
  request_npc_saves: 1,
  request_npc_skills: 1,
  request_npc_spells: 1,
  request_npc_inventory: 1,
  generate_image: 1,
  request_module_list: 0,
  get_companion_voices: 0,
  set_companion_voices: 1,
  get_model_provider: 0,
  set_model_provider: 1,
  get_local_endpoint: 0,
  set_local_endpoint: 1,
  get_openai_key: 0,
  set_openai_key: 1,
  get_gemini_key: 0,
  set_gemini_key: 1,
  get_claude_key: 0,
  set_claude_key: 1,
  test_local_endpoint: 1,
  set_build_art: 1,
  start_build: 1,
  cancel_build: 0,
  generate_unified_assets: 1,
  test_module_progress: 0,
  trigger_update: 0,
} as const satisfies Record<keyof ClientEvents, 0 | 1>;

// ---------- server -> client (57) ----------
export interface RestoreResult {
  message: string;
  pending?: boolean;
  restore_outcome?: 'selected_applied' | 'previous_restored' | 'unchanged' | 'recovery_required';
  can_resume?: boolean;
  restart_required?: boolean;
}

/**
 * #1271: the typed record of the model call that owns a processing status.
 * Every field is the server's own state; the client renders it from fixed
 * maps and never reads the status text.
 */
export interface WaitRecord {
  retryingTurn?: boolean
  /** The turn's reply is already on screen: this wait is the turn's finishing work. */
  afterReply?: boolean
  kind: 'provider_call';
  purpose: 'character_setup' | 'adventure_choice' | 'adventure_check' | 'starting_location' | 'level_up' | 'combat' | 'turn' | string;
  taskId: string;
  provider: string | null;
  providerName: string | null;
  /** The attempt in progress, or during a retry wait the next one. */
  attempt: number;
  maxAttempts: number | null;
  elapsedMs: number;
  phase: string | null;
  lastActivityMs: number | null;
  retryInMs: number | null;
}

/** #2072: one period of the hosted play allowance (typed; no money). */
export interface PlayAllowancePeriod { used_fraction: number; minutes_left_estimate: number | null; resets_at: string | null }
/** #2072: the hosted play allowance, sent only by a gateway world. `unavailable` after a failed read;
 * `refused_input` only to the page whose line was refused; `refused_start` only to the page whose start was
 * refused (nothing is starting). */
/** Why scene images are off for this session (typed; never the provider's text). */
export type SceneImagesReason = 'unsupported'
/** Whether scene images can be made this session: sent on connect and when it changes. `notify` (with
 * `message`) is set only on the change itself, so a page shows the popup once and a reload does not. */
export interface SceneImagesStatePayload {
  available: boolean
  reason?: SceneImagesReason | null
  tooltip?: string | null
  notify?: boolean
  message?: string
}

export interface PlayAllowancePayload {
  limited?: boolean
  state?: 'ok' | 'player_limit' | 'paused_for_everyone' | 'paused_for_account'
  day?: PlayAllowancePeriod
  week?: PlayAllowancePeriod
  resume_at?: string | null
  unavailable?: boolean
  refused_input?: string
  refused_submission?: string
  refused_start?: boolean
  /** A fight is live (D-TURN-1): the allowance locks neither the composer nor Start while it is true. */
  fight_live?: boolean
}

export interface InputPermission {
  setup_prompt?: string;
  launch_revision: number;
  revision: number;
  state: 'closed' | 'prompt' | 'play' | 'ended';
}

export interface CompressionStamp { compression_sequence?: number; server_instance_id?: string }

export interface HeroBinding { active: string; generation: number }
export interface HeroRow {
  id: string; name?: string; module?: string; modified?: number; draft?: boolean; unavailable?: boolean
}
export interface HeroEvents {
  list_heroes: undefined
  create_hero: HeroBinding & { operation_id: string }
  select_hero: HeroBinding & { operation_id: string; target: string }
}

export interface ServerEvents {
  hero_selection_changed: { operation_id: string };
  roll_prompt: { prompt: RulesRollPrompt | null; combat_roll?: CombatRollPrompt; roll_revision?: number; server_instance_id?: string; refused_submission?: string };
  input_queued: { submission: string };
  connected: {
    restart_button_label?: string;
    hero_bindings?: boolean;
    hero_binding?: { active: string | null; generation: number; original?: string | null; can_create?: boolean };
    data: string;
    capabilities?: UiProtocolCapabilities;
    queued_submissions?: string[];
    server_instance_id?: string;
  };
  version_status: { update_available: boolean; local_version: string; remote_version: string; message: string };
  cached_messages: GameMessage[];
  opening_action_closed: { message_id: string };
  game_resumed: { is_processing: boolean; message: string; status_message?: string; status_sequence?: number | null; wait?: WaitRecord | null; input_permission?: InputPermission };
  game_loop_ended: { input_permission?: InputPermission };
  input_permission_changed: InputPermission;
  game_output: GameMessage;
  debug_output: { type: 'debug'; content: string; timestamp: string };
  status_update: { message: string; is_processing: boolean; status_sequence?: number | null; recovery_required?: boolean; wait?: WaitRecord | null; input_permission?: InputPermission };
  startup_status: { status: 'in_progress' | 'ready' | 'failed'; phase: string; startupAttemptId?: string; input_permission?: InputPermission };
  game_started: { message: string };
  startup_recovery_response: { status: string; error?: string; retryAfterSeconds?: number; expectedStartupAttemptId?: string; playerMessage?: string };
  ui_state_snapshot: {
    resume_game?: boolean; missing_transcript?: boolean;
    roll_prompt?: RulesRollPrompt | null;
    combat_roll?: CombatRollPrompt;
    roll_revision?: number;
    request_id?: string;
    revision: number;
    server_instance_id: string;
    game_running: boolean;
    is_processing: boolean;
    status_message: string;
    status_sequence?: number | null;
    input_permission?: InputPermission;
    wait?: WaitRecord | null;
    startup?: { status: 'idle' | 'in_progress' | 'ready' | 'failed'; phase: string; startupAttemptId?: string };
    operations?: {
      restore?: RestoreResult | null;
      compression?: (CompressionStamp & Record<string, unknown> & { event?: string; status?: string }) | null;
      module?: ServerEvents['module_creation_progress'] | null;
      update?: { status: string; log: string[]; error?: string | null; complete?: string | null } | null;
    };
  };
  system_message: { content: string };
  error: { message: string };
  save_list_response: Array<Record<string, unknown>>;
  restore_complete: RestoreResult;
  reset_complete: { message: string };
  /** #1285: setup reset another adventure's save; its lines leave the log. */
  message_log_cleared: Record<string, never>;
  player_data_response: PlayerDataResponse;
  location_data_response: { data: { currentLocation: string; currentArea: string; currentLocationId: string; currentAreaId: string; time: string; day: number | string; month: string; year: number | string } | null; error?: string; request_id?: string; revision?: number; server_instance_id?: string };
  npc_details_response: { npcName: string; data: Record<string, unknown> | null; modalType: 'saves' | 'skills' | 'spells'; error?: string };
  npc_inventory_response: { npcName: string; data: unknown[] | null; error?: string };
  party_data_response: { members: Array<Record<string, unknown>>; location_npcs?: Array<Record<string, unknown>>; error?: string; request_id?: string; revision?: number; server_instance_id?: string };
  initiative_data_response: { active: boolean; party_defeated?: boolean; combatants: Array<Record<string, unknown>>; round?: number; recovery?: { required: boolean; message: string; actions: string[] } | null; error?: string; request_id?: string; revision?: number; server_instance_id?: string };
  plot_data_response: { data: { plotPoints: Array<{ id: string; title: string; description: string; status: string; sideQuests?: unknown[]; /** #2577: the deeds a quest in progress needs, by the engine's record; also on a side quest. */ parts?: QuestPart[]; partial?: boolean; lead?: string }>; moduleComplete?: boolean; moduleTitle?: string; /** #2577: the Leads note's lines; absent when unavailable. */ leads?: string[] } | null; error?: string; request_id?: string; revision?: number; server_instance_id?: string };
  storage_data_response: { data: Record<string, unknown>; error?: string; request_id?: string; revision?: number; server_instance_id?: string };
  map_data_response: { data: MapDataPayload | null; error?: string; request_id?: string; revision?: number; server_instance_id?: string };
  exit_acknowledged: { message: string };
  companion_voices_changed: { enabled: boolean };
  provider_changed: { provider: string };
  local_endpoint_changed: { base_url: string; model: string; has_key: boolean };
  /** keychain=false: a saved key lives in user_settings.json (#1399 G3). */
  openai_key_status: { has_key: boolean; keychain?: boolean };
  /** #1399 G1: the typed result of checking a saved key; never the key or provider text. */
  openai_key_check: {
    result: 'checking' | 'no_new_key' | 'accepted' | 'rejected' | 'rate_limited' | 'denied' | 'no_quota' | 'unreachable';
    has_key?: boolean; wait_seconds?: number | null; game_running?: boolean;
  };
  gemini_key_status: { has_key: boolean };
  claude_key_status: { has_key: boolean };
  local_endpoint_test_result: { ok: boolean; detail: string; reason?: 'hosted' };
  /** #1995: a hosted world refused a provider, key, endpoint, update or toolkit event. */
  settings_refused: { event: string; reason: 'hosted' };
  image_generated: { image_url: string; local_url?: string; prompt: string; request_id?: string; source_message_id?: string };
  image_generation_error: { message: string; request_id?: string; source_message_id?: string; reason?: SceneImagesReason };
  scene_images_state: SceneImagesStatePayload;
  play_allowance: PlayAllowancePayload;
  token_update: {
    tpm: number; rpm: number; total_tokens: number;
    /** #1388: the session cost line, typed numbers only (absent on the fallback emit). */
    spend?: {
      calls: number; usd: number; prompt: number; cached: number; completion: number;
      turn_calls: number; turn_usd: number; unpriced: number; possibly_billed: number;
      portraits: number; voice: number; priced_at: string;
      /** #2033: what an in-game module build cost, already inside calls and usd. */
      build_calls: number; build_usd: number;
      provider_kind: 'openai' | 'gemini' | 'local' | 'claude'; available: boolean;
    };
  };
  /** #214 D-214-4=A: background startup-welcome liveness (never input-locking). */
  welcome_progress: { message: string; kind?: 'opening_scene' | 'resume' };
  compression_start: CompressionStamp & { total_sections: number };
  compression_progress: CompressionStamp & { completed: number; total: number; from_cache: boolean };
  compression_complete: CompressionStamp & { reduction_percentage: number; original_size: number; compressed_size: number };
  compression_error: CompressionStamp & { error: string };
  episodic_upgrade_start: CompressionStamp & { completed: number; total: number; message: string; stage: string };
  episodic_upgrade_progress: CompressionStamp & { completed: number; total: number; message: string; stage: string };
  episodic_upgrade_complete: CompressionStamp & { completed: number; total: number; message: string; stage: string };
  module_list_response: Array<Record<string, unknown>>;
  // --- toolkit/operator scope (received only on toolkit page; typed for completeness) ---
  module_creation_progress: {
    map_art?: MapArtMode | null;
    art_status?: string;
    build_id?: string;
    stage: number;
    total_stages: number;
    stage_name: string;
    percentage: number;
    message: string;
    status?: string;
    terminal?: boolean;
    success?: boolean;
    error?: string;
  };
  generation_progress: { current: number; total: number; monster: string; percent: number };
  generation_complete: Record<string, unknown>;
  generation_error: { error: string };
  npc_portrait_progress: { current: number; total: number; npc_name: string; status: string };
  npc_generation_complete: { module_name: string; pack_name: string; successful: string[]; failed: string[]; total: number };
  build_started: { message: string };
  module_progress: { stage: number; stage_name: string; percentage: number; message: string };
  module_complete: { module_name: string; message: string };
  module_error: { error: string };
  unified_generation_progress: { percent: number; message: string; asset_id?: string; asset_name?: string; status?: string };
  unified_generation_complete: { success: boolean; message?: string; generated_count?: number; error?: string };
  update_log: { message: string };
  update_error: { error: string; busy?: true };
  update_complete: { message: string };
  bestiary_update_progress: { status: 'started'; requested: number; message: string; job_id: string };
  bestiary_update_complete: { requested: number; added: number; skipped: number; failed: number; error: string | null; success: boolean; status: string; message: string; job_id: string };
  bestiary_update_error: { requested: number; added: number; skipped: number; failed: number; error: string; success: false; status: 'failed'; job_id: string };
  npc_description_progress: { current: number; total: number; npc_name: string; status: 'success' | 'error'; error?: string; job_id: string };
  npc_description_complete: { job_id: string; success: boolean; status: string; module_name: string; provider: string; completed: number; failed: number; total: number; error?: string; errors?: unknown[] };
}

export type ClientEventName = keyof ClientEvents;
export type ServerEventName = keyof ServerEvents;
