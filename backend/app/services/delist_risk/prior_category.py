"""The '(was X)' prior-category suffix the delist-risk classifier stores on
[DELIST_RISK] reasons so a recovered coin can be restored. Shared by the
classifier (parse on recovery) and the weekly coin review (refresh the stored
prior). Lives apart from the classifier because the classifier imports
coin_review_service."""
import re
from typing import Optional

_WAS_RE = re.compile(r"\(was ([A-Z_]+)\)")
REASON_MAX_LEN = 500


def _trailing_prior_match(reason: Optional[str]) -> Optional["re.Match[str]"]:
    """The last '(was X)' match, only if it ends the string (the classifier
    appends it last; an earlier one can come from AI text)."""
    if not reason:
        return None
    matches = list(_WAS_RE.finditer(reason))
    if not matches or matches[-1].end() != len(reason):
        return None
    return matches[-1]


def parse_prior_category(reason: Optional[str]) -> Optional[str]:
    """Extract the trailing '(was X)' prior category stored when we flagged the coin."""
    m = _trailing_prior_match(reason)
    return m.group(1) if m else None


def replace_trailing_prior(reason: Optional[str], new_prior: str) -> Optional[str]:
    """Rewrite only the trailing '(was X)' suffix to new_prior.

    Returns None when reason has no '(was X)' suffix at its very end (nothing
    to refresh) or the result would exceed REASON_MAX_LEN; everything before
    the suffix is preserved byte-for-byte.
    """
    last = _trailing_prior_match(reason)
    if last is None:
        return None
    new = f"{reason[:last.start()]}(was {new_prior})"
    return new if len(new) <= REASON_MAX_LEN else None
