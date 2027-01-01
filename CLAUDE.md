# Notes for Claude Code (aurel-addons, formerly jellyarr-addons)

Addons for the Aurel Server app (MedRAM-RAM/Aurel), built and released from this one repository. The app reads the
latest release's `addons.json`, downloads newer addons, checks their SHA-256, installs them and shows them in
Settings > Addons.

- `jellyfin/`: C# Jellyfin 10.11 plugin (.NET 9), flat zip `JellyarrSubtitles.dll` + `meta.json`. Kind "jellyfin-plugin".
- `stremio/`: the Stremio/Nuvio addon (Java, Android library). Kind "dex": a zip with `addon.jar` (classes.dex made by
  d8) and `meta.json`; the app loads it with a DexClassLoader and talks to `com.jellyarr.addon.StremioAddon` through
  the `Addon` interface. It plays the Jellyfin library and gives subtitles; no torrents, no catalogs.
- `aurelio/`: a small Python subtitle service for Aurelio (not loaded by the Aurel app, not in addons.json). Tests:
  `cd aurelio && python3 -m unittest discover -s tests`. `.github/workflows/aurelio.yml` releases it as
  `aurelio-subtitles-<version>` (never "latest"); bump `aurelio/sources/manifest.json` for every change.
- `api/`: the `Addon` / `Host` contract. The same two files live in the app (`app/src/main/java/com/jellyarr/addons/api`).
  Change both together and bump `Addon.API_VERSION` and `api` in `stremio/meta.json`.
- Bump `version` in `jellyfin/meta.json` / `stremio/meta.json` for every change to that addon, or the app will not see it.
- Tests: `./gradlew :stremio:testDebugUnitTest` (needs the Android SDK; set `sdk.dir` in `local.properties`).
  Keep `StremioBridgeTest` green.
- Display names say Aurel (renamed from Jellyarr). Do not rename the ids: `app.jellyarr.bridge`, the plugin GUID, `JellyarrSubtitles.dll`, `com.jellyarr.addon*` and the `jellyarr:` item prefix keep addons installed earlier working and updating.
- `.github/workflows/release.yml` tests, builds and publishes `addons-<run>` on every push to `main` (a pre-release for
  other branches). After pushing, check the "Release addons" run succeeded.
- The Jellyfin token and API keys never appear in a URL or a log line. Nothing here may open a public address.

## Version numbers (owner's standing order, all repositories)
Every release is exactly **one step** above the release before it, however big the change is. Never skip or jump.
- **Stable:** the last number goes up by one: `1.1.1`, `1.1.2`, ... `1.1.9`, and after 9 comes `1.2.0` (after `1.9.9` comes `2.0.0`).
- **Beta (pre-release):** also one step at a time, written as one more digit behind the last stable: after `1.2.0` come
  `1.2.01`, `1.2.02`, ...; after `1.2.1` come `1.2.11`, `1.2.12`, ...
- The stable after some betas is one step above the last **stable**: `1.2.0`, `1.2.01`, `1.2.02`, then `1.2.1` (not `1.3.0`).
- Before you choose a number, look up the newest release and the newest stable, and count from them.
