#!/usr/bin/env python3
"""Embed a supplied Sparkle 2 distribution and compile Folith's native bridge.

Run after PyInstaller and before any Developer ID signing. The distribution is an
explicit build input (scripts/fetch_sparkle.sh), never downloaded at runtime.
Editing the bundle breaks PyInstaller's ad-hoc seal, so it is sealed again here:
Sparkle refuses to install an update whose code signature is damaged.
"""
from __future__ import annotations

import argparse
import base64
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from folith.desktop.updates import REPO, public_key  # noqa: E402

FEED = f"{REPO}/releases/latest/download/appcast.xml"


def embed(app: Path, framework: Path, public_key: str, feed: str):
    if len(base64.b64decode(public_key, validate=True)) != 32 or not feed.startswith("https://"):
        raise ValueError("A Sparkle EdDSA public key and HTTPS appcast URL are required")
    if framework.name != "Sparkle.framework" or not (framework / "Sparkle").exists():
        raise ValueError("Expected the Sparkle 2 framework from its official distribution")
    license_file = framework.parent / "LICENSE"
    if not license_file.is_file():
        raise ValueError("Keep Sparkle.framework beside the official distribution's LICENSE")
    contents = app / "Contents"
    plist_path = contents / "Info.plist"
    with plist_path.open("rb") as stream:
        plist = plistlib.load(stream)
    destination = contents / "Frameworks"
    destination.mkdir(parents=True, exist_ok=True)
    # ditto preserves the framework's versioned symlinks and XPC services.
    subprocess.run(["ditto", str(framework), str(destination / framework.name)], check=True)
    resources = contents / "Resources"
    resources.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(license_file, resources / "Sparkle-LICENSE.txt")
    source = ROOT / "packaging/macos/FolithUpdater.m"
    subprocess.run(["xcrun", "clang", "-dynamiclib", "-fobjc-arc", "-fblocks", "-arch", "arm64",
                    "-mmacosx-version-min=" + plist["LSMinimumSystemVersion"], str(source),
                    "-F", str(destination), "-framework", "Cocoa", "-framework", "Sparkle",
                    "-Wl,-rpath,@loader_path",
                    # Without this the library records the build machine's path as its own name.
                    "-install_name", "@rpath/FolithUpdater.dylib",
                    "-o", str(destination / "FolithUpdater.dylib")], check=True)
    # Sparkle compares CFBundleVersion, so use the release version, not git:SHA.
    plist["CFBundleVersion"] = plist["CFBundleShortVersionString"]
    plist.update({"SUFeedURL": feed, "SUPublicEDKey": public_key,
                  "SUEnableAutomaticChecks": False, "SUAutomaticallyUpdate": False,
                  "SUVerifyUpdateBeforeExtraction": True,
                  # Sparkle's window follows the system language, not only English.
                  "CFBundleAllowMixedLocalizations": True})
    with plist_path.open("wb") as stream:
        plistlib.dump(plist, stream)
    for target in (destination / "FolithUpdater.dylib", app):
        subprocess.run(["codesign", "--force", "--sign", "-", str(target)], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--framework", type=Path, required=True)
    parser.add_argument("--public-key", default="")
    parser.add_argument("--feed", default=FEED)
    args = parser.parse_args()
    embed(args.app, args.framework, args.public_key or public_key(), args.feed)
