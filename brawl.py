"""
brawl.py - Brawl Stars player verification + role sync for a private Discord server.

Loaded as an extension from bot.py:  await bot.load_extension("brawl")

What it does
  * /verifypanel  -> posts a "Verify" button panel (persistent, survives restarts)
  * Members click it, enter their player tag, and staff approve the request
    (or, in VERIFY_MODE "code", they prove ownership with a temporary in-game name).
  * Links Discord ID <-> player tag in SQLite (one tag can only belong to one Discord account).
  * Assigns / removes roles based on live Brawl Stars data:
        - Verified role
        - Club role (per club tag)
        - Club position role (member / senior / vice president / president)
        - Trophy tier role
  * Re-syncs everybody every SYNC_INTERVAL_HOURS hours, and restores roles when a linked member rejoins.
"""
import asyncio
import copy
import io
import json
import logging
import os
import random
import time
from typing import Optional
from urllib.parse import quote

import aiohttp
import tursodb as aiosqlite
import discord
from discord import app_commands
from discord.ext import commands, tasks
from yarl import URL
from battle_tracker import (
    get_club_battle_stats,
    get_player_battle_stats,
    record_battles,
    sync_club_membership,
    normalize_tag,
)

from datetime import datetime, time as dt_time, timezone

log = logging.getLogger("brawl")

# =====================================================================
# CONFIG - fill these in. Any role id left as 0 is simply ignored.
# =====================================================================
GUILD_ID = 1343366735478132838
LOG_CHANNEL_ID = 1446405582356746382
# Where the automatic role-sync summaries / warnings go (0 = use LOG_CHANNEL_ID)
SYNC_LOG_CHANNEL_ID = 1343399378987253791
AUTO_SYNC_EMBED_CHANNEL_ID = 0     # 0 = use SYNC_LOG_CHANNEL_ID (or LOG_CHANNEL_ID)

DB_PATH = os.getenv("DB_PATH", "bot_data.db")

# Official API is IP-locked. This is RoyaleAPI's free proxy (see setup notes).
# If you host somewhere with a static IP, set BS_API_BASE=https://api.brawlstars.com/v1
API_BASE = os.getenv("BS_API_BASE", "https://bsproxy.royaleapi.dev/v1").rstrip("/")

# The Brawl Stars API can't prove who owns a tag, so pick how ownership is checked:
#   "icon"     - member must equip a specific profile icon in-game (free). If the bot can't work
#                out a suitable icon, it automatically falls back to "approval".
#   "approval" - member submits a tag, staff (Manage Roles) click Approve/Deny in a channel
#   "code"     - member temporarily renames themselves in-game to a one-time code (costs gems)
#   "open"     - anyone can claim any tag instantly (not secure)
VERIFY_MODE = "icon"

# Icon mode: the bot reads brawler profile icons from Brawlify's public API (no key needed)
# and picks one tied to a brawler the member owns.
ICONS_URL = "https://api.brawlapi.com/v1/icons"
ICON_CACHE_SECONDS = 6 * 3600
# Optional manual fallback pool if Brawlify's data can't be used: {icon_id: "Display name"}
# (only list icons EVERY member can equip). Leave empty if unsure.
VERIFY_ICON_IDS = {}
APPROVAL_CHANNEL_ID = 0            # 0 = use LOG_CHANNEL_ID
CODE_PREFIX = "DSV"
CODE_TTL_SECONDS = 15 * 60

# Button icons. Use a normal emoji, or a custom server emoji written as "<:name:123456789>"
# (type \:emojiname: in Discord to get that text). The bot must be able to use that emoji.
VERIFY_EMOJI = "<:verify:1570223843438501988>"
ACCOUNTS_EMOJI = "<:accounts:1570223971096592437>"
UPDATE_EMOJI = "<:update:1570224891536478279>"
# Used in the /update result (checkmark in the title, and bullet in front of each role).
# Can also be a custom emoji like "<:name:123456789>".
DONE_EMOJI = "<:yes:1570229642718355559>"
ROLE_EMOJI = "<:settings:1570230583924363485>"

SYNC_INTERVAL_HOURS = 24            # how often ALL linked members are re-synced
SET_NICKNAME = True                # set Discord nickname to in-game name
NICKNAME_FORMAT = "{name}"         # e.g. "{name} | {trophies:,}"

VERIFIED_ROLE_ID = 1446399153448947753
# Given to verified members who are NOT in any club listed in CLUBS (removed when they join one)
NOT_IN_CLUB_ROLE_ID = 1343396190917492889

# club tag -> Discord role id for "is in this club" (use 0 if you have no such role;
# the club still counts, so position roles below get assigned)
CLUBS = {
    "#2VGVVR9C": 0,
}

# Position inside one of the clubs above -> Discord role id
CLUB_POSITION_ROLES = {
    "member": 1343396168297746462,
    "senior": 1343396104557039667,
    "vicePresident": 1343396078497693696,
    "president": 1343395998067855482,
}

# (minimum trophies, role id). The member gets the single highest tier they qualify for.
TROPHY_FIELD = "trophies"          # or "highestTrophies"
TROPHY_ROLES = [
    (20000, 1343403366776045638),
    (30000, 1343403576353095751),
    (40000, 1343403812412719215),
    (50000, 1343403853206523925),
    (60000, 1446389973505937491),
    (70000, 1446390143903600640),
    (80000, 1446390191223738439),
    (90000, 1446390238971691172),
    (100000, 1446390285918797938),
]

# =====================================================================

# =====================================================================
# CLUB LOGS - posts joins, leaves, role changes and club info changes to a channel.
# =====================================================================
# club tag -> channel id the logs go to. Entries with channel id 0 are ignored.
CLUB_LOG_CHANNELS = {
    "#2VGVVR9C": 1343389488612773971,
}
CLUB_LOG_INTERVAL_MINUTES = 5      # how often the club is checked
PLAYER_LINK_FORMAT = "https://brawlify.com/player/{tag}"   # "" = plain bold name, no link
LOG_GREEN = "#3BA55D"
LOG_RED = "#E0523E"
LOG_BLUE = "#4A90D9"
# =====================================================================

TAG_CHARS = set("0289PYLQGRJCUV")
CLUB_CACHE_SECONDS = 120
POSITION_KEYS = {
    "member": "member",
    "senior": "senior",
    "vicepresident": "vicePresident",
    "president": "president",
}
ROLE_RANK = {"member": 0, "senior": 1, "vicePresident": 2, "president": 3}
ROLE_NAMES = {"member": "Member", "senior": "Senior", "vicePresident": "Vice-President", "president": "President"}
CLUB_TYPE_NAMES = {"open": "Open", "inviteOnly": "Invite only", "closed": "Closed"}

FAME_TIERS = ["global", "lunar", "martian", "saturnal", "solar", "meteoric", "alien", "starr force"]
FAME_SUB = {"I": 1, "II": 2, "III": 3}

BATTLELOG_CACHE_SECONDS = 300

def fmt_delta(val: int) -> str:
    n = int(val or 0)
    return f"+{n:,}" if n > 0 else f"{n:,}"


def looks_like_code(name: str) -> bool:
    n = "".join(name.upper().split())
    return n.startswith(CODE_PREFIX) and n[len(CODE_PREFIX):].isdigit()


class BrawlAPIError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------
class TagModal(discord.ui.Modal, title="Verify your Brawl Stars account"):
    tag = discord.ui.TextInput(
        label="Player tag", placeholder="#2PP", min_length=3, max_length=15
    )

    def __init__(self, cog: "BrawlCog"):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.start_verification(interaction, str(self.tag.value))


