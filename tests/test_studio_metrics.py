import pytest
from scripts.evaluate_studio import evaluate, match, read


def test_one_to_one_and_negatives():
    lift = ("lift", 1, 2)
    out = evaluate({"a": [lift], "b": []}, {"a": [lift, lift], "b": [lift]})
    assert out["micro"]["tp"] == 1 and out["micro"]["fp"] == 2
    assert out["signals"]["lift"]["negative_clip_fpr"] == 1
    assert out["signals"]["hands"]["precision"] is None


def test_matching_reassigns_and_checks_signal():
    assert match([("wash", 0, 2), ("wash", 1, 3)], [("wash", .4, 2.4), ("wash", 0, 2)], .5) == 2
    result = evaluate({"a": [("hands", 0, 2)]}, {"a": [("mouth", 0, 2)]})
    assert result["micro"]["tp"] == 0 and result["micro"]["fn"] == 1


def test_explicit_empty_and_invalid(tmp_path):
    path = tmp_path / "cases.csv"
    path.write_text("clip,signal,start,end\nx,none,,\n", encoding="utf8")
    assert read(path) == {"x": []}
    with pytest.raises(ValueError):
        evaluate(read(path), {"y": []})
    path.write_text("clip,signal,start,end\nx,wash,4,2\n", encoding="utf8")
    with pytest.raises(ValueError):
        read(path)
