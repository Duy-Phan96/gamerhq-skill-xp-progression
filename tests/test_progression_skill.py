import asyncio
import unittest
from unittest.mock import patch
from copy import deepcopy
from types import SimpleNamespace

from skill_runtime.contracts.management import ManagementConflictError
from skill_runtime.contracts.errors import ResourceNotFoundError
from gamerhq_skill_xp_progression.progression import (
    DEFAULT_CONFIG,
    ProgressionSkill,
    cumulative_xp_for_level,
    level_for_xp,
    validate_config,
    xp_to_next,
)


class FakeStorage:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return deepcopy(self.data.get(key))

    async def set(self, key, value):
        self.data[key] = deepcopy(value)

    async def delete(self, key):
        self.data.pop(key, None)

    async def transact(self, *, checks, writes):
        if any(self.data.get(key) != value for key, value in checks.items()):
            return False
        for key, value in writes.items():
            if value is None:
                self.data.pop(key, None)
            else:
                self.data[key] = deepcopy(value)
        return True

    async def compare_and_set(self, key, expected, value):
        return await self.transact(checks={key: expected}, writes={key: value})

    async def list_keys(self, *, prefix, after="", limit=100):
        return tuple(sorted(key for key in self.data if key.startswith(prefix) and key > after)[:limit])


class FakeAudit:
    def __init__(self):
        self.calls = []

    async def write(self, **kwargs):
        self.calls.append(kwargs)


class FakeDiscord:
    def __init__(self):
        self.sent = []
        self.roles = set()

    async def get_member(self, *, member_id):
        return SimpleNamespace(id=member_id, display_name="Player One", is_bot=False)

    async def grant_role(self, *, member_id, role_id):
        if role_id in self.roles:
            return False
        self.roles.add(role_id)
        return True

    async def remove_role(self, *, member_id, role_id):
        if role_id not in self.roles:
            return False
        self.roles.remove(role_id)
        return True

    async def send_message(self, *, channel_id, content=None, embed=None, allowed_mentions=None):
        self.sent.append({
            "channel_id": channel_id,
            "content": content,
            "allowed_mentions": allowed_mentions,
        })
        return 9001


class ProgressionManagementSchemaTests(unittest.TestCase):
    def test_progression_declares_generic_management_ui_schema(self):
        schema = ProgressionSkill.manifest.management_ui
        self.assertIsNotNone(schema)
        self.assertEqual(schema.version, "1")
        self.assertEqual(schema.read_contract, "progression.get-config.v1")
        self.assertEqual(schema.write_contract, "progression.update-config.v1")
        self.assertIsNotNone(schema.document)
        self.assertEqual(schema.document.read_path, "config")
        self.assertEqual(schema.document.write_path, "config")
        self.assertEqual(schema.document.revision_path, "revision")
        self.assertEqual(schema.document.expected_revision_key, "expectedRevision")
        self.assertEqual(
            tuple(section.id for section in schema.sections),
            ("xp-sources", "level-curve", "achievements", "rewards", "leaderboard", "announcements"),
        )

    def test_schema_uses_host_neutral_field_types(self):
        schema = ProgressionSkill.manifest.management_ui
        fields = {
            field.config_path: field
            for section in schema.sections
            for field in section.fields
        }
        self.assertEqual(fields["xpSources.voice.enabled"].type, "boolean")
        self.assertEqual(fields["xpSources.voice.dailyCap"].type, "integer")
        self.assertEqual(fields["announcements.channelId"].type, "discord_channel")
        self.assertEqual(fields["achievements"].type, "collection")
        self.assertEqual(fields["rewards"].type, "collection")


