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
"""Tests for ``scripts/translations/backfill_po.py``.

The script is not installed as a package, so it is loaded via importlib from
its filesystem path. The two units exercised here — ``parse_response`` and
``_apply_translation`` — have enough edge cases (dict/list/scalar responses,
plural vs singular entries, fuzzy flag, attribution comments) to be worth
pinning against regressions.
"""

import difflib
import importlib.util
import json  # noqa: TID251 - testing a standalone script that uses stdlib json
import shlex
import sys
from pathlib import Path

import polib  # type: ignore[import-untyped]
import pytest
from babel.messages.frontend import CommandLineInterface

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[4] / "scripts" / "translations" / "backfill_po.py"
)
# Run as a script, backfill_po.py imports its sibling literal_percent.py from
# its own directory.
sys.path.insert(0, str(_SCRIPT_PATH.parent))
_spec = importlib.util.spec_from_file_location("backfill_po", _SCRIPT_PATH)
assert _spec is not None, f"Could not load {_SCRIPT_PATH}"
assert _spec.loader is not None, f"No loader on spec for {_SCRIPT_PATH}"
backfill_po = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backfill_po)


@pytest.mark.parametrize(
    "lang",
    ["fr", "de", "pt_BR", "zh_TW", "sr_Latn", "eng"],
)
def test_is_valid_lang_code_accepts_region_and_script_subtags(lang: str) -> None:
    """Region (``pt_BR``) and script (``sr_Latn``) subtags are both valid."""
    assert backfill_po._is_valid_lang_code(lang)


@pytest.mark.parametrize(
    "lang",
    ["", "e", "EN", "fr_", "fr_br", "fr_BRA", "../etc", "en_US_x", "sr-Latn"],
)
def test_is_valid_lang_code_rejects_malformed_and_traversal(lang: str) -> None:
    """Malformed codes and path-traversal attempts are rejected."""
    assert not backfill_po._is_valid_lang_code(lang)


def test_lang_name_names_the_script_for_both_serbian_catalogs() -> None:
    """``sr`` is Cyrillic and ``sr_Latn`` is Latin; the prompt must say which."""
    assert "Cyrillic" in backfill_po._lang_name("sr")
    assert "Latin" in backfill_po._lang_name("sr_Latn")


def test_parse_response_singular_strings() -> None:
    """A flat object of int-keyed strings is returned as-is."""
    text = '{"0": "hola", "1": "mundo"}'
    assert backfill_po.parse_response(text, batch_size=2) == {
        0: "hola",
        1: "mundo",
    }


def test_parse_response_strips_markdown_fences() -> None:
    """Models sometimes wrap JSON in ```json fences; those must be stripped."""
    text = '```json\n{"0": "hola"}\n```'
    assert backfill_po.parse_response(text, batch_size=1) == {0: "hola"}


def test_parse_response_preserves_plural_dict_as_json() -> None:
    """
    Plural entries arrive as nested dicts and must round-trip through
    json.loads downstream — str(dict) would emit Python repr (single quotes)
    and break parsing in _apply_translation. The serialized form must be
    valid JSON.
    """
    text = '{"0": {"0": "manzana", "1": "manzanas"}}'
    parsed = backfill_po.parse_response(text, batch_size=1)
    assert set(parsed.keys()) == {0}
    # Must be valid JSON (double-quoted), not Python repr (single-quoted).
    assert json.loads(parsed[0]) == {"0": "manzana", "1": "manzanas"}


def test_parse_response_preserves_non_ascii() -> None:
    """ensure_ascii=False keeps non-ASCII characters readable in the .po file."""
    text = '{"0": {"0": "日本語", "1": "日本語s"}}'
    parsed = backfill_po.parse_response(text, batch_size=1)
    assert "日本語" in parsed[0]


def test_parse_response_skips_non_numeric_keys() -> None:
    """Keys that are not numeric strings are silently skipped."""
    text = '{"0": "ok", "comment": "ignored", "2": "kept"}'
    assert backfill_po.parse_response(text, batch_size=3) == {
        0: "ok",
        2: "kept",
    }


@pytest.mark.parametrize(
    "raw",
    ['["hola", "mundo"]', '"just a string"', "null", "42"],
)
def test_parse_response_rejects_non_object(raw: str) -> None:
    """
    Non-object JSON (list, string, null, number) must raise ValueError so
    _process_batches catches it instead of crashing on AttributeError from
    .items().
    """
    with pytest.raises(ValueError, match="Expected a JSON object"):
        backfill_po.parse_response(raw, batch_size=1)


def test_parse_response_rejects_invalid_json() -> None:
    """Garbage input surfaces as ValueError, not the underlying JSONDecodeError."""
    with pytest.raises(ValueError, match="Could not parse response as JSON"):
        backfill_po.parse_response("not even close to json", batch_size=1)


def test_parse_response_leaves_out_null_and_boolean_values() -> None:
    """str() would turn null and true into the text "None" and "True", and
    the script would write that text as the translation."""
    parsed = backfill_po.parse_response(
        '{"0": null, "1": true, "2": "Hola", "3": 5}', batch_size=4
    )
    assert parsed == {2: "Hola", 3: "5"}


# ---------------------------------------------------------------------------
# _apply_translation
# ---------------------------------------------------------------------------


def _make_singular_entry(msgid: str = "Hello") -> polib.POEntry:
    return polib.POEntry(msgid=msgid, msgstr="")


def _make_plural_entry(
    msgid: str = "%(n)s apple",
    msgid_plural: str = "%(n)s apples",
) -> polib.POEntry:
    entry = polib.POEntry(msgid=msgid, msgid_plural=msgid_plural)
    entry.msgstr_plural = {0: "", 1: ""}
    return entry


def _item(refs: list[str] | None = None) -> dict[str, list[str]]:
    return {"context_langs": refs if refs is not None else ["fr", "de"]}


def test_apply_translation_singular_writes_msgstr_and_marks_fuzzy() -> None:
    entry = _make_singular_entry()
    backfill_po._apply_translation(
        entry, "Hola", _item(["fr", "de"]), model="claude-test", mark_fuzzy=True
    )
    assert entry.msgstr == "Hola"
    assert "fuzzy" in entry.flags


def test_apply_translation_singular_no_fuzzy_when_disabled() -> None:
    entry = _make_singular_entry()
    backfill_po._apply_translation(
        entry, "Hola", _item(), model="claude-test", mark_fuzzy=False
    )
    assert "fuzzy" not in entry.flags


def test_apply_translation_attribution_includes_refs() -> None:
    entry = _make_singular_entry()
    backfill_po._apply_translation(
        entry, "Hola", _item(["fr", "de"]), model="claude-test", mark_fuzzy=True
    )
    assert "Machine-translated via backfill_po.py (claude-test)" in entry.tcomment
    assert "[refs: fr, de]" in entry.tcomment


def test_apply_translation_attribution_marks_no_refs() -> None:
    entry = _make_singular_entry()
    backfill_po._apply_translation(
        entry, "Hola", _item([]), model="claude-test", mark_fuzzy=True
    )
    assert "[no refs]" in entry.tcomment


def test_apply_translation_attribution_appended_not_duplicated() -> None:
    """Re-running on an already-translated entry must not duplicate attribution."""
    entry = _make_singular_entry()
    entry.tcomment = "Existing maintainer note"
    backfill_po._apply_translation(
        entry, "Hola", _item(["fr"]), model="claude-test", mark_fuzzy=True
    )
    # Existing comment preserved, attribution appended.
    assert entry.tcomment.startswith("Existing maintainer note\n")
    assert "Machine-translated via backfill_po.py" in entry.tcomment

    # Apply again — attribution must not duplicate.
    backfill_po._apply_translation(
        entry, "Hola", _item(["fr"]), model="claude-test", mark_fuzzy=True
    )
    assert entry.tcomment.count("Machine-translated via backfill_po.py") == 1


def test_apply_translation_plural_dict_response() -> None:
    """A JSON-dict response writes each plural form to msgstr_plural."""
    entry = _make_plural_entry()
    translation = json.dumps({"0": "manzana", "1": "manzanas"})
    backfill_po._apply_translation(
        entry, translation, _item(), model="claude-test", mark_fuzzy=True
    )
    assert entry.msgstr_plural == {0: "manzana", 1: "manzanas"}
    assert "fuzzy" in entry.flags


@pytest.mark.parametrize("translation", ['"manzana"', "manzana"])
def test_apply_translation_plural_single_string_leaves_entry_untranslated(
    translation: str,
) -> None:
    """
    A single string, as JSON or as plain text from a model that ignores the
    JSON instruction, is one form. Writing it to every form would show the
    singular text for every count, so a two-form entry stays empty.
    """
    entry = _make_plural_entry()
    applied = backfill_po._apply_translation(
        entry, translation, _item(), model="claude-test", mark_fuzzy=True
    )
    assert applied is False
    assert entry.msgstr_plural == {0: "", 1: ""}
    assert "fuzzy" not in entry.flags


