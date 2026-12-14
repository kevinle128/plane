# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Text helpers that follow JavaScript rules.

The VTC SSO ticket format is defined by reference code written in JavaScript, so the
whitespace set and the digit rules must match it and not the Python defaults.
"""

# Whitespace set of String.prototype.trim and of the "\s" class in JavaScript.
JS_WHITESPACE = "\t\n\v\f\r                  　﻿"

# The same set as a regular expression character class body.
JS_WHITESPACE_CLASS = "\\t\\n\\v\\f\\r \\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff"


def js_trim(value: str) -> str:
    return value.strip(JS_WHITESPACE)


def to_ascii(value: str) -> str:
    """Replace every UTF-16 code unit above 0x7F with "?".

    .NET ASCII encoding does this; a character outside the BMP is two code units, so it
    becomes two question marks.
    """
    out = []
    for char in value:
        code = ord(char)
        if code <= 0x7F:
            out.append(char)
        elif code > 0xFFFF:
            out.append("??")
        else:
            out.append("?")
    return "".join(out)
