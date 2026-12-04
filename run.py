import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser

from app import create_app, socketio
from app.api.piUtils import cleanupGpio, initialize_system_for_startup
from app.socketio_events import wait_for_client_connection

app = create_app()


def wait_for_server(url, timeout=15):
    """Wait until the HTTP server is responsive."""
    start_time = time.time()
    while time.time() - start_time < timeout:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status in (200, 302, 404):
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def find_browser_binary():
    """
    Finds a Chromium or Chrome binary across Linux/Raspberry Pi, macOS, and Windows.
    Returns the executable path if found, or None.
    """
    # 1. Common Linux / Raspberry Pi / system PATH executables
    for name in ("chromium-browser", "chromium", "google-chrome", "google-chrome-stable", "chrome"):
        path = shutil.which(name)
        if path:
            return path

    # 2. macOS application bundles
    if sys.platform == "darwin":
        mac_paths = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            os.path.expanduser("~/Applications/Chromium.app/Contents/MacOS/Chromium"),
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            os.path.expanduser("~/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            os.path.expanduser("~/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ]
        for path in mac_paths:
            if os.path.exists(path):
                return path

    # 3. Windows Program Files locations
    if sys.platform == "win32":
        win_paths = [
            os.path.join(os.environ.get("PROGRAMFILES", "C:\\Program Files"), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)"), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        ]
        for path in win_paths:
            if os.path.exists(path):
                return path

    return None


def get_browser_profile_dir():
    """
    Returns a fresh dedicated Chromium/Chrome user-data-dir so launching the
    dashboard always starts an isolated browser process and honors --kiosk
    fullscreen even when Chrome/Chromium (or a previous dashboard process) is
    already running.
    """
    custom_dir = os.environ.get("BROWSER_PROFILE_DIR")
    if custom_dir:
        return custom_dir
    uid = os.getuid() if hasattr(os, "getuid") else "user"
    return tempfile.mkdtemp(prefix=f"hatchery-dashboard-profile-{uid}-")


def open_browser(url="http://localhost:5050", client_timeout=2.0):
    """
    Automatically opens the dashboard URL in fullscreen mode on the local display.
    Configures environment variables (DISPLAY, WAYLAND_DISPLAY, XDG_RUNTIME_DIR)
    so the browser opens properly whether executed directly from desktop,
    SSH, or a startup service.

    If the website is already open in a local browser tab on this machine (e.g.
    from before the program was stopped with Ctrl+C), it reuses the open tab
    instead of launching a new one. Remote clients connected over the LAN are
    ignored so the Raspberry Pi display still launches automatically.
    """
    # Wait until the web server is ready to accept requests
    if not wait_for_server(url, timeout=15):
        print(f"[BROWSER] Server at {url} did not become responsive in time.")
        return

    # Check if a local client tab is already open on this machine (ignoring LAN clients)
    force_new = "--new-tab" in sys.argv or "--force-browser" in sys.argv
    if not force_new:
        timeout = float(os.environ.get("BROWSER_CLIENT_TIMEOUT", str(client_timeout)))
        if wait_for_client_connection(timeout=timeout, local_only=True):
            print(f"[BROWSER] Existing local web app tab detected for {url}. Reusing already open tab.")
            return

    # Set up display environment variables for GUI on the display
    env = os.environ.copy()
    if "DISPLAY" not in env and "WAYLAND_DISPLAY" not in env:
        env["DISPLAY"] = ":0"
        os.environ.setdefault("DISPLAY", ":0")

    if "XDG_RUNTIME_DIR" not in env:
        uid = os.getuid() if hasattr(os, "getuid") else 1000
        user_runtimes = [f"/run/user/{uid}", "/run/user/1000", "/run/user/1001"]
        for runtime_path in user_runtimes:
            if os.path.exists(runtime_path):
                env["XDG_RUNTIME_DIR"] = runtime_path
                os.environ.setdefault("XDG_RUNTIME_DIR", runtime_path)
                if os.path.exists(os.path.join(runtime_path, "wayland-0")):
                    env.setdefault("WAYLAND_DISPLAY", "wayland-0")
                    os.environ.setdefault("WAYLAND_DISPLAY", "wayland-0")
                break

    windowed_mode = (
        "--windowed" in sys.argv
        or os.environ.get("WINDOWED", "0").lower() in ("1", "true")
        or os.environ.get("KIOSK", "").lower() in ("0", "false")
    )
    kiosk_mode = not windowed_mode

    # Prefer Chromium / Chrome across platforms for reliable fullscreen support
    browser_bin = find_browser_binary()
    if browser_bin:
        profile_dir = get_browser_profile_dir()
        cmd = [
            browser_bin,
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-restore-session-state",
            "--disable-session-crashed-bubble",
            "--disable-infobars",
        ]
        # Chromium requires --no-sandbox if run as root (e.g. sudo python run.py)
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            cmd.append("--no-sandbox")

        if kiosk_mode:
            cmd.append("--kiosk")
        else:
            cmd.append("--start-maximized")

        cmd.append(url)

        try:
            mode_label = "fullscreen kiosk" if kiosk_mode else "windowed"
            print(f"[BROWSER] Launching {url} in {mode_label} mode with {os.path.basename(browser_bin)}...")
            subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
        except Exception as e:
            print(f"[BROWSER] Direct browser launch failed ({e}), falling back to default browser...")

    # Fallback to standard Python webbrowser (cross-platform, works on Mac/Windows/Linux)
    try:
        print(f"[BROWSER] Opening {url} in default browser...")
        webbrowser.open(url)
    except Exception as e:
        print(f"[BROWSER] Failed to open browser: {e}")


def start_browser_thread(url="http://localhost:5050"):
    """Starts the browser opening thread if not explicitly disabled."""
    if "--no-browser" in sys.argv or os.environ.get("NO_BROWSER", "0").lower() in ("1", "true"):
        print("[BROWSER] Auto-open browser is disabled (--no-browser or NO_BROWSER=1).")
        return None

    thread = threading.Thread(target=open_browser, args=(url,), daemon=True)
    thread.start()
    return thread


if __name__ == "__main__":
    initialize_system_for_startup(app)
    start_browser_thread("http://localhost:5050")
    try:
        socketio.run(app, host="0.0.0.0", port=5050, debug=True, use_reloader=False, allow_unsafe_werkzeug=True)
    except KeyboardInterrupt:
        pass
    finally:
        cleanupGpio()
