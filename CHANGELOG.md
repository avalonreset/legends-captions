# Changelog

## 0.2.1 - 2026-12-26

- Fix 1:1 phrase-correction timing preservation in `distribute_timing` so same-length policy repairs keep original per-word forced-alignment timestamps instead of re-spreading evenly.
- Fix N-to-M phrase-correction timing alignment in `apply_phrase_rules` so unchanged prefix and suffix words retain their original timestamps and are never pulled across silence gaps.
- Fix overlapping active-word ASS events in `render-ass` word mode by clamping overlapping input ranges and zero-length extensions to the next word's start while preserving out-of-order input order.
- Fix sub-centisecond (`< 10 ms`) words vanishing after ASS centisecond rounding by enforcing minimum 1-centisecond visibility and resolving same-centisecond adjacent starts without overlap.
- Fix ellipsis (`...`, `…`) and wrapping quotes/brackets (`"`, `'`, `()`, `[]`, curly quotes) blocking phrase rules while reattaching stripped leading and trailing punctuation onto replacement words.
- Add 40 hermetic active-word timing edge-case tests in `tests/test_timing_edges.py`.

## 0.2.0 - 2026-12-03

- Add native line-delimited `*.words.jsonl` ledger ingestion (`render-ass --input` and `normalize --input`) for zero-friction handoffs from `legends-youtube` (`legends-yt-dlp` CrispASR Parakeet and NeMo Forced Aligner word ledgers), preserving bounded size limits, symlink and Windows NTFS junction refusal, strict UTF-8 validation, line-numbered error diagnostics, and deterministic word timing extraction.
- Harden path traversal guards in `cli.py` to reject both symlinks and Windows NTFS directory junctions / reparse points (Python 3.11+ compatible across `--input`, `--output`, `--manifest-output`, and `--ass`), and normalize timestamp validation error punctuation when appending line-numbered locations.
- Upgrade `legends-captions doctor` to probe `ffmpeg` and `ffprobe` paths and parsed versions, emit non-blocking advisories for older FFmpeg builds (`< 6.0` or pre-2024 snapshots), and verify `libass` `ass` and `subtitles` filter availability (`ass_filter_available`, `subtitles_filter_available`) directly via argv with bounded timeouts.
- Add machine-readable `routes.json` (`legends.routes/v1`), update `.gitattributes` with `* text=auto eol=lf`, and expand `docs/AGENT-RECIPE.md` and `README.md` with cross-module `*.words.jsonl` handoff and CrispASR/FFmpeg `libass` guidance.

## 0.1.7 - 2026-12-02

- Ship canonical `cto-legends.com` homepage/documentation URLs, update unified `legends-youtube` handoff link, sync vendored `cto-legends` router skill pin (`ff90a8bd2348`), and standardize release artifact checksums.

## v0.1.6 - 2026-11-22

- Sync vendored `cto-legends` router skill pin (`69ddc4f68faa`), enforce LF line endings via `.gitattributes`, and standardize release artifact checksums.

## v0.1.5 - 2026-11-21

- Add `scripts/render_cards.py` and the 7 outlined Legends Font `r1` SVG architecture, plain-english workflow, comparison, agent handoff, message desk, and collection star shrine cards under `assets/cards/r1/`.
- Upgrade `README.md` to the evergreen CTO Legends architecture and reference drawer standard with collapsible `<details>` reference sections and zero hardcoded version drift.
- Remove duplicate `assets/collection-star-shrine.svg` and include `assets/cards/r1/*.svg` and `scripts/render_cards.py` in `MANIFEST.in` and `scripts/check_release.py`.

## v0.1.4 - 2026-11-11

