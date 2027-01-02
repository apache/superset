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
    '## hold:audit-x\n- `two words`\n- /absolute/**\n- ./relative\n- ok/**\n- @someone\n',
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
    '## hold:audit-a\n## hold:audit-b\n- `b/**`\n## hold:audit-b\n- `c/**`\n- @someone\n',
  );
  assert.deepEqual([...rules], [['hold:audit-b', ['b/**', 'c/**']]]);
  assert.equal(problems.length, 2);
  assert.equal(wiki.parse('holds', 'just prose').problems.length, 1);
});

test('reports a hold section with no reviewers, since only an author with write access could clear it', () => {
  const { rules, problems } = wiki.parse(
    'holds',
    '## hold:audit-a\n- `a/**`\n## hold:audit-b\n- `b/**`\n## hold:audit-b\n- `c/**`\nReviewers:\n- @someone\n',
  );
  assert.deepEqual([...rules.keys()], ['hold:audit-a', 'hold:audit-b']);
  // hold:audit-b has reviewers in its second section; it is reported once, as a duplicate.
  assert.deepEqual(problems.map(({ line, message }) => [line, /lists no reviewers/.test(message)]), [[5, false], [1, true]]);
  assert.equal(problems[1].message, '"hold:audit-a" lists no reviewers, so only a PR author with write access can clear it. Add a "Reviewers:" list.');
  // A roster needs none.
  assert.deepEqual(wiki.parse('rosters', '## utsc2026\n- student\n').problems, []);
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
// The PR's edit to the same file, after another commit changed it.
const CONFIG_CHANGE_EDITED = { ...CONFIG_CHANGE, patch: `${CONFIG_CHANGE.patch}\n+NEW = 3` };
const WEBSOCKET_CHANGE = { filename: 'superset-websocket/README.md', status: 'modified', patch: '@@ -1 +1 @@\n-a\n+b' };
// What the PR query returns about the branches, in every stand-in.
const PR_REFS = { baseRefName: 'master', headRefName: 'feature', headRepository: { nameWithOwner: 'someone/superset' } };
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
            ...PR_REFS,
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
// `reviewer` is on the wiki's reviewer list for both holds; so is `author`,
// which must not let a PR author without write access clear a hold on their
// own PR.
const REVIEWERS = new Map([
  ['hold:audit-config', ['reviewer', 'author']],
  ['hold:audit-gha', ['reviewer']],
]);
const removedHoldsFor = (github, reviewers = REVIEWERS) =>
  wiki.removedHolds(
    { github, context: { repo: { owner: 'apache', repo: 'superset' } }, core: quietCore },
    { number: 47531, sha: NEW_HEAD, rules: RULES, reviewers },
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

test('removedHolds: a hold removed by someone not on its reviewer list comes back', async () => {
  // Write access counts for the PR's author only, so it is not looked up.
  const { github, calls } = fakeGitHub({ removals: [['hold:audit-config', 'User', REMOVED_AT, 'stranger']], authorPermission: 'write' });
  assert.deepEqual(await removedHoldsFor(github), []);
  assert.deepEqual(calls.compare, []);
  assert.deepEqual(calls.permission, []);
  // Handles on the wiki are lowercase; the login's case does not matter.
  const mixedCase = fakeGitHub({ removals: [['hold:audit-config', 'User', REMOVED_AT, 'Reviewer']] }).github;
  assert.deepEqual(await removedHoldsFor(mixedCase), ['hold:audit-config']);
  // A section with no reviewers listed can be cleared only by an author
  // with write access.
  const unlisted = fakeGitHub({ removals: [['hold:audit-config']] }).github;
  assert.deepEqual(await removedHoldsFor(unlisted, new Map()), []);
  const ownPr = fakeGitHub({ removals: [['hold:audit-config', 'User', REMOVED_AT, 'author']], authorPermission: 'write' }).github;
  assert.deepEqual(await removedHoldsFor(ownPr, new Map()), ['hold:audit-config']);
});

test('mayClear: a listed reviewer or an author with write access, and only a person', () => {
  const user = login => ({ __typename: 'User', login });
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-config', user('Reviewer'), 'author'), true);
  // The author: write access decides, whether or not the wiki lists them.
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-config', user('author'), 'Author'), false);
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-config', user('author'), 'Author', false), false);
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-config', user('author'), 'Author', true), true);
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-gha', user('author'), 'author', true), true);
  assert.equal(wiki.mayClear(new Map(), 'hold:audit-gha', user('author'), 'author', true), true);
  // Anyone else must be listed, write access or not.
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-gha', user('stranger'), 'author', true), false);
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-config', { __typename: 'Bot', login: 'author' }, 'author', true), false);
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-gha', user('stranger'), 'author'), false);
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-other', user('reviewer'), 'author'), false);
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-config', { __typename: 'Bot', login: 'reviewer' }, 'author'), false);
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-config', null, 'author'), false);
});

test('removedHolds: re-adds the hold when no trigger run or too many files are found', async () => {
  const noRun = fakeGitHub({ removals: [['hold:audit-config']] }).github;
  noRun.rest.actions.listWorkflowRuns = async () => ({ data: { workflow_runs: [] } });
  assert.deepEqual(await removedHoldsFor(noRun), []);
  const many = Array.from({ length: 300 }, (_, index) => ({ filename: `docs/${index}.md`, status: 'added', patch: '+x' }));
  const tooMany = fakeGitHub({ removals: [['hold:audit-config']], after: [CONFIG_CHANGE, ...many] }).github;
  assert.deepEqual(await removedHoldsFor(tooMany), []);
});

// unclearedHolds reads the PR's label removals with GraphQL, the
// Audit-Hold-Paths page with fetch (unless it is handed the page), and the
// PR's files with the REST API.
const HOLD_PAGE = `---
## hold:audit-config
- \`superset/config.py\`
Reviewers:
- @Reviewer
- @author

## hold:audit-gha
- \`.github/**\`
Reviewers:
- @reviewer
`;
const PARSED_PAGE = wiki.parse('holds', HOLD_PAGE);
const CONTEXT = { repo: { owner: 'apache', repo: 'superset' }, serverUrl: 'https://github.com', runId: 1 };

// Runs `body` with `fetch` answering every request with `page`, or with
// `rosters` for the Label-Rosters page when that is given.
async function withWiki({ page = HOLD_PAGE, rosters = null, fail = false, calls = { wiki: 0 } }, body) {
  const saved = [global.fetch, global.setTimeout];
  global.fetch = async url => {
    calls.wiki += 1;
    const text = rosters !== null && String(url).includes('Label-Rosters') ? rosters : page;
    return fail ? { ok: false, status: 500 } : { ok: true, status: 200, text: async () => text };
  };
  // No waiting between the retries of a failed read.
  global.setTimeout = callback => callback();
  try {
    return await body();
  } finally {
    [global.fetch, global.setTimeout] = saved;
  }
}

function fakeUncleared({
  labels = [],
  removals = [],
  files = ['superset/config.py'],
  page = HOLD_PAGE,
  fail = null,
  events = null,
  authorPermission = 'read',
  // What a second look at a removal finds, as in fakeGitHub.
  ...lookups
} = {}) {
  const calls = { files: 0, wiki: 0, permission: [] };
  const looked = fakeGitHub(lookups).github.rest;
  const github = {
    graphql: async () => {
      if (fail === 'graphql') throw new Error('graphql down');
      return {
        repository: {
          pullRequest: {
            author: { login: 'Author' },
            ...PR_REFS,
            labels: { nodes: labels.map(name => ({ name })) },
            timelineItems: {
              nodes: events ?? removals.map(([name, login, actor = 'User']) => ({
                createdAt: REMOVED_AT,
                label: { name },
                actor: login === null ? null : { __typename: actor, login },
              })),
            },
          },
        },
      };
    },
    paginate: async (method, params) => {
      assert.equal(method, github.rest.pulls.listFiles);
      assert.equal(params.pull_number, 47531);
      calls.files += 1;
      if (fail === 'files') throw new Error('files down');
      return files.map(file => (typeof file === 'string' ? { filename: file } : file));
    },
    rest: {
      pulls: { listFiles: () => {} },
      actions: looked.actions,
      repos: {
        ...looked.repos,
        getCollaboratorPermissionLevel: async ({ username }) => {
          calls.permission.push(username);
          if (fail === 'permission') throw new Error('permission down');
          return { data: { permission: authorPermission } };
        },
      },
    },
  };
  // `options.page` hands unclearedHolds the parsed page, as a full pass does.
  const run = (options = {}) => withWiki({ page, fail: fail === 'wiki', calls }, () =>
    wiki.unclearedHolds({ github, context: CONTEXT, core: quietCore }, { number: 47531, ...options }));
  return { run, calls };
}
const reasons = entries => entries.map(({ label, reason }) => [label, reason]);
const OTHER_REMOVAL = { createdAt: REMOVED_AT, label: { name: 'size/XL' }, actor: { __typename: 'User', login: 'reviewer' } };

test('unclearedHolds: a hold cleared by a listed reviewer passes', async () => {
  const { run } = fakeUncleared({ removals: [['hold:audit-config', 'reviewer']] });
  assert.deepEqual(await run(), []);
  assert.deepEqual(await run({ page: PARSED_PAGE }), []);
});

test('unclearedHolds: a hold an author without write access or an unlisted person removed is reported, with who can clear it', async () => {
  for (const options of [{ authorPermission: 'read' }, { authorPermission: 'none' }]) {
    const byAuthor = fakeUncleared({ removals: [['hold:audit-config', 'author']], ...options });
    assert.deepEqual(await byAuthor.run(), [{
      label: 'hold:audit-config',
      reason: 'removed by @author, the PR author, without write access',
      reviewers: ['reviewer', 'author'],
    }]);
    assert.deepEqual(byAuthor.calls.permission, ['Author']);
  }
  // A failed lookup puts the hold back too, without saying the author lacks access.
  const unconfirmed = fakeUncleared({ removals: [['hold:audit-config', 'author']], fail: 'permission' });
  assert.deepEqual(reasons(await unconfirmed.run()), [
    ['hold:audit-config', 'removed by @author, the PR author, whose write access could not be confirmed'],
  ]);
  assert.deepEqual(unconfirmed.calls.permission, ['Author']);
  // Write access counts for the PR's author only, so it is not looked up.
  const byStranger = fakeUncleared({ removals: [['hold:audit-config', 'stranger']], authorPermission: 'write' });
  assert.deepEqual(reasons(await byStranger.run()), [['hold:audit-config', 'removed by @stranger, not a listed reviewer']]);
  assert.deepEqual(byStranger.calls.permission, []);
  const byGhost = fakeUncleared({ removals: [['hold:audit-config', null]] });
  assert.deepEqual(reasons(await byGhost.run()), [['hold:audit-config', 'removed by an unknown account']]);
});

test('unclearedHolds: a hold an author with write access removed from their own PR passes', async () => {
  for (const authorPermission of ['write', 'admin']) {
    // `author` is listed for hold:audit-config and not for hold:audit-gha.
    const { run, calls } = fakeUncleared({
      removals: [['hold:audit-config', 'author'], ['hold:audit-gha', 'author']],
      files: ['superset/config.py', '.github/x.yml'],
      authorPermission,
    });
    assert.deepEqual(await run(), []);
    // One permission lookup per PR, however many holds the author removed.
    assert.deepEqual(calls.permission, ['Author']);
  }
  // A reviewer's removal needs no lookup.
  const byReviewer = fakeUncleared({ removals: [['hold:audit-config', 'reviewer']] });
  assert.deepEqual(await byReviewer.run(), []);
  assert.deepEqual(byReviewer.calls.permission, []);
  // A full pass still reports their hold when their change under its paths moved on.
  const changed = fakeUncleared({ removals: [['hold:audit-config', 'author']], authorPermission: 'write' });
  assert.equal((await changed.run({ page: PARSED_PAGE, keptOff: [] })).length, 1);
});

test('unclearedHolds: a removal by any bot, the workflow token included, does not clear a hold', async () => {
  for (const login of ['github-actions', 'github-actions[bot]', 'some-app']) {
    const { run } = fakeUncleared({ removals: [['hold:audit-config', login, 'Bot']] });
    assert.deepEqual(reasons(await run()), [['hold:audit-config', `removed by @${login}, not a listed reviewer`]]);
  }
  // The labeler's own removals are for a PR that stopped changing the paths.
  const stopped = fakeUncleared({ removals: [['hold:audit-config', 'github-actions', 'Bot']], files: ['docs/x.md'] });
  assert.deepEqual(await stopped.run(), []);
});

test('unclearedHolds: a hold that was never applied is reported when the page is given', async () => {
  const never = fakeUncleared({ files: ['.github/workflows/x.yml'] });
  assert.deepEqual(reasons(await never.run({ page: PARSED_PAGE })), [['hold:audit-gha', 'never applied']]);
  // A file renamed out of a held path still needs the hold.
  const renamedOut = fakeUncleared({ files: [{ filename: 'tools/x.yml', previous_filename: '.github/x.yml' }] });
  assert.deepEqual(reasons(await renamedOut.run({ page: PARSED_PAGE })), [['hold:audit-gha', 'never applied']]);
  const onPr = fakeUncleared({ labels: ['hold:audit-gha'], files: ['.github/workflows/x.yml'] });
  assert.deepEqual(await onPr.run({ page: PARSED_PAGE }), []);
  const elsewhere = fakeUncleared({ files: ['docs/x.md'] });
  assert.deepEqual(await elsewhere.run({ page: PARSED_PAGE }), []);
});

test('unclearedHolds: a full window of removals without the hold\'s own is reported', async () => {
  const full = Array.from({ length: 100 }, () => OTHER_REMOVAL);
  const lost = fakeUncleared({ events: full });
  assert.deepEqual(reasons(await lost.run()), [
    ['hold:audit-config', 'no removal among the PR\'s latest 100 label removals (an earlier clearance may be too old to see)'],
  ]);
  assert.equal(lost.calls.wiki, 1);
  // The latest removal is in the window: it decides.
  const cleared = { ...OTHER_REMOVAL, label: { name: 'hold:audit-config' } };
  const found = fakeUncleared({ events: [...full.slice(1), cleared] });
  assert.deepEqual(await found.run(), []);
});

test('unclearedHolds: reads the wiki page itself unless it is handed the page', async () => {
  // A status-only pass checks the same things a full pass does, so it
  // can't pass while the page is unreadable, even with no removal on record.
  for (const options of [{}, { events: [OTHER_REMOVAL] }, { labels: ['hold:audit-config'], removals: [['hold:audit-config', 'stranger']] }]) {
    const { run, calls } = fakeUncleared({ ...options, fail: 'wiki' });
    await assert.rejects(run(), /Could not read/);
    assert.equal(calls.files, 0);
  }
  // Handed the page, it never fetches it.
  const given = fakeUncleared({ removals: [['hold:audit-config', 'stranger']], fail: 'wiki' });
  assert.equal((await given.run({ page: PARSED_PAGE })).length, 1);
  assert.equal(given.calls.wiki, 0);
});

test('unclearedHolds: the latest removal decides, and a label back on the PR is not reported', async () => {
  const relisted = fakeUncleared({ removals: [['hold:audit-config', 'stranger'], ['hold:audit-config', 'reviewer']] });
  assert.deepEqual(await relisted.run(), []);
  const reversed = fakeUncleared({ removals: [['hold:audit-config', 'reviewer'], ['hold:audit-config', 'stranger']] });
  assert.equal((await reversed.run()).length, 1);
  const back = fakeUncleared({ labels: ['hold:audit-config'], removals: [['hold:audit-config', 'stranger']] });
  assert.deepEqual(await back.run(), []);
});

test('unclearedHolds: only holds whose paths the PR still changes count', async () => {
  const elsewhere = fakeUncleared({ removals: [['hold:audit-config', 'stranger']], files: ['docs/x.md'] });
  assert.deepEqual(await elsewhere.run(), []);
  const renamed = fakeUncleared({
    removals: [['hold:audit-config', 'stranger']],
    files: [{ filename: 'superset/settings.py', previous_filename: 'superset/config.py' }],
  });
  assert.equal((await renamed.run()).length, 1);
  const gha = fakeUncleared({ removals: [['hold:audit-gha', 'stranger'], ['other', 'stranger']], files: ['.github/x.yml'] });
  assert.deepEqual((await gha.run()).map(({ label }) => label), ['hold:audit-gha']);
  // Past the API's file limit, every hold applies.
  const many = Array.from({ length: 3000 }, (_, index) => `docs/${index}.md`);
  const tooMany = fakeUncleared({ removals: [['hold:audit-config', 'stranger']], files: many });
  assert.deepEqual((await tooMany.run()).map(({ label }) => label), ['hold:audit-config', 'hold:audit-gha']);
});

test('unclearedHolds: in a full pass, a cleared hold the pass did not keep off is looked up again', async () => {
  const cleared = { removals: [['hold:audit-config', 'reviewer']] };
  const full = { page: PARSED_PAGE, sha: NEW_HEAD };
  assert.deepEqual(await fakeUncleared(cleared).run({ ...full, keptOff: ['hold:audit-config'] }), []);
  // Removed after the pass read the removals, and the PR's change under its
  // paths is the same as at the head labeled before the removal: it stays off.
  assert.deepEqual(await fakeUncleared(cleared).run({ ...full, keptOff: [] }), []);
  // The PR's change differs since, or no labeled head is found: reported.
  for (const lookups of [{ after: [CONFIG_CHANGE_EDITED] }, { runs: [] }]) {
    assert.deepEqual(
      reasons(await fakeUncleared({ ...cleared, ...lookups }).run({ ...full, keptOff: [] })),
      [['hold:audit-config', 'its files changed since it was cleared, or the clearance could not be confirmed']],
    );
  }
});

for (const fail of ['wiki', 'graphql', 'files']) {
  test(`unclearedHolds: throws when the ${fail} read fails`, async () => {
    const { run, calls } = fakeUncleared({ removals: [['hold:audit-config', 'stranger']], fail });
    await assert.rejects(run());
    // A failed wiki read is tried three times.
    if (fail === 'wiki') assert.equal(calls.wiki, 3);
  });
}

test('holdStatus: success, a hold on the PR, and labels that were not applied', () => {
  assert.deepEqual(wiki.holdStatus({ number: 7, labeled: true }), {
    state: 'success',
    description: 'Wiki labels applied to #7, no hold label',
  });
  assert.deepEqual(wiki.holdStatus({ number: 7, labeled: true, held: ['hold:audit-gha', 'hold! on #8'] }), {
    state: 'failure',
    description: 'Wiki labels applied to #7, hold label present (hold:audit-gha, hold! on #8), merge is blocked',
  });
  const unlabeled = wiki.holdStatus({ number: 7, labeled: false, held: ['hold:audit-gha'], uncleared: [{ label: 'x', reason: 'y' }] });
  assert.equal(unlabeled.state, 'failure');
  assert.ok(unlabeled.description.startsWith('Not evaluated:'));
});

test('holdStatus: an uncleared hold fails, and the description keeps its marker and what to do', () => {
  const one = wiki.holdStatus({
    number: 47790,
    labeled: true,
    held: ['hold:audit-gha'],
    uncleared: [{ label: 'hold:audit-gha', reason: 'removed by @someone, not a listed reviewer' }],
  });
  assert.deepEqual(one, {
    state: 'failure',
    description: 'Wiki labels applied to #47790, hold:audit-gha removed by @someone, not a listed reviewer; a listed reviewer must clear it',
  });
  // Too long with the reasons: the labels alone, as many as fit.
  const long = Array.from({ length: 6 }, (_, index) => ({
    label: `hold:audit-number-${index}`,
    reason: 'removed by @someone-with-a-long-handle, not a listed reviewer',
  }));
  assert.equal(
    wiki.holdStatus({ number: 47790, labeled: true, uncleared: long.slice(0, 2) }).description,
    'Wiki labels applied to #47790, not cleared: hold:audit-number-0, hold:audit-number-1; a listed reviewer must clear it',
  );
  for (const uncleared of [long, [{ label: 'x'.repeat(300), reason: 'never applied' }]]) {
    const { state, description } = wiki.holdStatus({ number: 47790, labeled: true, uncleared });
    assert.equal(state, 'failure');
    assert.ok(description.length <= 140, description);
    assert.ok(description.startsWith('Wiki labels applied to #47790, '), description);
    assert.ok(description.endsWith('; a listed reviewer must clear it'), description);
  }
  assert.match(wiki.holdStatus({ number: 47790, labeled: true, uncleared: long }).description, /hold:audit-number-0, .*\+\d more;/);
  const manyHeld = wiki.holdStatus({ number: 47790, labeled: true, held: Array.from({ length: 12 }, (_, index) => `hold:audit-number-${index}`) });
  assert.ok(manyHeld.description.length <= 140);
  assert.match(manyHeld.description, /\+\d+ more\), merge is blocked$/);
});

// A github-script stand-in for setHoldCheck: PR 47531 at NEW_HEAD, whose
// labels start as `labels`; label removals as in fakeUncleared, and
// `remove(label, login)` takes a label off #47531 later on. It also answers
// writePathConfig and requestReviews, for the tests that run a pass's steps
// one after the other on one PR. The remaining options are fakeGitHub's, for
// a second look at a removal.
function fakeHoldCheck({ labels = [], removals = [], events = null, files = ['superset/config.py'], head = NEW_HEAD, others = [], fail = null, page = HOLD_PAGE, authorPermission = 'read', ...lookups } = {}) {
  // Each PR of the commit starts with `labels` and keeps its own from there.
  const labelsOn = new Map();
  const onPr = number => {
    if (!labelsOn.has(number)) labelsOn.set(number, new Set(labels));
    return labelsOn.get(number);
  };
  const removed = removals.map(([name, login, actor = 'User']) => ({
    createdAt: REMOVED_AT,
    label: { name },
    actor: { __typename: actor, login },
  }));
  const calls = { statuses: [], added: [], comments: [], failed: [], requested: [], wiki: 0 };
  const looked = fakeGitHub(lookups).github.rest;
  const github = {
    graphql: async (query, { number }) => ({
      repository: {
        pullRequest: {
          author: { login: 'author' },
          ...PR_REFS,
          labels: { nodes: [...onPr(number)].map(name => ({ name })) },
          timelineItems: { nodes: events ?? removed },
        },
      },
    }),
    paginate: async (method, params) => {
      if (method === github.rest.pulls.list) return [{ number: 47531, head: { sha: head } }, ...others];
      if (method === github.rest.pulls.listFiles) return files.map(file => (typeof file === 'string' ? { filename: file } : file));
      if (method === github.rest.pulls.listReviews) return [];
      if (fail === 'labels') throw new Error('labels down');
      return [...onPr(params.issue_number)].map(name => ({ name }));
    },
    rest: {
      actions: looked.actions,
      pulls: {
        get: async () => ({
          data: {
            number: 47531,
            head: { sha: head },
            draft: false,
            state: 'open',
            user: { login: 'author' },
            labels: [...onPr(47531)].map(name => ({ name })),
            requested_reviewers: [],
          },
        }),
        list: () => {},
        listFiles: () => {},
        listReviews: () => {},
        requestReviewers: async ({ pull_number, reviewers }) => {
          calls.requested.push([pull_number, reviewers]);
        },
      },
      issues: {
        listLabelsOnIssue: () => {},
        addLabels: async ({ issue_number, labels: added }) => {
          if (fail === 'addLabels') throw new Error('cannot label');
          calls.added.push([issue_number, added]);
          added.forEach(label => onPr(issue_number).add(label));
        },
        createComment: async ({ issue_number, body }) => {
          calls.comments.push([issue_number, body]);
        },
      },
      repos: {
        ...looked.repos,
        getCollaboratorPermissionLevel: async () => ({ data: { permission: authorPermission } }),
        createCommitStatus: async ({ sha, state, description, context }) => {
          assert.equal(context, 'check-hold-label');
          assert.ok(description.length <= 140);
          calls.statuses.push([sha, state, description]);
        },
      },
    },
  };
  const core = { ...quietCore, notice() {}, setFailed: message => calls.failed.push(message) };
  const run = (options = {}) => withWiki({ page, calls }, () =>
    wiki.setHoldCheck({ github, context: CONTEXT, core }, { number: 47531, sha: NEW_HEAD, labeled: true, ...options }));
  const remove = (label, login) => {
    onPr(47531).delete(label);
    removed.push({ createdAt: REMOVED_AT, label: { name: label }, actor: { __typename: 'User', login } });
  };
  // The "Request reviews" step, with the reviewers the path rules step read.
  const requestReviews = () => withWiki({ page, rosters: '', calls }, () =>
    wiki.requestReviews(
      { github, context: wiki.withPayload(CONTEXT, { pull_request: { number: 47531 } }), core },
      JSON.stringify(Object.fromEntries(wiki.parse('holds', page).reviewers)),
    ));
  return { run, calls, github, remove, requestReviews };
}
const HOLDS_OUTPUT = keptOff => JSON.stringify({
  rules: Object.fromEntries(PARSED_PAGE.rules),
  reviewers: Object.fromEntries(PARSED_PAGE.reviewers),
  keptOff,
});

test('setHoldCheck: no hold, a hold on the PR, and a hold a listed reviewer cleared', async () => {
  const none = fakeHoldCheck({ files: ['docs/x.md'] });
  assert.deepEqual(await none.run(), { state: 'success', description: 'Wiki labels applied to #47531, no hold label' });
  assert.deepEqual(none.calls.statuses, [[NEW_HEAD, 'success', 'Wiki labels applied to #47531, no hold label']]);
  const held = fakeHoldCheck({ labels: ['hold:audit-config', 'On-Hold', 'doc'] });
  assert.deepEqual(await held.run(), {
    state: 'failure',
    description: 'Wiki labels applied to #47531, hold label present (hold:audit-config, On-Hold), merge is blocked',
  });
  assert.deepEqual(held.calls.failed, []);
  const cleared = fakeHoldCheck({ removals: [['hold:audit-config', 'reviewer']] });
  assert.equal((await cleared.run()).state, 'success');
  assert.equal((await cleared.run({ holds: HOLDS_OUTPUT(['hold:audit-config']) })).state, 'success');
  assert.deepEqual(cleared.calls.added, []);
});

test('setHoldCheck: a hold the wrong person removed fails, goes back on the PR, and gets one comment', async () => {
  const { run, calls } = fakeHoldCheck({ removals: [['hold:audit-config', 'stranger']] });
  assert.deepEqual(await run(), {
    state: 'failure',
    description: 'Wiki labels applied to #47531, hold:audit-config removed by @stranger, not a listed reviewer; a listed reviewer must clear it',
  });
  assert.deepEqual(calls.added, [[47531, ['hold:audit-config']]]);
  assert.equal(calls.comments.length, 1);
  assert.match(calls.comments[0][1], /`hold:audit-config` \(removed by @stranger, not a listed reviewer\)\. Listed reviewers: `reviewer`, `author`\./);
  // The comment names reviewers without mentioning them.
  assert.doesNotMatch(calls.comments[0][1], /@reviewer/);
  assert.deepEqual(calls.failed, []);
  // The label is back, so the next pass reports an ordinary hold and adds nothing.
  assert.match((await run()).description, /hold label present \(hold:audit-config\)/);
  assert.equal(calls.added.length, 1);
  assert.equal(calls.comments.length, 1);
});

test('setHoldCheck: an author clears a hold on their own PR only with write access', async () => {
  const committer = fakeHoldCheck({ removals: [['hold:audit-config', 'author']], authorPermission: 'write' });
  assert.deepEqual(await committer.run(), { state: 'success', description: 'Wiki labels applied to #47531, no hold label' });
  assert.deepEqual(committer.calls.added, []);
  const other = fakeHoldCheck({ removals: [['hold:audit-config', 'author']] });
  assert.deepEqual(await other.run(), {
    state: 'failure',
    description: 'Wiki labels applied to #47531, hold:audit-config removed by @author, the PR author, without write access; a listed reviewer must clear it',
  });
  assert.deepEqual(other.calls.added, [[47531, ['hold:audit-config']]]);
  assert.match(other.calls.comments[0][1], /so can the PR's author when they have write access/);
});

test('setHoldCheck: a full pass applies a hold the labeler missed, from the page it was given', async () => {
  const { run, calls } = fakeHoldCheck({ files: ['.github/workflows/x.yml'] });
  const status = await run({ holds: HOLDS_OUTPUT([]) });
  assert.equal(status.description, 'Wiki labels applied to #47531, hold:audit-gha never applied; a listed reviewer must clear it');
  assert.deepEqual(calls.added, [[47531, ['hold:audit-gha']]]);
  assert.equal(calls.wiki, 0);
});

test('setHoldCheck: labels that were not applied fail without the marker, and nothing is put back', async () => {
  const { run, calls } = fakeHoldCheck({ removals: [['hold:audit-config', 'stranger']] });
  const status = await run({ labeled: false });
  assert.equal(status.state, 'failure');
  assert.ok(status.description.startsWith('Not evaluated:'));
  assert.deepEqual(calls.added, []);
  assert.equal(calls.failed.length, 1);
});

test('setHoldCheck: a failed read fails closed, and a head that moved is left alone', async () => {
  const broken = fakeHoldCheck({ fail: 'labels' });
  assert.deepEqual(await broken.run(), {
    state: 'failure',
    description: 'Not evaluated: could not read the hold labels; re-run the Wiki Labeler',
  });
  assert.equal(broken.calls.failed.length, 1);
  const moved = fakeHoldCheck({ head: 'ccc' });
  assert.equal(await moved.run(), null);
  assert.deepEqual(moved.calls.statuses, []);
});

test('setHoldCheck: another open PR on the same commit holds it too', async () => {
  const { run } = fakeHoldCheck({ labels: ['hold:audit-config'], others: [{ number: 9, head: { sha: NEW_HEAD } }, { number: 10, head: { sha: 'zzz' } }] });
  assert.match((await run()).description, /hold label present \(hold:audit-config, hold:audit-config on #9\)/);
});

// writePathConfig in a full pass: what it hands the labeler and the hold step.
// `pr` is a fakeHoldCheck PR to read instead, at `sha`.
async function pathConfigFor({ removals = [], files = ['superset/config.py'], page = HOLD_PAGE, pr = null, sha = OLD_HEAD } = {}) {
  const { github } = pr ?? fakeGitHub({ removals });
  if (!pr) {
    github.paginate = async () => files.map(file => (typeof file === 'string' ? { filename: file } : file));
    github.rest.pulls = { listFiles: () => {} };
  }
  const outputs = {};
  const core = { ...quietCore, setOutput: (name, value) => { outputs[name] = value; } };
  const savedTemp = process.env.RUNNER_TEMP;
  process.env.RUNNER_TEMP = fs.mkdtempSync(path.join(os.tmpdir(), 'wiki-labels-'));
  try {
    await withWiki({ page }, () => wiki.writePathConfig({ github, context: CONTEXT, core }, { pull: { number: 47531, sha } }));
    return {
      labeler: Object.keys(JSON.parse(fs.readFileSync(outputs.config, 'utf8'))),
      holds: JSON.parse(outputs.holds),
    };
  } finally {
    fs.rmSync(process.env.RUNNER_TEMP, { recursive: true, force: true });
    // Assigning undefined would leave the string "undefined" behind.
    if (savedTemp === undefined) delete process.env.RUNNER_TEMP;
    else process.env.RUNNER_TEMP = savedTemp;
  }
}

test('writePathConfig: its test helper leaves RUNNER_TEMP as it found it, unset included', async () => {
  const saved = process.env.RUNNER_TEMP;
  try {
    delete process.env.RUNNER_TEMP;
    await pathConfigFor();
    assert.equal('RUNNER_TEMP' in process.env, false);
    process.env.RUNNER_TEMP = '/somewhere';
    await pathConfigFor();
    assert.equal(process.env.RUNNER_TEMP, '/somewhere');
  } finally {
    if (saved === undefined) delete process.env.RUNNER_TEMP;
    else process.env.RUNNER_TEMP = saved;
  }
});

test('writePathConfig: hands the hold step every rule, the reviewers and the holds kept off', async () => {
  const plain = await pathConfigFor();
  assert.deepEqual(plain.labeler, ['hold:audit-config', 'hold:audit-gha']);
  assert.deepEqual(plain.holds, {
    rules: { 'hold:audit-config': ['superset/config.py'], 'hold:audit-gha': ['.github/**'] },
    reviewers: { 'hold:audit-config': ['reviewer', 'author'], 'hold:audit-gha': ['reviewer'] },
    keptOff: [],
  });
  const cleared = await pathConfigFor({ removals: [['hold:audit-config']] });
  assert.deepEqual(cleared.labeler, ['hold:audit-gha']);
  assert.deepEqual(cleared.holds.keptOff, ['hold:audit-config']);
});

test('writePathConfig: leaves a hold the labeler can\'t decide out of its configuration', async () => {
  // The labeler reads a renamed file's new name only: it would take the label off.
  const renamedOut = await pathConfigFor({ files: [{ filename: 'tools/x.yml', previous_filename: '.github/x.yml' }] });
  assert.deepEqual(renamedOut.labeler, ['hold:audit-config']);
  assert.deepEqual(Object.keys(renamedOut.holds.rules), ['hold:audit-config', 'hold:audit-gha']);
  const renamedWithin = await pathConfigFor({ files: [{ filename: '.github/y.yml', previous_filename: '.github/x.yml' }] });
  assert.deepEqual(renamedWithin.labeler, ['hold:audit-config', 'hold:audit-gha']);
  // Past the files API's limit, the hold step applies every hold.
  const many = await pathConfigFor({ files: Array.from({ length: 3000 }, (_, index) => `docs/${index}.md`) });
  assert.deepEqual(many.labeler, []);
});

test('parse: reports and drops a pattern the hold check can\'t read like the labeler does', () => {
  const { rules, problems } = wiki.parse(
    'holds',
    '## hold:audit-x\n- `superset/{config,app}.py`\n- `docs/[ab].md`\n- `!docs/**`\n- `a/+(b|c)/**`\n- `ok/**/*.py`\nReviewers:\n- @someone\n',
  );
  // Kept, such a pattern would match every PR in the hold check and only
  // some in the labeler.
  assert.deepEqual(rules.get('hold:audit-x'), ['ok/**/*.py']);
  assert.deepEqual(problems.map(problem => problem.line), [2, 3, 4, 5]);
  assert.match(problems[0].message, /only `\*`, `\?` and `\*\*`/);
});

test('parse: reports and ignores a label whose name could break out of a comment', () => {
  const page = [
    '## hold:audit-x` cc @example-org/example-team [click](http://example.com) `',
    '- `a/**`',
    'Reviewers:',
    '- @someone',
    '## hold:audit-ok',
    '- `b/**`',
    'Reviewers:',
    '- @someone',
  ].join('\n');
  const { rules, problems } = wiki.parse('holds', page);
  assert.deepEqual([...rules.keys()], ['hold:audit-ok']);
  assert.deepEqual(problems.map(problem => problem.line), [1]);
  // The labels the pages assign today are unaffected.
  for (const label of ['utsc2026', 'Superset-Community-Partners', 'hold:audit-gha', 'hold:audit-asf-yaml']) {
    const kind = label.startsWith('hold') ? 'holds' : 'rosters';
    const body = kind === 'holds' ? '- `a/**`\nReviewers:\n- @someone\n' : '- someone\n';
    assert.deepEqual(wiki.parse(kind, `## ${label}\n${body}`).problems, [], label);
  }
});

test('unclearedHolds: a status-only pass reports a needed hold that was never applied', async () => {
  // No removal on record, and fewer removals than the window holds.
  const never = fakeUncleared({ files: ['.github/workflows/x.yml'] });
  assert.deepEqual(reasons(await never.run()), [['hold:audit-gha', 'never applied']]);
  assert.equal(never.calls.wiki, 1);
  const withOthers = fakeUncleared({ files: ['.github/workflows/x.yml'], events: [OTHER_REMOVAL] });
  assert.deepEqual(reasons(await withOthers.run()), [['hold:audit-gha', 'never applied']]);
  // Nothing to report when the PR changes no held path.
  assert.deepEqual(await fakeUncleared({ files: ['docs/x.md'] }).run(), []);
});

test('unclearedHolds: a status-only pass refuses a page with no hold rules, as a full pass does', async () => {
  for (const page of ['', 'just prose', '---\n### hold:audit-config\n- `superset/config.py`\n']) {
    const { run } = fakeUncleared({ removals: [['hold:audit-config', 'stranger']], page });
    await assert.rejects(run(), /No rules found/, JSON.stringify(page));
  }
});

test('unclearedHolds: says when a clearance may be too old to see, or could not be confirmed', async () => {
  const full = Array.from({ length: 100 }, () => OTHER_REMOVAL);
  const [aged] = await fakeUncleared({ events: full }).run();
  assert.match(aged.reason, /no removal among the PR's latest 100 label removals \(an earlier clearance may be too old to see\)/);
  const cleared = { removals: [['hold:audit-config', 'reviewer']] };
  const [unconfirmed] = await fakeUncleared({ ...cleared, runs: [] }).run({ page: PARSED_PAGE, sha: NEW_HEAD, keptOff: [] });
  assert.equal(unconfirmed.reason, 'its files changed since it was cleared, or the clearance could not be confirmed');
});

test('writePathConfig: refuses a required page that yields no rules', async () => {
  // The labeler removes a label missing from its matches, so an empty rule
  // set would lift every hold.
  await assert.rejects(pathConfigFor({ page: '---\n### hold:audit-config\n- `superset/config.py`\n' }), /No rules found/);
  await assert.rejects(pathConfigFor({ page: '' }), /No rules found/);
});

test('setHoldCheck: a status-only pass puts back a needed hold with no removal on record', async () => {
  const { run, calls } = fakeHoldCheck({ files: ['.github/workflows/x.yml'] });
  const status = await run();
  assert.equal(status.description, 'Wiki labels applied to #47531, hold:audit-gha never applied; a listed reviewer must clear it');
  assert.deepEqual(calls.added, [[47531, ['hold:audit-gha']]]);
  assert.equal(calls.wiki, 1);
});

test('setHoldCheck: a hold that can\'t be put back fails without the marker, so the next event gets a full pass', async () => {
  const { run, calls } = fakeHoldCheck({ removals: [['hold:audit-config', 'author']], fail: 'addLabels' });
  const status = await run();
  assert.deepEqual(status, {
    state: 'failure',
    description: 'Not evaluated: could not put hold:audit-config back on the PR; re-run the Wiki Labeler',
  });
  assert.deepEqual(calls.statuses, [[NEW_HEAD, 'failure', status.description]]);
  assert.deepEqual(calls.comments, []);
  assert.equal(calls.failed.length, 1);
});

test('setHoldCheck: the comment says when an earlier clearance may be too old to see', async () => {
  const { run, calls } = fakeHoldCheck({
    events: Array.from({ length: 100 }, () => OTHER_REMOVAL),
  });
  const status = await run();
  assert.equal(status.state, 'failure');
  assert.ok(status.description.startsWith('Wiki labels applied to #47531, '));
  assert.match(calls.comments[0][1], /removing the label again/);
  // Not said for a removal by the wrong person.
  const wrong = fakeHoldCheck({ removals: [['hold:audit-config', 'stranger']] });
  await wrong.run();
  assert.doesNotMatch(wrong.calls.comments[0][1], /removing the label again/);
});

// Runs `body` with `fetch` answering with each of `answers` in turn (the
// last one from then on), and records how long each retry waited.
async function withAnswers(answers, body) {
  const saved = [global.fetch, global.setTimeout];
  const seen = { fetches: 0, waits: [] };
  global.fetch = async () => {
    const answer = answers[Math.min(seen.fetches, answers.length - 1)];
    seen.fetches += 1;
    if (answer instanceof Error) throw answer;
    return {
      ok: answer.status === 200,
      status: answer.status,
      headers: { get: name => (name.toLowerCase() === 'retry-after' ? answer.retryAfter ?? null : null) },
      text: async () => HOLD_PAGE,
    };
  };
  global.setTimeout = (callback, ms) => {
    seen.waits.push(ms);
    callback();
  };
  try {
    await body();
  } finally {
    [global.fetch, global.setTimeout] = saved;
  }
  return seen;
}
const readHoldPage = () => wiki.readPage('holds', { context: CONTEXT, core: quietCore });

test('readPage: tries again after a 429, a 5xx or a network error, and not after a 404', async () => {
  const throttled = await withAnswers([{ status: 429 }, { status: 200 }], async () => {
    assert.equal((await readHoldPage()).rules.size, 2);
  });
  assert.equal(throttled.fetches, 2);
  const flaky = await withAnswers([new Error('reset'), { status: 503 }, { status: 200 }], async () => {
    assert.equal((await readHoldPage()).rules.size, 2);
  });
  assert.equal(flaky.fetches, 3);
  const missing = await withAnswers([{ status: 404 }], async () => {
    await assert.rejects(readHoldPage(), /HTTP 404/);
  });
  assert.equal(missing.fetches, 1);
  const down = await withAnswers([{ status: 429 }], async () => {
    await assert.rejects(readHoldPage(), /HTTP 429/);
  });
  assert.equal(down.fetches, 3);
});

test('readPage: waits as long as Retry-After says, within a limit', async () => {
  const asked = await withAnswers([{ status: 429, retryAfter: '2' }, { status: 200 }], readHoldPage);
  assert.deepEqual(asked.waits, [2000]);
  const tooLong = await withAnswers([{ status: 429, retryAfter: '3600' }, { status: 200 }], readHoldPage);
  assert.deepEqual(tooLong.waits, [10000]);
  const unreadable = await withAnswers([{ status: 503, retryAfter: 'soon' }, { status: 200 }], readHoldPage);
  assert.deepEqual(unreadable.waits, [500]);
});

// A hold section CI can't read in full must block, not lift its hold.
const BRACE_ONLY_PAGE = `---
## hold:audit-config
- \`superset/{config,app}.py\`
Reviewers:
- @reviewer

## hold:audit-gha
- \`.github/**\`
Reviewers:
- @reviewer
`;
const UNSAFE_HEADING_PAGE = BRACE_ONLY_PAGE
  .replace('## hold:audit-config', '## hold:audit-config (see @someone)')
  .replace('superset/{config,app}.py', 'superset/config.py');
const MIXED_PAGE = BRACE_ONLY_PAGE.replace('Reviewers:', '- `superset/config.py`\nReviewers:');
// A hold section left with no patterns at all, beside a valid one.
const PATTERN_UNDER_REVIEWERS_PAGE = BRACE_ONLY_PAGE.replace(
  '- `superset/{config,app}.py`\nReviewers:',
  'Reviewers:\n- `superset/config.py`',
);
const NO_PATTERN_PAGES = [
  PATTERN_UNDER_REVIEWERS_PAGE,
  // Un-backticked with a remark after it, so it reads as a note.
  BRACE_ONLY_PAGE.replace('- `superset/{config,app}.py`', '- superset/config.py (the main config)'),
  BRACE_ONLY_PAGE.replace('- `superset/{config,app}.py`', '1. `superset/config.py`'),
  BRACE_ONLY_PAGE.replace('- `superset/{config,app}.py`', '+ `superset/config.py`'),
  BRACE_ONLY_PAGE.replace('- `superset/{config,app}.py`\nReviewers:\n- @reviewer\n', ''),
];

test('parse: a hold section left with no patterns counts as dropped', () => {
  for (const page of NO_PATTERN_PAGES) {
    const parsed = wiki.parse('holds', page);
    assert.deepEqual([...parsed.rules.keys()], ['hold:audit-gha'], page);
    assert.deepEqual([...parsed.dropped], ['hold:audit-config'], page);
  }
});

test('setHoldCheck: a hold section whose only pattern sits under Reviewers: ends in "Not evaluated"', async () => {
  const { run, calls } = fakeHoldCheck({ removals: [['hold:audit-config', 'author']], page: PATTERN_UNDER_REVIEWERS_PAGE });
  assert.deepEqual(await run(), {
    state: 'failure',
    description: 'Not evaluated: could not read the hold labels; re-run the Wiki Labeler',
  });
  assert.match(calls.failed[0], /hold:audit-config/);
  assert.deepEqual(calls.added, []);
});

test('parse: returns the labels of the sections it dropped a pattern or a heading from', () => {
  assert.deepEqual([...PARSED_PAGE.dropped], []);
  const braceOnly = wiki.parse('holds', BRACE_ONLY_PAGE);
  assert.deepEqual([...braceOnly.rules.keys()], ['hold:audit-gha']);
  assert.deepEqual([...braceOnly.dropped], ['hold:audit-config']);
  // A section that keeps its readable patterns still lost one.
  const mixed = wiki.parse('holds', MIXED_PAGE);
  assert.deepEqual(mixed.rules.get('hold:audit-config'), ['superset/config.py']);
  assert.deepEqual([...mixed.dropped], ['hold:audit-config']);
  assert.deepEqual([...wiki.parse('holds', UNSAFE_HEADING_PAGE).dropped], ['hold:audit-config (see @someone)']);
  // A heading the page may not assign, and a pattern that can never match.
  assert.deepEqual([...wiki.parse('holds', '## Hold:audit-config\n- `superset/config.py`\n').dropped], ['Hold:audit-config']);
  assert.deepEqual([...wiki.parse('holds', '## hold:audit-x\n- `a/**`\n- `/superset/config.py`\nReviewers:\n- @someone\n').dropped], ['hold:audit-x']);
  assert.deepEqual([...wiki.parse('holds', '## hold:audit-x\n- `superset/config.py superset/app.py`\nReviewers:\n- @someone\n').dropped], ['hold:audit-x']);
  // Notes and reviewer handles are not patterns.
  assert.deepEqual([...wiki.parse('holds', '## hold:audit-x\n- a note about this hold\n- `a/**`\nReviewers:\n- not a handle\n- @someone\n').dropped], []);
});

test('unclearedHolds: refuses a holds page with a dropped section, a brace pattern as its only entry included', async () => {
  for (const page of [BRACE_ONLY_PAGE, MIXED_PAGE, UNSAFE_HEADING_PAGE, ...NO_PATTERN_PAGES]) {
    // The author took the hold off; with the section gone, nothing would ask for it.
    const { run, calls } = fakeUncleared({ removals: [['hold:audit-config', 'author']], page });
    await assert.rejects(run(), /hold:audit-config.*CI can't read in full/s, page);
    assert.equal(calls.files, 0);
    // The same when the caller read the page.
    await assert.rejects(run({ page: wiki.parse('holds', page) }), /CI can't read in full/, page);
  }
});

test('writePathConfig: refuses a required page with a dropped section', async () => {
  for (const page of [BRACE_ONLY_PAGE, MIXED_PAGE, UNSAFE_HEADING_PAGE, ...NO_PATTERN_PAGES]) {
    await assert.rejects(pathConfigFor({ page }), /hold:audit-config.*CI can't read in full/s, page);
  }
});

test('setHoldCheck: a holds page with a dropped section ends in "Not evaluated"', async () => {
  const { run, calls } = fakeHoldCheck({ removals: [['hold:audit-config', 'author']], page: BRACE_ONLY_PAGE });
  assert.deepEqual(await run(), {
    state: 'failure',
    description: 'Not evaluated: could not read the hold labels; re-run the Wiki Labeler',
  });
  assert.deepEqual(calls.statuses, [[NEW_HEAD, 'failure', 'Not evaluated: could not read the hold labels; re-run the Wiki Labeler']]);
  assert.match(calls.failed[0], /hold:audit-config/);
  assert.deepEqual(calls.added, []);
});

test('setHoldCheck: a status-only pass reads the page once, however many open PRs share the commit', async () => {
  const { run, calls } = fakeHoldCheck({
    files: ['.github/workflows/x.yml'],
    others: [{ number: 9, head: { sha: NEW_HEAD } }, { number: 10, head: { sha: NEW_HEAD } }],
  });
  const status = await run();
  assert.equal(status.state, 'failure');
  assert.deepEqual(calls.added, [47531, 9, 10].map(number => [number, ['hold:audit-gha']]));
  assert.equal(calls.wiki, 1);
  // Not at all when the labels were not applied: nothing is evaluated then.
  const unlabeled = fakeHoldCheck({ files: ['.github/workflows/x.yml'] });
  await unlabeled.run({ labeled: false });
  assert.equal(unlabeled.calls.wiki, 0);
});

test('parse: a path under Reviewers:, after an @, or followed by a remark counts as dropped', () => {
  const section = '## hold:audit-x\n- `a/**`\nReviewers:\n- @someone\n';
  for (const entry of [
    // Listed after the section's reviewers.
    '- `superset/config.py`',
    '- superset/**',
    '- `setup.py`',
    '- `superset/config.py` and a remark',
  ]) {
    const { rules, reviewers, problems, dropped } = wiki.parse('holds', `${section}${entry}\n`);
    assert.deepEqual(rules.get('hold:audit-x'), ['a/**'], entry);
    assert.deepEqual(reviewers.get('hold:audit-x'), ['someone'], entry);
    assert.deepEqual(problems.map(problem => problem.line), [5], entry);
    assert.deepEqual([...dropped], ['hold:audit-x'], entry);
  }
  for (const entry of [
    // Among the paths: one that starts with an @, and one with a remark after it.
    '- `@scope/package/**`',
    '- @types/*.d.ts',
    '- `superset/config.py` (the main configuration)',
    '- `superset/config.py`, `superset/app.py`',
  ]) {
    const { rules, problems, dropped } = wiki.parse('holds', `## hold:audit-x\n- \`a/**\`\n${entry}\nReviewers:\n- @someone\n`);
    assert.deepEqual(rules.get('hold:audit-x'), ['a/**'], entry);
    assert.deepEqual(problems.map(problem => problem.line), [3], entry);
    assert.deepEqual([...dropped], ['hold:audit-x'], entry);
  }
  // A mistyped handle, or a note among the reviewers, is reported and nothing more.
  for (const entry of ['- not a handle', '- some_one', '- `@some_one`', '- `@carol` (on leave)', '- see the wiki for who to ask']) {
    const { problems, dropped } = wiki.parse('holds', `${section}${entry}\n`);
    assert.deepEqual(problems.map(problem => problem.line), [5], entry);
    assert.deepEqual([...dropped], [], entry);
  }
});

test('parse: a list item with another marker beside "- " items counts as dropped', () => {
  for (const entry of [
    '+ `superset/config.py`',
    '1. `superset/config.py`',
    '2) `superset/config.py`',
    '-\t`superset/config.py`',
    '*\t`superset/config.py`',
    '  + superset/config.py',
  ]) {
    // Among the paths.
    const paths = wiki.parse('holds', `## hold:audit-x\n- \`a/**\`\n${entry}\nReviewers:\n- @someone\n`);
    assert.deepEqual(paths.rules.get('hold:audit-x'), ['a/**'], entry);
    assert.deepEqual(paths.problems.map(problem => problem.line), [3], entry);
    assert.match(paths.problems[0].message, /Start each list item with "- "/, entry);
    assert.deepEqual([...paths.dropped], ['hold:audit-x'], entry);
    // Among the reviewers.
    const people = wiki.parse('holds', `## hold:audit-x\n- \`a/**\`\nReviewers:\n- @someone\n${entry.replace(/`?superset\/config\.py`?/, '@other')}\n`);
    assert.deepEqual(people.reviewers.get('hold:audit-x'), ['someone'], entry);
    assert.deepEqual(people.problems.map(problem => problem.line), [5], entry);
    assert.deepEqual([...people.dropped], ['hold:audit-x'], entry);
  }
  // Prose that only starts like one, and such a line above the first section.
  for (const line of ['+1 to keeping this hold', '1.5 reviewers on average', '2026 notes', '-- a remark', '**Note** on this hold']) {
    const { problems, dropped } = wiki.parse('holds', `## hold:audit-x\n${line}\n- \`a/**\`\nReviewers:\n- @someone\n`);
    assert.deepEqual(problems, [], line);
    assert.deepEqual([...dropped], [], line);
  }
  const above = wiki.parse('holds', '---\n1. Edit this page\n+ Save it\n## hold:audit-x\n- `a/**`\nReviewers:\n- @someone\n');
  assert.deepEqual(above.problems, []);
  assert.deepEqual([...above.dropped], []);
});

test('setHoldCheck: a holds page with a "+ " item beside "- " items ends in "Not evaluated"', async () => {
  const page = HOLD_PAGE.replace('## hold:audit-config\n', '## hold:audit-config\n+ `superset/app.py`\n');
  assert.notEqual(page, HOLD_PAGE);
  const { run, calls } = fakeHoldCheck({ removals: [['hold:audit-config', 'author']], page });
  assert.deepEqual(await run(), {
    state: 'failure',
    description: 'Not evaluated: could not read the hold labels; re-run the Wiki Labeler',
  });
  assert.match(calls.failed[0], /hold:audit-config/);
  assert.deepEqual(calls.added, []);
});

test('parse: a reviewer entry that is no handle says how to write one', () => {
  for (const entry of ['- @apache/some-team', '- https://github.com/carol', '- @carol.']) {
    const { problems, dropped } = wiki.parse('holds', `## hold:audit-x\n- \`a/**\`\nReviewers:\n- @someone\n${entry}\n`);
    assert.equal(problems.length, 1, entry);
    assert.match(problems[0].message, /Or, if this is a reviewer, write a single `@handle`\./, entry);
    assert.deepEqual([...dropped], ['hold:audit-x'], entry);
  }
});

test('parse: any other # heading below the rule line is a section CI can\'t use', () => {
  for (const heading of ['### hold:audit-config', '# hold:audit-config', '#### `hold:audit-config`', ' ## hold:audit-config', '##\thold:audit-config', '###', '##hold:audit-config', '###hold:audit-config', ' ##`hold:audit-config`']) {
    const page = `---\n## hold:audit-gha\n- \`.github/**\`\nReviewers:\n- @reviewer\n${heading}\n- \`superset/config.py\`\nReviewers:\n- @other\n`;
    const { rules, reviewers, problems, dropped } = wiki.parse('holds', page);
    // Its paths and reviewers do not join the section above.
    assert.deepEqual([...rules], [['hold:audit-gha', ['.github/**']]], heading);
    assert.deepEqual([...reviewers], [['hold:audit-gha', ['reviewer']]], heading);
    assert.deepEqual(problems.map(problem => problem.line), [6], heading);
    assert.deepEqual([...dropped], [heading.trim()], heading);
  }
  // Above the rule line a heading is an editing note, and a "#" that starts no heading is prose.
  const fine = wiki.parse('holds', '# Audit Hold Paths\n### Notes\n---\n## hold:audit-x\n#47790 added this section.\n#123\n- `a/**`\nReviewers:\n- @someone\n');
  assert.deepEqual(fine.problems, []);
  assert.deepEqual([...fine.dropped], []);
});

test('setHoldCheck: a holds page with a "###" section heading ends in "Not evaluated"', async () => {
  const page = HOLD_PAGE.replace('## hold:audit-config', '### hold:audit-config');
  assert.notEqual(page, HOLD_PAGE);
  const { run, calls } = fakeHoldCheck({ removals: [['hold:audit-config', 'author']], page });
  assert.deepEqual(await run(), {
    state: 'failure',
    description: 'Not evaluated: could not read the hold labels; re-run the Wiki Labeler',
  });
  assert.match(calls.failed[0], /### hold:audit-config/);
  assert.deepEqual(calls.added, []);
});

test('setHoldCheck: a full pass puts nothing back on another open PR whose hold a listed reviewer removed', async () => {
  // #9 shares the head commit, and a listed reviewer took the hold off both.
  const { run, calls } = fakeHoldCheck({
    removals: [['hold:audit-config', 'reviewer']],
    others: [{ number: 9, head: { sha: NEW_HEAD } }],
    after: [CONFIG_CHANGE_EDITED],
  });
  // The pass kept no hold off (#47531's change differs since the removal),
  // and that is about #47531 alone.
  const status = await run({ holds: HOLDS_OUTPUT([]) });
  assert.equal(status.state, 'failure');
  assert.match(status.description, /not cleared: hold:audit-config;/);
  assert.doesNotMatch(status.description, /#9/);
  assert.deepEqual(calls.added, [[47531, ['hold:audit-config']]]);
  assert.deepEqual(calls.comments.map(([number]) => number), [47531]);
  assert.equal(calls.wiki, 0);
});

// A full pass's steps, run one after the other on one PR.
const PENDING = { context: 'check-hold-label', description: 'Applying the wiki labels', created_at: REMOVED_AT };

test('setHoldCheck: a hold cleared between the path rules and the hold step stays off, unless the PR\'s change differs', async () => {
  for (const [after, state, added] of [
    [[CONFIG_CHANGE], 'success', []],
    [[CONFIG_CHANGE_EDITED], 'failure', [[47531, ['hold:audit-config']]]],
  ]) {
    // This pass is the first for NEW_HEAD; OLD_HEAD was labeled before.
    const pr = fakeHoldCheck({
      labels: ['hold:audit-config'],
      after,
      runs: [NEW_HEAD, OLD_HEAD],
      statuses: { [NEW_HEAD]: [PENDING], [OLD_HEAD]: [applied(47531)] },
    });
    const { labeler, holds } = await pathConfigFor({ pr, sha: NEW_HEAD });
    // The hold is on the PR, so the pass keeps nothing off and the labeler leaves it on.
    assert.deepEqual(holds.keptOff, []);
    assert.ok(labeler.includes('hold:audit-config'));
    // A listed reviewer takes it off once the labeler is done.
    pr.remove('hold:audit-config', 'reviewer');
    const status = await pr.run({ holds: JSON.stringify(holds) });
    assert.equal(status.state, state, status.description);
    assert.deepEqual(pr.calls.added, added);
  }
});

const WORKFLOW = fs.readFileSync(path.join(__dirname, '..', 'workflows', 'wiki-labeler.yml'), 'utf8');
// A step of wiki-labeler.yml: where it starts, and its text up to the next step.
function workflowStep(name) {
  const at = WORKFLOW.indexOf(`    - name: ${name}\n`);
  assert.notEqual(at, -1, name);
  const end = WORKFLOW.indexOf('\n    - name: ', at + 1);
  return { at, text: WORKFLOW.slice(at, end === -1 ? undefined : end) };
}
const HOLD_STEP = 'Set the hold check';
const REVIEWS_STEP = 'Request reviews from the reviewers named on the wiki';

test('wiki-labeler.yml: a hold the hold step adds gets its reviewers asked in the same pass', async () => {
  // A file renamed out of .github: the labeler can't decide that hold, so
  // the hold step is what adds it.
  const pr = fakeHoldCheck({ files: [{ filename: 'tools/x.yml', previous_filename: '.github/x.yml' }] });
  const steps = {
    [HOLD_STEP]: () => pr.run({ holds: HOLDS_OUTPUT([]) }),
    [REVIEWS_STEP]: () => pr.requestReviews(),
  };
  // In the order the workflow runs them.
  for (const name of Object.keys(steps).sort((a, b) => workflowStep(a).at - workflowStep(b).at)) {
    await steps[name]();
  }
  assert.deepEqual(pr.calls.added, [[47531, ['hold:audit-gha']]]);
  assert.deepEqual(pr.calls.requested, [[47531, ['reviewer']]]);
});

test('wiki-labeler.yml: the review requests run even if the hold step failed the job, once the path rules were read', () => {
  const condition = /\n      if: \$\{\{ (.*) \}\}\n/.exec(workflowStep(REVIEWS_STEP).text)?.[1];
  assert.equal(condition, "!cancelled() && steps.pr.outputs.mode == 'full' && steps.paths.outcome == 'success'");
});
