"""Portable Progression & Achievements Skill.

V1 owns progression configuration, deterministic level math, activity awards,
achievement unlocks, reward execution and milestone announcements. Host-specific
Discord observation remains outside this package; the Skill uses only public
Runtime/SDK contracts and host-neutral adapters.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import time
import uuid
from typing import Any, Mapping
from datetime import datetime, timezone

from skill_runtime.contracts.capabilities import SkillCapability
from skill_runtime.contracts.lifecycle import SkillHealth
from skill_runtime.contracts.errors import ResourceNotFoundError
from skill_runtime.contracts.management import ManagementApiContract, ManagementConflictError
from skill_runtime.contracts.management_ui import ManagementDocumentBinding, ManagementField, ManagementSection, ManagementUiSchema
from skill_runtime.contracts.manifest import SkillManagementApis, SkillManifest


SKILL_ID = "progression"
SKILL_VERSION = "0.8.0"
RUNTIME_API_VERSION = "1"
MAX_REPEAT_AWARDS_PER_CALL = 100
MAX_ROLE_GRANTS_PER_CALL = 10
ROLE_CLAIM_SECONDS = 120
MAX_EFFECT_CAS_ATTEMPTS = 8
MAX_LEADERBOARD_SCAN = 5000
MAX_LEADERBOARD_MEMBER_LOOKUPS = 100

CONFIG_KEY = "config.v1"
MEMBER_KEY_PREFIX = "member.v1:"
ACHIEVEMENT_UNLOCK_KEY_PREFIX = "achievement-unlocks.v1:"
XP_HISTORY_KEY_PREFIX = "xp-history.v1:"
XP_HISTORY_LIMIT = 10
# 0.7.0 (owner wish 2026-12-17): the member sees every XP award, page by page.
# One key per member and UTC day keeps each value far below the 64 KiB limit.
XP_JOURNAL_KEY_PREFIX = "xp-journal.v1:"
XP_JOURNAL_DAY_LIMIT = 600
XP_HISTORY_PAGE_SIZE = 10
# Only stable categories are projected; custom configuration keys can contain
# arbitrary strings and are deliberately represented by the neutral "other".
XP_HISTORY_SOURCES = (
    "voice", "chat", "lfgParticipation", "eventHost", "communityEvent",
    "tournamentParticipation", "tournamentWin", "sayThanks", "other",
    "achievement", "reward", "dailies",
)

STATUS_API = "progression.status.v1"
GET_CONFIG_API = "progression.get-config.v1"
UPDATE_CONFIG_API = "progression.update-config.v1"
VALIDATE_CONFIG_API = "progression.validate-config.v1"
PREVIEW_LEVEL_API = "progression.preview-level.v1"
RECORD_ACTIVITY_API = "progression.record-activity.v1"
RECORD_SIGNAL_API = "progression.record-signal.v1"
MEMBER_STATUS_API = "progression.member-status.v1"
XP_HISTORY_API = "progression.xp-history.v1"
ACHIEVEMENT_COLLECTION_API = "progression.achievement-collection.v1"
COLLECTION_FILTERS = ("all", "unlocked", "locked", "standard", "hidden", "special")
COLLECTION_CATEGORIES = ("general", "voice", "events", "community", "appreciation")
APPRECIATION_AWARD_API = "progression.appreciation-award.v1"
APPRECIATION_SETUP_API = "progression.appreciation-setup.v1"
CATALOG_SETUP_API = "progression.catalog-setup.v1"
LEADERBOARD_API = "progression.leaderboard.v1"
LEADERBOARD_VISIBILITY_API = "progression.leaderboard-visibility.v1"

PROGRESSION_MANAGEMENT_APIS = (
    STATUS_API,
    GET_CONFIG_API,
    UPDATE_CONFIG_API,
    VALIDATE_CONFIG_API,
    PREVIEW_LEVEL_API,
    RECORD_ACTIVITY_API,
    RECORD_SIGNAL_API,
    MEMBER_STATUS_API,
    ACHIEVEMENT_COLLECTION_API,
    APPRECIATION_AWARD_API,
    APPRECIATION_SETUP_API,
    CATALOG_SETUP_API,
    LEADERBOARD_API,
    LEADERBOARD_VISIBILITY_API,
    XP_HISTORY_API,
)

PROGRESSION_CAPABILITIES = (
    SkillCapability.STORAGE_SKILL.value,
    SkillCapability.STORAGE_ATOMIC.value,
    SkillCapability.AUDIT_WRITE.value,
    SkillCapability.DISCORD_MESSAGES_SEND.value,
    SkillCapability.DISCORD_CHANNELS_READ.value,
    SkillCapability.DISCORD_MEMBERS_READ.value,
    SkillCapability.DISCORD_ROLES_MANAGE.value,
)

PROGRESSION_MANAGEMENT_UI = ManagementUiSchema(
    version="1",
    read_contract=GET_CONFIG_API,
    write_contract=UPDATE_CONFIG_API,
    document=ManagementDocumentBinding(
        read_path="config",
        write_path="config",
        revision_path="revision",
        expected_revision_key="expectedRevision",
    ),
    sections=(
        ManagementSection(
            id="xp-sources",
            title="XP Sources",
            description="Enable activity sources and tune their XP values.",
            fields=(
                ManagementField("voiceEnabled", "Voice XP", "boolean", "xpSources.voice.enabled"),
                ManagementField("voiceXp", "Voice XP per window", "integer", "xpSources.voice.xp", minimum=1),
                ManagementField("voiceWindowMinutes", "Voice window minutes", "integer", "xpSources.voice.windowMinutes", minimum=1),
                ManagementField("voiceDailyCap", "Voice daily XP cap", "integer", "xpSources.voice.dailyCap", minimum=1),
                ManagementField("voiceExcludeDeafened", "Exclude deafened voice members", "boolean", "xpSources.voice.excludeDeafened"),
                ManagementField("chatEnabled", "Chat XP", "boolean", "xpSources.chat.enabled"),
                ManagementField("chatXp", "Chat XP per activity window", "integer", "xpSources.chat.xp", minimum=1),
                ManagementField("chatCooldownMinutes", "Chat cooldown minutes", "integer", "xpSources.chat.cooldownMinutes", minimum=1),
                ManagementField("chatDailyCap", "Chat daily XP cap", "integer", "xpSources.chat.dailyCap", minimum=1),
                ManagementField("lfgEnabled", "LFG participation XP", "boolean", "xpSources.lfgParticipation.enabled"),
                ManagementField("lfgXp", "LFG participation XP", "integer", "xpSources.lfgParticipation.xp", minimum=1),
                ManagementField("lfgDailyCap", "LFG participation daily XP cap", "integer", "xpSources.lfgParticipation.dailyCap", minimum=1),
                ManagementField("eventHostEnabled", "Event host XP", "boolean", "xpSources.eventHost.enabled"),
                ManagementField("eventHostXp", "Event host XP", "integer", "xpSources.eventHost.xp", minimum=1),
                ManagementField("eventHostDailyCap", "Event host daily XP cap", "integer", "xpSources.eventHost.dailyCap", minimum=1),
                ManagementField("communityEventEnabled", "Official community event XP", "boolean", "xpSources.communityEvent.enabled"),
                ManagementField("communityEventXp", "Official community event XP", "integer", "xpSources.communityEvent.xp", minimum=1),
                ManagementField("communityEventDailyCap", "Official community event daily XP cap", "integer", "xpSources.communityEvent.dailyCap", minimum=1),
                ManagementField("tournamentParticipationEnabled", "Tournament participation XP", "boolean", "xpSources.tournamentParticipation.enabled"),
                ManagementField("tournamentParticipationXp", "Tournament participation XP", "integer", "xpSources.tournamentParticipation.xp", minimum=1),
                ManagementField("tournamentParticipationDailyCap", "Tournament participation daily XP cap", "integer", "xpSources.tournamentParticipation.dailyCap", minimum=1),
                ManagementField("tournamentWinEnabled", "Tournament win XP", "boolean", "xpSources.tournamentWin.enabled"),
                ManagementField("tournamentWinXp", "Tournament win XP", "integer", "xpSources.tournamentWin.xp", minimum=1),
                ManagementField("tournamentWinDailyCap", "Tournament win daily XP cap", "integer", "xpSources.tournamentWin.dailyCap", minimum=1),
            ),
        ),
        ManagementSection(
            id="level-curve",
            title="Level Curve",
            description="Control how XP requirements grow over time.",
            fields=(
                ManagementField("baseXp", "Base XP", "integer", "levelCurve.base", minimum=1),
                ManagementField("linearGrowth", "Linear growth", "integer", "levelCurve.linear", minimum=0),
                ManagementField("quadraticGrowth", "Quadratic growth", "integer", "levelCurve.quadratic", minimum=0),
                ManagementField("maxLevel", "Maximum level", "integer", "levelCurve.maxLevel", minimum=1, maximum=1000),
                ManagementField("unlimitedLevels", "No maximum level", "boolean", "levelCurve.unlimited"),
            ),
        ),
        ManagementSection(
            id="achievements",
            title="Achievements",
            description="Achievement definitions and milestone rewards.",
            fields=(
                ManagementField("achievements", "Achievements", "collection", "achievements"),
            ),
        ),
        ManagementSection(
            id="rewards",
            title="Rewards",
            description="Level, XP and achievement-triggered reward bundles.",
            fields=(
                ManagementField("rewards", "Rewards", "collection", "rewards"),
            ),
        ),
        ManagementSection(
            id="leaderboard",
            title="Leaderboard",
            description="Optional all-time ranking of members who explicitly opt in.",
            fields=(
                ManagementField("leaderboardEnabled", "Enable member leaderboard", "boolean", "leaderboard.enabled"),
            ),
        ),
        ManagementSection(
            id="announcements",
            title="Announcements",
            description="Choose when and where Progression posts member milestones.",
            fields=(
                ManagementField("announcementsEnabled", "Enable announcements", "boolean", "announcements.enabled"),
                ManagementField("announcementChannel", "Announcement channel", "discord_channel", "announcements.channelId"),
                ManagementField("announceLevelUps", "Post level ups", "boolean", "announcements.levelUp"),
                ManagementField("announceAchievements", "Post achievements", "boolean", "announcements.achievement"),
                ManagementField("announceRewards", "Post rewards", "boolean", "announcements.reward"),
                ManagementField("announcementTemplate", "Message template", "long_text", "announcements.template"),
            ),
        ),
    ),
)


DEFAULT_CONFIG = {
    "revision": 1,
    "levelCurve": {
        "base": 100,
        "linear": 20,
        "quadratic": 2,
        "maxLevel": 100,
    },
    "xpSources": {
        "voice": {
            "enabled": True,
            "xp": 5,
            "windowMinutes": 10,
            "dailyCap": 180,
            "requiresOtherHuman": True,
            "excludeAfk": True,
            "excludeDeafened": True,
        },
        "chat": {
            "enabled": True,
            "xp": 3,
            "cooldownMinutes": 5,
            "dailyCap": 120,
        },
        "lfgParticipation": {"enabled": True, "xp": 25, "dailyCap": 125},
        "eventHost": {"enabled": True, "xp": 40, "dailyCap": 120},
        "communityEvent": {"enabled": True, "xp": 50, "dailyCap": 100},
        "tournamentParticipation": {"enabled": True, "xp": 75, "dailyCap": 75},
        "tournamentWin": {"enabled": True, "xp": 100, "dailyCap": 100},
    },
    "achievements": [
        {
            "id": "server-booster",
            "name": "Server Booster",
            "emoji": "💎",
            "description": "Boost the Discord server.",
            "xp": 250,
            "enabled": True,
            "repeatable": False,
            "condition": {
                "type": "external_signal",
                "provider": "discord",
                "signal": "server_boosted",
            },
        },
        {
            "id": "first-game",
            "name": "First Game",
            "emoji": "🎮",
            "description": "Add your first game to your GamerHQ profile.",
            "xp": 25,
            "enabled": True,
            "repeatable": False,
            "condition": {
                "type": "external_signal",
                "provider": "profile",
                "signal": "first_game_added",
            },
        },
        {
            "id": "first-mate",
            "name": "First Mate",
            "emoji": "🤝",
            "description": "Take part in your first completed LFG event.",
            "xp": 50,
            "enabled": True,
            "repeatable": False,
            "condition": {"type": "metric_at_least", "metric": "lfgParticipations", "threshold": 1},
        },
        {
            "id": "event-regular",
            "name": "Event Regular",
            "emoji": "📅",
            "description": "Attend 10 completed events.",
            "xp": 150,
            "enabled": True,
            "repeatable": False,
            "condition": {"type": "metric_at_least", "metric": "lfgParticipations", "threshold": 10},
        },
        {
            "id": "community-host",
            "name": "Community Host",
            "emoji": "🎤",
            "description": "Host 10 completed events.",
            "xp": 300,
            "enabled": True,
            "repeatable": False,
            "condition": {"type": "metric_at_least", "metric": "eventsHosted", "threshold": 10},
        },
        {
            "id": "voice-rookie",
            "name": "Voice Rookie",
            "emoji": "🎙️",
            "description": "Spend 5 active hours in voice with other members.",
            "xp": 100,
            "enabled": True,
            "repeatable": False,
            "condition": {"type": "metric_at_least", "metric": "voiceMinutes", "threshold": 300},
        },
        {
            "id": "voice-regular",
            "name": "Voice Regular",
            "emoji": "🎙️",
            "description": "Spend 25 active hours in voice with other members.",
            "xp": 250,
            "enabled": True,
            "repeatable": False,
            "condition": {"type": "metric_at_least", "metric": "voiceMinutes", "threshold": 1500},
        },
        {
            "id": "voice-veteran",
            "name": "Voice Veteran",
            "emoji": "🎙️",
            "description": "Spend 100 active hours in voice with other members.",
            "xp": 750,
            "enabled": True,
            "repeatable": False,
            "condition": {"type": "metric_at_least", "metric": "voiceMinutes", "threshold": 6000},
        },
    ],
    "rewards": [],
    "leaderboard": {"enabled": False},
    "announcements": {
        "enabled": False,
        "channelId": None,
        "levelUp": True,
        "achievement": True,
        "reward": True,
        "template": "🏆 {member} unlocked **{achievement_name}**!\n{achievement_emoji} +{xp} XP · Level {level}",
    },
}


APPRECIATION_METRICS = ("thanksGiven", "thanksReceived", "thanksDistinctRecipients", "thanksDistinctGivers")


def _appreciation_achievement(ident, name, emoji, description, metric, threshold, kind="standard"):
    return {"id": ident, "name": name, "emoji": emoji, "description": description, "xp": 0,
            "enabled": True, "repeatable": False, "collectionKind": kind,
            "collectionCategory": "appreciation",
            "condition": {"type": "metric_at_least", "metric": metric, "threshold": threshold}}


# #511 R4 drafts: private zero-XP collection entries, no public announcement,
# no role or extra XP. Added to a guild only by the explicit setup contract.
APPRECIATION_ACHIEVEMENTS = (
    _appreciation_achievement("thank-you", "Thank You", "💌", "Receive your first thanks.", "thanksReceived", 1),
    _appreciation_achievement("much-appreciated", "Much Appreciated", "💖", "Receive 10 thanks.", "thanksReceived", 10),
    _appreciation_achievement("community-favorite", "Community Favorite", "🌟", "Receive 100 thanks.", "thanksReceived", 100),
    _appreciation_achievement("helping-hand", "Helping Hand", "🤲", "Be thanked by 5 different members.", "thanksDistinctGivers", 5),
    _appreciation_achievement("community-hero", "Community Hero", "🦸", "Be thanked by 25 different members.", "thanksDistinctGivers", 25),
    _appreciation_achievement("grateful-gamer", "Grateful Gamer", "🙏", "Say thanks 10 times.", "thanksGiven", 10),
    _appreciation_achievement("social-butterfly", "Social Butterfly", "🦋", "Thank 25 different members.", "thanksDistinctRecipients", 25),
    _appreciation_achievement("unsung-hero", "Unsung Hero", "🕯️", "Be thanked by 50 different members.", "thanksDistinctGivers", 50, kind="hidden"),
)


def _catalog_achievement(ident, name, emoji, description, xp, condition, *, kind="standard",
                         category="general", repeatable=False):
    return {"id": ident, "name": name, "emoji": emoji, "description": description, "xp": xp,
            "enabled": True, "repeatable": repeatable, "collectionKind": kind,
            "collectionCategory": category, "condition": condition}


def _metric(metric, threshold):
    return {"type": "metric_at_least", "metric": metric, "threshold": threshold}


def _signal(signal, threshold=1, provider="fun"):
    condition = {"type": "external_signal", "provider": provider, "signal": signal}
    if threshold > 1:
        condition["threshold"] = threshold
    return condition


HIDDEN_XP = 25
LEGEND_ID = "gamerhq-legend"

# Owner wish 2026-12-17: more standard goals, funny hidden achievements,
# yearly holidays and one GamerHQ Legend for the whole collection (hidden
# included). The Host observes times/voice and sends bounded, deduplicated
# signals; the Skill only counts and unlocks. Added once per guild by the
# trusted catalogue setup contract, never by default.
EXTENDED_ACHIEVEMENTS = (
    _catalog_achievement("party-starter", "Party Starter", "🎉", "Host your first completed event.", 50,
                         _metric("eventsHosted", 1), category="events"),
    _catalog_achievement("squad-goals", "Squad Goals", "🧑‍🤝‍🧑", "Take part in 25 completed events.", 200,
                         _metric("lfgParticipations", 25), category="events"),
    _catalog_achievement("event-legend", "Event Legend", "🗓️", "Take part in 50 completed events.", 400,
                         _metric("lfgParticipations", 50), category="events"),
    _catalog_achievement("host-legend", "Host Legend", "👑", "Host 50 completed events.", 750,
                         _metric("eventsHosted", 50), category="events"),
    _catalog_achievement("voice-legend", "Voice Legend", "🎧", "Spend 500 active hours in voice with other members.",
                         1500, _metric("voiceMinutes", 30000), category="voice"),
    _catalog_achievement("chatterbox", "Chatterbox", "💬", "Earn chat XP 1,000 times.", 150,
                         _metric("chatMessages", 1000), category="community"),
    _catalog_achievement("collector", "Collector", "🎮", "Add 10 games to your GamerHQ profile.", 50,
                         _signal("games_collected_10", provider="profile")),
    _catalog_achievement("night-owl", "Night Owl", "🦉", "Spend an hour in voice between 2 and 5 AM on 100 nights.",
                         HIDDEN_XP, _signal("night_owl", 100), kind="hidden", category="voice"),
    _catalog_achievement("early-bird", "Early Bird", "🐦", "Attend 100 events that start between 5 and 8 AM.",
                         HIDDEN_XP, _signal("early_bird", 100), kind="hidden", category="events"),
    _catalog_achievement("leet-timing", "Leet Timing", "🕐", "Send a message at 13:37 on 10 different days.",
                         HIDDEN_XP, _signal("leet_timing", 10), kind="hidden", category="community"),
    _catalog_achievement("blaze-it", "Blaze It", "🌿", "Send a message at 4:20 on 10 different days.",
                         HIDDEN_XP, _signal("blaze_it", 10), kind="hidden", category="community"),
    _catalog_achievement("marathon", "Marathon", "🏃", "Stay in voice for 24 hours straight.",
                         HIDDEN_XP, _signal("voice_marathon"), kind="hidden", category="voice"),
    _catalog_achievement("hello-anyone", "Hello? Anyone?", "📢", "Wait alone in voice for 24 hours in total.",
                         HIDDEN_XP, _signal("alone_voice_hour", 24), kind="hidden", category="voice"),
    _catalog_achievement("happy-new-year", "Happy New Year", "🎆", "Be in voice when the new year starts.",
                         HIDDEN_XP, _signal("new_year"), kind="hidden", category="community", repeatable=True),
    _catalog_achievement("merry-christmas", "Merry Christmas", "🎄", "Hang out on the server at Christmas.",
                         HIDDEN_XP, _signal("christmas"), kind="hidden", category="community", repeatable=True),
    _catalog_achievement("spooky-season", "Spooky Season", "🎃", "Hang out on the server on Halloween.",
                         HIDDEN_XP, _signal("halloween"), kind="hidden", category="community", repeatable=True),
    _catalog_achievement("easter-egg", "Easter Egg", "🐣", "Hang out on the server at Easter.",
                         HIDDEN_XP, _signal("easter"), kind="hidden", category="community", repeatable=True),
    # Owner 2026-12-17: Server Booster counts too (one boost is enough).
    _catalog_achievement(LEGEND_ID, "GamerHQ Legend", "🏅", "Unlock every other achievement, hidden ones included.",
                         1000, {"type": "collection_complete", "exclude": []}, kind="special"),
)


def xp_to_next(level: int, curve: Mapping[str, Any] | None = None) -> int:
    curve = curve or DEFAULT_CONFIG["levelCurve"]
    if level < 1:
        raise ValueError("level must be at least 1")
    base = int(curve["base"])
    linear = int(curve["linear"])
    quadratic = int(curve["quadratic"])
    value = base + linear * level + quadratic * level * level
    return max(1, value)


def cumulative_xp_for_level(level: int, curve: Mapping[str, Any] | None = None) -> int:
    if level < 1:
        raise ValueError("level must be at least 1")
    return sum(xp_to_next(current, curve) for current in range(1, level))


def _unlimited_level(total_xp: int, curve: Mapping[str, Any]) -> tuple[int, int]:
    """(level, XP into that level) without a cap, by exact integer bisection.

    A flat curve can reach very high levels, so this must not walk every level.
    """
    base, linear, quadratic = (int(curve[key]) for key in ("base", "linear", "quadratic"))

    def cumulative(level: int) -> int:
        n = level - 1
        return base * n + linear * n * level // 2 + quadratic * n * level * (2 * n + 1) // 6

    low, high = 1, 2
    while cumulative(high) <= total_xp:
        low, high = high, high * 2
    while high - low > 1:
        middle = (low + high) // 2
        if cumulative(middle) <= total_xp:
            low = middle
        else:
            high = middle
    return low, total_xp - cumulative(low)


def level_for_xp(total_xp: int, curve: Mapping[str, Any] | None = None) -> tuple[int, int, int]:
    if total_xp < 0:
        raise ValueError("total_xp must be non-negative")
    curve = curve or DEFAULT_CONFIG["levelCurve"]
    if curve.get("unlimited") is True:
        level, remaining = _unlimited_level(int(total_xp), curve)
        return level, remaining, xp_to_next(level, curve)
    max_level = int(curve.get("maxLevel", 100))
    level = 1
    remaining = int(total_xp)
    while level < max_level:
        needed = xp_to_next(level, curve)
        if remaining < needed:
            return level, remaining, needed
        remaining -= needed
        level += 1
    return max_level, remaining, 0


def _positive_int(value: Any, name: str, *, minimum: int = 1, maximum: int = 1_000_000) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} is outside the supported range")
    return value


def _discord_id(value: Any, name: str) -> int:
    """A portable unsigned 64-bit resource identity, never an XP quantity."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError(f"{name} must be a positive resource ID")
    if isinstance(value, str) and (not value.isascii() or not value.isdecimal() or len(value) > 20):
        raise ValueError(f"{name} must be a positive resource ID")
    return _positive_int(value, name, maximum=(1 << 64) - 1)


