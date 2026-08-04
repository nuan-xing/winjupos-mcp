from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterable

import psutil
import win32api
import win32con
import win32gui
import win32process
from pywinauto import keyboard, mouse
from pywinauto.controls.common_controls import TabControlWrapper
from pywinauto.controls.hwndwrapper import HwndWrapper
from pywinauto.controls.win32_controls import ComboBoxWrapper, EditWrapper

from .satellite_repair import repair_satellite_trails


LOGGER = logging.getLogger("winjupos_mcp")


@dataclass(frozen=True)
class ModuleSpec:
    key: str
    command_id: int
    class_name: str
    title: str
    category: str


MODULES: dict[str, ModuleSpec] = {
    spec.key: spec
    for spec in (
        ModuleSpec("image_measurement", 39, "TDialogImageMeasurements", "Image measurement", "recording"),
        ModuleSpec("selection", 41, "TDialogSelection", "Selection", "analysis"),
        ModuleSpec("positional_averages", 42, "TDialogPositionalAverages", "Positional averages", "analysis"),
        ModuleSpec("longitudinal_shifts", 43, "TDialogErrorComputation", "Longitudinal shifts", "analysis"),
        ModuleSpec("drift_charts", 44, "TDialogGraphic", "Drift charts", "analysis"),
        ModuleSpec("map_computation", 46, "TDialogMapComputation", "Map computation", "analysis"),
        ModuleSpec("drift_from_image_pairs", 48, "TDialogDriftExtraction", "Drift from image pairs", "analysis"),
        ModuleSpec("drift_averages", 49, "TDialogDriftExtractionAverages", "Longitudinal drift averages", "analysis"),
        ModuleSpec("longitudinal_drift_charts", 50, "TDialogDriftGraphic", "Longitudinal drift charts", "analysis"),
        ModuleSpec("ephemerides", 111, "TDialogEphemeriden", "Ephemerides", "tools"),
        ModuleSpec("observation_planning", 112, "TDialogObservationalPlanning", "Planning of observations", "tools"),
        ModuleSpec("drift_conversion", 114, "TDialogDriftrechnung", "Drift conversion", "tools"),
        ModuleSpec("latitude_conversion", 115, "TDialogLatitudeCalculator", "Latitude conversion", "tools"),
        ModuleSpec("calendar_conversion", 116, "TDialogCalendarCalculator", "Calendar conversion", "tools"),
        ModuleSpec("distance_calculation", 117, "TDialogDistanceCalculator", "Distance calculation", "tools"),
        ModuleSpec("derotation_images", 123, "TDialogDeRotationOfImages", "De-rotation of images", "tools"),
        ModuleSpec("derotation_rgb", 124, "TDialogDeRotationOfRGBFrames", "De-rotation of R/G/B frames", "tools"),
        ModuleSpec("derotation_video", 125, "TDialogDeRotationOfVideoStreams", "De-rotation of video streams", "tools"),
        ModuleSpec("polarization", 128, "TDialogPolarisationComputation", "Computation of polarization", "tools"),
    )
}


GUI_PLANETS: dict[str, tuple[int, str]] = {
    "sun": (3, "Sun"),
    "mercury": (4, "Mercury"),
    "venus": (5, "Venus"),
    "moon": (6, "Moon"),
    "mars": (7, "Mars"),
    "jupiter": (8, "Jupiter"),
    "saturn": (9, "Saturn"),
    "uranus": (10, "Uranus"),
    "neptune": (11, "Neptune"),
}

CLI_BODIES = {**{key: display for key, (_, display) in GUI_PLANETS.items()}, "pluto": "Pluto"}


SETTINGS_EXTENSIONS: dict[str, str | None] = {
    ".ims": "image_measurement",
    ".mcs": "map_computation",
    ".icm": "derotation_images",
    ".ics": "derotation_rgb",
    ".drs": "derotation_video",
    ".pcs": "polarization",
    ".ses": "selection",
    ".grs": "drift_charts",
    ".wjm": None,
}


IMAGE_EXTENSIONS = {
    ".bmp", ".dib", ".fit", ".fits", ".gif", ".jpg", ".jpeg", ".pcx", ".png", ".tif", ".tiff"
}
MAIN_CLASS = "TDialogHauptfenster"


