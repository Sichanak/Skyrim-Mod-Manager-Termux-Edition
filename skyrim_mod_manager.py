#!/usr/bin/env python3

import os
import re
import sys
import json
import sqlite3
import hashlib
import shutil
import zipfile
import subprocess
import datetime
import logging
import textwrap
import traceback
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import List, Dict, Optional

# ======================================================================
# PATHS / CONSTANTS
# ======================================================================

APP_DIR = os.path.join(os.path.expanduser("~"), ".skyrim_mod_manager")
DB_PATH = os.path.join(APP_DIR, "mods.db")
LOG_PATH = os.path.join(APP_DIR, "mod_manager.log")
CACHE_DIR = os.path.join(APP_DIR, "extracted_cache")
BACKUP_DIR = os.path.join(APP_DIR, "backups")

ARCHIVE_EXTS = {".zip", ".7z", ".rar"}
LOOSE_FILE_EXTS = {".esp", ".esm", ".esl", ".bsa", ".bsl", ".bs2", ".ini"}
SKIP_LOOSE_EXTS = {
    ".txt", ".pdf", ".doc", ".docx", ".md", ".rtf", ".html", ".htm",
    ".url", ".modgroups", ".bain",
}
SKIP_FOLDER_NAMES = {
    "docs", "documentation", "doc", "readme", "readmes",
    "screenshots", "screenshot", "screens", "fomod",
}
ROOT_WRAPPER_NAMES = {"data"}

VANILLA_HARD_FILES = {
    "skyrim.esm", "update.esm", "update.bsa",
    "skyrim - animations.bsa", "skyrim - interface.bsa",
    "skyrim - meshes.bsa", "skyrim - misc.bsa",
    "skyrim - shaders.bsa", "skyrim - sounds.bsa",
    "skyrim - textures.bsa", "skyrim - voices.bsa",
    "skyrim - voicesextra.bsa",
    "dawnguard.esm", "dawnguard.bsa",
    "hearthfires.esm", "hearthfires.bsa",
    "dragonborn.esm", "dragonborn.bsa",
    "highrestexturepack01.esp", "highrestexturepack01.bsa",
    "highrestexturepack02.esp", "highrestexturepack02.bsa",
    "highrestexturepack03.esp", "highrestexturepack03.bsa",
    "skyrim.bsl", "update.bsl", "dawnguard.bsl",
    "hearthfires.bsl", "dragonborn.bsl",
    "video/bgs_logo.bik",
}

VANILLA_STRING_PREFIXES = (
    "strings/skyrim_", "strings/update_",
    "strings/dawnguard_", "strings/hearthfires_", "strings/dragonborn_",
)

SKSE_ROOT_FILES = {
    "skse_loader.exe",
    "skse_1_9_32.dll",
    "skse_steam_loader.dll",
}
SKSE_DOC_FILES = {
    "skse_readme.txt",
    "skse_whatsnew.txt",
}
OPTIONAL_DIR_TOKENS = ("optional",)


class OperationCancelled(Exception):
    """Raised when the user cancels an operation cleanly (0 / q / Ctrl+D / Ctrl+C)."""


def safe_input(prompt="", allow_cancel=False, cancel_on_zero=False):
    try:
        val = input(prompt)
    except EOFError:
        if allow_cancel:
            raise OperationCancelled()
        return ""
    except KeyboardInterrupt:
        if allow_cancel:
            raise OperationCancelled()
        raise
    stripped = val.strip()
    if allow_cancel and (
        stripped.lower() in ("q", "quit", "cancel")
        or (cancel_on_zero and stripped == "0")
    ):
        raise OperationCancelled()
    return val


# ======================================================================
# COLORS & TERMINAL WRAPPING (no italics - plain bold/underline/color only)
# ======================================================================

class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    UNDERLINE = "\033[4m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"
    BRIGHT_RED = "\033[91m"
    BRIGHT_GREEN = "\033[92m"
    BRIGHT_YELLOW = "\033[93m"
    BRIGHT_BLUE = "\033[94m"
    BRIGHT_MAGENTA = "\033[95m"
    BRIGHT_CYAN = "\033[96m"


def term_width(default=68, min_w=24, max_w=100):
    try:
        cols = shutil.get_terminal_size((default, 24)).columns
        if cols <= 0:
            return default
        return max(min_w, min(max_w, cols - 1))
    except Exception:
        return default


def wrap_lines(text, width=None, subsequent_indent=""):
    if width is None:
        width = term_width()
    width = max(16, width)
    out = []
    for para in (text or "").splitlines():
        clean = " ".join(para.split())
        if not clean:
            if out and out[-1] != "":
                out.append("")
            continue
        out.extend(
            textwrap.wrap(
                clean,
                width=width,
                subsequent_indent=subsequent_indent,
                break_long_words=True,
                break_on_hyphens=True,
            )
        )
    while out and out[-1] == "":
        out.pop()
    return out


def big_header(text, subtitle=None):
    w = term_width()
    inner = max(20, w - 2)
    lines = wrap_lines(text, width=max(12, inner - 2)) or [str(text)[:inner]]
    top = "\u2554" + ("\u2550" * inner) + "\u2557"
    sep = "\u2560" + ("\u2550" * inner) + "\u2563"
    bot = "\u255a" + ("\u2550" * inner) + "\u255d"
    print(f"{C.BRIGHT_CYAN}{C.BOLD}{top}{C.RESET}")
    for line in lines:
        clipped = line[:inner]
        print(f"{C.BRIGHT_CYAN}{C.BOLD}\u2551{clipped.center(inner)}\u2551{C.RESET}")
    if subtitle:
        sub_lines = wrap_lines(subtitle, width=max(12, inner - 2)) or [str(subtitle)[:inner]]
        print(f"{C.BRIGHT_CYAN}{C.BOLD}{sep}{C.RESET}")
        for sl in sub_lines:
            clipped_s = sl[:inner]
            print(
                f"{C.BRIGHT_CYAN}{C.BOLD}\u2551{C.RESET}"
                f"{C.DIM}{clipped_s.center(inner)}{C.RESET}"
                f"{C.BRIGHT_CYAN}{C.BOLD}\u2551{C.RESET}"
            )
    print(f"{C.BRIGHT_CYAN}{C.BOLD}{bot}{C.RESET}")


def boxed_description(text, color=C.BRIGHT_CYAN):
    w = term_width()
    inner = max(16, w - 4)
    lines = wrap_lines(text, width=inner)
    if not lines:
        return
    print(f"\n{color}{C.BOLD}[{C.RESET}")
    for line in lines:
        print(f"{color}  {line[:inner]}{C.RESET}")
    print(f"{color}{C.BOLD}]{C.RESET}")


def section(text, color=C.BRIGHT_YELLOW):
    w = term_width()
    print()
    for line in wrap_lines(text, width=w) or [str(text)[:w]]:
        print(f"{color}{C.BOLD}{C.UNDERLINE}{line[:w]}{C.RESET}")


def sub(text, color=C.CYAN):
    w = term_width()
    for line in wrap_lines(text, width=w) or [str(text)[:w]]:
        print(f"{color}{line}{C.RESET}")


def info(msg):
    w = term_width()
    lines = wrap_lines(msg, width=max(16, w - 4), subsequent_indent="    ")
    print(f"{C.BRIGHT_BLUE}[i]{C.RESET} {lines[0] if lines else msg}")
    for l in lines[1:]:
        print(f"    {l}")


def ok(msg):
    w = term_width()
    lines = wrap_lines(msg, width=max(16, w - 5), subsequent_indent="     ")
    print(f"{C.BRIGHT_GREEN}[OK]{C.RESET} {lines[0] if lines else msg}")
    for l in lines[1:]:
        print(f"     {l}")


def warn(msg):
    w = term_width()
    lines = wrap_lines(msg, width=max(16, w - 4), subsequent_indent="    ")
    print(f"{C.BRIGHT_YELLOW}[!]{C.RESET} {lines[0] if lines else msg}")
    for l in lines[1:]:
        print(f"    {l}")


def err(msg):
    w = term_width()
    lines = wrap_lines(msg, width=max(16, w - 8), subsequent_indent="        ")
    print(f"{C.BRIGHT_RED}[ERROR]{C.RESET} {lines[0] if lines else msg}")
    for l in lines[1:]:
        print(f"        {l}")


def pause():
    safe_input(f"\n{C.DIM}Press Enter to continue...{C.RESET}")


def clear_screen():
    os.system("clear")


# ======================================================================
# LOGGING
# ======================================================================

os.makedirs(APP_DIR, exist_ok=True)
logging.basicConfig(
    filename=LOG_PATH,
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("modmgr")


# ======================================================================
# ARCHIVE / PATH SANITIZATION HELPERS
# ======================================================================

def _is_zero_byte_non_mod_artifact(path):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) != 0:
            return False
    except Exception:
        return False
    ext = os.path.splitext(path)[1].lower()
    return ext == "" or ext in ARCHIVE_EXTS


def _strip_embedded_storage_prefix(rel_path, markers):
    norm = (rel_path or "").replace("\\", "/").lstrip("/")
    parts = [p for p in norm.split("/") if p and p != "."]
    low_parts = [p.lower() for p in parts]
    if len(low_parts) >= 2 and low_parts[0] == "storage":
        for idx, lp in enumerate(low_parts):
            if lp in markers or lp == "data" or os.path.splitext(lp)[1] in LOOSE_FILE_EXTS:
                if lp == "data" and idx + 1 < len(parts):
                    return "/".join(parts[idx + 1:])
                return "/".join(parts[idx:])
        return parts[-1] if parts else norm
    return "/".join(parts)


# ======================================================================
# DATABASE
# ======================================================================

