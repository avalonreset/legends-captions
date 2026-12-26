"""Command line entrypoint for Legends Captions."""

from __future__ import annotations

import argparse
import errno
from importlib import resources
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading

from . import __version__
from .ass_builder import (
    MAX_TIMECODE_SECONDS,
    AssEvent,
    AssStyle,
    build_ass_document,
    escape_ffmpeg_ass_filter,
    format_ffmpeg_ass_filtergraph,
    validate_style_identifier,
)
from .manifest import build_policy_manifest
from .policy import (
    PHRASE_RULES,
    CaptionToken,
    PolicyResult,
    apply_caption_policy,
)


_CANDIDATE_REPO_ROOT = Path(__file__).resolve().parents[2]
MAX_CONFIG_BYTES = 1 * 1024 * 1024
MAX_INPUT_BYTES = 25 * 1024 * 1024
MAX_CAPTION_TOKENS = 200_000
MAX_JSON_DEPTH = 64
MAX_PROBE_STREAM_BYTES = 1 * 1024 * 1024
FFMPEG_PROBE_TIMEOUT_SECONDS = 10
FFMPEG_MIN_RECOMMENDED_MAJOR = 6
FFMPEG_MIN_RECOMMENDED_SNAPSHOT_YEAR = 2024
_JSONL_SUFFIXES = {".jsonl", ".ndjson"}
_MACOS_SYSTEM_SYMLINKS = {Path("/var"), Path("/tmp"), Path("/etc")}
_IO_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
_IO_REPARSE_TAG_SYMLINK = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
_WINDOWS_LINK_REPARSE_TAGS = (_IO_REPARSE_TAG_MOUNT_POINT, _IO_REPARSE_TAG_SYMLINK)
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
_TOOL_VERSION_LINE_RE = re.compile(r"^(?:ffmpeg|ffprobe)\s+version\s+(?P<version>\S+)", re.IGNORECASE)
_SNAPSHOT_ISO_DATE_RE = re.compile(r"(?:^|[^0-9])(20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?:$|[^0-9])")
_SNAPSHOT_COMPACT_DATE_RE = re.compile(r"(?:^|[-_.])(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:$|[-_.])")
_SEMVER_RE = re.compile(r"^(?:n|\d+:)?(\d+)\.(\d+)(?:\.(\d+))?", re.IGNORECASE)
_COPYRIGHT_YEAR_RE = re.compile(r"Copyright\s*\(c\)\s*\d{4}-(20\d{2})", re.IGNORECASE)
_FFMPEG_FILTER_LINE_RE = re.compile(r"^\s*[A-Za-z.]{2,6}\s+(?P<name>[A-Za-z0-9_]+)\s+\S+->\S+")
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")
_JSON_STRUCT_TOKEN_RE = re.compile(r'"(?:[^"\\]++|\\[\s\S])*+"?|[{\[\]}]')


def _check_json_depth(raw: str, *, max_depth: int = MAX_JSON_DEPTH) -> None:
    """Enforce deterministic JSON container nesting depth across all Python/OS runtimes."""
    depth = 0
    for match in _JSON_STRUCT_TOKEN_RE.finditer(raw):
        token = match.group(0)
        if token in "{[":
            depth += 1
            if depth > max_depth:
                raise RecursionError(f"JSON nesting depth exceeds maximum of {max_depth}.")
        elif token in "}]":
            if depth > 0:
                depth -= 1


def _contains_lone_surrogate(text: str) -> bool:
    return bool(_SURROGATE_RE.search(text))


def _reject_lone_surrogates(obj: object, *, context: str) -> None:
    """Iteratively reject lone UTF-16 surrogate code points in decoded JSON structures."""
    stack: list[object] = [obj]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            if _contains_lone_surrogate(current):
                raise ValueError(f"Invalid lone UTF-16 surrogate in {context}.")
        elif isinstance(current, dict):
            for key, value in current.items():
                if isinstance(key, str) and _contains_lone_surrogate(key):
                    raise ValueError(f"Invalid lone UTF-16 surrogate in {context}.")
                if isinstance(value, (str, dict, list)):
                    stack.append(value)
        elif isinstance(current, list):
            for item in current:
                if isinstance(item, (str, dict, list)):
                    stack.append(item)


def _configure_utf8_stdio() -> None:
    """Reconfigure real stdio TextIOWrappers to UTF-8 without touching StringIO test doubles."""
    stdout = sys.stdout
    if isinstance(stdout, io.TextIOWrapper):
        try:
            stdout.reconfigure(encoding="utf-8")
        except (OSError, ValueError, AttributeError):
            pass
    stderr = sys.stderr
    if isinstance(stderr, io.TextIOWrapper):
        try:
            stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (OSError, ValueError, AttributeError):
            pass


def _paths_collide(path_a: Path, path_b: Path) -> bool:
    abs_a = os.path.abspath(str(path_a))
    abs_b = os.path.abspath(str(path_b))
    if sys.platform in {"win32", "darwin"}:
        if os.path.normcase(abs_a).casefold() == os.path.normcase(abs_b).casefold():
            return True
    elif os.path.normcase(abs_a) == os.path.normcase(abs_b):
        return True
    try:
        if os.path.samefile(path_a, path_b):
            return True
    except OSError:
        pass
    return False


def resolve_project_root() -> Path:
    """Return the source checkout root if running from a repo checkout, else the active working directory."""
    if (_CANDIDATE_REPO_ROOT / ".legends-module").is_file():
        return _CANDIDATE_REPO_ROOT
    return Path.cwd().resolve()


PROJECT_ROOT = resolve_project_root()


def _reject_nonfinite(token: str) -> None:
    raise ValueError(f"Non-finite JSON number {token!r} is not allowed.")


