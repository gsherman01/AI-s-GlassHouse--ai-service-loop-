import pytest
from duration import parse_duration


@pytest.mark.parametrize("text,expected", [
    ("1d", 86400), ("1H30M", 5400), (" 2h 5m 10s ", 7510), ("0s", 0), ("1d1s", 86401),
])
def test_valid(text, expected):
    assert parse_duration(text) == expected


@pytest.mark.parametrize("text", ["", "   ", "10", "1.5h", "-1h", "30m1h", "1h1h", "5x", "h"])
def test_invalid(text):
    with pytest.raises(ValueError):
        parse_duration(text)
