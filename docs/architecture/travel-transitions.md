# Travel and Transitions

## T065 prompt trim and review limits (2026-10-20; D-COST-3 and D-COST-4, #193)

The validator prompt no longer states rules that code enforces (#1320). Transition order
(exactly one transitionLocation, first) and the cross-module pair (updatePartyTracker
then one updateTime) are main.py's invalid_transition_actions retries. Route validity is
pre_validate_transition (core/ai/action_handler.py), whose reason codes main.py turns into
typed retry corrections. T065 still judges what may follow a transition (the one-turn
boundary, including the #594 CHECK RESULTS exception) and same-location moves. A paired
replay of 50 recorded T065 inputs lost no transition reject (kit
agents/play/records/t065-trim-step1). Rejected drafts per turn stay capped at
_DM_REVIEW_REJECTION_LIMIT = 10 (#488), counted across all review stages. An exhausted
turn ends without change and shows the same authored fail-forward line as T065.

## #248 implementation candidate (2026-09-06; acceptance pending)

Interrupted-travel recovery now runs through the same inspector and v2 continuation before gameplay input, not inside the next player turn. Startup ownership begins before the ordered module-completion drain. T013/T063/T064 and existing receipts remain unchanged; no new crash store or replacement arrival. A retained conflict keeps control-only recovery active. Normal route/atlas/guardian validation is unchanged.

These statements describe the working implementation, not verified live acceptance.

Purpose: Convert one accepted travel intent into a canonical destination commit,
recoverable departure effects, and one destination-grounded narrated arrival.

Verified against NeverEndingQuest `20f2b0eaf142c33b7f509ce072b55c6a799dfe66` on 2026-09-01. Policy pointers refer to live [issue #193](https://github.com/MoonlightByte/NeverEndingQuest/issues/193), v2.3 at verification time.

## Authority table

| Datum | Single source of truth | Commit or acceptance point |
|---|---|---|
| Immediate intent and action family | Actual player input and normalized T067 `actions[]` | Applicable T114, T065 and route approval precede processing |
| One-beat semantic boundary | T065 exact verdict | Invalid candidate returns to T067 correction with no mutation |
| Route and topology | Request-bound `ApprovedTransitionPlan` from active-module disk | Identity reverified under transition lock before movement |
| Current location | `party_tracker.json.worldConditions` | Atomic destination write occurs before departure effects/prose |
| Recovery progress | `pending_location_transition.json` v2 checkpoint | Receipt advances after each durable step; an unparseable `journal.json` is set aside before a staged departure finishes (#636); removed after completion |
| Origin departure | Checkpoint preimages plus canonical origin area/journal | Receipt-based reconcile after movement; T091 also reconciles the current location's `monsters[]` when a fight ends |
| Player-facing travel prose | Committed destination/roster and retained narration identity | T013/T063/T064 retained, projection-checked, then published |
| Conversation atlas | Fresh rendering of current module area files | Advisory T067 context only; not movement authorization |
| Cross-module target | Canonical target-module projection | Root checkpoint then party-module transition publication |

## Flow

Local-party/shared-review delta checked on 2026-09-06 in the uncommitted guardian integration based on `185f8997a5055521f04fe7a55ca908a41f0d412f`; older flow anchors retain their stated pins. Doctrine: live #193, D-NPC-PARTY-1 and D-NPC-PARTY-6. Combined-code live acceptance remains pending.

The DM and validator distinguish local companion scouting from party travel and genuine membership changes. Requests for player-directed companion missions in another location are corrected agentically, not converted into travel or dismissal. Existing updatePartyNPCs leaving/rejoining remains a membership operation, and it names the companion by occupantId (or rosterSlot for a companion saved before ids); departure context is not remote-mission authority. An updatePartyTracker that carries partyNPCs is refused and the DM answers again. Occupant actions refuse a current companion's id; a companion's person joins and leaves the world only through the party change. The DM Note shows each companion's id or [slot n] and, after Party stats, the joined people no row carries. T067 receives the common DM Note; T065 separately receives raw player intent and its own validation prompt. PR299's existing in-place roster/travel cancellation and the destination-first party-travel transaction remain unchanged. References: main common DM Note/validation assembly, action_handler.update_party_npcs, and the full/compact local-party prompt blocks. Lifecycle regression coverage: #304; known rejoin defect: #298.

Cancellation establishes only that party travel was removed, not membership consent or commitment. `_review_dm_candidate` (`main.py`) owns canonical normalization/target projection, T114, provisional route preflight, then T065. Each rejection revises the latest draft with applicable earlier feedback; changed candidates repeat applicable checks. Rejected drafts never become accepted history. T067 may discard unauthorized removal while keeping travel cancelled. Existing receipts/Save/Load are not fresh membership proposals.

Fresh internal follow-ups use `_process_fresh_dm_response` (`main.py`) outside response fences; raw parent player input remains explicit. Earlier committed beats survive a child failure. The sole `resolve_retryable_ai_result` (`main.py`) retains the exact stale child's candidate, feedback, accepted-history and party snapshot for renewed review, at most twice per turn on a budget separate from regeneration; then the turn ends with `travel_content_unavailable` and a fixed line that names no cause (#707). This transient envelope is not movement authority and is never persisted. Detached recovery rechecks its existing scope, lease and accepted values; ordinary recovery prepares current canonical context. Unreadable travel records return a truthful content handback, not invented terrain or provider failure.

### Within-module travel

1. T067 returns the structured response.
2. Normalize the supported action envelope and canonical target fields, retaining nonmovement tracker proposals for applicable T114 membership review.
3. After guardian review, the shared current-module snapshot supplies identity labels and route preflight;
   T021 is used only for the existing ambiguous intermediate-encounter class.
4. T065 validates semantic intent and the single-beat boundary against those
   provisional route facts. Every corrected candidate passes these checks again. When the engine would stop a trip to the
   player's goal (`toward`) at this move's destination, the approved facts carry `trip_stop`
   (#1862, D-1862): the DM narrates the stop as a story beat from perceivable cues, never naming or
   counting a creature, and keeps the goal as the way onward; T065 rejects a stop narrated as the end.
   After the review `carry_on_past_known_stop` (#2577) takes an accepted trip past such a stop when the
   engine has no reason to stop there: the engine approves the whole trip anew, to the goal or to the first
   real stop, over places the party has been to. No model is asked, and escorts named for the first stop come along.
   A stop that an earlier draft of the same player turn named without `toward` is kept: the player may have asked for it.
5. The existing transition publisher stages its v2 checkpoint. The draft is not
   independently published as accepted history before movement freshness succeeds.
6. Travel-owned sibling receipts are prepared outside the mutation lock.
7. Under the lock, code rederives plan identity and commits `party_tracker.json` to the
   destination first.
8. Origin area/journal departure effects reconcile from checkpoint preimages.
9. T013 builds departure/transition from committed updated context.
10. T063 builds arrival from the exact committed target, roster, and T013 layer.
11. T064 stitches both into one player-facing turn and asks for the next immediate action; with an onward goal it keeps the DM narration's reason for the stop (#1883).
12. Code rechecks destination projection, retains/publishes narration, applies only staged
    travel siblings, and removes the correlated checkpoint.

### Single-turn boundary

1. `transitionLocation` must be unique and action index zero.
2. Only movement and approved travel-owned `updateTime`/`updatePlot` siblings belong to the beat.
3. Shopping, resting, saving, exiting, and other future clauses remain deferred player intent.
4. Cross-module travel is the exact pair `updatePartyTracker` then one intrinsic `updateTime`.
   That `updatePartyTracker` never carries `partyNPCs`; a checkpoint saved with it is loaded
   without it. A staged `updatePartyNPCs` receipt carries the planned kind and ids; one saved
   before ids is worked out from its rosters once, written back, then applied as usual.
5. T013/T063/T064 remain one complete narration chain inside that single player turn.

### Crash/restart

1. Recovery compares the checkpoint with canonical party location.
2. Origin plus planned state retires/replans; committed destination resumes existing receipts.
3. Before the staged departure finishes, an unparseable `journal.json` is set aside (State and
   atomicity) and the staged entry becomes entry 0 of a fresh chronicle (#636).
4. Resume completes origin reconciliation, T013/T063/T064, history compaction, staged siblings,
   final context, and stable publication in checkpoint order.
5. Operation-ID correlation prevents an unrelated transition from clearing the checkpoint.

### Atlas and gate

- #337 stage-one fix (2026-09-09; real TW05 validation proven): the shared
  `validate_ai_response` request appends complete canonical location records after
  compression. Origin comes from the request-local party identity; a prospective
  destination is included only for `transition_facts.reason_code == "approved"`.
  Both resolve independently against the same module snapshot, matching module,
  area and location identity and excluding ambiguous IDs. Missing evidence is
  labeled unavailable, never replaced with fabricated empty encounter arrays.
  Cancelled travel is not destination authority. These records inform T065's
  existing semantic judgment; NPC-list presence does not determine allegiance,
  and authored traps do not establish player discovery. No movement, publication,
  schema, combat-side or currentness guard changes in this addition.
- #344 (2026-09-11; scoped native acceptance recorded in
  `../audits/2026-09-11-issue-344-acceptance.md`): the same request appends one
  uncompressed frame of complete canonical character records after compression,
  replacing the earlier inventory-only projection of update targets. Targets are
  every current `partyMembers`/`partyNPCs[].name` plus each normalized
  `updateCharacterInfo` target, resolved through the existing
  `get_character_path` normalizer and deduplicated by canonical path. Records
  are read with `read_bytes_preserving_errors`; a transient sharing error waits
  through the existing cancellable `_interruptible_wait` outside every lock,
  while a missing, malformed or non-object record is labeled unavailable with a
  typed reason and never a fabricated sheet. Stored sheets are pre-action
  evidence for T065's existing judgment, not proof of the candidate's changes;
  writers, arithmetic, schemas and model bindings are unchanged.
- `build_active_module_snapshot` supplies detached source records to the atlas,
  validator and route preflight. `areas/*.json` retains structurally valid non-regex
  filenames; existing legacy-root precedence remains. Backup-only labels are
  separately marked reference-only and never enter live routes.
- Ordinary DM request preparation replaces the atlas even when no module completion
  was drained. The resulting request-local snapshot is shared with T065/preflight.
  Compression retains this separate system block; actual payload acceptance is required.
- The same preparation renders installed foreign-module identity references once
  for both T067 and T065. Registry module keys nominate candidates; canonical area
  files supply module-qualified labels and source diagnostics, never foreign edges
  in the local route graph. Missing references do not establish global absence.
  Actual cross-module movement still requires target lookup and commit checks.
- Area descriptions and eligible NPC-name lists are not truncated. Source diagnostics
  stay visible to the model; the atlas itself never grants movement or disclosure.
- `build_active_module_snapshot` keeps duplicate and dangling-link problems explicit and gives
  each source an identity.
- Path finding and encounter analysis derive the route plan from that snapshot.
- `pre_validate_transition` deliberately does not build a second legacy global atlas.
- The plan is rederived and identity-compared immediately before mutation.
- Both default and explicit cross-module targets must match actual live records;
  a cached starting pair is a proposal, not authority. Starting-location inference
  itself is unchanged (separate #308).
- Precommit travel freshness rejection returns to the same detached correction loop,
  retaining semantic constraints and revising the latest candidate. It does not use
  the bounded generic regeneration shortcut or retain rejected narration/voice effects.
- Temporary read contention waits outside the party lock and remains cancellable
  (one exception, the chronicle read at departure staging, is under State and atomicity).
  D-303-2 permits only an unverified move to be refused for permanent unreadability:
  preserve files/position, explain truthfully without a fictional obstacle, and
  return control for another action or Load. Committed travel still resumes its
  existing receipts; no new crash store or movement replay is introduced.

These #303/#307 changes are an implementation-worktree description, not a native
acceptance verdict. The verification pin above describes the historical baseline.

## State and atomicity

- Stores: `party_tracker.json`, transition checkpoint, origin area JSON, `journal.json`, main
  conversation history, and optional staged episode/chronicle/handoff records.
- An unparseable `journal.json` found when a departure is staged is renamed to
  `journal.json.unreadable-<stamp>-<unique>` (bytes kept, never overwritten) and the chronicle
  starts again from the next recorded departure (#620, D-620-1); the chronicle is history, not
  travel evidence, so the unreadable-record handback above does not apply to it. A busy
  `journal.json` there is waited for while an in-module move holds the party lock; the wait stays
  cancellable, because a superseding control sets its flag before it takes that lock.
- The same set-aside runs when a staged departure finishes (`resolve_current_transition_departure`,
  at resume or in the same session; #636, D-636-2/7): the staged entry becomes entry 0 of the fresh
  chronicle. The checkpoint's `departure_commit.journal_entry_index` is rebased to 0 just before the
  rename and written back at once if the rename fails. It stays rebased with the journal still in
  place only after a process kill or an interrupt inside that bracket, a failed restore write, or a
  directory-fsync failure (disclosed); the next drain then sets the journal aside, but a journal
  that has become readable by then ends the departure in `blocked_conflict`. While a departure-summary marker exists or cannot be checked, including
  one a failed removal left behind, the journal is left alone. The set-aside pre-empts the reads; it
  does not change them. These stay fail-closed and raise if a corruption lands after it:
  `build_journal_update` (`adv_summary.py:701`), the commit read (`action_handler.py:1138`), the
  commit's reads under the target locks (`adv_summary.py:1105`, `:1149`), the marker-recovery reads
  (`adv_summary.py:922`, `:1010`). Legacy repair no longer raises here: since #731 it reads the
  journal through `action_handler._read_journal_setting_aside`
  (`main.py::check_and_process_location_transitions`), which sets an unreadable journal aside
  (bytes kept) and starts it afresh (#636, D-636-13). Neither caller of
  resolve holds the party lock, so a busy `journal.json` here is waited for unlocked, and the wait
  stays cancellable.
- The departure commit waits while module refresh is busy and never refuses (#637). It makes
  short attempts with an interruptible beat between them (`_wait_for_module_refresh` in
  `adv_summary.py`) and shows "Waiting for module work to finish before recording your journey
  (N seconds).", in the turn and at the startup resume alike. Neither caller holds another lock
  there, and each beat checks the read-only save stop and the turn's authority, so a superseding
  Load, Reset or Quit still ends the wait.
- `safe_json_dump` publishes each JSON by same-directory temp, fsync, and `os.replace`.
- The workflow is multi-file, not one rename; the checkpoint carries preimages, phases, stable
  message IDs, deferred cursor/operation IDs, and before/after projections for convergence.
- No provider call runs under the party/module mutation lock.
- T063/T064 run unlocked; canonical destination is locked and rechecked before display/save.

## Load-bearing seams

1. `main.py::_get_ai_response_impl` at `response = capture_and_fanout("T067", api_client.create_completion,` - physical T067 call.
2. `main.py::validate_ai_response` from `attempt = 0` - T065 verdict and reissue boundary.
3. `main.py::_review_dm_candidate` from `validation_result = validate_ai_response(` - T065 verdict on the guardian- and route-checked draft, structure recheck and acceptance; publication keeps committed route authority.
4. `core/ai/action_handler.py:2131-2553` - route prevalidation and immutable plan.
5. `utils/path_encounter_analyzer.py:165-641` - active-module disk snapshot.
6. `core/ai/action_handler.py:2569-2652` - plan identity revalidation.
7. `core/ai/action_handler.py:4018-4182` - checkpoint, proposals, locked movement receipt.
8. `core/managers/location_manager.py:412-472` - destination-first commit.
9. `main.py::process_ai_response` from `# If it's a transition, handle it with the special two-step process` - movement execution and suffix staging.
10. `main.py::process_ai_response` from `# Step 2: Reload the state to get the NEW location context` - committed-context chain and supersession recheck.
11. `main.py::generate_transition_narration` - T013 departure layer.
12. `main.py::generate_arrival_narration` - T063 arrival layer.
13. `main.py::generate_seamless_transition_narration` - T064 stitch and handback.
14. `main.py::_resume_v2_location_transition` - v2 resume and checkpoint completion.
15. `core/ai/conversation_utils.py:946-973` - fresh advisory atlas injection.

## Invariants

- #193 Part 1, Prime Directive, B1/B2, AP-1..AP-7, evidence, and lineage.
- #193 Part 2, World registry; Module generation; Conversation; Save/restore/reset;
  Provider routing; Schema; Acceptance.
- #193 Part 5, D-TRAVEL-2 and No-Limits.

## Open items

- #187/#194/#195 - world-state loss, atlas gate, and intermediate-stop correction.
- #196/#197/#237/#238 - post-commit summary, deferred action, and departure recovery.
- #198/#209 - episode capture overlap and travel/voice reintegration.
- #199/#211/#248 - startup recovery before or across first control.
- #247/#249 - T091 receipt overwrite and non-fail-forward terminals.
- #264 - typed combat flee into previously visited travel space.
