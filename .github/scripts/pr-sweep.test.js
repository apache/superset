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
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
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
    labelerOk: true,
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
