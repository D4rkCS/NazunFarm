"""Grabar pantalla: records the user's clicks, drags, scrolls and special keys on the game window,
together with screenshots of the game, so a menu path can be replayed by a farmer later.

Output: scripts/recordings/<YYYYMMDD-HHMMSS>/
    session.json       window size, DPI scale and recorder settings
    events.jsonl       one JSON line per event (flushed immediately, safe to stop at any time)
    frames/            raw game screenshots (same space as `capture_window()`, ready to crop templates)
    marked/            the same click frames with the click drawn on top (for review)

Coordinates in events.jsonl are relative to the top-left of the game capture (`x`, `y`), i.e. the
same space that `click_im(point, window_location)` uses. Character keys are NOT recorded on purpose,
so typed passwords never end up in a recording.
"""

import argparse
import ctypes
import json
import os
import queue
import sys
import threading
import time
from datetime import datetime

# DPI-aware before anything reads window rectangles, so the mouse hook and GetWindowRect agree
try:
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ERROR_LOG = os.path.join(SCRIPT_DIR, "recordings", "_error.log")


def _log_crash(exc_text: str):
    """Write the error to recordings/_error.log so it can be read without seeing the console."""
    try:
        os.makedirs(os.path.dirname(ERROR_LOG), exist_ok=True)
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            stamp = datetime.now().isoformat(timespec="seconds")
            f.write(f"--- {stamp} | Python {sys.version.split()[0]} | {sys.executable}\n")
            f.write(exc_text + "\n")
    except OSError:
        pass
    print(exc_text)
    print(f"[ERROR] Detalle guardado en {ERROR_LOG}")


try:
    import cv2
    import numpy as np
    import win32gui
    from pynput import keyboard, mouse
    from utilities.capture_window import capture_window, find_game_window
except Exception:  # Missing dependency on this PC: leave a trace instead of closing silently
    import traceback

    _log_crash(traceback.format_exc() + "\nSolución: python -m pip install -r requirements.txt (carpeta principal del bot)")
    sys.exit(1)

DRAG_MIN_PIXELS = 12
RECORDED_KEYS = {
    keyboard.Key.esc: "esc",
    keyboard.Key.enter: "enter",
    keyboard.Key.backspace: "backspace",
    keyboard.Key.tab: "tab",
    keyboard.Key.space: "space",
    keyboard.Key.up: "up",
    keyboard.Key.down: "down",
    keyboard.Key.left: "left",
    keyboard.Key.right: "right",
}


