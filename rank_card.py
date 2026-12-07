import asyncio
import io
import logging
import math
from typing import Optional

from PIL import Image, ImageDraw, ImageOps

import card
from brawler_card import (
    BOTTOM_PAD,
    GRID_COLS,
    MARGIN_X,
    TILE_GAP_X,
    TILE_GAP_Y,
    TILE_H,
    TILE_W,
    TOP_BAR_H,
    PORTRAIT_GRID_COLS,
    PORTRAIT_TOP_BAR_H,
    _count_prestiges,
    _draw_icon_pill,
    _get_fame_icon,
    _get_prestige_icon,
    _get_random_lobby_bg,
    _paste_small,
)

log = logging.getLogger("rank_card")

PRESTIGE_BG_COLORS: dict[int, tuple[int, int, int, int]] = {
    0: (155, 65, 46, 210),
    1: (248, 136, 24, 215),
    2: (162, 158, 211, 220),
    3: (249, 177, 12, 225),
    4: (37, 10, 89, 230),
    5: (104, 5, 46, 235),
    6: (76, 51, 7, 240),
}
PRESTIGE_6_TO_13_COLOR: tuple[int, int, int, int] = (76, 51, 7, 240)
DEFAULT_PRESTIGE_COLOR: tuple[int, int, int, int] = (76, 51, 7, 240)


def _brawler_trophies(b: dict) -> int:
    try:
        return int(b.get("trophies") or 0)
    except (TypeError, ValueError):
        return 0


def _brawler_prestige_level(b: dict) -> int:
    for key in ("prestigeLevel", "prestige_level", "prestiges", "prestige"):
        val = b.get(key)
        if val is None or val == "":
            continue
        if isinstance(val, (list, tuple, set, dict)):
            return max(0, len(val))
        try:
            return max(0, int(val))
        except (TypeError, ValueError):
            pass
    return 0


def _brawler_bg_index(b: dict) -> int:
    prestige_level = _brawler_prestige_level(b)
    if prestige_level >= 1:
        return 3 + prestige_level  # prestigeLevel 1 -> 4, 2 -> 5, 3 -> 6, ...

    trophies = _brawler_trophies(b)
    if trophies < 250:
        return 0
    if trophies < 500:
        return 1
    if trophies < 750:
        return 2
    return 3


def _prestige_bg_rgba(b: dict) -> tuple[int, int, int, int]:
    idx = _brawler_bg_index(b)
    if 6 <= idx <= 13:
        return PRESTIGE_6_TO_13_COLOR
    return PRESTIGE_BG_COLORS.get(idx, DEFAULT_PRESTIGE_COLOR)


