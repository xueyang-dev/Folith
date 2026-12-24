#!/usr/bin/env python3
"""Create the signed update feeds uploaded with a release.

* Windows: ``folith-update-windows-x64.json`` + ``.sig`` for the NSIS installer.
* macOS: ``appcast.xml`` for Sparkle, pointing at the DMG.

One Ed25519 key signs both. The private key comes from ``--private-key`` or the
``FOLITH_UPDATE_PRIVATE_KEY`` environment variable (PEM text, a CI secret). It is
never printed or written, and must match the public key shipped in the package:
signing with any other key would strand every installed copy.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from folith.desktop.updates import MANIFEST_NAME, REPO, STABLE_VERSION, public_key

KEY_ENV = "FOLITH_UPDATE_PRIVATE_KEY"
APPCAST_NAME = "appcast.xml"


def public_text(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes_raw()).decode("ascii")


def generate_key(path: Path) -> str:
    key = Ed25519PrivateKey.generate()
    # Created private from the first byte; never overwrites an existing key.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    return public_text(key)


def load_key(pem: bytes) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("Expected an Ed25519 signing key")
    return key


def require_shipped_key(key: Ed25519PrivateKey, shipped: str) -> None:
    if not shipped:
        raise ValueError("folith/resources/update-public-key.txt is missing")
    if public_text(key) != shipped:
        raise ValueError("The private key does not match the public key shipped in the app")


def _stable(version: str) -> str:
    if not re.fullmatch(STABLE_VERSION, version):
        raise ValueError("Expected a stable x.y.z or x.y.z.n release version")
    return version


def create(installer: Path, *, version: str, key: Ed25519PrivateKey, out: Path) -> Path:
    _stable(version)
    if installer.name != f"Folith-Setup-{version}-windows-x64.exe":
        raise ValueError("Installer filename must match the release version and architecture")
    digest = hashlib.sha256()
    with installer.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    manifest = {"schema": 1, "version": version, "platform": "windows", "arch": "x64",
                "url": f"{REPO}/releases/download/v{version}/{installer.name}",
                "size": installer.stat().st_size, "sha256": digest.hexdigest()}
    raw = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
    out.mkdir(parents=True, exist_ok=True)
    path = out / MANIFEST_NAME
    path.write_bytes(raw)
    path.with_suffix(path.suffix + ".sig").write_bytes(base64.b64encode(key.sign(raw)))
    return path


def create_appcast(dmg: Path, *, version: str, minimum_system: str, notes: str,
                   key: Ed25519PrivateKey, out: Path, published: datetime | None = None) -> Path:
    """Sparkle feed with the newest release only; Sparkle signs the file bytes."""
    _stable(version)
    if dmg.name != f"Folith-Qt-{version}-macos-arm64.dmg":
        raise ValueError("DMG filename must match the release version and architecture")
    if not re.fullmatch(r"\d+(?:\.\d+){1,2}", minimum_system):
        raise ValueError("Expected the measured minimum macOS version")
    signature = base64.b64encode(key.sign(dmg.read_bytes())).decode("ascii")
    page = f"{REPO}/releases/tag/v{version}"
    date = format_datetime(published or datetime.now(timezone.utc))
    out.mkdir(parents=True, exist_ok=True)
    path = out / APPCAST_NAME
    path.write_text(f"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">
  <channel>
    <title>Folith</title>
    <item>
      <title>Folith {version}</title>
      <pubDate>{date}</pubDate>
      <link>{page}</link>
      <sparkle:version>{version}</sparkle:version>
      <sparkle:shortVersionString>{version}</sparkle:shortVersionString>
      <sparkle:minimumSystemVersion>{minimum_system}</sparkle:minimumSystemVersion>
      <description sparkle:format="markdown">{escape(notes.strip())}</description>
      <enclosure url={quoteattr(f"{REPO}/releases/download/v{version}/{dmg.name}")}
                 length="{dmg.stat().st_size}" type="application/octet-stream"
                 sparkle:edSignature="{signature}"/>
    </item>
  </channel>
</rss>
""", encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate-key", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--private-key", type=Path, help=f"PEM file; default: ${KEY_ENV}")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--installer", type=Path, help="Windows NSIS installer")
    parser.add_argument("--dmg", type=Path, help="macOS DMG")
    parser.add_argument("--build-info", type=Path, help="macOS desktop_build_info.json")
    parser.add_argument("--notes", type=Path, help="release notes shown by Sparkle (Markdown)")
    args = parser.parse_args()
    if args.generate_key:
        print(generate_key(args.generate_key))
        return
    if not (args.version and args.out and (args.installer or args.dmg)):
        parser.error("Provide --generate-key, or --version --out with --installer and/or --dmg")
    if args.dmg and not (args.build_info and args.notes):
        parser.error("--dmg also needs --build-info and --notes")
    pem = args.private_key.read_bytes() if args.private_key else os.environ.get(KEY_ENV, "").encode()
    if not pem.strip():
        parser.error(f"No signing key: pass --private-key or set {KEY_ENV}")
    key = load_key(pem)
    require_shipped_key(key, public_key())
    if args.installer:
        print(create(args.installer, version=args.version, key=key, out=args.out))
    if args.dmg:
        record = json.loads(args.build_info.read_text(encoding="utf-8"))
        if record["app_version"] != args.version:
            raise ValueError("The macOS build record belongs to another version")
        print(create_appcast(args.dmg, version=args.version, key=key, out=args.out,
                             minimum_system=record["minimum_system_version"],
                             notes=args.notes.read_text(encoding="utf-8")))


if __name__ == "__main__":
    main()