@pytest.mark.parametrize("translation", ['"りんご"', "りんご"])
def test_apply_translation_plural_single_string_fills_a_one_form_entry(
    translation: str,
) -> None:
    """A catalog with one plural form, such as Japanese, takes a single string."""
    entry = _make_plural_entry()
    entry.msgstr_plural = {0: ""}
    backfill_po._apply_translation(
        entry, translation, _item(), model="claude-test", mark_fuzzy=True
    )
    assert entry.msgstr_plural == {0: "りんご"}


def test_apply_translation_plural_round_trip_from_parse_response() -> None:
    """
    End-to-end guard: the JSON string produced by parse_response for a plural
    entry must be consumable by _apply_translation without losing forms. This
    is the regression that #39448 fixed (str(dict) → Python repr broke the
    round-trip).
    """
    raw = '{"0": {"0": "manzana", "1": "manzanas"}}'
    parsed = backfill_po.parse_response(raw, batch_size=1)
    entry = _make_plural_entry()
    backfill_po._apply_translation(
        entry, parsed[0], _item(), model="claude-test", mark_fuzzy=True
    )
    assert entry.msgstr_plural == {0: "manzana", 1: "manzanas"}


def test_apply_translation_plural_list_response() -> None:
    """
    Models sometimes return a JSON array for plural forms (forms are ordered,
    so a list is a valid representation). Each element must map to the
    corresponding plural index. Without this branch, ``str(list)`` would emit
    Python list-repr and broadcast it to every form — observed in the wild
    on a fresh run for French.
    """
    entry = _make_plural_entry()
    translation = json.dumps(["manzana", "manzanas"])
    backfill_po._apply_translation(
        entry, translation, _item(), model="claude-test", mark_fuzzy=True
    )
    assert entry.msgstr_plural == {0: "manzana", 1: "manzanas"}


def test_apply_translation_plural_list_round_trip_from_parse_response() -> None:
    """
    The list-of-forms response must also survive parse_response → _apply
    round-trip. parse_response JSON-serializes lists; _apply_translation
    must json.loads them back into a list and distribute across forms.
    """
    raw = '{"0": ["manzana", "manzanas"]}'
    parsed = backfill_po.parse_response(raw, batch_size=1)
    entry = _make_plural_entry()
    backfill_po._apply_translation(
        entry, parsed[0], _item(), model="claude-test", mark_fuzzy=True
    )
    assert entry.msgstr_plural == {0: "manzana", 1: "manzanas"}


def test_apply_translation_plural_short_list_leaves_entry_untranslated() -> None:
    """
    A Russian answer in CLDR order "one", "other" has two forms for a
    three-form entry. Repeating the last form would put the text for 5-20 in
    form 1, which is for 2-4, so the entry stays empty.
    """
    entry = polib.POEntry(msgid="apple", msgid_plural="apples")
    entry.msgstr_plural = {0: "", 1: "", 2: ""}
    applied = backfill_po._apply_translation(
        entry,
        json.dumps(["яблоко", "яблок"]),
        _item(),
        model="claude-test",
        mark_fuzzy=True,
    )
    assert applied is False
    assert entry.msgstr_plural == {0: "", 1: "", 2: ""}


def test_apply_translation_plural_empty_list_leaves_entry_untranslated() -> None:
    """An empty JSON list holds no form, so the entry stays empty and unflagged
    instead of showing "[]" in the UI."""
    entry = _make_plural_entry()
    applied = backfill_po._apply_translation(
        entry, "[]", _item(), model="claude-test", mark_fuzzy=True
    )
    assert applied is False
    assert entry.msgstr_plural == {0: "", 1: ""}
    assert "fuzzy" not in entry.flags
    assert not entry.tcomment


# ---------------------------------------------------------------------------
# Plural forms: the catalog's Plural-Forms header, the prompt and the answer
# ---------------------------------------------------------------------------

_ES_PLURAL_FORMS = "nplurals=2; plural=(n != 1);"
_LV_PLURAL_FORMS = "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n != 0 ? 1 : 2);"


def _make_lv_plural_entry() -> polib.POEntry:
    entry = polib.POEntry(msgid="%(n)s apple", msgid_plural="%(n)s apples")
    entry.msgstr_plural = {0: "", 1: "", 2: ""}
    return entry


def test_plural_form_numbers_groups_numbers_by_form() -> None:
    numbers = backfill_po.plural_form_numbers(_LV_PLURAL_FORMS)
    assert sorted(numbers) == [0, 1, 2]
    assert numbers[0][:3] == [1, 21, 31]
    assert numbers[1][:3] == [2, 3, 4]
    assert numbers[2] == [0]


def test_plural_form_numbers_keeps_a_form_no_number_reaches() -> None:
    """The header's nplurals sets the forms, even when 0-999 misses one."""
    numbers = backfill_po.plural_form_numbers("nplurals=3; plural=(n==1 ? 0 : 1);")
    assert sorted(numbers) == [0, 1, 2]
    assert numbers[2] == []


@pytest.mark.parametrize(
    "plural_forms",
    [
        "",
        "nplurals=2;",
        "nplurals=2; plural=(n !=;",
        "nplurals=2; plural=(import os);",
        # The formula fails on a number.
        "nplurals=2; plural=(n % 0);",
        # The formula returns a form the header does not define.
        "nplurals=2; plural=(n == 1 ? 0 : 2);",
    ],
)
def test_plural_form_numbers_is_empty_when_the_header_is_unreadable(
    plural_forms: str,
) -> None:
    assert backfill_po.plural_form_numbers(plural_forms) == {}


