from retrofit_agent.listed_match import house_number, matches, parse_entry_numbers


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
