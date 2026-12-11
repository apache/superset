---
title: Architectural Knowledge
---

<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

These pages record rules that hold across module boundaries in the Superset code, and why they matter. They do not repeat what a reader can see in one source file. Contributors and coding agents read the same pages.

## Find a page

- Start from the [principles](./principles/index.md). Each one links the behavior notes and the code that uphold it.
- Browse by area: the [domains](./domains/index.md) index lists each domain, and each domain index says which note to read for a given change.
- Search the folder directly, for example `rg -l json_metadata docs/developer_docs/knowledge`. You don't have to start from an index.
- Look up a term that has more than one meaning in the [glossary](./glossary.md).

## Two kinds of page

Pages that record a claim come in two kinds.

- A principle, in `principles/`, states a stable rule that holds across modules, and its rationale. Its statement names no function. A principle applies to the whole project or to one domain, and its `scope` says which.
- A behavior note is a page with `status: implemented` in a domain or area folder. It says how the code upholds a principle today, where that code lives, and which defect the behavior prevents. A note that supports no principle is not admitted.

Read the principle first. Open a behavior note only when you are about to change the code it covers.

The indexes, the glossary, `core.md`, `architecture.md`, and the pages under `guidelines/` and `workflows/` are orientation pages. They help readers find and understand the other pages, and the rules below do not apply to them.

## Front matter and body

| Field | Content |
| --- | --- |
| `title` | What the page claims, in one line. |
| `status` | How much authority the page has: `implemented`, `accepted`, `strategic-direction`, `under-discussion`, or `superseded`. A behavior note is `implemented`. A principle is `under-discussion` until it is accepted. |
| `superseded_by` | Required when `status` is `superseded`, and used only then. The repository-relative path of the page that replaces this one. |
| `scope` | For a principle, the domain it applies to, or the whole project. For a behavior note, the areas and components it covers. |
| `evidence` | For a principle, the code, tests, and the issues or fixes behind the rule. For a behavior note, the code and tests, plus the issue, fix, or regression test that motivates it. |
| `supports` | Behavior notes only, and required there. The repository-relative paths of the principles the note supports. |
| `discussion` | Required on every principle and on every page whose status is `accepted`. The URL of the dev@ thread, GitHub Discussion, or SIP where the claim is discussed. |

Each `evidence` entry has a repository-relative `path` or a public `url`. A `path` entry may add a `symbol` and a pinned `revision`. A `path` without a `revision` refers to the current checkout. A `revision` is a full commit hash that exists on the main branch, not a commit of the pull request's own branch, which a squash merge loses. A `symbol` names a declaration in that file, written as `Outer.member` when the declaration sits directly in the body of a class, interface, enum, or object literal named `Outer`; an inherited member does not count.

The body has a `## Statement` section, which says what the page claims, and a `## Rationale` section, which says why it matters to someone changing the code. A principle adds `## Where the code upholds it`, which links its behavior notes or code and names the known exceptions.

A page makes few claims. Each claim is something a reviewer must verify and a maintainer must keep true.

A page with the status `implemented` describes what the code does at the revision the page was written for. That status does not mean the project chose the behavior as a design decision. Accepted decisions are recorded in [Superset Improvement Proposals](https://github.com/apache/superset/wiki/Superset-Improvement-Proposals-(SIPs)).

## Rules for behavior notes

A behavior note is admitted only if all four of these hold:

1. It spans more than one module, or the frontend/backend boundary.
2. It cannot be learned by reading a single file.
3. Breaking it has caused a defect, or a test exists to prevent one. The note cites the issue, the fix, or the regression test in its `evidence`.
4. It could not live as a comment or docstring next to the code. If it can, it belongs there.

A note says where the code lives and why it is that way. It does not list branches, keys, or parameters. When the reason is already in a code comment, the note points to the comment and does not restate it.

A domain or area folder holds at most 10 behavior notes. Adding one beyond that means removing or merging another. A note is removed when its evidence no longer exists, or one release after it becomes `superseded`. When a test or lint rule comes to enforce everything a note says, the note is removed and its principle links to that check instead, so the rationale stays documented.

## Keep pages accurate

A page describes the code; it is not an instruction. Before you rely on a page, open the files in its `evidence`. If your change makes a behavior note wrong, update the note in the same pull request.

Principles and page status change only through a public discussion and a pull request of their own, as the [principles index](./principles/index.md#how-a-principle-changes) describes.
