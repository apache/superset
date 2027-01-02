---
title: CI and Merge Labels
sidebar_position: 4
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

# CI and Merge Labels

This page covers what has to happen before a pull request can merge into `master`: the required checks, the labels that block a merge, the labels that only inform, and what to do when CI misbehaves. Everything here comes from the workflows in `.github/` and the branch protection in `.asf.yaml`, so when the two disagree, the files win.

## What a merge needs

Branch protection for `master` lives in [`.asf.yaml`](https://github.com/apache/superset/blob/master/.asf.yaml), which ASF Infra applies to the repository. A PR needs:

- at least one approving review, including a code owner's where [`.github/CODEOWNERS`](https://github.com/apache/superset/blob/master/.github/CODEOWNERS) names one for a changed path;
- every required status check passing (listed [below](#required-checks));
- no label containing `hold` (see [Labels that block a merge](#labels-that-block-a-merge)).

PRs are squash-merged; merge commits and rebase merges are turned off. The branch does not need to be up to date with `master` (`strict: false`), but the **Update branch** button is enabled if you want to bring it up to date.

## Labels that block a merge

### How `check-hold-label` works

`check-hold-label` is a required commit status, not a regular job. The wiki labeler workflow ([`wiki-labeler.yml`](https://github.com/apache/superset/blob/master/.github/workflows/wiki-labeler.yml), started by [`wiki-labeler-trigger.yml`](https://github.com/apache/superset/blob/master/.github/workflows/wiki-labeler-trigger.yml)) sets it on the PR's head commit:

- It fails while the PR carries **any label whose name contains `hold`**, in any case. A new hold label is covered without editing any workflow.
- It also fails while a `hold:audit-*` label the PR needs is off the PR and wasn't cleared by a reviewer listed for it, or by the PR's author when they have write access (see [`hold:audit-*`](#holdaudit-) below). CI puts that label back and leaves one comment saying why.
- It also fails, with a "Not evaluated" description, when the wiki hold labels could not be applied (for example, the wiki page could not be read, it has a section CI can't read in full, or a hold could not be put back on the PR). Re-running the Wiki Labeler fixes that once the cause is gone.
- It is set to pending once the labeler run starts, so a commit doesn't keep an old green status while labels are being applied.

On every new commit the labeler does a full pass: roster labels, wiki path labels, the path labels from `.github/labeler.yml`, the hold status, then review requests. When a hold label is added or removed on a commit it has already labeled, it runs no labeler and only recomputes the status, so a reviewer removing a hold doesn't get undone by the same run. Both kinds of pass put back a `hold:audit-*` label the PR needs that nobody who may clear it has cleared, with one comment.

A hold label added by hand only blocks the merge once that run starts and writes `pending`. While Actions is backed up, a commit that already had a green `check-hold-label` keeps it until then, so check the status, not just the label.

[`hold-label-ci-gate.yml`](https://github.com/apache/superset/blob/master/.github/workflows/hold-label-ci-gate.yml) saves runners around holds: adding a hold label by hand cancels the PR's in-progress runs, new pushes to a PR that still carries one get their runs cancelled as well, and removing the last one re-runs the cancelled ones. The `hold:audit-*` labels the labeler adds don't cancel anything, on the label or on later pushes, so CI keeps running on those PRs. When they are the only holds left, they don't stop that re-run either, unless the label that came off is itself a `hold:audit-*` one: then every hold has to be gone. Runs that another open PR with the same head still needs are left alone, and so are the PR-close and Showtime trigger runs, so a held PR with a Showtime label still gets its environment updated on a push. Taking a hold off a closed PR re-runs nothing. On a PR from a fork the gate's token is read-only, so it can't cancel or re-run anything there and only says so in its log. (The gate only reacts to labels whose name starts with `hold`, while `check-hold-label` blocks on any label containing it.)

[`cancel-runs-on-pr-close.yml`](https://github.com/apache/superset/blob/master/.github/workflows/cancel-runs-on-pr-close.yml) (started by [`cancel-runs-on-pr-close-trigger.yml`](https://github.com/apache/superset/blob/master/.github/workflows/cancel-runs-on-pr-close-trigger.yml)) saves runners when a PR is closed without merging: it cancels that PR's queued and in-progress runs. Runs for a merged PR are left alone, and so are runs that another open PR with the same head still needs. Reopening the PR starts fresh runs. A branch that doesn't have the trigger workflow yet isn't covered until it merges or rebases onto `master`. To switch the cancelling off, disable the *Cancel Runs on PR Close Trigger* workflow in the Actions tab.

### `hold:audit-*`

These are applied automatically to PRs that change sensitive paths: GitHub Actions workflows, CI scripts, `.asf.yaml`, and other areas listed on the [Audit Hold Paths](https://github.com/apache/superset/wiki/Audit-Hold-Paths) wiki page. That page lists, for each label, the paths that trigger it, what a reviewer should check, and who gets asked to review.

A reviewer listed for the label on that page removes it once they have checked the specific risk described on that page. A committer (write access to the repository) may also remove it from their own PR; nobody else's removal counts. A listed reviewer who is the PR's author can't clear their own hold unless they have write access. Removing it means that risk was checked and is either absent or addressed, not that the rest of the review looks fine.

CI judges a removal each time it sets the status, against the reviewer list as it is on the page then (and the author's access as it is then), and it reads only the PR's latest 100 label removals. So a clearance stops counting if its reviewer is taken off the list, or once 100 later label removals on the PR have pushed it out of view: the label comes back the next time CI sets the status, and removing it again, by someone who may clear it, clears it.

The label stays off after a later push, a merge of `master` or a re-run, as long as:

- it was removed by someone listed under that label's `Reviewers:` on the wiki page, or by the PR's author when they are a committer (write access to the repository), and
- the PR's own changes to files under that label's paths are the same as at the commit the reviewer saw.

If anyone else removes it (an author without write access, a committer who isn't the author and isn't listed for that label, a bot) while the PR still changes a path under the label, the removal doesn't count: CI puts the label back with a comment listing who can clear it, and `check-hold-label` keeps failing. If the PR's changes to those paths change after the label was cleared, the next full pass puts it back too. A committer's removal on their own PR is still visible in the PR's audit trail, so the hold reviewers can see it. A PR that stops touching those paths loses the label on its next push.

### Other `hold` labels

Committers also add hold labels by hand, for example `hold!`, `hold:testing!` and `hold:sip!`. They block the merge the same way, through `check-hold-label`. The name says why the PR is held; check with whoever added it (the PR's timeline shows who) before taking it off.

## Labels that help

These don't block anything.

- **`merge-if-green`**: the author is asking a committer to merge the PR once it is approved and CI passes. No workflow acts on it; a person still merges.
- **`requires:rebase`**: [`label-merge-conflicts.yml`](https://github.com/apache/superset/blob/master/.github/workflows/label-merge-conflicts.yml) runs every two hours and adds this to open PRs that GitHub reports as conflicting with `master`, removing `need:merge` at the same time. It takes `requires:rebase` off again once the PR is mergeable. Merging `master` into the branch, or rebasing, clears it on the next sweep.
- **`risk:*`, `dependencies:*` and other path labels**: applied from [`.github/labeler.yml`](https://github.com/apache/superset/blob/master/.github/labeler.yml) by the wiki labeler's full pass. For example `risk:db-migration` for `superset/migrations/**` and `risk:ci-script` for `scripts/**`. The labeler removes them again when the PR stops matching, so don't add these by hand.
- **Roster labels**: applied to PRs and issues by who opened them, from the [Label Rosters](https://github.com/apache/superset/wiki/Label-Rosters) wiki page (for example `utsc2026`).

[Labeling Automation](https://github.com/apache/superset/wiki/Labeling-Automation) indexes the wiki pages that drive labels. Committers edit those pages directly; [`wiki-labels-lint.yml`](https://github.com/apache/superset/blob/master/.github/workflows/wiki-labels-lint.yml) checks every edit and emails the editor if a page no longer parses. What each page is allowed to assign is fixed in [`.github/scripts/wiki-labels.js`](https://github.com/apache/superset/blob/master/.github/scripts/wiki-labels.js): no wiki page can add a label containing `hold` unless it's that page's own prefix (`hold:audit-` on Audit Hold Paths), and none can add the `🎪` Showtime labels. Label Rosters can only apply the labels listed there, so adding a new roster label still takes a PR.

A section on a wiki page can also list reviewers. The labeler requests their review when a PR gets that section's label, once the PR is out of draft, skipping the author and anyone already asked or reviewing.

Path patterns on those pages are relative to the repository root, one per list item, and only `*`, `?` and `**` work as wildcards. CI drops a pattern with any other glob syntax (braces, `[...]` classes, `!` negation, extglobs) and the lint reports it. On Audit Hold Paths, a dropped pattern, a section with no pattern under it, or a heading CI can't use makes `check-hold-label` fail as "Not evaluated" on every PR until the page is fixed, so a section can't lose its hold that way. That includes any other heading below the page's rule line (`---`), whatever its level (`## Notes`, `### hold:audit-config`), a path listed under `Reviewers:`, a backticked path with a remark after it on the same list item, and a literal `@` or `+` in a path. One case can't be told apart: a list item that is a single name with none of `/`, `.`, `*` or `?` in it reads as a reviewer's handle when it starts with `@` or sits under `Reviewers:`, so keep paths above that list. The status on each PR only says to re-run the Wiki Labeler and doesn't name the page, so look there when every PR shows it.

## Required checks

These are the required contexts in `.asf.yaml` and the workflows that report them:

| Check | Workflow |
| --- | --- |
| `lint-check` (PR title format) | `pr-lint.yml` |
| `check-hold-label` | `wiki-labeler.yml` (commit status) |
| `pre-commit (current)` | `pre-commit.yml` |
| `babel-extract` | `superset-translations.yml` |
| `dependency-review` | `dependency-review.yml` |
| `enforce-single-migration-head` | `enforce-single-migration-head.yml` |
| `asf-allowlist-check` | `asf-allowlist-check.yml` |
| `frontend-build`, `frontend-tests-required` | `superset-frontend.yml` |
| `playwright-tests-required` | `superset-e2e.yml` |
| `unit-tests-required` | `superset-python-unittest.yml` |
| `test-mysql`, `test-sqlite`, `test-postgres-required` | `superset-python-integrationtest.yml` |
| `test-postgres-hive`, `test-postgres-presto` | `superset-python-presto-hive.yml` |

### The change detector and the `*-required` gates

Most test workflows start with a `changes` job that runs [`scripts/change_detector.py`](https://github.com/apache/superset/blob/master/scripts/change_detector.py) (through `.github/actions/change-detector`). It compares the PR's changed files with path patterns for groups such as `python`, `frontend`, `docs` and `docker`, and the test jobs only run for the groups that changed. A docs-only PR skips the Python and frontend suites. A PR that changes only translation catalogs (`.po` and `.pot` files under `superset/translations/`) skips the Python suites, E2E and App CLI, and the Translations workflow checks it instead. A PR that changes only unit tests (`tests/unit_tests/`) runs Python-Unit but not Integration, E2E or App CLI, unless it touches one of the unit-test modules those suites import (`UNIT_TEST_MODULES_SHARED_WITH_APP_SUITES` in `scripts/change_detector.py`). A PR touching 99 or more files, a manual run and a scheduled run treat every group as changed.

A required check that never reports blocks a merge forever, so each required test has a stable context that reports whether or not the tests ran:

- `unit-tests-required`, `test-postgres-required`, `test-mysql` and `test-sqlite` are plain jobs. When the change detector skips them, GitHub counts the skipped job as passing. If the `changes` job itself fails, they run anyway rather than pass unseen. On PRs, `test-mysql` and `test-sqlite` run only when the `db-backends` group changed; pushes to `master` and release branches run them on any app-level Python change (the `python-app` group, which leaves out most unit tests).
- `test-postgres-presto` and `test-postgres-hive` are plain jobs too, but on PRs they run only when the `db-engines` group changed. They have no guard for a failed `changes` job, so if it fails they are skipped and count as passing.
- `frontend-tests-required` and `playwright-tests-required` are small gate jobs that check the result of a matrix job. They pass when the matrix passed or was skipped, and fail otherwise. `playwright-tests-required` also fails if the change detector didn't succeed, so a broken detector can't turn into a green check.

Draft PRs skip the gate jobs along with the tests they check. Marking the PR ready for review starts a full run.

## Fork PRs and first-time contributors

Workflows on PRs from first-time contributors don't start until a committer approves them, with the **Approve and run workflows** button on the PR. Runs approved together can start out of order, so a required check may end up cancelled by an older run; re-run it if that happens.

The wiki labeler and Showtime run through `workflow_run`, from the copy of the workflow on `master`, so they work on fork PRs. The labeler never checks out the PR's code. For a fork PR, Showtime builds a new commit only after a committer has started, stopped or unblocked Showtime for it.

## Flaky checks and re-runs

If a required check fails on something unrelated to your change, a committer can use **Re-run failed jobs** on the run. If you don't have that button, closing and reopening the PR starts a fresh run too.

A re-run tests the same commit as the original run. If the fix for a failure has landed on `master` since then, re-running won't pick it up: merge `master` into your branch (or use **Update branch**) to get a new run against current `master`. If a failure keeps coming back on unrelated PRs, open an issue for it.

## Test environments

Committers can spin up a temporary Superset environment for a PR with [Showtime](https://pypi.org/project/superset-showtime/) ([`showtime.yml`](https://github.com/apache/superset/blob/master/.github/workflows/showtime.yml)):

- Adding the `🎪 ⚡ showtime-trigger-start` label builds and deploys the PR's head commit; `🎪 🛑 showtime-trigger-stop` takes it down. Only people with write access to the repository can start or stop an environment.
- Showtime records the environment's state in other `🎪` labels on the PR. Leave those alone.
- A new commit pushed by someone without write access, or to a PR from a fork, is not deployed automatically. Showtime adds `🎪 🔒 showtime-blocked` instead, and a committer removes that label once they have looked at the new commits, which deploys them.
- [`showtime-cleanup.yml`](https://github.com/apache/superset/blob/master/.github/workflows/showtime-cleanup.yml) removes expired environments every six hours. Closing the PR also takes its environment down when the person closing it has write access; otherwise the six-hourly cleanup does it.
