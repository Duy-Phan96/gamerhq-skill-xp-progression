# GamerHQ XP & Progression Skill

A portable GamerHQ Skill for configurable XP, levels, achievements and rewards.

**Skill ID:** `progression`  
**Package:** `gamerhq-skill-xp-progression`  
**Version:** `0.8.0` (optional levels without a cap)

**Runtime API:** `1`

## Purpose

This repository contains the standalone Progression implementation originally matured inside GamerHQ. The repository name makes the XP purpose obvious, while the stable runtime identity remains `progression` so existing guild storage and Management API routing stay compatible.

## Features

- Configurable XP sources and daily caps.
- Deterministic level curve, optional maximum level and level previews.
- Per-member total XP, per-source XP and activity metrics.
- Private latest XP grants for the current member (up to ten).
- Declarative metric and external-signal achievement conditions.
- Repeatable achievements with explicit bounded interval/event semantics.
- Reward triggers for level, achievement and total XP.
- Badge, title, XP bonus, role, channel-access and announcement grants.
- Safe role ownership semantics for pre-existing Discord roles.
- Configurable level-up, achievement and reward announcements.
- Declarative Management UI Schema for generic GamerHQ management surfaces.
- Atomic activity/signal receipt and member-state writes through `dedupeKey`; legacy receipt history is preserved.
- Durable per-day cap accounting and bounded post-commit role-grant recovery.

## Extended achievement catalogue (0.6.0)

The trusted Host calls `progression.catalog-setup.v1` with
`{"catalog": "gamerhq-extended-v1"}` (no actor). Missing catalogue
achievements are added once; nothing existing is changed.

| ID | Kind | Condition |
| --- | --- | --- |
| party-starter, squad-goals, event-legend, host-legend | standard | `eventsHosted` 1/50, `lfgParticipations` 25/50 |
| voice-legend, chatterbox | standard | `voiceMinutes` 30000, `chatMessages` 1000 |
| collector | standard | signal `profile/games_collected_10` |
| night-owl, early-bird | hidden | signals `fun/night_owl`, `fun/early_bird`, threshold 100 |
| leet-timing, blaze-it | hidden | signals `fun/leet_timing`, `fun/blaze_it`, threshold 10 |
| marathon, hello-anyone | hidden | signals `fun/voice_marathon` (1), `fun/alone_voice_hour` (24) |
| happy-new-year, merry-christmas, spooky-season, easter-egg | hidden, repeatable | signals `fun/new_year`, `fun/christmas`, `fun/halloween`, `fun/easter` |
| gamerhq-legend | special | `collection_complete`, every other enabled achievement (Server Booster included since 0.6.1) |

The Host decides when a signal happened (local time, voice presence) and
sends one deduplicated signal per day, night, event or year. The Skill
only counts unique signals and unlocks.

## Private XP history (0.5.0)

Call the new public Management contract `progression.xp-history.v1` with
an empty object `{}` using the Runtime's authenticated current human
member actor in the installed guild. There is no actorless access, admin
override, member ID, guild ID, pagination or filter. The Host must bind the
actor from the authenticated interaction and render the result privately.

Example response:

```json
{"entries": [{"source": "voice", "xp": 5, "awardedAt": 1790000000}]}
```

- Latest ten entries in successful commit order (newest first). A transaction
  that credits multiple categories yields one entry per credited category
  (combined achievement or reward XP in that transaction); ties follow a
  deterministic category order.
- `awardedAt` is the UTC Unix timestamp (seconds) of award recording, not
  the earlier observed activity time; `xp` is the actual positive delta,
  including partial caps. No entry for zero XP, replays or failed transactions.
- Known source categories: voice, chat, lfgParticipation, eventHost,
  communityEvent, tournamentParticipation, tournamentWin, sayThanks,
  achievement, reward; custom source keys are represented as `other` to avoid
  exposing arbitrary configuration strings. No dedupe keys, IDs, event
  details, counterparties or raw receipts are returned.
- The separate bounded `xp-history.v1:<member>` key lives in the same
  guild-scoped Skill storage and is committed with the original XP state.
  Existing totals remain intact. History begins with successful 0.5.0 awards:
  0.4.0 receipts do not consistently record actual deltas, so no unreliable
  backfill is performed. Awards while an older version is running do not
  generate history. An empty list means no recorded entries.
- No new capabilities or Host UI. The release owner qualifies the paired
  wheel and wires private presentation separately.

### Levels without a cap (0.8.0)