def db_connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def db_init():
    os.makedirs(APP_DIR, exist_ok=True)
    os.makedirs(CACHE_DIR, exist_ok=True)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    conn = db_connect()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS mods (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            version TEXT,
            author TEXT,
            website TEXT,
            source_path TEXT,
            is_fomod INTEGER DEFAULT 0,
            install_date TEXT
        );
        CREATE TABLE IF NOT EXISTS installed_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mod_id INTEGER NOT NULL,
            dest_path TEXT NOT NULL UNIQUE,
            sha256 TEXT,
            size INTEGER,
            FOREIGN KEY(mod_id) REFERENCES mods(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS category_map (
            folder_name TEXT PRIMARY KEY,
            dest_subpath TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS archive_peek_cache (
            path TEXT PRIMARY KEY,
            mtime REAL,
            size INTEGER,
            is_fomod INTEGER
        );
        CREATE TABLE IF NOT EXISTS archive_metadata_cache (
            archive_sha256 TEXT PRIMARY KEY,
            last_path TEXT,
            archive_name TEXT,
            mtime REAL,
            size INTEGER,
            file_count INTEGER DEFAULT 0,
            folder_count INTEGER DEFAULT 0,
            mod_file_count INTEGER DEFAULT 0,
            is_fomod INTEGER DEFAULT 0,
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS archive_path_index (
            path TEXT PRIMARY KEY,
            mtime REAL,
            size INTEGER,
            archive_sha256 TEXT NOT NULL,
            FOREIGN KEY(archive_sha256) REFERENCES archive_metadata_cache(archive_sha256) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS archive_entry_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            archive_sha256 TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            data_tail TEXT NOT NULL,
            file_name TEXT NOT NULL,
            size INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            is_mod_file INTEGER DEFAULT 1,
            FOREIGN KEY(archive_sha256) REFERENCES archive_metadata_cache(archive_sha256) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_arc_entries_hash ON archive_entry_cache(archive_sha256);
        CREATE INDEX IF NOT EXISTS idx_arc_entries_size ON archive_entry_cache(size);
        CREATE INDEX IF NOT EXISTS idx_arc_entries_name ON archive_entry_cache(file_name);
        CREATE TABLE IF NOT EXISTS ignored_files (
            path TEXT PRIMARY KEY
        );
        """
    )
    conn.commit()
    cur = conn.execute("SELECT COUNT(*) c FROM category_map")
    if cur.fetchone()["c"] == 0:
        defaults = {
            "meshes": "meshes", "textures": "textures", "interface": "interface",
            "sound": "sound", "music": "music", "scripts": "scripts",
            "strings": "strings", "video": "video", "seq": "seq",
            "shadersfx": "shadersfx", "skse": "SKSE", "calientetools": "CalienteTools",
            "grass": "grass", "trees": "trees", "facegendata": "facegendata",
            "fonts": "fonts", "lodsettings": "lodsettings", "meta": "meta",
            "distantlod": "distantlod", "bashtags": "BashTags",
        }
        conn.executemany(
            "INSERT INTO category_map(folder_name, dest_subpath) VALUES (?,?)",
            list(defaults.items()),
        )
        conn.commit()
    conn.close()


def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn, key, value):
    conn.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    conn.commit()


def get_data_path(conn):
    return get_setting(conn, "data_path")


def get_category_keys(conn):
    return {r["folder_name"] for r in conn.execute("SELECT folder_name FROM category_map")}


def get_mods_sources(conn):
    raw = get_setting(conn, "mods_source_paths", "[]")
    try:
        return json.loads(raw)
    except Exception:
        return []


def add_mods_source(conn, path):
    sources = get_mods_sources(conn)
    if path not in sources:
        sources.append(path)
        set_setting(conn, "mods_source_paths", json.dumps(sources))


def remove_mods_source(conn, path):
    sources = get_mods_sources(conn)
    if path in sources:
        sources.remove(path)
        set_setting(conn, "mods_source_paths", json.dumps(sources))


def upsert_mod(conn, name, version, author, website, source_path, is_fomod):
    row = conn.execute("SELECT id FROM mods WHERE name=?", (name,)).fetchone()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    if row:
        conn.execute(
            "UPDATE mods SET version=?, author=?, website=?, source_path=?, "
            "is_fomod=?, install_date=? WHERE id=?",
            (version, author, website, source_path, is_fomod, now, row["id"]),
        )
        conn.commit()
        return row["id"]
    cur = conn.execute(
        "INSERT INTO mods(name,version,author,website,source_path,is_fomod,install_date) "
        "VALUES (?,?,?,?,?,?,?)",
        (name, version, author, website, source_path, is_fomod, now),
    )
    conn.commit()
    return cur.lastrowid


def record_installed_file(conn, mod_id, dst_file, sha256_hex, size):
    conn.execute(
        "INSERT INTO installed_files(mod_id, dest_path, sha256, size) VALUES (?,?,?,?) "
        "ON CONFLICT(dest_path) DO UPDATE SET mod_id=excluded.mod_id, "
        "sha256=excluded.sha256, size=excluded.size",
        (mod_id, dst_file, sha256_hex, size),
    )


# ======================================================================
# TRANSACTIONAL ROLLBACK GUARD FOR INSTALLS
# ======================================================================

class InstallRollbackGuard:
    """Tracks newly created files and overwritten file backups during a single
    mod installation so cancellation or failure can undo half-finished work."""

    def __init__(self, conn, mod_id, data_path, existed_before):
        self.conn = conn
        self.mod_id = mod_id
        self.data_path = data_path
        self.existed_before = existed_before
        self.created_files = []
        self.stash_dir = os.path.join(BACKUP_DIR, f"_tx_{mod_id}_{os.getpid()}")
        self.stashed = []
        self.recorded_paths = []
        self.committed = False

    def before_write(self, dst_file):
        if self.committed:
            return
        if os.path.exists(dst_file):
            if not any(d == dst_file for d, _ in self.stashed):
                rel = os.path.relpath(dst_file, self.data_path)
                spath = os.path.join(self.stash_dir, rel)
                os.makedirs(os.path.dirname(spath), exist_ok=True)
                shutil.copy2(dst_file, spath)
                self.stashed.append((dst_file, spath))
        else:
            if dst_file not in self.created_files:
                self.created_files.append(dst_file)

    def after_record(self, dst_file):
        if dst_file not in self.recorded_paths:
            self.recorded_paths.append(dst_file)

    def commit(self):
        self.committed = True
        if os.path.isdir(self.stash_dir):
            shutil.rmtree(self.stash_dir, ignore_errors=True)

    def rollback(self, reason="cancelled"):
        if self.committed:
            return
        log.warning("Rolling back partial install for mod_id=%s (%s): created=%d stashed=%d",
                    self.mod_id, reason, len(self.created_files), len(self.stashed))
        for p in reversed(self.created_files):
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except Exception as e:
                log.error("Rollback failed removing created file %s: %s", p, e)

        for dst_file, spath in reversed(self.stashed):
            try:
                if os.path.isfile(spath):
                    os.makedirs(os.path.dirname(dst_file), exist_ok=True)
                    shutil.move(spath, dst_file)
            except Exception as e:
                log.error("Rollback failed restoring %s from %s: %s", dst_file, spath, e)

        for p in self.recorded_paths:
            try:
                self.conn.execute(
                    "DELETE FROM installed_files WHERE mod_id=? AND dest_path=?",
                    (self.mod_id, p),
                )
            except Exception:
                pass

        if not self.existed_before:
            try:
                self.conn.execute("DELETE FROM mods WHERE id=?", (self.mod_id,))
            except Exception:
                pass

        try:
            self.conn.commit()
        except Exception:
            pass

        if os.path.isdir(self.stash_dir):
            shutil.rmtree(self.stash_dir, ignore_errors=True)
        if self.data_path:
            cleanup_empty_dirs(self.data_path)


# ======================================================================
# FIRST-TIME SETUP
# ======================================================================

def ensure_setup(conn):
    data_path = get_setting(conn, "data_path")
    if not data_path or not os.path.isdir(data_path):
        big_header("FIRST TIME SETUP")
        info("I need the full path to your Skyrim 'Data' folder.")
        info("Example:")
        sub("  /storage/Games/The Elder Scrolls V - "
            "Skyrim - Legendary Edition/Data", C.DIM)
        while True:
            p = safe_input(f"{C.BOLD}Data folder path: {C.RESET}").strip().strip('"')
            if os.path.isdir(p):
                set_setting(conn, "data_path", p)
                data_path = p
                ok(f"Data folder set to: {p}")
                break
            err("That folder does not exist. Check the path and try again.")
    sources = get_mods_sources(conn)
    if not sources:
        print()
        info("No mods folder is set yet (where your downloaded mods live).")
        info("You can add one now, or skip and add it later in Settings.")
        p = safe_input(f"{C.BOLD}Mods folder path (Enter to skip): {C.RESET}").strip().strip('"')
        if p:
            if os.path.isdir(p):
                add_mods_source(conn, p)
                ok(f"Added mods folder: {p}")
            else:
                warn("That folder does not exist. Skipped. Add it later in Settings.")
    return data_path


# ======================================================================
# SELECTION PARSING ("1,3,5" / "1-4" / "all" / "none")
# ======================================================================

def parse_selection(raw, n):
    raw = raw.strip().lower()
    if raw in ("none", "skip", "-", ""):
        return []
    if raw == "all":
        return list(range(1, n + 1))
    result = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            bits = part.split("-")
            if len(bits) == 2 and bits[0].strip().isdigit() and bits[1].strip().isdigit():
                a, b = int(bits[0]), int(bits[1])
                if a > b:
                    a, b = b, a
                for v in range(a, b + 1):
                    if 1 <= v <= n:
                        result.add(v)
            else:
                return None
        elif part.isdigit():
            v = int(part)
            if 1 <= v <= n:
                result.add(v)
        else:
            return None
    return sorted(result)


# ======================================================================
# HASHING / PATH HELPERS
# ======================================================================

def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def resolve_ci(base_dir, rel_path):
    if not rel_path:
        return base_dir
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p not in ("", ".")]
    current = base_dir
    for part in parts:
        direct = os.path.join(current, part)
        if os.path.exists(direct):
            current = direct
            continue
        try:
            entries = os.listdir(current)
        except Exception:
            return None
        match = next((e for e in entries if e.lower() == part.lower()), None)
        if match is None:
            return None
        current = os.path.join(current, match)
    return current


def cleanup_empty_dirs(data_path):
    for root, dirs, files in os.walk(data_path, topdown=False):
        if root == data_path:
            continue
        try:
            if not os.listdir(root):
                os.rmdir(root)
        except Exception:
            pass


# ======================================================================
# ARCHIVE EXTRACTION & CACHE CLEANUP
# ======================================================================

def _cache_dir_for_candidate(candidate):
    if not candidate or not candidate.is_archive:
        return None
    path_hash = hashlib.md5(os.path.abspath(candidate.path).encode("utf-8")).hexdigest()[:8]
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", candidate.display_name)[:48]
    return os.path.join(CACHE_DIR, f"{safe_name}_{path_hash}")


def cleanup_candidate_cache(candidate, reason="done"):
    dest = _cache_dir_for_candidate(candidate)
    if dest and os.path.exists(dest):
        try:
            shutil.rmtree(dest, ignore_errors=True)
            log.info("Cache cleaned (%s): %s -> %s", reason, candidate.display_name, dest)
        except Exception as e:
            log.warning("Failed to clean cache %s (%s): %s", dest, reason, e)


def extract_archive(archive_path, dest_dir):
    ext = os.path.splitext(archive_path)[1].lower()
    os.makedirs(dest_dir, exist_ok=True)
    try:
        if ext == ".zip":
            if shutil.which("unzip"):
                r = subprocess.run(
                    ["unzip", "-o", "-q", archive_path, "-d", dest_dir],
                    capture_output=True, text=True,
                )
                log.debug("Extractor unzip rc=%s path=%s stderr=%s",
                          r.returncode, archive_path, (r.stderr or "").strip())
                return r.returncode == 0, r.stderr
            with zipfile.ZipFile(archive_path) as z:
                z.extractall(dest_dir)
            log.debug("Extractor zipfile ok path=%s", archive_path)
            return True, ""
        elif ext == ".7z":
            exe = "7z" if shutil.which("7z") else ("7za" if shutil.which("7za") else None)
            if not exe:
                msg = "p7zip is not installed. Run: pkg install p7zip"
                log.warning("Extractor missing for %s: %s", archive_path, msg)
                return False, msg
            r = subprocess.run(
                [exe, "x", f"-o{dest_dir}", "-y", archive_path],
                capture_output=True, text=True,
            )
            log.debug("Extractor %s rc=%s path=%s stderr=%s",
                      exe, r.returncode, archive_path, (r.stderr or "").strip())
            return r.returncode == 0, r.stderr
        elif ext == ".rar":
            if not shutil.which("unrar"):
                msg = "unrar is not installed. Run: pkg install unrar"
                log.warning("Extractor missing for %s: %s", archive_path, msg)
                return False, msg
            r = subprocess.run(
                ["unrar", "x", "-y", archive_path, dest_dir + os.sep],
                capture_output=True, text=True,
            )
            log.debug("Extractor unrar rc=%s path=%s stderr=%s",
                      r.returncode, archive_path, (r.stderr or "").strip())
            return r.returncode == 0, r.stderr
        else:
            return False, f"Unknown archive type: {ext}"
    except Exception as e:
        log.error("Extractor exception for %s: %s", archive_path, traceback.format_exc())
        return False, str(e)


@dataclass
class ModCandidate:
    display_name: str
    path: str
    is_archive: bool
    group: Optional[str] = None


def looks_like_single_mod(folder, markers, log_reason=False):
    try:
        entries = os.listdir(folder)
    except Exception as e:
        if log_reason:
            log.debug("looks_like_single_mod(%s) -> True (listdir failed: %s)", folder, e)
        return True

    has_archives = any(
        os.path.isfile(os.path.join(folder, e))
        and os.path.splitext(e)[1].lower() in ARCHIVE_EXTS
        and os.path.getsize(os.path.join(folder, e)) > 0
        for e in entries
    )
    if has_archives:
        if log_reason:
            log.debug("looks_like_single_mod(%s) -> False (contains archive files)", folder)
        return False

    lowers = {e.lower() for e in entries}
    matched_markers = sorted(lowers & markers)
    if matched_markers:
        if log_reason:
            log.debug("looks_like_single_mod(%s) -> True (markers: %s)", folder, matched_markers)
        return True
    if "fomod" in lowers:
        if log_reason:
            log.debug("looks_like_single_mod(%s) -> True (fomod folder)", folder)
        return True
    if "data" in lowers:
        if log_reason:
            log.debug("looks_like_single_mod(%s) -> True (data folder)", folder)
        return True
    for e in entries:
        full = os.path.join(folder, e)
        if os.path.isfile(full) and os.path.splitext(e)[1].lower() in LOOSE_FILE_EXTS:
            if log_reason:
                log.debug("looks_like_single_mod(%s) -> True (loose file: %s)", folder, e)
            return True
    if log_reason:
        log.debug("looks_like_single_mod(%s) -> False (no single-mod markers)", folder)
    return False


def expand_mod_candidates(folder_path, entry_name, markers, depth=0, group_prefix=None):
    if looks_like_single_mod(folder_path, markers, log_reason=True) or depth >= 4:
        log.debug("Candidate single-folder: name=%s path=%s group=%s depth=%s",
                  entry_name, folder_path, group_prefix, depth)
        return [ModCandidate(entry_name, folder_path, False, group=group_prefix)]
    try:
        children = os.listdir(folder_path)
    except Exception as e:
        log.warning("Expand failed listdir(%s): %s", folder_path, e)
        return [ModCandidate(entry_name, folder_path, False, group=group_prefix)]

    subdirs = sorted(
        (c for c in children if os.path.isdir(os.path.join(folder_path, c))),
        key=str.lower,
    )
    archives = sorted(
        (c for c in children
         if os.path.isfile(os.path.join(folder_path, c))
         and os.path.splitext(c)[1].lower() in ARCHIVE_EXTS),
        key=str.lower,
    )

    if not subdirs and not archives:
        log.debug("Candidate leaf-folder: name=%s path=%s group=%s",
                  entry_name, folder_path, group_prefix)
        return [ModCandidate(entry_name, folder_path, False, group=group_prefix)]

    current_group = f"{group_prefix}/{entry_name}" if group_prefix else entry_name
    if len(subdirs) == 1 and not archives and depth == 0:
        only_dir = os.path.join(folder_path, subdirs[0])
        if looks_like_single_mod(only_dir, markers, log_reason=True):
            log.debug("Candidate wrapper-folder: name=%s path=%s group=%s",
                      entry_name, only_dir, group_prefix)
            return [ModCandidate(entry_name, only_dir, False, group=group_prefix)]

    result = []
    for d in subdirs:
        if d.lower() == "src" and os.path.isdir(os.path.join(folder_path, d, "skse")):
            log.info("Skipping SKSE C++ source folder during mod scan: %s", os.path.join(folder_path, d))
            continue
        result.extend(
            expand_mod_candidates(
                os.path.join(folder_path, d), d, markers, depth + 1, group_prefix=current_group
            )
        )
    for a in archives:
        apath = os.path.join(folder_path, a)
        aname = os.path.splitext(a)[0]
        log.debug("Candidate archive: name=%s path=%s group=%s", aname, apath, current_group)
        result.append(ModCandidate(aname, apath, True, group=current_group))
    return result


def _scan_candidates_from_paths(conn, paths, log_label="scan"):
    markers = get_category_keys(conn)
    candidates = []
    log.info("Scanning mod sources (%s): %s (markers=%d)", log_label, paths, len(markers))
    for base in paths:
        if not os.path.isdir(base):
            log.warning("Mod source path does not exist or is not a dir: %s", base)
            continue
        for entry in sorted(os.listdir(base), key=str.lower):
            full = os.path.join(base, entry)
            if os.path.isdir(full):
                candidates.extend(expand_mod_candidates(full, entry, markers))
            elif os.path.isfile(full):
                ext = os.path.splitext(entry)[1].lower()
                if ext in ARCHIVE_EXTS:
                    aname = os.path.splitext(entry)[0]
                    log.debug("Candidate root-archive: name=%s path=%s", aname, full)
                    candidates.append(ModCandidate(aname, full, True))

    candidates.sort(
        key=lambda c: (
            0 if c.group else 1,
            (c.group or "").lower(),
            1 if c.is_archive else 0,
            c.display_name.lower(),
        )
    )
    log.info("Candidate discovery (%s) complete: %d candidate(s) found.", log_label, len(candidates))
    return candidates


def scan_mods_sources(conn):
    return _scan_candidates_from_paths(conn, get_mods_sources(conn), log_label="mods_sources")


def find_true_root(path, markers, max_depth=4):
    queue = [(path, 0)]
    while queue:
        current, depth = queue.pop(0)
        try:
            entries = os.listdir(current)
        except Exception:
            continue
        lower_map = {}
        for e in entries:
            lower_map.setdefault(e.lower(), e)
        if "fomod" in lower_map:
            return current
        if set(lower_map) & markers:
            return current
        if any(os.path.splitext(e)[1].lower() in LOOSE_FILE_EXTS for e in entries):
            return current
        if "data" in lower_map:
            return os.path.join(current, lower_map["data"])
        if depth >= max_depth:
            continue
        for e in entries:
            full = os.path.join(current, e)
            if os.path.isdir(full):
                queue.append((full, depth + 1))
    return path


def get_or_extract(candidate, conn, quiet=False):
    markers = get_category_keys(conn)
    if not candidate.is_archive:
        root = find_true_root(candidate.path, markers)
        log.debug("Folder candidate root: name=%s path=%s -> root=%s",
                  candidate.display_name, candidate.path, root)
        return root
    dest = _cache_dir_for_candidate(candidate)
    done_marker = os.path.join(dest, ".extracted_ok")
    if os.path.isdir(dest) and os.path.isfile(done_marker) and os.listdir(dest):
        log.info("Extracted-folder cache hit for archive: %s -> %s", candidate.path, dest)
        return find_true_root(dest, markers)
    if os.path.exists(dest):
        shutil.rmtree(dest, ignore_errors=True)
    if not quiet:
        info(f"Extracting: {candidate.display_name} ...")
    log.info("Extracting archive: %s -> %s", candidate.path, dest)
    success, errmsg = extract_archive(candidate.path, dest)
    if not success:
        log.error("Extract failed for %s: %s", candidate.path, errmsg)
        if not quiet:
            err(f"Could not extract {candidate.display_name}: {errmsg}")
        shutil.rmtree(dest, ignore_errors=True)
        return None
    with open(done_marker, "w", encoding="utf-8") as f:
        f.write("ok\n")
    if not quiet:
        ok("Extracted.")
    log.info("Extracted ok: %s -> %s", candidate.display_name, dest)
    return find_true_root(dest, markers)


# ======================================================================
# FOMOD DATA MODEL
# ======================================================================

@dataclass
class FileEntry:
    source: str
    destination: str
    is_folder: bool
    priority: int = 0
    always_install: bool = False
    install_if_usable: bool = False


@dataclass
class Plugin:
    name: str
    description: str
    image: str
    files: List[FileEntry]
    type_name: str
    flags: Dict[str, str]
    visible_deps: Optional[dict] = None
    dep_type_patterns: List[tuple] = field(default_factory=list)
    default_type: str = "Optional"


@dataclass
class Group:
    name: str
    type: str
    plugins: List[Plugin]


@dataclass
class InstallStep:
    name: str
    groups: List[Group]
    visible_deps: Optional[dict] = None


@dataclass
class CondPattern:
    dependencies: dict
    files: List[FileEntry]


@dataclass
class FomodConfig:
    module_name: str
    module_image: str
    required_files: List[FileEntry]
    steps: List[InstallStep]
    cond_installs: List[CondPattern]


GROUP_HINT = {
    "SelectExactlyOne": "choose exactly ONE",
    "SelectAtMostOne": "choose ZERO or ONE",
    "SelectAtLeastOne": "choose ONE or MORE",
    "SelectAny": "choose ANY (zero or more)",
    "SelectAll": "all of these install automatically",
}


def _norm_rel(p):
    return (p or "").replace("\\", "/").strip()


def find_fomod(mod_root):
    try:
        entries = os.listdir(mod_root)
    except Exception:
        return None, None
    for entry in entries:
        if entry.lower() == "fomod" and os.path.isdir(os.path.join(mod_root, entry)):
            fdir = os.path.join(mod_root, entry)
            mc, info_xml = None, None
            for f in os.listdir(fdir):
                if f.lower() == "moduleconfig.xml":
                    mc = os.path.join(fdir, f)
                if f.lower() == "info.xml":
                    info_xml = os.path.join(fdir, f)
            if mc:
                return mc, info_xml
    return None, None


def find_fomod_script(mod_root):
    try:
        entries = os.listdir(mod_root)
    except Exception:
        return False
    for entry in entries:
        if entry.lower() == "fomod" and os.path.isdir(os.path.join(mod_root, entry)):
            fdir = os.path.join(mod_root, entry)
            try:
                return any(f.lower() == "script.cs" for f in os.listdir(fdir))
            except Exception:
                return False
    return False


def find_fomod_shallow(path, max_depth=3):
    queue = [(path, 0)]
    while queue:
        current, depth = queue.pop(0)
        mc, iv = find_fomod(current)
        if mc:
            return mc, iv
        if depth >= max_depth:
            continue
        try:
            entries = os.listdir(current)
        except Exception:
            continue
        for e in entries:
            full = os.path.join(current, e)
            if os.path.isdir(full):
                queue.append((full, depth + 1))
    return None, None


def is_fomod_folder_peek(path):
    mc, _ = find_fomod_shallow(path)
    return mc is not None


def is_fomod_archive_peek(path):
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".zip":
            with zipfile.ZipFile(path) as z:
                names = [n.lower() for n in z.namelist()]
            return any(n.rstrip("/").endswith("fomod/moduleconfig.xml") for n in names)
        elif ext == ".7z":
            exe = "7z" if shutil.which("7z") else ("7za" if shutil.which("7za") else None)
            if not exe:
                return None
            r = subprocess.run([exe, "l", "-ba", path], capture_output=True, text=True, timeout=25)
            return "moduleconfig.xml" in r.stdout.lower()
        elif ext == ".rar":
            if not shutil.which("unrar"):
                return None
            r = subprocess.run(["unrar", "lb", path], capture_output=True, text=True, timeout=25)
            return "moduleconfig.xml" in r.stdout.lower()
    except Exception:
        return None
    return None


def get_archive_fomod_cache(conn, path):
    try:
        st = os.stat(path)
    except Exception:
        return None
    row = conn.execute(
        "SELECT mtime, size, is_fomod FROM archive_peek_cache WHERE path=?",
        (path,),
    ).fetchone()
    if row and abs(row["mtime"] - st.st_mtime) < 1 and row["size"] == st.st_size:
        return bool(row["is_fomod"])
    return None


def set_archive_fomod_cache(conn, path, is_fomod):
    try:
        st = os.stat(path)
    except Exception:
        return
    conn.execute(
        "INSERT INTO archive_peek_cache(path, mtime, size, is_fomod) VALUES (?,?,?,?) "
        "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, "
        "is_fomod=excluded.is_fomod",
        (path, st.st_mtime, st.st_size, 1 if is_fomod else 0),
    )
    conn.commit()


def candidate_is_fomod(conn, cand):
    if not cand.is_archive:
        return is_fomod_folder_peek(cand.path)
    cached = get_archive_fomod_cache(conn, cand.path)
    if cached is not None:
        return cached
    result = is_fomod_archive_peek(cand.path)
    if result is None:
        return False
    set_archive_fomod_cache(conn, cand.path, result)
    return result


def parse_info_xml(path):
    data = {"name": "", "author": "", "version": "", "website": "", "description": ""}
    if not path or not os.path.isfile(path):
        return data
    try:
        tree = ET.parse(path)
        root = tree.getroot()
        key_map = {
            "name": "name",
            "author": "author",
            "version": "version",
            "website": "website",
            "description": "description",
        }
        for el in root:
            k = key_map.get(el.tag.lower())
            if k and el.text:
                data[k] = el.text.strip()
    except Exception as e:
        log.warning("Could not parse info.xml %s: %s", path, e)
    return data


def parse_files_node(node):
    entries = []
    if node is None:
        return entries
    for child in node:
        if child.tag in ("file", "folder"):
            src = _norm_rel(child.get("source", ""))
            dst = _norm_rel(child.get("destination", src if child.tag == "file" else ""))
            try:
                prio = int(child.get("priority", "0"))
            except ValueError:
                prio = 0
            entries.append(
                FileEntry(
                    source=src,
                    destination=dst,
                    is_folder=(child.tag == "folder"),
                    priority=prio,
                    always_install=child.get("alwaysInstall", "false").lower() == "true",
                    install_if_usable=child.get("installIfUsable", "false").lower() == "true",
                )
            )
    return entries


def parse_dependencies(node):
    operator = node.get("operator", "And")
    conditions = []
    for child in node:
        if child.tag == "flagDependency":
            conditions.append(("flag", child.get("flag"), child.get("value")))
        elif child.tag == "fileDependency":
            conditions.append(("file", child.get("file"), child.get("state")))
        elif child.tag == "gameDependency":
            conditions.append(("game", None, None))
        elif child.tag == "dependencies":
            conditions.append(("group", parse_dependencies(child)))
    return {"operator": operator, "conditions": conditions}


def eval_dependencies(tree, flags, data_path=None):
    if not tree or not tree.get("conditions"):
        return True
    results = []
    for cond in tree["conditions"]:
        kind = cond[0]
        if kind == "flag":
            _, fname, fval = cond
            results.append(flags.get(fname) == fval)
        elif kind == "file":
            _, frel, fstate = cond
            if data_path and frel:
                exists = resolve_ci(data_path, frel) is not None
                st = (fstate or "Active").lower()
                results.append((not exists) if st == "missing" else exists)
            else:
                results.append(True)
        elif kind == "group":
            results.append(eval_dependencies(cond[1], flags, data_path))
        else:
            results.append(True)
    if tree["operator"].lower() == "or":
        return any(results)
    return all(results)


def _apply_fomod_order(items, order_attr, name_fn):
    order = (order_attr or "Explicit").lower()
    if order == "ascending":
        return sorted(items, key=lambda x: name_fn(x).lower())
    if order == "descending":
        return sorted(items, key=lambda x: name_fn(x).lower(), reverse=True)
    return items


def parse_moduleconfig(path):
    tree = ET.parse(path)
    root = tree.getroot()
    module_name_el = root.find("moduleName")
    module_name = (
        module_name_el.text.strip()
        if module_name_el is not None and module_name_el.text
        else os.path.basename(os.path.dirname(os.path.dirname(path)))
    )
    mimg_el = root.find("moduleImage")
    module_image = _norm_rel(mimg_el.get("path", "")) if mimg_el is not None else ""
    required_files = parse_files_node(root.find("requiredInstallFiles"))

    steps = []
    steps_node = root.find("installSteps")
    if steps_node is not None:
        raw_steps = []
        for step_el in steps_node.findall("installStep"):
            visible_el = step_el.find("visible")
            step_visible = parse_dependencies(visible_el) if visible_el is not None else None
            groups = []
            groups_node = step_el.find("optionalFileGroups")
            if groups_node is not None:
                raw_groups = []
                for group_el in groups_node.findall("group"):
                    plugins = []
                    plugins_node = group_el.find("plugins")
                    if plugins_node is not None:
                        raw_plugins = []
                        for plugin_el in plugins_node.findall("plugin"):
                            desc_el = plugin_el.find("description")
                            description = (
                                desc_el.text.strip()
                                if desc_el is not None and desc_el.text else ""
                            )
                            image_el = plugin_el.find("image")
                            image = _norm_rel(image_el.get("path", "")) if image_el is not None else ""
                            files = parse_files_node(plugin_el.find("files"))

                            type_name = "Optional"
                            default_type = "Optional"
                            dep_patterns = []
                            td_el = plugin_el.find("typeDescriptor")
                            if td_el is not None:
                                direct_t = td_el.find("type")
                                dep_t = td_el.find("dependencyType")
                                if direct_t is not None:
                                    type_name = direct_t.get("name", "Optional")
                                    default_type = type_name
                                elif dep_t is not None:
                                    dt_el = dep_t.find("defaultType")
                                    default_type = dt_el.get("name", "Optional") if dt_el is not None else "Optional"
                                    type_name = default_type
                                    pats_el = dep_t.find("patterns")
                                    if pats_el is not None:
                                        for pat_el in pats_el.findall("pattern"):
                                            d_el = pat_el.find("dependencies")
                                            t_el = pat_el.find("type")
                                            if d_el is not None and t_el is not None:
                                                dep_patterns.append(
                                                    (parse_dependencies(d_el), t_el.get("name", "Optional"))
                                                )

                            flags = {}
                            flags_node = plugin_el.find("conditionFlags")
                            if flags_node is not None:
                                for flag_el in flags_node.findall("flag"):
                                    flags[flag_el.get("name")] = (flag_el.text or "").strip()
                            visible_pel = plugin_el.find("visible")
                            pvis = parse_dependencies(visible_pel) if visible_pel is not None else None
                            raw_plugins.append(
                                Plugin(
                                    name=plugin_el.get("name", "Unnamed"),
                                    description=description,
                                    image=image,
                                    files=files,
                                    type_name=type_name,
                                    flags=flags,
                                    visible_deps=pvis,
                                    dep_type_patterns=dep_patterns,
                                    default_type=default_type,
                                )
                            )
                        plugins = _apply_fomod_order(raw_plugins, plugins_node.get("order"), lambda p: p.name)
                    raw_groups.append(
                        Group(
                            name=group_el.get("name", ""),
                            type=group_el.get("type", "SelectAny"),
                            plugins=plugins,
                        )
                    )
                groups = _apply_fomod_order(raw_groups, groups_node.get("order"), lambda g: g.name)
            raw_steps.append(
                InstallStep(name=step_el.get("name", ""), groups=groups, visible_deps=step_visible)
            )
        steps = _apply_fomod_order(raw_steps, steps_node.get("order"), lambda s: s.name)

    cond_installs = []
    cond_node = root.find("conditionalFileInstalls/patterns")
    if cond_node is not None:
        for pattern_el in cond_node.findall("pattern"):
            dep_el = pattern_el.find("dependencies")
            deps = parse_dependencies(dep_el) if dep_el is not None else {"operator": "And", "conditions": []}
            files = parse_files_node(pattern_el.find("files"))
            cond_installs.append(CondPattern(dependencies=deps, files=files))

    return FomodConfig(
        module_name=module_name,
        module_image=module_image,
        required_files=required_files,
        steps=steps,
        cond_installs=cond_installs,
    )


# ======================================================================
# CONFLICT HANDLING + FILE COPY ENGINE
# ======================================================================

@dataclass
class ConflictPolicy:
    mode: Optional[str] = None
    apply_all: bool = False


def ask_conflict(dst_file):
    print(f"\n{C.BRIGHT_YELLOW}[CONFLICT]{C.RESET} File already exists with different content:")
    sub(f"  {dst_file}")
    print("  [r]eplace   [b]ackup old, then install   [s]kip   [q] cancel & rollback")
    print("  [R]eplace ALL remaining   [B]ackup ALL remaining   [S]kip ALL remaining")
    mapping = {
        "r": "replace", "b": "backup", "s": "skip",
        "R": "replace_all", "B": "backup_all", "S": "skip_all",
    }
    while True:
        a = safe_input("  Choice: ", allow_cancel=True).strip()
        if a in mapping:
            return mapping[a]
        err("Please type one of: r, b, s, R, B, S (or q to cancel)")


def _record_skipped_file(stats, path, reason):
    stats["skipped"] += 1
    stats["skipped_files"].append((path, reason))


def install_file(conn, mod_id, src_file, dst_file, policy, stats, guard=None):
    try:
        if os.path.exists(dst_file):
            old_hash = sha256_file(dst_file)
            new_hash = sha256_file(src_file)
            if old_hash == new_hash:
                record_installed_file(conn, mod_id, dst_file, new_hash, os.path.getsize(dst_file))
                if guard:
                    guard.after_record(dst_file)
                stats["same"] += 1
                return
            log.debug("File content differs (possible update/version): dst=%s old=%s new=%s",
                      dst_file, old_hash[:12], new_hash[:12])
            if policy.apply_all:
                action = policy.mode
            else:
                action = ask_conflict(dst_file)
                if action.endswith("_all"):
                    policy.mode = action[:-4]
                    policy.apply_all = True
                    action = policy.mode
            if action == "skip":
                _record_skipped_file(stats, dst_file, "conflict skipped by user")
                return
            if action == "backup":
                data_path = get_data_path(conn)
                rel = os.path.relpath(dst_file, data_path)
                bpath = os.path.join(BACKUP_DIR, f"mod_{mod_id}", rel)
                os.makedirs(os.path.dirname(bpath), exist_ok=True)
                shutil.move(dst_file, bpath)
                stats["backed_up"] += 1
            elif action == "replace":
                stats["replaced"] += 1
        if guard:
            guard.before_write(dst_file)
        os.makedirs(os.path.dirname(dst_file), exist_ok=True)
        shutil.copy2(src_file, dst_file)
        h = sha256_file(dst_file)
        size = os.path.getsize(dst_file)
        record_installed_file(conn, mod_id, dst_file, h, size)
        if guard:
            guard.after_record(dst_file)
        stats["installed"] += 1
        log.info("Installed file: %s -> %s", src_file, dst_file)
    except OperationCancelled:
        raise
    except Exception as e:
        stats["errors"] += 1
        log.error("Failed to install %s -> %s: %s", src_file, dst_file, traceback.format_exc())
        err(f"Could not copy {os.path.basename(src_file)}: {e}")


def show_skipped_files_list(stats, data_path=None):
    skipped_items = stats.get("skipped_files") or []
    if not skipped_items:
        info("No specific skipped files recorded.")
        return
    section(f"Skipped Files ({len(skipped_items)})", C.BRIGHT_YELLOW)
    for idx, (fpath, reason) in enumerate(skipped_items, 1):
        shown = fpath
        if data_path:
            try:
                rel = os.path.relpath(fpath, data_path)
                if not rel.startswith(".."):
                    shown = rel.replace("\\", "/")
            except Exception:
                pass
        print(f"  {idx:>3}. {shown} {C.DIM}({reason}){C.RESET}")


def print_install_summary(stats, data_path=None):
    section("Summary", C.BRIGHT_GREEN)
    ok(f"Installed: {stats['installed']}")
    if stats["replaced"]:
        info(f"Replaced: {stats['replaced']}")
    if stats["backed_up"]:
        info(f"Backed up old files: {stats['backed_up']}")
    if stats["skipped"]:
        info(f"Skipped: {stats['skipped']}")
        if stats.get("skipped_files"):
            ans = safe_input(
                f"  {C.BOLD}Show the {stats['skipped']} skipped file(s)? [Y/n]: {C.RESET}"
            ).strip().lower()
            if ans in ("", "y", "yes"):
                show_skipped_files_list(stats, data_path=data_path)
    if stats["same"]:
        info(f"Already installed, untouched: {stats['same']}")
    if stats["errors"]:
        err(f"Errors: {stats['errors']} (see log: {LOG_PATH})")


def new_stats():
    return {
        "installed": 0,
        "skipped": 0,
        "skipped_files": [],
        "replaced": 0,
        "backed_up": 0,
        "same": 0,
        "errors": 0,
    }


# ======================================================================
# FOMOD INTERACTIVE WIZARD + VERIFICATION
# ======================================================================

def _resolve_plugin_type(plugin, flags, data_path):
    if not plugin.dep_type_patterns:
        return plugin.type_name
    for deps, tname in plugin.dep_type_patterns:
        if eval_dependencies(deps, flags, data_path):
            return tname
    return plugin.default_type


def show_mod_preinstall_brief(mod_root, cand, cfg=None, meta=None):
    title = (meta.get("name") if meta else "") or (cfg.module_name if cfg else "") or cand.display_name
    big_header(title)

    has_meta_fields = bool(
        meta and (meta.get("version") or meta.get("author") or meta.get("website"))
    )
    if has_meta_fields:
        print()
        if meta.get("version"):
            sub(f"Version: {meta['version']}", C.BRIGHT_CYAN)
        if meta.get("author"):
            sub(f"Author:  {meta['author']}", C.BRIGHT_CYAN)
        if meta.get("website"):
            sub(f"Website: {meta['website']}", C.BRIGHT_CYAN)

    desc = meta.get("description") if meta else ""
    if desc:
        boxed_description(desc, C.BRIGHT_CYAN)


def prompt_group_selection(group, pick_list):
    n = len(pick_list)
    while True:
        if group.type == "SelectExactlyOne":
            raw = safe_input(
                f"{C.BOLD}Pick one (1-{n}): {C.RESET}",
                allow_cancel=True,
                cancel_on_zero=True,
            ).strip()
        else:
            raw = safe_input(
                f"{C.BOLD}Pick number(s) (1,3 / all / none): {C.RESET}",
                allow_cancel=True,
                cancel_on_zero=True,
            ).strip()

        chosen = parse_selection(raw, n)
        if chosen is None:
            err("Use numbers like 1,3, 'all', 'none', or Ctrl+D to cancel.")
            continue
        if group.type == "SelectExactlyOne" and len(chosen) != 1:
            err("Pick exactly one option.")
            continue
        if group.type == "SelectAtMostOne" and len(chosen) > 1:
            err("Pick at most one option.")
            continue
        if group.type == "SelectAtLeastOne" and len(chosen) < 1:
            err("Pick at least one option.")
            continue
        return chosen


def run_fomod_wizard(mod_root, cfg, data_path):
    flags = {}
    selected_entries = list(cfg.required_files)
    if cfg.required_files:
        sub(f"  (auto-installed) Required core entries: {len(cfg.required_files)}", C.DIM)

    for step in cfg.steps:
        if step.visible_deps and not eval_dependencies(step.visible_deps, flags, data_path):
            continue
        if not step.groups:
            continue
        section(f"STEP: {step.name}", C.BRIGHT_MAGENTA)
        for group in step.groups:
            visible_plugins = [
                p for p in group.plugins
                if not p.visible_deps or eval_dependencies(p.visible_deps, flags, data_path)
            ]

            if group.type == "SelectAll":
                for plugin in visible_plugins:
                    selected_entries.extend(plugin.files)
                    flags.update(plugin.flags)
                if visible_plugins:
                    sub(f"  (auto-installed) {group.name}", C.DIM)
                continue

            pick_list = []
            info_only = []
            for p in visible_plugins:
                ptype = _resolve_plugin_type(p, flags, data_path)
                p.type_name = ptype
                if ptype == "Required":
                    selected_entries.extend(p.files)
                    flags.update(p.flags)
                    continue
                for fe in p.files:
                    if fe.always_install or (fe.install_if_usable and ptype != "NotUsable"):
                        selected_entries.append(fe)
                if ptype == "NotUsable":
                    continue
                elif not p.files and not p.flags:
                    info_only.append(p)
                else:
                    pick_list.append(p)

            for p in info_only:
                if p.description:
                    big_header(f"{group.name} - {p.name}")
                    boxed_description(p.description, C.CYAN)

            if not pick_list:
                continue

            w = term_width()
            print(
                f"\n{C.BOLD}{group.name}{C.RESET} "
                f"{C.DIM}[{GROUP_HINT.get(group.type, group.type)}]{C.RESET}"
            )
            for i, plugin in enumerate(pick_list, 1):
                tag = (
                    f" {C.BRIGHT_YELLOW}(recommended){C.RESET}"
                    if plugin.type_name == "Recommended" else ""
                )
                prefix = f"  {C.BOLD}{i:>2}.{C.RESET} "
                head_lines = wrap_lines(plugin.name, width=max(16, w - 6), subsequent_indent="      ")
                if head_lines:
                    print(f"{prefix}{head_lines[0]}{tag}")
                    for hl in head_lines[1:]:
                        print(hl)
                else:
                    print(f"{prefix}{plugin.name}{tag}")
                if plugin.description:
                    for dl in wrap_lines(plugin.description, width=max(16, w - 7)):
                        print(f"      {C.DIM}{dl}{C.RESET}")

            chosen = prompt_group_selection(group, pick_list)
            for idx in chosen:
                plugin = pick_list[idx - 1]
                selected_entries.extend(plugin.files)
                flags.update(plugin.flags)

    matched_conds = 0
    for pattern in cfg.cond_installs:
        if eval_dependencies(pattern.dependencies, flags, data_path):
            selected_entries.extend(pattern.files)
            matched_conds += 1
    if matched_conds:
        sub(f"  (auto-applied) {matched_conds} conditional compatibility rule(s)", C.DIM)

    return selected_entries, flags


def _stage_fomod_entries(mod_root, entries, data_path):
    staged = {}
    order_idx = 0
    missing_sources = 0

    for entry in entries:
        src_path = resolve_ci(mod_root, entry.source)
        if not src_path or not os.path.exists(src_path):
            warn(f"Source not found in mod, skipped: {entry.source}")
            log.warning("FOMOD source missing: %s in %s", entry.source, mod_root)
            missing_sources += 1
            continue

        if entry.is_folder:
            for root, dirs, files in os.walk(src_path):
                rel = os.path.relpath(root, src_path)
                for fname in files:
                    sf = os.path.join(root, fname)
                    if _is_zero_byte_non_mod_artifact(sf):
                        continue
                    rf = fname if rel == "." else os.path.join(rel, fname)
                    dst_rel = os.path.join(entry.destination, rf) if entry.destination else rf
                    norm_key = dst_rel.replace("\\", "/").lstrip("/").lower()
                    order_idx += 1
                    prev = staged.get(norm_key)
                    if not prev or (entry.priority, order_idx) >= (prev[2], prev[3]):
                        staged[norm_key] = (sf, os.path.join(data_path, dst_rel), entry.priority, order_idx)
        else:
            if _is_zero_byte_non_mod_artifact(src_path):
                continue
            dst_rel = entry.destination or os.path.basename(src_path)
            if dst_rel.endswith(("/", "\\")):
                dst_rel = os.path.join(dst_rel, os.path.basename(src_path))
            norm_key = dst_rel.replace("\\", "/").lstrip("/").lower()
            order_idx += 1
            prev = staged.get(norm_key)
            if not prev or (entry.priority, order_idx) >= (prev[2], prev[3]):
                staged[norm_key] = (src_path, os.path.join(data_path, dst_rel), entry.priority, order_idx)

    return [(v[0], v[1]) for v in staged.values()], missing_sources


def verify_mod_installation(conn, mod_id, expected_pairs, skipped_paths):
    section("Post-Install Verification", C.BRIGHT_CYAN)
    db_rows = {
        os.path.normcase(r["dest_path"]): r["sha256"]
        for r in conn.execute("SELECT dest_path, sha256 FROM installed_files WHERE mod_id=?", (mod_id,))
    }

    verified = 0
    failed = []
    skipped = 0
    for src_file, dst_file in expected_pairs:
        if dst_file in skipped_paths:
            skipped += 1
            continue
        if not os.path.isfile(dst_file):
            failed.append((dst_file, "missing in Data"))
            continue
        try:
            if os.path.getsize(dst_file) != os.path.getsize(src_file):
                failed.append((dst_file, "size mismatch"))
                continue
            src_h = sha256_file(src_file)
            dst_h = sha256_file(dst_file)
            if src_h != dst_h:
                failed.append((dst_file, "checksum mismatch"))
                continue
            norm_dst = os.path.normcase(dst_file)
            if norm_dst not in db_rows or db_rows[norm_dst] != dst_h:
                failed.append((dst_file, "database record mismatch"))
                continue
            verified += 1
        except Exception as e:
            failed.append((dst_file, str(e)))

    if not failed:
        ok(f"Double-check passed: {verified}/{verified} files verified in Data (size + SHA-256 + DB OK).")
        if skipped:
            info(f"Excluded {skipped} intentionally skipped conflict file(s) from check.")
    else:
        err(f"Verification found {len(failed)} issue(s); {verified} file(s) OK:")
        for p, reason in failed[:10]:
            warn(f"  {reason}: {p}")
        log.error("Post-install verification failures for mod %s: %s", mod_id, failed)
    return len(failed)


def run_fomod_install(conn, mod_root, cfg, data_path, mod_id, guard):
    selected_entries, _ = run_fomod_wizard(mod_root, cfg, data_path)
    pairs, missing_sources = _stage_fomod_entries(mod_root, selected_entries, data_path)

    policy = ConflictPolicy()
    stats = new_stats()
    stats["errors"] += missing_sources
    skipped_paths = set()

    section("Installing selected files...", C.BRIGHT_GREEN)
    for src_file, dst_file in pairs:
        before_skip = stats["skipped"]
        install_file(conn, mod_id, src_file, dst_file, policy, stats, guard=guard)
        if stats["skipped"] > before_skip:
            skipped_paths.add(dst_file)

    conn.commit()
    guard.commit()
    print_install_summary(stats, data_path=data_path)
    verify_fails = verify_mod_installation(conn, mod_id, pairs, skipped_paths)
    return stats["errors"] == 0 and verify_fails == 0


def run_simple_install(conn, mod_root, data_path, mod_id, guard):
    policy = ConflictPolicy()
    stats = new_stats()
    cat_map = {
        r["folder_name"].lower(): r["dest_subpath"]
        for r in conn.execute("SELECT folder_name, dest_subpath FROM category_map")
    }
    planned_pairs = []
    skipped_paths = set()

    section("Installing (auto-detect mode)...", C.BRIGHT_GREEN)
    try:
        top_entries = sorted(os.listdir(mod_root), key=str.lower)
    except Exception as e:
        err(f"Could not read mod folder: {e}")
        return False

    for entry in top_entries:
        full = os.path.join(mod_root, entry)
        if entry.lower() == "storage" and os.path.isdir(full):
            for root, dirs, files in os.walk(full):
                for fname in files:
                    sf = os.path.join(root, fname)
                    if fname.lower() in (".extracted_ok", "desktop.ini") or _is_zero_byte_non_mod_artifact(sf):
                        continue
                    rel = os.path.relpath(sf, mod_root).replace("\\", "/")
                    clean_rel = _strip_embedded_storage_prefix(rel, set(cat_map.keys()))
                    top_p = clean_rel.split("/")[0].lower() if clean_rel else ""
                    ext = os.path.splitext(fname)[1].lower()
                    if top_p in cat_map:
                        dst_sub = cat_map[top_p]
                        rest = "/".join(clean_rel.split("/")[1:])
                        df = os.path.join(data_path, dst_sub, rest) if dst_sub else os.path.join(data_path, rest)
                    elif ext in LOOSE_FILE_EXTS:
                        df = os.path.join(data_path, os.path.basename(clean_rel))
                    else:
                        continue
                    planned_pairs.append((sf, df))
                    before_skip = stats["skipped"]
                    install_file(conn, mod_id, sf, df, policy, stats, guard=guard)
                    if stats["skipped"] > before_skip:
                        skipped_paths.add(df)
            continue

        if os.path.isdir(full):
            key = entry.lower()
            if key in SKIP_FOLDER_NAMES:
                for root, dirs, files in os.walk(full):
                    for fname in files:
                        sf = os.path.join(root, fname)
                        if fname.lower() not in (".extracted_ok", "desktop.ini") and not _is_zero_byte_non_mod_artifact(sf):
                            _record_skipped_file(stats, os.path.relpath(sf, mod_root).replace("\\", "/"), f"skipped folder '{entry}'")
                continue
            if key in cat_map:
                dst_root = os.path.join(data_path, cat_map[key]) if cat_map[key] else data_path
            else:
                warn(f"Unknown folder '{entry}' - where should this go?")
                sub("  Enter a path under Data (e.g. 'textures/mymod'), 'root' for Data, 'skip', or Ctrl+D to cancel:")
                ans = safe_input("  > ", allow_cancel=True).strip()
                if ans.lower() == "skip":
                    for root, dirs, files in os.walk(full):
                        for fname in files:
                            sf = os.path.join(root, fname)
                            if fname.lower() not in (".extracted_ok", "desktop.ini") and not _is_zero_byte_non_mod_artifact(sf):
                                _record_skipped_file(stats, os.path.relpath(sf, mod_root).replace("\\", "/"), "folder skipped by user")
                    continue
                dst_sub = "" if ans.lower() == "root" else ans
                dst_root = os.path.join(data_path, dst_sub) if dst_sub else data_path
                remember = safe_input(
                    f"  Remember '{entry}' -> '{dst_sub or '(Data root)'}'? (y/n): ",
                    allow_cancel=True,
                ).strip().lower()
                if remember == "y":
                    conn.execute(
                        "INSERT OR REPLACE INTO category_map(folder_name, dest_subpath) VALUES (?,?)",
                        (key, dst_sub),
                    )
                    conn.commit()

            for root, dirs, files in os.walk(full):
                rel = os.path.relpath(root, full)
                for fname in files:
                    sf = os.path.join(root, fname)
                    if fname.lower() in (".extracted_ok", "desktop.ini") or _is_zero_byte_non_mod_artifact(sf):
                        continue
                    rf = fname if rel == "." else os.path.join(rel, fname)
                    df = os.path.join(dst_root, rf)
                    planned_pairs.append((sf, df))
                    before_skip = stats["skipped"]
                    install_file(conn, mod_id, sf, df, policy, stats, guard=guard)
                    if stats["skipped"] > before_skip:
                        skipped_paths.add(df)
        elif os.path.isfile(full):
            if entry.lower() in (".extracted_ok", "desktop.ini") or _is_zero_byte_non_mod_artifact(full):
                continue
            ext = os.path.splitext(entry)[1].lower()
            if ext in LOOSE_FILE_EXTS:
                df = os.path.join(data_path, entry)
                planned_pairs.append((full, df))
                before_skip = stats["skipped"]
                install_file(conn, mod_id, full, df, policy, stats, guard=guard)
                if stats["skipped"] > before_skip:
                    skipped_paths.add(df)
            elif ext in SKIP_LOOSE_EXTS:
                _record_skipped_file(stats, entry, f"skipped extension '{ext}'")
            else:
                warn(f"Unknown loose file '{entry}', skipped.")
                _record_skipped_file(stats, entry, "unknown loose file type")

    conn.commit()
    guard.commit()
    print_install_summary(stats, data_path=data_path)
    verify_fails = verify_mod_installation(conn, mod_id, planned_pairs, skipped_paths)
    return stats["errors"] == 0 and verify_fails == 0


def install_one_mod(conn, cand, data_path):
    mod_root = get_or_extract(cand, conn)
    if not mod_root:
        return
    mc_path, info_path = find_fomod(mod_root)
    succeeded = False
    guard = None
    try:
        if mc_path:
            info("FOMOD installer found - loading mod info & guided install.")
            try:
                cfg = parse_moduleconfig(mc_path)
            except Exception as e:
                log.error("Bad ModuleConfig.xml for %s: %s", cand.display_name, traceback.format_exc())
                err(f"Could not read this mod's FOMOD installer file: {e}")
                return
            meta = parse_info_xml(info_path)
            show_mod_preinstall_brief(mod_root, cand, cfg=cfg, meta=meta)
            name = meta["name"] or cfg.module_name or cand.display_name
            existed = conn.execute("SELECT id FROM mods WHERE name=?", (name,)).fetchone() is not None
            mod_id = upsert_mod(conn, name, meta["version"], meta["author"],
                                meta["website"], cand.path, is_fomod=1)
            guard = InstallRollbackGuard(conn, mod_id, data_path, existed)
            succeeded = run_fomod_install(conn, mod_root, cfg, data_path, mod_id, guard)
        else:
            if find_fomod_script(mod_root):
                info("This mod uses an old script-based (C#) installer - there's no "
                     "C# runtime here to run it. Installing its files directly instead.")
                log.info("Script-based FOMOD (no ModuleConfig.xml) for %s - using auto-detect.",
                          cand.display_name)
            existed = conn.execute(
                "SELECT id FROM mods WHERE name=?", (cand.display_name,)
            ).fetchone() is not None
            mod_id = upsert_mod(conn, cand.display_name, "", "", "", cand.path, is_fomod=0)
            guard = InstallRollbackGuard(conn, mod_id, data_path, existed)
            succeeded = run_simple_install(conn, mod_root, data_path, mod_id, guard)
    except OperationCancelled:
        if guard:
            guard.rollback("user_cancelled")
        warn(f"Cancelled '{cand.display_name}' - partial changes undone.")
        log.info("Install cancelled & rolled back for mod: %s", cand.display_name)
        raise
    except Exception:
        if guard:
            guard.rollback("install_error")
        raise
    finally:
        if succeeded and cand.is_archive:
            cleanup_candidate_cache(cand, reason="install_success")


# ======================================================================
# DIRECT INSTALL (PATH OR HIDDEN DIRECTORY SCAN FALLBACK)
# ======================================================================

def _looks_like_skyrim_mod_path(path, conn, markers):
    skyrim_exts = LOOSE_FILE_EXTS | {".nif", ".dds", ".hkx", ".tri", ".pex", ".psc", ".seq"}
    if os.path.isdir(path):
        if is_fomod_folder_peek(path) or looks_like_single_mod(path, markers):
            return True, "Folder (Skyrim mod/FOMOD structure)"
        for _, _, files in os.walk(path):
            for f in files:
                if os.path.splitext(f.lower())[1] in skyrim_exts:
                    return True, "Folder (contains Skyrim assets/plugins)"
        return False, ""

    if os.path.isfile(path) and os.path.splitext(path)[1].lower() in ARCHIVE_EXTS:
        if _is_zero_byte_non_mod_artifact(path):
            return False, ""
        low_base = os.path.basename(path).lower()
        if any(k in low_base for k in ("skyrim", "cbbe", "unp", "skse", "fomod", "esp", "meshes", "textures", "skull commander")):
            return True, "Archive (Skyrim mod naming)"
        cand = ModCandidate(os.path.splitext(os.path.basename(path))[0], path, True)
        if candidate_is_fomod(conn, cand):
            return True, "Archive (FOMOD installer)"
        root = get_or_extract(cand, conn)
        if root:
            try:
                if looks_like_single_mod(root, markers):
                    return True, "Archive (contains mod structure)"
                for _, _, files in os.walk(root):
                    for f in files:
                        if os.path.splitext(f.lower())[1] in skyrim_exts:
                            return True, "Archive (contains Skyrim assets/plugins)"
            finally:
                cleanup_candidate_cache(cand, reason="direct_probe")
    return False, ""


def action_install_direct(conn):
    big_header("INSTALL MOD DIRECTLY")
    data_path = get_data_path(conn)
    if not data_path or not os.path.isdir(data_path):
        warn("No Data folder set. Go to Settings first.")
        pause()
        return

    info("Direct archive mod(s) path is recommended:")
    sub("  /storage/emulated/0/Download/Honey Moon Hall.zip", C.DIM)
    raw = safe_input(
        f"\n{C.BOLD}Enter direct path: {C.RESET}",
        allow_cancel=True,
    ).strip().strip('"').strip("'")
    if not raw:
        return

    target = os.path.abspath(os.path.expanduser(raw))
    if not os.path.exists(target):
        err(f"Path does not exist: {target}")
        pause()
        return

    markers = get_category_keys(conn)

    if os.path.isfile(target):
        ext = os.path.splitext(target)[1].lower()
        if ext not in ARCHIVE_EXTS:
            err(f"Unsupported archive format '{ext}'. Supported: {', '.join(sorted(ARCHIVE_EXTS))}")
            pause()
            return
        cand = ModCandidate(os.path.splitext(os.path.basename(target))[0], target, True)
        section(f"MOD: {cand.display_name}", C.BRIGHT_MAGENTA)
        try:
            install_one_mod(conn, cand, data_path)
        except OperationCancelled:
            warn("Direct install cancelled.")
            log.info("Direct install cancelled for %s", cand.display_name)
        except Exception:
            log.error("Direct install failed for %s: %s", cand.display_name, traceback.format_exc())
            err(f"Installing {cand.display_name} failed. See log for details.")
        pause()
        return

    if os.path.isdir(target):
        log.info("Direct install directory fallback triggered: %s", target)
        is_single, single_reason = _looks_like_skyrim_mod_path(target, conn, markers)
        if is_single and not any(
            os.path.isfile(os.path.join(target, x)) and os.path.splitext(x)[1].lower() in ARCHIVE_EXTS
            for x in os.listdir(target)
        ):
            ans = safe_input(
                f"'{target}' looks like a single mod folder ({single_reason}). Install directly? (y/n): ",
                allow_cancel=True,
            ).strip().lower()
            if ans == "y":
                cand = ModCandidate(os.path.basename(target), target, False)
                install_one_mod(conn, cand, data_path)
                pause()
                return

        found = []
        seen = set()
        for entry in sorted(os.listdir(target), key=str.lower):
            full = os.path.join(target, entry)
            norm = os.path.normcase(os.path.abspath(full))
            if norm in seen:
                continue
            seen.add(norm)
            if os.path.isfile(full) and os.path.splitext(entry)[1].lower() in ARCHIVE_EXTS:
                ok_mod, reason = _looks_like_skyrim_mod_path(full, conn, markers)
                if ok_mod:
                    found.append((ModCandidate(os.path.splitext(entry)[0], full, True), reason))
            elif os.path.isdir(full) and entry.lower() not in SKIP_FOLDER_NAMES:
                ok_mod, reason = _looks_like_skyrim_mod_path(full, conn, markers)
                if ok_mod:
                    found.append((ModCandidate(entry, full, False), reason))

        if not found:
            warn(f"No Skyrim LE-related mod archives or folders found in '{target}'.")
            pause()
            return

        section(f"Skyrim LE mods found in {target}", C.BRIGHT_GREEN)
        for i, (c, reason) in enumerate(found, 1):
            kind = "archive" if c.is_archive else "folder"
            print(f" {i:>3}. {c.display_name} ({kind}) {C.DIM}- {reason}{C.RESET}")

        sel = safe_input(
            f"\n{C.BOLD}Select mod(s) to install (e.g. 1,3 / 1-3 / all): {C.RESET}",
            allow_cancel=True,
        ).strip()
        chosen = parse_selection(sel, len(found))
        if not chosen:
            warn("Nothing selected.")
            pause()
            return

        for idx in chosen:
            cand, _ = found[idx - 1]
            section(f"MOD: {cand.display_name}", C.BRIGHT_MAGENTA)
            try:
                install_one_mod(conn, cand, data_path)
            except OperationCancelled:
                warn("Remaining direct installs cancelled.")
                log.info("Direct batch install cancelled at %s", cand.display_name)
                break
            except Exception:
                log.error("Direct batch install failed for %s: %s", cand.display_name, traceback.format_exc())
                err(f"Installing {cand.display_name} failed. See log for details.")
        pause()


# ======================================================================
# SHARED CANDIDATE LIST PRINTING & MERGED INSTALL FLOW
# ======================================================================

def _alpha_code(idx):
    code = ""
    while True:
        code = chr(ord("A") + (idx % 26)) + code
        idx = idx // 26 - 1
        if idx < 0:
            break
    return code


def _format_file_count(count):
    return f"({count} File)" if count == 1 else f"({count} Files)"


def _print_mod_row(indent, idx, cand, is_fomod):
    w = term_width()
    kind = "archive" if cand.is_archive else "folder"
    fomod_plain = " [FOMOD]" if is_fomod else ""
    fomod_col = f" {C.BRIGHT_MAGENTA}[FOMOD]{C.RESET}" if is_fomod else ""

    num_prefix = f"{indent}{idx:>3}. "
    tail_plain = f" ({kind}){fomod_plain}"
    tail_col = f" ({kind}){fomod_col}"
    avail_name = max(14, w - len(num_prefix) - len(tail_plain))

    name_lines = wrap_lines(cand.display_name, width=avail_name) or [cand.display_name]
    print(f"{num_prefix}{name_lines[0]}{tail_col}")
    cont_pad = " " * len(num_prefix)
    for extra in name_lines[1:]:
        print(f"{cont_pad}{extra}")


def print_candidate_list(conn, candidates, collapsed_groups=None):
    need_peek = any(
        c.is_archive and get_archive_fomod_cache(conn, c.path) is None
        for c in candidates
    )
    if need_peek:
        log.debug("Peeking uncached archives for FOMOD indicator during candidate list render.")

    group_names = []
    for c in candidates:
        if c.group and c.group not in group_names:
            group_names.append(c.group)
    group_letters = {g: _alpha_code(idx) for idx, g in enumerate(group_names)}

    grouped_items = {}
    standalone_items = []
    for i, c in enumerate(candidates, 1):
        if c.group:
            grouped_items.setdefault(c.group, []).append((i, c))
        else:
            standalone_items.append((i, c))

    w = term_width()
    if group_names:
        sub("Folders:", C.BRIGHT_BLUE)
        for g in group_names:
            letter = group_letters[g]
            items = grouped_items[g]
            is_collapsed = collapsed_groups is not None and g in collapsed_groups
            marker = "+" if is_collapsed else "-"
            cnt_txt = f" {_format_file_count(len(items))}"
            head_prefix = f" [{marker}] [{letter}] "
            g_lines = wrap_lines(
                g, width=max(16, w - len(head_prefix) - len(cnt_txt)),
                subsequent_indent="       ",
            ) or [g]
            print(
                f" [{marker}] {C.BOLD}{C.BRIGHT_BLUE}[{letter}] {g_lines[0]}{C.RESET}"
                f"{C.DIM}{cnt_txt}{C.RESET}"
            )
            for gl in g_lines[1:]:
                print(f"       {C.BOLD}{C.BRIGHT_BLUE}{gl}{C.RESET}")
            if not is_collapsed:
                for idx, c in items:
                    _print_mod_row("     ", idx, c, candidate_is_fomod(conn, c))

    if standalone_items:
        sub("\nStandalone Mods (Folders then Archives):", C.BRIGHT_BLUE)
        for idx, c in standalone_items:
            _print_mod_row(" ", idx, c, candidate_is_fomod(conn, c))

    return group_letters


def action_install(conn):
    """Merged Available Mods + Install Mods flow with folder toggle, direct
    number/range/all selection, and mid-operation rollback cancellation."""
    data_path = get_data_path(conn)
    if not data_path or not os.path.isdir(data_path):
        warn("No Data folder set. Go to Settings first.")
        pause()
        return
    candidates = scan_mods_sources(conn)
    if not candidates:
        warn("No mods found. Add a mods folder in Settings first.")
        pause()
        return

    group_names = []
    for c in candidates:
        if c.group and c.group not in group_names:
            group_names.append(c.group)
    collapsed = set(group_names)

    chosen = None
    while True:
        clear_screen()
        big_header(
            f"INSTALL MODS ({len(candidates)} available)",
            subtitle="To cancel and go to main menu, press Enter or Ctrl+D",
        )
        group_letters = print_candidate_list(conn, candidates, collapsed_groups=collapsed)
        rev_letters = {v.lower(): k for k, v in group_letters.items()}
        print()
        try:
            raw = safe_input(
                f"{C.BOLD}Select mod(s) to install (e.g. 1,3,5 / 1-4 / all): {C.RESET}",
                allow_cancel=True,
            ).strip()
        except OperationCancelled:
            return
        if raw == "":
            return
        low = raw.lower()
        if group_names and low == "expand":
            collapsed.clear()
            continue
        if group_names and low == "collapse":
            collapsed = set(group_names)
            continue
        if group_names and low in rev_letters:
            g = rev_letters[low]
            if g in collapsed:
                collapsed.remove(g)
            else:
                collapsed.add(g)
            continue

        parsed = parse_selection(raw, len(candidates))
        if parsed is None:
            err("Invalid selection. Enter numbers like 1,3,5 / 1-4 / all.")
            pause()
            continue
        if not parsed:
            warn("Nothing selected.")
            pause()
            return
        chosen = parsed
        break

    for idx in chosen:
        cand = candidates[idx - 1]
        section(f"MOD: {cand.display_name}", C.BRIGHT_MAGENTA)
        try:
            install_one_mod(conn, cand, data_path)
        except OperationCancelled:
            warn("Install batch cancelled by user.")
            log.info("Batch install cancelled at mod: %s", cand.display_name)
            break
        except Exception:
            log.error("Install failed for %s: %s", cand.display_name, traceback.format_exc())
            err(f"Installing {cand.display_name} failed. See log for details.")
    pause()


# ======================================================================
# MERGED INSTALLED MODS + UNINSTALL FLOW
# ======================================================================

CATEGORY_RULES = [
    ("Plugins (esp/esm/esl - mod data)", lambda ext, top: ext in (".esp", ".esm", ".esl")),
    ("Archives (bsa/bs2 - packed mod data)", lambda ext, top: ext in (".bsa", ".bs2")),
    ("Scripts", lambda ext, top: top == "scripts" or ext in (".pex", ".psc", ".bsl")),
    ("Textures", lambda ext, top: top == "textures"),
    ("Meshes", lambda ext, top: top == "meshes"),
    ("Interface", lambda ext, top: top == "interface"),
    ("Sound/Music", lambda ext, top: top in ("sound", "music")),
]


def categorize_rel_path(rel):
    ext = os.path.splitext(rel)[1].lower()
    top = rel.replace("\\", "/").split("/")[0].lower()
    for label, test in CATEGORY_RULES:
        if test(ext, top):
            return label
    return "Other"


def preview_files_by_category(dest_paths, data_path, max_examples=4):
    w = term_width()
    by_cat = {}
    for p in dest_paths:
        try:
            rel = os.path.relpath(p, data_path)
        except Exception:
            rel = p
        by_cat.setdefault(categorize_rel_path(rel), []).append(rel)
    for cat in sorted(by_cat):
        files = sorted(by_cat[cat], key=str.lower)
        sub(f"  {cat}: {len(files)} file(s)", C.BRIGHT_YELLOW)
        for f in files[:max_examples]:
            for fl in wrap_lines(f, width=max(16, w - 6), subsequent_indent="      "):
                print(f"    - {fl}")
        if len(files) > max_examples:
            print(f"    ... and {len(files) - max_examples} more")


def uninstall_mod(conn, mod):
    section(f"Uninstalling: {mod['name']}", C.BRIGHT_RED)
    files = conn.execute("SELECT * FROM installed_files WHERE mod_id=?", (mod["id"],)).fetchall()
    removed, changed_skipped, missing, errors = 0, 0, 0, 0
    total = len(files)
    for n, f in enumerate(files, 1):
        path = f["dest_path"]
        try:
            if not os.path.exists(path):
                missing += 1
                conn.execute("DELETE FROM installed_files WHERE id=?", (f["id"],))
                continue
            current_hash = sha256_file(path)
            if f["sha256"] and current_hash != f["sha256"]:
                a = safe_input(
                    f"  {C.BRIGHT_YELLOW}File changed since install:{C.RESET} "
                    f"{path}\n  Delete anyway? (y/n): ",
                    allow_cancel=True,
                ).strip().lower()
                if a != "y":
                    changed_skipped += 1
                    continue
            os.remove(path)
            removed += 1
            conn.execute("DELETE FROM installed_files WHERE id=?", (f["id"],))
            log.info("Removed file: %s", path)
        except OperationCancelled:
            conn.commit()
            warn("Uninstall stopped mid-way; already-removed entries were saved.")
            log.info("Uninstall cancelled mid-way for mod: %s", mod["name"])
            raise
        except Exception as e:
            errors += 1
            log.error("Failed to remove %s: %s", path, traceback.format_exc())
            err(f"Could not remove {path}: {e}")
        if total > 200 and n % 200 == 0:
            sub(f"  ...removed {n}/{total} so far", C.DIM)
    conn.execute("DELETE FROM mods WHERE id=?", (mod["id"],))
    conn.commit()
    ok(f"Removed {removed} files.")
    if changed_skipped:
        info(f"{changed_skipped} changed files were left in place (you said no).")
    if missing:
        info(f"{missing} files were already missing.")
    if errors:
        err(f"{errors} errors (see log).")
    data_path = get_data_path(conn)
    if data_path:
        cleanup_empty_dirs(data_path)


def action_installed_mods(conn):
    """Merged Installed Mods + Uninstall Mods flow with uncluttered rows."""
    big_header("INSTALLED MODS")
    rows = conn.execute("SELECT * FROM mods ORDER BY name COLLATE NOCASE").fetchall()
    if not rows:
        warn("No mods installed yet.")
        pause()
        return
    w = term_width()
    for i, r in enumerate(rows, 1):
        cnt = conn.execute(
            "SELECT COUNT(*) c FROM installed_files WHERE mod_id=?",
            (r["id"],),
        ).fetchone()["c"]
        suffix = f" ({cnt} files)"
        prefix = f" {i:>3}. "
        n_lines = wrap_lines(
            r["name"], width=max(16, w - len(prefix) - len(suffix)),
            subsequent_indent="       ",
        ) or [r["name"]]
        print(f"{prefix}{n_lines[0]}{C.DIM}{suffix}{C.RESET}")
        for nl in n_lines[1:]:
            print(nl)

    raw = safe_input(
        f"\n{C.BOLD}Select mod(s) to uninstall (e.g. 1,3 / all): {C.RESET}",
        allow_cancel=True,
    ).strip()
    if raw == "":
        return
    chosen = parse_selection(raw, len(rows))
    if not chosen:
        warn("Nothing selected.")
        pause()
        return

    data_path = get_data_path(conn)
    section("This is what will be removed:", C.BRIGHT_YELLOW)
    for idx in chosen:
        mod = rows[idx - 1]
        files = conn.execute(
            "SELECT dest_path FROM installed_files WHERE mod_id=?",
            (mod["id"],),
        ).fetchall()
        sub(f"\n{mod['name']} ({len(files)} file(s)):", C.BOLD)
        if files:
            preview_files_by_category([f["dest_path"] for f in files], data_path)

    confirm = safe_input(
        f"\n{C.BOLD}Type 'yes' to confirm uninstall (or Enter/q to cancel): {C.RESET}",
        allow_cancel=True,
    ).strip().lower()
    if confirm != "yes":
        info("Cancelled.")
        pause()
        return

    for idx in chosen:
        try:
            uninstall_mod(conn, rows[idx - 1])
        except OperationCancelled:
            break
    pause()


# ======================================================================
# ADOPT SCAN HELPERS & MANUALLY INSTALLED MODS
# ======================================================================

def is_hard_vanilla(rel_path):
    rel = rel_path.replace("\\", "/").lstrip("/").lower()
    if rel in VANILLA_HARD_FILES:
        return True
    if rel.startswith("shadersfx/lighting/059/") and rel.endswith(".fxp"):
        return True
    return False


def is_soft_vanilla(rel_path):
    rel = rel_path.replace("\\", "/").lstrip("/").lower()
    if rel.startswith("interface/translate_") and rel.endswith(".txt"):
        return True
    if rel.startswith(VANILLA_STRING_PREFIXES) and rel.endswith(
        (".strings", ".dlstrings", ".ilstrings")
    ):
        return True
    return False


def red_highlight(text):
    return f"{C.BRIGHT_RED}{C.BOLD}{text}{C.RESET}"


def results_banner(title, body_lines):
    w = term_width()
    inner = max(20, w - 2)
    max_line = max(12, inner - 2)
    edge = f"{C.BRIGHT_CYAN}{C.BOLD}"
    ansi = re.compile(r"\x1b\[[0-9;]*m")
    bar = "\u2550" * inner
    print(f"{edge}\u2554{bar}\u2557{C.RESET}")
    for line in wrap_lines(title, width=max(12, inner - 2)) or [str(title)[:inner]]:
        print(f"{edge}\u2551{line[:inner].center(inner)}\u2551{C.RESET}")
    print(f"{edge}\u2560{bar}\u2563{C.RESET}")
    for raw in body_lines:
        plain = ansi.sub("", raw)
        if len(plain) > max_line:
            raw = raw[:max_line]
            plain = ansi.sub("", raw)
        pad = max(0, max_line - len(plain))
        print(f"{edge}\u2551{C.RESET} {raw}{C.RESET}{' ' * pad} {edge}\u2551{C.RESET}")
    print(f"{edge}\u255a{bar}\u255d{C.RESET}")


def _expected_dest_path(data_path, rel_path):
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
    if not parts:
        return os.path.normpath(data_path)
    return os.path.normpath(os.path.join(data_path, *parts))


def _norm_path_key(path):
    return os.path.normcase(os.path.abspath(path))


def is_skse_archive_or_folder(name, path):
    low_name = (name or "").lower()
    low_base = os.path.basename(path or "").lower()
    return (
        "skse" in low_name
        or "skyrim script extender" in low_name
        or "skse" in low_base
        or "skyrim script extender" in low_base
    )


def _locate_skse_payload_root(extracted_base):
    for root, _, files in os.walk(extracted_base):
        low_files = {f.lower() for f in files}
        if "skse_loader.exe" in low_files and "skse_1_9_32.dll" in low_files:
            return root
    return None


def _build_skse_entries(skse_root, cand):
    entries = []
    for fname in os.listdir(skse_root):
        full = os.path.join(skse_root, fname)
        low = fname.lower()
        if os.path.isfile(full) and (low in SKSE_ROOT_FILES or low in SKSE_DOC_FILES):
            try:
                sz = os.path.getsize(full)
                fhash = sha256_file(full)
            except Exception:
                continue
            rel_from_data = f"../{fname}"
            entries.append({
                "rel_path": rel_from_data,
                "data_tail": rel_from_data.lower(),
                "file_name": low,
                "size": sz,
                "sha256": fhash,
                "is_mod_file": 1,
                "cand": cand,
            })

    data_sub = None
    for child in os.listdir(skse_root):
        if child.lower() == "data" and os.path.isdir(os.path.join(skse_root, child)):
            data_sub = os.path.join(skse_root, child)
            break

    if data_sub:
        for root, _, files in os.walk(data_sub):
            for fname in files:
                low = fname.lower()
                if low.endswith(".psc") or os.path.splitext(low)[1] in SKIP_LOOSE_EXTS:
                    continue
                full = os.path.join(root, fname)
                rel_sub = os.path.relpath(full, data_sub).replace("\\", "/")
                try:
                    sz = os.path.getsize(full)
                    fhash = sha256_file(full)
                except Exception:
                    continue
                entries.append({
                    "rel_path": rel_sub,
                    "data_tail": rel_sub.lower(),
                    "file_name": low,
                    "size": sz,
                    "sha256": fhash,
                    "is_mod_file": 1,
                    "cand": cand,
                })
    return entries


def _is_optional_path(rel_path):
    parts_low = [p.lower() for p in (rel_path or "").replace("\\", "/").split("/") if p]
    return any(any(tok in p for tok in OPTIONAL_DIR_TOKENS) for p in parts_low[:-1])


def _normalize_mod_family(name):
    low = (name or "").lower()
    low = re.sub(r"-\d+[\d._-]*$", "", low)
    for token in (
        "full version", "full", "all dlc", "all dlcs", "dlc",
        "skyrim only", "skyrim", "base", "lite", "standard",
    ):
        low = re.sub(r"\b" + re.escape(token) + r"\b", " ", low)
    low = re.sub(r"[^a-z0-9]+", " ", low).strip()
    return low


def _find_variant_peers(cand, all_candidates):
    fam = _normalize_mod_family(cand.display_name)
    if not fam or len(fam) < 4:
        return []
    peers = []
    for other in all_candidates:
        if other.path == cand.path:
            continue
        if _normalize_mod_family(other.display_name) == fam:
            peers.append(other.display_name)
    return peers


def _mod_inline_notes(cand, missing_cnt, all_candidates, has_optional):
    notes = []
    if is_skse_archive_or_folder(cand.display_name, cand.path):
        if missing_cnt > 0:
            notes.append(
                f"      {C.DIM}Note: Not a real bug — SKSE includes dev C++ src/ & .psc files "
                f"not meant for Data/, and loader/DLLs live in root.{C.RESET}"
            )
        else:
            notes.append(
                f"      {C.DIM}Note: Not a real bug — SKSE runtime (.exe/.dll in root + .pex scripts) "
                f"matched; dev src/ & .psc files are safely skipped.{C.RESET}"
            )
    else:
        if has_optional:
            notes.append(
                f"      {C.DIM}Note: Has Optional folder — optional files are not required "
                f"and won't be auto-restored.{C.RESET}"
            )
        peers = _find_variant_peers(cand, all_candidates)
        if peers:
            notes.append(
                f"      {C.DIM}Note: Multiple DLC/edition variants found (e.g. Full vs Skyrim) — "
                f"check active DLCs to avoid mismatch.{C.RESET}"
            )
    return notes


def ensure_skse_ini_and_plugins(data_path):
    skse_dir = os.path.join(data_path, "SKSE")
    plugins_dir = os.path.join(skse_dir, "Plugins")
    os.makedirs(plugins_dir, exist_ok=True)
    ini_path = os.path.join(skse_dir, "SKSE.ini")
    if os.path.isfile(ini_path):
        return
    ans = safe_input(
        f"{C.BOLD}Create recommended Data/SKSE/SKSE.ini (Memory Patch + Save Bloat Fix)? [Y/n]: {C.RESET}",
        allow_cancel=True,
    ).strip().lower()
    if ans in ("", "y", "yes"):
        ini_text = (
            "[General]\n"
            "EnableDiagnostics=1\n"
            "ClearInvalidRegistrations=1\n\n"
            "[Display]\n"
            "iTintTextureResolution=2048\n\n"
            "[Memory]\n"
            "defaultHeapInitialAllocMB=768\n"
            "scrapHeapSizeMB=256\n"
        )
        with open(ini_path, "w", encoding="utf-8") as f:
            f.write(ini_text)
        ok(f"Created {ini_path} and verified {plugins_dir}")


# ======================================================================
# ARCHIVE INDEXING & MATCHING HELPERS
# ======================================================================

def _print_progress(current, total, prefix="Scanning"):
    total = max(total, 1)
    pct = min(100, int((current * 100) / total))
    filled = pct // 5
    bar = "\u2588" * filled + "\u2591" * (20 - filled)
    w = term_width()
    max_lbl = max(6, w - 31)
    lbl = prefix[:max_lbl].ljust(max_lbl)
    sys.stdout.write(f"\r  [{bar}] {pct:>3}%  {lbl}")
    sys.stdout.flush()
    if current >= total:
        print()


def _extract_data_tail(rel_path, markers):
    cleaned = _strip_embedded_storage_prefix(rel_path, markers)
    parts = [p for p in cleaned.replace("\\", "/").split("/") if p]
    for i, part in enumerate(parts):
        if part.lower() in markers or part.lower() == "data":
            tail = parts[i + 1:] if part.lower() == "data" else parts[i:]
            return "/".join(tail).lower()
    return parts[-1].lower() if parts else cleaned.lower()


def _extract_data_tail_preserve_case(rel_path, markers):
    cleaned = _strip_embedded_storage_prefix(rel_path, markers)
    parts = [p for p in cleaned.replace("\\", "/").split("/") if p]
    for i, part in enumerate(parts):
        if part.lower() in markers or part.lower() == "data":
            tail = parts[i + 1:] if part.lower() == "data" else parts[i:]
            return "/".join(tail)
    return parts[-1] if parts else cleaned


def _load_cached_archive_entries(conn, arc_hash, cand):
    rows = conn.execute(
        "SELECT rel_path, data_tail, file_name, size, sha256, is_mod_file "
        "FROM archive_entry_cache WHERE archive_sha256=?",
        (arc_hash,),
    ).fetchall()
    entries = []
    for r in rows:
        if r["is_mod_file"]:
            entries.append({
                "rel_path": r["rel_path"],
                "data_tail": r["data_tail"],
                "file_name": r["file_name"],
                "size": r["size"],
                "sha256": r["sha256"],
                "cand": cand,
            })
    return entries


def get_or_index_archive_metadata(conn, cand, markers, db_only=False):
    """Returns indexed mod-content entries for an archive candidate from SQLite.
    When db_only=True (used by Option 6 scan), it relies strictly on existing
    SQLite archive metadata/path index without extracting or hashing uncached archives."""
    try:
        st = os.stat(cand.path)
    except Exception as e:
        log.warning("Could not stat archive %s: %s", cand.path, e)
        return []

    abs_path = os.path.abspath(cand.path)
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    idx_row = conn.execute(
        "SELECT mtime, size, archive_sha256 FROM archive_path_index WHERE path=?",
        (abs_path,),
    ).fetchone()

    arc_hash = None
    if idx_row and abs(idx_row["mtime"] - st.st_mtime) < 1 and idx_row["size"] == st.st_size:
        arc_hash = idx_row["archive_sha256"]
        meta_row = conn.execute(
            "SELECT archive_sha256 FROM archive_metadata_cache WHERE archive_sha256=?",
            (arc_hash,),
        ).fetchone()
        if meta_row:
            log.info("DB metadata cache hit (path+mtime+size): %s [sha256=%s]",
                     abs_path, arc_hash[:12])
            return _load_cached_archive_entries(conn, arc_hash, cand)

    if db_only:
        by_name_row = conn.execute(
            "SELECT archive_sha256 FROM archive_metadata_cache "
            "WHERE archive_name=? AND size=? ORDER BY updated_at DESC LIMIT 1",
            (os.path.basename(abs_path), st.st_size),
        ).fetchone()
        if by_name_row:
            log.info("DB-only metadata match by name+size: %s", abs_path)
            return _load_cached_archive_entries(conn, by_name_row["archive_sha256"], cand)
        log.info("DB-only scan skipped uncached archive without extracting: %s", abs_path)
        return []

    try:
        arc_hash = sha256_file(abs_path)
    except Exception as e:
        log.error("Failed hashing archive %s: %s", abs_path, e)
        return []

    meta_row = conn.execute(
        "SELECT archive_sha256, last_path FROM archive_metadata_cache WHERE archive_sha256=?",
        (arc_hash,),
    ).fetchone()

    if meta_row:
        log.info(
            "DB metadata cache hit by archive SHA-256 (moved/renamed): %s (prev=%s) [sha256=%s]",
            abs_path, meta_row["last_path"], arc_hash[:12],
        )
        conn.execute(
            "UPDATE archive_metadata_cache SET last_path=?, archive_name=?, mtime=?, size=?, updated_at=? "
            "WHERE archive_sha256=?",
            (abs_path, os.path.basename(abs_path), st.st_mtime, st.st_size, now_str, arc_hash),
        )
        conn.execute(
            "INSERT INTO archive_path_index(path, mtime, size, archive_sha256) VALUES (?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, "
            "archive_sha256=excluded.archive_sha256",
            (abs_path, st.st_mtime, st.st_size, arc_hash),
        )
        conn.commit()
        return _load_cached_archive_entries(conn, arc_hash, cand)

    log.info("DB metadata cache miss (extracting & indexing once): %s [sha256=%s]",
             abs_path, arc_hash[:12])
    mod_root = get_or_extract(cand, conn, quiet=True)
    if not mod_root:
        return []

    extracted_base = _cache_dir_for_candidate(cand) or mod_root
    is_fomod_flag = 1 if find_fomod(mod_root)[0] else 0
    total_files = 0
    total_folders = 0
    mod_files = 0
    entry_rows = []
    loaded_entries = []

    try:
        skse_payload = (
            _locate_skse_payload_root(extracted_base)
            if is_skse_archive_or_folder(cand.display_name, cand.path)
            else None
        )
        if skse_payload:
            skse_entries = _build_skse_entries(skse_payload, cand)
            for ent in skse_entries:
                total_files += 1
                mod_files += 1
                loaded_entries.append(ent)
                entry_rows.append((
                    arc_hash,
                    ent["rel_path"],
                    ent["data_tail"],
                    ent["file_name"],
                    ent["size"],
                    ent["sha256"],
                    1,
                ))
        else:
            for root, dirs, files in os.walk(extracted_base):
                rel_dir = os.path.relpath(root, extracted_base)
                if rel_dir != ".":
                    total_folders += 1
                for fname in files:
                    if fname == ".extracted_ok":
                        continue
                    total_files += 1
                    full = os.path.join(root, fname)
                    if _is_zero_byte_non_mod_artifact(full):
                        continue
                    rel_from_root = os.path.relpath(full, mod_root).replace("\\", "/")
                    low = fname.lower()
                    parts_low = [p.lower() for p in rel_from_root.split("/")]
                    is_junk = (
                        os.path.splitext(low)[1] in SKIP_LOOSE_EXTS
                        or low == "desktop.ini"
                        or any(p in {"docs", "documentation", "__macosx", "fomod"} for p in parts_low[:-1])
                    )
                    try:
                        sz = os.path.getsize(full)
                        fhash = sha256_file(full)
                    except Exception:
                        continue

                    tail_case = _extract_data_tail_preserve_case(rel_from_root, markers)
                    tail_low = tail_case.lower()
                    is_mod = 0 if is_junk else 1
                    if is_mod:
                        mod_files += 1
                        loaded_entries.append({
                            "rel_path": tail_case,
                            "data_tail": tail_low,
                            "file_name": os.path.basename(tail_low),
                            "size": sz,
                            "sha256": fhash,
                            "cand": cand,
                        })
                    entry_rows.append((
                        arc_hash,
                        tail_case,
                        tail_low,
                        os.path.basename(tail_low),
                        sz,
                        fhash,
                        is_mod,
                    ))

        conn.execute("DELETE FROM archive_entry_cache WHERE archive_sha256=?", (arc_hash,))
        conn.execute(
            "INSERT INTO archive_metadata_cache("
            "archive_sha256, last_path, archive_name, mtime, size, "
            "file_count, folder_count, mod_file_count, is_fomod, updated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(archive_sha256) DO UPDATE SET "
            "last_path=excluded.last_path, archive_name=excluded.archive_name, "
            "mtime=excluded.mtime, size=excluded.size, file_count=excluded.file_count, "
            "folder_count=excluded.folder_count, mod_file_count=excluded.mod_file_count, "
            "is_fomod=excluded.is_fomod, updated_at=excluded.updated_at",
            (
                arc_hash, abs_path, os.path.basename(abs_path), st.st_mtime, st.st_size,
                total_files, total_folders, mod_files, is_fomod_flag, now_str,
            ),
        )
        if entry_rows:
            conn.executemany(
                "INSERT INTO archive_entry_cache("
                "archive_sha256, rel_path, data_tail, file_name, size, sha256, is_mod_file"
                ") VALUES (?,?,?,?,?,?,?)",
                entry_rows,
            )
        conn.execute(
            "INSERT INTO archive_path_index(path, mtime, size, archive_sha256) VALUES (?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, "
            "archive_sha256=excluded.archive_sha256",
            (abs_path, st.st_mtime, st.st_size, arc_hash),
        )
        conn.commit()
        log.info(
            "Indexed archive into SQLite: %s [sha256=%s, files=%d, folders=%d, mod_files=%d]",
            abs_path, arc_hash[:12], total_files, total_folders, mod_files,
        )
    finally:
        cleanup_candidate_cache(cand, reason="metadata_indexed")

    return loaded_entries


def _index_folder_candidate(cand, markers):
    mod_root = find_true_root(cand.path, markers)
    entries = []
    for root, dirs, files in os.walk(mod_root):
        dirs[:] = [d for d in dirs if d.lower() not in {"docs", "documentation", "__macosx", "fomod"}]
        for fname in files:
            low = fname.lower()
            if os.path.splitext(low)[1] in SKIP_LOOSE_EXTS or low in {"desktop.ini", ".extracted_ok"}:
                continue
            full = os.path.join(root, fname)
            if _is_zero_byte_non_mod_artifact(full):
                continue
            rel = os.path.relpath(full, mod_root).replace("\\", "/")
            if rel.lower().startswith("fomod/"):
                continue
            tail_case = _extract_data_tail_preserve_case(rel, markers)
            tail_low = tail_case.lower()
            try:
                sz = os.path.getsize(full)
            except Exception:
                continue
            entries.append({
                "rel_path": tail_case,
                "data_tail": tail_low,
                "file_name": os.path.basename(tail_low),
                "size": sz,
                "sha256": None,
                "src_disk_path": full,
                "cand": cand,
            })
    return entries


def _scan_mod_sources_from_paths(conn, paths):
    return _scan_candidates_from_paths(conn, paths, log_label="adopt_scan")


def _restore_missing_from_source(conn, mod_name, source_path, is_archive, missing_targets, data_path,
                                 present_files=()):
    if not source_path or not os.path.exists(source_path):
        warn(f"Original source not found for '{mod_name}': {source_path}")
        return 0, [fp for fp in present_files if os.path.isfile(fp)]
    markers = get_category_keys(conn)
    cand = ModCandidate(mod_name, source_path, is_archive)
    mod_root = get_or_extract(cand, conn)
    if not mod_root:
        return 0, [fp for fp in present_files if os.path.isfile(fp)]

    copied_candidates = []
    skipped_existing = 0
    try:
        by_tail = {}
        for root, dirs, files in os.walk(mod_root):
            dirs[:] = [d for d in dirs if d.lower() not in {"docs", "documentation", "__macosx"}]
            for fname in files:
                low = fname.lower()
                if os.path.splitext(low)[1] in SKIP_LOOSE_EXTS or low in {"desktop.ini", ".extracted_ok"}:
                    continue
                full = os.path.join(root, fname)
                if _is_zero_byte_non_mod_artifact(full):
                    continue
                rel = os.path.relpath(full, mod_root).replace("\\", "/")
                if rel.lower().startswith("fomod/") or _is_optional_path(rel):
                    continue
                if is_skse_archive_or_folder(mod_name, source_path):
                    if low in SKSE_ROOT_FILES or low in SKSE_DOC_FILES:
                        by_tail.setdefault(f"../{low}", []).append(full)
                        continue
                    if low.endswith(".psc"):
                        continue
                tail = _extract_data_tail(rel, markers)
                by_tail.setdefault(tail, []).append(full)

        seen_dst = set()
        for dst in missing_targets:
            norm_dst = _norm_path_key(dst)
            if norm_dst in seen_dst:
                continue
            seen_dst.add(norm_dst)

            if os.path.exists(dst):
                skipped_existing += 1
                log.info("Restore skipped existing file for '%s': %s", mod_name, dst)
                continue

            rel_dst = os.path.relpath(dst, data_path).replace("\\", "/").lower()
            matches = by_tail.get(rel_dst, [])
            if not matches:
                warn(f"  No source match found for: {rel_dst}")
                continue
            src_file = matches[0]
            try:
                src_hash = sha256_file(src_file)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src_file, dst)
                copied_candidates.append((dst, src_hash))
            except Exception as e:
                warn(f"  Could not restore {rel_dst}: {e}")
                log.warning("Restore copy failed for '%s' -> %s: %s", mod_name, dst, e)

        if skipped_existing:
            info(
                f"Skipped {skipped_existing} existing file(s) so other mods or mod versions "
                f"are not overwritten."
            )

        verified_restored = []
        failed_recheck = 0
        for dst, expected_hash in copied_candidates:
            if os.path.isfile(dst):
                try:
                    actual_hash = sha256_file(dst)
                    if actual_hash == expected_hash:
                        verified_restored.append(dst)
                        continue
                except Exception:
                    pass
            failed_recheck += 1
            log.warning("Restore recheck failed for '%s': %s", mod_name, dst)

        if failed_recheck:
            warn(f"Recheck found {failed_recheck} file(s) that did not verify on disk.")

        verified_present = [fp for fp in present_files if os.path.isfile(fp)]
        all_verified = []
        seen_all = set()
        for fp in verified_present + verified_restored:
            nk = _norm_path_key(fp)
            if nk not in seen_all:
                seen_all.add(nk)
                all_verified.append(fp)

        if all_verified:
            mod_id = upsert_mod(
                conn, mod_name, "", "", "", source_path,
                is_fomod=1 if is_archive and find_fomod(mod_root)[0] else 0,
            )
            for fp in all_verified:
                record_installed_file(conn, mod_id, fp, sha256_file(fp), os.path.getsize(fp))
            conn.commit()
    finally:
        if is_archive:
            cleanup_candidate_cache(cand, reason="restore_missing")
    return len(verified_restored), all_verified


def _keep_as_is_mod(conn, cand, present_files, data_path=None):
    mod_id = upsert_mod(conn, cand.display_name, "", "", "", cand.path, is_fomod=0)
    recorded = []
    for fp in present_files:
        if os.path.isfile(fp):
            record_installed_file(conn, mod_id, fp, sha256_file(fp), os.path.getsize(fp))
            rel = os.path.relpath(fp, data_path).replace("\\", "/") if data_path else os.path.basename(fp)
            recorded.append(rel)
    conn.commit()
    return recorded


def _remove_files_list(conn, mod_name, file_paths, data_path):
    removed = []
    for fp in file_paths:
        if os.path.isfile(fp):
            try:
                os.remove(fp)
                rel = os.path.relpath(fp, data_path).replace("\\", "/")
                removed.append(rel)
            except Exception as e:
                warn(f"  Could not remove {fp}: {e}")
    conn.execute("DELETE FROM mods WHERE name=?", (mod_name,))
    conn.commit()
    cleanup_empty_dirs(data_path)
    return removed


def _print_action_files(label, rel_files):
    if not rel_files:
        return
    sub(f"  {label}:")
    for rf in rel_files:
        print(f"    - {rf}")


def _show_missing_details(icand, i_miss, itot, data_path):
    present_cnt = max(0, itot - len(i_miss))
    section(f"Missing files for: {icand.display_name}", C.BRIGHT_YELLOW)
    info(f"Matched {present_cnt}/{itot} expected file(s); {len(i_miss)} missing:")
    for idx, dst in enumerate(i_miss, 1):
        try:
            rel = os.path.relpath(dst, data_path).replace("\\", "/")
        except Exception:
            rel = dst
        print(f"  {idx:>3}. {rel}")


def _handle_incomplete_mods_flow(conn, data_path, incomplete_scan_items):
    """Prompts for incomplete mod selection and action (1-5), including option 5 to see what's missing."""
    if not incomplete_scan_items:
        info("No incomplete mods detected in this scan.")
        return
    while incomplete_scan_items:
        print()
        for idx, item in enumerate(incomplete_scan_items, 1):
            icand, i_present, i_miss, itot = item
            print(f"  [{idx}] {icand.display_name} ({len(i_miss)} missing of {itot})")
        sel = safe_input(
            "Select incomplete mod number (or 'all', 0 to back): ", allow_cancel=True
        ).strip()
        if sel in ("", "0"):
            return
        chosen_idx = parse_selection(sel, len(incomplete_scan_items))
        if not chosen_idx:
            err("Invalid selection.")
            continue

        print("  [1] Restore missing files   [2] Keep as is   [3] Remove present files")
        print("  [4] Skip / leave for later   [5] See what's missing")
        sub_act = safe_input("> ", allow_cancel=True).strip()

        if sub_act == "4":
            info("Left incomplete mod(s) untouched.")
            return

        if sub_act == "5":
            for ci in chosen_idx:
                icand, _, i_miss, itot = incomplete_scan_items[ci - 1]
                _show_missing_details(icand, i_miss, itot, data_path)
            pause()
            continue

        if sub_act not in ("1", "2", "3"):
            err("Choose 1, 2, 3, 4, or 5.")
            continue

        done = []
        for ci in chosen_idx:
            item = incomplete_scan_items[ci - 1]
            icand, i_present, i_miss, itot = item
            if sub_act == "1":
                before_set = {_norm_path_key(fp) for fp in i_present if os.path.isfile(fp)}
                r_cnt, verified_present = _restore_missing_from_source(
                    conn, icand.display_name, icand.path, icand.is_archive, i_miss, data_path, i_present
                )
                restored_rels = [
                    os.path.relpath(fp, data_path).replace("\\", "/")
                    for fp in verified_present
                    if _norm_path_key(fp) not in before_set
                ]
                still_missing = [dst for dst in i_miss if not os.path.exists(dst)]
                item[1][:] = verified_present
                item[2][:] = still_missing
                if not still_missing:
                    ok(
                        f"Verified '{icand.display_name}': restored {r_cnt} file(s), "
                        f"0 missing."
                    )
                    _print_action_files("Restored file(s)", restored_rels)
                    done.append(item)
                else:
                    warn(
                        f"Recheck for '{icand.display_name}': restored {r_cnt} file(s), "
                        f"{len(still_missing)} still missing."
                    )
                    _print_action_files("Restored file(s)", restored_rels)
                    still_rels = [
                        os.path.relpath(dst, data_path).replace("\\", "/")
                        for dst in still_missing
                    ]
                    _print_action_files("Still missing file(s)", still_rels)
            elif sub_act == "2":
                kept_rels = _keep_as_is_mod(conn, icand, i_present, data_path)
                ok(f"Kept '{icand.display_name}' as is ({len(kept_rels)} file(s) registered).")
                _print_action_files("Kept file(s)", kept_rels)
                done.append(item)
            elif sub_act == "3":
                removed_rels = _remove_files_list(conn, icand.display_name, i_present, data_path)
                ok(f"Removed {len(removed_rels)} file(s) for '{icand.display_name}'.")
                _print_action_files("Removed file(s)", removed_rels)
                done.append(item)
        for item in done:
            incomplete_scan_items.remove(item)
        if done:
            pause()
            return


# ======================================================================
# SCAN & REGISTER MANUALLY INSTALLED MODS (DB-BACKED)
# ======================================================================

def action_adopt(conn):
    big_header("SCAN & REGISTER MANUALLY INSTALLED MODS")
    data_path = get_data_path(conn)
    if not data_path:
        warn("No Data folder set. Go to Settings first.")
        pause()
        return

    saved_paths = get_mods_sources(conn)
    sub("Previous / default mods path(s):")
    if saved_paths:
        for p in saved_paths:
            sub(f"  - {p}")
    else:
        sub("  (none saved)", C.DIM)

    raw_paths = safe_input(
        f"\n{C.BOLD}Enter mods path(s) (comma-separated), or press Enter if same: {C.RESET}",
        allow_cancel=True,
    ).strip()

    if raw_paths:
        scan_paths = [p.strip().strip('"') for p in raw_paths.split(",") if p.strip()]
        valid_paths = [p for p in scan_paths if os.path.isdir(p)]
        if not valid_paths:
            err("None of the entered paths exist.")
            pause()
            return
    else:
        valid_paths = [p for p in saved_paths if os.path.isdir(p)]
        if not valid_paths:
            err("No valid saved mods path found. Enter a path or add one in Settings.")
            pause()
            return

    print()
    info("Checking DB records & cached archive metadata...")
    log.info("DB-backed adopt scan started: data_path=%s valid_paths=%s", data_path, valid_paths)
    candidates = _scan_mod_sources_from_paths(conn, valid_paths)
    markers = get_category_keys(conn)

    tracked_mods_by_id = {
        r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM mods")
    }
    tracked_by_dest = {}
    for r in conn.execute("SELECT mod_id, dest_path, sha256 FROM installed_files"):
        tracked_by_dest[_norm_path_key(r["dest_path"])] = (r["mod_id"], r["sha256"])
    ignored_paths = {_norm_path_key(r["path"]) for r in conn.execute("SELECT path FROM ignored_files")}

    # Rely on DB metadata for archives (no re-extraction of uncached archives here)
    source_by_name = {}
    source_by_size = {}
    cand_files_map = {}
    indexed_files_total = 0
    total_cands = max(len(candidates), 1)

    for idx, cand in enumerate(candidates, 1):
        _print_progress(int((idx / total_cands) * 50), 100, f"DB check: {cand.display_name}")
        if cand.is_archive:
            entries = get_or_index_archive_metadata(conn, cand, markers, db_only=True)
        else:
            entries = _index_folder_candidate(cand, markers)
        cand_files_map[cand.path] = entries
        for ent in entries:
            sz = ent["size"]
            if sz <= 0:
                continue
            source_by_name.setdefault(ent["file_name"], []).append(ent)
            source_by_size.setdefault(sz, []).append(ent)
        indexed_files_total += len(entries)

    data_files = []
    for root, dirs, files in os.walk(data_path):
        for fname in files:
            full = os.path.join(root, fname)
            norm_full = _norm_path_key(full)
            # Skip files already tracked in DB so already-registered files aren't re-hashed
            if norm_full in tracked_by_dest or norm_full in ignored_paths:
                continue
            data_files.append(full)

    game_root = os.path.dirname(os.path.abspath(data_path))
    if os.path.isdir(game_root):
        for fname in os.listdir(game_root):
            low = fname.lower()
            if low in SKSE_ROOT_FILES or low in SKSE_DOC_FILES:
                full_root_file = os.path.join(game_root, fname)
                nk = _norm_path_key(full_root_file)
                if os.path.isfile(full_root_file) and nk not in tracked_by_dest and nk not in ignored_paths:
                    data_files.append(full_root_file)

    tracked_hits = {}
    for mid in tracked_by_dest.values():
        mname = tracked_mods_by_id.get(mid[0], f"Mod #{mid[0]}")
        tracked_hits[mname] = tracked_hits.get(mname, 0) + 1

    detected_mods = {}
    unknown_files = []
    vanilla_skipped = 0
    vanilla_skipped_files = []
    folder_hash_cache = {}
    size_only_no_hash_match = 0

    total_df = max(len(data_files), 1)
    for idx, full in enumerate(data_files, 1):
        if idx % 50 == 0 and idx < total_df:
            _print_progress(50 + int((idx / total_df) * 50), 100, "Scanning untracked Data")

        rel = os.path.relpath(full, data_path).replace("\\", "/")
        if is_hard_vanilla(rel):
            vanilla_skipped += 1
            vanilla_skipped_files.append(rel)
            continue

        matched_cand = None
        try:
            sz = os.path.getsize(full)
        except Exception:
            sz = -1

        if sz > 0:
            rel_low = rel.lower()
            fname_low = os.path.basename(rel_low)

            name_candidates = [
                e for e in source_by_name.get(fname_low, ()) if e["size"] == sz
            ]
            if name_candidates:
                pool = sorted(
                    name_candidates,
                    key=lambda e: 0 if e["data_tail"] == rel_low else 1,
                )
            else:
                pool = source_by_size.get(sz, [])

            if pool:
                try:
                    dh = sha256_file(full)
                except Exception:
                    dh = None
                if dh:
                    for ent in pool:
                        sh = ent["sha256"]
                        if not sh and ent.get("src_disk_path"):
                            sp = ent["src_disk_path"]
                            sh = folder_hash_cache.get(sp)
                            if sh is None:
                                try:
                                    sh = sha256_file(sp)
                                except Exception:
                                    sh = ""
                                folder_hash_cache[sp] = sh
                        if sh == dh:
                            matched_cand = ent["cand"]
                            mod_bucket = detected_mods.setdefault(
                                matched_cand.path, (matched_cand, {})
                            )[1]
                            mod_bucket[_norm_path_key(full)] = (full, dh, sz)
                            break
                    if not matched_cand:
                        size_only_no_hash_match += 1

        if matched_cand:
            continue

        if is_soft_vanilla(rel):
            vanilla_skipped += 1
            vanilla_skipped_files.append(rel)
            continue

        unknown_files.append(full)

    _print_progress(100, 100, "DB scan complete")

    new_list = []
    for cand, match_map in sorted(
        detected_mods.values(), key=lambda x: x[0].display_name.lower()
    ):
        new_list.append((cand, list(match_map.values())))

    incomplete_scan_items = []
    optional_by_cand = {}
    for cand, matches in new_list:
        expected_by_norm = {}
        has_opt = False
        for ent in cand_files_map.get(cand.path, []):
            if _is_optional_path(ent["rel_path"]):
                has_opt = True
                continue
            exp_dst = _expected_dest_path(data_path, ent["rel_path"])
            expected_by_norm.setdefault(_norm_path_key(exp_dst), exp_dst)
        optional_by_cand[cand.path] = has_opt

        matched_by_norm = {_norm_path_key(m[0]): m for m in matches}
        tot = len(expected_by_norm) or len(matched_by_norm)

        if len(matched_by_norm) < tot:
            missing_dsts = [
                exp_dst
                for norm_dst, exp_dst in expected_by_norm.items()
                if norm_dst not in matched_by_norm
            ]
            present_files = [m[0] for m in matched_by_norm.values()]
            incomplete_scan_items.append([cand, present_files, missing_dsts, tot])

    incomplete_paths = {item[0].path for item in incomplete_scan_items}

    def show_results():
        clear_screen()
        text_w = max(20, term_width() - 2) - 2
        body = [
            f"{C.BRIGHT_GREEN}Tracked mods in DB: {len(tracked_hits)}{C.RESET}",
            f"{C.BRIGHT_GREEN}Newly detected mods from DB index: {len(new_list)}{C.RESET}",
        ]
        for i, (cand, matches) in enumerate(new_list, 1):
            expected_by_norm = {}
            for ent in cand_files_map.get(cand.path, []):
                if _is_optional_path(ent["rel_path"]):
                    continue
                exp_dst = _expected_dest_path(data_path, ent["rel_path"])
                expected_by_norm.setdefault(_norm_path_key(exp_dst), exp_dst)
            matched_cnt = len({_norm_path_key(m[0]) for m in matches})
            tot = len(expected_by_norm) or matched_cnt
            missing_cnt = max(0, tot - matched_cnt)
            if missing_cnt > 0:
                plain_lbl = f" {missing_cnt} missing"
                col_lbl = f" {red_highlight(f'{missing_cnt} missing')}"
            else:
                plain_lbl = f" {matched_cnt}/{tot} files matched"
                col_lbl = plain_lbl
            prefix = f" {i:>3}. "
            n_lines = wrap_lines(
                cand.display_name, width=max(16, text_w - len(prefix) - len(plain_lbl)),
                subsequent_indent=" " * len(prefix),
            ) or [cand.display_name]
            body.append(f"{prefix}{n_lines[0]}{col_lbl}")
            body.extend(n_lines[1:])
            body.extend(
                _mod_inline_notes(
                    cand, missing_cnt, candidates, optional_by_cand.get(cand.path, False)
                )
            )
        results_banner("SCAN & REGISTER MANUALLY INSTALLED MODS", body)

    show_results()

    try:
        while True:
            ready = [m for m in new_list if m[0].path not in incomplete_paths]
            if not ready and incomplete_scan_items:
                _handle_incomplete_mods_flow(conn, data_path, incomplete_scan_items)
                pause()
                left = {item[0].path for item in incomplete_scan_items}
                for cand, matches in new_list:
                    if cand.path in incomplete_paths and cand.path not in left and conn.execute(
                        "SELECT 1 FROM mods WHERE name=?", (cand.display_name,)
                    ).fetchone():
                        tracked_hits[cand.display_name] = len(matches)
                new_list = [
                    m for m in new_list
                    if m[0].path not in incomplete_paths or m[0].path in left
                ]
                show_results()
                if not incomplete_scan_items:
                    break
                continue

            print()
            if ready:
                print(" [r] Register discovered manual mods in DB")
            if incomplete_scan_items:
                print(f" [m] Manage {len(incomplete_scan_items)} incomplete mod(s) (restore/keep/remove/missing)")
            if vanilla_skipped:
                print(f" [i] View {vanilla_skipped} vanilla/DLC file(s) skipped")
            print(" [0] Back to menu")
            act = safe_input(f"{C.BOLD}> {C.RESET}", allow_cancel=True).strip().lower()
            if act in ("0", ""):
                break
            elif act == "m" and incomplete_scan_items:
                _handle_incomplete_mods_flow(conn, data_path, incomplete_scan_items)
                left = {item[0].path for item in incomplete_scan_items}
                for cand, matches in new_list:
                    if cand.path in incomplete_paths and cand.path not in left and conn.execute(
                        "SELECT 1 FROM mods WHERE name=?", (cand.display_name,)
                    ).fetchone():
                        tracked_hits[cand.display_name] = len(matches)
                new_list = [
                    m for m in new_list
                    if m[0].path not in incomplete_paths or m[0].path in left
                ]
                show_results()
            elif act == "i" and vanilla_skipped:
                big_header("VANILLA / OFFICIAL DLC FILES SKIPPED")
                for rel in sorted(vanilla_skipped_files, key=str.lower):
                    print(f"  - {rel}")
                pause()
                show_results()
            elif act == "r" and ready:
                for cand, matches in ready:
                    mid = upsert_mod(conn, cand.display_name, "", "", "", cand.path, is_fomod=0)
                    for full, dh, sz in matches:
                        record_installed_file(conn, mod_id=mid, dst_file=full, sha256_hex=dh, size=sz)
                    conn.commit()
                    tracked_hits[cand.display_name] = len(matches)
                registered = len(ready)
                log.info("Registered %d newly detected mod(s) via adopt scan.", registered)
                if any(is_skse_archive_or_folder(c.display_name, c.path) for c, _ in ready):
                    ensure_skse_ini_and_plugins(data_path)
                new_list = [m for m in new_list if m[0].path in incomplete_paths]
                show_results()
                ok(f"Registered {registered} mod(s). They now appear in Installed mods.")
                if incomplete_scan_items:
                    info(
                        f"{len(incomplete_scan_items)} incomplete mod(s) were not registered."
                    )
                    _handle_incomplete_mods_flow(conn, data_path, incomplete_scan_items)
                    pause()
                    left = {item[0].path for item in incomplete_scan_items}
                    for cand, matches in new_list:
                        if cand.path in incomplete_paths and cand.path not in left and conn.execute(
                            "SELECT 1 FROM mods WHERE name=?", (cand.display_name,)
                        ).fetchone():
                            tracked_hits[cand.display_name] = len(matches)
                    new_list = [
                        m for m in new_list
                        if m[0].path not in incomplete_paths or m[0].path in left
                    ]
                    show_results()
            else:
                err("Invalid option.")
    except OperationCancelled:
        print()
        warn("Scan / repair operation cancelled.")
        log.info("Adopt / scan operation cancelled by user.")
    pause()


# ======================================================================
# SETTINGS MENU & BUNDLE EXPORT
# ======================================================================

def _dir_size(path):
    total = 0
    for root, dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except Exception:
                pass
    return total


def _human_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def export_to_downloads(src_path, filename):
    candidates = [
        os.path.expanduser("~/storage/downloads"),
        "/storage/emulated/0/Download",
    ]
    for d in candidates:
        if os.path.isdir(d):
            try:
                dest = os.path.join(d, filename)
                shutil.copy2(src_path, dest)
                return dest
            except Exception as e:
                log.warning("Could not copy to %s: %s", d, e)
    return None


def action_export_bundle():
    big_header("EXPORT DATABASE & LOG")
    included = []
    if os.path.isfile(DB_PATH):
        included.append(("mods.db", DB_PATH))
    if os.path.isfile(LOG_PATH):
        included.append(("mod_manager.log", LOG_PATH))
    if not included:
        warn("Neither mods.db nor mod_manager.log exists yet.")
        pause()
        return

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_name = f"skyrim_mod_manager_bundle_{ts}.zip"
    tmp_zip = os.path.join(APP_DIR, zip_name)
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for arcname, src in included:
                zf.write(src, arcname=arcname)
        dest = export_to_downloads(tmp_zip, zip_name)
        if dest:
            log.info("Exported bundle (%s) to %s", [x[0] for x in included], dest)
            ok(f"Bundled {', '.join(x[0] for x in included)} into zip and copied to:")
            sub(f"  {dest}", C.BRIGHT_CYAN)
        else:
            err("Could not find your Download folder.")
            info("Run this once, then try again: termux-setup-storage")
    except OperationCancelled:
        warn("Bundle export cancelled.")
        log.info("Bundle export cancelled by user.")
    except Exception as e:
        log.error("Bundle export failed: %s", traceback.format_exc())
        err(f"Could not create bundle: {e}")
    finally:
        if os.path.isfile(tmp_zip):
            try:
                os.remove(tmp_zip)
            except Exception:
                pass
    pause()


def action_storage(conn):
    while True:
        big_header("STORAGE & DATABASE")
        cache_size = _dir_size(CACHE_DIR) if os.path.isdir(CACHE_DIR) else 0
        n_cached = (
            len([d for d in os.listdir(CACHE_DIR) if os.path.isdir(os.path.join(CACHE_DIR, d))])
            if os.path.isdir(CACHE_DIR) else 0
        )
        n_indexed_arcs = conn.execute("SELECT COUNT(*) c FROM archive_metadata_cache").fetchone()["c"]
        n_indexed_entries = conn.execute("SELECT COUNT(*) c FROM archive_entry_cache").fetchone()["c"]
        db_size = os.path.getsize(DB_PATH) if os.path.isfile(DB_PATH) else 0
        sub(f"Extraction cache: {_human_size(cache_size)} ({n_cached} mod(s) extracted)")
        sub(f"Indexed archives in DB: {n_indexed_arcs} archive(s), {n_indexed_entries} file entries")
        sub(f"Database: {_human_size(db_size)}")
        print()
        print(" [1] Clear extraction cache (safe - re-extracts next time needed)")
        print(" [2] Reset database (remove ALL tracked mod records - files in Data stay)")
        print(" [0] Back")
        c = safe_input(f"{C.BOLD}> {C.RESET}", allow_cancel=True).strip()
        if c == "1":
            if cache_size and safe_input(
                f"Type 'yes' to delete {_human_size(cache_size)} of cached extracts: ",
                allow_cancel=True,
            ).strip().lower() == "yes":
                shutil.rmtree(CACHE_DIR, ignore_errors=True)
                os.makedirs(CACHE_DIR, exist_ok=True)
                log.info("Manually cleared extraction cache.")
                ok("Cache cleared.")
            elif not cache_size:
                info("Cache is already empty.")
        elif c == "2":
            if safe_input(
                f"{C.BRIGHT_RED}Type 'yes' to permanently erase ALL tracked mod records "
                f"(files already in Data are NOT deleted): {C.RESET}",
                allow_cancel=True,
            ).strip().lower() == "yes":
                conn.execute("DELETE FROM mods")
                conn.execute("DELETE FROM installed_files")
                conn.commit()
                log.info("Reset mods & installed_files tables.")
                ok("Database reset. Your mod files in Data were not touched.")
        elif c in ("0", ""):
            return
        else:
            err("Unknown option.")


def reset_log_file():
    try:
        with open(LOG_PATH, "w", encoding="utf-8"):
            pass
        return True
    except OSError as exc:
        err(f"Could not reset log file: {exc}")
        return False


def _normalise_folder_path(raw):
    if not raw.strip():
        return None, "No path was entered."
    path = os.path.abspath(os.path.expanduser(raw.strip().strip('"').strip("'")))
    if not os.path.exists(path):
        return None, "That path does not exist. Check the spelling and try again."
    if not os.path.isdir(path):
        return None, "That path is a file, not a folder. Enter a folder path."
    if not os.access(path, os.R_OK | os.X_OK):
        return None, "Python cannot read this folder. Check Android storage permission."
    return path, None


def _print_path_table(title, rows):
    width = max(28, min(100, shutil.get_terminal_size((68, 24)).columns - 2))
    label_width = min(13, max(7, width // 4))
    path_width = max(12, width - label_width - 7)
    top = f"┌─ {title} " + "─" * max(0, width - len(title) - 5) + "┐"
    print(f"{C.BRIGHT_CYAN}{top}{C.RESET}")
    print(f"{C.CYAN}│ {'TYPE':<{label_width}} │ {'PATH':<{path_width}} │{C.RESET}")
    print(f"{C.CYAN}├{'─' * (label_width + 2)}┼{'─' * (path_width + 2)}┤{C.RESET}")
    if not rows:
        rows = [("—", "(not set)")]
    for label, path in rows:
        wrapped = textwrap.wrap(str(path), width=path_width, break_long_words=True,
                                 break_on_hyphens=False) or [""]
        for index, part in enumerate(wrapped):
            shown_label = label if index == 0 else ""
            print(f"│ {shown_label:<{label_width}} │ {part:<{path_width}} │")
    print(f"{C.BRIGHT_CYAN}└{'─' * (label_width + 2)}┴{'─' * (path_width + 2)}┘{C.RESET}")


# ======================================================================
# DATABASE IMPORT / EXPORT COMPARISON
# ======================================================================

DB_TABLE_KEYS = {
    "settings": ("key",),
    "mods": ("name",),
    "installed_files": ("dest_path",),
    "category_map": ("folder_name",),
    "archive_peek_cache": ("path",),
    "archive_metadata_cache": ("archive_sha256",),
    "archive_path_index": ("path",),
    "archive_entry_cache": ("archive_sha256", "rel_path"),
    "ignored_files": ("path",),
}

DB_TABLE_GROUPS = {
    "Settings": ("settings",),
    "Mods and installed files": ("mods", "installed_files"),
    "Categories and ignored files": ("category_map", "ignored_files"),
    "Archive index and cache": (
        "archive_peek_cache", "archive_metadata_cache",
        "archive_path_index", "archive_entry_cache",
    ),
}


def _open_readonly_database(path):
    uri = "file:" + os.path.abspath(path).replace("\\", "/") + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _validate_import_database(source_path):
    required = {
        "settings": {"key", "value"},
        "mods": {"id", "name", "version", "author", "website", "source_path", "is_fomod", "install_date"},
        "installed_files": {"id", "mod_id", "dest_path", "sha256", "size"},
        "category_map": {"folder_name", "dest_subpath"},
        "archive_peek_cache": {"path", "mtime", "size", "is_fomod"},
        "archive_metadata_cache": {"archive_sha256", "last_path", "archive_name", "mtime", "size",
                                   "file_count", "folder_count", "mod_file_count", "is_fomod", "updated_at"},
        "archive_path_index": {"path", "mtime", "size", "archive_sha256"},
        "archive_entry_cache": {"id", "archive_sha256", "rel_path", "data_tail", "file_name",
                                "size", "sha256", "is_mod_file"},
        "ignored_files": {"path"},
    }
    check = _open_readonly_database(source_path)
    try:
        integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"Database integrity check failed: {integrity}")
        for table, expected in required.items():
            exists = check.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not exists:
                raise ValueError(f"Missing required table: {table}")
            actual = {row[1] for row in check.execute(f'PRAGMA table_info("{table}")')}
            missing = expected - actual
            if missing:
                raise ValueError(f"Table '{table}' is missing columns: {', '.join(sorted(missing))}")
    finally:
        check.close()


def _table_rows(db, table):
    db.row_factory = sqlite3.Row
    return [dict(row) for row in db.execute(f'SELECT * FROM "{table}"')]


def _record_key(row, fields):
    return tuple(row.get(field) for field in fields)


def _database_comparison(current_db, incoming_db):
    report = {}

    def normalized_rows(db, table):
        rows = _table_rows(db, table)
        mod_names = {}
        if table == "installed_files":
            mod_names = {
                row["id"]: row["name"]
                for row in _table_rows(db, "mods")
            }
        normalized = {}
        for row in rows:
            row = dict(row)
            row.pop("id", None)
            if table == "installed_files":
                row["mod_name"] = mod_names.get(row.pop("mod_id", None), "(missing mod)")
            normalized[_record_key(row, DB_TABLE_KEYS[table])] = row
        return normalized

    for table, key_fields in DB_TABLE_KEYS.items():
        current_rows = normalized_rows(current_db, table)
        incoming_rows = normalized_rows(incoming_db, table)
        common = current_rows.keys() & incoming_rows.keys()
        same = sum(current_rows[k] == incoming_rows[k] for k in common)
        changed = len(common) - same
        report[table] = {
            "current": len(current_rows),
            "incoming": len(incoming_rows),
            "same": same,
            "changed": changed,
            "only_current": len(current_rows.keys() - incoming_rows.keys()),
            "only_incoming": len(incoming_rows.keys() - current_rows.keys()),
            "current_rows": current_rows,
            "incoming_rows": incoming_rows,
        }
    return report


def _color_status(status):
    return {
        "SAME": C.BRIGHT_GREEN,
        "DIFF": C.BRIGHT_YELLOW,
        "LOCAL": C.BRIGHT_RED,
        "NEW": C.BRIGHT_CYAN,
        "INFO": C.CYAN,
    }.get(status, C.RESET)


def _print_wrapped_cell(value, width):
    value = "(empty)" if value is None else str(value)
    return textwrap.wrap(value, width=max(8, width), break_long_words=True,
                         break_on_hyphens=False) or [""]


def _show_database_comparison(report):
    big_header("DATABASE COMPARISON")
    sub("Green = same | Yellow = changed | Red = only in current | Cyan = only in imported", C.DIM)
    rows = []
    for table, item in report.items():
        status = "SAME" if not (item["changed"] or item["only_current"] or item["only_incoming"]) else "DIFF"
        rows.append((table, item["same"], item["changed"], item["only_current"], item["only_incoming"]))
        print(f"{_color_status(status)}{table}: {item['same']} same, {item['changed']} changed, "
              f"{item['only_current']} local-only, {item['only_incoming']} imported-only{C.RESET}")
    print()
    widths = (25, 6, 6, 7, 9)
    print("+" + "+".join("-" * (w + 2) for w in widths) + "+")
    print("|" + "|".join(" " + h.ljust(w) + " " for h, w in zip(
        ("Table", "Same", "Diff", "Local", "Incoming"), widths
    )) + "|")
    print("+" + "+".join("-" * (w + 2) for w in widths) + "+")
    for row in rows:
        item = report[row[0]]
        status = "SAME" if not (item["changed"] or item["only_current"] or item["only_incoming"]) else "DIFF"
        color = _color_status(status)
        print(color + "|" + "|".join(
            " " + str(value)[:width].ljust(width) + " "
            for value, width in zip(row, widths)
        ) + "|" + C.RESET)
    print("+" + "+".join("-" * (w + 2) for w in widths) + "+")
    totals = {
        key: sum(item[key] for item in report.values())
        for key in ("same", "changed", "only_current", "only_incoming")
    }
    sub(f"TOTAL  Same: {totals['same']} | Changed: {totals['changed']} | "
        f"Local only: {totals['only_current']} | Imported only: {totals['only_incoming']}", C.BRIGHT_CYAN)


def _show_database_differences(report):
    while True:
        big_header("DATABASE DIFFERENCES")
        tables = list(DB_TABLE_KEYS)
        for i, table in enumerate(tables, 1):
            item = report[table]
            print(f" [{i}] {table}  (+{item['only_incoming']} new, "
                  f"~{item['changed']} changed, -{item['only_current']} local-only)")
        print(" [0] Back")
        raw = safe_input("> ", allow_cancel=True).strip()
        if raw in ("", "0"):
            return
        if not raw.isdigit() or not 1 <= int(raw) <= len(tables):
            err("Invalid selection.")
            continue
        table = tables[int(raw) - 1]
        item = report[table]
        big_header(f"DETAILS: {table}")
        current = item["current_rows"]
        incoming = item["incoming_rows"]
        all_keys = list(dict.fromkeys(list(current) + list(incoming)))
        shown = 0
        for key in all_keys:
            old, new = current.get(key), incoming.get(key)
            if old is not None and new is not None and old == new:
                continue
            shown += 1
            if old is None:
                status, color = "ONLY IMPORTED", C.BRIGHT_CYAN
            elif new is None:
                status, color = "ONLY CURRENT", C.BRIGHT_RED
            else:
                status, color = "CHANGED", C.BRIGHT_YELLOW
            print(f"\n{color}[{status}] Key: {key}{C.RESET}")
            if old is None:
                print("  Current: (missing)")
            if new is None:
                print("  Imported: (missing)")
            if old is not None and new is not None:
                for column in sorted(set(old) | set(new)):
                    if old.get(column) != new.get(column):
                        print(f"  {column}:")
                        for line in _print_wrapped_cell("Current: " + str(old.get(column)), 68):
                            print("    " + line)
                        for line in _print_wrapped_cell("Imported: " + str(new.get(column)), 68):
                            print("    " + line)
            elif old is None:
                for column, value in new.items():
                    for line in _print_wrapped_cell(f"{column}: {value}", 68):
                        print("  " + line)
            else:
                for column, value in old.items():
                    for line in _print_wrapped_cell(f"{column}: {value}", 68):
                        print("  " + line)
        if not shown:
            info("All records in this table are identical.")
        pause()


def _make_database_backup(conn):
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = os.path.join(BACKUP_DIR, f"before_database_import_{timestamp}.db")
    os.makedirs(BACKUP_DIR, exist_ok=True)
    backup = sqlite3.connect(backup_path)
    try:
        conn.backup(backup)
    finally:
        backup.close()
    return backup_path


def _merge_database_tables(conn, incoming_db, selected_tables, update_conflicts):
    incoming_mod_ids = {}
    local_mod_ids = {
        row["name"]: row["id"]
        for row in conn.execute("SELECT id, name FROM mods")
    }
    if "mods" in selected_tables:
        for row in _table_rows(incoming_db, "mods"):
            name = row["name"]
            existing_id = local_mod_ids.get(name)
            if existing_id is None:
                columns = [c for c in row if c != "id"]
                conn.execute(
                    f'INSERT INTO mods ({", ".join(chr(34)+c+chr(34) for c in columns)}) '
                    f'VALUES ({", ".join("?" for _ in columns)})',
                    [row[c] for c in columns]
                )
                existing_id = conn.execute("SELECT id FROM mods WHERE name=?", (name,)).fetchone()[0]
                local_mod_ids[name] = existing_id
            elif update_conflicts:
                columns = [c for c in row if c not in ("id", "name")]
                if columns:
                    conn.execute(
                        "UPDATE mods SET " + ", ".join(f'"{c}"=?' for c in columns) + " WHERE name=?",
                        [row[c] for c in columns] + [name]
                    )
            incoming_mod_ids[row["id"]] = existing_id
    else:
        imported_names = {
            row["id"]: row["name"] for row in _table_rows(incoming_db, "mods")
        }
        incoming_mod_ids = {
            old_id: local_mod_ids[name]
            for old_id, name in imported_names.items() if name in local_mod_ids
        }

    inserted = updated = skipped = 0
    for table in selected_tables:
        if table == "mods":
            continue
        for row in _table_rows(incoming_db, table):
            row = dict(row)
            if table == "installed_files":
                mapped_id = incoming_mod_ids.get(row["mod_id"])
                if mapped_id is None:
                    skipped += 1
                    continue
                row["mod_id"] = mapped_id
            key_fields = DB_TABLE_KEYS[table]
            key = _record_key(row, key_fields)
            where = " AND ".join(f'"{c}" IS ?' for c in key_fields)
            existing = conn.execute(
                f'SELECT * FROM "{table}" WHERE {where}', key
            ).fetchone()
            if existing:
                if update_conflicts:
                    columns = [c for c in row if c not in key_fields and c != "id"]
                    if columns:
                        conn.execute(
                            f'UPDATE "{table}" SET ' +
                            ", ".join(f'"{c}"=?' for c in columns) +
                            f' WHERE {where}',
                            [row[c] for c in columns] + list(key)
                        )
                        updated += 1
                else:
                    skipped += 1
            else:
                columns = [c for c in row if c != "id"]
                try:
                    conn.execute(
                        f'INSERT INTO "{table}" (' +
                        ", ".join(f'"{c}"' for c in columns) + ') VALUES (' +
                        ", ".join("?" for _ in columns) + ')',
                        [row[c] for c in columns]
                    )
                    inserted += 1
                except sqlite3.IntegrityError:
                    skipped += 1
    return inserted, updated, skipped


def _replace_database_contents(conn, incoming_db):
    table_order = [
        "settings", "mods", "installed_files", "category_map",
        "archive_peek_cache", "archive_metadata_cache", "archive_path_index",
        "archive_entry_cache", "ignored_files",
    ]
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        for table in reversed(table_order):
            conn.execute(f'DELETE FROM main."{table}"')
        for table in table_order:
            columns = [row[1] for row in conn.execute(f'PRAGMA main.table_info("{table}")')]
            names = ", ".join(f'"{name}"' for name in columns)
            conn.execute(
                f'INSERT INTO main."{table}" ({names}) SELECT {names} FROM import_db."{table}"'
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def action_import_database(conn):
    big_header("DATABASE TOOLS")
    incoming_db = None
    try:
        while True:
            raw = safe_input(
                "Full path to the other database file (or 0 to cancel): ", allow_cancel=True
            ).strip().strip('"')
            if raw in ("0", ""):
                info("No file selected.")
                return
            source_path = os.path.abspath(os.path.expanduser(raw))
            if not os.path.isfile(source_path):
                err("Database file not found.")
                continue
            try:
                if os.path.samefile(source_path, DB_PATH):
                    warn("This is already the active database file.")
                    continue
            except OSError:
                pass
            break

        _validate_import_database(source_path)
        incoming_db = _open_readonly_database(source_path)
        report = _database_comparison(conn, incoming_db)
        _show_database_comparison(report)

        while True:
            print("\n [1] View detailed differences")
            print(" [2] Safe merge - add missing records only")
            print(" [3] Merge and update conflicts from imported DB")
            print(" [4] Select sections to merge/update")
            print(" [5] Import settings only")
            print(" [6] Replace the complete active database")
            print(" [0] Cancel / back")
            choice = safe_input("> ", allow_cancel=True).strip()
            if choice == "1":
                _show_database_differences(report)
            elif choice in ("2", "3", "4", "5", "6"):
                update_conflicts = choice in ("3", "4")
                if choice == "2":
                    selected_tables = list(DB_TABLE_KEYS)
                elif choice == "3":
                    selected_tables = list(DB_TABLE_KEYS)
                elif choice == "5":
                    selected_tables = ["settings"]
                elif choice == "4":
                    group_names = list(DB_TABLE_GROUPS)
                    print("\nChoose sections. Enter numbers separated by commas:")
                    for i, name in enumerate(group_names, 1):
                        print(f" [{i}] {name}")
                    raw_groups = safe_input("Sections: ", allow_cancel=True).strip()
                    try:
                        selected_groups = {
                            int(part.strip()) for part in raw_groups.split(",") if part.strip()
                        }
                        if not selected_groups or any(
                            n < 1 or n > len(group_names) for n in selected_groups
                        ):
                            raise ValueError
                    except ValueError:
                        err("Invalid section selection.")
                        continue
                    selected_tables = []
                    for n in sorted(selected_groups):
                        selected_tables.extend(DB_TABLE_GROUPS[group_names[n - 1]])
                else:
                    selected_tables = list(DB_TABLE_KEYS)

                action_label = (
                    "replace the complete database" if choice == "6"
                    else "merge selected database records"
                )
                if safe_input(
                    f"Continue and {action_label}? Type yes: ", allow_cancel=True
                ).strip().lower() != "yes":
                    info("Operation cancelled.")
                    continue

                backup_path = _make_database_backup(conn)
                try:
                    if choice == "6":
                        conn.execute("ATTACH DATABASE ? AS import_db", (source_path,))
                        try:
                            _replace_database_contents(conn, incoming_db)
                        finally:
                            conn.execute("DETACH DATABASE import_db")
                        ok("Complete database replacement finished.")
                    else:
                        conn.execute("BEGIN IMMEDIATE")
                        inserted, updated, skipped = _merge_database_tables(
                            conn, incoming_db, selected_tables, update_conflicts
                        )
                        conn.commit()
                        ok(f"Merge finished: {inserted} added, {updated} updated, {skipped} kept/skipped.")
                    info("Backup saved: " + backup_path)
                    log.info("Database import from %s; mode=%s", source_path, choice)
                except Exception:
                    conn.rollback()
                    raise
                return
            elif choice in ("0", ""):
                return
            else:
                err("Unknown option.")
    except OperationCancelled:
        print()
        warn("Database import cancelled.")
        log.info("Database import operation cancelled by user.")
    except (sqlite3.Error, OSError, ValueError) as exc:
        err(f"Database operation failed: {exc}")
        log.exception("Database operation failed")
    finally:
        if incoming_db is not None:
            incoming_db.close()


def action_reset_log():
    big_header("RESET LOG FILE")
    if not os.path.exists(LOG_PATH):
        info("Log file does not exist. It is already empty.")
        return
    if safe_input("Type yes to remove the log file: ", allow_cancel=True).strip().lower() != "yes":
        info("Log reset cancelled.")
        return
    if reset_log_file():
        ok("Log file removed. A new log will be created when the script writes to it.")


def action_settings(conn):
    while True:
        big_header("SETTINGS")
        srcs = get_mods_sources(conn)
        _print_path_table("FOLDER PATHS", [
            ("DATA", get_data_path(conn) or "(not set)"),
            *[(f"MOD {i}", path) for i, path in enumerate(srcs, 1)]
        ])
        print()
        print(" [1] Change Data folder")
        print(" [2] Add a mods folder")
        print(" [3] Remove a mods folder")
        print(" [4] Storage & database (cache size, cleanup, reset)")
        print(" [5] Export DB & log bundle (.zip) to Download")
        print(" [6] Import / update database from another DB file")
        print(" [7] Reset log file")
        print(" [0] Back")
        choice = safe_input(f"{C.BOLD}> {C.RESET}", allow_cancel=True).strip()

        if choice == "1":
            while True:
                raw = safe_input("New Data folder path (or 0 to cancel): ", allow_cancel=True)
                if raw.strip() in ("0", ""):
                    info("No changes made. Tip: paste the full folder path.")
                    break
                path, problem = _normalise_folder_path(raw)
                if problem:
                    err(problem)
                    info("Example: /storage/emulated/0/Winlator/Games/Skyrim/Data")
                    continue
                set_setting(conn, "data_path", path)
                ok("Data folder updated.")
                break

        elif choice == "2":
            while True:
                raw = safe_input("Mods folder path (or 0 to cancel): ", allow_cancel=True)
                if raw.strip() in ("0", ""):
                    info("No folder added. Tip: enter the folder that contains your mod archives.")
                    break
                path, problem = _normalise_folder_path(raw)
                if problem:
                    err(problem)
                    info("Example: /storage/emulated/0/Download/Skyrim Mods")
                    continue
                if path in get_mods_sources(conn):
                    warn("This mods folder is already in the list.")
                    continue
                add_mods_source(conn, path)
                ok("Mods folder added.")
                break

        elif choice == "3":
            srcs = get_mods_sources(conn)
            if not srcs:
                warn("There are no mods folders to remove.")
                info("Use option 2 first to add a folder.")
            else:
                print()
                _print_path_table("SELECT FOLDER TO REMOVE", [
                    (str(i), path) for i, path in enumerate(srcs, 1)
                ])
                while True:
                    raw = safe_input("Folder number (or 0 to cancel): ", allow_cancel=True).strip()
                    if raw in ("0", ""):
                        info("Removal cancelled.")
                        break
                    elif raw.isdigit() and 1 <= int(raw) <= len(srcs):
                        remove_mods_source(conn, srcs[int(raw) - 1])
                        ok("Mods folder removed.")
                        break
                    else:
                        err("Invalid folder number.")
                        info(f"Enter a number from 1 to {len(srcs)}, or 0 to cancel.")
                        continue

        elif choice == "4":
            action_storage(conn)
        elif choice == "5":
            action_export_bundle()
        elif choice == "6":
            action_import_database(conn)
        elif choice == "7":
            action_reset_log()
        elif choice in ("0", ""):
            return
        else:
            err("Unknown option.")
            info("Choose one of the numbers shown above (0-7).")


def action_view_log():
    big_header("LOG (last 30 lines)")
    if not os.path.isfile(LOG_PATH):
        warn("No log yet.")
        pause()
        return
    with open(LOG_PATH, "r", errors="replace") as f:
        lines = f.readlines()[-30:]
    for l in lines:
        print(l.rstrip())
    sub(f"\nFull log: {LOG_PATH}")
    choice = safe_input(
        f"\n{C.BOLD}[c] Copy full log to your Download folder, "
        f"or Enter to go back: {C.RESET}",
        allow_cancel=True,
    ).strip().lower()
    if choice == "c":
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = export_to_downloads(LOG_PATH, f"skyrim_mod_manager_log_{ts}.txt")
        if dest:
            ok(f"Copied to: {dest}")
        else:
            err("Could not find your Download folder.")
            info("Run this once, then try again: termux-setup-storage")
    pause()


# ======================================================================
# MAIN MENU
# ======================================================================

def main():
    db_init()
    conn = db_connect()
    try:
        ensure_setup(conn)
        while True:
            clear_screen()
            big_header("SKYRIM LE MOD MANAGER  v13")
            sub(f"Data folder: {get_data_path(conn)}", C.DIM)
            print()
            print(f" {C.BOLD}[1]{C.RESET} Install mods")
            print(f" {C.BOLD}[2]{C.RESET} Installed mods")
            print(f" {C.BOLD}[3]{C.RESET} Install mod directly")
            print(f" {C.BOLD}[4]{C.RESET} Settings")
            print(f" {C.BOLD}[5]{C.RESET} View log file")
            print(f" {C.BOLD}[6]{C.RESET} scan & register manually installed mods (for easy uninstall)")
            print(f" {C.BOLD}[0]{C.RESET} Exit")
            choice = safe_input(f"\n{C.BOLD}Select: {C.RESET}").strip()
            try:
                if choice == "1":
                    action_install(conn)
                elif choice == "2":
                    action_installed_mods(conn)
                elif choice == "3":
                    action_install_direct(conn)
                elif choice == "4":
                    action_settings(conn)
                elif choice == "5":
                    action_view_log()
                elif choice == "6":
                    action_adopt(conn)
                elif choice == "0":
                    print("Bye!")
                    break
                else:
                    err("Unknown option.")
                    pause()
            except OperationCancelled:
                print()
                warn("Operation cancelled.")
                log.info("Main-level operation cancelled by user.")
            except KeyboardInterrupt:
                print()
                warn("Cancelled.")
                log.info("Operation interrupted via KeyboardInterrupt.")
            except Exception:
                log.error("Unhandled error: %s", traceback.format_exc())
                err("Something went wrong. Details were saved to the log file.")
                err(f"Log: {LOG_PATH}")
                pause()
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nBye!")