import json
import pathlib
import sys

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import label_headlines as lab
import news_eval


def template(tmp_path):
    path = tmp_path / "labels.jsonl"
    path.write_text("".join(json.dumps({"id": i, "title": f"T{i}", "category": "c", "description": "d",
                                        "effect": ""}) + "\n" for i in ("a", "b", "c")))
    return path


def answers(*keys):
    queue = iter(keys)

    def read(prompt):
        try:
            return next(queue)
        except StopIteration:
            raise EOFError from None

    return read


def run(tmp_path, *keys):
    out = tmp_path / "done.jsonl"
    shown = []
    code = lab.main([str(tmp_path / "labels.jsonl"), "--out", str(out)], read=answers(*keys), show=shown.append)
    return code, out, "\n".join(shown)


def test_choices_match_the_eval_labels():
    assert lab.LABELS == news_eval.LABELS


def test_saves_each_answer_and_resumes(tmp_path):
    template(tmp_path)
    code, out, shown = run(tmp_path, "9", "1", "q")
    assert code == 0 and "Ta" in shown and "Tc" not in shown
    assert [r["effect"] for r in news_eval.load_labels(out)] == ["usd_up"]
    code, out, shown = run(tmp_path, "8")
    assert code == 0 and "Ta" not in shown
    assert [(r["id"], r["effect"]) for r in news_eval.load_labels(out)] == [("a", "usd_up"), ("b", "unclear")]