class ScreenRecorder:
    def __init__(self, output_root: str, interval: float, diff_threshold: float):
        self.start_time = time.monotonic()
        self.session_dir = os.path.join(output_root, datetime.now().strftime("%Y%m%d-%H%M%S"))
        self.frames_dir = os.path.join(self.session_dir, "frames")
        self.marked_dir = os.path.join(self.session_dir, "marked")
        os.makedirs(self.frames_dir, exist_ok=True)
        os.makedirs(self.marked_dir, exist_ok=True)

        self.interval = interval
        self.diff_threshold = diff_threshold
        self.events_file = open(os.path.join(self.session_dir, "events.jsonl"), "a", encoding="utf-8")
        self.lock = threading.Lock()
        self.save_queue: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()

        self.event_count = 0
        self.frame_count = 0
        self.last_periodic_small: np.ndarray | None = None
        self.pending_press: dict | None = None

    # ---------- helpers ----------
    def elapsed(self) -> float:
        return round(time.monotonic() - self.start_time, 3)

    def grab(self):
        """Capture the game window; returns (image, origin) or (None, None)."""
        try:
            return capture_window()
        except Exception as exc:
            print(f"[WARN] No se pudo capturar la ventana del juego: {exc}")
            return None, None

    def next_frame_name(self, kind: str) -> str:
        with self.lock:
            self.frame_count += 1
            return f"{self.frame_count:05d}_{kind}.png"

    def write_event(self, event: dict):
        with self.lock:
            self.event_count += 1
            event = {"n": self.event_count, "t": self.elapsed(), **event}
            self.events_file.write(json.dumps(event, ensure_ascii=False) + "\n")
            self.events_file.flush()
        return event

    def to_game(self, x: int, y: int, origin) -> tuple[int, int, bool]:
        gx, gy = int(x - origin[0]), int(y - origin[1])
        hwnd = find_game_window()
        inside = False
        if hwnd:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            inside = left <= x < right and top <= y < bottom
        return gx, gy, inside

    # ---------- saver thread ----------
    def saver_loop(self):
        while not (self.stop_event.is_set() and self.save_queue.empty()):
            try:
                path, image = self.save_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                cv2.imwrite(path, image)
            except Exception as exc:
                print(f"[WARN] No se pudo guardar {path}: {exc}")

    def queue_frame(self, image: np.ndarray, kind: str, mark: list[tuple] | None = None) -> str:
        name = self.next_frame_name(kind)
        self.save_queue.put((os.path.join(self.frames_dir, name), image))
        if mark:
            marked = image.copy()
            for i, (x, y) in enumerate(mark):
                cv2.circle(marked, (x, y), 18, (0, 0, 255), 3)
                cv2.circle(marked, (x, y), 3, (0, 0, 255), -1)
                if i > 0:
                    cv2.arrowedLine(marked, mark[i - 1], (x, y), (0, 0, 255), 3, tipLength=0.08)
            self.save_queue.put((os.path.join(self.marked_dir, name), marked))
        return name

    # ---------- periodic frames ----------
    def periodic_loop(self):
        while not self.stop_event.wait(self.interval):
            hwnd = find_game_window()
            if not hwnd or win32gui.GetForegroundWindow() != hwnd:
                continue  # The capture copies whatever is on top: only record while the game is in front
            image, _ = self.grab()
            if image is None:
                continue
            small = cv2.resize(image, (image.shape[1] // 4, image.shape[0] // 4)).astype(np.int16)
            if self.last_periodic_small is not None and self.last_periodic_small.shape == small.shape:
                if float(np.mean(np.abs(small - self.last_periodic_small))) < self.diff_threshold:
                    continue
            self.last_periodic_small = small
            name = self.queue_frame(image, "screen")
            self.write_event({"type": "screen", "frame": name})

    # ---------- mouse ----------
    def on_click(self, x, y, button, pressed):
        if pressed:
            image, origin = self.grab()
            self.pending_press = {"x": x, "y": y, "button": button.name, "image": image, "origin": origin}
            return

        press = self.pending_press
        self.pending_press = None
        if press is None or press["image"] is None:
            return

        origin = press["origin"]
        gx, gy, inside = self.to_game(press["x"], press["y"], origin)
        if not inside:
            return  # Clicks outside the game (e.g. on the NazunFarming window) are ignored

        ex, ey, _ = self.to_game(x, y, origin)
        is_drag = abs(ex - gx) + abs(ey - gy) >= DRAG_MIN_PIXELS
        kind = "drag" if is_drag else "click"
        points = [(gx, gy), (ex, ey)] if is_drag else [(gx, gy)]
        name = self.queue_frame(press["image"], kind, mark=points)

        event = {"type": kind, "button": press["button"], "x": gx, "y": gy, "frame": name}
        if is_drag:
            event.update({"to_x": ex, "to_y": ey})
        event = self.write_event(event)

        if is_drag:
            print(f"#{event['n']} [{event['t']:.1f}s] ARRASTRE de ({gx}, {gy}) a ({ex}, {ey})")
        else:
            print(f"#{event['n']} [{event['t']:.1f}s] CLIC en ({gx}, {gy})")

        # A frame shortly after the click shows what the click opened
        threading.Timer(0.8, self.after_click_frame, args=(event["n"],)).start()

    def after_click_frame(self, event_n: int):
        image, _ = self.grab()
        if image is not None:
            name = self.queue_frame(image, "after")
            self.write_event({"type": "after", "of": event_n, "frame": name})

    def on_scroll(self, x, y, dx, dy):
        image, origin = self.grab()
        if image is None:
            return
        gx, gy, inside = self.to_game(x, y, origin)
        if not inside:
            return
        name = self.queue_frame(image, "scroll", mark=[(gx, gy)])
        event = self.write_event({"type": "scroll", "x": gx, "y": gy, "dx": dx, "dy": dy, "frame": name})
        print(f"#{event['n']} [{event['t']:.1f}s] RUEDA en ({gx}, {gy}) dy={dy}")

    # ---------- keyboard ----------
    def on_key(self, key):
        name = RECORDED_KEYS.get(key)
        if name is None:
            return  # Letters/numbers are never recorded (passwords)
        hwnd = find_game_window()
        if not hwnd or win32gui.GetForegroundWindow() != hwnd:
            return
        image, _ = self.grab()
        frame = self.queue_frame(image, f"key_{name}") if image is not None else None
        event = self.write_event({"type": "key", "key": name, "frame": frame})
        print(f"#{event['n']} [{event['t']:.1f}s] TECLA {name.upper()}")

    # ---------- main ----------
    def write_session_info(self):
        hwnd = find_game_window()
        image, origin = self.grab()
        info = {
            "started": datetime.now().isoformat(timespec="seconds"),
            "interval_s": self.interval,
            "capture_size": [int(image.shape[1]), int(image.shape[0])] if image is not None else None,
            "window_rect": list(win32gui.GetWindowRect(hwnd)) if hwnd else None,
            "dpi_scale": (ctypes.windll.user32.GetDpiForWindow(hwnd) / 96) if hwnd else None,
            "coordinates": "x,y relative to capture_window() origin (same space as click_im)",
        }
        with open(os.path.join(self.session_dir, "session.json"), "w", encoding="utf-8") as f:
            json.dump(info, f, indent=2)
        if image is not None:
            name = self.queue_frame(image, "start")
            self.write_event({"type": "screen", "frame": name})
        return info

    def run(self):
        if not find_game_window():
            print("[ERROR] No encuentro la ventana del juego. Ábrelo y vuelve a darle INICIAR.")
            return 1

        info = self.write_session_info()
        print(f"Grabando en: {self.session_dir}")
        print(f"Ventana del juego: {info['capture_size']} px, escala DPI {info['dpi_scale']}")
        print("Haz tu recorrido en el juego. Se registran clics, arrastres, rueda y teclas especiales (Esc, Enter...).")
        print("Las letras y números NO se graban. Pulsa DETENER cuando termines.\n")

        threads = [
            threading.Thread(target=self.saver_loop, daemon=True),
            threading.Thread(target=self.periodic_loop, daemon=True),
        ]
        for t in threads:
            t.start()

        mouse_listener = mouse.Listener(on_click=self.on_click, on_scroll=self.on_scroll)
        key_listener = keyboard.Listener(on_press=self.on_key)
        mouse_listener.start()
        key_listener.start()
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            mouse_listener.stop()
            key_listener.stop()
            self.stop_event.set()
            threads[0].join(timeout=10)
            self.events_file.close()
            print(f"\nGrabación terminada: {self.event_count} eventos en {self.session_dir}")
        return 0


def main():
    parser = argparse.ArgumentParser(description="Grabar pantalla: record a menu path on the game window")
    parser.add_argument("--interval", type=float, default=1.0, help="Seconds between periodic screenshots")
    parser.add_argument(
        "--diff-threshold",
        type=float,
        default=2.0,
        help="Minimum average pixel change to keep a periodic screenshot",
    )
    parser.add_argument("--output-dir", type=str, default=os.path.join(SCRIPT_DIR, "recordings"))
    args = parser.parse_args()

    try:
        recorder = ScreenRecorder(args.output_dir, args.interval, args.diff_threshold)
        code = recorder.run()
    except Exception:
        import traceback

        _log_crash(traceback.format_exc())
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()
