"""Installed application index and fuzzy lookup."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz, process, utils

log = logging.getLogger(__name__)

# Optional Windows registry access
try:
    import winreg  # type: ignore
except Exception:  # pragma: no cover - non-Windows
    winreg = None  # type: ignore

# Optional shortcut resolution
try:
    import pythoncom  # type: ignore
    from win32com.client import Dispatch  # type: ignore

    _HAS_PYWIN32 = True
except Exception:  # pragma: no cover
    pythoncom = None  # type: ignore
    Dispatch = None  # type: ignore
    _HAS_PYWIN32 = False


_SKIP_TOKENS = ("uninstall", "setup", "crash", "update", "installer", "readme", "help")


def _should_skip(name: str) -> bool:
    lower = name.lower()
    return any(tok in lower for tok in _SKIP_TOKENS)


def _normalize_key(name: str) -> str:
    """Normalization key for deduplication."""
    return " ".join(name.lower().split())


def _phonetic(text: str) -> str:
    # tiny offline phonetic key (soundex-like) for fuzzy rescue
    t = __import__("re").sub(r"[^a-z0-9]+", "", (text or "").lower())
    if not t:
        return ""
    first = t[0]
    trans = str.maketrans("bfpvcgjkqsxzdtlmnr", "111122222222334556")
    digits = []
    last = ""
    for ch in t[1:]:
        d = ch.translate(trans)
        d = d if d.isdigit() else ""
        if d and d != last:
            digits.append(d)
        if d:
            last = d
    return (first + "".join(digits) + "000")[:4]


def _resolve_lnk(path: str) -> str | None:
    """Resolve a .lnk shortcut target using pywin32 if available."""
    if not _HAS_PYWIN32:
        return None
    initialized = False
    try:
        try:
            pythoncom.CoInitialize()
            initialized = True
        except Exception:
            # Already initialized on this thread (or COM unavailable).
            initialized = False
        shell = Dispatch("WScript.Shell")
        shortcut = shell.CreateShortCut(path)
        target = shortcut.Targetpath
        # Release COM refs before uninitializing.
        shortcut = None
        shell = None
        if target and os.path.exists(target):
            return str(target)
    except Exception as exc:
        log.debug("Failed to resolve shortcut %s: %s", path, exc)
    finally:
        if initialized:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
    return None


def _start_menu_dirs() -> list[Path]:
    dirs: list[Path] = []
    for env in ("ProgramData", "APPDATA"):
        base = os.environ.get(env)
        if not base:
            continue
        p = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        if p.exists():
            dirs.append(p)
    return dirs


def _scan_start_menu() -> list[dict[str, Any]]:
    apps: list[dict[str, Any]] = []
    for root in _start_menu_dirs():
        try:
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                if path.suffix.lower() not in (".lnk", ".exe"):
                    continue
                name = path.stem.strip()
                if not name or _should_skip(name):
                    continue
                launch_path = str(path)
                target = None
                if path.suffix.lower() == ".lnk":
                    target = _resolve_lnk(launch_path)
                apps.append(
                    {
                        "name": name,
                        "path": launch_path,
                        "target": target,
                        "source": "start_menu",
                    }
                )
        except Exception as exc:
            log.warning("Start Menu scan failed for %s: %s", root, exc)
    return apps


def _scan_start_apps() -> list[dict[str, Any]]:
    """UWP/Store apps via PowerShell Get-StartApps."""
    apps: list[dict[str, Any]] = []
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0 or not r.stdout.strip():
            return apps
        data = json.loads(r.stdout)
        if isinstance(data, dict):
            data = [data]
        for item in data if isinstance(data, list) else []:
            name = str((item or {}).get("Name") or "").strip()
            appid = str((item or {}).get("AppID") or "").strip()
            if name and appid and not _should_skip(name):
                apps.append({"name": name, "path": f"shell:AppsFolder\\\\{appid}", "target": appid, "source": "start_apps"})
    except Exception as exc:
        log.debug("Get-StartApps scan failed: %s", exc)
    return apps


def _scan_registry_app_paths() -> list[dict[str, Any]]:
    apps: list[dict[str, Any]] = []
    if winreg is None:
        return apps
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, "HKLM"),
        (winreg.HKEY_CURRENT_USER, "HKCU"),
    ]
    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for root, root_name in roots:
        try:
            with winreg.OpenKey(root, subkey) as key:
                try:
                    count = winreg.QueryInfoKey(key)[0]
                except Exception:
                    count = 0
                for i in range(count):
                    try:
                        app_key_name = winreg.EnumKey(key, i)
                    except OSError:
                        continue
                    if not app_key_name.lower().endswith(".exe"):
                        continue
                    display = app_key_name[:-4].strip()
                    if not display or _should_skip(display):
                        continue
                    exe_path = None
                    try:
                        with winreg.OpenKey(key, app_key_name) as app_key:
                            # Default value is often the full path
                            try:
                                value, _ = winreg.QueryValueEx(app_key, "")
                                if value:
                                    exe_path = str(value).strip().strip('"')
                            except OSError:
                                exe_path = None
                            # Some entries put path in "Path" or have no default
                            if not exe_path:
                                try:
                                    value, _ = winreg.QueryValueEx(app_key, "Path")
                                    if value:
                                        candidate = Path(str(value).strip().strip('"')) / app_key_name
                                        exe_path = str(candidate)
                                except OSError:
                                    pass
                    except OSError:
                        continue
                    if not exe_path:
                        continue
                    # Expand env vars
                    exe_path = os.path.expandvars(exe_path)
                    if not os.path.exists(exe_path):
                        # Still keep it? better skip missing
                        continue
                    apps.append(
                        {
                            "name": display,
                            "path": exe_path,
                            "target": exe_path,
                            "source": f"registry:{root_name}",
                        }
                    )
        except OSError:
            continue
        except Exception as exc:
            log.warning("Registry scan failed for %s: %s", root_name, exc)
    return apps


def _dedupe(apps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    # Prefer start_menu entries (nicer names/shortcuts) over registry when dup
    priority = {"start_menu": 2, "registry:HKCU": 1, "registry:HKLM": 1}
    for app in apps:
        key = _normalize_key(app["name"])
        if not key:
            continue
        existing = seen.get(key)
        if existing is None:
            seen[key] = app
            continue
        if priority.get(app.get("source", ""), 0) > priority.get(existing.get("source", ""), 0):
            seen[key] = app
    # stable sort by name
    return sorted(seen.values(), key=lambda a: a["name"].lower())


class AppIndex:
    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = config or {}
        self._apps: list[dict[str, Any]] = []
        self._by_key: dict[str, dict[str, Any]] = {}
        self.usage: dict[str, int] = {}
        self._load_usage()
        self.refresh()

    @property
    def apps(self) -> list[dict[str, Any]]:
        return list(self._apps)

    def refresh(self, force: bool = False) -> None:
        cache = self._cache_path()
        cached = None if force else self._load_cache(cache)
        if cached is not None:
            self._apps = cached
            self._by_key = {_normalize_key(a["name"]): a for a in self._apps}
            log.info("Loaded %d applications from cache", len(self._apps))
            return
        apps = []
        apps.extend(_scan_start_menu())
        apps.extend(_scan_start_apps())
        apps.extend(_scan_registry_app_paths())
        self._apps = _dedupe(apps)
        self._by_key = {_normalize_key(a["name"]): a for a in self._apps}
        self._save_cache(cache)
        log.info("Indexed %d applications", len(self._apps))

    def _cache_path(self) -> Path | None:
        p = self.config.get("_config_path")
        if not p:
            return None
        return Path(str(p)).with_name("apps_cache.json")

    def _load_cache(self, path: Path | None) -> list[dict[str, Any]] | None:
        if not path or not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            ts = float((data or {}).get("ts") or 0)
            ttl = float(self.config.get("index_cache_seconds", 3600))
            if ttl > 0 and (time.time() - ts) > ttl:
                return None
            apps = data.get("apps")
            if isinstance(apps, list):
                return [a for a in apps if isinstance(a, dict) and a.get("name") and a.get("path")]
        except Exception:
            return None
        return None

    def _save_cache(self, path: Path | None) -> None:
        if not path:
            return
        try:
            path.write_text(json.dumps({"ts": time.time(), "apps": self._apps}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            log.debug("Could not save app cache", exc_info=True)

    def _usage_path(self) -> Path | None:
        p = self.config.get("_config_path")
        return Path(str(p)).with_name("usage.json") if p else None

    def _load_usage(self) -> None:
        p = self._usage_path()
        if not p or not p.exists():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.usage = {str(k): int(v) for k, v in data.items() if str(k)}
        except Exception:
            self.usage = {}

    def bump_usage(self, name: str) -> None:
        key = _normalize_key(name)
        if not key:
            return
        self.usage[key] = int(self.usage.get(key, 0)) + 1
        p = self._usage_path()
        if p:
            try:
                p.write_text(json.dumps(self.usage, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

    def _alias_lookup(self, spoken: str) -> dict[str, Any] | None:
        aliases = self.config.get("app_aliases") or {}
        if not isinstance(aliases, dict):
            return None
        spoken_key = _normalize_key(spoken)

        # Exact alias key match wins (normalized).
        for alias, target_name in aliases.items():
            if _normalize_key(str(alias)) == spoken_key:
                return self._resolve_alias_target(str(target_name), alias_key=str(alias))

        # Fuzzy match against alias keys as a convenience (e.g. "krom" -> "chrome").
        best: tuple[float, str, str] | None = None
        for alias, target_name in aliases.items():
            alias_norm = str(alias)
            score = max(
                float(fuzz.WRatio(spoken, alias_norm, processor=utils.default_process)),
                float(fuzz.ratio(spoken, alias_norm, processor=utils.default_process)),
            )
            if best is None or score > best[0]:
                best = (score, str(target_name), str(alias))
        if best and best[0] >= 65:
            resolved = self._resolve_alias_target(best[1], alias_key=best[2])
            if resolved:
                return resolved
        return None

    def _resolve_alias_target(self, target_name: str, alias_key: str | None = None) -> dict[str, Any] | None:
        target_key = _normalize_key(target_name)
        app = self._by_key.get(target_key)
        if app:
            return app
        # Allow alias to point directly to a path/exe.
        if os.path.exists(target_name):
            return {"name": Path(target_name).stem, "path": target_name, "target": target_name, "source": "alias"}
        found, score = self._fuzzy_find(target_name, threshold=85)
        if found:
            return found
        # Alias explicitly configured but target not indexed on this machine.
        if alias_key:
            return {
                "name": target_name,
                "path": "",
                "target": None,
                "source": "alias",
                "alias": alias_key,
                "missing": True,
            }
        return None

    def _fuzzy_find(self, spoken: str, threshold: int = 55) -> tuple[dict[str, Any] | None, float]:
        if not spoken or not self._apps:
            return None, 0
        choices = {i: app["name"] for i, app in enumerate(self._apps)}
        match = process.extractOne(spoken, choices, scorer=fuzz.WRatio, processor=utils.default_process, score_cutoff=threshold)
        if not match:
            return None, 0
        _value, score, key = match
        try:
            idx = int(key)
        except Exception:
            return None, 0
        if idx < 0 or idx >= len(self._apps):
            return None, 0
        app = self._apps[idx]
        boost = min(5.0, float(self.usage.get(_normalize_key(app.get("name", "")), 0)) * 0.5)
        return app, float(score) + boost

    def find(self, spoken: str, threshold: int = 55) -> tuple[dict[str, Any] | None, float]:
        """Find best matching app for spoken name.

        Returns (app_dict, score) or (None, 0).
        """
        if not spoken or not spoken.strip():
            return None, 0
        spoken = spoken.strip()

        # Manual alias exact match wins
        alias_hit = self._alias_lookup(spoken)
        if alias_hit:
            return alias_hit, 100.0

        # Exact normalized name match
        exact = self._by_key.get(_normalize_key(spoken))
        if exact:
            return exact, 100.0

        found, score = self._fuzzy_find(spoken, threshold=threshold)
        if found:
            return found, score
        # phonetic rescue (offline)
        pk = _phonetic(spoken)
        if pk:
            for app in self._apps:
                if _phonetic(app.get("name", "")) == pk:
                    return app, 62.0
        return None, 0

    def top_matches(self, spoken: str, limit: int = 3) -> list[tuple[dict[str, Any], float]]:
        if not spoken or not self._apps:
            return []
        choices = {i: app["name"] for i, app in enumerate(self._apps)}
        matches = process.extract(
            spoken,
            choices,
            scorer=fuzz.WRatio,
            processor=utils.default_process,
            limit=limit,
        )
        out: list[tuple[dict[str, Any], float]] = []
        for _value, score, key in matches:
            try:
                idx = int(key)
            except Exception:
                continue
            if 0 <= idx < len(self._apps):
                out.append((self._apps[idx], float(score)))
        return out
