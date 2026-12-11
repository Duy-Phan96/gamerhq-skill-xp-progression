# Phase 5 — XP & Progression implementation ledger

Owner request 2026-12-10; [Host coordination #458](https://github.com/Duy-Phan96/GamerHQ/issues/458).
Source issue #32, dedicated branch feat/phase5-progression. Mainchat retains
integration/release/deployment ownership. Do not duplicate the existing Skill
or private Server Log PR [#215](https://github.com/Duy-Phan96/GamerHQ/pull/215).

## Existing baseline and proposed values

All six proposed values already exist in DEFAULT_CONFIG of published 0.2.0:

| Activity | Existing configured XP |
| --- | ---: |
| First Game achievement | 25 once |
| Voice active window (10 minutes) | 5 |
| LFG participation | 25 |
| Event host | 40 |
| Community event | 50 |
| Server Booster achievement | 250 once |

They are not final owner-approved changes. Keep persisted config, existing
achievement IDs, level curve and member storage; no resetting, retroactive
awards, new server roles, public announcements or deployment. Existing chat
and tournament settings remain as configured, not newly activated.

## Verified source findings

- Generic integer validator caps Discord member/role/channel IDs at 1,000,000.
  This rejects real resource IDs; separate strict unsigned 64-bit ID validation
  fixes it without widening XP amounts or counts.
- Official community/tournament source values are already validated but absent
  from scalar admin source controls. Expose existing fields in the current UI
  schema (no new editor or storage).
- Activity source fallback cap equals a single call's configured XP, causing
  uncapped configured events to award base XP only once per UTC day. Daily
  history is overwritten by a single date; delayed observations can reopen caps.
- Host voice sampler has no stable dedupe key; retries can award twice after a
  committed response is lost. Member state uses non-atomic read/modify/write;
  bounded 500-key activity and signal caches are not durable lifetime receipts.
- Achievement metrics still grow after source XP caps; repeatable achievement
  rules require a separate reviewed farming policy. Current metrics describe
  observed activity; do not silently change their semantics or historical totals.
- Host uses legacy LFG completed-event adapter. Verify native Event Manager
  completion and actual attendance/host evidence before issuing XP; no XP
  from mere event creation, join, application, cancellation or elapsed time alone.
- Level and role reward model exists; no default reward roles are configured.
  Existing permissionless-role safety and ownership must be retained.
- Leaderboard does not exist. Use public scoped storage enumeration and a
  read-only projection; no duplicate member database. Current SDK compatibility
  declared >=0.1,<0.2, older than active Host SDK 0.3.2; review released public
  contracts for atomic storage / enumeration before changing compatibility.

## Candidate policy to review (not applied)

- Base values as above, official participation 50 instead of stacking 25+50;
  host may also earn host XP if there is independent qualifying evidence.
- At most 5 rewarded ordinary completions / day and 3 hosted completions / day,
  proposed explicit limits; no silent change of existing caps.
- Voice: at least two humans, no AFK, no bots, reject self-deafened participants
  for new opt-in policy; stable window key and no credit for missed samples.
- First game and boost: one lifetime award per achievement identity, not per
  selection/unselect, role re-add or boost renewal.
- Leaderboard: all-time, current guild and current eligible human members,
  no private answers/voice histories, explicit opt-in visibility policy.
- Level roles: configure existing permissionless roles via current rewards;
  no automatic privileged role/channel creation, no revocation of pre-existing roles.

Status: PHASE_5_IN_PROGRESS. First slice fixes resource IDs and exposes
existing scalar configuration; subsequent anti-farming, observation, leaderboard,
role/admin UX and exact paired integration remain open.

## Atomic progression candidate

Unreleased version 0.3.0, Runtime API 1, SDK >=0.3,<0.4. CI and future
artifact build use the published checksum-pinned SDK 0.3.2 wheel, not
a moving Host branch. The existing public storage.atomic capability is
required for atomic state, day and receipt writes (no additional Discord
permissions or scheduler). Host capability admission must be reviewed before
pairing or enabling the new Skill. No Host or SDK code changes.

Existing config.v1 and member.v1:<member-id> keys remain authoritative.
Additive receipt.v1:<member-id>:<activity|signal>:<sha256> and
daily.v1:<member-id>:<UTC-day> rows use the existing scoped storage.
A transaction checks exact config/member/day and absent receipt before
committing all writes. Conflicts write nothing; retry the identical key.
Legacy seenActivity/seenSignals are retained, not evicted. New receipt
history is durable; no retroactive proof of older evicted keys or historical
day totals. Do not replay old observations at cutover. Keyless legacy calls
are still accepted, but cannot provide replay safety; the companion Host must
always send a stable key. The existing observed metrics remain; new repeatable
metric achievement progress only advances by fully XP-credited units.
New fresh defaults propose daily caps 125/120/100 for ordinary participation,
host, official event, plus 75/100 for existing tournament sources. Existing
saved event sources with no cap normalize to their old one-unit/day effective
limit; admin can explicitly choose new values. This is not a live reset.

Role reward intent is persisted in the member row before external effects.
Local XP/badge/title grants are applied once, and pending role grants are
bounded and claimed atomically with a 120-second lease. The existing Host role
adapter is idempotent and permissionless-only. A lost response cannot imply
ownership; on retry an already-present role is satisfied but unowned. Pending
role grants are not automatically applied after policy change; exact original
policy must still match. No automatic removal of pre-existing roles. No
announcement or audit is sent before XP commits. External delivery is
best effort; do not treat delivery failure as rollback of saved XP.

No automatic publication or migration. New rows require matched backup rollback;
0.2.0 does not understand new receipt/day rows or pending role intents, so
never downgrade a live database in place or replay events from an old adapter.
Exact Host pairing, native event evidence, member leaderboard and admin UX
remain separate gates. Retention and storage growth of permanent receipts/day
rows must be reviewed before broad rollout; no speculative deletion policy.

## Member progression and optional leaderboard

Existing member-status remains available to trusted actorless Host reads.
Actor-bound calls can only read the current actor's own status; verify current
non-bot member through the public DiscordPort. Additive public contracts:
progression.leaderboard.v1 (limit 1–25, actor required) and
progression.leaderboard-visibility.v1 (visible bool, actor required).
Global leaderboard is disabled by default, individual member visibility false
until explicit opt-in. Disabling global display never deletes existing XP and
members may opt out while disabled. No public activity history, source metrics,
reward intent or IDs in user-facing messages. Skill returns only rank, member
ID (decimal string), display name, level, total XP for opted-in current humans.
Ties share competition rank; bounded all-time scan (5,000 stored members and
100 candidate membership checks), fail rather than publish an incomplete list.
Read-only projection from existing storage; no new leaderboard DB, scheduled
board, public message or automatic role. Host UI should use existing /profile
and a private member-owned Progression view. Web generic member routes remain
out of scope. Larger guilds may require a separately reviewed indexed projection.

## Voice interval contract
The existing progression.record-activity.v1 accepts additive windowStartAt and
windowEndAt (UTC minute-aligned seconds, half-open interval) for source voice,
one unit, required stable dedupeKey, occurredAt equal to windowEndAt, exact
configured duration. The member high-water mark prevents overlap across restart
or changed dedupe keys; atomic receipt remains authoritative for identical
retries. Invalid intervals write nothing; capped intervals still advance
observation high-water. Legacy requests without interval fields remain
compatible, so activating the candidate with the old Host is not approved.
Fresh voice policy excludes deafened members; existing configs missing that
option retain their old setting until explicit admin review. Presence-based
observation only, no speech recording or audio surveillance.

## Configuration review
Additive progression.validate-config.v1 validates and normalizes a complete draft against required expectedRevision without writes, audit, or Discord effects. Existing update-config.v1 repeats validation and performs atomic compare-and-set. Host should use the existing management preview/confirm flow and independently verify cosmetic role suitability at preview and confirmation. No new configuration store.

## Official event participation
The existing communityEvent source now also advances the existing completed-event participation metric; it replaces ordinary participation XP for a verified official occurrence, never stacks both base sources. Existing First Mate and Event Regular achievement bonus rules remain separate. Use the same participation dedupe key regardless of classification. No automatic producer or retroactive backfill; Phase 4 owns trusted attendance, historical host and official classification.

## Exact candidate pairing
CI adds a token-free installed-wheel compatibility job on Python 3.12 against immutable public Host commit 8f194859dcdd3d8bea575270b1b1d532d170e093. It checks both Git diffs, loads the candidate wheel through the existing external package loader and real Host Runtime/SQLite storage, and exercises two tenants, actor privacy, configuration preview, opt-in/out, and replay across Runtime restart. Existing Host progression/atomic/Discord adapter tests are also run; no published lock is changed and no Discord gateway or live credentials are used. This is branch-to-branch qualification only, not the future integrated successor release gate.

## Host role safety and receipt growth review
The paired Host candidate now rejects access-bearing Discord roles at the final grant check for Progression 0.3.0. No new SDK permission. Existing config/history is preserved, but previously configured channel_access grants with positive overrides will remain pending until reviewed; this is intentional fail-closed behavior, not an accepted migration yet. Inspect actual configured rewards before activation. Do not remove preexisting roles automatically.

Receipts and day rows remain permanent until a reviewed bounded replay/retention contract exists. At default voice windows, 6 receipts per fully observed hour per member are possible even after the 180-XP cap (which is needed for dedupe/metrics). 100 daily members with 2 observed hours each imply roughly 438,000 voice receipt rows/year plus up to 36,500 daily rows, excluding other sources. This is a scenario, not measured production usage or SQLite bytes. Require a synthetic size/load benchmark and storage budget before large rollout; no automated deletion, no assumption that a capped observation has no storage cost. Keep matched Skill/Host + database backup for rollback, and never replay pre-cutover history or downgrade the ledger in place.

## Cross-phase role authority gate
The Phase 5 Host reward boundary now also rejects the reviewed Phase 4 Moderator/Event Manager mapping, including permissionless Event Manager roles that confer bot authority. It uses the actual Phase 4 mapping API when present, no duplicated configuration. Reciprocal role-mapping and existing-holder review remains Phase 4 acceptance work (#463 comment 7591387498). Exact combined successor pairing with Phase 4 is required; the present offline pair uses a compatibility fixture of the reviewed mapping API. Native event completion producer remains unconnected.

## Independent RC21 qualification — 2026-12-11
Mainchat owns active RC21 release PR #471 (immutable f4bedf775716601a373260da0201df489743e4a6) and controller/live rollout. No release branch or main/develop changes by Phase 5. Original Host source now 428ebc51aba4d89bca3c3abf578246a6890f92e3, extending existing recruitment registry checks to every reviewed position, including Commentator. Qualification-only branch `test/phase5-rc21-offline-qualification` at 2ae8724b98d59c960c1291bb688c1ed82ac010f8 has exactly the 19 scoped Phase 5 files (18 exact blobs, 16 unique patch hunks in server_management.py preserving RC21). This branch is not a PR, not a release, not to merge. CI builds the same Progression candidate against both original Host/SDK 0.3.2 and offline RC21-derived Host/SDK 0.3.3, the latter checksum-pinned published SDK. Tests use actual recruitment mapping API and SQLite fixture, not just a synthetic stub. No active lock change, no Event Manager 0.1.7 change or publication. Native completion producer still absent: released 0.1.7 transition records optional attendance but not authenticated historical host, completion time and durable redrive. Keep producer dependency separate. Do not infer native end-to-end from synthetic evidence. Mainchat can continue independently.
