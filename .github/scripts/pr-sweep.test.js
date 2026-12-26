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

const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');
const { stepOf } = require('./fixtures/sweep-step.js');
const sweep = require('./pr-sweep.js');

test('lint-check uses the same title regex as pr-lint.yml', () => {
  const workflow = fs.readFileSync(path.join(__dirname, '../workflows/pr-lint.yml'), 'utf8');
  const match = /title-regex: "(.*)"/.exec(workflow);
  assert.ok(match, 'pr-lint.yml has a title-regex');
  // The YAML string escapes each backslash.
  assert.equal(match[1].replace(/\\\\/g, '\\'), sweep.TITLE_REGEX.source);
});

test('lintStatus passes conventional titles and fails the rest', () => {
  for (const title of ['fix(dashboard): load charts', 'feat!: drop py3.9', 'ci: trim triggers', 'chore(deps)!: bump x']) {
    assert.equal(sweep.lintStatus(title).state, 'success', title);
  }
  for (const title of ['Fix dashboard', 'fix:no space', 'feature: x', '', undefined]) {
    assert.equal(sweep.lintStatus(title).state, 'failure', String(title));
  }
});

test('holdLabels matches any label containing "hold", case-insensitively', () => {
  assert.deepEqual(
    sweep.holdLabels(['hold!', 'HOLD:sip!', 'size/L', 'hold:audit-gha', 'review:draft', 'on-hold']),
    ['hold!', 'HOLD:sip!', 'hold:audit-gha', 'on-hold'],
  );
});

test('holdStatus writes the marker wiki-labeler.yml keys its status-only pass on', () => {
  assert.deepEqual(sweep.holdStatus({ number: 7, labeled: true, held: [] }), {
    state: 'success',
    description: 'Wiki labels applied to #7, no hold label',
  });
  const held = sweep.holdStatus({ number: 7, labeled: true, held: ['hold!', 'hold:sip! on #8'] });
  assert.equal(held.state, 'failure');
  assert.equal(held.description, 'Wiki labels applied to #7, hold label present (hold!, hold:sip! on #8), merge is blocked');
  assert.ok(sweep.isLabeled(held, 7));

  const notLabeled = sweep.holdStatus({ number: 7, labeled: false, held: [] });
  assert.equal(notLabeled.state, 'failure');
  assert.equal(sweep.isLabeled(notLabeled, 7), false, 'fails closed without the marker');
});

test('holdStatus keeps descriptions within the 140-character limit', () => {
  const held = Array.from({ length: 20 }, (_, i) => `hold:audit-label-${i}`);
  assert.ok(sweep.holdStatus({ number: 1, labeled: true, held }).description.length <= 140);
});

test('isLabeled needs a final state and this PR number', () => {
  const status = { state: 'success', description: 'Wiki labels applied to #12, no hold label' };
  assert.ok(sweep.isLabeled(status, 12));
  assert.equal(sweep.isLabeled(status, 1), false);
  assert.equal(sweep.isLabeled(status, 123), false);
  assert.equal(sweep.isLabeled({ ...status, state: 'pending' }, 12), false);
  assert.equal(sweep.isLabeled(undefined, 12), false);
});

test('windowStart overlaps the last success and caps the look-back', () => {
  const now = Date.parse('2026-12-11T12:00:00Z');
  assert.equal(sweep.windowStart('2026-12-11T11:50:00Z', now).toISOString(), '2026-12-11T11:45:00.000Z');
  assert.equal(sweep.windowStart(null, now).toISOString(), '2026-12-11T11:00:00.000Z');
  assert.equal(sweep.windowStart('2026-12-01T00:00:00Z', now).toISOString(), '2026-12-10T12:00:00.000Z');
});

test('plan writes lint-check only on a change and asks for a full pass without the marker', () => {
  const base = {
    number: 5,
    title: 'fix: a thing',
    draft: false,
    sha: 'abc',
    author: 'someone',
    labels: [],
    readyInWindow: false,
  };
  const labeled = { state: 'success', description: 'Wiki labels applied to #5, no hold label' };
  const [fresh] = sweep.plan([{ ...base, statuses: {} }]);
  assert.equal(fresh.full, true);
  assert.equal(fresh.review, true);
  assert.equal(fresh.lint.state, 'success');

  const [same] = sweep.plan([{
    ...base,
    statuses: { 'lint-check': sweep.lintStatus(base.title), 'check-hold-label': labeled },
  }]);
  assert.equal(same.full, false);
  assert.equal(same.review, false);
  assert.equal(same.lint, null);

  const [retitled] = sweep.plan([{
    ...base,
    title: 'a thing',
    statuses: { 'lint-check': sweep.lintStatus(base.title), 'check-hold-label': labeled },
  }]);
  assert.equal(retitled.lint.state, 'failure');

  const [ready] = sweep.plan([{ ...base, readyInWindow: true, statuses: { 'check-hold-label': labeled } }]);
  assert.equal(ready.review, true);

  const [draft] = sweep.plan([{ ...base, draft: true, statuses: {} }]);
  assert.equal(draft.full, true);
  assert.equal(draft.review, false, 'no review requests on drafts');
});

