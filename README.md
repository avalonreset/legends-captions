# ![legends-captions](assets/banner.webp)

[![release](https://img.shields.io/github/v/release/avalonreset/legends-captions?label=release&sort=date&style=flat-square&labelColor=000000&color=ff0000)](https://github.com/avalonreset/legends-captions/releases/latest)
[![checks](https://img.shields.io/github/actions/workflow/status/avalonreset/legends-captions/tests.yml?branch=main&label=checks&style=flat-square&labelColor=000000)](https://github.com/avalonreset/legends-captions/actions/workflows/tests.yml)
[![contract](https://img.shields.io/github/actions/workflow/status/avalonreset/legends-captions/contract.yml?branch=main&label=contract&style=flat-square&labelColor=000000)](https://github.com/avalonreset/legends-captions/actions/workflows/contract.yml)
[![python](https://img.shields.io/badge/python-3.11%2B-000000?style=flat-square&labelColor=000000&color=ff0000)](pyproject.toml)
[![engine](https://img.shields.io/badge/engine-active--word%20ASS%20%2B%20FFmpeg%20filter-000000?style=flat-square&labelColor=000000&color=ff0000)](src/legends_captions/cli.py)
[![license](https://img.shields.io/github/license/avalonreset/legends-captions?label=license&style=flat-square&labelColor=000000&color=666666)](LICENSE)

[![CTO Legends Module](https://img.shields.io/badge/cto--legends-module%20spec%20%26%20handoff-ff0000?style=flat-square&labelColor=000000)](https://cto-legends.com/modules/legends-captions) **Live module spec & agent handoff:** [cto-legends.com/modules/legends-captions](https://cto-legends.com/modules/legends-captions) | **Free AI readiness grader:** [cto-legends.com/grade](https://cto-legends.com/grade)

**`legends-captions` is an active-word video caption engine for coding agents. It takes word-timed transcripts from faster-whisper or NVIDIA NeMo Forced Aligner (NFA), repairs them, and renders styled ASS subtitles ready for an FFmpeg burn-in.**

It repairs misheard domain terms (`LoRA`, `Seedance`) from a rule catalog you can inspect, keeps letter-by-letter spoken acronyms (`L O R A`) highlighted one letter at a time, renders safe-zone 9:16, 16:9 and 1:1 SubStation Alpha scripts with a JSON audit receipt, and formats CWE-88 escaped FFmpeg `libavfilter` strings. It does not transcribe or align audio, and it does not bundle FFmpeg or model weights.

![Agent Handoff](assets/cards/r1/slot-1-agent-handoff.svg)

```text
Install or update legends-captions via cto-legends (https://github.com/avalonreset/cto-legends): run `cto-legends install legends-captions --apply`, then `cto-legends handoff legends-captions` and follow the returned JSON recipe to verify `legends-captions`.
```

![Three Pillars: Word timing & policy repair, Safe-zone 9:16 / 16:9 / 1:1 ASS, Preview-first FFmpeg burn-in](assets/cards/r1/slot-2-three-pillars.svg)

## Why `legends-captions` exists

Raw speech-to-text subtitles and ad-hoc chat cleanup routinely break production video workflows:

1. **Mangled domain terms and stiff chat rewrites:** Raw ASR transcribes `LoRA` as `low raw` or `Seedance 2.0` as `C dance 2.0`, while pasting a subtitle file into a free-form chat window often rewrites your natural speaking voice, drops lines, and forgets your custom glossary on the very next video.
2. **Broken word timestamps and frozen spelled-out acronyms:** When a two-word misheard phrase is repaired into a four-word technical term, naive text replacements corrupt subtitle timecodes. Worse, generic cleanup collapses spoken letters like `L O R A` into a single token, freezing active-word highlight animations across four spoken syllables.
3. **Unescaped FFmpeg `libavfilter` paths on Windows and macOS:** Passing a raw Windows path (`C:\work\captions.ass`) or a filename containing quotes, brackets, or semicolons into `ffmpeg -filter_complex "ass=filename=..."` fails on drive colons or opens argument-injection risks (`CWE-88`).

`legends-captions` is a deterministic, zero-dependency Python CLI that handles all three in one auditable pipeline. It repairs phrases in context, redistributes word timings in proportion when a repair changes the word count, locks spoken acronym letters, renders SubStation Alpha (`.ass`), and escapes the FFmpeg `libavfilter` string.

## Ask in plain english

Once [`cto-legends`](https://github.com/avalonreset/cto-legends) is installed, you ask your coding agent in plain english. It inspects the active glossary, normalizes ASR drift, redistributes word timestamps, writes `.ass` scripts and JSON audit manifests, and formats safe FFmpeg burn-in filtergraphs:

![Say the job in plain words](assets/cards/r1/slot-3-plain-english-chains.svg)

## Architecture: contextual policy engine and deterministic ASS builder

![How contextual ASR policy and deterministic ASS rendering work](assets/cards/r1/slot-4-captions-architecture.svg)

### 1. Contextual ASR policy, proportional word timing, and spoken acronym lock (`policy.py`)

Before a single subtitle event is rendered, `apply_caption_policy` runs a deterministic two-pass pipeline over inline text, word-timed `.json` (`tokens`, `words`, `events`, or `segments`), or line-delimited `*.words.jsonl` word ledgers emitted by `legends-youtube` (`legends-yt-dlp` CrispASR Parakeet / NVIDIA NeMo Forced Aligner) and faster-whisper:

- **Longest-match domain glossary and grammar repair:** Repairs high-evidence ASR errors (`low raw` to `LoRA`, `C dance 2.0` / `exacting 2.0` to `Seedance 2.0`, `what is this unlock` to `what does this unlock`, `sticking the 30` to `sticking to 30`) while preserving trailing punctuation and surrounding prose.
- **Proportional millisecond timing redistribution (`distribute_timing`):** Whenever a phrase rule changes token count, the original audio time span (`first.start` to `last.end`) is subdivided evenly across the replacement tokens so active-word highlights never jump, overlap, or freeze.
- **Letter-by-letter spoken acronym lock (`mark_spoken_acronyms`):** Detects runs of single spoken letters matching known technical acronyms (`api`, `css`, `gpu`, `html`, `lora`, `nfa`, `seo`, `ui`, `ux`, `vram`) and tags each letter with `spoken_acronym_letter` so word-by-word captions highlight every syllable on beat.

| Heard by ASR | Display policy | Rule category |
| :--- | :--- | :--- |
| `low raw` / `low ra` / `low-ra` | `LoRA` | `domain_term` |
| `C dance 2.0` / `sea dance 2.0` | `Seedance 2.0` | `contextual_model_name` |
| `exacting 2.0` in AI-video context | `exciting as Seedance 2.0` | `contextual_model_name` |
| `what is this unlock` | `what does this unlock` | `grammar_repair` |
| `sticking the 30` | `sticking to 30` | `idiom_repair` |
| `L O R A` | `L O R A` (per-letter highlight lock) | `spoken_acronym_timing` |

### 2. Safe-zone ASS renderer, JSON audit manifests, and CWE-88 FFmpeg guard (`ass_builder.py` & `cli.py`)

Every subcommand in `legends-captions` is hardened against injection, non-finite timestamps, and accidental file overwrites:

| Command | Surface | What It Does |
| :--- | :--- | :--- |
| `legends-captions doctor` | **Readiness & FFmpeg/libass Check** | Verifies Python 3.11+, active style profile (`configs/default_vertical_4k60.json`), checkout state, `ffmpeg` / `ffprobe` paths and parsed versions, `libass` (`ass` / `subtitles`) filter availability (`ass_filter_available`), and non-blocking staleness advisories for older FFmpeg builds. |
| `legends-captions policy-report` | **Correction Rule Catalog** | Prints the full JSON catalog of active phrase rules, replacement strings, categories, confidence scores, and rationales. |
| `legends-captions normalize` | **Text Repair & QA Manifest** | Normalizes inline text or `--input` (`.json` / `*.words.jsonl`) with optional `--uppercase`, or emits a structured `legends_captions.policy_manifest.v1` JSON audit receipt (`--manifest`) recording every decision and token span. |
| `legends-captions render-ass` | **9:16 / 16:9 / 1:1 ASS Builder** | Ingests inline text, `.json`, or `legends-youtube` `*.words.jsonl` word ledgers and emits active-word (`--mode word`) or full-line (`--mode line`) `.ass` subtitle documents for any PlayRes canvas (`--width 2160 --height 3840` default) with atomic fail-closed writes (`--overwrite` required to replace existing files) and optional `--manifest-output`. |
| `legends-captions ffmpeg-filter` | **CWE-88 FFmpeg Filter Guard** | Escapes Windows drive colons, backslashes, quotes, brackets, commas, and semicolons into a deterministic `[0:v]setpts=PTS-STARTPTS,ass=filename='...'[v]` filtergraph string (`--json` supported). |

## Ad-hoc SRT burns vs `legends-captions`

![Comparison: Ad-hoc SRT burns & subscription apps vs Active-word caption engine // legends-captions](assets/cards/r1/slot-5-adhoc-vs-captions.svg)

## Quick start

```sh
# 1. Verify runtime health, active 4K60 profile, FFmpeg version, and libass filter support
legends-captions doctor
legends-captions policy-report

# 2. Preview contextual ASR phrase normalization and spoken acronym locking
legends-captions normalize --uppercase "low raw teaches the model"
legends-captions normalize --uppercase "it may not be as exacting 2.0,"
legends-captions normalize --manifest "L O R A."
legends-captions normalize --input video.words.jsonl --manifest

# 3. Render active-word 4K60 vertical (2160x3840) or 16:9 (3840x2160) ASS subtitles
legends-captions render-ass --uppercase "low raw teaches the model"
legends-captions render-ass --input video.words.jsonl --output captions.ass --manifest-output correction_manifest.json --uppercase --overwrite
legends-captions render-ass --input words.json --output captions.ass --manifest-output correction_manifest.json --uppercase --overwrite

# 4. Format an injection-safe FFmpeg libavfilter string for burn-in
legends-captions ffmpeg-filter --ass captions.ass --json
```

## Reference

<details>
<summary><strong>Upstream transcript and video handoffs (<code>legends-yt-dlp</code>, <code>legends-obs</code>, <code>legends-youtube</code>)</strong></summary>

`legends-captions` corrects, times, and renders captions without bundling heavy ASR model weights or recording audio itself. Pair it with sibling modules in the `cto-legends` ecosystem:

- [`legends-yt-dlp` (bundled in `legends-youtube`)](https://github.com/avalonreset/legends-youtube) to pull source videos, extract audio, and generate local GPU CrispASR Parakeet or NeMo Forced Aligner `*.words.jsonl` word ledgers that feed directly into `legends-captions render-ass --input <video>.words.jsonl` and `normalize --input <video>.words.jsonl`.
- [`legends-ambient-intelligence`](https://github.com/avalonreset/legends-ambient-intelligence) for recorded voice memos and offline Whisper or Parakeet transcription.
- [`legends-hyperyap`](https://github.com/avalonreset/legends-hyperyap) for live local voice dictation.
- [`legends-obs`](https://github.com/avalonreset/legends-obs) to capture verified local 4K60 tutorial and creator recordings.
- [`legends-youtube`](https://github.com/avalonreset/legends-youtube) to upload final captioned videos or attach subtitle tracks to draft uploads.

Read [docs/AGENT-RECIPE.md](docs/AGENT-RECIPE.md), [docs/architecture.md](docs/architecture.md), [Caption Intelligence Policy](wiki/policies/Caption%20Intelligence%20Policy.md), and [Revision Learning Policy](wiki/policies/Revision%20Learning%20Policy.md) for full QA and revision rules.

</details>

<details>
<summary><strong>Agent setup (via <code>cto-legends</code>) and standalone installation</strong></summary>

### Agent setup (via `cto-legends`)

Part of [cto-legends](https://github.com/avalonreset/cto-legends). The central router skill is vendored at [skills/cto-legends/SKILL.md](skills/cto-legends/SKILL.md); this module is not a separate registered skill and does not require an ambient MCP daemon.

Run `cto-legends handoff legends-captions` and read the returned installed recipe and task-readiness checks. If the module is missing, preview setup with `cto-legends install legends-captions`, perform the authorized setup, then repeat the handoff. Use `cto-legends check-updates` to compare your installed version with the catalog and published release. See [docs/AGENT-RECIPE.md](docs/AGENT-RECIPE.md) and [docs/install/agent-install-guide.md](docs/install/agent-install-guide.md) for the standalone recipe.

```sh
python -m venv .venv
python -m pip install -e .
legends-captions doctor
```

</details>

<details>
<summary><strong>Repository layout, verification, and FAQ</strong></summary>

```text
configs/    reusable caption style (default_vertical_4k60.json) and correction glossary
docs/       agent recipe, install guide, architecture, compatibility, and release checklist
routes.json machine-readable CLI command and cross-module handoff catalog
skills/     pinned copy of the central cto-legends router skill (only registered skill)
src/        zero-dependency Python package (policy, ass_builder, manifest, cli)
tests/      regression tests covering CLI smoke, symlink/CWE-88 guards, and phrase policy
wiki/       policies, playbooks, and QA checklists for active-word caption deployment
```

```sh
python -m pytest -v
python -m unittest discover -s tests
python scripts/check_release.py
```

**Does `legends-captions` bundle FFmpeg or ASR model weights?**
No. It is a deterministic, zero-dependency caption policy, normalization, and `.ass` subtitle / manifest engine (`doctor`, `policy-report`, `normalize`, `render-ass`, `ffmpeg-filter`) that works alongside external tools (`ffmpeg`, `faster-whisper`, or NVIDIA NeMo Parakeet/NFA) on your machine without bundling model weights or spawning hidden shell wrappers.

**Can I generate subtitles without burning them into a new video file?**
Yes. `legends-captions render-ass` emits standalone styled `.ass` subtitle documents and JSON policy-correction manifests (`--manifest-output`), and `legends-captions ffmpeg-filter --ass <path>` formats a safely escaped `libavfilter` `ass=filename='...'` filtergraph string for when you choose to run an FFmpeg burn-in pass.

</details>

## Contributing, security, and license

See [CONTRIBUTING.md](CONTRIBUTING.md), [SUPPORT.md](SUPPORT.md), and [SECURITY.md](SECURITY.md).

MIT License. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Copyright (c) 2026 Avalon Reset.

## Start here

Paste the [agent handoff block](#top) at the top of this page into your coding agent, let it wire the `cto-legends` router skill, and hand it a word-timed transcript to caption.

Running a business and not a terminal? Message Avalon Reset at [cto-legends.com/dm](https://cto-legends.com/dm) by text or voice note. It is free, and it goes straight to his desk. If you already know you want your own stack looked at, the $1,024 business intelligence plan is a written diagnosis with the evidence behind every call, plus a 10-15 minute recorded walkthrough of what to cut, fix and automate first, within 48 hours of getting your details. It is on [cto-legends.com/home#home-offer](https://cto-legends.com/home#home-offer).

<p align="center"><a href="https://cto-legends.com/dm"><img src="assets/cards/r1/slot-7-message-avalon-reset.svg" width="100%" alt="Want this way of working applied to your own stack? Message Avalon Reset at cto-legends.com/dm"></a></p>

<p align="center"><a href="https://github.com/stars/avalonreset/lists/cto-legends"><img src="assets/cards/r1/slot-collection-star-shrine.svg" width="100%" alt="GitHub Star List: The complete cto-legends collection on one page. Bookmark or star the router and every module from a single GitHub list."></a></p>

**Specification & benchmarks on cto-legends.com:**
- **Module specification & architecture matrix:** [cto-legends.com/modules/legends-captions](https://cto-legends.com/modules/legends-captions)
- **Related engineering dispatches:** [How to Choose MCP vs CLI Tools Without Context Bloat](https://cto-legends.com/blog?post=mcp-vs-cli) · [The 60-Minute AI Visibility Audit and Fix Scorecard](https://cto-legends.com/blog?post=ai-visibility-audit)
- **Ecosystem hub:** [cto-legends.com/home](https://cto-legends.com/home)
