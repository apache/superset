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

// Runs one actions/github-script step of pr-sweep.yml in a process of its
// own, the way the runner does: `node sweep-step.js "<step name>"`, with the
// step's `env:` in the environment. pr-sweep.test.js starts one per step, so
// what one step hands the next has to get through a real process start.
//
// GitHub is a stand-in: SWEEP_FAKE_PRS open PRs, each needing a full wiki
// pass and each changing a workflow file. What the step did is written as
// JSON to the file named by STEP_RESULT.

const fs = require('node:fs');
const path = require('node:path');

const WORKFLOW = path.join(__dirname, '../../workflows/pr-sweep.yml');

/** The `env:` map (values as written) and `script: |` block of the step with the given name. */
function stepOf(name, file = WORKFLOW) {
  const lines = fs.readFileSync(file, 'utf8').split('\n');
  const start = lines.findIndex(line => line.trim() === `- name: ${name}`);
  if (start === -1) throw new Error(`no step named "${name}" in ${file}`);
  const indent = lines[start].indexOf('-');
  const length = lines.slice(start + 1).findIndex(line => line.trim() && line.search(/\S/) <= indent);
  const step = lines.slice(start, length === -1 ? undefined : start + 1 + length);
  // The lines nested under `key`, without their indentation.
  const blockOf = key => {
    const at = step.findIndex(line => line.trim() === key);
    if (at === -1) return [];
    const depth = step[at].search(/\S/);
    const body = [];
    for (const line of step.slice(at + 1)) {
      if (line.trim() && line.search(/\S/) <= depth) break;
      body.push(line.slice(depth + 2));
    }
    return body;
  };
  const env = {};
  for (const line of blockOf('env:')) {
    const match = /^([A-Z_]+): (.*)$/.exec(line);
    if (match) env[match[1]] = match[2];
  }
  const condition = step.find(line => line.trim().startsWith('if: '))?.trim().slice(4) ?? '';
  return { env, script: blockOf('script: |').join('\n'), if: condition };
}

const pullNumber = index => 40001 + index;
const shaOf = number => number.toString(16).padStart(40, '0');

function fakeGithub(count, calls) {
  const called = name => { calls[name] = (calls[name] ?? 0) + 1; };
  const numbers = Array.from({ length: count }, (_, index) => pullNumber(index));
  const searchNode = number => ({
    number,
    title: 'fix(dashboard): load charts correctly',
    isDraft: false,
    headRefOid: shaOf(number),
    author: { login: `contributor-${number}` },
    labels: { nodes: ['size/L', 'change:backend', 'review:checkpoint'].map(name => ({ name })) },
    readyEvents: { nodes: [] },
    // No labeling marker, so the PR needs a full pass.
    commits: { nodes: [{ commit: { oid: shaOf(number), status: { contexts: [{
      context: 'check-hold-label',
      state: 'FAILURE',
      description: 'Not evaluated: the wiki hold labels were not applied; the next PR sweep retries',
      createdAt: '2026-12-11T10:00:00Z',
    }] } } }] },
  });
  return {
    graphql: async (query, variables) => {
      if ('q' in variables) {
        called('search');
        return { search: { issueCount: count, pageInfo: { hasNextPage: false }, nodes: numbers.map(searchNode) } };
      }
      called('removals');
      return { repository: { pullRequest: {
        author: { login: `contributor-${variables.number}` },
        baseRefName: 'master',
        headRefName: 'branch',
        headRepository: { nameWithOwner: 'someone/superset' },
        labels: { nodes: [] },
        timelineItems: { nodes: [] },
      } } };
    },
    paginate: async (method, args) => method(args),
    rest: {
      actions: { listWorkflowRuns: async () => ({ data: { workflow_runs: [] } }) },
      repos: {
        createCommitStatus: async () => called('createCommitStatus'),
        listCommitStatusesForRef: async () => ({ data: [] }),
      },
      pulls: {
        list: async () => {
          called('pulls.list');
          return numbers.map(number => ({ number, head: { sha: shaOf(number) }, labels: [{ name: 'hold!' }] }));
        },
        listFiles: async () => [{ filename: '.github/workflows/ci.yml' }],
      },
      issues: {
        listLabelsOnIssue: async () => [],
        addLabels: async () => called('addLabels'),
        removeLabel: async () => called('removeLabel'),
      },
    },
  };
}

async function main() {
  const calls = {};
  const result = { outputs: {}, failed: [], warnings: [], summary: '', calls };
  const core = {
    info() {},
    warning: message => result.warnings.push(String(message)),
    setFailed: message => result.failed.push(String(message)),
    setOutput: (name, value) => { result.outputs[name] = value; },
    summary: {
      addHeading() { return this; },
      addRaw(text) { result.summary += text; return this; },
      write: async () => {},
    },
  };
  const holdsPage = fs.readFileSync(path.join(__dirname, 'Audit-Hold-Paths.md'), 'utf8');
  global.fetch = async url => {
    const page = String(url).split('/').pop();
    calls[page] = (calls[page] ?? 0) + 1;
    return page === 'Audit-Hold-Paths.md' ? { ok: true, text: async () => holdsPage } : { ok: false, status: 404 };
  };
  const context = {
    repo: { owner: 'apache', repo: 'superset' },
    serverUrl: 'https://github.com',
    runId: 1,
    eventName: 'workflow_dispatch',
    payload: {},
  };
  const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
  const script = new AsyncFunction('github', 'context', 'core', 'require', stepOf(process.argv[2]).script);
  try {
    await script(fakeGithub(Number(process.env.SWEEP_FAKE_PRS), calls), context, core, require);
  } catch (error) {
    // github-script fails the step with the message of whatever the script threw.
    core.setFailed(error.message);
  }
  fs.writeFileSync(process.env.STEP_RESULT, JSON.stringify(result));
  process.exitCode = result.failed.length ? 1 : 0;
}

if (require.main === module) main();

module.exports = { stepOf };
