# SpawnPoint: handoff notes

Written 2026-12-08 so work can continue from a fresh start (a new Claude account or a new
developer). The README explains how to *use* SpawnPoint; this explains how it's built, how it
ships, the decisions behind it, the owner's working rules, and what's still open.

## What it is

A self-hosted Minecraft server host with a web dashboard, built for one owner and their
friends. Main install: Unraid, behind a Pangolin tunnel (Newt on Unraid, Traefik on a VPS).
Each Minecraft server runs in its own `itzg/minecraft-server` container inside SpawnPoint's
own private Docker engine; one built-in router on port 25565 sends players to the right server
by hostname (`<server>.<BASE_DOMAIN>`) and wakes sleeping servers on join.

## Repositories and releases

| What | Where | How it's released |
|---|---|---|
| SpawnPoint (dashboard, router, everything server-side) | `z354prance/SpawnPoint` | Every push to `main` builds `ghcr.io/z354prance/spawnpoint:latest` (`image.yml`). Users pull and restart. |
| SpawnPoint app (companion launcher for players) | `z354prance/SpawnPoint-Launcher` | Tauri 2 (Rust + plain JS UI). Bump `version` in `src-tauri/Cargo.toml` and `src-tauri/tauri.conf.json`; a push to `main` builds Windows/macOS/Linux and publishes release `v<version>` (`build.yml`). Current: **0.2.2**. |

