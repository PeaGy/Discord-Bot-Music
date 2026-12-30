# AGENTS.md

This file applies to the entire repository. It is operational guidance for coding
agents; `README.md` remains the user-facing product documentation.

## Project intent

Peto is a Vietnamese-first Discord bot built on `discord.py`. It combines
music/voice playback, media downloads, Grok chat and memory, image tools,
gift-code notifications, and community utilities.
Preserve the existing conversational tone and Discord UX when making changes.
User-facing copy should normally be natural Vietnamese.

The production deployment is an Ubuntu VPS at `/home/ubuntu/peto`, managed by the
`peto.service` systemd unit. The same repository is also run on Windows for local
testing. Code must remain portable across both environments.

## Start here

Before editing:

1. Read the relevant module, its tests, `.env.example`, and the related README
   section.
2. Run `git status --short`. The worktree may contain user changes; do not discard,
   overwrite, or reformat unrelated work.
3. Search for an existing shared implementation before adding another one.
4. Make the smallest coherent change and update tests/documentation with it.

Primary commands:

```bash
python -m unittest discover -s tests
python bot.py
```

Run focused tests while iterating, for example:

```bash
python -m unittest tests.test_help tests.test_welcome
python -m unittest tests.test_guild_settings tests.test_settings_features_hub
python -m unittest tests.test_ytdlp_support tests.test_long_audio_source
```

Some tests intentionally log warnings while exercising fallback paths. The test
process must still end in `OK`. Network probes belong in `scripts/manual/` and are
not part of the normal unit suite.

## Repository map

- `bot.py`: entry point, Discord intents, automatic extension loading, presence,
  and bot-wide voice-state cleanup.
- `commands/`: slash commands and command groups.
- `features/`: event listeners, background jobs, AI, downloads, game systems, and
  rich Discord views.
- `music/`: per-guild state, player pipeline, controls, and Spotify integration.
- `music/lofi.py` / `features/lofi_radio.py`: optional 24/7 lofi channel for one server, playing local files
  built by `scripts/manual/build_lofi_library.py`.
- `cache_manager.py`: cached Opus and temporary MP3 downloads.
- `music/long_audio.py`: temporary local playback for long YouTube tracks.
- `ytdlp_support.py`: the single compatibility layer for yt-dlp proxy, JS runtime,
  PO-token provider, cookies, client selection, and transient retries.
- `user_memory.py` / `bot_memory.db`: personal AI history and memory.
- `memory_facts.py`: pure prompt/validation layer for evidence-backed memory facts.
- `features/coupon_codes.py`: gift-code tracker, DM subscriptions, and BD2 auto-redeem.
- `features/welcome.py` / `assets/welcome_teto.gif`: member welcome system.
- `features/presence_tracker.py`: allowlist-only Discord presence snapshots in RAM.
- `features/presence_gateway.py`: loopback aiohttp on `127.0.0.1:8767` serving
  `/api/presence/health` and `/api/presence/users/{id}` for peagy.com via Caddy.
- `guild_settings.py` / `guild_settings.db`: per-guild notification channels,
  roles, enablement, and legacy `.env` fallback handling.
- `moderation.py` / `moderation.db`: playful moderation storage, wording, and permission rules;
  `commands/moderation.py` holds the commands, jail building, and release loop; `record_card.py` draws
  the `/hoso` card with system fonts (blocking Pillow work, always call it in a thread).
- `jail_bot.py` / `features/jail_companion.py`: Bigdeck, an optional second Discord client in the same process
  that chats in the jail through DeepSeek with its own token and prompt. `blue_archive.py` looks characters up by
  name in a daily SchaleDB copy; keep it to combat data and keep the last good copy when a refresh fails.
  `jail_vision.py` prepares the one image he is shown when called; uncalled turns never fetch or send images,
  and every image is re-encoded first so EXIF data such as GPS never leaves the bot.
  `bigdeck_reactions/` holds his images outside Git (the repo is public); copy it to the VPS separately.
- `buckshot.py` / `buckshot_table.py`: Buckshot Roulette for inmates in `JAIL_CASINO_CHANNEL_ID`. The first file is
  pure rules plus the dealer, the second is the Discord table run by Bigdeck's client.
- `tests/`: offline-first unit and regression tests.
- `scripts/manual/`: opt-in diagnostics that may contact external services.

## Extension loading rule

`MusicBot.setup_hook()` loads every non-underscore `.py` file in both `commands/`
and `features/` as a Discord extension. Therefore every such file must expose:

```python
async def setup(bot: commands.Bot) -> None:
    ...
```

If a file is only a helper, either place it outside these two directories, prefix
the filename with `_`, or provide an intentional no-op `setup()`. Do not rely on
filesystem/load order: a feature must initialize its own schema and tolerate an
older database until other extensions finish loading.

Slash commands are globally synchronized in `setup_hook()`. Avoid renaming public
commands without an explicit product decision.

## Async and Discord rules

- Never block the event loop with yt-dlp, Pillow, synchronous SQLite work, large
  filesystem operations, or CPU-heavy parsing. Use `asyncio.to_thread()` or the
  existing async wrappers.
- Acknowledge interactions promptly. Use `defer()` followed by an edit/follow-up
  for downloads, AI calls, sync jobs, and other work that may exceed three seconds.
- Discord message content is limited to 2,000 characters. Embed descriptions are
  limited to 4,096 characters and all embeds in one message share a 6,000-character
  aggregate limit. Reuse the existing pagination/file fallbacks; do not silently
  truncate important answers.
- `commands/help.py` paginates long categories. Keep new help content within that
  mechanism.
- Pass explicit `AllowedMentions` when the bot intentionally pings a member/role.
  Never let external text create `@everyone` or arbitrary role pings.
- Catch expected Discord failures (`NotFound`, `Forbidden`, `HTTPException`) at
  network boundaries and log enough IDs to diagnose them without exposing tokens.
- Components V2 (`LayoutView`) and classic `View` are not interchangeable. Match
  the API expected by the target message/follow-up.

## Environment and secrets

Configuration is loaded from `.env` through `config.py`. When adding a setting:

1. Use a clear prefixed name.
2. Add a commented example and explanation to `.env.example`.
3. Pick a safe disabled/fallback default.
4. Update the concise README configuration list when the setting is user-facing.

Never print, commit, replace, or upload:

- `.env` or Discord/API tokens;
- `.xai_tokens.json` and lock files;
- `cookies.txt` or browser/Pixiv cookies;
- production SQLite databases;
- private download files or user attachments.

Do not inspect secret values unless the task strictly requires a specific key's
presence. Redact secrets from logs and responses. `.env` is ignored by Git and is
not transferred by `git pull`; production changes must be applied separately on
the VPS.

Important generated paths are also ignored: `*.db`, `*.db-wal`, `*.db-shm`,
`audio_cache/`, `lofi_music/`, `limbus_gacha_art_cache/`, and `temp_downloads/`. The legacy
workspace path `.cache` may be a file, so new features must not assume `.cache/`
can always be created.

## Persistent data and migrations

These files contain real user or operational state:

- `bot_memory.db`: AI chat and personal memory;
- `music_library.db`: favorites, playlists, listening history;
- `coupon_codes.db`: codes, voluntary UID/nickname profiles, redeem history;
- `guild_settings.db`: per-guild public notification destinations and roles;
- `moderation.db`: per-guild moderation settings, case history, and current inmates;
- `audio_cache/`: normalized audio files.

Never delete or recreate them as a routine fix. Prefer additive migrations such as
`CREATE TABLE IF NOT EXISTS` and `ALTER TABLE` guarded by schema inspection. New
code must degrade gracefully when a production database predates a new table. Use
transactions, close connections, and preserve WAL compatibility.

Limbus wiki, gacha, Peto Economy, Daily Reset, Project Moon YouTube, the
sticker/emoji tools, and Study Mode were removed on purpose; do not reintroduce
them without an explicit product decision. Homework questions are ordinary chat. Their databases (`limbus_knowledge.db`,
`peto_economy.db`, `daily_reset_notifications.db`, `youtube_notifications.db`) and
the matching rows/columns in `guild_settings.db` are unused but may still exist in
production. Leave them in place so the features can be restored.

Memory semantics are intentional: durable personal memory follows Discord
`user_id` across servers/DMs, while channel/reply context identifies who said what.
Durable memory is a list of facts: a new fact needs a quote from the user's own
message, and existing facts are never rewritten wholesale by the model.
Anonymous mode must not read or write durable memory. Do not merge one user's
memory into another user's context.

## Music and yt-dlp invariants

- Route YouTube/yt-dlp configuration through `ytdlp_support.py`. Do not scatter
  hard-coded proxy, cookies, player-client, JS runtime, or PO-token options across
  commands.
