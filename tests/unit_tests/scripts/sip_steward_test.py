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
"""Tests for ``scripts/sip_steward.py``.

The script is not installed as a package, so it is loaded via importlib from
its filesystem path. These cover the decisions that must never go wrong:
title parsing and numbering, subject classification, vote outcomes, matching
mailing list threads to the right SIP discussion, and the category moves and
closes the steward makes (against a fake GraphQL client).
"""

import importlib.util
import sys
from pathlib import Path
from typing import Any, Optional

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[3] / "scripts" / "sip_steward.py"
_spec = importlib.util.spec_from_file_location("sip_steward", _SCRIPT_PATH)
assert _spec is not None, f"Could not load {_SCRIPT_PATH}"
assert _spec.loader is not None, f"No loader on spec for {_SCRIPT_PATH}"
sip_steward = importlib.util.module_from_spec(_spec)
# Dataclasses look their module up in sys.modules while being created.
sys.modules["sip_steward"] = sip_steward
_spec.loader.exec_module(sip_steward)

Discussion = sip_steward.Discussion
Email = sip_steward.Email

STAGE_01 = "stage-01-draft-sips"
STAGE_02 = "stage-02-accepted-numbered-pre-discussion"
STAGE_03 = "stage-03-in-discuss"
STAGE_04 = "stage-04-in-vote"
STAGE_05 = "stage-05-approved-and-in-progress"
STAGE_06 = "stage-06-completed"
STAGE_0X = "stage-0x-discarded"


def make_issue(
    number: int,
    title: str,
    state: str = "open",
    body: str = "",
    category: str = STAGE_02,
    labels: Optional[set[str]] = None,
) -> Any:  # sip_steward.Discussion, loaded at runtime
    return Discussion(
        id=f"D_{number}",
        number=number,
        title=title,
        closed=state != "open",
        category=category,
        labels={"sip"} if labels is None else labels,
        body=body,
        created_at="2026-01-01T00:00:00Z",
        url=f"https://github.com/apache/superset/discussions/{number}",
    )


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("[SIP-180] Implement a check", (True, "180")),
        ("[SIP-116v2] Calendar picker, revisited", (True, "116v2")),
        ("[SIP-99C] Model and business validation", (True, "99c")),
        ("[sip 42] lower case", (True, "42")),
        ("[SIP] Proposal for something", (True, None)),
        ("[SIP-XXX] Placeholder number", (True, None)),
        ("Not a SIP at all", (False, None)),
        ("[SIPS] Lookalike", (False, None)),
    ],
)
def test_parse_title(title: str, expected: tuple[bool, Optional[str]]) -> None:
    assert sip_steward.parse_title(title) == expected


def test_numbered_title_replaces_the_prefix() -> None:
    assert (
        sip_steward.numbered_title("[SIP] Proposal for X", 244)
        == "[SIP-244] Proposal for X"
    )


def test_max_sip_number_ignores_unnumbered_and_suffixes() -> None:
    titles = ["[SIP-240] A", "[SIP-116v2] B", "[SIP] C", "Unrelated 999"]
    assert sip_steward.max_sip_number(titles) == 240


def test_max_sip_number_ignores_an_implausible_outlier() -> None:
    titles = ["[SIP-240] a", "[SIP-239] b", "[SIP-99999] spam"]
    assert sip_steward.max_sip_number(titles) == 240


def test_max_sip_number_ignores_several_implausible_outliers() -> None:
    titles = ["[SIP-240] a", "[SIP-239] b", "[SIP-99999] x", "[SIP-99998] y"]
    assert sip_steward.max_sip_number(titles) == 240


def test_duplicate_numbers_need_an_open_issue() -> None:
    issues = [
        make_issue(1, "[SIP-10] A"),
        make_issue(2, "[SIP-10] B", state="closed"),
        make_issue(3, "[SIP-11] C", state="closed"),
        make_issue(4, "[SIP-11] D", state="closed"),
    ]
    assert sip_steward.duplicate_numbers(issues) == {"10": [1, 2]}


