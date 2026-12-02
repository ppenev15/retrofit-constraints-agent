from retrofit_agent.listed_match import house_number, matches, parse_entry_addresses, parse_entry_numbers


def test_range():
    nums, street = parse_entry_numbers("96-101, WALTON STREET")
    assert street == "WALTON STREET" and nums == {"96", "97", "98", "99", "100", "101"}


def test_list_with_suffix():
    nums, _ = parse_entry_numbers("1, 1A AND 2, WALTON STREET")
    assert nums == {"1", "1A", "2"}
    assert matches(nums, "1A") and not matches(nums, "1B")


def test_non_address():
    assert parse_entry_numbers("Church of St Barnabas") is None
    assert parse_entry_numbers("ST BARNABAS SCHOOL (CHURCH OF ENGLAND SENIOR SCHOOL)") is None


def test_house_number_and_flats():
    assert house_number("Flat 2, 98a Walton Street", "WALTON STREET") == "98A"
    nums, _ = parse_entry_numbers("96-101, WALTON STREET")
    assert matches(nums, "98A") and not matches(nums, "102")
    assert not matches({"119A"}, "119")


def test_nos_to_range_and_multiple_streets():
    groups = parse_entry_addresses("NOS. 2 TO 63, ST JOHN STREET AND 5, PUSEY STREET")
    assert groups == [({str(i) for i in range(2, 64)}, "ST JOHN STREET"), ({"5"}, "PUSEY STREET")]
    assert parse_entry_addresses("NO. 7, EXAMPLE ROAD") == [({"7"}, "EXAMPLE ROAD")]
    assert parse_entry_addresses("1, 1A AND 2, WALTON STREET") == [({"1", "1A", "2"}, "WALTON STREET")]
    assert parse_entry_addresses("WORCESTER COLLEGE, BOUNDARY WALL STRETCHING 60 YARDS SOUTH TO THE GATE") == []


def test_study_street_excludes_longer_street_names():
    from retrofit_agent.config import study_street_of
    assert study_street_of("Flat 3, 912 Hythe Bridge Street") is None
    assert study_street_of("912 Bridge Street") == "BRIDGE STREET"
    assert study_street_of("Flat 2, Sample Court, Bridge Street") == "BRIDGE STREET"
    assert study_street_of("900-902, Walton Street") == "WALTON STREET"
    assert study_street_of("Great Clarendon Street") == "GREAT CLARENDON STREET"
