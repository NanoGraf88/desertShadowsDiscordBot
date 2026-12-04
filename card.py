"""
card.py - generates the profile card image (lobby background + brawler + stats battle card).

Used two ways:
  1) /me:        file = await build_card_file(player)   ->  embed.set_image(url="attachment://profile_card.png")
  2) /image-me:  the same image on its own, with optional  brawler:  and  background:  choices
                 (load this file as an extension:  await bot.load_extension("card"))

Needs:  pip install Pillow

ASSET FOLDER (next to this file, all optional - missing pieces are skipped or drawn simply):
  assets/fonts/LilitaOne-Regular.ttf   the Brawl Stars style font (free, Google Fonts)
  assets/lobby/<name>.png              lobby backgrounds (any size, they're scaled to cover the card)
  assets/battlecard/<name>.png         stats panel art. If a file has the SAME NAME as the chosen
                                       lobby background it is paired with it, otherwise the first one is used
  assets/icons/<icon>.png              small stat icons, see ICON_NAMES below
  assets/models/<brawler id>.png       (optional) local brawler renders; otherwise downloaded from the CDN
"""
import asyncio
import functools
import io
import logging
import random
import re
from pathlib import Path
from typing import Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFont, ImageOps

log = logging.getLogger("card")

# =====================================================================
# CONFIG
# =====================================================================
ASSETS = Path(__file__).parent / "assets"
CANVAS = (1070, 600)
PORTRAIT_CANVAS = (560, 1080)
CDN = "https://cdn.brawlify.com"
# Tried in this order; the first one that downloads is used (some brawlers have no "model")
BRAWLER_IMAGE_URLS = [
    CDN + "/brawlers/model/{id}.png",
    CDN + "/brawlers/portrait/{id}.png",
    CDN + "/brawlers/borderless/{id}.png",
]
PROFILE_ICON_URL = CDN + "/profile-icons/regular/{id}.png"
CLUB_BADGE_URL = CDN + "/club-badges/regular/{id}.png"
FAME_ICON_SIZE = 48
FAME_ICON_POS = (16, 120)
FAME_TIERS = ["global", "lunar", "martian", "saturnal", "solar", "meteoric", "alien", "starr force"]
FAME_SUB = {"I": 1, "II": 2, "III": 3}
PLATE_ALPHA = 90          # darkness of the plates behind the stats (0 = invisible, 255 = solid black)
TROPHY_PLATE = (740, 48, 955)   # top-right plate behind the brawler trophies: x0, y0 (top), x1
TROPHY_PLATE_H = 40             # its height in px - make this smaller for a thinner plate
PRESTIGE_BADGE_SIZE = 56
PRESTIGE_BADGE_POS = (968, 20)
BRAWLER_PRESTIGE_URL = CDN + "/prestiges/brawlers/{id}/{level}.png"
TOTAL_BRAWLERS = 0        # e.g. 108 -> "108/108" in the Brawlers cell; 0 = just the owned count
ICON_NAMES = ["flame", "trophy", "highest", "ranked", "3v3", "solo", "duo", "brawlers", "power11",
              "starpower", "gadget", "gear", "hypercharge", "prestige", "level"]
RANKED_ICON_SIZE = 26
RANK_NAMES = ["bronze", "silver", "gold", "diamond", "mythic", "legendary", "master"]

# =====================================================================

IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp")


