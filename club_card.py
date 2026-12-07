"""
club_card.py - generates the /image-club roster card image.
"""
import asyncio
import io
import logging
from typing import Optional
import random

import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image, ImageDraw, ImageOps

from card import (
    ASSETS,
    CDN,
    CLUB_BADGE_URL,
    PROFILE_ICON_URL,
    cover,
    fetch_image,
    get_font,
    get_icon,
    get_rank_icon,
    list_images,
    load_local,
    n,
    norm,
    parse_color,
    shade,
    text,
)

log = logging.getLogger("club_card")

CANVAS = (1280, 620)
PORTRAIT_CANVAS = (720, 1180)
ROLE_BADGE_TEXT = {
    "president": "P",
    "vicepresident": "VP",
    "senior": "S",
    "member": "M",
}
TYPE_LABELS = {
    "open": "Open",
    "inviteOnly": "Invite Only",
    "closed": "Closed",
}


def _pick_bg(choice: Optional[str] = None) -> Optional[Image.Image]:
    # Check assets/club_bg first, then fall back to assets/lobby
    for folder in ("club_bg", "lobby"):
        files = list_images(folder)
        if not files:
            continue
        if choice:
            for f in files:
                if norm(f.stem) == norm(choice) or norm(f.stem).startswith(norm(choice)):
                    return load_local(f)
        return load_local(random.choice(files))
    return None


def _draw_fallback_bg(w: int, h: int) -> Image.Image:
    """Deep royal-blue/purple Brawl Stars gradient fallback."""
    canvas = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(canvas)
    for y in range(h):
        t = y / h
        r = int(42 - 14 * t)
        g = int(52 - 18 * t)
        b = int(148 - 36 * t)
        d.line([(0, y), (w, y)], fill=(r, g, b, 255))
    return canvas


def _paste_icon(canvas: Image.Image, names: list[str], xy: tuple[int, int], size: int) -> bool:
    for name in names:
        ic = get_icon(name, size * 2)
        if ic:
            bbox = ic.getbbox()
            if bbox:
                cropped = ic.crop(bbox)
                cropped.thumbnail((size, size), Image.LANCZOS)
                ox = xy[0] + (size - cropped.width) // 2
                oy = xy[1] + (size - cropped.height) // 2
                canvas.alpha_composite(cropped, (ox, oy))
            else:
                canvas.alpha_composite(ic.resize((size, size), Image.LANCZOS), xy)
            return True
    return False