class VerifyPanelView(discord.ui.View):
    """Persistent panel button (registered in setup() so it works after restarts)."""

    def __init__(self, cog: "BrawlCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Verify", emoji=VERIFY_EMOJI, style=discord.ButtonStyle.success,
        custom_id="bs_verify_start",
    )
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TagModal(self.cog))

    @discord.ui.button(
        label="Accounts", emoji=ACCOUNTS_EMOJI, style=discord.ButtonStyle.primary,
        custom_id="bs_accounts",
    )
    async def accounts(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.show_accounts(interaction)

    @discord.ui.button(
        label="Update", emoji=UPDATE_EMOJI, style=discord.ButtonStyle.primary,
        custom_id="bs_update",
    )
    async def update(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.do_update(interaction)


class CheckView(discord.ui.View):
    """Ephemeral 'I changed my name, check now' button for the code flow."""

    def __init__(self, cog: "BrawlCog", user_id: int):
        super().__init__(timeout=CODE_TTL_SECONDS)
        self.cog = cog
        self.user_id = user_id

    @discord.ui.button(label="I have changed it - check now", style=discord.ButtonStyle.primary)
    async def check(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("This isn't your verification.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog.check_code(interaction)


class ApprovalView(discord.ui.View):
    """Persistent Approve/Deny buttons on staff review messages."""

    def __init__(self, cog: "BrawlCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Approve", emoji="✅", style=discord.ButtonStyle.success, custom_id="bs_req_approve")
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_decision(interaction, True)

    @discord.ui.button(label="Deny", emoji="✖️", style=discord.ButtonStyle.danger, custom_id="bs_req_deny")
    async def deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_decision(interaction, False)

# ---------------------------------------------------------------------
# API Calling Computing Functions
# ---------------------------------------------------------------------

# Cost required to go FROM level X TO level X+1 (Coins, PowerPoints)
UPGRADE_STEPS = {
    1: (20, 20),
    2: (35, 30),
    3: (75, 50),
    4: (140, 80),
    5: (290, 130),
    6: (480, 210),
    7: (800, 340),
    8: (1200, 550),
    9: (1875, 890),
    10: (2800, 1440)
}

def calculate_costs_to_max(brawlers: list):
    total_coins_needed = 0
    total_pp_needed = 0

    for b in brawlers:
        power = b.get("power", 1)
        
        # 1. Calculate remaining power level upgrade costs step-by-step
        for lvl in range(power, 11):
            coins_step, pp_step = UPGRADE_STEPS.get(lvl, (0, 0))
            total_coins_needed += coins_step
            total_pp_needed += pp_step

        # 2. Calculate missing Gadgets (2 max per brawler, 1000 coins each)[cite: 3]
        owned_gadgets = len(b.get("gadgets", []))
        missing_gadgets = max(0, 2 - owned_gadgets)
        total_coins_needed += missing_gadgets * 1000

        # 3. Calculate missing Star Powers (2 max per brawler, 2000 coins each)[cite: 3]
        owned_sps = len(b.get("starPowers", []))
        missing_sps = max(0, 2 - owned_sps)
        total_coins_needed += missing_sps * 2000

        # 4. Calculate missing Hypercharges (1 max per brawler, 5000 coins each)[cite: 3]
        owned_hypers = len(b.get("hyperCharges", []))
        missing_hypers = max(0, 1 - owned_hypers)
        total_coins_needed += missing_hypers * 5000

    return total_coins_needed, total_pp_needed

def get_robo_rumble_difficulty(time_val: int) -> str:
    """Maps Robo Rumble numerical values to their respective difficulty tiers."""
    difficulties = {
        1: "Normal",
        2: "Moderate",
        3: "Hard",
        4: "Master",
        5: "Insane"
    }
    # For 5 and above, it is Insane (with levels 5, 6, 7, etc. up to 16)
    if time_val >= 6:
        return f"Insane {time_val - 4}"
    return difficulties.get(time_val, "Normal")

def get_ranked_emoji(rank_name: str, get_emoji_func) -> str:
    """Maps a ranked rank name string to its corresponding custom Discord emoji."""
    name_upper = rank_name.upper()
    
    if "BRONZE" in name_upper:
        return get_emoji_func("bronze", "🥉")
    elif "SILVER" in name_upper:
        return get_emoji_func("silver", "🥈")
    elif "GOLD" in name_upper:
        return get_emoji_func("gold", "🥇")
    elif "DIAMOND" in name_upper:
        return get_emoji_func("diamond", "💎")
    elif "MYTHIC" in name_upper:
        return get_emoji_func("mythic", "🌀")
    elif "LEGENDARY" in name_upper:
        return get_emoji_func("legendary", "🟡")
    elif "MASTERS" in name_upper or "MASTER" in name_upper:
        return get_emoji_func("masters", "👑")
    elif "PRO" in name_upper:
        return get_emoji_func("pro", "🏆")
    
    # Fallback emoji if unranked or unrecognized
    return get_emoji_func("icon_ranked_front", "🎖️")

def fame_emoji_name(tier_name: str) -> Optional[str]:
    """'METEORIC FAME III' -> 'icon_fame_6_3'. None if it can't be matched."""
    parts = str(tier_name or "").split()          # ['METEORIC', 'FAME', 'III']
    if len(parts) < 2:
        return None
    tier = parts[0].lower()
    sub = FAME_SUB.get(parts[-1].upper())
    if tier not in FAME_TIERS or not sub:
        return None
    return f"icon_fame_{FAME_TIERS.index(tier) + 1}_{sub}"

# ---------------------------------------------------------------------
# Cog
# ---------------------------------------------------------------------
class BrawlCog(commands.Cog):
    def __init__(self, bot: commands.Bot, api_token: str):
        self.bot = bot
        self.api_token = api_token
        self.session: Optional[aiohttp.ClientSession] = None
        self.public_session: Optional[aiohttp.ClientSession] = None  # NO auth header (third-party APIs)
        self._icons = None
        self.pending: dict = {}  # discord_id -> {"tag", "code", "expires"}
        self._club_cache: dict = {}
        self._club_lock = asyncio.Lock()
        self._battlelog_synced_at: dict[str, float] = {}
        self.clubs = {}
        for k, v in CLUBS.items():
            nt = normalize_tag(k)
            if nt:
                self.clubs[nt] = v

    # ---- lifecycle -----------------------------------------------------
    async def cog_load(self):
        self.session = aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {self.api_token}", "Accept": "application/json"},
            timeout=aiohttp.ClientTimeout(total=15),
        )
        self.public_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """CREATE TABLE IF NOT EXISTS links (
                       discord_id  INTEGER PRIMARY KEY,
                       player_tag  TEXT NOT NULL UNIQUE,
                       player_name TEXT,
                       linked_at   INTEGER
                   )"""
            )
            await db.execute(
                """CREATE TABLE IF NOT EXISTS requests (
                       message_id  INTEGER PRIMARY KEY,
                       discord_id  INTEGER NOT NULL UNIQUE,
                       player_tag  TEXT NOT NULL
                   )"""
            )
            await db.execute(
                """CREATE TABLE IF NOT EXISTS club_snapshots (
                       club_tag TEXT PRIMARY KEY,
                       data     TEXT NOT NULL
                   )"""
            )
            await db.commit()
        self.sync_loop.start()
        self.club_log_loop.start()

    async def cog_unload(self):
        self.sync_loop.cancel()
        self.club_log_loop.cancel()
        if self.session:
            await self.session.close()
        if self.public_session:
            await self.public_session.close()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.guild_id != GUILD_ID:
            await interaction.response.send_message("This bot is private to one server.", ephemeral=True)
            return False
        return True

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure):
            return
        log.exception("Command error", exc_info=error)
        msg = f"❌ Something went wrong: {error}"
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    # ---- Brawl Stars API ----------------------------------------------
    async def _get(self, path: str) -> dict:
        url = URL(f"{API_BASE}{path}", encoded=True)
        try:
            async with self.session.get(url) as r:
                if r.status == 200:
                    return await r.json()
                status = r.status
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise BrawlAPIError(0, "Couldn't reach the Brawl Stars API. Try again in a minute.")

        if status == 404:
            raise BrawlAPIError(404, "No player or club found with that tag.")
        if status in (401, 403):
            raise BrawlAPIError(status, "The bot's Brawl Stars API key was rejected (wrong key or IP not whitelisted). Tell an admin.")
        if status == 429:
            raise BrawlAPIError(429, "The Brawl Stars API is rate limiting the bot. Try again shortly.")
        if status == 503:
            raise BrawlAPIError(503, "Brawl Stars API is down for maintenance. Try again later.")
        raise BrawlAPIError(status, f"Brawl Stars API error ({status}).")

    async def get_player(self, tag: str) -> dict:
        return await self._get(f"/players/{quote(tag, safe='')}")

    async def get_club_position(self, club_tag: str, player_tag: str) -> Optional[str]:
        async with self._club_lock:
            cached = self._club_cache.get(club_tag)
            if not cached or time.monotonic() - cached[0] > CLUB_CACHE_SECONDS:
                data = await self._get(f"/clubs/{quote(club_tag, safe='')}/members")
                cached = (time.monotonic(), data.get("items", []))
                self._club_cache[club_tag] = cached
        for m in cached[1]:
            if str(m.get("tag", "")).upper() == player_tag:
                return POSITION_KEYS.get(str(m.get("role", "")).lower())
        return None

    # ---- icon challenge helpers ---------------------------------------
    @staticmethod
    def _walk_icons(node, out=None):
        """Collect every dict that has an 'id' from whatever shape the icons JSON has."""
        out = [] if out is None else out
        if isinstance(node, dict):
            if "id" in node:
                out.append(node)
            else:
                for v in node.values():
                    BrawlCog._walk_icons(v, out)
        elif isinstance(node, list):
            for v in node:
                BrawlCog._walk_icons(v, out)
        return out

    @staticmethod
    def _entry_brawler_id(entry: dict):
        b = entry.get("brawler", entry.get("brawlerId"))
        if isinstance(b, dict):
            b = b.get("id")
        try:
            return int(b)
        except (TypeError, ValueError):
            return None

    async def _icon_catalog(self) -> list:
        if self._icons and time.monotonic() - self._icons[0] < ICON_CACHE_SECONDS:
            return self._icons[1]
        entries = []
        try:
            async with self.public_session.get(ICONS_URL) as r:
                if r.status == 200:
                    entries = self._walk_icons(await r.json())
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            pass
        if entries:
            self._icons = (time.monotonic(), entries)
            return entries
        return self._icons[1] if self._icons else []

    async def pick_icon(self, player: dict):
        """Return (icon_id, display_name) for the member to equip, or None."""
        current = (player.get("icon") or {}).get("id")
        owned = {b["id"]: str(b.get("name", "")) for b in player.get("brawlers", []) if "id" in b}
        per_brawler: dict = {}
        for e in await self._icon_catalog():
            try:
                iid = int(e["id"])
            except (TypeError, ValueError):
                continue
            bid = self._entry_brawler_id(e)
            if bid in owned and iid != current:
                per_brawler.setdefault(bid, []).append((iid, str(e.get("name") or "")))

        options = []
        for bid, entries in per_brawler.items():
            bname = owned[bid]
            # a brawler may have several icons (skins etc.); prefer the one named after the brawler
            exact = [x for x in entries if x[1].upper() == bname.upper()]
            iid = (exact or entries)[0][0]
            options.append((iid, bname.title()))
        if not options:
            options = [(i, n) for i, n in VERIFY_ICON_IDS.items() if i != current]
        return random.choice(options) if options else None

    async def start_icon_challenge(self, interaction: discord.Interaction, tag: str, player: dict, icon):
        icon_id, icon_name = icon
        self.pending[interaction.user.id] = {
            "tag": tag, "code": None, "icon_id": icon_id, "icon_name": icon_name,
            "expires": time.time() + CODE_TTL_SECONDS,
        }
        embed = discord.Embed(
            title="Verify: one more step",
            description=(f"Found **{player['name']}** ({tag}).\n\n"
                         f"To prove it's your account, change your **profile icon** in Brawl Stars to the "
                         f"**{icon_name}** icon shown here, then press the button below.\n"
                         f"The game data can take up to ~5 minutes to update. You can change your icon back afterwards."),
            color=discord.Color.green(),
        )
        embed.set_thumbnail(url=f"https://cdn.brawlify.com/profile-icons/regular/{icon_id}.png")
        embed.set_footer(text=f"You have {CODE_TTL_SECONDS // 60} minutes. Don't have that icon? "
                              "Press Verify again for a different one, or ask staff.")
        await interaction.followup.send(embed=embed, view=CheckView(self, interaction.user.id), ephemeral=True)

    # ---- database ------------------------------------------------------
    async def get_link(self, discord_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT player_tag, player_name FROM links WHERE discord_id=?", (discord_id,)
            ) as cur:
                return await cur.fetchone()

    async def get_owner_of_tag(self, tag: str) -> Optional[int]:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT discord_id FROM links WHERE player_tag=?", (tag,)) as cur:
                row = await cur.fetchone()
                return row[0] if row else None

    async def all_links(self):
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT discord_id, player_tag FROM links") as cur:
                return await cur.fetchall()

    async def save_link(self, discord_id: int, tag: str, name: str) -> bool:
        """False if that tag is already linked to a different Discord account."""
        async with aiosqlite.connect(DB_PATH) as db:
            try:
                await db.execute(
                    """INSERT INTO links(discord_id, player_tag, player_name, linked_at)
                       VALUES(?,?,?,?)
                       ON CONFLICT(discord_id) DO UPDATE SET
                         player_tag=excluded.player_tag,
                         player_name=excluded.player_name,
                         linked_at=excluded.linked_at""",
                    (discord_id, tag, name, int(time.time())),
                )
                await db.commit()
                return True
            except aiosqlite.IntegrityError:
                return False

    async def save_request(self, message_id: int, discord_id: int, tag: str) -> Optional[int]:
        """Store a pending request; returns the message id of an older request it replaced."""
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT message_id FROM requests WHERE discord_id=?", (discord_id,)) as cur:
                row = await cur.fetchone()
            await db.execute("DELETE FROM requests WHERE discord_id=?", (discord_id,))
            await db.execute("INSERT INTO requests(message_id, discord_id, player_tag) VALUES(?,?,?)",
                             (message_id, discord_id, tag))
            await db.commit()
            return row[0] if row else None

    async def get_request(self, message_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT discord_id, player_tag FROM requests WHERE message_id=?", (message_id,)) as cur:
                return await cur.fetchone()

    async def delete_request(self, message_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM requests WHERE message_id=?", (message_id,))
            await db.commit()

    async def delete_link(self, discord_id: int):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM links WHERE discord_id=?", (discord_id,))
            await db.commit()

    # ---- role logic ----------------------------------------------------
    def managed_role_ids(self) -> set:
        ids = {VERIFIED_ROLE_ID, NOT_IN_CLUB_ROLE_ID}
        ids.update(self.clubs.values())
        ids.update(CLUB_POSITION_ROLES.values())
        ids.update(rid for _, rid in TROPHY_ROLES)
        ids.discard(0)
        return ids

    async def desired_role_ids(self, player: dict) -> set:
        desired = {VERIFIED_ROLE_ID}
        club_tag = (player.get("club") or {}).get("tag")
        club_tag = club_tag.upper() if club_tag else None
        if club_tag in self.clubs:
            desired.add(self.clubs[club_tag])
            pos = await self.get_club_position(club_tag, player["tag"].upper())
            if pos:
                desired.add(CLUB_POSITION_ROLES.get(pos, 0))
        else:
            desired.add(NOT_IN_CLUB_ROLE_ID)

        trophies = player.get(TROPHY_FIELD, 0)
        best = None
        for minimum, rid in sorted(TROPHY_ROLES):
            if trophies >= minimum:
                best = rid
        if best:
            desired.add(best)
        desired.discard(0)
        return desired

    async def apply_roles(self, member: discord.Member, player: dict):
        """Make the member's managed roles match the player's live data. Returns (added, removed)."""
        desired = await self.desired_role_ids(player)
        managed = self.managed_role_ids()
        current = {r.id for r in member.roles}

        to_add = [member.guild.get_role(i) for i in desired - current]
        to_remove = [member.guild.get_role(i) for i in (managed - desired) & current]
        to_add = [r for r in to_add if r]
        to_remove = [r for r in to_remove if r]

        if to_add:
            await member.add_roles(*to_add, reason="Brawl Stars sync")
        if to_remove:
            await member.remove_roles(*to_remove, reason="Brawl Stars sync")

        if SET_NICKNAME and not looks_like_code(player["name"]):
            nick = NICKNAME_FORMAT.format(
                name=player["name"], trophies=player.get("trophies", 0), tag=player["tag"]
            )[:32]
            if member.nick != nick and member.id != member.guild.owner_id:
                try:
                    await member.edit(nick=nick, reason="Brawl Stars sync")
                except discord.HTTPException:
                    pass
        return [r.mention for r in to_add], [r.mention for r in to_remove]

    async def log(self, text: str, channel_id: int = 0):
        ch = self.bot.get_channel(channel_id or LOG_CHANNEL_ID)
        if ch:
            try:
                await ch.send(text, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

    # ---- verification flow ---------------------------------------------
    async def start_verification(self, interaction: discord.Interaction, raw_tag: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        tag = normalize_tag(raw_tag)
        if not tag:
            return await interaction.followup.send(
                "That doesn't look like a valid player tag. Tags use only the characters "
                "`0289PYLQGRJCUV` (find yours on your in-game profile).", ephemeral=True)

        owner = await self.get_owner_of_tag(tag)
        if owner and owner != interaction.user.id:
            return await interaction.followup.send(
                "That tag is already linked to another Discord account. "
                "If that's a mistake, ask an admin.", ephemeral=True)

        try:
            player = await self.get_player(tag)
        except BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message}", ephemeral=True)

        if VERIFY_MODE == "open":
            return await self.complete(interaction, player)
        if VERIFY_MODE == "icon":
            icon = await self.pick_icon(player)
            if icon:
                return await self.start_icon_challenge(interaction, tag, player, icon)
            log.warning("Icon mode: no usable icon for %s, falling back to staff approval", tag)
            return await self.submit_request(interaction, player)
        if VERIFY_MODE == "approval":
            return await self.submit_request(interaction, player)

        code = f"{CODE_PREFIX}{random.randint(1000, 9999)}"
        self.pending[interaction.user.id] = {
            "tag": tag, "code": code, "expires": time.time() + CODE_TTL_SECONDS,
        }
        await interaction.followup.send(
            f"Found **{player['name']}** ({tag}).\n\n"
            f"To prove it's your account, set your in-game name to exactly:\n"
            f"## `{code}`\n"
            f"Then press the button below. You can change your name back right after.\n"
            f"-# Code expires in {CODE_TTL_SECONDS // 60} minutes.",
            view=CheckView(self, interaction.user.id), ephemeral=True)

    async def check_code(self, interaction: discord.Interaction):
        pend = self.pending.get(interaction.user.id)
        if not pend or time.time() > pend["expires"]:
            self.pending.pop(interaction.user.id, None)
            return await interaction.followup.send(
                "Your code expired. Press **Verify** on the panel to start again.", ephemeral=True)
        try:
            player = await self.get_player(pend["tag"])
        except BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message}", ephemeral=True)

        if pend.get("icon_id") is not None:
            if (player.get("icon") or {}).get("id") != pend["icon_id"]:
                return await interaction.followup.send(
                    f"Your profile icon isn't the **{pend['icon_name']}** icon yet. Equip it in-game, "
                    "wait a minute or two for the game data to update, and press the button again.",
                    ephemeral=True)
        elif pend["code"] not in "".join(player["name"].upper().split()):
            return await interaction.followup.send(
                f"Your in-game name is currently **{player['name']}**, not `{pend['code']}`. "
                "Change it, give the game a few seconds, and press the button again.", ephemeral=True)
        await self.complete(interaction, player)

    async def complete(self, interaction: discord.Interaction, player: dict):
        member = interaction.user
        tag = normalize_tag(player["tag"])
        if not await self.save_link(member.id, tag, player["name"]):
            return await interaction.followup.send(
                "That tag is already linked to another Discord account. Ask an admin.", ephemeral=True)
        self.pending.pop(member.id, None)

        try:
            added, removed = await self.apply_roles(member, player)
        except discord.Forbidden:
            await interaction.followup.send(
                "✅ Linked, but I couldn't give you roles. An admin needs to move my role above "
                "the roles I manage.", ephemeral=True)
            return await self.log(f"⚠️ Linked {member} to {tag} but role assignment was forbidden (check role order).")

        extra = {"code": "\nYou can change your in-game name back now.",
                 "icon": "\nYou can change your profile icon back now."}.get(VERIFY_MODE, "")
        await interaction.followup.send(
            f"✅ Verified as **{player['name']}** ({tag}).{extra}", ephemeral=True)
        await self.log(f"✅ {member} (`{member.id}`) verified as {player['name']} {tag}. "
                       f"Added: {', '.join(added) or 'none'}")

        channel = self.bot.get_channel(SYNC_LOG_CHANNEL_ID or LOG_CHANNEL_ID)
        if channel:
            safe = discord.utils.escape_markdown(player["name"]).replace("[", "\\[").replace("]", "\\]")
            embed = discord.Embed(
                title="Verification completed.",
                description=(f"Successfully linked the Brawl Stars account "
                             f"[{safe}](https://brawlify.com/stats/profile/{tag.lstrip('#')}) "
                             f"to {member.mention}'s Discord account."),
                color=discord.Color.from_str("#57F287"),
                timestamp=discord.utils.utcnow(),
            )
            try:
                await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

    # ---- staff approval flow -------------------------------------------
    async def submit_request(self, interaction: discord.Interaction, player: dict):
        channel = self.bot.get_channel(APPROVAL_CHANNEL_ID or LOG_CHANNEL_ID)
        if not channel:
            return await interaction.followup.send(
                "❌ I can't find the staff approval channel. Tell an admin.", ephemeral=True)
        user = interaction.user
        club = (player.get("club") or {}).get("name", "No club")
        embed = discord.Embed(title="Verification request", color=discord.Color.blurple(),
                              timestamp=discord.utils.utcnow())
        embed.add_field(name="Discord", value=f"{user.mention}\n`{user.id}`")
        embed.add_field(name="In-game name", value=player["name"])
        embed.add_field(name="Tag", value=player["tag"])
        embed.add_field(name="Trophies", value=f"{player.get('trophies', 0):,}")
        embed.add_field(name="Club", value=club)
        embed.set_thumbnail(url=user.display_avatar.url)
        try:
            msg = await channel.send(embed=embed, view=ApprovalView(self))
        except discord.HTTPException:
            return await interaction.followup.send(
                "❌ I couldn't post to the staff channel. Tell an admin.", ephemeral=True)
        old = await self.save_request(msg.id, user.id, normalize_tag(player["tag"]))
        if old:
            try:
                await (await channel.fetch_message(old)).delete()
            except discord.HTTPException:
                pass
        await interaction.followup.send(
            f"📨 Request sent for **{player['name']}** ({player['tag']}). Staff will review it soon, "
            "and you'll get your roles once approved. They may ask for a screenshot of your profile.",
            ephemeral=True)

    async def handle_decision(self, interaction: discord.Interaction, approve: bool):
        if not interaction.user.guild_permissions.manage_roles:
            return await interaction.response.send_message(
                "Only staff (Manage Roles) can review requests.", ephemeral=True)
        req = await self.get_request(interaction.message.id)
        if not req:
            return await interaction.response.send_message("This request is no longer pending.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        discord_id, tag = req
        member = interaction.guild.get_member(discord_id)
        embed = interaction.message.embeds[0].copy() if interaction.message.embeds else discord.Embed()

        async def finish(title: str, color: discord.Color):
            embed.title = f"{title} by {interaction.user.display_name}"
            embed.color = color
            await self.delete_request(interaction.message.id)
            await interaction.message.edit(embed=embed, view=None)

        if not member:
            await finish("Closed (member left)", discord.Color.greyple())
            return await interaction.followup.send("That member is no longer in the server.", ephemeral=True)

        if not approve:
            await finish("Denied", discord.Color.red())
            try:
                await member.send("Your Brawl Stars verification request was denied. "
                                  "Contact staff if you think this is a mistake.")
            except discord.HTTPException:
                pass
            return await interaction.followup.send("Denied.", ephemeral=True)

        try:
            player = await self.get_player(tag)
        except BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message} (request left pending)", ephemeral=True)
        if not await self.save_link(member.id, tag, player["name"]):
            await finish("Closed (tag already linked)", discord.Color.greyple())
            return await interaction.followup.send("That tag is already linked to someone else.", ephemeral=True)
        try:
            await self.apply_roles(member, player)
            note = ""
        except discord.Forbidden:
            note = " (linked, but I couldn't assign roles - check role order)"
        await finish("Approved", discord.Color.green())
        try:
            await member.send(f"✅ Your Brawl Stars account **{player['name']}** was verified!")
        except discord.HTTPException:
            pass
        await interaction.followup.send(f"Approved {member.mention}.{note}", ephemeral=True)
        await self.log(f"✅ {interaction.user} approved {member} as {player['name']} {tag}.")

    # ---- club logs -----------------------------------------------------
    async def get_club(self, tag: str) -> dict:
        return await self._get(f"/clubs/{quote(tag, safe='')}")

    async def load_snapshot(self, club_tag: str):
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT data FROM club_snapshots WHERE club_tag=?", (club_tag,)) as cur:
                row = await cur.fetchone()
        return json.loads(row[0]) if row else None

    async def save_snapshot(self, club_tag: str, snap: dict):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """INSERT INTO club_snapshots(club_tag, data) VALUES(?,?)
                   ON CONFLICT(club_tag) DO UPDATE SET data=excluded.data""",
                (club_tag, json.dumps(snap)))
            await db.commit()

    @staticmethod
    def make_snapshot(club: dict, items: list, prev: Optional[dict]) -> dict:
        now = int(time.time())
        prev_members = (prev or {}).get("members", {})
        members = {}
        for m in items:
            tag = str(m.get("tag", "")).upper()
            if not tag:
                continue
            old = prev_members.get(tag)
            members[tag] = {
                "name": m.get("name", "?"),
                "role": POSITION_KEYS.get(str(m.get("role", "")).lower(), "member"),
                "trophies": m.get("trophies", 0),
                # only known for people we saw join; baseline members have no join time
                "joined_at": old.get("joined_at") if old else (now if prev else None),
            }
        return {
            "name": club.get("name", "Club"),
            "description": club.get("description", "") or "",
            "type": club.get("type", ""),
            "requiredTrophies": club.get("requiredTrophies", 0),
            "badgeId": club.get("badgeId"),
            "trophies": club.get("trophies", 0),
            "members": members,
        }

    @staticmethod
    def _code(text) -> str:
        text = (str(text) if text not in (None, "") else "-").replace("```", "'" * 3)
        return f"```\n{text[:1000]}\n```"

    @staticmethod
    def _player_name(tag: str, name: str) -> str:
        safe = discord.utils.escape_markdown(name).replace("[", "\\[").replace("]", "\\]")
        if PLAYER_LINK_FORMAT:
            return f"[{safe}]({PLAYER_LINK_FORMAT.format(tag=tag.lstrip('#'))})"
        return f"**{safe}**"

    @staticmethod
    def _log_embed(snap: dict, title: str, color: str, description: Optional[str] = None) -> discord.Embed:
        badge = (f"https://cdn.brawlify.com/club-badges/regular/{snap['badgeId']}.png"
                 if snap.get("badgeId") else None)
        e = discord.Embed(title=title, description=description,
                          color=discord.Color.from_str(color), timestamp=discord.utils.utcnow())
        e.set_author(name=f"{snap['name']} • Club Logs", icon_url=badge)
        if badge:
            e.set_thumbnail(url=badge)
        e.set_footer(text="Club Logs")
        return e

    def _member_embed(self, snap: dict, tag: str, m: dict, joined: bool) -> discord.Embed:
        e = self._log_embed(
            snap, "Member joined" if joined else "Member left",
            LOG_GREEN if joined else LOG_RED,
            f"{self._player_name(tag, m['name'])} {'joined' if joined else 'left'} the club.")
        e.add_field(name="Club", value=f"🏆 `{snap.get('trophies', 0):,}` • 👥 `{len(snap['members'])}/30`")
        e.add_field(name="Player", value=f"🏷️ `{tag}`\n🏆 `{m.get('trophies', 0):,}`")
        if not joined and m.get("joined_at"):
            e.add_field(name="Info", value=f"Joined <t:{int(m['joined_at'])}:R>", inline=False)
        return e

    def diff_club(self, prev: dict, cur: dict) -> list:
        """Compare two snapshots and return the embeds to post."""
        embeds = []
        pm, cm = prev["members"], cur["members"]

        for tag in sorted(cm.keys() - pm.keys()):
            embeds.append(self._member_embed(cur, tag, cm[tag], True))
        for tag in sorted(pm.keys() - cm.keys()):
            embeds.append(self._member_embed(cur, tag, pm[tag], False))

        for tag in sorted(cm.keys() & pm.keys()):
            old, new = ROLE_RANK.get(pm[tag]["role"], 0), ROLE_RANK.get(cm[tag]["role"], 0)
            if old != new:
                verb = "promoted" if new > old else "demoted"
                embeds.append(self._log_embed(
                    cur, "Role updated", LOG_BLUE,
                    f"{self._player_name(tag, cm[tag]['name'])} ({cm[tag].get('trophies', 0):,} 🏆) "
                    f"was {verb} to `{ROLE_NAMES[cm[tag]['role']]}`."))

        if prev["name"] != cur["name"]:
            e = self._log_embed(cur, "Name updated", LOG_BLUE)
            e.add_field(name="Old", value=self._code(prev["name"]), inline=False)
            e.add_field(name="New", value=self._code(cur["name"]), inline=False)
            embeds.append(e)
        if prev["description"] != cur["description"]:
            e = self._log_embed(cur, "Description updated", LOG_BLUE)
            e.add_field(name="Old", value=self._code(prev["description"]), inline=False)
            e.add_field(name="New", value=self._code(cur["description"]), inline=False)
            embeds.append(e)
        if prev["requiredTrophies"] != cur["requiredTrophies"]:
            e = self._log_embed(cur, "Requirements updated", LOG_BLUE, "Required trophies have changed.")
            e.add_field(name="Required trophies",
                        value=f"🏆 `{prev['requiredTrophies']:,}` → `{cur['requiredTrophies']:,}`", inline=False)
            embeds.append(e)
        if prev["type"] != cur["type"]:
            e = self._log_embed(cur, "Club status updated", LOG_BLUE, "The club's join setting has changed.")
            e.add_field(name="Status",
                        value=f"`{CLUB_TYPE_NAMES.get(prev['type'], prev['type'] or '?')}` → "
                              f"`{CLUB_TYPE_NAMES.get(cur['type'], cur['type'] or '?')}`", inline=False)
            embeds.append(e)
        return embeds

    async def fetch_club_with_members(self, club_tag: str):
        club = await self.get_club(club_tag)
        items = club.get("members")
        if items is None:
            items = (await self._get(f"/clubs/{quote(club_tag, safe='')}/members")).get("items", [])
        return club, items

    async def sync_club_members_battles(self, club_tag: str, members: list[dict], max_age: Optional[float] = None) -> None:
        ctag = normalize_tag(club_tag)
        if not ctag or not members:
            return

        sem = asyncio.Semaphore(5)
        now_mono = time.monotonic()
        ttl = BATTLELOG_CACHE_SECONDS if max_age is None else max_age

        async def _sync_one(m: dict) -> None:
            m_tag = normalize_tag(str(m.get("tag", "")))
            if not m_tag:
                return
            await sync_club_membership(DB_PATH, m_tag, ctag)
            last_sync = self._battlelog_synced_at.get(m_tag, 0.0)
            if ttl > 0 and (now_mono - last_sync) < ttl:
                return
            async with sem:
                try:
                    items = await self.get_battlelog(m_tag)
                    await record_battles(DB_PATH, m_tag, items, fallback_club_tag=ctag)
                    self._battlelog_synced_at[m_tag] = time.monotonic()
                except BrawlAPIError as e:
                    if e.status in (401, 403, 429, 503):
                        raise
                    log.debug("Battlelog sync skipped for %s: %s", m_tag, e.message)

        await asyncio.gather(*(_sync_one(m) for m in members))

    async def process_club(self, club_tag: str, channel_id: int):
        club, items = await self.fetch_club_with_members(club_tag)
        prev = await self.load_snapshot(club_tag)
        if not items and prev and len(prev["members"]) > 2:
            log.warning("Club logs: empty member list for %s, skipping this cycle", club_tag)
            return

        if items:
            try:
                await self.sync_club_members_battles(club_tag, items)
            except BrawlAPIError as e:
                log.debug("Club battle sync error for %s: %s", club_tag, e.message)

        cur = self.make_snapshot(club, items, prev)

        if prev:  # first run only records a baseline, no logs
            embeds = self.diff_club(prev, cur)
            if embeds:
                channel = self.bot.get_channel(channel_id)
                if not channel:
                    log.warning("Club logs: channel %s not found for %s", channel_id, club_tag)
                for e in embeds if channel else []:
                    try:
                        await channel.send(embed=e)
                    except discord.HTTPException as ex:
                        log.warning("Club logs: couldn't send to %s: %s", channel_id, ex)
                    await asyncio.sleep(0.5)
        await self.save_snapshot(club_tag, cur)

    @tasks.loop(minutes=CLUB_LOG_INTERVAL_MINUTES)
    async def club_log_loop(self):
        for raw_tag, channel_id in CLUB_LOG_CHANNELS.items():
            tag = normalize_tag(raw_tag)
            if not tag or not channel_id:
                continue
            try:
                await self.process_club(tag, channel_id)
            except BrawlAPIError as e:
                log.warning("Club logs for %s failed: %s", tag, e.message)
                if e.status in (0, 403, 429, 503):
                    break
            except Exception:
                log.exception("Club logs for %s crashed", tag)
            await asyncio.sleep(1)

    @club_log_loop.before_loop
    async def _before_club_logs(self):
        await self.bot.wait_until_ready()

    async def sync_tag_battles(self, player_tag: str, club_tag: Optional[str]) -> dict:
        ptag = normalize_tag(player_tag)
        if not ptag:
            return await get_player_battle_stats(DB_PATH, "")
        ctag = normalize_tag(club_tag) if club_tag else None
        await sync_club_membership(DB_PATH, ptag, ctag)
        items = await self.get_battlelog(ptag)
        await record_battles(DB_PATH, ptag, items, fallback_club_tag=ctag)
        return await get_player_battle_stats(DB_PATH, ptag)

    async def get_battlelog(self, tag: str) -> list[dict]:
        try:
            data = await self._get(f"/players/{quote(tag, safe='')}/battlelog")
        except BrawlAPIError as e:
            if e.status == 404:
                return []
            raise
        items = data.get("items")
        return items if isinstance(items, list) else []

    async def sync_player_battles(self, player: dict) -> dict:
        ptag = normalize_tag(player.get("tag", ""))
        club_tag = normalize_tag(((player.get("club") or {}).get("tag")) or "") or None
        if not ptag:
            return await get_player_battle_stats(DB_PATH, "")
        await sync_club_membership(DB_PATH, ptag, club_tag)
        items = await self.get_battlelog(ptag)
        await record_battles(DB_PATH, ptag, items, fallback_club_tag=club_tag)
        return await get_player_battle_stats(DB_PATH, ptag)

    @app_commands.command(name="clublogtest", description="Admin: post sample club log messages to preview them")
    @app_commands.default_permissions(administrator=True)
    async def clublogtest(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        target = next(((normalize_tag(t), c) for t, c in CLUB_LOG_CHANNELS.items()
                       if c and normalize_tag(t)), None)
        if not target:
            return await interaction.followup.send(
                "No club log channel set. Fill in `CLUB_LOG_CHANNELS` at the top of brawl.py.", ephemeral=True)
        tag, channel_id = target
        channel = self.bot.get_channel(channel_id)
        if not channel:
            return await interaction.followup.send("I can't find that channel. Check the ID and my permissions.", ephemeral=True)
        try:
            club, items = await self.fetch_club_with_members(tag)
        except BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message}", ephemeral=True)

        cur = self.make_snapshot(club, items, None)
        prev = copy.deepcopy(cur)
        tags = sorted(cur["members"])
        if tags:
            prev["members"].pop(tags[0])  # -> looks like they just joined
        if len(tags) > 1:
            rt = tags[1]
            prev["members"][rt]["role"] = "senior" if cur["members"][rt]["role"] == "member" else "member"
        prev["members"]["#SAMPLE"] = {"name": "Sample Player", "role": "member",
                                      "trophies": 50000, "joined_at": int(time.time()) - 3 * 86400}
        prev["description"] = "Old description example"
        prev["requiredTrophies"] = cur["requiredTrophies"] + 5000
        prev["type"] = "closed" if cur["type"] != "closed" else "open"

        await channel.send("🧪 **Sample club logs** (test, not real events)")
        for e in self.diff_club(prev, cur):
            await channel.send(embed=e)
            await asyncio.sleep(0.5)
        await interaction.followup.send(f"✅ Posted samples in {channel.mention}.", ephemeral=True)

    # ---- sync ----------------------------------------------------------
    async def refresh_member(self, member: discord.Member, tag: str):
        player = await self.get_player(tag)
        await self.save_link(member.id, tag, player["name"])
        return await self.apply_roles(member, player)

    async def sync_all(self):
        guild = self.bot.get_guild(GUILD_ID)
        if not guild:
            return 0, 0
        ok = 0
        changes = []
        aborted = None
        targets = []
        for discord_id, tag in await self.all_links():
            member = guild.get_member(discord_id)
            if member:
                targets.append((member, tag))
        for member, tag in targets:
            try:
                added, removed = await self.refresh_member(member, tag)
                ok += 1
                if added or removed:
                    parts = []
                    if added:
                        parts.append("➕ " + ", ".join(added))
                    if removed:
                        parts.append("➖ " + ", ".join(removed))
                    changes.append(f"{member.mention}: " + " | ".join(parts))
            except BrawlAPIError as e:
                if e.status in (0, 403, 429, 503):  # systemic problem, stop this cycle
                    log.warning("Sync aborted: %s", e.message)
                    aborted = e.message
                    break
            except discord.HTTPException as e:
                log.warning("Role update failed for %s: %s", member, e)
            await asyncio.sleep(0.3)  # be gentle with the API

        # report what the automatic sync changed so you can see it working
        if changes:
            chunk = "🔄 **Auto-sync role changes**"
            for line in changes:
                if len(chunk) + len(line) + 1 > 1900:
                    await self.log(chunk, SYNC_LOG_CHANNEL_ID)
                    chunk = ""
                chunk += "\n" + line
            await self.log(chunk, SYNC_LOG_CHANNEL_ID)
        if aborted:
            await self.log(f"⚠️ Auto-sync stopped early: {aborted}", SYNC_LOG_CHANNEL_ID)
        return ok, len(targets) - ok

    def _sync_summary_embed(self, ok: int, fail: int) -> discord.Embed:
        return discord.Embed(
            description=f"## {DONE_EMOJI} Sync completed.\nSuccessfully synced Members: {ok}/{ok + fail}",
            color=discord.Color.from_str(LOG_BLUE),
            timestamp=discord.utils.utcnow(),
        )

    @tasks.loop(time=dt_time(hour=8, minute=0, tzinfo=timezone.utc))
    async def sync_loop(self):
        ok, fail = await self.sync_all()
        log.info("Brawl sync finished: %s ok, %s failed", ok, fail)

    @sync_loop.before_loop
    async def _before_sync(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.guild.id != GUILD_ID:
            return
        row = await self.get_link(member.id)
        if row:
            try:
                await self.refresh_member(member, row[0])
            except (BrawlAPIError, discord.HTTPException) as e:
                log.warning("Rejoin restore failed for %s: %s", member, e)

    # ---- slash commands ------------------------------------------------
    @app_commands.command(name="verifypanel", description="Admin: Post the Brawl Stars verification panel here")
    @app_commands.default_permissions(administrator=True)
    async def verifypanel(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="Verify info",
            description=(
                "**You can link your Discord Account with a BS Account to get exclusive Club Roles and trophy Roles.**\n\n"
                "➡️ Press **Verify** (or type `/verify`) and enter your player tag.\n\n"
                "➡️ Follow the steps shown to confirm the account is yours.\n\n"
                "Example tag: `#1234ABCD`\n\n"
                "I will automatically give you the Roles. If you need help do not hesitate to contact one from the staff.\n\n"
                "➡️ Later you can update your Roles with the command:"
                "```/update```\n"
                "➡️ Check all your linked accounts with:"
                "```/accounts```"
            ),
            color=discord.Color.from_str("#3B88C3"),
        )
        await interaction.response.send_message(embed=embed, view=VerifyPanelView(self))

    @app_commands.command(name="verify", description="Link your Brawl Stars account to get your roles")
    @app_commands.describe(tag="Your player tag, e.g. #2PP")
    async def verify(self, interaction: discord.Interaction, tag: str):
        await self.start_verification(interaction, tag)

    @app_commands.command(name="update", description="Re-check your Brawl Stars data and update your roles")
    async def update(self, interaction: discord.Interaction):
        await self.do_update(interaction)

    @app_commands.command(name="accounts", description="Show your linked Brawl Stars account")
    async def accounts(self, interaction: discord.Interaction):
        await self.show_accounts(interaction)

    async def do_update(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        row = await self.get_link(interaction.user.id)
        if not row:
            return await interaction.followup.send(
                "You haven't verified yet. Press **Verify** on the panel or use `/verify`.", ephemeral=True)
        try:
            added, removed = await self.refresh_member(interaction.user, row[0])
        except BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message}", ephemeral=True)
        except discord.Forbidden:
            return await interaction.followup.send("❌ I can't edit your roles (role order / permissions).", ephemeral=True)
        lines = [f"{DONE_EMOJI} {interaction.user.mention} **Done.**", "", "**Roles Added:**"]
        lines += [f"{ROLE_EMOJI} {r}" for r in added] or ["/"]
        lines += ["", "**Roles Removed:**"]
        lines += [f"{ROLE_EMOJI} {r}" for r in removed] or ["/"]
        embed = discord.Embed(description="\n".join(lines), color=discord.Color.from_str("#2ECC71"))
        await interaction.followup.send(embed=embed, ephemeral=True)

    async def show_accounts(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        row = await self.get_link(interaction.user.id)
        if not row:
            return await interaction.followup.send(
                "You don't have a linked account yet. Press **Verify** on the panel or use `/verify`.", ephemeral=True)
        try:
            p = await self.get_player(row[0])
        except BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message}", ephemeral=True)
        club = p.get("club") or {}
        embed = discord.Embed(title="Your linked account", color=discord.Color.from_str("#3B88C3"))
        embed.add_field(name="Name", value=p["name"])
        embed.add_field(name="Tag", value=p["tag"])
        embed.add_field(name="Trophies", value=f"{p.get('trophies', 0):,}")
        embed.add_field(name="Club", value=club.get("name", "No club"))
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="unlink", description="Unlink your Brawl Stars account and remove its roles")
    async def unlink(self, interaction: discord.Interaction):
        await self._unlink(interaction, interaction.user)

    @app_commands.command(name="profile", description="Show a Brawl Stars profile")
    @app_commands.describe(member="A verified member (defaults to you)", tag="...or any player tag")
    async def profile(self, interaction: discord.Interaction,
                      member: Optional[discord.Member] = None, tag: Optional[str] = None):
        await interaction.response.defer(thinking=True)
        if tag:
            ptag = normalize_tag(tag)
            if not ptag:
                return await self.send_error(interaction, "❌ Invalid player tag format.")
        else:
            row = await self.get_link((member or interaction.user).id)
            if not row:
                return await self.send_error(
                    interaction,
                    "You haven't verified an account yet! Use `/verify` or press Verify on the panel.")
            ptag = row[0]
        try:
            p = await self.get_player(ptag)
        except BrawlAPIError as e:
            return await self.send_error(interaction, f"❌ {e.message}")

        club = p.get("club") or {}
        embed = discord.Embed(title=f"{p['name']} ({p['tag']})", color=discord.Color.gold())
        embed.add_field(name="Trophies", value=f"{p.get('trophies', 0):,}")
        embed.add_field(name="Highest", value=f"{p.get('highestTrophies', 0):,}")
        embed.add_field(name="Club", value=club.get("name", "No club"))
        embed.add_field(name="3v3 wins", value=f"{p.get('3vs3Victories', 0):,}")
        embed.add_field(name="Solo wins", value=f"{p.get('soloVictories', 0):,}")
        embed.add_field(name="Duo wins", value=f"{p.get('duoVictories', 0):,}")
        embed.set_footer(text=f"Brawlers: {len(p.get('brawlers', []))}")
        await interaction.followup.send(embed=embed)

    @app_commands.command(name="whois", description="Show which player tag a member verified with")
    @app_commands.default_permissions(manage_roles=True)
    async def whois(self, interaction: discord.Interaction, member: discord.Member):
        row = await self.get_link(member.id)
        text = f"{member.mention} → **{row[1]}** ({row[0]})" if row else f"{member.mention} isn't verified."
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="forcelink", description="Admin: link a member to a tag without the name-code check")
    @app_commands.default_permissions(administrator=True)
    async def forcelink(self, interaction: discord.Interaction, member: discord.Member, tag: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        ptag = normalize_tag(tag)
        if not ptag:
            return await interaction.followup.send("Invalid player tag.", ephemeral=True)
        try:
            player = await self.get_player(ptag)
        except BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message}", ephemeral=True)
        if not await self.save_link(member.id, ptag, player["name"]):
            return await interaction.followup.send("That tag is linked to someone else. Use /forceunlink on them first.", ephemeral=True)
        try:
            await self.apply_roles(member, player)
        except discord.Forbidden:
            return await interaction.followup.send("Linked, but I can't edit their roles (role order).", ephemeral=True)
        await interaction.followup.send(f"✅ Linked {member.mention} to {player['name']} ({ptag}).", ephemeral=True)
        await self.log(f"🔗 {interaction.user} force-linked {member} to {ptag}.")

    @app_commands.command(name="forceunlink", description="Admin: unlink a member and remove their Brawl roles")
    @app_commands.default_permissions(administrator=True)
    async def forceunlink(self, interaction: discord.Interaction, member: discord.Member):
        await self._unlink(interaction, member)

    @app_commands.command(name="syncall", description="Admin: re-sync every linked member now")
    @app_commands.default_permissions(administrator=True)
    async def syncall(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True)
        ok, fail = await self.sync_all()
        await interaction.followup.send(embed=self._sync_summary_embed(ok, fail))

    @app_commands.command(name="emojilist", description="Admin: list this bot's application emojis (name + code)")
    @app_commands.default_permissions(administrator=True)
    async def emojilist(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not hasattr(self.bot, "fetch_application_emojis"):
            return await interaction.followup.send(
                "Your discord.py is too old for application emojis. Update it (2.5 or newer): "
                "`pip install -U discord.py`.", ephemeral=True)
        try:
            emojis = await self.bot.fetch_application_emojis()
        except discord.HTTPException as e:
            return await interaction.followup.send(f"❌ Couldn't load emojis: {e}", ephemeral=True)
        lines = [f"{e.name}\t{e}" for e in sorted(emojis, key=lambda e: e.name.lower())]
        file = discord.File(io.BytesIO("\n".join(lines).encode("utf-8")), filename="app_emojis.txt")
        await interaction.followup.send(f"Found **{len(emojis)}** application emojis.", file=file, ephemeral=True)

    @app_commands.command(name="rawplayer", description="Admin: dump the raw Brawl Stars API data for a player")
    @app_commands.describe(tag="Player tag", battlelog="Also include the recent battle log")
    @app_commands.default_permissions(administrator=True)
    async def rawplayer(self, interaction: discord.Interaction, tag: str, battlelog: bool = False):
        await interaction.response.defer(ephemeral=True, thinking=True)
        ptag = normalize_tag(tag)
        if not ptag:
            return await interaction.followup.send("Invalid player tag.", ephemeral=True)
        try:
            data = await self.get_player(ptag)
            if battlelog:
                data = {"player": data,
                        "battlelog": await self._get(f"/players/{quote(ptag, safe='')}/battlelog")}
        except BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message}", ephemeral=True)
        raw = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        file = discord.File(io.BytesIO(raw), filename="player.json")
        await interaction.followup.send(f"Raw API data for {ptag} ({len(raw) // 1024} KB).", file=file, ephemeral=True)

    async def _unlink(self, interaction: discord.Interaction, member: discord.Member):
        row = await self.get_link(member.id)
        if not row:
            return await interaction.response.send_message("No linked account found.", ephemeral=True)
        await self.delete_link(member.id)
        roles = [r for r in member.roles if r.id in self.managed_role_ids()]
        try:
            if roles:
                await member.remove_roles(*roles, reason="Brawl Stars unlink")
        except discord.Forbidden:
            pass
        await interaction.response.send_message(
            f"✅ Unlinked {member.mention} from {row[0]}.", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
        await self.log(f"🔓 {interaction.user} unlinked {member} ({row[0]}).")

    @app_commands.command(name="me", description="Show your Brawl Stars statistics and profile card")
    @app_commands.describe(tag="...or look up any specific player tag")
    async def me(self, interaction: discord.Interaction, tag: Optional[str] = None):
        await interaction.response.defer(thinking=True)
        
        # 1. Resolve player tag (provided or linked)
        if tag:
            ptag = normalize_tag(tag)
            if not ptag:
                return await interaction.followup.send("❌ Invalid player tag format.", ephemeral=True)
        else:
            row = await self.get_link(interaction.user.id)
            if not row:
                return await interaction.followup.send(
                    "You haven't verified an account yet! Use `/verify` or press Verify on the panel.", ephemeral=True
                )
            ptag = row[0]

        # 2. Fetch player data from API
        try:
            p = await self.get_player(ptag)
            try:
                battle_stats = await self.sync_player_battles(p)
            except BrawlAPIError:
                battle_stats = await get_player_battle_stats(DB_PATH, ptag)
        except BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message}")

        matches_played = int(battle_stats.get("battles_tracked") or 0)
        tracking_since = battle_stats.get("tracking_since")
        since_text = f"<t:{int(tracking_since)}:R>" if tracking_since else "`Not verified`"

        # 3. Fetch bot application emojis for mapping
        app_emojis = {}
        if hasattr(self.bot, "fetch_application_emojis"):
            try:
                for e in await self.bot.fetch_application_emojis():
                    app_emojis[e.name] = str(e)
            except discord.HTTPException:
                pass

        def get_emoji(name: str, fallback: str = "") -> str:
            return app_emojis.get(name, fallback)

        # 4. Extract player fields matching the layout
        name = p.get("name", "Unknown")
        trophies = p.get("trophies", 0)
        highest_trophies = p.get("highestTrophies", 0)
        total_prestige = p.get("totalPrestigeLevel", 0)
        exp_level = p.get("expLevel", 0)
        brawlers = p.get("brawlers", [])
        club = p.get("club") or {}
        fame_num = p.get("fame", 0)
        best_robo_time = p.get("bestRoboRumbleTime", 0)
        robo_rumble_tier = get_robo_rumble_difficulty(best_robo_time)
        cc = p.get("isQualifiedFromChampionshipChallenge", 0)

        clean_player_tag = p['tag'].lstrip('#')
        club_tag_raw = club.get('tag', '')
        clean_club_tag = club_tag_raw.lstrip('#')

        # Construct markdown links
        player_link = f"https://brawlify.com/stats/profile/{clean_player_tag}"
        club_link = f"https://brawlify.com/club/{clean_club_tag}" if clean_club_tag else None

        club_name_display = club.get('name', 'No Club')
        club_display_text = f"[{club_name_display}]({club_link})" if club_link else "No Club"

        # Wins
        v3v3 = p.get("3vs3Victories", 0)
        solo = p.get("soloVictories", 0)
        duo = p.get("duoVictories", 0)
        # Find the highest max win streak among all unlocked brawlers
        winstreak = max((b.get("maxWinStreak", 0) for b in brawlers), default=0)
        
        # Ranked Info
        ranked_rank_name = p.get("rankedRankName", "Unranked")
        ranked_elo = p.get("rankedElo", 0)
        highest_ranked_name = p.get("highestAllTimeRankedRankName", ranked_rank_name)
        highest_ranked_elo = p.get("highestAllTimeRankedElo", ranked_elo)
        current_ranked_sub_tier = ranked_rank_name.split()[-1] if len(ranked_rank_name.split()) > 1 else ""
        highest_ranked_sub_tier = highest_ranked_name.split()[-1] if len(highest_ranked_name.split()) > 1 else ""

        # Calculate Brawler totals & max stats
        unlocked_brawlers = len(brawlers)
        power_11_brawlers = sum(1 for b in brawlers if b.get("power") == 11)
        gadgets_unlocked = sum(len(b.get("gadgets", [])) for b in brawlers)
        star_powers_unlocked = sum(len(b.get("starPowers", [])) for b in brawlers)
        gears_unlocked = sum(len(b.get("gears", [])) for b in brawlers)
        hyper_unlocked = sum(len(b.get("hyperCharges", [])) for b in brawlers)

        buffies_unlocked = 0
        brawlers_with_buffies = 0
        for b in brawlers:
            buffies_data = b.get("buffies")
            if buffies_data and isinstance(buffies_data, dict):
                # Check if any value in the dictionary is True
                if any(v is True for v in buffies_data.values()):
                    brawlers_with_buffies += 1
                    buffies_unlocked += sum(1 for v in buffies_data.values() if v is True)

        avg_trophies = round(trophies / unlocked_brawlers) if unlocked_brawlers > 0 else 0
        
        total_gadgets = len(brawlers) * 2
        total_star_powers = len(brawlers) * 2
        total_gears = len(brawlers) * 6
        total_hypercharges = len(brawlers)
        total_buffies_available = 33 * 3

        coins_needed, pp_needed = calculate_costs_to_max(brawlers)
        coins_needed += (total_buffies_available - buffies_unlocked) * 1000
        pp_needed += (total_buffies_available - buffies_unlocked) * 2000

        # Emojis mapping from your app_emojis.txt
        club_ico = get_emoji("club", "🛡️")
        trophy_ico = get_emoji("icon_trophy", "🏆")
        st_ico = get_emoji("st", "⭐")
        last_season_ico = get_emoji("last_season", "📅")
        prestige_ico = get_emoji("icon_prestige", "💎")
        solo_ico = get_emoji("showdown", "👤") # fallback or icon
        duo_ico = get_emoji("trioShowdown", "👥")
        v3v3_ico = get_emoji("3v3", "⚔️")
        winstreak_ico = get_emoji("winstreak", "🔥")
        ranked_ico = get_emoji("icon_ranked_front", "🎖️")
        best_ranked_ico = get_emoji("best_ranked", "🏅")
        current_ranked_ico = get_ranked_emoji(ranked_rank_name, get_emoji)
        highest_ranked_ico = get_ranked_emoji(highest_ranked_name, get_emoji)
        records_ico = get_emoji("icon_records", "📜")
        brawlers_ico = get_emoji("brawlers", "🛡️")
        power11_ico = get_emoji("pw11", "💪")
        gadget_ico = get_emoji("gadget", "⚙️")
        sp_ico = get_emoji("sp", "⭐")
        gear_ico = get_emoji("gear_base_empty", "🛡️")
        hyper_ico = get_emoji("hyper", "💜")
        buffie_ico = get_emoji("buffie", "🟣")
        coins_ico = get_emoji("icon_coin_stack", "🪙")
        power_points_ico = get_emoji("icon_powerpoints_stack", "🔹")
        fame_name = fame_emoji_name(p.get("fameTierName"))
        fame_ico = get_emoji(fame_name, "") if fame_name else ""
        account_created_ico = get_emoji("account_created", "🌐")
        level_ico = get_emoji("level", "📈")
        title_ico = get_emoji("title", "🏷️")
        robo_rumble_ico = get_emoji("roboRumble", "🤖")
        cc_ico = get_emoji("cc", "🏆")
        yes_ico = get_emoji("yes", "✅")
        no_ico = get_emoji("no", "❌")

        # Constructing the exact block text layout
        lines = [
            f"**[{name} ({p['tag']})]({player_link})**",
            "",
            "**Club**",
            f"> {club_ico} {club_display_text}",
            "",
            "**Matches played**",
            f"> `{matches_played:,}` Since {since_text}",
            "",
            "**Trophies**",
            f"> {trophy_ico} `{trophies:,}/{highest_trophies:,}` **Average** {trophy_ico} `{avg_trophies}`",
            "",
            "**Trophy Progression**",
            f"> **Today** `{fmt_delta(battle_stats['trophies_today'])}`  **Week** `{fmt_delta(battle_stats['trophies_week'])}`  **Season** `{fmt_delta(battle_stats['trophies_season'])}`",
            f"> {last_season_ico} `{fmt_delta(battle_stats['trophies_last_season'])}`",
            "",
            "**Total Prestige**",
            f"> {prestige_ico} `{total_prestige}`",
            "",
            # "**Records**",
            # f"> {records_ico} {brawlers_ico} `(29,700)`",
            # "",
            "**Wins**",
            f"> {solo_ico} `{solo:,}`  {duo_ico} `{duo:,}`  {v3v3_ico} `{v3v3:,}`",
            f"> {winstreak_ico} `{winstreak}`",
            "",
            "**Ranked**",
            f"> {ranked_ico} {current_ranked_ico} `{current_ranked_sub_tier}` | **Elo** `{ranked_elo}`",
            f"> {best_ranked_ico} {highest_ranked_ico} `{highest_ranked_sub_tier}` | **Elo** `{highest_ranked_elo}`",
            "",
            "**Brawlers**",
            f"> {brawlers_ico} `{unlocked_brawlers}/{len(brawlers)}`  {power11_ico} `{power_11_brawlers}`",
            f"> {sp_ico} `{star_powers_unlocked}/{total_star_powers}`  {gadget_ico} `{gadgets_unlocked}/{total_gadgets}`",
            f"> {gear_ico} `{gears_unlocked}/{total_gears}`  {hyper_ico} `{hyper_unlocked}/{total_hypercharges}`",
            f"> {buffie_ico} `{buffies_unlocked}/{total_buffies_available}`",
            f"> **Costs to Max** {coins_ico} `{coins_needed:,}`  {power_points_ico} `{pp_needed:,}`",
            "||*Costs exclude Gears (if Brawler unlocked).*||",
            "",
            "**Other Stats**",
            f"> {fame_ico} `{fame_num:,}`",
            # f"> {account_created_ico} `2017`",
            f"> {level_ico} `{exp_level}`",
            # f"> {title_ico} `207,976`",
            f"> {robo_rumble_ico} `{robo_rumble_tier}`",
            f"> {cc_ico} {yes_ico if cc else no_ico}"
        ]

        # Embed build with clean side stripe (dark theme color matching screenshot)
        embed = discord.Embed(
            description="\n".join(lines),
            color=discord.Color.from_str("#2B2D31")
        )

        # Thumbnail profile icon from Brawlify CDN
        icon_id = (p.get("icon") or {}).get("id")
        if icon_id:
            embed.set_thumbnail(url=f"https://cdn.brawlify.com/profile-icons/regular/{icon_id}.png")

        from card import build_card_bytes
        badge_id = None
        club_tag = (p.get("club") or {}).get("tag")
        if club_tag:
            try:
                badge_id = (await self.get_club(club_tag)).get("badgeId")
            except Exception:
                pass

        try:
            data = await build_card_bytes(p, club_badge_id=badge_id, battle_stats=battle_stats)
        except Exception:
            log.exception("Profile card render failed")
            data = None

        if data:
            embed.set_image(url="attachment://profile_card.png")

        for attempt in range(3):
            try:
                if data:
                    await interaction.followup.send(
                        embed=embed,
                        file=discord.File(io.BytesIO(data), filename="profile_card.png"))
                else:
                    await interaction.followup.send(embed=embed)
                break
            except aiohttp.ClientOSError:   # broken pipe / connection reset
                if attempt == 2:
                    raise
                await asyncio.sleep(1)

    @app_commands.command(name="club", description="Show Brawl Stars club statistics")
    @app_commands.describe(tag="Club tag, e.g. #2VGVVR9C (defaults to your verified club)")
    async def club(self, interaction: discord.Interaction, tag: Optional[str] = None):
        await interaction.response.defer(thinking=True)

        # 1. Resolve club tag (explicit tag -> linked player's club -> default club)
        if tag:
            ctag = normalize_tag(tag)
            if not ctag:
                return await self.send_error(interaction, "❌ Invalid club tag format.")
        else:
            row = await self.get_link(interaction.user.id)
            club_tag = None
            if row:
                try:
                    player = await self.get_player(row[0])
                    club_tag = ((player.get("club") or {}).get("tag") or "").upper() or None
                except BrawlAPIError:
                    club_tag = None
            if not club_tag and self.clubs:
                club_tag = next(iter(self.clubs.keys()))
            if not club_tag:
                return await self.send_error(
                    interaction,
                    "No club tag provided and you aren't in a linked/configured club. Pass a `tag` like `#2VGVVR9C`."
                )
            ctag = club_tag

        # 2. Fetch club details + member list and sync battlelogs for all members (with TTL cache)
        try:
            club, members = await self.fetch_club_with_members(ctag)
            member_count = len(members)
            await self.sync_club_members_battles(ctag, members)
            club_battle_stats = await get_club_battle_stats(DB_PATH, ctag, member_count=member_count)
        except BrawlAPIError as e:
            return await self.send_error(interaction, f"❌ {e.message}")

        # 3. Fetch application emojis
        app_emojis = {}
        if hasattr(self.bot, "fetch_application_emojis"):
            try:
                for e in await self.bot.fetch_application_emojis():
                    app_emojis[e.name] = str(e)
            except discord.HTTPException:
                pass

        def get_emoji(name: str, fallback: str = "") -> str:
            return app_emojis.get(name, fallback)

        # 4. Compute club stats
        club_name = club.get("name", "Unknown Club")
        clean_club_tag = ctag.lstrip("#")
        club_link = f"https://brawlify.com/club/{clean_club_tag}"

        trophies = club.get("trophies", 0)
        member_count = len(members)
        avg_trophies = round(trophies / member_count) if member_count > 0 else 0

        member_trophies = [m.get("trophies", 0) for m in members if isinstance(m.get("trophies"), (int, float))]
        min_trophies = min(member_trophies) if member_trophies else 0
        max_trophies = max(member_trophies) if member_trophies else 0

        pres = next((m for m in members if str(m.get("role", "")).lower() == "president"), None)
        if pres:
            pres_name = discord.utils.escape_markdown(str(pres.get("name", "?"))).replace("[", "\\[").replace("]", "\\]")
            pres_tag = normalize_tag(str(pres.get("tag", "")))
            if pres_tag:
                president_display = f"[{pres_name}](https://brawlify.com/stats/profile/{pres_tag.lstrip('#')})"
            else:
                president_display = f"**{pres_name}**"
        else:
            president_display = "Unknown"
            
        vp_count = sum(1 for m in members if str(m.get("role", "")).lower() == "vicepresident")
        senior_count = sum(1 for m in members if str(m.get("role", "")).lower() == "senior")

        req_trophies = club.get("requiredTrophies", 0)
        club_type = CLUB_TYPE_NAMES.get(club.get("type", ""), club.get("type") or "Unknown")

        import textwrap

        def _wrapped_code_block(text: str, width: int = 34, max_chars: int = 800) -> str:
            cleaned = (text or "No description.").replace("```", "'" * 3)[:max_chars]
            wrapped_lines = []
            for line in cleaned.splitlines() or [""]:
                wrapped_lines.extend(textwrap.wrap(line, width=width, break_long_words=True, break_on_hyphens=False) or [""])
            return "```\n" + "\n".join(wrapped_lines) + "\n```"

        desc_block = _wrapped_code_block(club.get("description", ""), width=34)

        # Emoji names
        club_trophies_ico = get_emoji("clubTrophies", "🏆")
        trophy_ico = get_emoji("icon_trophy", "🏆")
        required_trophies_ico = get_emoji("requiredTrophies", "🏆")
        club_type_ico = get_emoji("type", "🔒")
        location_ico = get_emoji("location", "🏙️")
        members_ico = get_emoji("members", "👥")
        vp_ico = get_emoji("vicePresidents", "⭐")
        senior_ico = get_emoji("seniors", "🔰")
        matches_played_ico = get_emoji("matchesPlayed", "🎮")

        lines = [
            f"**[{club_name} ({ctag})]({club_link})**",
            "",
            "**Trophies**",
            f"> {club_trophies_ico} `{trophies:,}` **Average** {trophy_ico} `{avg_trophies:,}`",
            "",
            "**Trophy Range**",
            f"> {trophy_ico} `{min_trophies:,}` - `{max_trophies:,}`",
            "",
            "**President**",
            f"> {president_display}",
            "",
            "**Required Trophies**",
            f"> {required_trophies_ico} `{req_trophies:,}`",
            "",
            "**Type**",
            f"> {club_type_ico} `{club_type}` {location_ico} 🇺🇸",
            "",
            "**Members**",
            f"> {members_ico} `{member_count}/30`",
            f"> {vp_ico} **Vice-Presidents** `{vp_count}`",
            f"> {senior_ico} **Seniors** `{senior_count}`",
            "",
            "**Average Matches played**",
            f"> {matches_played_ico} **T** `{club_battle_stats['avg_matches_today']:.1f}` |** W** `{club_battle_stats['avg_matches_week']:.1f}` |** S** `{club_battle_stats['avg_matches_season']:.1f}`",
            "",
            "**Trophy Progression**",
            f"> **Today** `{fmt_delta(club_battle_stats['trophies_today'])}` **Week** `{fmt_delta(club_battle_stats['trophies_week'])}` **Season** `{fmt_delta(club_battle_stats['trophies_season'])}`",
            "",
            "**Description**",
            desc_block,
        ]

        embed = discord.Embed(
            description="\n".join(lines),
            color=discord.Color.from_str("#2B2D31"),
        )
        embed.set_footer(text="T = Today | W = Week | S = Season")

        raw_badge_id = club.get("badgeId")
        if raw_badge_id:
            badge_id = int(raw_badge_id) & 0xFFFFFFFF
            if badge_id:
                embed.set_thumbnail(url=f"https://cdn.brawlify.com/club-badges/regular/{badge_id}.png")

        from club_card import build_club_card_bytes

        card_bytes = await build_club_card_bytes(self, club, members)
        if card_bytes:
            embed.set_image(url="attachment://club_card.png")

        for attempt in range(3):
            try:
                if card_bytes:
                    await interaction.followup.send(
                        embed=embed,
                        file=discord.File(io.BytesIO(card_bytes), filename="club_card.png"),
                    )
                else:
                    await interaction.followup.send(embed=embed)
                break
            except discord.HTTPException as e:
                if "thumbnail" in str(e).lower() and embed.thumbnail:
                    embed.set_thumbnail(url=discord.Embed.Empty)
                    continue
                raise
            except aiohttp.ClientOSError:
                if attempt == 2:
                    raise
                await asyncio.sleep(1)

    async def send_error(self, interaction: discord.Interaction, message: str):
        """Send a message only the command user can see, even after a public defer()."""
        try:
            if interaction.response.is_done():
                try:
                    await interaction.delete_original_response()
                except discord.HTTPException:
                    pass
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass


async def setup(bot: commands.Bot):
    token = os.getenv("BRAWL_API_TOKEN")
    if not token:
        print("⚠️ BRAWL_API_TOKEN not set - Brawl Stars verification NOT loaded.")
        return
    cog = BrawlCog(bot, token)
    await bot.add_cog(cog)
    bot.add_view(VerifyPanelView(cog))
    bot.add_view(ApprovalView(cog))
    await bot.load_extension("card")
    await bot.load_extension("club_card")