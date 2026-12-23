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

// Runs the two scripts of hold-label-ci-gate.yml, as they are written in the
// workflow file, against a fake `github`, `context` and `core`.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const WORKFLOW = path.join(
  __dirname,
  '..',
  'workflows',
  'hold-label-ci-gate.yml',
);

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

// `setTimeout` is a parameter so that a test decides what a wait does.
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
const scriptFor = step =>
  new AsyncFunction(
    'github',
    'context',
    'core',
    'setTimeout',
    scriptOf(WORKFLOW, step),
  );
const cancelScript = scriptFor('Cancel in-progress workflow runs');
const rerunScript = scriptFor('Re-trigger cancelled workflow runs');

const SHA = 'a'.repeat(40);
const BASE = { full_name: 'apache/superset', owner: { login: 'apache' } };
const refused = () =>
  Object.assign(new Error('Resource not accessible by integration'), {
    status: 403,
  });
const alreadyRunning = () =>
  Object.assign(new Error('This workflow is already running'), {
    status: 403,
  });
const unavailable = () =>
  Object.assign(new Error('Service Unavailable'), { status: 503 });

let nextRun = 600;
const workflowRun = (fields = {}) => {
  nextRun += 1;
  return {
    id: nextRun,
    name: `Run ${nextRun}`,
    path: `.github/workflows/suite-${nextRun}.yml`,
    status: 'queued',
    conclusion: null,
    event: 'pull_request',
    run_number: nextRun,
    run_attempt: 1,
    head_branch: 'feature',
    head_repository: BASE,
    ...fields,
  };
};

// Runs one of the scripts for PR #1.
//   labels      the PR's labels when the API is asked
//   prState     the PR's state when the API is asked (default: `open`)
//   payload     the labels in the event payload (default: `labels`)
//   label       the label the event is about (default: `hold!`)
//   runs        the runs at SHA
//   others      other open PRs, as pulls.list returns them
//   failCancel  run id -> list of errors, one per cancel attempt
//   failRerun   run id -> the error its re-run is refused with
//   runNow      run id -> what the run looks like when it is read again
//   onWait      called with the number of waits so far, before each resolves
async function run(script, options) {
  const state = {
    labels: options.labels ?? [],
    prState: options.prState ?? 'open',
    runs: options.runs ?? [],
    others: options.others ?? [],
    failCancel: options.failCancel ?? {},
    failOthersLookup: options.failOthersLookup ?? false,
    failRerun: options.failRerun ?? {},
    runNow: options.runNow ?? {},
  };
  const log = {
    info: [],
    warning: [],
    failed: [],
    summary: [],
    cancelled: [],
    rerun: [],
    waits: [],
  };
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
  const named = names => names.map(name => ({ name }));
  // One page holds 100 runs. Only `paginate` reads past it.
  const page = async () => ({
    data: { workflow_runs: state.runs.slice(0, 100) },
  });
  const github = {
    paginate: async (method, params) =>
      method === page ? state.runs : method(params),
    rest: {
      pulls: {
        get: async () => ({
          data: { state: state.prState, labels: named(state.labels) },
        }),
        list: async ({ state: wanted, head }) => {
          if (state.failOthersLookup) throw unavailable();
          const mine = {
            number: 1,
            head: { sha: SHA, ref: 'feature', repo: BASE },
          };
          return [mine, ...state.others].filter(
            pr =>
              wanted === 'open' &&
              `${pr.head.repo.owner.login}:${pr.head.ref}` === head,
          );
        },
      },
      actions: {
        listWorkflowRunsForRepo: page,
        cancelWorkflowRun: async ({ run_id: id }) => {
          const error = state.failCancel[id]?.shift();
          if (error) throw error;
          log.cancelled.push(id);
          const found = state.runs.find(r => r.id === id);
          if (found) found.status = 'completed';
        },
        reRunWorkflow: async ({ run_id: id }) => {
          if (state.failRerun[id]) throw state.failRerun[id];
          log.rerun.push(id);
        },
        getWorkflowRun: async ({ run_id: id }) => {
          if (state.runNow[id] instanceof Error) throw state.runNow[id];
          const found = state.runs.find(r => r.id === id);
          return { data: { ...found, ...state.runNow[id] } };
        },
      },
    },
  };
  const context = {
    repo: { owner: 'apache', repo: 'superset' },
    runId: 2,
    payload: {
      action: options.action,
      label: { name: options.label ?? 'hold!' },
      pull_request: {
        number: 1,
        head: { sha: SHA, ref: 'feature', repo: BASE },
        labels: named(options.payload ?? state.labels),
      },
    },
  };
  const wait = (resolve, ms) => {
    log.waits.push(ms);
    options.onWait?.(log.waits.length, state);
    resolve();
  };
  await script(github, context, core, wait);
  return log;
}

