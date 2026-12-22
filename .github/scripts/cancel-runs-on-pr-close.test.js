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

// Runs the script of cancel-runs-on-pr-close.yml, as it is written in the
// workflow file, against a fake `github`, `context` and `core`.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const WORKFLOWS = path.join(__dirname, '..', 'workflows');
const WORKFLOW = path.join(WORKFLOWS, 'cancel-runs-on-pr-close.yml');

// The `script: |` block of the step with the given name.
function scriptOf(file, step) {
  const lines = fs.readFileSync(file, 'utf8').split('\n');
  const named = lines.findIndex(line => line.trim() === `- name: ${step}`);
  assert.notEqual(named, -1, `no step named "${step}" in ${file}`);
  const start = lines.findIndex(
    (line, i) => i > named && line.trim() === 'script: |',
  );
  assert.notEqual(start, -1, `step "${step}" has no script`);
  const indent = lines[start].indexOf('script:') + 2;
  const body = [];
  for (const line of lines.slice(start + 1)) {
    if (line.trim() && line.search(/\S/) < indent) break;
    body.push(line.slice(indent));
  }
  return body.join('\n');
}

const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
const script = new AsyncFunction(
  'github',
  'context',
  'core',
  scriptOf(WORKFLOW, 'Cancel queued and in-progress workflow runs'),
);

const SHA = 'a'.repeat(40);
const FORK = { full_name: 'someone/superset', owner: { login: 'someone' } };
const T1 = '2026-01-01T10:00:00Z';
const T2 = '2026-01-01T11:00:00Z';

const pull = (number, fields = {}) => ({
  number,
  state: 'closed',
  merged_at: null,
  closed_at: T2,
  head: { sha: SHA, ref: 'feature', repo: FORK },
  ...fields,
});

let nextRun = 600;
const workflowRun = (fields = {}) => {
  nextRun += 1;
  return {
    id: nextRun,
    name: `Run ${nextRun}`,
    path: '.github/workflows/superset-frontend.yml',
    status: 'queued',
    event: 'pull_request',
    created_at: '2026-01-01T09:00:00Z',
    head_branch: 'feature',
    head_repository: FORK,
    ...fields,
  };
};

// Runs the script. `pulls` are all PRs of the repository, `runs` all runs at
// SHA. `failCancel` maps a run id to the error its cancel throws, and
// `failOpenLookup` makes the open-PR lookup throw.
async function run({ pulls, runs, failCancel = {}, failOpenLookup = false }) {
  const log = { info: [], warning: [], failed: [], summary: [], cancelled: [] };
  const core = {
    info: message => log.info.push(message),
    warning: message => log.warning.push(message),
    setFailed: message => log.failed.push(message),
    summary: {
      addRaw(text) {
        log.summary.push(text);
        return this;
      },
      write: async () => {},
    },
  };
  const github = {
    paginate: (method, params) => method(params),
    rest: {
      pulls: {
        list: async ({ state, head }) => {
          if (state === 'open' && failOpenLookup) {
            throw Object.assign(new Error('Server Error'), { status: 500 });
          }
          return pulls.filter(
            pr =>
              pr.state === state &&
              `${pr.head.repo.owner.login}:${pr.head.ref}` === head,
          );
        },
      },
      actions: {
        listWorkflowRunsForRepo: async () => runs,
        cancelWorkflowRun: async ({ run_id: id }) => {
          if (failCancel[id]) throw failCancel[id];
          log.cancelled.push(id);
        },
      },
    },
  };
  const context = {
    repo: { owner: 'apache', repo: 'superset' },
    runId: 2,
    payload: {
      workflow_run: {
        id: 1,
        head_sha: SHA,
        head_branch: 'feature',
        head_repository: FORK,
      },
    },
  };
  await script(github, context, core);
  return log;
}

