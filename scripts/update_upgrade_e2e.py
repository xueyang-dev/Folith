#!/usr/bin/env python3
"""Upgrade a packaged Folith through its own buttons, on a disposable CI machine.

Two builds of the current checkout (old and new version, signed with a throwaway
key) are placed behind a local HTTPS server that answers for github.com. The old
app is installed, "Check for Updates" is clicked, and the run passes only when the
new version is running from the same folder with the user's files untouched. A
damaged package is offered first and must be refused.

It edits the hosts file and the system trust store, so it refuses to run outside
GitHub Actions.

    python scripts/update_upgrade_e2e.py trust-key --key test.pem
    python scripts/update_upgrade_e2e.py set-version 0.9.0.2
    python scripts/update_upgrade_e2e.py run --feed feed --old 0.9.0.1 --new 0.9.0.2 --out report
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from folith.desktop.updates import REPO  # noqa: E402

MAC_APP = Path("/Applications/Folith.app")
WINDOWS = sys.platform == "win32"
REPO_PATH = "/xueyang-dev/Folith/releases/"
#: Folith's own labels (the interface starts in Chinese); Sparkle's are English.
CHECK = ("检查更新", "Check for Updates")
DOWNLOAD = ("下载更新", "Download update")
RESTART = ("重启并更新", "Restart and update")
ABOUT = ("关于", "About")
FAILED = ("更新下载失败", "download failed")


def trust_key(path: Path) -> None:
    from scripts.create_update_manifest import generate_key

    target = ROOT / "folith" / "resources" / "update-public-key.txt"
    target.write_text(generate_key(path) + "\n", encoding="ascii")


def set_version(version: str) -> None:
    path = ROOT / "pyproject.toml"
    text, count = re.subn(r'(?m)^version = "[^"]+"', f'version = "{version}"',
                          path.read_text(encoding="utf-8"), count=1)
    if count != 1:
        raise SystemExit("version not found in pyproject.toml")
    path.write_text(text, encoding="utf-8", newline="\n")


# --------------------------------------------------------------- fake GitHub
class Feed:
    def __init__(self, directory: Path, version: str) -> None:
        self.directory, self.version = directory, version
        self.damaged = False
        self.requests: list[str] = []

    def body(self, path: str) -> bytes | None:
        self.requests.append(path)
        if path == "/repos/xueyang-dev/Folith/releases/latest":
            return json.dumps({"tag_name": f"v{self.version}", "body": "### Test\n- upgrade",
                               "html_url": f"{REPO}/releases/tag/v{self.version}",
                               "published_at": "2026-12-24T00:00:00Z"}).encode()
        for prefix in (REPO_PATH + "latest/download/", f"{REPO_PATH}download/v{self.version}/"):
            name = path[len(prefix):] if path.startswith(prefix) else ""
            if name and "/" not in name and (self.directory / name).is_file():
                data = (self.directory / name).read_bytes()
                if self.damaged and name.endswith((".dmg", ".exe")):
                    middle = len(data) // 2
                    data = data[:middle] + bytes([data[middle] ^ 0xFF]) + data[middle + 1:]
                return data
        return None


def certificate(directory: Path) -> tuple[Path, Path]:
    """A one-day test authority and a github.com certificate signed by it."""
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.now(timezone.utc)

    def build(common, key, issuer, signer, authority):
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])
        builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer or subject)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(days=1))
                   .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
                       signer.public_key()), False)
                   .add_extension(x509.KeyUsage(
                       digital_signature=True, key_cert_sign=authority, crl_sign=authority,
                       content_commitment=False, key_encipherment=False, data_encipherment=False,
                       key_agreement=False, encipher_only=False, decipher_only=False), critical=True))
        if not authority:
            builder = builder.add_extension(x509.SubjectAlternativeName(
                [x509.DNSName("github.com"), x509.DNSName("api.github.com")]), False
            ).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        return builder.sign(signer, hashes.SHA256())

    root_key, leaf_key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    root = build("Folith update test CA", root_key, None, root_key, True)
    leaf = build("github.com", leaf_key, root.subject, root_key, False)
    pem = serialization.Encoding.PEM
    authority_file, server_file = directory / "test-ca.pem", directory / "server.pem"
    authority_file.write_bytes(root.public_bytes(pem))
    server_file.write_bytes(leaf.public_bytes(pem) + leaf_key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return authority_file, server_file


def serve(feed: Feed, server_file: Path) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server naming
            data = feed.body(self.path.split("?", 1)[0])
            self.send_response(200 if data is not None else 404)
            self.send_header("Content-Length", str(len(data or b"")))
            self.end_headers()
            if data:
                self.wfile.write(data)

        def log_message(self, *args):
            pass

    # macOS lets an unprivileged process bind 443 on all interfaces.
    server = ThreadingHTTPServer(("0.0.0.0", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(server_file)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run(command, **kwargs):
    return subprocess.run([str(part) for part in command], check=True, text=True,
                          capture_output=True, **kwargs).stdout


def wait(what: str, probe, seconds: float = 180, every: float = 1.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = probe()
        except (subprocess.CalledProcessError, OSError):
            value = None
        if value:
            print(f"ok: {what}", flush=True)
            return value
        time.sleep(every)
    raise SystemExit(f"timed out: {what}")


# --------------------------------------------------------------------- macOS
class Mac:
    data = Path.home() / "Library/Application Support/Folith/data"

    def __init__(self, out: Path) -> None:
        self.out = out

    def prepare(self, authority: Path) -> None:
        run(["sudo", "security", "add-trusted-cert", "-d", "-r", "trustRoot",
             "-k", "/Library/Keychains/System.keychain", authority])
        run(["sudo", "sh", "-c", "echo '127.0.0.1 github.com api.github.com' >> /etc/hosts"])
        run(["sudo", "dscacheutil", "-flushcache"])

    def start(self) -> None:
        run(["open", "--env", "FOLITH_SKIP_ONBOARDING=1", MAC_APP])

    def version(self) -> str:
        with (MAC_APP / "Contents/Info.plist").open("rb") as stream:
            return plistlib.load(stream)["CFBundleShortVersionString"]

    def pid(self) -> int:
        listing = subprocess.run(["pgrep", "-x", "Folith"], text=True, capture_output=True).stdout
        return int((listing.split() or ["0"])[0])

    def script(self, body: str) -> str:
        return run(["osascript", "-e", body], timeout=60)

    def check_for_updates(self) -> bool:
        """Real mouse click: System Events does not list Qt's own controls.
        The button sits at a fixed place in the fixed-size Settings window."""
        titles = ", ".join(json.dumps(name, ensure_ascii=False) for name in ABOUT)
        position = self.script(f"""