test('a hold label added by hand cancels the active runs in one pass', async () => {
  const frontend = workflowRun();
  const rerunByHand = workflowRun({ run_attempt: 2 });
  const finished = workflowRun({ status: 'completed' });
  const labeler = workflowRun({
    path: '.github/workflows/wiki-labeler-trigger.yml',
  });
  const gate = workflowRun({ path: '.github/workflows/hold-label-ci-gate.yml' });
  const log = await run(cancelScript, {
    action: 'labeled',
    label: 'hold:audit-gha',
    labels: ['hold:audit-gha'],
    runs: [frontend, rerunByHand, finished, labeler, gate],
  });
  assert.deepEqual(log.cancelled, [frontend.id, rerunByHand.id]);
  assert.deepEqual(log.waits, []);
  assert.deepEqual(log.failed, []);
});

test('the PR-close and Showtime trigger runs are left alone', async () => {
  const triggers = () => [
    workflowRun({
      path: '.github/workflows/cancel-runs-on-pr-close-trigger.yml',
    }),
    workflowRun({ path: '.github/workflows/showtime-trigger.yml' }),
  ];
  // On a hold label added by hand.
  const frontend = workflowRun();
  const labeled = await run(cancelScript, {
    action: 'labeled',
    labels: ['hold!'],
    runs: [frontend, ...triggers()],
  });
  assert.deepEqual(labeled.cancelled, [frontend.id]);

  // On a push, where the PR is closed while the job is still looking.
  const backend = workflowRun();
  const pushed = await run(cancelScript, {
    action: 'synchronize',
    labels: ['hold!'],
    runs: [backend],
    onWait: (n, state) => {
      if (n === 1) state.runs.push(...triggers());
    },
  });
  assert.deepEqual(pushed.cancelled, [backend.id]);
  assert.deepEqual(pushed.failed, []);
});

test('nothing is cancelled when the hold is already off the PR', async () => {
  const log = await run(cancelScript, {
    action: 'labeled',
    labels: [],
    payload: ['hold!'],
    runs: [workflowRun()],
  });
  assert.deepEqual(log.cancelled, []);
});

test('a label run that starts after its hold came off leaves the re-run alone', async () => {
  const rerun = workflowRun({ status: 'in_progress', run_attempt: 2 });
  const log = await run(cancelScript, {
    action: 'labeled',
    label: 'hold!',
    labels: ['hold:audit-gha'],
    runs: [rerun],
  });
  assert.deepEqual(log.cancelled, []);
});

test('a push to a PR whose only holds are hold:audit-* cancels nothing', async () => {
  for (const action of ['synchronize', 'reopened', 'ready_for_review']) {
    const log = await run(cancelScript, {
      action,
      labels: ['hold:audit-gha', 'hold:audit-scripts'],
      runs: [workflowRun()],
    });
    assert.deepEqual(log.cancelled, [], action);
    assert.deepEqual(log.waits, [], action);
  }
});

test('a push to a held PR cancels its runs and looks again for late ones', async () => {
  const frontend = workflowRun();
  const late = workflowRun();
  const later = workflowRun();
  const log = await run(cancelScript, {
    action: 'synchronize',
    labels: ['hold!', 'hold:audit-gha'],
    runs: [frontend],
    onWait: (count, state) => {
      if (count === 1) state.runs.push(late);
      // After one pass that found nothing, a run still turns up.
      if (count === 3) state.runs.push(later);
    },
  });
  assert.deepEqual(log.cancelled, [frontend.id, late.id, later.id]);
  // Passes: frontend, late, none, later, none, none.
  assert.equal(log.waits.length, 5);
  assert.deepEqual(log.failed, []);
  assert.match(log.summary.join(''), /Cancelled 3 run\(s\)/);
});

