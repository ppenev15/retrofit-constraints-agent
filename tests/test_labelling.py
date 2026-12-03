"""make eval-import: validation and write-back, on synthetic files (no DB, no LLM)."""
import csv
import json

from retrofit_agent import labelling

QS = [
    {"id": "q1", "type": "measure/heat_pump", "uprn": 111111111111, "question": "Is {home} ok?",
     "expected": {"constraints": {"conservation_area": {"status": "applies", "ids": ["CA:1"]},
                                  "flood_zone": {"status": "none_found", "ids": []}}},
     "label_status": "unchecked"},
    {"id": "q2", "type": "refusal/no_address", "uprn": None, "question": "Is my house listed?",
     "expected": {"behaviour": "ask which home"}, "label_status": "unchecked"},
]
PRIV = [{"id": "q1", "uprn": 111111111111, "measure": "heat_pump", "expected_suitability": "possible",
         "label_status": "unchecked"}]


def setup(tmp_path, rows):
    qp, pp, cp, np_ = (tmp_path / n for n in ("q.jsonl", "p.jsonl", "l.csv", "n.jsonl"))
    qp.write_text("".join(json.dumps(q) + "\n" for q in QS))
    pp.write_text("".join(json.dumps(p) + "\n" for p in PRIV))
    base = {"q1": "conservation_area=applies CA:1 | flood_zone=none_found | heat_pump=possible",
            "q2": "behaviour=ask which home"}
    with open(cp, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=labelling.COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({"drafted_expected": base[r["id"]], "status": "unchecked", **r})
    return dict(csv_path=cp, questions_path=qp, private_path=pp, notes_path=np_)


def load(p):
    return [json.loads(line) for line in open(p)]


def test_agree_and_correct(tmp_path):
    paths = setup(tmp_path, [
        {"id": "q1", "my_verdict": "heat_pump=constrained | flood_zone=applies FZ:9", "status": "checked",
         "my_note": "flood record missed"},
        {"id": "q2", "my_verdict": "agree", "status": "checked"}])
    r = labelling.import_labels(**paths)
    assert not r.errors and (r.checked, r.corrected) == (2, 1)
    q1, q2 = load(paths["questions_path"])
    assert q1["label_status"] == q2["label_status"] == "checked"
    assert q1["expected"]["constraints"]["flood_zone"] == {"status": "applies", "ids": ["FZ:9"]}
    assert load(paths["private_path"])[0] == {**PRIV[0], "expected_suitability": "constrained",
                                              "label_status": "checked"}
    assert load(paths["notes_path"])[0]["my_note"] == "flood record missed"


def test_invalid_rows_write_nothing(tmp_path):
    paths = setup(tmp_path, [
        {"id": "q1", "my_verdict": "heat_pump=great | listed_building=applies CA:1", "status": "checked"},
        {"id": "q2", "my_verdict": "", "status": "checked"}])
    before = paths["questions_path"].read_text()
    r = labelling.import_labels(**paths)
    msgs = " ".join(r.errors)
    assert "heat_pump: must be one of" in msgs
    assert "ids must start with NHLE:" in msgs
    assert "checked row needs my_verdict" in msgs
    assert paths["questions_path"].read_text() == before and not paths["notes_path"].exists()


def test_missing_and_unknown_rows(tmp_path):
    paths = setup(tmp_path, [{"id": "q1", "status": "maybe"}])
    r = labelling.import_labels(**paths)
    assert any("status must be" in e for e in r.errors)
    assert any("missing from the CSV: ['q2']" in e for e in r.errors)


def test_format_and_parse_roundtrip():
    exp = {"constraints": {"conservation_area": {"status": "applies", "ids": ["CA:1"]},
                           "listed_building": {"status": "none_found", "ids": []}}, "solar_pv": "poor"}
    text = labelling.format_expected(exp)
    assert text == "conservation_area=applies CA:1 | listed_building=none_found | solar_pv=poor"
    assert labelling.parse_expected(text) == {"conservation_area": "applies CA:1",
                                              "listed_building": "none_found", "solar_pv": "poor"}
