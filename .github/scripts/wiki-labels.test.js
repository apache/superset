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
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');
const wiki = require('./wiki-labels.js');

const HOLDS = `
Editing notes, with a list CI must not read:
- \`not/a/rule/**\`

---

## hold:audit-config

What to check, in prose.
- a note with spaces is ignored

Paths:
- \`superset/config.py\`
- unquoted/**

Reviewers:
- @Alice
- bob
`;

test('reads labels, paths and reviewers below the first rule', () => {
  const { rules, reviewers, problems } = wiki.parse('holds', HOLDS);
  assert.deepEqual([...rules], [['hold:audit-config', ['superset/config.py', 'unquoted/**']]]);
  assert.deepEqual([...reviewers], [['hold:audit-config', ['alice', 'bob']]]);
  assert.deepEqual(problems, []);
});

test('an @handle on a path page is a reviewer even outside a Reviewers list', () => {
  const { rules, reviewers } = wiki.parse('holds', '## hold:audit-x\n- `a/**`\n- @carol\n');
  assert.deepEqual(rules.get('hold:audit-x'), ['a/**']);
  assert.deepEqual(reviewers.get('hold:audit-x'), ['carol']);
});

test('"Auditors:" still names reviewers, and bold list names work', () => {
  const { reviewers } = wiki.parse('holds', '## hold:audit-x\n- `a/**`\n**Auditors:**\n- dave\n');
  assert.deepEqual(reviewers.get('hold:audit-x'), ['dave']);
});

test('reports patterns that cannot work', () => {
  const { rules, problems } = wiki.parse(
    'holds',
    '## hold:audit-x\n- `two words`\n- /absolute/**\n- ./relative\n- ok/**\n',
  );
  assert.deepEqual(rules.get('hold:audit-x'), ['ok/**']);
  assert.deepEqual(problems.map(problem => problem.line), [2, 3, 4]);
});

test('ignores and reports a label the page may not assign', () => {
  const { rules, problems } = wiki.parse('holds', '## hold!\n- `a/**`\n## hold:audit-\n- `b/**`\n');
  assert.equal(rules.size, 0);
  assert.deepEqual(problems.map(problem => problem.line), [1, 3]);
});

test('reports empty and duplicate sections, and an empty page', () => {
  const { rules, problems } = wiki.parse(
    'holds',
    '## hold:audit-a\n## hold:audit-b\n- `b/**`\n## hold:audit-b\n- `c/**`\n',
  );
  assert.deepEqual([...rules], [['hold:audit-b', ['b/**', 'c/**']]]);
  assert.equal(problems.length, 2);
  assert.equal(wiki.parse('holds', 'just prose').problems.length, 1);
});

test('rosters: members and reviewers stay apart', () => {
  const page = '## utsc2026\nReviewers:\n- @Lead\nMembers:\n- Student-One\n- `student2`\n- not a handle\n';
  const { rules, reviewers, problems } = wiki.parse('rosters', page);
  assert.deepEqual(rules.get('utsc2026'), ['student-one', 'student2']);
  assert.deepEqual(reviewers.get('utsc2026'), ['lead']);
  assert.deepEqual(problems.map(problem => problem.line), [7]);
  assert.deepEqual(wiki.rosterLabels(rules, 'STUDENT-ONE'), ['utsc2026']);
  assert.deepEqual(wiki.rosterLabels(rules, 'lead'), []);
});

test('rosters: only allowlisted labels', () => {
  const { rules } = wiki.parse('rosters', '## hold\n- someone\n## utsc2026\n- someone\n');
  assert.deepEqual([...rules.keys()], ['utsc2026']);
});

test('rosters: org labels, with a handle on more than one roster', () => {
  const page = [
    '---',
    '## preset-io',
    '- @Someone',
    '## Superset-Community-Partners',
    '- someone',
    '- other',
    '## not-an-org',
    '- someone',
  ].join('\n');
  const { rules, problems } = wiki.parse('rosters', page);
  assert.deepEqual([...rules.keys()], ['preset-io', 'Superset-Community-Partners']);
  assert.deepEqual(wiki.rosterLabels(rules, 'someone'), ['preset-io', 'Superset-Community-Partners']);
  assert.deepEqual(wiki.rosterLabels(rules, 'Other'), ['Superset-Community-Partners']);
  assert.deepEqual(problems.map(problem => problem.line), [7]);
});

test('rosters: labelRosterAuthor labels an issue from an org roster', async () => {
  const original = global.fetch;
  global.fetch = async () => ({ ok: true, text: async () => '## airbnb\n- issue-author\n' });
  const added = [];
  try {
    await wiki.labelRosterAuthor({
      github: { rest: { issues: { addLabels: async args => added.push(args) } } },
      context: { repo: { owner: 'apache', repo: 'superset' }, payload: { issue: { number: 9, user: { login: 'Issue-Author' } } } },
      core: { warning: () => {} },
    });
  } finally {
    global.fetch = original;
  }
  assert.deepEqual(added, [{ owner: 'apache', repo: 'superset', issue_number: 9, labels: ['airbnb'] }]);
});