test('the look for late runs is bounded and says when it gave up', async () => {
  const log = await run(cancelScript, {
    action: 'synchronize',
    labels: ['hold!'],
    runs: [],
    onWait: (count, state) => state.runs.push(workflowRun()),
  });
  assert.ok(log.waits.length < 20);
  assert.equal(log.cancelled.length, log.waits.length);
  assert.ok(log.info.some(line => /Stopped looking after \d+ passes/.test(line)));
});

test('a cancel that failed is tried again on the next pass', async () => {
  const frontend = workflowRun();
  const log = await run(cancelScript, {
    action: 'synchronize',
    labels: ['hold!'],
    runs: [frontend],
    failCancel: { [frontend.id]: [unavailable()] },
  });
  assert.deepEqual(log.cancelled, [frontend.id]);
  assert.equal(log.warning.length, 1);
  assert.deepEqual(log.failed, []);
});

test('a cancel that keeps failing fails the job', async () => {
  const frontend = workflowRun();
  const log = await run(cancelScript, {
    action: 'labeled',
    labels: ['hold!'],
    runs: [frontend],
    failCancel: { [frontend.id]: [unavailable()] },
  });
  assert.deepEqual(log.cancelled, []);
  assert.equal(log.failed.length, 1);
  assert.match(log.failed[0], /1 run\(s\) could not be cancelled/);
});

test('a run that completed before the cancel is not a failure', async () => {
  const frontend = workflowRun();
  const log = await run(cancelScript, {
    action: 'labeled',
    labels: ['hold!'],
    runs: [frontend],
    failCancel: {
      [frontend.id]: [Object.assign(new Error('Conflict'), { status: 409 })],
    },
  });
  assert.deepEqual(log.warning, []);
  assert.deepEqual(log.failed, []);
});

test('a read-only token stops the job with an explanation, without failing it', async () => {
  const first = workflowRun();
  const second = workflowRun();
  const log = await run(cancelScript, {
    action: 'synchronize',
    labels: ['hold!'],
    runs: [first, second],
    failCancel: { [first.id]: [refused()], [second.id]: [refused()] },
  });
  assert.deepEqual(log.cancelled, []);
  assert.deepEqual(log.waits, []);
  assert.equal(log.warning.length, 1);
  assert.match(log.warning[0], /read-only/);
  assert.match(log.summary.join(''), /read-only/);
  assert.deepEqual(log.failed, []);
});

test('a 403 that is not about the token\'s permissions is a failure like any other', async () => {
  const frontend = workflowRun();
  const log = await run(cancelScript, {
    action: 'labeled',
    labels: ['hold!'],
    runs: [frontend],
    failCancel: {
      [frontend.id]: [
        Object.assign(new Error('You have exceeded a secondary rate limit'), {
          status: 403,
        }),
      ],
    },
  });
  assert.match(log.warning[0], /Could not cancel run/);
  assert.equal(log.failed.length, 1);
});

test('runs that another open PR with the same head still needs are left alone', async () => {
  // The same branch opened against two bases: both PRs have this head, and
  // nothing on a run says which PR it belongs to.
  const shared = workflowRun();
  const elsewhere = workflowRun({ head_branch: 'other-branch' });
  const log = await run(cancelScript, {
    action: 'synchronize',
    labels: ['hold!'],
    runs: [shared, elsewhere],
    others: [{ number: 2, head: { sha: SHA, ref: 'feature', repo: BASE } }],
  });
  assert.deepEqual(log.cancelled, [elsewhere.id]);
  assert.ok(log.info.some(line => line.includes(`Left run ${shared.id}`) && line.includes('#2')));
  assert.deepEqual(log.failed, []);
});

test('a second PR that opens on the same head between passes spares the later runs', async () => {
  const first = workflowRun();
  const late = workflowRun();
  const log = await run(cancelScript, {
    action: 'synchronize',
    labels: ['hold!'],
    runs: [first],
    onWait: (count, state) => {
      if (count === 1) {
        state.others.push({
          number: 2,
          head: { sha: SHA, ref: 'feature', repo: BASE },
        });
        state.runs.push(late);
      }
    },
  });
  assert.deepEqual(log.cancelled, [first.id]);
  assert.ok(log.info.some(line => line.includes(`Left run ${late.id}`) && line.includes('#2')));
  assert.deepEqual(log.failed, []);
});

