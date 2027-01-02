/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */

// The scheduled PR housekeeping sweep (pr-sweep.yml). Each tick looks at the
// open PRs updated since the last successful sweep and sets two commit
// statuses on each PR's head commit:
// - `lint-check`: the PR title follows Conventional Commits, the same regex
//   as pr-lint.yml;
// - `check-hold-label`: no label containing "hold", with the same
//   descriptions and "Wiki labels applied to #N," marker as
//   wiki-labeler.yml, so both can write it while they run side by side.
// A head commit without that marker gets a full wiki pass first (roster and
// path labels, review requests), like wiki-labeler.yml's full pass. Both
// apply the wiki path labels through `syncPathLabels` in wiki-labels.js,
// which builds the rules for each PR on its own.
//
// Nothing here reads or runs PR code: PRs are read through the API only.

const fs = require('node:fs');
const path = require('node:path');

// Keep in step with pr-lint.yml until that workflow is removed.
const TITLE_REGEX = /^(build|chore|ci|docs|feat|fix|perf|refactor|style|test|other)(\(.+\))?(\!)?:\s.+/;

const LINT_CONTEXT = 'lint-check';
const HOLD_CONTEXT = 'check-hold-label';

// Overlap with the previous tick, so a PR updated while it ran is not missed.
const WINDOW_OVERLAP_MS = 5 * 60 * 1000;
// How far back a tick looks when no earlier sweep succeeded, and the most it
// ever looks back. A failed tick leaves the window open for the next one.
const FIRST_WINDOW_MS = 60 * 60 * 1000;
const MAX_WINDOW_MS = 24 * 60 * 60 * 1000;
// How long a `pending` check-hold-label is taken to be a wiki-labeler.yml run
// in progress. An older one was left by a run that died before its hold step.
const PENDING_GRACE_MS = 30 * 60 * 1000;
// The plan goes from the plan step to the later steps of the job in this
// file under RUNNER_TEMP, and only its path through a step output. A step
// output reaches a step as one environment string, which Linux caps at
// 128 KiB, less than the plan of a full scan. The runner empties RUNNER_TEMP
// around each job, so every step reading the plan has to be in the plan
// step's job.
const PLAN_FILE = 'pr-sweep-plan.json';

/** The lint-check status a title should have. */
function lintStatus(title) {
  if (TITLE_REGEX.test(title ?? '')) {
    return { state: 'success', description: 'The PR title follows Conventional Commits' };
  }
  return {
    state: 'failure',
    description: 'The PR title must look like "type(scope): summary", e.g. "fix(dashboard): load charts correctly"',
  };
}

/** Label names that hold a merge: any containing "hold", as in wiki-labeler.yml. */
function holdLabels(names) {
  return names.filter(name => name.toLowerCase().includes('hold'));
}

function labeledMarker(number) {
  return `Wiki labels applied to #${number},`;
}

/** Whether a check-hold-label status says this PR's wiki labels were applied on its commit. */
function isLabeled(status, number) {
  return markerNumber(status) === number;
}

/** The PR a check-hold-label status says was labeled on its commit, or null. */
function markerNumber(status) {
  if (!status || !['success', 'failure'].includes(status.state)) return null;
  const match = /^Wiki labels applied to #(\d+),/.exec(status.description ?? '');
  return match ? Number(match[1]) : null;
}

/**
 * The check-hold-label status a PR's head commit should have. `held` lists
 * hold labels on this PR and on any other open PR with the same head commit
 * (as "label on #N"), since a status belongs to the commit.
 */
function holdStatus({ number, labeled, held }) {
  if (!labeled) {
    return {
      state: 'failure',
      description: 'Not evaluated: the wiki hold labels were not applied; the next PR sweep retries',
    };
  }
  if (held.length) {
    return {
      state: 'failure',
      description: `${labeledMarker(number)} hold label present (${held.join(', ')}), merge is blocked`.slice(0, 140),
    };
  }
  return { state: 'success', description: `${labeledMarker(number)} no hold label` };
}

/**
 * Whether another writer is partway through setting check-hold-label:
 * wiki-labeler.yml writes `pending` at the start of every pass, the
 * status-only pass after a label was removed included. A full pass started
 * from that status would run the labelers on a PR that only needed its
 * status recomputed.
 */
function isPending(status, now) {
  if (status?.state !== 'pending' || !status.createdAt) return false;
  const age = now - Date.parse(status.createdAt);
  return age >= 0 && age < PENDING_GRACE_MS;
}