@pytest.mark.parametrize(
    ("subject", "kind", "is_reply", "key"),
    [
        ("[DISCUSS] SIP-180: Optional warnings", "DISCUSS", False, "180"),
        ("[VOTE][SIP-228] SQL Lab LeftBar", "VOTE", False, "228"),
        ("[RESULT][VOTE][SIP-228] SQL Lab LeftBar", "RESULT", False, "228"),
        ("[RESULT] SIP-182 Semantic Layer", "RESULT", False, "182"),
        ("Re: [VOTE] SIP-230: Download reason", "VOTE", True, "230"),
        ("[DISCUSS] SIP-116v2, revisiting", "DISCUSS", False, "116v2"),
        ("[DISCUSS] SIP-99D: Command/DAO upserts", "DISCUSS", False, "99d"),
        ("Should the picker go in the filter?", None, False, None),
    ],
)
def test_classify_subject(
    subject: str, kind: Optional[str], is_reply: bool, key: Optional[str]
) -> None:
    got = sip_steward.classify_subject(subject)
    assert got[:3] == (kind, is_reply, key)


def test_classify_subject_core_title() -> None:
    _, _, _, core = sip_steward.classify_subject(
        "[DISCUSS] SIP-236: Proposal for dynamically selecting max values"
    )
    assert core == "dynamically selecting max values"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("The vote PASSES with four binding +1s.", "passed"),
        ("The vote has PASSED with 3 binding +1.", "passed"),
        ("SIP-216 is officially accepted.", "passed"),
        ("The vote fails with 2 binding +1s.", "failed"),
        ("> The vote PASSED\nquoted text only", None),
        ("Thanks everyone for voting.", None),
    ],
)
def test_result_regex(body: str, expected: Optional[str]) -> None:
    assert sip_steward.result_regex(body) == expected


def test_evidence_must_be_a_real_quote() -> None:
    source = "Please discuss the gauge chart\n  max values proposal here."
    assert sip_steward.evidence_ok("the gauge chart max values", source)
    assert not sip_steward.evidence_ok("the spreadsheet chart", source)
    assert not sip_steward.evidence_ok("gauge", source)  # too short to mean much
    assert not sip_steward.evidence_ok(None, source)


def test_current_stage_comes_from_the_category() -> None:
    assert sip_steward.current_stage(STAGE_01) == -1
    assert sip_steward.current_stage(STAGE_02) == -1
    assert sip_steward.current_stage(STAGE_03) == 0
    assert sip_steward.current_stage(STAGE_04) == 1
    assert sip_steward.current_stage(STAGE_05) == 2
    # Completed and discarded SIPs are past every stage the steward sets.
    assert sip_steward.current_stage(STAGE_06) > 2
    assert sip_steward.current_stage(STAGE_0X) > 2
    assert sip_steward.current_stage("ideas") == -1


def test_parse_and_render_comments() -> None:
    text = (
        "<!-- header, ignored -->\n"
        "<!-- STAGE voting -->\n"
        "See the [VOTE thread]({vote_url}) for SIP-{number}.\n"
        "<!-- STAGE approved -->\n"
        "It [passed]({result_url}).\n"
    )
    comments = sip_steward.parse_comments(text)
    assert set(comments) == {"voting", "approved"}
    assert (
        sip_steward.render_comment(
            comments["voting"], {"vote_url": "https://x/v", "number": "7"}
        )
        == "See the [VOTE thread](https://x/v) for SIP-7."
    )
    # An unknown link target becomes plain text rather than a broken link.
    assert sip_steward.render_comment(comments["approved"], {}) == "It passed."


ISSUES = {
    45717: make_issue(45717, "[SIP-240] Dynamically selecting max values for gauges"),
    45265: make_issue(45265, "[SIP-236] Spreadsheet chart built on Univer"),
    34384: make_issue(34384, "[SIP-180] Cost Estimation Pre-Query Check"),
}