test('cancels the closed PR\'s active PR-event runs created before the close', async () => {
  const frontend = workflowRun();
  const finished = workflowRun({ status: 'completed' });
  const push = workflowRun({ event: 'push' });
  const afterClose = workflowRun({ created_at: '2026-01-01T11:00:05Z' });
  const log = await run({
    pulls: [pull(1)],
    runs: [frontend, finished, push, afterClose],
  });
  assert.deepEqual(log.cancelled, [frontend.id]);
  assert.deepEqual(log.failed, []);
  assert.match(log.summary.join(''), /Cancelled 1 of 1 active run/);
});

test('leaves the runs alone when no PR was closed without merging at this head', async () => {
  const log = await run({
    pulls: [pull(1, { merged_at: T2 })],
    runs: [workflowRun()],
  });
  assert.deepEqual(log.cancelled, []);
  assert.deepEqual(log.failed, []);
});

test('leaves the runs alone when the closed PR\'s head has moved to another commit', async () => {
  const log = await run({
    pulls: [
      pull(1, { head: { sha: 'b'.repeat(40), ref: 'feature', repo: FORK } }),
    ],
    runs: [workflowRun()],
  });
  assert.deepEqual(log.cancelled, []);
  assert.deepEqual(log.failed, []);
});

test('leaves the runs alone when the closed PR\'s branch is in another repository', async () => {
  // Same owner, branch name and commit, so the lookup by head returns it.
  const other = { ...FORK, full_name: 'someone/superset-copy' };
  const log = await run({
    pulls: [pull(1, { head: { sha: SHA, ref: 'feature', repo: other } })],
    runs: [workflowRun()],
  });
  assert.deepEqual(log.cancelled, []);
  assert.deepEqual(log.failed, []);
});

test('leaves a run alone while an open PR has the same head', async () => {
  const log = await run({
    pulls: [pull(1), pull(2, { state: 'open', closed_at: null })],
    runs: [workflowRun()],
  });
  assert.deepEqual(log.cancelled, []);
  assert.deepEqual(log.failed, []);
});

test('a second close on the same head spares the runs the first close started', async () => {
  // PR 1 closed at T1 and PR 2 at T2, both with the same branch and commit
  // as their head. The runs the first close started are still queued.
  const showtime = workflowRun({
    path: '.github/workflows/showtime-trigger.yml',
    created_at: '2026-01-01T10:00:02Z',
  });
  const ownTrigger = workflowRun({
    path: '.github/workflows/cancel-runs-on-pr-close-trigger.yml',
    created_at: '2026-01-01T10:00:02Z',
  });
  const frontend = workflowRun({ created_at: '2026-01-01T10:30:00Z' });
  const log = await run({
    pulls: [pull(1, { closed_at: T1 }), pull(2, { closed_at: T2 })],
    runs: [showtime, ownTrigger, frontend],
  });
  assert.deepEqual(log.cancelled, [frontend.id]);
});