def test_plural_form_numbers_is_empty_without_gettext_c2py(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``gettext.c2py`` is not public API. Without it, the prompt keeps the
    generic plural note instead of stopping the language."""
    monkeypatch.delattr(backfill_po.gettext, "c2py")
    assert backfill_po.plural_form_numbers(_ES_PLURAL_FORMS) == {}
    assert backfill_po.catalog_plural_categories("es", _ES_PLURAL_FORMS) == {}


@pytest.mark.parametrize(
    ("lang", "plural_forms", "expected"),
    [
        ("es", _ES_PLURAL_FORMS, {0: "one", 1: "other"}),
        # Portuguese CLDR calls 0 "one", but this formula sends 0 to form 1.
        ("pt", _ES_PLURAL_FORMS, {0: "one", 1: "other"}),
        # Latvian CLDR lists "zero" first; this catalog puts it last.
        ("lv", _LV_PLURAL_FORMS, {0: "one", 1: "other", 2: "zero"}),
        ("ja", "nplurals=1; plural=0;", {0: "other"}),
        # Form 0 holds 0 ("other" in Spanish) and 1 ("one"): the tie goes to "one".
        ("es", "nplurals=2; plural=(n > 1);", {0: "one", 1: "other"}),
    ],
)
def test_catalog_plural_categories_maps_each_form(
    lang: str, plural_forms: str, expected: dict[int, str]
) -> None:
    assert backfill_po.catalog_plural_categories(lang, plural_forms) == expected


@pytest.mark.parametrize(
    ("lang", "plural_forms"),
    [
        ("es", ""),
        ("es", "nplurals=2; plural=(n !=;"),
        ("xx", _ES_PLURAL_FORMS),
        # Maori CLDR has only "other", so both forms would take the same name.
        ("mi", "nplurals=2; plural=(n > 1);"),
        # No number in 0-999 reaches form 2, so it has no category.
        ("es", "nplurals=3; plural=(n==1 ? 0 : 1);"),
    ],
)
def test_catalog_plural_categories_is_empty_when_forms_cannot_be_named(
    lang: str, plural_forms: str
) -> None:
    assert backfill_po.catalog_plural_categories(lang, plural_forms) == {}


def _plural_batch(plural_forms: str) -> list[dict[str, object]]:
    return [
        {"msgid": "Save", "index_key": "Save"},
        {
            "msgid": "%(num)d row",
            "msgid_plural": "%(num)d rows",
            "index_key": "%(num)d row\x00%(num)d rows",
            "plural_forms": plural_forms,
        },
    ]


def test_build_prompt_states_the_catalog_plural_forms() -> None:
    prompt = backfill_po.build_prompt("lv", _plural_batch(_LV_PLURAL_FORMS), index={})
    assert "JSON array of exactly 3 strings" in prompt
    assert "- form 0: n = 1, 21, 31," in prompt
    assert "- form 1: n = 2, 3, 4," in prompt
    assert "- form 2: n = 0\n" in prompt
    assert '"<index>": ["<form 0>", "<form 1>", "<form 2>"]' in prompt
    assert 'Do not key the forms by category names such as "one"' in prompt
    assert "Keep every placeholder, such as %s or %(num)d, in every form." in prompt
    assert 'without an "English plural" line with one JSON string' in prompt
    assert "provide ALL plural forms" not in prompt


def test_build_prompt_lists_a_form_no_number_reaches() -> None:
    prompt = backfill_po.build_prompt(
        "es", _plural_batch("nplurals=3; plural=(n==1 ? 0 : 1);"), index={}
    )
    assert "JSON array of exactly 3 strings" in prompt
    assert "- form 2: no number below 1000" in prompt


def test_build_prompt_keeps_the_generic_plural_note_without_a_header() -> None:
    prompt = backfill_po.build_prompt("lv", _plural_batch(""), index={})
    assert "provide ALL plural forms" in prompt
    assert "JSON array of exactly" not in prompt


def test_build_prompt_has_no_plural_block_without_plural_entries() -> None:
    batch = [{"msgid": "Save", "index_key": "Save"}]
    prompt = backfill_po.build_prompt("lv", batch, index={})
    assert "Plural strings:" not in prompt
    assert "provide ALL plural forms" not in prompt


def _apply_plural(
    entry: polib.POEntry, answer: object, categories: dict[int, str] | None = None
) -> bool:
    return backfill_po._apply_translation(
        entry,
        json.dumps(answer),
        _item(),
        model="claude-test",
        mark_fuzzy=True,
        plural_categories=categories,
    )


def test_apply_translation_plural_category_keys_fill_their_forms() -> None:
    """Spanish CLDR has "many", which no Spanish gettext form uses, so a
    positional read would put the "many" text in the plural form."""
    entry = _make_plural_entry()
    applied = _apply_plural(
        entry,
        {
            "one": "%(n)s manzana",
            "many": "%(n)s de manzanas",
            "other": "%(n)s manzanas",
        },
        {0: "one", 1: "other"},
    )
    assert applied is True
    assert entry.msgstr_plural == {0: "%(n)s manzana", 1: "%(n)s manzanas"}
    assert "fuzzy" in entry.flags


def test_apply_translation_plural_category_keys_follow_the_catalog_order() -> None:
    entry = _make_lv_plural_entry()
    categories = backfill_po.catalog_plural_categories("lv", _LV_PLURAL_FORMS)
    _apply_plural(entry, {"zero": "Z", "one": "O", "other": "T"}, categories)
    assert entry.msgstr_plural == {0: "O", 1: "T", 2: "Z"}


@pytest.mark.parametrize(
    ("answer", "categories"),
    [
        # Russian form 1 is "few"; the answer has no "few".
        ({"one": "O", "other": "T"}, {0: "one", 1: "few", 2: "many"}),
        # Category names are unusable when the catalog's forms have none.
        ({"one": "O", "other": "T"}, None),
        ({"singular": "O", "plural": "T"}, {0: "one", 1: "other"}),
        # Index keys that skip a form.
        ({"0": "O", "2": "T"}, None),
        # Index and category keys mixed.
        ({"0": "O", "other": "T"}, {0: "one", 1: "other"}),
        # More or fewer forms than the entry has: another order than the catalog's.
        ({"0": "O", "1": "F", "2": "M", "3": "T"}, None),
        ({"0": "O", "1": "T"}, None),
    ],
)
def test_apply_translation_plural_unmappable_dict_leaves_entry_untranslated(
    answer: dict[str, str], categories: dict[int, str] | None
) -> None:
    entry = _make_lv_plural_entry()
    assert _apply_plural(entry, answer, categories) is False
    assert entry.msgstr_plural == {0: "", 1: "", 2: ""}
    assert "fuzzy" not in entry.flags


def test_apply_translation_plural_list_longer_than_the_forms_is_not_cut() -> None:
    """A Spanish answer in CLDR order (one, many, other) has three forms; cutting
    it to two would put the "many" text in the plural form."""
    entry = _make_plural_entry()
    assert _apply_plural(entry, ["manzana", "de manzanas", "manzanas"]) is False
    assert entry.msgstr_plural == {0: "", 1: ""}


def test_apply_translation_plural_index_keys_out_of_order() -> None:
    entry = _make_plural_entry()
    _apply_plural(entry, {"1": "manzanas", "0": "manzana"}, {0: "one", 1: "other"})
    assert entry.msgstr_plural == {0: "manzana", 1: "manzanas"}


@pytest.mark.parametrize(
    "answer",
    [
        None,
        True,
        0,
        1.5,
        "",
        [],
        [""],
        ["uno", ""],
        [1, 2],
        [["uno"]],
        {},
        {"0": ""},
        {"0": None},
        {"0": ["uno"]},
        {"one": {"text": "uno"}},
        {"": "uno"},
        {" 0 ": "uno"},
        # One answer per form, but a form is empty or not a string.
        ["uno", "dos", ""],
        ["uno", "dos", 3],
        {"0": "uno", "1": "dos", "2": None},
        {"one": "uno", "other": "dos", "zero": ""},
    ],
)
def test_apply_translation_plural_unusable_answer_leaves_entry_untranslated(
    answer: object,
) -> None:
    """No JSON answer raises, and none fills only some forms or writes a
    non-string value as text."""
    entry = _make_lv_plural_entry()
    assert _apply_plural(entry, answer, {0: "one", 1: "other", 2: "zero"}) is False
    assert entry.msgstr_plural == {0: "", 1: "", 2: ""}
    assert not entry.tcomment


@pytest.mark.parametrize("answer", ['["Hola"]', '["Hola", "Hola"]', '{"0": "Hola"}'])
def test_apply_translation_singular_json_container_leaves_entry_untranslated(
    answer: str,
) -> None:
    """A singular entry never gets the text of a JSON array or object. No
    catalog string is one, and models asked for plural arrays sometimes wrap
    singular answers too."""
    entry = _make_singular_entry()
    applied = backfill_po._apply_translation(
        entry, answer, _item(), model="claude-test", mark_fuzzy=True
    )
    assert applied is False
    assert entry.msgstr == ""
    assert "fuzzy" not in entry.flags


@pytest.mark.parametrize("answer", ["[Beta]", "{nombre}", "Hola", "1.5", "null"])
def test_apply_translation_singular_writes_text_that_is_not_an_array_or_object(
    answer: str,
) -> None:
    entry = _make_singular_entry()
    assert backfill_po._apply_translation(
        entry, answer, _item(), model="claude-test", mark_fuzzy=True
    )
    assert entry.msgstr == answer


def _write_es_catalog(tmp_path: Path, plural_forms: str) -> Path:
    po_dir = tmp_path / "es" / "LC_MESSAGES"
    po_dir.mkdir(parents=True)
    po_path = po_dir / "messages.po"
    po_path.write_text(
        'msgid ""\nmsgstr ""\n'
        '"Content-Type: text/plain; charset=UTF-8\\n"\n'
        f'"Plural-Forms: {plural_forms}\\n"\n\n'
        'msgid "%(n)s chart"\nmsgid_plural "%(n)s charts"\n'
        'msgstr[0] ""\nmsgstr[1] ""\n\n'
        'msgid "Save"\nmsgstr ""\n',
        encoding="utf-8",
    )
    (tmp_path / "translation_index.json").write_text("{}", encoding="utf-8")
    return po_path


def test_backfill_dry_run_counts_an_unmappable_answer_as_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A dry run reports the counts a real run would, and writes nothing."""
    po_path = _write_es_catalog(tmp_path, _ES_PLURAL_FORMS)
    before = po_path.read_text(encoding="utf-8")
    monkeypatch.setattr(backfill_po, "TRANSLATIONS_DIR", tmp_path)
    monkeypatch.setattr(backfill_po, "resolve_model", lambda model: "claude-test")

    def _fake_translate_batch(
        model: str,
        target_lang: str,
        batch: list[dict[str, str]],
        index: dict[str, object],
    ) -> dict[int, str]:
        raw = {
            str(i): {"singular": "S", "plural": "P"}
            if it.get("msgid_plural")
            else "Guardar"
            for i, it in enumerate(batch)
        }
        return backfill_po.parse_response(json.dumps(raw), batch_size=len(batch))

    monkeypatch.setattr(backfill_po, "translate_batch", _fake_translate_batch)

    backfill_po.backfill(
        "es", index_path=tmp_path / "translation_index.json", dry_run=True
    )

    assert "Translated: 1, Failed/skipped: 1." in capsys.readouterr().err
    assert po_path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    ("plural_answer", "expected_forms", "expected_counts"),
    [
        (
            {"one": "%(n)s gráfico", "many": "M", "other": "%(n)s gráficos"},
            {0: "%(n)s gráfico", 1: "%(n)s gráficos"},
            "Translated: 2, Failed/skipped: 0.",
        ),
        (
            ["%(n)s gráfico", "%(n)s gráficos"],
            {0: "%(n)s gráfico", 1: "%(n)s gráficos"},
            "Translated: 2, Failed/skipped: 0.",
        ),
        (
            {"singular": "S", "plural": "P"},
            {0: "", 1: ""},
            "Translated: 1, Failed/skipped: 1.",
        ),
        (
            "%(n)s gráfico",
            {0: "", 1: ""},
            "Translated: 1, Failed/skipped: 1.",
        ),
    ],
)
def test_backfill_plural_answers_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    plural_answer: object,
    expected_forms: dict[int, str],
    expected_counts: str,
) -> None:
    """``backfill`` puts the catalog's plural forms in the prompt, writes a
    mappable answer, and keeps translating the entries after an unmappable
    one instead of stopping the language."""
    po_path = _write_es_catalog(tmp_path, _ES_PLURAL_FORMS)
    monkeypatch.setattr(backfill_po, "TRANSLATIONS_DIR", tmp_path)
    monkeypatch.setattr(backfill_po, "resolve_model", lambda model: "claude-test")
    prompts: list[str] = []

    def _fake_translate_batch(
        model: str,
        target_lang: str,
        batch: list[dict[str, str]],
        index: dict[str, object],
    ) -> dict[int, str]:
        prompts.append(backfill_po.build_prompt(target_lang, batch, index))
        raw = {
            str(i): plural_answer if it.get("msgid_plural") else "Guardar"
            for i, it in enumerate(batch)
        }
        return backfill_po.parse_response(json.dumps(raw), batch_size=len(batch))

    monkeypatch.setattr(backfill_po, "translate_batch", _fake_translate_batch)

    backfill_po.backfill("es", index_path=tmp_path / "translation_index.json")

    assert "JSON array of exactly 2 strings" in prompts[0]
    assert "- form 0: n = 1\n" in prompts[0]
    written = polib.pofile(str(po_path))
    assert written.find("%(n)s chart").msgstr_plural == expected_forms
    assert written.find("Save").msgstr == "Guardar"
    assert expected_counts in capsys.readouterr().err


