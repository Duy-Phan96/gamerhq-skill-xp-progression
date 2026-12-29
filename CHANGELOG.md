# Changelog

## 0.8.1 — Hidden achievements leave the public catalogue (owner wish 2026-12-29)

- `progression.catalog-setup.v1` and `progression.appreciation-setup.v1` no longer contain hidden achievements. The Host adds them to the guild's configuration privately.
- Existing guild configurations keep every achievement, unlock, counter and XP value. No migration, no contract change; going back to 0.8.0 is safe.

## 0.8.0 — Levels without a cap (owner wish 2026-12-23)

- Optional `levelCurve.unlimited` (boolean, "No maximum level" in the Management UI). `true` lets members level up forever; the curve formula is unchanged. Absent or `false` keeps the `maxLevel` cap, so existing servers do not change on update.
- `progression.status` additionally reports `unlimitedLevels`. Level rewards may lie above `maxLevel` while unlimited.
- No migration: `maxLevel` stays stored and 0.7.0 can still read the configuration (levels are capped again there), unless a level reward above `maxLevel` was added.

## 0.7.0 — Complete XP history (owner wish 2026-12-17)

- `progression.xp-history.v1` accepts an optional `{"page": n}` and then pages through every recorded award (ten per page, `hasMore`). `{}` is unchanged (latest ten).
- Awards are journaled per member and UTC day (`xp-journal.v1:<member>:<YYYYMMDD>`, max 600 per day) in the same transaction. Pre-0.7.0 entries from the latest-ten list are appended without duplicates.
- `dailies` is a known history source (was shown as `other`).

## 0.6.1 — Server Booster counts for GamerHQ Legend

- Owner decision 2026-12-17: GamerHQ Legend also needs Server Booster (one boost is enough). New catalogues use `exclude: []`; `catalog-setup` moves an existing Legend from the exact 0.6.0 default `["server-booster"]` to `[]` and leaves any other owner edit untouched.

## 0.6.0 — Extended achievement catalogue (owner wish 2026-12-17)

- New trusted Host-only `progression.catalog-setup.v1` (`{"catalog": "gamerhq-extended-v1"}`): adds the missing extended achievements once. Existing IDs, owner edits, disabled entries and earned history stay untouched; idempotent; rejects any actor.
- Catalogue: Party Starter, Squad Goals, Event Legend, Host Legend, Voice Legend, Chatterbox, Collector; hidden ones; special GamerHQ Legend.
- `external_signal` conditions accept an optional `threshold` (non-repeatable only). The Skill counts unique deduplicated signals per member in `signalCounts`, only for signals a configured achievement listens to.
- New `collection_complete` condition (non-repeatable, optional `exclude` list): unlocks when every other enabled, non-collection achievement is owned. GamerHQ Legend excluded the paid Server Booster (changed in 0.6.1).
- New `chatMessages` metric, counted from credited chat activity.
- Unlocked achievement entries carry `kind` (standard, hidden, special). Hidden unlocks are left out of the Skill's own public announcement so the Host can celebrate them without revealing the requirement.
- Collection shows progress for visible signal-threshold and collection achievements; locked hidden entries stay counted only.
- Existing APIs, storage keys, permissions and Runtime API 1 are unchanged.

## 0.5.0 — Unreleased XP history candidate

- Expose private, read-only `progression.xp-history.v1` for the verified current human member; no member selector, actorless read, or foreign IDs.
- Keep the latest ten positive committed XP entries per member and guild in `xp-history.v1:<member>`, atomically with the existing award transaction. Includes activity, achievement, reward and existing Say Thanks source credits; no entries for zero XP or replayed grants.
- Report actual credited XP, stable source category and UTC Unix award time. Legacy aggregate totals and incomplete receipts are preserved; no synthetic historical entries are created.
- Preserve existing APIs, storage schemas, award policies, permissions and Runtime API 1. Host presentation and release remain separate.

## 0.4.0 — Say Thanks and achievement collection (GamerHQ #511 R2–R4)

