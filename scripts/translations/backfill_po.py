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
"""Backfill missing translations in a .po file using Claude AI.

For each untranslated (empty msgstr) entry in the target language, the script
sends the English source string along with all available translations in other
languages to Claude as context, then writes the AI-generated translation back
into the .po file marked as #, fuzzy for human review.

Usage:
  # Build the translation index first (one-time or when .po files change)
  python scripts/translations/build_translation_index.py

  # Backfill French translations
  python scripts/translations/backfill_po.py --lang fr

  # Dry run (print what would be translated without writing)
  python scripts/translations/backfill_po.py --lang de --dry-run

  # Limit to 100 entries and pin a specific model
  python scripts/translations/backfill_po.py --lang es --limit 100 \
    --model claude-opus-5-5

Options:
  --lang LANG        ISO language code to backfill (required)
  --batch-size N     Number of strings per Claude request (default: 50)
  --limit N          Stop after translating N entries (default: unlimited)
  --min-context N    Skip entries with fewer than N existing translations across
                     reference languages (default: 0 — translate everything)
  --model MODEL      Claude model ID or alias (default: sonnet, i.e. the latest
                     Sonnet; the alias is resolved once per run and the concrete
                     model ID is recorded in each entry's attribution comment)
  --index PATH       Path to translation_index.json (default: auto-detect)
  --dry-run          Print translations without writing to .po file
  --no-fuzzy         Do not mark generated translations as fuzzy (default: mark fuzzy)
"""

from __future__ import annotations

import argparse
import copy
import gettext
import json
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

try:
    import polib  # type: ignore[import-untyped]
except ImportError:
    print("polib is required. Run: pip install polib", file=sys.stderr)
    sys.exit(1)

TRANSLATIONS_DIR = Path(__file__).parent.parent.parent / "superset" / "translations"
DEFAULT_INDEX = TRANSLATIONS_DIR / "translation_index.json"
# A Claude Code model alias rather than a pinned ID, so the script tracks the
# latest Sonnet without edits. ``resolve_model`` turns it into the concrete ID
# that gets recorded in the attribution comment.
DEFAULT_MODEL = "sonnet"
_CLAUDE_MODEL_ALIASES = frozenset({"sonnet", "opus", "haiku"})
DEFAULT_BATCH_SIZE = 50