_RU_PLURAL_FORMS = (
    "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && "
    "(n%100<10 || n%100>=20) ? 1 : 2);"
)


def _make_plural_entry_with(nplurals: int) -> polib.POEntry:
    entry = polib.POEntry(msgid="%(n)s file", msgid_plural="%(n)s files")
    entry.msgstr_plural = dict.fromkeys(range(nplurals), "")
    return entry


def test_catalog_plural_categories_follow_the_russian_index_order() -> None:
    assert backfill_po.catalog_plural_categories("ru", _RU_PLURAL_FORMS) == {
        0: "one",
        1: "few",
        2: "many",
    }


def test_apply_translation_plural_cldr_keys_two_forms() -> None:
    """Regression for #47151: {"one", "other"} keys used to raise ValueError."""
    entry = _make_plural_entry()
    categories = backfill_po.catalog_plural_categories(
        "es", "nplurals=2; plural=(n != 1);"
    )
    assert backfill_po._apply_translation(
        entry,
        json.dumps({"other": "manzanas", "one": "manzana"}),
        _item(),
        model="claude-test",
        mark_fuzzy=True,
        plural_categories=categories,
    )
    assert entry.msgstr_plural == {0: "manzana", 1: "manzanas"}


def test_apply_translation_plural_cldr_keys_three_forms() -> None:
    response = {"one": "файл", "few": "файла", "many": "файлов"}
    assert _apply_cldr_response("ru", _RU_PLURAL_FORMS, 3, response) == {
        0: "файл",
        1: "файла",
        2: "файлов",
    }


_TWO_FORMS = "nplurals=2; plural=(n != 1);"
_CS_PLURAL_FORMS = "nplurals=3; plural=(n==1) ? 0 : (n>=2 && n<=4) ? 1 : 2;"
_ONE_FORM = "nplurals=1; plural=0;"


def _apply_cldr_response(
    lang: str, plural_forms: str, nplurals: int, response: dict[str, str]
) -> dict[int, str]:
    entry = _make_plural_entry_with(nplurals)
    backfill_po._apply_translation(
        entry,
        json.dumps(response),
        _item(),
        model="claude-test",
        mark_fuzzy=True,
        plural_categories=backfill_po.catalog_plural_categories(lang, plural_forms),
    )
    return entry.msgstr_plural


def test_plural_categories_pt_keeps_the_plural_index_on_other() -> None:
    """pt's catalog sends 0 to form 1, which CLDR counts as "one"; the form
    still holds the plural text."""
    assert _apply_cldr_response(
        "pt", _TWO_FORMS, 2, {"one": "arquivo", "other": "arquivos"}
    ) == {0: "arquivo", 1: "arquivos"}


@pytest.mark.parametrize("lang", ["es", "fr", "it", "pt"])
def test_apply_translation_plural_drops_a_category_no_index_selects(
    lang: str,
) -> None:
    """The "many" (millions) form has no gettext slot, so it can't displace
    "other"."""
    assert _apply_cldr_response(
        lang,
        _TWO_FORMS,
        2,
        {"one": "uno", "many": "de millones", "other": "varios"},
    ) == {0: "uno", 1: "varios"}


@pytest.mark.parametrize("lang", ["cs", "sk"])
def test_apply_translation_plural_drops_a_fraction_only_category(lang: str) -> None:
    assert _apply_cldr_response(
        lang,
        _CS_PLURAL_FORMS,
        3,
        {"one": "soubor", "few": "soubory", "many": "souboru", "other": "souborů"},
    ) == {0: "soubor", 1: "soubory", 2: "souborů"}


@pytest.mark.parametrize("lang", ["ja", "zh", "zh_TW", "ko", "th"])
def test_apply_translation_plural_single_form_takes_other(lang: str) -> None:
    """A one-form catalog's form serves every count, so it takes "other", never
    the singular "one"."""
    assert _apply_cldr_response(
        lang, _ONE_FORM, 1, {"one": "単数", "other": "複数"}
    ) == {0: "複数"}


@pytest.mark.parametrize("lang", ["ja", "zh", "zh_TW", "ko", "th"])
def test_apply_translation_plural_single_form_rejects_a_lone_singular(
    lang: str,
) -> None:
    assert _apply_cldr_response(lang, _ONE_FORM, 1, {"one": "単数"}) == {0: ""}


@pytest.mark.parametrize(
    ("lang", "plural_forms", "nplurals", "response", "expected"),
    [
        # Spanish CLDR "many" is for millions; the model used it for "other".
        (
            "es",
            _TWO_FORMS,
            2,
            {"one": "uno", "many": "varios"},
            {0: "uno", 1: "varios"},
        ),
        # French, Italian and Portuguese "many" is the millions form too.
        (
            "fr",
            "nplurals=2; plural=(n > 1);",
            2,
            {"one": "fichier", "many": "fichiers"},
            {0: "fichier", 1: "fichiers"},
        ),
        (
            "it",
            _TWO_FORMS,
            2,
            {"one": "file", "many": "file"},
            {0: "file", 1: "file"},
        ),
        (
            "pt",
            _TWO_FORMS,
            2,
            {"one": "arquivo", "many": "arquivos"},
            {0: "arquivo", 1: "arquivos"},
        ),
    ],
)
def test_apply_translation_plural_many_stands_in_for_a_missing_other(
    lang: str,
    plural_forms: str,
    nplurals: int,
    response: dict[str, str],
    expected: dict[int, str],
) -> None:
    assert _apply_cldr_response(lang, plural_forms, nplurals, response) == expected


@pytest.mark.parametrize(
    ("lang", "plural_forms", "nplurals", "response"),
    [
        # No plural text at all: "few" is the 2-4 form, not the 5+ one.
        ("cs", _CS_PLURAL_FORMS, 3, {"one": "soubor", "few": "soubory"}),
        # Russian "few" is missing; "other" can't fill the 2-4 form.
        ("ru", _RU_PLURAL_FORMS, 3, {"one": "файл", "many": "файлов", "other": "x"}),
        # Two forms missing.
        ("cs", _CS_PLURAL_FORMS, 3, {"one": "soubor", "many": "souborů"}),
        # Past two forms "many" and "other" are different words, so neither
        # stands in for the other. Russian "other" is the fraction form ...
        ("ru", _RU_PLURAL_FORMS, 3, {"one": "файл", "few": "файла", "other": "файла"}),
        # ... and Czech and Slovak "many" is.
        (
            "cs",
            _CS_PLURAL_FORMS,
            3,
            {"one": "soubor", "few": "soubory", "many": "souboru"},
        ),
        (
            "sk",
            _CS_PLURAL_FORMS,
            3,
            {"one": "súbor", "few": "súbory", "many": "súboru"},
        ),
    ],
)
def test_apply_translation_plural_leaves_an_unfillable_gap_untranslated(
    lang: str, plural_forms: str, nplurals: int, response: dict[str, str]
) -> None:
    assert _apply_cldr_response(
        lang, plural_forms, nplurals, response
    ) == dict.fromkeys(range(nplurals), "")