test('reserved labels', () => {
  assert.equal(wiki.isReserved('holds', 'hold'), true);
  assert.equal(wiki.isReserved('holds', 'threshold'), true);
  assert.equal(wiki.isReserved('holds', '🎪 ⚡ showtime-trigger-start'), true);
  assert.equal(wiki.isReserved('holds', 'utsc2026'), true);
  assert.equal(wiki.isReserved('rosters', 'utsc2026'), false);
  assert.equal(wiki.isReserved('holds', 'doc'), false);
});

test('reviewersFor skips people and labels that do not apply', () => {
  const reviewers = new Map([
    ['a', ['x', 'y']],
    ['b', ['y', 'z']],
    ['c', ['w']],
  ]);
  assert.deepEqual(wiki.reviewersFor(reviewers, ['a', 'b', 'other'], ['X']), ['y', 'z']);
});

test('labelerConfig matches the shape actions/labeler reads', () => {
  assert.deepEqual(wiki.labelerConfig(new Map([['doc', ['docs/**']]])), {
    doc: [{ 'changed-files': [{ 'any-glob-to-any-file': ['docs/**'] }] }],
  });
});

test('withPayload keeps the repo getter from a github-script context', () => {
  class Context {
    constructor() {
      this.payload = { issue: { number: 1 } };
    }

    get repo() {
      return { owner: 'apache', repo: 'superset' };
    }
  }
  const context = new Context();
  assert.equal({ ...context }.repo, undefined);
  const swapped = wiki.withPayload(context, { pull_request: { number: 7 } });
  assert.deepEqual(swapped.repo, { owner: 'apache', repo: 'superset' });
  assert.deepEqual(swapped.payload, { pull_request: { number: 7 } });
});

test('globMatches reads globs like actions/labeler, dot files included', () => {
  assert.equal(wiki.globMatches('superset/config.py', 'superset/config.py'), true);
  assert.equal(wiki.globMatches('superset/**', 'superset/a/b.py'), true);
  assert.equal(wiki.globMatches('**/*.yml', '.github/workflows/x.yml'), true);
  assert.equal(wiki.globMatches('superset/**/*.py', 'superset/x.py'), true);
  assert.equal(wiki.globMatches('superset/*.py', 'superset/a/x.py'), false);
  assert.equal(wiki.globMatches('superset/config.py', 'superset/configxpy'), false);
  assert.equal(wiki.globMatches('superset/config.py', 'superset-websocket/README.md'), false);
  // A folder's `**` is what is under it, not a file with the folder's name.
  assert.equal(wiki.globMatches('scripts/**', 'scripts'), false);
  assert.equal(wiki.globMatches('**', 'scripts'), true);
  // A filename can hold any character but NUL, a newline included.
  assert.equal(wiki.globMatches('scripts/**', 'scripts/a\nb.py'), true);
  assert.equal(wiki.globMatches('**', 'a\nb'), true);
  assert.equal(wiki.globMatches('**/*.py', 'a\nb/c\n.py'), true);
  assert.equal(wiki.globMatches('scripts/*', 'scripts/a\nb/c'), false);
  assert.equal(wiki.globMatches('superset/config.py', 'superset/config.py\n'), false);
  // Syntax this does not read counts as a match.
  for (const glob of ['superset/{a,b}.py', '!docs/**', 'docs/[a-z].md', '#docs', 'docs//x', 'docs/../x', '+(docs)/x']) {
    assert.equal(wiki.hasUnreadSyntax(glob), true, glob);
    assert.equal(wiki.globMatches(glob, 'docs/x.md'), true, glob);
  }
});

test('reports a pattern with syntax CI does not read, and keeps it as a rule', () => {
  const { rules, problems } = wiki.parse('holds', '## hold:audit-x\n- `a/{b,c}/**`\n- `d/**`\n');
  assert.deepEqual(rules.get('hold:audit-x'), ['a/{b,c}/**', 'd/**']);
  assert.deepEqual(problems.map(problem => problem.line), [2]);
  assert.deepEqual(wiki.pathLabels(rules, ['README.md']), ['hold:audit-x'], 'it holds every PR until fixed');
});

test('pathLabels: a label applies when any of its globs matches any file', () => {
  const rules = new Map([
    ['hold:audit-gha', ['.github/**']],
    ['hold:audit-maps', ['**/*.geojson', 'maps/**']],
    ['hold:audit-config', ['superset/config.py']],
  ]);
  assert.deepEqual(wiki.pathLabels(rules, ['README.md', 'a/b/c.geojson', '.github/workflows/x.yml']), ['hold:audit-gha', 'hold:audit-maps']);
  assert.deepEqual(wiki.pathLabels(rules, ['superset/config.pyc']), []);
  assert.deepEqual(wiki.pathLabels(rules, []), []);
});