def _stat_is_symlink_or_junction(st: object) -> bool:
    """Return True if an lstat result represents a symlink or Windows junction/reparse link."""
    mode = getattr(st, "st_mode", 0)
    if mode and stat.S_ISLNK(mode):
        return True
    reparse_tag = getattr(st, "st_reparse_tag", 0)
    if reparse_tag in _WINDOWS_LINK_REPARSE_TAGS:
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    if reparse_tag == 0 and bool(file_attrs & _FILE_ATTRIBUTE_REPARSE_POINT):
        return True
    return False


def _is_symlink_or_junction(path: Path) -> bool:
    """Return True if path is a symlink or Windows NTFS directory junction/reparse link (Python 3.11+ safe)."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass

    isjunction = getattr(os.path, "isjunction", None)
    if callable(isjunction):
        try:
            if isjunction(path):
                return True
        except (OSError, ValueError):
            pass

    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return False
    return _stat_is_symlink_or_junction(st)


def _check_parent_symlinks(path: Path) -> None:
    abs_path = Path(os.path.abspath(str(path)))
    for parent in abs_path.parents:
        if _is_symlink_or_junction(parent):
            if sys.platform == "darwin" and parent in _MACOS_SYSTEM_SYMLINKS:
                continue
            raise ValueError(f"Refusing path traversing symlink or junction directory: {parent}")
    if ".." in path.parts:
        if path.anchor:
            cur = Path(os.path.abspath(path.anchor))
            parts = path.parts[1:]
        else:
            cur = Path(os.path.abspath("."))
            parts = path.parts
            if _is_symlink_or_junction(cur) and not (sys.platform == "darwin" and cur in _MACOS_SYSTEM_SYMLINKS):
                raise ValueError(f"Refusing path traversing symlink or junction directory: {cur}")
        for part in parts[:-1]:
            if part == ".":
                continue
            if part == "..":
                cur = cur.parent
            else:
                cur = cur / part
            if _is_symlink_or_junction(cur):
                if sys.platform == "darwin" and cur in _MACOS_SYSTEM_SYMLINKS:
                    continue
                raise ValueError(f"Refusing path traversing symlink or junction directory: {cur}")


def _read_safe_text_file(path: Path, *, max_bytes: int, label: str) -> str:
    if _is_symlink_or_junction(path):
        raise ValueError(f"Refusing symlink or junction for {label}: {path}")
    _check_parent_symlinks(path)
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise
    if _stat_is_symlink_or_junction(st) or not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Refusing non-regular file for {label}: {path}")
    if st.st_size > max_bytes:
        raise ValueError(f"{label} exceeds maximum size of {max_bytes} bytes: {path}")
    if sys.platform != "win32":
        open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(str(path), open_flags)
        except OSError as exc:
            if exc.errno == getattr(errno, "ELOOP", None):
                raise ValueError(f"Refusing symlink or junction for {label}: {path}") from None
            raise
        try:
            handle = os.fdopen(fd, "rb")
        except Exception:
            os.close(fd)
            raise
    else:
        handle = open(path, "rb")
    with handle:
        fstat = os.fstat(handle.fileno())
        if not stat.S_ISREG(fstat.st_mode):
            raise ValueError(f"Refusing non-regular file for {label}: {path}")
        if st.st_ino and fstat.st_ino and (st.st_dev, st.st_ino) != (fstat.st_dev, fstat.st_ino):
            raise ValueError(f"Refusing file replaced during read for {label}: {path}")
        raw_bytes = handle.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise ValueError(f"{label} exceeds maximum size of {max_bytes} bytes: {path}")
    try:
        return raw_bytes.decode("utf-8", errors="strict").removeprefix("\ufeff")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Invalid UTF-8 encoding in {label}: {path} ({exc})") from None


def _read_safe_json_file(path: Path, *, max_bytes: int, label: str) -> object:
    raw = _read_safe_text_file(path, max_bytes=max_bytes, label=label)
    try:
        _check_json_depth(raw)
        payload = json.loads(raw, parse_constant=_reject_nonfinite)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON in {label} ({path.name} line {exc.lineno}, column {exc.colno}): {exc.msg}"
        ) from None
    except RecursionError:
        raise ValueError(f"Invalid JSON in {label} ({path.name}): nesting depth exceeded.") from None
    if "\\u" in raw or _contains_lone_surrogate(raw):
        _reject_lone_surrogates(payload, context=f"{label} ({path.name})")
    return payload


def _preflight_output_target(path: Path, *, overwrite: bool, label: str) -> None:
    if _is_symlink_or_junction(path):
        raise ValueError(f"Refusing symlink or junction output path for {label}: {path}")
    _check_parent_symlinks(path)
    abs_path = Path(os.path.abspath(str(path)))
    for parent in abs_path.parents:
        try:
            parent_st = os.lstat(parent)
        except FileNotFoundError:
            continue
        if _stat_is_symlink_or_junction(parent_st):
            if sys.platform == "darwin" and parent in _MACOS_SYSTEM_SYMLINKS:
                continue
            raise ValueError(f"Refusing path traversing symlink or junction directory: {parent}")
        if not stat.S_ISDIR(parent_st.st_mode):
            raise ValueError(f"Refusing output path whose parent is not a directory for {label}: {parent}")
        break
    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    if _stat_is_symlink_or_junction(st) or not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Refusing non-regular output target for {label}: {path}")
    if not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing {label} without --overwrite: {path}")


def _write_safe_file(path: Path, content: str, *, overwrite: bool, label: str) -> None:
    _preflight_output_target(path, overwrite=overwrite, label=label)
    path.parent.mkdir(parents=True, exist_ok=True)
    _check_parent_symlinks(path)
    if not overwrite:
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        if hasattr(os, "O_BINARY"):
            open_flags |= os.O_BINARY
        try:
            fd = os.open(str(path), open_flags, 0o666)
        except FileExistsError:
            raise FileExistsError(f"Refusing to overwrite existing {label} without --overwrite: {path}") from None
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except Exception:
            os.close(fd)
            with suppress_os_error():
                path.unlink(missing_ok=True)
            raise
        try:
            with handle:
                handle.write(content)
        except Exception:
            with suppress_os_error():
                path.unlink(missing_ok=True)
            raise
        return
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        if _is_symlink_or_junction(path):
            raise ValueError(f"Refusing symlink or junction output path for {label}: {path}")
        _check_parent_symlinks(path)
        try:
            existing_st = path.lstat()
        except FileNotFoundError:
            existing_st = None
        if existing_st is not None and (
            _stat_is_symlink_or_junction(existing_st) or not stat.S_ISREG(existing_st.st_mode)
        ):
            raise ValueError(f"Refusing non-regular output target for {label}: {path}")
        os.replace(tmp_path, path)
    except Exception:
        with suppress_os_error():
            tmp_path.unlink(missing_ok=True)
        raise


class suppress_os_error:
    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return exc_type is not None and issubclass(exc_type, OSError)


def default_config_path() -> Path:
    packaged = Path(__file__).resolve().parent / "data" / "default_vertical_4k60.json"
    if packaged.is_file():
        return packaged
    repo_cfg = resolve_project_root() / "configs" / "default_vertical_4k60.json"
    return repo_cfg


DEFAULT_CONFIG = default_config_path()


def load_config(path: Path | None = None) -> dict[str, object]:
    if path is not None:
        payload = _read_safe_json_file(Path(path), max_bytes=MAX_CONFIG_BYTES, label="config file")
        if not isinstance(payload, dict):
            raise ValueError("Config file must contain a JSON object.")
        profile = payload.get("profile")
        if profile is not None and not isinstance(profile, str):
            raise ValueError("Config 'profile' must be a string or null.")
        return payload

    try:
        resource = resources.files("legends_captions").joinpath("data", "default_vertical_4k60.json")
        raw = resource.read_text(encoding="utf-8")
        _check_json_depth(raw)
        payload = json.loads(raw, parse_constant=_reject_nonfinite)
        if isinstance(payload, dict):
            return payload
    except Exception:
        pass

    for candidate in (default_config_path(), _CANDIDATE_REPO_ROOT / "configs" / "default_vertical_4k60.json"):
        if candidate.is_file() and not _is_symlink_or_junction(candidate):
            payload = _read_safe_json_file(candidate, max_bytes=MAX_CONFIG_BYTES, label="default config file")
            if isinstance(payload, dict):
                return payload
    raise FileNotFoundError("No default caption config found (looked in package data and configs/).")


def _resolve_external_binary(name: str) -> str | None:
    """Resolve an external binary from explicit absolute PATH entries without CWD or script-shim hijacking."""
    if not name or name in {".", ".."} or "\x00" in name or os.sep in name or (os.altsep and os.altsep in name):
        return None
    raw_path = os.environ.get("PATH", "")
    if not raw_path:
        return None

    cwd_norm: str | None = None
    if sys.platform == "win32":
        try:
            cwd_norm = os.path.normcase(os.path.abspath(str(Path.cwd().resolve())))
        except OSError:
            cwd_norm = os.path.normcase(os.path.abspath(os.getcwd()))

    candidate_name = f"{name}.exe" if sys.platform == "win32" else name

    for raw_entry in raw_path.split(os.pathsep):
        entry = raw_entry.strip()
        if sys.platform == "win32" and len(entry) >= 2 and entry[0] == '"' and entry[-1] == '"':
            entry = entry[1:-1].strip()
        if not entry or entry in {".", ".."} or "\x00" in entry:
            continue
        dir_path = Path(entry)
        if not dir_path.is_absolute():
            continue
        try:
            resolved_dir = dir_path.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        try:
            dir_st = os.stat(resolved_dir)
        except (OSError, ValueError):
            continue
        if not stat.S_ISDIR(dir_st.st_mode):
            continue
        if cwd_norm is not None:
            if os.path.normcase(os.path.abspath(str(resolved_dir))) == cwd_norm:
                continue

        candidate = dir_path / candidate_name
        try:
            os.lstat(candidate)
        except (OSError, ValueError):
            continue
        try:
            resolved_cand = candidate.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            if _is_symlink_or_junction(candidate):
                continue
            resolved_cand = resolved_dir / candidate_name
        try:
            cand_st = os.stat(resolved_cand)
        except (OSError, ValueError):
            continue
        if not stat.S_ISREG(cand_st.st_mode):
            continue
        if sys.platform == "win32":
            if resolved_cand.suffix.lower() != ".exe":
                continue
            if cwd_norm is not None and os.path.normcase(os.path.abspath(str(resolved_cand.parent))) == cwd_norm:
                continue
        else:
            if not os.access(resolved_cand, os.X_OK):
                continue
        return str(resolved_cand)
    return None


def _drain_stream_bounded(stream: object, max_bytes: int, sink: list[bytes]) -> None:
    remaining = max_bytes
    try:
        read_fn = getattr(stream, "read1", stream.read)  # type: ignore[attr-defined]
        while True:
            chunk = read_fn(65536)
            if not chunk:
                break
            if remaining > 0:
                keep = chunk[:remaining]
                sink.append(keep)
                remaining -= len(keep)
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()  # type: ignore[attr-defined]
        except (OSError, ValueError):
            pass


def _probe_tool_command(
    argv: list[str],
    *,
    timeout: int = FFMPEG_PROBE_TIMEOUT_SECONDS,
    max_stream_bytes: int | None = None,
) -> tuple[bool, str, str | None]:
    """Run an external tool probe directly via argv without invoking a shell, bounding captured output per stream."""
    stream_limit = MAX_PROBE_STREAM_BYTES if max_stream_bytes is None else max_stream_bytes
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
    except OSError as exc:
        return False, "", str(exc)

    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    threads: list[threading.Thread] = []
    if proc.stdout is not None:
        t_out = threading.Thread(
            target=_drain_stream_bounded,
            args=(proc.stdout, stream_limit, stdout_chunks),
            daemon=True,
        )
        t_out.start()
        threads.append(t_out)
    if proc.stderr is not None:
        t_err = threading.Thread(
            target=_drain_stream_bounded,
            args=(proc.stderr, stream_limit, stderr_chunks),
            daemon=True,
        )
        t_err.start()
        threads.append(t_err)

    try:
        returncode = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        with suppress_os_error():
            proc.kill()
        try:
            proc.wait(timeout=2)
        except (subprocess.TimeoutExpired, OSError):
            pass
        for thread in threads:
            thread.join(timeout=1.0)
        return False, "", f"timed out after {timeout}s"

    for thread in threads:
        thread.join(timeout=1.0)

    stdout_text = b"".join(stdout_chunks).decode("utf-8", errors="replace")
    stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
    combined = "\n".join(part for part in (stdout_text, stderr_text) if part)
    if returncode != 0:
        return False, combined, f"exited with status {returncode}"
    return True, combined, None


def _parse_tool_version(output: str) -> tuple[str | None, str | None]:
    for line in output.splitlines()[:10]:
        stripped = line.strip()
        match = _TOOL_VERSION_LINE_RE.match(stripped)
        if match:
            return match.group("version"), stripped
    return None, None


def _ffmpeg_version_advisory(version: str | None, raw_line: str | None = None) -> str | None:
    if not version:
        return None
    semver_match = _SEMVER_RE.match(version)
    if semver_match:
        major = int(semver_match.group(1))
        if major < FFMPEG_MIN_RECOMMENDED_MAJOR:
            return (
                f"FFmpeg build '{version}' is older than {FFMPEG_MIN_RECOMMENDED_MAJOR}.0; "
                f"consider upgrading to FFmpeg {FFMPEG_MIN_RECOMMENDED_MAJOR}.0+ for current libass and filter compatibility."
            )
        return None
    iso_match = _SNAPSHOT_ISO_DATE_RE.search(version)
    if iso_match:
        year = int(iso_match.group(1))
        if year < FFMPEG_MIN_RECOMMENDED_SNAPSHOT_YEAR:
            return (
                f"FFmpeg build '{version}' is a pre-{FFMPEG_MIN_RECOMMENDED_SNAPSHOT_YEAR} snapshot; "
                f"consider upgrading to FFmpeg {FFMPEG_MIN_RECOMMENDED_MAJOR}.0+ for current libass and filter compatibility."
            )
        return None
    compact_match = _SNAPSHOT_COMPACT_DATE_RE.search(version)
    if compact_match:
        year = int(compact_match.group(1))
        if year < FFMPEG_MIN_RECOMMENDED_SNAPSHOT_YEAR:
            return (
                f"FFmpeg build '{version}' is a pre-{FFMPEG_MIN_RECOMMENDED_SNAPSHOT_YEAR} snapshot; "
                f"consider upgrading to FFmpeg {FFMPEG_MIN_RECOMMENDED_MAJOR}.0+ for current libass and filter compatibility."
            )
        return None
    copyright_match = _COPYRIGHT_YEAR_RE.search(raw_line or "")
    if copyright_match:
        year = int(copyright_match.group(1))
        if year < FFMPEG_MIN_RECOMMENDED_SNAPSHOT_YEAR:
            return (
                f"FFmpeg build '{version}' appears to be from {year} (pre-{FFMPEG_MIN_RECOMMENDED_SNAPSHOT_YEAR}); "
                f"consider upgrading to FFmpeg {FFMPEG_MIN_RECOMMENDED_MAJOR}.0+ for current libass and filter compatibility."
            )
    return None


def _parse_ffmpeg_filters(output: str) -> set[str]:
    filters: set[str] = set()
    for line in output.splitlines():
        match = _FFMPEG_FILTER_LINE_RE.match(line)
        if match:
            filters.add(match.group("name"))
    return filters


def _probe_ffmpeg_capabilities(
    ffmpeg_path: str | None,
    ffprobe_path: str | None,
) -> dict[str, object]:
    advisories: list[str] = []
    ffmpeg_version: str | None = None
    ffprobe_version: str | None = None
    ass_filter_available = False
    subtitles_filter_available = False

    if ffmpeg_path:
        ok, version_out, err = _probe_tool_command([ffmpeg_path, "-version"])
        if ok:
            ffmpeg_version, raw_line = _parse_tool_version(version_out)
            if ffmpeg_version is None:
                advisories.append("Could not parse FFmpeg version string from 'ffmpeg -version'.")
            else:
                stale_note = _ffmpeg_version_advisory(ffmpeg_version, raw_line)
                if stale_note:
                    advisories.append(stale_note)
        else:
            advisories.append(f"FFmpeg version probe failed ({err}); burn-in readiness could not be verified.")

        filters_ok, filters_out, filters_err = _probe_tool_command([ffmpeg_path, "-hide_banner", "-filters"])
        if filters_ok:
            filters = _parse_ffmpeg_filters(filters_out)
            ass_filter_available = "ass" in filters
            subtitles_filter_available = "subtitles" in filters
            if not ass_filter_available:
                advisories.append(
                    "FFmpeg 'ass' filter (libass) is unavailable; ASS burn-in will fail until FFmpeg is compiled with --enable-libass."
                )
        else:
            advisories.append(
                f"FFmpeg filter probe failed ({filters_err}); 'ass' filter availability could not be verified."
            )
    else:
        advisories.append(
            "FFmpeg not found on PATH; offline ASS generation works, but video burn-in requires FFmpeg with libass."
        )

    if ffprobe_path:
        ok, version_out, err = _probe_tool_command([ffprobe_path, "-version"])
        if ok:
            ffprobe_version, _ = _parse_tool_version(version_out)
            if ffprobe_version is None:
                advisories.append("Could not parse ffprobe version string from 'ffprobe -version'.")
        else:
            advisories.append(f"ffprobe version probe failed ({err}).")
    else:
        advisories.append("ffprobe not found on PATH; offline ASS generation works, but media stream probing requires ffprobe.")

    return {
        "ffmpeg_version": ffmpeg_version,
        "ffprobe_version": ffprobe_version,
        "ass_filter_available": ass_filter_available,
        "subtitles_filter_available": subtitles_filter_available,
        "advisories": advisories,
    }


def command_doctor(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config) if args.config else None)
    root = resolve_project_root()
    raw_dir = root / ".raw" / "sources"
    raw_sources = sorted(raw_dir.glob("*")) if raw_dir.is_dir() and not _is_symlink_or_junction(raw_dir) else []
    ffmpeg_path = _resolve_external_binary("ffmpeg")
    ffprobe_path = _resolve_external_binary("ffprobe")
    media_probe = _probe_ffmpeg_capabilities(ffmpeg_path, ffprobe_path)
    report = {
        "project": "Legends Captions",
        "version": __version__,
        "root": str(root),
        "source_checkout": (root / ".legends-module").is_file(),
        "config_profile": config.get("profile"),
        "raw_source_files": len(raw_sources),
        "ffmpeg": ffmpeg_path,
        "ffmpeg_version": media_probe["ffmpeg_version"],
        "ffprobe": ffprobe_path,
        "ffprobe_version": media_probe["ffprobe_version"],
        "ass_filter_available": media_probe["ass_filter_available"],
        "subtitles_filter_available": media_probe["subtitles_filter_available"],
        "advisories": media_probe["advisories"],
        "python": sys.executable,
    }
    print(json.dumps(report, indent=2))
    return 0


def command_policy_report(_: argparse.Namespace) -> int:
    report = [
        {
            "match": " ".join(rule.match),
            "replacement": " ".join(rule.replacement),
            "category": rule.category,
            "confidence": rule.confidence,
            "reason": rule.reason,
        }
        for rule in PHRASE_RULES
    ]
    print(json.dumps(report, indent=2))
    return 0


def _split_bounded_words(text: str, *, remaining: int, loc: str = "") -> list[str]:
    if remaining < 0:
        raise ValueError(f"Caption input exceeds maximum of {MAX_CAPTION_TOKENS} tokens{loc}.")
    words = text.split(None, remaining)
    if len(words) > remaining:
        raise ValueError(f"Caption input exceeds maximum of {MAX_CAPTION_TOKENS} tokens{loc}.")
    return words


def command_normalize(args: argparse.Namespace) -> int:
    if args.input and args.text:
        raise ValueError("Provide either positional text or --input <json_or_jsonl_path>, not both.")
    if args.input:
        tokens = _load_caption_input_tokens(Path(args.input), default_start=0.0)
        if len(tokens) > MAX_CAPTION_TOKENS:
            raise ValueError(f"Caption input exceeds maximum of {MAX_CAPTION_TOKENS} tokens.")
        result = apply_caption_policy(tokens)
        source = str(args.input)
    elif args.text:
        text = " ".join(args.text)
        if _contains_lone_surrogate(text):
            raise ValueError("Invalid lone UTF-16 surrogate in input text.")
        words = _split_bounded_words(text, remaining=MAX_CAPTION_TOKENS)
        result = apply_caption_policy(words)
        source = "cli"
    else:
        raise ValueError("Provide either positional text or --input <json_or_jsonl_path>.")

    if args.manifest:
        print(json.dumps(build_policy_manifest(result, source=source), indent=2))
    else:
        print(result.caption_text(uppercase=args.uppercase))
    return 0


def command_ffmpeg_filter(args: argparse.Namespace) -> int:
    filter_complex = format_ffmpeg_ass_filtergraph(args.ass)
    ass_path = Path(args.ass)
    if _is_symlink_or_junction(ass_path):
        raise ValueError(f"Refusing symlink or junction path for --ass: {ass_path}")
    _check_parent_symlinks(ass_path)
    if args.json:
        payload = {
            "ass_path": str(args.ass),
            "escaped_filename": escape_ffmpeg_ass_filter(args.ass),
            "filter_complex": filter_complex,
        }
        print(json.dumps(payload, indent=2))
    else:
        print(filter_complex)
    return 0


def _validate_timestamp(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"Invalid {field_name} {value!r}: expected finite number.")
    try:
        parsed = float(value)
    except (ValueError, OverflowError):
        raise ValueError(f"Invalid {field_name} {value!r}: expected finite number.") from None
    if not math.isfinite(parsed) or parsed < 0.0 or parsed > MAX_TIMECODE_SECONDS:
        raise ValueError(f"Invalid {field_name} {value!r}: expected 0.0 <= {field_name} <= {MAX_TIMECODE_SECONDS}.")
    return parsed


def _format_location(source_name: str | None, line_no: int | None) -> str:
    if source_name and line_no is not None:
        return f" in {source_name} at line {line_no}"
    if line_no is not None:
        return f" at line {line_no}"
    if source_name:
        return f" in {source_name}"
    return ""


def _parse_jsonl_records(raw: str, *, source_name: str) -> list[tuple[int, dict[str, object]]]:
    records: list[tuple[int, dict[str, object]]] = []
    normalized_raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    for line_no, raw_line in enumerate(normalized_raw.split("\n"), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if len(records) >= MAX_CAPTION_TOKENS:
            raise ValueError(
                f"Caption input exceeds maximum of {MAX_CAPTION_TOKENS} tokens in {source_name} at line {line_no}."
            )
        try:
            _check_json_depth(stripped)
            obj = json.loads(stripped, parse_constant=_reject_nonfinite)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"Malformed JSONL in {source_name} at line {line_no} (column {exc.colno}): {exc.msg}"
            ) from None
        except RecursionError:
            raise ValueError(
                f"Malformed JSONL in {source_name} at line {line_no}: nesting depth exceeded."
            ) from None
        except ValueError as exc:
            raise ValueError(f"Malformed JSONL in {source_name} at line {line_no}: {exc}") from None
        if not isinstance(obj, dict):
            raise ValueError(
                f"Malformed JSONL in {source_name} at line {line_no}: expected JSON object, got {type(obj).__name__}."
            )
        if "\\u" in stripped or _contains_lone_surrogate(stripped):
            _reject_lone_surrogates(obj, context=f"{source_name} at line {line_no}")
        records.append((line_no, obj))
    if not records:
        raise ValueError(f"Input JSONL file contains no JSON objects: {source_name}")
    return records


def _tokens_from_items(
    items: list[object],
    default_start: float,
    *,
    source_name: str | None = None,
    line_numbers: list[int] | None = None,
    strict_objects: bool = False,
) -> list[CaptionToken]:
    tokens: list[CaptionToken] = []
    cursor = _validate_timestamp(default_start, "start")
    for idx_item, item in enumerate(items):
        line_no = line_numbers[idx_item] if line_numbers is not None else None
        loc = _format_location(source_name, line_no)
        if not strict_objects and isinstance(item, str):
            if _contains_lone_surrogate(item):
                raise ValueError(f"Invalid lone UTF-16 surrogate{loc}.")
            words = _split_bounded_words(item, remaining=MAX_CAPTION_TOKENS - len(tokens), loc=loc)
            for word in words:
                end_cur = min(MAX_TIMECODE_SECONDS, cursor + 0.35)
                tokens.append(CaptionToken(text=word, start=cursor, end=end_cur, source_text=word))
                cursor = end_cur
            continue
        if not isinstance(item, dict):
            if strict_objects:
                raise ValueError(f"Malformed record{loc}: expected JSON object, got {type(item).__name__}.")
            continue
        raw_text = ""
        for field_key in ("word", "text", "token"):
            val = item.get(field_key)
            if val is None:
                continue
            if not isinstance(val, str):
                raise ValueError(f"Invalid token text{loc}: expected string, got {type(val).__name__}.")
            if _contains_lone_surrogate(val):
                raise ValueError(f"Invalid lone UTF-16 surrogate{loc}.")
            candidate = val.strip()
            if candidate and not raw_text:
                raw_text = candidate
        if not raw_text:
            if strict_objects:
                raise ValueError(f"Missing non-empty 'word', 'text', or 'token' field{loc}.")
            continue
        words = _split_bounded_words(raw_text, remaining=MAX_CAPTION_TOKENS - len(tokens), loc=loc)
        raw_start = item["start"] if item.get("start") is not None else item.get("start_seconds")
        raw_end = item["end"] if item.get("end") is not None else item.get("end_seconds")
        try:
            start_val = _validate_timestamp(raw_start, "start") if raw_start is not None else cursor
            end_val = (
                _validate_timestamp(raw_end, "end")
                if raw_end is not None
                else min(MAX_TIMECODE_SECONDS, start_val + max(0.35, 0.35 * len(words)))
            )
        except ValueError as exc:
            if loc:
                raise ValueError(f"{str(exc).removesuffix('.')}{loc}") from None
            raise
        if end_val < start_val:
            raise ValueError(f"Invalid token timing{loc}: end ({end_val}) precedes start ({start_val}).")
        if end_val == start_val:
            end_val = min(MAX_TIMECODE_SECONDS, start_val + max(0.35, 0.35 * len(words)))
        step = (end_val - start_val) / len(words)
        for idx, word in enumerate(words):
            w_start = start_val + idx * step
            w_end = end_val if idx == len(words) - 1 else start_val + (idx + 1) * step
            tokens.append(CaptionToken(text=word, start=w_start, end=w_end, source_text=word))
        cursor = end_val
    return tokens


def _tokens_from_json_payload(payload: object, default_start: float = 0.0) -> list[CaptionToken]:
    if isinstance(payload, str):
        payload = payload.removeprefix("\ufeff")
        try:
            _check_json_depth(payload)
            parsed = json.loads(payload, parse_constant=_reject_nonfinite)
        except json.JSONDecodeError as exc:
            if exc.msg == "Extra data" and payload.lstrip().startswith("{"):
                records = _parse_jsonl_records(payload, source_name="input")
                return _tokens_from_items(
                    [row for _, row in records],
                    default_start,
                    source_name="input",
                    line_numbers=[line_no for line_no, _ in records],
                    strict_objects=True,
                )
            raise ValueError(f"Invalid JSON input (line {exc.lineno}, column {exc.colno}): {exc.msg}") from None
        except RecursionError:
            raise ValueError("Invalid JSON input: nesting depth exceeded.") from None
        if "\\u" in payload or _contains_lone_surrogate(payload):
            _reject_lone_surrogates(parsed, context="input")
        if isinstance(parsed, dict) and not any(
            isinstance(parsed.get(key), list) for key in ("tokens", "words", "events", "segments")
        ) and any(parsed.get(key) is not None for key in ("word", "text", "token")):
            return _tokens_from_items([parsed], default_start, source_name="input", line_numbers=[1], strict_objects=True)
        payload = parsed

    items: list[object]
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for key in ("tokens", "words", "events", "segments"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                items = candidate
                break
        else:
            raise ValueError("Input JSON object must contain a 'tokens', 'words', 'events', or 'segments' list.")
    else:
        raise ValueError("Input JSON must be a list of token/segment objects or a dict containing one.")

    return _tokens_from_items(items, default_start)


def _load_caption_input_tokens(
    path: Path,
    *,
    default_start: float = 0.0,
    max_bytes: int | None = None,
) -> list[CaptionToken]:
    limit = MAX_INPUT_BYTES if max_bytes is None else max_bytes
    label = "input JSONL file" if path.suffix.lower() in _JSONL_SUFFIXES else "input JSON file"
    raw = _read_safe_text_file(path, max_bytes=limit, label=label)
    if path.suffix.lower() in _JSONL_SUFFIXES:
        records = _parse_jsonl_records(raw, source_name=path.name)
        return _tokens_from_items(
            [row for _, row in records],
            default_start,
            source_name=path.name,
            line_numbers=[line_no for line_no, _ in records],
            strict_objects=True,
        )
    try:
        _check_json_depth(raw)
        payload = json.loads(raw, parse_constant=_reject_nonfinite)
    except json.JSONDecodeError as exc:
        if exc.msg == "Extra data" and raw.lstrip().startswith("{"):
            records = _parse_jsonl_records(raw, source_name=path.name)
            return _tokens_from_items(
                [row for _, row in records],
                default_start,
                source_name=path.name,
                line_numbers=[line_no for line_no, _ in records],
                strict_objects=True,
            )
        raise ValueError(
            f"Invalid JSON in {label} ({path.name} line {exc.lineno}, column {exc.colno}): {exc.msg}"
        ) from None
    except RecursionError:
        raise ValueError(f"Invalid JSON in {label} ({path.name}): nesting depth exceeded.") from None
    if "\\u" in raw or _contains_lone_surrogate(raw):
        _reject_lone_surrogates(payload, context=f"{label} ({path.name})")
    return _tokens_from_json_payload(payload, default_start=default_start)


def _resolve_render_policy(args: argparse.Namespace) -> PolicyResult:
    start = _validate_timestamp(args.start, "--start")
    duration_arg: float | None = None
    if args.duration is not None:
        if isinstance(args.duration, bool) or not isinstance(args.duration, (int, float, str)):
            raise ValueError(
                f"Invalid --duration {args.duration!r}: expected positive finite number <= {MAX_TIMECODE_SECONDS}."
            )
        try:
            duration_arg = float(args.duration)
        except (ValueError, OverflowError):
            raise ValueError(
                f"Invalid --duration {args.duration!r}: expected positive finite number <= {MAX_TIMECODE_SECONDS}."
            ) from None
        if not math.isfinite(duration_arg) or duration_arg <= 0.0 or duration_arg > MAX_TIMECODE_SECONDS:
            raise ValueError(
                f"Invalid --duration {args.duration!r}: expected positive finite number <= {MAX_TIMECODE_SECONDS}."
            )
    if args.input and args.text:
        raise ValueError("Provide either positional text or --input <json_or_jsonl_path>, not both.")
    if args.input:
        input_path = Path(args.input)
        tokens = _load_caption_input_tokens(input_path, default_start=start)
        if len(tokens) > MAX_CAPTION_TOKENS:
            raise ValueError(f"Caption input exceeds maximum of {MAX_CAPTION_TOKENS} tokens.")
    elif args.text:
        inline_text = " ".join(args.text)
        if _contains_lone_surrogate(inline_text):
            raise ValueError("Invalid lone UTF-16 surrogate in input text.")
        words = _split_bounded_words(inline_text, remaining=MAX_CAPTION_TOKENS)
        duration = duration_arg if duration_arg is not None else max(1.0, len(words) * 0.35)
        if start + duration > MAX_TIMECODE_SECONDS:
            raise ValueError(f"Start + duration exceeds maximum {MAX_TIMECODE_SECONDS} seconds.")
        step = duration / max(1, len(words))
        tokens = [
            CaptionToken(
                text=word,
                start=start + idx * step,
                end=start + (idx + 1) * step,
                source_text=word,
            )
            for idx, word in enumerate(words)
        ]
    else:
        raise ValueError("Provide either positional text or --input <json_or_jsonl_path>.")
    return apply_caption_policy(tokens)


def command_render_ass(args: argparse.Namespace) -> int:
    validate_style_identifier(args.font, "--font")
    if not (16 <= args.width <= 16384):
        raise ValueError(f"Invalid --width {args.width!r}: expected integer in 16..16384.")
    if not (16 <= args.height <= 16384):
        raise ValueError(f"Invalid --height {args.height!r}: expected integer in 16..16384.")
    if not (1 <= args.font_size <= 1000):
        raise ValueError(f"Invalid --font-size {args.font_size!r}: expected integer in 1..1000.")

    result = _resolve_render_policy(args)
    events: list[AssEvent] = []
    cursor = _validate_timestamp(args.start, "--start")
    if args.mode == "line":
        if result.tokens:
            starts = [tok.start for tok in result.tokens if tok.start is not None]
            ends = [tok.end for tok in result.tokens if tok.end is not None]
            first_start = min(starts) if starts else cursor
            last_end = max(ends) if ends else first_start + max(1.0, len(result.tokens) * 0.35)
            if last_end < first_start:
                last_end = first_start
            events.append(
                AssEvent(
                    start=first_start,
                    end=last_end,
                    text=result.caption_text(uppercase=args.uppercase),
                )
            )
    else:
        for token in result.tokens:
            t_start = token.start if token.start is not None else cursor
            if token.end is not None and round(token.end * 100) > round(t_start * 100):
                t_end = token.end
            else:
                t_end = min(MAX_TIMECODE_SECONDS, t_start + 0.35)
            display = token.text.upper() if args.uppercase else token.text
            events.append(AssEvent(start=t_start, end=t_end, text=display))
            cursor = t_end

        orig_starts = [ev.start for ev in events]
        for i in range(len(events) - 1):
            if orig_starts[i] > orig_starts[i + 1]:
                continue
            cur = events[i]
            nxt = events[i + 1]
            cur_s_cs = round(cur.start * 100)
            cur_e_cs = round(cur.end * 100)
            nxt_s_cs = round(nxt.start * 100)
            if cur.end <= nxt.start and cur_e_cs <= nxt_s_cs:
                continue
            if nxt_s_cs > cur_s_cs:
                events[i] = AssEvent(start=cur.start, end=nxt.start, text=cur.text, style=cur.style)
            else:
                min_end = min(MAX_TIMECODE_SECONDS, (cur_s_cs + 1) / 100.0)
                clamped_end = max(cur.start, min_end)
                events[i] = AssEvent(start=cur.start, end=clamped_end, text=cur.text, style=cur.style)
                new_nxt_start = max(nxt.start, clamped_end)
                new_nxt_end = nxt.end
                if round(new_nxt_end * 100) <= round(new_nxt_start * 100):
                    new_nxt_end = min(MAX_TIMECODE_SECONDS, new_nxt_start + 0.35)
                events[i + 1] = AssEvent(
                    start=new_nxt_start,
                    end=max(new_nxt_start, new_nxt_end),
                    text=nxt.text,
                    style=nxt.style,
                )

    style = AssStyle(font=args.font, font_size=args.font_size)
    ass_doc = build_ass_document(events, width=args.width, height=args.height, style=style)
    try:
        ass_doc.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise ValueError(f"Rendered ASS output is not valid UTF-8: {exc}") from None

    overwrite = bool(getattr(args, "overwrite", False))
    output_path = Path(args.output) if args.output else None
    manifest_path = Path(args.manifest_output) if args.manifest_output else None
    manifest_content: str | None = None
    if manifest_path is not None:
        manifest = build_policy_manifest(result, source=str(args.input) if args.input else "cli")
        manifest_content = json.dumps(manifest, indent=2) + "\n"
        try:
            manifest_content.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError(f"Rendered manifest output is not valid UTF-8: {exc}") from None

    if output_path is not None and manifest_path is not None:
        if _paths_collide(output_path, manifest_path):
            raise ValueError(f"--output and --manifest-output must not refer to the same path: {output_path}")
    if output_path is not None:
        _preflight_output_target(output_path, overwrite=overwrite, label="--output file")
    if manifest_path is not None:
        _preflight_output_target(manifest_path, overwrite=overwrite, label="--manifest-output file")

    manifest_created = False
    if manifest_path is not None and manifest_content is not None:
        try:
            manifest_path.lstat()
            manifest_existed = True
        except FileNotFoundError:
            manifest_existed = False
        _write_safe_file(
            manifest_path,
            manifest_content,
            overwrite=overwrite,
            label="--manifest-output file",
        )
        manifest_created = not manifest_existed

    if output_path is not None:
        try:
            _write_safe_file(output_path, ass_doc, overwrite=overwrite, label="--output file")
        except Exception:
            if manifest_created and manifest_path is not None and not _is_symlink_or_junction(manifest_path):
                with suppress_os_error():
                    manifest_path.unlink(missing_ok=True)
            raise
        receipt = {
            "status": "ok",
            "ass_path": str(output_path),
            "manifest_path": str(manifest_path) if manifest_path is not None else None,
            "events": len(events),
            "decisions": len(result.decisions),
            "caption_text": result.caption_text(uppercase=args.uppercase),
        }
        print(json.dumps(receipt, indent=2))
    else:
        print(ass_doc, end="")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="legends-captions")
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser("doctor", help="Report local project readiness.")
    doctor.add_argument("--config", help="Optional config JSON path.")
    doctor.set_defaults(func=command_doctor)

    policy = subparsers.add_parser("policy-report", help="Print contextual correction policy rules.")
    policy.set_defaults(func=command_policy_report)

    normalize = subparsers.add_parser(
        "normalize",
        help="Normalize inline text or timed JSON / *.words.jsonl ledgers through caption policy.",
    )
    normalize.add_argument("text", nargs="*", help="Optional inline text when --input is not supplied.")
    normalize.add_argument("--input", help="Path to JSON or *.words.jsonl file containing timed words, tokens, or segments.")
    normalize.add_argument("--uppercase", action="store_true", help="Print caption display text in uppercase.")
    normalize.add_argument("--manifest", action="store_true", help="Print a correction manifest instead of text.")
    normalize.set_defaults(func=command_normalize)

    render_ass = subparsers.add_parser(
        "render-ass",
        help="Apply caption policy and build a deterministic active-word or line ASS subtitle document.",
    )
    render_ass.add_argument("text", nargs="*", help="Optional inline text when --input is not supplied.")
    render_ass.add_argument("--input", help="Path to JSON or *.words.jsonl file containing timed words, tokens, or segments.")
    render_ass.add_argument("--output", help="Optional output path for the generated .ass file.")
    render_ass.add_argument("--manifest-output", help="Optional output path for the policy correction manifest JSON.")
    render_ass.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow overwriting existing --output or --manifest-output files.",
    )
    render_ass.add_argument("--mode", choices=("word", "line"), default="word", help="Emit one ASS Dialogue event per word or per line.")
    render_ass.add_argument("--start", type=float, default=0.0, help="Starting timestamp in seconds for untimed text.")
    render_ass.add_argument("--duration", type=float, default=None, help="Total duration in seconds for untimed text.")
    render_ass.add_argument("--width", type=int, default=2160, help="ASS PlayResX canvas width.")
    render_ass.add_argument("--height", type=int, default=3840, help="ASS PlayResY canvas height.")
    render_ass.add_argument("--font", default="Montserrat Black", help="ASS style font family.")
    render_ass.add_argument("--font-size", type=int, default=156, help="ASS style font size.")
    render_ass.add_argument("--uppercase", action="store_true", help="Render caption display text in uppercase.")
    render_ass.set_defaults(func=command_render_ass)

    ffmpeg_filter = subparsers.add_parser(
        "ffmpeg-filter",
        help="Format a cross-platform escaped FFmpeg libavfilter ass=filename=... filtergraph string.",
    )
    ffmpeg_filter.add_argument("--ass", required=True, help="Path to the .ass subtitle file.")
    ffmpeg_filter.add_argument("--json", action="store_true", help="Emit JSON output instead of plain filter string.")
    ffmpeg_filter.set_defaults(func=command_ffmpeg_filter)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (ValueError, OSError, RecursionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
