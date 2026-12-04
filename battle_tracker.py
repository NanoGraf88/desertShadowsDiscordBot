from datetime import datetime, time, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import tursodb as aiosqlite

LOCAL_TZ = ZoneInfo("America/New_York")


def normalize_tag(tag: Optional[str]) -> str:
    if not tag:
        return ""
    t = tag.strip().upper().replace("O", "0") if False else tag.strip().upper()
    return t if t.startswith("#") else f"#{t}"


def parse_battle_time_epoch(battle_time: str) -> int:
    # Brawl Stars format: e.g. '20261203T181500.000Z'
    dt = datetime.strptime(battle_time, "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def get_battle_windows(now_utc: Optional[datetime] = None) -> dict[str, int]:
    now_utc = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_local = now_utc.astimezone(LOCAL_TZ)

    # Today: 00:00:00 in America/New_York
    today_local_start = datetime.combine(now_local.date(), time.min, tzinfo=LOCAL_TZ)

    # Week: most recent Sunday 00:00:00 in America/New_York (Mon=0 .. Sun=6)
    days_since_sunday = (now_local.weekday() + 1) % 7
    week_local_start = datetime.combine(
        now_local.date() - timedelta(days=days_since_sunday),
        time.min,
        tzinfo=LOCAL_TZ,
    )

    # Season: Brawl Stars runs on UTC; 1st of month at 08:00 UTC
    season_start = now_utc.replace(day=1, hour=8, minute=0, second=0, microsecond=0)
    if now_utc < season_start:
        prev_day = now_utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
        season_start = prev_day.replace(day=1, hour=8, minute=0, second=0, microsecond=0)

    # Previous season: 1st of the month prior to season_start at 08:00 UTC
    day_before_season = season_start - timedelta(days=1)
    prev_season_start = day_before_season.replace(day=1, hour=8, minute=0, second=0, microsecond=0)

    return {
        "today_start": int(today_local_start.astimezone(timezone.utc).timestamp()),
        "week_start": int(week_local_start.astimezone(timezone.utc).timestamp()),
        "season_start": int(season_start.timestamp()),
        "last_season_start": int(prev_season_start.timestamp()),
        "last_season_end": int(season_start.timestamp()),
    }


def is_battle_win(mode: Optional[str], result: Optional[str], rank: Optional[int]) -> bool:
    m = (mode or "").lower()
    if m == "soloshowdown":
        return rank is not None and rank <= 4
    if m in ("duoshowdown", "trioshowdown"):
        return rank is not None and rank <= 2
    # 3v3 and other trophy modes: draws and defeats count as non-win
    return (result or "").lower() == "victory"


async def init_battle_tables(db_path: str) -> None:
    statements = [
        """
        CREATE TABLE IF NOT EXISTS battles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_tag TEXT NOT NULL,
            club_tag TEXT,
            battle_time TEXT NOT NULL,
            battle_epoch INTEGER NOT NULL,
            mode TEXT,
            battle_type TEXT,
            result TEXT,
            rank INTEGER,
            trophy_change INTEGER NOT NULL,
            brawler_id INTEGER,
            created_at INTEGER NOT NULL,
            UNIQUE(player_tag, battle_time, brawler_id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_battles_player_time ON battles (player_tag, battle_time)",
        "CREATE INDEX IF NOT EXISTS idx_battles_club_epoch ON battles (club_tag, battle_epoch)",
        """
        CREATE TABLE IF NOT EXISTS club_memberships (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_tag TEXT NOT NULL,
            club_tag TEXT NOT NULL,
            joined_epoch INTEGER NOT NULL,
            left_epoch INTEGER
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_memberships_club_player ON club_memberships (club_tag, player_tag, joined_epoch)",
    ]
    async with aiosqlite.connect(db_path) as db:
        for sql in statements:
            await db.execute(sql)
        await db.commit()


async def sync_club_membership(
    db_path: str,
    player_tag: str,
    current_club_tag: Optional[str],
    now_epoch: Optional[int] = None,
) -> None:
    ptag = normalize_tag(player_tag)
    ctag = normalize_tag(current_club_tag) if current_club_tag else None
    ts = now_epoch if now_epoch is not None else int(datetime.now(timezone.utc).timestamp())

    async with aiosqlite.connect(db_path) as db:
        async with db.execute(
            "SELECT id, club_tag FROM club_memberships WHERE player_tag = ? AND left_epoch IS NULL ORDER BY id DESC LIMIT 1",
            (ptag,),
        ) as cur:
            active = await cur.fetchone()

        if active:
            active_id, active_club = active[0], active[1]
            if active_club == ctag:
                return
            await db.execute(
                "UPDATE club_memberships SET left_epoch = ? WHERE id = ?",
                (ts, active_id),
            )

        if ctag:
            await db.execute(
                "INSERT INTO club_memberships (player_tag, club_tag, joined_epoch, left_epoch) VALUES (?, ?, ?, NULL)",
                (ptag, ctag, ts),
            )

        await db.commit()


async def _resolve_club_at_epoch(db, player_tag: str, battle_epoch: int, fallback_club: Optional[str]) -> Optional[str]:
    async with db.execute(
        """
        SELECT club_tag
        FROM club_memberships
        WHERE player_tag = ?
          AND joined_epoch <= ?
          AND (left_epoch IS NULL OR ? < left_epoch)
        ORDER BY joined_epoch DESC
        LIMIT 1
        """,
        (player_tag, battle_epoch, battle_epoch),
    ) as cur:
        row = await cur.fetchone()
    if row and row[0]:
        return row[0]
    return normalize_tag(fallback_club) if fallback_club else None


async def record_battles(
    db_path: str,
    player_tag: str,
    battlelog_items: list[dict[str, Any]],
    fallback_club_tag: Optional[str] = None,
) -> int:
    """Insert trophy-bearing battles from Brawl Stars battlelog; returns inserted count."""
    ptag = normalize_tag(player_tag)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    inserted = 0

    async with aiosqlite.connect(db_path) as db:
        for item in battlelog_items or []:
            battle_time = item.get("battleTime")
            battle = item.get("battle") or {}
            if not battle_time or not battle:
                continue

            battle_type = battle.get("type")
            if (battle_type or "").lower() == "friendly":
                continue

            trophy_change = battle.get("trophyChange")
            # Only count battles that gain or lose trophies
            if trophy_change is None or int(trophy_change) == 0:
                continue

            event = item.get("event") or {}
            mode = event.get("mode") or battle.get("mode")
            result = battle.get("result")
            rank = battle.get("rank")

            # Extract the brawler used by this player
            brawler_id: Optional[int] = None
            teams = battle.get("teams")
            players = battle.get("players")
            if isinstance(teams, list):
                for team in teams:
                    if not isinstance(team, list):
                        continue
                    for p in team:
                        if isinstance(p, dict) and normalize_tag(p.get("tag")) == ptag:
                            b = p.get("brawler") or {}
                            brawler_id = b.get("id")
                            break
            elif isinstance(players, list):
                for p in players:
                    if isinstance(p, dict) and normalize_tag(p.get("tag")) == ptag:
                        b = p.get("brawler") or {}
                        brawler_id = b.get("id")
                        break

            try:
                epoch = parse_battle_time_epoch(battle_time)
            except ValueError:
                continue

            club_tag = await _resolve_club_at_epoch(db, ptag, epoch, fallback_club_tag)

            try:
                cur = await db.execute(
                    """
                    INSERT OR IGNORE INTO battles (
                        player_tag, club_tag, battle_time, battle_epoch,
                        mode, battle_type, result, rank, trophy_change,
                        brawler_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ptag,
                        club_tag,
                        battle_time,
                        epoch,
                        mode,
                        battle_type,
                        result,
                        int(rank) if rank is not None else None,
                        int(trophy_change),
                        int(brawler_id) if brawler_id is not None else None,
                        now_ts,
                    ),
                )
                if getattr(cur, "rowcount", 1) != 0:
                    inserted += 1
            except aiosqlite.IntegrityError:
                pass

        await db.commit()

    return inserted


async def get_player_battle_stats(
    db_path: str,
    player_tag: str,
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    ptag = normalize_tag(player_tag)
    windows = get_battle_windows(now_utc)

    async with aiosqlite.connect(db_path) as db:
        async with db.execute(
            """
            SELECT mode, result, rank, trophy_change, battle_epoch
            FROM battles
            WHERE player_tag = ?
              AND COALESCE(battle_type, '') != 'friendly'
              AND trophy_change != 0
            """,
            (ptag,),
        ) as cur:
            rows = await cur.fetchall()

        async with db.execute(
            "SELECT linked_at FROM links WHERE player_tag = ? LIMIT 1",
            (ptag,),
        ) as cur:
            link_row = await cur.fetchone()

    tracking_since = int(link_row[0]) if link_row and link_row[0] is not None else None
    battles_tracked = len(rows)
    wins = 0
    trophies_today = 0
    trophies_week = 0
    trophies_season = 0
    trophies_last_season = 0

    t_start = windows["today_start"]
    w_start = windows["week_start"]
    s_start = windows["season_start"]
    ls_start = windows["last_season_start"]
    ls_end = windows["last_season_end"]

    for mode, result, rank, trophy_change, epoch in rows:
        if is_battle_win(mode, result, rank):
            wins += 1
        delta = int(trophy_change or 0)
        ep = int(epoch or 0)
        if ep >= t_start:
            trophies_today += delta
        if ep >= w_start:
            trophies_week += delta
        if ep >= s_start:
            trophies_season += delta
        if ls_start <= ep < ls_end:
            trophies_last_season += delta

    win_rate = (wins / battles_tracked * 100.0) if battles_tracked > 0 else 0.0

    return {
        "battles_tracked": battles_tracked,
        "wins": wins,
        "win_rate": win_rate,
        "trophies_today": trophies_today,
        "trophies_week": trophies_week,
        "trophies_season": trophies_season,
        "trophies_last_season": trophies_last_season,
        "tracking_since": tracking_since,
    }


async def get_club_battle_stats(
    db_path: str,
    club_tag: str,
    member_count: int,
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    ctag = normalize_tag(club_tag)
    windows = get_battle_windows(now_utc)

    t_start = windows["today_start"]
    w_start = windows["week_start"]
    s_start = windows["season_start"]

    async with aiosqlite.connect(db_path) as db:
        async with db.execute(
            """
            SELECT battle_epoch, trophy_change
            FROM battles
            WHERE club_tag = ?
              AND COALESCE(battle_type, '') != 'friendly'
              AND trophy_change != 0
            """,
            (ctag,),
        ) as cur:
            rows = await cur.fetchall()

    matches_today = 0
    matches_week = 0
    matches_season = 0
    trophies_today = 0
    trophies_week = 0
    trophies_season = 0

    for epoch, trophy_change in rows:
        ep = int(epoch or 0)
        delta = int(trophy_change or 0)
        if ep >= t_start:
            matches_today += 1
            trophies_today += delta
        if ep >= w_start:
            matches_week += 1
            trophies_week += delta
        if ep >= s_start:
            matches_season += 1
            trophies_season += delta

    denom = max(int(member_count or 0), 1)

    return {
        "avg_matches_today": round(matches_today / denom, 1),
        "avg_matches_week": round(matches_week / denom, 1),
        "avg_matches_season": round(matches_season / denom, 1),
        "trophies_today": trophies_today,
        "trophies_week": trophies_week,
        "trophies_season": trophies_season,
    }