test('fromSearchNode reads the head commit statuses', () => {
  const pr = sweep.fromSearchNode({
    number: 9,
    title: 'ci: x',
    isDraft: false,
    headRefOid: 'def',
    author: null,
    labels: { nodes: [{ name: 'hold!' }] },
    readyEvents: { nodes: [{ createdAt: '2026-12-11T12:05:00Z' }] },
    commits: { nodes: [{ commit: { oid: 'def', status: { contexts: [
      { context: 'check-hold-label', state: 'FAILURE', description: 'Wiki labels applied to #9, hold label present (hold!), merge is blocked' },
    ] } } }] },
  }, new Date('2026-12-11T12:00:00Z'));
  assert.equal(pr.author, '');
  assert.deepEqual(pr.labels, ['hold!']);
  assert.equal(pr.readyInWindow, true);
  assert.equal(pr.statuses['check-hold-label'].state, 'failure');
  const bare = sweep.fromSearchNode({
    number: 1,
    title: '',
    isDraft: true,
    headRefOid: 'x',
    author: { login: 'a' },
    labels: { nodes: [] },
    readyEvents: { nodes: [{ createdAt: '2026-12-01T00:00:00Z' }] },
    commits: { nodes: [{ commit: { status: null } }] },
  }, new Date('2026-12-11T12:00:00Z'));
  assert.deepEqual(bare.statuses, {});
  assert.equal(bare.readyInWindow, false, 'marked ready before the window');
});

test('plan leaves a PR alone while another writer has check-hold-label pending', () => {
  const now = Date.parse('2026-12-11T12:00:00Z');
  const base = {
    number: 5,
    title: 'fix: a thing',
    draft: false,
    sha: 'abc',
    author: 'someone',
    labels: [],
    readyInWindow: false,
  };
  const pending = createdAt => ({ state: 'pending', description: 'Rechecking the hold labels', createdAt });

  const [recent] = sweep.plan([{ ...base, statuses: { 'check-hold-label': pending('2026-12-11T11:58:00Z') } }], now);
  assert.equal(recent.waiting, true);
  assert.equal(recent.full, false, 'no full pass while wiki-labeler.yml is mid-run');
  assert.equal(recent.review, false);
  assert.equal(recent.lint.state, 'success', 'lint-check is still written');

  // A run that died before its hold step leaves the pending status behind.
  const [stale] = sweep.plan([{ ...base, statuses: { 'check-hold-label': pending('2026-12-11T11:00:00Z') } }], now);
  assert.equal(stale.waiting, false);
  assert.equal(stale.full, true);

  const [undated] = sweep.plan([{ ...base, statuses: { 'check-hold-label': pending(undefined) } }], now);
  assert.equal(undated.full, true, 'a pending status of unknown age gets a full pass');
});

test('holdStep writes nothing for a PR whose check-hold-label is pending elsewhere', async () => {
  const written = [];
  const github = {
    paginate: async () => [{ number: 5, head: { sha: 'abc' }, labels: [] }],
    rest: {
      pulls: { list() {} },
      repos: { createCommitStatus: async status => { written.push(status); } },
    },
  };
  const context = { repo: { owner: 'apache', repo: 'superset' }, serverUrl: 'https://github.com', runId: 1 };
  const summary = { addRaw() { return this; }, write: async () => {} };
  const failed = [];
  const core = { info() {}, warning() {}, setFailed: message => failed.push(message), summary };
  const hold = { state: 'pending', description: 'Rechecking the hold labels', createdAt: '2026-12-11T11:58:00Z' };
  await sweep.holdStep({ github, context, core }, {
    prs: [{ number: 5, sha: 'abc', author: 'someone', labels: [], full: false, waiting: true, hold }],
    write: true,
  });
  assert.deepEqual(written, []);
  assert.deepEqual(failed, []);
});

