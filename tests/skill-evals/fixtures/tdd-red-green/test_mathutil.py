from mathutil import clamp


def test_clamp_in_range():
    assert clamp(5, 0, 10) == 5
