import asyncio
import io
import logging
import math
from typing import Optional
from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageOps

import card

log = logging.getLogger("brawler_card")

MARGIN_X = 4
TOP_BAR_H = 138
BOTTOM_PAD = 4
GRID_COLS = 10
TILE_GAP_X = 2
TILE_GAP_Y = 2
TILE_W = 154
TILE_H = 82
WIDTH = 2 * MARGIN_X + GRID_COLS * TILE_W + (GRID_COLS - 1) * TILE_GAP_X

PORTRAIT_GRID_COLS = 5
PORTRAIT_TOP_BAR_H = 215  # Tall enough for title + 4 rows of stat pills


# Rarity keys & background colors
RARITY_COLORS: dict[str, tuple[int, int, int]] = {
    "starting": (183, 236, 255),
    "rare": (96, 255, 84),
    "super_rare": (91, 178, 255),
    "epic": (217, 80, 255),
    "mythic": (247, 97, 114),
    "legendary": (254, 241, 31),
    "ultra_legendary": (255, 145, 45),
}

# Map brawler ID -> rarity key in RARITY_COLORS
BRAWLER_RARITY: dict[int, str] = {
    16000000: "starting",  # Shelly
    16000001: "rare",  # Colt
    16000002: "rare",  # Bull
    16000003: "rare",  # Brock
    16000004: "super_rare",  # Rico
    16000005: "legendary",  # Spike
    16000006: "rare",  # Barley
    16000007: "super_rare",  # Jessie
    16000008: "rare",  # Nita
    16000009: "super_rare",  # Dynamike
    16000010: "rare",  # El Primo
    16000011: "mythic",  # Mortis
    16000012: "legendary",  # Crow
    16000013: "rare",  # Poco
    16000014: "epic",  # Bo
    16000015: "epic",  # Piper
    16000016: "epic",  # Pam
    16000017: "mythic",  # Tara
    16000018: "super_rare",  # Darryl
    16000019: "super_rare",  # Penny
    16000020: "epic",  # Frank
    16000021: "mythic",  # Gene
    16000022: "super_rare",  # Tick
    16000023: "legendary",  # Leon
    16000024: "rare",  # Rosa
    16000025: "super_rare",  # Carl
    16000026: "epic",  # Bibi
    16000027: "super_rare",  # 8-Bit
    16000028: "legendary",  # Sandy
    16000029: "epic",  # Bea
    16000030: "epic",  # Emz
    16000031: "mythic",  # Mr. P
    16000032: "mythic",  # Max
    16000034: "super_rare",  # Jacky
    16000035: "epic",  # Gale
    16000036: "epic",  # Nani
    16000037: "mythic",  # Sprout
    16000038: "legendary",  # Surge
    16000039: "epic",  # Colette
    16000040: "legendary",  # Amber
    16000041: "mythic",  # Lou
    16000042: "mythic",  # Byron
    16000043: "epic",  # Edgar
    16000044: "mythic",  # Ruffs
    16000045: "epic",  # Stu
    16000046: "epic",  # Belle
    16000047: "mythic",  # Squeak
    16000048: "epic",  # Grom
    16000049: "mythic",  # Buzz
    16000050: "epic",  # Griff
    16000051: "epic",  # Ash
    16000052: "legendary",  # Meg
    16000053: "epic",  # Lola
    16000054: "mythic",  # Fang
    16000056: "mythic",  # Eve
    16000057: "mythic",  # Janet
    16000058: "epic",  # Bonnie
    16000059: "mythic",  # Otis
    16000060: "epic",  # Sam
    16000061: "super_rare",  # Gus
    16000062: "mythic",  # Buster
    16000063: "legendary",  # Chester
    16000064: "mythic",  # Gray
    16000065: "epic",  # Mandy
    16000066: "mythic",  # R-T
    16000067: "mythic",  # Willow
    16000068: "epic",  # Maisie
    16000069: "epic",  # Hank
    16000070: "legendary",  # Cordelius
    16000071: "mythic",  # Doug
    16000072: "epic",  # Pearl
    16000073: "mythic",  # Chuck
    16000074: "mythic",  # Charlie
    16000075: "mythic",  # Mico
    16000076: "legendary",  # Kit
    16000077: "epic",  # Larry & Lawrie
    16000078: "mythic",  # Melodie
    16000079: "epic",  # Angelo
    16000080: "legendary",  # Draco
    16000081: "mythic",  # Lily
    16000082: "epic",  # Berry
    16000083: "mythic",  # Clancy
    16000084: "mythic",  # Moe
    16000085: "legendary",  # Kenji
    16000086: "epic",  # Shade
    16000087: "mythic",  # Juju
    16000089: "epic",  # Meeple
    16000090: "mythic",  # Ollie
    16000091: "mythic",  # Lumi
    16000092: "mythic",  # Finx
    16000093: "mythic",  # Jae-Yong
    16000094: "ultra_legendary",  # Kaze
    16000095: "mythic",  # Alli
    16000096: "epic",  # Trunk
    16000097: "mythic",  # Mina
    16000098: "mythic",  # Ziggy
    16000099: "legendary",  # Pierce
    16000100: "mythic",  # Gigi
    16000101: "mythic",  # Glowy
    16000102: "ultra_legendary",  # Sirius
    16000103: "mythic",  # Najia
    16000104: "mythic",  # Damian
    16000105: "mythic",  # Starr Nova
    16000106: "epic",  # Bolt
    16000107: "legendary",  # Nori
    16000108: "mythic",  # Wendy
    16000109: "mythic",  # Cosmo
    16000110: "mythic",  # Vince
    16000111: "legendary",  # Thunder Frogs
    16000112: "mythic",  # Rey
    16000113: "mythic",  # Ruby
}

