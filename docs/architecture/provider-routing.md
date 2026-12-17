# Provider Routing

## Play-turn cost delta (2026-10-20; D-COST-1 and D-COST-4, #193)

T082 (action prediction) no longer runs on a play turn. ENABLE_INTELLIGENT_ROUTING
defaults to False (model_config.py), and main.py calls predict_actions_required only
when that legacy flag is set. T067's model is its registry binding either way, so the
prediction changed no request (#1313). T065 review attempts are capped: provider errors
and unparseable verdicts count, and after _T065_ATTEMPT_LIMIT = 3 the review returns
t065_exhausted (#1315). The OpenAI request carries the strict t065_verdict json_schema
response_format, and Gemini the converted response_schema. When T065 gives
no usable verdict, a system notice says the response was not applied. Only
a replayable player action gets a retry invitation. The game keeps settled
rolls and changes it already applied. Actual draft rejections retain the
D-COST-4 narration policy (#1317). This narrows item 18's "keep reissuing
until useful output" for T065 only. Other required live tasks are unchanged.

## Issue 400 compression delta (2026-09-14; live evidence in the PR)

T084 now asks the model for `{"text": "..."}` only: a numbered list of the
passage's events as plain sentences, each naming its setting in words. The
codebook, ID tables, `with:` participant lists, `@R` relation slots, movement
markers and block-matching envelope are gone. Nothing in the program parsed
them, and those slots were where the model inferred participants, romances and
ownership the passage never stated (#400). The pre-#400 `blocks[0].text`
envelope is still read if a reply carries it.

The only runtime gate is structural: the reply must parse as JSON and carry a
non-empty `text` string. A reply that fails is sent back once with a one-line
format note; a second failure falls back to the source section for that
request and caches nothing. Content is never reviewed, corrected or retried.
Transport failures are not redone here (#398).

Cache entries are stamped with `callsite` and `prompt_sha256`. On every cache
save, entries whose prompt hash is not a current T084/T085 prompt are dropped:
their keys can never hit again, and a rebuild always starts from the source
section, never from an old derivative. The DM prompt's chronicle rule now
recognises numbered event lines as well as the older `@C`/`EVT` notation.

## Issue 397 compression delta (2026-09-13; native gameplay acceptance pending)

T084 OpenAI selects Terra/low through the existing registry. New historical
derivatives use one generation call and JSON extraction, with no semantic or
notation checker, correction call or content-retry loop. Returned text enters
the existing cache and outbound history replacement; warm reads reuse it.
Runtime cache identity includes the author prompt hash and the registered
profile. Original history, T085 and other provider bindings are unchanged.
Local/Custom effective-model provenance is tracked separately in #402; T084
transport/liveness remains #398. See #193 D-397-3 and the #397 audit report for
diagnostic evidence and limitations; this delta does not claim native gameplay PASS.
## #323 postapproval delta (2026-09-13; acceptance incomplete)

The local candidate on `fix/323-c4-pressure` (HEAD `8c242fa1` plus working changes)
uses T047/T048 for the interview and stage validation, then T115/T117/T119 for
feature/spell/number authoring and T116/T118/T120 for independent domain review.
Only a validated silent commit authorizes calculations after interviewing. The same registry/provider
adapters serve every domain; no provider-specific interview or new routing mode.
The level-up path assembles domain deltas through existing preparation/commit
helpers, not T079. T079 remains available to ordinary character-update consumers.
The existing collector drains completion-order results, joins owned work, and
executes features -> spells -> numbers with independently approved upstream facts;
final domain reviews remain parallel. Specialist questions/parking are retired.
It does not abandon an in-flight request or alter transport retry policy.
Historical OpenAI captures establish only the superseded interview/handback flow;
new full saved-sheet acceptance is pending. Provider bindings are unchanged.

## #323 resource representation delta (2026-09-09; OpenAI acceptance pending)

T079 keeps its existing provider bindings and shared character writer. After
selecting Gemini's requested-field response schema or base schema in its copied
configuration, it marks only classFeatures.items.usage nullable. This preserves
the D-323-6 object-or-null contract that the generic converter otherwise narrows.
No classFeatures field is added to unrelated deltas; global configuration and
all other schema fields are unchanged. Installed google-genai1.64.0 supports
this nullable serialization. That is not live Gemini or local-model acceptance.

## Issue 311 implementation delta (2026-09-07; live acceptance pending)

Final-module T108 uses the existing completion-required advisory transport,
registered to the completion owner. The two advisory admission gates also accept
the exact executing accepted-control scope (for Save completing ready work),
while keeping its external controls closed and rejecting superseded owners.
This synchronous child finishes before the control callback returns. Ordinary,
welcome and asynchronous callers keep their existing parent selection. No new
model profile, retry policy, provider branch, executor or persisted format.
The six synchronous module-final authority checks use a private interruptible
wait over the existing observation/pacing helpers. No provider request or
persistence lock is active at those waits. The provider polling callback stays
nonwaiting so unreadable authority can still trigger child reap/reissue.

Purpose: bind each registered T-ID to one provider-specific model profile, execute the selected request through one normalized transport boundary, and keep capture evidence observational.

Verified against NeverEndingQuest `20f2b0eaf142c33b7f509ce072b55c6a799dfe66` on 2026-09-01. Policy pointers refer to live [issue #193](https://github.com/MoonlightByte/NeverEndingQuest/issues/193), v2.3 at verification time.

Branch delta: voices `8f51bef3ee39e8f86b9bff635816c2dd6a520082` adds T105/T107/T108/T112/T113 registry profiles and task-owned advisory child scopes; it does not change the router, capture writer, API logger, or provider clients described here.

## Safety worktree delta (2026-09-05; live acceptance pending)

T038/T039, T040-T044, T082 and T096/T097 select the existing required child
transport. Typed transient failures structurally reissue after reap; completed
deterministic errors still reach their existing caller handling. Backoff saturates
before exponentiation. Missing or mismatched child envelopes are unavailable
transport, not accepted semantic responses. T097's ratified completed-invalid
policy and all model bindings remain unchanged.

Completion may supply a parent-only epoch check: it is never part of the provider
request or capture payload. Accepted queued controls borrow their own execution
context, not the cancelled gameplay scope, and children stop before control
completion. This does not add a second ordinary-turn registry. Live P/S transport
and quiescence acceptance is still pending; see the safety execution ledger.

Startup delta verified 2026-09-05 against the `fix/issue-114-startup-repair` working candidate based on `3f521f70429cf9bef4e0a5688d11c4fce44f7596`: T092 author/reviewer and T093 location work use the existing required live path. Unchanged routing anchors retain the earlier pin; live #193 remains doctrine authority.

## Authority table

Party-guardian delta verified 2026-09-06 in the working candidate based on
`185f8997a5055521f04fe7a55ca908a41f0d412f` plus uncommitted guardian integration; unchanged anchors retain their earlier pins.
T114 uses the existing required live transport and registry: OpenAI luna/low,
with existing provider-specific profiles for Gemini, Legacy and LM Studio.
Only OpenAI has live acceptance evidence for this change. No new user setting,
provider router, persisted approval or background comparison is introduced.

| Datum | Source of truth | Explicit non-authority |
|---|---|---|
| Current provider | `model_config.MODEL_PROVIDER`, initialized from ignored `user_settings.json` | Stale imported globals and old `USE_*` toggles |
| Per-T-ID profile | Immutable `model_registry.CALLSITE_BINDINGS` | Legacy model argument and capture configuration |
| Attempt profile | Deep copy from `resolve_callsite_config(task_id, provider, attempt)` | Background variant overrides |
| Effective production request | `capture_and_fanout` provider snapshot plus registry-owned replacements and callsite overlays | Telemetry/capture output |
| Live transport identity | Active scope operation ID plus physical child generation | Capture invocation ID |
| Provider adapter | `api_client.create_completion` | Retry policy or model selection |
| Successful response | Normalized content, usage, provider, T-ID, reported model, and response ID | Pre-call model constant |
| Evidence | API/capture/usage logs | Gameplay or persisted-state authority |
| Membership permission | T114 boolean/reason over actual input, accepted history and canonical party | Candidate narration and previous rejection feedback |
| Roll answer (#1118) | T126 typed kind (`let_game_roll`, `faces`, `decline`, `other`) over the open roll, the ask shown and the player's whole line; required in a live turn; OpenAI luna/none, T112's Gemini, Legacy and LM Studio profiles; strict JSON schema with no bounds | The player's words as parsed by code; the site checks faces against the dice |
| Startup menu answer (#1260) | T127 typed option number or clarifying question over the menu's numbered options as printed and the player's whole line; only after code finds no in-range number, whole listed name or "new"; one bounded attempt outside the live turn path, any failure falls back to the menu's own line; OpenAI luna/none, T093's MINI_UTIL Gemini, Legacy and LM Studio profiles; strict JSON schema | The player's words as parsed by code; code checks the number is one of the listed options |

## Flow

1. Import-time settings load reads installation-root `user_settings.json`. An explicit saved provider wins; otherwise OpenAI is selected.
2. `set_provider` updates `model_config` and already-imported compatibility globals. Supported providers are `openai`, `gemini`, `legacy`, and `lmstudio`.
3. Registry construction rejects duplicate T-IDs. Validation checks the exact inventory, nonempty provider ladders, named profiles, models, and supported reasoning effort.
4. A callsite builds its messages and callsite-owned schema, format, temperature, and other overlays, then calls `capture_and_fanout(T-ID, api_client.create_completion, ...)`.
5. The boundary snapshots the provider once so an in-flight UI setting change cannot redirect the call.
6. It resolves the registered ladder at `min(attempt,last)`, replaces only registry-owned model/reasoning/thinking/token-profile fields, and deep-copies the effective request.
7. For the standard adapter it injects the provider snapshot, task ID, and usage invocation UUID. Raw SDK-compatible functions do not receive private metadata.
8. A live-selected T-ID freezes request bytes and starts one provider child per generation with a per-generation transport deadline set for every provider (the OpenAI-compatible client applies it as a request option with SDK retries zeroed; Gemini applies it as a per-request `http_options` timeout in milliseconds with no retry options). Polling checks supersession, fully terminates and reaps a stale child, and accepts only an envelope matching operation ID and generation. A child reaped without a reply yields a synthesized retryable envelope for every task (#284).
9. Outside live transport, primary retry makes up to three physical calls only for typed empty response. Other provider and transport errors propagate immediately.
10. `create_completion` enforces API compatibility and routes OpenAI, Legacy, and LM Studio through the OpenAI-compatible client; Gemini uses `google.genai` and its conversion layer.
11. Unexpected provider exceptions become correlated `ProviderCallError`; empty or non-text output is rejected; success is normalized to one OpenAI-shaped response.
12. Usage recording is independent of capture and failure-isolated. If capture is disabled, the primary response returns immediately.
13. When both the outer capture gate and JSON `capture_enabled` are true, one successful-primary record is written and enabled nonduplicate OpenAI/Gemini variants may enter the eight-worker pool. Live-selected tasks receive no background variants; LM Studio returns before fanout.
14. Capture errors never affect gameplay, and process exit waits for background capture workers.
15. Capture task overrides select variants only. The sole production override is the registered attempt ladder, except the constrained OpenAI evaluation-primary mode available only while capture is enabled.
16. Callsite schema/format/temperature overlays survive registry resolution. The adapter removes unsupported combinations per provider, including `top_p` and incompatible temperature/effort/schema forms.
17. Local/Custom may replace only the LM Studio model from persisted settings and omits unsupported `json_object` while preserving explicit JSON schema.
18. Required live tasks structurally reissue after a fully reaped unavailable generation and keep reissuing transient transport/HTTP failures with capped jittered backoff until useful output or supersession (Load/Reset). The owner-approved integration policy below retains empty-response reissue; structured deterministic errors hand off to existing caller policy. Changing progress and provider-specific error cards remain transport-owned. Advisory tasks retain their own completion policy; capture does not own that distinction. A completed error whose structured code is in `QUOTA_ERROR_CODES` (`utils/provider_errors.py`; out of funds, which can arrive as HTTP 429 like a rate limit, or with no status) is structured deterministic: the transport hands it to the caller at once and never reissues it (#284, #1169).
19. Startup supplies a private reactive message-repair callback when a provider rejects request ordering. The live transport invokes it only after the correlated failed child is reaped, then freezes the repaired messages for the next generation. It does not fabricate a response or change provider selection.
20. Capture removes that callback before serialization/API dispatch and records the actual repaired message sequence. Independent startup review uses its own T124 binding (split from T092 by #682); the default `engine` review mode (D-CREATE-COST-5) uses T128 instead, one review of the typed intent and narration against the creation scope with its own binding; T124 stays the review of the `whole` rollback mode, over the engine-built sheet. No parallel startup router or model-specific gameplay branch is introduced.
21. Canonically normalized membership proposals trigger T114 before provisional
    travel preflight and T065. A malformed verdict
    repeats the same guardian stage; semantic rejection returns to the shared T067
    correction owner. Revised candidates pass applicable checks again. Detached welcome
    calls forward their existing scope/status; no provider call runs under response fences.
22. T065 receives complete committed character records (party plus normalized update
    targets) as one post-compression system frame (#344). The frame is request-local
    review evidence read once per candidate review through the existing transient-safe
    reader; it adds no provider call, binding, cap or persisted state. Its transient
    read wait uses the current live/detached scope and re-raises supersession.

## State and atomicity

- In-memory authority includes the immutable registry, provider/config globals, active live scope, child generation, capture config cache, executor, and usage-deduplication cache.
- Installation settings use ignored `user_settings.json`; credentials prefer the OS secret store and fall back to an owner-only ignored file when required.
- Settings writes use Windows binary mode, a temporary file, and `os.replace`, with best-effort owner-only permissions.
- Live provider children use the current Python executable and binary pipes. Streams and processes are explicitly closed or terminated before a generation is replaced.
- Multi-model capture uses `NEQ_MODEL_CAPTURE_DIR` and `NEQ_MODEL_CAPTURE_CONFIG`; enablement also requires `NEQ_MULTI_MODEL_CAPTURE` or the configured flag and literal JSON `capture_enabled`.
- Capture records use an in-process lock, native file locking, fsync, and same-filesystem replace; corrupt files are quarantined.
- API master JSONL serializes before an in-process append lock and does not claim cross-process locking.
- At this pin, per-T-ID primary capture lacks actual `response.model`, provider response ID, and usage invocation ID. The API master carries operation ID, generation, disposition, cause class, error code, retry-after and a billing marker for every error or reaped live-child generation (`metadata.source=live_provider_parent`, #284); success rows from callers still lack response ID/shared correlation, so neither store alone proves exact request-to-response identity for successes.
- Source-revision capture hashes runtime Python and prompt/schema bytes with no subprocess (primed at import); the earlier Git probe hang (#250, #278) is resolved on main.
- Scope supersession reaps a child and raises before generation logging; absence of a
  completed T114 capture cannot prove whether an interrupted guardian started. The
  guardian-load acceptance observation does not certify task-specific cancellation.
- Guardian seams: `core/npc/party_guardian.py:94`, `main.py::_review_dm_candidate` at `guardian_result = review_party_membership(`,
  `model_registry.py:688`, `utils/capture/live_provider_call.py:52`.

## Load-bearing seams

1. `model_registry.py:14-72` - supported providers and eligible model catalog.
2. `model_registry.py:75-112` and `model_registry.py:734-743` - binding schema and immutable inventory.
3. `model_registry.py:299-316` and `model_registry.py:441-466` - representative validator and main-DM bindings.
4. `model_registry.py:522-548` - T096/T097 profiles and attempt ladders.
5. `model_config.py:1069-1175` - capture defaults, provider defaults, and switching.
6. `model_config.py:1198-1439` - persisted settings and credentials.
7. `model_config.py:1442-1572` - registry validation, resolution, and derived variants.
8. `utils/capture/multi_model_capture.py:325-387` - profile replacement and empty-only retry.
9. `utils/capture/multi_model_capture.py:390-525` - provider snapshot and primary execution.
10. `utils/capture/multi_model_capture.py:527-647` - failure-isolated capture and variants.
11. `core/ai/api_client.py:217-302` - response rejection and actual model/ID normalization.
12. `core/ai/api_client.py:319-442` - provider-neutral router and error normalization.
13. `core/ai/api_client.py:532-1020` - provider constraints and Gemini translation.
14. `utils/capture/live_provider_call.py:1310` and `utils/capture/multi_model_capture.py:390` - live children, correlation, required reissue, and capture bookkeeping.
15. `core/ai/api_client.py` `normalize_local_template_messages` / `_local_template_repair` - Local/Custom strict-template shape repair (#179, #389). Lives in the adapter so every caller, the live child included, gets it: on a COMPLETED Local/Custom rejection (any HTTP status; provider prose is never parsed) the request is reissued once with one leading system block, later system messages converted to user turns in place, and a trailing user turn; an array the reshape leaves unchanged re-raises as before, so lenient models are never reshaped and nothing can loop. Capture rows keep the caller's assembled request; replay through the adapter applies the same repair.
16. `utils/capture/file_writer.py:36-182` and `utils/api_logger.py:42-197` - capture and API evidence stores.

## Invariants

- See #193 Part 1 for B1/B2, AP-5, evidence, lineage, and governance.
- See #193 Part 2 pages 3, 4, 8, 10, 11, 12, and 13 for build/combat callers, compression, threading, provider binding, compatibility, and real acceptance.
- See #193 Part 5 for structural liveness, Single Path, and No-Limits rulings.
- This document describes the pinned implementation. If it conflicts with current #193, #193 controls.

## Open items

### Owner-approved integration policy (2026-09-06)

The safety/main merge retains #284's transport recovery, changing progress,
structured deterministic-error handling, and usable turn loop after a terminal
provider error. The owner explicitly approved retaining the safety policy for
empty responses: the shared non-wizard provider path reissues the same logical
call without a six-empty terminal, until useful output or genuine supersession.
Empty output is not classified as an unhealable request error. This does not
remove separately ratified caller-specific completed-invalid policies, and it
does not guarantee bounded latency or cost during persistent empty responses.

- Routing and liveness: #186, #204, #239 (in-process and no-scope callers; the live child path is covered by #284). #240 and #250 resolved.
- Player-visible provider failures: #170, #179, #232, #233, and #389.
- Provider/schema/platform debt: #148 and #166.