- Add `legends-captions ffmpeg-filter --ass <path> [--json]` (`escape_ffmpeg_ass_filter`, `format_ffmpeg_ass_filtergraph`) to deterministically escape Windows drive colons, backslashes, quotes, and `libavfilter` metacharacters (`CWE-88`), and escape tokens with `escape_ass()` in `.raw/sources/avalon-build-vertical-active-word-captions.py`.
- Harden `cli.py` with wheel-safe `resolve_project_root()` and `importlib.resources` packaged config lookup, symlink refusal (`CWE-59`), file size caps (`<= 1 MiB` for `--config`, `<= 25 MiB` for `--input`, `CWE-400`), non-finite JSON rejection (`NaN`/`Infinity`), and fail-closed `--overwrite` atomic writes on `render-ass` (Law 2).
- Harden `ass_builder.py` (`AssStyle`, `AssEvent`, `ass_time`, `escape_ass`, `build_ass_document`) against style/font comma/newline injection (`CWE-74`), raw `\r` carriage-return splitting, and non-finite or out-of-range timestamps/canvas bounds (`CWE-20`).
- Remove private workstation session paths from `scripts/stage_*.py`, align `README.md`, `docs/install/agent-install-guide.md`, `.env.example`, and `docs/AGENT-RECIPE.md` 1:1 with actual CLI capabilities, add `MANIFEST.in` for complete sdist parity, and upgrade `scripts/check_release.py`.

## v0.1.3 - 2026-11-05

- Add `docs/AGENT-RECIPE.md` with full 1:1 CLI command parity (`doctor`, `policy-report`, `normalize`, `render-ass`) and explicit EDR and Security Guardrails.
- Add `THIRD_PARTY_NOTICES.md`, `assets/preview.png` (`1024x256`), `assets/manifest.json`, and `scripts/check_release.py` Gold Standard offline release gate.

## v0.1.2 - 2026-11-04

- Add `legends-captions render-ass` CLI subcommand to build deterministic active-word or line `.ass` subtitle documents and correction manifests directly from inline text or timed JSON word/segment inputs.
- Standardize test execution and transcript search documentation across `README.md`, `CONTRIBUTING.md`, `docs/install/agent-install-guide.md`, and `.raw/sources/` on direct cross-platform Python CLI invocations without legacy PowerShell test wrapper scripts.

## v0.1.1 - 2026-10-29

- Raise minimum supported Python runtime to Python 3.11 (`requires-python = ">=3.11"`) across package metadata, documentation, and multi-OS CI.
- Harden GitHub Actions workflows with 40-character commit SHA action pins, explicit `contents: read` permissions, and `pip>=26.2.2` before package installation.

## v0.1.0 - 2026-09-25 - Router-native reset

- Reset to the router-native generation: `cto-legends` is the only registered skill, this repo vendors a pinned copy at `skills/cto-legends/SKILL.md` (router commit `6975dcbf073e5eec7a30ce6a04a6975238c61158`).
- Removed the per-module skill surface: `skills/legends-captions/`, the `.claude/skills/` mirror, `CLAUDE.md`, `CODEX.md`, `GEMINI.md`, and `gemini-extension.json`.
- Added the contract agent block to `README.md`, `.legends-module`, and contract CI.

## v0.2.0 - Renamed to Legends Captions

- Renamed the project from Legends Ultimate Captions to Legends Captions.
- Renamed the Python package `legends_ultimate_captions` to `legends_captions` and the skill slug to `legends-captions`.
- Regenerated the promoted banner and social preview with the new title.
- Added an acknowledgments section covering provenance and third-party tools.
- The CLI command is unchanged: `legends-captions`.

## v0.1.0 - Initial Public Release

- Created the standalone Legends Ultimate Captions project.
- Added the first contextual caption policy engine.
- Added regression tests from real SoulX FlashFace caption fixes.
- Added active-word ASS helper functions.
- Added correction manifests and CLI commands.
- Added Codex, Claude, Gemini, and portable Agent Skills surfaces.
- Added Codex Obsidian brain pages for policy, QA, revision learning, and release planning.
- Added Skool release drafts, promotional copy, banner concepts, and square meme art options.