- New actor-bound read-only `progression.achievement-collection.v1`: private My Achievements pages with filters (all, unlocked, locked, standard, hidden, special) and categories; locked hidden entries are counted, never shown.
- Achievement unlock dates are stored atomically in `achievement-unlocks.v1:<member>` (legacy unlocks show no date).
- Explicit `xp: 0` achievements are allowed for the private collection; they never trigger a public announcement or extra reward.
- New trusted Host-only `progression.appreciation-award.v1`: consumes a committed Event Manager Say Thanks receipt. Giver gets the configured XP (default 5, 100 per UTC day); recipient gets no XP. Both sides get counters (`thanksGiven`, `thanksReceived`, `thanksDistinctRecipients`, `thanksDistinctGivers`) usable in `metric_at_least` achievements. Recipient and giver are committed separately and idempotently, so a retry after a partial failure never double counts.
- New trusted Host-only `progression.appreciation-setup.v1`: turns Say Thanks on/off with an explicit epoch and adds the eight private Appreciation achievements once. Turning it off keeps all history.
- Both new contracts reject any call with an actor; the Host must deny them on the Web transport.
- Existing XP sources, storage keys, capabilities and Runtime API 1 are unchanged.

## 0.3.0 — Unreleased Phase 5 candidate

- Fix real unsigned 64-bit resource IDs; keep XP quantity bounds.
- Expose existing official/community/tournament XP source and daily cap settings.
- Use released SDK 0.3.2 atomic storage to commit member state, daily totals and durable observation receipts together. No new Discord permissions or scheduler.
- Preserve old storage keys, legacy dedupe history and existing configuration values; new proposed event caps apply only to fresh configuration. Existing absent event caps retain the prior one-unit limit until edited.
- Separate observed activity metrics from fully credited repeatable-achievement metrics.
- Persist local rewards and role-grant intent before external effects; bounded recovery does not claim ownership of already-present roles.
- Trusted Host observation only; no actor-supplied activity or signal writes.
- Add optional, disabled-by-default all-time leaderboard and member-owned opt-in, current-human verification, bounded read-only ranking and private actor-bound status.
- Add read-only revision-bound configuration preview, trusted voice interval overlap protection, and official community-event participation milestone counting.

## 0.2.0 - 2026-10-12

- Added public host-neutral external progression signals through `progression.record-signal.v1`.
- Added replay-safe required signal dedupe keys and bounded provider/signal identifiers.
- Wired `server-booster` to `discord/server_boosted` and `first-game` to `profile/first_game_added`.
- Prevented external signals from injecting arbitrary XP, metrics or reward payloads; configured Progression rules remain authoritative.
- Added safe repeatable achievement semantics:
  - metric achievements use explicit `repeatEvery` intervals;
  - external-signal achievements repeat only for unique deduplicated events.
- Added additive `achievementCounts` and `seenSignals` member state while preserving existing storage keys.
- Kept reward bundles one-time through existing `claimedRewards` semantics even when achievement XP is repeatable.
- Added GamerHQ Host adoption handoff documentation without coupling this repository to Host internals.
- Preserved Skill ID `progression`, Runtime API `1`, existing capabilities and storage namespaces.

## 0.1.0 - 2026-10-12

- Extracted the existing GamerHQ Progression & Achievements implementation into its standalone package.
- Preserved Skill ID `progression`, Runtime API 1, Management API IDs and storage keys.
- Added configurable XP sources, deterministic levels, achievements, rewards, announcements and generic Management UI behavior.
- Added daily XP caps, bounded activity deduplication and revision-safe configuration updates.
- Added declarative `metric_at_least` achievement rules for Progression-owned metrics.
- Added Skill-owned chat cooldown enforcement while keeping raw voice-eligibility observation at the Host boundary.
- Added validated reward grant configuration and explicit role-backed `channel_access` semantics.
- Added independent package metadata, tests, contributor/security documentation and release automation.
- Added Python 3.12 / 3.14 CI and immutable SDK compatibility validation.
