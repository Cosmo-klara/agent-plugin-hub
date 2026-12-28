"""Cross-platform installer / updater / uninstaller for Antigravity Auto-Resume plugin.

Installs into Antigravity's global plugins directory (`~/.gemini/config/plugins/auto-resume`)
in-place so it works safely even while the Sidecar daemon is running on Windows, macOS, or Linux.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

PLUGIN_DIR_NAME = "auto-resume"
INCLUDE_FILES = ("plugin.json", "hooks.json", "mcp_config.json", "README.md")
INCLUDE_DIRS = ("assets", "core", "rules", "scripts", "server", "sidecars", "skills", "ui")
SKIP_NAMES = {"__pycache__", ".DS_Store", "Thumbs.db", "install.ps1", "install.py"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".log", ".jsonl"}


def default_target_dir() -> Path:
    return Path.home() / ".gemini" / "config" / "plugins" / PLUGIN_DIR_NAME


def default_data_dir() -> Path:
    return Path.home() / ".gemini" / "antigravity" / "plugin_data" / PLUGIN_DIR_NAME


def install(source_dir: Path, target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    for fname in INCLUDE_FILES:
        src = source_dir / fname
        if src.is_file():
            shutil.copy2(src, target_dir / fname)

    for dname in INCLUDE_DIRS:
        src_root = source_dir / dname
        if not src_root.is_dir():
            continue
        dst_root = target_dir / dname
        dst_root.mkdir(parents=True, exist_ok=True)
        for item in src_root.rglob("*"):
            if any(part == "__pycache__" for part in item.parts):
                continue
            if item.name in SKIP_NAMES or item.suffix.lower() in SKIP_SUFFIXES:
                continue
            rel = item.relative_to(src_root)
            dst = dst_root / rel
            if item.is_dir():
                dst.mkdir(parents=True, exist_ok=True)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dst)

    print(f"Installed auto-resume -> {target_dir}")
    print("Next step: open Antigravity Plugins / Customizations and ensure 'auto-resume' is enabled.")


def uninstall(target_dir: Path, *, purge_data: bool = False) -> None:
    if target_dir.exists():
        shutil.rmtree(target_dir)
        print(f"Removed plugin directory: {target_dir}")
    else:
        print(f"Plugin directory not found: {target_dir}")
    if purge_data:
        data_dir = default_data_dir()
        if data_dir.exists():
            shutil.rmtree(data_dir)
            print(f"Purged plugin data directory: {data_dir}")
    else:
        print(f"Preserved local data directory: {default_data_dir()} (pass --purge-data to remove)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Install or uninstall Antigravity Auto-Resume plugin")
    parser.add_argument("--target-dir", type=Path, default=default_target_dir(), help="Target global plugin directory")
    parser.add_argument("--uninstall", action="store_true", help="Remove installed plugin files")
    parser.add_argument("--purge-data", action="store_true", help="Also delete SQLite plugin data when uninstalling")
    args = parser.parse_args()

    source_dir = Path(__file__).resolve().parent.parent
    if args.uninstall:
        uninstall(args.target_dir, purge_data=args.purge_data)
    else:
        install(source_dir, args.target_dir)


if __name__ == "__main__":
    main()
