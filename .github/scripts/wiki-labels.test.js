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

test('actions/labeler option names are reserved regardless of case', () => {
  const names = [
    'max-files-changed',
    'changed-files-labels-limit',
    'Max-Files-Changed',
    'CHANGED-FILES-LABELS-LIMIT',
  ];
  for (const name of names) {
    assert.equal(wiki.isReserved('paths', name), true, name);
  }
  assert.equal(wiki.isReserved('paths', 'max-files'), false);
  const page =
    '## doc\n- `docs/**`\n## max-files-changed\n- `a/**`\n## Changed-Files-Labels-Limit\n- `b/**`\n';
  const { rules, problems } = wiki.parse('paths', page);
  assert.deepEqual([...rules.keys()], ['doc']);
  assert.deepEqual(problems.map(problem => problem.line), [3, 5]);
});

test('the path labels page names its own labels, minus the reserved ones', () => {
  const page = '## doc\n- `docs/**`\n## brand-new\n- `x/**`\n## hold!\n- `y/**`\n## utsc2026\n- `z/**`\n';
  const { rules, problems } = wiki.parse('paths', page);
  assert.deepEqual([...rules.keys()], ['doc', 'brand-new']);
  assert.deepEqual(problems.map(problem => problem.line), [5, 7]);
});

test('the path labels page rejects names GitHub would refuse and matches reserved names regardless of case', () => {
  const long = 'x'.repeat(51);
  const page = `## ${long}\n- \`a/**\`\n## ${'y'.repeat(50)}\n- \`b/**\`\n## UTSC2026\n- \`c/**\`\n## \`\`\n- \`d/**\`\n`;
  const { rules, problems } = wiki.parse('paths', page);
  assert.deepEqual([...rules.keys()], ['y'.repeat(50)]);
  assert.deepEqual(problems.map(problem => problem.line), [1, 5, 7]);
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
  // Syntax this does not read counts as a match.
  assert.equal(wiki.globMatches('superset/{a,b}.py', 'docs/x.md'), true);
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

test('writePathConfig writes the informational path labels to their own file', async () => {
  const fs = require('node:fs');
  const os = require('node:os');
  const path = require('node:path');
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'wiki-labels-'));
  const saved = { fetch: global.fetch, temp: process.env.RUNNER_TEMP };
  process.env.RUNNER_TEMP = temp;
  const outputs = {};
  const core = { setOutput: (name, value) => (outputs[name] = value), warning: () => {} };
  const context = { repo: { owner: 'o', repo: 'r' } };
  try {
    global.fetch = async () => ({ ok: true, status: 200, text: async () => '## doc\n- `docs/**`\n' });
    await wiki.writePathConfig({ github: null, context, core }, { required: [], optional: ['paths'], file: 'info.yml' });
    assert.equal(outputs.config, path.join(temp, 'info.yml'));
    assert.equal(outputs.labels, '1');
    assert.deepEqual(Object.keys(JSON.parse(fs.readFileSync(outputs.config, 'utf8'))), ['doc']);

    // An unreadable Path-Labels page only warns and writes an empty config.
    global.fetch = async () => ({ ok: false, status: 404, text: async () => '' });
    await wiki.writePathConfig({ github: null, context, core }, { required: [], optional: ['paths'], file: 'info.yml' });
    assert.equal(outputs.labels, '0');
    assert.deepEqual(JSON.parse(fs.readFileSync(outputs.config, 'utf8')), {});
  } finally {
    global.fetch = saved.fetch;
    if (saved.temp === undefined) delete process.env.RUNNER_TEMP;
    else process.env.RUNNER_TEMP = saved.temp;
    fs.rmSync(temp, { recursive: true, force: true });
  }
});