tell application "Folith" to activate
tell application "System Events" to tell process "Folith"
  repeat with w in windows
    if {{{titles}}} contains (name of w) then
      perform action "AXRaise" of w
      set {{x, y}} to position of w
      set {{wide, high}} to size of w
      return (x as text) & " " & (y as text) & " " & (wide as text)
    end if
  end repeat
end tell
return ""
""").split()
        if len(position) != 3:
            return False
        left, top, width = map(int, position)
        x, y = left + width - 70, top + 84
        run(["osascript", "-l", "JavaScript", "-e", f"""
ObjC.import('CoreGraphics'); ObjC.import('unistd');
for (const kind of [$.kCGEventMouseMoved, $.kCGEventLeftMouseDown, $.kCGEventLeftMouseUp]) {{
  $.CGEventPost($.kCGHIDEventTap,
    $.CGEventCreateMouseEvent(null, kind, $.CGPointMake({x}, {y}), $.kCGMouseButtonLeft));
  $.usleep(150000);
}}"""], timeout=60)
        # Sparkle opens its own window as soon as the click is accepted.
        time.sleep(3)
        return len(self.titles()) > 2

    def titles(self) -> list[str]:
        return self.script('tell application "System Events" to tell process "Folith" '
                           'to get name of windows').strip().split(", ")

    def click(self, *names: str) -> bool:
        """Press a button in one of Sparkle's native windows."""
        wanted = ", ".join(json.dumps(name, ensure_ascii=False) for name in names)
        return self.script(f"""
tell application "System Events" to tell process "Folith"
  repeat with w in windows
    repeat with e in buttons of w
      try
        if {{{wanted}}} contains (name of e) and enabled of e then
          perform action "AXPress" of e
          return "clicked"
        end if
      end try
    end repeat
  end repeat
end tell
return ""
""").strip() == "clicked"

    def text(self) -> str:
        return self.script("""
set found to ""
tell application "System Events" to tell process "Folith"
  repeat with w in windows
    set found to found & "[window] " & (name of w) & linefeed
    repeat with e in UI elements of w
      try
        set found to found & (role of e) & " " & (name of e) & " " & (value of e) & linefeed
      on error number code
        try
          set found to found & (role of e) & " " & (name of e) & linefeed
        end try
      end try
    end repeat
  end repeat
end tell
return found
""")

    def open_about(self) -> None:
        self.script("""
tell application "Folith" to activate
tell application "System Events" to tell process "Folith"
  set m to menu 1 of menu bar item 2 of menu bar 1
  -- The application menu follows the interface language.
  click (first menu item of m whose name contains "Folith" and (name contains "About" or name contains "关于"))
end tell""")

    def refuse_damaged(self) -> None:
        wait("update window offered", lambda: self.click("Install Update"))
        wait("damaged package refused", lambda: self.click("Cancel Update", "OK", "Cancel"), 120)

    def upgrade(self) -> None:
        wait("update offered", lambda: self.click("Install Update"))
        wait("downloaded and verified", lambda: self.click("Install and Relaunch"), 180)

    def check_installed(self) -> None:
        run(["codesign", "--verify", "--deep", "--strict", MAC_APP])
        attributes = run(["xattr", MAC_APP])
        if "com.apple.quarantine" in attributes:
            raise SystemExit("the updated app is quarantined")

    def screenshot(self, name: str) -> None:
        subprocess.run(["screencapture", "-x", str(self.out / f"{name}.png")], check=False)