// A github-script stand-in for removedHolds: a PR whose hold label was
// removed at REMOVED_AT, while its head was OLD_HEAD; it is now at NEW_HEAD.
const REMOVED_AT = '2026-12-14T20:08:27Z';
const LABELED_AT = '2026-12-14T19:00:00Z';
const OLD_HEAD = 'aaa';
const NEW_HEAD = 'bbb';
const RULES = new Map([
  ['hold:audit-config', ['superset/config.py']],
  ['hold:audit-gha', ['.github/**']],
  ['doc', ['docs/**']],
]);
const CONFIG_CHANGE = {
  filename: 'superset/config.py',
  status: 'modified',
  patch: '@@ -10,3 +10,3 @@ x\n context\n-OLD = 1\n+OLD = 2\n context',
};
const WEBSOCKET_CHANGE = { filename: 'superset-websocket/README.md', status: 'modified', patch: '@@ -1 +1 @@\n-a\n+b' };
const applied = (number, created_at = LABELED_AT) => ({
  context: 'check-hold-label',
  description: `Wiki labels applied to #${number}, no hold label`,
  created_at,
});

// `before` and `after` are the PR's own diffs at OLD_HEAD and NEW_HEAD.
// `runs` are the heads of the trigger runs up to the removal, newest first;
// `statuses` are each head's commit statuses (by default, OLD_HEAD was
// labeled for this PR before the removal).
function fakeGitHub({
  labels = [],
  removals = [],
  before = [CONFIG_CHANGE],
  after = [CONFIG_CHANGE],
  runs = [OLD_HEAD],
  statuses = { [OLD_HEAD]: [applied(47531)] },
  authorPermission = 'read',
  fail = null,
} = {}) {
  const calls = { compare: [], statuses: [], permission: [] };
  const github = {
    graphql: async () => {
      if (fail === 'graphql') throw new Error('graphql down');
      return {
        repository: {
          pullRequest: {
            author: { login: 'author' },
            baseRefName: 'master',
            headRefName: 'feature',
            headRepository: { nameWithOwner: 'someone/superset' },
            labels: { nodes: labels.map(name => ({ name })) },
            timelineItems: {
              nodes: removals.map(([name, actor = 'User', createdAt = REMOVED_AT, login = 'reviewer']) => ({
                createdAt,
                label: { name },
                actor: { __typename: actor, login },
              })),
            },
          },
        },
      };
    },
    rest: {
      actions: {
        listWorkflowRuns: async ({ created }) => {
          if (fail === 'runs') throw new Error('runs down');
          assert.equal(created, `<=${REMOVED_AT}`);
          return {
            data: {
              workflow_runs: [
                { head_sha: 'other', head_repository: { full_name: 'stranger/superset' } },
                ...runs.map(head_sha => ({ head_sha, head_repository: { full_name: 'someone/superset' } })),
              ],
            },
          };
        },
      },
      repos: {
        getCollaboratorPermissionLevel: async ({ username }) => {
          calls.permission.push(username);
          if (fail === 'permission') throw new Error('permission down');
          return { data: { permission: authorPermission } };
        },
        listCommitStatusesForRef: async ({ ref }) => {
          calls.statuses.push(ref);
          if (fail === 'statuses') throw new Error('statuses down');
          assert.notEqual(ref, 'other');
          return { data: statuses[ref] ?? [] };
        },
        compareCommitsWithBasehead: async ({ basehead }) => {
          calls.compare.push(basehead);
          if (fail === 'compare') throw new Error('compare down');
          const files = { [`master...${OLD_HEAD}`]: before, [`master...${NEW_HEAD}`]: after }[basehead];
          assert.ok(files, basehead);
          return { data: { files } };
        },
      },
    },
  };
  return { github, calls };
}

const quietCore = { info() {}, warning() {} };
const removedHoldsFor = github =>
  wiki.removedHolds(
    { github, context: { repo: { owner: 'apache', repo: 'superset' } }, core: quietCore },
    { number: 47531, sha: NEW_HEAD, rules: RULES },
  );

test('removedHolds: a removed hold stays off when later commits miss its paths', async () => {
  const { github, calls } = fakeGitHub({
    removals: [['hold:audit-config']],
    after: [CONFIG_CHANGE, WEBSOCKET_CHANGE],
  });
  assert.deepEqual(await removedHoldsFor(github), ['hold:audit-config']);
  assert.deepEqual(calls.compare, [`master...${OLD_HEAD}`, `master...${NEW_HEAD}`]);
});

test('removedHolds: a removed hold comes back when a later commit changes the PR\'s edit to its paths', async () => {
  const { github } = fakeGitHub({
    removals: [['hold:audit-config']],
    after: [{ ...CONFIG_CHANGE, patch: `${CONFIG_CHANGE.patch}\n+NEW = 3` }],
  });
  assert.deepEqual(await removedHoldsFor(github), []);
});

test('removedHolds: a file entering or leaving the PR\'s diff under its paths brings it back', async () => {
  const entering = fakeGitHub({ removals: [['hold:audit-config']], before: [WEBSOCKET_CHANGE] }).github;
  assert.deepEqual(await removedHoldsFor(entering), []);
  const leaving = fakeGitHub({ removals: [['hold:audit-config']], after: [WEBSOCKET_CHANGE] }).github;
  assert.deepEqual(await removedHoldsFor(leaving), []);
});

