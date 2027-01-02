"""Check the packaged scorer and time actual visible candidate label paints."""

import argparse
import json
import math
import os
from pathlib import Path
import random
import shutil
import statistics
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("app", type=Path)
    parser.add_argument("--tm", type=Path)
    args = parser.parse_args()
    app = args.app.resolve(strict=True)
    with tempfile.TemporaryDirectory() as d:
        os.environ["FOLITH_OUTPUT_DIR"] = os.environ["FOLITH_DESKTOP_DATA_DIR"] = d
        import core
        import tm_fuzzy_performance_test as fixture

        core.OUTPUT_DIR = Path(d)
        source = core.tm_path(None)
        if args.tm:
            shutil.copyfile(args.tm, source)
        else:
            core.save_tm(fixture._build_tm(50000, fixture._prose_sentence))
        index = fixture.tm_store.tm_candidate_index(core.load_tm(), fixture.TARGET_LANG)
        queries = random.Random(1211).sample([s for s in index.sources if len(s) >= 80], 101)
        timings = []
        for i in range(3):
            with tempfile.TemporaryDirectory() as workspace:
                root = Path(workspace)
                shutil.copyfile(source, root / source.name)
                (root / "queries.json").write_text(json.dumps(queries))
                env = dict(os.environ, FOLITH_OUTPUT_DIR=workspace, FOLITH_DESKTOP_DATA_DIR=workspace)
                env.pop("PYTHONPATH", None)
                subprocess.run([str(app), "--tm-native-probe"], env=env, check=True, timeout=240)
                result = json.loads((root / "result.json").read_text())
                times = result["paint"]
                if len(times) != 100 or not all(result["calls"]):
                    raise RuntimeError("incomplete frozen probe")
                timings.append(sorted(times)[math.ceil(0.95 * len(times)) - 1])
                print(i + 1, result["calls"], "paint P95 ms", timings[-1], flush=True)
        if statistics.median(timings) > 100:
            raise SystemExit("candidate display P95 exceeds 100 ms")


if __name__ == "__main__":
    main()