_ASF_LICENSE_HEADER = """\
# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""

# Language names for the prompt, keyed by ISO code
LANGUAGE_NAMES: dict[str, str] = {
    "ar": "Arabic",
    "ca": "Catalan",
    "cs": "Czech",
    "de": "German",
    "es": "Spanish",
    "fa": "Persian (Farsi)",
    "fi": "Finnish",
    "fr": "French",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "lv": "Latvian",
    "mi": "Māori",
    "nl": "Dutch",
    "pl": "Polish",
    "pt": "Portuguese",
    "pt_BR": "Brazilian Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "sr": "Serbian (Cyrillic script)",
    "sr_Latn": "Serbian (Latin script)",
    "th": "Thai",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "zh": "Chinese (Simplified)",
    "zh_TW": "Chinese (Traditional)",
}


def _ensure_license_header(po_path: Path, *, dry_run: bool = False) -> None:
    """Prepend the ASF license header to the .po file if it is missing."""
    content = po_path.read_text(encoding="utf-8")
    if "Licensed to the Apache Software Foundation" not in content:
        if dry_run:
            print(
                f"[dry-run] Would add ASF license header to {po_path}", file=sys.stderr
            )
        else:
            po_path.write_text(_ASF_LICENSE_HEADER + content, encoding="utf-8")
            print(f"Added ASF license header to {po_path}", file=sys.stderr)


def _lang_name(code: str) -> str:
    """Return a human-readable language name for an ISO language code."""
    return LANGUAGE_NAMES.get(code, code)


# An ISO 639-1/639-2 code, optionally followed by an ISO 3166 region
# (``_BR``, two uppercase) or an ISO 15924 script (``_Latn``, titlecase). The
# script subtag matters for catalogs like ``sr_Latn`` (Serbian in Latin script);
# without it the code was rejected and the catalog silently skipped.
_LANG_CODE_RE: re.Pattern[str] = re.compile(r"[a-z]{2,3}(_([A-Z]{2}|[A-Z][a-z]{3}))?")


def _is_valid_lang_code(lang: str) -> bool:
    """Validate a language code before it lands, unsanitized, in a filesystem path.

    Guards against path traversal while allowing the region and script subtags
    Superset actually ships (e.g. ``pt_BR``, ``sr_Latn``).
    """
    return bool(_LANG_CODE_RE.fullmatch(lang))


def _plural_key(msgid: str, msgid_plural: str) -> str:
    """Build the translation index key used for pluralized entries."""
    return f"{msgid}\x00{msgid_plural}"


def _is_missing(entry: polib.POEntry) -> bool:
    """Return True for entries that need a translation."""
    if entry.obsolete:
        return False
    if entry.msgid_plural:
        return not any(v for v in entry.msgstr_plural.values())
    return not entry.msgstr


# Canonical registry of msgids that must never be machine-translated: literal
# tokens compared against source (SQL keywords, confirmation words), enum values
# (d3 interpolation modes), icon names (e.g. "bolt" -> the ⚡ Explore control
# icon), API field names, code constants, and example placeholders. Translating
# them can break icon lookups, enum matching, or API contracts, or is simply
# meaningless (proper nouns, example values). apply_do_not_translate.py stamps
# these msgids in messages.pot with a `#. do-not-translate`
# extracted comment that propagates to every catalog on `pybabel update`.
DO_NOT_TRANSLATE_REGISTRY: Path = TRANSLATIONS_DIR / "do-not-translate.txt"


def _load_do_not_translate(path: Path = DO_NOT_TRANSLATE_REGISTRY) -> frozenset[str]:
    """Load the do-not-translate msgids (skips comment/blank lines).

    Lines are stripped before the blank/comment checks, matching the parsing in
    apply_do_not_translate.py, so trailing whitespace or an indented comment
    never yields a msgid that fails to match a catalog entry.
    """
    if not path.exists():
        return frozenset()
    return frozenset(
        stripped
        for line in path.read_text(encoding="utf-8").splitlines()
        if (stripped := line.strip()) and not stripped.startswith("#")
    )


DO_NOT_TRANSLATE: frozenset[str] = _load_do_not_translate()

# The extracted comment apply_do_not_translate.py stamps after extraction
# (`#. do-not-translate`), propagated from the .pot to every catalog.
_DO_NOT_TRANSLATE_MARKER = "do-not-translate"

# A do-not-translate marker written by hand in a translator comment (e.g. the
# ru catalog's legacy "# Не переводить"), in any phrasing. Honored so a human's
# deliberate decision is never overridden even if a msgid is missing from the
# registry. Matched only in translator comments: extracted comments also carry
# free-text `i18n:` notes, where a phrase like "do not translate as the animal"
# is guidance on meaning, not a marker.
_DO_NOT_TRANSLATE_COMMENT: re.Pattern[str] = re.compile(
    r"не\s+переводить|do[\s-]?not[\s-]?translate|don'?t\s+translate",
    re.IGNORECASE,
)


def _is_do_not_translate(entry: polib.POEntry) -> bool:
    """Return True if an entry must be left for a human (never machine-filled).

    Either its msgid is in the do-not-translate registry, its extracted comment
    has the exact ``do-not-translate`` marker line, or its translator comment
    carries an explicit do-not-translate marker.
    """
    if entry.msgid in DO_NOT_TRANSLATE:
        return True
    if any(
        line.strip() == _DO_NOT_TRANSLATE_MARKER
        for line in (entry.comment or "").splitlines()
    ):
        return True
    return bool(entry.tcomment and _DO_NOT_TRANSLATE_COMMENT.search(entry.tcomment))


_I18N_COMMENT_TAG = "i18n:"


def _developer_note(entry: polib.POEntry) -> str | None:
    """Return the ``i18n:`` translator comment on ``entry``, if any.

    Developers tag a comment in source with ``i18n:`` to say which sense of an
    ambiguous term is meant; ``babel_update.sh`` extracts it into every catalog
    as an extracted comment (``#. i18n: ...``), which polib joins across wrapped
    lines with newlines. Other extracted comments, such as the
    ``do-not-translate`` marker, are not part of the note.
    """
    note: list[str] = []
    in_note = False
    for line in (entry.comment or "").splitlines():
        text = line.strip()
        if text.startswith(_I18N_COMMENT_TAG):
            note.append(text[len(_I18N_COMMENT_TAG) :])
            in_note = True
        elif in_note and text and text != _DO_NOT_TRANSLATE_MARKER:
            note.append(text)
        else:
            in_note = False
    joined = " ".join(" ".join(note).split())
    return joined or None


def _context_langs(
    item: dict[str, Any], index: dict[str, Any], target_lang: str
) -> list[str]:
    """Return sorted list of language codes that have translations for this entry."""
    key = item["index_key"]
    if key not in index:
        return []
    return sorted(
        lang for lang, val in index[key].items() if lang != target_lang and val
    )


def _context_count(
    item: dict[str, Any], index: dict[str, Any], target_lang: str
) -> int:
    """Return the number of other-language translations available for this entry."""
    return len(_context_langs(item, index, target_lang))


def _render_item(
    i: int,
    item: dict[str, Any],
    index: dict[str, Any],
    target_lang: str,
    reference_langs_sorted: list[str],
) -> list[str]:
    """Render one batch entry as prompt lines."""
    lines: list[str] = []
    ctx = _context_count(item, index, target_lang)
    if ctx == 0:
        lines.append(
            f"--- [{i}] (no reference translations — translate conservatively) ---"
        )
    else:
        plural = "s" if ctx != 1 else ""
        lines.append(f"--- [{i}] ({ctx} reference translation{plural}) ---")
    lines.append(f"English: {json.dumps(item['msgid'], ensure_ascii=False)}")
    if item.get("msgid_plural"):
        plural_json = json.dumps(item["msgid_plural"], ensure_ascii=False)
        lines.append(f"English plural: {plural_json}")
    if item.get("developer_note"):
        note_json = json.dumps(item["developer_note"], ensure_ascii=False)
        lines.append(f"Developer note: {note_json}")
    key = item["index_key"]
    if key in index and reference_langs_sorted:
        for lang in reference_langs_sorted:
            val = index[key].get(lang)
            if val is None:
                continue
            if isinstance(val, dict):
                forms = "; ".join(
                    f"[{k}] {json.dumps(v, ensure_ascii=False)}" for k, v in val.items()
                )
                lines.append(f"{_lang_name(lang)}: {forms}")
            else:
                lines.append(
                    f"{_lang_name(lang)}: {json.dumps(val, ensure_ascii=False)}"
                )
    lines.append("")
    return lines


# The numbers a catalog's plural formula is evaluated on.
_PLURAL_SAMPLE = range(1000)
# How many numbers the prompt lists for each plural form.
_PLURAL_EXAMPLES = 6


def _plural_formula(plural_forms: str) -> Callable[[int], int] | None:
    """Return a catalog's ``Plural-Forms`` formula as a function of ``n``.

    ``gettext.c2py`` is the evaluator ``gettext.GNUTranslations`` applies to the
    same header in compiled catalogs. It accepts only C operators, integers and
    ``n``, and raises ValueError for anything else. It is not part of the
    module's public API, so a Python release without it returns None too.
    """
    match = re.search(r"plural\s*=\s*(.+?)\s*;?\s*$", plural_forms)
    c2py = getattr(gettext, "c2py", None)
    if not match or c2py is None:
        return None
    try:
        return c2py(match.group(1))
    except ValueError:
        return None


def plural_form_numbers(plural_forms: str) -> dict[int, list[int]]:
    """Group the numbers 0-999 by the plural form a catalog uses for them.

    Returns ``{form index: [numbers]}`` with a key for each of the header's
    ``nplurals`` forms; a form that no number in 0-999 reaches gets an empty
    list. Returns an empty dict when the header has no readable formula, when
    the formula fails on a number (``n % 0``), or when it returns a form outside
    ``0`` to ``nplurals - 1``.
    """
    formula = _plural_formula(plural_forms)
    if formula is None:
        return {}
    nplurals = re.search(r"nplurals\s*=\s*(\d+)", plural_forms)
    count = int(nplurals.group(1)) if nplurals else 0
    numbers: dict[int, list[int]] = {form: [] for form in range(count)}
    try:
        for n in _PLURAL_SAMPLE:
            numbers.setdefault(formula(n), []).append(n)
    except ArithmeticError:
        return {}
    if count and set(numbers) != set(range(count)):
        return {}
    return dict(sorted(numbers.items()))


def catalog_plural_categories(lang: str, plural_forms: str) -> dict[int, str]:
    """Name each plural form of a catalog with its CLDR plural category.

    Some models key plural forms by CLDR category ("one", "few", "other")
    instead of by form index. The two lists differ: CLDR has "many" for
    Spanish, whose catalog has two forms, and lists Latvian "zero" first while
    the Latvian catalog puts it last. Each form takes the category that most
    of its numbers in 0-999 have, because the Portuguese formula sends 0 to the
    plural form while CLDR calls 0 "one". On a tie, a category other than
    "other" wins. Returns an empty dict when the header or the locale cannot be
    read, when a form has no number in 0-999, or when two forms would take the
    same category.
    """
    from babel.core import Locale, UnknownLocaleError

    numbers = plural_form_numbers(plural_forms)
    try:
        category_of = Locale.parse(lang).plural_form
    except (ValueError, UnknownLocaleError):
        return {}
    categories: dict[int, str] = {}
    for form, form_numbers in numbers.items():
        if not form_numbers:
            return {}
        counts = Counter(category_of(n) for n in form_numbers)
        categories[form] = max(counts, key=lambda c: (counts[c], c != "other"))
    if len(set(categories.values())) < len(categories):
        return {}
    return categories


def _plural_instructions(plural_forms: str) -> list[str]:
    """Prompt lines that say how to answer a plural string for this catalog."""
    numbers = plural_form_numbers(plural_forms)
    if not numbers:
        return [
            "Note: provide ALL plural forms required by the target language "
            "(e.g. French needs 2, Russian needs 3, Arabic needs 6).",
        ]
    lines = [
        "Plural strings: answer each one with a JSON array of exactly "
        f"{len(numbers)} strings, one per plural form, in this order:",
    ]
    for form, form_numbers in numbers.items():
        if not form_numbers:
            lines.append(f"- form {form}: no number below 1000")
            continue
        shown = ", ".join(str(n) for n in form_numbers[:_PLURAL_EXAMPLES])
        more = ", …" if len(form_numbers) > _PLURAL_EXAMPLES else ""
        lines.append(f"- form {form}: n = {shown}{more}")
    example = ", ".join(f'"<form {form}>"' for form in numbers)
    lines.extend(
        [
            f'Example value for a plural string: "<index>": [{example}]',
            "Keep every placeholder, such as %s or %(num)d, in every form."
            " Do not write the number itself.",
            'Do not key the forms by category names such as "one", "few" or "other".',
            'Answer every string without an "English plural" line with one JSON'
            " string, not an array.",
        ]
    )
    return lines


def build_prompt(
    target_lang: str,
    batch: list[dict[str, Any]],
    index: dict[str, Any],
) -> str:
    """Build the Claude prompt for a batch of entries."""
    lang_name = _lang_name(target_lang)

    # Collect which other languages actually have translations for this batch
    reference_langs: set[str] = set()
    for item in batch:
        key = item["index_key"]
        if key in index:
            reference_langs.update(
                lang for lang, val in index[key].items() if lang != target_lang and val
            )
    reference_langs_sorted = sorted(reference_langs)

    lines: list[str] = [
        "You are a professional translator specializing in software UI strings.",
        f"Translate the following English strings into {lang_name} ({target_lang}).",
        "",
        "Rules:",
        "- Preserve all format placeholders exactly: %(name)s, {name}, %s, %d, etc.",
        "- Preserve HTML tags if present.",
        "- Keep the same tone and register as the reference translations.",
        "- For plural forms, provide translations for all plural forms"
        " required by the language.",
        "- Return ONLY a JSON object mapping each numeric index (as a string)"
        " to its translation.",
        "- Do not add any explanation, preamble, or markdown fences.",
        "",
        "Important: Many strings are short fragments or single words that are"
        " ambiguous in English (e.g. 'Scale' could mean a measurement scale,"
        " to scale an image, or fish scales). Use the translations in other"
        " languages as your primary signal for which meaning is intended —"
        " they collectively disambiguate the intended sense. When no"
        " other-language translations are available for an entry, translate"
        " conservatively based on the most common meaning in a data"
        " visualization UI context.",
        "",
    ]

    if any(item.get("developer_note") for item in batch):
        lines.extend(
            [
                "Some strings carry a Developer note, written by the Superset"
                " developers, saying which meaning is intended. A Developer note"
                " is authoritative: when it disagrees with the reference"
                " translations, follow the note, because a reference translation"
                " can itself have the wrong sense.",
                "",
            ]
        )

    if reference_langs_sorted:
        lines.append(
            f"Reference translations are provided per string where available "
            f"({', '.join(_lang_name(lc) for lc in reference_langs_sorted)})."
        )
        lines.append("")

    lines.append("Strings to translate:")
    lines.append("")

    for i, item in enumerate(batch):
        lines.extend(_render_item(i, item, index, target_lang, reference_langs_sorted))

    # Add guidance on plural form counts per language whenever ANY entry in
    # the batch is plural — batches mix singular and plural in .po order, so
    # gating on the first entry would silently drop the guidance whenever
    # the plural entries happen to land after a singular one.
    plural_items = [item for item in batch if item.get("msgid_plural")]
    if plural_items:
        lines.extend(_plural_instructions(plural_items[0].get("plural_forms", "")))
        lines.append("")

    lines.append(
        'Expected output format: {"0": "<translation>", "1": "<translation>", ...}'
    )
    lines.append("(keys are the numeric indices of the strings above)")

    return "\n".join(lines)


def parse_response(text: str, batch_size: int) -> dict[int, str]:
    """Parse the JSON object from Claude's response."""
    # Strip any accidental markdown fences
    text = re.sub(r"^```[^\n]*\n", "", text.strip())
    text = re.sub(r"\n```$", "", text)
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Could not parse response as JSON: {exc}\n\nResponse:\n{text}"
        ) from exc
    # _process_batches only catches ValueError/RuntimeError, so a non-object
    # response (list, scalar, null) must surface as ValueError rather than
    # bubbling up an AttributeError from .items() and aborting the whole run.
    if not isinstance(raw, dict):
        raise ValueError(
            f"Expected a JSON object mapping indices to translations, "
            f"got {type(raw).__name__}.\n\nResponse:\n{text}"
        )
    # Preserve dict/list values as JSON strings so plural responses (where
    # v is a dict of plural forms) can be re-parsed downstream by
    # _apply_translation's json.loads. str(v) on a dict produces Python
    # repr ({'0': 'x'}) which is not valid JSON. A null or boolean is not a
    # translation (str() would write "None" or "True"), so its index is left
    # out and the entry counts as not returned.
    return {
        int(k): (
            json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
        )
        for k, v in raw.items()
        if str(k).isdigit() and v is not None and not isinstance(v, bool)
    }