test('removedHolds: a renamed file counts under its old path too', async () => {
  const { github } = fakeGitHub({
    removals: [['hold:audit-config']],
    before: [],
    after: [{ filename: 'superset/settings.py', previous_filename: 'superset/config.py', status: 'renamed', patch: '' }],
  });
  assert.deepEqual(await removedHoldsFor(github), []);
});

test('removedHolds: only a master merge touched protected files: not re-added', async () => {
  // The PR's own diff is taken against its merge base, so master's changes to
  // config.py brought in by the merge are not in it; new master lines around
  // the PR's edit shift its hunk and context, which do not count either.
  const { github } = fakeGitHub({
    removals: [['hold:audit-config']],
    after: [{ ...CONFIG_CHANGE, patch: '@@ -42,3 +42,3 @@ x\n other context\n-OLD = 1\n+OLD = 2\n more context' }],
  });
  assert.deepEqual(await removedHoldsFor(github), ['hold:audit-config']);
});

test('removedHolds: a force-push or rebase with the same PR change: not re-added', async () => {
  const { github } = fakeGitHub({
    removals: [['hold:audit-config']],
    after: [WEBSOCKET_CHANGE, { ...CONFIG_CHANGE, patch: CONFIG_CHANGE.patch.replace('-10,3 +10,3', '-12,3 +12,3') }],
  });
  assert.deepEqual(await removedHoldsFor(github), ['hold:audit-config']);
});

test('removedHolds: a file without a patch is compared by its blob', async () => {
  const blob = sha => ({ filename: 'superset/config.py', status: 'modified', sha });
  const same = fakeGitHub({ removals: [['hold:audit-config']], before: [blob('x')], after: [blob('x')] }).github;
  assert.deepEqual(await removedHoldsFor(same), ['hold:audit-config']);
  const changed = fakeGitHub({ removals: [['hold:audit-config']], before: [blob('x')], after: [blob('y')] }).github;
  assert.deepEqual(await removedHoldsFor(changed), []);
  const unknown = { filename: 'superset/config.py', status: 'modified' };
  const neither = fakeGitHub({ removals: [['hold:audit-config']], before: [unknown], after: [unknown] }).github;
  assert.deepEqual(await removedHoldsFor(neither), []);
});

test('removedHolds: holds never removed, removed by a bot, or still on the PR apply as before', async () => {
  const { github, calls } = fakeGitHub({
    labels: ['hold:audit-gha'],
    removals: [['hold:audit-config', 'Bot'], ['hold:audit-gha'], ['doc']],
  });
  assert.deepEqual(await removedHoldsFor(github), []);
  assert.deepEqual(calls.compare, []);
  assert.deepEqual(await removedHoldsFor(fakeGitHub().github), []);
});

test('removedHolds: the latest removal decides', async () => {
  const { github } = fakeGitHub({
    removals: [['hold:audit-config'], ['hold:audit-config', 'Bot', '2026-12-14T21:00:00Z']],
  });
  assert.deepEqual(await removedHoldsFor(github), []);
});

test('removedHolds: a later non-committer author removal replaces a reviewer removal', async () => {
  const { github, calls } = fakeGitHub({
    removals: [['hold:audit-config'], ['hold:audit-config', 'User', '2026-12-14T21:00:00Z', 'author']],
  });
  assert.deepEqual(await removedHoldsFor(github), []);
  assert.deepEqual(calls.permission, ['author']);
});

test('removedHolds: no push since the removal leaves the hold off without a compare', async () => {
  const { github, calls } = fakeGitHub({
    removals: [['hold:audit-config']],
    runs: [NEW_HEAD],
    statuses: { [NEW_HEAD]: [applied(47531)] },
  });
  assert.deepEqual(await removedHoldsFor(github), ['hold:audit-config']);
  assert.deepEqual(calls.compare, []);
});

test('removedHolds: the baseline is the newest head labeled before the removal, not the newest pushed', async () => {
  // NEW_HEAD was pushed before the removal, but its labeling pass was still
  // queued, so the reviewer saw OLD_HEAD. NEW_HEAD changes config.py, so the
  // hold comes back.
  const changed = fakeGitHub({
    removals: [['hold:audit-config']],
    runs: [NEW_HEAD, OLD_HEAD],
    after: [{ ...CONFIG_CHANGE, patch: `${CONFIG_CHANGE.patch}\n+NEW = 3` }],
  });
  assert.deepEqual(await removedHoldsFor(changed.github), []);
  assert.deepEqual(changed.calls.statuses, [NEW_HEAD, OLD_HEAD]);
  assert.deepEqual(changed.calls.compare, [`master...${OLD_HEAD}`, `master...${NEW_HEAD}`]);
  // The #47531 case: the queued commit missed the hold's paths, so it stays off.
  const elsewhere = fakeGitHub({
    removals: [['hold:audit-config']],
    runs: [NEW_HEAD, OLD_HEAD],
    after: [CONFIG_CHANGE, WEBSOCKET_CHANGE],
  });
  assert.deepEqual(await removedHoldsFor(elsewhere.github), ['hold:audit-config']);
});