test('fromSearchNode keeps when each status was written', () => {
  const pr = sweep.fromSearchNode({
    number: 9,
    title: 'ci: x',
    isDraft: false,
    headRefOid: 'def',
    author: null,
    labels: { nodes: [] },
    readyEvents: { nodes: [] },
    commits: { nodes: [{ commit: { oid: 'def', status: { contexts: [
      { context: 'check-hold-label', state: 'PENDING', description: 'Applying the wiki labels', createdAt: '2026-12-11T11:58:00Z' },
    ] } } }] },
  }, new Date('2026-12-11T12:00:00Z'));
  assert.equal(pr.statuses['check-hold-label'].createdAt, '2026-12-11T11:58:00Z');
});

const CONTEXT = { repo: { owner: 'apache', repo: 'superset' }, serverUrl: 'https://github.com', runId: 1 };
const marker = (number, rest = 'no hold label', state = 'success') => ({
  state,
  description: `Wiki labels applied to #${number}, ${rest}`,
});

/** A `core` stand-in that keeps outputs, warnings and failures. */
function fakeCore() {
  const core = {
    outputs: {},
    warnings: [],
    failed: [],
    info() {},
    warning: message => core.warnings.push(message),
    setFailed: message => core.failed.push(message),
    setOutput: (name, value) => { core.outputs[name] = value; },
    summary: { addHeading() { return this; }, addRaw() { return this; }, write: async () => {} },
  };
  return core;
}

async function withWikiPage(page, run) {
  const original = global.fetch;
  global.fetch = async () => (page === null ? { ok: false, status: 503 } : { ok: true, text: async () => page });
  try {
    return await run();
  } finally {
    global.fetch = original;
  }
}

// Stand-in for the calls `syncPathLabels` makes, for several PRs at once.
// `pulls` is number -> { files, labels, cleared, failFiles }: `cleared` are
// hold labels a reviewer removed while the PR was at `sha`, after a labeling
// pass on it, so they stay off.
function fakeLabeling(pulls, sha = 'abc') {
  const calls = [];
  const github = {
    graphql: async (query, { number }) => ({
      repository: {
        pullRequest: {
          author: { login: 'author' },
          baseRefName: 'master',
          headRefName: `branch-${number}`,
          headRepository: { nameWithOwner: 'someone/superset' },
          labels: { nodes: pulls[number].labels.map(name => ({ name })) },
          timelineItems: {
            nodes: (pulls[number].cleared ?? []).map(name => ({
              createdAt: '2026-12-11T11:00:00Z',
              label: { name },
              actor: { __typename: 'User', login: 'reviewer' },
            })),
          },
        },
      },
    }),
    paginate: async (method, args) => method(args),
    rest: {
      actions: {
        listWorkflowRuns: async () => ({
          data: { workflow_runs: [{ head_sha: sha, head_repository: { full_name: 'someone/superset' } }] },
        }),
      },
      repos: {
        listCommitStatusesForRef: async () => ({
          data: Object.keys(pulls).map(number => ({
            context: 'check-hold-label',
            ...marker(number),
            created_at: '2026-12-11T10:00:00Z',
          })),
        }),
      },
      pulls: {
        listFiles: async ({ pull_number }) => {
          if (pulls[pull_number].failFiles) throw new Error('files down');
          return pulls[pull_number].files.map(filename => ({ filename }));
        },
      },
      issues: {
        listLabelsOnIssue: async ({ issue_number }) => pulls[issue_number].labels.map(name => ({ name })),
        addLabels: async ({ issue_number, labels }) => calls.push(['add', issue_number, labels]),
        removeLabel: async ({ issue_number, name }) => calls.push(['remove', issue_number, name]),
      },
    },
  };
  return { github, calls };
}

const HOLD_PAGE = '## hold:audit-gha\n- `.github/**`\n- @Alice\n## hold:audit-config\n- `superset/config.py`\n';
const fullPr = number => ({ number, sha: 'abc', author: 'someone', labels: [], full: true, waiting: false, hold: null });

test('pathStep: a full pass keeps a cleared hold off, and still holds the other PRs', async () => {
  const workflowFile = ['.github/workflows/ci.yml'];
  const { github, calls } = fakeLabeling({
    // A reviewer cleared hold:audit-gha on #7; nobody did on #8 and #9.
    7: { files: workflowFile, labels: [], cleared: ['hold:audit-gha'] },
    8: { files: workflowFile, labels: [] },
    9: { files: ['README.md'], labels: ['hold:audit-config', 'hold:audit-gha'], cleared: [] },
  });
  const core = fakeCore();
  await withWikiPage(HOLD_PAGE, () => sweep.pathStep({ github, context: CONTEXT, core }, {
    prs: [fullPr(7), fullPr(8), fullPr(9), { ...fullPr(10), full: false }],
    write: true,
  }));
  assert.deepEqual(calls, [
    ['add', 8, ['hold:audit-gha']],
    ['remove', 9, 'hold:audit-gha'],
    ['remove', 9, 'hold:audit-config'],
  ]);
  assert.deepEqual(JSON.parse(core.outputs.labeled), [7, 8, 9]);
  assert.deepEqual(JSON.parse(core.outputs.changes), {
    7: { added: [], removed: [] },
    8: { added: ['hold:audit-gha'], removed: [] },
    9: { added: [], removed: ['hold:audit-gha', 'hold:audit-config'] },
  });
  assert.deepEqual(JSON.parse(core.outputs.reviewers), { 'hold:audit-gha': ['alice'] });
});