class ProgressionMathTests(unittest.TestCase):
    def test_default_curve_matches_design(self):
        self.assertEqual(xp_to_next(1), 122)
        self.assertEqual(xp_to_next(2), 148)
        self.assertEqual(xp_to_next(5), 250)
        self.assertEqual(xp_to_next(10), 500)
        self.assertEqual(xp_to_next(20), 1300)
        self.assertEqual(xp_to_next(30), 2500)
        self.assertEqual(xp_to_next(50), 6100)

    def test_level_projection_uses_cumulative_xp(self):
        threshold = cumulative_xp_for_level(10)
        level, current, needed = level_for_xp(threshold)
        self.assertEqual(level, 10)
        self.assertEqual(current, 0)
        self.assertEqual(needed, xp_to_next(10))

    def test_max_level_caps_projection(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["levelCurve"]["maxLevel"] = 3
        total = cumulative_xp_for_level(3, config["levelCurve"]) + 999
        level, current, needed = level_for_xp(total, config["levelCurve"])
        self.assertEqual(level, 3)
        self.assertEqual(needed, 0)
        self.assertEqual(current, 999)

    def test_unlimited_levels_match_the_walked_curve_beyond_the_cap(self):
        for shape in ((75, 25, 0), (100, 20, 2), (1, 0, 0)):
            curve = dict(zip(("base", "linear", "quadratic"), shape), maxLevel=5000)
            free = dict(curve, maxLevel=100, unlimited=True)
            for level in (1, 2, 3, 99, 100, 101, 250, 1001):
                threshold = cumulative_xp_for_level(level, curve)
                for total in {max(0, threshold - 1), threshold, threshold + 1}:
                    self.assertEqual(level_for_xp(total, free), level_for_xp(total, curve))
        # A flat curve and huge totals stay cheap.
        self.assertEqual(level_for_xp(10 ** 12, dict(base=1, linear=0, quadratic=0, unlimited=True)),
                         (10 ** 12 + 1, 0, 1))

    def test_unlimited_is_optional_boolean_and_lifts_the_reward_limit(self):
        config = deepcopy(DEFAULT_CONFIG)
        self.assertNotIn("unlimited", validate_config(config)["levelCurve"])
        config["rewards"] = [{"id": "l150", "name": "L150", "trigger": {"type": "level", "level": 150},
                              "grants": [{"type": "badge", "badgeId": "x"}]}]
        for value in (None, False):
            if value is not None:
                config["levelCurve"]["unlimited"] = value
            with self.assertRaisesRegex(ValueError, "level is outside"):
                validate_config(config)
        config["levelCurve"]["unlimited"] = True
        validated = validate_config(config)
        self.assertEqual(validated["levelCurve"]["maxLevel"], 100)
        self.assertEqual(validated["rewards"][0]["trigger"]["level"], 150)
        config["levelCurve"]["unlimited"] = "yes"
        with self.assertRaisesRegex(ValueError, "must be a boolean"):
            validate_config(config)


class ProgressionConfigTests(unittest.TestCase):
    def test_server_booster_achievement_name_and_xp_are_stable_defaults(self):
        achievement = next(
            item for item in DEFAULT_CONFIG["achievements"]
            if item["id"] == "server-booster"
        )
        self.assertEqual(achievement["name"], "Server Booster")
        self.assertEqual(achievement["xp"], 250)

    def test_activity_policy_fields_are_validated_and_normalized(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["xpSources"]["chat"]["cooldownMinutes"] = "5"
        config["xpSources"]["voice"]["windowMinutes"] = "10"
        config["xpSources"]["voice"]["requiresOtherHuman"] = 1
        config["xpSources"]["voice"]["excludeAfk"] = 0
        result = validate_config(config)

        self.assertEqual(result["xpSources"]["chat"]["cooldownMinutes"], 5)
        self.assertEqual(result["xpSources"]["voice"]["windowMinutes"], 10)
        self.assertTrue(result["xpSources"]["voice"]["requiresOtherHuman"])
        self.assertFalse(result["xpSources"]["voice"]["excludeAfk"])

    def test_achievement_metric_condition_is_validated(self):
        config = deepcopy(DEFAULT_CONFIG)
        custom = {
            "id": "voice-starter",
            "name": "Voice Starter",
            "emoji": "🎙️",
            "description": "Spend 20 active minutes in voice.",
            "xp": 10,
            "enabled": True,
            "repeatable": False,
            "condition": {
                "type": "metric_at_least",
                "metric": "voiceMinutes",
                "threshold": 20,
            },
        }
        config["achievements"].append(custom)
        result = validate_config(config)
        self.assertEqual(
            result["achievements"][-1]["condition"],
            {
                "type": "metric_at_least",
                "metric": "voiceMinutes",
                "threshold": 20,
            },
        )

    def test_achievement_condition_rejects_unknown_metric(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["achievements"].append({
            "id": "bad-metric",
            "name": "Bad Metric",
            "xp": 10,
            "enabled": True,
            "repeatable": False,
            "condition": {
                "type": "metric_at_least",
                "metric": "privateHostMetric",
                "threshold": 1,
            },
        })
        with self.assertRaisesRegex(ValueError, "unsupported metric"):
            validate_config(config)

    def test_external_signal_achievement_condition_is_validated(self):
        result = validate_config(deepcopy(DEFAULT_CONFIG))
        server_booster = next(
            item for item in result["achievements"]
            if item["id"] == "server-booster"
        )
        self.assertEqual(
            server_booster["condition"],
            {
                "type": "external_signal",
                "provider": "discord",
                "signal": "server_boosted",
            },
        )

    def test_external_signal_condition_rejects_invalid_identifier(self):
        config = deepcopy(DEFAULT_CONFIG)
        achievement = next(
            item for item in config["achievements"]
            if item["id"] == "server-booster"
        )
        achievement["condition"]["signal"] = "BAD SIGNAL!"
        with self.assertRaisesRegex(ValueError, "identifier characters"):
            validate_config(config)

    def test_repeatable_metric_achievement_requires_repeat_every(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["achievements"].append({
            "id": "repeat-voice",
            "name": "Repeat Voice",
            "xp": 5,
            "enabled": True,
            "repeatable": True,
            "condition": {
                "type": "metric_at_least",
                "metric": "voiceMinutes",
                "threshold": 20,
            },
        })
        with self.assertRaisesRegex(ValueError, "repeatEvery"):
            validate_config(config)

    def test_nonrepeatable_achievement_rejects_repeat_every(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["achievements"].append({
            "id": "bad-repeat",
            "name": "Bad Repeat",
            "xp": 5,
            "enabled": True,
            "repeatable": False,
            "condition": {
                "type": "metric_at_least",
                "metric": "voiceMinutes",
                "threshold": 20,
                "repeatEvery": 20,
            },
        })
        with self.assertRaisesRegex(ValueError, "requires repeatable=true"):
            validate_config(config)

    def test_reward_rules_are_configurable_and_validated(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{
            "id": "level-10-bronze",
            "name": "Bronze Member",
            "trigger": {"type": "level", "level": 10},
            "grants": [
                {"type": "badge", "badgeId": "bronze"},
                {"type": "role", "roleId": 123},
            ],
            "enabled": True,
        }]
        result = validate_config(config)
        self.assertEqual(result["rewards"][0]["trigger"]["level"], 10)
        self.assertEqual(
            [grant["type"] for grant in result["rewards"][0]["grants"]],
            ["badge", "role"],
        )

    def test_reward_cannot_reference_unknown_achievement(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{
            "id": "bad",
            "trigger": {"type": "achievement", "achievementId": "missing"},
            "grants": [{"type": "badge", "badgeId": "x"}],
        }]
        with self.assertRaisesRegex(ValueError, "unknown achievement"):
            validate_config(config)

    def test_reward_grant_payloads_are_validated_at_config_time(self):
        cases = (
            ({"type": "role", "roleId": 0}, "roleId"),
            ({"type": "channel_access"}, "roleId"),
            ({"type": "xp_bonus", "xp": 0}, "xp bonus"),
            ({"type": "badge", "badgeId": "   "}, "badgeId"),
            ({"type": "title", "title": ""}, "title"),
        )
        for grant, message in cases:
            with self.subTest(grant=grant):
                config = deepcopy(DEFAULT_CONFIG)
                config["rewards"] = [{
                    "id": "invalid-grant",
                    "trigger": {"type": "xp", "xp": 5},
                    "grants": [grant],
                }]
                with self.assertRaisesRegex(ValueError, message):
                    validate_config(config)

    def test_reward_grant_payloads_are_normalized_when_valid(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{
            "id": "valid-grants",
            "trigger": {"type": "xp", "xp": 5},
            "grants": [
                {"type": "badge", "badgeId": " badge-one "},
                {"type": "title", "title": " Veteran "},
                {"type": "xp_bonus", "xp": "25"},
                {"type": "role", "roleId": "123"},
                {"type": "channel_access", "roleId": 456},
                {"type": "announcement"},
            ],
        }]
        result = validate_config(config)
        grants = result["rewards"][0]["grants"]
        self.assertEqual(grants[0]["badgeId"], "badge-one")
        self.assertEqual(grants[1]["title"], "Veteran")
        self.assertEqual(grants[2]["xp"], 25)
        self.assertEqual(grants[3]["roleId"], 123)
        self.assertEqual(grants[4]["roleId"], 456)


class ProgressionSkillTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.skill = ProgressionSkill()
        self.storage = FakeStorage()
        self.audit = FakeAudit()
        self.discord = FakeDiscord()
        self.ctx = SimpleNamespace(
            storage=self.storage,
            audit=self.audit,
            discord=self.discord,
        )

    async def test_enable_seeds_default_configuration_once(self):
        await self.skill.enable(self.ctx)
        first = deepcopy(self.storage.data)
        await self.skill.enable(self.ctx)
        self.assertEqual(first, self.storage.data)

    async def test_management_status_summarizes_config(self):
        await self.skill.enable(self.ctx)
        status = await self.skill.status(self.ctx, {})
        self.assertEqual(status["maxLevel"], 100)
        self.assertIs(status["unlimitedLevels"], False)
        self.assertGreaterEqual(status["xpSourceCount"], 5)
        self.assertGreaterEqual(status["achievementCount"], 5)
        self.assertEqual(status["rewardCount"], 0)

    async def test_update_config_persists_and_audits(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["levelCurve"]["maxLevel"] = 75
        response = await self.skill.update_config(
            self.ctx,
            {"config": config, "expectedRevision": 1},
        )
        self.assertEqual(response["config"]["levelCurve"]["maxLevel"], 75)
        self.assertEqual(response["config"]["revision"], 2)
        self.assertEqual(self.storage.data["config.v1"]["levelCurve"]["maxLevel"], 75)
        self.assertEqual(self.audit.calls[0]["action"], "progression.config.updated")

    async def test_stale_config_revision_is_rejected(self):
        await self.skill.enable(self.ctx)
        first = deepcopy(DEFAULT_CONFIG)
        first["levelCurve"]["maxLevel"] = 75
        await self.skill.update_config(
            self.ctx,
            {"config": first, "expectedRevision": 1},
        )

        stale = deepcopy(DEFAULT_CONFIG)
        stale["levelCurve"]["maxLevel"] = 50
        with self.assertRaisesRegex(ManagementConflictError, "changed"):
            await self.skill.update_config(
                self.ctx,
                {"config": stale, "expectedRevision": 1},
            )

        current = await self.skill.get_config(self.ctx, {})
        self.assertEqual(current["config"]["levelCurve"]["maxLevel"], 75)

    async def test_record_activity_awards_xp_and_enforces_daily_cap(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["xpSources"]["voice"]["dailyCap"] = 10
        await self.skill.update_config(self.ctx, {"config": config})

        first = await self.skill.record_activity(
            self.ctx,
            {"memberId": 7, "source": "voice", "units": 1, "occurredAt": 1_790_000_000},
        )
        second = await self.skill.record_activity(
            self.ctx,
            {"memberId": 7, "source": "voice", "units": 2, "occurredAt": 1_790_000_001},
        )

        self.assertEqual(first["awardedXp"], 5)
        self.assertEqual(second["awardedXp"], 5)
        self.assertTrue(second["dailyCapReached"])

        status = await self.skill.member_status(self.ctx, {"memberId": 7})
        self.assertEqual(status["totalXp"], 10)
        self.assertEqual(status["sourceXp"]["voice"], 10)
        self.assertEqual(status["metrics"]["voiceMinutes"], 30)

    async def test_chat_cooldown_is_enforced_by_skill(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["xpSources"]["chat"]["cooldownMinutes"] = 5
        await self.skill.update_config(self.ctx, {"config": config})

        first = await self.skill.record_activity(
            self.ctx,
            {
                "memberId": 7,
                "source": "chat",
                "units": 1,
                "occurredAt": 1_790_000_000,
                "dedupeKey": "chat:1:7",
            },
        )
        second = await self.skill.record_activity(
            self.ctx,
            {
                "memberId": 7,
                "source": "chat",
                "units": 1,
                "occurredAt": 1_790_000_120,
                "dedupeKey": "chat:2:7",
            },
        )
        third = await self.skill.record_activity(
            self.ctx,
            {
                "memberId": 7,
                "source": "chat",
                "units": 1,
                "occurredAt": 1_790_000_301,
                "dedupeKey": "chat:3:7",
            },
        )

        self.assertEqual(first["awardedXp"], 3)
        self.assertEqual(second["awardedXp"], 0)
        self.assertEqual(second["reason"], "cooldown")
        self.assertEqual(third["awardedXp"], 3)

    async def test_cooldown_rejection_records_dedupe_key(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["xpSources"]["chat"]["cooldownMinutes"] = 5
        await self.skill.update_config(self.ctx, {"config": config})

        await self.skill.record_activity(
            self.ctx,
            {
                "memberId": 7,
                "source": "chat",
                "occurredAt": 1_790_000_000,
                "dedupeKey": "chat:initial:7",
            },
        )
        cooldown = await self.skill.record_activity(
            self.ctx,
            {
                "memberId": 7,
                "source": "chat",
                "occurredAt": 1_790_000_100,
                "dedupeKey": "chat:cooldown:7",
            },
        )
        replay = await self.skill.record_activity(
            self.ctx,
            {
                "memberId": 7,
                "source": "chat",
                "occurredAt": 1_790_000_400,
                "dedupeKey": "chat:cooldown:7",
            },
        )

        self.assertEqual(cooldown["reason"], "cooldown")
        self.assertEqual(replay["reason"], "duplicate")

    async def test_dedupe_key_blocks_duplicate_event_award(self):
        await self.skill.enable(self.ctx)
        payload = {
            "memberId": 7,
            "source": "lfgParticipation",
            "units": 1,
            "occurredAt": 1_790_000_000,
            "dedupeKey": "lfg:55:lfgParticipation:7",
        }
        first = await self.skill.record_activity(self.ctx, payload)
        second = await self.skill.record_activity(self.ctx, payload)

        self.assertEqual(first["awardedXp"], 25)
        self.assertEqual(second["awardedXp"], 0)
        self.assertEqual(second["reason"], "duplicate")

    async def test_first_mate_and_event_regular_unlock_once(self):
        await self.skill.enable(self.ctx)
        unlocked = []
        for index in range(10):
            response = await self.skill.record_activity(
                self.ctx,
                {
                    "memberId": 7,
                    "source": "lfgParticipation",
                    "units": 1,
                    "occurredAt": 1_790_000_000 + index,
                    "dedupeKey": f"lfg:{index}:lfgParticipation:7",
                },
            )
            unlocked.extend(item["id"] for item in response["unlockedAchievements"])

        self.assertEqual(unlocked.count("first-mate"), 1)
        self.assertEqual(unlocked.count("event-regular"), 1)
        status = await self.skill.member_status(self.ctx, {"memberId": 7})
        self.assertIn("first-mate", status["achievements"])
        self.assertIn("event-regular", status["achievements"])

    async def test_community_host_unlocks_after_ten_completed_events(self):
        await self.skill.enable(self.ctx)
        unlocked = []
        for index in range(10):
            response = await self.skill.record_activity(
                self.ctx,
                {
                    "memberId": 9,
                    "source": "eventHost",
                    "units": 1,
                    "occurredAt": 1_790_000_000 + index,
                    "dedupeKey": f"lfg:{index}:eventHost:9",
                },
            )
            unlocked.extend(item["id"] for item in response["unlockedAchievements"])
        self.assertEqual(unlocked.count("community-host"), 1)

    async def test_voice_milestones_use_active_minutes(self):
        await self.skill.enable(self.ctx)
        response = None
        for index in range(30):
            response = await self.skill.record_activity(
                self.ctx,
                {
                    "memberId": 11,
                    "source": "voice",
                    "units": 1,
                    "occurredAt": 1_790_000_000 + index * 86400,
                    "dedupeKey": f"voice:{index}:11",
                },
            )
        self.assertIn(
            "voice-rookie",
            [item["id"] for item in response["unlockedAchievements"]],
        )

    async def test_custom_metric_achievement_unlocks_without_code_change(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["achievements"].append({
            "id": "voice-starter",
            "name": "Voice Starter",
            "emoji": "🎙️",
            "description": "Spend 20 active minutes in voice.",
            "xp": 10,
            "enabled": True,
            "repeatable": False,
            "condition": {
                "type": "metric_at_least",
                "metric": "voiceMinutes",
                "threshold": 20,
            },
        })
        await self.skill.update_config(self.ctx, {"config": config})

        first = await self.skill.record_activity(
            self.ctx,
            {
                "memberId": 12,
                "source": "voice",
                "units": 1,
                "occurredAt": 1_790_000_000,
                "dedupeKey": "voice:custom:1",
            },
        )
        second = await self.skill.record_activity(
            self.ctx,
            {
                "memberId": 12,
                "source": "voice",
                "units": 1,
                "occurredAt": 1_790_000_100,
                "dedupeKey": "voice:custom:2",
            },
        )

        self.assertNotIn(
            "voice-starter",
            [item["id"] for item in first["unlockedAchievements"]],
        )
        self.assertIn(
            "voice-starter",
            [item["id"] for item in second["unlockedAchievements"]],
        )

    async def test_repeatable_metric_achievement_uses_explicit_intervals(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["achievements"].append({
            "id": "voice-repeat",
            "name": "Voice Repeat",
            "xp": 10,
            "enabled": True,
            "repeatable": True,
            "condition": {
                "type": "metric_at_least",
                "metric": "voiceMinutes",
                "threshold": 20,
                "repeatEvery": 20,
            },
        })
        await self.skill.update_config(self.ctx, {"config": config})

        responses = []
        for index in range(4):
            responses.append(await self.skill.record_activity(
                self.ctx,
                {
                    "memberId": 30,
                    "source": "voice",
                    "units": 1,
                    "occurredAt": 1_790_000_000 + index,
                    "dedupeKey": f"voice:repeat:{index}",
                },
            ))

        self.assertNotIn("voice-repeat", [x["id"] for x in responses[0]["unlockedAchievements"]])
        self.assertIn("voice-repeat", [x["id"] for x in responses[1]["unlockedAchievements"]])
        self.assertNotIn("voice-repeat", [x["id"] for x in responses[2]["unlockedAchievements"]])
        repeated = next(
            x for x in responses[3]["unlockedAchievements"]
            if x["id"] == "voice-repeat"
        )
        self.assertEqual(repeated["totalOccurrences"], 2)
        status = await self.skill.member_status(self.ctx, {"memberId": 30})
        self.assertEqual(status["achievementCounts"]["voice-repeat"], 2)

    async def test_repeatable_external_signal_awards_once_per_unique_event(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        booster = next(
            item for item in config["achievements"]
            if item["id"] == "server-booster"
        )
        booster["repeatable"] = True
        await self.skill.update_config(self.ctx, {"config": config})

        first = await self.skill.record_signal(
            self.ctx,
            {
                "memberId": 31,
                "provider": "discord",
                "signal": "server_boosted",
                "dedupeKey": "boost:31:1",
            },
        )
        duplicate = await self.skill.record_signal(
            self.ctx,
            {
                "memberId": 31,
                "provider": "discord",
                "signal": "server_boosted",
                "dedupeKey": "boost:31:1",
            },
        )
        second = await self.skill.record_signal(
            self.ctx,
            {
                "memberId": 31,
                "provider": "discord",
                "signal": "server_boosted",
                "dedupeKey": "boost:31:2",
            },
        )

        self.assertEqual(first["unlockedAchievements"][0]["totalOccurrences"], 1)
        self.assertEqual(duplicate["reason"], "duplicate")
        self.assertEqual(second["unlockedAchievements"][0]["totalOccurrences"], 2)
        status = await self.skill.member_status(self.ctx, {"memberId": 31})
        self.assertEqual(status["achievementCounts"]["server-booster"], 2)

    async def test_external_signal_unlocks_configured_achievement_once(self):
        await self.skill.enable(self.ctx)
        first = await self.skill.record_signal(
            self.ctx,
            {
                "memberId": 21,
                "provider": "discord",
                "signal": "server_boosted",
                "dedupeKey": "discord:boost:21:1",
                "occurredAt": 1_790_000_000,
            },
        )
        replay = await self.skill.record_signal(
            self.ctx,
            {
                "memberId": 21,
                "provider": "discord",
                "signal": "server_boosted",
                "dedupeKey": "discord:boost:21:1",
                "occurredAt": 1_790_000_001,
            },
        )
        status = await self.skill.member_status(self.ctx, {"memberId": 21})

        self.assertEqual(first["reason"], "handled")
        self.assertIn(
            "server-booster",
            [item["id"] for item in first["unlockedAchievements"]],
        )
        self.assertEqual(replay["reason"], "duplicate")
        self.assertIn("server-booster", status["achievements"])

    async def test_external_signal_can_trigger_achievement_reward(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{
            "id": "booster-title",
            "name": "Booster Title",
            "trigger": {
                "type": "achievement",
                "achievementId": "server-booster",
            },
            "grants": [{"type": "title", "title": "Booster"}],
            "enabled": True,
        }]
        await self.skill.update_config(self.ctx, {"config": config})

        response = await self.skill.record_signal(
            self.ctx,
            {
                "memberId": 22,
                "provider": "discord",
                "signal": "server_boosted",
                "dedupeKey": "discord:boost:22:1",
            },
        )
        status = await self.skill.member_status(self.ctx, {"memberId": 22})

        self.assertEqual(response["rewardEvents"][0]["id"], "booster-title")
        self.assertIn("Booster", status["titles"])

    async def test_unknown_external_signal_is_bounded_and_replay_safe(self):
        await self.skill.enable(self.ctx)
        first = await self.skill.record_signal(
            self.ctx,
            {
                "memberId": 23,
                "provider": "community",
                "signal": "unknown_event",
                "dedupeKey": "community:unknown:23:1",
            },
        )
        replay = await self.skill.record_signal(
            self.ctx,
            {
                "memberId": 23,
                "provider": "community",
                "signal": "unknown_event",
                "dedupeKey": "community:unknown:23:1",
            },
        )

        self.assertEqual(first["reason"], "unhandled")
        self.assertEqual(first["unlockedAchievements"], ())
        self.assertEqual(replay["reason"], "duplicate")

    async def test_external_signal_requires_dedupe_key(self):
        await self.skill.enable(self.ctx)
        with self.assertRaisesRegex(ValueError, "dedupeKey is required"):
            await self.skill.record_signal(
                self.ctx,
                {
                    "memberId": 24,
                    "provider": "profile",
                    "signal": "first_game_added",
                },
            )

    async def test_disabled_source_awards_nothing(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["xpSources"]["voice"]["enabled"] = False
        await self.skill.update_config(self.ctx, {"config": config})

        result = await self.skill.record_activity(
            self.ctx,
            {"memberId": 7, "source": "voice", "units": 1, "occurredAt": 1_790_000_000},
        )

        self.assertEqual(result["awardedXp"], 0)
        self.assertEqual(result["reason"], "disabled")

    async def test_badge_title_and_xp_bonus_rewards_execute_once(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{
            "id": "starter-pack",
            "name": "Starter Pack",
            "trigger": {"type": "xp", "xp": 5},
            "grants": [
                {"type": "badge", "badgeId": "starter"},
                {"type": "title", "title": "Rising Player"},
                {"type": "xp_bonus", "xp": 20},
            ],
            "enabled": True,
        }]
        await self.skill.update_config(self.ctx, {"config": config})

        first = await self.skill.record_activity(
            self.ctx,
            {"memberId": 7, "source": "voice", "units": 1, "occurredAt": 1_790_000_000},
        )
        second = await self.skill.record_activity(
            self.ctx,
            {"memberId": 7, "source": "voice", "units": 1, "occurredAt": 1_790_000_100},
        )
        status = await self.skill.member_status(self.ctx, {"memberId": 7})

        self.assertEqual(len(first["rewardEvents"]), 1)
        self.assertEqual(second["rewardEvents"], ())
        self.assertIn("starter", status["badges"])
        self.assertIn("Rising Player", status["titles"])
        self.assertIn("starter-pack", status["claimedRewards"])
        self.assertEqual(status["sourceXp"]["reward"], 20)

    async def test_role_reward_tracks_only_skill_owned_grant(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{
            "id": "veteran-role",
            "name": "Veteran Role",
            "trigger": {"type": "xp", "xp": 5},
            "grants": [{"type": "role", "roleId": 123}],
            "enabled": True,
        }]
        await self.skill.update_config(self.ctx, {"config": config})

        response = await self.skill.record_activity(
            self.ctx,
            {"memberId": 7, "source": "voice", "units": 1, "occurredAt": 1_790_000_000},
        )
        status = await self.skill.member_status(self.ctx, {"memberId": 7})

        self.assertEqual(response["rewardEvents"][0]["grants"][0]["owned"], True)
        self.assertIn("veteran-role:123", status["ownedRoleGrants"])
        self.assertIn("veteran-role", status["claimedRewards"])

    async def test_channel_access_reward_is_role_backed_and_tracks_ownership(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{
            "id": "vip-channel",
            "name": "VIP Channel",
            "trigger": {"type": "xp", "xp": 5},
            "grants": [{"type": "channel_access", "roleId": 456}],
            "enabled": True,
        }]
        await self.skill.update_config(self.ctx, {"config": config})

        response = await self.skill.record_activity(
            self.ctx,
            {"memberId": 7, "source": "voice", "units": 1, "occurredAt": 1_790_000_000},
        )
        status = await self.skill.member_status(self.ctx, {"memberId": 7})

        grant = response["rewardEvents"][0]["grants"][0]
        self.assertEqual(grant["type"], "channel_access")
        self.assertEqual(grant["roleId"], 456)
        self.assertTrue(grant["owned"])
        self.assertIn("vip-channel:456", status["ownedRoleGrants"])

    async def test_preexisting_role_reward_is_not_owned(self):
        await self.skill.enable(self.ctx)
        self.discord.roles.add(123)
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{
            "id": "existing-role",
            "name": "Existing Role",
            "trigger": {"type": "xp", "xp": 5},
            "grants": [{"type": "role", "roleId": 123}],
            "enabled": True,
        }]
        await self.skill.update_config(self.ctx, {"config": config})

        response = await self.skill.record_activity(
            self.ctx,
            {"memberId": 7, "source": "voice", "units": 1, "occurredAt": 1_790_000_000},
        )
        status = await self.skill.member_status(self.ctx, {"memberId": 7})

        self.assertFalse(response["rewardEvents"][0]["grants"][0]["owned"])
        self.assertNotIn("existing-role:123", status["ownedRoleGrants"])
        self.assertIn("existing-role", status["claimedRewards"])

    async def test_achievement_announcement_uses_configured_channel_and_template(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["announcements"] = {
            "enabled": True,
            "channelId": 555,
            "levelUp": False,
            "achievement": True,
            "reward": False,
            "template": "{achievement_emoji} {member} unlocked {achievement_name} at level {level}! +{xp} XP",
        }
        await self.skill.update_config(self.ctx, {"config": config})

        response = await self.skill.record_activity(
            self.ctx,
            {
                "memberId": 7,
                "source": "lfgParticipation",
                "units": 1,
                "occurredAt": 1_790_000_000,
                "dedupeKey": "lfg:1:lfgParticipation:7",
            },
        )

        self.assertTrue(response["announcementSent"])
        self.assertEqual(self.discord.sent[0]["channel_id"], 555)
        self.assertIn("First Mate", self.discord.sent[0]["content"])
        self.assertIn("Player One", self.discord.sent[0]["content"])

    async def test_real_unsigned_discord_ids_work_across_activity_signal_status_and_rewards(self):
        member = 1570000000000000001
        role = 1570000000000000002
        channel = 1570000000000000003
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{
            "id": "level-two", "name": "Level two", "enabled": True,
            "trigger": {"type": "xp", "xp": 1},
            "grants": [{"type": "role", "roleId": str(role)}],
        }]
        config["announcements"].update(enabled=True, channelId=str(channel))
        await self.skill.update_config(self.ctx, {"config": config})
        first = await self.skill.record_activity(self.ctx, {
            "memberId": member, "source": "voice", "dedupeKey": "fixture:voice:1",
        })
        self.assertEqual(first["awardedXp"], 5)
        self.assertEqual(first["rewardEvents"][0]["grants"][0]["roleId"], role)
        self.assertIn(role, self.ctx.discord.roles)
        signal = await self.skill.record_signal(self.ctx, {
            "memberId": str(member), "provider": "profile", "signal": "first_game_added",
            "dedupeKey": "fixture:first-game",
        })
        self.assertEqual(signal["totalXp"], 30)
        status = await self.skill.member_status(self.ctx, {"memberId": member})
        self.assertEqual(status["memberId"], member)
        self.assertEqual(status["totalXp"], 30)
        self.assertEqual(self.ctx.discord.sent[0]["channel_id"], channel)
        self.assertIn("member.v1:" + str(member), self.ctx.storage.data)
        self.assertEqual((await self.skill.get_config(self.ctx, {}))["config"]["rewards"][0]["grants"][0]["roleId"], role)

    async def test_invalid_discord_id_does_not_create_member_state(self):
        for value in (True, False, 0, -1, 1 << 64, 1.5, "1.5", "+123", "１２３"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                await self.skill.record_activity(self.ctx, {"memberId": value, "source": "voice"})
        self.assertFalse(any(key.startswith("member.v1:") for key in self.ctx.storage.data))

    async def test_concurrent_same_observation_only_one_commit_across_instances(self):
        await self.skill.enable(self.ctx)
        payload = {"memberId": 7, "source": "lfgParticipation", "units": 1,
                   "occurredAt": 1790000000, "dedupeKey": "event:one:7"}
        original = self.storage.transact
        both = asyncio.Event()
        arrived = 0

        async def barrier(*, checks, writes):
            nonlocal arrived
            if any(k.startswith("receipt.v1:") for k in writes):
                arrived += 1
                if arrived == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), 2)
            return await original(checks=checks, writes=writes)

        self.storage.transact = barrier
        results = await asyncio.gather(self.skill.record_activity(self.ctx, payload),
            ProgressionSkill().record_activity(self.ctx, payload), return_exceptions=True)
        self.assertEqual(arrived, 2)
        self.assertEqual(sum(isinstance(x, ManagementConflictError) for x in results), 1)
        self.assertEqual(sum(isinstance(x, dict) for x in results), 1)
        self.storage.transact = original
        replay = await ProgressionSkill().record_activity(self.ctx, payload)
        self.assertEqual(replay["reason"], "duplicate")
        self.assertEqual(replay["totalXp"], 75)
        self.assertEqual(len([k for k in self.storage.data if k.startswith("receipt.v1:")]), 1)
        self.assertEqual((await self.skill.member_status(self.ctx, {"memberId": 7}))["metrics"]["lfgParticipations"], 1)

    async def test_distinct_parallel_observations_can_retry_without_lost_xp(self):
        await self.skill.enable(self.ctx)
        original = self.storage.transact
        arrived = 0
        both = asyncio.Event()

        async def barrier(*, checks, writes):
            nonlocal arrived
            if any(k.startswith("receipt.v1:") for k in writes):
                arrived += 1
                if arrived == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), 2)
            return await original(checks=checks, writes=writes)

        self.storage.transact = barrier
        payloads = [{"memberId": 7, "source": "voice", "dedupeKey": f"voice:{i}",
                     "occurredAt": 1790000000 + i * 600} for i in range(2)]
        results = await asyncio.gather(*(ProgressionSkill().record_activity(self.ctx, p)
            for p in payloads), return_exceptions=True)
        self.storage.transact = original
        self.assertEqual(sum(isinstance(x, ManagementConflictError) for x in results), 1)
        for payload, result in zip(payloads, results):
            if isinstance(result, ManagementConflictError):
                await self.skill.record_activity(self.ctx, payload)
        self.assertEqual((await self.skill.member_status(self.ctx, {"memberId": 7}))["totalXp"], 10)

    async def test_delayed_observation_cannot_reopen_daily_cap_or_repeatable_milestone(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["xpSources"]["voice"]["dailyCap"] = 5
        config["achievements"] = [{"id": "repeat", "name": "Repeat", "xp": 10, "enabled": True,
            "repeatable": True, "condition": {"type": "metric_at_least", "metric": "voiceMinutes",
                "threshold": 10, "repeatEvery": 10}}]
        await self.skill.update_config(self.ctx, {"config": config})
        for i, stamp in enumerate((1790000000, 1790086400, 1790000600)):
            result = await self.skill.record_activity(self.ctx, {"memberId": 7, "source": "voice",
                "occurredAt": stamp, "dedupeKey": f"voice:{i}"})
        self.assertEqual(result["awardedXp"], 0)
        self.assertEqual(result["unlockedAchievements"], ())
        self.assertEqual(result["totalXp"], 30)
        status = await self.skill.member_status(self.ctx, {"memberId": 7})
        self.assertEqual(status["metrics"]["voiceMinutes"], 30)
        self.assertEqual(status["achievementCounts"]["repeat"], 2)
        self.assertEqual(self.storage.data["member.v1:7"]["rewardMetrics"]["voiceMinutes"], 20)

    async def test_durable_receipts_survive_old_500_entry_boundary(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["achievements"] = []
        await self.skill.update_config(self.ctx, {"config": config})
        activity = {"memberId": 7, "source": "communityEvent", "occurredAt": 1790000000, "dedupeKey": "first"}
        signal = {"memberId": 7, "provider": "community", "signal": "finished", "dedupeKey": "first"}
        await self.skill.record_activity(self.ctx, activity)
        await self.skill.record_signal(self.ctx, signal)
        for i in range(501):
            await self.skill.record_activity(self.ctx, {**activity, "dedupeKey": f"event:{i}"})
            await self.skill.record_signal(self.ctx, {**signal, "dedupeKey": f"signal:{i}"})
        restarted = ProgressionSkill()
        self.assertEqual((await restarted.record_activity(self.ctx, activity))["reason"], "duplicate")
        self.assertEqual((await restarted.record_signal(self.ctx, signal))["reason"], "duplicate")
        self.assertEqual((await restarted.member_status(self.ctx, {"memberId": 7}))["totalXp"], 100)
        self.assertEqual(len([k for k in self.storage.data if k.startswith("receipt.v1:")]), 1004)

    async def test_lost_role_response_keeps_xp_and_does_not_assume_ownership(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{"id": "starter", "name": "Starter", "enabled": True,
            "trigger": {"type": "xp", "xp": 5},
            "grants": [{"type": "xp_bonus", "xp": 20}, {"type": "role", "roleId": 123}]}]
        await self.skill.update_config(self.ctx, {"config": config})
        payload = {"memberId": 7, "source": "voice", "dedupeKey": "window"}
        grant = self.discord.grant_role

        async def lost(**kwargs):
            await grant(**kwargs)
            raise TimeoutError()

        with patch.object(self.discord, "grant_role", side_effect=lost) as send, \
                patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1000):
            first = await self.skill.record_activity(self.ctx, payload)
            self.assertEqual(first["totalXp"], 25)
            self.assertEqual(first["pendingRewardIds"], ("starter",))
            self.assertEqual(first["rewardEvents"], ())
            await self.skill.record_activity(self.ctx, payload)
            send.assert_awaited_once()
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1121):
            recovered = await ProgressionSkill().record_activity(self.ctx, payload)
        self.assertEqual(recovered["reason"], "duplicate")
        self.assertEqual(recovered["totalXp"], 25)
        self.assertFalse(recovered["rewardEvents"][0]["grants"][-1]["owned"])
        status = await self.skill.member_status(self.ctx, {"memberId": 7})
        self.assertEqual(status["pendingRewardIds"], ())
        self.assertEqual(status["claimedRewards"], ("starter",))
        self.assertEqual(status["ownedRoleGrants"], ())
        self.assertEqual(status["sourceXp"]["reward"], 20)

    async def test_changed_reward_policy_does_not_apply_stale_role_intent(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["rewards"] = [{"id": "starter", "name": "Starter", "enabled": True,
            "trigger": {"type": "xp", "xp": 5}, "grants": [{"type": "role", "roleId": 123}]}]
        await self.skill.update_config(self.ctx, {"config": config})
        payload = {"memberId": 7, "source": "voice", "dedupeKey": "window"}
        with patch.object(self.discord, "grant_role", side_effect=PermissionError), \
                patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1000):
            await self.skill.record_activity(self.ctx, payload)
        config["rewards"][0]["grants"][0]["roleId"] = 456
        await self.skill.update_config(self.ctx, {"config": config})
        with patch.object(self.discord, "grant_role", wraps=self.discord.grant_role) as send, \
                patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1121):
            await self.skill.record_activity(self.ctx, payload)
            send.assert_not_awaited()
        self.assertEqual((await self.skill.member_status(self.ctx, {"memberId": 7}))["pendingRewardIds"], ("starter",))

    async def test_legacy_config_and_receipts_remain_readable_without_reset(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["xpSources"]["lfgParticipation"].pop("dailyCap")
        await self.storage.set("config.v1", config)
        await self.storage.set("member.v1:7", {"totalXp": 25, "seenActivity": ["old-event"],
            "metrics": {"lfgParticipations": 1}, "achievements": ["first-mate"]})
        before = deepcopy(self.storage.data)
        loaded = (await self.skill.get_config(self.ctx, {}))["config"]
        self.assertEqual(loaded["xpSources"]["lfgParticipation"]["dailyCap"], 25)
        self.assertEqual(self.storage.data, before)
        result = await self.skill.record_activity(self.ctx, {"memberId": 7, "source": "lfgParticipation",
            "dedupeKey": "old-event"})
        self.assertEqual(result["reason"], "duplicate")
        self.assertEqual(self.storage.data, before)

    async def test_member_actor_cannot_forge_activity_or_signal(self):
        actor_ctx = SimpleNamespace(storage=self.storage, audit=self.audit, discord=self.discord, actor_id=7)
        with self.assertRaises(PermissionError):
            await self.skill.record_activity(actor_ctx, {"memberId": 7, "source": "voice", "units": 1000})
        with self.assertRaises(PermissionError):
            await self.skill.record_signal(actor_ctx, {"memberId": 7, "provider": "discord",
                "signal": "server_boosted", "dedupeKey": "forged"})
        self.assertEqual(self.storage.data, {})

    async def test_leaderboard_disabled_by_default_and_visibility_is_actor_bound(self):
        actor = SimpleNamespace(storage=self.storage, audit=self.audit, discord=self.discord, actor_id=7)
        self.assertEqual(await self.skill.leaderboard(actor, {}), {"enabled": False, "entries": ()})
        with self.assertRaises(ValueError):
            await self.skill.leaderboard_visibility(actor, {"visible": True})
        with self.assertRaises(PermissionError):
            await self.skill.leaderboard_visibility(actor, {"memberId": 8, "visible": False})
        with self.assertRaises(PermissionError):
            await self.skill.leaderboard(self.ctx, {})
        with self.assertRaises(PermissionError):
            await self.skill.member_status(actor, {"memberId": 8})
        self.assertEqual(self.storage.data, {})

    async def test_leaderboard_only_opted_in_current_humans_and_stable_ties(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["leaderboard"]["enabled"] = True
        await self.skill.update_config(self.ctx, {"config": config})
        for member, xp, visible in ((7, 100, True), (8, 100, True), (9, 999, False),
                (10, 800, True), (11, 700, True), (12, 50, True), (13, 0, True)):
            await self.storage.set(f"member.v1:{member}", {"totalXp": xp, "leaderboardVisible": visible,
                "metrics": {"voiceMinutes": 999}, "badges": ["private-fixture"]})
        actor = SimpleNamespace(storage=self.storage, audit=self.audit, discord=self.discord, actor_id=7)

        async def member_info(*, member_id):
            if member_id == 10:
                raise ResourceNotFoundError("departed")
            return SimpleNamespace(id=member_id, display_name=f"Player {member_id}", is_bot=member_id == 11)

        before = deepcopy(self.storage.data)
        with patch.object(self.discord, "get_member", side_effect=member_info):
            result = await self.skill.leaderboard(actor, {"limit": 10})
            self.assertEqual([(x["memberId"], x["rank"], x["totalXp"]) for x in result["entries"]],
                             [("7", 1, 100), ("8", 1, 100), ("12", 3, 50)])
            self.assertEqual(set(result["entries"][0]), {"memberId", "displayName", "rank", "level", "totalXp"})
            self.assertEqual(self.storage.data, before)
            await self.skill.leaderboard_visibility(actor, {"visible": False})
            self.assertEqual((await self.skill.member_status(actor, {}))["leaderboardVisible"], False)
            self.assertNotIn("7", [x["memberId"] for x in (await self.skill.leaderboard(actor, {}))["entries"]])
            await self.skill.leaderboard_visibility(actor, {"visible": True})
            self.assertTrue((await self.skill.member_status(actor, {}))["leaderboardVisible"])
        self.assertEqual(self.storage.data["member.v1:7"]["totalXp"], 100)
        self.assertEqual(self.storage.data["member.v1:7"]["metrics"], {"voiceMinutes": 999})

    async def test_disabled_leaderboard_allows_opt_out_and_never_awards(self):
        config = deepcopy(DEFAULT_CONFIG)
        await self.skill.update_config(self.ctx, {"config": config})
        await self.storage.set("member.v1:7", {"totalXp": 25, "leaderboardVisible": True})
        actor = SimpleNamespace(storage=self.storage, audit=self.audit, discord=self.discord, actor_id=7)
        result = await self.skill.leaderboard_visibility(actor, {"visible": False})
        self.assertEqual(result, {"visible": False, "enabled": False})
        self.assertEqual((await self.skill.member_status(actor, {}))["totalXp"], 25)
        self.assertEqual(self.discord.sent, [])

    async def test_voice_interval_blocks_overlaps_even_with_different_keys_after_restart(self):
        await self.skill.enable(self.ctx)
        start = 1780000020
        self.assertEqual(start % 60, 0)
        payload = {"memberId": 7, "source": "voice", "units": 1, "windowStartAt": start,
                   "windowEndAt": start + 600, "occurredAt": start + 600, "dedupeKey": "first-window"}
        self.assertEqual((await self.skill.record_activity(self.ctx, payload))["awardedXp"], 5)
        restarted = ProgressionSkill()
        overlap = {**payload, "windowStartAt": start + 60, "windowEndAt": start + 660,
                   "occurredAt": start + 660, "dedupeKey": "overlap"}
        self.assertEqual((await restarted.record_activity(self.ctx, overlap))["reason"], "overlap")
        self.assertEqual((await restarted.record_activity(self.ctx, payload))["reason"], "duplicate")
        adjacent = {**payload, "windowStartAt": start + 600, "windowEndAt": start + 1200,
                    "occurredAt": start + 1200, "dedupeKey": "adjacent"}
        self.assertEqual((await restarted.record_activity(self.ctx, adjacent))["awardedXp"], 5)
        self.assertEqual((await restarted.member_status(self.ctx, {"memberId": 7}))["metrics"]["voiceMinutes"], 20)

    async def test_voice_interval_validation_does_not_write_on_invalid_payload(self):
        await self.skill.enable(self.ctx)
        start = 1780000020
        payload = {"memberId": 7, "source": "voice", "units": 1, "windowStartAt": start,
                   "windowEndAt": start + 600, "occurredAt": start + 600, "dedupeKey": "window"}
        before = deepcopy(self.storage.data)
        for override in ({"units": 2}, {"windowEndAt": start + 300},
                {"windowStartAt": start + 1}, {"dedupeKey": ""}, {"source": "chat"},
                {"occurredAt": start + 660}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                await self.skill.record_activity(self.ctx, {**payload, **override})
        self.assertEqual(self.storage.data, before)

    async def test_deafened_policy_fresh_default_and_legacy_compatibility(self):
        self.assertTrue(DEFAULT_CONFIG["xpSources"]["voice"]["excludeDeafened"])
        legacy = deepcopy(DEFAULT_CONFIG)
        legacy["xpSources"]["voice"].pop("excludeDeafened")
        await self.storage.set("config.v1", legacy)
        self.assertFalse((await self.skill.get_config(self.ctx, {}))["config"]["xpSources"]["voice"]["excludeDeafened"])
        self.assertEqual(self.storage.data["config.v1"], legacy)

    async def test_config_preview_normalizes_without_writes_and_rejects_stale(self):
        await self.skill.enable(self.ctx)
        before = deepcopy(self.storage.data)
        config = deepcopy(DEFAULT_CONFIG)
        config["xpSources"]["voice"]["xp"] = "6"
        result = await self.skill.preview_config(self.ctx, {"config": config, "expectedRevision": 1})
        self.assertTrue(result["valid"])
        self.assertEqual(result["config"]["xpSources"]["voice"]["xp"], 6)
        self.assertEqual(result["revision"], 1)
        self.assertEqual(self.storage.data, before)
        self.assertEqual(self.audit.calls, [])
        with self.assertRaises(ManagementConflictError):
            await self.skill.preview_config(self.ctx, {"config": config, "expectedRevision": 2})
        with self.assertRaises(ValueError):
            await self.skill.preview_config(self.ctx, {"config": config})
        config["xpSources"]["voice"]["xp"] = 0
        with self.assertRaises(ValueError):
            await self.skill.preview_config(self.ctx, {"config": config, "expectedRevision": 1})
        self.assertEqual(self.storage.data, before)

    async def test_official_event_counts_once_for_participation_milestones(self):
        await self.skill.enable(self.ctx)
        payload = {"memberId": 7, "source": "communityEvent", "occurredAt": 1790000000,
                   "dedupeKey": "event:fixture:1789990000:participant:7"}
        result = await self.skill.record_activity(self.ctx, payload)
        self.assertEqual(result["awardedXp"], 50)
        self.assertEqual(result["unlockedAchievements"][0]["id"], "first-mate")
        replay = await self.skill.record_activity(self.ctx, {**payload, "source": "lfgParticipation"})
        self.assertEqual(replay["reason"], "duplicate")
        status = await self.skill.member_status(self.ctx, {"memberId": 7})
        self.assertEqual(status["metrics"]["lfgParticipations"], 1)
        self.assertEqual(status["totalXp"], 100)  # 50 base + first-mate achievement
        self.assertEqual(status["sourceXp"]["communityEvent"], 50)

    async def test_member_status_never_posts_announcement(self):
        await self.skill.enable(self.ctx)
        config = deepcopy(DEFAULT_CONFIG)
        config["announcements"]["enabled"] = True
        config["announcements"]["channelId"] = 555
        await self.skill.update_config(self.ctx, {"config": config})

        await self.skill.member_status(self.ctx, {"memberId": 7})

        self.assertEqual(self.discord.sent, [])

    async def test_preview_level_is_deterministic(self):
        await self.skill.enable(self.ctx)
        response = await self.skill.preview_level(self.ctx, {"totalXp": 122})
        self.assertEqual(response["level"], 2)
        self.assertEqual(response["currentLevelXp"], 0)


if __name__ == "__main__":
    unittest.main()



class AchievementCollectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.skill = ProgressionSkill()
        self.storage = FakeStorage()
        self.ctx = SimpleNamespace(storage=self.storage, discord=FakeDiscord(), actor_id=7)
        config = deepcopy(DEFAULT_CONFIG)
        metric = {"type": "metric_at_least", "metric": "voiceMinutes", "threshold": 60}
        signal = {"type": "external_signal", "provider": "private-provider", "signal": "private-signal"}
        config["achievements"] = [
            {"id": "standard-id", "name": "Voice Starter", "xp": 1, "condition": metric},
            {"id": "hidden-secret-id", "name": "Hidden Secret", "description": "Hidden requirement",
             "emoji": "SECRET", "xp": 1, "collectionKind": "hidden", "condition": signal},
            {"id": "earned-hidden-id", "name": "Found It", "xp": 1, "collectionKind": "hidden", "condition": signal},
            {"id": "repeat-id", "name": "Repeat", "xp": 1, "repeatable": True,
             "condition": {**metric, "repeatEvery": 30}},
            {"id": "disabled-id", "name": "Disabled", "xp": 1, "enabled": False, "condition": metric},
            {"id": "special-id", "name": "Special", "xp": 1, "collectionKind": "special", "condition": signal},
        ]
        config["rewards"] = []
        self.storage.data = {"config.v1": config, "member.v1:7": {
            "totalXp": 200, "achievements": ["earned-hidden-id", "repeat-id", "retired-private"],
            "achievementCounts": {"earned-hidden-id": 1, "repeat-id": 2},
            "metrics": {"voiceMinutes": 150}, "rewardMetrics": {"voiceMinutes": 95}},
            "member.v1:8": {"totalXp": 999, "achievements": ["hidden-secret-id"]}}

    async def test_private_projection_and_hidden_redaction(self):
        before = deepcopy(self.storage.data)
        result = await self.skill.achievement_collection(self.ctx, {})
        self.assertEqual(result["hiddenLockedCount"], 1)
        self.assertEqual(result["visibleCount"], 4)
        self.assertEqual(result["catalogCount"], 5)
        self.assertEqual(result["earnedCount"], 3)
        self.assertEqual(result["unavailableCount"], 1)
        rows = {r["name"]: r for r in result["entries"]}
        self.assertEqual(rows["Voice Starter"]["progress"], {"current": 60, "target": 60})
        self.assertEqual(rows["Repeat"]["progress"], {"current": 95, "target": 120})
        self.assertEqual(rows["Repeat"]["occurrences"], 2)
        self.assertTrue(rows["Found It"]["unlocked"])
        self.assertEqual(rows["Found It"]["kind"], "hidden")
        self.assertIsNone(rows["Found It"]["firstUnlockedAt"])
        self.assertIsNone(rows["Special"]["progress"])
        for secret in ("hidden-secret-id", "Hidden Secret", "Hidden requirement", "SECRET",
                       "private-provider", "private-signal", "retired-private", "Disabled"):
            self.assertNotIn(secret, repr(result))
        self.assertEqual(self.storage.data, before)

    async def test_pagination_cannot_reveal_hidden_order_and_clamps(self):
        first = await self.skill.achievement_collection(self.ctx, {"pageSize": 2})
        last = await self.skill.achievement_collection(self.ctx, {"page": 999, "pageSize": 2})
        self.assertEqual(first["pageCount"], 2)
        self.assertEqual(last["page"], 1)
        self.assertEqual([x["name"] for x in first["entries"] + last["entries"]],
                         ["Voice Starter", "Found It", "Repeat", "Special"])
        self.assertEqual(first["hiddenLockedCount"], last["hiddenLockedCount"])

    async def test_actorless_foreign_target_and_invalid_inputs_are_denied(self):
        before = deepcopy(self.storage.data)
        for payload in ({"memberId": 8}, {"memberId": 7}, {"pageSize": 0}, {"pageSize": True},
                        {"pageSize": 26}, {"page": -1}, {"page": True}, {"kind": "hidden"}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                await self.skill.achievement_collection(self.ctx, payload)
        self.ctx.actor_id = None
        with self.assertRaises(PermissionError):
            await self.skill.achievement_collection(self.ctx, {})
        self.ctx.actor_id = 7
        async def bot_member(*, member_id):
            return SimpleNamespace(id=member_id, is_bot=True)
        self.ctx.discord.get_member = bot_member
        with self.assertRaises(PermissionError):
            await self.skill.achievement_collection(self.ctx, {})
        self.assertEqual(self.storage.data, before)

    async def test_distinct_actor_never_inherits_own_unlocks(self):
        self.ctx.actor_id = 8
        result = await self.skill.achievement_collection(self.ctx, {})
        self.assertEqual(result["earnedCount"], 1)
        self.assertEqual(result["hiddenLockedCount"], 1)
        self.assertTrue(next(x for x in result["entries"] if x["name"] == "Hidden Secret")["unlocked"])
        self.assertNotIn("Found It", repr(result))
        self.assertNotIn("retired-private", repr(result))

    def test_collection_kind_validation_does_not_change_legacy_default(self):
        config = deepcopy(DEFAULT_CONFIG)
        normalized = validate_config(config)
        self.assertNotIn("collectionKind", normalized["achievements"][0])
        config["achievements"][0]["collectionKind"] = "invalid"
        with self.assertRaises(ValueError):
            validate_config(config)



    async def test_filters_preserve_global_counts_and_never_reveal_hidden_category(self):
        config = self.storage.data["config.v1"]
        config["achievements"][0]["collectionCategory"] = "voice"
        config["achievements"][1]["collectionCategory"] = "appreciation"
        config["achievements"][2]["collectionCategory"] = "events"
        before = deepcopy(self.storage.data)
        base = await self.skill.achievement_collection(self.ctx, {})
        for filt, category, names in (
                ("unlocked", "all", ["Found It", "Repeat"]),
                ("locked", "all", ["Voice Starter", "Special"]),
                ("standard", "voice", ["Voice Starter"]),
                ("hidden", "all", ["Found It"]),
                ("special", "all", ["Special"]),
                ("all", "appreciation", []),
                ("hidden", "appreciation", []),
                ("all", "general", ["Repeat", "Special"])):
            with self.subTest(filter=filt, category=category):
                result = await self.skill.achievement_collection(self.ctx,
                    {"filter": filt, "category": category, "page": 99, "pageSize": 25})
                self.assertEqual([x["name"] for x in result["entries"]], names)
                self.assertEqual(result["matchingCount"], len(names))
                self.assertEqual(result["page"], 0)
                self.assertTrue(result["filtersSupported"])
                self.assertEqual((result["filter"], result["category"]), (filt, category))
                for key in ("visibleCount", "catalogCount", "hiddenLockedCount", "earnedCount",
                            "unavailableCount"):
                    self.assertEqual(result[key], base[key])
                self.assertNotIn("Hidden Secret", repr(result))
                self.assertNotIn("hidden-secret-id", repr(result))
        self.assertEqual(self.storage.data, before)
        # Locked hidden metadata changes must not affect any filtered result.
        config["achievements"][1]["collectionCategory"] = "community"
        a = await self.skill.achievement_collection(self.ctx, {"category": "appreciation"})
        config["achievements"][1]["collectionCategory"] = "appreciation"
        b = await self.skill.achievement_collection(self.ctx, {"category": "appreciation"})
        self.assertEqual(a, b)

    async def test_filter_validation_and_actor_binding(self):
        for payload in ({"filter": "unknown"}, {"filter": None}, {"filter": []},
                        {"category": "secret-category"}, {"category": True},
                        {"filter": "all", "memberId": 8}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                await self.skill.achievement_collection(self.ctx, payload)
        self.ctx.actor_id = None
        with self.assertRaises(PermissionError):
            await self.skill.achievement_collection(self.ctx, {"filter": "unlocked"})

    def test_collection_category_optional_and_validated(self):
        config = deepcopy(DEFAULT_CONFIG)
        self.assertNotIn("collectionCategory", validate_config(config)["achievements"][0])
        config["achievements"][0]["collectionCategory"] = "appreciation"
        self.assertEqual(validate_config(config)["achievements"][0]["collectionCategory"], "appreciation")
        config["achievements"][0]["collectionCategory"] = "private-dynamic-category"
        with self.assertRaises(ValueError):
            validate_config(config)


class AchievementUnlockMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.skill = ProgressionSkill()
        self.storage = FakeStorage()
        self.discord = FakeDiscord()
        self.ctx = SimpleNamespace(storage=self.storage, discord=self.discord, audit=FakeAudit())
        config = deepcopy(DEFAULT_CONFIG)
        metric = {"type": "metric_at_least", "metric": "voiceMinutes", "threshold": 10}
        signal = {"type": "external_signal", "provider": "test-provider", "signal": "test-signal"}
        config["achievements"] = [
            {"id": "metric-zero", "name": "Private Metric", "xp": 0, "condition": metric},
            {"id": "metric-old", "name": "Existing Bonus", "xp": 2, "condition": metric},
            {"id": "signal-zero", "name": "Private Signal", "xp": 0, "condition": signal,
             "collectionKind": "hidden", "repeatable": True},
            {"id": "old-legacy", "name": "Legacy", "xp": 1, "condition": signal},
        ]
        config["rewards"] = []
        config["announcements"].update(enabled=True, channelId=123, achievement=True,
                                       reward=False, levelUp=False, template="{achievement_name}")
        self.storage.data = {"config.v1": config, "member.v1:7": {
            "totalXp": 0, "achievements": ["old-legacy"]}}

    async def read_collection(self):
        actor_ctx = SimpleNamespace(storage=self.storage, discord=self.discord, actor_id=7)
        return {r["name"]: r for r in (await self.skill.achievement_collection(actor_ctx, {}))["entries"]}

    async def test_metric_first_unlocks_commit_with_original_bonus_and_no_zero_public_notice(self):
        payload = {"memberId": 7, "source": "voice", "dedupeKey": "metric-receipt", "occurredAt": 1700000000}
        result = await self.skill.record_activity(self.ctx, payload)
        self.assertEqual(result["awardedXp"], 5)
        self.assertEqual(result["totalXp"], 7)
        self.assertEqual(self.storage.data["achievement-unlocks.v1:7"],
                         {"metric-zero": 1700000000, "metric-old": 1700000000})
        self.assertEqual([x["content"] for x in self.discord.sent], ["Existing Bonus"])
        rows = await self.read_collection()
        self.assertEqual(rows["Private Metric"]["firstUnlockedAt"], 1700000000)
        self.assertIsNone(rows["Legacy"]["firstUnlockedAt"])
        await self.skill.record_activity(self.ctx, payload)
        self.assertEqual(self.storage.data["achievement-unlocks.v1:7"],
                         {"metric-zero": 1700000000, "metric-old": 1700000000})
        self.assertEqual(len(self.discord.sent), 1)

    async def test_signal_repeat_zero_xp_preserves_date_and_does_not_send_public_announcement(self):
        payload = {"memberId": 7, "provider": "test-provider", "signal": "test-signal",
                   "dedupeKey": "signal-first", "occurredAt": 1700000000}
        first = await self.skill.record_signal(self.ctx, payload)
        self.assertEqual(first["totalXp"], 0)
        self.assertTrue(any(x["id"] == "signal-zero" for x in first["unlockedAchievements"]))
        self.assertEqual(self.discord.sent, [])
        # Older member-normalizer writes cannot remove the separate metadata key.
        old_writer_state = self.skill._normalize_member_state(await self.storage.get("member.v1:7"))
        old_writer_state["leaderboardVisible"] = True
        await self.storage.set("member.v1:7", old_writer_state)
        await self.skill.record_signal(self.ctx, {**payload, "dedupeKey": "signal-second",
                                                  "occurredAt": 1700000100})
        await self.skill.record_signal(self.ctx, payload)
        rows = await self.read_collection()
        self.assertEqual(rows["Private Signal"]["firstUnlockedAt"], 1700000000)
        self.assertEqual(rows["Private Signal"]["occurrences"], 2)
        self.assertIsNone(rows["Legacy"]["firstUnlockedAt"])
        self.assertEqual(self.storage.data["member.v1:7"]["sourceXp"], {})
        self.assertEqual(self.discord.sent, [])

    async def test_atomic_conflict_leaves_no_timestamp_receipt_or_xp_then_retries(self):
        payload = {"memberId": 7, "source": "voice", "dedupeKey": "metric-receipt", "occurredAt": 1700000000}
        before = deepcopy(self.storage.data)
        transact = self.storage.transact
        async def reject(**kwargs):
            return False
        self.storage.transact = reject
        with self.assertRaises(ManagementConflictError):
            await self.skill.record_activity(self.ctx, payload)
        self.assertEqual(self.storage.data, before)
        self.storage.transact = transact
        result = await self.skill.record_activity(self.ctx, payload)
        self.assertEqual(result["totalXp"], 7)
        self.assertEqual(self.storage.data["achievement-unlocks.v1:7"]["metric-zero"], 1700000000)

    def test_zero_xp_requires_explicit_integer_and_cannot_trigger_reward(self):
        config = deepcopy(self.storage.data["config.v1"])
        self.assertEqual(validate_config(config)["achievements"][0]["xp"], 0)
        config["achievements"][0]["xp"] = False
        with self.assertRaises(ValueError):
            validate_config(config)
        config["achievements"][0]["xp"] = 0
        config["rewards"] = [{"id": "bad", "trigger": {"type": "achievement", "achievementId": "metric-zero"},
                              "grants": [{"type": "xp_bonus", "xp": 1}]}]
        with self.assertRaises(ValueError):
            validate_config(config)


class AppreciationXpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.skill = ProgressionSkill()
        self.storage = FakeStorage()
        self.ctx = SimpleNamespace(storage=self.storage, guild_id=123, actor_id=None,
                                   discord=FakeDiscord(), audit=FakeAudit())
        self.epoch = 1700000000
        self.config = deepcopy(DEFAULT_CONFIG)
        self.config["appreciationXp"] = {"enabled": True, "epoch": self.epoch}
        self.storage.data["config.v1"] = self.config

    def evidence(self, recipient=100, *, start=1700000000, accepted=1700003600):
        from hashlib import sha256
        occurrence = f"event:{start}"
        ident = sha256(f"123:{occurrence}:7:{recipient}".encode()).hexdigest()
        return {"receiptId": ident, "guildId": 123, "occurrenceId": occurrence,
                "giverId": "7", "recipientId": str(recipient),
                "acceptedAt": accepted, "epoch": self.epoch}

    async def test_daily_cap_and_restart_replay_across_utc_days(self):
        for i in range(20):
            result = await self.skill.record_appreciation_receipt(self.ctx, self.evidence(100+i))
            self.assertEqual(result["awardedXp"], 5)
        capped = self.evidence(120)
        self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, capped))["reason"], "capped")
        self.assertEqual(self.storage.data["member.v1:7"]["totalXp"], 100)
        self.assertEqual(self.storage.data["member.v1:100"]["totalXp"], 0)
        self.assertEqual(self.storage.data["member.v1:100"]["metrics"]["thanksReceived"], 1)
        self.skill = ProgressionSkill()
        next_day = self.evidence(100, start=1700086400, accepted=1700090000)
        self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, next_day))["awardedXp"], 5)
        result = await self.skill.record_appreciation_receipt(self.ctx, capped)
        self.assertEqual((result["reason"], result["awardedXp"], result["originalAwardedXp"]),
                         ("duplicate", 0, 0))
        self.assertEqual(self.storage.data["member.v1:7"]["totalXp"], 105)
        self.assertEqual(self.storage.data["member.v1:7"]["sourceXp"]["sayThanks"], 105)

    async def test_failed_transaction_does_not_consume_or_award(self):
        evidence = self.evidence()
        before = deepcopy(self.storage.data)
        transact = self.storage.transact
        async def reject(**kwargs):
            return False
        self.storage.transact = reject
        with self.assertRaises(ManagementConflictError):
            await self.skill.record_appreciation_receipt(self.ctx, evidence)
        self.assertEqual(self.storage.data, before)
        self.storage.transact = transact
        self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, evidence))["awardedXp"], 5)
        self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, evidence))["reason"], "duplicate")

    async def test_parallel_recipients_at_cap_and_duplicate_retry(self):
        for i in range(19):
            await self.skill.record_appreciation_receipt(self.ctx, self.evidence(100+i))
        transact = self.storage.transact
        waiting = 0
        gate = asyncio.Event()
        async def race(**kwargs):
            nonlocal waiting
            if "member.v1:7" not in kwargs["writes"]:
                return await transact(**kwargs)
            waiting += 1
            if waiting == 2:
                gate.set()
            await gate.wait()
            return await transact(**kwargs)
        self.storage.transact = race
        inputs = [self.evidence(119), self.evidence(120)]
        results = await asyncio.gather(*(self.skill.record_appreciation_receipt(self.ctx, v)
                                         for v in inputs), return_exceptions=True)
        self.storage.transact = transact
        self.assertEqual(sum(isinstance(v, ManagementConflictError) for v in results), 1)
        for v in inputs:
            await self.skill.record_appreciation_receipt(self.ctx, v)
        self.assertEqual(self.storage.data["member.v1:7"]["totalXp"], 100)
        for v in inputs:
            self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, v))["reason"], "duplicate")

    async def test_disabled_default_epoch_and_invalid_evidence_fail_closed(self):
        evidence = self.evidence()
        self.storage.data["config.v1"] = deepcopy(DEFAULT_CONFIG)
        before = deepcopy(self.storage.data)
        self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, evidence))["reason"], "disabled")
        self.assertEqual(self.storage.data, before)
        for invalid in ({**evidence, "guildId": 456}, {**evidence, "receiptId": "bad"},
                        {**evidence, "recipientId": "7"}, {**evidence, "epoch": self.epoch+1}):
            with self.assertRaises((PermissionError, ValueError)):
                await self.skill.record_appreciation_receipt(self.ctx, invalid)
        self.ctx.actor_id = 7
        with self.assertRaises(PermissionError):
            await self.skill.record_appreciation_receipt(self.ctx, evidence)
        self.assertEqual(self.storage.data, before)

    async def test_configurable_partial_cap_and_other_source_unchanged(self):
        self.config["appreciationXp"].update(xp=7, dailyCap=10)
        self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, self.evidence(100)))["awardedXp"], 7)
        self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, self.evidence(101)))["awardedXp"], 3)
        self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, self.evidence(102)))["awardedXp"], 0)
        self.assertEqual(validate_config(self.config)["xpSources"]["voice"]["dailyCap"], 180)
        for invalid in ({"enabled": True}, {"xp": True}, {"dailyCap": 0}):
            config = deepcopy(DEFAULT_CONFIG)
            config["appreciationXp"] = invalid
            with self.assertRaises(ValueError):
                validate_config(config)


    async def test_thanks_advances_existing_level_and_reward_without_receiver_xp(self):
        self.storage.data["member.v1:7"] = {"totalXp": 120, "sourceXp": {"voice": 120},
                                           "achievements": ["legacy"], "leaderboardVisible": True}
        self.config["rewards"] = [{
            "id": "level-two", "name": "Level two",
            "trigger": {"type": "level", "level": 2},
            "grants": [{"type": "role", "roleId": 123}, {"type": "badge", "badgeId": "level-two"},
                       {"type": "xp_bonus", "xp": 10}], "enabled": True,
        }]
        result = await self.skill.record_appreciation_receipt(self.ctx, self.evidence())
        self.assertEqual((result["awardedXp"], result["totalXp"], result["level"]), (5, 135, 2))
        self.assertEqual(result["pendingRewardIds"], ())
        self.assertEqual(len(result["rewardEvents"]), 1)
        state = self.storage.data["member.v1:7"]
        self.assertEqual(state["sourceXp"], {"voice": 120, "sayThanks": 5, "reward": 10})
        self.assertEqual(state["achievements"], ["legacy"])
        self.assertTrue(state["leaderboardVisible"])
        self.assertEqual(state["badges"], ["level-two"])
        self.assertEqual(state["ownedRoleGrants"], ["level-two:123"])
        self.assertEqual(state["claimedRewards"], ["level-two"])
        self.assertEqual(self.storage.data["member.v1:100"]["totalXp"], 0)
        self.assertEqual(self.ctx.audit.calls, [{"action": "progression.xp.awarded",
            "target": "7", "metadata": {"source": "sayThanks", "xp": 5}}])
        duplicate = await self.skill.record_appreciation_receipt(self.ctx, self.evidence())
        self.assertEqual((duplicate["reason"], duplicate["totalXp"]), ("duplicate", 135))
        self.assertEqual(len(self.ctx.audit.calls), 1)
        self.assertEqual(duplicate["rewardEvents"], ())

    async def test_capped_receipt_does_not_evaluate_new_reward_policy(self):
        self.config["appreciationXp"]["dailyCap"] = 5
        await self.skill.record_appreciation_receipt(self.ctx, self.evidence())
        self.config["rewards"] = [{
            "id": "new-role", "name": "New role", "trigger": {"type": "xp", "xp": 1},
            "grants": [{"type": "role", "roleId": 123}], "enabled": True,
        }]
        capped = await self.skill.record_appreciation_receipt(self.ctx, self.evidence(101))
        self.assertEqual(capped["reason"], "capped")
        self.assertEqual(capped["rewardEvents"], ())
        await self.skill.record_appreciation_receipt(self.ctx, self.evidence())
        await self.skill.record_appreciation_receipt(self.ctx, self.evidence(101))
        self.assertEqual(self.ctx.discord.roles, set())
        self.assertEqual(self.storage.data["member.v1:7"]["claimedRewards"], [])

    async def test_lost_role_response_recovers_intent_without_double_credit(self):
        self.config["rewards"] = [{
            "id": "role-retry", "name": "Role retry", "trigger": {"type": "xp", "xp": 5},
            "grants": [{"type": "role", "roleId": 123}], "enabled": True,
        }]
        grant = self.ctx.discord.grant_role
        async def lost(**kwargs):
            await grant(**kwargs)
            raise TimeoutError("Lost role result")
        self.ctx.discord.grant_role = lost
        evidence = self.evidence()
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1700003700):
            first = await self.skill.record_appreciation_receipt(self.ctx, evidence)
        self.assertEqual(first["awardedXp"], 5)
        self.assertEqual(first["pendingRewardIds"], ("role-retry",))
        self.ctx.discord.grant_role = grant
        self.skill = ProgressionSkill()
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1700004000):
            replay = await self.skill.record_appreciation_receipt(self.ctx, evidence)
        self.assertEqual((replay["reason"], replay["awardedXp"], replay["totalXp"]), ("duplicate", 0, 5))
        self.assertEqual(replay["pendingRewardIds"], ())
        self.assertFalse(replay["rewardEvents"][0]["grants"][0]["owned"])
        self.assertEqual(self.storage.data["member.v1:7"]["ownedRoleGrants"], [])
        self.assertEqual(self.storage.data["member.v1:7"]["claimedRewards"], ["role-retry"])