def _bounded_identifier(value: Any, name: str, *, maximum: int = 80) -> str:
    value = str(value or "").strip().lower()
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789._-")
    if not value or len(value) > maximum or any(char not in allowed for char in value):
        raise ValueError(f"{name} must use 1-{maximum} lowercase identifier characters")
    return value


def validate_config(value: Mapping[str, Any]) -> dict[str, Any]:
    config = deepcopy(dict(value))
    config["revision"] = _positive_int(config.get("revision", 1), "revision")
    curve = dict(config.get("levelCurve") or {})
    curve["base"] = _positive_int(curve.get("base", 100), "levelCurve.base")
    curve["linear"] = _positive_int(curve.get("linear", 20), "levelCurve.linear", minimum=0)
    curve["quadratic"] = _positive_int(curve.get("quadratic", 2), "levelCurve.quadratic", minimum=0)
    curve["maxLevel"] = _positive_int(curve.get("maxLevel", 100), "levelCurve.maxLevel", maximum=1000)
    # Optional since 0.8.0. Absent means "capped at maxLevel", as before. maxLevel
    # stays stored next to it, so an older version still reads this configuration.
    if type(curve.get("unlimited", False)) is not bool:
        raise ValueError("levelCurve.unlimited must be a boolean")
    config["levelCurve"] = curve

    sources = dict(config.get("xpSources") or {})
    for key, source in sources.items():
        if not isinstance(source, Mapping):
            raise ValueError(f"xpSources.{key} must be an object")
        item = dict(source)
        item["enabled"] = bool(item.get("enabled", True))
        item["xp"] = _positive_int(item.get("xp", 1), f"xpSources.{key}.xp")
        if "dailyCap" in item:
            item["dailyCap"] = _positive_int(item["dailyCap"], f"xpSources.{key}.dailyCap")
        elif key in {"lfgParticipation", "eventHost", "communityEvent", "tournamentParticipation", "tournamentWin"}:
            # Existing saved sources retain their previous effective single-unit cap.
            item["dailyCap"] = item["xp"]
        if key == "chat" and "cooldownMinutes" in item:
            item["cooldownMinutes"] = _positive_int(
                item["cooldownMinutes"],
                "xpSources.chat.cooldownMinutes",
            )
        if key == "voice":
            if "windowMinutes" in item:
                item["windowMinutes"] = _positive_int(
                    item["windowMinutes"],
                    "xpSources.voice.windowMinutes",
                )
            if "requiresOtherHuman" in item:
                item["requiresOtherHuman"] = bool(item["requiresOtherHuman"])
            if "excludeAfk" in item:
                item["excludeAfk"] = bool(item["excludeAfk"])
            if type(item.get("excludeDeafened", False)) is not bool:
                raise ValueError("Voice excludeDeafened must be a boolean")
            item["excludeDeafened"] = item.get("excludeDeafened", False)
        sources[key] = item
    config["xpSources"] = sources

    # Separate internal policy, intentionally absent on old/default guilds.
    # No generic activity-source registration or UI activation in this slice.
    if "appreciationXp" in config:
        raw = config["appreciationXp"]
        if not isinstance(raw, Mapping) or set(raw) - {"enabled", "epoch", "xp", "dailyCap"}:
            raise ValueError("Invalid appreciation XP policy.")
        enabled = raw.get("enabled", False)
        epoch = raw.get("epoch")
        xp, cap = raw.get("xp", 5), raw.get("dailyCap", 100)
        if (type(enabled) is not bool
                or (epoch is not None and (type(epoch) is not int or not 0 < epoch <= 4_102_444_800))
                or (enabled and epoch is None)
                or type(xp) is not int or not 0 <= xp <= 1_000_000
                or type(cap) is not int or not 1 <= cap <= 1_000_000):
            raise ValueError("Invalid appreciation XP policy.")
        config["appreciationXp"] = {"enabled": enabled, "epoch": epoch, "xp": xp, "dailyCap": cap}


    achievements = []
    seen = set()
    for raw in config.get("achievements", ()):
        if not isinstance(raw, Mapping):
            raise ValueError("achievement must be an object")
        item = dict(raw)
        achievement_id = str(item.get("id", "")).strip().lower()
        if not achievement_id or achievement_id in seen:
            raise ValueError("achievement IDs must be unique and non-empty")
        seen.add(achievement_id)
        item["id"] = achievement_id
        item["name"] = str(item.get("name", "")).strip()[:80]
        if not item["name"]:
            raise ValueError("achievement name is required")
        item["emoji"] = str(item.get("emoji", ""))[:16]
        item["description"] = str(item.get("description", "")).strip()[:300]
        if "collectionKind" in item and item["collectionKind"] not in ("standard", "hidden", "special"):
            raise ValueError("Achievement collectionKind must be standard, hidden or special.")
        if "collectionCategory" in item and item["collectionCategory"] not in COLLECTION_CATEGORIES:
            raise ValueError("Unknown achievement collection category.")
        raw_xp = item.get("xp", 1)
        item["xp"] = _positive_int(raw_xp, f"achievement {achievement_id} xp", minimum=0)
        if item["xp"] == 0 and type(raw_xp) is not int:
            raise ValueError("A zero-XP achievement requires explicit integer 0.")
        item["enabled"] = bool(item.get("enabled", True))
        item["repeatable"] = bool(item.get("repeatable", False))
        condition = item.get("condition")
        if condition is None:
            item["condition"] = None
        else:
            if not isinstance(condition, Mapping):
                raise ValueError(f"achievement {achievement_id} condition must be an object")
            condition = dict(condition)
            condition_type = str(condition.get("type", "")).strip()
            if condition_type == "metric_at_least":
                metric = str(condition.get("metric", "")).strip()
                allowed_metrics = {"voiceMinutes", "lfgParticipations", "eventsHosted", "chatMessages", *APPRECIATION_METRICS}
                if metric not in allowed_metrics:
                    raise ValueError(f"achievement {achievement_id} references an unsupported metric")
                condition["type"] = condition_type
                condition["metric"] = metric
                condition["threshold"] = _positive_int(
                    condition.get("threshold"),
                    f"achievement {achievement_id} threshold",
                )
            elif condition_type == "external_signal":
                condition["type"] = condition_type
                condition["provider"] = _bounded_identifier(
                    condition.get("provider"),
                    f"achievement {achievement_id} provider",
                )
                condition["signal"] = _bounded_identifier(
                    condition.get("signal"),
                    f"achievement {achievement_id} signal",
                )
                if "threshold" in condition:
                    condition["threshold"] = _positive_int(
                        condition.get("threshold"), f"achievement {achievement_id} threshold", maximum=100_000)
                    if item["repeatable"] and condition["threshold"] != 1:
                        raise ValueError(f"achievement {achievement_id} repeatable signals cannot use a threshold")
            elif condition_type == "collection_complete":
                if item["repeatable"]:
                    raise ValueError(f"achievement {achievement_id} collection achievements cannot repeat")
                exclude = condition.get("exclude", [])
                if not isinstance(exclude, (list, tuple)) or len(exclude) > 50:
                    raise ValueError(f"achievement {achievement_id} exclude must be a short list")
                condition = {"type": condition_type,
                             "exclude": sorted({_bounded_identifier(str(x).strip().lower(), "exclude") for x in exclude})}
            else:
                raise ValueError(f"achievement {achievement_id} has an unsupported condition")
            if item["repeatable"]:
                if condition_type == "metric_at_least":
                    condition["repeatEvery"] = _positive_int(
                        condition.get("repeatEvery"),
                        f"achievement {achievement_id} repeatEvery",
                    )
            elif "repeatEvery" in condition:
                raise ValueError(
                    f"achievement {achievement_id} repeatEvery requires repeatable=true"
                )
            item["condition"] = condition
        if item["repeatable"] and not item.get("condition"):
            raise ValueError(
                f"achievement {achievement_id} repeatable achievements need a condition"
            )
        achievements.append(item)
    config["achievements"] = achievements
    zero_xp_ids = {item["id"] for item in achievements if item["xp"] == 0}

    rewards = []
    reward_ids = set()
    allowed_types = {"role", "badge", "title", "channel_access", "announcement", "xp_bonus"}
    for raw in config.get("rewards", ()):
        if not isinstance(raw, Mapping):
            raise ValueError("reward must be an object")
        item = dict(raw)
        reward_id = str(item.get("id", "")).strip().lower()
        if not reward_id or reward_id in reward_ids:
            raise ValueError("reward IDs must be unique and non-empty")
        reward_ids.add(reward_id)
        trigger = dict(item.get("trigger") or {})
        trigger_type = str(trigger.get("type", ""))
        if trigger_type not in {"level", "achievement", "xp"}:
            raise ValueError(f"reward {reward_id} has an unsupported trigger")
        if trigger_type == "level":
            trigger["level"] = _positive_int(trigger.get("level"), f"reward {reward_id} level",
                                             maximum=1_000_000 if curve.get("unlimited") else curve["maxLevel"])
        elif trigger_type == "xp":
            trigger["xp"] = _positive_int(trigger.get("xp"), f"reward {reward_id} xp")
        else:
            achievement_id = str(trigger.get("achievementId", "")).strip().lower()
            if achievement_id not in seen:
                raise ValueError(f"reward {reward_id} references an unknown achievement")
            if achievement_id in zero_xp_ids:
                raise ValueError("Zero-XP collection achievements cannot trigger additional rewards.")
            trigger["achievementId"] = achievement_id
        item["trigger"] = trigger

        grants = []
        for grant in item.get("grants", ()):
            if not isinstance(grant, Mapping):
                raise ValueError(f"reward {reward_id} grant must be an object")
            grant = dict(grant)
            kind = str(grant.get("type", ""))
            if kind not in allowed_types:
                raise ValueError(f"reward {reward_id} has unsupported grant type")
            grant["type"] = kind
            if kind == "badge":
                badge_id = str(grant.get("badgeId", "")).strip()
                if not badge_id or len(badge_id) > 80:
                    raise ValueError(f"reward {reward_id} badgeId must be 1-80 characters")
                grant["badgeId"] = badge_id
            elif kind == "title":
                title = str(grant.get("title", "")).strip()
                if not title or len(title) > 80:
                    raise ValueError(f"reward {reward_id} title must be 1-80 characters")
                grant["title"] = title
            elif kind == "xp_bonus":
                grant["xp"] = _positive_int(
                    grant.get("xp"),
                    f"reward {reward_id} xp bonus",
                )
            elif kind in {"role", "channel_access"}:
                grant["roleId"] = _discord_id(
                    grant.get("roleId"), f"reward {reward_id} roleId",
                )
            grants.append(grant)
        if not grants:
            raise ValueError(f"reward {reward_id} needs at least one grant")
        item["grants"] = grants
        item["enabled"] = bool(item.get("enabled", True))
        item["name"] = str(item.get("name", reward_id)).strip()[:80]
        rewards.append(item)
    config["rewards"] = rewards

    leaderboard = config.get("leaderboard", {})
    if not isinstance(leaderboard, Mapping) or type(leaderboard.get("enabled", False)) is not bool:
        raise ValueError("Leaderboard enabled must be a boolean")
    config["leaderboard"] = {"enabled": leaderboard.get("enabled", False)}

    announcements = dict(config.get("announcements") or {})
    announcements["enabled"] = bool(announcements.get("enabled", False))
    channel_id = announcements.get("channelId")
    if channel_id in (None, "", 0):
        announcements["channelId"] = None
    else:
        announcements["channelId"] = _discord_id(channel_id, "announcements.channelId")
    for key in ("levelUp", "achievement", "reward"):
        announcements[key] = bool(announcements.get(key, True))
    template = str(announcements.get("template", "")).strip()
    if len(template) > 1800:
        raise ValueError("announcement template is too long")
    announcements["template"] = template
    config["announcements"] = announcements
    return config