test('removedHolds: only a marker for this PR, set by the removal, counts as labeled', async () => {
  for (const marker of [applied(47531, '2026-12-14T21:00:00Z'), applied(4753), { ...applied(47531), context: 'other' }]) {
    const { github } = fakeGitHub({ removals: [['hold:audit-config']], statuses: { [OLD_HEAD]: [marker] } });
    assert.deepEqual(await removedHoldsFor(github), []);
  }
  const pending = { context: 'check-hold-label', description: 'Waiting for the wiki labeler', created_at: LABELED_AT };
  const { github } = fakeGitHub({ removals: [['hold:audit-config']], statuses: { [OLD_HEAD]: [pending] } });
  assert.deepEqual(await removedHoldsFor(github), []);
});

test('removedHolds: a hold a non-committer PR author removed comes back', async () => {
  for (const options of [{ authorPermission: 'read' }, { authorPermission: 'none' }, { fail: 'permission' }]) {
    const { github, calls } = fakeGitHub({ removals: [['hold:audit-config', 'User', REMOVED_AT, 'author']], ...options });
    assert.deepEqual(await removedHoldsFor(github), []);
    assert.deepEqual(calls.permission, ['author']);
    assert.deepEqual(calls.compare, []);
  }
});

test('removedHolds: a hold a committer PR author removed stays off', async () => {
  for (const authorPermission of ['write', 'admin']) {
    const { github, calls } = fakeGitHub({
      removals: [['hold:audit-config', 'User', REMOVED_AT, 'author'], ['hold:audit-gha', 'User', REMOVED_AT, 'author']],
      authorPermission,
    });
    assert.deepEqual(await removedHoldsFor(github), ['hold:audit-config', 'hold:audit-gha']);
    // One permission lookup per pass, however many holds the author removed.
    assert.deepEqual(calls.permission, ['author']);
  }
  // Their own PR's change under the hold's paths still brings it back.
  const { github } = fakeGitHub({
    removals: [['hold:audit-config', 'User', REMOVED_AT, 'author']],
    authorPermission: 'write',
    after: [{ ...CONFIG_CHANGE, patch: `${CONFIG_CHANGE.patch}\n+NEW = 3` }],
  });
  assert.deepEqual(await removedHoldsFor(github), []);
});

test('removedHolds: a reviewer removal needs no permission lookup', async () => {
  const { github, calls } = fakeGitHub({ removals: [['hold:audit-config']] });
  assert.deepEqual(await removedHoldsFor(github), ['hold:audit-config']);
  assert.deepEqual(calls.permission, []);
});

test('removedHolds: a line moved to another function brings it back', async () => {
  const { github } = fakeGitHub({
    removals: [['hold:audit-config']],
    before: [{ ...CONFIG_CHANGE, patch: '@@ -10,3 +10,4 @@ def guarded():\n context\n+    return True\n context' }],
    after: [{ ...CONFIG_CHANGE, patch: '@@ -30,3 +30,4 @@ def public_endpoint():\n context\n+    return True\n context' }],
  });
  assert.deepEqual(await removedHoldsFor(github), []);
});

for (const fail of ['graphql', 'runs', 'statuses', 'compare']) {
  test(`removedHolds: re-adds the hold when the ${fail} call fails`, async () => {
    const { github } = fakeGitHub({ removals: [['hold:audit-config']], fail });
    assert.deepEqual(await removedHoldsFor(github), []);
  });
}

test('removedHolds: re-adds the hold when no trigger run or too many files are found', async () => {
  const noRun = fakeGitHub({ removals: [['hold:audit-config']] }).github;
  noRun.rest.actions.listWorkflowRuns = async () => ({ data: { workflow_runs: [] } });
  assert.deepEqual(await removedHoldsFor(noRun), []);
  const many = Array.from({ length: 300 }, (_, index) => ({ filename: `docs/${index}.md`, status: 'added', patch: '+x' }));
  const tooMany = fakeGitHub({ removals: [['hold:audit-config']], after: [CONFIG_CHANGE, ...many] }).github;
  assert.deepEqual(await removedHoldsFor(tooMany), []);
});

// The PR of `fakeGitHub`, with its changed files and labels, for
// `syncPathLabels`. Records the label calls.
function fakePull({ files = ['superset/config.py'], labels = [], ...removal } = {}) {
  const { github, calls } = fakeGitHub({ labels, ...removal });
  const labelCalls = [];
  github.paginate = async (method, args) => method(args);
  github.rest.pulls = { listFiles: async () => files.map(filename => ({ filename })) };
  github.rest.issues = {
    listLabelsOnIssue: async () => labels.map(name => ({ name })),
    addLabels: async ({ issue_number, labels: added }) => labelCalls.push(['add', issue_number, added]),
    removeLabel: async ({ issue_number, name }) => {
      labelCalls.push(['remove', issue_number, name]);
      if (removal.gone === name) throw Object.assign(new Error('Label does not exist'), { status: 404 });
      if (removal.denied === name) throw Object.assign(new Error('Forbidden'), { status: 403 });
    },
  };
  return { github, calls, labelCalls };
}
const syncFor = (github, options = {}) =>
  wiki.syncPathLabels(
    { github, context: { repo: { owner: 'apache', repo: 'superset' } }, core: quietCore },
    { rules: RULES, pull: { number: 47531, sha: NEW_HEAD }, ...options },
  );