# ------------------------------------------------------------------- Windows
class Windows:
    install = Path(os.environ.get("LOCALAPPDATA", ".")) / "Programs/Folith"
    data = Path(os.environ.get("LOCALAPPDATA", ".")) / "Folith/data"

    def __init__(self, out: Path) -> None:
        self.out = out

    def prepare(self, authority: Path) -> None:
        hosts = Path(os.environ["SystemRoot"]) / "System32/drivers/etc/hosts"
        with hosts.open("a", encoding="ascii") as stream:
            stream.write("\n127.0.0.1 github.com api.github.com\n")
        # The app trusts its bundled certificate list, not the Windows store.
        bundles = list(self.install.rglob("cacert.pem"))
        if not bundles:
            raise SystemExit("the installed app has no certificate bundle")
        for bundle in bundles:
            with bundle.open("ab") as stream:
                stream.write(b"\n" + authority.read_bytes())

    def start(self) -> None:
        subprocess.Popen([str(self.install / "Folith.exe")], cwd=self.install,
                         env={**os.environ, "FOLITH_SKIP_ONBOARDING": "1"})

    def version(self) -> str:
        executable = self.install / "Folith.exe"
        return run(["powershell", "-NoProfile", "-Command",
                    f"(Get-Item -LiteralPath '{executable}').VersionInfo.ProductVersion"]).strip()

    def pid(self) -> int:
        """The process that owns the main window; engine children have none."""
        listing = run(["powershell", "-NoProfile", "-Command",
                       "Get-Process Folith -ErrorAction SilentlyContinue | "
                       "Where-Object { $_.MainWindowHandle -ne 0 } | ForEach-Object { $_.Id }"])
        return int((listing.split() or ["0"])[0])

    def _windows(self):
        from pywinauto import Desktop

        return [window for window in Desktop(backend="uia").windows()
                if window.process_id() == self.pid()]

    def click(self, *names: str) -> bool:
        for window in self._windows():
            for kind in ("Button", "CheckBox"):  # settings pages are checkable
                for item in window.descendants(control_type=kind):
                    if item.window_text() in names and item.is_enabled() and item.is_visible():
                        try:
                            item.invoke()
                        except Exception:  # noqa: BLE001 - not every Qt control has Invoke
                            item.click_input()
                        return True
        return False

    def text(self) -> str:
        return "\n".join(f"{item.element_info.control_type}: {item.window_text()}"
                         for window in self._windows() for item in window.descendants())

    def check_for_updates(self) -> bool:
        return self.click(*CHECK)

    def open_about(self) -> None:
        from pywinauto.keyboard import send_keys

        def ready():
            for window in self._windows():
                window.set_focus()
                send_keys("^,")
                return True
            return False

        wait("settings requested", ready, 60)
        wait("about page", lambda: self.click(*ABOUT), 60)

    def refuse_damaged(self) -> None:
        wait("update offered", lambda: self.click(*DOWNLOAD))
        wait("damaged package refused",
             lambda: any(text in self.text() for text in FAILED), 120)

    def upgrade(self) -> None:
        wait("update offered", lambda: self.click(*DOWNLOAD))
        wait("downloaded and verified", lambda: self.click(*RESTART), 180)
        wait("restart confirmed", lambda: self.click(*RESTART), 30)

    def check_installed(self) -> None:
        for suffix in (".update-backup", ".update-failed"):
            leftover = self.install.with_name(self.install.name + suffix)
            wait(f"no {leftover.name}", lambda path=leftover: not path.exists(), 60)

    def screenshot(self, name: str) -> None:
        from PIL import ImageGrab

        ImageGrab.grab().save(self.out / f"{name}.png")