class AppreciationSetupAndAchievementTests(unittest.IsolatedAsyncioTestCase):
    """#511 R3/R4: registered trusted contracts, counters and private unlocks."""

    async def asyncSetUp(self):
        self.skill = ProgressionSkill()
        self.storage = FakeStorage()
        self.storage.data["config.v1"] = deepcopy(DEFAULT_CONFIG)
        self.ctx = SimpleNamespace(storage=self.storage, guild_id=123, actor_id=None,
                                   discord=FakeDiscord(), audit=FakeAudit())
        self.epoch = 1700000000

    def evidence(self, giver=7, recipient=100, *, start=1700000000, accepted=1700003600):
        from hashlib import sha256
        occurrence = f"event:{start}"
        ident = sha256(f"123:{occurrence}:{giver}:{recipient}".encode()).hexdigest()
        return {"receiptId": ident, "guildId": 123, "occurrenceId": occurrence,
                "giverId": str(giver), "recipientId": str(recipient),
                "acceptedAt": accepted, "epoch": self.epoch}

    async def test_contracts_are_registered(self):
        exposed = {}
        ctx = SimpleNamespace(management=SimpleNamespace(expose=lambda cid, h: exposed.setdefault(cid, h)))
        await self.skill.register(ctx)
        self.assertIn("progression.appreciation-award.v1", exposed)
        self.assertIn("progression.appreciation-setup.v1", exposed)

    async def test_setup_is_trusted_idempotent_and_keeps_history_when_disabled(self):
        self.ctx.actor_id = 7
        with self.assertRaises(PermissionError):
            await self.skill.appreciation_setup(self.ctx, {"enabled": True, "epoch": self.epoch})
        self.ctx.actor_id = None
        result = await self.skill.appreciation_setup(self.ctx, {"enabled": True, "epoch": self.epoch})
        self.assertEqual(result["appreciationXp"], {"enabled": True, "epoch": self.epoch, "xp": 5, "dailyCap": 100})
        config = self.storage.data["config.v1"]
        ids = [item["id"] for item in config["achievements"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("thank-you", ids)
        self.assertTrue(all(item["xp"] == 0 for item in config["achievements"]
                            if item.get("collectionCategory") == "appreciation"))
        again = await self.skill.appreciation_setup(self.ctx, {"enabled": True, "epoch": self.epoch})
        self.assertEqual(len(self.storage.data["config.v1"]["achievements"]), len(ids))
        self.assertEqual(again["revision"], result["revision"] + 1)
        off = await self.skill.appreciation_setup(self.ctx, {"enabled": False})
        self.assertEqual(off["appreciationXp"]["epoch"], self.epoch)
        self.assertFalse(off["appreciationXp"]["enabled"])
        self.assertEqual(len(self.storage.data["config.v1"]["achievements"]), len(ids))
        with self.assertRaises(ValueError):
            await self.skill.appreciation_setup(self.ctx, {"enabled": True, "epoch": None})
        with self.assertRaises(ManagementConflictError):
            await self.skill.appreciation_setup(self.ctx, {"enabled": True, "epoch": self.epoch,
                                                           "expectedRevision": 1})

    async def test_recipient_and_giver_unlock_private_achievements_without_recipient_xp(self):
        await self.skill.appreciation_setup(self.ctx, {"enabled": True, "epoch": self.epoch})
        first = await self.skill.record_appreciation_receipt(self.ctx, self.evidence())
        self.assertEqual(first["reason"], "awarded")
        self.assertEqual([(u["memberId"], u["id"]) for u in first["unlockedAchievements"]],
                         [(100, "thank-you")])
        recipient = self.storage.data["member.v1:100"]
        self.assertEqual(recipient["totalXp"], 0)
        self.assertEqual(recipient["achievements"], ["thank-you"])
        self.assertIn("thank-you", self.storage.data["achievement-unlocks.v1:100"])
        # Repeated thanks between the same pair in another session counts in
        # totals but not in distinct counts.
        await self.skill.record_appreciation_receipt(
            self.ctx, self.evidence(start=1700090000, accepted=1700093600))
        for giver in range(8, 12):
            await self.skill.record_appreciation_receipt(self.ctx, self.evidence(giver=giver))
        recipient = self.storage.data["member.v1:100"]
        self.assertEqual(recipient["metrics"]["thanksReceived"], 6)
        self.assertEqual(recipient["metrics"]["thanksDistinctGivers"], 5)
        self.assertIn("helping-hand", recipient["achievements"])
        giver = self.storage.data["member.v1:7"]
        self.assertEqual((giver["metrics"]["thanksGiven"], giver["metrics"]["thanksDistinctRecipients"]), (2, 1))
        self.assertEqual(giver["totalXp"], 10)
        # Zero-XP collection unlocks never post a public announcement.
        self.assertEqual(self.ctx.discord.sent, [])

    async def test_partial_failure_retries_giver_without_double_counting_recipient(self):
        await self.skill.appreciation_setup(self.ctx, {"enabled": True, "epoch": self.epoch})
        transact = self.storage.transact
        async def fail_giver(**kwargs):
            if "member.v1:7" in kwargs["writes"]:
                return False
            return await transact(**kwargs)
        self.storage.transact = fail_giver
        with self.assertRaises(ManagementConflictError):
            await self.skill.record_appreciation_receipt(self.ctx, self.evidence())
        self.storage.transact = transact
        result = await self.skill.record_appreciation_receipt(self.ctx, self.evidence())
        self.assertEqual(result["awardedXp"], 5)
        self.assertEqual(self.storage.data["member.v1:100"]["metrics"]["thanksReceived"], 1)
        self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, self.evidence()))["reason"], "duplicate")
        self.assertEqual(self.storage.data["member.v1:100"]["metrics"]["thanksReceived"], 1)

    async def test_zero_xp_policy_records_counters_only(self):
        await self.skill.appreciation_setup(self.ctx, {"enabled": True, "epoch": self.epoch, "xp": 0})
        result = await self.skill.record_appreciation_receipt(self.ctx, self.evidence())
        self.assertEqual((result["reason"], result["awardedXp"]), ("recorded", 0))
        self.assertEqual(self.storage.data["member.v1:7"]["metrics"]["thanksGiven"], 1)

    async def test_collection_shows_appreciation_category_and_hides_hidden(self):
        await self.skill.appreciation_setup(self.ctx, {"enabled": True, "epoch": self.epoch})
        config = deepcopy(self.storage.data["config.v1"])
        config["achievements"].append({"id": "quiet-sample", "name": "Quiet Sample", "xp": 0,
            "collectionKind": "hidden", "collectionCategory": "appreciation",
            "condition": {"type": "metric_at_least", "metric": "thanksDistinctGivers", "threshold": 7}})
        self.storage.data["config.v1"] = validate_config(config)
        ctx = SimpleNamespace(storage=self.storage, guild_id=123, actor_id=100, discord=FakeDiscord(),
                              audit=FakeAudit())
        page = await self.skill.achievement_collection(ctx, {"category": "appreciation", "pageSize": 25})
        names = [row["name"] for row in page["entries"]]
        self.assertIn("Thank You", names)
        self.assertNotIn("Quiet Sample", names)
        self.assertEqual(page["hiddenLockedCount"], 1)

class XpHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.skill = ProgressionSkill()
        self.storage = FakeStorage()
        self.ctx = SimpleNamespace(storage=self.storage, actor_id=None,
                                   discord=FakeDiscord(), audit=FakeAudit())
        self.actor = SimpleNamespace(**{**vars(self.ctx), "actor_id": 7})
        config = deepcopy(DEFAULT_CONFIG)
        config["achievements"] = []
        config["xpSources"]["voice"]["dailyCap"] = 100
        self.storage.data["config.v1"] = config

    async def award(self, key, *, member=7, source="voice", units=1):
        return await self.skill.record_activity(self.ctx, {
            "memberId": member, "source": source, "units": units,
            "occurredAt": 1700000000, "dedupeKey": key,
        })

    async def history(self, actor=None):
        return (await self.skill.xp_history(actor or self.actor, {}))["entries"]

    async def test_latest_ten_persist_across_restart_and_keep_tie_order(self):
        for index in range(12):
            with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1800000000 + index // 2):
                await self.award(str(index))
        self.skill = ProgressionSkill()
        expected = [
            {"source": "voice", "xp": 5, "awardedAt": 1800000000 + i // 2}
            for i in reversed(range(2, 12))
        ]
        self.assertEqual(await self.history(), expected)
        self.assertEqual(self.storage.data["xp-history.v1:7"], expected)
        self.assertEqual(self.storage.data["member.v1:7"]["totalXp"], 60)

    async def test_partial_cap_zero_duplicate_disabled_and_failed_cas(self):
        self.storage.data["config.v1"]["xpSources"]["voice"]["dailyCap"] = 7
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1800000000):
            await self.award("one")
            before = deepcopy(self.storage.data)
            transact = self.storage.transact
            async def fail(**kwargs):
                self.assertIn("xp-history.v1:7", kwargs["writes"])
                return False
            self.storage.transact = fail
            with self.assertRaises(ManagementConflictError):
                await self.award("two")
            self.assertEqual(self.storage.data, before)
            self.storage.transact = transact
            self.assertEqual((await self.award("two"))["awardedXp"], 2)
            before_history = await self.history()
            self.assertEqual([r["xp"] for r in before_history], [2, 5])
            self.assertEqual((await self.award("two"))["reason"], "duplicate")
            self.assertEqual((await self.award("three"))["awardedXp"], 0)
            self.storage.data["config.v1"]["xpSources"]["voice"]["enabled"] = False
            self.assertEqual((await self.award("four"))["reason"], "disabled")
            self.assertEqual(await self.history(), before_history)

    async def test_external_signal_and_reward_actual_source_deltas(self):
        config = self.storage.data["config.v1"]
        config["achievements"] = [deepcopy(next(
            item for item in DEFAULT_CONFIG["achievements"] if item["id"] == "first-game"
        ))]
        config["rewards"] = [{
            "id": "starter-pack", "name": "Starter Pack", "enabled": True,
            "trigger": {"type": "xp", "xp": 25},
            "grants": [{"type": "xp_bonus", "xp": 10}],
        }]
        signal = {"memberId": 7, "provider": "profile", "signal": "first_game_added",
                  "dedupeKey": "private-event-id", "occurredAt": 1700000000}
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1800000000):
            await self.skill.record_signal(self.ctx, signal)
            await self.skill.record_signal(self.ctx, signal)
        self.assertEqual(await self.history(), [
            {"source": "reward", "xp": 10, "awardedAt": 1800000000},
            {"source": "achievement", "xp": 25, "awardedAt": 1800000000},
        ])

    async def test_private_actor_only_and_no_read_side_effects(self):
        await self.award("private-peer", member=8)
        self.storage.data["member.v1:7"] = {"totalXp": 42, "sourceXp": {"voice": 42}}
        before = deepcopy(self.storage.data)
        self.assertEqual(await self.history(), [])
        self.assertEqual(len(await self.history(SimpleNamespace(**{**vars(self.actor), "actor_id": 8}))), 1)
        for payload in ({"memberId": 8}, {"memberId": 7}, {"guildId": 1}, {"actorId": 8}, {"limit": 1}, None):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                await self.skill.xp_history(self.actor, payload)
        with self.assertRaises(PermissionError):
            await self.skill.xp_history(self.ctx, {})
        for member in (SimpleNamespace(id=8, is_bot=False), SimpleNamespace(id=7, is_bot=True)):
            async def lookup(**kwargs):
                return member
            with patch.object(self.actor.discord, "get_member", lookup), self.assertRaises(PermissionError):
                await self.history()
        with patch.object(self.actor.discord, "get_member", side_effect=ResourceNotFoundError("missing")):
            with self.assertRaises(ResourceNotFoundError):
                await self.history()
        self.assertEqual(self.storage.data, before)
        self.assertEqual(await self.history(SimpleNamespace(**{**vars(self.actor), "storage": FakeStorage()})), [])

    async def test_custom_source_and_stored_metadata_are_not_disclosed(self):
        self.storage.data["config.v1"]["xpSources"]["private-id-12345"] = {"enabled": True, "xp": 4}
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1800000000):
            await self.award("private-key", source="private-id-12345")
        self.storage.data["xp-history.v1:7"][0]["otherMemberId"] = 8
        self.assertEqual(await self.history(), [{"source": "other", "xp": 4, "awardedAt": 1800000000}])

    async def test_registered_public_contract(self):
        handlers = {}
        await self.skill.register(SimpleNamespace(management=SimpleNamespace(expose=handlers.__setitem__)))
        self.assertEqual(handlers["progression.xp-history.v1"], self.skill.xp_history)
        self.assertEqual(await handlers["progression.xp-history.v1"](self.actor, {}), {"entries": []})

    async def page(self, number, actor=None):
        return await self.skill.xp_history(actor or self.actor, {"page": number})

    async def test_full_history_pages_every_award_across_days(self):
        self.storage.data["config.v1"]["xpSources"]["voice"]["dailyCap"] = 1000
        for index in range(25):
            # Two awards per day, so the journal spans several day keys.
            with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1800000000 + index * 43200):
                await self.award(f"full-{index}")
        first, second, third = await self.page(0), await self.page(1), await self.page(2)
        self.assertEqual((first["page"], first["hasMore"], len(first["entries"])), (0, True, 10))
        self.assertEqual((second["hasMore"], len(second["entries"])), (True, 10))
        self.assertEqual((third["hasMore"], len(third["entries"])), (False, 5))
        times = [row["awardedAt"] for page in (first, second, third) for row in page["entries"]]
        self.assertEqual(times, [1800000000 + i * 43200 for i in reversed(range(25))])
        self.assertEqual(first["entries"], await self.history())
        self.assertEqual((await self.page(9))["entries"], [])
        self.assertGreater(len([k for k in self.storage.data if k.startswith("xp-journal.v1:7:")]), 10)

    async def test_full_history_appends_pre_journal_entries_without_duplicates(self):
        legacy = [{"source": "voice", "xp": 5, "awardedAt": 1700000000 + i} for i in reversed(range(3))]
        self.storage.data["xp-history.v1:7"] = deepcopy(legacy)
        self.assertEqual((await self.page(0))["entries"], legacy)
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1800000000):
            await self.award("after-upgrade")
        entries = (await self.page(0))["entries"]
        self.assertEqual(entries, [{"source": "voice", "xp": 5, "awardedAt": 1800000000}] + legacy)

    async def test_full_history_is_actor_only_and_validates_page(self):
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1800000000):
            await self.award("peer", member=8)
            await self.award("member-70", member=70)
        self.assertEqual((await self.page(0))["entries"], [])
        self.assertEqual(len((await self.page(0, SimpleNamespace(**{**vars(self.actor), "actor_id": 8})))["entries"]), 1)
        for payload in ({"page": -1}, {"page": "1"}, {"page": True}, {"page": 1.0}, {"page": 0, "memberId": 8}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                await self.skill.xp_history(self.actor, payload)
        with self.assertRaises(PermissionError):
            await self.skill.xp_history(self.ctx, {"page": 0})

    async def test_dailies_is_a_known_history_source(self):
        self.storage.data["config.v1"]["xpSources"]["dailies"] = {"enabled": True, "xp": 10}
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1800000000):
            await self.award("daily", source="dailies")
        self.assertEqual(await self.history(), [{"source": "dailies", "xp": 10, "awardedAt": 1800000000}])

    async def test_existing_thanks_award_journal_contains_no_counterparty(self):
        from hashlib import sha256
        self.storage.data["config.v1"]["appreciationXp"] = {
            "enabled": True, "epoch": 1700000000, "xp": 5, "dailyCap": 100,
        }
        receipt = {"receiptId": sha256(b"123:event:1700000000:7:8").hexdigest(),
                   "guildId": 123, "occurrenceId": "event:1700000000",
                   "giverId": "7", "recipientId": "8", "acceptedAt": 1700003600,
                   "epoch": 1700000000}
        self.ctx.guild_id = 123
        with patch("gamerhq_skill_xp_progression.progression.time.time", return_value=1800000000):
            self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, receipt))["awardedXp"], 5)
            self.assertEqual((await self.skill.record_appreciation_receipt(self.ctx, receipt))["reason"], "duplicate")
        self.assertEqual(await self.history(), [{"source": "sayThanks", "xp": 5, "awardedAt": 1800000000}])
        self.assertEqual(await self.history(SimpleNamespace(**{**vars(self.actor), "actor_id": 8})), [])


