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

// Runs migration-conflict.js against a migrations folder written to a
// temporary directory and a fake `github`.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const {
  MARKER,
  check,
  parseMigration,
} = require('./migration-conflict.js');

const VERSIONS = 'superset/migrations/versions';
const LEGACY_BODY =
  '### ⚠️ Possible DB migration conflict\n\n@someone the base branch `master` picked up a new database migration';

// `downRevision` is null, one revision, or an array for a merge revision.
const downValue = downRevision => {
  if (downRevision === null) return 'None';
  if (Array.isArray(downRevision)) {
    return `(${downRevision.map(r => `"${r}"`).join(', ')})`;
  }
  return `"${downRevision}"`;
};
const script = (revision, downRevision) =>
  `"""a migration\n\nRevision ID: ${revision}\n"""\n\n` +
  `revision = "${revision}"\ndown_revision = ${downValue(downRevision)}\n`;

// A branch whose chain is aaa <- bbb <- ccc, so ccc is the head.
function branchTree(extra = {}) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'migration-conflict-'));
  const dir = path.join(root, VERSIONS);
  fs.mkdirSync(dir, { recursive: true });
  const files = {
    '2026-01-01_00-00_aaa_first.py': script('aaa', null),
    '2026-01-02_00-00_bbb_second.py': script('bbb', 'aaa'),
    '2026-01-03_00-00_ccc_third.py': script('ccc', 'bbb'),
    '__init__.py': '',
    ...extra,
  };
  for (const [name, body] of Object.entries(files)) {
    fs.writeFileSync(path.join(dir, name), body);
  }
  return root;
}

// `pulls` maps a PR number to { files: [{ filename, status, content }],
// comments: [...] }; `failContent` lists PR numbers whose reads throw, and
// `failSearch` makes the search for warned PRs throw. `failDelete` maps a
// comment id to the HTTP status its delete fails with. The search returns the
// PRs with a comment containing the query's quoted phrase, as GitHub's does.
function fakeGithub(
  pulls,
  { failContent = [], failSearch = false, failDelete = {} } = {},
) {
  const calls = {
    created: [],
    updated: [],
    // Deletes that went through, and every delete that was tried.
    deleted: [],
    deleteAttempts: [],
    warnings: [],
    contentReads: 0,
    commentLists: [],
    searches: [],
  };
  const search = ({ q }) => {
    calls.searches.push(q);
    if (failSearch) throw Object.assign(new Error('rate limited'), { status: 403 });
    const phrase = /"([^"]+)"/.exec(q)[1];
    return Object.keys(pulls)
      .filter(n => (pulls[n].comments || []).some(c => c.body.includes(phrase)))
      .map(n => ({ number: Number(n) }));
  };
  let nextId = 1000;
  const list = fn => fn;
  const rest = {
    pulls: {
      list: list(() =>
        Object.keys(pulls).map(n => ({
          number: Number(n),
          user: { login: `author${n}` },
          head: { sha: `sha${n}` },
        })),
      ),
      listFiles: list(({ pull_number }) =>
        pulls[pull_number].files.map(({ filename, status }) => ({
          filename,
          status,
        })),
      ),
    },
    issues: {
      listComments: list(({ issue_number }) => {
        calls.commentLists.push(issue_number);
        return pulls[issue_number].comments || [];
      }),
      createComment: async ({ issue_number, body }) => {
        calls.created.push({ issue_number, body });
        return { data: { id: nextId++ } };
      },
      updateComment: async ({ comment_id, body }) => {
        calls.updated.push({ comment_id, body });
      },
      deleteComment: async ({ comment_id }) => {
        calls.deleteAttempts.push(comment_id);
        if (failDelete[comment_id]) {
          throw Object.assign(new Error('delete failed'), {
            status: failDelete[comment_id],
          });
        }
        calls.deleted.push(comment_id);
      },
    },
    repos: {
      getContent: async ({ path: file, ref }) => {
        calls.contentReads += 1;
        const number = Number(ref.replace('sha', ''));
        if (failContent.includes(number)) {
          throw Object.assign(new Error('Not Found'), { status: 404 });
        }
        const found = pulls[number].files.find(f => f.filename === file);
        return {
          data: {
            content: Buffer.from(found.content).toString('base64'),
            encoding: 'base64',
          },
        };
      },
    },
  };
  return {
    calls,
    github: {
      rest,
      paginate: async (fn, args) =>
        fn === 'GET /search/issues' ? search(args) : fn(args),
    },
  };
}