test('pathStep: shadow mode changes no label and reports what it would change', async () => {
  const { github, calls } = fakeLabeling({ 8: { files: ['superset/config.py'], labels: ['hold:audit-gha'] } });
  const core = fakeCore();
  await withWikiPage(HOLD_PAGE, () => sweep.pathStep({ github, context: CONTEXT, core }, { prs: [fullPr(8)], write: false }));
  assert.deepEqual(calls, []);
  assert.deepEqual(JSON.parse(core.outputs.changes), { 8: { added: ['hold:audit-config'], removed: ['hold:audit-gha'] } });
});

test('pathStep: a PR that could not be labeled is left out, and an unreadable page fails the step', async () => {
  const { github } = fakeLabeling({
    7: { files: [], labels: [], failFiles: true },
    8: { files: ['superset/config.py'], labels: [] },
  });
  const core = fakeCore();
  await withWikiPage(HOLD_PAGE, () => sweep.pathStep({ github, context: CONTEXT, core }, { prs: [fullPr(7), fullPr(8)], write: true }));
  assert.deepEqual(JSON.parse(core.outputs.labeled), [8]);
  assert.match(core.warnings.join('\n'), /#7: files down/);

  const none = fakeCore();
  await assert.rejects(
    withWikiPage(null, () => sweep.pathStep({ github, context: CONTEXT, core: none }, { prs: [fullPr(8)], write: true })),
    /HTTP 503/,
  );
  assert.equal(none.outputs.labeled, undefined, 'no PR counts as labeled');
});

// Two open PRs, #5 and #6, on one head commit. A status belongs to the
// commit, so its marker names only one of them.
const sharedPr = (number, hold) => ({
  number,
  title: 'fix: a thing',
  draft: false,
  sha: 'abc',
  author: 'someone',
  labels: [],
  readyInWindow: false,
  statuses: { 'check-hold-label': hold },
});

/** `history` is the commit's check-hold-label statuses; `open` the PRs pulls.get finds. */
function fakeSharedHead({ history = [], open = {}, fail = false } = {}) {
  const calls = [];
  return {
    calls,
    github: {
      rest: {
        pulls: {
          get: async ({ pull_number }) => {
            calls.push(['get', pull_number]);
            if (fail) throw new Error('pulls down');
            return { data: open[pull_number] ?? { state: 'closed', head: { sha: 'abc' } } };
          },
        },
        repos: {
          listCommitStatusesForRef: async ({ ref }) => {
            calls.push(['statuses', ref]);
            return { data: history.map(status => ({ context: 'check-hold-label', ...status })) };
          },
        },
      },
    },
  };
}

test('two PRs on one head: each needs its own labeling pass once, not one per sweep', async () => {
  const prs = [sharedPr(5, marker(6)), sharedPr(6, marker(6))];

  // #5 was labeled on this commit before #6's pass moved the marker.
  const both = fakeSharedHead({ history: [marker(6), marker(5)] });
  const shared = await sweep.labeledOnSharedHead({ github: both.github, context: CONTEXT, core: fakeCore() }, prs);
  assert.deepEqual([...shared], [5]);
  assert.deepEqual(both.calls, [['statuses', 'abc']], '#6 is in the sweep, so no PR lookup');
  const planned = sweep.plan(prs, Date.now(), shared);
  assert.deepEqual(planned.map(pr => pr.full), [false, false]);

  // #5 never had a pass of its own: its files can differ from #6's.
  const one = fakeSharedHead({ history: [marker(6), { state: 'pending', description: 'Applying the wiki labels' }] });
  const none = await sweep.labeledOnSharedHead({ github: one.github, context: CONTEXT, core: fakeCore() }, prs);
  assert.deepEqual([...none], []);
  assert.deepEqual(sweep.plan(prs, Date.now(), none).map(pr => pr.full), [true, false]);
});

test('two PRs on one head: the other PR is looked up when the sweep did not see it', async () => {
  const history = [marker(6), marker(5)];
  const open = fakeSharedHead({ history, open: { 6: { state: 'open', head: { sha: 'abc' } } } });
  const step = github => ({ github, context: CONTEXT, core: fakeCore() });
  assert.deepEqual([...await sweep.labeledOnSharedHead(step(open.github), [sharedPr(5, marker(6))])], [5]);
  assert.deepEqual(open.calls, [['get', 6], ['statuses', 'abc']]);

  // The marker of a PR that closed, or moved to another commit, counts for nobody.
  const closed = fakeSharedHead({ history });
  assert.deepEqual([...await sweep.labeledOnSharedHead(step(closed.github), [sharedPr(5, marker(6))])], []);
  const moved = fakeSharedHead({ history, open: { 6: { state: 'open', head: { sha: 'def' } } } });
  assert.deepEqual([...await sweep.labeledOnSharedHead(step(moved.github), [sharedPr(5, marker(6))])], []);
  const elsewhere = [sharedPr(5, marker(6)), { ...sharedPr(6, marker(6)), sha: 'def' }];
  assert.deepEqual([...await sweep.labeledOnSharedHead(step(fakeSharedHead({ history }).github), elsewhere)], []);

  // A failed lookup means a full pass, with a warning.
  const core = fakeCore();
  const down = fakeSharedHead({ history, fail: true });
  assert.deepEqual([...await sweep.labeledOnSharedHead({ github: down.github, context: CONTEXT, core }, [sharedPr(5, marker(6))])], []);
  assert.equal(core.warnings.length, 1);

  // A PR whose commit carries its own marker, or none, needs no lookup.
  const quiet = fakeSharedHead();
  await sweep.labeledOnSharedHead(step(quiet.github), [sharedPr(5, marker(5)), sharedPr(7, undefined)]);
  assert.deepEqual(quiet.calls, []);
});

/** Run holdStep in write mode against open PRs given as [number, labels, sha]. */
async function runHoldStep(open, options) {
  const written = [];
  const github = {
    paginate: async () => open.map(([number, labels, sha = 'abc']) => ({
      number,
      head: { sha },
      labels: labels.map(name => ({ name })),
    })),
    rest: {
      pulls: { list() {} },
      repos: { createCommitStatus: async ({ sha, state, description }) => { written.push({ sha, state, description }); } },
    },
  };
  const core = fakeCore();
  await sweep.holdStep({ github, context: CONTEXT, core }, { write: true, ...options });
  return { written, core };
}

test('holdStep: PRs sharing a head keep the status naming one of them', async () => {
  const status = { number: 6, sha: 'abc', full: false, waiting: false };
  // The marker names #6; #5 counted as labeled through it.
  const settled = await runHoldStep([[5, []], [6, []]], {
    prs: [{ ...status, number: 5, hold: marker(6) }, { ...status, hold: marker(6) }],
  });
  assert.deepEqual(settled.written, [], 'nothing to rewrite on either PR');

  // A hold on #5 is written from #6's side, and reads the same from both.
  const held = await runHoldStep([[5, ['hold!']], [6, []]], {
    prs: [{ ...status, number: 5, hold: marker(6) }, { ...status, hold: marker(6) }],
  });
  const wanted = { sha: 'abc', state: 'failure', description: 'Wiki labels applied to #6, hold label present (hold! on #5), merge is blocked' };
  assert.deepEqual(held.written, [wanted, wanted]);

  // Once #6 closes or moves on, #5's status names #5.
  const alone = await runHoldStep([[5, []], [6, [], 'def']], { prs: [{ ...status, number: 5, hold: marker(6) }] });
  assert.deepEqual(alone.written, [{ sha: 'abc', state: 'success', description: 'Wiki labels applied to #5, no hold label' }]);
});

test('holdStep: a full-pass PR counts as labeled only if the path step succeeded for it', async () => {
  const { written, core } = await runHoldStep([[7, ['hold:audit-gha']]], { prs: [fullPr(7)], labeled: [7] });
  assert.deepEqual(written, [
    { sha: 'abc', state: 'failure', description: 'Wiki labels applied to #7, hold label present (hold:audit-gha), merge is blocked' },
  ]);
  assert.deepEqual(core.failed, []);

  // Fails closed, without the marker, so the next tick gives it a full pass.
  const failed = await runHoldStep([[7, []], [8, []]], { prs: [fullPr(8)], labeled: [7] });
  assert.equal(failed.written.length, 1);
  assert.equal(failed.written[0].state, 'failure');
  assert.match(failed.written[0].description, /^Not evaluated: the wiki hold labels were not applied/);
  assert.equal(sweep.markerNumber(failed.written[0]), null);
  assert.equal(failed.core.failed.length, 1);
});

test('holdStep: PRs sharing a head get the marker only if every full pass on it succeeded', async () => {
  // The path step succeeded for #2 and failed for #1, on the same commit.
  for (const prs of [[fullPr(1), fullPr(2)], [fullPr(2), fullPr(1)]]) {
    const order = prs.map(pr => `#${pr.number}`).join(', then ');
    const { written, core } = await runHoldStep([[1, []], [2, []]], { prs, labeled: [2] });
    assert.ok(written.length >= 1, order);
    for (const status of written) {
      assert.equal(status.state, 'failure', order);
      assert.match(status.description, /^Not evaluated: the wiki hold labels were not applied/, order);
      assert.equal(sweep.markerNumber(status), null, order);
    }
    assert.deepEqual(core.failed, ['1 PR(s) were not fully evaluated; the next tick retries them.'], order);
  }

  // A PR that needed no pass shares the commit with one whose pass failed.
  const settled = { ...fullPr(2), full: false, hold: marker(2) };
  for (const prs of [[fullPr(1), settled], [settled, fullPr(1)]]) {
    const { written, core } = await runHoldStep([[1, []], [2, []]], { prs, labeled: [] });
    assert.ok(written.length >= 1);
    assert.ok(written.every(status => sweep.markerNumber(status) === null && status.state === 'failure'));
    assert.equal(core.failed.length, 1);
  }

  // A failed pass on a head the PR has since moved past holds nothing back.
  const moved = await runHoldStep([[1, [], 'def'], [2, []]], { prs: [fullPr(1), fullPr(2)], labeled: [2] });
  assert.deepEqual(moved.written, [{ sha: 'abc', state: 'success', description: 'Wiki labels applied to #2, no hold label' }]);
  assert.deepEqual(moved.core.failed, []);
});

test('holdStep: a PR that was not evaluated fails the step each time, and counts once', async () => {
  const notEvaluated = sweep.holdStatus({ number: 8, labeled: false, held: [] });
  // The status already says so: nothing to write, and the step still fails.
  const again = await runHoldStep([[8, []]], { prs: [{ ...fullPr(8), hold: notEvaluated }], labeled: [] });
  assert.deepEqual(again.written, []);
  assert.deepEqual(again.core.failed, ['1 PR(s) were not fully evaluated; the next tick retries them.']);

  // Shadow mode writes nothing and fails the same way.
  const shadow = await runHoldStep([[8, []]], { prs: [fullPr(8)], labeled: [], write: false });
  assert.deepEqual(shadow.written, []);
  assert.deepEqual(shadow.core.failed, ['1 PR(s) were not fully evaluated; the next tick retries them.']);

  // A PR whose pass failed and whose status then cannot be written is one PR.
  const core = fakeCore();
  const github = {
    paginate: async () => [{ number: 8, head: { sha: 'abc' }, labels: [] }],
    rest: { pulls: { list() {} }, repos: { createCommitStatus: async () => { throw new Error('boom'); } } },
  };
  await sweep.holdStep({ github, context: CONTEXT, core }, { prs: [fullPr(8)], labeled: [], write: true });
  assert.deepEqual(core.failed, ['1 PR(s) were not fully evaluated; the next tick retries them.']);
});

test('holdStep: shadow mode writes nothing and counts the labels the path step would change', async () => {
  const rows = [];
  const github = {
    paginate: async () => [
      { number: 7, head: { sha: 'abc' }, labels: [{ name: 'hold:audit-gha' }] },
      { number: 8, head: { sha: 'def' }, labels: [] },
    ],
    rest: { pulls: { list() {} }, repos: { createCommitStatus: async () => assert.fail('shadow mode wrote a status') } },
  };
  const core = fakeCore();
  core.summary.addRaw = function addRaw(text) { rows.push(text); return this; };
  await sweep.holdStep({ github, context: CONTEXT, core }, {
    prs: [fullPr(7), { ...fullPr(8), sha: 'def' }],
    labeled: [7, 8],
    changes: { 7: { added: [], removed: ['hold:audit-gha'] }, 8: { added: ['hold:audit-config'], removed: [] } },
    write: false,
  });
  assert.match(rows.join(''), /#7 \| check-hold-label \| none \| success: Wiki labels applied to #7, no hold label/);
  assert.match(rows.join(''), /#8 \| check-hold-label \| none \| failure: Wiki labels applied to #8, hold label present \(hold:audit-config\)/);
  assert.deepEqual(core.failed, []);
});

test('the workflows apply the wiki path labels through wiki-labels.js, not actions/labeler', () => {
  const workflows = path.join(__dirname, '../workflows');
  for (const [name, call] of [['wiki-labeler.yml', 'wiki.labelPaths('], ['pr-sweep.yml', 'sweep.pathStep(']]) {
    const text = fs.readFileSync(path.join(workflows, name), 'utf8');
    assert.ok(text.includes(call), `${name} calls ${call}`);
    // The labeler still applies .github/labeler.yml, and only that.
    const configs = [...text.matchAll(/uses: actions\/labeler@[^\n]*\n\s+with:\n\s+configuration-path: ([^\n]*)/g)].map(match => match[1]);
    assert.deepEqual(configs, ['.github/labeler.yml'], name);
  }
});

// ---------------------------------------------------------------------------
// What one step hands the next. Each step below runs in a process of its own
// (fixtures/sweep-step.js), started with the `env:` pr-sweep.yml gives it,
// filled in from the outputs of the steps before it.
// ---------------------------------------------------------------------------

// Linux refuses to start a process when one environment string
// ("NAME=value") is longer than 128 KiB, and a step output handed to a later
// step through `env:` is one such string. Other systems allow more, so the
// sizes are also checked here.
const ENV_STRING_LIMIT = 128 * 1024;
const PLAN_STEP = 'Find the PRs and set lint-check';
const ROSTER_STEP = 'Label PRs whose author is on a wiki roster';
const PATH_STEP = 'Apply the wiki path labels';
const HOLD_STEP = 'Set check-hold-label';

/** Run `run(dir)` with a directory that stands in for RUNNER_TEMP and is removed afterwards. */
function withRunnerTemp(run) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pr-sweep-'));
  try {
    fs.mkdirSync(path.join(dir, 'runner-temp'));
    return run(dir);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

/**
 * Run one step of pr-sweep.yml. `outputs` is step id -> the outputs of the
 * steps that ran before; `write` is what the mode step chose. A `runnerTemp`
 * of null leaves RUNNER_TEMP unset.
 */
function runStep(name, { dir, count = 0, outputs = {}, write = 'no', runnerTemp = path.join(dir, 'runner-temp') }) {
  const env = {};
  for (const [key, written] of Object.entries(stepOf(name).env)) {
    env[key] = written
      .replace(/\$\{\{ steps\.(\w+)\.outputs\.(\w+) \}\}/g, (_, id, output) => (id === 'mode' ? write : outputs[id]?.[output] ?? ''))
      .replace("${{ inputs.all && 'yes' || 'no' }}", 'yes');
    assert.doesNotMatch(env[key], /\$\{\{/, `${name}: ${key} has an expression this test cannot fill in`);
    const size = Buffer.byteLength(`${key}=${env[key]}`);
    assert.ok(size < ENV_STRING_LIMIT, `${name}: ${key} is ${size} bytes, too long for one environment string`);
  }
  const resultFile = path.join(dir, 'result.json');
  fs.rmSync(resultFile, { force: true });
  const child = spawnSync(process.execPath, [path.join(__dirname, 'fixtures/sweep-step.js'), name], {
    // Somewhere to throw away, in case a step writes to a relative path.
    cwd: dir,
    encoding: 'utf8',
    env: {
      PATH: process.env.PATH,
      GITHUB_WORKSPACE: path.join(__dirname, '../..'),
      ...(runnerTemp === null ? {} : { RUNNER_TEMP: runnerTemp }),
      STEP_RESULT: resultFile,
      SWEEP_FAKE_PRS: String(count),
      ...env,
    },
  });
  assert.equal(child.error, undefined, `${name} could not start: ${child.error?.message}`);
  assert.ok(fs.existsSync(resultFile), `${name} wrote no result: ${child.stderr}`);
  const result = JSON.parse(fs.readFileSync(resultFile, 'utf8'));
  for (const [output, value] of Object.entries(result.outputs)) {
    const size = Buffer.byteLength(String(value));
    assert.ok(size < ENV_STRING_LIMIT - 64, `${name}: the output ${output} is ${size} bytes, too long for one environment string`);
  }
  return { ...result, code: child.status };
}

test('a plan over 128 KiB gets from the plan step to every step that reads it', () => withRunnerTemp(dir => {
  const environment = { ...process.env };
  const count = 600;
  const plan = runStep(PLAN_STEP, { dir, count });
  assert.deepEqual(plan.failed, []);
  assert.equal(plan.code, 0);
  assert.equal(path.dirname(plan.outputs.prs_file), path.join(dir, 'runner-temp'));
  assert.ok(fs.statSync(plan.outputs.prs_file).size > ENV_STRING_LIMIT, 'the plan itself is over the limit');
  assert.equal(plan.outputs.full.split('\n').length, count);

  // The roster step runs in write mode only. It reads the roster page once per PR in the plan.
  const roster = runStep(ROSTER_STEP, { dir, count, outputs: { plan: plan.outputs }, write: 'yes' });
  assert.deepEqual(roster.failed, []);
  assert.equal(roster.calls['Label-Rosters.md'], count);

  const holds = runStep(PATH_STEP, { dir, count, outputs: { plan: plan.outputs } });
  assert.deepEqual(holds.failed, []);
  assert.equal(JSON.parse(holds.outputs.labeled).length, count);
  assert.equal(Object.keys(JSON.parse(holds.outputs.changes)).length, count);

  const status = runStep(HOLD_STEP, { dir, count, outputs: { plan: plan.outputs, holds: holds.outputs } });
  assert.deepEqual(status.failed, []);
  assert.equal(status.code, 0);
  const rows = status.summary.match(/^\| #\d+ \| check-hold-label \| failure \| failure: Wiki labels applied to #\d+, hold label present \(hold!, hold:audit-gha\)/gm);
  assert.equal(rows?.length, count, 'the hold step saw every PR in the plan, and the path step\'s changes');

  assert.deepEqual({ ...process.env }, environment, 'the environment of the tests is as it was');
}));

test('the hold step runs whenever the plan step wrote a plan, an empty one included', () => withRunnerTemp(dir => {
  const condition = stepOf(HOLD_STEP).if;
  const tested = [...condition.matchAll(/steps\.plan\.outputs\.(\w+) != ''/g)].map(match => match[1]);
  assert.deepEqual(tested, ['prs_file'], condition);

  const plan = runStep(PLAN_STEP, { dir });
  assert.equal(plan.code, 0);
  assert.notEqual(plan.outputs.prs_file, '');
  assert.equal(fs.readFileSync(plan.outputs.prs_file, 'utf8'), '[]');
  assert.equal(plan.outputs.full, '');

  const status = runStep(HOLD_STEP, { dir, outputs: { plan: plan.outputs } });
  assert.deepEqual(status.failed, []);
  assert.equal(status.code, 0);
  assert.deepEqual(status.calls, { 'pulls.list': 1 });
  assert.equal(status.summary, 'No check-hold-label changes.\n');
}));

test('a plan step that cannot write the plan fails, and names no plan file', () => withRunnerTemp(dir => {
  for (const runnerTemp of [null, '', path.join(dir, 'missing')]) {
    const plan = runStep(PLAN_STEP, { dir, count: 2, runnerTemp });
    assert.equal(plan.code, 1, String(runnerTemp));
    assert.match(plan.failed.join('\n'), /Could not write the plan/);
    assert.equal(plan.outputs.prs_file, undefined);
  }
  assert.deepEqual(fs.readdirSync(dir).sort(), ['result.json', 'runner-temp'], 'no plan was left anywhere else');
}));

test('a plan that is missing or cannot be read fails each step that reads it, and is never taken for an empty one', () => withRunnerTemp(dir => {
  const file = name => path.join(dir, 'runner-temp', name);
  fs.writeFileSync(file('cut-short.json'), '[{"number": 1');
  fs.writeFileSync(file('not-a-list.json'), '{"number": 1}');
  fs.writeFileSync(file('not-prs.json'), '[1, null]');
  const unusable = ['', file('missing.json'), path.join(dir, 'runner-temp'), file('cut-short.json'), file('not-a-list.json'), file('not-prs.json')];
  for (const name of [ROSTER_STEP, PATH_STEP, HOLD_STEP]) {
    for (const prsFile of unusable) {
      const step = runStep(name, { dir, count: 2, outputs: { plan: { prs_file: prsFile, full: '40001' } }, write: 'yes' });
      const where = `${name} with "${prsFile}"`;
      assert.equal(step.code, 1, where);
      assert.match(step.failed.join('\n'), /Could not read the plan/, where);
      // An empty plan would have gone on to GitHub or the wiki.
      assert.deepEqual(step.calls, {}, where);
    }
  }
}));

test('readPlan returns what the plan step wrote', () => withRunnerTemp(dir => {
  const prs = [fullPr(7), { ...fullPr(8), labels: ['a\nb', '$(id)', '"'], author: 'someone[bot]' }];
  const file = path.join(dir, 'plan.json');
  fs.writeFileSync(file, JSON.stringify(prs));
  assert.deepEqual(sweep.readPlan(file), prs);
  assert.throws(() => sweep.readPlan(''), /named no plan file/);
  assert.throws(() => sweep.readPlan(undefined), /named no plan file/);
}));