`levelCurve.unlimited: true` removes the level cap; `maxLevel` then stays stored but has
no effect. Without the field, or with `false`, `maxLevel` caps levels as before. The
status API reports `unlimitedLevels`. Reward levels may then exceed `maxLevel`; remove
such rewards before going back to 0.7.0, which rejects them.

### Complete XP history (0.7.0)

Owner wish 2026-12-17: members see every XP award, not only the latest ten.
`progression.xp-history.v1` additionally accepts `{"page": n}` (whole number,
0 = newest). The answer is `{"entries": [...], "page": n, "hasMore": bool}`
with ten entries per page, newest first, same entry fields as above. `{}`
keeps the 0.5.0 answer (latest ten).

- Each award is also journaled under `xp-journal.v1:<member>:<YYYYMMDD>`
  (UTC day, at most 600 entries per day, well below the 64 KiB value limit),
  in the same transaction as the XP state.
- Awards from 0.5.0–0.6.x exist only in the latest-ten list; the full history
  appends those that are older than the first journal entry, so nothing is
  shown twice. Earlier awards are not back-filled.
- New source category `dailies` (Host Dailies).

## Architecture boundary

The Skill owns progression rules and Skill state. GamerHQ owns Discord observation and host integration.

The standalone package does **not** import GamerHQ bot internals, Discord.py, cogs, services, database modules, hosts, config, or another Skill implementation. Voice sampling and completed-LFG observation remain in GamerHQ and call the Skill through public Runtime Management contracts.

## Stable storage

Storage identity is intentionally unchanged:

- `config.v1`
- `member.v1:<discord-member-id>`

GamerHQ Skill Storage is already scoped by guild ID and Skill ID. Because the Skill ID remains `progression`, extraction does not require a data migration.

## Public Management APIs

- `progression.status.v1`
- `progression.get-config.v1`
- `progression.update-config.v1`
- `progression.validate-config.v1`
- `progression.preview-level.v1`
- `progression.record-activity.v1`
- `progression.record-signal.v1`
- `progression.member-status.v1`
- `progression.achievement-collection.v1` (development branch only; actor-bound read-only, no publication)
- `progression.leaderboard.v1`
- `progression.leaderboard-visibility.v1`

## Capabilities

- `storage.skill`
- `storage.atomic`
- `audit.write`
- `discord.messages.send`
- `discord.channels.read`
- `discord.members.read`
- `discord.roles.manage`

The package does not request `scheduler.jobs`.

## Development

Use Python 3.12 or newer and install the compatible GamerHQ Skill SDK/Runtime contracts before running the package tests.

Typical local flow:

```bash
python -m pip install -U pip
# Install a released or reviewed immutable GamerHQ Skill SDK compatible with >=0.3,<0.4.
python -m pip install -e .
python -m pytest -q
```

Do not use a moving GamerHQ `develop` branch as a release dependency. CI pins an immutable public compatibility commit so this repository remains reproducible and autonomous.

CI validates Python 3.12 and 3.14, package build/install, `pip check`, tests, source portability, SDK conformance, static metadata, capability equality and entry-point identity.

## Extraction status

Version `0.2.0` extends the released standalone baseline with host-neutral external progression signals and safe repeatable-achievement semantics. This repository does not deploy production and does not contain the GamerHQ host adapter.

## Repository ownership

This repository owns and releases the Progression Skill independently. GamerHQ Host, gamerhq-web, other Skills and production infrastructure are separate repositories with separate owners and release lifecycles. If Progression needs a new upstream public contract, this project produces a handoff instead of modifying the upstream repository directly.

## Release status

Version `0.3.0` is an unpublished Phase 5 development candidate using the released SDK 0.3.2 and existing atomic storage capability. Published `v0.2.0` and `v0.1.0` remain immutable. No Host upgrade or additional capability grant is implied. See [Phase 5 handoff](docs/PHASE5_HANDOFF.md).

## Releasing

See [RELEASES.md](RELEASES.md) for the independent tag and artifact workflow. Tagged releases build reproducible wheel/source artifacts and checksums without deploying any Host.

## Project planning

See [ROADMAP.md](ROADMAP.md) for milestones and scope, and [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md) for the current verified project snapshot.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow and [SECURITY.md](SECURITY.md) for security boundaries and vulnerability reporting guidance.

## Host integration handoff

Progression exposes host-neutral external progression signals independently of any specific Host. The current optional GamerHQ adoption request is documented in [docs/HANDOFF_GAMERHQ_SIGNALS.md](docs/HANDOFF_GAMERHQ_SIGNALS.md).


## #511 R2 development checkpoint (not released)