const context = {
  ref: 'refs/heads/master',
  repo: { owner: 'apache', repo: 'superset' },
};
const core = { info() {}, warning() {} };
const added = (revision, parent) => ({
  filename: `${VERSIONS}/2026-02-01_00-00_${revision}_new.py`,
  status: 'added',
  content: script(revision, parent),
});
const botComment = (id, body) => ({
  id,
  body,
  user: { login: 'github-actions[bot]' },
});

async function run(pulls, options, extra) {
  const { github, calls } = fakeGithub(pulls, options);
  const warning = message => calls.warnings.push(message);
  const results = await check(
    { github, context, core: { ...core, warning } },
    branchTree(extra),
  );
  return { calls, results };
}

test('a push that only modifies a migration gives no comments', async () => {
  // The tree after such a push still has the single chain aaa <- bbb <- ccc;
  // PRs that only edit a migration or only touch migrations/shared get nothing.
  const { calls } = await run({
    47975: {
      files: [
        { filename: `${VERSIONS}/2026-01-02_00-00_bbb_second.py`, status: 'modified' },
      ],
    },
    48386: {
      files: [
        { filename: 'superset/migrations/shared/migrate_viz/processors.py', status: 'modified' },
      ],
    },
  });
  assert.deepEqual(calls.created, []);
  assert.deepEqual(calls.updated, []);
  assert.deepEqual(calls.deleted, []);
  assert.equal(calls.contentReads, 0);
});

test('a PR already pointing at the head gets no comment', async () => {
  const { calls, results } = await run({
    47420: { files: [added('ddd', 'ccc')], comments: [botComment(1, LEGACY_BODY)] },
    47451: { files: [added('eee', 'ccc')] },
  });
  assert.deepEqual(calls.created, []);
  assert.deepEqual(calls.deleted, []);
  assert.deepEqual(results, { 47420: 'clear', 47451: 'clear' });
});

test('a PR whose migration shares a parent with one on the branch gets one comment', async () => {
  const { calls, results } = await run({
    100: { files: [added('ddd', 'bbb')] },
  });
  assert.equal(calls.created.length, 1);
  assert.equal(calls.created[0].issue_number, 100);
  assert.match(calls.created[0].body, new RegExp(MARKER));
  assert.match(calls.created[0].body, /`ddd` has `down_revision` `bbb`.*`ccc`/);
  assert.match(calls.created[0].body, /@author100/);
  assert.deepEqual(results, { 100: 'notified' });
});

test('a conflict already reported is not posted again', async () => {
  const first = await run({ 100: { files: [added('ddd', 'bbb')] } });
  const comment = botComment(5, first.calls.created[0].body);
  const { calls, results } = await run({
    100: { files: [added('ddd', 'bbb')], comments: [comment] },
  });
  assert.deepEqual(calls.created, []);
  assert.deepEqual(calls.deleted, []);
  assert.deepEqual(results, { 100: 'reported' });
});

test('a new conflict replaces the old comment with one new comment', async () => {
  // Reported against ccc; another migration then lands on bbb as well.
  const first = await run({ 100: { files: [added('ddd', 'bbb')] } });
  const old = botComment(5, first.calls.created[0].body);
  const { calls, results } = await run(
    {
      100: {
        files: [added('ddd', 'bbb')],
        comments: [
          botComment(3, LEGACY_BODY),
          { id: 4, body: `> ${MARKER}`, user: { login: 'someone' } },
          old,
        ],
      },
    },
    {},
    { '2026-01-04_00-00_fff_sibling.py': script('fff', 'bbb') },
  );
  assert.equal(calls.created.length, 1);
  assert.match(calls.created[0].body, /`ccc`, `fff`/);
  // Only the bot's marked comment goes; a person's quote and the earlier
  // version's comment stay.
  assert.deepEqual(calls.deleted, [5]);
  assert.deepEqual(calls.updated, []);
  assert.deepEqual(results, { 100: 'notified' });
});

