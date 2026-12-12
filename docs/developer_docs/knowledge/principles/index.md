---
title: Principles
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

A principle states a stable rule that holds across modules, and why. Its statement names no function. Each principle lists the behavior notes and the code that uphold it, and the known places where the code does not.

Start here when you work on code that a principle covers. Open a behavior note only when you are about to change the code it describes.

## Candidate principles

These five are candidates. Their evidence comes from one domain, dashboards, so each one's `scope` is `dashboards`. They are under discussion on the [dev@ thread](https://lists.apache.org/thread.html/17lvxp54qxqmgbtt05fb8r29v7ttrmsn) and are not yet rules. A status of `under-discussion` means: use the principle as context only, with no requirements.

| Principle | Status | Upheld by |
| --- | --- | --- |
| [A partial update keeps what the caller did not send](./partial-updates.md) | `under-discussion` | Code comments in the dashboard update path |
| [A stored layout is repaired, never trusted](./stored-layout-is-untrusted.md) | `under-discussion` | [Layout repair](../domains/dashboards/layout-repair.md) |
| [Stored derived data is a cache, and readers recompute it](./derived-data-is-a-cache.md) | `under-discussion` | [Native filter scope](../domains/dashboards/native-filter-scope.md) |
| [Saving a reference does not grant access to its target](./references-do-not-grant-access.md) | `under-discussion` | [Chart membership](../domains/dashboards/chart-membership.md), [Import identity](../domains/dashboards/import-identity.md) |
| [A soft-deleted row keeps its identity and its links](./soft-deleted-rows-keep-their-links.md) | `under-discussion` | [Chart membership](../domains/dashboards/chart-membership.md), [Import identity](../domains/dashboards/import-identity.md) |

## How a principle changes

Adding a principle, changing what one means, or moving any page to or from `status: accepted` needs a public discussion before the pull request merges: a dev@ thread, a GitHub Discussion, or a SIP. The page links it in its `discussion` field.

A principle becomes `accepted` through the project's existing decision process. A principle that turns behavior the code already has into a rule needs lazy consensus on dev@: the thread stays open for at least 72 hours with no unresolved objection. A principle that the code does not follow yet, or that changes direction, needs a SIP. These pages record the acceptance; they do not grant it.

A change to a principle, or to the status of any page, goes in its own pull request, never in one with a code change. A committer other than the author reviews it. Editorial changes, such as typos, links, and refreshed evidence, need no discussion.

An agent does not add or change a principle, or change a page's status, on its own inside another task. It may draft one when a person asks. That person opens the discussion, owns the pull request, and answers for its content.

A code change that contradicts an `accepted` principle does not merge until the principle has been changed through its own discussion and pull request. A code change that contradicts an `under-discussion` principle is not blocked; its author notes the conflict in the principle's discussion.

[SIP-249](https://github.com/apache/superset/issues/47235), Sections 2.9 and 2.12, is the source of these rules.