test('syncPathLabels: adds the labels whose paths match and removes the ones that stopped matching', async () => {
  const { github, labelCalls } = fakePull({
    files: ['superset/config.py', 'README.md'],
    labels: ['hold:audit-gha', 'doc', 'size/XL', 'hold!'],
  });
  const result = await syncFor(github);
  assert.deepEqual(result, { added: ['hold:audit-config'], removed: ['hold:audit-gha', 'doc'], keptOff: [] });
  // Labels outside the rules ("size/XL", "hold!") are never touched.
  assert.deepEqual(labelCalls, [
    ['add', 47531, ['hold:audit-config']],
    ['remove', 47531, 'hold:audit-gha'],
    ['remove', 47531, 'doc'],
  ]);
});

test('syncPathLabels: changes nothing when the labels already match', async () => {
  const { github, labelCalls } = fakePull({ labels: ['hold:audit-config', 'other'] });
  assert.deepEqual(await syncFor(github), { added: [], removed: [], keptOff: [] });
  assert.deepEqual(labelCalls, []);
});

test('syncPathLabels: a hold a reviewer cleared stays off, while other labels still sync', async () => {
  const { github, labelCalls } = fakePull({
    files: ['superset/config.py', 'docs/x.md'],
    labels: ['hold:audit-gha'],
    removals: [['hold:audit-config']],
  });
  const result = await syncFor(github);
  assert.deepEqual(result, { added: ['doc'], removed: ['hold:audit-gha'], keptOff: ['hold:audit-config'] });
  assert.deepEqual(labelCalls, [['add', 47531, ['doc']], ['remove', 47531, 'hold:audit-gha']]);
});

test('syncPathLabels: a cleared hold comes back when the PR\'s change under its paths differs', async () => {
  const { github, labelCalls } = fakePull({
    removals: [['hold:audit-config']],
    after: [{ ...CONFIG_CHANGE, patch: `${CONFIG_CHANGE.patch}\n+NEW = 3` }],
  });
  assert.deepEqual((await syncFor(github)).added, ['hold:audit-config']);
  assert.deepEqual(labelCalls, [['add', 47531, ['hold:audit-config']]]);
});

test('syncPathLabels: write false reports the changes and makes none', async () => {
  const { github, labelCalls } = fakePull({ labels: ['doc'] });
  const result = await syncFor(github, { write: false });
  assert.deepEqual(result, { added: ['hold:audit-config'], removed: ['doc'], keptOff: [] });
  assert.deepEqual(labelCalls, []);
});

test('syncPathLabels: a PR without changed files keeps its labels', async () => {
  const { github, labelCalls } = fakePull({ files: [], labels: ['hold:audit-gha'] });
  assert.deepEqual(await syncFor(github), { added: [], removed: [], keptOff: [] });
  assert.deepEqual(labelCalls, []);
});

test('syncPathLabels: a label already gone is fine, any other failure throws', async () => {
  const gone = fakePull({ labels: ['doc'], gone: 'doc' });
  assert.deepEqual((await syncFor(gone.github)).removed, ['doc']);
  const denied = fakePull({ labels: ['doc'], denied: 'doc' });
  await assert.rejects(syncFor(denied.github), /Forbidden/);
});

test('labelPaths: reads the page, labels the PR and outputs the reviewers', async () => {
  const original = global.fetch;
  global.fetch = async () => ({ ok: true, text: async () => '## hold:audit-config\n- `superset/config.py`\n- @Alice\n' });
  const { github, labelCalls } = fakePull();
  const outputs = {};
  const core = { ...quietCore, setOutput: (name, value) => { outputs[name] = value; } };
  const step = { github, context: { repo: { owner: 'apache', repo: 'superset' } }, core };
  try {
    await wiki.labelPaths(step, { required: ['holds'], pull: { number: 47531, sha: NEW_HEAD } });
    assert.deepEqual(labelCalls, [['add', 47531, ['hold:audit-config']]]);
    assert.deepEqual(JSON.parse(outputs.reviewers), { 'hold:audit-config': ['alice'] });

    // A page without rules must fail the step: syncing against no rules
    // would say every hold may go.
    global.fetch = async () => ({ ok: true, text: async () => 'nothing here\n' });
    await assert.rejects(wiki.labelPaths(step, { required: ['holds'], pull: { number: 47531, sha: NEW_HEAD } }), /No rules found/);
    global.fetch = async () => ({ ok: false, status: 503 });
    await assert.rejects(wiki.labelPaths(step, { required: ['holds'], pull: { number: 47531, sha: NEW_HEAD } }), /HTTP 503/);
    assert.equal(labelCalls.length, 1);
  } finally {
    global.fetch = original;
  }
});