test('a replaced comment whose delete failed is deleted by the next run', async () => {
  // Reported against ccc; another migration then lands on bbb as well.
  const first = await run({ 100: { files: [added('ddd', 'bbb')] } });
  const oldest = botComment(5, first.calls.created[0].body);
  const old = botComment(6, first.calls.created[0].body);
  const pull = comments => ({ 100: { files: [added('ddd', 'bbb')], comments } });
  const sibling = { '2026-01-04_00-00_fff_sibling.py': script('fff', 'bbb') };

  const second = await run(pull([oldest, old]), { failDelete: { 5: 500 } }, sibling);
  assert.equal(second.calls.created.length, 1);
  // The failed delete does not stop the next one, and the PR is not
  // counted as done.
  assert.deepEqual(second.calls.deleteAttempts, [5, 6]);
  assert.deepEqual(second.calls.deleted, [6]);
  assert.deepEqual(second.results, { 100: 'error' });
  assert.equal(second.calls.warnings.length, 1);
  assert.match(second.calls.warnings[0], /PR #100: .*comment 5/);

  // The next run finds the conflict reported by the newest comment and
  // deletes the one left behind.
  const replacement = botComment(1000, second.calls.created[0].body);
  const third = await run(pull([oldest, replacement]), {}, sibling);
  assert.deepEqual(third.calls.created, []);
  assert.deepEqual(third.calls.updated, []);
  assert.deepEqual(third.calls.deleted, [5]);
  assert.deepEqual(third.results, { 100: 'reported' });

  // While the delete keeps failing, nothing is posted again and the PR
  // stays an error.
  const stuck = await run(
    pull([oldest, replacement]),
    { failDelete: { 5: 403 } },
    sibling,
  );
  assert.deepEqual(stuck.calls.created, []);
  assert.deepEqual(stuck.calls.deleted, []);
  assert.deepEqual(stuck.results, { 100: 'error' });
});

test('a comment left behind is deleted when the conflict is resolved', async () => {
  const first = await run({ 100: { files: [added('ddd', 'bbb')] } });
  const warning = first.calls.created[0].body;
  const comments = [botComment(5, warning), botComment(1000, warning)];

  // Re-pointed at the head: the newest comment is edited, the older deleted.
  const repointed = await run({
    100: { files: [added('ddd', 'ccc')], comments },
  });
  assert.deepEqual(repointed.calls.created, []);
  assert.deepEqual(repointed.calls.updated.map(u => u.comment_id), [1000]);
  assert.match(repointed.calls.updated[0].body, /conflict resolved/);
  assert.deepEqual(repointed.calls.deleted, [5]);
  assert.deepEqual(repointed.results, { 100: 'clear' });

  // The same for a PR that dropped its migrations.
  const dropped = await run({ 100: { files: [], comments } });
  assert.deepEqual(dropped.calls.updated.map(u => u.comment_id), [1000]);
  assert.deepEqual(dropped.calls.deleted, [5]);
  assert.deepEqual(dropped.results, { 100: 'clear' });

  // A delete that fails here leaves the edit in place and the PR an error.
  const failed = await run(
    { 100: { files: [], comments } },
    { failDelete: { 5: 500 } },
  );
  assert.deepEqual(failed.calls.updated.map(u => u.comment_id), [1000]);
  assert.deepEqual(failed.calls.deleted, []);
  assert.deepEqual(failed.results, { 100: 'error' });

  // The next run finds the PR through the old warning, with the newest
  // comment already resolved, and deletes the old one without another edit.
  const resolved = botComment(1000, failed.calls.updated[0].body);
  const retried = await run({
    100: { files: [], comments: [botComment(5, warning), resolved] },
  });
  assert.deepEqual(retried.calls.commentLists, [100]);
  assert.deepEqual(retried.calls.updated, []);
  assert.deepEqual(retried.calls.deleted, [5]);
  assert.deepEqual(retried.results, { 100: 'clear' });
});

test('a comment that is already gone counts as deleted', async () => {
  const first = await run({ 100: { files: [added('ddd', 'bbb')] } });
  const warning = first.calls.created[0].body;
  const { calls, results } = await run(
    {
      100: {
        files: [added('ddd', 'bbb')],
        comments: [botComment(5, warning), botComment(1000, warning)],
      },
    },
    { failDelete: { 5: 404 } },
  );
  assert.deepEqual(calls.deleteAttempts, [5]);
  assert.deepEqual(calls.warnings, []);
  assert.deepEqual(results, { 100: 'reported' });
});

test('cleanup deletes only the workflow\'s own marked comments', async () => {
  const first = await run({ 100: { files: [added('ddd', 'bbb')] } });
  const warning = first.calls.created[0].body;
  const comments = [
    botComment(3, LEGACY_BODY),
    botComment(5, warning),
    botComment(1000, warning),
    // A person's copy of the whole comment, and a comment by the bot account
    // from another workflow that quotes it: newer than the workflow's own,
    // and neither is taken for it.
    { id: 1001, body: warning, user: { login: 'someone' } },
    botComment(1002, `Quoting the check:\n\n${warning}`),
  ];

  const reported = await run({ 100: { files: [added('ddd', 'bbb')], comments } });
  assert.deepEqual(reported.calls.deleteAttempts, [5]);
  assert.deepEqual(reported.calls.updated, []);
  assert.deepEqual(reported.results, { 100: 'reported' });

  const cleared = await run({ 100: { files: [added('ddd', 'ccc')], comments } });
  assert.deepEqual(cleared.calls.deleteAttempts, [5]);
  assert.deepEqual(cleared.calls.updated.map(u => u.comment_id), [1000]);

  const replaced = await run(
    { 100: { files: [added('ddd', 'bbb')], comments } },
    {},
    { '2026-01-04_00-00_fff_sibling.py': script('fff', 'bbb') },
  );
  assert.equal(replaced.calls.created.length, 1);
  assert.deepEqual(replaced.calls.deleteAttempts, [5, 1000]);
  assert.deepEqual(replaced.calls.updated, []);
});

test('a conflict the earlier workflow already warned about takes over its newest comment', async () => {
  const { calls, results } = await run({
    100: {
      files: [added('ddd', 'bbb')],
      comments: [botComment(3, LEGACY_BODY), botComment(4, LEGACY_BODY)],
    },
  });
  assert.deepEqual(calls.created, []);
  assert.deepEqual(calls.deleted, []);
  assert.equal(calls.updated.length, 1);
  assert.equal(calls.updated[0].comment_id, 4);
  assert.match(calls.updated[0].body, new RegExp(MARKER));
  assert.deepEqual(results, { 100: 'adopted' });

  // The next run sees it as reported.
  const again = await run({
    100: {
      files: [added('ddd', 'bbb')],
      comments: [botComment(3, LEGACY_BODY), botComment(4, calls.updated[0].body)],
    },
  });
  assert.deepEqual(again.calls.created, []);
  assert.deepEqual(again.calls.updated, []);
  assert.deepEqual(again.results, { 100: 'reported' });
});

test('a re-pointed PR has its comment edited to say so, without a new one', async () => {
  const first = await run({ 100: { files: [added('ddd', 'bbb')] } });
  const comment = botComment(5, first.calls.created[0].body);
  const { calls, results } = await run({
    100: { files: [added('ddd', 'ccc')], comments: [comment] },
  });
  assert.deepEqual(calls.created, []);
  assert.equal(calls.updated.length, 1);
  assert.equal(calls.updated[0].comment_id, 5);
  assert.match(calls.updated[0].body, /conflict resolved/);
  assert.deepEqual(results, { 100: 'clear' });

  const again = await run({
    100: { files: [added('ddd', 'ccc')], comments: [botComment(5, calls.updated[0].body)] },
  });
  assert.deepEqual(again.calls.updated, []);
});

test('two chained migrations in one PR conflict only through the first', async () => {
  const { calls } = await run({
    100: { files: [added('ddd', 'ccc'), added('eee', 'ddd')] },
  });
  assert.deepEqual(calls.created, []);
});

test('a merge revision that joins the PR\'s migration with the branch head is not a conflict', async () => {
  // ddd branches off bbb next to ccc, and mmm merges ccc and ddd, so the
  // tree has the single head mmm.
  const { calls, results } = await run({
    100: { files: [added('ddd', 'bbb'), added('mmm', ['ccc', 'ddd'])] },
  });
  assert.deepEqual(calls.created, []);
  assert.deepEqual(results, { 100: 'clear' });
});

test('a merge revision that leaves out the conflicting revision still conflicts', async () => {
  // mmm merges ddd with aaa, an ancestor of both, so ccc and mmm are heads.
  const { calls } = await run({
    100: { files: [added('ddd', 'bbb'), added('mmm', ['aaa', 'ddd'])] },
  });
  assert.equal(calls.created.length, 1);
  assert.match(calls.created[0].body, /`ddd` has `down_revision` `bbb`.*`ccc`/);
  assert.doesNotMatch(calls.created[0].body, /`mmm` has/);
});

test('a merge revision that joins an older revision than the branch head still conflicts', async () => {
  // The branch moved on to eee after the PR merged ccc and ddd.
  const { calls } = await run(
    { 100: { files: [added('ddd', 'bbb'), added('mmm', ['ccc', 'ddd'])] } },
    {},
    { '2026-01-04_00-00_eee_fourth.py': script('eee', 'ccc') },
  );
  assert.equal(calls.created.length, 1);
  assert.match(calls.created[0].body, /`mmm` has `down_revision` `ccc`.*`eee`/);
  // ddd and ccc do meet again, in mmm.
  assert.doesNotMatch(calls.created[0].body, /`ddd` has/);
});

test('another new migration on the branch head does not hide a conflict', async () => {
  // zzz builds on ccc, but ddd never meets it: ddd and zzz are both heads.
  const { calls } = await run({
    100: { files: [added('ddd', 'bbb'), added('zzz', 'ccc')] },
  });
  assert.equal(calls.created.length, 1);
  assert.match(calls.created[0].body, /`ddd` has `down_revision` `bbb`.*`ccc`/);
});

test('a branch that already has two heads does not warn PRs that build on either', async () => {
  const { calls, results } = await run(
    {
      100: { files: [added('ddd', 'ccc')] },
      200: { files: [added('yyy', 'xxx')] },
      300: { files: [added('jjj', ['ccc', 'xxx'])] },
    },
    {},
    { '2026-01-04_00-00_xxx_fork.py': script('xxx', 'bbb') },
  );
  assert.deepEqual(calls.created, []);
  assert.deepEqual(results, { 100: 'clear', 200: 'clear', 300: 'clear' });
});

test('a warned PR that drops its migrations has its comment marked resolved', async () => {
  const first = await run({ 100: { files: [added('ddd', 'bbb')] } });
  const comment = botComment(5, first.calls.created[0].body);
  const { calls, results } = await run({
    100: { files: [], comments: [comment] },
  });
  assert.deepEqual(calls.created, []);
  assert.deepEqual(calls.deleted, []);
  assert.equal(calls.updated.length, 1);
  assert.equal(calls.updated[0].comment_id, 5);
  assert.match(calls.updated[0].body, /conflict resolved/);
  assert.match(calls.updated[0].body, /no longer adds a migration/);
  assert.deepEqual(results, { 100: 'clear' });

  // The resolved comment is not found, or touched, by the next run.
  const again = await run({
    100: { files: [], comments: [botComment(5, calls.updated[0].body)] },
  });
  assert.deepEqual(again.calls.commentLists, []);
  assert.deepEqual(again.calls.updated, []);
});

test('a PR without new migrations that was never warned is left alone', async () => {
  const { calls, results } = await run({
    // Never commented on: its comments are not even listed.
    100: { files: [], comments: [{ id: 1, body: 'LGTM', user: { login: 'someone' } }] },
    // Warned by the earlier workflow only: nothing to mark resolved, and the
    // unmarked comment is not adopted.
    200: {
      files: [
        { filename: `${VERSIONS}/2026-01-02_00-00_bbb_second.py`, status: 'modified' },
      ],
      comments: [botComment(3, LEGACY_BODY)],
    },
    // A person quoting the warning is not the bot's marked comment.
    300: {
      files: [],
      comments: [
        { id: 4, body: `> ${MARKER}\n> ${LEGACY_BODY}`, user: { login: 'someone' } },
      ],
    },
  });
  assert.equal(calls.searches.length, 1);
  assert.match(calls.searches[0], /repo:apache\/superset is:pr is:open base:master in:comments/);
  assert.deepEqual(calls.commentLists, [200, 300]);
  assert.deepEqual(calls.created, []);
  assert.deepEqual(calls.updated, []);
  assert.deepEqual(calls.deleted, []);
  assert.deepEqual(results, { 200: 'clear', 300: 'clear' });
});

test('a failed search for warned PRs does not stop the conflict check', async () => {
  const first = await run({ 100: { files: [added('ddd', 'bbb')] } });
  const { calls, results } = await run(
    {
      100: { files: [], comments: [botComment(5, first.calls.created[0].body)] },
      200: { files: [added('eee', 'bbb')] },
    },
    { failSearch: true },
  );
  assert.deepEqual(calls.updated, []);
  assert.deepEqual(calls.created.map(c => c.issue_number), [200]);
  assert.deepEqual(results, { 200: 'notified' });
});

test('a migration the branch already has is not its own conflict', async () => {
  // E.g. a release-branch PR carrying a migration that also reached the
  // branch another way.
  const { calls } = await run({
    100: {
      files: [
        { filename: `${VERSIONS}/2026-01-03_00-00_ccc_third.py`, status: 'added', content: script('ccc', 'bbb') },
      ],
    },
  });
  assert.deepEqual(calls.created, []);
});

test('a stale copy of a migration the branch has is checked with the PR\'s parent', async () => {
  // The branch has ddd on ccc, and eee on ddd. The PR still adds ddd on bbb:
  // merged as-is, ccc would be left as a second head next to eee.
  const { calls } = await run(
    { 100: { files: [added('ddd', 'bbb')] } },
    {},
    {
      '2026-01-04_00-00_ddd_fourth.py': script('ddd', 'ccc'),
      '2026-01-05_00-00_eee_fifth.py': script('eee', 'ddd'),
    },
  );
  assert.equal(calls.created.length, 1);
  assert.match(calls.created[0].body, /`ddd` has `down_revision` `bbb`.*`ccc`/);
});

test('only new files under migrations/versions are read', async () => {
  const { calls } = await run({
    100: {
      files: [
        { filename: 'superset/migrations/shared/helpers.py', status: 'added', content: script('ddd', 'bbb') },
        { filename: `${VERSIONS}/README.md`, status: 'added', content: script('ddd', 'bbb') },
      ],
    },
  });
  assert.deepEqual(calls.created, []);
  assert.equal(calls.contentReads, 0);
});

test('a PR that fails to read is skipped and the others still checked', async () => {
  const { calls, results } = await run(
    {
      100: { files: [added('ddd', 'bbb')] },
      200: { files: [added('eee', 'bbb')] },
    },
    { failContent: [100] },
  );
  assert.deepEqual(results, { 100: 'error', 200: 'notified' });
  assert.deepEqual(calls.created.map(c => c.issue_number), [200]);
});

test('parseMigration reads the forms used in the migrations folder', () => {
  assert.deepEqual(parseMigration(script('abc', 'def')), {
    revision: 'abc',
    downRevisions: ['def'],
  });
  assert.deepEqual(
    parseMigration('revision: str = "abc"\ndown_revision: str = "def"\n'),
    { revision: 'abc', downRevisions: ['def'] },
  );
  assert.deepEqual(
    parseMigration('revision = "abc"\ndown_revision = (\n    "d1",\n    \'d2\',\n)\n'),
    { revision: 'abc', downRevisions: ['d1', 'd2'] },
  );
  assert.deepEqual(parseMigration('revision = "abc"\ndown_revision = None\n'), {
    revision: 'abc',
    downRevisions: [],
  });
  // The docstring's "Revision ID:" and "Revises:" lines are not assignments.
  assert.equal(parseMigration('"""\nRevision ID: abc\nRevises: def\n"""\n'), null);
});

test('the workflow runs only on pushes and reads the script from its checkout', () => {
  const workflow = fs.readFileSync(
    path.join(__dirname, '..', 'workflows', 'check-db-migration-conflict.yml'),
    'utf8',
  );
  assert.doesNotMatch(workflow, /^\s*pull_request/m);
  assert.match(workflow, /require\(`\$\{process\.env\.GITHUB_WORKSPACE\}\/\.github\/scripts\/migration-conflict\.js`\)/);
});
