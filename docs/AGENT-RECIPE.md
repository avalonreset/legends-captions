# Operating legends-captions

This is an on-demand module recipe, not a registered skill. The central `cto-legends` router owns discovery. Machine-readable command metadata lives in [routes.json](../routes.json).

## Select knowledge first

Read [wiki/hot.md](../wiki/hot.md), [wiki/index.md](../wiki/index.md), and [Caption Intelligence Policy](../wiki/policies/Caption%20Intelligence%20Policy.md) before changing caption policy rules or style defaults (`configs/default_vertical_4k60.json`).

## Readiness

1. Run `legends-captions doctor` (or `python -m legends_captions.cli doctor`). This is offline, free, and reports the package version, default config profile (`configs/default_vertical_4k60.json`), workspace/source checkout status, preserved `.raw/sources` count (when in a source checkout), Python executable, `ffmpeg` / `ffprobe` paths and parsed versions, `ass_filter_available` / `subtitles_filter_available` (`libass` burn-in check), and non-blocking `advisories` (such as pre-2024 snapshot or `< 6.0` FFmpeg builds or missing `libass`).
2. Inspect active contextual correction rules with `legends-captions policy-report`.
3. Preview normalization and correction manifests with `legends-captions normalize` (inline text or `--input` `.json` / `*.words.jsonl`) before rendering `.ass` subtitle files with `legends-captions render-ass`.
4. Format safely escaped FFmpeg `libavfilter` `ass=filename='...'` strings (including Windows drive-colon and backslash escaping) with `legends-captions ffmpeg-filter --ass <path>`.

| Goal | Command | Interpretation |
|---|---|---|
| Print package version | `--version` | Prints the installed `legends-captions` version string and exits |
| Offline readiness & FFmpeg/libass probe | `doctor [--config PATH]` | Verifies Python 3.11+, default caption style config, `ffmpeg`/`ffprobe` paths and parsed versions, `ass`/`subtitles` (`libass`) filter availability, and non-blocking staleness advisories |
| Inspect correction rules | `policy-report` | Prints JSON list of all contextual ASR phrase replacement rules, categories, and reasons |
| Normalize caption text or word ledger | `normalize [TEXT...] [--input JSON\|JSONL] [--uppercase] [--manifest]` | Applies contextual ASR correction policy to inline text, `.json`, or `*.words.jsonl` inputs and prints normalized caption text or a JSON correction manifest |
| Render active-word or line ASS | `render-ass [TEXT...] [--input JSON\|JSONL] [--output ASS] [--manifest-output JSON] [--overwrite] [--mode word\|line] [--start SEC] [--duration SEC] [--width PX] [--height PX] [--font NAME] [--font-size PT] [--uppercase]` | Applies caption policy to inline text, timed word/segment `.json`, or line-delimited `*.words.jsonl` ledgers and emits a deterministic `.ass` subtitle document plus optional correction manifest (fails closed if output exists without `--overwrite`) |
| Escape FFmpeg ASS filtergraph | `ffmpeg-filter --ass PATH [--json]` | Formats a deterministic, injection-safe `[0:v]setpts=PTS-STARTPTS,ass=filename='...'[v]` filtergraph string with Windows colon/backslash escaping |

## Cross-module handoff (`legends-youtube` `*.words.jsonl` -> `legends-captions`)

`legends-captions` natively consumes line-delimited `*.words.jsonl` word ledgers emitted by `legends-youtube` (`legends-yt-dlp intelligence transcribe`, `import-words`, or `nfa`) without intermediate conversion scripts:

1. Generate or refine a local word ledger in `legends-youtube` (CrispASR Parakeet `crispasr/parakeet-tdt-0.6b-v3` or NeMo Forced Aligner `nfa-word-ctm`), producing `<video_id>.words.jsonl` with per-line JSON objects carrying `word`, `start`, `end`, `word_index`, `timing_source`, and optional alignment metadata.
2. Check `legends-captions doctor` and confirm `"ass_filter_available": true` before planning an FFmpeg burn-in pass (offline `.ass` generation still works if FFmpeg or `libass` is absent).
3. Preview contextual corrections and spoken-acronym locks on the ledger:
   `legends-captions normalize --input <video_id>.words.jsonl --manifest`
4. Render the deterministic `.ass` script and audit manifest:
   `legends-captions render-ass --input <video_id>.words.jsonl --output captions.ass --manifest-output correction_manifest.json --uppercase`
5. Build the CWE-88 escaped FFmpeg burn-in filtergraph:
   `legends-captions ffmpeg-filter --ass captions.ass --json`

### Compatibility notes (`FFmpeg`, `libass`, `CrispASR`)

- **CrispASR (`legends-youtube` Parakeet backend):** CrispASR word and token outputs normalized by `legends-yt-dlp` into `*.words.jsonl` carry exact `word`, `start`, and `end` fields (plus `timing_source` such as `crispasr-token` or `nfa-word-ctm`). `legends-captions` reads `word` (preserving casing, decimals like `2.0`, and trailing punctuation rather than stripped `normalized` text) and enforces symlink refusal, strict UTF-8 decoding, bounded file size (`<= 25 MiB`), non-finite number rejection, and line-numbered errors on malformed lines.
- **FFmpeg & `libass`:** `doctor` probes `ffmpeg -version`, `ffprobe -version`, and `ffmpeg -hide_banner -filters` via direct argv execution with a bounded timeout. Builds older than FFmpeg 6.0 or pre-2024 git snapshots surface an advisory without blocking offline readiness. If `ass_filter_available` is `false`, upgrade or swap to an FFmpeg build compiled with `--enable-libass` before running burn-in.

## EDR and Security Guardrails

1. **Zero Hidden Console Spawning or Execution-Policy Bypass Wrappers**: Always invoke `legends-captions` or `python -m legends_captions.cli` directly with standard streams. Never spawn background shells, hidden console windows, or execution-policy bypass shell wrappers, and never ship `.ps1`, `.bat`, or `.cmd` wrapper scripts.
2. **Zero Browser Profile or External Credential Store Access**: Never read local browser profile databases, DPAPI stores, or third-party CLI credential stores. `legends-captions` is an offline caption policy and subtitle rendering engine and requires no network credentials.
3. **Zero Secret Exposure**: Never print or log secret keys or tokens to stdout, logs, or Markdown receipts.
4. **Explicit Single-File Fail-Closed Output Writes**: `render-ass` defaults to `stdout` and writes only to explicitly requested `--output` and `--manifest-output` regular non-symlink paths inside the project workspace, refusing to overwrite existing files unless `--overwrite` is explicitly passed. Never run bulk uncontrolled file-overwrite loops.