def test_apply_translation_plural_empty_mapping_leaves_entry_untranslated() -> None:
    entry = _make_plural_entry()
    assert not backfill_po._apply_translation(
        entry, "{}", _item(), model="claude-test", mark_fuzzy=True
    )
    assert entry.msgstr_plural == {0: "", 1: ""}
    assert "fuzzy" not in entry.flags


def test_process_batches_leaves_an_empty_mapping_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _make_plural_entry()
    monkeypatch.setattr(backfill_po, "_resilient_translate", lambda *_a: {0: "{}"})

    translated, failed = backfill_po._process_batches(
        [entry],
        index={},
        lang="fr",
        batch_size=50,
        model="claude-test",
        dry_run=False,
        mark_fuzzy=True,
    )

    assert (translated, failed) == (0, 1)
    assert entry.msgstr_plural == {0: "", 1: ""}
    assert not entry.tcomment


def test_process_batches_skips_a_bad_entry_and_keeps_the_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good_before = _make_singular_entry("Before")
    bad = _make_plural_entry()
    good_after = _make_singular_entry("After")
    monkeypatch.setattr(
        backfill_po,
        "_resilient_translate",
        lambda *_args: {
            0: "Avant",
            1: '{"singular": "x", "plural": "y"}',
            2: "Après",
        },
    )

    translated, failed = backfill_po._process_batches(
        [good_before, bad, good_after],
        index={},
        lang="fr",
        batch_size=50,
        model="claude-test",
        dry_run=False,
        mark_fuzzy=True,
    )

    assert (translated, failed) == (2, 1)
    assert good_before.msgstr == "Avant"
    assert good_after.msgstr == "Après"
    assert bad.msgstr_plural == {0: "", 1: ""}
    assert "fuzzy" not in bad.flags
    assert not bad.tcomment


@pytest.mark.parametrize(
    ("lang", "response", "expected"),
    [
        (
            "ru",
            {"many": "файлов", "few": "файла", "one": "файл"},
            ["файл", "файла", "файлов"],
        ),
        # lv's catalog puts the "zero" form last, CLDR lists it first.
        (
            "lv",
            {"zero": "failu", "one": "fails", "other": "faili"},
            ["fails", "faili", "failu"],
        ),
        (
            "ja",
            {"one": "ファイル1件", "other": "%(n)s 件のファイル"},
            ["%(n)s 件のファイル"],
        ),
    ],
)
def test_process_batches_places_cldr_keys_in_a_committed_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lang: str,
    response: dict[str, str],
    expected: list[str],
) -> None:
    """A category-keyed answer lands in the forms the catalog's own
    ``Plural-Forms`` header orders, and the saved catalog keeps them."""
    _, po = _copy_committed_catalog(tmp_path, lang)
    cat = polib.pofile(str(po))
    target = next(e for e in cat if e.msgid_plural and not e.obsolete)
    target.msgstr_plural = dict.fromkeys(target.msgstr_plural, "")
    monkeypatch.setattr(
        backfill_po, "_resilient_translate", lambda *_a: {0: json.dumps(response)}
    )

    translated, failed = backfill_po._process_batches(
        [target],
        index={},
        lang=lang,
        batch_size=50,
        model="claude-test",
        dry_run=False,
        mark_fuzzy=True,
        cat=cat,
        po_path=po,
    )

    assert (translated, failed) == (1, 0)
    saved = polib.pofile(str(po)).find(target.msgid, msgctxt=target.msgctxt)
    assert saved is not None
    assert [saved.msgstr_plural[k] for k in sorted(saved.msgstr_plural)] == expected


def test_build_prompt_includes_plural_note_when_plural_is_not_first() -> None:
    """
    Regression: batches mix singular and plural entries in .po file order. If
    the plural-form guidance only fires when the first entry is plural, any
    batch where the plural lives after a singular would lose the guidance and
    the model would silently produce malformed plural responses.
    """
    batch = [
        {"msgid": "Save", "msgstr": "", "index_key": "Save"},
        {
            "msgid": "%(num)d row",
            "msgid_plural": "%(num)d rows",
            "msgstr_plural": {0: "", 1: ""},
            "index_key": "%(num)d row\x00%(num)d rows",
        },
    ]
    prompt = backfill_po.build_prompt("fr", batch, index={})
    assert "provide ALL plural forms" in prompt


# ---------------------------------------------------------------------------
# _ensure_license_header
# ---------------------------------------------------------------------------


def test_ensure_license_header_prepends_when_missing(tmp_path: Path) -> None:
    """Header is written when the file lacks the ASF copyright notice."""
    po = tmp_path / "messages.po"
    po.write_text('msgid ""\nmsgstr ""\n', encoding="utf-8")
    backfill_po._ensure_license_header(po)
    content = po.read_text(encoding="utf-8")
    assert "Licensed to the Apache Software Foundation" in content
    assert content.startswith("#")


def test_ensure_license_header_skips_when_present(tmp_path: Path) -> None:
    """Header is not duplicated when already present."""
    po = tmp_path / "messages.po"
    original = '# Licensed to the Apache Software Foundation\nmsgid ""\n'
    po.write_text(original, encoding="utf-8")
    backfill_po._ensure_license_header(po)
    assert po.read_text(encoding="utf-8") == original


def test_ensure_license_header_dry_run_does_not_write(tmp_path: Path) -> None:
    """Passing dry_run=True prints a notice but leaves the file unchanged."""
    po = tmp_path / "messages.po"
    original = 'msgid ""\nmsgstr ""\n'
    po.write_text(original, encoding="utf-8")
    backfill_po._ensure_license_header(po, dry_run=True)
    assert po.read_text(encoding="utf-8") == original


# --- _resilient_translate: batch bisection + plain-text fallback ---------------
#
# A source string containing a literal double-quote can make the model emit
# unescaped quotes, so the batch's JSON response fails to parse and the whole
# batch is lost. _resilient_translate isolates such entries by bisecting the
# batch and falls back to a plain-text prompt for a lone offender. The stub
# below simulates that failure mode: any batch containing a quoted msgid raises
# ValueError (as parse_response would), everything else maps positionally.


def _qitem(msgid: str) -> dict[str, str]:
    return {"msgid": msgid, "index_key": msgid}


def _fake_translate_batch(
    model: str,
    target_lang: str,
    batch: list[dict[str, str]],
    index: dict[str, object],
) -> dict[int, str]:
    if any('"' in it["msgid"] for it in batch):
        raise ValueError("simulated unparseable JSON")
    return {i: f"T:{it['msgid']}" for i, it in enumerate(batch)}


def test_resilient_translate_passthrough_when_batch_parses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cleanly-parsing batch is returned as-is, without bisection."""
    monkeypatch.setattr(backfill_po, "translate_batch", _fake_translate_batch)
    result = backfill_po._resilient_translate(
        "m", "fr", [_qitem("Alpha"), _qitem("Beta")], {}
    )
    assert result == {0: "T:Alpha", 1: "T:Beta"}


def test_resilient_translate_bisects_and_falls_back_on_poison(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The quote-bearing entry is isolated and filled via plain-text fallback,
    while every other entry keeps its original batch position."""
    monkeypatch.setattr(backfill_po, "translate_batch", _fake_translate_batch)
    monkeypatch.setattr(
        backfill_po,
        "_translate_single_plaintext",
        lambda model, lang, item, index: f"PT:{item['msgid']}",
    )
    batch = [_qitem("Alpha"), _qitem("Beta"), _qitem('Has "quote"'), _qitem("Delta")]
    result = backfill_po._resilient_translate("m", "fr", batch, {})
    assert result == {
        0: "T:Alpha",
        1: "T:Beta",
        2: 'PT:Has "quote"',
        3: "T:Delta",
    }


def test_resilient_translate_drops_entry_when_fallback_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lone entry that even the plain-text fallback can't render is dropped
    (absent key) rather than sinking the surviving entries."""
    monkeypatch.setattr(backfill_po, "translate_batch", _fake_translate_batch)
    monkeypatch.setattr(
        backfill_po,
        "_translate_single_plaintext",
        lambda model, lang, item, index: None,
    )
    result = backfill_po._resilient_translate(
        "m", "fr", [_qitem("Alpha"), _qitem('Bad "one"')], {}
    )
    assert result == {0: "T:Alpha"}


def test_resilient_translate_propagates_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CLI failure (RuntimeError) is not a content problem, so it propagates
    to the caller's per-batch handler instead of triggering a bisect."""

    def _boom(
        model: str,
        target_lang: str,
        batch: list[dict[str, str]],
        index: dict[str, object],
    ) -> dict[int, str]:
        raise RuntimeError("claude CLI exploded")

    monkeypatch.setattr(backfill_po, "translate_batch", _boom)
    with pytest.raises(RuntimeError):
        backfill_po._resilient_translate("m", "fr", [_qitem("Alpha")], {})


