#!/usr/bin/env python3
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
Keep SIP (Superset Improvement Proposal) discussions in step with the dev@ list.

Since SIP-248, SIPs are GitHub Discussions, and their stage is the discussion
category in the "SIPs" section (Stage 01: Draft SIPs through Stage 06:
Completed, plus Stage 0X: Discarded). Run by
``.github/workflows/sip-steward.yml``, each run:

1. Adds the ``sip`` label to any open SIP-titled discussion missing it, and
   numbers ``[SIP] ...`` drafts that a committer accepted by moving them to
   Stage 02 with the next free SIP number (counting SIP issues too). Drafts
   still in Stage 01 are listed for committers.
2. Reads ``[DISCUSS]``, ``[VOTE]`` and ``[RESULT][VOTE]`` threads from the
   dev@ archive (lists.apache.org), matches each one to its SIP discussion,
   and moves the discussion forward to Stage 03 (In [DISCUSS]), Stage 04
   (In [VOTE]) or Stage 05 (Approved and In-Progress). Stages only ever move
   forward, and each move posts a stock comment.
3. Closes open discussions that a human moved to Stage 06 (as resolved) or
   Stage 0X (as outdated).
4. Writes a report of everything it did (or would do, in dry-run mode) and of
   everything that needs a human: duplicate numbers, threads it could not
   match confidently, failed votes, SIPs outside the stage categories, and
   SIP issues still waiting to be converted to discussions.

Matching a thread to a SIP is deterministic where possible: a link to the
discussion (or the issue it was converted from) in the email, or the SIP
number in the subject together with a similar title. Only threads with a
single weak signal go to a language model (Apache LLMAO), whose answer is used
only when it is confident and the evidence it quotes appears verbatim in the
email. Anything uncertain is reported, never acted on.

Environment:
  GITHUB_TOKEN        token with discussions:write (read-only is enough in dry-run)
  GITHUB_REPOSITORY   owner/repo (default apache/superset)
  SIP_STEWARD_LIVE    "true" to make changes; anything else is a dry run
  LLMAO_KEY           Apache LLMAO key; without it, ambiguous cases are skipped
  LLMAO_MODEL         model name (default gemma4-26b)
  GITHUB_STEP_SUMMARY when set, the report is appended to it