class WinJUPOSController:
    """Serial, defensive adapter around WinJUPOS's CLI and VCL windows."""

    def __init__(self) -> None:
        self.exe = Path(os.environ.get("WINJUPOS_EXE", r"D:\WinJUPOS 12.4.1\WinJUPOS.x64.exe"))
        self.install_dir = self.exe.parent
        self.project_dir = Path(__file__).resolve().parents[1]
        self.artifacts_dir = Path(
            os.environ.get("WINJUPOS_ARTIFACTS_DIR", str(self.project_dir / "artifacts"))
        ).resolve()
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.max_artifacts = int(os.environ.get("WINJUPOS_MAX_ARTIFACTS", "50"))
        except ValueError as exc:
            raise ValueError("WINJUPOS_MAX_ARTIFACTS must be an integer") from exc
        if not 1 <= self.max_artifacts <= 1000:
            raise ValueError("WINJUPOS_MAX_ARTIFACTS must be between 1 and 1000")
        self.allowed_roots = self._load_allowed_roots()
        self._lock = threading.RLock()
        self._planet_labels = self._load_planet_labels()

    def _load_allowed_roots(self) -> list[Path]:
        raw = os.environ.get("WINJUPOS_ALLOWED_ROOTS", "")
        if raw:
            roots = [Path(part.strip()).resolve() for part in raw.split(";") if part.strip()]
        else:
            roots = [Path(r"D:\Desktop\astro"), self.install_dir, self.project_dir]
        return [root.resolve() for root in roots if root.exists()]

    def _load_planet_labels(self) -> dict[str, set[str]]:
        labels = {key: {english} for key, (_, english) in GUI_PLANETS.items()}
        lang_dir = self.install_dir / "_lang"
        id_to_key = {f"_MainMenu{index:02d}": key for index, key in enumerate(GUI_PLANETS)}
        for xml_path in lang_dir.glob("WinJUPOS_*.xml") if lang_dir.exists() else []:
            try:
                root = ET.parse(xml_path).getroot()
            except (OSError, ET.ParseError):
                continue
            for item in root.findall(".//item"):
                key = id_to_key.get(item.attrib.get("id", ""))
                text = item.attrib.get("text", "").replace("&", "").strip()
                text = re.sub(r"\s*\([A-Za-z]\)\s*$", "", text).strip()
                if key and text:
                    labels[key].add(text)
        return labels

    @staticmethod
    def _wait_for(predicate: Callable[[], Any], timeout: float, interval: float = 0.1) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(interval)
        return None

    def _validate_installation(self) -> None:
        if not self.exe.is_file():
            raise FileNotFoundError(f"WinJUPOS executable not found: {self.exe}")

    def _process_ids(self) -> list[int]:
        result: list[int] = []
        target = os.path.normcase(str(self.exe.resolve())) if self.exe.exists() else ""
        if not target:
            return result
        for process in psutil.process_iter(["pid", "exe"]):
            try:
                exe = process.info.get("exe")
                same_exe = bool(exe and target and os.path.normcase(str(Path(exe).resolve())) == target)
                # A same-named WinJUPOS from another installation may expose
                # identical window classes. Fail closed unless the executable
                # path exactly matches WINJUPOS_EXE.
                if same_exe:
                    result.append(int(process.info["pid"]))
            except (psutil.AccessDenied, psutil.NoSuchProcess, OSError):
                continue
        return sorted(set(result))

    @staticmethod
    def _top_windows_for_pid(pid: int) -> list[int]:
        handles: list[int] = []

        def callback(hwnd: int, _: object) -> None:
            try:
                _, window_pid = win32process.GetWindowThreadProcessId(hwnd)
                if window_pid == pid:
                    handles.append(hwnd)
            except Exception:
                pass

        win32gui.EnumWindows(callback, None)
        return handles

    def _all_windows(self, pids: Iterable[int] | None = None) -> list[int]:
        handles: list[int] = []
        for pid in pids if pids is not None else self._process_ids():
            top = self._top_windows_for_pid(pid)
            handles.extend(top)
            for parent in top:
                try:
                    win32gui.EnumChildWindows(parent, lambda hwnd, _: handles.append(hwnd), None)
                except Exception:
                    continue
        return list(dict.fromkeys(handles))

    def _main_handle(self) -> int | None:
        candidates = []
        for hwnd in self._all_windows():
            try:
                if win32gui.GetClassName(hwnd) == MAIN_CLASS:
                    candidates.append(hwnd)
            except Exception:
                pass
        if not candidates:
            return None
        candidates.sort(key=lambda handle: (not bool(win32gui.IsWindowVisible(handle)), handle))
        return candidates[0]

    def _find_class(self, class_name: str) -> int | None:
        matches = []
        for hwnd in self._all_windows():
            try:
                if win32gui.GetClassName(hwnd) == class_name:
                    matches.append(hwnd)
            except Exception:
                pass
        if not matches:
            return None
        matches.sort(key=lambda handle: (not bool(win32gui.IsWindowVisible(handle)), handle))
        return matches[0]

    @staticmethod
    def _window_info(hwnd: int) -> dict[str, Any]:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return {
            "handle": hwnd,
            "pid": pid,
            "title": win32gui.GetWindowText(hwnd),
            "class_name": win32gui.GetClassName(hwnd),
            "visible": bool(win32gui.IsWindowVisible(hwnd)),
            "enabled": bool(win32gui.IsWindowEnabled(hwnd)),
            "rectangle": {"left": left, "top": top, "right": right, "bottom": bottom},
        }

    def _active_planet(self, title: str) -> str | None:
        folded = title.casefold()
        for key, labels in self._planet_labels.items():
            if any(label.casefold() in folded for label in labels):
                return key
        return None

    def _version(self) -> str | None:
        try:
            info = win32api.GetFileVersionInfo(str(self.exe), "\\")
            ms = info["FileVersionMS"]
            ls = info["FileVersionLS"]
            return f"{win32api.HIWORD(ms)}.{win32api.LOWORD(ms)}.{win32api.HIWORD(ls)}.{win32api.LOWORD(ls)}"
        except Exception:
            return None

    def _activate(self, hwnd: int) -> None:
        try:
            root = win32gui.GetAncestor(hwnd, win32con.GA_ROOT)
            win32gui.ShowWindow(root, win32con.SW_RESTORE)
            HwndWrapper(root).set_focus()
        except Exception as exc:
            LOGGER.warning("Could not foreground WinJUPOS window %s: %s", hwnd, exc)

    def ensure_running(self, activate: bool = True, timeout: float = 10.0) -> dict[str, Any]:
        with self._lock:
            self._validate_installation()
            main = self._main_handle()
            launched = False
            if main is None:
                subprocess.Popen(
                    [str(self.exe)],
                    cwd=str(self.install_dir),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )
                launched = True
                main = self._wait_for(self._main_handle, timeout)
            if main is None:
                raise TimeoutError("WinJUPOS started but its main window did not become available")
            if launched:
                ready = self._wait_for(
                    lambda: main if win32gui.IsWindowVisible(main) and win32gui.IsWindowEnabled(main) else None,
                    timeout,
                )
                if ready is None:
                    modal_titles = [win32gui.GetWindowText(hwnd) for hwnd in self._visible_dialogs()]
                    raise TimeoutError(
                        "WinJUPOS main window did not become ready"
                        + (f"; blocking dialogs: {modal_titles}" if modal_titles else "")
                    )
            if activate:
                self._activate(main)
            return {"launched": launched, "main_window": self._window_info(main)}

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            pids = self._process_ids()
            main = self._main_handle()
            main_info = self._window_info(main) if main else None
            open_modules = []
            for spec in MODULES.values():
                hwnd = self._find_class(spec.class_name)
                if hwnd:
                    open_modules.append({"key": spec.key, "title": spec.title, "window": self._window_info(hwnd)})
            return {
                "installed": self.exe.is_file(),
                "executable": str(self.exe),
                "version": self._version(),
                "running": bool(pids),
                "process_ids": pids,
                "main_window": main_info,
                "active_planet": self._active_planet(main_info["title"]) if main_info else None,
                "open_modules": open_modules,
                "allowed_roots": [str(root) for root in self.allowed_roots],
                "artifacts_directory": str(self.artifacts_dir),
            }

    def list_modules(self) -> dict[str, Any]:
        return {"modules": [asdict(spec) for spec in MODULES.values()]}

    def set_planet(self, planet: str) -> dict[str, Any]:
        key = planet.strip().lower()
        if key not in GUI_PLANETS:
            raise ValueError(f"Unsupported GUI body '{planet}'. Choose one of: {', '.join(GUI_PLANETS)}")
        with self._lock:
            status = self.get_status()
            if status["open_modules"]:
                names = ", ".join(item["key"] for item in status["open_modules"])
                raise RuntimeError(
                    f"Refusing to change the active body while WinJUPOS modules are open ({names}). "
                    "Review and close them manually first so unsaved module state cannot be reset."
                )
            main = self.ensure_running(activate=True)["main_window"]["handle"]
            command_id, english_name = GUI_PLANETS[key]
            win32gui.PostMessage(main, win32con.WM_COMMAND, command_id, 0)

            def changed() -> bool:
                try:
                    return self._active_planet(win32gui.GetWindowText(main)) == key
                except Exception:
                    return False

            verified = bool(self._wait_for(changed, 5.0))
            return {
                "planet": key,
                "display_name": english_name,
                "verified": verified,
                "main_window": self._window_info(main),
            }

    def open_module(self, module: str, activate: bool = True) -> dict[str, Any]:
        key = module.strip().lower()
        spec = MODULES.get(key)
        if spec is None:
            raise ValueError(f"Unknown module '{module}'. Call list_modules for supported names.")
        with self._lock:
            existing = self._find_class(spec.class_name)
            if existing:
                if activate:
                    self._activate(existing)
                return {"module": key, "already_open": True, "window": self._window_info(existing)}
            main = self.ensure_running(activate=activate)["main_window"]["handle"]
            win32gui.PostMessage(main, win32con.WM_COMMAND, spec.command_id, 0)
            def visible_module() -> int | None:
                candidate = self._find_class(spec.class_name)
                return candidate if candidate and win32gui.IsWindowVisible(candidate) else None

            hwnd = self._wait_for(visible_module, 8.0)
            if hwnd is None:
                raise TimeoutError(f"WinJUPOS did not open module '{key}' ({spec.class_name})")
            if activate:
                self._activate(hwnd)
            return {"module": key, "already_open": False, "window": self._window_info(hwnd)}

    @staticmethod
    def _common_path_contains(candidate: Path, root: Path) -> bool:
        try:
            candidate_text = os.path.normcase(str(candidate))
            root_text = os.path.normcase(str(root))
            return os.path.commonpath([candidate_text, root_text]) == root_text
        except (ValueError, OSError):
            return False

    def resolve_allowed_path(self, raw_path: str, must_exist: bool = True) -> Path:
        candidate = Path(raw_path).expanduser().resolve(strict=must_exist)
        if not any(self._common_path_contains(candidate, root) for root in self.allowed_roots):
            raise PermissionError(
                f"Path is outside WINJUPOS_ALLOWED_ROOTS: {candidate}. Allowed: "
                + "; ".join(str(root) for root in self.allowed_roots)
            )
        return candidate

    def open_settings_file(self, path: str, activate: bool = True) -> dict[str, Any]:
        with self._lock:
            self._validate_installation()
            settings_path = self.resolve_allowed_path(path, must_exist=True)
            extension = settings_path.suffix.lower()
            if extension not in SETTINGS_EXTENSIONS:
                raise ValueError(
                    f"Unsupported WinJUPOS settings extension '{extension}'. Supported: "
                    + ", ".join(sorted(SETTINGS_EXTENSIONS))
                )
            expected_module = SETTINGS_EXTENSIONS[extension]
            if expected_module is None:
                raise ValueError(
                    ".wjm macro execution is intentionally not automated in version 0.1 because a macro can "
                    "overwrite multiple output files without per-file confirmation."
                )
            spec = MODULES[expected_module]
            existing = self._find_class(spec.class_name)
            if existing:
                raise RuntimeError(
                    f"Module '{expected_module}' is already open. Close it manually after reviewing unsaved "
                    "state, then call open_settings_file again. Refusing to treat an old window as the new file."
                )
            before_handles = set(self._all_windows())
            before_dialogs = set(self._visible_dialogs())
            subprocess.Popen(
                [str(self.exe), str(settings_path)],
                cwd=str(self.install_dir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            def new_visible_module() -> int | None:
                for candidate in self._all_windows():
                    try:
                        if (
                            candidate not in before_handles
                            and win32gui.GetClassName(candidate) == spec.class_name
                            and win32gui.IsWindowVisible(candidate)
                        ):
                            return candidate
                    except Exception:
                        continue
                return None

            hwnd = self._wait_for(new_visible_module, 10.0)
            if hwnd is None:
                new_dialogs = [
                    self._window_info(dialog)
                    for dialog in self._visible_dialogs()
                    if dialog not in before_dialogs
                ]
                detail = f"; dialogs: {new_dialogs}" if new_dialogs else ""
                raise TimeoutError(
                    f"WinJUPOS did not open a new {spec.class_name} window for {settings_path.name}{detail}"
                )
            time.sleep(0.4)
            new_dialogs = [
                self._window_info(dialog)
                for dialog in self._visible_dialogs()
                if dialog not in before_dialogs
            ]
            if new_dialogs:
                raise RuntimeError(f"WinJUPOS reported a modal dialog while opening the settings file: {new_dialogs}")
            if activate:
                self._activate(hwnd)
            window = self._window_info(hwnd)
            return {
                "path": str(settings_path),
                "extension": extension,
                "module": expected_module,
                "window": window,
                "status": self.get_status(),
            }

    def _visible_dialogs(self) -> list[int]:
        result = []
        for hwnd in self._all_windows():
            try:
                if (
                    win32gui.GetClassName(hwnd) == "#32770"
                    and win32gui.IsWindowVisible(hwnd)
                    and win32gui.GetAncestor(hwnd, win32con.GA_ROOT) == hwnd
                ):
                    result.append(hwnd)
            except Exception:
                pass
        return result

    @staticmethod
    def _descendants(hwnd: int) -> list[int]:
        handles: list[int] = []
        win32gui.EnumChildWindows(hwnd, lambda child, _: handles.append(child), None)
        return handles

    @staticmethod
    def _find_control_by_id(dialog: int, control_id: int, class_name: str | None = None) -> int | None:
        for child in WinJUPOSController._descendants(dialog):
            try:
                if (
                    win32gui.GetDlgCtrlID(child) == control_id
                    and (class_name is None or win32gui.GetClassName(child) == class_name)
                ):
                    return child
            except Exception:
                continue
        return None

    @staticmethod
    def _visible_controls_by_class(parent: int, class_name: str) -> list[int]:
        controls = []
        for child in WinJUPOSController._descendants(parent):
            try:
                if win32gui.GetClassName(child) == class_name and win32gui.IsWindowVisible(child):
                    controls.append(child)
            except Exception:
                continue
        controls.sort(key=lambda hwnd: (win32gui.GetWindowRect(hwnd)[1], win32gui.GetWindowRect(hwnd)[0]))
        return controls

    def _measurement_snapshot(self, module_hwnd: int) -> dict[str, Any]:
        masked = self._visible_controls_by_class(module_hwnd, "TMaskEdit")
        panels = self._visible_controls_by_class(module_hwnd, "TPanel")
        return {
            # VCL TMaskEdit can retain its pre-edit Win32 window text even
            # after keyboard entry has committed; ephemeris panels and the
            # owner-drawn status bar reflect the actual model value.
            "legacy_date_mask_text": win32gui.GetWindowText(masked[0]) if len(masked) > 0 else None,
            "legacy_time_mask_text": win32gui.GetWindowText(masked[1]) if len(masked) > 1 else None,
            "ephemeris": [
                win32gui.GetWindowText(panel)
                for panel in panels
                if re.match(r"^(?:CM[123]|CLat|X|Y|[NS]R|-->|<--)", win32gui.GetWindowText(panel))
            ],
        }

    def configure_image_measurement(
        self,
        utc_datetime: str,
        observer: str | None = None,
        image_info: str | None = None,
    ) -> dict[str, Any]:
        """Set the UTC timestamp and optional text metadata in the open measurement window."""
        try:
            parsed = datetime.fromisoformat(utc_datetime.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("utc_datetime must be ISO 8601, for example 2023-11-03T13:35:00Z") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        parsed = parsed.astimezone(timezone.utc)
        if image_info is not None and any(character in image_info for character in '<>:"/\\|?*'):
            raise ValueError(
                "image_info contains a Windows filename character that prevents WinJUPOS from opening its "
                "generated .ims save dialog"
            )
        with self._lock:
            status = self.get_status()
            if status["active_planet"] != "jupiter":
                raise RuntimeError("The active WinJUPOS body must be Jupiter")
            module_hwnd = self._find_class(MODULES["image_measurement"].class_name)
            if module_hwnd is None:
                raise RuntimeError("Image measurement is not open")
            page_controls = self._visible_controls_by_class(module_hwnd, "TPageControl")
            if len(page_controls) != 1:
                raise RuntimeError(f"Expected one measurement page control, found {len(page_controls)}")
            TabControlWrapper(page_controls[0]).select(0)
            time.sleep(0.2)
            masked = self._visible_controls_by_class(module_hwnd, "TMaskEdit")
            if len(masked) < 4:
                raise RuntimeError(f"Expected four visible measurement mask fields, found {len(masked)}")
            date_text = parsed.strftime("%Y/%m/%d")
            if parsed.microsecond or parsed.second % 6:
                raise ValueError("WinJUPOS image measurement time must be representable in 0.1-minute (6-second) steps")
            time_tenth = parsed.second // 6
            time_text = parsed.strftime("%H:%M.") + str(time_tenth)
            self._activate(module_hwnd)
            HwndWrapper(masked[0]).set_focus()
            # Ctrl+A and Backspace are global WinJUPOS adjustment shortcuts,
            # even while a VCL mask edit has focus. Select via EM_SETSEL and
            # type only digits so the input mask supplies its separators.
            win32gui.SendMessage(masked[0], win32con.EM_SETSEL, 0, -1)
            keyboard.send_keys(parsed.strftime("%Y%m%d"))
            HwndWrapper(masked[1]).set_focus()
            win32gui.SendMessage(masked[1], win32con.EM_SETSEL, 0, -1)
            keyboard.send_keys(parsed.strftime("%H%M") + str(time_tenth))
            HwndWrapper(masked[2]).set_focus()
            time.sleep(0.2)

            edits = self._visible_controls_by_class(module_hwnd, "TEdit")
            if observer is not None:
                if len(edits) < 1:
                    raise RuntimeError("Observer field was not found")
                EditWrapper(edits[0]).set_edit_text(observer)
            if image_info is not None:
                if len(edits) < 2:
                    raise RuntimeError("Image information field was not found")
                EditWrapper(edits[1]).set_edit_text(image_info)
            HwndWrapper(module_hwnd).set_focus()

            expected = self.get_central_meridian("jupiter", parsed.isoformat(), include_altitude=False)[
                "central_meridian_degrees"
            ]

            def committed() -> bool:
                snapshot = self._measurement_snapshot(module_hwnd)
                ephemeris = " ".join(snapshot["ephemeris"])
                return all(f"{expected[key]:.1f}" in ephemeris for key in ("I", "II", "III"))

            if not self._wait_for(committed, 5.0):
                raise RuntimeError(
                    "WinJUPOS did not commit the requested measurement timestamp or ephemeris: "
                    f"{self._measurement_snapshot(module_hwnd)}; expected CM {expected}"
                )
            return {
                "utc_datetime": parsed.isoformat().replace("+00:00", "Z"),
                "requested_display": {"date": date_text, "time": time_text},
                "central_meridian_degrees": expected,
                "measurement": self._measurement_snapshot(module_hwnd),
                "window": self._window_info(module_hwnd),
            }

    def save_image_measurement(self, path: str) -> dict[str, Any]:
        """Save the open image measurement to a new .ims file without overwriting."""
        with self._lock:
            destination = self.resolve_allowed_path(path, must_exist=False)
            if destination.suffix.lower() != ".ims":
                raise ValueError("Measurement destination must use the .ims extension")
            if destination.exists():
                raise FileExistsError(f"Refusing to overwrite an existing measurement: {destination}")
            if not destination.parent.is_dir():
                raise FileNotFoundError(f"Measurement destination directory does not exist: {destination.parent}")
            module_hwnd = self._find_class(MODULES["image_measurement"].class_name)
            if module_hwnd is None:
                raise RuntimeError("Image measurement is not open")
            page_controls = self._visible_controls_by_class(module_hwnd, "TPageControl")
            if len(page_controls) != 1:
                raise RuntimeError(f"Expected one measurement page control, found {len(page_controls)}")
            TabControlWrapper(page_controls[0]).select(0)
            time.sleep(0.2)
            dialog_result = self._choose_file_with_shortcut(module_hwnd, "F2", destination)
            saved = self._wait_for(lambda: destination.is_file() and destination.stat().st_size > 0, 8.0)
            if not saved:
                raise RuntimeError(f"WinJUPOS did not create the requested measurement file: {destination}")
            return {
                "path": str(destination),
                "size_bytes": destination.stat().st_size,
                "measurement": self._measurement_snapshot(module_hwnd),
                "file_dialog": dialog_result,
            }

    def close_module(self, module: str) -> dict[str, Any]:
        key = module.strip().lower()
        spec = MODULES.get(key)
        if spec is None:
            raise ValueError(f"Unknown module '{module}'. Call list_modules for supported names.")
        with self._lock:
            hwnd = self._find_class(spec.class_name)
            if hwnd is None:
                return {"module": key, "already_closed": True}
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            if not self._wait_for(lambda: not win32gui.IsWindow(hwnd), 5.0):
                raise RuntimeError(
                    f"Module '{key}' did not close. It may contain unsaved state or a blocking confirmation; "
                    "the MCP will not dismiss that prompt automatically."
                )
            return {"module": key, "already_closed": False, "closed": True}

    def _click_shortcut_button(self, module_hwnd: int, shortcut: str) -> None:
        shortcut = shortcut.upper()
        candidates = []
        for child in self._descendants(module_hwnd):
            try:
                text = win32gui.GetWindowText(child).upper()
                compact_text = re.sub(r"\s+", "", text)
                shortcut_matches = shortcut in compact_text
                # The measurement window exposes both "Open image (F7)" and
                # "Add image (Ctrl+F7)". A substring match must not select both.
                if shortcut == "F7" and "CTRL+F7" in compact_text:
                    shortcut_matches = False
                if (
                    win32gui.GetClassName(child) == "TBitBtn"
                    and shortcut_matches
                    and win32gui.IsWindowVisible(child)
                    and win32gui.IsWindowEnabled(child)
                ):
                    candidates.append(child)
            except Exception:
                continue
        if len(candidates) != 1:
            raise RuntimeError(
                f"Expected one enabled {shortcut} button in {win32gui.GetClassName(module_hwnd)}, found {len(candidates)}"
            )
        # Modal VCL button handlers must be posted; a synchronous BM_CLICK
        # blocks this controller thread inside the modal dialog loop.
        win32gui.PostMessage(candidates[0], win32con.BM_CLICK, 0, 0)

    def _choose_file_with_shortcut(self, module_hwnd: int, shortcut: str, path: Path) -> dict[str, Any]:
        before = set(self._visible_dialogs())
        self._activate(module_hwnd)
        self._click_shortcut_button(module_hwnd, shortcut)
        dialog = self._wait_for(
            lambda: next((hwnd for hwnd in self._visible_dialogs() if hwnd not in before), None),
            6.0,
        )
        if dialog is None:
            raise TimeoutError(f"The {shortcut} action did not open a file dialog")
        filename_edit = self._find_control_by_id(dialog, 1148, "Edit")
        ok_button = self._find_control_by_id(dialog, win32con.IDOK, "Button")
        if filename_edit is None or ok_button is None:
            raise RuntimeError(
                f"Unexpected modal dialog '{win32gui.GetWindowText(dialog)}'; refusing to guess its controls"
            )
        win32gui.SendMessage(filename_edit, win32con.WM_SETTEXT, 0, str(path))
        # A posted BM_CLICK leaves the legacy common dialog open on this VCL
        # build; synchronous SendMessage reliably invokes the Open action.
        win32gui.SendMessage(ok_button, win32con.BM_CLICK, 0, 0)
        closed = bool(self._wait_for(lambda: not win32gui.IsWindow(dialog), 10.0))
        time.sleep(0.4)
        remaining = [
            self._window_info(hwnd)
            for hwnd in self._visible_dialogs()
            if hwnd != dialog and hwnd not in before
        ]
        if not closed:
            raise TimeoutError(
                f"WinJUPOS did not close the {shortcut} file dialog after submitting {path.name}; "
                "the image load is not confirmed"
            )
        if remaining:
            raise RuntimeError(f"WinJUPOS reported a modal dialog while loading {path.name}: {remaining}")
        return {"dialog_closed": closed, "remaining_dialogs": remaining}

    def open_image_for_measurement(self, path: str) -> dict[str, Any]:
        with self._lock:
            image_path = self.resolve_allowed_path(path, must_exist=True)
            if image_path.suffix.lower() not in IMAGE_EXTENSIONS:
                raise ValueError(f"Unsupported image extension '{image_path.suffix}'.")
            existing = self._find_class(MODULES["image_measurement"].class_name)
            if existing:
                raise RuntimeError(
                    "Image measurement is already open. Close it manually after reviewing or saving the "
                    "current measurement, then call open_image_for_measurement again. Refusing to replace "
                    "potentially unsaved work."
                )
            module_result = self.open_module("image_measurement", activate=True)
            if module_result["already_open"]:
                raise RuntimeError(
                    "Image measurement opened concurrently. Refusing to load a new image into an existing window."
                )
            module_hwnd = module_result["window"]["handle"]
            dialog_result = self._choose_file_with_shortcut(module_hwnd, "F7", image_path)
            return {
                "path": str(image_path),
                "module": "image_measurement",
                "file_dialog": dialog_result,
                "load_submitted": True,
                "visual_verification_required": True,
                "window": self._window_info(module_hwnd),
                "next_step": (
                    "Call capture_window('image_measurement'), then review the displayed image, metadata, and "
                    "outline alignment before saving an .ims file."
                ),
            }

    def auto_align_jupiter(self) -> dict[str, Any]:
        with self._lock:
            status = self.get_status()
            if status["active_planet"] != "jupiter":
                raise RuntimeError("Automatic F11 outline alignment is supported only when Jupiter is active")
            module_hwnd = self._find_class(MODULES["image_measurement"].class_name)
            if module_hwnd is None:
                raise RuntimeError("Image measurement is not open")
            page_controls = self._visible_controls_by_class(module_hwnd, "TPageControl")
            if len(page_controls) != 1:
                raise RuntimeError(f"Expected one measurement page control, found {len(page_controls)}")
            TabControlWrapper(page_controls[0]).select(1)
            time.sleep(0.2)
            self._activate(module_hwnd)
            HwndWrapper(module_hwnd).set_focus()
            keyboard.send_keys("{F11}")
            time.sleep(0.8)
            return {
                "triggered": True,
                "module": "image_measurement",
                "warning": "F11 is only an initial fit. Visually verify the outline before saving the measurement.",
                "window": self._window_info(module_hwnd),
            }

    def ensure_jupiter_north_up(self) -> dict[str, Any]:
        """Ensure a measured Jupiter image uses WinJUPOS's north-up orientation."""
        with self._lock:
            status = self.get_status()
            if status["active_planet"] != "jupiter":
                raise RuntimeError("North-up orientation correction is supported only when Jupiter is active")
            module_hwnd = self._find_class(MODULES["image_measurement"].class_name)
            if module_hwnd is None:
                raise RuntimeError("Image measurement is not open")
            page_controls = self._visible_controls_by_class(module_hwnd, "TPageControl")
            if len(page_controls) != 1:
                raise RuntimeError(f"Expected one measurement page control, found {len(page_controls)}")
            measurement_pages = TabControlWrapper(page_controls[0])
            # WinJUPOS processes outline-adjustment keys only while the Adjust
            # tab is selected, even though the NR/SR indicator is always shown.
            measurement_pages.select(1)
            time.sleep(0.2)

            def orientation() -> str | None:
                texts = {
                    win32gui.GetWindowText(panel).strip().upper()
                    for panel in self._visible_controls_by_class(module_hwnd, "TPanel")
                }
                if "NR" in texts:
                    return "north_up"
                if "SR" in texts:
                    return "south_up"
                return None

            before = orientation()
            if before is None:
                raise RuntimeError("WinJUPOS did not expose an NR/SR orientation indicator")
            corrected = before == "south_up"
            if corrected:
                self._activate(module_hwnd)
                HwndWrapper(module_hwnd).set_focus()
                keyboard.send_keys("{BACKSPACE}")
                if not self._wait_for(lambda: orientation() == "north_up", 3.0):
                    raise RuntimeError("WinJUPOS did not switch the Jupiter measurement from SR to NR orientation")
                time.sleep(0.2)
            measurement_pages.select(0)
            time.sleep(0.2)
            return {
                "orientation_before": before,
                "orientation_after": orientation(),
                "corrected_with_180_degree_flip": corrected,
                "measurement": self._measurement_snapshot(module_hwnd),
                "window": self._window_info(module_hwnd),
            }

    def add_derotation_measurements(self, paths: list[str]) -> dict[str, Any]:
        """Add existing .ims files to the open image-de-rotation module."""
        if not paths:
            raise ValueError("At least one .ims path is required")
        with self._lock:
            measurements: list[Path] = []
            for raw_path in paths:
                measurement = self.resolve_allowed_path(raw_path, must_exist=True)
                if measurement.suffix.lower() != ".ims":
                    raise ValueError(f"De-rotation measurement must use the .ims extension: {measurement}")
                measurements.append(measurement)
            if len(set(measurements)) != len(measurements):
                raise ValueError("Duplicate .ims paths are not allowed in one add request")

            module_hwnd = self._find_class(MODULES["derotation_images"].class_name)
            if module_hwnd is None:
                raise RuntimeError("De-rotation of images is not open")
            module_left, module_top, _, _ = win32gui.GetWindowRect(module_hwnd)
            edit_candidates = [
                button
                for button in self._visible_controls_by_class(module_hwnd, "TBitBtn")
                if 35 <= win32gui.GetWindowRect(button)[1] - module_top <= 95
            ]
            if len(edit_candidates) < 2:
                raise RuntimeError("WinJUPOS de-rotation Edit button was not found")
            edit_button = max(edit_candidates, key=lambda button: win32gui.GetWindowRect(button)[0])
            submitted: list[str] = []

            for measurement in measurements:
                before_popups: set[int] = set()
                win32gui.EnumWindows(
                    lambda hwnd, _: before_popups.add(hwnd)
                    if win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == "#32768"
                    else None,
                    None,
                )
                before_dialogs = set(self._visible_dialogs())
                self._activate(module_hwnd)
                win32gui.PostMessage(edit_button, win32con.BM_CLICK, 0, 0)

                def new_popup() -> int | None:
                    found: list[int] = []
                    win32gui.EnumWindows(
                        lambda hwnd, _: found.append(hwnd)
                        if (
                            hwnd not in before_popups
                            and win32gui.IsWindowVisible(hwnd)
                            and win32gui.GetClassName(hwnd) == "#32768"
                        )
                        else None,
                        None,
                    )
                    return found[0] if found else None

                popup = self._wait_for(new_popup, 3.0)
                if popup is None:
                    raise RuntimeError("WinJUPOS Edit menu did not open")
                menu_handle = win32gui.SendMessage(popup, 0x01E1, 0, 0)  # MN_GETHMENU
                item_count = win32gui.GetMenuItemCount(menu_handle) if menu_handle else 0
                if item_count < 1:
                    keyboard.send_keys("{ESC}")
                    raise RuntimeError("WinJUPOS Edit menu did not expose its Add command")
                # In an empty list Add is the first command; once rows exist,
                # Open precedes it. WinJUPOS 12.4.1 exposes Add as command 149,
                # so resolve that command instead of relying on row position.
                add_items = [
                    index
                    for index in range(item_count)
                    if win32gui.GetMenuItemID(menu_handle, index) == 149
                ]
                if len(add_items) != 1:
                    keyboard.send_keys("{ESC}")
                    raise RuntimeError(f"Expected one WinJUPOS Add command, found {len(add_items)}")
                success, item_rect = win32gui.GetMenuItemRect(0, menu_handle, add_items[0])
                if not success:
                    keyboard.send_keys("{ESC}")
                    raise RuntimeError("WinJUPOS did not expose the Add command rectangle")
                mouse.click(
                    coords=(
                        (item_rect[0] + item_rect[2]) // 2,
                        (item_rect[1] + item_rect[3]) // 2,
                    )
                )

                dialog = self._wait_for(
                    lambda: next((hwnd for hwnd in self._visible_dialogs() if hwnd not in before_dialogs), None),
                    5.0,
                )
                if dialog is None:
                    raise RuntimeError("WinJUPOS Add measurement command did not open a file dialog")
                filename_edit = self._find_control_by_id(dialog, 1148, "Edit")
                ok_button = self._find_control_by_id(dialog, win32con.IDOK, "Button")
                if filename_edit is None or ok_button is None:
                    raise RuntimeError(
                        f"Unexpected modal dialog '{win32gui.GetWindowText(dialog)}'; refusing to guess its controls"
                    )
                win32gui.SendMessage(filename_edit, win32con.WM_SETTEXT, 0, str(measurement))
                win32gui.SendMessage(ok_button, win32con.BM_CLICK, 0, 0)
                if not self._wait_for(lambda: not win32gui.IsWindow(dialog), 10.0):
                    raise TimeoutError(f"WinJUPOS did not close the Add measurement dialog for {measurement.name}")
                time.sleep(0.5)
                unexpected = [
                    self._window_info(hwnd)
                    for hwnd in self._visible_dialogs()
                    if hwnd not in before_dialogs and hwnd != dialog
                ]
                if unexpected:
                    raise RuntimeError(f"WinJUPOS reported a modal dialog while adding {measurement.name}: {unexpected}")
                submitted.append(str(measurement))

            compile_buttons = [
                button
                for button in self._visible_controls_by_class(module_hwnd, "TBitBtn")
                if "F12" in win32gui.GetWindowText(button).upper()
            ]
            return {
                "submitted": submitted,
                "count": len(submitted),
                "compile_enabled": bool(compile_buttons and win32gui.IsWindowEnabled(compile_buttons[0])),
                "window": self._window_info(module_hwnd),
                "visual_verification_required": True,
            }

    def set_derotation_ld_values(self, values: list[float]) -> dict[str, Any]:
        """Set one LD value per de-rotation list row through the grid's native spin control."""
        if not values:
            raise ValueError("At least one LD value is required")
        desired: list[Decimal] = []
        for value in values:
            try:
                normalized = Decimal(str(value)).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError) as exc:
                raise ValueError(f"Invalid LD value: {value}") from exc
            if normalized < Decimal("0.00") or normalized > Decimal("1.00"):
                raise ValueError("LD values must be between 0.00 and 1.00")
            desired.append(normalized)

        with self._lock:
            module_hwnd = self._find_class(MODULES["derotation_images"].class_name)
            if module_hwnd is None:
                raise RuntimeError("De-rotation of images is not open")
            grids = self._visible_controls_by_class(module_hwnd, "TStringGrid")
            if len(grids) != 1:
                raise RuntimeError(f"Expected one de-rotation measurement grid, found {len(grids)}")
            grid = grids[0]
            _, _, grid_width, _ = win32gui.GetClientRect(grid)
            if grid_width <= 0:
                raise RuntimeError("WinJUPOS de-rotation grid has no client area")

            actual: list[str] = []
            # WinJUPOS's string grid uses a 35-pixel fixed header and row
            # height at the current application scale. Selecting the LD cell
            # exposes a native TSpinButton whose value is readable and whose
            # arrows can be driven without typing into the owner-drawn grid.
            row_height = 35
            ld_x = int(grid_width * 0.90)
            for row_index, target in enumerate(desired):
                row_y = int((row_index + 1.5) * row_height)
                select_point = win32api.MAKELONG(ld_x, row_y)
                win32gui.SendMessage(grid, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, select_point)
                win32gui.SendMessage(grid, win32con.WM_LBUTTONUP, 0, select_point)

                def active_spin() -> int | None:
                    return next(
                        (
                            spin
                            for spin in self._visible_controls_by_class(module_hwnd, "TSpinButton")
                            if win32gui.GetWindowText(spin).strip()
                        ),
                        None,
                    )

                spin = self._wait_for(active_spin, 2.0)
                if spin is None:
                    raise RuntimeError(f"WinJUPOS did not expose the LD editor for row {row_index + 1}")
                try:
                    current = Decimal(win32gui.GetWindowText(spin).strip()).quantize(Decimal("0.01"))
                except InvalidOperation as exc:
                    raise RuntimeError(
                        f"WinJUPOS returned an invalid LD value for row {row_index + 1}: "
                        f"{win32gui.GetWindowText(spin)!r}"
                    ) from exc
                delta_steps = int((target - current) / Decimal("0.01"))
                if abs(delta_steps) > 100:
                    raise RuntimeError(f"LD adjustment for row {row_index + 1} exceeds the guarded 100-step limit")
                _, _, spin_width, spin_height = win32gui.GetClientRect(spin)
                arrow_y = spin_height // 4 if delta_steps > 0 else spin_height * 3 // 4
                arrow_point = win32api.MAKELONG(spin_width // 2, arrow_y)
                for _ in range(abs(delta_steps)):
                    win32gui.SendMessage(spin, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, arrow_point)
                    win32gui.SendMessage(spin, win32con.WM_LBUTTONUP, 0, arrow_point)
                    time.sleep(0.02)

                def spin_reached_target() -> bool:
                    try:
                        return Decimal(win32gui.GetWindowText(spin).strip()).quantize(Decimal("0.01")) == target
                    except InvalidOperation:
                        return False

                self._wait_for(spin_reached_target, 2.0)
                final_text = win32gui.GetWindowText(spin).strip()
                try:
                    final_value = Decimal(final_text).quantize(Decimal("0.01"))
                except InvalidOperation as exc:
                    raise RuntimeError(f"WinJUPOS returned an invalid final LD value: {final_text!r}") from exc
                if final_value != target:
                    raise RuntimeError(
                        f"WinJUPOS LD row {row_index + 1} ended at {final_value}, expected {target}"
                    )
                actual.append(f"{final_value:.2f}")
            return {
                "ld_values": actual,
                "row_count": len(actual),
                "window": self._window_info(module_hwnd),
                "visual_verification_required": True,
            }

    def configure_derotation_output(
        self,
        destination_directory: str,
        filename: str,
        image_size: int = 448,
        north_up: bool = True,
    ) -> dict[str, Any]:
        """Configure a new PNG output for the open image-de-rotation module."""
        if not filename or Path(filename).name != filename:
            raise ValueError("filename must be a plain filename without directory components")
        if any(character in filename for character in '<>:"/\\|?*'):
            raise ValueError("filename contains a Windows-invalid character")
        if Path(filename).suffix.lower() != ".png":
            raise ValueError("The guarded de-rotation output currently requires a .png filename")
        if image_size < 64 or image_size > 4096:
            raise ValueError("image_size must be between 64 and 4096 pixels")
        with self._lock:
            destination = self.resolve_allowed_path(destination_directory, must_exist=True)
            if not destination.is_dir():
                raise NotADirectoryError(f"De-rotation destination is not a directory: {destination}")
            output = self.resolve_allowed_path(destination / filename, must_exist=False)
            if output.exists():
                raise FileExistsError(f"Refusing to overwrite an existing de-rotation output: {output}")
            module_hwnd = self._find_class(MODULES["derotation_images"].class_name)
            if module_hwnd is None:
                raise RuntimeError("De-rotation of images is not open")

            edits = self._visible_controls_by_class(module_hwnd, "TEdit")
            if len(edits) != 4:
                raise RuntimeError(f"Expected four de-rotation text fields, found {len(edits)}")
            for edit_hwnd, value in ((edits[0], str(destination)), (edits[1], filename)):
                edit = EditWrapper(edit_hwnd)
                edit.set_edit_text(value)
                edit.set_focus()
                # VCL renders WM_SETTEXT immediately but may not update the
                # backing de-rotation recipe until it sees a keyboard edit.
                # Append and remove a harmless sentinel to commit the exact
                # displayed value without using Ctrl+A/Backspace shortcuts.
                keyboard.send_keys("{END}x{LEFT}{DELETE}")

            size_edits = self._visible_controls_by_class(module_hwnd, "TSpinEdit")
            if len(size_edits) != 1:
                raise RuntimeError(f"Expected one image-size field, found {len(size_edits)}")
            EditWrapper(size_edits[0]).set_edit_text(str(image_size))
            HwndWrapper(edits[2]).set_focus()
            time.sleep(0.3)

            combos = self._visible_controls_by_class(module_hwnd, "TComboBox")
            if len(combos) != 1:
                raise RuntimeError(f"Expected one image-type selector, found {len(combos)}")
            image_type = ComboBoxWrapper(combos[0]).selected_text()
            if "PNG" not in image_type.upper() or "48" not in image_type:
                raise RuntimeError(f"Expected WinJUPOS 48-bit PNG output type, found {image_type!r}")

            orientation_buttons = self._visible_controls_by_class(module_hwnd, "TGroupButton")
            if len(orientation_buttons) != 2:
                raise RuntimeError(f"Expected two image-orientation buttons, found {len(orientation_buttons)}")
            target_button = min(orientation_buttons, key=lambda button: win32gui.GetWindowRect(button)[1])
            if not north_up:
                target_button = max(orientation_buttons, key=lambda button: win32gui.GetWindowRect(button)[1])
            win32gui.SendMessage(target_button, win32con.BM_CLICK, 0, 0)
            if not self._wait_for(
                lambda: win32gui.SendMessage(target_button, win32con.BM_GETCHECK, 0, 0) == win32con.BST_CHECKED,
                2.0,
            ):
                raise RuntimeError("WinJUPOS did not accept the requested image orientation")
            time.sleep(0.5)

            compile_buttons = [
                button
                for button in self._visible_controls_by_class(module_hwnd, "TBitBtn")
                if "F12" in win32gui.GetWindowText(button).upper()
            ]
            return {
                "destination_directory": str(destination),
                "filename": filename,
                "output_path": str(output),
                "image_size": image_size,
                "image_type": image_type,
                "orientation": "north_up" if north_up else "south_up",
                "compile_enabled": bool(compile_buttons and win32gui.IsWindowEnabled(compile_buttons[0])),
                "window": self._window_info(module_hwnd),
                "visual_verification_required": True,
            }

    def save_derotation_settings(self, path: str) -> dict[str, Any]:
        """Save the open image-de-rotation recipe to a new .icm file."""
        with self._lock:
            destination = self.resolve_allowed_path(path, must_exist=False)
            if destination.suffix.lower() != ".icm":
                raise ValueError("De-rotation settings destination must use the .icm extension")
            if destination.exists():
                raise FileExistsError(f"Refusing to overwrite existing de-rotation settings: {destination}")
            if not destination.parent.is_dir():
                raise FileNotFoundError(f"Settings destination directory does not exist: {destination.parent}")
            module_hwnd = self._find_class(MODULES["derotation_images"].class_name)
            if module_hwnd is None:
                raise RuntimeError("De-rotation of images is not open")
            dialog_result = self._choose_file_with_shortcut(module_hwnd, "F2", destination)
            if not self._wait_for(lambda: destination.is_file() and destination.stat().st_size > 0, 8.0):
                raise RuntimeError(f"WinJUPOS did not create the requested .icm file: {destination}")
            return {
                "path": str(destination),
                "size_bytes": destination.stat().st_size,
                "file_dialog": dialog_result,
            }

    def execute_image_derotation(self, output_path: str) -> dict[str, Any]:
        """Run F12 for a pre-reviewed configuration and require a new output file."""
        with self._lock:
            output = self.resolve_allowed_path(output_path, must_exist=False)
            if output.suffix.lower() != ".png":
                raise ValueError("The guarded de-rotation execution currently requires a .png output")
            if output.exists():
                raise FileExistsError(f"Refusing to overwrite an existing de-rotation output: {output}")
            if not output.parent.is_dir():
                raise FileNotFoundError(f"Output directory does not exist: {output.parent}")
            module_hwnd = self._find_class(MODULES["derotation_images"].class_name)
            if module_hwnd is None:
                raise RuntimeError("De-rotation of images is not open")
            compile_buttons = [
                button
                for button in self._visible_controls_by_class(module_hwnd, "TBitBtn")
                if "F12" in win32gui.GetWindowText(button).upper()
            ]
            if len(compile_buttons) != 1 or not win32gui.IsWindowEnabled(compile_buttons[0]):
                raise RuntimeError("WinJUPOS Compile image (F12) is not enabled")
            before_dialogs = set(self._visible_dialogs())
            before_pngs = {path.resolve(strict=False) for path in output.parent.glob("*.png")}
            self._activate(module_hwnd)
            win32gui.PostMessage(compile_buttons[0], win32con.BM_CLICK, 0, 0)

            def created_png() -> Path | None:
                if output.is_file() and output.stat().st_size > 0:
                    return output
                new_pngs = [
                    path
                    for path in output.parent.glob("*.png")
                    if path.resolve(strict=False) not in before_pngs and path.stat().st_size > 0
                ]
                return new_pngs[0] if len(new_pngs) == 1 else None

            actual_output = self._wait_for(created_png, 45.0)
            if actual_output is None:
                dialogs = [
                    self._window_info(hwnd)
                    for hwnd in self._visible_dialogs()
                    if hwnd not in before_dialogs
                ]
                new_pngs = [
                    str(path)
                    for path in output.parent.glob("*.png")
                    if path.resolve(strict=False) not in before_pngs
                ]
                raise RuntimeError(
                    f"WinJUPOS did not create one unambiguous new PNG for {output.name}; "
                    f"new PNGs: {new_pngs}; new dialogs: {dialogs}"
                )
            time.sleep(0.5)
            return {
                "requested_output_path": str(output),
                "output_path": str(actual_output),
                "size_bytes": actual_output.stat().st_size,
                "winjupos_automatic_filename": actual_output != output,
                "created": True,
                "window": self._window_info(module_hwnd),
            }

    def repair_derotation_satellites(
        self,
        derotated_path: str,
        source_paths: list[str],
        frame_utc_datetimes: list[str],
        reference_utc_datetime: str,
        output_path: str,
        feature_tracks: list[dict[str, Any]],
        blur_radius: float = 5.5,
    ) -> dict[str, Any]:
        """Remove moon/shadow trails and restore real single-frame detail at the reference time."""
        with self._lock:
            derotated = self.resolve_allowed_path(derotated_path, must_exist=True)
            sources = [self.resolve_allowed_path(path, must_exist=True) for path in source_paths]
            output = self.resolve_allowed_path(output_path, must_exist=False)
            if derotated.suffix.lower() != ".png":
                raise ValueError("The de-rotated input must be a PNG")
            if output.suffix.lower() != ".png":
                raise ValueError("The repaired output must use the .png extension")
            if output.exists():
                raise FileExistsError(f"Refusing to overwrite an existing satellite-repair output: {output}")
            if not output.parent.is_dir():
                raise FileNotFoundError(f"Output directory does not exist: {output.parent}")
            if output == derotated or output in sources:
                raise ValueError("The repaired output must be a new path distinct from every input")
            for source in sources:
                if source.suffix.lower() not in IMAGE_EXTENSIONS:
                    raise ValueError(f"Unsupported source image extension: {source.suffix}")
            return repair_satellite_trails(
                derotated_path=derotated,
                source_paths=sources,
                frame_utc_datetimes=frame_utc_datetimes,
                reference_utc_datetime=reference_utc_datetime,
                output_path=output,
                feature_tracks=feature_tracks,
                blur_radius=blur_radius,
            )

    def capture_window(self, target: str = "main") -> Path:
        key = target.strip().lower()
        with self._lock:
            if key == "main":
                hwnd = self.ensure_running(activate=True)["main_window"]["handle"]
            else:
                spec = MODULES.get(key)
                if spec is None:
                    raise ValueError("target must be 'main' or a module key from list_modules")
                hwnd = self._find_class(spec.class_name)
                if hwnd is None:
                    raise RuntimeError(f"Module '{key}' is not open")
                self._activate(hwnd)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            output = self.artifacts_dir / f"winjupos-{key}-{stamp}.png"
            HwndWrapper(hwnd).capture_as_image().save(output, format="PNG")
            screenshots = sorted(
                self.artifacts_dir.glob("winjupos-*.png"),
                key=lambda path: path.stat().st_mtime_ns,
            )
            for expired in screenshots[: -self.max_artifacts]:
                try:
                    expired.unlink()
                except OSError:
                    LOGGER.warning("Could not prune old WinJUPOS screenshot: %s", expired)
            return output

    def list_settings_files(
        self,
        directory: str,
        extensions: list[str] | None = None,
        recursive: bool = False,
        limit: int = 200,
    ) -> dict[str, Any]:
        root = self.resolve_allowed_path(directory, must_exist=True)
        if not root.is_dir():
            raise NotADirectoryError(root)
        if limit < 1 or limit > 1000:
            raise ValueError("limit must be between 1 and 1000")
        requested = extensions or [".ims", ".mcs", ".icm", ".ics", ".drs", ".wjm"]
        normalized = {item.lower() if item.startswith(".") else f".{item.lower()}" for item in requested}
        invalid = normalized - set(SETTINGS_EXTENSIONS)
        if invalid:
            raise ValueError(f"Unsupported extensions: {', '.join(sorted(invalid))}")
        iterator = root.rglob("*") if recursive else root.glob("*")
        files = []
        for path in iterator:
            if path.is_file() and path.suffix.lower() in normalized:
                resolved = path.resolve()
                if not any(self._common_path_contains(resolved, allowed) for allowed in self.allowed_roots):
                    continue
                stat = resolved.stat()
                files.append(
                    {
                        "path": str(resolved),
                        "extension": resolved.suffix.lower(),
                        "size_bytes": stat.st_size,
                        "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                    }
                )
                if len(files) >= limit:
                    break
        files.sort(key=lambda item: item["path"].casefold())
        return {"directory": str(root), "recursive": recursive, "count": len(files), "files": files}

    def inspect_settings_file(self, path: str) -> dict[str, Any]:
        settings_path = self.resolve_allowed_path(path, must_exist=True)
        extension = settings_path.suffix.lower()
        if extension not in SETTINGS_EXTENSIONS:
            raise ValueError(f"Not a supported WinJUPOS settings file: {settings_path}")
        data = settings_path.read_bytes()
        ascii_strings = [
            match.decode("ascii", errors="replace")
            for match in re.findall(rb"[\x20-\x7e]{5,}", data[: 1024 * 1024])[:40]
        ]
        utf16_strings = []
        for match in re.findall(rb"(?:[\x20-\x7e]\x00){5,}", data[: 1024 * 1024])[:20]:
            utf16_strings.append(match.decode("utf-16le", errors="replace"))
        stat = settings_path.stat()
        return {
            "path": str(settings_path),
            "extension": extension,
            "size_bytes": stat.st_size,
            "modified": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            "sha256": hashlib.sha256(data).hexdigest(),
            "header_hex": data[:32].hex(" "),
            "embedded_ascii_strings": ascii_strings,
            "embedded_utf16_strings": utf16_strings,
            "note": "WinJUPOS settings are proprietary binary files; this tool does not rewrite them.",
        }

    def get_central_meridian(
        self,
        body: str,
        utc_datetime: str,
        longitude_east: float | None = None,
        latitude_north: float | None = None,
        include_altitude: bool = False,
    ) -> dict[str, Any]:
        key = body.strip().lower()
        if key not in CLI_BODIES:
            raise ValueError(f"Unsupported body '{body}'. Choose one of: {', '.join(CLI_BODIES)}")
        try:
            parsed = datetime.fromisoformat(utc_datetime.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("utc_datetime must be ISO 8601, for example 2026-08-03T12:00:00Z") from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        parsed = parsed.astimezone(timezone.utc)
        if (longitude_east is None) != (latitude_north is None):
            raise ValueError("longitude_east and latitude_north must be supplied together")
        if longitude_east is not None and not -180.0 <= longitude_east <= 180.0:
            raise ValueError("longitude_east must be between -180 and 180 degrees")
        if latitude_north is not None and not -90.0 <= latitude_north <= 90.0:
            raise ValueError("latitude_north must be between -90 and 90 degrees")

        self._validate_installation()
        display_name = CLI_BODIES[key]
        time_arg = parsed.strftime("/GetCM:%Y-%m-%d_%H:%M:%S")
        command = [str(self.exe), display_name, time_arg]
        if include_altitude:
            command.append("/GetAlt")
        if longitude_east is not None and latitude_north is not None:
            command.extend([f"/GeoLong:{longitude_east:+.8g}", f"/GeoLat:{latitude_north:+.8g}"])
        completed = subprocess.run(
            command,
            cwd=str(self.install_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
        # WinJUPOS documents stdout as ANSI. On this Chinese Windows host the
        # degree sign is emitted as CP936 bytes, so use the active Windows ANSI
        # codec instead of assuming Western CP1252.
        raw = completed.stdout.decode("mbcs", errors="replace").strip()
        raw = raw.replace("\r", " ").replace("\n", " ")
        values = {}
        for system, value in re.findall(r"CM(?:\s+(I{1,3}))?\s*=\s*([-+]?\d+(?:\.\d+)?)", raw):
            values[system or "primary"] = float(value)
        altitude_match = re.search(r"Alt\.\s*=\s*([-+]?\d+(?:\.\d+)?)", raw)
        return {
            "body": key,
            "utc_datetime": parsed.isoformat().replace("+00:00", "Z"),
            "longitude_east": longitude_east,
            "latitude_north": latitude_north,
            "central_meridian_degrees": values,
            "altitude_degrees": float(altitude_match.group(1)) if altitude_match else None,
            "raw_output": raw,
            "exit_code": completed.returncode,
        }