test('an open PR on the same branch at another commit does not spare the runs', async () => {
  const frontend = workflowRun();
  const log = await run(cancelScript, {
    action: 'labeled',
    labels: ['hold!'],
    runs: [frontend],
    others: [
      { number: 2, head: { sha: 'b'.repeat(40), ref: 'feature', repo: BASE } },
    ],
  });
  assert.deepEqual(log.cancelled, [frontend.id]);
});

test('a run is left alone when the other open PRs can\'t be checked', async () => {
  const frontend = workflowRun();
  const unknown = workflowRun({ head_repository: null });
  const log = await run(cancelScript, {
    action: 'labeled',
    labels: ['hold!'],
    runs: [frontend, unknown],
    failOthersLookup: true,
  });
  assert.deepEqual(log.cancelled, []);
  assert.match(log.warning[0], /Left run .*could not check for other open PRs/);
  assert.equal(log.failed.length, 1);
});

test('on a push, a run that was re-run is not cancelled', async () => {
  // The hold comes off during the wait: rerun-on-unhold starts a second
  // attempt of the cancelled run on the same commit, and this job must not
  // cancel it again on its way out.
  const frontend = workflowRun();
  const log = await run(cancelScript, {
    action: 'synchronize',
    labels: ['hold!'],
    runs: [frontend],
    onWait: (count, state) => {
      if (count === 1) {
        frontend.status = 'queued';
        frontend.run_attempt = 2;
        state.runs.push(workflowRun({ run_attempt: 2 }));
      }
    },
  });
  assert.deepEqual(log.cancelled, [frontend.id]);
});

test('the job stops when the hold comes off during a wait', async () => {
  const frontend = workflowRun();
  const late = workflowRun();
  const log = await run(cancelScript, {
    action: 'synchronize',
    labels: ['hold!'],
    runs: [frontend],
    onWait: (count, state) => {
      state.labels = [];
      state.runs.push(late);
    },
  });
  assert.deepEqual(log.cancelled, [frontend.id]);
  assert.equal(log.waits.length, 1);
});

test('removing the last hold re-runs the newest cancelled run of each workflow', async () => {
  const older = workflowRun({
    path: '.github/workflows/a.yml',
    status: 'completed',
    conclusion: 'cancelled',
  });
  const newer = workflowRun({
    path: '.github/workflows/a.yml',
    status: 'completed',
    conclusion: 'cancelled',
  });
  const passed = workflowRun({ status: 'completed', conclusion: 'success' });
  const labeler = workflowRun({
    path: '.github/workflows/wiki-labeler-trigger.yml',
    status: 'completed',
    conclusion: 'cancelled',
  });
  const log = await run(rerunScript, {
    action: 'unlabeled',
    labels: [],
    runs: [older, newer, passed, labeler],
  });
  assert.deepEqual(log.rerun, [newer.id]);
  assert.deepEqual(log.failed, []);
});

test('taking a hold off a closed PR re-runs nothing', async () => {
  const cancelled = workflowRun({ status: 'completed', conclusion: 'cancelled' });
  const closed = await run(rerunScript, {
    action: 'unlabeled',
    labels: [],
    prState: 'closed',
    runs: [cancelled],
  });
  assert.deepEqual(closed.rerun, []);
  assert.deepEqual(closed.failed, []);
  const open = await run(rerunScript, {
    action: 'unlabeled',
    labels: [],
    runs: [cancelled],
  });
  assert.deepEqual(open.rerun, [cancelled.id]);
});

test('the re-run reads every page of runs', async () => {
  const runs = Array.from({ length: 101 }, () =>
    workflowRun({ status: 'completed', conclusion: 'success' }),
  );
  runs[100].conclusion = 'cancelled';
  const log = await run(rerunScript, {
    action: 'unlabeled',
    labels: [],
    runs,
  });
  assert.deepEqual(log.rerun, [runs[100].id]);
});