"""

from __future__ import annotations

import json  # noqa: TID251 - standalone script, stdlib only
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

GITHUB_API = "https://api.github.com"
PONYMAIL_API = "https://lists.apache.org/api"
LIST_NAME = "dev"
LIST_DOMAIN = "superset.apache.org"
LLMAO_URL = "https://llm.apache.org"
DEFAULT_MODEL = "gemma4-26b"
SIP0_URL = "https://github.com/apache/superset/issues/5602"
COMMENTS_PATH = (
    Path(__file__).resolve().parents[1] / ".github" / "sip-steward" / ("comments.md")
)

#: How far back to read the dev@ archive.
ARCHIVE_MONTHS = 24
#: A stage change triggered by an email older than this is labeled silently;
#: commenting on long-settled threads would only add noise on the first run.
COMMENT_WINDOW_DAYS = 14
#: Title similarity that, together with a matching SIP number, is a match.
STRONG_SIMILARITY = 0.5
#: Minimum similarity for an issue to be offered to the model as a candidate.
CANDIDATE_SIMILARITY = 0.3

SIP_LABEL = "sip"
MAX_NUMBER_GAP = 1000
STAGES = ["in-discussion", "voting", "approved"]
#: Discussion category slugs of the SIPs section, by stage.
DRAFT_CATEGORY = "stage-01-draft-sips"
NUMBERED_CATEGORY = "stage-02-accepted-numbered-pre-discussion"
STAGE_CATEGORIES = {
    "in-discussion": "stage-03-in-discuss",
    "voting": "stage-04-in-vote",
    "approved": "stage-05-approved-and-in-progress",
}
COMPLETED_CATEGORY = "stage-06-completed"
DISCARDED_CATEGORY = "stage-0x-discarded"
#: Open discussions in these categories are closed with this reason.
CLOSE_REASONS = {COMPLETED_CATEGORY: "RESOLVED", DISCARDED_CATEGORY: "OUTDATED"}
SIP_CATEGORIES = {
    DRAFT_CATEGORY,
    NUMBERED_CATEGORY,
    *STAGE_CATEGORIES.values(),
    *CLOSE_REASONS,
}
BOT_LOGINS = {"github-actions", "github-actions[bot]"}
COMMENT_MARKER = "<!-- sip-steward:stage={stage} -->"

TITLE_RE = re.compile(
    r"^\s*\[\s*SIP(?:[-\s]*(?P<num>\d+)(?P<suffix>v\d+|[a-z])?|[-\s]*[X#?]+)?\s*\]\s*",
    re.IGNORECASE,
)
SUBJECT_SIP_RE = re.compile(r"\bSIP[-\s]?(\d+)(v\d+|[a-z])?\b", re.IGNORECASE)
REPLY_RE = re.compile(r"^\s*(re|aw|fwd?|sv)\s*:", re.IGNORECASE)
#: Converted issues keep their number, so an old issue link still names the SIP.
ISSUE_URL_RE = re.compile(
    r"github\.com/apache/(?:incubator-)?superset/(?:issues|discussions)/(\d+)",
    re.IGNORECASE,
)
THREAD_URL_RE = re.compile(
    r"lists\.apache\.org/thread(?:\.html)?/([a-z0-9]{20,})", re.IGNORECASE
)
PASSED_RE = re.compile(
    r"\b(?:passed|passes|is (?:officially )?(?:accepted|approved))\b", re.IGNORECASE
)
FAILED_RE = re.compile(
    r"\b(?:failed|fails|did not pass|does not pass|has not passed|not passed|"
    r"is rejected|has been rejected)\b",
    re.IGNORECASE,
)
STOPWORDS = {
    "a", "an", "and", "the", "for", "to", "of", "in", "on", "with", "by", "from",
    "into", "as", "at", "or", "proposal", "sip", "superset", "add", "adding",
    "support", "new", "discuss", "vote", "result", "re", "via", "be", "is",
}  # fmt: skip


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------


@dataclass
class Discussion:
    id: str  # GraphQL node id
    number: int
    title: str
    closed: bool
    category: str  # category slug
    labels: set[str]
    body: str
    created_at: str
    url: str

    @property
    def is_open(self) -> bool:
        return not self.closed


@dataclass
class LegacyIssue:
    """A SIP still filed as an issue (not yet converted to a discussion)."""

    number: int
    title: str
    closed: bool

    @property
    def is_open(self) -> bool:
        return not self.closed


@dataclass
class Email:
    id: str
    subject: str
    epoch: int
    body: str = ""

    @property
    def url(self) -> str:
        return f"https://lists.apache.org/thread/{self.id}"


@dataclass
class Match:
    issue: Optional[int]
    how: str  # "issue link", "number+title", "model", or a reason it failed
    candidates: list[int] = field(default_factory=list)


@dataclass
class Report:
    live: bool
    actions: list[str] = field(default_factory=list)
    attention: list[str] = field(default_factory=list)
    matched: list[str] = field(default_factory=list)

    def render(self) -> str:
        mode = "LIVE" if self.live else "DRY RUN (no changes made)"
        verb = "Actions taken" if self.live else "Actions that would be taken"
        out = [f"# SIP steward report: {mode}", ""]
        for heading, items in (
            (verb, self.actions),
            ("Needs a human", self.attention),
            ("Thread matches", self.matched),
        ):
            out.append(f"## {heading}")
            out.extend([f"- {item}" for item in items] or ["- none"])
            out.append("")
        return "\n".join(out)


# --------------------------------------------------------------------------
# Pure helpers (unit tested)
# --------------------------------------------------------------------------


def parse_title(title: str) -> tuple[bool, Optional[str]]:
    """Return (is_sip_title, number key such as "180", "116v2" or "99c", or None)."""
    match = TITLE_RE.match(title)
    if not match:
        return False, None
    if match.group("num"):
        return True, f"{int(match.group('num'))}{(match.group('suffix') or '').lower()}"
    return True, None


def strip_title(title: str) -> str:
    """Drop the ``[SIP-N]`` prefix and any leading "Proposal for"."""
    title = TITLE_RE.sub("", title)
    return re.sub(r"^\s*proposal\s+(?:for|to)\s+", "", title, flags=re.I).strip()


def is_placeholder_title(title: str) -> bool:
    return "your title here" in title.lower()


def numbered_title(title: str, number: int) -> str:
    return f"[SIP-{number}] {TITLE_RE.sub('', title).strip()}"[:256]


def max_sip_number(titles: Iterable[str]) -> int:
    """Highest SIP number in use, ignoring implausible outliers.

    Anyone can open an issue titled ``[SIP-99999]``; a number more than
    ``MAX_NUMBER_GAP`` above the next one down is not used to number new SIPs.
    """
    numbers = []
    for title in titles:
        _, key = parse_title(title)
        if key:
            numbers.append(int(re.match(r"\d+", key).group()))  # type: ignore[union-attr]
    numbers.sort()
    for i in range(1, len(numbers)):
        if numbers[i] - numbers[i - 1] > MAX_NUMBER_GAP:
            return numbers[i - 1]
    return numbers[-1] if numbers else 0


def duplicate_numbers(
    issues: Iterable[Discussion | LegacyIssue],
) -> dict[str, list[int]]:
    """Number keys used by more than one SIP, where at least one is open."""
    by_key: dict[str, list[Discussion | LegacyIssue]] = {}
    for issue in issues:
        _, key = parse_title(issue.title)
        if key:
            by_key.setdefault(key, []).append(issue)
    return {
        key: sorted(i.number for i in group)
        for key, group in by_key.items()
        if len(group) > 1 and any(i.is_open for i in group)
    }


def classify_subject(subject: str) -> tuple[Optional[str], bool, Optional[str], str]:
    """Return (kind, is_reply, SIP number key, core title) for an email subject.

    ``kind`` is "RESULT", "VOTE", "DISCUSS" or None.
    """
    is_reply = bool(REPLY_RE.match(subject))
    upper = subject.upper()
    if "[RESULT" in upper or "RESULT]" in upper:
        kind: Optional[str] = "RESULT"
    elif "[VOTE" in upper or "VOTE]" in upper:
        kind = "VOTE"
    elif "[DISCUSS" in upper or "DISCUSS]" in upper:
        kind = "DISCUSS"
    else:
        kind = None
    sip = SUBJECT_SIP_RE.search(subject)
    key = f"{int(sip.group(1))}{(sip.group(2) or '').lower()}" if sip else None
    core = subject
    while REPLY_RE.match(core):
        core = REPLY_RE.sub("", core, count=1)
    core = re.sub(r"\[[^\]]*\]", " ", core)
    core = SUBJECT_SIP_RE.sub(" ", core)
    core = re.sub(r"^[\s:,\-]+", "", core).strip()
    core = re.sub(r"^\s*proposal\s+(?:for|to)\s+", "", core, flags=re.I)
    return kind, is_reply, key, core.strip()


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w.rstrip("s") for w in words if w not in STOPWORDS and len(w) > 1}


def similarity(a: str, b: str) -> float:
    """Overlap of meaningful words, relative to the shorter title."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def evidence_ok(evidence: Any, source: str) -> bool:
    """A model's evidence must be a real quote from the source text."""
    return (
        isinstance(evidence, str)
        and len(evidence.strip()) >= 12
        and normalize_ws(evidence) in normalize_ws(source)
    )