def _draw_rank_tile(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    b: dict,
    portrait: Optional[Image.Image],
    prestige_img: Optional[Image.Image],
) -> None:
    tier = _brawler_bg_index(b)
    bg_rgba = _prestige_bg_rgba(b)

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    o_draw = ImageDraw.Draw(overlay)
    o_draw.rounded_rectangle(
        (0, 0, w - 1, h - 1),
        fill=bg_rgba,
        outline=(12, 12, 16, 255),
        width=2,
    )
    canvas.alpha_composite(overlay, (x, y))

    badge_size = 26
    rank_sz = 56
    rank_x = x + w - rank_sz - 6
    rank_y = y + (h - rank_sz) // 2

    # 1. Full-height portrait on the left (same logic as brawler_card.py)
    portrait_h = max(24, h - 4)
    px = x + 2
    py = y + (h - portrait_h) // 2

    if portrait:
        src = portrait.convert("RGBA")
        bbox = src.getbbox()
        if bbox:
            src = src.crop(bbox)

        scale = portrait_h / max(1, src.height)
        target_w = max(1, int(round(src.width * scale)))
        max_tile_w = max(24, w - 4)
        if target_w > max_tile_w:
            target_w = max_tile_w

        fitted_portrait = src.resize((target_w, portrait_h), Image.LANCZOS)
        canvas.alpha_composite(fitted_portrait, (px, py))
    else:
        card.text(
            draw,
            (px + min(portrait_h, w - 6) // 2, y + h // 2),
            (b.get("name") or "?")[:6],
            11,
            anchor="mm",
            stroke=2,
        )

    # 2. Hypercharge icon (top-left)
    has_hc = bool(b.get("hyperCharges"))
    hc_x = x + 2
    hc_y = y + 2
    hc_icon = card.get_icon("hypercharge", badge_size)
    if hc_icon:
        _paste_small(
            canvas,
            hc_icon,
            (hc_x, hc_y, hc_x + badge_size, hc_y + badge_size),
            has_hc,
            unowned_alpha=0.25,
        )

    # 3. Power level icon with centered number (bottom-left)
    power = int(b.get("power") or 1)
    pwr_str = str(power)
    pwr_size = 26
    pwr_x = x + 2
    pwr_y = y + h - badge_size - 2
    pwr_icon = card.get_icon("powerlevel", pwr_size)
    if pwr_icon:
        canvas.alpha_composite(pwr_icon, (pwr_x, pwr_y))

    pwr_font = card.get_font(13)
    bbox = pwr_font.getbbox(pwr_str, stroke_width=1)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    center_x = pwr_x + pwr_size // 2 - 1
    center_y = pwr_y + pwr_size // 2
    draw_x = int(round(center_x - text_w / 2 - bbox[0]))
    draw_y = int(round(center_y - text_h / 2 - bbox[1]))
    card.text(draw, (draw_x, draw_y), pwr_str, 13, anchor="lt", stroke=1)

    # 4. Prestige / rank icon on the right from prestiges/brawlers/{bid}/{tier}.png
    if prestige_img:
        fitted_rank = ImageOps.contain(prestige_img.convert("RGBA"), (rank_sz, rank_sz), Image.LANCZOS)
        canvas.alpha_composite(
            fitted_rank,
            (rank_x + (rank_sz - fitted_rank.width) // 2, rank_y + (rank_sz - fitted_rank.height) // 2),
        )
    else:
        card.text(draw, (rank_x + rank_sz // 2, y + h // 2), str(tier), 18, anchor="mm", stroke=2)


def render_rank_grid_sync(
    p: dict,
    images: dict,
    battle_stats: Optional[dict] = None,
) -> bytes:
    W = 2 * MARGIN_X + GRID_COLS * TILE_W + (GRID_COLS - 1) * TILE_GAP_X
    brawlers = list(p.get("brawlers") or [])
    brawlers.sort(
        key=lambda b: (
            -_brawler_bg_index(b),
            -int(b.get("trophies") or 0),
            b.get("name") or "",
        )
    )

    rows = max(1, math.ceil(len(brawlers) / GRID_COLS))
    H = TOP_BAR_H + rows * TILE_H + max(0, rows - 1) * TILE_GAP_Y + BOTTOM_PAD
    size = (W, H)

    bg = _get_random_lobby_bg(W, H)
    canvas = bg if bg is not None else Image.new("RGBA", size, (18, 16, 28, 255))
    draw = ImageDraw.Draw(canvas)

    # 1. Larger player profile icon + tag on far left
    pi = images.get("profile")
    icon_box_x = MARGIN_X + 10
    icon_y = 10
    profile_sz = 112
    if pi:
        canvas.alpha_composite(
            pi.resize((profile_sz, profile_sz), Image.LANCZOS),
            (icon_box_x, icon_y),
        )

    tag_y = icon_y + profile_sz - 1
    card.text(
        draw,
        (icon_box_x + profile_sz // 2, tag_y),
        p.get("tag", ""),
        15,
        anchor="ma",
        stroke=1,
    )

    # 2. Fame (top) & Prestiges (bottom) column
    fp_x0 = icon_box_x + profile_sz + 8
    fp_w = 72
    fp_center_x = fp_x0 + fp_w // 2
    badge_sz = 40

    club_name = ((p.get("club") or {}).get("name") or "").strip()
    title = f"{p.get('name', '?')} ({club_name})" if club_name else p.get("name", "?")
    rows_x0 = fp_x0 + fp_w + 10
    card.text(draw, (fp_center_x - 20, 10), title, 28, fill=card.parse_color(p.get("nameColor")), stroke=2)

    fame_source = p.get("fameTierName") or p.get("fame")
    fame_icon = _get_fame_icon(fame_source, badge_sz)
    fame_cy = 62
    if fame_icon:
        canvas.alpha_composite(
            fame_icon,
            (fp_center_x - fame_icon.width // 2, fame_cy - fame_icon.height // 2),
        )

    prestige_count = _count_prestiges(p, brawlers, battle_stats)
    prestige_icon = _get_prestige_icon(badge_sz)
    prestige_cy = 104
    if prestige_icon:
        px = fp_center_x - prestige_icon.width // 2
        py = prestige_cy - prestige_icon.height // 2
        canvas.alpha_composite(prestige_icon, (px, py))
        card.text(draw, (fp_center_x, prestige_cy), card.n(prestige_count), 15, anchor="mm", stroke=1)
    else:
        card.text(draw, (fp_center_x, prestige_cy), card.n(prestige_count), 15, anchor="mm", stroke=1)

    # 3. Title + 2 rows of 7 icon pills on the right
    nb = len(brawlers)
    sps = sum(len(b.get("starPowers") or []) for b in brawlers)
    gds = sum(len(b.get("gadgets") or []) for b in brawlers)
    grs = sum(len(b.get("gears") or []) for b in brawlers)
    hcs = sum(len(b.get("hyperCharges") or []) for b in brawlers)
    streak = max((int(b.get("maxWinStreak") or 0) for b in brawlers), default=0)

    buffies_unlocked = 0
    for b in brawlers:
        buffies_data = b.get("buffies")
        if buffies_data and isinstance(buffies_data, dict):
            buffies_unlocked += sum(1 for v in buffies_data.values() if v is True)

    high_rank_id = (
        p.get("highestAllTimeRankedRank")
        if p.get("highestAllTimeRankedRank") is not None
        else p.get("highestSeasonRankedRank")
    )
    high_rank_name = (
        p.get("highestAllTimeRankedRankName")
        or p.get("highestSeasonRankedRankName")
    )
    high_rank_elo = (
        p.get("highestAllTimeRankedElo")
        if p.get("highestAllTimeRankedElo") is not None
        else p.get("highestSeasonRankedElo")
    )

    curr_rank_id = p.get("rankedRank")
    curr_rank_name = p.get("rankedRankName")
    curr_rank_elo = p.get("rankedElo")

    high_rank_display = (
        card.n(high_rank_elo)
        if high_rank_elo not in (None, "", 0)
        else (card.n(high_rank_id) if high_rank_id not in (None, "", 0) else "0")
    )
    curr_rank_display = (
        card.n(curr_rank_elo)
        if curr_rank_elo not in (None, "", 0)
        else (card.n(curr_rank_id) if curr_rank_id not in (None, "", 0) else "0")
    )

    row1 = [
        ("highest", card.n(p.get("highestTrophies", 0)), None),
        ("solo", card.n(p.get("soloVictories", 0)), None),
        ("3v3", card.n(p.get("3vs3Victories", 0)), None),
        ("highest_ranked", high_rank_display, (high_rank_id, high_rank_name)),
        ("starpower", f"{sps}/{2 * nb}" if nb else "0/0", None),
        ("gear", f"{grs}/{6 * nb}" if nb else "0/0", None),
        ("hypercharge", f"{hcs}/{nb}" if nb else "0/0", None),
    ]

    row2 = [
        ("trophy", card.n(p.get("trophies", 0)), None),
        ("duo", card.n(p.get("duoVictories", 0)), None),
        ("flame", card.n(streak), None),
        ("ranked", curr_rank_display, (curr_rank_id, curr_rank_name)),
        ("gadget", f"{gds}/{2 * nb}" if nb else "0/0", None),
        ("buffie", f"{card.n(buffies_unlocked)}/{3 * 33}" if buffies_unlocked else "0/0", None),
        ("brawlers", f"{nb}/{nb}" if nb else "0/0", None),
    ]

    rows_w = (W - MARGIN_X - 10) - rows_x0
    gap = 5
    base_pw = max(58, (rows_w - gap * (len(row1) - 1)) // len(row1))
    pw = max(56, int(round(base_pw * 0.90)))

    for idx, (icon_key, val, rank_info) in enumerate(row1):
        px0 = rows_x0 + idx * (base_pw + gap)
        _draw_icon_pill(
            canvas,
            draw,
            (px0, 46, px0 + pw, 80),
            icon_key,
            val,
            icon_size=34,
            rank_info=rank_info,
        )

    for idx, (icon_key, val, rank_info) in enumerate(row2):
        px0 = rows_x0 + idx * (base_pw + gap)
        _draw_icon_pill(
            canvas,
            draw,
            (px0, 86, px0 + pw, 120),
            icon_key,
            val,
            icon_size=34,
            rank_info=rank_info,
        )

    # 10-column brawler rank grid
    grid_top = TOP_BAR_H
    portraits = images.get("portraits") or {}
    prestiges_map = images.get("prestiges") or {}

    for idx, b in enumerate(brawlers):
        col = idx % GRID_COLS
        row = idx // GRID_COLS
        tx = MARGIN_X + col * (TILE_W + TILE_GAP_X)
        ty = grid_top + row * (TILE_H + TILE_GAP_Y)
        bid = int(b.get("id") or 0)
        tier = _brawler_bg_index(b)
        _draw_rank_tile(
            canvas,
            draw,
            tx,
            ty,
            TILE_W,
            TILE_H,
            b,
            portraits.get(bid),
            prestiges_map.get((bid, tier)),
        )

    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), fill=255)
    canvas.putalpha(mask)

    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()

def _draw_portrait_pill_row(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    pills: list[tuple[str, str, Optional[tuple]]],
    x0: int,
    x1: int,
    y0: int,
    pill_h: int = 34,
    icon_size: int = 30,
    gap: int = 6,
    plate_inset_left: int = 20,
) -> None:
    if not pills:
        return
    avail_w = max(60, x1 - x0)
    pw = max(56, (avail_w - gap * (len(pills) - 1)) // len(pills))
    for idx, (icon_key, val, rank_info) in enumerate(pills):
        px0 = x0 + idx * (pw + gap)
        _draw_icon_pill(
            canvas,
            draw,
            (px0, y0, px0 + pw, y0 + pill_h),
            icon_key,
            val,
            icon_size=icon_size,
            rank_info=rank_info,
            show_outline=False,
            allow_icon_overflow=True,
            plate_inset_left=plate_inset_left,
        )


def render_rank_grid_portrait_sync(
    p: dict,
    images: dict,
    battle_stats: Optional[dict] = None,
) -> bytes:
    p_tile_w = TILE_W
    p_tile_h = TILE_H
    p_gap_x = TILE_GAP_X
    p_gap_y = TILE_GAP_Y
    p_margin_x = MARGIN_X

    W = 2 * p_margin_x + PORTRAIT_GRID_COLS * p_tile_w + (PORTRAIT_GRID_COLS - 1) * p_gap_x
    brawlers = list(p.get("brawlers") or [])
    brawlers.sort(
        key=lambda b: (
            -_brawler_bg_index(b),
            -int(b.get("trophies") or 0),
            b.get("name") or "",
        )
    )

    rows = max(1, math.ceil(len(brawlers) / PORTRAIT_GRID_COLS))
    H = PORTRAIT_TOP_BAR_H + rows * p_tile_h + max(0, rows - 1) * p_gap_y + BOTTOM_PAD
    size = (W, H)

    bg = _get_random_lobby_bg(W, H)
    canvas = bg if bg is not None else Image.new("RGBA", size, (18, 16, 28, 255))
    draw = ImageDraw.Draw(canvas)

    # 1. Player profile icon + tag on far left
    pi = images.get("profile")
    icon_box_x = p_margin_x + 8
    icon_y = 10
    profile_sz = 96
    if pi:
        canvas.alpha_composite(
            pi.resize((profile_sz, profile_sz), Image.LANCZOS),
            (icon_box_x, icon_y),
        )

    tag_y = icon_y + profile_sz - 2
    card.text(
        draw,
        (icon_box_x + profile_sz // 2, tag_y),
        p.get("tag", ""),
        14,
        anchor="ma",
        stroke=1,
    )

    # 2. Fame (top) & Prestige (bottom) stacked to the right of profile icon/tag
    fp_x0 = icon_box_x + profile_sz + 8
    fp_w = 56
    fp_center_x = fp_x0 + fp_w // 2
    badge_sz = 36

    club_name = ((p.get("club") or {}).get("name") or "").strip()
    title = f"{p.get('name', '?')} ({club_name})" if club_name else p.get("name", "?")
    rows_x0 = fp_x0 + fp_w + 8
    pills_x1 = W - p_margin_x - 8

    card.text(
        draw,
        (fp_x0, 10),
        title,
        24,
        fill=card.parse_color(p.get("nameColor")),
        stroke=2,
    )

    fame_source = p.get("fameTierName") or p.get("fame")
    fame_icon = _get_fame_icon(fame_source, badge_sz)
    fame_cy = 62
    if fame_icon:
        canvas.alpha_composite(
            fame_icon,
            (fp_center_x - fame_icon.width // 2, fame_cy - fame_icon.height // 2),
        )

    prestige_count = _count_prestiges(p, brawlers, battle_stats)
    prestige_icon = _get_prestige_icon(badge_sz)
    prestige_cy = 104
    if prestige_icon:
        px = fp_center_x - prestige_icon.width // 2
        py = prestige_cy - prestige_icon.height // 2
        canvas.alpha_composite(prestige_icon, (px, py))
        card.text(draw, (fp_center_x, prestige_cy), card.n(prestige_count), 14, anchor="mm", stroke=1)
    else:
        card.text(draw, (fp_center_x, prestige_cy), card.n(prestige_count), 14, anchor="mm", stroke=1)

    # 3. Stat pills: rows 1 & 2 on the right; rows 3 & 4 start under profile/tag and continue right
    nb = len(brawlers)
    sps = sum(len(b.get("starPowers") or []) for b in brawlers)
    gds = sum(len(b.get("gadgets") or []) for b in brawlers)
    grs = sum(len(b.get("gears") or []) for b in brawlers)
    hcs = sum(len(b.get("hyperCharges") or []) for b in brawlers)
    streak = max((int(b.get("maxWinStreak") or 0) for b in brawlers), default=0)

    buffies_unlocked = 0
    for b in brawlers:
        buffies_data = b.get("buffies")
        if buffies_data and isinstance(buffies_data, dict):
            buffies_unlocked += sum(1 for v in buffies_data.values() if v is True)

    high_rank_id = (
        p.get("highestAllTimeRankedRank")
        if p.get("highestAllTimeRankedRank") is not None
        else p.get("highestSeasonRankedRank")
    )
    high_rank_name = (
        p.get("highestAllTimeRankedRankName")
        or p.get("highestSeasonRankedRankName")
    )
    high_rank_elo = (
        p.get("highestAllTimeRankedElo")
        if p.get("highestAllTimeRankedElo") is not None
        else p.get("highestSeasonRankedElo")
    )

    curr_rank_id = p.get("rankedRank")
    curr_rank_name = p.get("rankedRankName")
    curr_rank_elo = p.get("rankedElo")

    high_rank_display = (
        card.n(high_rank_elo)
        if high_rank_elo not in (None, "", 0)
        else (card.n(high_rank_id) if high_rank_id not in (None, "", 0) else "0")
    )
    curr_rank_display = (
        card.n(curr_rank_elo)
        if curr_rank_elo not in (None, "", 0)
        else (card.n(curr_rank_id) if curr_rank_id not in (None, "", 0) else "0")
    )

    row1_right = [
        ("highest", card.n(p.get("highestTrophies", 0)), None),
        ("highest_ranked", high_rank_display, (high_rank_id, high_rank_name)),
        ("brawlers", f"{nb}/{nb}" if nb else "0/0", None),
    ]
    row2_right = [
        ("trophy", card.n(p.get("trophies", 0)), None),
        ("ranked", curr_rank_display, (curr_rank_id, curr_rank_name)),
        ("buffie", f"{card.n(buffies_unlocked)}/{3 * 33}" if buffies_unlocked else "0/0", None),
    ]

    row3_left = ("gadget", f"{gds}/{2 * nb}" if nb else "0/0", None)
    row3_right = [
        ("starpower", f"{sps}/{2 * nb}" if nb else "0/0", None),
        ("gear", f"{grs}/{6 * nb}" if nb else "0/0", None),
        ("hypercharge", f"{hcs}/{nb}" if nb else "0/0", None),
    ]

    row4_left = ("solo", card.n(p.get("soloVictories", 0)), None)
    row4_right = [
        ("duo", card.n(p.get("duoVictories", 0)), None),
        ("3v3", card.n(p.get("3vs3Victories", 0)), None),
        ("flame", card.n(streak), None),
    ]

    pill_h = 34
    row1_y = 46
    row2_y = 86
    row3_y = 128
    row4_y = 168

    _draw_portrait_pill_row(canvas, draw, row1_right, rows_x0, pills_x1, row1_y, pill_h=pill_h, icon_size=36, gap=6)
    _draw_portrait_pill_row(canvas, draw, row2_right, rows_x0, pills_x1, row2_y, pill_h=pill_h, icon_size=36, gap=6)

    left_pill_x0 = icon_box_x
    left_pill_x1 = rows_x0 - 6
    _draw_portrait_pill_row(canvas, draw, [row3_left], left_pill_x0, left_pill_x1, row3_y, pill_h=pill_h, icon_size=36, gap=0)
    _draw_portrait_pill_row(canvas, draw, row3_right, rows_x0, pills_x1, row3_y, pill_h=pill_h, icon_size=36, gap=6)

    _draw_portrait_pill_row(canvas, draw, [row4_left], left_pill_x0, left_pill_x1, row4_y, pill_h=pill_h, icon_size=36, gap=0)
    _draw_portrait_pill_row(canvas, draw, row4_right, rows_x0, pills_x1, row4_y, pill_h=pill_h, icon_size=36, gap=6)

    # 4. 5-column brawler rank grid
    grid_top = PORTRAIT_TOP_BAR_H
    portraits = images.get("portraits") or {}
    prestiges_map = images.get("prestiges") or {}

    for idx, b in enumerate(brawlers):
        col = idx % PORTRAIT_GRID_COLS
        row = idx // PORTRAIT_GRID_COLS
        tx = p_margin_x + col * (p_tile_w + p_gap_x)
        ty = grid_top + row * (p_tile_h + p_gap_y)
        bid = int(b.get("id") or 0)
        tier = _brawler_bg_index(b)
        _draw_rank_tile(
            canvas,
            draw,
            tx,
            ty,
            p_tile_w,
            p_tile_h,
            b,
            portraits.get(bid),
            prestiges_map.get((bid, tier)),
        )

    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), fill=255)
    canvas.putalpha(mask)

    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


async def build_rank_card_bytes(
    p: dict,
    battle_stats: Optional[dict] = None,
    orientation: str = "landscape",
) -> bytes:
    icon_id = (p.get("icon") or {}).get("id")
    brawlers = p.get("brawlers") or []

    urls_to_fetch: dict[str, str] = {}
    if icon_id:
        urls_to_fetch["profile"] = card.PROFILE_ICON_URL.format(id=icon_id)

    for b in brawlers:
        bid = b.get("id")
        if bid is not None:
            bid_int = int(bid)
            tier = _brawler_bg_index(b)
            urls_to_fetch[f"p:{bid_int}"] = f"{card.CDN}/brawlers/portraits/{bid_int}.png"
            urls_to_fetch[f"pr:{bid_int}:{tier}"] = f"{card.CDN}/prestiges/brawlers/{bid_int}/{tier}.png"

    keys = list(urls_to_fetch.keys())
    fetched = await asyncio.gather(*(card.fetch_image(urls_to_fetch[k]) for k in keys))
    by_key = dict(zip(keys, fetched))

    portraits: dict[int, Optional[Image.Image]] = {}
    prestiges_map: dict[tuple[int, int], Optional[Image.Image]] = {}

    for b in brawlers:
        bid = b.get("id")
        if bid is not None:
            bid_int = int(bid)
            tier = _brawler_bg_index(b)
            img = by_key.get(f"p:{bid_int}")
            if img is None:
                img = await card.fetch_image(f"{card.CDN}/brawlers/portrait/{bid_int}.png")
            if img is None:
                img = await card.fetch_image(f"{card.CDN}/brawlers/model/{bid_int}.png")
            portraits[bid_int] = img
            prestiges_map[(bid_int, tier)] = by_key.get(f"pr:{bid_int}:{tier}")

    images = {
        "profile": by_key.get("profile"),
        "portraits": portraits,
        "prestiges": prestiges_map,
    }

    if orientation == "portrait":
        return await asyncio.to_thread(
            render_rank_grid_portrait_sync, p, images, battle_stats
        )
    return await asyncio.to_thread(render_rank_grid_sync, p, images, battle_stats)