function sameStatus(current, wanted) {
  return Boolean(current && current.state === wanted.state && current.description === wanted.description);
}

/** Start of the window of PR updates a tick looks at. */
function windowStart(lastSuccessStartedAt, now) {
  const floor = now - MAX_WINDOW_MS;
  if (!lastSuccessStartedAt) return new Date(Math.max(floor, now - FIRST_WINDOW_MS));
  return new Date(Math.max(floor, Date.parse(lastSuccessStartedAt) - WINDOW_OVERLAP_MS));
}

/**
 * What a tick does for each PR, from the search results alone:
 * - `waiting`: check-hold-label went `pending` a moment ago, so another
 *   writer is on it; this tick leaves that status and the wiki labels alone
 *   and a later tick looks again;
 * - `full`: its head commit has no labeling marker, so it needs a full pass.
 *   A status belongs to the commit, so when one commit heads several open
 *   PRs its marker names only one of them. The others are in `sharedHead`
 *   (see `labeledOnSharedHead`) once they have had their own pass, and need
 *   no other;
 * - `review`: request wiki reviewers (a full pass on a PR out of draft, or a
 *   PR marked ready for review inside the window);
 * - `lint`: the lint-check status to write, or null when it already matches.
 */
function plan(prs, now = Date.now(), sharedHead = new Set()) {
  return prs.map(pr => {
    const waiting = isPending(pr.statuses[HOLD_CONTEXT], now);
    const labeled = isLabeled(pr.statuses[HOLD_CONTEXT], pr.number) || sharedHead.has(pr.number);
    const full = !waiting && !labeled;
    const lintWanted = lintStatus(pr.title);
    return {
      ...pr,
      waiting,
      full,
      review: !pr.draft && (full || pr.readyInWindow),
      lint: sameStatus(pr.statuses[LINT_CONTEXT], lintWanted) ? null : lintWanted,
    };
  });
}

const SEARCH_QUERY = `
query($q: String!, $after: String) {
  search(type: ISSUE, query: $q, first: 50, after: $after) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on PullRequest {
        number
        title
        isDraft
        headRefOid
        author { login }
        labels(first: 100) { nodes { name } }
        readyEvents: timelineItems(itemTypes: [READY_FOR_REVIEW_EVENT], last: 1) {
          nodes { ... on ReadyForReviewEvent { createdAt } }
        }
        commits(last: 1) { nodes { commit { oid status { contexts { context state description createdAt } } } } }
      }
    }
  }
}`;

/**
 * Normalize one search result. `since` is the window start: a PR marked
 * ready for review after it gets its review requests. (The timeline's
 * totalCount ignores `since`, so the last event's time is compared instead.)
 */
function fromSearchNode(node, since) {
  const commit = node.commits?.nodes?.[0]?.commit;
  const statuses = {};
  for (const { context, state, description, createdAt } of commit?.status?.contexts ?? []) {
    statuses[context] = { state: state.toLowerCase(), description, createdAt };
  }
  return {
    number: node.number,
    title: node.title,
    draft: node.isDraft,
    sha: node.headRefOid,
    author: node.author?.login ?? '',
    labels: node.labels.nodes.map(label => label.name),
    readyInWindow: Boolean(since && node.readyEvents.nodes[0]?.createdAt >= since.toISOString()),
    statuses,
  };
}

/**
 * Open PRs updated since `since` (all open PRs when `all`), via GraphQL
 * search. Search returns at most 1,000 results, well above the number of
 * open PRs a 10-minute window or the hourly full scan sees.
 */
async function findPullRequests({ github, context }, { since, all }) {
  const { owner, repo } = context.repo;
  const q = `repo:${owner}/${repo} is:pr is:open sort:updated-asc${all ? '' : ` updated:>=${since.toISOString()}`}`;
  const prs = [];
  let after = null;
  for (;;) {
    const { search } = await github.graphql(SEARCH_QUERY, { q, after });
    prs.push(...search.nodes.filter(node => node.number).map(node => fromSearchNode(node, since)));
    if (!search.pageInfo.hasNextPage) break;
    after = search.pageInfo.endCursor;
  }
  return prs;
}

/**
 * The PRs that count as labeled although their commit's marker names
 * another PR: the marker names an open PR on the same head commit, and an
 * earlier check-hold-label status on that commit carries this PR's own
 * marker, so each of them has had a labeling pass there. Without this, PRs
 * sharing a head would take turns getting a full pass on every sweep.
 *
 * A PR that never had its own pass is left out and gets one: two PRs on one
 * commit can have different bases, and so different files and labels. Any
 * failed lookup leaves the PR out too.
 */