def result_regex(body: str) -> Optional[str]:
    """Return "passed" or "failed" if the result email says so plainly."""
    first_part = "\n".join(
        line for line in body.splitlines() if not line.lstrip().startswith(">")
    )  # ignore quoted text
    failed = FAILED_RE.search(first_part)
    passed = PASSED_RE.search(first_part)
    if passed and not failed:
        return "passed"
    if failed and not passed:
        return "failed"
    return None


def current_stage(category: str) -> int:
    """Index in ``STAGES`` of a discussion's category.

    -1 before Stage 03 (or outside the SIPs section); past the last index for
    completed and discarded SIPs, which the steward never moves.
    """
    for i, stage in enumerate(STAGES):
        if STAGE_CATEGORIES[stage] == category:
            return i
    return len(STAGES) if category in CLOSE_REASONS else -1


def parse_comments(text: str) -> dict[str, str]:
    """Split the stock comments file on ``<!-- STAGE name -->`` markers."""
    parts = re.split(r"^<!--\s*STAGE\s+([\w-]+)\s*-->\s*$", text, flags=re.M)
    return {parts[i]: parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}


def render_comment(template: str, values: dict[str, Optional[str]]) -> str:
    """Fill placeholders; a link whose URL is unknown becomes plain text."""

    def link(match: re.Match[str]) -> str:
        value = values.get(match.group(2))
        return f"[{match.group(1)}]({value})" if value else match.group(1)

    text = re.sub(r"\[([^\]]+)\]\(\{(\w+)\}\)", link, template)
    return re.sub(
        r"\{(\w+)\}", lambda m: str(values.get(m.group(1)) or m.group(0)), text
    )


def legacy_link_match(
    email: Email, issues: dict[int, Discussion], legacy: Iterable[LegacyIssue]
) -> Optional[Match]:
    """An unmatched result if the email is about a SIP that is still an issue.

    Mid-migration, a thread that links or names (by number and title) an
    unconverted SIP issue may be about that issue rather than a discussion it
    also links, so it isn't matched.
    """
    _, _, key, core = classify_subject(email.subject)
    links = {int(n) for n in ISSUE_URL_RE.findall(email.body)}
    named = {
        i.number
        for i in legacy
        if key
        and parse_title(i.title)[1] == key
        and similarity(core, strip_title(i.title)) >= STRONG_SIMILARITY
    }
    legacy_hit = sorted(((links & {i.number for i in legacy}) | named) - set(issues))
    if not legacy_hit:
        return None
    refs = ", ".join(f"#{n}" for n in legacy_hit)
    return Match(
        None,
        f"about SIP issue {refs}, not yet a discussion",
        sorted((links & set(issues)) | set(legacy_hit)),
    )


def match_email(
    email: Email,
    issues: dict[int, Discussion],
    ask_model: Optional[Callable[[Email, list[Discussion]], Optional[int]]],
) -> Match:
    """Find the SIP discussion a DISCUSS/VOTE/RESULT email is about."""
    _, _, key, core = classify_subject(email.subject)
    linked = sorted({int(n) for n in ISSUE_URL_RE.findall(email.body)} & set(issues))
    by_number = [n for n, i in issues.items() if key and parse_title(i.title)[1] == key]
    sims = {n: similarity(core, strip_title(i.title)) for n, i in issues.items()}

    def via_model(candidates: list[int], reason: str) -> Match:
        candidates = sorted(set(candidates))
        if not ask_model:
            return Match(None, f"{reason}; no model configured", candidates)
        chosen = ask_model(email, [issues[n] for n in candidates])
        if chosen in candidates:
            return Match(chosen, "model", candidates)
        return Match(None, f"{reason}; model not confident", candidates)

    if len(linked) == 1:
        target = linked[0]
        conflicting = [
            n for n in by_number if n != target and sims[n] >= STRONG_SIMILARITY
        ]
        target_strong = target in by_number and sims[target] >= STRONG_SIMILARITY
        if conflicting and not target_strong:
            return via_model([target, *conflicting], "issue link and subject disagree")
        return Match(target, "issue link", [target])
    if len(linked) > 1:
        strong_linked = [
            n for n in linked if n in by_number and sims[n] >= STRONG_SIMILARITY
        ]
        if len(strong_linked) == 1:
            return Match(strong_linked[0], "issue link+number+title", strong_linked)
        return via_model(linked, "links to several SIP issues")

    strong = [n for n in by_number if sims[n] >= STRONG_SIMILARITY]
    if len(strong) == 1:
        return Match(strong[0], "number+title", strong)

    similar = sorted(
        (n for n, s in sims.items() if s >= CANDIDATE_SIMILARITY),
        key=lambda n: -sims[n],
    )[:3]
    candidates = sorted(set(by_number) | set(similar))
    if not candidates:
        return Match(None, "no candidate issue", [])
    return via_model(candidates, "only weak signals")


# --------------------------------------------------------------------------
# I/O
# --------------------------------------------------------------------------


