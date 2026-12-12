# GamerHQ XP & Progression Skill

A portable GamerHQ Skill for configurable XP, levels, achievements and rewards.

**Skill ID:** `progression`  
**Package:** `gamerhq-skill-xp-progression`  
**Version:** `0.3.0` (unreleased Phase 5 candidate)

**Runtime API:** `1`

## Purpose

This repository contains the standalone Progression implementation originally matured inside GamerHQ. The repository name makes the XP purpose obvious, while the stable runtime identity remains `progression` so existing guild storage and Management API routing stay compatible.

## Features

- Configurable XP sources and daily caps.
- Deterministic level curve, max level and level previews.
- Per-member total XP, per-source XP and activity metrics.
- Declarative metric and external-signal achievement conditions.
- Repeatable achievements with explicit bounded interval/event semantics.
- Reward triggers for level, achievement and total XP.
- Badge, title, XP bonus, role, channel-access and announcement grants.
- Safe role ownership semantics for pre-existing Discord roles.
- Configurable level-up, achievement and reward announcements.
- Declarative Management UI Schema for generic GamerHQ management surfaces.
- Atomic activity/signal receipt and member-state writes through `dedupeKey`; legacy receipt history is preserved.
- Durable per-day cap accounting and bounded post-commit role-grant recovery.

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

Private additive collection API accepts only `page` (zero-based) and `pageSize` (1–25, default 6); a current trusted nonbot member is required. No memberId, actorless read or filters. It returns visible rows (display fields, kind, earned flag, occurrences, metric progress if known, firstUnlockedAt null for now), bounded pages, visible/catalog/earned/unavailable counts and anonymous locked-hidden count. Hidden locked rows have no positions or metadata. Disabled unearned definitions omitted; earned disabled definitions preserved. No raw achievement/provider/signal identifiers. Optional explicit collectionKind standard/hidden/special; legacy absent means standard. Special time windows are not implemented or activated. Metric progress uses observed metrics for nonrepeatable and credited rewardMetrics plus occurrence threshold for repeatable; external-signal progress unknown. No write, version/tag/capability or default reward change. First unlock timestamp and zero-XP support remain separate atomic compatibility work; private notification delivery requires additional review. See Host #511 and IRM review 7648412748; exact paired CI and independent release approval remain required.