def upgrade(feed_dir: Path, old: str, new: str, out: Path) -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("refusing to change this computer: run it on a CI machine")
    out.mkdir(parents=True, exist_ok=True)
    app = Windows(out) if WINDOWS else Mac(out)
    if app.version() != old:
        raise SystemExit(f"installed version is {app.version()}, expected {old}")
    authority, server_file = certificate(out)
    feed = Feed(feed_dir, new)
    serve(feed, server_file)
    app.prepare(authority)
    keep = app.data / "e2e-user-file.txt"
    keep.parent.mkdir(parents=True, exist_ok=True)
    keep.write_text("the user's own file", encoding="utf-8")
    digest = hashlib.sha256(keep.read_bytes()).hexdigest()
    try:
        app.start()
        before = wait("old version running", app.pid)
        time.sleep(8)  # first window and its launch check
        app.open_about()
        feed.damaged = True
        wait("check for updates", app.check_for_updates, 60)
        app.screenshot("1-offered")
        app.refuse_damaged()
        app.screenshot("2-damaged-refused")
        if app.version() != old or app.pid() != before:
            raise SystemExit("a damaged package changed the installed app")
        feed.damaged = False
        time.sleep(2)
        if not WINDOWS:  # Windows retries from the same download button
            wait("check again", app.check_for_updates, 60)
        app.screenshot("3-offered-again")
        app.upgrade()
        wait("new version installed", lambda: app.version() == new, 240)
        after = wait("new version running", lambda: app.pid() not in (0, before) and app.pid(), 120)
        time.sleep(8)
        app.screenshot("4-upgraded")
        app.check_installed()
        if app.pid() != after:
            raise SystemExit("the new version did not stay open")
        if hashlib.sha256(keep.read_bytes()).hexdigest() != digest:
            raise SystemExit("a user file changed during the update")
        print(f"PASS: {old} -> {new}")
    except BaseException:
        app.screenshot("failure")
        try:
            (out / "ui.txt").write_text(app.text(), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001 - diagnostics only
            print(f"no UI dump: {exc}")
        raise
    finally:
        (out / "requests.txt").write_text("\n".join(feed.requests), encoding="utf-8")
        server_file.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("trust-key").add_argument("--key", type=Path, required=True)
    commands.add_parser("set-version").add_argument("version")
    runner = commands.add_parser("run")
    runner.add_argument("--feed", type=Path, required=True)
    runner.add_argument("--old", required=True)
    runner.add_argument("--new", required=True)
    runner.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "trust-key":
        trust_key(args.key)
    elif args.command == "set-version":
        set_version(args.version)
    else:
        upgrade(args.feed, args.old, args.new, args.out)


if __name__ == "__main__":
    main()