async function labeledOnSharedHead({ github, context, core }, prs) {
  const shared = new Set();
  const openOnSha = new Map();
  for (const pr of prs) {
    const other = markerNumber(pr.statuses[HOLD_CONTEXT]);
    if (other === null || other === pr.number) continue;
    try {
      const key = `${other}@${pr.sha}`;
      if (!openOnSha.has(key)) {
        const seen = prs.find(each => each.number === other);
        openOnSha.set(key, seen
          ? seen.sha === pr.sha
          : github.rest.pulls.get({ ...context.repo, pull_number: other })
            .then(({ data }) => data.state === 'open' && data.head.sha === pr.sha));
      }
      if (!(await openOnSha.get(key))) continue;
      const { data } = await github.rest.repos.listCommitStatusesForRef({ ...context.repo, ref: pr.sha, per_page: 100 });
      const own = data.some(status => status.context === HOLD_CONTEXT && isLabeled(status, pr.number));
      if (own) shared.add(pr.number);
    } catch (error) {
      core.warning(`Could not tell whether #${pr.number} was labeled on ${pr.sha} (${error.message}); giving it a full pass.`);
    }
  }
  return shared;
}

/** When the last successful sweep started, or null. */
async function lastSuccessStartedAt({ github, context }) {
  const { data } = await github.rest.actions.listWorkflowRuns({
    ...context.repo,
    workflow_id: 'pr-sweep.yml',
    status: 'success',
    per_page: 1,
  });
  return data.workflow_runs[0]?.run_started_at ?? null;
}

function setStatus({ github, context }, sha, statusContext, { state, description }) {
  return github.rest.repos.createCommitStatus({
    ...context.repo,
    sha,
    state,
    context: statusContext,
    description: description.slice(0, 140),
    target_url: `${context.serverUrl}/${context.repo.owner}/${context.repo.repo}/actions/runs/${context.runId}`,
  });
}

/** Write the plan for the later steps of the job, and return the file's path. Throws if it cannot. */
function writePlan(prs) {
  try {
    if (!process.env.RUNNER_TEMP) throw new Error('RUNNER_TEMP is not set');
    const file = path.join(process.env.RUNNER_TEMP, PLAN_FILE);
    fs.writeFileSync(file, JSON.stringify(prs));
    return file;
  } catch (error) {
    throw new Error(`Could not write the plan: ${error.message}`);
  }
}

/**
 * The plan the plan step wrote to `file` (its `prs_file` output). Throws
 * when there is no file, or it cannot be read or does not hold a list of
 * PRs: a plan that did not arrive must fail the step, never pass for a plan
 * with no PRs in it.
 */