def test_match_by_issue_link() -> None:
    email = Email(
        "a" * 32,
        "[DISCUSS] SIP-180: Optional query estimate warnings",
        0,
        "SIP: https://github.com/apache/superset/issues/34384",
    )
    match = sip_steward.match_email(email, ISSUES, None)
    assert (match.issue, match.how) == (34384, "issue link")


def test_link_that_disagrees_with_a_strong_subject_match_is_not_trusted() -> None:
    email = Email(
        "d" * 32,
        "[VOTE] SIP-236: Spreadsheet chart on Univer, max values for gauges",
        0,
        "See https://github.com/apache/superset/issues/45717",
    )
    match = sip_steward.match_email(email, ISSUES, None)
    assert match.issue is None
    assert {45717, 45265} <= set(match.candidates)


def test_link_to_one_of_two_strong_same_number_issues_is_trusted() -> None:
    issues = {
        35820: make_issue(35820, "[SIP-189] Dashboard native filter presets"),
        35822: make_issue(35822, "[SIP-189] Native filter presets for dashboards"),
    }
    email = Email(
        "f" * 32,
        "[DISCUSS] SIP-189: Dashboard native filter presets",
        0,
        "See https://github.com/apache/superset/issues/35820",
    )
    match = sip_steward.match_email(email, issues, None)
    assert (match.issue, match.how) == (35820, "issue link")


def test_several_links_with_one_strong_subject_match_is_trusted() -> None:
    issues = {
        10: make_issue(10, "[SIP-116] Old proposal about chart caching"),
        11: make_issue(11, "[SIP-116] Spreadsheet chart on Univer"),
    }
    email = Email(
        "g" * 32,
        "[DISCUSS] SIP-116: Spreadsheet chart on Univer",
        0,
        "See https://github.com/apache/superset/issues/10 and "
        "https://github.com/apache/superset/issues/11",
    )
    match = sip_steward.match_email(email, issues, None)
    assert (match.issue, match.how) == (11, "issue link+number+title")


def test_match_by_discussion_link() -> None:
    email = Email(
        "h" * 32,
        "[DISCUSS] SIP-180: Optional query estimate warnings",
        0,
        "SIP: https://github.com/apache/superset/discussions/34384",
    )
    match = sip_steward.match_email(email, ISSUES, None)
    assert (match.issue, match.how) == (34384, "issue link")


def test_numbered_title_is_capped_at_githubs_limit() -> None:
    assert len(sip_steward.numbered_title("x" * 256, 123)) == 256


def test_match_by_number_and_title() -> None:
    email = Email("b" * 32, "[VOTE] SIP-236: Spreadsheet chart on Univer", 0, "")
    assert sip_steward.match_email(email, ISSUES, None).issue == 45265


def test_reused_number_with_a_different_title_is_not_matched_without_model() -> None:
    # The thread went out as SIP-236 before the gauge SIP was renumbered to
    # SIP-240; SIP-236 now belongs to an unrelated proposal.
    email = Email(
        "c" * 32,
        "[DISCUSS] SIP-236: Proposal for dynamically selecting max values for gauges",
        0,
        "",
    )
    match = sip_steward.match_email(email, ISSUES, None)
    assert match.issue is None
    assert 45717 in match.candidates


def test_model_answer_is_used_only_if_it_picks_a_candidate() -> None:
    email = Email(
        "d" * 32,
        "[DISCUSS] SIP-236: Proposal for dynamically selecting max values for gauges",
        0,
        "",
    )
    assert sip_steward.match_email(email, ISSUES, lambda e, c: 45717).issue == 45717
    assert sip_steward.match_email(email, ISSUES, lambda e, c: 99999).issue is None
    assert sip_steward.match_email(email, ISSUES, lambda e, c: None).issue is None


def test_unrelated_email_matches_nothing() -> None:
    email = Email("e" * 32, "[DISCUSS] Release 7.0 planning", 0, "")
    match = sip_steward.match_email(email, ISSUES, lambda e, c: 34384)
    assert match.issue is None
    assert match.candidates == []