- Commits go straight to `main` (owner's choice). Each commit message ends with the
  co-author/session lines the current session asks for.
- The container image on ghcr.io must be **public** for other people to pull it anonymously.
  If someone gets `error from registry: unauthorized`, the package visibility was the cause
  (github.com/users/z354prance/packages/container/spawnpoint/settings).
- CI (`smoke.yml`): pytest, an image build, and a real-server smoke test that boots vanilla
  1.21.1 and 26.3 and checks the map renderer against them (`scripts/ci_map_check.py`).
  The 26.3 map check fails now and then on a single block of tree leaves; it's known and
  unrelated to most changes. Workflows currently run on GitHub-hosted runners
  (`ubuntu-latest`).

## Layout

```
app/            FastAPI app + vanilla-JS single page (app/static)
tests/          pytest (~230 tests); run: python -m pytest -q
scripts/        CI map check, Pangolin helper
unraid/         Unraid template (my-spawnpoint.xml)
docker-compose.yml, Dockerfile, entrypoint.sh
```

### Server side (app/)

| Module | Job |
|---|---|
| `main.py` | All HTTP routes, background loops (stats, lag watch, maps), activity-log route map, startup recovery. |
| `state.py` | One JSON file (`<DATA_DIR>/.spawnpoint/state.json`) holding users and every server's record. `state.get` returns the live dict; `state.update` merges and saves. |
| `servers.py` | Server lifecycle: create, start (`_boot`), stop, delete, crash handling (`watch_exit`, `_crash_reason`), helper mods (`HELPERS`, `REQUIRED`, `ensure_helpers`), start-up re-detection (`reconcile_install`), `give_to_game` (file ownership), `tick_time` (tick query, forge/neoforge tps, spark). |
| `dockerctl.py` | Private Docker engine, container env (`build_env`: TYPE, VERSION, PAPER_CHANNEL...), cpusets, log hub. |
| `topology.py` | CPU "core groups" (L3 cache groups, big ones split into 2-core units): each running server gets home groups; pre-gen and maps *borrow* spare groups. |
| `router.py`, `proxy.py`, `proxyproto.py`, `realip.py` | Minecraft router on 25565 by hostname, PROXY protocol for real player IPs. |
| `pregen.py` | Pre-generation with Chunky (or `/forceload` where there's no Chunky). Spawn area first with the server closed, then the rest in the background on borrowed cores, pausing on lag. |
| `mapper.py`, `mapjob.py`, `flatmap.py` | Top-down world map: renders region files to tiles (`full` 512px, `small` 64px, `over` 8x8 regions built on demand), in a low-priority subprocess on borrowed cores. The job is passed on **stdin** (big worlds exceed the 128 KB argument limit). |
| `heads.py` | Player faces for the map: cut from the Mojang skin (face + hat), mc-heads.net as fallback. |
| `backups.py` | restic, one shared repository; retention forget runs inline, the slow prune runs in the background. |
| `upgrades.py` | Minecraft version upgrades (backup, trial boot of a copy, switch). |
| `software.py` | Switching Vanilla / Fabric / Paper / Purpur, with backup and Undo; Paper beta channel when that's all there is. |
| `packs.py`, `importer.py`, `catalog.py`, `modupdates.py` | Modpacks (CurseForge, FTB, Modrinth), imports of existing servers (zip/tar), Modrinth/CurseForge lookups, mod updates. `importer.detect` reads type/versions from files (watch out: Fabric 26.x has no intermediary mappings; `looks_like_mc` guards versions). |
| `playerpack.py`, `clientpack.py`, `playermods.py` | Player pack at `/p/<token>`: Prism instance zip, .mrpack, plain zip, and the fast sync the app uses. Official modpacks hand out the pack's own client files (`clientpack`); custom servers hand out the server's files. `player-mods/` (next to `mods/`) holds client-only mods (Voxy, Sodium...) the server never loads; dependencies are chosen to match the mod (exact version if named, else newest before the mod's release). |
| `files.py` | File manager backend (paths kept inside the server folder; delete goes to Recently deleted for 7 days). |
| `crashinfo.py` | Turns crash logs into a plain-English card (missing mods, client-only mods on the server, data packs needing a missing mod, a world saved with a removed mod, case-twin files...). Add a rule + a test with the real log lines whenever a crash comes up that the card explained badly. |
| `users.py` | Users and roles (viewer, moderator, admin), sign-in lockout (5 failures per address in 10 minutes, in memory). |
| others | `alerts`, `activity`, `schedules`, `lagwatch` (spark reports), `bedrock` (Geyser), `chatbridge` (Discord), `hostinfo`, `javafix`, `legacy`, `perf`, `playerhist`, `sharedlist`. |

### Dashboard (app/static)

One file of vanilla JS (`app.js`) and one stylesheet (`style.css`), no build step. Tabs per
server: Console, Mods, Players, Settings, Files, Backups, Schedule, Stats. Check JS with
`node --check app/static/app.js`. UI changes were checked in a real browser with Playwright
screenshots (start uvicorn against a temp `DATA_DIR`, sign in as admin, screenshot).

## Owner's working rules

- **Don't build or switch to old versions** unless asked. Fix forward.
- **Ask before deleting GitHub Actions runs.**
- **Never hide map chunks without asking; no chunk trimming.**
- The owner isn't a developer: give ready-to-paste commands, **one line each** (multi-line
  pastes have been mangled in their terminals), and explain in plain words.
- Look things up rather than guessing (mod versions, Paper/Fabric support for a version).
- Commit with tests; run the full suite before pushing; confirm the image built.

## Deployment notes learned the hard way

- SpawnPoint's dashboard is plain HTTP on 8090. HTTPS comes from a reverse proxy in front
  (Pangolin for the owner; Caddy on another machine for a friend). Never forward 8090 to the
  internet. Ports can be changed on the host side of the mapping only.
- Players get bare addresses (`name.<BASE_DOMAIN>`), so the public Minecraft port must be
  25565. A "public port" setting was discussed but not built.
- In `.env`, `$` and `#` in ADMIN_PASSWORD break it; single-quote the value. The admin
  account is created once, on first start; changing `.env` later doesn't change it.
- Files written by SpawnPoint or imports belonged to root; `give_to_game` now hands the
  server folder to the image's UID/GID (1000) before every start.

## Recent work (Nov-Dec 2026), newest last

File manager; official client packs for CurseForge/FTB/Modrinth servers; player pack prepared
ahead of time on version changes; map job via stdin; Mojang-skin player heads; server
software switching (with helpers re-added after a switch, Fabric API always present);
progress bars and background backup prune; Fabric 26.x version detection; crash card rules
(data packs, removed mods, client-only mods in NeoForge wording); "For players only" mods;
map overview tiles + throttled tile loading (big worlds locked browsers up); tick time from
`forge tps` on Forge 1.19 (spark answers into the log there); pre-gen that finished no
longer holds borrowed cores, settings saves don't restart it, and radius 0 turns it off.

## Open ideas the owner was offered (not built)

- Map drawing on single-core-group machines: while the server runs there are no spare cores,
  so the map only draws when it's stopped/asleep. Proposed fallback: after ~30 minutes
  waiting, draw on the server's own cores at lowest priority (it already freezes on lag).
- Cleanup for leftovers of servers deleted without "delete data" (folders, maps, backups).
- `RESET_ADMIN_PASSWORD=true` to reset the admin password from `.env`.
- A public Minecraft port setting (adds `:port` to every address handed out).
- Upload tip in the UI mentions port 8090 literally; could show the real port.

## Companion app (SpawnPoint-Launcher) in short

Downloads portable Prism Launcher on first run, registers `spawnpoint://add?link=<pack link>`,
syncs the pack with SpawnPoint's fast sync (index + one tar stream of changed files), keeps
player-edited configs, and launches Prism straight into the server. `Cargo.lock` still names
version 0.2.0 for the crate; harmless (CI isn't `--locked`).