@dataclass(slots=True)
class ProgressionSkill:
    manifest = SkillManifest(
        id=SKILL_ID,
        name="Progression & Achievements",
        version=SKILL_VERSION,
        runtime_api_version=RUNTIME_API_VERSION,
        description="Configurable XP, levels, achievements and rewards for GamerHQ communities.",
        author="GamerHQ",
        permissions=PROGRESSION_CAPABILITIES,
        management_apis=SkillManagementApis(
            exposes=tuple(
                ManagementApiContract(contract_id)
                for contract_id in PROGRESSION_MANAGEMENT_APIS
            )
        ),
        management_ui=PROGRESSION_MANAGEMENT_UI,
    )

    async def register(self, ctx) -> None:
        ctx.management.expose(STATUS_API, self.status)
        ctx.management.expose(GET_CONFIG_API, self.get_config)
        ctx.management.expose(UPDATE_CONFIG_API, self.update_config)
        ctx.management.expose(VALIDATE_CONFIG_API, self.preview_config)
        ctx.management.expose(PREVIEW_LEVEL_API, self.preview_level)
        ctx.management.expose(RECORD_ACTIVITY_API, self.record_activity)
        ctx.management.expose(RECORD_SIGNAL_API, self.record_signal)
        ctx.management.expose(MEMBER_STATUS_API, self.member_status)
        ctx.management.expose(ACHIEVEMENT_COLLECTION_API, self.achievement_collection)
        ctx.management.expose(APPRECIATION_AWARD_API, self.record_appreciation_receipt)
        ctx.management.expose(APPRECIATION_SETUP_API, self.appreciation_setup)
        ctx.management.expose(CATALOG_SETUP_API, self.catalog_setup)
        ctx.management.expose(LEADERBOARD_API, self.leaderboard)
        ctx.management.expose(LEADERBOARD_VISIBILITY_API, self.leaderboard_visibility)
        ctx.management.expose(XP_HISTORY_API, self.xp_history)

    async def enable(self, ctx) -> None:
        if await ctx.storage.get(CONFIG_KEY) is None:
            await ctx.storage.compare_and_set(CONFIG_KEY, None, deepcopy(DEFAULT_CONFIG))

    async def disable(self, ctx) -> None:
        return None

    async def start(self, ctx) -> None:
        return None

    async def stop(self, ctx) -> None:
        return None

    async def health_check(self, ctx) -> SkillHealth:
        try:
            config = await self._config(ctx)
            validate_config(config)
        except Exception:
            return SkillHealth("FAIL", "Progression configuration is invalid.")
        return SkillHealth("PASS", "Progression configuration is valid.")

    async def _config(self, ctx) -> dict[str, Any]:
        stored = await ctx.storage.get(CONFIG_KEY)
        return validate_config(stored if stored is not None else DEFAULT_CONFIG)

    async def status(self, ctx, payload) -> Mapping[str, Any]:
        config = await self._config(ctx)
        return {
            "version": self.manifest.version,
            "maxLevel": config["levelCurve"]["maxLevel"],
            "unlimitedLevels": config["levelCurve"].get("unlimited", False),
            "xpSourceCount": sum(1 for source in config["xpSources"].values() if source.get("enabled")),
            "achievementCount": sum(1 for achievement in config["achievements"] if achievement.get("enabled")),
            "rewardCount": sum(1 for reward in config["rewards"] if reward.get("enabled")),
        }

    async def get_config(self, ctx, payload) -> Mapping[str, Any]:
        return {"config": await self._config(ctx)}

    @staticmethod
    def _review_config(raw_config, payload):
        if "config" not in payload or not isinstance(payload["config"], Mapping):
            raise ValueError("config is required")
        current = validate_config(raw_config if raw_config is not None else DEFAULT_CONFIG)
        expected = payload.get("expectedRevision")
        if expected is not None and int(expected) != int(current["revision"]):
            raise ManagementConflictError(
                "Progression configuration changed. Reopen configuration and review again."
            )
        config = validate_config(payload["config"])
        return current, config

    async def preview_config(self, ctx, payload) -> Mapping[str, Any]:
        if "expectedRevision" not in payload:
            raise ValueError("expectedRevision is required for review")
        current, config = self._review_config(await ctx.storage.get(CONFIG_KEY), payload)
        config["revision"] = current["revision"]
        return {"config": config, "revision": current["revision"], "valid": True}

    async def update_config(self, ctx, payload) -> Mapping[str, Any]:
        raw_config = await ctx.storage.get(CONFIG_KEY)
        current, config = self._review_config(raw_config, payload)
        config["revision"] = int(current["revision"]) + 1
        if not await ctx.storage.compare_and_set(CONFIG_KEY, raw_config, config):
            raise ManagementConflictError("Progression configuration changed. Reopen configuration and review again.")
        await ctx.audit.write(action="progression.config.updated", target="progression")
        return {"config": config}

    async def _member_state(self, ctx, member_id: int) -> dict[str, Any]:
        return self._normalize_member_state(await ctx.storage.get(MEMBER_KEY_PREFIX + str(member_id)))

    @staticmethod
    def _normalize_member_state(state) -> dict[str, Any]:
        if not isinstance(state, Mapping):
            state = {}
        return {
            "totalXp": int(state.get("totalXp", 0)),
            "sourceXp": dict(state.get("sourceXp") or {}),
            "dailyXp": dict(state.get("dailyXp") or {}),
            "metrics": dict(state.get("metrics") or {}),
            "rewardMetrics": dict(state.get("rewardMetrics", state.get("metrics") or {})),
            "pendingRewards": deepcopy(state.get("pendingRewards") or {}),
            "leaderboardVisible": state.get("leaderboardVisible") is True,
            "voiceWindowEnd": int(state.get("voiceWindowEnd", 0)),
            "lastActivity": dict(state.get("lastActivity") or {}),
            "achievements": list(state.get("achievements") or []),
            "achievementCounts": dict(state.get("achievementCounts") or {}),
            "seenActivity": list(state.get("seenActivity") or []),
            "seenSignals": list(state.get("seenSignals") or []),
            "signalCounts": dict(state.get("signalCounts") or {}),
            "badges": list(state.get("badges") or []),
            "titles": list(state.get("titles") or []),
            "claimedRewards": list(state.get("claimedRewards") or []),
            "ownedRoleGrants": list(state.get("ownedRoleGrants") or []),
        }

    @staticmethod
    async def _current_actor(ctx):
        actor = getattr(ctx, "actor_id", None)
        if actor is None:
            raise PermissionError("Use progression as a current server member.")
        actor = _discord_id(actor, "actorId")
        member = await ctx.discord.get_member(member_id=actor)
        if member.id != actor or member.is_bot is not False:
            raise PermissionError("Use progression as a current server member.")
        return actor

    async def member_status(self, ctx, payload) -> Mapping[str, Any]:
        actor = getattr(ctx, "actor_id", None)
        member_id = _discord_id(payload.get("memberId", actor), "memberId")
        if actor is not None and member_id != await self._current_actor(ctx):
            raise PermissionError("Only your own progression status is available.")
        state = await self._member_state(ctx, member_id)
        config = await self._config(ctx)
        level, current, needed = level_for_xp(state["totalXp"], config["levelCurve"])
        return {
            "memberId": member_id,
            "totalXp": state["totalXp"],
            "level": level,
            "currentLevelXp": current,
            "xpToNextLevel": needed,
            "sourceXp": state["sourceXp"],
            "metrics": state["metrics"],
            "achievements": tuple(state["achievements"]),
            "achievementCounts": dict(state["achievementCounts"]),
            "achievementDetails": tuple({"id": item["id"], "name": item["name"],
                "emoji": item.get("emoji", ""), "occurrences": max(1, int(state["achievementCounts"].get(item["id"], 0)))}
                for item in config["achievements"] if item["id"] in state["achievements"]),
            "badges": tuple(state["badges"]),
            "titles": tuple(state["titles"]),
            "claimedRewards": tuple(state["claimedRewards"]),
            "ownedRoleGrants": tuple(state["ownedRoleGrants"]),
            "pendingRewardIds": tuple(sorted(state["pendingRewards"])),
            "leaderboardEnabled": config["leaderboard"]["enabled"],
            "leaderboardVisible": state["leaderboardVisible"],
        }

    @staticmethod
    def _history_entries(raw, limit=XP_HISTORY_LIMIT):
        """Project only the bounded, privacy-safe journal fields."""
        if not isinstance(raw, list):
            return []
        return [
            {"source": row["source"], "xp": row["xp"], "awardedAt": row["awardedAt"]}
            for row in raw[:limit]
            if isinstance(row, Mapping)
            and row.get("source") in XP_HISTORY_SOURCES
            and type(row.get("xp")) is int and row["xp"] > 0
            and type(row.get("awardedAt")) is int and row["awardedAt"] > 0
        ]

    @staticmethod
    def _journal_day(awarded_at):
        return time.strftime("%Y%m%d", time.gmtime(awarded_at))

    async def _journal_keys(self, ctx, actor):
        """All day keys of one member, newest first (bounded pages of 1000)."""
        prefix = f"{XP_JOURNAL_KEY_PREFIX}{actor}:"
        keys, cursor = [], ""
        while True:
            page = await ctx.storage.list_keys(prefix=prefix, after=cursor, limit=1000)
            keys.extend(key for key in page if key.startswith(prefix) and len(key) == len(prefix) + 8)
            if len(page) < 1000:
                break
            cursor = page[-1]
        return sorted(keys, reverse=True)

    async def _full_history_page(self, ctx, actor, page):
        """Every recorded award, newest first; page 0 is the newest page."""
        start = page * XP_HISTORY_PAGE_SIZE
        wanted = start + XP_HISTORY_PAGE_SIZE + 1
        entries = []
        oldest = None
        for key in await self._journal_keys(ctx, actor):
            day = self._history_entries(await ctx.storage.get(key), XP_JOURNAL_DAY_LIMIT)
            if day:
                oldest = day[-1]["awardedAt"]
            entries.extend(day)
            if len(entries) >= wanted:
                break
        else:
            # Awards from before 0.7.0 exist only in the latest-10 list. Entries
            # journaled since then are skipped by time, so nothing is doubled.
            legacy = self._history_entries(await ctx.storage.get(XP_HISTORY_KEY_PREFIX + str(actor)))
            entries.extend(row for row in legacy if oldest is None or row["awardedAt"] < oldest)
        return {
            "entries": entries[start:start + XP_HISTORY_PAGE_SIZE],
            "page": page,
            "hasMore": len(entries) > start + XP_HISTORY_PAGE_SIZE,
        }

    async def xp_history(self, ctx, payload) -> Mapping[str, Any]:
        """Self-only, guild-scoped read; no member selector or public metadata.

        ``{}`` returns the latest ten awards (0.5.0 behaviour). ``{"page": n}``
        (0.7.0+) pages through every recorded award, ten per page.
        """
        actor = await self._current_actor(ctx)
        if not isinstance(payload, Mapping) or (payload and set(payload) != {"page"}):
            raise ValueError("XP history accepts only an optional page number.")
        if payload:
            page = payload["page"]
            if type(page) is not int or not 0 <= page <= 100000:
                raise ValueError("XP history page must be a non-negative whole number.")
            return await self._full_history_page(ctx, actor, page)
        stored = await ctx.storage.get(XP_HISTORY_KEY_PREFIX + str(actor))
        return {"entries": self._history_entries(stored)}

    async def achievement_collection(self, ctx, payload) -> Mapping[str, Any]:
        """Private, read-only projection of authoritative achievement definitions and progress."""
        actor = await self._current_actor(ctx)
        if not isinstance(payload, Mapping) or set(payload) - {"page", "pageSize", "filter", "category"}:
            raise ValueError("Only page, pageSize, filter and category may be selected.")
        selected_filter = payload.get("filter", "all")
        category = payload.get("category", "all")
        if selected_filter not in COLLECTION_FILTERS or category not in ("all", *COLLECTION_CATEGORIES):
            raise ValueError("Invalid achievement collection filter.")
        page, page_size = payload.get("page", 0), payload.get("pageSize", 6)
        if type(page) is not int or page < 0 or type(page_size) is not int or not 1 <= page_size <= 25:
            raise ValueError("Invalid achievement collection page.")

        config = await self._config(ctx)
        state = await self._member_state(ctx, actor)
        dates = await ctx.storage.get(ACHIEVEMENT_UNLOCK_KEY_PREFIX + str(actor))
        dates = dates if isinstance(dates, Mapping) else {}
        owned = set(state["achievements"])
        defined = set()
        rows = []
        hidden_locked = 0
        for item in config["achievements"]:
            ident = item["id"]
            defined.add(ident)
            unlocked = ident in owned
            if not unlocked and not item["enabled"]:
                continue
            kind = item.get("collectionKind", "standard")
            # Locked hidden rows are counted only; no row, order, filters or raw identifiers.
            if not unlocked and kind == "hidden":
                hidden_locked += 1
                continue
            occurrences = int(state["achievementCounts"].get(ident, 0))
            progress = None
            condition = item.get("condition")
            if condition and condition["type"] == "metric_at_least" and (item["repeatable"] or not unlocked):
                repeatable = item["repeatable"]
                totals = state["rewardMetrics"] if repeatable else state["metrics"]
                target = int(condition["threshold"])
                if repeatable:
                    target += max(0, occurrences) * int(condition["repeatEvery"])
                progress = {"current": max(0, min(target, int(totals.get(condition["metric"], 0)))),
                            "target": target}
            elif condition and not unlocked and condition["type"] == "external_signal" \
                    and int(condition.get("threshold", 1)) > 1:
                target = int(condition["threshold"])
                current = int(state["signalCounts"].get(f"{condition['provider']}:{condition['signal']}", 0))
                progress = {"current": max(0, min(target, current)), "target": target}
            elif condition and not unlocked and condition["type"] == "collection_complete":
                required = self._collection_requirements(config, item)
                progress = {"current": len(required & owned), "target": len(required)}
            date = dates.get(ident) if unlocked else None
            if type(date) is not int or not 0 < date <= 4_102_444_800:
                date = None
            rows.append({"name": item["name"], "emoji": item.get("emoji", ""),
                         "description": item.get("description", ""), "kind": kind,
                         "category": item.get("collectionCategory", "general"),
                         "unlocked": unlocked, "occurrences": max(1, occurrences) if unlocked else 0,
                         "progress": progress, "firstUnlockedAt": date})
        if await self._config(ctx) != config:
            raise ManagementConflictError("Achievement collection changed. Refresh it.")
        # Always redact before filtering. Global counts never depend on a
        # requested category/kind; matchingCount covers only visible rows.
        matching = [row for row in rows
                    if (category == "all" or row["category"] == category)
                    and (selected_filter == "all"
                         or (selected_filter == "unlocked" and row["unlocked"])
                         or (selected_filter == "locked" and not row["unlocked"])
                         or selected_filter == row["kind"])]
        pages = max(1, (len(matching) + page_size - 1) // page_size)
        page = min(page, pages - 1)
        return {"entries": tuple(matching[page * page_size:(page + 1) * page_size]),
                "page": page, "pageSize": page_size, "pageCount": pages,
                "visibleCount": len(rows), "catalogCount": len(rows) + hidden_locked,
                "hiddenLockedCount": hidden_locked, "earnedCount": len(owned),
                "unavailableCount": len(owned - defined),
                "filtersSupported": True, "filter": selected_filter, "category": category,
                "matchingCount": len(matching)}

    async def leaderboard_visibility(self, ctx, payload):
        actor = await self._current_actor(ctx)
        if "memberId" in payload and _discord_id(payload["memberId"], "memberId") != actor:
            raise PermissionError("Only your own leaderboard visibility can be changed.")
        visible = payload.get("visible")
        if type(visible) is not bool:
            raise ValueError("Choose whether to appear on the leaderboard.")
        raw_config = await ctx.storage.get(CONFIG_KEY)
        config = validate_config(raw_config if raw_config is not None else DEFAULT_CONFIG)
        if visible and not config["leaderboard"]["enabled"]:
            raise ValueError("The server leaderboard is disabled.")
        key = MEMBER_KEY_PREFIX + str(actor)
        raw = await ctx.storage.get(key)
        state = self._normalize_member_state(raw)
        if state["leaderboardVisible"] == visible:
            return {"visible": visible, "enabled": config["leaderboard"]["enabled"]}
        state["leaderboardVisible"] = visible
        if not await ctx.storage.transact(checks={key: raw, CONFIG_KEY: raw_config}, writes={key: state}):
            raise ManagementConflictError("Progression changed. Reopen your profile and try again.")
        return {"visible": visible, "enabled": config["leaderboard"]["enabled"]}

    async def leaderboard(self, ctx, payload):
        await self._current_actor(ctx)
        config = await self._config(ctx)
        if not config["leaderboard"]["enabled"]:
            return {"enabled": False, "entries": ()}
        limit = payload.get("limit", 10)
        if type(limit) is not int or not 1 <= limit <= 25:
            raise ValueError("Leaderboard size must be 1-25.")
        candidates = []
        cursor = ""
        scanned = 0
        while True:
            keys = await ctx.storage.list_keys(prefix=MEMBER_KEY_PREFIX, after=cursor, limit=100)
            if not keys:
                break
            scanned += len(keys)
            if scanned > MAX_LEADERBOARD_SCAN:
                raise ValueError("Leaderboard is too large for the current read-only projection.")
            for key in keys:
                try:
                    member_id = _discord_id(key.removeprefix(MEMBER_KEY_PREFIX), "memberId")
                except ValueError:
                    continue
                raw = await ctx.storage.get(key)
                if isinstance(raw, Mapping) and raw.get("leaderboardVisible") is True:
                    xp = int(raw.get("totalXp", 0))
                    if xp > 0:
                        candidates.append((xp, member_id))
            cursor = keys[-1]
        candidates.sort(key=lambda item: (-item[0], item[1]))
        entries = []
        previous_xp, rank = None, 0
        for position, (xp, member_id) in enumerate(candidates):
            if position >= MAX_LEADERBOARD_MEMBER_LOOKUPS:
                raise ValueError("Leaderboard member verification is incomplete. Try again later.")
            try:
                member = await ctx.discord.get_member(member_id=member_id)
            except ResourceNotFoundError:
                continue
            if member.id != member_id or member.is_bot is not False:
                continue
            # Recheck privacy and XP before publishing a candidate. Never
            # publish a stale opt-in or silently return an inconsistent rank.
            current = await self._member_state(ctx, member_id)
            if not current["leaderboardVisible"]:
                continue
            if current["totalXp"] != xp:
                raise ManagementConflictError("Leaderboard changed. Refresh it.")
            if xp != previous_xp:
                rank = len(entries) + 1
                previous_xp = xp
            entries.append({"rank": rank, "memberId": str(member_id),
                "displayName": str(member.display_name)[:100], "totalXp": xp,
                "level": level_for_xp(xp, config["levelCurve"])[0]})
            if len(entries) >= limit:
                break
        current = await self._config(ctx)
        if current["revision"] != config["revision"] or not current["leaderboard"]["enabled"]:
            raise ManagementConflictError("Leaderboard settings changed. Refresh it.")
        return {"enabled": True, "entries": tuple(entries)}

    @staticmethod
    def _trusted_observation(ctx):
        if getattr(ctx, "actor_id", None) is not None:
            raise PermissionError("Only a trusted Host observation can record progression activity.")

    @staticmethod
    def _receipt_key(member_id, category, dedupe_key):
        if not dedupe_key:
            return None
        return f"receipt.v1:{member_id}:{category}:{sha256(dedupe_key.encode()).hexdigest()}"

    async def _commit(self, ctx, member_id, raw_member, raw_config, state, *, receipt=None, daily=None,
                      unlocked_at=None, extra=None):
        key = MEMBER_KEY_PREFIX + str(member_id)
        checks = {key: raw_member, CONFIG_KEY: raw_config}
        writes = {key: state}
        for extra_key, (before, after) in (extra or {}).items():
            checks[extra_key] = before
            writes[extra_key] = after
        if receipt is not None:
            receipt_key, value = receipt
            checks[receipt_key] = None
            writes[receipt_key] = value
        if daily is not None:
            day_key, before, after = daily
            checks[day_key] = before
            writes[day_key] = after
        if unlocked_at is not None:
            old_owned = set(self._normalize_member_state(raw_member)["achievements"])
            new_owned = set(state["achievements"]) - old_owned
            if new_owned:
                metadata_key = ACHIEVEMENT_UNLOCK_KEY_PREFIX + str(member_id)
                raw_metadata = await ctx.storage.get(metadata_key)
                if raw_metadata is not None and not isinstance(raw_metadata, Mapping):
                    raise ValueError("Achievement unlock metadata is invalid.")
                metadata = dict(raw_metadata or {})
                for ident in sorted(new_owned):
                    metadata.setdefault(ident, unlocked_at)
                checks[metadata_key] = raw_metadata
                writes[metadata_key] = metadata
        # Journal actual positive source deltas, not configured rates or receipt
        # requests. One entry per credited category in this atomic transaction.
        # The separate key preserves the member.v1 schema for existing readers.
        previous_sources = self._normalize_member_state(raw_member)["sourceXp"]
        deltas = {}
        for source, total in state["sourceXp"].items():
            delta = int(total) - int(previous_sources.get(source, 0))
            if delta > 0:
                category = source if source in XP_HISTORY_SOURCES else "other"
                deltas[category] = deltas.get(category, 0) + delta
        if deltas:
            history_key = XP_HISTORY_KEY_PREFIX + str(member_id)
            raw_history = await ctx.storage.get(history_key)
            awarded_at = int(time.time())
            newest = [
                {"source": category, "xp": deltas[category], "awardedAt": awarded_at}
                for category in reversed(XP_HISTORY_SOURCES) if category in deltas
            ]
            checks[history_key] = raw_history
            writes[history_key] = (newest + self._history_entries(raw_history))[:XP_HISTORY_LIMIT]
            journal_key = f"{XP_JOURNAL_KEY_PREFIX}{member_id}:{self._journal_day(awarded_at)}"
            raw_journal = await ctx.storage.get(journal_key)
            checks[journal_key] = raw_journal
            writes[journal_key] = (newest + self._history_entries(raw_journal, XP_JOURNAL_DAY_LIMIT))[:XP_JOURNAL_DAY_LIMIT]
        if not await ctx.storage.transact(checks=checks, writes=writes):
            raise ManagementConflictError("Progression state changed. Retry the same observation.")

    @staticmethod
    def _reward_fingerprint(reward):
        return sha256(json.dumps(reward, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()

    def _prepare_rewards(self, config, state):
        """Apply local grants once and persist role intent before external effects."""
        level = level_for_xp(state["totalXp"], config["levelCurve"])[0]
        events = []
        claimed = set(state["claimedRewards"])
        for reward in config["rewards"]:
            ident = reward["id"]
            if not reward.get("enabled") or ident in claimed or ident in state["pendingRewards"]:
                continue
            trigger = reward["trigger"]
            matched = (
                (trigger["type"] == "level" and level >= int(trigger["level"]))
                or (trigger["type"] == "xp" and state["totalXp"] >= int(trigger["xp"]))
                or (trigger["type"] == "achievement" and trigger["achievementId"] in state["achievements"])
            )
            if not matched:
                continue
            local, roles = [], []
            for grant in reward["grants"]:
                kind = grant["type"]
                if kind == "badge":
                    if grant["badgeId"] not in state["badges"]:
                        state["badges"].append(grant["badgeId"])
                        local.append({"type": kind, "value": grant["badgeId"]})
                elif kind == "title":
                    if grant["title"] not in state["titles"]:
                        state["titles"].append(grant["title"])
                        local.append({"type": kind, "value": grant["title"]})
                elif kind == "xp_bonus":
                    bonus = int(grant["xp"])
                    state["totalXp"] += bonus
                    state["sourceXp"]["reward"] = int(state["sourceXp"].get("reward", 0)) + bonus
                    local.append({"type": kind, "xp": bonus})
                elif kind in {"role", "channel_access"}:
                    roles.append({"type": kind, "roleId": grant["roleId"], "state": "pending"})
                elif kind == "announcement":
                    local.append({"type": kind})
            if roles:
                state["pendingRewards"][ident] = {
                    "name": reward["name"], "policy": self._reward_fingerprint(reward),
                    "local": local, "roles": roles,
                }
            elif local:
                claimed.add(ident)
                state["claimedRewards"].append(ident)
                events.append({"id": ident, "name": reward["name"], "grants": tuple(local)})
        return events

    async def _settle_role_rewards(self, ctx, member_id):
        """Bounded idempotent role effects. An ambiguous response never proves ownership."""
        key = MEMBER_KEY_PREFIX + str(member_id)
        events = []
        for _ in range(MAX_ROLE_GRANTS_PER_CALL):
            raw = await ctx.storage.get(key)
            state = self._normalize_member_state(raw)
            if not state["pendingRewards"]:
                break
            raw_config = await ctx.storage.get(CONFIG_KEY)
            config = validate_config(raw_config if raw_config is not None else DEFAULT_CONFIG)
            active = {r["id"]: self._reward_fingerprint(r) for r in config["rewards"] if r.get("enabled")}
            now = int(time.time())
            selected = None
            for ident, pending in state["pendingRewards"].items():
                if active.get(ident) != pending["policy"]:
                    continue
                for index, role in enumerate(pending["roles"]):
                    if role["state"] == "pending" or (role["state"] == "claimed" and role["expiresAt"] <= now):
                        selected = ident, index, role
                        break
                if selected:
                    break
            if selected is None:
                break
            ident, index, role = selected
            attempt = uuid.uuid4().hex
            role.update(state="claimed", attempt=attempt, expiresAt=now + ROLE_CLAIM_SECONDS)
            if not await ctx.storage.transact(checks={key: raw, CONFIG_KEY: raw_config}, writes={key: state}):
                continue
            try:
                added = await ctx.discord.grant_role(member_id=member_id, role_id=role["roleId"])
            except Exception:
                # A later idempotent grant may satisfy the role, but an
                # already-present role is never assumed to be Skill-owned.
                break
            for _ in range(MAX_EFFECT_CAS_ATTEMPTS):
                before = await ctx.storage.get(key)
                after = self._normalize_member_state(before)
                pending = after["pendingRewards"].get(ident)
                if pending is None:
                    break
                receipt = pending["roles"][index]
                if receipt.get("attempt") != attempt or receipt["state"] != "claimed":
                    break
                receipt.update(state="fulfilled", owned=added is True)
                receipt.pop("attempt", None)
                receipt.pop("expiresAt", None)
                if added is True:
                    ownership = f"{ident}:{receipt['roleId']}"
                    if ownership not in after["ownedRoleGrants"]:
                        after["ownedRoleGrants"].append(ownership)
                completed = all(item["state"] == "fulfilled" for item in pending["roles"])
                event = None
                if completed:
                    after["claimedRewards"].append(ident)
                    grants = pending["local"] + [{"type": item["type"], "roleId": item["roleId"],
                        "owned": item["owned"]} for item in pending["roles"]]
                    event = {"id": ident, "name": pending["name"], "grants": tuple(grants)}
                    del after["pendingRewards"][ident]
                if await ctx.storage.compare_and_set(key, before, after):
                    if event is not None:
                        events.append(event)
                    break
        return events

    @staticmethod
    def _unlock_metric_achievements(config, state):
        """Shared metric evaluation for activity and appreciation receipts."""
        unlocked = []
        owned = set(state["achievements"])
        for achievement in config["achievements"]:
            if not achievement.get("enabled"):
                continue
            achievement_id = achievement["id"]
            condition = achievement.get("condition")
            if not condition or condition["type"] != "metric_at_least":
                continue

            metric_totals = state["rewardMetrics"] if achievement.get("repeatable") else state["metrics"]
            metric_value = int(metric_totals.get(condition["metric"], 0))
            threshold = int(condition["threshold"])
            if metric_value < threshold:
                continue

            previous_count = int(state["achievementCounts"].get(achievement_id, 0))
            repeatable = bool(achievement.get("repeatable"))
            if repeatable:
                repeat_every = int(condition["repeatEvery"])
                eligible_count = 1 + (metric_value - threshold) // repeat_every
                pending = max(0, eligible_count - previous_count)
                occurrence_count = min(pending, MAX_REPEAT_AWARDS_PER_CALL)
                if occurrence_count <= 0:
                    continue
            else:
                if achievement_id in owned:
                    continue
                occurrence_count = 1

            if achievement_id not in owned:
                owned.add(achievement_id)
                state["achievements"].append(achievement_id)

            new_count = previous_count + occurrence_count
            state["achievementCounts"][achievement_id] = new_count
            bonus = int(achievement["xp"]) * occurrence_count
            if bonus:
                state["totalXp"] += bonus
                state["sourceXp"]["achievement"] = int(
                    state["sourceXp"].get("achievement", 0)
                ) + bonus
            unlocked.append({
                "id": achievement_id,
                "name": achievement["name"],
                "emoji": achievement.get("emoji", ""),
                "kind": achievement.get("collectionKind", "standard"),
                "xp": bonus,
                "occurrences": occurrence_count,
                "totalOccurrences": new_count,
            })
        unlocked.extend(ProgressionSkill._unlock_collection_achievements(config, state))
        return unlocked

    @staticmethod
    def _collection_requirements(config, achievement):
        """Every other enabled, non-collection achievement minus the exclusions."""
        exclude = set(achievement["condition"].get("exclude", ()))
        return {item["id"] for item in config["achievements"]
                if item.get("enabled") and item["id"] != achievement["id"] and item["id"] not in exclude
                and (item.get("condition") or {}).get("type") != "collection_complete"}

    @staticmethod
    def _unlock_collection_achievements(config, state):
        unlocked = []
        owned = set(state["achievements"])
        for achievement in config["achievements"]:
            condition = achievement.get("condition")
            if (not achievement.get("enabled") or not condition
                    or condition["type"] != "collection_complete" or achievement["id"] in owned):
                continue
            required = ProgressionSkill._collection_requirements(config, achievement)
            if not required or not required <= owned:
                continue
            owned.add(achievement["id"])
            state["achievements"].append(achievement["id"])
            state["achievementCounts"][achievement["id"]] = 1
            bonus = int(achievement["xp"])
            if bonus:
                state["totalXp"] += bonus
                state["sourceXp"]["achievement"] = int(state["sourceXp"].get("achievement", 0)) + bonus
            unlocked.append({"id": achievement["id"], "name": achievement["name"],
                             "emoji": achievement.get("emoji", ""),
                             "kind": achievement.get("collectionKind", "standard"),
                             "xp": bonus, "occurrences": 1, "totalOccurrences": 1})
        return unlocked

    async def appreciation_setup(self, ctx, payload) -> Mapping[str, Any]:
        """Trusted Host-only Say Thanks switch (#511 R3/R4).

        Enabling sets an explicit epoch and the giver XP policy and adds the
        missing private Appreciation achievements once. Disabling keeps the
        catalogue and all earned history; only new receipts stop counting.
        """
        self._trusted_observation(ctx)
        if not isinstance(payload, Mapping) or set(payload) - {"enabled", "epoch", "xp", "dailyCap", "expectedRevision"}:
            raise ValueError("Invalid appreciation setup.")
        enabled = payload.get("enabled")
        if type(enabled) is not bool:
            raise ValueError("Invalid appreciation setup.")
        raw_config = await ctx.storage.get(CONFIG_KEY)
        current = validate_config(raw_config if raw_config is not None else DEFAULT_CONFIG)
        expected = payload.get("expectedRevision")
        if expected is not None and expected != current["revision"]:
            raise ManagementConflictError("Progression configuration changed. Reopen configuration and review again.")
        config = deepcopy(current)
        previous = dict(current.get("appreciationXp") or {})
        policy = {"enabled": enabled,
                  "epoch": payload.get("epoch", previous.get("epoch")),
                  "xp": payload.get("xp", previous.get("xp", 5)),
                  "dailyCap": payload.get("dailyCap", previous.get("dailyCap", 100))}
        config["appreciationXp"] = policy
        if enabled:
            known = {item["id"] for item in config["achievements"]}
            config["achievements"].extend(deepcopy(item) for item in APPRECIATION_ACHIEVEMENTS
                                          if item["id"] not in known)
        config = validate_config(config)
        config["revision"] = int(current["revision"]) + 1
        if not await ctx.storage.compare_and_set(CONFIG_KEY, raw_config, config):
            raise ManagementConflictError("Progression configuration changed. Reopen configuration and review again.")
        await ctx.audit.write(action="progression.appreciation.updated", target="progression",
                              metadata={"enabled": enabled, "xp": config["appreciationXp"]["xp"]})
        return {"appreciationXp": config["appreciationXp"], "revision": config["revision"]}

    async def catalog_setup(self, ctx, payload) -> Mapping[str, Any]:
        """Trusted Host-only switch for the extended GamerHQ achievement catalogue.

        Adds missing catalogue achievements once; existing IDs, owner edits,
        earned history and disabled entries stay untouched. Idempotent.
        """
        self._trusted_observation(ctx)
        if not isinstance(payload, Mapping) or set(payload) - {"catalog", "expectedRevision"} \
                or payload.get("catalog") != "gamerhq-extended-v1":
            raise ValueError("Invalid achievement catalogue setup.")
        raw_config = await ctx.storage.get(CONFIG_KEY)
        current = validate_config(raw_config if raw_config is not None else DEFAULT_CONFIG)
        expected = payload.get("expectedRevision")
        if expected is not None and expected != current["revision"]:
            raise ManagementConflictError("Progression configuration changed. Reopen configuration and review again.")
        known = {item["id"] for item in current["achievements"]}
        missing = [deepcopy(item) for item in EXTENDED_ACHIEVEMENTS if item["id"] not in known]
        # 0.6.0 shipped the Legend without Server Booster; move only that exact default.
        legacy = [item for item in current["achievements"] if item["id"] == LEGEND_ID
                  and (item.get("condition") or {}).get("exclude") == ["server-booster"]]
        if not missing and not legacy:
            return {"added": (), "revision": current["revision"]}
        config = deepcopy(current)
        for item in config["achievements"]:
            if legacy and item["id"] == LEGEND_ID:
                item["condition"] = {"type": "collection_complete", "exclude": []}
        config["achievements"].extend(missing)
        config = validate_config(config)
        config["revision"] = int(current["revision"]) + 1
        if not await ctx.storage.compare_and_set(CONFIG_KEY, raw_config, config):
            raise ManagementConflictError("Progression configuration changed. Reopen configuration and review again.")
        added = tuple(item["id"] for item in missing)
        await ctx.audit.write(action="progression.catalog.updated", target="progression",
                              metadata={"catalog": "gamerhq-extended-v1", "added": len(added)})
        return {"added": added, "revision": config["revision"]}

    @staticmethod
    def _count_thanks(state, metric, *, distinct_metric=None):
        for totals in (state["metrics"], state["rewardMetrics"]):
            totals[metric] = int(totals.get(metric, 0)) + 1
            if distinct_metric:
                totals[distinct_metric] = int(totals.get(distinct_metric, 0)) + 1

    async def _appreciation_recipient(self, ctx, config, raw_config, giver, recipient, ident, occurred):
        """Recipient side: counters and private achievements only, never XP."""
        key = self._receipt_key(recipient, "appreciation-received", ident)
        if await ctx.storage.get(key) is not None:
            return []
        raw_member = await ctx.storage.get(MEMBER_KEY_PREFIX + str(recipient))
        state = self._normalize_member_state(raw_member)
        pair_key = f"thanks-from.v1:{recipient}:{giver}"
        pair = await ctx.storage.get(pair_key)
        self._count_thanks(state, "thanksReceived",
                           distinct_metric="thanksDistinctGivers" if pair is None else None)
        unlocked = self._unlock_metric_achievements(config, state)
        reward_events = self._prepare_rewards(config, state)
        await self._commit(ctx, recipient, raw_member, raw_config, state,
                           receipt=(key, {"receiptId": ident, "giverId": str(giver)}),
                           unlocked_at=occurred,
                           extra={pair_key: (pair, pair or {"since": occurred})})
        reward_events.extend(await self._settle_role_rewards(ctx, recipient))
        for achievement in unlocked:
            await ctx.audit.write(action="progression.achievement.unlocked", target=str(recipient),
                                  metadata={"achievement": achievement["id"], "xp": achievement["xp"]})
        return [{"memberId": recipient, **item} for item in unlocked]

    async def record_appreciation_receipt(self, ctx, evidence):
        """Trusted Host-only Say Thanks receipt consumption (#511 R3/R4).

        The trusted Host obtains committed evidence from Event Manager, binds
        the tenant and forwards it unchanged; never call with user payloads.
        Giver XP uses the same member/day/receipt CAS as ordinary XP, so both
        awards and cap results are terminal. Recipients get counters and
        private achievements, never XP.
        """
        self._trusted_observation(ctx)
        if not isinstance(evidence, Mapping) or set(evidence) != {
            "receiptId", "guildId", "occurrenceId", "giverId", "recipientId",
            "acceptedAt", "epoch"
        }:
            raise ValueError("Invalid appreciation evidence.")
        guild = getattr(ctx, "guild_id", None)
        if (type(guild) is not int or not 0 < guild < 2**64
                or type(evidence["guildId"]) is not int or guild != evidence["guildId"]):
            raise PermissionError("Trusted matching guild scope required.")
        giver = _discord_id(evidence["giverId"], "giverId")
        recipient = _discord_id(evidence["recipientId"], "recipientId")
        if (str(giver) != evidence["giverId"] or str(recipient) != evidence["recipientId"]
                or giver == recipient):
            raise ValueError("Invalid appreciation participants.")
        occurrence = evidence["occurrenceId"]
        if not isinstance(occurrence, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,64}:[1-9][0-9]{0,18}", occurrence):
            raise ValueError("Invalid occurrence identity.")
        occurred = evidence["acceptedAt"]
        epoch = evidence["epoch"]
        if (type(occurred) is not int or type(epoch) is not int
                or not 0 < epoch <= int(occurrence.rsplit(":", 1)[1]) <= occurred
                or occurred > min(4_102_444_800, int(datetime.now(timezone.utc).timestamp()) + 60)):
            raise ValueError("Invalid appreciation acceptance or epoch.")
        ident = sha256(f"{guild}:{occurrence}:{giver}:{recipient}".encode()).hexdigest()
        if evidence["receiptId"] != ident:
            raise ValueError("Invalid appreciation receipt identity.")
        key = self._receipt_key(giver, "appreciation", ident)
        previous = await ctx.storage.get(key)
        if previous is not None:
            if previous.get("evidence") != dict(evidence):
                raise ManagementConflictError("Appreciation receipt evidence changed.")
            # A lost response must not lose already committed role intent.
            recovered = await self._settle_role_rewards(ctx, giver)
            current = await self._member_state(ctx, giver)
            return {"receiptId": ident, "memberId": giver, "awardedXp": 0,
                    "reason": "duplicate", "originalAwardedXp": previous["awardedXp"],
                    "totalXp": current["totalXp"], "rewardEvents": tuple(recovered),
                    "unlockedAchievements": (),
                    "pendingRewardIds": tuple(sorted(current["pendingRewards"]))}
        raw_config = await ctx.storage.get(CONFIG_KEY)
        config = validate_config(raw_config if raw_config is not None else DEFAULT_CONFIG)
        policy = config.get("appreciationXp", {})
        if not policy.get("enabled") or policy.get("epoch") != epoch:
            # No receipt written: not an acknowledgeable terminal result.
            return {"receiptId": ident, "memberId": giver, "awardedXp": 0, "reason": "disabled"}
        # Recipient first: a retry after a partial failure finds the recipient
        # receipt and continues with the giver; the giver receipt is terminal.
        unlocked = await self._appreciation_recipient(ctx, config, raw_config, giver, recipient,
                                                      ident, occurred)
        raw_member = await ctx.storage.get(MEMBER_KEY_PREFIX + str(giver))
        state = self._normalize_member_state(raw_member)
        day = datetime.fromtimestamp(occurred, tz=timezone.utc).date().isoformat()
        day_key = f"daily.v1:{giver}:{day}"
        raw_day = await ctx.storage.get(day_key)
        daily = dict(raw_day if raw_day is not None else state["dailyXp"].get(day) or {})
        already = int(daily.get("sayThanks", 0))
        awarded = max(0, min(policy["xp"], policy["dailyCap"] - already))
        if awarded:
            state["totalXp"] += awarded
            state["sourceXp"]["sayThanks"] = int(state["sourceXp"].get("sayThanks", 0)) + awarded
            daily["sayThanks"] = already + awarded
            if day >= max(state["dailyXp"], default=""):
                state["dailyXp"] = {day: daily}
        pair_key = f"thanks-to.v1:{giver}:{recipient}"
        pair = await ctx.storage.get(pair_key)
        self._count_thanks(state, "thanksGiven",
                           distinct_metric="thanksDistinctRecipients" if pair is None else None)
        giver_unlocked = self._unlock_metric_achievements(config, state)
        # Reuse the existing level/reward engine. Local grants and durable
        # role intent commit with the source award.
        # A capped receipt without a new unlock never evaluates new rewards.
        reward_events = self._prepare_rewards(config, state) if awarded or giver_unlocked else []
        await self._commit(ctx, giver, raw_member, raw_config, state,
                           receipt=(key, {"evidence": dict(evidence), "awardedXp": awarded}),
                           daily=(day_key, raw_day, daily), unlocked_at=occurred,
                           extra={pair_key: (pair, pair or {"since": occurred})})
        reward_events.extend(await self._settle_role_rewards(ctx, giver))
        if awarded:
            await ctx.audit.write(action="progression.xp.awarded", target=str(giver),
                                  metadata={"source": "sayThanks", "xp": awarded})
        for achievement in giver_unlocked:
            await ctx.audit.write(action="progression.achievement.unlocked", target=str(giver),
                                  metadata={"achievement": achievement["id"], "xp": achievement["xp"]})
        unlocked.extend({"memberId": giver, **item} for item in giver_unlocked)
        current = await self._member_state(ctx, giver)
        level, level_xp, needed = level_for_xp(current["totalXp"], config["levelCurve"])
        reason = "awarded" if awarded else ("recorded" if policy["xp"] == 0 else "capped")
        return {"receiptId": ident, "memberId": giver, "awardedXp": awarded,
                "reason": reason,
                "dailySourceXp": int(daily.get("sayThanks", 0)),
                "totalXp": current["totalXp"], "level": level,
                "currentLevelXp": level_xp, "xpToNextLevel": needed,
                "unlockedAchievements": tuple(unlocked),
                "rewardEvents": tuple(reward_events),
                "pendingRewardIds": tuple(sorted(current["pendingRewards"]))}

    async def record_activity(self, ctx, payload) -> Mapping[str, Any]:
        self._trusted_observation(ctx)
        member_id = _discord_id(payload.get("memberId"), "memberId")
        source_id = str(payload.get("source", "")).strip()
        supplied_key = payload.get("dedupeKey", "")
        if not isinstance(supplied_key, str) or len(supplied_key) > 160:
            raise ValueError("dedupeKey must be a string of at most 160 characters")
        dedupe_key = supplied_key.strip()
        receipt_key = self._receipt_key(member_id, "activity", dedupe_key)
        units = _positive_int(payload.get("units", 1), "units", maximum=1000)
        occurred_at = _positive_int(payload.get("occurredAt", 0), "occurredAt", minimum=0, maximum=4_102_444_800)
        if occurred_at == 0:
            occurred_at = int(datetime.now(timezone.utc).timestamp())

        raw_config = await ctx.storage.get(CONFIG_KEY)
        config = validate_config(raw_config if raw_config is not None else DEFAULT_CONFIG)
        source = config["xpSources"].get(source_id)
        if not source or not source.get("enabled"):
            return {"memberId": member_id, "source": source_id, "awardedXp": 0, "reason": "disabled"}

        raw_member = await ctx.storage.get(MEMBER_KEY_PREFIX + str(member_id))
        state = self._normalize_member_state(raw_member)
        previous_level = level_for_xp(state["totalXp"], config["levelCurve"])[0]
        if receipt_key and (dedupe_key in state["seenActivity"] or await ctx.storage.get(receipt_key) is not None):
            recovered = await self._settle_role_rewards(ctx, member_id)
            state = await self._member_state(ctx, member_id)
            level, current, needed = level_for_xp(state["totalXp"], config["levelCurve"])
            return {
                "memberId": member_id,
                "source": source_id,
                "awardedXp": 0,
                "reason": "duplicate",
                "totalXp": state["totalXp"],
                "level": level,
                "currentLevelXp": current,
                "xpToNextLevel": needed,
                "unlockedAchievements": (),
                "rewardEvents": tuple(recovered),
                "announcementSent": False,
            }
        receipt = (receipt_key, {"source": source_id, "occurredAt": occurred_at}) if receipt_key else None
        if "windowStartAt" in payload or "windowEndAt" in payload:
            start, end = payload.get("windowStartAt"), payload.get("windowEndAt")
            if (source_id != "voice" or units != 1 or receipt is None
                    or type(start) is not int or type(end) is not int
                    or start <= 0 or start % 60 or end % 60
                    or end != occurred_at or end - start != int(source.get("windowMinutes", 10)) * 60
                    or end > int(datetime.now(timezone.utc).timestamp()) + 60):
                raise ValueError("Invalid trusted voice observation window.")
            if start < state["voiceWindowEnd"]:
                level, current, needed = level_for_xp(state["totalXp"], config["levelCurve"])
                return {"memberId": member_id, "source": source_id, "reason": "overlap",
                    "awardedXp": 0, "totalXp": state["totalXp"], "level": level,
                    "currentLevelXp": current, "xpToNextLevel": needed, "unlockedAchievements": (),
                    "rewardEvents": (), "announcementSent": False}
            state["voiceWindowEnd"] = end
        if source_id == "chat":
            cooldown_seconds = int(source.get("cooldownMinutes", 0)) * 60
            last_chat = int(state["lastActivity"].get("chat", 0))
            if cooldown_seconds and last_chat and occurred_at < last_chat + cooldown_seconds:
                if receipt:
                    await self._commit(ctx, member_id, raw_member, raw_config, state, receipt=receipt)
                level, current, needed = level_for_xp(
                    state["totalXp"],
                    config["levelCurve"],
                )
                return {
                    "memberId": member_id,
                    "source": source_id,
                    "awardedXp": 0,
                    "reason": "cooldown",
                    "totalXp": state["totalXp"],
                    "level": level,
                    "currentLevelXp": current,
                    "xpToNextLevel": needed,
                    "unlockedAchievements": (),
                    "rewardEvents": (),
                    "announcementSent": False,
                }

        day = datetime.fromtimestamp(occurred_at, tz=timezone.utc).date().isoformat()
        day_key = f"daily.v1:{member_id}:{day}"
        raw_day = await ctx.storage.get(day_key)
        daily = dict(raw_day if raw_day is not None else state["dailyXp"].get(day) or {})
        configured = int(source["xp"]) * units
        cap = int(source.get("dailyCap", configured))
        already = int(daily.get(source_id, 0))
        awarded = max(0, min(configured, cap - already))

        if awarded:
            state["totalXp"] += awarded
            state["sourceXp"][source_id] = int(state["sourceXp"].get(source_id, 0)) + awarded
            daily[source_id] = already + awarded
            if day >= max(state["dailyXp"], default=""):
                state["dailyXp"] = {day: daily}
            if source_id == "chat":
                state["lastActivity"]["chat"] = occurred_at

        metric = {"voice": "voiceMinutes", "lfgParticipation": "lfgParticipations",
                  "communityEvent": "lfgParticipations", "eventHost": "eventsHosted",
                  "chat": "chatMessages"}.get(source_id)
        if metric:
            multiplier = int(source.get("windowMinutes", 10)) if source_id == "voice" else 1
            state["metrics"][metric] = int(state["metrics"].get(metric, 0)) + multiplier * units
            credited = min(units, awarded // int(source["xp"]))
            state["rewardMetrics"][metric] = int(state["rewardMetrics"].get(metric, 0)) + multiplier * credited

        unlocked = self._unlock_metric_achievements(config, state)

        reward_events = self._prepare_rewards(config, state)
        await self._commit(ctx, member_id, raw_member, raw_config, state, receipt=receipt,
                           daily=(day_key, raw_day, daily), unlocked_at=occurred_at)
        reward_events.extend(await self._settle_role_rewards(ctx, member_id))
        pending_ids = tuple(sorted((await self._member_state(ctx, member_id))["pendingRewards"]))
        if awarded:
            await ctx.audit.write(
                action="progression.xp.awarded",
                target=str(member_id),
                metadata={"source": source_id, "xp": awarded},
            )
        for achievement in unlocked:
            await ctx.audit.write(
                action="progression.achievement.unlocked",
                target=str(member_id),
                metadata={"achievement": achievement["id"], "xp": achievement["xp"]},
            )

        level, current, needed = level_for_xp(state["totalXp"], config["levelCurve"])
        announcements = config["announcements"]
        announcement_sent = False
        if announcements.get("enabled") and announcements.get("channelId"):
            public_achievements = [item for item in unlocked
                                   if int(item["xp"]) > 0 and item.get("kind") != "hidden"]
            primary_achievement = public_achievements[0] if public_achievements else {}
            primary_reward = reward_events[0] if reward_events else {}
            should_send = (
                (public_achievements and announcements.get("achievement"))
                or (reward_events and announcements.get("reward"))
                or (level > previous_level and announcements.get("levelUp"))
            )
            if should_send:
                member = await ctx.discord.get_member(member_id=member_id)
                values = {
                    "member": member.display_name,
                    "member_id": str(member_id),
                    "level": str(level),
                    "xp": str(sum(int(item.get("xp", 0)) for item in unlocked) + awarded),
                    "total_xp": str(state["totalXp"]),
                    "achievement_name": str(primary_achievement.get("name", "")),
                    "achievement_emoji": str(primary_achievement.get("emoji", "")),
                    "reward_name": str(primary_reward.get("name", "")),
                }
                message = announcements.get("template", "")
                for key, value in values.items():
                    message = message.replace("{" + key + "}", value)
                if message.strip():
                    await ctx.discord.send_message(
                        channel_id=int(announcements["channelId"]),
                        content=message[:2000],
                        allowed_mentions={
                            "everyone": False,
                            "users": False,
                            "roles": False,
                            "replied_user": False,
                        },
                    )
                    announcement_sent = True

        return {
            "memberId": member_id,
            "source": source_id,
            "awardedXp": awarded,
            "totalXp": state["totalXp"],
            "level": level,
            "currentLevelXp": current,
            "xpToNextLevel": needed,
            "dailySourceXp": int(daily.get(source_id, 0)),
            "dailyCapReached": bool(source.get("dailyCap") and daily.get(source_id, 0) >= int(source["dailyCap"])),
            "unlockedAchievements": tuple(unlocked),
            "rewardEvents": tuple(reward_events),
            "pendingRewardIds": pending_ids,
            "announcementSent": announcement_sent,
        }

    async def record_signal(self, ctx, payload) -> Mapping[str, Any]:
        self._trusted_observation(ctx)
        member_id = _discord_id(payload.get("memberId"), "memberId")
        provider = _bounded_identifier(payload.get("provider"), "provider")
        signal = _bounded_identifier(payload.get("signal"), "signal")
        supplied_key = payload.get("dedupeKey", "")
        dedupe_key = supplied_key.strip() if isinstance(supplied_key, str) else ""
        if not dedupe_key or len(dedupe_key) > 160:
            raise ValueError("dedupeKey is required and must be at most 160 characters")
        occurred_at = _positive_int(
            payload.get("occurredAt", 0),
            "occurredAt",
            minimum=0,
            maximum=4_102_444_800,
        )
        if occurred_at == 0:
            occurred_at = int(datetime.now(timezone.utc).timestamp())

        raw_config = await ctx.storage.get(CONFIG_KEY)
        config = validate_config(raw_config if raw_config is not None else DEFAULT_CONFIG)
        raw_member = await ctx.storage.get(MEMBER_KEY_PREFIX + str(member_id))
        state = self._normalize_member_state(raw_member)
        receipt_key = self._receipt_key(member_id, "signal", dedupe_key)
        if dedupe_key in state["seenSignals"] or await ctx.storage.get(receipt_key) is not None:
            recovered = await self._settle_role_rewards(ctx, member_id)
            state = await self._member_state(ctx, member_id)
            level, current, needed = level_for_xp(
                state["totalXp"],
                config["levelCurve"],
            )
            return {
                "memberId": member_id,
                "provider": provider,
                "signal": signal,
                "reason": "duplicate",
                "unlockedAchievements": (),
                "rewardEvents": tuple(recovered),
                "totalXp": state["totalXp"],
                "level": level,
                "currentLevelXp": current,
                "xpToNextLevel": needed,
                "announcementSent": False,
            }

        previous_level = level_for_xp(state["totalXp"], config["levelCurve"])[0]

        unlocked = []
        owned = set(state["achievements"])
        signal_key = f"{provider}:{signal}"
        # Count only signals some achievement listens to; unknown signals
        # never grow member state.
        if any((item.get("condition") or {}).get("type") == "external_signal"
               and item["condition"]["provider"] == provider and item["condition"]["signal"] == signal
               for item in config["achievements"]):
            state["signalCounts"][signal_key] = int(state["signalCounts"].get(signal_key, 0)) + 1
        signal_count = int(state["signalCounts"].get(signal_key, 0))
        for achievement in config["achievements"]:
            if not achievement.get("enabled"):
                continue
            condition = achievement.get("condition")
            if not condition or condition.get("type") != "external_signal":
                continue
            if condition["provider"] != provider or condition["signal"] != signal:
                continue

            achievement_id = achievement["id"]
            repeatable = bool(achievement.get("repeatable"))
            previous_count = int(state["achievementCounts"].get(achievement_id, 0))
            if not repeatable and achievement_id in owned:
                continue
            if not repeatable and signal_count < int(condition.get("threshold", 1)):
                continue

            if achievement_id not in owned:
                owned.add(achievement_id)
                state["achievements"].append(achievement_id)

            new_count = previous_count + 1
            state["achievementCounts"][achievement_id] = new_count
            bonus = int(achievement["xp"])
            if bonus:
                state["totalXp"] += bonus
                state["sourceXp"]["achievement"] = int(
                    state["sourceXp"].get("achievement", 0)
                ) + bonus
            unlocked.append({
                "id": achievement_id,
                "name": achievement["name"],
                "emoji": achievement.get("emoji", ""),
                "kind": achievement.get("collectionKind", "standard"),
                "xp": bonus,
                "occurrences": 1,
                "totalOccurrences": new_count,
            })
        if unlocked:
            unlocked.extend(self._unlock_collection_achievements(config, state))

        reward_events = self._prepare_rewards(config, state)
        await self._commit(ctx, member_id, raw_member, raw_config, state,
                           receipt=(receipt_key, {"provider": provider, "signal": signal, "occurredAt": occurred_at}),
                           unlocked_at=occurred_at)
        reward_events.extend(await self._settle_role_rewards(ctx, member_id))
        pending_ids = tuple(sorted((await self._member_state(ctx, member_id))["pendingRewards"]))
        await ctx.audit.write(
            action="progression.signal.recorded",
            target=str(member_id),
            metadata={"provider": provider, "signal": signal},
        )
        for achievement in unlocked:
            await ctx.audit.write(
                action="progression.achievement.unlocked",
                target=str(member_id),
                metadata={
                    "achievement": achievement["id"],
                    "xp": achievement["xp"],
                    "provider": provider,
                    "signal": signal,
                },
            )

        level, current, needed = level_for_xp(
            state["totalXp"],
            config["levelCurve"],
        )
        announcements = config["announcements"]
        announcement_sent = False
        if announcements.get("enabled") and announcements.get("channelId"):
            public_achievements = [item for item in unlocked
                                   if int(item["xp"]) > 0 and item.get("kind") != "hidden"]
            primary_achievement = public_achievements[0] if public_achievements else {}
            primary_reward = reward_events[0] if reward_events else {}
            should_send = (
                (public_achievements and announcements.get("achievement"))
                or (reward_events and announcements.get("reward"))
                or (level > previous_level and announcements.get("levelUp"))
            )
            if should_send:
                member = await ctx.discord.get_member(member_id=member_id)
                values = {
                    "member": member.display_name,
                    "member_id": str(member_id),
                    "level": str(level),
                    "xp": str(sum(int(item.get("xp", 0)) for item in unlocked)),
                    "total_xp": str(state["totalXp"]),
                    "achievement_name": str(primary_achievement.get("name", "")),
                    "achievement_emoji": str(primary_achievement.get("emoji", "")),
                    "reward_name": str(primary_reward.get("name", "")),
                }
                message = announcements.get("template", "")
                for key, value in values.items():
                    message = message.replace("{" + key + "}", value)
                if message.strip():
                    await ctx.discord.send_message(
                        channel_id=int(announcements["channelId"]),
                        content=message[:2000],
                        allowed_mentions={
                            "everyone": False,
                            "users": False,
                            "roles": False,
                            "replied_user": False,
                        },
                    )
                    announcement_sent = True

        return {
            "memberId": member_id,
            "provider": provider,
            "signal": signal,
            "reason": "handled" if unlocked or reward_events else "unhandled",
            "unlockedAchievements": tuple(unlocked),
            "rewardEvents": tuple(reward_events),
            "totalXp": state["totalXp"],
            "level": level,
            "currentLevelXp": current,
            "xpToNextLevel": needed,
            "pendingRewardIds": pending_ids,
            "announcementSent": announcement_sent,
            "occurredAt": occurred_at,
        }

    async def preview_level(self, ctx, payload) -> Mapping[str, Any]:
        total_xp = _positive_int(payload.get("totalXp", 0), "totalXp", minimum=0, maximum=(1 << 63) - 1)
        config = await self._config(ctx)
        level, current, needed = level_for_xp(total_xp, config["levelCurve"])
        return {
            "totalXp": total_xp,
            "level": level,
            "currentLevelXp": current,
            "xpToNextLevel": needed,
            "progress": 1.0 if needed == 0 else current / needed,
        }


def create_skill():
    return ProgressionSkill()