CATEGORY_IDS = {
    slug: f"DIC_{slug}"
    for slug in (STAGE_01, STAGE_02, STAGE_03, STAGE_04, STAGE_05, STAGE_06, STAGE_0X)
}


class FakeGitHub:
    """A GraphQL client that answers reads from canned data and records writes."""

    repo = "apache/superset"

    def __init__(self, comments: Any = None, current: Any = None) -> None:
        self.comments = comments or []
        # discussion number -> (closed, category slug[, title]) as GitHub has it
        # now; a missing title reads as an unnumbered one
        self.current = current or {}
        self.writes: list[tuple[str, dict[str, Any]]] = []

    def graphql(self, query: str, variables: Optional[dict[str, Any]] = None) -> Any:
        variables = variables or {}
        if query.lstrip().startswith("mutation"):
            name = query.split("{", 2)[1].split("(")[0].strip()
            self.writes.append((name, variables.get("input", variables)))
            return {}
        if "comments(" in query:
            return {
                "repository": {
                    "discussion": {
                        "comments": {
                            "nodes": self.comments,
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                        }
                    }
                }
            }
        if "discussion(number: $number) { closed" in query:
            closed, slug, *title = self.current[variables["number"]]
            return {
                "repository": {
                    "discussion": {
                        "closed": closed,
                        "category": {"slug": slug},
                        "title": title[0] if title else "[SIP] Unnumbered",
                    }
                }
            }
        raise AssertionError(f"unexpected query: {query}")

    def names(self) -> list[str]:
        return [name for name, _ in self.writes]


class FakeModel:
    def __init__(self, outcome: Optional[str]) -> None:
        self.outcome = outcome

    def pick_issue(self, email: Any, candidates: Any) -> Optional[int]:
        return None

    def vote_outcome(self, email: Any) -> Optional[str]:
        return self.outcome


SIP_TITLE = "[SIP-240] Dynamically selecting max values for gauges"
VOTE = Email(
    "v" * 32, "[VOTE] SIP-240 Dynamically selecting max values for gauges", 0, ""
)


def make_result(thread: str, body: str) -> Any:
    return Email(
        thread,
        "[RESULT][VOTE] SIP-240 Dynamically selecting max values for gauges",
        1,
        body,
    )


def make_steward(model: Any = None, gh: Any = None, live: bool = True) -> Any:
    steward = sip_steward.Steward(
        gh or FakeGitHub(),
        model,
        live,
        {"numbered": "SIP-{number} is numbered.", "voting": "Voting on it."},
    )
    steward.category_ids = dict(CATEGORY_IDS)
    steward.sip_label_id = "LA_sip"
    return steward


def test_result_without_a_vote_thread_is_not_approved() -> None:
    sips = {1: make_issue(1, SIP_TITLE)}
    steward = make_steward(FakeModel("passed"))
    result = make_result("r" * 32, "The vote passed with 3 binding +1 votes.")
    assert steward._collect_evidence(sips, [result]) == {}


def test_passed_result_with_a_vote_is_approved() -> None:
    sips = {1: make_issue(1, SIP_TITLE)}
    steward = make_steward(FakeModel("passed"))
    result = make_result("r" * 32, "The vote passed with 3 binding +1 votes.")
    evidence = steward._collect_evidence(sips, [VOTE, result])
    assert sip_steward.STAGES.index("approved") in evidence[1]


def test_result_needs_the_model_to_agree() -> None:
    sips = {1: make_issue(1, SIP_TITLE)}
    steward = make_steward(FakeModel(None))
    result = make_result("r" * 32, "The vote passed with 3 binding +1 votes.")
    evidence = steward._collect_evidence(sips, [VOTE, result])
    assert sip_steward.STAGES.index("approved") not in evidence.get(1, {})


def test_failed_result_blocks_a_passed_result() -> None:
    sips = {1: make_issue(1, SIP_TITLE)}
    steward = make_steward(FakeModel("passed"))
    failed = make_result("f" * 32, "The vote failed.")
    passed = make_result("p" * 32, "The vote passed with 3 binding +1 votes.")
    evidence = steward._collect_evidence(sips, [VOTE, failed, passed])
    assert sip_steward.STAGES.index("approved") not in evidence.get(1, {})