// ---------------------------------------------------------------------------
// Parity with actions/labeler, which applied these labels before
// `syncPathLabels` did and still applies the ones in .github/labeler.yml.
// The test runs the action's own bundle against a stand-in for the GitHub
// API and expects the same labels on every PR. LABELER_DIST is the path of
// `dist/index.js` in a checkout of actions/labeler at the commit the
// workflows pin; the ci-scripts-test job sets it.
// ---------------------------------------------------------------------------

const WORKFLOWS = path.join(__dirname, '../workflows');
const workflow = name => fs.readFileSync(path.join(WORKFLOWS, name), 'utf8');

test('the labeler the parity test runs is the one the workflows pin', () => {
  const pins = ['wiki-labeler.yml', 'pr-sweep.yml'].flatMap(name =>
    [...workflow(name).matchAll(/uses: actions\/labeler@([0-9a-f]{40})/g)].map(match => match[1]));
  assert.ok(pins.length >= 2, 'both workflows use actions/labeler');
  const checkout = /repository: actions\/labeler\n\s+ref: ([0-9a-f]{40})/.exec(workflow('wiki-labels-lint.yml'));
  assert.ok(checkout, 'ci-scripts-test checks out actions/labeler');
  assert.deepEqual([...new Set(pins)], [checkout[1]]);
  assert.match(workflow('wiki-labels-lint.yml'), /LABELER_DIST: /);
});

// The Audit-Hold-Paths page as it stood when this was written, plus one
// label per extra glob, to cover the syntax the page's editing notes allow.
const PAGE_RULES = wiki.parse('holds', fs.readFileSync(path.join(__dirname, 'fixtures/Audit-Hold-Paths.md'), 'utf8')).rules;
const EXTRA_GLOBS = [
  '**', '*', '*.md', '**/*.md', '.*', '**/.*', '.github/*', '.github/**/*.yml', '**/workflows/**', 'superset/*/*.py',
  'superset/**/config.py', '**/config.py', 'superset/config.p?', 'superset/config.py?', 'super*/**', '*/**', '**/*',
  'docs/**/*', 'docs/**/**', '**/**/x', 'a**b', '**a', 'a**', '**.py', 'superset-*/**', '*-frontend/**/*.geojson',
  'scripts', 'scripts/*', 'README.md', '???', '?*/?*', '**/__init__.py', 'superset/extensions/*', '.asf.yam?',
  'superset/**/*.*', '**/*.*.*', '*.*', '.*/**', '**/.*/**',
];
const PARITY_RULES = new Map([...PAGE_RULES, ...EXTRA_GLOBS.map((glob, index) => [`glob-${index}`, [glob]])]);
const ALL_LABELS = [...PARITY_RULES.keys()];
// Each PR starts with the labels listed, so removals are compared too: all
// of the rules' labels, none, or a mix with labels the rules do not name.
const PARITY_PULLS = [
  ['.github/workflows/pr-sweep.yml'],
  ['.github/CODEOWNERS'],
  ['.github'],
  ['.asf.yaml'],
  ['.asf.yaml.bak', 'docs/.asf.yaml'],
  ['scripts/build_docker.py'],
  ['scripts'],
  ['myscripts/x.sh', 'superset/scripts/x.sh'],
  ['superset/config.py'],
  ['superset/config.pyc', 'superset/configxpy', 'superset_config.py', 'docker/superset/config.py'],
  ['superset/extensions/__init__.py'],
  ['superset/extensions'],
  ['superset/extensions/a/b/c.py', 'README.md'],
  ['superset-extensions-cli/setup.py'],
  ['superset-frontend/src/extensions/a/b.ts'],
  ['docs/developer_docs/extensions/index.mdx'],
  ['docs/developer_docs/extensions.md', 'docs/docs/x.md'],
  ['countries.geojson'],
  ['superset-frontend/plugins/legacy-plugin-chart-country-map/src/countries/usa.geojson'],
  ['a/b/c/d/notebook.ipynb'],
  ['a.geojson.txt', 'geojson', 'x.ipynb/readme'],
  ['superset-frontend/plugins/plugin-chart-country-map/scripts/build.py'],
  ['superset-frontend/plugins/plugin-chart-country-map'],
  ['README.md'],
  ['.gitignore', '.pre-commit-config.yaml'],
  ['superset/.hidden/x.py', '.hidden/superset/config.py'],
  ['a', 'ab', 'abc', 'a/b', 'a/b/x', 'x'],
  ['superset/views/api.py', 'superset/a.b.c', 'superset-frontend/x/y/z.geojson'],
  ['tests/unit_tests/__init__.py', 'superset/a/config.py', 'superset/config.py/x'],
  ['superset/config.py', 'scripts/x', '.github/x', '.asf.yaml', 'm.geojson', 'superset/extensions/x'],
  // Filenames with newlines, which git and the API both allow.
  ['scripts/a\nb.py'],
  ['a\nb'],
  ['\n', 'docs/\n', '.github/workflows/x\n.yml'],
  ['superset/config.py\n', 'superset/\nconfig.py', 'superset/extensions/a\n/b\n.py'],
  ['docs/a\nb/c.md', 'x\ny.geojson', 'a/b\n/c/x', '.asf.yam\n'],
  ['superset/a\r\nb/config.py', '\n.hidden', 'scripts\n/x'],
].map((files, index) => ({
  number: index + 1,
  files,
  labels: [ALL_LABELS, [], ['size/M', 'hold!', ...ALL_LABELS.filter((_, at) => at % 2)]][index % 3],
}));