# ---------------------------------------------------------------------
# asset helpers
# ---------------------------------------------------------------------
@functools.lru_cache(maxsize=64)
def get_font(size: int) -> ImageFont.FreeTypeFont:
    for path in (ASSETS / "fonts" / "LilitaOne-Regular.ttf",):
        if path.exists():
            return ImageFont.truetype(str(path), size)
    for name in ("DejaVuSans-Bold.ttf", "Arial Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def load_local(path: Path) -> Optional[Image.Image]:
    try:
        if path.exists():
            return Image.open(path).convert("RGBA")
    except Exception:
        log.warning("Couldn't open asset %s", path)
    return None


def _fit_square(img: Image.Image, size: int) -> Image.Image:
    """Scale `img` to fit inside (size, size) without stretching, centered on transparent pixels."""
    fitted = ImageOps.contain(img.convert("RGBA"), (size, size), Image.LANCZOS)
    box = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    offset = ((size - fitted.width) // 2, (size - fitted.height) // 2)
    box.alpha_composite(fitted, offset)
    return box


@functools.lru_cache(maxsize=128)
def get_icon(name: str, size: int) -> Optional[Image.Image]:
    img = load_local(ASSETS / "icons" / f"{name}.png")
    return _fit_square(img, size) if img else None


@functools.lru_cache(maxsize=32)
def get_prestige_icon(level: int, size: int) -> Optional[Image.Image]:
    """Per-brawler prestige badge. Looks in assets/prestige/ then assets/icons/."""
    for folder in ("prestige", "icons"):
        for name in (f"prestige{level}Numbered", f"prestige_{level}", f"prestige{level}", str(level)):
            img = load_local(ASSETS / folder / f"{name}.png")
            if img:
                return _fit_square(img, size)
    return None

@functools.lru_cache(maxsize=32)
def get_fame_icon(name: str, size: int) -> Optional[Image.Image]:
    img = load_local(ASSETS / "fame" / f"{name}.png")
    return _fit_square(img, size) if img else None

def fame_icon_name(tier_name: str) -> Optional[str]:
    """'METEORIC FAME III' -> 'icon_fame_6_3' (a path under assets/fame/)."""
    parts = str(tier_name or "").split()
    if len(parts) < 2:
        return None
    tier = parts[0].lower()
    sub = FAME_SUB.get(parts[-1].upper())
    if tier not in FAME_TIERS or not sub:
        return None
    return f"icon_fame_{FAME_TIERS.index(tier) + 1}_{sub}"


def rank_icon_names(rank: int) -> list:
    """rank 1-21 -> ['bronze1', ...], 22+ -> ['pro']. A few spellings are tried for Masters."""
    if rank >= 22:
        return ["pro"]
    if rank < 1:
        return []
    tier, sub = divmod(rank - 1, 3)
    name, s = RANK_NAMES[tier], sub + 1
    return [f"{name}{s}", f"{name}s{s}"] if name == "master" else [f"{name}{s}"]


@functools.lru_cache(maxsize=32)
def get_rank_icon(rank: int, size: int) -> Optional[Image.Image]:
    for name in rank_icon_names(rank):
        img = load_local(ASSETS / "ranked" / f"{name}.png")
        if img:
            return _fit_square(img, size)
    return None


def list_images(folder: str) -> list:
    d = ASSETS / folder
    return sorted(p for p in d.glob("*") if p.suffix.lower() in IMG_EXTS) if d.exists() else []


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def pick_background(brawler_id: int, choice: Optional[str] = None) -> Optional[Path]:
    files = list_images("lobby")
    if not files:
        return None
    if choice:
        for f in files:
            if norm(f.stem) == norm(choice) or norm(f.stem).startswith(norm(choice)):
                return f
    return random.choice(files)


def brawler_prestige_from_trophies(trophies: int) -> int:
    t = max(0, int(trophies or 0))
    if t < 250:
        return 0
    if t < 500:
        return 1
    if t < 750:
        return 2
    if t < 1000:
        return 3
    # 1000+ advances by 1,000 per level (level 4 starts at 1000, level 5 at 2000, ...)
    level = 4 + (t - 1000) // 1000
    return min(13, level)


# ranked rank number (1-22) -> tier key used in the battlecard file names
# (icon_ranked_<tier>_card.png). "master" also matches "masters".
RANK_TIER_KEYS = ["bronze", "silver", "gold", "diamond", "mythic", "legendary", "master"]


def rank_tier_key(rank: int) -> str:
    if rank >= 22:
        return "pro"
    return RANK_TIER_KEYS[max(0, min(6, (rank - 1) // 3))]


def pick_battlecard(p: dict) -> Optional[Path]:
    """Battle card art matching the player's best-ever ranked tier."""
    files = list_images("battlecard")
    if not files:
        return None
    rank = p.get("highestAllTimeRankedRank") or p.get("highestSeasonRankedRank") or p.get("rankedRank") or 1
    key = rank_tier_key(int(rank))
    for f in files:
        if key in norm(f.stem):
            return f
    log.warning("No battlecard file for tier %r, using %s", key, files[0].name)
    return files[0]


def cover(img: Image.Image, size: tuple) -> Image.Image:
    """Scale + center-crop so the image fully covers `size`."""
    w, h = size
    scale = max(w / img.width, h / img.height)
    img = img.resize((int(img.width * scale) + 1, int(img.height * scale) + 1), Image.LANCZOS)
    left, top = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))


def parse_color(raw: str) -> tuple:
    raw = str(raw or "").lower().replace("0x", "")
    if len(raw) == 8:
        raw = raw[2:]
    try:
        v = int(raw, 16)
        return (v >> 16) & 255, (v >> 8) & 255, v & 255
    except ValueError:
        return 255, 255, 255


# ---------------------------------------------------------------------
# downloading (profile icon, club badge, brawler render)
# ---------------------------------------------------------------------
_session: Optional[aiohttp.ClientSession] = None
_cache: dict = {}


def _get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
    return _session


async def close_session():
    if _session and not _session.closed:
        await _session.close()


async def fetch_image(url: str) -> Optional[Image.Image]:
    if url not in _cache:
        data = None
        try:
            async with _get_session().get(url) as r:
                if r.status == 200:
                    data = await r.read()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            pass
        if len(_cache) > 300:
            _cache.clear()
        _cache[url] = data
    data = _cache[url]
    if not data:
        return None
    try:
        return Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception:
        return None


async def fetch_brawler_image(brawler_id: int) -> Optional[Image.Image]:
    local = load_local(ASSETS / "models" / f"{brawler_id}.png")
    if local:
        return local
    for url in BRAWLER_IMAGE_URLS:
        img = await fetch_image(url.format(id=brawler_id))
        if img:
            return img
    return None


# ---------------------------------------------------------------------
# drawing
# ---------------------------------------------------------------------
def n(x) -> str:
    try:
        return f"{int(x):,}"
    except (TypeError, ValueError):
        return str(x)


def text(draw: ImageDraw.ImageDraw, xy, s: str, size: int, fill=(255, 255, 255),
         anchor: str = "la", stroke: int = 3):
    draw.text(xy, s, font=get_font(size), fill=fill, anchor=anchor,
              stroke_width=stroke, stroke_fill=(0, 0, 0))


def shade(canvas: Image.Image, box: tuple, radius: int, alpha: int):
    """Blend a translucent black rounded rectangle onto the canvas.
    (ImageDraw on an RGBA image overwrites pixels instead of blending, so the
    alpha has to be composited from a separate layer.)"""
    x0, y0, x1, y1 = (int(v) for v in box)
    layer = Image.new("RGBA", (x1 - x0 + 1, y1 - y0 + 1), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle((0, 0, x1 - x0, y1 - y0), radius=radius, fill=(0, 0, 0, alpha))
    canvas.alpha_composite(layer, (x0, y0))


def paste_icon(canvas: Image.Image, name: str, xy, size: int) -> bool:
    ic = get_icon(name, size)
    if ic:
        canvas.alpha_composite(ic, (int(xy[0]), int(xy[1])))
        return True
    return False


def pick_brawler(p: dict, name: Optional[str] = None) -> Optional[dict]:
    bs = p.get("brawlers", [])
    if not bs:
        return None
    if name:
        q = norm(name)
        exact = [b for b in bs if norm(b["name"]) == q]
        starts = [b for b in bs if norm(b["name"]).startswith(q)]
        if exact or starts:
            return (exact or starts)[0]
    return max(bs, key=lambda b: (b.get("trophies", 0), b.get("highestTrophies", 0)))


def render_sync(p: dict, brawler: Optional[dict], images: dict, bg_choice: Optional[str], battle_stats: Optional[dict] = None,) -> bytes:
    W, H = CANVAS
    bid = brawler["id"] if brawler else 0

    # ---- background
    bg_path = pick_background(bid, bg_choice)
    bg = load_local(bg_path) if bg_path else None
    if bg:
        canvas = cover(bg, CANVAS)
    else:  # simple fallback gradient
        canvas = Image.new("RGBA", CANVAS)
        d = ImageDraw.Draw(canvas)
        for y in range(H):
            t = y / H
            d.line([(0, y), (W, y)], fill=(int(90 - 60 * t), int(20 + 10 * t), int(40 - 20 * t), 255))
    draw = ImageDraw.Draw(canvas, "RGBA")

    # ---- brawler render (right side, with a soft ground shadow)
    model = images.get("brawler")
    cx_model = 800
    shade(canvas, (cx_model - 150, 556, cx_model + 150, 596), 20, 90)
    if model:
        m = model.copy()
        m.thumbnail((520, 450), Image.LANCZOS)
        canvas.alpha_composite(m, (cx_model - m.width // 2, 592 - m.height))

    # ---- top-left: profile icon, name, tag, club
    pi = images.get("profile")
    if pi:
        pi = pi.resize((62, 62), Image.LANCZOS)
        draw.rectangle((15, 16, 79, 80), fill=(0, 0, 0, 255))
        canvas.alpha_composite(pi, (16, 17))
    text(draw, (48, 90), p.get("tag", ""), 13, anchor="ma", stroke=2)
    text(draw, (96, 20), p.get("name", "?"), 46, fill=parse_color(p.get("nameColor")), stroke=4)
    club = p.get("club") or {}
    if club.get("name"):
        badge = images.get("club")
        if badge:
            canvas.alpha_composite(badge.resize((36, 36), Image.LANCZOS), (98, 76))
        text(draw, (142 if badge else 98, 94), club["name"], 25, anchor="lm", stroke=3)

    fame_name = fame_icon_name(p.get("fameTierName"))
    fame_img = get_fame_icon(fame_name, FAME_ICON_SIZE) if fame_name else None
    if fame_img:
        canvas.alpha_composite(fame_img, FAME_ICON_POS)

    # total prestige badge
    prestige_x = FAME_ICON_POS[0] + FAME_ICON_SIZE + 8
    prestige_y = FAME_ICON_POS[1] - 3
    prestige_img = get_icon("prestige", FAME_ICON_SIZE)
    if prestige_img:
        canvas.alpha_composite(prestige_img, (prestige_x, prestige_y))
        tp = p.get("totalPrestigeLevel")
        if tp is not None:
            text(
                draw,
                (prestige_x + FAME_ICON_SIZE // 2, prestige_y + FAME_ICON_SIZE // 2 - 1),
                str(tp),
                18,
                anchor="mm",
                stroke=2,
            )

    # ---- top-right: win streak + featured brawler trophies
    streak = max((b.get("maxWinStreak", 0) for b in p.get("brawlers", [])), default=0)
    streak_icon_size = 50
    streak_cy = TROPHY_PLATE[1] + TROPHY_PLATE_H // 2
    paste_icon(canvas, "flame", (590, streak_cy - streak_icon_size // 2), streak_icon_size)
    text(draw, (642, streak_cy), str(streak), 24, anchor="lm", stroke=1)
    if brawler:
        px0, py0, px1 = TROPHY_PLATE
        py1 = py0 + TROPHY_PLATE_H
        shade(canvas, (px0, py0, px1, py1), TROPHY_PLATE_H // 2, PLATE_ALPHA)

        # Left: trophy icon aligned with the plate
        icon_size = 50
        icon_x = px0 - icon_size // 2 + 6
        paste_icon(canvas, "trophy", (icon_x, py0 + (TROPHY_PLATE_H - icon_size) // 2), icon_size)

        # Right: brawler prestige badge from CDN, aspect-fitted
        b_prestige = images.get("brawler_prestige")
        badge_w = 0
        if b_prestige:
            bp = b_prestige.copy()
            bp.thumbnail((PRESTIGE_BADGE_SIZE, PRESTIGE_BADGE_SIZE), Image.LANCZOS)
            badge_w = bp.width
            bx = px1 - badge_w // 2 - 4
            by = py0 + TROPHY_PLATE_H // 2 - bp.height // 2
            canvas.alpha_composite(bp, (bx, by))

        # Center text in the space between the trophy icon and right badge
        text_left = icon_x + icon_size
        text_right = px1 - badge_w // 2 - 4 if b_prestige else px1
        cx = (text_left + text_right) // 2
        text(draw, (cx, py0 - 10), "Trophies", 18, anchor="ma", stroke=2)
        text(draw, (cx, py0 + 7), f"{n(brawler.get('trophies', 0))} ({n(brawler.get('highestTrophies', 0))})",
             24, anchor="ma", stroke=1)
        lvl = brawler.get("prestigeLevel", 0)
        if lvl:
            badge = get_prestige_icon(lvl, PRESTIGE_BADGE_SIZE)
            if badge:
                canvas.alpha_composite(badge, PRESTIGE_BADGE_POS)

    # ---- battle card panel
    px0, py0, px1, py1 = 12, 165, 480, 600
    card_path = pick_battlecard(p)
    card = load_local(card_path) if card_path else None
    if card:
        canvas.alpha_composite(card.resize((px1 - px0, py1 - py0), Image.LANCZOS), (px0, py0))
    else:
        draw.rounded_rectangle((px0, py0, px1, py1), radius=34, fill=(150, 25, 35, 255),
                            outline=(0, 0, 0, 255), width=6)

    # ---- stats grid (2 columns x 7 rows)
    bs = p.get("brawlers", [])
    nb = len(bs)
    owned = f"{nb}/{TOTAL_BRAWLERS}" if TOTAL_BRAWLERS else f"{nb}"
    stats = battle_stats or {}
    battles_tracked = int(stats.get("battles_tracked", 0) or 0)
    win_rate = float(stats.get("win_rate", 0.0) or 0.0)
    cells = [
        ("Trophies", n(p.get("trophies", 0)), "trophy"),
        ("Highest", n(p.get("highestTrophies", 0)), "highest"),
        ("Ranked", n(p.get("highestAllTimeRankedElo", p.get("rankedElo", 0))), "ranked"),
        ("3 vs 3", n(p.get("3vs3Victories", 0)), "3v3"),
        ("Solo", n(p.get("soloVictories", 0)), "solo"),
        ("Duo", n(p.get("duoVictories", 0)), "duo"),
        ("Brawlers", owned, "brawlers"),
        ("Power 11", n(sum(1 for b in bs if b.get("power") == 11)), "power11"),
        ("Star Powers", f"{sum(len(b.get('starPowers', [])) for b in bs)}/{2 * nb}", "starpower"),
        ("Gadgets", f"{sum(len(b.get('gadgets', [])) for b in bs)}/{2 * nb}", "gadget"),
        ("Gears", f"{sum(len(b.get('gears', [])) for b in bs)}/{6 * nb}", "gear"),
        ("Hypercharges", f"{sum(len(b.get('hyperCharges', [])) for b in bs)}/{nb}", "hypercharge"),
        ("Battles Tracked", n(battles_tracked), "battlesTracked"),
        ("Win Rate", f"{win_rate:.1f}%", "winrate"),
    ]
    col_x = [(40, 230), (265, 460)]   # plate x-range per column
    top0, pitch = 238, 48
    best_rank = p.get("highestAllTimeRankedRank") or p.get("rankedRank") or 0
    rank_img = get_rank_icon(int(best_rank), RANKED_ICON_SIZE)
    for i, (label, value, icon_name) in enumerate(cells):
        col, row = i % 2, i // 2
        x0, x1 = col_x[col]
        y = top0 + row * pitch
        shade(canvas, (x0, y + 16, x1, y + 16 + 34), 10, PLATE_ALPHA)
        paste_icon(canvas, icon_name, (x0 + 4, y - 1 + 12), 44)
        cx = x0 + 48 + (x1 - x0 - 48) // 2
        text(draw, (cx, y + 6), label, 15, anchor="ma", stroke=2)
        text(draw, (cx, y + 25), value, 18, anchor="ma", stroke=1)
        if label == "Ranked" and rank_img:
            vw = draw.textlength(value, font=get_font(18))
            rx = int(cx - vw / 2 - rank_img.width - 4)
            ry = y + 25 + 9 - rank_img.height // 2      # centered on the number
            canvas.alpha_composite(rank_img, (rx, ry))

    # ---- rounded outer corners
    mask = Image.new("L", CANVAS, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=28, fill=255)
    canvas.putalpha(mask)

    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()

def render_portrait_sync(
    p: dict,
    brawler: Optional[dict],
    images: dict,
    bg_choice: Optional[str],
    battle_stats: Optional[dict] = None,
) -> bytes:
    W, H = PORTRAIT_CANVAS
    bid = brawler["id"] if brawler else 0

    # 1. Background
    bg_path = pick_background(bid, bg_choice)
    bg = load_local(bg_path) if bg_path else None
    if bg:
        canvas = cover(bg, PORTRAIT_CANVAS)
    else:
        canvas = Image.new("RGBA", PORTRAIT_CANVAS)
        d = ImageDraw.Draw(canvas)
        for y in range(H):
            t = y / H
            d.line(
                [(0, y), (W, y)],
                fill=(int(90 - 60 * t), int(20 + 10 * t), int(40 - 20 * t), 255),
            )
    draw = ImageDraw.Draw(canvas, "RGBA")

    # 2. Top-left: profile icon, tag, name, club
    pi = images.get("profile")
    if pi:
        pi = pi.resize((68, 68), Image.LANCZOS)
        draw.rectangle((19, 19, 89, 89), fill=(0, 0, 0, 255))
        canvas.alpha_composite(pi, (20, 20))
    text(draw, (54, 98), p.get("tag", ""), 13, anchor="ma", stroke=2)
    text(draw, (104, 20), p.get("name", "?"), 40, fill=parse_color(p.get("nameColor")), stroke=4)

    club = p.get("club") or {}
    if club.get("name"):
        badge = images.get("club")
        if badge:
            canvas.alpha_composite(badge.resize((32, 32), Image.LANCZOS), (106, 70))
        text(draw, (146 if badge else 106, 86), club["name"], 22, anchor="lm", stroke=3)

    # Fame & prestige badges under the profile icon
    fame_y = 122
    fame_sz = 44
    fame_name = fame_icon_name(p.get("fameTierName"))
    fame_img = get_fame_icon(fame_name, fame_sz) if fame_name else None
    if fame_img:
        canvas.alpha_composite(fame_img, (20, fame_y))

    prestige_ico = get_icon("prestige", fame_sz)
    if prestige_ico:
        px = 20 + fame_sz + 8 if fame_img else 20
        canvas.alpha_composite(prestige_ico, (px, fame_y))
        tp = p.get("totalPrestigeLevel")
        if tp is not None:
            text(draw, (px + fame_sz // 2, fame_y + fame_sz // 2), str(tp), 16, anchor="mm", stroke=2)

    # 3. Battle card panel + 2x7 stats grid
    px0, py0, px1, py1 = 20, 205 - 55, W - 20, 695 - 55
    card_path = pick_battlecard(p)
    panel = load_local(card_path) if card_path else None
    if panel:
        canvas.alpha_composite(panel.resize((px1 - px0, py1 - py0), Image.LANCZOS), (px0, py0))
    else:
        draw.rounded_rectangle(
            (px0, py0, px1, py1),
            radius=28,
            fill=(150, 25, 35, 255),
            outline=(0, 0, 0, 255),
            width=5,
        )

    bs = p.get("brawlers", [])
    nb = len(bs)
    owned = f"{nb}/{TOTAL_BRAWLERS}" if TOTAL_BRAWLERS else f"{nb}"
    stats = battle_stats or {}
    battles_tracked = int(stats.get("battles_tracked", 0) or 0)
    win_rate = float(stats.get("win_rate", 0.0) or 0.0)
    cells = [
        ("Trophies", n(p.get("trophies", 0)), "trophy"),
        ("Highest", n(p.get("highestTrophies", 0)), "highest"),
        ("Ranked", n(p.get("highestAllTimeRankedElo", p.get("rankedElo", 0))), "ranked"),
        ("3 vs 3", n(p.get("3vs3Victories", 0)), "3v3"),
        ("Solo", n(p.get("soloVictories", 0)), "solo"),
        ("Duo", n(p.get("duoVictories", 0)), "duo"),
        ("Brawlers", owned, "brawlers"),
        ("Power 11", n(sum(1 for b in bs if b.get("power") == 11)), "power11"),
        ("Star Powers", f"{sum(len(b.get('starPowers', [])) for b in bs)}/{2 * nb}", "starpower"),
        ("Gadgets", f"{sum(len(b.get('gadgets', [])) for b in bs)}/{2 * nb}", "gadget"),
        ("Gears", f"{sum(len(b.get('gears', [])) for b in bs)}/{6 * nb}", "gear"),
        ("Hypercharges", f"{sum(len(b.get('hyperCharges', [])) for b in bs)}/{nb}", "hypercharge"),
        ("Battles Tracked", n(battles_tracked), "battlesTracked"),
        ("Win Rate", f"{win_rate:.1f}%", "winrate"),
    ]

    col_ranges = [(px0 + 18, px0 + (px1 - px0) // 2 - 8), (px0 + (px1 - px0) // 2 + 8, px1 - 18)]
    top0, pitch = 229, 52  # row 1 anchored at y=229; tighten `pitch` as needed
    best_rank = p.get("highestAllTimeRankedRank") or p.get("rankedRank") or 0
    rank_img = get_rank_icon(int(best_rank), RANKED_ICON_SIZE)

    for i, (label, value, icon_name) in enumerate(cells):
        col, row = i % 2, i // 2
        cx0, cx1 = col_ranges[col]
        y = top0 + row * pitch
        shade(canvas, (cx0, y + 14, cx1, y + 48), 10, PLATE_ALPHA)
        paste_icon(canvas, icon_name, (cx0 + 4, y + 10), 42)
        text_cx = cx0 + 48 + (cx1 - cx0 - 48) // 2
        text(draw, (text_cx, y + 5), label, 15, anchor="ma", stroke=2)
        text(draw, (text_cx, y + 23), value, 18, anchor="ma", stroke=1)
        if label == "Ranked" and rank_img:
            vw = draw.textlength(value, font=get_font(17))
            rx = int(text_cx - vw / 2 - rank_img.width - 4)
            ry = y + 23 + 8 - rank_img.height // 2
            canvas.alpha_composite(rank_img, (rx, ry))

    # 4. Featured brawler trophies + win streak bar (moves up with py1)
    bar_y = py1 + 16
    if brawler:
        t_px0, t_px1 = 48, 345
        t_py1 = bar_y + 38
        shade(canvas, (t_px0, bar_y, t_px1, t_py1), 19, PLATE_ALPHA)
        paste_icon(canvas, "trophy", (t_px0 - 18, bar_y - 4), 46)

        b_prestige = images.get("brawler_prestige")
        badge_w = 0
        if b_prestige:
            bp = b_prestige.copy()
            bp.thumbnail((42, 42), Image.LANCZOS)
            badge_w = bp.width
            canvas.alpha_composite(bp, (t_px1 - badge_w - 6, bar_y + (38 - bp.height) // 2))

        t_cx = (t_px0 + 28 + t_px1 - badge_w - 8) // 2
        text(
            draw,
            (t_cx, bar_y + 19),
            f"{n(brawler.get('trophies', 0))} ({n(brawler.get('highestTrophies', 0))})",
            20,
            anchor="mm",
            stroke=2,
        )

    streak = max((b.get("maxWinStreak", 0) for b in bs), default=0)
    paste_icon(canvas, "flame", (385, bar_y - 2), 42)
    text(draw, (434, bar_y + 19), str(streak), 22, anchor="lm", stroke=2)

    # 5. Featured brawler render at bottom
    cx_model = W // 2
    shade(canvas, (cx_model - 130, H - 56, cx_model + 130, H - 18), 18, 90)
    model = images.get("brawler")
    if model:
        m = model.copy()
        m.thumbnail((440, 320), Image.LANCZOS)
        canvas.alpha_composite(m, (cx_model - m.width // 2, H - 24 - m.height))

    # 6. Rounded outer corners
    mask = Image.new("L", PORTRAIT_CANVAS, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=28, fill=255)
    canvas.putalpha(mask)

    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()

async def build_card_bytes(
    p: dict,
    brawler_name: Optional[str] = None,
    background: Optional[str] = None,
    club_badge_id: Optional[int] = None,
    battle_stats: Optional[dict] = None,
    orientation: str = "landscape",
) -> bytes:
    brawler = pick_brawler(p, brawler_name)
    icon_id = (p.get("icon") or {}).get("id")
    # the player endpoint has no badge id; pass it in (from the club endpoint) to show the badge
    badge_id = club_badge_id
    brawler_id = brawler["id"] if brawler else None
    prestige_level = (
        brawler_prestige_from_trophies(brawler.get("trophies", 0))
        if brawler
        else 0
    )

    async def none():
        return None

    profile, club_img, model, prestige_img = await asyncio.gather(
        fetch_image(PROFILE_ICON_URL.format(id=icon_id)) if icon_id else none(),
        fetch_image(CLUB_BADGE_URL.format(id=badge_id)) if badge_id else none(),
        fetch_brawler_image(brawler_id) if brawler_id is not None else none(),
        fetch_image(BRAWLER_PRESTIGE_URL.format(id=brawler_id, level=prestige_level)) if brawler_id is not None else none(),
    )
    images = {
        "profile": profile,
        "club": club_img,
        "brawler": model,
        "brawler_prestige": prestige_img,
    }
    
    if orientation == "portrait":
        return await asyncio.to_thread(
            render_portrait_sync, p, brawler, images, background, battle_stats
        )

    return await asyncio.to_thread(
        render_sync, p, brawler, images, background, battle_stats
    )

async def build_card_file(
    p: dict,
    brawler_name: Optional[str] = None,
    background: Optional[str] = None,
    club_badge_id: Optional[int] = None,
    battle_stats: Optional[dict] = None,
) -> Optional[discord.File]:
    """Returns a discord.File named profile_card.png, or None if rendering failed."""
    try:
        data = await build_card_bytes(
            p, brawler_name, background, club_badge_id, battle_stats
        )
    except Exception:
        log.exception("Profile card render failed")
        return None
    return discord.File(io.BytesIO(data), filename="profile_card.png")


# ---------------------------------------------------------------------
# /image-me
# ---------------------------------------------------------------------
IMAGE_MODES: list[tuple[str, str]] = [
    ("player", "Player Image"),
    ("brawler", "Brawler Image"),
    ("rank", "Rank Image"),
]

MODE_LABELS: dict[str, str] = dict(IMAGE_MODES)


def _build_mode_options(current_mode: str) -> list[discord.SelectOption]:
    return [
        discord.SelectOption(label=label, value=value)
        for value, label in IMAGE_MODES
        if value != current_mode
    ]


class ImageModeSelect(discord.ui.Select):
    def __init__(self, current_mode: str):
        active_label = MODE_LABELS.get(current_mode, current_mode)
        options = _build_mode_options(current_mode)
        super().__init__(
            placeholder=f"{active_label}",
            min_values=1,
            max_values=1,
            options=options,
            disabled=len(options) == 0,
        )

    async def callback(self, interaction: discord.Interaction):
        view: "ImageSwitcherView" = self.view
        selected = self.values[0]

        await interaction.response.defer()

        # Hide the dropdown while keeping the existing image and no status text
        view.clear_items()
        await interaction.edit_original_response(
            content=None,
            view=view,
        )

        try:
            file = await view.render_for_mode(selected)
        except Exception:
            log.exception("Failed switching image mode to %s", selected)
            view.set_active_mode(view.current_mode)
            await interaction.edit_original_response(
                content=None,
                view=view,
            )
            return await interaction.followup.send(
                "❌ Couldn't generate that image right now.", ephemeral=True
            )

        view.set_active_mode(selected)
        await interaction.edit_original_response(
            content=None,
            attachments=[file],
            view=view,
        )

ORIENTATION_EMOJIS: dict[str, str] = {
    "landscape": "<:landscapeMode:1578520761914761281>",
    "portrait": "<:portraitMode:1578520763957252117>",
}

ORIENTATION_STYLES: dict[str, discord.ButtonStyle] = {
    "landscape": discord.ButtonStyle.success,
    "portrait": discord.ButtonStyle.danger,
}


class OrientationButton(discord.ui.Button):
    def __init__(self, orientation: str, active_orientation: str):
        super().__init__(
            emoji=ORIENTATION_EMOJIS.get(orientation),
            style=ORIENTATION_STYLES.get(orientation, discord.ButtonStyle.secondary),
            disabled=(orientation == active_orientation),
        )
        self.orientation = orientation

    async def callback(self, interaction: discord.Interaction):
        view: "ImageSwitcherView" = self.view  # type: ignore[assignment]
        await interaction.response.defer()

        view.clear_items()
        await interaction.edit_original_response(content=None, view=view)

        try:
            file = await view.render_for_mode(
                view.current_mode,
                orientation=self.orientation,
            )
        except Exception:
            log.exception(
                "Failed switching orientation to %s for mode %s",
                self.orientation,
                view.current_mode,
            )
            view.rebuild_items()
            await interaction.edit_original_response(content=None, view=view)
            return await interaction.followup.send(
                "❌ Couldn't generate that image right now.", ephemeral=True
            )

        view.orientation = self.orientation
        view.rebuild_items()
        await interaction.edit_original_response(
            content=None,
            attachments=[file],
            view=view,
        )


class ImageSwitcherView(discord.ui.View):
    def __init__(
        self,
        author_id: int,
        player_data: dict,
        brawler_name: Optional[str],
        background: Optional[str],
        club_badge_id: Optional[int],
        battle_stats: Optional[dict],
        initial_mode: str = "player",
        initial_orientation: str = "landscape",
        timeout: float = 120.0,
    ):
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.player_data = player_data
        self.brawler_name = brawler_name
        self.background = background
        self.club_badge_id = club_badge_id
        self.battle_stats = battle_stats
        self.current_mode = initial_mode
        self.orientation = initial_orientation
        self.message: Optional[discord.Message] = None

        self.rebuild_items()

    def rebuild_items(self) -> None:
        self.clear_items()
        self.select = ImageModeSelect(self.current_mode)
        self.add_item(self.select)
        self.add_item(OrientationButton("landscape", self.orientation))
        self.add_item(OrientationButton("portrait", self.orientation))

    def set_active_mode(self, mode: str) -> None:
        self.current_mode = mode
        self.rebuild_items()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Only the user who ran `/image-me` can use this dropdown.",
                ephemeral=True,
            )
            return False
        return True

    async def render_for_mode(
        self,
        mode: str,
        orientation: Optional[str] = None,
    ) -> discord.File:
        orient = orientation or self.orientation

        if mode == "player":
            data = await build_card_bytes(
                self.player_data,
                brawler_name=self.brawler_name,
                background=self.background,
                club_badge_id=self.club_badge_id,
                battle_stats=self.battle_stats,
                orientation=orient,
            )
            return discord.File(io.BytesIO(data), filename=f"profile_card_{orient}.png")

        if mode == "brawler":
            from brawler_card import build_brawler_card_bytes

            data = await build_brawler_card_bytes(
                self.player_data,
                battle_stats=self.battle_stats,
                orientation=orient,
            )
            return discord.File(io.BytesIO(data), filename=f"brawler_grid_{orient}.png")

        if mode == "rank":
            from rank_card import build_rank_card_bytes

            data = await build_rank_card_bytes(
                self.player_data,
                battle_stats=self.battle_stats,
                orientation=orient,
            )
            return discord.File(io.BytesIO(data), filename=f"rank_card_{orient}.png")

        raise ValueError(f"Unknown image mode: {mode}")

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

class CardCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_unload(self):
        await close_session()

    @app_commands.command(name="image-me", description="Generate a Brawl Stars profile card image")
    @app_commands.describe(
        brawler="Brawler to feature (default: your highest trophies)",
        tag="...or look up any player tag",
        background="Lobby background name (optional)",
    )
    async def image_me(
        self,
        interaction: discord.Interaction,
        brawler: Optional[str] = None,
        tag: Optional[str] = None,
        background: Optional[str] = None,
    ):
        import brawl  # loaded lazily so this file also works on its own

        await interaction.response.defer(thinking=True)
        core = self.bot.get_cog("BrawlCog")
        if core is None:
            return await interaction.followup.send("The Brawl Stars module isn't loaded.")

        if tag:
            ptag = brawl.normalize_tag(tag)
            if not ptag:
                return await interaction.followup.send("That doesn't look like a valid player tag.")
        else:
            row = await core.get_link(interaction.user.id)
            if not row:
                return await interaction.followup.send(
                    "You haven't verified an account yet. Use `/verify`, or pass a `tag`."
                )
            ptag = row[0]

        try:
            p = await core.get_player(ptag)
            try:
                battle_stats = await core.sync_player_battles(p)
            except brawl.BrawlAPIError:
                from battle_tracker import get_player_battle_stats

                battle_stats = await get_player_battle_stats(brawl.DB_PATH, ptag)
        except brawl.BrawlAPIError as e:
            return await interaction.followup.send(f"❌ {e.message}")

        badge_id = None
        club_tag = (p.get("club") or {}).get("tag")
        if club_tag:
            try:
                badge_id = (await core.get_club(club_tag)).get("badgeId")
            except Exception:
                pass

        view = ImageSwitcherView(
            author_id=interaction.user.id,
            player_data=p,
            brawler_name=brawler,
            background=background,
            club_badge_id=badge_id,
            battle_stats=battle_stats,
            initial_mode="player",
            timeout=120.0,
        )
        file = await view.render_for_mode("player")
        if not file:
            return await interaction.followup.send("❌ Couldn't generate the image. Check the bot's logs.")

        view.message = await interaction.followup.send(file=file, view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(CardCog(bot))