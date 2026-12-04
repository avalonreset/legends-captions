"""Offline release checks for links, private residue, EDR hygiene, and required artifacts."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SKIP = {
    ".git",
    ".venv",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".integration",
    ".github-audit",
}
SKIP_REL_DIRS = {"release/art"}
REQUIRED = [
    "README.md",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "AGENTS.md",
    "SECURITY.md",
    "SUPPORT.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "CHANGELOG.md",
    "CITATION.cff",
    "MANIFEST.in",
    "routes.json",
    "docs/AGENT-RECIPE.md",
    "skills/cto-legends/SKILL.md",
    ".legends-module",
    ".legends-router-pin",
    "assets/banner.png",
    "assets/banner.webp",
    "assets/preview.png",
    "assets/social-preview.png",
    "assets/manifest.json",
    "assets/cards/r1/slot-1-agent-handoff.svg",
    "assets/cards/r1/slot-2-three-pillars.svg",
    "assets/cards/r1/slot-3-plain-english-chains.svg",
    "assets/cards/r1/slot-4-captions-architecture.svg",
    "assets/cards/r1/slot-5-adhoc-vs-captions.svg",
    "assets/cards/r1/slot-7-message-avalon-reset.svg",
    "assets/cards/r1/slot-collection-star-shrine.svg",
]
TEXT_SUFFIXES = {
    ".md",
    ".py",
    ".json",
    ".jsonl",
    ".toml",
    ".yml",
    ".yaml",
    ".in",
    ".txt",
    ".cfg",
    ".ini",
    ".cff",
    ".svg",
    ".ass",
    ".srt",
    ".vtt",
    ".css",
    ".sh",
}
TEXT_FILENAMES = {
    "LICENSE",
    "NOTICE",
    "CODEOWNERS",
    ".env.example",
    ".gitignore",
    ".gitattributes",
    ".legends-module",
    ".legends-router-pin",
}
FORBIDDEN = [
    r"(?i)[a-z]:\\{1,2}users\\{1,2}(?!\\|public\b|default\b|someone\b|you\b|<)",
    r"(?i)\.tail[a-z0-9]+\.ts\.net",
    r"(?i)nsec1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{30,}",
    r"(?i)sk_live_[a-z0-9]{12,}",
    r"(?i)rk_live_[a-z0-9]{12,}",
    r"gh[pousr]_[A-Za-z0-9]{20,}",
    r"-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----",
    r"CREATE_NO_WINDOW",
    r"0x08000000",
    r"(?i)-WindowStyle\s+Hidden",
    r"(?i)-ExecutionPolicy\s+Bypass",
    r"(?i)EncodedCommand",
    r"ctypes\.windll",
    r"(?i)CryptUnprotectData",
    r"(?i)GetAsyncKeyState",
    r"(?i)IndexedDB",
    r"shell\s*=\s*True",
    r"019ed625-2185-74e3-a5e1-0a92eff0d01c",
]
FORBIDDEN_FILES = {".pem", ".key", ".p12", ".pfx", ".ps1", ".bat", ".cmd", ".vbs", ".ahk"}
PNG_METADATA_CHUNKS = {"tEXt", "iTXt", "zTXt", "eXIf"}
WEBP_METADATA_CHUNKS = {b"EXIF", b"XMP "}
CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd]")
REQUIRED_SKILL_PATTERNS = [
    r"^---\s*\nname:\s*cto-legends\s*\n",
    r"cto-legends handoff <module>",
    r"## Install law: suggest, never seize",
    r"Do not use em dashes",
]


def image_metadata_issues(path: Path) -> list[str]:
    """Flag raster metadata chunks that can carry authoring residue."""
    try:
        raw = path.read_bytes()
    except OSError:
        return [f"Cannot read image: {path}"]
    issues: list[str] = []
    suffix = path.suffix.lower()
    if suffix == ".png":
        if raw[:8] != b"\x89PNG\r\n\x1a\n":
            return [f"Not a PNG file: {path}"]
        offset = 8
        while offset + 8 <= len(raw):
            length = struct.unpack(">I", raw[offset : offset + 4])[0]
            chunk = raw[offset + 4 : offset + 8]
            try:
                name = chunk.decode("latin1")
            except UnicodeError:
                break
            if name in PNG_METADATA_CHUNKS:
                issues.append(f"Image metadata chunk {name} in {path.name}; strip authoring residue.")
            if name == "IEND":
                break
            offset += 12 + length
    elif suffix == ".webp":
        if raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
            return [f"Not a WebP file: {path}"]
        offset = 12
        while offset + 8 <= len(raw):
            tag = raw[offset : offset + 4]
            length = struct.unpack("<I", raw[offset + 4 : offset + 8])[0]
            if tag in WEBP_METADATA_CHUNKS:
                issues.append(f"Image metadata chunk {tag!r} in {path.name}; strip authoring residue.")
                break
            offset += 8 + length + (length % 2)
    return issues


def check(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for name in REQUIRED:
        if not (root / name).is_file():
            errors.append(f"Missing required file: {name}")

    if (root / ".legends-module").is_file():
        mod = (root / ".legends-module").read_text(encoding="utf-8-sig").strip()
        if mod != "legends-captions":
            errors.append(f".legends-module mismatch: {mod!r}")

    if all((root / f).is_file() for f in ("pyproject.toml", "src/legends_captions/__init__.py", "CITATION.cff", "CHANGELOG.md", "routes.json")):
        pyproject = (root / "pyproject.toml").read_text(encoding="utf-8-sig")
        init_py = (root / "src/legends_captions/__init__.py").read_text(encoding="utf-8-sig")
        citation = (root / "CITATION.cff").read_text(encoding="utf-8-sig")
        changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8-sig")
        routes_data = json.loads((root / "routes.json").read_text(encoding="utf-8-sig"))
        m_py = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
        m_init = re.search(r'^__version__\s*=\s*"([^"]+)"', init_py, re.M)
        m_cit = re.search(r'^version:\s*"?([^"\r\n]+)"?', citation, re.M)
        m_chg = re.search(r"^##\s+\[?v?(\d+\.\d+\.\d+)\]?", changelog, re.M)
        versions = {
            "pyproject.toml": m_py.group(1) if m_py else None,
            "__init__.py": m_init.group(1) if m_init else None,
            "CITATION.cff": m_cit.group(1).strip() if m_cit else None,
            "CHANGELOG.md": m_chg.group(1) if m_chg else None,
            "routes.json": routes_data.get("version") if isinstance(routes_data, dict) else None,
        }
        if len(set(versions.values())) != 1 or None in versions.values():
            errors.append(f"Version mismatch across files: {versions}")

    manifest = root / "assets" / "manifest.json"
    if manifest.is_file():
        try:
            entries = json.loads(manifest.read_text(encoding="utf-8-sig"))["files"]
        except (ValueError, KeyError):
            errors.append("assets/manifest.json is not a manifest with files.")
            entries = []
        for entry in entries:
            target = root / "assets" / entry.get("name", "")
            try:
                raw = target.read_bytes()
            except OSError:
                errors.append(f"Manifest asset missing: {entry.get('name')}")
                continue
            if len(raw) != entry.get("bytes"):
                errors.append(f"Manifest byte mismatch: {entry.get('name')}")
            if hashlib.sha256(raw).hexdigest() != entry.get("sha256"):
                errors.append(f"Manifest hash mismatch: {entry.get('name')}")

    skill_files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d
            for d in dirnames
            if d not in SKIP
            and not d.endswith(".egg-info")
            and (Path(dirpath) / d).relative_to(root).as_posix() not in SKIP_REL_DIRS
        ]
        for filename in filenames:
            path = Path(dirpath) / filename
            rel = path.relative_to(root)
            if filename == "SKILL.md":
                skill_files.append(rel.as_posix())
            if path.suffix.lower() in FORBIDDEN_FILES:
                errors.append(f"Forbidden file extension must not ship: {rel}")
                continue
            if path.suffix.lower() in {".png", ".webp"}:
                errors.extend(f"{rel}: {issue}" for issue in image_metadata_issues(path))
                continue
            if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in TEXT_FILENAMES:
                continue
            raw_bytes = path.read_bytes()
            if b"\r" in raw_bytes:
                errors.append(f"CRLF or raw carriage-return byte in text file: {rel}")
            if raw_bytes.startswith(b"\xef\xbb\xbf"):
                errors.append(f"UTF-8 BOM in text file: {rel}")
            try:
                text = raw_bytes.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                errors.append(f"Invalid UTF-8 encoding in text file: {rel} ({exc})")
                continue
            if CONTROL_CHAR_RE.search(text):
                errors.append(f"Control character or replacement diamond in text file: {rel}")
            if path.name != "check_release.py":
                for pattern in FORBIDDEN:
                    if re.search(pattern, text):
                        errors.append(f"Possible private or EDR-sensitive residue ({pattern}): {rel}")
            if path.suffix.lower() != ".md":
                continue
            if "\u2014" in text or "\u2013" in text:
                errors.append(f"Disallowed dash in copy: {rel}")
            for target_link in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
                if target_link.startswith(("https://", "http://", "mailto:", "#")):
                    continue
                cleaned = unquote(target_link.split("#", 1)[0].split("?", 1)[0])
                resolved = (path.parent / cleaned).resolve()
                if not resolved.is_relative_to(root.resolve()) or not resolved.exists():
                    errors.append(f"Broken or external local link: {rel}: {target_link}")

    if skill_files != ["skills/cto-legends/SKILL.md"]:
        errors.append(f"One-Skill Rule violation: found SKILL.md at {skill_files}")
    else:
        skill_text = (root / "skills/cto-legends/SKILL.md").read_text(encoding="utf-8-sig")
        for pat in REQUIRED_SKILL_PATTERNS:
            if not re.search(pat, skill_text, re.M):
                errors.append(f"skills/cto-legends/SKILL.md missing required router content: {pat}")

    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Offline release checks.")
    parser.add_argument("--root", type=Path, default=ROOT)
    options = parser.parse_args()
    failures = check(options.root)
    for failure in failures:
        print(failure)
    print(f"Release checks: {'FAIL' if failures else 'PASS'} ({len(failures)} issues)")
    sys.exit(bool(failures))