# --- _is_do_not_translate: never machine-fill literal tokens -------------------


def test_is_do_not_translate_registry_msgid() -> None:
    """A msgid in the do-not-translate registry is protected (icon names,
    enum values, SQL keywords, API field names, placeholders)."""
    for msgid in ("bolt", "error_message", "step-after", "GROUP BY"):
        assert backfill_po._is_do_not_translate(polib.POEntry(msgid=msgid, msgstr=""))


def test_load_do_not_translate_strips_whitespace(tmp_path: Path) -> None:
    """Registry lines are stripped before the blank/comment checks (matching
    apply_do_not_translate.py), so trailing spaces or indented comments never
    yield msgids that fail to match catalog entries."""
    registry = tmp_path / "do-not-translate.txt"
    registry.write_text(
        "error_message \n  # indented comment\n\t\nbolt\n", encoding="utf-8"
    )
    assert backfill_po._load_do_not_translate(registry) == frozenset(
        {"error_message", "bolt"}
    )


def test_is_do_not_translate_honors_extracted_marker() -> None:
    """The standardized `#. do-not-translate` extracted comment
    (propagated from the .pot) is honored even for a msgid not in the registry."""
    entry = polib.POEntry(msgid="not-in-registry-token", msgstr="")
    entry.comment = "do-not-translate"  # polib .comment == `#.`
    assert backfill_po._is_do_not_translate(entry)


def test_is_do_not_translate_honors_translator_comment() -> None:
    """An explicit do-not-translate translator comment is honored, in any
    language (e.g. the ru catalog's Cyrillic marker) and phrasing."""
    for comment in ("Не переводить", "do not translate", "DO-NOT-TRANSLATE"):
        entry = polib.POEntry(msgid="Some label", msgstr="")
        entry.tcomment = comment
        assert backfill_po._is_do_not_translate(entry)


def test_is_do_not_translate_allows_normal_entry() -> None:
    """An ordinary translatable string is not flagged."""
    entry = polib.POEntry(msgid="Save dashboard", msgstr="")
    entry.tcomment = "Machine-translated via backfill_po.py (claude-x) [no refs]"
    assert not backfill_po._is_do_not_translate(entry)


@pytest.mark.parametrize(
    "comment",
    [
        "i18n: the short identifier in a URL; do not translate as the animal",
        "i18n: translate Slug as a URL identifier; do not translate as an animal",
        "i18n: don't translate as a server tier",
        "i18n: a URL identifier,\ndo not translate it as the animal",
        "i18n: a product term, not on the do-not-translate list",
    ],
)
def test_is_do_not_translate_ignores_prose_in_an_i18n_note(comment: str) -> None:
    """An ``i18n:`` note saying how *not* to translate a term is guidance on
    meaning, not a do-not-translate marker: the entry still gets translated,
    with the note in the prompt."""
    entry = polib.POEntry(msgid="Slug", msgstr="", comment=comment)
    assert not backfill_po._is_do_not_translate(entry)


def test_is_do_not_translate_honors_marker_beside_an_i18n_note() -> None:
    """The stamped marker line still counts when the entry also has a note."""
    entry = polib.POEntry(
        msgid="not-in-registry-token",
        msgstr="",
        comment="i18n: an API field name\ndo-not-translate",
    )
    assert backfill_po._is_do_not_translate(entry)


