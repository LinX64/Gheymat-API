import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED = HERE / "fixtures" / "feed_digests.json"
BUILD = "import json, pathlib, sys; import feed_build; print(json.dumps(feed_build.build(pathlib.Path(sys.argv[1]))))"


def short(run):
    files = {folder: f"{len(rows)} {hashlib.sha256(chr(10).join(rows).encode()).hexdigest()}" for folder, rows in run["files"].items()}
    return {**run, "files": files}


def test_the_same_inputs_build_the_same_feed(tmp_path):
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(HERE), "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, "-c", BUILD, str(tmp_path / "feed")], env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr[-3000:]
    built = json.loads(done.stdout)
    got, expected = [short(run) for run in built], json.loads(EXPECTED.read_text(encoding="utf-8"))
    if got != expected:
        print("BUILT " + json.dumps(built, ensure_ascii=False))
        print("SHORT " + json.dumps(got, ensure_ascii=False))
    assert got == expected
