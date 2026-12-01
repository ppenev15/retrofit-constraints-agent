from retrofit_agent.grounding import check

KNOWN = {"CA:44015795", "A4:7010009961", "PDR:14A", "NHLE:1392942", "DS:flood-zone@2026-12-01",
         "EPC:0000-0000-0000-0000-0000"}


def test_cited_answer_passes():
    a = ("The home is in the Jericho Conservation Area [CA:44015795]. "
         "The Jericho Article 4 direction removes solar PD rights [A4:7010009961] [PDR:14A]. "
         "It was not found in Flood Zone 2 or 3 in the dataset checked [DS:flood-zone@2026-12-01].")
    assert check(a, KNOWN) == []


def test_uncited_constraint_is_flagged():
    issues = check("This house is a listed building, so you need consent.", KNOWN)
    assert [i.kind for i in issues] == ["uncited_constraint"]


def test_wrong_kind_of_citation_is_flagged():
    # cites an EPC for a conservation-area claim
    issues = check("It is in a conservation area [EPC:0000-0000-0000-0000-0000].", KNOWN)
    assert issues and issues[0].kind == "uncited_constraint"


def test_invented_id_is_flagged():
    issues = check("It is in a conservation area [CA:999].", KNOWN)
    assert any(i.kind == "unknown_citation" for i in issues)
