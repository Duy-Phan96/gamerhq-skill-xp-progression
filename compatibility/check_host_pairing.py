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

    async def test_real_runtime_collection_private_atomic_unlock_and_restart(self):
        config = (await self.call("get-config"))["config"]
        config["achievements"] = [
            {"id": "secret-collection-id", "name": "Secret Collection", "description": "Never show locked",
             "collectionKind": "hidden", "xp": 0,
             "condition": {"type": "external_signal", "provider": "fixture", "signal": "hidden"}},
            {"id": "public-collection-id", "name": "Voice Starter", "xp": 0,
             "condition": {"type": "metric_at_least", "metric": "voiceMinutes", "threshold": 60}},
        ]
        config["rewards"] = []
        await self.call("update-config", {"config": config, "expectedRevision": config["revision"]})
        before = await self.call("achievement-collection", actor=ACTOR)
        self.assertEqual(before["hiddenLockedCount"], 1)
        self.assertEqual(before["earnedCount"], 0)
        self.assertNotIn("Secret Collection", repr(before))
        for payload, actor in (({}, None), ({"memberId": PEER}, ACTOR), ({"memberId": ACTOR}, ACTOR)):
            with self.assertRaises(SkillManagementError):
                await self.call("achievement-collection", payload, actor=actor)
        signal = {"memberId": ACTOR, "provider": "fixture", "signal": "hidden",
                  "dedupeKey": "fixture:collection:1", "occurredAt": 1790000000}
        award = await self.call("record-signal", signal)
        self.assertEqual(award["totalXp"], 0)
        self.assertEqual((await self.call("record-signal", signal))["reason"], "duplicate")
        after = await self.call("achievement-collection", actor=ACTOR)
        self.assertEqual(after["earnedCount"], 1)
        unlocked = next(x for x in after["entries"] if x["name"] == "Secret Collection")
        self.assertTrue(unlocked["unlocked"])
        self.assertEqual(unlocked["firstUnlockedAt"], 1790000000)
        self.assertEqual(unlocked["occurrences"], 1)
        self.assertNotIn("Secret Collection", repr(await self.call("achievement-collection", actor=PEER)))
        self.assertNotIn("Secret Collection", repr(await self.call("achievement-collection", guild=2, actor=ACTOR)))
        self.assertEqual((await self.call("member-status", actor=ACTOR))["totalXp"], 0)
        restarted = GamerHQSkillRuntime(self.bot)
        self.assertEqual(load_external_skill_packages(restarted, ("progression",)).loaded, ("progression",))
        await restarted.register_all()
        await restarted.restore_guild(guild_id=1)
        self.runtime = restarted
        self.bot.skill_runtime = restarted
        self.assertEqual(await self.call("achievement-collection", actor=ACTOR), after)
        self.assertEqual((await self.call("record-signal", signal))["reason"], "duplicate")
        self.assertEqual(await self.call("achievement-collection", actor=ACTOR), after)