- Home-PC behavior must remain unchanged when no `YTDLP_*` variables are set.
- The VPS may use WARP via `socks5://127.0.0.1:40000`, Node/EJS, and a bgutil HTTP
  provider at loopback port `4416`. Provider plugin/server versions must match.
- Treat 403, 429, bot checks, host-unreachable, and proxy resets as transient only
  where the shared retry layer already does so. Do not add unbounded retries.
- Cached short tracks are normalized for consistent playback. Proxied long YouTube
  tracks may use a local temporary bridge to avoid expiring Googlevideo URLs.
- Radio is a separate direct-stream path. Do not send radio through YouTube cache,
  normalization, or long-track download logic unless the user explicitly requests
  a radio change.
- `/play` looks the song up and prepares audio while Discord messages are still being sent; anything that
  edits the panel must first await the pending loading panel.
- YouTube traffic may depend on a proxy that is only on some of the time. `YoutubeProxyOffline` means the
  proxy port refused the connection: skip further proxy attempts and go to the audio fallback. Never send
  YouTube requests straight from the VPS instead unless `YTDLP_YOUTUBE_DIRECT_FALLBACK` allows it.
- Use `MUSIC_AUDIO_FORMAT` for songs; plain `bestaudio/best` can select a 1080p video.
- The lofi channel (`LOFI_VOICE_CHANNEL_ID`) shares the guild's single voice connection. Commands must read it
  through `user_voice()` (None while only lofi plays) and call `claim_voice()` before connecting, never
  `guild.voice_client` directly. Lofi never touches the queue, panels, history, stats, or YouTube.
- Keep blocking yt-dlp extraction/download work off the event loop. Clean temporary
  files on success, failure, cancellation, and expired interactions.

`yt-dlp`, `yt-dlp-ejs`, and `bgutil-ytdlp-pot-provider` are compatibility-sensitive.
Do not bump one casually without checking the others and adding/updating a focused
test.

## AI behavior invariants

- Image generation/editing and Danbooru lookup must require explicit image intent.
  Ordinary requests to rewrite, translate, explain, or continue a conversation
  must not trigger image tools.
- Every Grok request uses `low` reasoning effort (`REASONING_EFFORT`), including web,
  technical, and math work. Do not add keyword-based effort routing back without an
  explicit product decision.
- Preserve timeouts and bounded retries. A slow upstream request must not block
  unrelated users or wait indefinitely.
- Math and homework answers use Discord-readable Markdown. Discord does not render LaTeX, so
  convert formulas to readable Unicode/plain-text code blocks where appropriate.
- Sexual content is only allowed in Discord channels marked age-restricted
  (`_mature_allowed`); DMs never qualify. `MINOR_SAFETY_PROMPT` must stay in every
  request and must never be weakened by persona, memory, or personalization.
- Keyword routing may change formatting but must not remove tools: a
  false match would silently break music and web search.
- xAI rejects `previous_response_id` together with `instructions`; resend the
  conversation when following up on tool results.
- Peto on Discord talks like a friend in the server (short, playful, emotes, kaomoji), not
  an assistant; Peto Web covers that. Peto's character is a
  pear with no age, neither a human nor a self-described bot.
- The model writes `[gif:name]` and `:emote:`; `_express` turns them into a nekos.best GIF
  and real server emotes. Keep `GIF_REACTIONS` suitable for every channel.
- Each line of a casual reply is sent as its own message, up to four (`_as_chat_bubbles`); structured, long, or
  sourced answers and tool results stay in one. History stores the reply as one turn.
- `response_mode="channels"` marks Peto's home channels: one worker per channel batches messages, answers
  everyone who called it, and otherwise may reply `[im lặng]` (sent as nothing). Uninvited errors and
  denials stay silent. Other channels still need a mention. In `mention` mode the same list is an allowlist.
- Do not dump raw tool JSON or search payloads into chat. Grok should
  synthesize an answer and distinguish verified facts from uncertainty.
- Owner-only blacklist and destructive memory commands must remain owner/admin
  restricted at both the UI and handler levels.

## Moderation invariants

- It is for fun among friends: warn, mute, and jail only. Kick, ban, word filters, and anti-nuke were left
  out on purpose. Peto acts only on a moderator's command and the AI has no moderation tool.
- Jailing adds one role and never removes the member's other roles. Save the inmate row before adding the
  role and delete it only after removing the role, so nobody stays locked in after a crash.
- Administrators and the server owner cannot be jailed or muted by Discord.
- Explicit channel allows for another role beat the jail role, so channels an inmate can still see get a
  personal overwrite. They are detected at jail time (never hardcoded) and recorded in `moderation_locks`
  with the previous value; releasing must restore it, retry failures, and leave other overwrites alone.
