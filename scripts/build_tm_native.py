"""Build and install the locked compute extension in the bundler's interpreter."""

from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as out:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "maturin",
            "build",
            "--release",
            "--locked",
            "-i",
            sys.executable,
            "--manifest-path",
            str(root / "native/tm/Cargo.toml"),
            "--out",
            out,
        ],
        check=True,
    )
    (wheel,) = Path(out).glob("*.whl")
    subprocess.run([sys.executable, "-m", "pip", "install", "--no-index", "--force-reinstall", str(wheel)], check=True)
subprocess.run([sys.executable, "-c", "from folith_tm_native import bounds, Scorer"], check=True)