def test_backfill_skips_do_not_translate_entries_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end: ``backfill`` must never hand a do-not-translate entry to the
    translator, and must leave it untranslated in the written .po, while normal
    entries are filled. Guards against the filter being applied at the wrong
    stage or dropped entirely."""
    lang = "es"
    po_dir = tmp_path / lang / "LC_MESSAGES"
    po_dir.mkdir(parents=True)
    po_path = po_dir / "messages.po"
    # One curated DNT msgid, one translator-marked DNT entry, one entry whose
    # i18n note says "do not translate as ..." in prose, one normal entry.
    po_path.write_text(
        'msgid ""\nmsgstr ""\n\n'
        'msgid "bolt"\nmsgstr ""\n\n'
        '# Не переводить\nmsgid "Keep me literal"\nmsgstr ""\n\n'
        "#. i18n: a URL identifier; do not translate as the animal\n"
        'msgid "Slug"\nmsgstr ""\n\n'
        'msgid "Save dashboard"\nmsgstr ""\n',
        encoding="utf-8",
    )
    index_path = tmp_path / "translation_index.json"
    index_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(backfill_po, "TRANSLATIONS_DIR", tmp_path)
    monkeypatch.setattr(backfill_po, "resolve_model", lambda model: "claude-test")

    seen_msgids: list[str] = []

    def _fake_translate_batch(
        model: str,
        target_lang: str,
        batch: list[dict[str, str]],
        index: dict[str, object],
    ) -> dict[int, str]:
        seen_msgids.extend(it["msgid"] for it in batch)
        return {i: f"T:{it['msgid']}" for i, it in enumerate(batch)}

    monkeypatch.setattr(backfill_po, "translate_batch", _fake_translate_batch)

    backfill_po.backfill(lang, index_path=index_path, mark_fuzzy=False)

    # DNT entries never reached the translator …
    assert "bolt" not in seen_msgids
    assert "Keep me literal" not in seen_msgids
    assert seen_msgids == ["Slug", "Save dashboard"]

    # … and stay untranslated in the written file, while the normal one is filled.
    written = polib.pofile(str(po_path))
    assert written.find("bolt").msgstr == ""
    assert written.find("Keep me literal").msgstr == ""
    assert written.find("Slug").msgstr == "T:Slug"
    assert written.find("Save dashboard").msgstr == "T:Save dashboard"


# --- i18n: developer notes -------------------------------------------------

_BACKEND_NOTE = (
    "the kind of system behind a connection: a database engine "
    "(PostgreSQL, MySQL) or a semantic layer; not a server tier or a driver"
)


@pytest.mark.parametrize(
    ("comment", "expected"),
    [
        ("i18n: a URL identifier, not the animal", "a URL identifier, not the animal"),
        (
            "i18n: the kind of system behind a connection: a database engine\n"
            "(PostgreSQL, MySQL) or a semantic layer; not a server tier or a driver",
            _BACKEND_NOTE,
        ),
        ("i18n: a URL identifier\ndo-not-translate", "a URL identifier"),
        ("do-not-translate\ni18n: a URL identifier", "a URL identifier"),
        # A note may say "do not translate" in prose; only the exact stamped
        # marker line ends it.
        (
            "i18n: the product name,\ndo not translate it",
            "the product name, do not translate it",
        ),
        ("i18n: first note\ni18n: second note", "first note second note"),
        ("do-not-translate", None),
        ("", None),
    ],
)
def test_developer_note_reads_the_i18n_comment(
    comment: str, expected: str | None
) -> None:
    entry = polib.POEntry(msgid="Slug", msgstr="", comment=comment)
    assert backfill_po._developer_note(entry) == expected


def _babel_update_sh_update_args(template: Path, directory: Path) -> list[str]:
    """The ``pybabel update`` call from babel_update.sh, with its paths replaced.

    Only ``-i`` and ``-d`` change, so any other flag in the script reaches the
    test unchanged.
    """
    script = (_SCRIPT_PATH.parent / "babel_update.sh").read_text(encoding="utf-8")
    start = script.find("\npybabel update")
    assert start >= 0, (
        "babel_update.sh has no line starting with `pybabel update`; update "
        "_babel_update_sh_update_args to find the catalog update call"
    )
    lines = script[start + 1 :].splitlines()
    command: list[str] = []
    for line in lines:
        command.append(line.rstrip("\\").strip())
        if not line.endswith("\\"):
            break
    args = shlex.split(" ".join(command))
    assert args[:2] == ["pybabel", "update"], args
    for flag, value in (("-i", template), ("-d", directory)):
        args[args.index(flag) + 1] = str(value)
    return args


@pytest.mark.parametrize(
    ("template_comment", "catalog_comment", "expected"),
    [
        # A note added in source reaches a catalog entry that had none.
        (
            "i18n: a URL identifier, not the animal",
            "",
            "a URL identifier, not the animal",
        ),
        # A reworded note replaces the catalog's stale wording.
        ("i18n: the new wording", "i18n: the old wording", "the new wording"),
        # A note removed from source is removed from the catalog.
        ("", "i18n: a note since removed", None),
        # A wrapped note keeps its continuation line and the stamped marker.
        (
            "i18n: the kind of system behind a connection: a database engine\n"
            "(PostgreSQL, MySQL) or a semantic layer; not a server tier or a driver\n"
            "do-not-translate",
            "",
            _BACKEND_NOTE,
        ),
    ],
)
def test_pybabel_update_carries_the_note_into_catalogs(
    tmp_path: Path,
    template_comment: str,
    catalog_comment: str,
    expected: str | None,
) -> None:
    """``pybabel update``, with the flags from ``babel_update.sh``, syncs each note.

    The backfill reads notes from the catalog it translates, so a note only
    reaches the model once ``pybabel update`` has copied it from the template.
    Committed catalogs may lag the template between catalog refreshes, so this
    exercises the propagation itself on a throwaway catalog rather than the
    state of the committed files.
    """
    template = polib.POFile()
    template.append(polib.POEntry(msgid="Slug", msgstr="", comment=template_comment))
    pot = tmp_path / "messages.pot"
    template.save(str(pot))

    catalog = polib.POFile()
    catalog.metadata = {"Language": "es", "Content-Type": "text/plain; charset=UTF-8"}
    catalog.append(polib.POEntry(msgid="Slug", msgstr="Slug", comment=catalog_comment))
    po = tmp_path / "es" / "LC_MESSAGES" / "messages.po"
    po.parent.mkdir(parents=True)
    catalog.save(str(po))

    args = _babel_update_sh_update_args(pot, tmp_path)
    CommandLineInterface().run(args)

    updated = polib.pofile(str(po)).find("Slug")
    assert updated.msgstr == "Slug"
    assert backfill_po._developer_note(updated) == expected, (
        f"`{' '.join(args)}` did not sync the note into the es catalog; check the "
        "pybabel update flags in babel_update.sh"
    )


def test_build_batch_items_carries_the_note_only_when_present() -> None:
    noted = polib.POEntry(msgid="Slug", msgstr="", comment="i18n: a URL identifier")
    plain = polib.POEntry(msgid="Save", msgstr="")
    plural = polib.POEntry(
        msgid="%(n)s chart",
        msgid_plural="%(n)s charts",
        msgstr_plural={0: "", 1: ""},
        comment="i18n: saved charts, not a chart type",
    )
    items = backfill_po._build_batch_items([noted, plain, plural], index={}, lang="de")
    assert items[0]["developer_note"] == "a URL identifier"
    assert "developer_note" not in items[1]
    assert items[2]["is_plural"]
    assert items[2]["developer_note"] == "saved charts, not a chart type"


def test_build_prompt_puts_the_note_above_reference_translations() -> None:
    batch = [
        {"msgid": "Slug", "index_key": "Slug", "developer_note": "a URL identifier"},
        {"msgid": "Save", "index_key": "Save"},
    ]
    index = {"Slug": {"fr": "Slug", "de": "Kopfzeile"}}
    prompt = backfill_po.build_prompt("es", batch, index)

    assert 'Developer note: "a URL identifier"' in prompt
    assert prompt.count("Developer note:") == 1
    assert "follow the note" in prompt
    # The note is rendered with its own entry, before that entry's references.
    entry = prompt.split("--- [0]")[1].split("--- [1]")[0]
    assert entry.index("Developer note:") < entry.index("German:")


def test_build_prompt_has_no_note_section_without_notes() -> None:
    batch = [{"msgid": "Save", "index_key": "Save"}]
    prompt = backfill_po.build_prompt("es", batch, index={})
    assert "Developer note" not in prompt


def test_single_plaintext_fallback_sends_the_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict[str, str] = {}

    def fake_run(args: list[str], **kwargs: object) -> object:
        sent["prompt"] = str(kwargs["input"])

        class Result:
            returncode = 0
            stdout = "Identificador"
            stderr = ""

        return Result()

    monkeypatch.setattr(backfill_po.shutil, "which", lambda _name: "/usr/bin/claude")
    monkeypatch.setattr(backfill_po.subprocess, "run", fake_run)
    item = {"msgid": "Slug", "index_key": "Slug", "developer_note": "a URL identifier"}

    result = backfill_po._translate_single_plaintext("model", "es", item, index={})

    assert result == "Identificador"
    assert (
        "Developer note (authoritative on the intended meaning): a URL identifier"
        in sent["prompt"]
    )


# --- model resolution and the claude -p invocation -----------------------------


class _FakeResult:
    def __init__(self, stdout: str, returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


def test_default_model_is_an_alias_for_the_latest_sonnet() -> None:
    assert backfill_po.DEFAULT_MODEL == "sonnet"


def test_claude_command_disables_tools() -> None:
    cmd = backfill_po._claude_command("/usr/bin/claude", "sonnet")
    assert cmd[:4] == ["/usr/bin/claude", "--model", "sonnet", "-p"]
    tools_at = cmd.index("--tools")
    assert cmd[tools_at + 1] == ""


def test_resolve_model_returns_concrete_ids_without_a_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("no CLI call expected for a concrete model ID")

    monkeypatch.setattr(backfill_po.subprocess, "run", boom)
    assert backfill_po.resolve_model("claude-opus-5-5") == "claude-opus-5-5"
    # Models served through a gateway (ANTHROPIC_BASE_URL) are not aliases.
    assert backfill_po.resolve_model("gemma4-26b") == "gemma4-26b"


def test_resolve_model_reads_the_concrete_id_for_an_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict[str, list[str]] = {}

    def fake_run(args: list[str], **kwargs: object) -> _FakeResult:
        sent["args"] = args
        payload = {"result": "OK", "modelUsage": {"claude-sonnet-9-9": {}}}
        return _FakeResult(json.dumps(payload))

    monkeypatch.setattr(backfill_po.shutil, "which", lambda _name: "/usr/bin/claude")
    monkeypatch.setattr(backfill_po.subprocess, "run", fake_run)

    assert backfill_po.resolve_model("sonnet") == "claude-sonnet-9-9"
    assert "--output-format" in sent["args"]
    assert "--tools" in sent["args"]


def test_resolve_model_falls_back_to_the_alias_on_unreadable_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(backfill_po.shutil, "which", lambda _name: "/usr/bin/claude")
    monkeypatch.setattr(
        backfill_po.subprocess, "run", lambda *a, **k: _FakeResult("not json")
    )
    assert backfill_po.resolve_model("sonnet") == "sonnet"


def test_resolve_model_raises_when_the_cli_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(backfill_po.shutil, "which", lambda _name: "/usr/bin/claude")
    monkeypatch.setattr(
        backfill_po.subprocess, "run", lambda *a, **k: _FakeResult("", returncode=1)
    )
    with pytest.raises(RuntimeError):
        backfill_po.resolve_model("sonnet")


# --- normalize_catalog: canonical Babel formatting ------------------------------

_LONG = (
    "This is a deliberately long source string that is well past the "
    "seventy-six column wrapping width Babel uses when writing catalogs."
)


def _write_catalog(tmp_path: Path, body: str) -> Path:
    po = tmp_path / "fr" / "LC_MESSAGES" / "messages.po"
    po.parent.mkdir(parents=True)
    po.write_text(
        'msgid ""\nmsgstr ""\n'
        '"Language: fr\\n"\n'
        '"Plural-Forms: nplurals=2; plural=(n > 1);\\n"\n'
        '"Content-Type: text/plain; charset=utf-8\\n"\n\n' + body,
        encoding="utf-8",
    )
    return po


def test_normalize_catalog_wraps_long_lines_and_keeps_content(
    tmp_path: Path,
) -> None:
    po = _write_catalog(
        tmp_path,
        "# Machine-translated via backfill_po.py (claude-x) [no refs]\n"
        "#, fuzzy\n"
        f'msgid "{_LONG}"\n'
        'msgstr "Traduction"\n',
    )

    backfill_po.normalize_catalog(po)

    text = po.read_text(encoding="utf-8")
    assert all(len(line) <= 80 for line in text.splitlines())
    assert not text.endswith("\n\n")
    entry = polib.pofile(str(po)).find(_LONG)
    assert entry is not None
    assert entry.msgstr == "Traduction"
    assert "fuzzy" in entry.flags
    assert "Machine-translated via backfill_po.py" in entry.tcomment


@pytest.mark.parametrize(
    "msgid",
    [
        "% of total",
        "% of row total",
        "% calculation",
        f"{_LONG} For % of column with Column sum, the center must be in range.",
    ],
)
def test_normalize_catalog_marks_percent_labels_no_python_format(
    tmp_path: Path, msgid: str
) -> None:
    po = _write_catalog(
        tmp_path,
        f'#, python-format\nmsgid "{msgid}"\nmsgstr "Traduction"\n',
    )

    backfill_po.normalize_catalog(po)

    entry = polib.pofile(str(po)).find(msgid)
    assert entry is not None
    assert "no-python-format" in entry.flags
    assert "python-format" not in entry.flags


def test_normalize_catalog_keeps_python_format_on_real_placeholders(
    tmp_path: Path,
) -> None:
    po = _write_catalog(
        tmp_path,
        '#, python-format\nmsgid "%(name)s: % of total"\n'
        'msgstr "%(name)s : % du total"\n',
    )

    backfill_po.normalize_catalog(po)

    entry = polib.pofile(str(po)).find("%(name)s: % of total")
    assert entry is not None
    assert "python-format" in entry.flags
    assert "no-python-format" not in entry.flags


def _copy_committed_catalog(tmp_path: Path, lang: str) -> tuple[Path, Path]:
    source = backfill_po.TRANSLATIONS_DIR / lang / "LC_MESSAGES" / "messages.po"
    po = tmp_path / lang / "LC_MESSAGES" / "messages.po"
    po.parent.mkdir(parents=True)
    po.write_bytes(source.read_bytes())
    return source, po


@pytest.mark.parametrize("lang", ["de", "ru", "uk"])
def test_normalize_catalog_leaves_a_committed_catalog_byte_identical(
    tmp_path: Path, lang: str
) -> None:
    """An untouched catalog written by babel_update.sh round-trips with no diff."""
    source, po = _copy_committed_catalog(tmp_path, lang)

    backfill_po.normalize_catalog(po)

    assert po.read_bytes() == source.read_bytes()


# ja holds entries outside Babel's wrapping, and one Babel would flag
# python-format; the baseline keeps them as committed.
@pytest.mark.parametrize("lang", ["de", "ja", "ru", "uk"])
def test_normalize_catalog_restores_a_polib_save_byte_identical(
    tmp_path: Path, lang: str
) -> None:
    source, po = _copy_committed_catalog(tmp_path, lang)
    baseline = po.read_text(encoding="utf-8")
    polib.pofile(str(po)).save()

    backfill_po.normalize_catalog(po, baseline)

    assert po.read_bytes() == source.read_bytes()


def test_process_batches_on_ja_only_changes_the_filled_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, po = _copy_committed_catalog(tmp_path, "ja")
    cat = polib.pofile(str(po))
    target = next(
        e
        for e in cat
        if e.msgstr and not e.msgid_plural and not e.obsolete and "\n" not in e.msgid
    )
    target.msgstr = ""
    cat.save()
    backfill_po.normalize_catalog(po, source.read_text(encoding="utf-8"))
    before = po.read_text(encoding="utf-8").splitlines()
    cat = polib.pofile(str(po))
    monkeypatch.setattr(backfill_po, "_resilient_translate", lambda *_a: {0: "訳"})

    backfill_po._process_batches(
        [cat.find(target.msgid, msgctxt=target.msgctxt)],
        index={},
        lang="ja",
        batch_size=50,
        model="claude-test",
        dry_run=False,
        mark_fuzzy=True,
        cat=cat,
        po_path=po,
    )

    after = po.read_text(encoding="utf-8").splitlines()
    diff = list(difflib.ndiff(before, after))
    removed = [line[2:] for line in diff if line.startswith("- ")]
    added = [line[2:] for line in diff if line.startswith("+ ")]
    assert removed == ['msgstr ""']
    assert added[-1] == 'msgstr "訳"'
    assert "# Machine-translated via backfill_po.py (claude-test) [no refs]" in added
    assert len(added) <= 4


def test_process_batches_save_only_changes_the_filled_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each mid-run save stays in Babel's layout, so an early stop adds no churn."""
    po = _write_catalog(
        tmp_path,
        f'msgid "{_LONG}"\nmsgstr "{_LONG} (fr)"\n\nmsgid "Hello"\nmsgstr ""\n',
    )
    # Committed catalogs open with the license comment; keep that shape.
    po.write_text(
        backfill_po._ASF_LICENSE_HEADER + po.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    backfill_po.normalize_catalog(po)
    before = po.read_text(encoding="utf-8").splitlines()
    cat = polib.pofile(str(po))
    monkeypatch.setattr(backfill_po, "_resilient_translate", lambda *_a: {0: "Salut"})

    backfill_po._process_batches(
        [cat.find("Hello")],
        index={},
        lang="fr",
        batch_size=50,
        model="claude-test",
        dry_run=False,
        mark_fuzzy=True,
        cat=cat,
        po_path=po,
    )

    after = po.read_text(encoding="utf-8").splitlines()
    diff = list(difflib.ndiff(before, after))
    removed = [line[2:] for line in diff if line.startswith("- ")]
    added = [line[2:] for line in diff if line.startswith("+ ")]
    assert removed == ['msgstr ""']
    assert added == [
        "# Machine-translated via backfill_po.py (claude-test) [no refs]",
        "#, fuzzy",
        'msgstr "Salut"',
    ]


def test_normalize_catalog_does_not_duplicate_adjacent_baseline_entries(
    tmp_path: Path,
) -> None:
    """Two entries with no blank line between them share one baseline block;
    filling the first must not bring the whole block back after it."""
    po = _write_catalog(
        tmp_path,
        'msgid "Hello"\nmsgstr ""\nmsgid "World"\nmsgstr "Monde"\n',
    )
    baseline = po.read_text(encoding="utf-8")
    cat = polib.pofile(str(po))
    entry = cat.find("Hello")
    assert entry is not None
    entry.msgstr = "Salut"
    cat.save()

    backfill_po.normalize_catalog(po, baseline)

    text = po.read_text(encoding="utf-8")
    assert text.count('msgid "Hello"') == 1
    assert text.count('msgid "World"') == 1
    saved = polib.pofile(str(po))
    assert saved.find("Hello").msgstr == "Salut"
    assert saved.find("World").msgstr == "Monde"


def test_process_batches_saves_each_batch_before_an_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run stopped in its second batch keeps the first batch's translation,
    already in Babel's layout."""
    po = _write_catalog(
        tmp_path,
        f'msgid "{_LONG}"\nmsgstr "{_LONG} (fr)"\n\n'
        'msgid "Hello"\nmsgstr ""\n\nmsgid "World"\nmsgstr ""\n',
    )
    po.write_text(
        backfill_po._ASF_LICENSE_HEADER + po.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    backfill_po.normalize_catalog(po)
    before = po.read_text(encoding="utf-8").splitlines()
    cat = polib.pofile(str(po))
    calls: list[int] = []

    def fake_translate(*_args: object) -> dict[int, str]:
        calls.append(1)
        if len(calls) == 1:
            return {0: "Salut"}
        # The first batch is already on disk, wrapped as before.
        after = po.read_text(encoding="utf-8").splitlines()
        diff = list(difflib.ndiff(before, after))
        removed = [line[2:] for line in diff if line.startswith("- ")]
        added = [line[2:] for line in diff if line.startswith("+ ")]
        assert removed == ['msgstr ""']
        assert added == [
            "# Machine-translated via backfill_po.py (claude-test) [no refs]",
            "#, fuzzy",
            'msgstr "Salut"',
        ]
        raise KeyboardInterrupt

    monkeypatch.setattr(backfill_po, "_resilient_translate", fake_translate)

    with pytest.raises(KeyboardInterrupt):
        backfill_po._process_batches(
            [cat.find("Hello"), cat.find("World")],
            index={},
            lang="fr",
            batch_size=1,
            model="claude-test",
            dry_run=False,
            mark_fuzzy=True,
            cat=cat,
            po_path=po,
        )

    assert len(calls) == 2
    saved = polib.pofile(str(po))
    assert saved.find("Hello").msgstr == "Salut"
    assert saved.find("World").msgstr == ""


# --- _run_claude: retry on transient CLI failures -------------------------------


def test_run_claude_retries_transient_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    results = [_FakeResult("", returncode=1), _FakeResult('{"0": "Hola"}')]
    calls: list[list[str]] = []
    sleeps: list[float] = []

    def fake_run(args: list[str], **kwargs: object) -> _FakeResult:
        calls.append(args)
        return results.pop(0)

    monkeypatch.setattr(backfill_po.subprocess, "run", fake_run)
    monkeypatch.setattr(backfill_po.time, "sleep", sleeps.append)

    result = backfill_po._run_claude(["claude", "-p"], "prompt")

    assert result.returncode == 0
    assert len(calls) == 2
    assert sleeps == [backfill_po._RETRY_DELAYS[0]]


def test_run_claude_returns_last_failure_after_all_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> _FakeResult:
        calls.append(args)
        return _FakeResult("", returncode=1)

    monkeypatch.setattr(backfill_po.subprocess, "run", fake_run)
    monkeypatch.setattr(backfill_po.time, "sleep", lambda _s: None)

    result = backfill_po._run_claude(["claude", "-p"], "prompt")

    assert result.returncode == 1
    assert len(calls) == len(backfill_po._RETRY_DELAYS) + 1