Private additive collection API accepts `page` (zero-based), `pageSize` (1–25, default 6) and optional filter fields described below; a current trusted nonbot member is required. No memberId or actorless read. It returns visible rows (display fields, kind, earned flag, occurrences, metric progress if known, firstUnlockedAt trusted first committed observation time, or null for legacy/unknown), bounded pages, visible/catalog/earned/unavailable counts and anonymous locked-hidden count. Hidden locked rows have no positions or metadata. Disabled unearned definitions omitted; earned disabled definitions preserved. No raw achievement/provider/signal identifiers. Optional explicit collectionKind standard/hidden/special; legacy absent means standard. Special time windows are not implemented or activated. Metric progress uses observed metrics for nonrepeatable and credited rewardMetrics plus occurrence threshold for repeatable; external-signal progress unknown. Read projection has no write; version/tag/capability and default rewards unchanged. Private notification delivery requires additional review. See Host #511 and IRM review 7648412748; exact paired CI and independent release approval remain required.


### R2 atomic unlock metadata and zero-XP support (development only)

`achievement-unlocks.v1:<member-id>` is a Skill-owned separate metadata map of achievement ID to trusted first committed observation Unix seconds. Newly owned IDs only; the same existing member/config/receipt/day transaction checks and writes metadata, never overwriting an existing date. Both metric and signal paths. Legacy missing dates stay unknown, older member normalizer writes do not remove the separate key; actual exact old-package rollback still requires paired evidence. Explicit integer 0 XP is permitted, no additional achievement-triggered rewards and no public achievement announcement/template content for these definitions. Existing positive bonuses/notices preserved; trusted private staff audit remains. **Do not activate zero-XP configuration before reviewed upgrade/rollback guard:** old 0.3.0 validation rejects zero-XP definitions, so rollback with those definitions enabled/stored is not yet compatible. No new defaults seeded. Private unlock notification transport and special time-window semantics remain pending review; exact successor and restore evidence required.


### #511 R3 internal Say Thanks receipt consumption (development only)

On the separate `feat/511-appreciation-xp` branch, `record_appreciation_receipt` is an internal unregistered method, not a public management endpoint. It consumes only a trusted Host's committed Event Manager #28 receipt, verifies tenant and canonical receipt identity, and atomically writes existing member/day/receipt storage. Optional `appreciationXp` policy is absent/disabled by default; enabling requires explicit epoch, defaults xp=5 and dailyCap=100 (per tenant), and preserves the existing UTC accepted-day ledger convention. Even capped receipts are terminal, while disabled/mismatched epoch and CAS conflicts are not acknowledged. No recipient XP or unrelated metric unlock. No automatic activation, generic activity source, or second scheduler. A non-divisible customized cap currently awards remaining XP, matching existing source behavior; review before activation. Level/reward/notice integration, actual authenticated in-process route, occurrence XP dedupe, and installed Event Manager/Host concurrent restore tests remain pending. Existing Progression R2 exact green head preserved. Do not release or activate.


### #511 R3 reward continuity (internal development continuation)

Positive accepted Thanks XP reuses the established level/reward engine. Local reward grants and role intents commit atomically with the giver/day/receipt CAS; external role effects use the existing bounded idempotent settlement. Duplicate positive receipts recover committed pending effects without evaluating new rewards or re-awarding XP; capped receipts do not trigger reward evaluation. Existing independently configured XP/level milestone bonuses are separate from the 100/day Thanks-source cap; no new bonuses or roles are configured. Return current level/progress and reward/pending IDs; source XP audit uses only giver and amount, no recipient or event identity. Public level/reward announcement and private unlock delivery remain pending review; audit/effects are post-commit and not a new exactly-once notification guarantee. No recipient mutation, unrelated metric evaluation, new contract registration, deployment or new capability. Old Host API 1 package admission does not yet enforce a minimum trusted Host transport, so actorless registration remains blocked pending IRM decision. See Host #511 comments 7648885312 and 7648922865.


### #511 R2 additive collection filters

The existing actor-bound achievement collection accepts optional filter (all, unlocked, locked, standard, hidden, special) and category (all, general, voice, events, community, appreciation). Optional per-definition collectionCategory defaults to general for display; existing configuration defaults unchanged. Locked hidden entries are removed before all filtering; global counts stay identical across every filter and matchingCount covers only visible rows. Returns filtersSupported=true, selected filter/category, matchingCount and per-visible-row category, retaining original response fields and unfiltered semantics. No new actorless route, storage keys, capability, configured awards or release. No special-window activation. Old clients may continue sending only page/pageSize. Exact Host pairing is required before integration.
