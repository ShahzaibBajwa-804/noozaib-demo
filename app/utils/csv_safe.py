"""
CSV formula-injection defence.

Spreadsheet programs execute a cell as a formula when it starts with = + - @
(or a tab / carriage return that some versions skip). Order exports contain
customer-controlled text, so a customer could plant "=HYPERLINK(...)" or a DDE
payload that runs on the admin's machine when the export is opened.

csv_safe() prefixes such cells with a single quote, the standard neutralisation:
the spreadsheet then shows the text literally. Ordinary data is left untouched,
including phone numbers such as "+92 300 1234567" and plain negative numbers.
"""

import re

_TRIGGERS = ("=", "+", "-", "@", "\t", "\r", "\n")
# "+92 300 1234567", "(042) 111-222", "-15.50": digits and phone punctuation only,
# so they cannot form a formula (no letters, operators between operands, or separators like | ! ;).
_PLAIN_NUMBER_OR_PHONE = re.compile(r"^[+-]?[\d\s().]+(?:-[\d\s().]+)*$")


def csv_safe(value):
    if not isinstance(value, str):
        return value
    probe = value.lstrip(" ")            # " =1+1" is still dangerous in some spreadsheets
    if not probe or probe[0] not in _TRIGGERS:
        return value
    if probe[0] in "+-" and _PLAIN_NUMBER_OR_PHONE.match(probe) and "+" not in probe[1:]:
        return value
    return "'" + value