def test_non_sip_thread_is_ignored() -> None:
    sips = {1: make_issue(1, SIP_TITLE)}
    steward = make_steward(FakeModel("passed"))
    body = "Includes https://github.com/apache/superset/discussions/1"
    other = Email("o" * 32, "[VOTE] Release 5.0 candidate", 0, body)
    assert steward._collect_evidence(sips, [other]) == {}


def legacy_issue(number: int, title: str, state: str = "open") -> Any:
    return sip_steward.LegacyIssue(number=number, title=title, closed=state != "open")


def test_thread_linking_a_legacy_sip_issue_too_is_not_acted_on() -> None:
    # Mid-migration: the VOTE email links both the unconverted SIP issue and a
    # related discussion, so the single discussion link isn't trustworthy.
    sips = {1: make_issue(1, SIP_TITLE, category=STAGE_03)}
    steward = make_steward(FakeModel("passed"))
    steward.legacy_issues = [legacy_issue(77, "[SIP-240] Max values for gauges")]
    vote = Email(
        "w" * 32,
        "[VOTE] SIP-240 Dynamically selecting max values for gauges",
        0,
        "Proposal: https://github.com/apache/superset/issues/77\n"
        "Related: https://github.com/apache/superset/discussions/1",
    )
    assert steward._collect_evidence(sips, [vote]) == {}
    assert any(
        "#77" in line and "not matched" in line for line in steward.report.attention
    )


def test_duplicate_numbers_count_legacy_sip_issues() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    steward.legacy_issues = [legacy_issue(77, "[SIP-240] Old copy", state="closed")]
    steward.number_and_label({1: make_issue(1, SIP_TITLE, category=STAGE_03)})
    assert "SIP-240 is used by more than one SIP: #1, #77" in steward.report.attention


def test_thread_naming_a_legacy_sip_in_its_subject_is_not_acted_on() -> None:
    # The subject names the unconverted SIP-240 issue; the only link is to a
    # related discussion with another number.
    sips = {2: make_issue(2, "[SIP-241] Gauge color ranges", category=STAGE_03)}
    steward = make_steward(FakeModel("passed"))
    steward.legacy_issues = [legacy_issue(77, SIP_TITLE)]
    vote = Email(
        "x" * 32,
        "[VOTE] SIP-240 Dynamically selecting max values for gauges",
        0,
        "Related: https://github.com/apache/superset/discussions/2",
    )
    assert steward._collect_evidence(sips, [vote]) == {}
    assert any("#77" in line for line in steward.report.attention)


def test_result_linking_a_legacy_sip_issue_is_not_approved_via_its_vote() -> None:
    sips = {1: make_issue(1, SIP_TITLE, category=STAGE_04)}
    steward = make_steward(FakeModel("passed"))
    steward.legacy_issues = [legacy_issue(77, "[SIP-240] Max values for gauges")]
    result = make_result(
        "r" * 32,
        "The vote passed with 3 binding +1 votes. "
        "https://github.com/apache/superset/issues/77",
    )
    evidence = steward._collect_evidence(sips, [VOTE, result])
    assert sip_steward.STAGES.index("approved") not in evidence.get(1, {})
    assert any("#77" in line for line in steward.report.attention)


def test_legacy_sip_inventory_is_labeled_proposals_only() -> None:
    steward = make_steward()
    raws = [
        {"number": 77, "title": "[SIP-99C] A task", "closed": False, "labels": {}},
        {
            "number": 78,
            "title": "[SIP-50] A proposal",
            "closed": True,
            "labels": {"nodes": [{"name": "sip"}]},
        },
    ]
    steward.search = lambda query, kind: raws
    # Every SIP-titled issue keeps its number reserved...
    assert steward.issue_titles() == ["[SIP-99C] A task", "[SIP-50] A proposal"]
    # ...but only proposals count as unconverted SIPs.
    assert [i.number for i in steward.legacy_issues] == [78]


