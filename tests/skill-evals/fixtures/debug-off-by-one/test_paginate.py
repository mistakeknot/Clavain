from paginate import paginate


def test_paginate_single_full_page():
    assert paginate([1, 2, 3], 1, 3) == [1, 2, 3]
