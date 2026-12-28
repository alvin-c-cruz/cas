"""Order by document number, compared as numbers (CV-ORD A, owner 28 Dec 2026: the downloaded journal runs by CV
number, lowest first, in both CORP and EXTRA).

A document number is typed text ("999", "1234E", "CV-2026-0010"), so a plain string sort puts "1000" before "999"
(CAS-DEVELOPMENT.md, "Document numbering"). The key splits the number into its text and digit runs and compares the
digit runs as numbers. The runs always alternate starting with text, so any two keys compare position by position
without comparing a number with a text. A blank number sorts last.
"""
import re

_DIGITS = re.compile(r'(\d+)')


def document_number_key(number):
    """Sort key: '999' < '1000' < '10000'; '999E' < '1000E'; 'CV-2026-0009' < 'CV-2026-0010'; blank last."""
    text = (number or '').strip().upper()
    if not text:
        return (1, ())
    parts = _DIGITS.split(text)
    return (0, tuple(int(p) if i % 2 else p for i, p in enumerate(parts)))