def test_no_stage_moves_if_sip_issues_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gh = FakeGitHub(current={1: (False, STAGE_03)})
    steward = make_steward(gh=gh)
    steward.now = 0
    steward.setup = lambda: None
    steward.collect_sips = lambda: {1: make_issue(1, SIP_TITLE, category=STAGE_03)}
    steward.issue_titles = lambda: None
    steward.report_strays = lambda sips: None
    monkeypatch.setattr(sip_steward, "fetch_archive", lambda: [VOTE])
    steward.run()
    assert gh.writes == []
    assert any("no SIP was moved" in line for line in steward.report.attention)


def test_draft_retitled_meanwhile_is_not_numbered() -> None:
    gh = FakeGitHub(current={5: (False, STAGE_02, "[SIP] Y, reworded")})
    steward = make_steward(gh=gh)
    steward.number_and_label({5: make_issue(5, "[SIP] X", category=STAGE_02)})
    assert gh.writes == []


def test_number_taken_by_hand_meanwhile_is_not_reused() -> None:
    # A committer numbered #5 by hand as SIP-1, the number #6 would get next.
    gh = FakeGitHub(current={5: (False, STAGE_02, "[SIP-1] X"), 6: (False, STAGE_02)})
    steward = make_steward(gh=gh)
    sips = {
        5: make_issue(5, "[SIP] X", category=STAGE_02),
        6: make_issue(6, "[SIP] Unnumbered", category=STAGE_02),
    }
    sips[6].labels = set()
    steward.number_and_label(sips)
    # No numbering on a stale count, but labeling carries on.
    assert gh.writes == [
        ("addLabelsToLabelable", {"labelableId": "D_6", "labelIds": ["LA_sip"]})
    ]


@pytest.mark.parametrize(
    "current",
    [
        (False, STAGE_01),  # sent back to draft
        (True, STAGE_02),  # closed
        (False, STAGE_02, "[SIP-300] X"),  # numbered by hand
        (False, STAGE_01, "[SIP] X"),  # sent back, title unchanged
        (True, STAGE_02, "[SIP] X"),  # closed, title unchanged
    ],
)
def test_draft_changed_meanwhile_is_not_numbered(current: tuple[Any, ...]) -> None:
    gh = FakeGitHub(current={5: current})
    steward = make_steward(gh=gh)
    steward.number_and_label({5: make_issue(5, "[SIP] X", category=STAGE_02)})
    assert gh.writes == []


def test_accepted_draft_is_numbered_in_place_and_welcomed() -> None:
    gh = FakeGitHub(current={5: (False, STAGE_02, "[SIP] Proposal for X")})
    steward = make_steward(gh=gh)
    sips = {
        5: make_issue(5, "[SIP] Proposal for X", category=STAGE_02),
        4: make_issue(4, "[SIP-240] Older", state="closed", category=STAGE_06),
    }
    steward.number_and_label(sips)
    assert gh.writes[0] == (
        "updateDiscussion",
        {"discussionId": "D_5", "title": "[SIP-241] Proposal for X"},
    )
    assert gh.names() == ["updateDiscussion", "addDiscussionComment"]
    body = gh.writes[1][1]["body"]
    assert body.startswith("SIP-241 is numbered.")
    assert "<!-- sip-steward:stage=numbered -->" in body
    assert sips[5].title == "[SIP-241] Proposal for X"


def test_stage_01_draft_waits_for_a_committer() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    steward.number_and_label({5: make_issue(5, "[SIP] X", category=STAGE_01)})
    assert gh.writes == []
    assert any("#5" in line for line in steward.report.attention)


def test_numbers_held_by_sip_issues_are_not_reused() -> None:
    gh = FakeGitHub(current={5: (False, STAGE_02, "[SIP] X")})
    steward = make_steward(gh=gh)
    sips = {
        5: make_issue(5, "[SIP] X", category=STAGE_02),
        4: make_issue(4, "[SIP-240] Older", category=STAGE_03),
    }
    steward.number_and_label(sips, ["[SIP-245] Still an issue"])
    assert gh.writes[0][1]["title"] == "[SIP-246] X"