class ExtendedCatalogTests(unittest.IsolatedAsyncioTestCase):
    """0.6.0: extended catalogue, signal thresholds, chat metric, GamerHQ Legend."""

    async def asyncSetUp(self):
        from gamerhq_skill_xp_progression.progression import EXTENDED_ACHIEVEMENTS
        self.catalog = EXTENDED_ACHIEVEMENTS
        self.skill = ProgressionSkill()
        self.storage = FakeStorage()
        self.discord = FakeDiscord()
        self.audit = FakeAudit()
        self.ctx = SimpleNamespace(storage=self.storage, discord=self.discord, audit=self.audit, actor_id=None)
        await self.skill.enable(self.ctx)

    async def setup_catalog(self):
        """Public catalogue plus made-up hidden samples, as a Host stores them."""
        result = await self.skill.catalog_setup(self.ctx, {"catalog": "gamerhq-extended-v1"})
        config = deepcopy(self.storage.data["config.v1"])
        known = {item["id"] for item in config["achievements"]}
        for ident, name, extra, repeatable in (
            ("sample-ten", "Sample Ten", {"threshold": 10}, False),
            ("sample-once", "Sample Once", {}, False),
            ("sample-yearly", "Sample Yearly", {}, True),
        ):
            if ident not in known:
                config["achievements"].append({"id": ident, "name": name, "xp": 25, "enabled": True,
                    "repeatable": repeatable, "collectionKind": "hidden",
                    "condition": {"type": "external_signal", "provider": "fun",
                                  "signal": ident.replace("-", "_"), **extra}})
        self.storage.data["config.v1"] = validate_config(config)
        return result

    def test_public_catalogues_contain_no_hidden_achievement(self):
        from gamerhq_skill_xp_progression.progression import APPRECIATION_ACHIEVEMENTS
        for item in (*self.catalog, *APPRECIATION_ACHIEVEMENTS):
            self.assertNotEqual(item.get("collectionKind"), "hidden")

    async def signal(self, signal, key, provider="fun", member=7):
        return await self.skill.record_signal(self.ctx, {"memberId": member, "provider": provider,
            "signal": signal, "dedupeKey": key, "occurredAt": 1790000000})

    def state(self, member=7):
        return self.storage.data.get(f"member.v1:{member}") or {}

    async def test_catalog_setup_is_idempotent_trusted_and_keeps_owner_edits(self):
        config = self.storage.data.get("config.v1") or validate_config(DEFAULT_CONFIG)
        config = deepcopy(config)
        config["achievements"].append({"id": "collector", "name": "Owner Collector", "xp": 3,
            "condition": {"type": "external_signal", "provider": "profile", "signal": "games_collected_10"}})
        self.storage.data["config.v1"] = validate_config(config)
        first = await self.setup_catalog()
        self.assertNotIn("collector", first["added"])
        self.assertEqual(len(first["added"]), len(self.catalog) - 1)
        names = {item["id"]: item["name"] for item in self.storage.data["config.v1"]["achievements"]}
        self.assertEqual(names["collector"], "Owner Collector")
        second = await self.setup_catalog()
        self.assertEqual(second["added"], ())
        self.assertEqual(second["revision"], first["revision"])
        with self.assertRaises(PermissionError):
            await self.skill.catalog_setup(SimpleNamespace(**{**vars(self.ctx), "actor_id": 7}),
                                           {"catalog": "gamerhq-extended-v1"})
        with self.assertRaises(ValueError):
            await self.skill.catalog_setup(self.ctx, {"catalog": "other"})

    async def test_signal_threshold_counts_unique_signals_only(self):
        await self.setup_catalog()
        for day in range(9):
            result = await self.signal("sample_ten", f"ten:{day}")
            self.assertEqual(result["unlockedAchievements"], ())
        duplicate = await self.signal("sample_ten", "ten:8")
        self.assertEqual(duplicate["reason"], "duplicate")
        result = await self.signal("sample_ten", "ten:9")
        self.assertEqual([(a["id"], a["kind"], a["xp"]) for a in result["unlockedAchievements"]],
                         [("sample-ten", "hidden", 25)])
        self.assertEqual(self.state()["signalCounts"]["fun:sample_ten"], 10)
        again = await self.signal("sample_ten", "ten:10")
        self.assertEqual(again["unlockedAchievements"], ())

    async def test_unknown_signals_do_not_grow_member_state(self):
        await self.setup_catalog()
        await self.signal("not_configured", "x:1")
        self.assertEqual(self.state().get("signalCounts", {}), {})

    async def test_repeatable_hidden_counts_each_year(self):
        await self.setup_catalog()
        first = await self.signal("sample_yearly", "yearly:2026")
        second = await self.signal("sample_yearly", "yearly:2027")
        self.assertEqual(first["unlockedAchievements"][0]["totalOccurrences"], 1)
        self.assertEqual(second["unlockedAchievements"][0]["totalOccurrences"], 2)

    async def test_hidden_unlock_is_not_in_skill_public_announcement(self):
        await self.setup_catalog()
        config = deepcopy(self.storage.data["config.v1"])
        config["announcements"].update({"enabled": True, "channelId": 55, "levelUp": False})
        self.storage.data["config.v1"] = config
        await self.signal("sample_once", "once:1")
        self.assertEqual(self.discord.sent, [])
        await self.signal("games_collected_10", "games:7", provider="profile")
        self.assertEqual(len(self.discord.sent), 1)
        self.assertIn("Collector", self.discord.sent[0]["content"])

    async def test_chat_activity_counts_chatter_metric(self):
        await self.setup_catalog()
        result = await self.skill.record_activity(self.ctx, {"memberId": 7, "source": "chat", "units": 1,
            "dedupeKey": "chat:1", "occurredAt": 1790000000})
        self.assertGreater(result["awardedXp"], 0)
        self.assertEqual(self.state()["metrics"]["chatMessages"], 1)

    async def test_legend_needs_every_other_achievement_including_boost(self):
        await self.setup_catalog()
        config = self.storage.data["config.v1"]
        legend = next(item for item in config["achievements"] if item["id"] == "gamerhq-legend")
        required = ProgressionSkill._collection_requirements(config, legend)
        self.assertIn("server-booster", required)
        self.assertNotIn("gamerhq-legend", required)
        self.assertIn("sample-ten", required)
        others = sorted(required - {"sample-once"})
        self.storage.data["member.v1:7"] = {"totalXp": 0, "achievements": others,
                                             "achievementCounts": {i: 1 for i in others}}
        view = await self.skill.achievement_collection(SimpleNamespace(**{**vars(self.ctx), "actor_id": 7}),
                                                       {"filter": "special"})
        row = next(r for r in view["entries"] if r["name"] == "GamerHQ Legend")
        self.assertEqual(row["progress"], {"current": len(required) - 1, "target": len(required)})
        result = await self.signal("sample_once", "once:1")
        self.assertEqual([a["id"] for a in result["unlockedAchievements"]], ["sample-once", "gamerhq-legend"])
        self.assertEqual(result["unlockedAchievements"][1]["xp"], 1000)

    async def test_hidden_threshold_progress_stays_redacted_and_standard_progress_shows(self):
        await self.setup_catalog()
        await self.signal("sample_ten", "ten:1")
        view = await self.skill.achievement_collection(SimpleNamespace(**{**vars(self.ctx), "actor_id": 7}),
                                                       {"pageSize": 25})
        self.assertNotIn("Sample Ten", {row["name"] for row in view["entries"]})
        self.assertGreaterEqual(view["hiddenLockedCount"], 3)

    def test_validation_rejects_bad_signal_and_collection_shapes(self):
        base = deepcopy(DEFAULT_CONFIG)
        for bad in (
            {"id": "x", "name": "X", "repeatable": True,
             "condition": {"type": "external_signal", "provider": "fun", "signal": "s", "threshold": 3}},
            {"id": "x", "name": "X", "repeatable": True, "condition": {"type": "collection_complete"}},
            {"id": "x", "name": "X", "condition": {"type": "collection_complete", "exclude": "server-booster"}},
            {"id": "x", "name": "X", "condition": {"type": "external_signal", "provider": "fun",
                                                    "signal": "s", "threshold": 0}},
        ):
            config = deepcopy(base)
            config["achievements"] = [bad]
            with self.assertRaises(ValueError):
                validate_config(config)

    async def test_setup_moves_only_the_old_default_exclusion(self):
        await self.setup_catalog()
        config = deepcopy(self.storage.data["config.v1"])
        legend = next(item for item in config["achievements"] if item["id"] == "gamerhq-legend")
        legend["condition"] = {"type": "collection_complete", "exclude": ["server-booster"]}
        self.storage.data["config.v1"] = validate_config(config)
        result = await self.setup_catalog()
        self.assertEqual(result["added"], ())
        legend = next(item for item in self.storage.data["config.v1"]["achievements"] if item["id"] == "gamerhq-legend")
        self.assertEqual(legend["condition"]["exclude"], [])
        config = deepcopy(self.storage.data["config.v1"])
        next(item for item in config["achievements"] if item["id"] == "gamerhq-legend")["condition"]["exclude"] = ["chatterbox"]
        self.storage.data["config.v1"] = validate_config(config)
        revision = self.storage.data["config.v1"]["revision"]
        await self.setup_catalog()
        self.assertEqual(self.storage.data["config.v1"]["revision"], revision)