def _http(
    method: str,
    url: str,
    headers: dict[str, str],
    data: Optional[dict[str, Any]] = None,
    retries: int = 3,
) -> tuple[Any, dict[str, str]]:
    payload = json.dumps(data).encode() if data is not None else None
    for attempt in range(retries):
        req = urllib.request.Request(  # noqa: S310 - fixed https URLs only
            url, data=payload, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
                raw = resp.read()
                return (json.loads(raw) if raw else None), dict(resp.headers)
        except urllib.error.HTTPError as ex:
            if ex.code in (502, 503, 504) and attempt < retries - 1:
                time.sleep(2**attempt)
                continue
            raise
        except urllib.error.URLError:
            if attempt < retries - 1:
                time.sleep(2**attempt)
                continue
            raise
    raise RuntimeError("unreachable")


DISCUSSION_FIELDS = """
id number title closed body createdAt url
category { slug }
labels(first: 20) { nodes { name } }
"""
PAGE_INFO = "pageInfo { hasNextPage endCursor }"


class GitHub:
    """A small GraphQL client; the steward only reads and writes discussions."""

    def __init__(self, token: str, repo: str) -> None:
        self.repo = repo
        self.headers = {
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "superset-sip-steward",
        }
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def graphql(self, query: str, variables: Optional[dict[str, Any]] = None) -> Any:
        body, _ = _http(
            "POST",
            f"{GITHUB_API}/graphql",
            self.headers,
            {"query": query, "variables": variables or {}},
        )
        if not isinstance(body, dict) or body.get("errors"):
            raise RuntimeError(f"GraphQL error: {(body or {}).get('errors')}")
        return body["data"]


def paginate(
    gh: GitHub, query: str, variables: dict[str, Any], path: list[str]
) -> list[Any]:
    """Follow ``after`` cursors on the connection found at ``path``."""
    out: list[Any] = []
    after: Optional[str] = None
    while True:
        data = gh.graphql(query, {**variables, "after": after})
        for key in path:
            data = data[key]
        out.extend(node for node in data["nodes"] if node)
        if not data["pageInfo"]["hasNextPage"]:
            return out
        after = data["pageInfo"]["endCursor"]


def to_discussion(raw: dict[str, Any]) -> Discussion:
    return Discussion(
        id=raw["id"],
        number=raw["number"],
        title=raw["title"],
        closed=bool(raw["closed"]),
        category=(raw.get("category") or {}).get("slug", ""),
        labels={label["name"] for label in (raw.get("labels") or {}).get("nodes", [])},
        body=raw.get("body") or "",
        created_at=raw["createdAt"],
        url=raw["url"],
    )


def fetch_archive() -> list[Email]:
    """Non-reply DISCUSS/VOTE/RESULT emails from dev@ that name or link a SIP."""
    url = (
        f"{PONYMAIL_API}/stats.lua?list={LIST_NAME}&domain={LIST_DOMAIN}"
        f"&d=lte={ARCHIVE_MONTHS}M&q=SIP"
    )
    body, _ = _http("GET", url, {"User-Agent": "superset-sip-steward"})
    candidates = []
    for raw in body.get("emails", []):
        subject = raw.get("subject", "")
        kind, is_reply, _, _ = classify_subject(subject)
        if kind and not is_reply:
            candidates.append(Email(raw["id"], subject, int(raw["epoch"])))
    emails = []
    for email in candidates:
        detail, _ = _http(
            "GET",
            f"{PONYMAIL_API}/email.lua?id={email.id}",
            {"User-Agent": "superset-sip-steward"},
        )
        email.body = (detail or {}).get("body", "") or ""
        # Some SIP threads never say SIP in the subject but link their issue.
        if "SIP" in email.subject.upper() or ISSUE_URL_RE.search(email.body):
            emails.append(email)
    return sorted(emails, key=lambda e: e.epoch)


class Model:
    """Apache LLMAO, through its Anthropic-compatible messages endpoint."""

    def __init__(self, key: str, model: str) -> None:
        self.key = key
        self.model = model

    def ask(self, system: str, prompt: str) -> Optional[dict[str, Any]]:
        try:
            body, _ = _http(
                "POST",
                f"{LLMAO_URL}/v1/messages",
                {
                    "Authorization": f"Bearer {self.key}",
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                    "User-Agent": "superset-sip-steward",
                },
                {
                    "model": self.model,
                    "max_tokens": 400,
                    "temperature": 0,
                    "system": system,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            text = "".join(
                block.get("text", "")
                for block in body.get("content", [])
                if block.get("type") == "text"
            )
            found = re.search(r"\{.*\}", text, re.S)
            return json.loads(found.group()) if found else None
        except Exception as ex:  # noqa: BLE001 - any failure means "not confident"
            print(f"::warning::LLMAO request failed: {ex}", file=sys.stderr)
            return None

    def pick_issue(self, email: Email, candidates: list[Discussion]) -> Optional[int]:
        listing = "\n\n".join(
            f"SIP #{i.number}: {i.title}\n{i.body[:600]}" for i in candidates
        )
        answer = self.ask(
            "You match Apache Superset mailing list threads to the GitHub "
            "discussion of the Superset Improvement Proposal (SIP) they "
            "discuss. SIP numbers were sometimes reused or changed, so judge "
            "by the proposal's content, not the number alone. Answer with "
            "JSON only: "
            '{"issue": <number or null>, "confidence": "high"|"medium"|"low", '
            '"evidence": "<an exact quote from the EMAIL BODY that identifies the '
            'proposal>"}. Use null unless one SIP is clearly the same proposal.',
            f"EMAIL SUBJECT: {email.subject}\n\nEMAIL BODY:\n{email.body[:3000]}"
            f"\n\nCANDIDATE SIPS:\n{listing}",
        )
        if not answer or answer.get("confidence") != "high":
            return None
        if not evidence_ok(answer.get("evidence"), email.body):
            return None
        number = answer.get("issue")
        return number if isinstance(number, int) else None

    def vote_outcome(self, email: Email) -> Optional[str]:
        answer = self.ask(
            "You read the result email of an Apache project vote. Answer with "
            'JSON only: {"outcome": "passed"|"failed"|"unclear", "evidence": '
            '"<an exact quote from the email stating the outcome>"}.',
            f"SUBJECT: {email.subject}\n\nBODY:\n{email.body[:3000]}",
        )
        if not answer or not evidence_ok(answer.get("evidence"), email.body):
            return None
        outcome = answer.get("outcome")
        return outcome if outcome in ("passed", "failed") else None


# --------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------


SETUP_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    label(name: "sip") { id }
    discussionCategories(first: 50) { nodes { id slug } }
  }
}
"""
CATEGORY_QUERY = f"""
query($owner: String!, $name: String!, $category: ID!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    discussions(first: 100, after: $after, categoryId: $category) {{
      {PAGE_INFO} nodes {{ {DISCUSSION_FIELDS} }}
    }}
  }}
}}
"""
SEARCH_QUERY = f"""
query($q: String!, $type: SearchType!, $after: String) {{
  search(query: $q, type: $type, first: 100, after: $after) {{
    {PAGE_INFO}
    nodes {{
      ... on Discussion {{ {DISCUSSION_FIELDS} }}
      ... on Issue {{
        number title url closed labels(first: 20) {{ nodes {{ name }} }}
      }}
    }}
  }}
}}
"""
COMMENTS_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    discussion(number: $number) {{
      comments(first: 100, after: $after) {{
        {PAGE_INFO} nodes {{ body author {{ login }} }}
      }}
    }}
  }}
}}
"""
REFRESH_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    discussion(number: $number) { closed category { slug } title }
  }
}
"""
UPDATE_MUTATION = """
mutation($input: UpdateDiscussionInput!) {
  updateDiscussion(input: $input) { discussion { id } }
}
"""
COMMENT_MUTATION = """
mutation($input: AddDiscussionCommentInput!) {
  addDiscussionComment(input: $input) { comment { id } }
}
"""
LABEL_MUTATION = """
mutation($input: AddLabelsToLabelableInput!) {
  addLabelsToLabelable(input: $input) { clientMutationId }
}
"""
CLOSE_MUTATION = """
mutation($input: CloseDiscussionInput!) {
  closeDiscussion(input: $input) { discussion { id } }
}
"""


class Steward:
    def __init__(
        self, gh: GitHub, model: Optional[Model], live: bool, comments: dict[str, str]
    ) -> None:
        self.gh = gh
        self.model = model
        self.live = live
        self.comments = comments
        self.report = Report(live=live)
        self.now = time.time()
        # VOTE thread ids that some RESULT email reported as failed.
        self.failed_votes: set[str] = set()
        # Filled in by setup(): category slug -> node id, and the sip label id.
        self.category_ids: dict[str, str] = {}
        self.sip_label_id: Optional[str] = None
        # SIPs still filed as issues; filled in by issue_titles().
        self.legacy_issues: list[LegacyIssue] = []

    # -- GitHub access ------------------------------------------------------

    def _repo_vars(self) -> dict[str, Any]:
        owner, name = self.gh.repo.split("/", 1)
        return {"owner": owner, "name": name}

    def _write(self, mutation: str, data: dict[str, Any]) -> None:
        """Run a mutation, only in live mode."""
        if self.live:
            self.gh.graphql(mutation, {"input": data})

    def setup(self) -> None:
        data = self.gh.graphql(SETUP_QUERY, self._repo_vars())["repository"]
        self.category_ids = {
            node["slug"]: node["id"] for node in data["discussionCategories"]["nodes"]
        }
        self.sip_label_id = (data.get("label") or {}).get("id")
        if missing := sorted(SIP_CATEGORIES - set(self.category_ids)):
            raise RuntimeError(f"missing SIP discussion categories: {missing}")
        if not self.sip_label_id:
            self.report.attention.append(
                f"the `{SIP_LABEL}` label doesn't exist, so none was added"
            )

    def search(self, query: str, kind: str) -> list[dict[str, Any]]:
        return paginate(
            self.gh,
            SEARCH_QUERY,
            {"q": f"repo:{self.gh.repo} {query}", "type": kind},
            ["search"],
        )

    def has_marker(self, sip: Discussion, stage: str) -> bool:
        marker = COMMENT_MARKER.format(stage=stage)
        comments = paginate(
            self.gh,
            COMMENTS_QUERY,
            {**self._repo_vars(), "number": sip.number},
            ["repository", "discussion", "comments"],
        )
        return any(
            marker in (c.get("body") or "")
            and (c.get("author") or {}).get("login") in BOT_LOGINS
            for c in comments
        )

    def comment(
        self, sip: Discussion, stage: str, values: dict[str, Optional[str]]
    ) -> None:
        template = self.comments.get(stage)
        if not template or self.has_marker(sip, stage):
            return
        body = (
            render_comment(template, values)
            + "\n\n"
            + COMMENT_MARKER.format(stage=stage)
        )
        self.report.actions.append(f"#{sip.number}: post the `{stage}` comment")
        self._write(COMMENT_MUTATION, {"discussionId": sip.id, "body": body})

    def move_to(self, sip: Discussion, category: str) -> None:
        """Move a discussion to another category."""
        self._write(
            UPDATE_MUTATION,
            {"discussionId": sip.id, "categoryId": self.category_ids[category]},
        )
        sip.category = category

    # -- Steps --------------------------------------------------------------

    def collect_sips(self) -> dict[int, Discussion]:
        """Every SIP-titled discussion: the stage categories, plus any strays."""
        found: dict[int, Discussion] = {}
        for slug in sorted(SIP_CATEGORIES):
            for raw in paginate(
                self.gh,
                CATEGORY_QUERY,
                {**self._repo_vars(), "category": self.category_ids[slug]},
                ["repository", "discussions"],
            ):
                found[raw["number"]] = to_discussion(raw)
        for query in (f"label:{SIP_LABEL}", "in:title SIP"):
            for raw in self.search(query, "DISCUSSION"):
                if "id" in raw:
                    found.setdefault(raw["number"], to_discussion(raw))
        for sip in found.values():
            if sip.category in SIP_CATEGORIES and not parse_title(sip.title)[0]:
                if sip.is_open:
                    self.report.attention.append(
                        f"#{sip.number} is in a SIP category but isn't titled "
                        f"`[SIP] ...` or `[SIP-N] ...`: {sip.title}"
                    )
        return {n: d for n, d in found.items() if parse_title(d.title)[0]}

    def issue_titles(self) -> Optional[list[str]]:
        """Titles of SIP issues, open or closed, so their numbers stay taken.

        None if the search fails, in which case nothing gets numbered.
        """
        try:
            raws = self.search("is:issue in:title SIP", "ISSUE")
        except (RuntimeError, urllib.error.URLError) as ex:
            self.report.attention.append(
                f"couldn't list SIP issues ({ex}), so no SIP was numbered"
            )
            return None
        # Label only, as in report_strays(): SIP-titled issues without it are
        # work items for an approved SIP, not proposals.
        self.legacy_issues = [
            LegacyIssue(int(raw["number"]), raw["title"], bool(raw.get("closed")))
            for raw in raws
            if parse_title(raw.get("title", ""))[0]
            and SIP_LABEL
            in {label["name"] for label in (raw.get("labels") or {}).get("nodes", [])}
        ]
        return [raw.get("title", "") for raw in raws]

    def number_and_label(
        self,
        sips: dict[int, Discussion],
        reserved_titles: Optional[Iterable[str]] = (),
    ) -> None:
        """Label SIPs, and number the ones a committer accepted into Stage 02.

        ``reserved_titles`` are other titles whose SIP numbers are taken (SIP
        issues); None means they couldn't be read, so nothing is numbered.
        """
        titles = [d.title for d in sips.values()] + list(reserved_titles or [])
        next_number = max_sip_number(titles) + 1
        stopped = False
        for sip in sorted(sips.values(), key=lambda d: d.created_at):
            if not sip.is_open:
                continue
            if sip.category not in SIP_CATEGORIES:
                self.report.attention.append(
                    f"#{sip.number} is titled as a SIP but sits in the "
                    f"`{sip.category}` category; move it to a stage category "
                    f"(Stage 01 for a new proposal): {sip.title}"
                )
                continue
            if SIP_LABEL not in sip.labels and self.sip_label_id:
                self.report.actions.append(f"#{sip.number}: add the `sip` label")
                self._write(
                    LABEL_MUTATION,
                    {"labelableId": sip.id, "labelIds": [self.sip_label_id]},
                )
                sip.labels.add(SIP_LABEL)
            _, key = parse_title(sip.title)
            if key or is_placeholder_title(sip.title):
                continue
            if sip.category == DRAFT_CATEGORY:
                # Committers decide whether a draft needs the SIP process, and
                # accept it by moving it to Stage 02; then it gets a number.
                self.report.attention.append(
                    f"#{sip.number} is a draft waiting for a committer to accept "
                    f"it (move it to Stage 02) or point it elsewhere: {sip.title}"
                )
                continue
            if sip.category != NUMBERED_CATEGORY:
                self.report.attention.append(
                    f"#{sip.number} has no SIP number but is already past "
                    f"Stage 02; number it by hand: {sip.title}"
                )
                continue
            # Unknown SIP issue numbers (None) are reported in issue_titles();
            # after a mid-run retitle the numbers may be stale, so stop.
            if reserved_titles is None or stopped:
                continue
            numbered = self._number(sip, next_number)
            stopped = numbered is None
            next_number += bool(numbered)

        self._report_duplicates(sips)

    def _report_duplicates(self, sips: dict[int, Discussion]) -> None:
        """SIP numbers used more than once, across discussions and SIP issues."""
        everything: list[Discussion | LegacyIssue] = [
            *sips.values(),
            *self.legacy_issues,
        ]
        for key, numbers in sorted(duplicate_numbers(everything).items()):
            refs = ", ".join(f"#{n}" for n in numbers)
            self.report.attention.append(
                f"SIP-{key} is used by more than one SIP: {refs}"
            )

    def _number(self, sip: Discussion, number: int) -> Optional[bool]:
        """Give an accepted Stage 02 draft its number, if it's still one.

        True if numbered, False if skipped, None if its title changed during
        the run (possibly numbered by hand), so no more SIPs should be
        numbered on stale numbers.
        """
        # A committer may have sent it back, closed or retitled it since.
        closed, category, current_title = self.refresh(sip)
        if current_title != sip.title:
            self.report.attention.append(
                f"#{sip.number} was retitled during the run; numbering stopped "
                "until the next run"
            )
            return None
        if closed or category != NUMBERED_CATEGORY:
            self.report.attention.append(
                f"#{sip.number} changed during the run; not numbered"
            )
            return False
        title = numbered_title(sip.title, number)
        self.report.actions.append(f"#{sip.number}: retitle to `{title}`")
        self._write(UPDATE_MUTATION, {"discussionId": sip.id, "title": title})
        self.comment(
            sip,
            "numbered",
            {
                "number": str(number),
                "title": strip_title(sip.title),
                "discussion_url": sip.url,
            },
        )
        sip.title = title
        return True

    def search_or_report(self, query: str, kind: str) -> list[dict[str, Any]]:
        """A search for the report only: a failure is noted, not fatal."""
        try:
            return self.search(query, kind)
        except (RuntimeError, urllib.error.URLError) as ex:
            self.report.attention.append(f"search `{query}` failed: {ex}")
            return []

    def report_strays(self, sips: dict[int, Discussion]) -> None:
        """SIP issues waiting for conversion, and SIP-shaped posts without a label."""
        seen: set[int] = set()
        # Label only: SIP-titled issues without it are work items for an
        # approved SIP (such as the `[SIP-99C] ...` tasks), not proposals.
        query = f"is:issue is:open label:{SIP_LABEL}"
        for raw in self.search_or_report(query, "ISSUE"):
            number = int(raw["number"])
            seen.add(number)
            self.report.attention.append(
                f"#{number} is a SIP issue; convert it to a discussion in "
                f"its stage category: {raw['title']}"
            )
        template = (
            'is:open "Rejected Alternatives" "Migration Plan and Compatibility" '
            f"-label:{SIP_LABEL}"
        )
        for kind in ("ISSUE", "DISCUSSION"):
            prefix = "is:issue " if kind == "ISSUE" else ""
            for raw in self.search_or_report(prefix + template, kind):
                number = int(raw["number"])
                if number in sips or number in seen:
                    continue
                self.report.attention.append(
                    f"#{number} looks like a SIP (template sections) but "
                    f"isn't titled `[SIP] ...`: {raw.get('title')}"
                )

    @staticmethod
    def _find_vote(
        result: Email, vote_by_thread: dict[str, tuple[Email, int]]
    ) -> Optional[tuple[Email, int]]:
        """The VOTE thread a RESULT email reports on: linked, or same subject."""
        linked = set(THREAD_URL_RE.findall(result.body))
        for thread_id, vote in vote_by_thread.items():
            if thread_id in linked:
                return vote
        subject = classify_subject(result.subject)[2:]
        for vote in reversed(vote_by_thread.values()):
            if classify_subject(vote[0].subject)[2:] == subject:
                return vote
        return None

    def _vote_passed(
        self, number: int, result: Email, label: str, vote_id: str = ""
    ) -> bool:
        """Approve only when the email says so plainly and the model agrees."""
        outcome = result_regex(result.body)
        confirmed = self.model.vote_outcome(result) if self.model else None
        if outcome == "passed" and confirmed == "passed":
            return True
        if outcome == "failed" or confirmed == "failed":
            self.failed_votes.add(vote_id)
            self.report.attention.append(
                f"#{number}: the vote looks like it failed, per {label}; if so, "
                "move it to Stage 0X"
            )
        else:
            self.report.attention.append(
                f"#{number}: couldn't confirm the outcome of {label}"
            )
        return False

    def advance_stages(self, sips: dict[int, Discussion], emails: list[Email]) -> None:
        evidence = self._collect_evidence(sips, emails)
        for number, stages in sorted(evidence.items()):
            sip = sips[number]
            target = max(stages)
            if not sip.is_open or sip.category not in SIP_CATEGORIES:
                continue
            if sip.category == DRAFT_CATEGORY:
                # Only a committer's move to Stage 02 accepts (and numbers) a
                # draft, so a dev@ thread alone must not skip that step.
                self.report.attention.append(
                    f"#{number} matched a dev@ thread but is still a Stage 01 "
                    "draft; move it to Stage 02 first"
                )
                continue
            if sip.category == NUMBERED_CATEGORY and not parse_title(sip.title)[1]:
                # Numbering happens only in Stage 02; leave it for a later run.
                self.report.attention.append(
                    f"#{number} matched a dev@ thread but has no SIP number yet; "
                    "left in Stage 02"
                )
                continue
            have = current_stage(sip.category)
            if target < have:
                continue  # stages only move forward
            if target > have and not self.still_movable(sip, target):
                continue
            have = current_stage(sip.category)
            # Already there: only post the stage comment if an earlier run
            # moved the SIP but failed before commenting.
            self.move(sip, target, stages, relocate=target > have)

    def refresh(self, sip: Discussion) -> tuple[bool, str, str]:
        """(closed, category slug, title) as GitHub has them now."""
        current = self.gh.graphql(
            REFRESH_QUERY, {**self._repo_vars(), "number": sip.number}
        )["repository"]["discussion"]
        category = (current.get("category") or {}).get("slug", "")
        return bool(current["closed"]), category, current.get("title") or ""

    def still_movable(self, sip: Discussion, target: int) -> bool:
        """Re-read a SIP right before moving it: a human may have moved it since
        the run started, and stages only move forward."""
        closed, category, _ = self.refresh(sip)
        if closed or category == sip.category:
            return not closed
        sip.category = category
        if category not in SIP_CATEGORIES or category == DRAFT_CATEGORY:
            self.report.attention.append(
                f"#{sip.number} moved to `{category}` during the run; left alone"
            )
            return False
        return target >= current_stage(category)

    @staticmethod
    def _unrelated_thread(
        email: Email, number: Optional[int], issues: dict[int, Discussion]
    ) -> bool:
        """A non-SIP thread that merely links a SIP or is not about the match."""
        if "SIP" in email.subject.upper():
            return False
        if number is None:
            return True  # a non-SIP thread that links no SIP
        return (
            similarity(
                classify_subject(email.subject)[3], strip_title(issues[number].title)
            )
            < STRONG_SIMILARITY
        )

    def _drop_failed_approvals(
        self, evidence: dict[int, dict[int, tuple[Email, Optional[Email]]]]
    ) -> None:
        """A vote reported as failed is never approved, whatever RESULT order."""
        approved = STAGES.index("approved")
        for number, stages in list(evidence.items()):
            entry = stages.get(approved)
            if entry and entry[1] and entry[1].id in self.failed_votes:
                self.report.attention.append(
                    f"#{number}: a RESULT reported this vote as failed; not approved"
                )
                del stages[approved]
                if not stages:
                    del evidence[number]

    def _links_legacy_sip(
        self,
        email: Email,
        label: str,
        issues: dict[int, Discussion],
        legacy: list[LegacyIssue],
    ) -> bool:
        """Report a SIP thread that links a SIP still filed as an issue."""
        conflict = legacy_link_match(email, issues, legacy)
        if conflict and "SIP" in email.subject.upper():
            cands = ", ".join(f"#{n}" for n in conflict.candidates)
            self.report.attention.append(
                f"{label}: not matched ({conflict.how}; candidates: {cands})"
            )
        return conflict is not None

    def _stage_for(
        self,
        kind: Optional[str],
        number: int,
        email: Email,
        label: str,
        vote: Optional[tuple[Email, int]],
    ) -> Optional[int]:
        """The stage a matched email is evidence for, or None."""
        if kind != "RESULT":
            return STAGES.index("voting" if kind == "VOTE" else "in-discussion")
        if vote is None:
            self.report.attention.append(
                f"#{number}: {label} has no matching VOTE thread; not approved"
            )
            return None
        if not self._vote_passed(number, email, label, vote[0].id):
            return None
        return STAGES.index("approved")

    def _collect_evidence(
        self, issues: dict[int, Discussion], emails: list[Email]
    ) -> dict[int, dict[int, tuple[Email, Optional[Email]]]]:
        ask = self.model.pick_issue if self.model else None
        # discussion number -> stage index -> (email, vote email for results)
        evidence: dict[int, dict[int, tuple[Email, Optional[Email]]]] = {}
        vote_by_thread: dict[str, tuple[Email, int]] = {}
        legacy = self.legacy_issues

        for email in emails:
            kind = classify_subject(email.subject)[0]
            label = f"`{email.subject}` ({email.url})"
            # Checked before any fallback to a RESULT's vote thread.
            if self._links_legacy_sip(email, label, issues, legacy):
                continue
            vote = self._find_vote(email, vote_by_thread) if kind == "RESULT" else None
            match = match_email(email, issues, ask)
            if vote and match.issue not in (None, vote[1]):
                self.report.attention.append(
                    f"{label}: result matched #{match.issue} but its vote matched "
                    f"#{vote[1]}; skipped"
                )
                continue
            number = (
                match.issue if match.issue is not None else (vote[1] if vote else None)
            )
            how = match.how if match.issue is not None else "its vote thread"
            if self._unrelated_thread(email, number, issues):
                continue  # a non-SIP thread that is not about any SIP
            if number is None:
                cands = ", ".join(f"#{n}" for n in match.candidates) or "none"
                self.report.attention.append(
                    f"{label}: not matched ({match.how}; candidates: {cands})"
                )
                continue
            self.report.matched.append(f"{label} -> #{number} ({how})")
            if kind == "VOTE":
                vote_by_thread[email.id] = (email, number)
            if not issues[number].is_open:
                continue  # nothing left to change on a closed SIP
            stage = self._stage_for(kind, number, email, label, vote)
            if stage is None:
                continue
            evidence.setdefault(number, {})[stage] = (email, vote[0] if vote else None)

        self._drop_failed_approvals(evidence)
        return evidence

    def move(
        self,
        sip: Discussion,
        target: int,
        stages: dict[int, tuple[Email, Optional[Email]]],
        relocate: bool = True,
    ) -> None:
        stage = STAGES[target]
        email, vote = stages[target]
        discuss = stages.get(0, (None, None))[0]
        vote_email = vote or stages.get(1, (None, None))[0]
        category = STAGE_CATEGORIES[stage]
        if relocate:
            self.report.actions.append(f"#{sip.number}: move to `{category}`")
            self.move_to(sip, category)
        values = {
            "number": parse_title(sip.title)[1],
            "title": strip_title(sip.title),
            "discussion_url": sip.url,
            "discuss_url": discuss.url if discuss else None,
            "vote_url": vote_email.url if vote_email else None,
            "result_url": email.url if stage == "approved" else None,
        }
        # Moves triggered by old emails (the first run after a gap, or SIPs
        # converted from issues) go quietly.
        if self.now - email.epoch < COMMENT_WINDOW_DAYS * 86400:
            self.comment(sip, stage, values)

    def close_finished(self, sips: dict[int, Discussion]) -> None:
        """Close open SIPs a human moved to Stage 06 or Stage 0X."""
        for sip in sorted(sips.values(), key=lambda d: d.number):
            reason = CLOSE_REASONS.get(sip.category)
            if not sip.is_open or not reason:
                continue
            # Someone may have moved it back since the run started.
            closed, category, _ = self.refresh(sip)
            if closed or category != sip.category:
                continue
            self.report.actions.append(f"#{sip.number}: close as {reason.lower()}")
            self._write(CLOSE_MUTATION, {"discussionId": sip.id, "reason": reason})
            sip.closed = True

    def run(self) -> str:
        self.setup()
        sips = self.collect_sips()
        issue_titles = self.issue_titles()
        self.number_and_label(sips, issue_titles)
        self.report_strays(sips)
        if issue_titles is None:
            # Without the unconverted SIP issues, a thread about one of them
            # could be matched to a discussion it also links.
            self.report.attention.append(
                "couldn't list SIP issues, so no SIP was moved between stages"
            )
        else:
            self.advance_stages(sips, fetch_archive())
        self.close_finished(sips)
        if not self.model:
            self.report.attention.append(
                "LLMAO_KEY is not set: ambiguous threads and vote results were "
                "skipped rather than checked with the model"
            )
        return self.report.render()


def main() -> int:
    live = os.environ.get("SIP_STEWARD_LIVE", "").strip().lower() == "true"
    gh = GitHub(
        os.environ.get("GITHUB_TOKEN", ""),
        os.environ.get("GITHUB_REPOSITORY", "apache/superset"),
    )
    key = os.environ.get("LLMAO_KEY", "")
    model = Model(key, os.environ.get("LLMAO_MODEL") or DEFAULT_MODEL) if key else None
    comments = parse_comments(COMMENTS_PATH.read_text(encoding="utf-8"))
    steward = Steward(gh, model, live, comments)
    try:
        steward.run()
    finally:
        # A failed write mid-run must not lose the record of earlier moves.
        report = steward.report.render()
        print(report)
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(report + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
