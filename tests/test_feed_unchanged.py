import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED = HERE / "fixtures" / "feed_digests.json"


def test_the_same_inputs_build_the_same_documents(tmp_path):
    env = {"PATH": os.environ["PATH"], "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, str(HERE / "feed_build.py"), str(tmp_path)], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-3000:]
    got = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
    wrong = [{name: digest for name, digest in {**new["changed"], **old["changed"]}.items()
              if new["changed"].get(name) != old["changed"].get(name)} for new, old in zip(got, expected)]
    if got != expected:
        print("BUILT " + json.dumps(got, sort_keys=True))
        print("LOG " + (done.stdout + done.stderr)[-6000:])
    assert [sorted(names)[:20] for names in wrong] == [[]] * len(got) and got == expected
