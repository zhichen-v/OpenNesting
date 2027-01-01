"""Desktop app:  python desktop.py   (OpenNesting.spec builds it into an .exe)
The same server as app.py on a local port, shown in the system's WebView2. One user, no cookie.
What only the desktop app has lives in this file: its version, where it keeps data, and the user's own API key."""
import multiprocessing
import os
import re
import socket
import threading
import time
from pathlib import Path

VERSION = "1.1.0"  # the desktop app's own version (the zip's name, shown in its settings); the web page has none
NAME, KEY = "OpenNesting", "OPENROUTER_API_KEY"
PORT = 47217  # the same at every start: the page keeps its language and last group by address, port included
REPO = "zhichen-v/OpenNesting"  # its GitHub releases are the desktop app's versions


def newer(tag, version=VERSION):
    """Is the release tag ("v1.2.0") a later version than this one?"""
    num = lambda s: [int(n) for n in re.findall(r"\d+", s)]
    return num(tag) > num(version)


if __name__ == "__main__":
    multiprocessing.freeze_support()  # in the built .exe the nesting workers start as copies of this program
    data = Path(os.environ["LOCALAPPDATA"]) / NAME  # the program folder may be read-only (Program Files)
    data.mkdir(parents=True, exist_ok=True)
    os.environ["NESTING_DATA"] = str(data)
    # imported here, not at the top: the workers import this file too and need none of it
    import ctypes
    import ssl
    import winreg

    import httpx
    import keyring
    import uvicorn
    import webview
    from keyring.backends.Windows import WinVaultKeyring
    from keyring.errors import PasswordDeleteError
    from starlette.middleware.trustedhost import TrustedHostMiddleware
    from webview.platforms import winforms

    import app
    from opennesting import ai

    if winforms.renderer != "edgechromium":  # without it pywebview falls back to Internet Explorer, which cannot run the page
        ctypes.windll.user32.MessageBoxW(0, "需要 Microsoft Edge WebView2 Runtime\nMicrosoft Edge WebView2 Runtime is required\n\nhttps://developer.microsoft.com/microsoft-edge/webview2/", NAME, 0x10)
        raise SystemExit(1)

    ctypes.windll.kernel32.CreateMutexW(None, False, NAME)  # held until the program ends: the installer asks for it to be closed first
    keyring.set_keyring(WinVaultKeyring())  # named: the built .exe cannot look backends up
    if keyring.get_password(NAME, KEY):
        os.environ.setdefault(KEY, keyring.get_password(NAME, KEY))  # ai.py reads the key from the environment
    app.USER, app.DESKTOP = "local", {"version": VERSION}
    app.app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])  # the port is known, so no web page may reach it under a name of its own

    @app.app.post("/api/key")
    def api_key(body: dict):
        """The user's own OpenRouter key, kept in Windows Credential Manager; "" forgets it. It is never sent back to the page."""
        key = str(body.get("key", "")).strip()
        if key:
            keyring.set_password(NAME, KEY, key)
            os.environ[KEY] = key
        else:
            os.environ.pop(KEY, None)
            try:
                keyring.delete_password(NAME, KEY)
            except PasswordDeleteError:
                pass
        return {"ai": bool(key)}

    @app.app.post("/api/key/check")
    def api_key_check(body: dict):
        """What is wrong with the key as typed, or with the one kept when none is typed; "" when Jev answers."""
        return {"wrong": ai.check(str(body.get("key", "")).strip() or ai.api_key() or "")}

    @app.app.get("/api/update")
    def api_update():
        """The latest GitHub release when it is newer than this program; {} when it is not or GitHub cannot be reached."""
        try:
            r = httpx.get(f"https://api.github.com/repos/{REPO}/releases/latest", timeout=5, verify=ssl.create_default_context(),
                          headers={"User-Agent": NAME}).json()
            return {"latest": r["tag_name"], "url": r["html_url"]} if newer(r["tag_name"]) else {}
        except Exception:
            return {}

    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", PORT))
        except OSError:  # taken, as by a second window
            s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app.app, host="127.0.0.1", port=port, log_config=None))  # a windowed .exe has no console to log to
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(.05)
    try:  # what the installer was run in is what the page starts in, until another is picked there
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\{NAME}") as k:
            query = "?lang=" + winreg.QueryValueEx(k, "Language")[0]
    except OSError:  # not installed: the zip
        query = ""
    webview.settings["ALLOW_DOWNLOADS"] = True  # the exports are downloads
    webview.create_window(NAME, f"http://127.0.0.1:{port}/{query}", width=1440, height=900, min_size=(720, 480))
    webview.start(private_mode=False, storage_path=str(data / "webview"))  # language and the last group survive a restart
    for p in multiprocessing.active_children():  # a nest still running when the window closes
        p.terminate()
    os._exit(0)