- Peto posts in the jail but ignores inmates: `GrokChat._is_jailed` drops their mentions silently, and the
  jail role cannot use application commands there. `!đào` (escape: fixed 2%, public result),
  `!án` (status, self-deleting) and the copied penance line are therefore plain messages read by the cog. Visitors can read the jail but not talk.
- Bigdeck only talks in the configured jail channel. Uncalled messages are debounced, spaced a minute apart, and may
  end in `[im]` (sent as nothing); errors on uncalled turns stay silent. It reads the inmate row for banter and
  must never change sentences; game or sentence outcomes belong to code, not the model. Keep its prompt, context,
  and provider separate from Peto's, keep the hard rules in `PERSONA` and the
  `is_taboo`/`confesses_taboo` checks (he must never admit to or joke about child abuse or sexual crimes), and never let its failure stop Peto.

- Buckshot: outcomes come only from the shuffled shells. The dealer must decide from `live_chance`, never from
  `shells`, and its lines are fixed text without AI. The
  table must not list shell counts or known shells: remembering them is part of the game. Sentences change only through `gamble_refusal` and
  `settle_gamble` in the Moderation cog. Jail code must leave the casino channel's permissions alone. Games live
  in memory; one cut off by a restart does not count. Anyone not in jail gets a practice game, which must never
  touch a sentence.

## Game notifications

- Coupon notifications must be idempotent across restarts. Never ping roles in
  preview/warning messages unless explicitly designed.

## Welcome system

`WELCOME_ENABLED=true` also enables the privileged Discord members intent in
`bot.py`; production requires **Server Members Intent** in Discord Developer Portal.
The configured welcome channel needs View Channel, Send Messages, Embed Links, and
Attach Files. `WELCOME_RULES_CHANNEL_ID` and `WELCOME_ROLES_CHANNEL_ID` create safe,
clickable channel mentions. The bundled GIF is used by default so a signed Discord
CDN URL cannot expire. `/welcome preview` is owner-only.

## Presence gateway (peagy.com)

`PRESENCE_TRACKING_ENABLED=true` enables `intents.presences` (and `intents.members`
if Welcome is off) in `bot.py`. Production also needs **Presence Intent** in the
Discord Developer Portal. Only IDs in `PRESENCE_ALLOWLIST_IDS` are stored or
served; default product allowlist is PeagyKyo (`447975972147298305`). The gateway
binds loopback `PRESENCE_GATEWAY_HOST`:`PRESENCE_GATEWAY_PORT` (default
`127.0.0.1:8767`) and mounts public paths under `/api/presence…` so Caddy can
`reverse_proxy` `/api/presence*` with no strip. Refuse non-loopback binds. Do not
SSH or edit Caddy from coding agents — Yui owns peagy.com proxy at deploy time.
Snapshots are in-memory only; empty after restart until the next presence event.

## Tests and completion criteria

For a code change:

1. Add or update a regression test for the observed failure.
2. Run the narrowest relevant test module.
3. Run `python -m unittest discover -s tests` for shared/core changes when the
   environment has all dependencies.
4. Run `git diff --check`.
5. Report tests that could not run and why; never claim unrun tests passed.

Tests should be deterministic and offline unless placed under `scripts/manual/`.
Mock Discord/network boundaries and test pure parsers/renderers directly. Do not
depend on the user's production databases unless a test is explicitly guarded with
`skipUnless` and has a safe fallback.

## Deployment handoff

Do not assume local `.env`, cookies, databases, or caches are on the VPS. A normal
deployment after a pushed commit is:

```bash
cd /home/ubuntu/peto
git status --short
git pull --ff-only origin main
source .venv/bin/activate
python -m unittest <relevant-test-modules>
sudo systemctl restart peto
sudo systemctl status peto --no-pager -l
sudo journalctl -u peto -n 100 --no-pager -a -l
```

If `git status --short` shows tracked VPS changes, stop and inspect them instead of
forcing the pull. Do not use `git reset --hard` or delete production data.

Related production services may include `cloudflared`, `warp-svc`, and
`bgutil-pot`. Do not restart or edit them unless the task concerns download routing
or YouTube extraction. Only one Peto process should use the production Discord token
at a time; stop the VPS bot before running the same token on a home PC.

Commit and push only when the user requests or approves it. Keep commits focused;
never include ignored secrets, databases, caches, downloads, or unrelated user
changes.
