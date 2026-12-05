# Desert Shadows Discord Bot

A private Discord bot for the **Desert Shadows** Brawl Stars community. It verifies members by their in-game account, keeps their Discord roles in sync with their club and trophies, logs club activity, and shows Brawl Stars stats as embeds and generated image cards. It also runs the server's role menus and event logging.

## Features

- **Verification**: members link a Brawl Stars tag. Ownership is proven by changing the profile icon (`VERIFY_MODE = "icon"`). The `approval`, `code` and `open` modes are also available.
- **Role sync**: verified, not-in-club, club position and trophy-tier roles. All linked members are re-synced once a day at 08:00 UTC, and roles are restored when a linked member rejoins.
- **Club logs**: joins, leaves, role changes and club info changes, checked every 5 minutes.
- **Stats**:
  - `/me` shows a BrawlTools-style embed and profile card.
  - `/club` shows club statistics with a roster card image.
- **Image cards** (Pillow): a player profile card, a brawler grid, a prestige/rank grid and a club roster card. Each comes in landscape and portrait.
- **Battle tracking**: battle logs are stored so the bot can show battles tracked, win rate, and trophies earned today, this week, this season and last season.
- **Server tools**: custom embeds, timezone/notification/age role menus, auto-roles on join, and message/voice/role event logging.

## Commands

### Everyone

| Command | Description |
|---|---|
| `/verify <tag>` | Link your Brawl Stars account |
| `/update` | Re-check your data and update roles |
| `/accounts` | Show your linked account |
| `/unlink` | Unlink your account and remove its roles |
| `/profile [member] [tag]` | Show a Brawl Stars profile |
| `/me [tag]` | Statistics embed and profile card |
| `/club [tag]` | Club statistics and roster card (defaults to your verified club) |
| `/image-me [brawler] [tag] [background]` | Profile card image. A dropdown switches between Player, Brawler and Rank images, and buttons switch landscape/portrait. |
| `/image-club [tag] [background]` | Club roster card image, with landscape/portrait buttons |

### Staff and admin

| Command | Permission | Description |
|---|---|---|
| `/verifypanel` | Administrator | Post the verification panel |
| `/whois` | Manage Roles | Show which tag a member verified with |
| `/forcelink`, `/forceunlink` | Administrator | Link or unlink a member without the icon check |
| `/syncall` | Administrator | Re-sync every linked member now |
| `/clublogtest` | Administrator | Preview the club log messages |
| `/emojilist` | Administrator | List the bot's application emojis |
| `/rawplayer` | Administrator | Dump raw API data for a player |
| `/embed` | Administrator | Create a custom embed |
| `/timezoneroles`, `/notificationroles`, `/ageroles` | Administrator | Post persistent role dropdown menus |
| `/setlogchannel` | Administrator | Set the message log channel |
| `/setautoroles` | Administrator | Set roles given on join |

## Project structure

```
bot.py             Entry point: Flask health endpoint, role menus, event logging, admin tools
brawl.py           Main cog: config, verification, role sync, club logs, /me, /club
card.py            Profile card renderer and /image-me (player image, mode and orientation switcher)
brawler_card.py    Brawler grid image: power, star powers, gadgets, hypercharges
rank_card.py       Prestige/rank grid image, one tile per brawler
club_card.py       Club roster card renderer and /image-club
battle_tracker.py  Battle and club-membership tables, win rules, trophy windows
tursodb.py         Small aiosqlite-style wrapper that talks to Turso (falls back to local SQLite)
requirements.txt
assets/
  fonts/           LilitaOne-Regular.ttf
  lobby/           Random profile card backgrounds
  battlecard/      Stats panel art, named like icon_ranked_bronze_card.png
  icons/           Small stat icons
  fame/            Fame tier icons: icon_fame_<tier>_<1-3>.png
  ranked/          Ranked icons: bronze1, silver1, ... legendary1
  prestige/        Brawler prestige badges
  models/          Optional local brawler renders (<brawler id>.png)
  club_bg/         Optional club card backgrounds (falls back to lobby/)
```

## Configuration

Edit the config block at the top of `brawl.py`:

- Guild, log channel and sync log channel IDs
- `VERIFY_MODE`
- Verified, not-in-club, club-position and trophy-tier role IDs
- `CLUBS` and `CLUB_LOG_CHANNELS`
- `CLUB_LOG_INTERVAL_MINUTES` and `BATTLELOG_CACHE_SECONDS`

Command visuals are tuned with the constants at the top of `card.py`, such as `PLATE_ALPHA` and the fame, prestige and ranked icon sizes.

### Environment variables

| Variable | Required | Purpose |
|---|---|---|
| `DISCORD_TOKEN` | Yes | Discord bot token |
| `BRAWL_API_TOKEN` | Yes | Brawl Stars API key. Without it the Brawl commands do not load. |
| `TURSO_DATABASE_URL` | Recommended | Turso database URL (`libsql://...`) |
| `TURSO_AUTH_TOKEN` | Recommended | Turso token (read & write) |
| `DB_PATH` | No | Local SQLite file when Turso is not configured (default `bot_data.db`) |
| `BS_API_BASE` | No | API base URL (default `https://bsproxy.royaleapi.dev/v1`) |
| `PORT` | No | Health endpoint port (default `10000`) |

Never commit these values. Keep them in the host's environment settings or a local `.env` file that is git-ignored.

## Brawl Stars API key

The official API is IP-locked. By default the bot goes through the free [RoyaleAPI proxy](https://docs.royaleapi.com/proxy.html), so create your key at [developer.brawlstars.com](https://developer.brawlstars.com) and allow the proxy's IP address listed in the RoyaleAPI docs. If you host on a static IP, allow that IP instead and set `BS_API_BASE=https://api.brawlstars.com/v1`.

## Database

Persistent data lives in these tables:

- `links`: Discord user to player tag
- `requests`: pending approval requests
- `club_snapshots`: last known club state, used for club logs
- `battles`: tracked battles, unique per player, battle time and brawler
- `club_memberships`: club membership history for battle stats

Render's free filesystem is wiped on restart, so a local SQLite file would lose verified links. Use [Turso](https://turso.tech) instead. When `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` are set, `tursodb.py` sends queries to Turso over HTTP. Without them it uses a local SQLite file, which is fine for running on your own computer.

Back up the `links` table now and then, for example with a Turso export.

Battle windows use the America/New_York day, a week starting on Sunday, and a season starting on the 1st of each month at 08:00 UTC.

## Running locally

```bash
pip install -r requirements.txt
export DISCORD_TOKEN=...
export BRAWL_API_TOKEN=...
python bot.py
```

The bot syncs its slash commands on startup. Application emojis used in embeds must be uploaded to the bot in the Discord developer portal. This includes `landscapeMode` and `portraitMode`, used by the image orientation buttons. `/emojilist` shows the ones it can see.

## Deploying on Render

1. Create a **Web Service** from this repository.
2. Build command: `pip install -r requirements.txt`
3. Start command: `python bot.py`
4. Add the environment variables above.
5. Add an [UptimeRobot](https://uptimerobot.com) HTTP monitor for the service URL. The Flask endpoints (`/` and `/health`) keep the free instance from spinning down after 15 minutes idle.

If slash commands are missing after a deploy, check the logs for `BRAWL_API_TOKEN not set`.

## Known to-do

- Use `send_error` / `send_private` for all error replies in `/me`, `/profile` and `/image-me`, so they are ephemeral.