/** Run the actions/labeler bundle on PARITY_PULLS; returns PR -> labels afterwards. */
async function runLabeler(dist) {
  const labels = new Map(PARITY_PULLS.map(pull => [pull.number, pull.labels]));
  const server = http.createServer((request, response) => {
    let body = '';
    request.on('data', chunk => { body += chunk; });
    request.on('end', () => {
      const match = /^\/repos\/apache\/superset\/(pulls|issues)\/(\d+)(\/files|\/labels)?(?:\?.*)?$/.exec(request.url);
      const pull = match && PARITY_PULLS.find(each => each.number === Number(match[2]));
      const named = pull && labels.get(pull.number).map(name => ({ name }));
      let result;
      if (pull && request.method === 'GET' && match[1] === 'pulls' && !match[3]) {
        result = { number: pull.number, labels: named };
      } else if (pull && request.method === 'GET' && match[3] === '/files') {
        result = pull.files.map(filename => ({ filename }));
      } else if (pull && request.method === 'PUT' && match[3] === '/labels') {
        labels.set(pull.number, JSON.parse(body).labels);
        result = JSON.parse(body).labels.map(name => ({ name }));
      }
      response.writeHead(result ? 200 : 404, { 'content-type': 'application/json' });
      response.end(JSON.stringify(result ?? { message: `unexpected ${request.method} ${request.url}` }));
    });
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'labeler-parity-'));
  try {
    const config = path.join(temp, 'config.yml');
    fs.writeFileSync(config, JSON.stringify(wiki.labelerConfig(PARITY_RULES)));
    fs.writeFileSync(path.join(temp, 'output'), '');
    const child = spawn(process.execPath, [dist], {
      cwd: temp,
      env: {
        PATH: process.env.PATH,
        GITHUB_API_URL: `http://127.0.0.1:${server.address().port}`,
        GITHUB_REPOSITORY: 'apache/superset',
        GITHUB_OUTPUT: path.join(temp, 'output'),
        'INPUT_REPO-TOKEN': 'not-a-token',
        'INPUT_CONFIGURATION-PATH': config,
        'INPUT_SYNC-LABELS': 'true',
        'INPUT_DOT': 'true',
        'INPUT_PR-NUMBER': PARITY_PULLS.map(pull => pull.number).join('\n'),
      },
    });
    let log = '';
    child.stdout.on('data', chunk => { log += chunk; });
    child.stderr.on('data', chunk => { log += chunk; });
    const code = await new Promise(resolve => child.on('close', resolve));
    assert.equal(code, 0, log);
    assert.doesNotMatch(log, /::(error|warning)/, log);
  } finally {
    server.close();
    fs.rmSync(temp, { recursive: true, force: true });
  }
  return labels;
}

/** The labels `syncPathLabels` leaves on one of PARITY_PULLS. */
async function runSync(pull) {
  const labels = new Set(pull.labels);
  const github = {
    graphql: async () => ({
      repository: { pullRequest: { author: { login: 'author' }, labels: { nodes: [] }, timelineItems: { nodes: [] } } },
    }),
    paginate: async (method, args) => method(args),
    rest: {
      pulls: { listFiles: async () => pull.files.map(filename => ({ filename })) },
      issues: {
        listLabelsOnIssue: async () => [...labels].map(name => ({ name })),
        addLabels: async ({ labels: added }) => added.forEach(name => labels.add(name)),
        removeLabel: async ({ name }) => labels.delete(name),
      },
    },
  };
  await wiki.syncPathLabels(
    { github, context: { repo: { owner: 'apache', repo: 'superset' } }, core: quietCore },
    { rules: PARITY_RULES, pull: { number: pull.number, sha: NEW_HEAD } },
  );
  return labels;
}

test('syncPathLabels leaves the labels actions/labeler leaves, for the wiki page\'s rules', {
  skip: process.env.LABELER_DIST ? false : 'LABELER_DIST is not set (the ci-scripts-test job sets it)',
}, async () => {
  assert.ok(PAGE_RULES.size >= 6, 'the fixture page has its rules');
  const theirs = await runLabeler(process.env.LABELER_DIST);
  let applied = 0;
  for (const pull of PARITY_PULLS) {
    const ours = await runSync(pull);
    assert.deepEqual([...ours].sort(), [...theirs.get(pull.number)].sort(), `#${pull.number}: ${pull.files.join(', ')}`);
    applied += ALL_LABELS.filter(label => ours.has(label)).length;
  }
  // Guards against a run where nothing matched, or everything did.
  assert.ok(applied > 100 && applied < PARITY_PULLS.length * ALL_LABELS.length - 100, `${applied} labels applied`);
});
