from parser import parse_tags


def test_parse_tags_empty():
    assert parse_tags("") == []
    assert parse_tags("   ") == []
