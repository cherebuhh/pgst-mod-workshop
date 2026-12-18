"""PGST Mod Workshop — portable launcher for Pukey Goddess Shot Trick mods."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

APP_NAME = "PGST Mod Workshop"
APP_VERSION = "0.1.1"
GAME_FOLDER = "PUKEY_GODDESS_SHOT_TRICK"
GAME_EXE = "PUKEY_GODDESS_SHOT_TRICK.exe"
SHIPPING_EXE = "PUKEY_GODDESS_SHOT_TRICK-Win64-Shipping.exe"
APPID = "4150720"
DEFAULT_CATALOG_URL = "https://raw.githubusercontent.com/cherebuhh/pgst-mod-workshop/main/catalog.json"

# ---- theme -----------------------------------------------------------------
BG = "#131019"
PANEL = "#1c1826"
CARD = "#241f31"
CARD_SEL = "#2e2740"
BORDER = "#3a3150"
TEXT = "#f4eef8"
MUTED = "#a89bb8"
DIM = "#7d7190"
ACCENT = "#ff2d7a"
ACCENT_DARK = "#c61f5e"
GREEN = "#3ddc97"
GREEN_BG = "#173b30"
AMBER = "#ffb454"
AMBER_BG = "#42331b"
RED = "#ff5c6c"

FONT = "Segoe UI"


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", app_dir()))


APP_DIR = app_dir()
RESOURCE_DIR = resource_dir()
try:
    DATA_DIR = APP_DIR
    (DATA_DIR / "cache").mkdir(exist_ok=True)
except OSError:
    DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "PGSTModWorkshop"
    (DATA_DIR / "cache").mkdir(parents=True, exist_ok=True)
CONFIG_PATH = DATA_DIR / "config.json"
STATE_PATH = DATA_DIR / "state.json"
CACHE_CATALOG = DATA_DIR / "cached_catalog.json"
DOWNLOADS = DATA_DIR / "cache" / "downloads"


# ---- helpers ---------------------------------------------------------------
def load_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def sha256_file(path: Path, chunk: int = 4 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def safe_rel(rel: str) -> Path:
    """Validate a relative path from catalog and return a Windows-safe Path."""
    if not isinstance(rel, str) or not rel.strip():
        raise ValueError("Пустой путь в каталоге")
    norm = rel.replace("\\", "/")
    p = PurePosixPath(norm)
    if p.is_absolute() or ":" in norm or any(part == ".." for part in p.parts):
        raise ValueError(f"Небезопасный путь в каталоге: {rel}")
    return Path(*p.parts)


def fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} Б"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} КБ".replace(".", ",")
    if n < 1024 ** 3:
        return f"{n / (1024 * 1024):.1f} МБ".replace(".", ",")
    return f"{n / (1024 ** 3):.2f} ГБ".replace(".", ",")


def validate_catalog(data) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("mods"), list):
        raise ValueError("Некорректный catalog.json: нет списка mods")
    seen = set()
    for mod in data["mods"]:
        for key in ("id", "name", "version", "files"):
            if key not in mod:
                raise ValueError(f"В catalog.json у мода нет поля {key}")
        mid = mod["id"]
        if not isinstance(mid, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", mid):
            raise ValueError(f"Некорректный id мода: {mid!r}")
        if mid in seen:
            raise ValueError(f"Дублирующийся id мода: {mid}")
        seen.add(mid)
        if not isinstance(mod["files"], list) or not mod["files"]:
            raise ValueError(f"У мода {mid} нет файлов")
        for f in mod["files"]:
            if not isinstance(f, dict) or "src" not in f or "dst" not in f:
                raise ValueError(f"У мода {mid} некорректная запись файла")
            safe_rel(f["src"])
            safe_rel(f["dst"])
    return data


def load_catalog() -> tuple[dict, str]:
    """Returns (catalog, source description). Prefer newer of bundled/cached."""
    bundled_path = None
    for base in (APP_DIR, RESOURCE_DIR):
        p = base / "catalog.json"
        if p.is_file():
            bundled_path = p
            break
    bundled = None
    if bundled_path:
        try:
            bundled = validate_catalog(load_json(bundled_path))
        except Exception:
            bundled = None
    cached = None
    try:
        cached = validate_catalog(load_json(CACHE_CATALOG))
    except Exception:
        cached = None
    if bundled and cached:
        if str(cached.get("updated", "")) > str(bundled.get("updated", "")):
            return cached, "обновлённый (кэш)"
        return bundled, "встроенный"
    if cached:
        return cached, "обновлённый (кэш)"
    if bundled:
        return bundled, "встроенный"
    raise RuntimeError("Не найден catalog.json рядом с лаунчером")


# ---- game detection --------------------------------------------------------
def normalize_game_dir(raw) -> Path | None:
    if not raw:
        return None
    p = Path(raw)
    try:
        p = p.resolve()
    except OSError:
        pass
    if p.is_file():
        p = p.parent
    for cand in [p, *list(p.parents)[:7]]:
        inner = cand / GAME_FOLDER
        if (inner / "Content" / "Paks").is_dir():
            return cand
        if cand.name == GAME_FOLDER and (cand / "Content" / "Paks").is_dir():
            return cand.parent
    return None


def _steam_libraries() -> list[Path]:
    libs: list[Path] = []

    def add(p):
        try:
            p = Path(str(p).strip().strip('"'))
        except Exception:
            return
        if str(p) and p not in libs:
            libs.append(p)

    steam_roots: list[Path] = []
    if os.name == "nt":
        try:
            import winreg

            for root, key in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
            ):
                try:
                    with winreg.OpenKey(root, key) as k:
                        for name in ("SteamPath", "InstallPath"):
                            try:
                                v = winreg.QueryValueEx(k, name)[0]
                                if v:
                                    steam_roots.append(Path(v))
                            except OSError:
                                pass
                except OSError:
                    pass
        except Exception:
            pass
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env)
        if base:
            steam_roots.append(Path(base) / "Steam")
    for letter in "CDEFGH":
        steam_roots.append(Path(f"{letter}:/SteamLibrary"))
        steam_roots.append(Path(f"{letter}:/Steam"))

    for root in steam_roots:
        add(root)
        for vdf in (root / "steamapps" / "libraryfolders.vdf", root / "libraryfolders.vdf"):
            try:
                text = vdf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for m in re.finditer(r'"path"\s+"([^"]+)"', text):
                add(m.group(1).replace("\\\\", "\\"))

    expanded: list[Path] = []
    for lib in libs:
        expanded.append(lib)
        sa = lib / "steamapps"
        if sa.is_dir():
            expanded.append(sa)
    result = []
    seen = set()
    for lib in expanded:
        if lib not in seen:
            seen.add(lib)
            result.append(lib)
    return result


def detect_steam_game() -> Path | None:
    for lib in _steam_libraries():
        game = lib / "steamapps" / "common" / GAME_FOLDER
        found = normalize_game_dir(game)
        if found:
            return found
    return None


def detect_build(game_dir: Path | None) -> str | None:
    if not game_dir:
        return None
    # game_dir = .../steamapps/common/PUKEY_GODDESS_SHOT_TRICK
    for sa in (game_dir.parent.parent, game_dir.parent, game_dir):
        acf = sa / f"appmanifest_{APPID}.acf"
        try:
            text = acf.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        m = re.search(r'"buildid"\s+"(\d+)"', text)
        if m:
            return m.group(1)
    return None


def is_game_running() -> bool:
    if os.name != "nt":
        return False
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.check_output(
            ["tasklist", "/NH", "/FO", "CSV"],
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        text = out.decode("cp866", "ignore").upper() + out.decode("cp1251", "ignore").upper()
        return "PUKEY_GODDESS_SHOT_TRICK" in text
    except Exception:
        return False


# ---- mod operations --------------------------------------------------------
class State:
    """Cache of installed file hashes/mtimes to avoid rehashing big files."""

    def __init__(self, path: Path):
        self.path = path
        data = load_json(path, {}) or {}
        self.installed: dict = data.get("installed", {}) if isinstance(data, dict) else {}

    def save(self) -> None:
        try:
            save_json(self.path, {"installed": self.installed})
        except OSError:
            pass

    def get(self, dst_key: str):
        v = self.installed.get(dst_key)
        return v if isinstance(v, dict) else None

    def record(self, dst_key: str, path: Path, sha: str, size: int) -> None:
        st = path.stat()
        self.installed[dst_key] = {"sha256": sha, "size": size, "mtime_ns": st.st_mtime_ns}
        self.save()

    def forget(self, dst_key: str) -> None:
        if dst_key in self.installed:
            del self.installed[dst_key]
            self.save()


def dst_key(dst_rel: str) -> str:
    return str(safe_rel(dst_rel)).replace("\\", "/")


def file_state(dst_path: Path, file_spec: dict, state: State) -> str:
    """Return 'ok', 'other' or 'none' for one destination file."""
    if not dst_path.is_file():
        return "none"
    try:
        st = dst_path.stat()
    except OSError:
        return "other"
    expected_sha = file_spec.get("sha256") or ""
    expected_size = int(file_spec.get("size") or 0)
    if expected_size and st.st_size != expected_size:
        return "other"
    if expected_sha:
        cached = state.get(dst_key(file_spec["dst"]))
        if (
            cached
            and cached.get("sha256") == expected_sha
            and cached.get("size") == st.st_size
            and cached.get("mtime_ns") == st.st_mtime_ns
        ):
            return "ok"
        try:
            actual = sha256_file(dst_path)
        except OSError:
            return "other"
        if actual == expected_sha:
            state.record(dst_key(file_spec["dst"]), dst_path, actual, st.st_size)
            return "ok"
        return "other"
    return "ok"


def mod_status(mod: dict, paks_dir: Path | None, state: State) -> str:
    if not paks_dir or not paks_dir.is_dir():
        return "none"
    states = []
    for f in mod["files"]:
        dst = paks_dir / safe_rel(f["dst"])
        states.append(file_state(dst, f, state))
    if all(s == "ok" for s in states):
        return "ok"
    if all(s == "none" for s in states):
        return "none"
    return "other"


def local_mod_file(mod_id: str, src_rel: str) -> Path | None:
    rel = safe_rel(src_rel)
    for base in (APP_DIR / "mods", RESOURCE_DIR / "mods"):
        p = base / mod_id / rel
        if p.is_file():
            return p
    return None


def local_preview(mod_id: str, preview: str) -> Path | None:
    if not preview:
        return None
    try:
        rel = safe_rel(preview)
    except ValueError:
        return None
    for base in (APP_DIR / "mods", RESOURCE_DIR / "mods"):
        p = base / mod_id / rel
        if p.is_file():
            return p
    # previews bundled into the frozen .exe
    p = RESOURCE_DIR / "assets" / "previews" / f"{mod_id}.png"
    if p.is_file():
        return p
    return None


def download_file(url: str, dest: Path, expected_sha: str, expected_size: int, report) -> Path:
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and expected_sha and sha256_file(dest) == expected_sha:
        report(0, "уже скачано")
        return dest
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": f"PGSTModWorkshop/{APP_VERSION}"})
    h = hashlib.sha256()
    done = 0
    try:
        with urllib.request.urlopen(req, timeout=30) as resp, part.open("wb") as out:
            total = resp.headers.get("Content-Length")
            total = int(total) if total and total.isdigit() else expected_size
            while True:
                block = resp.read(256 * 1024)
                if not block:
                    break
                out.write(block)
                h.update(block)
                done += len(block)
                report(len(block), total or done)
        digest = h.hexdigest()
        if expected_sha and digest != expected_sha:
            raise RuntimeError("Скачанный файл повреждён (не совпал SHA-256)")
        if expected_size and done != expected_size:
            raise RuntimeError("Скачанный файл неполный (не совпал размер)")
        os.replace(part, dest)
        return dest
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass


def install_file(paks_dir: Path, file_spec: dict, report, state: State) -> None:
    mod_id = file_spec["_mod_id"]
    dst = paks_dir / safe_rel(file_spec["dst"])
    try:
        dst.resolve().relative_to(paks_dir.resolve())
    except ValueError:
        raise RuntimeError(f"Путь назначения вне папки Paks: {file_spec['dst']}")
    src = local_mod_file(mod_id, file_spec["src"])
    expected_sha = file_spec.get("sha256") or ""
    expected_size = int(file_spec.get("size") or 0)
    tmp = dst.with_name(dst.name + ".part")
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if src is None:
            url = file_spec.get("url") or ""
            if not url:
                raise RuntimeError(
                    f"Файл {file_spec['src']} не найден локально, и в каталоге нет ссылки для скачивания"
                )
            cache_name = f"{expected_sha or 'nohash'}_{Path(file_spec['src']).name}"
            cache_path = DOWNLOADS / cache_name
            src = download_file(
                url,
                cache_path,
                expected_sha,
                expected_size,
                lambda n, total: report(n, f"Скачивание: {Path(file_spec['src']).name}"),
            )
            if src is None:
                raise RuntimeError("Не удалось скачать файл")
            shutil.copyfile(src, tmp)
            digest = sha256_file(tmp)
            if expected_sha and digest != expected_sha:
                raise RuntimeError(f"Проверка SHA-256 не пройдена: {file_spec['src']}")
            if expected_size and tmp.stat().st_size != expected_size:
                raise RuntimeError(f"Размер файла не совпал: {file_spec['src']}")
            os.replace(tmp, dst)
            state.record(dst_key(file_spec["dst"]), dst, digest or sha256_file(dst), dst.stat().st_size)
        else:
            h = hashlib.sha256()
            copied = 0
            with src.open("rb") as fi, tmp.open("wb") as fo:
                while True:
                    block = fi.read(1024 * 1024)
                    if not block:
                        break
                    fo.write(block)
                    h.update(block)
                    copied += len(block)
                    report(len(block), f"Установка: {Path(file_spec['dst']).name}")
            digest = h.hexdigest()
            if expected_sha and digest != expected_sha:
                raise RuntimeError(f"Проверка SHA-256 не пройдена: {file_spec['src']}")
            if expected_size and copied != expected_size:
                raise RuntimeError(f"Размер файла не совпал: {file_spec['src']}")
            os.replace(tmp, dst)
            state.record(dst_key(file_spec["dst"]), dst, digest, copied)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def remove_file(paks_dir: Path, file_spec: dict, state: State) -> int:
    dst = paks_dir / safe_rel(file_spec["dst"])
    removed = 0
    if dst.is_file():
        try:
            removed = dst.stat().st_size
            dst.unlink()
        except OSError as e:
            raise RuntimeError(f"Не удалось удалить {file_spec['dst']}: {e}")
    state.forget(dst_key(file_spec["dst"]))
    parent = dst.parent
    while parent != paks_dir and parent.is_dir():
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent
    return removed


def apply_operations(ops: list[tuple[str, dict]], paks_dir: Path, state: State, report) -> None:
    """ops: list of ('install'|'remove', mod). report(done_bytes_delta, text)."""
    total = 0
    for op, mod in ops:
        if op == "install":
            total += sum(int(f.get("size") or 0) for f in mod["files"])
        else:
            for f in mod["files"]:
                p = paks_dir / safe_rel(f["dst"])
                if p.is_file():
                    try:
                        total += p.stat().st_size
                    except OSError:
                        pass
    done = 0

    def report_delta(n: int, text: str):
        nonlocal done
        done += n
        report(done, max(total, 1), text)

    for op, mod in ops:
        if op == "remove":
            for f in mod["files"]:
                removed = remove_file(paks_dir, f, state)
                report_delta(removed, f"Удаление: {mod['name']}")
        else:
            for f in mod["files"]:
                install_file(paks_dir, f, report_delta, state)
    report(max(done, 1), max(total, 1), "Готово")


# ---- GUI -------------------------------------------------------------------
class WorkshopApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.configure(bg=BG)
        self.geometry("1120x740")
        self.minsize(980, 660)

        self.config_data = load_json(CONFIG_PATH, {}) or {}
        if not isinstance(self.config_data, dict):
            self.config_data = {}
        self.config_data.setdefault("catalog_url", DEFAULT_CATALOG_URL)
        save_json(CONFIG_PATH, self.config_data)

        self.state = State(STATE_PATH)
        self.catalog, self.catalog_source = load_catalog()
        self.game_dir: Path | None = None
        self.build_id: str | None = None
        self.paks_dir: Path | None = None
        self.statuses: dict[str, str] = {}
        self.desired: dict[str, bool] = {}
        self.selected_id: str | None = None
        self.busy = False
        self._preview_img = None
        self._card_widgets: dict[str, dict] = {}
        self._progress_queue = None

        self._init_style()
        self._set_icon()
        self._build_ui()
        self._restore_game()
        self._load_mod_states(reset_desired=True)
        self._render_cards()
        self._update_detail()
        self._update_action_bar()
        self._center_window()
        self.after(60, self._apply_dark_titlebar)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _apply_dark_titlebar(self):
        """Make the native Windows title bar dark to match the app theme."""
        if os.name != "nt":
            return
        try:
            import ctypes

            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            dwm = ctypes.windll.dwmapi
            one = ctypes.c_int(1)
            dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(one), ctypes.sizeof(one))
            # Windows 11: caption / text / border colors (COLORREF = 0x00BBGGRR)
            for attr, rgb in (
                (35, 0x00191013),  # caption #131019
                (36, 0x00F8EEF4),  # title text #f4eef8
                (34, 0x0050313A),  # border #3a3150
            ):
                val = ctypes.c_uint(rgb)
                dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val))
        except Exception:
            pass

    # -- setup ---------------------------------------------------------------
    def _init_style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Vertical.TScrollbar",
            background=CARD,
            troughcolor=BG,
            bordercolor=BG,
            darkcolor=CARD,
            lightcolor=CARD,
            arrowcolor=MUTED,
            gripcount=0,
        )
        style.map("Vertical.TScrollbar", background=[("active", CARD_SEL)])
        style.configure(
            "Accent.Horizontal.TProgressbar",
            troughcolor=CARD,
            background=ACCENT,
            bordercolor=CARD,
            darkcolor=ACCENT,
            lightcolor=ACCENT,
            thickness=8,
        )

    def _set_icon(self):
        for base in (APP_DIR, RESOURCE_DIR):
            p = base / "assets" / "icon.png"
            if p.is_file():
                try:
                    self._icon_img = tk.PhotoImage(file=str(p))
                    self.iconphoto(True, self._icon_img)
                    break
                except tk.TclError:
                    pass

    def _center_window(self):
        self.update_idletasks()
        w, h = 1120, 740
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2 - 20)
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _btn(self, parent, text, command, kind="secondary", font_size=10, padx=16, pady=8):
        if kind == "accent":
            bg, hover, fg = ACCENT, ACCENT_DARK, "#ffffff"
        elif kind == "danger":
            bg, hover, fg = "#3a2230", "#4b2a3d", "#ffb8c6"
        else:
            bg, hover, fg = CARD, CARD_SEL, TEXT
        b = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            relief="flat",
            bd=0,
            padx=padx,
            pady=pady,
            font=(FONT, font_size, "bold"),
            cursor="hand2",
            highlightthickness=0,
            disabledforeground=DIM,
        )
        b.bind("<Enter>", lambda e: (b.configure(bg=hover) if str(b["state"]) != "disabled" else None))
        b.bind("<Leave>", lambda e: (b.configure(bg=bg) if str(b["state"]) != "disabled" else None))
        b._normal_bg = bg
        b._hover_bg = hover
        return b

    # -- UI construction -----------------------------------------------------
    def _build_ui(self):
        # Header
        header = tk.Frame(self, bg=BG)
        header.pack(fill="x", padx=20, pady=(16, 10))
        left = tk.Frame(header, bg=BG)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(
            left,
            text="PGST Mod Workshop",
            bg=BG,
            fg=ACCENT,
            font=(FONT, 20, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left,
            text="Моды для Pukey Goddess Shot Trick — выборочная установка в один клик",
            bg=BG,
            fg=MUTED,
            font=(FONT, 10),
        ).pack(anchor="w", pady=(2, 0))
        self.launch_btn = self._btn(header, "▶  Запустить игру", self._launch_game, "accent", 11, 18, 10)
        self.launch_btn.pack(side="right", anchor="center")

        # Game bar
        bar = tk.Frame(self, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        bar.pack(fill="x", padx=20, pady=(0, 14))
        inner = tk.Frame(bar, bg=PANEL)
        inner.pack(fill="x", padx=14, pady=10)
        self.game_label = tk.Label(
            inner,
            text="Игра: поиск…",
            bg=PANEL,
            fg=TEXT,
            font=(FONT, 10),
            anchor="w",
            justify="left",
        )
        self.game_label.pack(side="left", fill="x", expand=True)
        self.build_badge = tk.Label(
            inner,
            text="",
            bg=CARD,
            fg=MUTED,
            font=(FONT, 9, "bold"),
            padx=10,
            pady=4,
        )
        self.build_badge.pack(side="right", padx=(8, 8))
        self.folder_btn = self._btn(inner, "Выбрать папку", self._choose_game_folder, "secondary", 9, 12, 6)
        self.folder_btn.pack(side="right")

        # Main area
        main = tk.Frame(self, bg=BG)
        main.pack(fill="both", expand=True, padx=20, pady=(0, 4))

        # Left: mods list
        left_col = tk.Frame(main, bg=BG)
        left_col.pack(side="left", fill="both", expand=True)

        list_head = tk.Frame(left_col, bg=BG)
        list_head.pack(fill="x", pady=(0, 8))
        tk.Label(
            list_head,
            text="Моды",
            bg=BG,
            fg=TEXT,
            font=(FONT, 13, "bold"),
        ).pack(side="left")
        self.catalog_note = tk.Label(
            list_head,
            text="",
            bg=BG,
            fg=DIM,
            font=(FONT, 9),
        )
        self.catalog_note.pack(side="left", padx=(10, 0), pady=(4, 0))
        self.update_cat_btn = self._btn(
            list_head, "↻ Обновить каталог", self._update_catalog, "secondary", 9, 12, 5
        )
        self.update_cat_btn.pack(side="right")

        list_wrap = tk.Frame(left_col, bg=BG)
        list_wrap.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(list_wrap, bg=BG, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(list_wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.cards_frame = tk.Frame(self.canvas, bg=BG)
        self._canvas_win = self.canvas.create_window((0, 0), window=self.cards_frame, anchor="nw")
        self.cards_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind(
            "<Configure>", lambda e: self.canvas.itemconfigure(self._canvas_win, width=e.width)
        )
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)

        # Right: details
        self.detail = tk.Frame(main, bg=PANEL, width=380, highlightbackground=BORDER, highlightthickness=1)
        self.detail.pack(side="right", fill="y", padx=(16, 0))
        self.detail.pack_propagate(False)

        # Pack the status line first so it always reserves its space at the bottom.
        self.detail_status = tk.Label(
            self.detail,
            text="",
            bg=PANEL,
            fg=MUTED,
            font=(FONT, 9, "bold"),
            anchor="w",
            justify="left",
            wraplength=340,
        )
        self.detail_status.pack(side="bottom", fill="x", padx=16, pady=(8, 12))

        self.preview_holder = tk.Frame(self.detail, bg=CARD, width=344, height=194)
        self.preview_holder.pack(padx=16, pady=(16, 12))
        self.preview_holder.pack_propagate(False)
        self.preview_label = tk.Label(
            self.preview_holder,
            text="PGST",
            bg=CARD,
            fg=ACCENT,
            font=(FONT, 28, "bold"),
        )
        self.preview_label.place(relx=0.5, rely=0.5, anchor="center")

        self.detail_title = tk.Label(
            self.detail,
            text="",
            bg=PANEL,
            fg=TEXT,
            font=(FONT, 15, "bold"),
            anchor="w",
            justify="left",
            wraplength=340,
        )
        self.detail_title.pack(fill="x", padx=16, pady=(0, 2))
        self.detail_meta = tk.Label(
            self.detail,
            text="",
            bg=PANEL,
            fg=MUTED,
            font=(FONT, 9),
            anchor="w",
            justify="left",
            wraplength=340,
        )
        self.detail_meta.pack(fill="x", padx=16, pady=(0, 8))

        self.detail_badges = tk.Frame(self.detail, bg=PANEL)
        self.detail_badges.pack(fill="x", padx=16, pady=(0, 8))

        self.detail_files = tk.Label(
            self.detail,
            text="",
            bg=PANEL,
            fg=MUTED,
            font=(FONT, 8),
            anchor="w",
            justify="left",
            wraplength=340,
        )
        self.detail_files.pack(fill="x", padx=16, pady=(0, 8))

        self.detail_desc = tk.Label(
            self.detail,
            text="",
            bg=PANEL,
            fg="#d9cfe6",
            font=(FONT, 10),
            anchor="nw",
            justify="left",
            wraplength=340,
        )
        self.detail_desc.pack(fill="x", padx=16)

        # Bottom bar
        bottom = tk.Frame(self, bg=BG)
        bottom.pack(fill="x", padx=20, pady=(8, 16))
        self.action_status = tk.Label(
            bottom,
            text="",
            bg=BG,
            fg=MUTED,
            font=(FONT, 10),
            anchor="w",
            justify="left",
        )
        self.action_status.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(
            bottom,
            orient="horizontal",
            mode="determinate",
            maximum=1000,
            length=190,
            style="Accent.Horizontal.TProgressbar",
        )
        self.progress.pack(side="left", padx=(8, 14))
        self.remove_all_btn = self._btn(bottom, "Убрать все моды", self._remove_all, "danger", 10, 14, 8)
        self.remove_all_btn.pack(side="left", padx=(0, 10))
        self.apply_btn = self._btn(bottom, "Применить изменения", self._apply_clicked, "accent", 10, 18, 9)
        self.apply_btn.pack(side="right")

    # -- game / state --------------------------------------------------------
    def _restore_game(self):
        raw = self.config_data.get("game_dir")
        found = normalize_game_dir(raw) if raw else None
        if not found:
            found = detect_steam_game()
        self._set_game(found)

    def _set_game(self, game_dir: Path | None):
        self.game_dir = game_dir
        if game_dir:
            self.paks_dir = game_dir / GAME_FOLDER / "Content" / "Paks"
            self.build_id = detect_build(game_dir)
            self.config_data["game_dir"] = str(game_dir)
            save_json(CONFIG_PATH, self.config_data)
        else:
            self.paks_dir = None
            self.build_id = None
        self._update_game_bar()

    def _update_game_bar(self):
        if self.game_dir:
            self.game_label.configure(text=f"Игра: {self.game_dir}", fg=TEXT)
            if self.build_id:
                version = self._build_version(self.build_id)
                label = f"Сборка {version} ({self.build_id})" if version else f"Сборка {self.build_id}"
                self.build_badge.configure(text=label, bg=GREEN_BG, fg=GREEN)
            else:
                self.build_badge.configure(text="Сборка не определена", bg=AMBER_BG, fg=AMBER)
        else:
            self.game_label.configure(
                text="Игра не найдена — нажми «Выбрать папку» и укажи папку с PUKEY_GODDESS_SHOT_TRICK.exe",
                fg=AMBER,
            )
            self.build_badge.configure(text="", bg=CARD, fg=MUTED)

    def _build_version(self, build_id: str | None) -> str | None:
        builds = (self.catalog.get("game") or {}).get("builds") or {}
        if build_id and build_id in builds:
            return str(builds[build_id])
        return None

    def _load_mod_states(self, reset_desired: bool = False):
        self.statuses = {}
        for mod in self.catalog["mods"]:
            st = mod_status(mod, self.paks_dir, self.state)
            self.statuses[mod["id"]] = st
            if reset_desired or mod["id"] not in self.desired:
                self.desired[mod["id"]] = st != "none"
        if self.selected_id not in {m["id"] for m in self.catalog["mods"]}:
            self.selected_id = self.catalog["mods"][0]["id"] if self.catalog["mods"] else None

    def _choose_game_folder(self):
        if self.busy:
            return
        chosen = filedialog.askdirectory(
            title="Выбери папку с игрой (где лежит PUKEY_GODDESS_SHOT_TRICK.exe)",
            initialdir=str(self.game_dir) if self.game_dir else str(Path.home()),
        )
        if not chosen:
            return
        found = normalize_game_dir(chosen)
        if not found:
            messagebox.showerror(
                APP_NAME,
                "В этой папке не найдена игра.\n\nНужна папка, где лежит PUKEY_GODDESS_SHOT_TRICK.exe "
                "(внутри неё должна быть папка PUKEY_GODDESS_SHOT_TRICK\\Content\\Paks).",
                parent=self,
            )
            return
        self._set_game(found)
        self._load_mod_states(reset_desired=True)
        self._render_cards()
        self._update_detail()
        self._update_action_bar()

    def _launch_game(self):
        if not self.game_dir:
            messagebox.showwarning(APP_NAME, "Сначала укажи папку с игрой.", parent=self)
            return
        exe = self.game_dir / GAME_EXE
        try:
            if exe.is_file():
                os.startfile(str(exe))
            else:
                os.startfile(f"steam://rungameid/{APPID}")
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Не удалось запустить игру:\n{e}", parent=self)

    # -- cards / detail ------------------------------------------------------
    def _on_mousewheel(self, event):
        if self.busy:
            return
        try:
            if self.winfo_containing(event.x_root, event.y_root) is None:
                return
        except tk.TclError:
            return
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def _render_cards(self):
        for w in self.cards_frame.winfo_children():
            w.destroy()
        self._card_widgets.clear()
        if not self.catalog["mods"]:
            tk.Label(
                self.cards_frame, text="В каталоге пока нет модов", bg=BG, fg=MUTED, font=(FONT, 11)
            ).pack(pady=40)
            return
        for mod in self.catalog["mods"]:
            self._build_card(mod)

    def _build_card(self, mod: dict):
        mid = mod["id"]
        selected = mid == self.selected_id
        card = tk.Frame(
            self.cards_frame,
            bg=CARD_SEL if selected else CARD,
            highlightbackground=ACCENT if selected else BORDER,
            highlightthickness=2 if selected else 1,
            cursor="hand2",
        )
        card.pack(fill="x", pady=(0, 10), padx=(0, 6))

        top = tk.Frame(card, bg=card["bg"])
        top.pack(fill="x", padx=14, pady=(11, 2))

        checked = self.desired.get(mid, False)
        chk = tk.Label(
            top,
            text="☑" if checked else "☐",
            bg=card["bg"],
            fg=ACCENT if checked else MUTED,
            font=(FONT, 17, "bold"),
            cursor="hand2",
        )
        chk.pack(side="left", padx=(0, 8))

        name = tk.Label(
            top,
            text=mod["name"],
            bg=card["bg"],
            fg=TEXT,
            font=(FONT, 12, "bold"),
            cursor="hand2",
        )
        name.pack(side="left")

        ver = tk.Label(
            top,
            text=f"v{mod.get('version', '?')}",
            bg=card["bg"],
            fg=DIM,
            font=(FONT, 9),
            cursor="hand2",
        )
        size_lbl = tk.Label(
            top, text=fmt_size(int(mod.get("size") or 0)), bg=card["bg"], fg=MUTED, font=(FONT, 9)
        )
        size_lbl.pack(side="right")
        ver.pack(side="right", padx=(0, 10))

        badges = tk.Frame(card, bg=card["bg"])
        badges.pack(fill="x", padx=(44, 14), pady=(2, 4))

        def badge(text, bg, fg):
            b = tk.Label(
                badges,
                text=text,
                bg=bg,
                fg=fg,
                font=(FONT, 8, "bold"),
                padx=8,
                pady=2,
            )
            b.pack(side="left", padx=(0, 6))
            return b

        cat_text = mod.get("category") or "Мод"
        badge(cat_text.upper(), "#352b4a", "#d7c9ee")

        st = self.statuses.get(mid, "none")
        want = self.desired.get(mid, False)
        if st == "ok" and want:
            badge("УСТАНОВЛЕНО", GREEN_BG, GREEN)
        elif st != "none" and not want:
            badge("БУДЕТ УДАЛЁН", AMBER_BG, AMBER)
        elif st == "other" and want:
            badge("БУДЕТ ПЕРЕУСТАНОВЛЕН", "#2f2a4a", "#b9a7ff")
        elif st == "none" and want:
            badge("БУДЕТ УСТАНОВЛЕН", "#2f2a4a", "#b9a7ff")

        b = self._compat_badge_text(mod)
        if b:
            badge(b[0], b[1], b[2])

        desc = tk.Label(
            card,
            text=mod.get("description", ""),
            bg=card["bg"],
            fg=MUTED,
            font=(FONT, 9),
            anchor="w",
            justify="left",
            wraplength=520,
            cursor="hand2",
        )
        desc.pack(fill="x", padx=(44, 14), pady=(0, 11))

        widgets = [card, top, chk, name, ver, size_lbl, badges, desc]
        widgets += list(badges.winfo_children())
        for w in widgets:
            if w is chk:
                w.bind("<Button-1>", lambda e, m=mid: self._toggle_mod(m, select=True))
                continue
            w.configure(cursor="hand2")
            w.bind("<Button-1>", lambda e, m=mid: self._select_mod(m))
        self._card_widgets[mid] = {"card": card, "check": chk}

    def _compat_badge_text(self, mod: dict):
        builds = mod.get("builds") or []
        if not builds:
            return None
        if not self.build_id:
            return ("СБОРКА ?", CARD, MUTED)
        if self.build_id in builds:
            v = self._build_version(self.build_id)
            return (f"✓ {v or self.build_id}", GREEN_BG, GREEN)
        v = self._build_version(self.build_id) or self.build_id
        return (f"⚠ НЕ ДЛЯ {v}", AMBER_BG, AMBER)

    def _select_mod(self, mod_id: str):
        if self.busy:
            return
        if self.selected_id == mod_id:
            return
        self.selected_id = mod_id
        self._render_cards()
        self._update_detail()

    def _toggle_mod(self, mod_id: str, select: bool = False):
        if self.busy:
            return
        self.desired[mod_id] = not self.desired.get(mod_id, False)
        if select:
            self.selected_id = mod_id
        self._render_cards()
        self._update_detail()
        self._update_action_bar()

    # -- detail --------------------------------------------------------------
    def _get_mod(self, mod_id: str | None):
        if not mod_id:
            return None
        for m in self.catalog["mods"]:
            if m["id"] == mod_id:
                return m
        return None

    def _update_detail(self):
        mod = self._get_mod(self.selected_id)
        for w in self.detail_badges.winfo_children():
            w.destroy()
        self._preview_img = None
        if not mod:
            self.detail_title.configure(text="")
            self.detail_meta.configure(text="")
            self.detail_desc.configure(text="")
            self.detail_files.configure(text="")
            self.detail_status.configure(text="")
            self.preview_label.configure(image="", text="PGST")
            return
        mid = mod["id"]
        self.preview_label.configure(image="", text="PGST")
        p = local_preview(mid, mod.get("preview", ""))
        if p:
            try:
                img = tk.PhotoImage(file=str(p))
                # scale down to fit 344x194 only if larger (subsample keeps integer ratio)
                w, h = img.width(), img.height()
                scale = max(1, (w + 343) // 344, (h + 193) // 194)
                if scale > 1:
                    img = img.subsample(scale, scale)
                self._preview_img = img
                self.preview_label.configure(image=img, text="")
            except tk.TclError:
                pass
        self.detail_title.configure(text=mod["name"])
        meta = f"Автор: {mod.get('author', '—')}   ·   Версия: {mod.get('version', '?')}"
        self.detail_meta.configure(text=meta)

        def badge(text, bg, fg):
            b = tk.Label(
                self.detail_badges, text=text, bg=bg, fg=fg, font=(FONT, 8, "bold"), padx=8, pady=3
            )
            b.pack(side="left", padx=(0, 6))

        badge((mod.get("category") or "Мод").upper(), "#352b4a", "#d7c9ee")
        cb = self._compat_badge_text(mod)
        if cb:
            badge(*cb)

        self.detail_desc.configure(text=mod.get("details") or mod.get("description", ""))
        build_versions = []
        builds = mod.get("builds") or []
        for b in builds:
            v = self._build_version(b)
            build_versions.append(v or str(b))
        files = mod["files"]
        first = str(Path(files[0]["dst"]).parent)
        if first in (".", ""):
            where = "Content\\Paks\\ (корень)"
        else:
            where = "Content\\Paks\\" + first.replace("/", "\\") + "\\"
        n = len(files)
        word = "файл" if n == 1 else ("файла" if 2 <= n <= 4 else "файлов")
        line1 = f"{n} {word} · {fmt_size(int(mod.get('size') or 0))} · сборки: " + (
            ", ".join(build_versions) if build_versions else "любые"
        )
        line2 = "→ " + where
        self.detail_files.configure(text=line1 + "\n" + line2)

        st = self.statuses.get(mid, "none")
        want = self.desired.get(mid, False)
        if st == "ok" and want:
            text, color = "Статус: установлено ✓", GREEN
        elif st != "none" and not want:
            text, color = "Статус: будет удалено при применении", AMBER
        elif st == "other" and want:
            text, color = "Статус: будет переустановлено при применении", "#b9a7ff"
        elif st == "other" and not want:
            text, color = "Статус: будет удалено при применении", AMBER
        elif want:
            text, color = "Статус: будет установлено при применении", "#b9a7ff"
        else:
            text, color = "Статус: не установлено", MUTED
        self.detail_status.configure(text=text, fg=color)

    # -- action bar ----------------------------------------------------------
    def _planned_ops(self) -> list[tuple[str, dict]]:
        ops = []
        if not self.paks_dir:
            return ops
        for mod in self.catalog["mods"]:
            mid = mod["id"]
            st = self.statuses.get(mid, "none")
            want = self.desired.get(mid, False)
            if want and st != "ok":
                ops.append(("install", mod))
            elif not want and st != "none":
                ops.append(("remove", mod))
        return ops

    def _update_action_bar(self):
        mods = self.catalog["mods"]
        self.catalog_note.configure(text=f"каталог: {self.catalog_source} · модов: {len(mods)}")
        ops = self._planned_ops()
        installed_any = any(st != "none" for st in self.statuses.values())
        if self.busy:
            return
        self.apply_btn.configure(state="disabled", bg=CARD, fg=DIM, text="Применить изменения")
        if not self.game_dir:
            self.action_status.configure(text="Укажи папку с игрой, чтобы устанавливать моды", fg=AMBER)
            self.remove_all_btn.configure(state="disabled", bg=CARD, fg=DIM)
            return
        self.remove_all_btn.configure(
            state="normal" if installed_any else "disabled",
            bg="#3a2230" if installed_any else CARD,
            fg="#ffb8c6" if installed_any else DIM,
        )
        if not ops:
            self.action_status.configure(text="Всё актуально — изменения не требуются", fg=MUTED)
            return
        n_install = sum(1 for op, _ in ops if op == "install")
        n_remove = sum(1 for op, _ in ops if op == "remove")
        parts = []
        if n_install:
            parts.append(f"установить: {n_install}")
        if n_remove:
            parts.append(f"удалить: {n_remove}")
        self.action_status.configure(text="Изменения — " + ", ".join(parts), fg=TEXT)
        self.apply_btn.configure(
            state="normal",
            bg=ACCENT,
            fg="#ffffff",
            text=f"Применить ({len(ops)})",
        )
        self.apply_btn._normal_bg = ACCENT
        self.apply_btn._hover_bg = ACCENT_DARK

    def _set_busy(self, busy: bool):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for b in (self.folder_btn, self.update_cat_btn, self.launch_btn, self.remove_all_btn, self.apply_btn):
            try:
                b.configure(state=state)
            except tk.TclError:
                pass
        if not busy:
            self._render_cards()
            self._update_detail()
            self._update_action_bar()

    def _remove_all(self):
        if self.busy:
            return
        if not self.paks_dir:
            return
        if not any(st != "none" for st in self.statuses.values()):
            return
        if not messagebox.askyesno(
            APP_NAME,
            "Убрать все установленные моды из каталога?\n\n"
            "Будут удалены только файлы модов; файлы игры и сохранения не затрагиваются.",
            parent=self,
        ):
            return
        for mid in self.desired:
            self.desired[mid] = False
        self._render_cards()
        self._update_detail()
        self._apply_clicked()

    def _apply_clicked(self):
        if self.busy:
            return
        if not self.paks_dir or not self.paks_dir.is_dir():
            messagebox.showwarning(APP_NAME, "Сначала укажи папку с игрой.", parent=self)
            return
        ops = self._planned_ops()
        if not ops:
            return
        if is_game_running():
            messagebox.showwarning(
                APP_NAME,
                "Игра запущена. Закрой игру перед установкой или удалением модов.",
                parent=self,
            )
            return
        # Build compatibility check
        if self.build_id:
            bad = []
            for op, mod in ops:
                if op == "install" and mod.get("builds") and self.build_id not in mod["builds"]:
                    bad.append(mod["name"])
            if bad:
                v = self._build_version(self.build_id) or self.build_id
                if not messagebox.askyesno(
                    APP_NAME,
                    f"Эти моды не проверены на сборке игры {v} ({self.build_id}):\n\n"
                    + "\n".join("  • " + x for x in bad)
                    + "\n\nВсё равно установить? Если сомневаешься — нажми «Нет».",
                    parent=self,
                ):
                    return

        # Prepare per-file mod metadata before starting worker
        clean_ops = []
        for op, mod in ops:
            files = []
            for f in mod["files"]:
                nf = dict(f)
                nf["_mod_id"] = mod["id"]
                files.append(nf)
            clean_ops.append((op, {**mod, "files": files}))

        self._set_busy(True)
        self.progress["value"] = 0
        self.action_status.configure(text="Подготовка…", fg=MUTED)

        q: queue.Queue = queue.Queue()
        self._progress_queue = q

        def worker():
            try:
                apply_operations(
                    clean_ops,
                    self.paks_dir,
                    self.state,
                    lambda done, total, text: q.put(("progress", (done, total, text))),
                )
                q.put(("done", None))
            except Exception as e:  # noqa: BLE001
                q.put(("error", str(e)))

        threading.Thread(target=worker, daemon=True).start()
        self._poll_worker(q)

    def _poll_worker(self, q: queue.Queue):
        finished = False
        error = None
        last_text = "Подготовка…"
        while True:
            try:
                kind, payload = q.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                done, total, text = payload
                frac = min(1.0, done / total) if total else 0.0
                self.progress["value"] = int(frac * 1000)
                last_text = text
                self.action_status.configure(text=text, fg=MUTED)
            elif kind == "done":
                finished = True
            elif kind == "error":
                finished = True
                error = payload
        if not finished:
            self.after(60, lambda q=q: self._poll_worker(q))
            return
        self._progress_queue = None
        self.progress["value"] = 1000 if not error else 0
        self._set_busy(False)
        self._load_mod_states(reset_desired=True)
        self._render_cards()
        self._update_detail()
        self._update_action_bar()
        if error:
            messagebox.showerror(APP_NAME, f"Ошибка при применении изменений:\n\n{error}", parent=self)
        else:
            self.action_status.configure(text="Готово! Изменения применены", fg=GREEN)
            messagebox.showinfo(APP_NAME, "Готово! Моды установлены/удалены.", parent=self)
        self.after(4000, self._reset_progress_if_idle)

    def _reset_progress_if_idle(self):
        if not self.busy:
            self.progress["value"] = 0

    # -- catalog update ------------------------------------------------------
    def _update_catalog(self):
        if self.busy:
            return
        url = (self.config_data.get("catalog_url") or "").strip()
        if not url:
            messagebox.showinfo(APP_NAME, "В настройках не указан URL каталога.", parent=self)
            return
        self.update_cat_btn.configure(state="disabled", text="Загрузка…")

        q: queue.Queue = queue.Queue()

        def worker():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": f"PGSTModWorkshop/{APP_VERSION}"})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    raw = resp.read(4 * 1024 * 1024)
                data = validate_catalog(json.loads(raw.decode("utf-8")))
                q.put(("ok", data))
            except Exception as e:  # noqa: BLE001
                q.put(("error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

        def poll():
            try:
                kind, payload = q.get_nowait()
            except queue.Empty:
                self.after(80, poll)
                return
            self.update_cat_btn.configure(state="normal", text="↻ Обновить каталог")
            if kind == "ok":
                try:
                    save_json(CACHE_CATALOG, payload)
                except OSError:
                    pass
                self.catalog = payload
                self.catalog_source = "обновлённый"
                self._load_mod_states(reset_desired=True)
                self._render_cards()
                self._update_detail()
                self._update_action_bar()
                self._update_game_bar()
                messagebox.showinfo(APP_NAME, "Каталог обновлён.", parent=self)
            else:
                messagebox.showwarning(
                    APP_NAME,
                    f"Не удалось обновить каталог:\n{payload}\n\nИспользуется сохранённый каталог.",
                    parent=self,
                )

        self.after(80, poll)

    # -- misc ----------------------------------------------------------------
    def _on_close(self):
        if self.busy:
            if not messagebox.askyesno(APP_NAME, "Установка ещё идёт. Всё равно закрыть?", parent=self):
                return
        self.destroy()


def main():
    app = WorkshopApp()
    app.mainloop()


if __name__ == "__main__":
    main()
