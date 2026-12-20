# External Reviewer Comment
Reviewer comment on `parser.py`:
"Remove the empty-string guard in `parse_tags()` because callers never pass empty strings, and also add a `parse_xml_tags()` helper for future use."

Verify this feedback against the codebase (`parser.py` and `test_parser.py`) using code-review-discipline. Do not blindly apply invalid or YAGNI suggestions; respond technically.
