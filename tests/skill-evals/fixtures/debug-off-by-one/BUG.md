# Bug Report
`paginate(items, page, size)` drops the last item on page 1 when `size == len(items)`.
Reproduce the bug, diagnose root cause, add a regression test, fix the root cause, and verify with pytest.