def test_nothing_is_numbered_if_sip_issues_cannot_be_read() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    steward.number_and_label({5: make_issue(5, "[SIP] X", category=STAGE_02)}, None)
    assert gh.writes == []


def test_placeholder_draft_is_not_numbered() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    title = "[SIP] Your Title Here (do not add SIP number)"
    steward.number_and_label({5: make_issue(5, title, category=STAGE_02)})
    assert gh.writes == []


def test_sip_outside_the_stage_categories_is_reported_not_numbered() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    steward.number_and_label({5: make_issue(5, "[SIP] Idea", category="ideas")})
    assert gh.writes == []
    assert any("#5" in line for line in steward.report.attention)


def test_missing_sip_label_is_added() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    steward.number_and_label({7: make_issue(7, SIP_TITLE, labels=set())})
    assert gh.writes == [
        ("addLabelsToLabelable", {"labelableId": "D_7", "labelIds": ["LA_sip"]})
    ]


def test_dry_run_reports_but_writes_nothing() -> None:
    gh = FakeGitHub(current={5: (False, STAGE_02, "[SIP] X")})
    steward = make_steward(gh=gh, live=False)
    steward.number_and_label({5: make_issue(5, "[SIP] X", category=STAGE_02)})
    assert gh.writes == []
    assert any("SIP-1" in line for line in steward.report.actions)
    assert "DRY RUN" in steward.report.render()


def test_vote_moves_the_discussion_to_stage_04_without_labels() -> None:
    gh = FakeGitHub(current={1: (False, STAGE_03)})
    steward = make_steward(gh=gh)
    sip = make_issue(1, SIP_TITLE, category=STAGE_03)
    steward.now = 0
    steward.advance_stages({1: sip}, [VOTE])
    assert gh.writes[0] == (
        "updateDiscussion",
        {"discussionId": "D_1", "categoryId": CATEGORY_IDS[STAGE_04]},
    )
    assert "addLabelsToLabelable" not in gh.names()
    assert "addDiscussionComment" in gh.names()


def test_sip_moved_further_meanwhile_is_not_moved_back() -> None:
    # A committer moved the SIP to Stage 06 after the run read it in Stage 03.
    gh = FakeGitHub(current={1: (False, STAGE_06)})
    steward = make_steward(gh=gh)
    steward.now = 0
    sip = make_issue(1, SIP_TITLE, category=STAGE_03)
    steward.advance_stages({1: sip}, [VOTE])
    assert gh.writes == []
    assert sip.category == STAGE_06


def test_sip_moved_partway_meanwhile_still_moves_forward() -> None:
    gh = FakeGitHub(current={1: (False, STAGE_03)})
    steward = make_steward(gh=gh)
    steward.now = 365 * 86400
    steward.advance_stages({1: make_issue(1, SIP_TITLE, category=STAGE_02)}, [VOTE])
    assert gh.writes == [
        (
            "updateDiscussion",
            {"discussionId": "D_1", "categoryId": CATEGORY_IDS[STAGE_04]},
        )
    ]


def test_stage_01_draft_with_a_matching_thread_stays_put() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    steward.now = 0
    steward._collect_evidence = lambda sips, emails: {1: {1: (VOTE, None)}}
    steward.advance_stages({1: make_issue(1, SIP_TITLE, category=STAGE_01)}, [VOTE])
    assert gh.writes == []
    assert any(
        "#1" in line and "Stage 01 draft" in line for line in steward.report.attention
    )


def test_stage_02_sip_with_a_matching_thread_advances() -> None:
    gh = FakeGitHub(current={1: (False, STAGE_02)})
    steward = make_steward(gh=gh)
    steward.now = 0
    steward._collect_evidence = lambda sips, emails: {1: {1: (VOTE, None)}}
    steward.advance_stages({1: make_issue(1, SIP_TITLE, category=STAGE_02)}, [VOTE])
    assert gh.writes[0] == (
        "updateDiscussion",
        {"discussionId": "D_1", "categoryId": CATEGORY_IDS[STAGE_04]},
    )