// `closed` in a `types:` list, inline (`[opened, closed]`) or one per line.
const RUNS_ON_CLOSED =
  /^[ \t]+types:(?:\s*\[[^\]]*\bclosed\b|[ \t]*(?:#.*)?\n(?:[ \t]*(?:#.*|-.*)?\n)*[ \t]*-[ \t]*["']?closed\b)/m;

test('finds `closed` in an inline and in a block-style types list', () => {
  assert.match('    types: [opened, closed]\n', RUNS_ON_CLOSED);
  assert.match('    types:\n      - opened\n      - closed\n', RUNS_ON_CLOSED);
  assert.match('    types:\n    # why\n    - "closed"\n', RUNS_ON_CLOSED);
  assert.doesNotMatch(
    '    types: [opened]\n    paths:\n      - closed\n',
    RUNS_ON_CLOSED,
  );
  assert.doesNotMatch(
    '    types:\n      - opened\n    paths:\n      - closed\n',
    RUNS_ON_CLOSED,
  );
});

test('gives up quickly on a long types list without `closed`', () => {
  // Each line can match in one way only, so a failed match doesn't retry
  // every way of splitting the blank lines.
  const start = performance.now();
  assert.doesNotMatch(` types:\n${'\n'.repeat(500)}`, RUNS_ON_CLOSED);
  assert.doesNotMatch(` types:\n${'  - opened\n\n'.repeat(500)}`, RUNS_ON_CLOSED);
  assert.ok(performance.now() - start < 1000);
});

test('every workflow that runs on a PR close is on the list of runs to spare', () => {
  // A run that a close starts must never be cancelled by a later close of
  // another PR with the same head.
  const source = fs.readFileSync(WORKFLOW, 'utf8');
  const onClose = fs
    .readdirSync(WORKFLOWS)
    .filter(file => /\.ya?ml$/.test(file))
    .filter(file =>
      RUNS_ON_CLOSED.test(fs.readFileSync(path.join(WORKFLOWS, file), 'utf8')),
    );
  assert.ok(onClose.includes('showtime-trigger.yml'));
  for (const file of onClose) {
    assert.ok(
      source.includes(`'.github/workflows/${file}',`),
      `${file} runs on a PR close but is not spared`,
    );
  }
});

test('a close time that can\'t be read fails the job instead of cancelling nothing quietly', async () => {
  const frontend = workflowRun();
  const unreadable = await run({
    pulls: [pull(1, { closed_at: 'not a date' })],
    runs: [frontend],
  });
  assert.deepEqual(unreadable.cancelled, []);
  assert.equal(unreadable.failed.length, 1);
  assert.match(unreadable.failed[0], /closed_at/);

  // One unreadable time doesn't stop the others from being used.
  const mixed = await run({
    pulls: [pull(1, { closed_at: 'not a date' }), pull(2)],
    runs: [frontend],
  });
  assert.deepEqual(mixed.cancelled, [frontend.id]);
  assert.deepEqual(mixed.failed, []);
});

test('a cancel that fails is reported and fails the job', async () => {
  const refused = workflowRun();
  const fine = workflowRun();
  const log = await run({
    pulls: [pull(1)],
    runs: [refused, fine],
    failCancel: {
      [refused.id]: Object.assign(
        new Error('Resource not accessible by integration'),
        { status: 403 },
      ),
    },
  });
  assert.deepEqual(log.cancelled, [fine.id]);
  assert.equal(log.warning.length, 1);
  assert.match(log.warning[0], /Could not cancel run/);
  assert.equal(log.failed.length, 1);
  assert.match(log.failed[0], /1 of 2/);
  assert.match(log.summary.join(''), /Cancelled 1 of 2 active run/);
});

test('a run that completed before the cancel is not a failure', async () => {
  const gone = workflowRun();
  const log = await run({
    pulls: [pull(1)],
    runs: [gone],
    failCancel: {
      [gone.id]: Object.assign(new Error('Conflict'), { status: 409 }),
    },
  });
  assert.deepEqual(log.warning, []);
  assert.deepEqual(log.failed, []);
});

test('a failed open-PR lookup leaves the run, says so, and fails the job', async () => {
  const frontend = workflowRun();
  const log = await run({
    pulls: [pull(1)],
    runs: [frontend],
    failOpenLookup: true,
  });
  assert.deepEqual(log.cancelled, []);
  assert.equal(log.warning.length, 1);
  assert.match(log.warning[0], /Left run .*could not check for open PRs/);
  assert.doesNotMatch(log.warning[0], /Could not cancel/);
  assert.equal(log.failed.length, 1);
});

test('an error that is not an Error object is still logged', async () => {
  const frontend = workflowRun();
  const log = await run({
    pulls: [pull(1)],
    runs: [frontend],
    failCancel: { [frontend.id]: 'socket hang up' },
  });
  assert.match(log.warning[0], /socket hang up/);
});