def render_club_sync(
    club: dict,
    enriched_members: list[dict],
    badge_img: Optional[Image.Image],
    member_icons: dict[str, Optional[Image.Image]],
    bg_choice: Optional[str] = None,
    member_brawler_emojis: Optional[dict[str, Optional[Image.Image]]] = None,
) -> bytes:
    W, H = CANVAS
    bg = _pick_bg(bg_choice)
    canvas = cover(bg, CANVAS) if bg else _draw_fallback_bg(W, H)
    draw = ImageDraw.Draw(canvas, "RGBA")

    # Subtle dark tint over background so text & cards pop
    shade(canvas, (0, 0, W - 1, H - 1), 0, 55)

    # -----------------------------------------------------------------
    # 1. HEADER (Club badge + Name + Tag)
    # -----------------------------------------------------------------
    badge_size = 76
    bx, by = 24, 16
    if badge_img:
        canvas.alpha_composite(badge_img.resize((badge_size, badge_size), Image.LANCZOS), (bx, by))
    else:
        draw.rounded_rectangle((bx, by, bx + badge_size, by + badge_size), radius=14,
                               fill=(46, 175, 75, 255), outline=(0, 0, 0, 255), width=3)

    club_name = str(club.get("name", "Unknown Club"))
    club_tag = str(club.get("tag", ""))
    text(draw, (bx + badge_size + 16, by + 8), club_name, 48, fill=(255, 255, 255), stroke=4)
    text(draw, (bx + badge_size // 2, by + badge_size + 4), club_tag, 15,
         fill=(220, 230, 255), anchor="ma", stroke=1)

    # -----------------------------------------------------------------
    # 2. SUMMARY STATS BAR (6 columns)
    # -----------------------------------------------------------------
    trophies = club.get("trophies", 0)
    member_count = len(enriched_members)
    avg_trophies = round(trophies / member_count) if member_count > 0 else 0
    club_type = TYPE_LABELS.get(club.get("type", ""), str(club.get("type") or "Open"))
    req_trophies = club.get("requiredTrophies", 0)

    summary_items = [
        ("Trophies", n(trophies), ["club_trophy", "clubTrophies"]),
        ("Members", f"{member_count} / 30", ["members", "brawlers"]),
        ("Type", club_type, ["info", "info"]),
        ("Required", n(req_trophies), ["requiredTrophies", "requiredTrophies"]),
        ("Average", n(avg_trophies), ["trophy", "trophy"]),
        ("Mega Pig", "-", ["megapig", "megapig"]),
    ]

    plate_y0 = 132
    plate_h = 35
    plate_gap = 8
    col_w = (W - 48 - plate_gap * 5) // 6
    plate_alpha = 80

    item_y0 = 126

    for idx, (label, val, icon_candidates) in enumerate(summary_items):
        # Full column bounds used for icon & text layout
        cx0 = 24 + idx * (col_w + plate_gap)
        cx1 = cx0 + col_w
        py0 = plate_y0
        py1 = plate_y0 + plate_h

        # Narrower plate (e.g., 80% of column width, aligned toward the text/right side)
        plate_w = int(col_w * 0.80)
        px1 = cx1
        px0 = px1 - plate_w
        shade(canvas, (px0, py0, px1, py1), 10, plate_alpha)

        # Summary icon vertically centered with the plate
        icon_size = 50
        icon_x = cx0 + 7
        icon_y = py0 + (plate_h - icon_size) // 2
        has_icon = _paste_icon(canvas, icon_candidates, (icon_x, icon_y), icon_size)
        if not has_icon:
            draw.ellipse(
                (icon_x + 2, icon_y + 2, icon_x + icon_size - 2, icon_y + icon_size - 2),
                fill=(35, 130, 230, 255),
                outline=(0, 0, 0, 255),
                width=2,
            )

        # Horizontally center text in the space right of the icon
        text_left = icon_x + icon_size
        tx = (text_left + cx1) // 2 - 4
        text(draw, (tx, item_y0 - 5), label, 18, fill=(215, 225, 250), anchor="ma", stroke=1)
        text(draw, (tx, item_y0 + 13), val, 23, fill=(255, 255, 255), anchor="ma", stroke=2)

    # -----------------------------------------------------------------
    # 3. MEMBER GRID (6 columns x 5 rows)
    # -----------------------------------------------------------------
    grid_x0, grid_y0 = 22, 184
    cols, rows = 6, 5
    gap_x, gap_y = 4, 6
    card_w = (W - grid_x0 * 2 - gap_x * (cols - 1)) // cols
    card_h = (H - grid_y0 - 18 - gap_y * (rows - 1)) // rows

    for idx, m in enumerate(enriched_members[:30]):
        c = idx % cols
        r = idx // cols
        x0 = grid_x0 + c * (card_w + gap_x)
        y0 = grid_y0 + r * (card_h + gap_y)
        x1 = x0 + card_w
        y1 = y0 + card_h

        # Gold card background + subtle bottom bevel (fill first, outline drawn after icon)
        draw.rounded_rectangle((x0, y0, x1, y1), fill=(247, 178, 22, 255))
        draw.rectangle((x0 + 2, y1 - 5, x1 - 2, y1 - 2), fill=(214, 136, 10, 255))

        # Oversized square profile icon so its top/bottom/left edges reach past the tile border
        av_size = card_h
        av_x0 = x0
        av_y0 = y0 + (card_h - av_size) // 2
        draw.rectangle((av_x0 - 1, av_y0, av_x0 + av_size, av_y0 + av_size), fill=(0, 0, 0, 255))
        p_icon = member_icons.get(m["tag"])
        if p_icon:
            canvas.alpha_composite(p_icon.resize((av_size, av_size), Image.LANCZOS), (av_x0, av_y0))

        # Right side text area
        rx = av_x0 + av_size + 6
        max_name_w = (x1 - 6) - rx

        # Player name (trim if too wide for card)
        raw_name = str(m.get("name", "?"))
        name_font = get_font(14)
        display_name = raw_name
        while len(display_name) > 1 and draw.textlength(display_name, font=name_font) > max_name_w:
            display_name = display_name[:-1]
        if display_name != raw_name and len(display_name) > 2:
            display_name = display_name[:-1] + "…"

        name_fill = parse_color(m.get("nameColor"))
        # Keep light/readable name color on gold card
        if sum(name_fill) < 220:
            name_fill = (255, 255, 255)
        text(draw, (rx, y0 + 3), display_name, 14, fill=name_fill, stroke=1)

        # Row 1: Trophies
        row1_y = y0 + 20
        _paste_icon(canvas, ["trophy"], (rx, row1_y), 18)
        text(draw, (rx + 21, row1_y), n(m.get("trophies", 0)), 13, fill=(255, 255, 255), stroke=1)

        # Row 2: Highest Brawler Trophies + Brawler Emoji
        row2_y = y0 + 38
        b_emoji = (member_brawler_emojis or {}).get(m["tag"])
        if b_emoji:
            fitted_emoji = ImageOps.contain(b_emoji.convert("RGBA"), (18, 18), Image.LANCZOS)
            canvas.alpha_composite(
                fitted_emoji,
                (rx, row2_y + (18 - fitted_emoji.height) // 2),
            )
        else:
            _paste_icon(canvas, ["highest", "trophy"], (rx, row2_y), 18)

        top_trophies = m.get("top_brawler_highest_trophies")
        text(
            draw,
            (rx + 21, row2_y + 1),
            n(top_trophies) if top_trophies is not None else "-",
            13,
            fill=(255, 255, 255),
            stroke=1,
        )

        # Row 3: Ranked Tier Icon + Ranked Elo
        row3_y = y0 + 56
        rank_num = int(m.get("rankedRank") or 0)
        r_img = get_rank_icon(rank_num, 18) if rank_num > 0 else None
        if r_img:
            fitted_rank = ImageOps.contain(r_img.convert("RGBA"), (18, 18), Image.LANCZOS)
            canvas.alpha_composite(
                fitted_rank,
                (rx, row3_y + (18 - fitted_rank.height) // 2),
            )
        else:
            _paste_icon(canvas, ["ranked"], (rx, row3_y), 18)

        elo = m.get("rankedElo")
        elo_str = n(elo) if elo is not None else "-"
        text(draw, (rx + 21, row3_y + 2), elo_str, 13, fill=(255, 255, 255), stroke=1)

        # Bottom-right role tag (P / VP / S / M)
        role_key = str(m.get("role", "member")).lower()
        role_code = ROLE_BADGE_TEXT.get(role_key, "M")
        text(draw, (x1 - 5, y1 - 4), role_code, 13, fill=(255, 255, 255), anchor="rd", stroke=1)

        # Draw tile border on top of player icon edge
        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            fill=None,
            outline=(0, 0, 0, 255),
            width=2,
        )

    # Rounded outer corners
    mask = Image.new("L", CANVAS, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), fill=255)
    canvas.putalpha(mask)

    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()

def render_club_portrait_sync(
    club: dict,
    enriched_members: list[dict],
    badge_img: Optional[Image.Image],
    member_icons: dict[str, Optional[Image.Image]],
    bg_choice: Optional[str] = None,
    member_brawler_emojis: Optional[dict[str, Optional[Image.Image]]] = None,
) -> bytes:
    W, H = PORTRAIT_CANVAS
    bg = _pick_bg(bg_choice)
    canvas = cover(bg, PORTRAIT_CANVAS) if bg else _draw_fallback_bg(W, H)
    draw = ImageDraw.Draw(canvas, "RGBA")

    shade(canvas, (0, 0, W - 1, H - 1), 0, 55)

    # -----------------------------------------------------------------
    # 1. HEADER (Club badge + Name + Tag)
    # -----------------------------------------------------------------
    badge_size = 84
    bx, by = 18, 14
    if badge_img:
        canvas.alpha_composite(badge_img.resize((badge_size, badge_size), Image.LANCZOS), (bx, by))
    else:
        draw.rounded_rectangle(
            (bx, by, bx + badge_size, by + badge_size),
            radius=14,
            fill=(46, 175, 75, 255),
            outline=(0, 0, 0, 255),
            width=3,
        )

    club_name = str(club.get("name", "Unknown Club"))
    club_tag = str(club.get("tag", ""))
    text(draw, (bx + badge_size + 16, by + 6), club_name, 46, fill=(255, 255, 255), stroke=4)
    text(
        draw,
        (bx + badge_size // 2, by + badge_size - 1),
        club_tag,
        16,
        fill=(220, 230, 255),
        anchor="ma",
        stroke=1,
    )

    # -----------------------------------------------------------------
    # 2. SUMMARY STATS GRID (3 columns x 2 rows)
    # -----------------------------------------------------------------
    trophies = club.get("trophies", 0)
    member_count = len(enriched_members)
    avg_trophies = round(trophies / member_count) if member_count > 0 else 0
    club_type = TYPE_LABELS.get(club.get("type", ""), str(club.get("type") or "Open"))
    req_trophies = club.get("requiredTrophies", 0)

    summary_items = [
        ("Trophies", n(trophies), ["club_trophy", "clubTrophies"]),
        ("Members", f"{member_count} / 30", ["members", "brawlers"]),
        ("Type", club_type, ["info", "info"]),
        ("Required", n(req_trophies), ["requiredTrophies", "requiredTrophies"]),
        ("Average", n(avg_trophies), ["trophy", "trophy"]),
        ("Mega Pig", "-", ["megapig", "megapig"]),
    ]

    sum_cols = 3
    sum_gap_x = 10
    sum_col_w = (W - 36 - sum_gap_x * (sum_cols - 1)) // sum_cols
    sum_row_h = 52
    sum_top_y = 116
    plate_alpha = 80

    for idx, (label, val, icon_candidates) in enumerate(summary_items):
        sc = idx % sum_cols
        sr = idx // sum_cols
        cx0 = 18 + sc * (sum_col_w + sum_gap_x)
        cx1 = cx0 + sum_col_w
        ry0 = sum_top_y + sr * sum_row_h

        py0 = ry0 + 22
        py1 = py0 + 32
        plate_w = int(sum_col_w * 0.78)
        px1 = cx1
        px0 = px1 - plate_w
        shade(canvas, (px0 - 10, py0 - 8, px1 - 10, py1 - 8), 9, plate_alpha)

        icon_size = 44
        icon_x = cx0 + 2
        icon_y = py0 + (32 - icon_size) // 2
        has_icon = _paste_icon(canvas, icon_candidates, (icon_x + 10, icon_y - 8), icon_size)
        if not has_icon:
            draw.ellipse(
                (icon_x + 2, icon_y + 2, icon_x + icon_size - 2, icon_y + icon_size - 2),
                fill=(35, 130, 230, 255),
                outline=(0, 0, 0, 255),
                width=2,
            )

        text_left = icon_x + icon_size
        tx = (text_left + cx1) // 2
        text(draw, (tx, ry0 - 2), label, 16, fill=(215, 225, 250), anchor="ma", stroke=1)
        text(draw, (tx, ry0 + 18), val, 21, fill=(255, 255, 255), anchor="ma", stroke=2)

    # -----------------------------------------------------------------
    # 3. MEMBER GRID (3 columns x 10 rows)
    # -----------------------------------------------------------------
    grid_x0, grid_y0 = 14, 224
    cols, rows = 3, 10
    gap_x, gap_y = 4, 6
    card_w = (W - grid_x0 * 2 - gap_x * (cols - 1)) // cols
    card_h = (H - grid_y0 - 14 - gap_y * (rows - 1)) // rows

    for idx, m in enumerate(enriched_members[:30]):
        c = idx % cols
        r = idx // cols
        x0 = grid_x0 + c * (card_w + gap_x)
        y0 = grid_y0 + r * (card_h + gap_y)
        x1 = x0 + card_w
        y1 = y0 + card_h

        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            fill=(247, 178, 22, 255),
        )
        draw.rectangle((x0 + 2, y1 - 4, x1 - 2, y1 - 2), fill=(214, 136, 10, 255))

        # Oversized square profile icon so its edges extend into the tile border
        av_size = card_h
        av_x0 = x0
        av_y0 = y0 + (card_h - av_size) // 2
        draw.rectangle(
            (av_x0 - 1, av_y0, av_x0 + av_size, av_y0 + av_size),
            fill=(0, 0, 0, 255),
        )
        p_icon = member_icons.get(m["tag"])
        if p_icon:
            canvas.alpha_composite(
                p_icon.resize((av_size, av_size), Image.LANCZOS),
                (av_x0, av_y0),
            )

        # Right side text area
        rx = av_x0 + av_size + 5
        max_name_w = (x1 - 5) - rx

        # Player name (trim if too wide for card)
        raw_name = str(m.get("name", "?"))
        name_font = get_font(16)
        display_name = raw_name
        while len(display_name) > 1 and draw.textlength(display_name, font=name_font) > max_name_w:
            display_name = display_name[:-1]
        if display_name != raw_name and len(display_name) > 2:
            display_name = display_name[:-1] + "…"

        name_fill = parse_color(m.get("nameColor"))
        if sum(name_fill) < 220:
            name_fill = (255, 255, 255)
        name_h = 17
        text(draw, (rx, y0 + 2), display_name, 16, fill=name_fill, stroke=1)

        # Center the 3 stat rows vertically in the space below the name
        row_h = 19
        row_step = 19
        rows_block_h = 2 * row_step + row_h
        avail_top = y0 + 2 + name_h
        avail_bottom = y1 - 2
        row1_y = avail_top + max(0, (avail_bottom - avail_top - rows_block_h) // 2)
        row2_y = row1_y + row_step
        row3_y = row2_y + row_step

        # Row 1: Trophies
        _paste_icon(canvas, ["trophy"], (rx, row1_y), row_h)
        text(draw, (rx + 22, row1_y), n(m.get("trophies", 0)), 16, fill=(255, 255, 255), stroke=1)

        # Row 2: Highest Brawler Trophies + Brawler Emoji
        b_emoji = (member_brawler_emojis or {}).get(m["tag"])
        if b_emoji:
            fitted_emoji = ImageOps.contain(b_emoji.convert("RGBA"), (row_h, row_h), Image.LANCZOS)
            canvas.alpha_composite(
                fitted_emoji,
                (rx, row2_y + (row_h - fitted_emoji.height) // 2),
            )
        else:
            _paste_icon(canvas, ["highest", "trophy"], (rx, row2_y), row_h)

        top_trophies = m.get("top_brawler_highest_trophies")
        text(
            draw,
            (rx + 22, row2_y),
            n(top_trophies) if top_trophies is not None else "-",
            16,
            fill=(255, 255, 255),
            stroke=1,
        )

        # Row 3: Ranked Tier Icon + Ranked Elo
        rank_num = int(m.get("rankedRank") or 0)
        r_img = get_rank_icon(rank_num, row_h) if rank_num > 0 else None
        if r_img:
            fitted_rank = ImageOps.contain(r_img.convert("RGBA"), (row_h, row_h), Image.LANCZOS)
            canvas.alpha_composite(
                fitted_rank,
                (rx, row3_y + (row_h - fitted_rank.height) // 2),
            )
        else:
            _paste_icon(canvas, ["ranked"], (rx, row3_y), row_h)

        elo = m.get("rankedElo")
        elo_str = n(elo) if elo is not None else "-"
        text(draw, (rx + 22, row3_y), elo_str, 16, fill=(255, 255, 255), stroke=1)

        # Bottom-right role tag (P / VP / S / M)
        role_key = str(m.get("role", "member")).lower()
        role_code = ROLE_BADGE_TEXT.get(role_key, "M")
        text(draw, (x1 - 4, y1 - 3), role_code, 16, fill=(255, 255, 255), anchor="rd", stroke=1)

        # Draw tile border on top of player icon edge
        draw.rounded_rectangle(
            (x0, y0, x1, y1),
            fill=None,
            outline=(0, 0, 0, 255),
            width=2,
        )

    mask = Image.new("L", PORTRAIT_CANVAS, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), fill=255)
    canvas.putalpha(mask)

    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()

async def build_club_card_bytes(
    core,
    club: dict,
    members: list[dict],
    bg_choice: Optional[str] = None,
    orientation: str = "landscape",
) -> Optional[bytes]:
    """Enrich members with player stats (3v3 + Ranked) and return PNG bytes."""
    sorted_members = sorted(members, key=lambda m: m.get("trophies", 0), reverse=True)[:30]

    sem = asyncio.Semaphore(10)

    async def enrich_one(m: dict) -> dict:
        entry = dict(m)
        tag = m.get("tag")
        if not tag:
            return entry
        async with sem:
            try:
                pdata = await core.get_player(tag)
                entry["3vs3Victories"] = pdata.get("3vs3Victories", 0)
                entry["rankedElo"] = pdata.get("rankedElo", 0)
                entry["rankedRank"] = pdata.get("rankedRank", 0)
                entry["nameColor"] = pdata.get("nameColor")
                if not entry.get("icon") and pdata.get("icon"):
                    entry["icon"] = pdata["icon"]

                brawlers = list(pdata.get("brawlers") or [])
                if brawlers:
                    top_b = max(
                        brawlers,
                        key=lambda b: (
                            int(b.get("highestTrophies") or 0),
                            int(b.get("trophies") or 0),
                        ),
                    )
                    if top_b.get("id") is not None:
                        entry["top_brawler_id"] = int(top_b["id"])
                        entry["top_brawler_highest_trophies"] = int(top_b.get("highestTrophies") or 0)
            except Exception:
                pass
        return entry

    enriched = await asyncio.gather(*(enrich_one(m) for m in sorted_members))

    raw_badge = club.get("badgeId")
    badge_id = (int(raw_badge) & 0xFFFFFFFF) if raw_badge else 0

    async def none():
        return None

    icon_tasks = []
    emoji_tasks = []
    for m in enriched:
        iid = (m.get("icon") or {}).get("id")
        icon_tasks.append(fetch_image(PROFILE_ICON_URL.format(id=iid)) if iid else none())

        top_bid = m.get("top_brawler_id")
        emoji_tasks.append(
            fetch_image(f"{CDN}/brawlers/emoji/{top_bid}.png") if top_bid else none()
        )

    results = await asyncio.gather(
        fetch_image(CLUB_BADGE_URL.format(id=badge_id)) if badge_id else none(),
        *icon_tasks,
        *emoji_tasks,
    )
    badge_img = results[0]
    n_members = len(enriched)
    raw_icons = results[1 : 1 + n_members]
    raw_emojis = results[1 + n_members : 1 + 2 * n_members]

    member_icons = {
        enriched[i]["tag"]: raw_icons[i]
        for i in range(n_members)
        if enriched[i].get("tag")
    }
    member_brawler_emojis = {
        enriched[i]["tag"]: raw_emojis[i]
        for i in range(n_members)
        if enriched[i].get("tag")
    }

    try:
        if orientation == "portrait":
            return await asyncio.to_thread(
                render_club_portrait_sync,
                club,
                enriched,
                badge_img,
                member_icons,
                bg_choice,
                member_brawler_emojis,
            )
        return await asyncio.to_thread(
            render_club_sync,
            club,
            enriched,
            badge_img,
            member_icons,
            bg_choice,
            member_brawler_emojis,
        )
    except Exception:
        log.exception("Club card render failed")
        return None
    

async def build_club_card_file(
    core,
    club: dict,
    members: list[dict],
    bg_choice: Optional[str] = None,
    orientation: str = "landscape",
) -> Optional[discord.File]:
    """Returns a discord.File named club_card_{orientation}.png, or None if rendering failed."""
    png_bytes = await build_club_card_bytes(
        core, club, members, bg_choice, orientation=orientation
    )
    if not png_bytes:
        return None
    return discord.File(io.BytesIO(png_bytes), filename=f"club_card_{orientation}.png")

CLUB_ORIENTATION_EMOJIS: dict[str, str] = {
    "landscape": "<:landscapeMode:1578520761914761281>",
    "portrait": "<:portraitMode:1578520763957252117>",
}

CLUB_ORIENTATION_STYLES: dict[str, discord.ButtonStyle] = {
    "landscape": discord.ButtonStyle.danger,
    "portrait": discord.ButtonStyle.success,
}


class ClubOrientationButton(discord.ui.Button):
    def __init__(self, orientation: str, active_orientation: str):
        super().__init__(
            emoji=CLUB_ORIENTATION_EMOJIS.get(orientation),
            style=CLUB_ORIENTATION_STYLES.get(orientation, discord.ButtonStyle.secondary),
            disabled=(orientation == active_orientation),
        )
        self.orientation = orientation

    async def callback(self, interaction: discord.Interaction):
        view: "ClubCardView" = self.view  # type: ignore[assignment]
        await interaction.response.defer()

        view.clear_items()
        await interaction.edit_original_response(content=None, view=view)

        try:
            file = await view.render_file(self.orientation)
        except Exception:
            log.exception("Failed switching club card orientation to %s", self.orientation)
            view.rebuild_items()
            await interaction.edit_original_response(content=None, view=view)
            return await interaction.followup.send(
                "❌ Couldn't generate that image right now.",
                ephemeral=True,
            )

        view.orientation = self.orientation
        view.rebuild_items()
        await interaction.edit_original_response(
            content=None,
            attachments=[file],
            view=view,
        )


class ClubCardView(discord.ui.View):
    def __init__(
        self,
        core,
        author_id: int,
        club: dict,
        members: list[dict],
        bg_choice: Optional[str] = None,
        initial_orientation: str = "landscape",
        timeout: float = 120.0,
    ):
        super().__init__(timeout=timeout)
        self.core = core
        self.author_id = author_id
        self.club = club
        self.members = members
        self.bg_choice = bg_choice
        self.orientation = initial_orientation
        self.message: Optional[discord.Message] = None
        self.rebuild_items()

    def rebuild_items(self) -> None:
        self.clear_items()
        self.add_item(ClubOrientationButton("landscape", self.orientation))
        self.add_item(ClubOrientationButton("portrait", self.orientation))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the user who ran `/image-club` can use these buttons.",
                ephemeral=True,
            )
            return False
        return True

    async def render_file(self, orientation: str) -> discord.File:
        file = await build_club_card_file(
            self.core,
            self.club,
            self.members,
            bg_choice=self.bg_choice,
            orientation=orientation,
        )
        if not file:
            raise RuntimeError("Club card rendering returned None")
        return file

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

class ClubCardCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="image-club", description="Generate a Brawl Stars club roster card image")
    @app_commands.describe(
        tag="Club tag, e.g. #2VGVVR9C (defaults to your verified club)",
        background="Optional background image name from assets/club_bg or assets/lobby",
    )
    async def image_club(
        self,
        interaction: discord.Interaction,
        tag: Optional[str] = None,
        background: Optional[str] = None,
    ):
        import brawl

        await interaction.response.defer(thinking=True)
        core = self.bot.get_cog("BrawlCog")
        if core is None:
            return await interaction.followup.send("The Brawl Stars module isn't loaded.")

        if tag:
            ctag = brawl.normalize_tag(tag)
            if not ctag:
                return await core.send_error(interaction, "❌ Invalid club tag format.")
        else:
            row = await core.get_link(interaction.user.id)
            if not row:
                return await interaction.followup.send(
                    "You haven't verified an account yet. Use `/verify` first.",
                    ephemeral=True,
                )
            club_tag = None
            if row:
                try:
                    player = await core.get_player(row[0])
                    club_tag = ((player.get("club") or {}).get("tag") or "").upper() or None
                except brawl.BrawlAPIError:
                    club_tag = None
            if not club_tag and core.clubs:
                club_tag = next(iter(core.clubs.keys()))
            if not club_tag:
                return await core.send_error(
                    interaction,
                    "No club tag provided and you aren't in a linked/configured club. Pass a `tag` like `#2VGVVR9C`.",
                )
            ctag = club_tag

        try:
            club, members = await core.fetch_club_with_members(ctag)
        except brawl.BrawlAPIError as e:
            return await core.send_error(interaction, f"❌ {e.message}")

        initial_orientation = "landscape"
        file = await build_club_card_file(
            core, club, members, background, orientation=initial_orientation
        )
        if not file:
            return await interaction.followup.send(
                "❌ Couldn't generate the club image. Check the bot's logs."
            )

        view = ClubCardView(
            core=core,
            author_id=interaction.user.id,
            club=club,
            members=members,
            bg_choice=background,
            initial_orientation=initial_orientation,
        )
        view.message = await interaction.followup.send(file=file, view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(ClubCardCog(bot))