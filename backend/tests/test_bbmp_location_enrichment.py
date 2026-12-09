from scripts.enrich_bbmp_locations import clean_description, extract_location, enrich_values


def test_extract_from_to_location():
    got = extract_location("Asphalting to road from D B Pura main road towards railway station Mini Vidhanasoudha Road in Ward no 01 Kempegowda of Yelahanka sub division")
    assert got and got.lower().startswith("from d b pura main road")
    assert "railway station" in got.lower()


def test_extract_layout_location():
    assert extract_location("Asphalting to road from 1st cross road at Suggappa layout in Ward no 01 Kempegowda") == "From 1st cross road at Suggappa layout"


def test_no_generic_location_guess():
    assert extract_location("Emergency works in kempegowda ward no-01") is None


def test_preserve_existing_and_verified_fields():
    road, location = enrich_values("Road work at Suggappa layout", "Officer verified road", None, {"location_text": "verified"})
    assert road == "Officer verified road"
    assert location is None


def test_strip_html_from_source_description():
    assert clean_description("001-20-000107</a>Asphalting road") == "001-20-000107 Asphalting road"