function readPlan(file) {
  if (!file) throw new Error('Could not read the plan: the plan step named no plan file');
  let prs;
  try {
    prs = JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch (error) {
    throw new Error(`Could not read the plan from ${file}: ${error.message}`);
  }
  if (!Array.isArray(prs) || !prs.every(pr => Number.isInteger(pr?.number))) {
    throw new Error(`Could not read the plan from ${file}: it is not a list of PRs`);
  }
  return prs;
}

/**
 * pr-sweep.yml "Plan" step: find the PRs, write lint-check, write the plan
 * for the wiki steps (`readPlan`) and set the outputs they read. In shadow
 * mode it writes no status and only reports what it would do.
 */
async function planStep({ github, context, core }, { write, all }) {
  const now = Date.now();
  const since = windowStart(await lastSuccessStartedAt({ github, context }), now);
  const found = await findPullRequests({ github, context }, { since, all });
  const prs = plan(found, now, await labeledOnSharedHead({ github, context, core }, found));
  core.info(`${write ? 'Write' : 'Shadow'} mode; ${all ? 'all open PRs' : `PRs updated since ${since.toISOString()}`}: ${prs.length}`);

  let failures = 0;
  const rows = [];
  for (const pr of prs) {
    if (pr.lint) {
      rows.push(`| #${pr.number} | ${LINT_CONTEXT} | ${pr.statuses[LINT_CONTEXT]?.state ?? 'none'} | ${pr.lint.state} |`);
      if (write) {
        try {
          await setStatus({ github, context }, pr.sha, LINT_CONTEXT, pr.lint);
        } catch (error) {
          failures += 1;
          core.warning(`Could not set ${LINT_CONTEXT} on #${pr.number} (${pr.sha}): ${error.message}`);
        }
      }
    }
  }

  const full = prs.filter(pr => pr.full);
  const review = prs.filter(pr => pr.review);
  const waiting = prs.filter(pr => pr.waiting);
  core.setOutput('prs_file', writePlan(prs.map(({ number, sha, author, labels, full: needsFull, waiting, statuses }) => (
    { number, sha, author, labels, full: needsFull, waiting, hold: statuses[HOLD_CONTEXT] ?? null }
  ))));
  core.setOutput('full', full.map(pr => pr.number).join('\n'));
  core.setOutput('review', review.map(pr => pr.number).join('\n'));
  core.setOutput('since', since.toISOString());

  await core.summary
    .addHeading(`PR sweep (${write ? 'write' : 'shadow'} mode)`, 3)
    .addRaw(`${prs.length} PR(s) ${all ? 'open' : `updated since ${since.toISOString()}`}; `
      + `${full.length} need a full wiki pass, ${review.length} a review request; `
      + `${waiting.length} left for a later tick (${HOLD_CONTEXT} is pending).\n\n`)
    .addRaw(rows.length ? `| PR | Status | Current | ${write ? 'Written' : 'Would write'} |\n|---|---|---|---|\n${rows.join('\n')}\n\n` : '')
    .write();
  if (failures) core.setFailed(`${failures} ${LINT_CONTEXT} status(es) could not be written; the next tick retries them.`);
}

/** pr-sweep.yml roster step: roster labels for each PR getting a full pass. */
async function rosterStep({ github, context, core }, prs) {
  const wiki = require('./wiki-labels.js');
  for (const pr of prs.filter(each => each.full)) {
    const payload = { pull_request: { number: pr.number, user: { login: pr.author } } };
    try {
      await wiki.labelRosterAuthor({ github, context: wiki.withPayload(context, payload), core });
    } catch (error) {
      core.warning(`Roster labels for #${pr.number}: ${error.message}`);
    }
  }
}

/**
 * pr-sweep.yml path step: the wiki path labels for each PR getting a full
 * pass, through the same `syncPathLabels` wiki-labeler.yml uses, one PR at a
 * time. Sets the outputs `labeled` (the PRs it succeeded for), `changes`
 * (PR -> labels added and removed) and `reviewers`. In shadow mode it
 * changes no label and reports what it would change.
 *
 * Throws if the page that gates merges cannot be read; no PR counts as
 * labeled then. A failure on one PR only leaves that PR out of `labeled`.
 */
async function pathStep({ github, context, core }, { prs, write }) {
  const wiki = require('./wiki-labels.js');
  const { rules, reviewers } = await wiki.readPathRules({ context, core }, { required: ['holds'] });
  core.setOutput('reviewers', JSON.stringify(Object.fromEntries(reviewers)));
  const labeled = [];
  const changes = {};
  const rows = [];
  for (const pr of prs.filter(each => each.full)) {
    try {
      const { added, removed, keptOff } = await wiki.syncPathLabels(
        { github, context, core },
        { rules, pull: { number: pr.number, sha: pr.sha }, write },
      );
      labeled.push(pr.number);
      changes[pr.number] = { added, removed };
      if (added.length || removed.length || keptOff.length) {
        rows.push(`| #${pr.number} | ${added.join(', ') || '-'} | ${removed.join(', ') || '-'} | ${keptOff.join(', ') || '-'} |`);
      }
    } catch (error) {
      core.warning(`Wiki path labels for #${pr.number}: ${error.message}`);
    }
  }
  core.setOutput('labeled', JSON.stringify(labeled));
  core.setOutput('changes', JSON.stringify(changes));
  await core.summary
    .addRaw(rows.length ? `| PR | ${write ? 'Added' : 'Would add'} | ${write ? 'Removed' : 'Would remove'} | Cleared, left off |\n|---|---|---|---|\n${rows.join('\n')}\n\n` : '')
    .write();
}

/** pr-sweep.yml review step: wiki review requests. Only ever warns. */
async function reviewStep({ github, context, core }, numbers, pathReviewers) {
  const wiki = require('./wiki-labels.js');
  for (const number of numbers) {
    const payload = { pull_request: { number } };
    await wiki.requestReviews({ github, context: wiki.withPayload(context, payload), core }, pathReviewers);
  }
}

/**
 * pr-sweep.yml hold step: set check-hold-label on each PR's head commit.
 * Labels are read from the open PR list, after the path step ran. `labeled`
 * lists the PRs the path step succeeded for; `changes` is what it would have
 * changed, applied to the labels read here in shadow mode, where it changed
 * nothing.
 *
 * A status belongs to the commit, so a commit gets the labeling marker only
 * if the path step succeeded for every full-pass PR it heads; otherwise it
 * gets the "Not evaluated" failure, whichever of its PRs is handled last.
 *
 * Fails the job if any PR could not be evaluated, so the next tick's window
 * still covers it. Each such PR counts once, in shadow mode too, and whether
 * or not its status needed writing.
 */
async function holdStep({ github, context, core }, { prs, labeled = [], changes = {}, write }) {
  const rows = [];
  // Statuses belong to a commit, so a commit that heads more than one open PR
  // is held if any of them is. Listed from the open PRs, since the
  // commit-to-PR lookup misses fork heads.
  let open = [];
  try {
    open = await github.paginate(github.rest.pulls.list, { ...context.repo, state: 'open', per_page: 100 });
  } catch (error) {
    core.setFailed(`Could not list open PRs: ${error.message}`);
    return;
  }
  const labelsOf = each => {
    const names = each.labels.map(label => label.name);
    const { added = [], removed = [] } = (!write && changes[each.number]) || {};
    return [...names.filter(name => !removed.includes(name)), ...added.filter(name => !names.includes(name))];
  };
  // The PRs that were not evaluated: the path step failed for them on a head
  // they still have. More join below if their status cannot be worked out.
  const isCurrent = pr => open.some(each => each.number === pr.number && each.head.sha === pr.sha);
  const unlabeled = prs.filter(pr => pr.full && !pr.waiting && !labeled.includes(pr.number) && isCurrent(pr));
  const incomplete = new Set(unlabeled.map(pr => pr.number));
  const unlabeledShas = new Set(unlabeled.map(pr => pr.sha));
  for (const pr of prs) {
    try {
      if (pr.waiting) {
        core.info(`#${pr.number}: ${HOLD_CONTEXT} is pending on ${pr.sha}; leaving it to the run that set it.`);
        continue;
      }
      const head = open.find(each => each.number === pr.number);
      if (!head || head.head.sha !== pr.sha) {
        core.info(`#${pr.number} closed or moved past ${pr.sha}; the next tick covers its new head.`);
        continue;
      }
      const onSha = open.filter(each => each.head.sha === pr.sha);
      const wasLabeled = !unlabeledShas.has(pr.sha);
      // The marker names one PR. When this PR counted as labeled through
      // another open PR's marker, the status keeps naming that one, so PRs
      // sharing a commit don't rewrite it in turn on every sweep.
      const named = pr.full ? null : onSha.find(each => each.number === markerNumber(pr.hold));
      const owner = named ?? head;
      const held = holdLabels(labelsOf(owner));
      for (const other of onSha.filter(each => each.number !== owner.number)) {
        held.push(...holdLabels(labelsOf(other)).map(name => `${name} on #${other.number}`));
      }
      const wanted = holdStatus({ number: owner.number, labeled: wasLabeled, held });
      if (sameStatus(pr.hold, wanted)) continue;
      rows.push(`| #${pr.number} | ${HOLD_CONTEXT} | ${pr.hold?.state ?? 'none'} | ${wanted.state}: ${wanted.description} |`);
      if (!write) continue;
      await setStatus({ github, context }, pr.sha, HOLD_CONTEXT, wanted);
    } catch (error) {
      incomplete.add(pr.number);
      core.warning(`Could not set ${HOLD_CONTEXT} on #${pr.number} (${pr.sha}): ${error.message}`);
      if (write) {
        await setStatus({ github, context }, pr.sha, HOLD_CONTEXT, {
          state: 'failure',
          description: 'Not evaluated: could not read the hold labels; the next PR sweep retries',
        }).catch(() => {});
      }
    }
  }
  await core.summary
    .addRaw(rows.length ? `| PR | Status | Current | ${write ? 'Written' : 'Would write'} |\n|---|---|---|---|\n${rows.join('\n')}\n` : 'No check-hold-label changes.\n')
    .write();
  if (incomplete.size) core.setFailed(`${incomplete.size} PR(s) were not fully evaluated; the next tick retries them.`);
}

module.exports = {
  HOLD_CONTEXT,
  LINT_CONTEXT,
  TITLE_REGEX,
  fromSearchNode,
  holdLabels,
  holdStatus,
  holdStep,
  isLabeled,
  isPending,
  labeledOnSharedHead,
  lintStatus,
  markerNumber,
  pathStep,
  plan,
  planStep,
  readPlan,
  reviewStep,
  rosterStep,
  sameStatus,
  windowStart,
};