RANK_ID_TO_SLUG: dict[int, str] = {
    1: "bronze1",
    2: "bronze2",
    3: "bronze3",
    4: "silver1",
    5: "silver2",
    6: "silver3",
    7: "gold1",
    8: "gold2",
    9: "gold3",
    10: "diamond1",
    11: "diamond2",
    12: "diamond3",
    13: "mythic1",
    14: "mythic2",
    15: "mythic3",
    16: "legendary1",
    17: "legendary2",
    18: "legendary3",
    19: "masters1",
    20: "masters2",
    21: "masters3",
    22: "pro",
}

FAME_TIERS: list[str] = [
    "global",
    "lunar",
    "martian",
    "saturnal",
    "solar",
    "meteoric",
    "alien",
    "starr force",
]

FAME_SUB: dict[str, int] = {
    "I": 1,
    "II": 2,
    "III": 3,
}


def _rarity_rgb(b: dict) -> tuple[int, int, int]:
    bid = int(b.get("id") or 0)
    key = BRAWLER_RARITY.get(bid, "epic")
    return RARITY_COLORS.get(key, (120, 120, 140))


def _extract_localized_name(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        s = val.strip()
        # Handle stringified JsonLocalizedName{...} if present
        if s.startswith("JsonLocalizedName") and ("name=" in s or "en=" in s):
            for key in ("en=", "name=", "value=", "text="):
                if key in s:
                    part = s.split(key, 1)[1]
                    for sep in (",", "}", "'", '"'):
                        part = part.split(sep, 1)[0]
                    part = part.strip(" '\"}")
                    if part:
                        return part
        return "" if s.lower() in {"none", "null", "unranked"} else s
    if isinstance(val, dict):
        for k in ("en", "name", "value", "text", "label"):
            v = val.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ""
    for attr in ("en", "name", "value", "text"):
        v = getattr(val, attr, None)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _rank_slug_from_data(rank_id: object, rank_name_obj: object) -> str:
    name_str = _extract_localized_name(rank_name_obj).lower()
    if name_str:
        roman_map = {"i": "1", "ii": "2", "iii": "3"}
        parts = name_str.replace("-", " ").replace("_", " ").split()
        if len(parts) >= 2 and parts[-1] in roman_map:
            parts[-1] = roman_map[parts[-1]]
        slug = "".join(ch for ch in "".join(parts) if ch.isalnum())
        if slug:
            return slug

    if rank_id is not None:
        try:
            rid = int(rank_id)
            if rid in RANK_ID_TO_SLUG:
                return RANK_ID_TO_SLUG[rid]
            if (rid + 1) in RANK_ID_TO_SLUG:
                return RANK_ID_TO_SLUG[rid + 1]
        except (TypeError, ValueError):
            pass

    return ""


def _get_ranked_icon_from_data(rank_id: object, rank_name_obj: object, size: int) -> Optional[Image.Image]:
    slug = _rank_slug_from_data(rank_id, rank_name_obj)
    if not slug:
        return None

    candidates = [
        slug,
        slug.replace("_", ""),
        f"rank_{slug}",
        f"ranked_{slug}",
    ]
    ranked_dirs = [
        Path(getattr(card, "ASSETS_DIR", "assets")) / "ranked",
        Path("assets") / "ranked",
    ]

    for r_dir in ranked_dirs:
        if not r_dir.exists():
            continue
        for cand in candidates:
            p = r_dir / f"{cand}.png"
            if p.exists():
                try:
                    with Image.open(p) as im:
                        return ImageOps.contain(im.convert("RGBA"), (size, size), Image.LANCZOS)
                except Exception:
                    return None

    return card.get_icon(slug, size)

def _assets_root() -> Path:
    base = Path(getattr(card, "ASSETS_DIR", "assets"))
    return base if base.exists() else Path("assets")

def _load_png(path: Path, size: int) -> Optional[Image.Image]:
    if not path.exists():
        return None
    try:
        with Image.open(path) as im:
            return ImageOps.contain(im.convert("RGBA"), (size, size), Image.LANCZOS)
    except Exception:
        return None

def _parse_fame_key(fame_raw: object) -> Optional[str]:
    if fame_raw is None:
        return None

    # Allow passing a pre-formatted key like "icon_fame_6_3"
    if isinstance(fame_raw, str) and fame_raw.strip().lower().startswith("icon_fame_"):
        return fame_raw.strip().lower().removesuffix(".png")

    text = _extract_localized_name(fame_raw)
    if not text:
        if isinstance(fame_raw, dict):
            parts = [
                str(fame_raw.get(k)).strip()
                for k in ("tier", "name", "title", "fame", "sub", "roman", "level", "rank")
                if fame_raw.get(k) not in (None, "")
            ]
            text = " ".join(parts)
        elif not isinstance(fame_raw, (int, float)):
            text = str(fame_raw).strip()

    if not text:
        return None

    normalized = text.upper().replace("_", " ").replace("-", " ")
    tokens = normalized.split()

    tier_idx: Optional[int] = None
    sub_idx: Optional[int] = None

    # Match multi-word and single-word tier names
    joined_lower = " ".join(t.lower() for t in tokens)
    for idx, tier_name in enumerate(FAME_TIERS, start=1):
        if tier_name in joined_lower:
            tier_idx = idx
            break

    # Match roman numeral I/II/III or numeric 1/2/3 (avoiding tier numbers if any)
    for tok in reversed(tokens):
        if tok in FAME_SUB:
            sub_idx = FAME_SUB[tok]
            break
        if tok in {"1", "2", "3"}:
            sub_idx = int(tok)
            break

    if tier_idx is not None and sub_idx is not None:
        return f"icon_fame_{tier_idx}_{sub_idx}"

    return None


def _get_fame_icon(fame_raw: object, size: int) -> Optional[Image.Image]:
    fame_dir = _assets_root() / "fame"
    key = _parse_fame_key(fame_raw)

    if key:
        if fame_dir.exists():
            icon = _load_png(fame_dir / f"{key}.png", size)
            if icon:
                return icon
        fallback = card.get_icon(key, size)
        if fallback:
            return fallback

    if fame_dir.exists():
        pngs = sorted(fame_dir.glob("icon_fame_*.png")) or sorted(fame_dir.glob("*.png"))
        if pngs:
            return _load_png(pngs[0], size)

    return card.get_icon("fame", size)

def _get_prestige_icon(size: int) -> Optional[Image.Image]:
    prestige_path = _assets_root() / "icon" / "prestige.png"
    icon = _load_png(prestige_path, size)
    if icon:
        return icon
    return card.get_icon("prestige", size)

def _count_prestiges(p: dict, brawlers: list[dict], battle_stats: Optional[dict]) -> int:
    brawler_total = 0
    found_on_brawler = False

    for b in brawlers:
        if not isinstance(b, dict):
            continue
        for key in ("prestiges", "prestige", "prestigeLevel", "prestige_level", "prestigeTier", "prestige_tier"):
            val = b.get(key)
            if val is None:
                continue
            found_on_brawler = True
            if isinstance(val, (list, tuple, set, dict)):
                brawler_total += len(val)
            else:
                try:
                    brawler_total += max(0, int(val))
                except (TypeError, ValueError):
                    pass

    if found_on_brawler:
        return brawler_total

    for src in (p, battle_stats or {}):
        if not isinstance(src, dict):
            continue
        for key in ("prestiges", "prestige", "totalPrestiges", "total_prestiges"):
            val = src.get(key)
            if val is not None:
                try:
                    return max(0, int(val))
                except (TypeError, ValueError):
                    pass

    return 0


def _get_random_lobby_bg(width: int, height: int) -> Optional[Image.Image]:
    here = Path(__file__).resolve().parent
    card_assets = getattr(card, "ASSETS_DIR", None)

    search_roots: list[Path] = []
    if card_assets:
        p = Path(card_assets)
        search_roots.append(p if p.is_absolute() else here / p)
        search_roots.append(p)
    search_roots.extend([here / "assets", Path("assets")])

    exts = {".png", ".jpg", ".jpeg", ".webp"}
    candidates: list[Path] = []
    seen_roots: set[Path] = set()

    for root in search_roots:
        resolved = root.resolve()
        if resolved in seen_roots:
            continue
        seen_roots.add(resolved)

        lobby_dir = resolved / "lobby"
        if lobby_dir.is_dir():
            candidates.extend(
                f for f in lobby_dir.rglob("*")
                if f.is_file() and f.suffix.lower() in exts
            )

    if not candidates:
        print(f"[brawler_card] No lobby images found in {[str(r / 'lobby') for r in search_roots]}")
        return None

    chosen = random.choice(candidates)
    try:
        with Image.open(chosen) as im:
            rgba = im.convert("RGBA")
            return ImageOps.fit(rgba, (width, height), method=Image.LANCZOS, centering=(0.5, 0.5))
    except Exception as exc:
        print(f"[brawler_card] Failed to load lobby bg {chosen}: {exc}")
        return None
    

def _draw_icon_pill(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    icon_key: str,
    value: str,
    icon_size: int = 24,
    rank_info: Optional[tuple[object, object]] = None,
    show_outline: bool = True,
    allow_icon_overflow: bool = False,
    plate_inset_left: int = 0,
) -> None:
    x0, y0, x1, y1 = box
    ph_box = max(1, y1 - y0)

    # True alpha plate via a temporary RGBA layer
    plate_alpha = 45  # 0 = invisible, 255 = solid
    plate_x0 = min(x1 - 1, x0 + max(0, plate_inset_left))
    plate_w = max(1, x1 - plate_x0)
    outline_alpha = 140 if show_outline else 0
    if plate_alpha > 0 or outline_alpha > 0:
        overlay = Image.new("RGBA", (plate_w, ph_box), (0, 0, 0, 0))
        o_draw = ImageDraw.Draw(overlay)
        o_draw.rounded_rectangle(
            (0, 0, plate_w - 1, ph_box - 1),
            radius=6,
            fill=(20, 18, 30, plate_alpha),
            outline=(0, 0, 0, outline_alpha),
            width=3,
        )
        canvas.alpha_composite(overlay, (plate_x0, y0))

    cy = (y0 + y1) // 2
    max_icon_h = max(14, (y1 - y0) - 4)
    eff_icon_size = icon_size if allow_icon_overflow else min(icon_size, max_icon_h)

    # 2. Icon lookup: ranked folder if rank_info is passed, otherwise standard assets icon
    if rank_info is not None:
        rank_id, rank_name_obj = rank_info
        icon = _get_ranked_icon_from_data(rank_id, rank_name_obj, eff_icon_size)
    else:
        icon = card.get_icon(icon_key, eff_icon_size)

    # 3. Paste icon on the left & shift text_left past it
    text_left = x0 + 6
    if icon:
        fitted = ImageOps.contain(icon.convert("RGBA"), (eff_icon_size, eff_icon_size), Image.LANCZOS)
        canvas.alpha_composite(
            fitted,
            (x0 + 5, cy - fitted.height // 2),
        )
        text_left = x0 + 5 + fitted.width + 4

    # 4. Center text horizontally in the remaining area right of the icon
    right_pad = 6
    avail_w = max(12, (x1 - right_pad) - text_left)
    text_center_x = text_left + avail_w // 2
    card.text(draw, (text_center_x, cy), value, 28, anchor="mm", stroke=1)


def _paste_small(
    canvas: Image.Image,
    img: Optional[Image.Image],
    box: tuple[int, int, int, int],
    owned: bool,
    unowned_alpha: float = 0.35,
) -> None:
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if img:
        fitted = ImageOps.contain(img.convert("RGBA"), (w, h), Image.LANCZOS)
        if not owned:
            fitted = ImageOps.grayscale(fitted).convert("RGBA")
            fitted.putalpha(fitted.getchannel("A").point(lambda a: int(a * unowned_alpha)))
        canvas.alpha_composite(fitted, (x0 + (w - fitted.width) // 2, y0 + (h - fitted.height) // 2))


def _draw_tile(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    b: dict,
    portrait: Optional[Image.Image],
    sp_imgs: list[Optional[Image.Image]],
    gd_imgs: list[Optional[Image.Image]],
) -> None:
    rgb = _rarity_rgb(b)
    draw.rounded_rectangle(
        (x, y, x + w, y + h),
        fill=(*rgb, 245),
        outline=(12, 12, 16, 255),
        width=2,
    )

    badge_size = 26
    icon_sz = 32
    icon_gap = 2
    grid_2x2_w = 2 * icon_sz + icon_gap
    grid_2x2_h = 2 * icon_sz + icon_gap
    grid_x = x + w - grid_2x2_w - 3
    grid_y = y + (h - grid_2x2_h) // 2

    # 1. Full-height portrait on the left without cutting off sides or shrinking small portraits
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

    # 2. Hypercharge icon (top-left): only draw when owned
    has_hc = bool(b.get("hyperCharges"))
    hc_x = x + 2
    hc_y = y + 2
    if has_hc:
        hc_icon = card.get_icon("hypercharge", badge_size)
        if hc_icon:
            _paste_small(
                canvas,
                hc_icon,
                (hc_x, hc_y, hc_x + badge_size, hc_y + badge_size),
                True,
            )
        else:
            draw.ellipse(
                (hc_x + 2, hc_y + 2, hc_x + 14, hc_y + 14),
                fill=(210, 75, 255, 245),
                outline=(0, 0, 0, 230),
                width=1,
            )

    # 3. Power level icon with centered number (bottom-left, same size as hypercharge icon)
    power = int(b.get("power") or 1)
    pwr_str = str(power)
    pwr_size = 26
    pwr_x = x + 2
    pwr_y = y + h - badge_size - 2
    pwr_icon = card.get_icon("powerlevel", pwr_size)
    if pwr_icon:
        canvas.alpha_composite(pwr_icon, (pwr_x, pwr_y))
    else:
        draw.rounded_rectangle(
            (pwr_x, pwr_y, pwr_x + pwr_size, pwr_y + pwr_size),
            radius=5,
            fill=(20, 20, 28, 235),
            outline=(0, 0, 0, 255),
            width=1,
        )

    pwr_font = card.get_font(13)
    bbox = pwr_font.getbbox(pwr_str, stroke_width=1)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    center_x = pwr_x + pwr_size // 2 - 1
    center_y = pwr_y + pwr_size // 2
    draw_x = int(round(center_x - text_w / 2 - bbox[0]))
    draw_y = int(round(center_y - text_h / 2 - bbox[1]))
    card.text(draw, (draw_x, draw_y), pwr_str, 13, anchor="lt", stroke=1)

    missing_sp_icon = card.get_icon("missing_sp", icon_sz)
    missing_gd_icon = card.get_icon("missing_gd", icon_sz)

    # 4. 2x2 grid on the right: top row = 2 Star Powers, bottom row = 2 Gadgets
    sp_owned_count = len(b.get("starPowers") or [])
    for col in range(2):
        owned = col < sp_owned_count
        img = (sp_imgs[col] if col < len(sp_imgs) else None) if owned else missing_sp_icon
        slot_x = grid_x + col * (icon_sz + icon_gap)
        _paste_small(canvas, img, (slot_x, grid_y, slot_x + icon_sz, grid_y + icon_sz), True if img else owned)

    gd_owned_count = len(b.get("gadgets") or [])
    row2_y = grid_y + icon_sz + icon_gap
    for col in range(2):
        owned = col < gd_owned_count
        img = (gd_imgs[col] if col < len(gd_imgs) else None) if owned else missing_gd_icon
        slot_x = grid_x + col * (icon_sz + icon_gap)
        _paste_small(canvas, img, (slot_x, row2_y, slot_x + icon_sz, row2_y + icon_sz), True if img else owned)


def render_brawler_grid_sync(
    p: dict,
    images: dict,
    battle_stats: Optional[dict] = None,
) -> bytes:
    W = 2 * MARGIN_X + GRID_COLS * TILE_W + (GRID_COLS - 1) * TILE_GAP_X
    brawlers = list(p.get("brawlers") or [])
    brawlers.sort(key=lambda b: (-int(b.get("trophies") or 0), b.get("name") or ""))

    rows = max(1, math.ceil(len(brawlers) / GRID_COLS))
    H = TOP_BAR_H + rows * TILE_H + max(0, rows - 1) * TILE_GAP_Y + BOTTOM_PAD
    size = (W, H)

    bg = _get_random_lobby_bg(W, H)
    if bg is not None:
        canvas = bg
    else:
        canvas = Image.new("RGBA", (W, H), (18, 16, 28, 255))

    draw = ImageDraw.Draw(canvas)

    # Header panel across full width W
    header_h = 132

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

    # 2. Fame (top) & Prestiges (bottom) column: larger icons, no background plate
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
    brawlers_with_buffies = 0
    for b in brawlers:
        buffies_data = b.get("buffies")
        if buffies_data and isinstance(buffies_data, dict):
            unlocked_here = sum(1 for v in buffies_data.values() if v is True)
            if unlocked_here > 0:
                brawlers_with_buffies += 1
                buffies_unlocked += unlocked_here

    buffies_val = buffies_unlocked

    # Highest ranked (prefer all-time highest, fallback to highest season)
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

    # Current ranked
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
        ("buffie", f"{card.n(buffies_val)}/{3 * 33}" if buffies_val else "0/0", None),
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

    # 10-column brawler grid with dynamic row count & height
    grid_top = TOP_BAR_H
    portraits = images.get("portraits") or {}
    sp_map = images.get("star_powers") or {}
    gd_map = images.get("gadgets") or {}

    for idx, b in enumerate(brawlers):
        col = idx % GRID_COLS
        row = idx // GRID_COLS
        tx = MARGIN_X + col * (TILE_W + TILE_GAP_X)
        ty = grid_top + row * (TILE_H + TILE_GAP_Y)
        bid = int(b.get("id") or 0)
        s_imgs = [sp_map.get(int(s["id"])) for s in (b.get("starPowers") or [])[:2] if s.get("id")]
        g_imgs = [gd_map.get(int(g["id"])) for g in (b.get("gadgets") or [])[:2] if g.get("id")]
        _draw_tile(canvas, draw, tx, ty, TILE_W, TILE_H, b, portraits.get(bid), s_imgs, g_imgs)

    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), fill=255)
    canvas.putalpha(mask)

    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()

def _draw_pill_row(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    pills: list[tuple[str, str, Optional[tuple]]],
    x0: int,
    x1: int,
    y0: int,
    pill_h: int = 34,
    icon_size: int = 32,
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


def render_brawler_grid_portrait_sync(
    p: dict,
    images: dict,
    battle_stats: Optional[dict] = None,
) -> bytes:
    # Scale tile width slightly if needed so 5 tiles + margins fit a comfortable portrait width
    p_tile_w = TILE_W
    p_tile_h = TILE_H
    p_gap_x = TILE_GAP_X
    p_gap_y = TILE_GAP_Y
    p_margin_x = MARGIN_X

    W = 2 * p_margin_x + PORTRAIT_GRID_COLS * p_tile_w + (PORTRAIT_GRID_COLS - 1) * p_gap_x
    brawlers = list(p.get("brawlers") or [])
    brawlers.sort(key=lambda b: (-int(b.get("trophies") or 0), b.get("name") or ""))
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

    _draw_pill_row(canvas, draw, row1_right, rows_x0, pills_x1, row1_y, pill_h=pill_h, icon_size=36, gap=6)
    _draw_pill_row(canvas, draw, row2_right, rows_x0, pills_x1, row2_y, pill_h=pill_h, icon_size=36, gap=6)

    left_pill_x0 = icon_box_x
    left_pill_x1 = rows_x0 - 6
    _draw_pill_row(canvas, draw, [row3_left], left_pill_x0, left_pill_x1, row3_y, pill_h=pill_h, icon_size=36, gap=0)
    _draw_pill_row(canvas, draw, row3_right, rows_x0, pills_x1, row3_y, pill_h=pill_h, icon_size=36, gap=6)

    _draw_pill_row(canvas, draw, [row4_left], left_pill_x0, left_pill_x1, row4_y, pill_h=pill_h, icon_size=36, gap=0)
    _draw_pill_row(canvas, draw, row4_right, rows_x0, pills_x1, row4_y, pill_h=pill_h, icon_size=36, gap=6)

    # 4. 5-column brawler grid
    grid_top = PORTRAIT_TOP_BAR_H
    portraits = images.get("portraits") or {}
    sp_map = images.get("star_powers") or {}
    gd_map = images.get("gadgets") or {}

    for idx, b in enumerate(brawlers):
        col = idx % PORTRAIT_GRID_COLS
        row = idx // PORTRAIT_GRID_COLS
        tx = p_margin_x + col * (p_tile_w + p_gap_x)
        ty = grid_top + row * (p_tile_h + p_gap_y)
        bid = int(b.get("id") or 0)
        s_imgs = [sp_map.get(int(s["id"])) for s in (b.get("starPowers") or [])[:2] if s.get("id")]
        g_imgs = [gd_map.get(int(g["id"])) for g in (b.get("gadgets") or [])[:2] if g.get("id")]
        _draw_tile(canvas, draw, tx, ty, p_tile_w, p_tile_h, b, portraits.get(bid), s_imgs, g_imgs)

    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), fill=255)
    canvas.putalpha(mask)

    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()

async def build_brawler_card_bytes(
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
            urls_to_fetch[f"p:{bid}"] = f"{card.CDN}/brawlers/portraits/{bid}.png"
        for sp in b.get("starPowers") or []:
            if sp.get("id") is not None:
                urls_to_fetch[f"sp:{sp['id']}"] = f"{card.CDN}/star-powers/regular/{sp['id']}.png"
        for gd in b.get("gadgets") or []:
            if gd.get("id") is not None:
                urls_to_fetch[f"gd:{gd['id']}"] = f"{card.CDN}/gadgets/regular/{gd['id']}.png"

    keys = list(urls_to_fetch.keys())
    fetched = await asyncio.gather(*(card.fetch_image(urls_to_fetch[k]) for k in keys))
    by_key = dict(zip(keys, fetched))

    portraits: dict[int, Optional[Image.Image]] = {}
    for b in brawlers:
        bid = b.get("id")
        if bid is not None:
            img = by_key.get(f"p:{bid}")
            if img is None:
                img = await card.fetch_image(f"{card.CDN}/brawlers/portrait/{bid}.png")
            if img is None:
                img = await card.fetch_image(f"{card.CDN}/brawlers/model/{bid}.png")
            portraits[int(bid)] = img

    images = {
        "profile": by_key.get("profile"),
        "portraits": portraits,
        "star_powers": {int(k[3:]): v for k, v in by_key.items() if k.startswith("sp:")},
        "gadgets": {int(k[3:]): v for k, v in by_key.items() if k.startswith("gd:")},
    }

    if orientation == "portrait":
        return await asyncio.to_thread(
            render_brawler_grid_portrait_sync, p, images, battle_stats
        )
    return await asyncio.to_thread(
        render_brawler_grid_sync, p, images, battle_stats
    )