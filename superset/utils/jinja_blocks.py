# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""
Linear-time scanning for balanced Jinja blocks in SQL text.

A block is an opening delimiter (``{{``, ``{%`` or ``{#``) followed, anywhere
later, by its closing delimiter (``}}``, ``%}`` or ``#}``). That is what the
pattern ``\\{\\{.*?\\}\\}|\\{%.*?%\\}|\\{#.*?#\\}`` matches under ``re.DOTALL``,
but a lazy match retried from every opening delimiter takes quadratic time on
a run of openers with no closer. These helpers give the same results with
``str.find`` and ``str.rfind``, so the time they take grows linearly with the
input.
"""

from __future__ import annotations

#: Closing delimiter for each character that can follow ``{`` to open a block.
_CLOSERS = {"{": "}}", "%": "%}", "#": "#}"}


def strip_jinja_blocks(text: str, placeholder: str = " NULL ") -> str:
    """
    Replace each balanced ``{{ }}`` / ``{% %}`` / ``{# #}`` block with
    ``placeholder``.

    Returns the same string as ``re.sub(r"\\{\\{.*?\\}\\}|\\{%.*?%\\}|\\{#.*?#\\}",
    placeholder, text, flags=re.DOTALL)``. An opening delimiter whose closer
    never appears after it is skipped in constant time by comparing against the
    closer's last position in ``text``.
    """
    last = {closer: text.rfind(closer) for closer in _CLOSERS.values()}
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == "{" and i + 1 < n and text[i + 1] in _CLOSERS:
            closer = _CLOSERS[text[i + 1]]
            if last[closer] >= i + 2:
                out.append(placeholder)
                i = text.find(closer, i + 2) + len(closer)
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def strip_delimited(text: str, opener: str, closer: str, placeholder: str) -> str:
    """
    Replace each ``opener ... closer`` span with ``placeholder``.

    Returns the same string as ``re.sub(re.escape(opener) + ".*?" +
    re.escape(closer), placeholder, text, flags=re.DOTALL)`` for one kind of
    delimiter pair. Once an opener has no closer after it, no later opener can
    have one either, so the scan stops there.
    """
    last = text.rfind(closer)
    out: list[str] = []
    pos = 0
    while True:
        start = text.find(opener, pos)
        if start == -1 or last < start + len(opener):
            break
        end = text.find(closer, start + len(opener))
        out.append(text[pos:start])
        out.append(placeholder)
        pos = end + len(closer)
    out.append(text[pos:])
    return "".join(out)


def contains_jinja_block(text: str | None) -> bool:
    """
    Whether ``text`` contains a balanced ``{{ }}`` / ``{% %}`` / ``{# #}`` block.

    Only the earliest opening delimiter of each kind needs checking, since any
    closer after a later opener is also after the earliest one.
    """
    if not text:
        return False
    for opener, closer in (("{{", "}}"), ("{%", "%}"), ("{#", "#}")):
        start = text.find(opener)
        if start != -1 and text.find(closer, start + len(opener)) != -1:
            return True
    return False