test('the re-run goes by the labels on the PR, not the ones in the event', async () => {
  const cancelled = workflowRun({ status: 'completed', conclusion: 'cancelled' });
  // Another hold went on after the event.
  const held = await run(rerunScript, {
    action: 'unlabeled',
    labels: ['hold:testing!'],
    payload: [],
    runs: [cancelled],
  });
  assert.deepEqual(held.rerun, []);
  // The other hold in the event has come off since.
  const clear = await run(rerunScript, {
    action: 'unlabeled',
    labels: ['doc'],
    payload: ['hold:testing!'],
    runs: [cancelled],
  });
  assert.deepEqual(clear.rerun, [cancelled.id]);
});

test('hold:audit-* labels that stay do not stop the re-run when another hold comes off', async () => {
  const cancelled = workflowRun({ status: 'completed', conclusion: 'cancelled' });
  const unhold = (label, labels) =>
    run(rerunScript, { action: 'unlabeled', label, labels, runs: [cancelled] });

  const auditStays = await unhold('hold!', ['hold:audit-gha']);
  assert.deepEqual(auditStays.rerun, [cancelled.id]);
  // Another manual hold still keeps CI cancelled.
  const manualStays = await unhold('hold!', ['hold:audit-gha', 'hold:testing!']);
  assert.deepEqual(manualStays.rerun, []);
  // An audit hold that comes off waits for the rest.
  const auditOff = await unhold('hold:audit-gha', ['hold:audit-config']);
  assert.deepEqual(auditOff.rerun, []);
  const lastAuditOff = await unhold('hold:audit-gha', []);
  assert.deepEqual(lastAuditOff.rerun, [cancelled.id]);
});

test('a re-run that fails fails the job, and a read-only token explains itself', async () => {
  const first = workflowRun({ status: 'completed', conclusion: 'cancelled' });
  const second = workflowRun({ status: 'completed', conclusion: 'cancelled' });
  const broken = await run(rerunScript, {
    action: 'unlabeled',
    labels: [],
    runs: [first, second],
    failRerun: { [first.id]: unavailable() },
  });
  assert.deepEqual(broken.rerun, [second.id]);
  assert.equal(broken.failed.length, 1);

  const readOnly = await run(rerunScript, {
    action: 'unlabeled',
    labels: [],
    runs: [first, second],
    failRerun: { [first.id]: refused(), [second.id]: refused() },
  });
  assert.deepEqual(readOnly.rerun, []);
  assert.equal(readOnly.warning.length, 1);
  assert.match(readOnly.warning[0], /read-only/);
  assert.deepEqual(readOnly.failed, []);
});

test('a run that another unhold job re-ran first is not a failure', async () => {
  // Two holds come off together. Both jobs see no hold and list the same
  // cancelled run; the other job re-runs it first, so this one is refused.
  const taken = workflowRun({ status: 'completed', conclusion: 'cancelled' });
  const mine = workflowRun({ status: 'completed', conclusion: 'cancelled' });
  const log = await run(rerunScript, {
    action: 'unlabeled',
    labels: [],
    runs: [taken, mine],
    failRerun: { [taken.id]: alreadyRunning() },
    runNow: {
      [taken.id]: { status: 'queued', conclusion: null, run_attempt: 2 },
    },
  });
  assert.deepEqual(log.rerun, [mine.id]);
  assert.deepEqual(log.warning, []);
  assert.deepEqual(log.failed, []);
  assert.ok(log.info.some(line => /already/.test(line) && line.includes(taken.id)));
});

test('a refused re-run of a run that is still cancelled fails the job', async () => {
  const stuck = workflowRun({ status: 'completed', conclusion: 'cancelled' });
  const unread = workflowRun({ status: 'completed', conclusion: 'cancelled' });
  const log = await run(rerunScript, {
    action: 'unlabeled',
    labels: [],
    runs: [stuck, unread],
    failRerun: { [stuck.id]: alreadyRunning(), [unread.id]: unavailable() },
    runNow: { [unread.id]: unavailable() },
  });
  assert.deepEqual(log.rerun, []);
  assert.equal(log.warning.length, 2);
  assert.equal(log.failed.length, 1);
});