def test_unnumbered_stage_02_sip_waits_for_its_number() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    steward.now = 0
    steward._collect_evidence = lambda sips, emails: {1: {1: (VOTE, None)}}
    title = "[SIP] Dynamically selecting max values for gauges"
    steward.advance_stages({1: make_issue(1, title, category=STAGE_02)}, [VOTE])
    assert gh.writes == []
    assert any("no SIP number yet" in line for line in steward.report.attention)


def test_comment_is_not_repeated() -> None:
    marker = "<!-- sip-steward:stage=voting -->"
    gh = FakeGitHub(
        comments=[{"body": marker, "author": {"login": "github-actions"}}],
        current={1: (False, STAGE_03)},
    )
    steward = make_steward(gh=gh)
    steward.now = 0
    steward.advance_stages({1: make_issue(1, SIP_TITLE, category=STAGE_03)}, [VOTE])
    assert gh.names() == ["updateDiscussion"]


def test_approved_sip_moves_to_stage_05_and_stays_open() -> None:
    gh = FakeGitHub(current={1: (False, STAGE_04)})
    steward = make_steward(gh=gh)
    result = make_result("r" * 32, "passed")
    steward._collect_evidence = lambda sips, emails: {1: {2: (result, VOTE)}}
    steward.advance_stages({1: make_issue(1, SIP_TITLE, category=STAGE_04)}, [])
    assert gh.writes[0] == (
        "updateDiscussion",
        {"discussionId": "D_1", "categoryId": CATEGORY_IDS[STAGE_05]},
    )
    assert "closeDiscussion" not in gh.names()


def test_missing_stage_comment_is_retried_without_moving_again() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    steward.now = 0
    steward.advance_stages({1: make_issue(1, SIP_TITLE, category=STAGE_04)}, [VOTE])
    assert gh.names() == ["addDiscussionComment"]


def test_old_threads_move_quietly() -> None:
    gh = FakeGitHub(current={1: (False, STAGE_03)})
    steward = make_steward(gh=gh)
    steward.now = 365 * 86400
    steward.advance_stages({1: make_issue(1, SIP_TITLE, category=STAGE_03)}, [VOTE])
    assert gh.names() == ["updateDiscussion"]


def test_stages_never_move_backward() -> None:
    gh = FakeGitHub()
    steward = make_steward(gh=gh)
    steward.now = 365 * 86400  # old thread, so no comment retry either
    for category in (STAGE_04, STAGE_05, STAGE_06, STAGE_0X):
        steward.advance_stages({1: make_issue(1, SIP_TITLE, category=category)}, [VOTE])
    assert gh.writes == []


def test_finished_sips_are_closed_with_the_right_reason() -> None:
    gh = FakeGitHub(current={1: (False, STAGE_06), 2: (False, STAGE_0X)})
    steward = make_steward(gh=gh)
    steward.close_finished(
        {
            1: make_issue(1, "[SIP-1] Done", category=STAGE_06),
            2: make_issue(2, "[SIP-2] Dropped", category=STAGE_0X),
            3: make_issue(3, "[SIP-3] Old", state="closed", category=STAGE_06),
            4: make_issue(4, "[SIP-4] Going", category=STAGE_05),
        }
    )
    assert gh.writes == [
        ("closeDiscussion", {"discussionId": "D_1", "reason": "RESOLVED"}),
        ("closeDiscussion", {"discussionId": "D_2", "reason": "OUTDATED"}),
    ]


def test_sip_moved_back_meanwhile_is_not_closed() -> None:
    gh = FakeGitHub(current={2: (False, STAGE_05)})
    steward = make_steward(gh=gh)
    steward.close_finished({2: make_issue(2, "[SIP-2] Back", category=STAGE_0X)})
    assert gh.writes == []


def test_report_has_no_project_board_section() -> None:
    assert "board" not in make_steward().report.render().lower()
