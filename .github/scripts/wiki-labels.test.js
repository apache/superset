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
  fail = null,
} = {}) {
  const calls = { compare: [], statuses: [] };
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
// which must not let the PR's author clear a hold on their own PR.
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

test('removedHolds: a hold the PR author removed comes back', async () => {
  const { github, calls } = fakeGitHub({ removals: [['hold:audit-config', 'User', REMOVED_AT, 'author']] });
  assert.deepEqual(await removedHoldsFor(github), []);
  assert.deepEqual(calls.compare, []);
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
  const { github, calls } = fakeGitHub({ removals: [['hold:audit-config', 'User', REMOVED_AT, 'stranger']] });
  assert.deepEqual(await removedHoldsFor(github), []);
  assert.deepEqual(calls.compare, []);
  // Handles on the wiki are lowercase; the login's case does not matter.
  const mixedCase = fakeGitHub({ removals: [['hold:audit-config', 'User', REMOVED_AT, 'Reviewer']] }).github;
  assert.deepEqual(await removedHoldsFor(mixedCase), ['hold:audit-config']);
  // A section with no reviewers listed can't be cleared.
  const unlisted = fakeGitHub({ removals: [['hold:audit-config']] }).github;
  assert.deepEqual(await removedHoldsFor(unlisted, new Map()), []);
});

test('mayClear: a listed reviewer who is not the author, and only a person', () => {
  const user = login => ({ __typename: 'User', login });
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-config', user('Reviewer'), 'author'), true);
  assert.equal(wiki.mayClear(REVIEWERS, 'hold:audit-config', user('author'), 'Author'), false);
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

// unclearedHolds reads the Audit-Hold-Paths page with fetch, the PR's label
// removals with GraphQL, and its files with the REST API.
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

function fakeUncleared({ labels = [], removals = [], files = ['superset/config.py'], page = HOLD_PAGE, fail = null } = {}) {
  const calls = { files: 0 };
  const github = {
    graphql: async () => {
      if (fail === 'graphql') throw new Error('graphql down');
      return {
        repository: {
          pullRequest: {
            author: { login: 'Author' },
            labels: { nodes: labels.map(name => ({ name })) },
            timelineItems: {
              nodes: removals.map(([name, login, actor = 'User']) => ({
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
    rest: { pulls: { listFiles: () => {} } },
  };
  const fetchPage = async () => (fail === 'wiki' ? { ok: false, status: 500 } : { ok: true, text: async () => page });
  const run = async () => {
    const saved = global.fetch;
    global.fetch = fetchPage;
    try {
      return await wiki.unclearedHolds(
        { github, context: { repo: { owner: 'apache', repo: 'superset' } }, core: quietCore },
        { number: 47531 },
      );
    } finally {
      global.fetch = saved;
    }
  };
  return { run, calls };
}

test('unclearedHolds: a hold cleared by a listed reviewer, or by the labeler, passes', async () => {
  for (const removal of [['hold:audit-config', 'reviewer'], ['hold:audit-config', 'github-actions', 'Bot']]) {
    const { run, calls } = fakeUncleared({ removals: [removal] });
    assert.deepEqual(await run(), []);
    assert.equal(calls.files, 0);
  }
});

test('unclearedHolds: a hold the author or an unlisted person removed is reported', async () => {
  const byAuthor = fakeUncleared({ removals: [['hold:audit-config', 'author']] });
  assert.deepEqual(await byAuthor.run(), [{ label: 'hold:audit-config', by: 'author', reason: 'the PR author' }]);
  const byStranger = fakeUncleared({ removals: [['hold:audit-config', 'stranger']] });
  assert.deepEqual(await byStranger.run(), [{ label: 'hold:audit-config', by: 'stranger', reason: 'not a listed reviewer' }]);
  // Another bot, or a deleted account, is not the labeler.
  const byBot = fakeUncleared({ removals: [['hold:audit-config', 'some-app', 'Bot']] });
  assert.equal((await byBot.run()).length, 1);
  const byGhost = fakeUncleared({ removals: [['hold:audit-config', null]] });
  assert.deepEqual(await byGhost.run(), [{ label: 'hold:audit-config', by: 'unknown', reason: 'not a listed reviewer' }]);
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
  assert.equal((await tooMany.run()).length, 1);
});

for (const fail of ['wiki', 'graphql', 'files']) {
  test(`unclearedHolds: throws when the ${fail} read fails`, async () => {
    const { run } = fakeUncleared({ removals: [['hold:audit-config', 'stranger']], fail });
    await assert.rejects(run());
  });
}
