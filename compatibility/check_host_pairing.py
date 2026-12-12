"""Offline external-package compatibility check against a pinned public Host.

Copied into the Host test directory in CI so the Host's existing isolation
fixture is used. No import of Host internals in the portable Skill package.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import discord

from database import db
from hosts.gamerhq.skill_runtime import GamerHQSkillRuntime
from hosts.gamerhq.skill_packages import load_external_skill_packages
from skill_runtime.runtime.management_router import SkillManagementError
from services.progression_event_awards import CompletedOccurrenceEvidence, award_confirmed_occurrence
import gamerhq_skill_xp_progression


ACTOR = 1570000000000000001
PEER = 1570000000000000002


def guild_fixture(ident):
    guild = SimpleNamespace(id=ident, channels=[], roles=[])
    guild.me = SimpleNamespace(guild_permissions=discord.Permissions(manage_roles=True))
    members = {member_id: SimpleNamespace(id=member_id, guild=guild, bot=False, roles=[],
        display_name=f"Player {index}", joined_at=None) for index,member_id in enumerate((ACTOR,PEER))}
    guild.get_member = members.get
    guild.fetch_member = AsyncMock(side_effect=AssertionError("Unexpected network lookup"))
    return guild


class InstalledProgressionPairingTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        db_path = patch.object(db, "DB_PATH", Path(self.directory.name) / "state.db")
        db_path.start()
        self.addCleanup(db_path.stop)
        db.init_db()
        self.guilds = {ident: guild_fixture(ident) for ident in (1,2)}
        self.bot = SimpleNamespace(get_guild=self.guilds.get)
        self.runtime = GamerHQSkillRuntime(self.bot)
        self.bot.skill_runtime = self.runtime
        report = load_external_skill_packages(self.runtime, ("progression",))
        self.assertEqual(report.loaded, ("progression",))
        self.assertEqual(self.runtime.registry.get("progression").manifest.version, "0.3.0")
        self.assertFalse(Path(gamerhq_skill_xp_progression.__file__).resolve().is_relative_to(Path.cwd()))
        await self.runtime.register_all()
        for ident in self.guilds:
            await self.runtime.install_skill(guild_id=ident,skill_id="progression")
            await self.runtime.enable_skill(guild_id=ident,skill_id="progression")
        self.notice = AsyncMock(return_value=True)
        log = patch("services.server_log_service.emit",self.notice)
        log.start()
        self.addCleanup(log.stop)

    async def call(self, operation, payload=None, *, guild=1, actor=None):
        return await self.runtime.call_management(guild_id=guild,skill_id="progression",
            contract_id=f"progression.{operation}.v1",payload=dict(payload or {}),actor_id=actor)

    async def test_real_runtime_sqlite_config_preview_and_actor_privacy(self):
        original = (await self.call("get-config"))["config"]
        draft = (await self.call("get-config"))["config"]
        draft["leaderboard"]["enabled"] = True
        preview = await self.call("validate-config",{"config":draft,"expectedRevision":original["revision"]})
        self.assertTrue(preview["valid"])
        self.assertEqual((await self.call("get-config"))["config"],original)
        self.notice.assert_not_awaited()
        await self.call("update-config",{"config":draft,"expectedRevision":original["revision"]})
        self.assertFalse((await self.call("get-config",guild=2))["config"]["leaderboard"]["enabled"])
        with self.assertRaises(SkillManagementError):
            await self.call("record-activity",{"memberId":ACTOR,"source":"voice"},actor=ACTOR)
        with self.assertRaises(SkillManagementError):
            await self.call("member-status",{"memberId":PEER},actor=ACTOR)
        signal={"memberId":ACTOR,"provider":"profile","signal":"first_game_added",
                "dedupeKey":"profile:fixture:first","occurredAt":1790000000}
        result=await self.call("record-signal",signal)
        self.assertEqual(result["totalXp"],25)
        self.assertEqual((await self.call("record-signal",signal))["reason"],"duplicate")
        self.assertEqual((await self.call("member-status",actor=ACTOR))["totalXp"],25)
        self.assertEqual((await self.call("member-status",guild=2,actor=ACTOR))["totalXp"],0)
        self.assertEqual((await self.call("leaderboard",actor=PEER))["entries"],())
        await self.call("leaderboard-visibility",{"visible":True},actor=ACTOR)
        rows=(await self.call("leaderboard",actor=PEER))["entries"]
        self.assertEqual([(row["memberId"],row["totalXp"]) for row in rows],[(str(ACTOR),25)])
        await self.call("leaderboard-visibility",{"visible":False},actor=ACTOR)
        self.assertEqual((await self.call("leaderboard",actor=PEER))["entries"],())

    async def test_real_runtime_confirmed_event_receipts_survive_restart(self):
        evidence=CompletedOccurrenceEvidence(1,"paired-fixture",1790000000,1790000600,
            "completed",(ACTOR,PEER),ACTOR,True)
        result=await award_confirmed_occurrence(self.bot,self.guilds[1],evidence,
            not_before=1790000000,now=1790000700)
        self.assertEqual(result["state"],"processed")
        original=await self.call("member-status",actor=ACTOR)
        self.assertEqual(original["sourceXp"]["communityEvent"],50)
        self.assertEqual(original["sourceXp"]["eventHost"],40)
        self.assertEqual(original["metrics"]["lfgParticipations"],1)
        self.assertEqual((await self.call("member-status",guild=2,actor=ACTOR))["totalXp"],0)
        restarted=GamerHQSkillRuntime(self.bot)
        self.assertEqual(load_external_skill_packages(restarted,("progression",)).loaded,("progression",))
        await restarted.register_all()
        await restarted.restore_guild(guild_id=1)
        self.runtime=restarted
        self.bot.skill_runtime=restarted
        self.assertEqual((await award_confirmed_occurrence(self.bot,self.guilds[1],evidence,
            not_before=1790000000,now=1790000700))["state"],"processed")
        self.assertEqual(await self.call("member-status",actor=ACTOR),original)


    async def test_real_runtime_filtered_catalog_hidden_privacy_and_tenant(self):
        config = (await self.call("get-config"))["config"]
        config["achievements"] = [
            {"id": "secret-filter", "name": "Secret Filter", "xp": 0,
             "collectionKind": "hidden", "collectionCategory": "appreciation",
             "condition": {"type": "external_signal", "provider": "fixture", "signal": "hidden"}},
            {"id": "voice-filter", "name": "Voice Filter", "xp": 0,
             "collectionCategory": "voice",
             "condition": {"type": "metric_at_least", "metric": "voiceMinutes", "threshold": 60}},
        ]
        config["rewards"] = []
        await self.call("update-config", {"config": config, "expectedRevision": config["revision"]})
        baseline = await self.call("achievement-collection", actor=ACTOR)
        for payload in ({"filter": "hidden"}, {"category": "appreciation"},
                        {"filter": "locked", "category": "appreciation"}):
            filtered = await self.call("achievement-collection", payload, actor=ACTOR)
            self.assertEqual(filtered["entries"], ())
            self.assertEqual(filtered["matchingCount"], 0)
            for key in ("catalogCount", "visibleCount", "hiddenLockedCount", "earnedCount"):
                self.assertEqual(filtered[key], baseline[key])
            self.assertNotIn("Secret Filter", repr(filtered))
            self.assertNotIn("secret-filter", repr(filtered))
        self.assertEqual(baseline["hiddenLockedCount"], 1)
        for actor, payload in ((None, {}), (ACTOR, {"memberId": PEER, "filter": "hidden"})):
            with self.assertRaises(SkillManagementError):
                await self.call("achievement-collection", payload, actor=actor)
        signal = {"memberId": ACTOR, "provider": "fixture", "signal": "hidden",
                  "dedupeKey": "fixture:filter:unlock", "occurredAt": 1790000000}
        await self.call("record-signal", signal)
        earned = await self.call("achievement-collection", {"filter": "hidden",
            "category": "appreciation"}, actor=ACTOR)
        self.assertEqual(earned["matchingCount"], 1)
        self.assertEqual(earned["entries"][0]["name"], "Secret Filter")
        self.assertEqual(earned["entries"][0]["firstUnlockedAt"], 1790000000)
        self.assertEqual((await self.call("member-status", actor=ACTOR))["totalXp"], 0)
        for guild, actor in ((1, PEER), (2, ACTOR)):
            other = await self.call("achievement-collection", {"category": "appreciation"},
                                    guild=guild, actor=actor)
            self.assertNotIn("Secret Filter", repr(other))
        restarted = GamerHQSkillRuntime(self.bot)
        self.assertEqual(load_external_skill_packages(restarted, ("progression",)).loaded, ("progression",))
        await restarted.register_all()
        await restarted.restore_guild(guild_id=1)
        self.runtime = restarted
        self.bot.skill_runtime = restarted
        self.assertEqual(await self.call("achievement-collection", {"filter": "hidden",
            "category": "appreciation"}, actor=ACTOR), earned)


    async def test_old_source_roundtrip_retains_new_metadata_and_existing_state(self):
        old = load_released_source()
        if old is None:
            self.skipTest("Exact old source is supplied only by the rollback qualification job.")
        config = (await self.call("get-config"))["config"]
        config["achievements"] = [
            {"id": "candidate-unlock", "name": "Candidate Unlock", "xp": 3,
             "collectionCategory": "community",
             "condition": {"type": "external_signal", "provider": "fixture", "signal": "candidate"}},
            {"id": "older-unlock", "name": "Older Unlock", "xp": 7,
             "condition": {"type": "external_signal", "provider": "fixture", "signal": "older"}},
        ]
        config["rewards"] = []
        config["leaderboard"]["enabled"] = True
        config = (await self.call("update-config", {"config": config,
                  "expectedRevision": config["revision"]}))["config"]
        self.assertEqual(rollback_blockers(config, old, delivery_quiesced=True,
                         state_reconciled=True), ())
        signal = {"memberId": ACTOR, "provider": "fixture", "signal": "candidate",
                  "dedupeKey": "fixture:rollback:candidate", "occurredAt": 1790000000}
        await self.call("record-signal", signal)
        await self.call("leaderboard-visibility", {"visible": True}, actor=ACTOR)
        before = await self.call("member-status", actor=ACTOR)
        self.assertEqual(before["totalXp"], 3)
        collection = await self.call("achievement-collection", actor=ACTOR)
        self.assertEqual(collection["entries"][0]["firstUnlockedAt"], 1790000000)

        # Real Host SQLite, exact released source class in a separate Runtime.
        # This is not a test of the released wheel's packaging or admission.
        legacy = GamerHQSkillRuntime(self.bot)
        legacy.register(old.ProgressionSkill(), source_kind="external",
                        source_distribution="gamerhq-skill-xp-progression")
        await legacy.register_all()
        await legacy.restore_guild(guild_id=1)
        await legacy.restore_guild(guild_id=2)
        self.runtime = legacy
        self.bot.skill_runtime = legacy
        self.assertEqual(await self.call("member-status", actor=ACTOR), before)
        self.assertEqual((await self.call("record-signal", signal))["reason"], "duplicate")
        previous_config = (await self.call("get-config"))["config"]
        self.assertEqual(previous_config["achievements"][0]["collectionCategory"], "community")
        previous_config["announcements"]["enabled"] = False
        await self.call("update-config", {"config": previous_config,
                        "expectedRevision": previous_config["revision"]})
        older_signal = {**signal, "signal": "older", "dedupeKey": "fixture:rollback:older",
                        "occurredAt": 1790000100}
        self.assertEqual((await self.call("record-signal", older_signal))["totalXp"], 10)
        await self.call("leaderboard-visibility", {"visible": False}, actor=ACTOR)
        legacy_status = await self.call("member-status", actor=ACTOR)
        self.assertFalse(legacy_status["leaderboardVisible"])
        self.assertEqual((await self.call("member-status", guild=2, actor=ACTOR))["totalXp"], 0)

        restarted = GamerHQSkillRuntime(self.bot)
        self.assertEqual(load_external_skill_packages(restarted, ("progression",)).loaded, ("progression",))
        await restarted.register_all()
        await restarted.restore_guild(guild_id=1)
        await restarted.restore_guild(guild_id=2)
        self.runtime = restarted
        self.bot.skill_runtime = restarted
        self.assertEqual(await self.call("member-status", actor=ACTOR), legacy_status)
        after = await self.call("achievement-collection", actor=ACTOR)
        rows = {row["name"]: row for row in after["entries"]}
        self.assertEqual(rows["Candidate Unlock"]["firstUnlockedAt"], 1790000000)
        self.assertEqual(rows["Candidate Unlock"]["category"], "community")
        # A first unlock performed by the old writer has no new metadata.
        self.assertIsNone(rows["Older Unlock"]["firstUnlockedAt"])
        self.assertEqual((await self.call("record-signal", older_signal))["reason"], "duplicate")
        self.assertEqual((await self.call("record-signal", signal))["reason"], "duplicate")
        self.assertEqual(await self.call("member-status", actor=ACTOR), legacy_status)
        self.assertEqual((await self.call("member-status", guild=2, actor=ACTOR))["totalXp"], 0)
        self.assertFalse((await self.call("get-config"))["config"]["announcements"]["enabled"])

    async def test_downgrade_review_blocks_incompatible_config_without_rewriting(self):
        from copy import deepcopy
        old = load_released_source()
        if old is None:
            self.skipTest("Exact old source is supplied only by the rollback qualification job.")
        original = (await self.call("get-config"))["config"]
        config = deepcopy(original)
        config["achievements"][0]["xp"] = 0
        config["achievements"][0]["enabled"] = False
        # The old validator rejects even a disabled definition.
        with self.assertRaises(ValueError):
            old.validate_config(config)
        self.assertIn("zero-xp-definition", rollback_blockers(config, old,
                      delivery_quiesced=True, state_reconciled=True))
        self.assertEqual((await self.call("get-config"))["config"], original)
        active = deepcopy(original)
        active["appreciationXp"] = {"enabled": True, "epoch": 1790000000}
        old.validate_config(active)  # Syntactically accepted, behavior NOT equivalent.
        self.assertIn("appreciation-enabled", rollback_blockers(active, old,
                      delivery_quiesced=True, state_reconciled=True))
        self.assertEqual(set(rollback_blockers(original, old, delivery_quiesced=False,
                         state_reconciled=False)), {"delivery-not-quiesced", "state-not-reconciled"})
        self.assertEqual(rollback_blockers(original, old, delivery_quiesced=True,
                         state_reconciled=True), ())
        self.assertEqual((await self.call("get-config"))["config"], original)



    def duration_payloads(self, *, event_id, start, official, member=ACTOR, host=True, guild=1):
        import importlib.util
        if importlib.util.find_spec("services.progression_duration_awards") is None:
            self.skipTest("Duration planner is only supplied by exact RC26 qualification Host.")
        from services.progression_duration_awards import (
            FinalDurationEvidence, QualifiedDuration, plan_duration_awards,
        )
        evidence = FinalDurationEvidence(guild_id=guild, event_id=event_id, start_at=start,
            scheduled_end_at=start+3600, completed_at=start+3600, native=True,
            status="completed", official=official, epoch=1790000000,
            members=(QualifiedDuration(member, 3600, 3600 if host else 0),))
        return plan_duration_awards(evidence, guild_id=guild, epoch=1790000000,
            now=start+3600, legacy_receipt_exists=False)

    async def test_real_runtime_manual_and_duration_identities_both_orders(self):
        # Deliberately simulate a mistaken concurrent legacy/new dispatch in
        # qualification. The production producer gate must prevent it.
        first, second = 1790000000, 1790007200
        planned_first = self.duration_payloads(event_id="shared-fixture", start=first, official=False)
        planned_second = self.duration_payloads(event_id="shared-fixture", start=second, official=False)
        config = (await self.call("get-config"))["config"]
        config["achievements"] = []
        config["rewards"] = []
        await self.call("update-config", {"config": config, "expectedRevision": config["revision"]})
        old_first = CompletedOccurrenceEvidence(1, "shared-fixture", first, first+3600,
            "completed", (ACTOR,), ACTOR, True)
        result = await award_confirmed_occurrence(self.bot, self.guilds[1], old_first,
            not_before=first, now=first+3600)
        self.assertEqual(result["state"], "processed")
        self.assertEqual((await self.call("member-status", actor=ACTOR))["totalXp"], 90)
        for payload in planned_first:
            duplicate = await self.call("record-activity", payload)
            self.assertEqual((duplicate["reason"], duplicate["awardedXp"]), ("duplicate", 0))
        for payload, expected in zip(planned_second, (25, 40)):
            self.assertEqual((await self.call("record-activity", payload))["awardedXp"], expected)
        old_second = CompletedOccurrenceEvidence(1, "shared-fixture", second, second+3600,
            "completed", (ACTOR,), ACTOR, True)
        self.assertEqual((await award_confirmed_occurrence(self.bot, self.guilds[1], old_second,
            not_before=first, now=second+3600))["state"], "processed")
        expected = await self.call("member-status", actor=ACTOR)
        self.assertEqual(expected["totalXp"], 155)
        self.assertEqual(expected["sourceXp"], {"communityEvent": 50, "lfgParticipation": 25, "eventHost": 80})
        self.assertEqual(expected["metrics"]["lfgParticipations"], 2)
        self.assertEqual(expected["metrics"]["eventsHosted"], 2)

        restarted = GamerHQSkillRuntime(self.bot)
        self.assertEqual(load_external_skill_packages(restarted, ("progression",)).loaded, ("progression",))
        await restarted.register_all()
        await restarted.restore_guild(guild_id=1)
        await restarted.restore_guild(guild_id=2)
        self.runtime = restarted
        self.bot.skill_runtime = restarted
        for payload in (*planned_first, *planned_second):
            self.assertEqual((await self.call("record-activity", payload))["reason"], "duplicate")
        self.assertEqual(await self.call("member-status", actor=ACTOR), expected)
        self.assertEqual((await self.call("member-status", guild=2, actor=ACTOR))["totalXp"], 0)
        # Exact same activity identity in another tenant is independent.
        other = self.duration_payloads(event_id="shared-fixture", start=first, official=False,
                                        guild=2, host=False)[0]
        self.assertEqual((await self.call("record-activity", other, guild=2))["awardedXp"], 25)
        self.assertEqual(await self.call("member-status", actor=ACTOR), expected)

    async def test_real_runtime_disabled_is_not_terminal_and_cap_receipt_is_terminal(self):
        start = 1790000000
        first, = self.duration_payloads(event_id="cap-first", start=start,
                                       official=True, member=PEER, host=False)
        second, = self.duration_payloads(event_id="cap-second", start=start+7200,
                                        official=True, member=PEER, host=False)
        config = (await self.call("get-config"))["config"]
        config["achievements"] = []
        config["rewards"] = []
        config["xpSources"]["communityEvent"]["dailyCap"] = 50
        config["xpSources"]["communityEvent"]["enabled"] = False
        config = (await self.call("update-config", {"config": config,
                  "expectedRevision": config["revision"]}))["config"]
        disabled = await self.call("record-activity", first)
        self.assertEqual((disabled["reason"], disabled["awardedXp"]), ("disabled", 0))
        config["xpSources"]["communityEvent"]["enabled"] = True
        config = (await self.call("update-config", {"config": config,
                  "expectedRevision": config["revision"]}))["config"]
        self.assertEqual((await self.call("record-activity", first))["awardedXp"], 50)
        capped = await self.call("record-activity", second)
        self.assertEqual(capped["awardedXp"], 0)
        self.assertTrue(capped["dailyCapReached"])
        state = await self.call("member-status", actor=PEER)
        self.assertEqual((state["totalXp"], state["metrics"]["lfgParticipations"]), (50, 2))
        config["xpSources"]["communityEvent"]["dailyCap"] = 100
        await self.call("update-config", {"config": config, "expectedRevision": config["revision"]})
        # Cap was committed, not a transient disabled result. Even after a
        # cap increase and date change, the original identity cannot pay.
        replay = await self.call("record-activity", {**second, "occurredAt": second["occurredAt"]+86400})
        self.assertEqual((replay["reason"], replay["awardedXp"]), ("duplicate", 0))
        self.assertEqual(await self.call("member-status", actor=PEER), state)
        self.assertEqual((await self.call("member-status", guild=2, actor=PEER))["totalXp"], 0)


def load_released_source():
    """Load exact old source supplied from git show by qualification CI only."""
    import importlib.util
    import os
    import sys
    path = os.environ.get("GAMERHQ_ROLLBACK_030_SOURCE")
    if not path:
        return None
    name = "_progression_released_030_fixture"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        assert module.SKILL_VERSION == "0.3.0"
    return sys.modules[name]


def rollback_blockers(config, old, *, delivery_quiesced=False, state_reconciled=False):
    """Read-only REVIEW aid for this exact old source, not a deployment guard.

    No automatic approval: even an empty result requires external release,
    backup/restore, byte identity and tenant checks. Never modifies config.
    """
    from gamerhq_skill_xp_progression.progression import validate_config
    blockers = []
    try:
        normalized = validate_config(config)
    except (TypeError, ValueError, KeyError):
        return ("candidate-config-invalid",)
    if any(item["xp"] == 0 for item in normalized["achievements"]):
        blockers.append("zero-xp-definition")
    if normalized.get("appreciationXp", {}).get("enabled") is True:
        blockers.append("appreciation-enabled")
    if delivery_quiesced is not True:
        blockers.append("delivery-not-quiesced")
    if state_reconciled is not True:
        blockers.append("state-not-reconciled")
    try:
        previous = old.validate_config(config)
    except (TypeError, ValueError, KeyError):
        blockers.append("legacy-config-rejected")
    else:
        if previous != normalized:
            blockers.append("legacy-normalization-differs")
    return tuple(blockers)
