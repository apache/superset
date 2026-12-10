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

These pages record what the Superset code does across module boundaries and why it matters: invariants, boundaries between parts of the system, and the reasons behind them. They do not repeat what a reader can see in one source file. Contributors and coding agents read the same pages.

## Find a page

- Browse by area: the [domains](./domains/index.md) index lists each domain, and each domain index says which page to read for a given change.
- Search the folder directly, for example `rg -l json_metadata docs/developer_docs/knowledge`. You don't have to start from an index.
- Look up a term that has more than one meaning in the [glossary](./glossary.md).

## How a knowledge page is built

Each knowledge page makes one claim. Its front matter has these fields:

| Field | Content |
| --- | --- |
| `title` | The claim in one line. |
| `status` | How much authority the page has. One of `implemented`, `accepted`, `strategic-direction`, `under-discussion`, or `superseded`. |
| `superseded_by` | Required when `status` is `superseded`, and used only then. The repository-relative path of the page that replaces this one. |
| `scope` | The areas and components the claim covers. |
| `evidence` | The code, tests, and public records the claim rests on. Each entry has a repository-relative `path` or a public `url`. A `path` entry may add a `symbol` and a pinned `revision`. A `path` without a `revision` refers to the current checkout. A `symbol` names a declaration in that file, written as `Outer.member` when the declaration sits directly in the body of a class, interface, enum, or object literal named `Outer`; an inherited member does not count. |

The body has two sections. `## Statement` says what the page claims. `## Rationale` says why it matters to someone changing the code.

A page with the status `implemented` describes what the code does at the revision the page was written for. That status does not mean the project chose the behavior as a design decision. Accepted decisions are recorded in [Superset Improvement Proposals](https://github.com/apache/superset/wiki/Superset-Improvement-Proposals-(SIPs)).

## Keep pages accurate

A page is a description of the code, not an instruction. Before you rely on a page, open the files in its `evidence`. If you change one of those files, check whether the statement still holds, and update the page in the same pull request when it does not.