def _claude_command(claude_bin: str, model: str, *extra: str) -> list[str]:
    """Build a ``claude -p`` invocation for a pure text-in/text-out request.

    Tools are disabled (``--tools ""``): translation never needs file, shell or
    web access, and running with none keeps an unattended run (e.g. the
    scheduled CI backfill) from acting on anything the prompt happens to say.
    """
    return [
        claude_bin,
        "--model",
        model,
        "-p",
        "--tools",
        "",
        "--no-session-persistence",
        *extra,
    ]


# Seconds to wait before each retry of a failed ``claude -p`` call. Gateways
# (and the API under load) fail individual requests transiently; without a
# retry one such failure loses an entire batch.
_RETRY_DELAYS: tuple[float, ...] = (10, 30)


def _run_claude(cmd: list[str], prompt: str) -> subprocess.CompletedProcess[str]:
    """Run a ``claude -p`` command, retrying non-zero exits with backoff.

    Returns the last attempt's result; the caller decides what a final
    failure means.
    """
    for delay in (*_RETRY_DELAYS, None):
        # cmd[0] is resolved via shutil.which — not user-controlled input
        result = subprocess.run(  # noqa: S603
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 or delay is None:
            return result
        print(
            f"  claude exited with code {result.returncode}; retrying in {delay:g}s …",
            file=sys.stderr,
        )
        time.sleep(delay)
    raise AssertionError("unreachable")


def resolve_model(model: str) -> str:
    """Resolve a model alias such as ``sonnet`` to the concrete model ID.

    Anything other than a Claude Code alias (a concrete ``claude-...`` ID, or
    a model served through another Anthropic-compatible gateway via
    ``ANTHROPIC_BASE_URL``) is returned unchanged. For an alias, one tiny
    request is made with JSON output and the model ID it reports is returned,
    so every entry translated in this run is attributed to (and produced by)
    the same pinned model. Falls back to the alias if the response can't be
    read.
    """
    if model not in _CLAUDE_MODEL_ALIASES:
        return model
    claude_bin = shutil.which("claude")
    if not claude_bin:
        raise RuntimeError(
            "claude CLI not found. Install Claude Code or add it to PATH."
        )
    # claude_bin is resolved via shutil.which — not user-controlled input
    result = subprocess.run(  # noqa: S603
        _claude_command(claude_bin, model, "--output-format", "json"),
        input="Reply with the single word OK.",
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"claude exited with code {result.returncode}:\n{result.stderr}"
        )
    try:
        usage = json.loads(result.stdout).get("modelUsage") or {}
    except (json.JSONDecodeError, AttributeError):
        return model
    ids = [m for m in usage if isinstance(m, str) and m.startswith("claude-")]
    preferred = [m for m in ids if model in m]
    return (preferred or ids or [model])[0]


def translate_batch(
    model: str,
    target_lang: str,
    batch: list[dict[str, Any]],
    index: dict[str, Any],
) -> dict[int, str]:
    """Send a batch of strings to Claude via `claude -p`.

    Returns a dict mapping batch index to translated string.
    """
    claude_bin = shutil.which("claude")
    if not claude_bin:
        raise RuntimeError(
            "claude CLI not found. Install Claude Code or add it to PATH."
        )
    prompt = build_prompt(target_lang, batch, index)
    # Pipe the prompt over stdin rather than passing it as argv: a single batch
    # with many reference languages can grow into the tens of KB and approach
    # ARG_MAX on some platforms.
    result = _run_claude(_claude_command(claude_bin, model), prompt)
    if result.returncode != 0:
        raise RuntimeError(
            f"claude exited with code {result.returncode}:\n{result.stderr}"
        )
    return parse_response(result.stdout.strip(), len(batch))


def _translate_single_plaintext(
    model: str,
    target_lang: str,
    item: dict[str, Any],
    index: dict[str, Any],
) -> str | None:
    """Translate a single entry with a plain-text prompt (no JSON envelope).

    Fallback for an entry whose JSON batch response cannot be parsed — typically
    because the source string contains literal double-quotes that the model
    echoes back unescaped, corrupting the surrounding JSON. Asking for a bare
    string sidesteps the JSON contract entirely. Returns the translation text,
    or None if the CLI call fails.
    """
    claude_bin = shutil.which("claude")
    if not claude_bin:
        raise RuntimeError(
            "claude CLI not found. Install Claude Code or add it to PATH."
        )
    lines = [
        "You are a professional translator specializing in software UI strings.",
        f"Translate the following English string into {_lang_name(target_lang)} "
        f"({target_lang}).",
        "Return ONLY the translation as plain text — no surrounding quotes, no "
        "JSON, no markdown fences, no explanation.",
        "Preserve all format placeholders exactly (%(name)s, {name}, %s, %d), any "
        "HTML tags, and any inner quotation marks.",
        "",
        f"English: {item['msgid']}",
    ]
    if item.get("msgid_plural"):
        lines.append(f"English plural: {item['msgid_plural']}")
    if item.get("developer_note"):
        lines.append(
            f"Developer note (authoritative on the intended meaning): "
            f"{item['developer_note']}"
        )
    refs = index.get(item["index_key"], {})
    ref_lines = [
        f"{_lang_name(lang)}: {val}"
        for lang, val in sorted(refs.items())
        if lang != target_lang and isinstance(val, str) and val
    ]
    if ref_lines:
        lines.append("")
        lines.append("Reference translations in other languages:")
        lines.extend(ref_lines)
    prompt = "\n".join(lines)
    result = _run_claude(_claude_command(claude_bin, model), prompt)
    if result.returncode != 0:
        return None
    text = result.stdout.strip()
    # Strip accidental markdown fences or wrapping quotes the model may add.
    text = re.sub(r"^```[^\n]*\n?", "", text)
    text = re.sub(r"\n?```$", "", text).strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    return text or None


def _resilient_translate(
    model: str,
    target_lang: str,
    batch: list[dict[str, Any]],
    index: dict[str, Any],
) -> dict[int, str]:
    """Translate a batch, isolating entries that break the JSON response contract.

    ``translate_batch`` sends the whole batch in one request and parses a single
    JSON object back. A source string containing literal double-quotes can make
    the model emit unescaped quotes, so ``json.loads`` fails and the ENTIRE batch
    would be lost. To salvage the rest, on a parse failure (ValueError) we bisect
    the batch and recurse; a lone entry that still fails falls back to a
    plain-text prompt via ``_translate_single_plaintext``. Returned keys are
    positions within ``batch``. RuntimeError (CLI failure) is left to propagate
    to the caller, preserving the existing per-batch failure handling.
    """
    try:
        return translate_batch(model, target_lang, batch, index)
    except ValueError:
        if len(batch) == 1:
            text = _translate_single_plaintext(model, target_lang, batch[0], index)
            return {0: text} if text else {}
        mid = len(batch) // 2
        left = _resilient_translate(model, target_lang, batch[:mid], index)
        right = _resilient_translate(model, target_lang, batch[mid:], index)
        return {**left, **{k + mid: v for k, v in right.items()}}


_CLDR_CATEGORIES = frozenset({"zero", "one", "two", "few", "many", "other"})
# The general plural categories, which _plural_forms_from_dict lets swap.
_PLURAL_STAND_INS = frozenset({"many", "other"})


def _plural_forms_from_dict(
    answer: dict[str, Any], categories: dict[int, str]
) -> list[str] | None:
    """Order a dict answer's forms by form index, or return None.

    Keys are either all form indices ("0", "1", …, without gaps) or all CLDR
    category names, which ``categories`` maps to form indices.

    In a two-form catalog (es, fr, it, pt) a category answer may swap "many"
    and "other": Spanish {"one", "many"} gives the plural text under "many",
    which CLDR keeps for millions and which is normally the same word there.
    The spare form then fills the missing one. Past two forms the two names
    are different words (Russian "other" and Czech "many" are the fraction
    forms), so a swap could put a fraction form in the general plural slot;
    those answers return None and the entry waits for the next run. A
    singular such as "one" never stands in: in a one-form catalog (ja, zh,
    ko, th) the form serves every count. Any other mismatch returns None.
    """
    keys = set(answer)
    if keys == {str(i) for i in range(len(keys))}:
        return [answer[str(i)] for i in range(len(keys))]
    if categories and keys <= _CLDR_CATEGORIES:
        needed = set(categories.values())
        missing = needed - keys
        spare = keys - needed
        if (
            len(categories) == 2
            and len(missing) == len(spare) == 1
            and missing | spare <= _PLURAL_STAND_INS
        ):
            answer = {**answer, missing.pop(): answer[spare.pop()]}
        elif missing:
            return None
        return [answer[categories[form]] for form in sorted(categories)]
    return None


def _apply_plural_translation(
    entry: polib.POEntry,
    translation: str,
    categories: dict[int, str] | None = None,
) -> bool:
    """Distribute a model response across the entry's plural forms.

    The model may return a JSON list in form order (["form0", "form1"]), a JSON
    dict keyed by form index ({"0": "form0", "1": "form1"}) or by CLDR category
    ({"one": "form0", "other": "form1"}, mapped through ``categories``), a JSON
    string, or a plain non-JSON string (older models that ignore the JSON
    instruction). A string is one form, so it fills only a one-form entry.

    Returns False, and leaves the entry unchanged, when the response cannot be
    mapped onto the forms, has more or fewer forms than the entry, or holds an
    empty or non-string form. Another number of forms means another order than
    the catalog's: the three CLDR categories for a two-form Spanish entry, or
    "one" and "other" for a three-form Russian entry, whose form 1 is for 2-4.
    """
    try:
        answer = json.loads(translation)
    except (json.JSONDecodeError, ValueError):
        answer = translation

    forms: list[Any] | None
    if isinstance(answer, str):
        forms = [answer]
    elif isinstance(answer, list):
        forms = answer
    elif isinstance(answer, dict):
        forms = _plural_forms_from_dict(answer, categories or {})
    else:
        forms = None

    if (
        not forms
        or len(forms) != len(entry.msgstr_plural)
        or not all(isinstance(f, str) and f for f in forms)
    ):
        return False
    for k, form in zip(sorted(entry.msgstr_plural), forms, strict=True):
        entry.msgstr_plural[k] = form
    return True


def _is_json_container(text: str) -> bool:
    """Whether ``text`` is a JSON array or object rather than a translation."""
    try:
        return isinstance(json.loads(text), (list, dict))
    except ValueError:
        return False


def _apply_translation(
    entry: polib.POEntry,
    translation: str,
    item: dict[str, Any],
    model: str,
    mark_fuzzy: bool,
    plural_categories: dict[int, str] | None = None,
) -> bool:
    """Write a translation string into a POEntry and add attribution.

    Returns False, and leaves the entry unchanged, when a plural response
    cannot be mapped onto the entry's forms, or when a singular entry gets a
    JSON array or object. No catalog string is one, and the prompt asks for
    arrays only for plural entries.
    """
    if entry.msgid_plural:
        if not _apply_plural_translation(entry, translation, plural_categories):
            return False
    elif _is_json_container(translation):
        return False
    else:
        entry.msgstr = translation

    if mark_fuzzy and "fuzzy" not in entry.flags:
        entry.flags.append("fuzzy")

    refs = item["context_langs"]
    refs_tag = f" [refs: {', '.join(refs)}]" if refs else " [no refs]"
    attribution = f"Machine-translated via backfill_po.py ({model}){refs_tag}"
    if entry.tcomment:
        if attribution not in entry.tcomment:
            entry.tcomment = f"{entry.tcomment}\n{attribution}"
    else:
        entry.tcomment = attribution
    return True


def _build_batch_items(
    entries: list[polib.POEntry],
    index: dict[str, Any],
    lang: str,
    plural_forms: str = "",
) -> list[dict[str, Any]]:
    """Convert a list of POEntries into the dict format used by translate_batch.

    Plural items carry the catalog's ``Plural-Forms`` header, from which the
    prompt states the forms to return.
    """
    items: list[dict[str, Any]] = []
    for entry in entries:
        if entry.msgid_plural:
            item: dict[str, Any] = {
                "msgid": entry.msgid,
                "msgid_plural": entry.msgid_plural,
                "index_key": _plural_key(entry.msgid, entry.msgid_plural),
                "is_plural": True,
                "plural_forms": plural_forms,
            }
        else:
            item = {
                "msgid": entry.msgid,
                "index_key": entry.msgid,
                "is_plural": False,
            }
        if note := _developer_note(entry):
            item["developer_note"] = note
        item["context_langs"] = _context_langs(item, index, lang)
        item["context_count"] = len(item["context_langs"])
        items.append(item)
    return items


def _process_batches(
    missing: list[polib.POEntry],
    index: dict[str, Any],
    lang: str,
    batch_size: int,
    model: str,
    dry_run: bool,
    mark_fuzzy: bool,
    cat: polib.POFile | None = None,
    po_path: Path | None = None,
) -> tuple[int, int]:
    """Translate missing entries in batches. Returns (translated, failed) counts.

    When ``cat`` and ``po_path`` are provided and ``dry_run`` is False, the
    catalog is saved to disk after each batch that produced at least one
    successful translation. This means a crash mid-run only loses the in-flight
    batch rather than every batch translated so far. Each save is normalized to
    Babel's formatting, so a run that stops early still leaves a catalog that
    differs from the committed one only by the entries it filled.
    """
    translated_count = 0
    failed_count = 0
    plural_forms = cat.metadata.get("Plural-Forms", "") if cat is not None else ""
    plural_categories = catalog_plural_categories(lang, plural_forms)
    # The catalog as it stood before this run; each save keeps the original
    # text of every entry the run didn't change.
    baseline = (
        po_path.read_text(encoding="utf-8")
        if po_path is not None and po_path.exists() and not dry_run
        else None
    )
    for batch_start in range(0, len(missing), batch_size):
        batch_entries = missing[batch_start : batch_start + batch_size]
        batch_items = _build_batch_items(batch_entries, index, lang, plural_forms)
        end = min(batch_start + batch_size, len(missing))
        print(
            f"  Translating entries {batch_start + 1}–{end} of {len(missing)} …",
            file=sys.stderr,
        )
        try:
            translations = _resilient_translate(model, lang, batch_items, index)
        except (ValueError, RuntimeError) as exc:
            print(f"  ERROR in batch starting at {batch_start}: {exc}", file=sys.stderr)
            failed_count += len(batch_entries)
            continue
        batch_applied = 0
        for i, entry in enumerate(batch_entries):
            translation = translations.get(i)
            if translation is None:
                print(
                    f"  WARNING: no translation returned for index {i} "
                    f"(msgid: {entry.msgid[:60]!r})",
                    file=sys.stderr,
                )
                failed_count += 1
                continue
            # A dry run applies the answer to a copy, so it counts the answers
            # a real run would reject.
            target = copy.deepcopy(entry) if dry_run else entry
            if not _apply_translation(
                target,
                translation,
                batch_items[i],
                model,
                mark_fuzzy,
                plural_categories,
            ):
                print(
                    f"  WARNING: the answer has the wrong shape for index {i} "
                    f"(msgid: {entry.msgid[:60]!r}): {translation[:120]!r}",
                    file=sys.stderr,
                )
                failed_count += 1
                continue
            if dry_run:
                ctx = batch_items[i]["context_count"]
                ctx_tag = f" [ctx:{ctx}]" if ctx < 3 else ""
                print(
                    f"  [{lang}]{ctx_tag} {entry.msgid[:60]!r} → {translation[:60]!r}"
                )
            else:
                batch_applied += 1
            translated_count += 1
        if (
            not dry_run
            and batch_applied > 0
            and cat is not None
            and po_path is not None
        ):
            cat.save()
            normalize_catalog(po_path, baseline)
            print(
                f"  Saved {po_path} ({batch_applied} entry(ies) in this batch).",
                file=sys.stderr,
            )
    return translated_count, failed_count


_PO_KEY_LINE = re.compile(r'^(?:#~ )?(msgctxt|msgid|msgid_plural)\s+"(.*)"$')
_PO_CONTINUATION = re.compile(r'^(?:#~ )?"(.*)"$')
_PO_MSGID_LINE = re.compile(r"^(?:#~ )?msgid\s", re.MULTILINE)


def _po_block_key(block: str) -> tuple[str, ...] | None:
    """Identify a catalog entry block by its context and msgid(s).

    Keeps the escaped text joined across wrapped lines, so the same entry
    gives the same key however it is wrapped. Returns None for a block with no
    msgid.
    """
    parts: dict[str, str] = {}
    current: str | None = None
    for line in block.splitlines():
        if key_match := _PO_KEY_LINE.match(line):
            current = key_match.group(1)
            parts[current] = key_match.group(2)
        elif current and (cont := _PO_CONTINUATION.match(line)):
            parts[current] += cont.group(1)
        else:
            current = None
    if "msgid" not in parts:
        return None
    obsolete = "1" if block.lstrip().startswith("#~") else ""
    return (
        obsolete,
        parts.get("msgctxt", "\0"),
        parts["msgid"],
        parts.get("msgid_plural", ""),
    )


def _po_blocks(text: str) -> list[str]:
    return [block for block in text.strip("\n").split("\n\n") if block]


def _babel_format(text: str, lang: str) -> str:
    """Re-serialize catalog text the way ``babel_update.sh`` writes it."""
    import io

    from babel.messages.pofile import read_po, write_po

    # A sibling script; importable because this file runs as a script.
    from literal_percent import is_literal_percent

    catalog = read_po(io.BytesIO(text.encode("utf-8")), locale=lang)
    for message in catalog:
        # Mirrors the post-processing at the end of babel_update.sh: Babel
        # tags msgids like "% of total" python-format, but the ``%`` is literal.
        msgids = message.id if isinstance(message.id, (list, tuple)) else [message.id]
        if "python-format" in message.flags and is_literal_percent(*msgids):
            message.flags.discard("python-format")
            message.flags.add("no-python-format")
    out = io.BytesIO()
    write_po(out, catalog, width=76)
    return out.getvalue().decode("utf-8")


def normalize_catalog(po_path: Path, baseline: str | None = None) -> None:
    """Re-serialize a catalog in the form ``babel_update.sh`` writes, keeping
    every entry that didn't change exactly as it was.

    polib writes long strings unwrapped and reorders some header fields, while
    the committed catalogs are produced by ``pybabel update`` (76-column
    wrapping). Without this pass a backfill re-wraps thousands of untouched
    lines, burying the actual translations in the diff and churning again on
    the next catalog sync. Only formatting changes: the entry set, comments,
    flags and translations are preserved.

    ``baseline`` is the catalog text before the backfill changed it. An entry
    that formats the same as it did in the baseline keeps its baseline text
    verbatim, so lines a translator or a later edit left outside Babel's
    layout (ja has a few dozen) aren't rewritten; only entries the backfill
    filled take Babel's formatting. Without a baseline every entry does.
    """
    lang = po_path.parent.parent.name
    formatted = _babel_format(po_path.read_text(encoding="utf-8"), lang)
    if baseline is None:
        po_path.write_text(formatted.rstrip("\n") + "\n", encoding="utf-8")
        return
    formatted_original = _babel_format(baseline, lang)

    original_blocks: dict[tuple[str, ...], str] = {}
    for block in _po_blocks(baseline):
        # Entries with no blank line between them share a block, which can't
        # be restored for just one of them; those take Babel's formatting.
        if len(_PO_MSGID_LINE.findall(block)) > 1:
            continue
        if (key := _po_block_key(block)) is not None:
            original_blocks.setdefault(key, block)
    unchanged: dict[tuple[str, ...], str] = {}
    for block in _po_blocks(formatted_original):
        if (key := _po_block_key(block)) is not None and key in original_blocks:
            unchanged[key] = block

    blocks = []
    for block in _po_blocks(formatted):
        key = _po_block_key(block)
        if key is not None and unchanged.get(key) == block:
            blocks.append(original_blocks[key])
        else:
            blocks.append(block)
    # babel_update.sh strips the final blank line Babel leaves behind.
    po_path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")


def backfill(
    lang: str,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    limit: int | None = None,
    min_context: int = 0,
    model: str = DEFAULT_MODEL,
    index_path: Path = DEFAULT_INDEX,
    dry_run: bool = False,
    mark_fuzzy: bool = True,
) -> None:
    """Backfill missing translations in the target language's .po file."""
    if not _is_valid_lang_code(lang):
        print(
            f"Invalid language code: {lang!r} "
            "(expected ISO 639 code, optionally with a _<REGION> or _<Script> "
            "subtag, e.g. 'fr', 'pt_BR', or 'sr_Latn')",
            file=sys.stderr,
        )
        sys.exit(1)
    po_path = TRANSLATIONS_DIR / lang / "LC_MESSAGES" / "messages.po"
    if not po_path.exists():
        print(f"No .po file found for language '{lang}': {po_path}", file=sys.stderr)
        sys.exit(1)
    if not index_path.exists():
        print(
            f"Translation index not found at {index_path}.\n"
            "Run: python scripts/translations/build_translation_index.py",
            file=sys.stderr,
        )
        sys.exit(1)

    print("Loading translation index …", file=sys.stderr)
    with open(index_path, encoding="utf-8") as f:
        index: dict[str, Any] = json.load(f)

    _ensure_license_header(po_path, dry_run=dry_run)

    print(f"Loading {po_path} …", file=sys.stderr)
    cat = polib.pofile(str(po_path))

    missing: list[polib.POEntry] = [e for e in cat if e.msgid and _is_missing(e)]
    print(f"Found {len(missing)} untranslated entries for '{lang}'.", file=sys.stderr)

    skipped_dnt: list[polib.POEntry] = [e for e in missing if _is_do_not_translate(e)]
    if skipped_dnt:
        missing = [e for e in missing if not _is_do_not_translate(e)]
        print(
            f"Skipping {len(skipped_dnt)} do-not-translate entries (literal "
            f"tokens / translator-marked); they are left untranslated.",
            file=sys.stderr,
        )

    if min_context > 0:
        before = len(missing)
        missing = [
            e
            for e in missing
            if _context_count(
                {
                    "index_key": (
                        _plural_key(e.msgid, e.msgid_plural)
                        if e.msgid_plural
                        else e.msgid
                    )
                },
                index,
                lang,
            )
            >= min_context
        ]
        skipped = before - len(missing)
        print(
            f"Skipping {skipped} entries with fewer than {min_context} reference "
            f"translation(s) (use --min-context 0 to include them).",
            file=sys.stderr,
        )

    if limit is not None:
        missing = missing[:limit]
        print(f"Limiting to {limit} entries.", file=sys.stderr)

    if not missing:
        print("Nothing to do.", file=sys.stderr)
        return

    model = resolve_model(model)
    print(f"Using model {model}.", file=sys.stderr)

    translated_count, failed_count = _process_batches(
        missing,
        index,
        lang,
        batch_size,
        model,
        dry_run,
        mark_fuzzy,
        cat=cat,
        po_path=po_path,
    )

    print(
        f"\nDone. Translated: {translated_count}, Failed/skipped: {failed_count}.",
        file=sys.stderr,
    )
    if not dry_run and translated_count > 0:
        print(
            f"Translations written to {po_path} (marked #, fuzzy for review).",
            file=sys.stderr,
        )


def main() -> None:
    """Parse CLI arguments and run translation backfill."""
    parser = argparse.ArgumentParser(
        description="Backfill missing .po translations using Claude AI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--lang", required=True, help="ISO language code (e.g. fr, de, ja)"
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Strings per Claude request (default: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of entries to translate (default: unlimited)",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=(
            f"Claude model ID or alias (default: {DEFAULT_MODEL}, the latest "
            "Sonnet). Aliases are resolved to a concrete ID once per run."
        ),
    )
    parser.add_argument(
        "--index",
        type=Path,
        default=DEFAULT_INDEX,
        help=f"Path to translation_index.json (default: {DEFAULT_INDEX})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print translations without modifying the .po file",
    )
    parser.add_argument(
        "--min-context",
        type=int,
        default=0,
        metavar="N",
        help=(
            "Skip entries with fewer than N reference translations in other languages "
            "(default: 0 = translate everything). Strings with low context are more "
            "likely to be ambiguous single words or fragments — set to e.g. 2 to only "
            "translate strings that have been confirmed in at least 2 other languages."
        ),
    )
    parser.add_argument(
        "--no-fuzzy",
        dest="mark_fuzzy",
        action="store_false",
        default=True,
        help=(
            "Do not mark generated translations as #, fuzzy. "
            "WARNING: fuzzy entries are excluded from compiled .mo files. "
            "Removing this flag causes AI-generated translations to be served "
            "to end users without human review — only use after you have "
            "manually verified the .po file."
        ),
    )
    args = parser.parse_args()

    backfill(
        lang=args.lang,
        batch_size=args.batch_size,
        limit=args.limit,
        min_context=args.min_context,
        model=args.model,
        index_path=args.index,
        dry_run=args.dry_run,
        mark_fuzzy=args.mark_fuzzy,
    )


if __name__ == "__main__":
    main()
