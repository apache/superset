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

// Used by check-db-migration-conflict.yml after a push to master or a
// release branch adds a migration. Warns each open PR against that branch
// whose own new migration branches off a revision that already has a child
// on the branch, which would give Alembic two heads once the PR merges,
// unless the PR also adds a merge revision that joins the two again.
//
// The branch's revisions are read from its checkout. PR files are read
// through the API only: no PR code is checked out or run.

const fs = require('node:fs');
const path = require('node:path');

const VERSIONS_DIR = 'superset/migrations/versions/';
const MARKER = '<!-- check-db-migration-conflict -->';
// The words of the warning's heading, as searched for in PR comments.
const WARNING_PHRASE = 'Possible DB migration conflict';
const LEGACY_HEADING = `### ⚠️ ${WARNING_PHRASE}`;
const BOT_LOGIN = 'github-actions[bot]';

// The quoted values assigned to `name` at the top level of a migration
// script, e.g. `down_revision = "abc"`, `down_revision: str = "abc"` or
// `down_revision = ("abc", "def")`, possibly over several lines.
function assigned(source, name) {
  const match = new RegExp(
    `^${name}\\s*(?::[^=\\n]*)?=\\s*(\\([^)]*\\)|[^\\n]*)`,
    'm',
  ).exec(source);
  if (!match) return null;
  return [...match[1].matchAll(/["']([^"']+)["']/g)].map(m => m[1]);
}

// `{ revision, downRevisions }` for a migration script, or null when the
// file does not declare a single revision.
function parseMigration(source) {
  const revision = assigned(source, 'revision');
  if (!revision || revision.length !== 1) return null;
  return {
    revision: revision[0],
    downRevisions: assigned(source, 'down_revision') || [],
  };
}

// Maps each revision to the revisions that list it as `down_revision`.
function childrenByParent(migrations) {
  const children = new Map();
  for (const { revision, downRevisions } of migrations) {
    for (const parent of downRevisions) {
      if (!children.has(parent)) children.set(parent, []);
      children.get(parent).push(revision);
    }
  }
  return children;
}

function readBranchMigrations(root) {
  const dir = path.join(root, VERSIONS_DIR);
  return fs
    .readdirSync(dir)
    .filter(name => name.endsWith('.py'))
    .map(name => parseMigration(fs.readFileSync(path.join(dir, name), 'utf8')))
    .filter(Boolean);
}

// `revision` and every revision that descends from it.
function descendants(revision, children) {
  const seen = new Set([revision]);
  const queue = [revision];
  while (queue.length) {
    for (const child of children.get(queue.pop()) || []) {
      if (!seen.has(child)) {
        seen.add(child);
        queue.push(child);
      }
    }
  }
  return seen;
}

// The conflicts a PR's new migrations would cause, worked out on the tree
// the branch would have with the PR merged: one entry per new migration
// whose parent already has a child on the branch that is not one of the
// PR's own revisions, and whose line never meets that child's line again.
// Two lines that share a descendant (a merge revision) end in the same
// head, so they are not a conflict; a merge revision that joins an older
// revision than the branch's head leaves the newer ones unmet, and those
// are reported. Only forks at a new migration's own parent count, so a
// branch that already has several heads does not make every PR conflict.
function findConflicts(prMigrations, branchMigrations) {
  const own = new Set(prMigrations.map(m => m.revision));
  // A revision the branch also has counts as the PR's version of it.
  const children = childrenByParent([
    ...branchMigrations.filter(m => !own.has(m.revision)),
    ...prMigrations,
  ]);
  const meets = (a, b) => {
    const reached = descendants(a, children);
    return [...descendants(b, children)].some(r => reached.has(r));
  };
  const conflicts = [];
  for (const migration of prMigrations) {
    for (const parent of migration.downRevisions) {
      const others = (children.get(parent) || []).filter(
        r => !own.has(r) && !meets(migration.revision, r),
      );
      if (others.length) {
        conflicts.push({
          revision: migration.revision,
          parent,
          others: [...others].sort(),
        });
      }
    }
  }
  return conflicts;
}

// Identifies one conflict, so a later run can tell a conflict it already
// reported from a new one.
function conflictKey(conflicts) {
  return conflicts
    .map(c => `${c.revision}<${c.parent}<${c.others.join('+')}`)
    .sort()
    .join(',');
}

function conflictBody(pull, branch, conflicts) {
  const lines = conflicts.map(
    c =>
      `- \`${c.revision}\` has \`down_revision\` \`${c.parent}\`, which ` +
      `\`${branch}\` already continues with ${c.others.map(r => `\`${r}\``).join(', ')}.`,
  );
  return [
    `${MARKER}`,
    `<!-- conflict: ${conflictKey(conflicts)} -->`,
    LEGACY_HEADING,
    '',
    `@${pull.user.login} a migration that landed on \`${branch}\` branches off the same ` +
      "parent revision as this PR's new migration. Alembic migrations form a single " +
      'linear chain, so merging this PR as-is would leave two heads, and ' +
      '`superset db upgrade` would fail with `Multiple head revisions are present`.',
    '',
    ...lines,
    '',
    'To fix it:',
    '',
    `1. Rebase this branch onto the latest \`${branch}\`.`,
    '2. Run `superset db heads` to see the current head.',
    "3. In your new migration's script, set `down_revision` (and the `Revises` line) " +
      'to that head, so the chain has a single head again.',
    '',
    'See [Merging DB Migrations](https://superset.apache.org/docs/contributing/development#merging-db-migrations) ' +
      'in the contributing guide for a worked example. This comment is updated ' +
      'when the conflict is resolved.',
  ].join('\n');
}

function resolvedBody(branch, hasMigrations) {
  return [
    `${MARKER}`,
    '<!-- conflict: none -->',
    '### DB migration conflict resolved',
    '',
    hasMigrations
      ? `This PR's new migrations no longer conflict with a migration on \`${branch}\`.`
      : 'This PR no longer adds a migration.',
  ].join('\n');
}

const isBot = comment => comment.user && comment.user.login === BOT_LOGIN;
// This workflow's own comments: written by the bot account, with the marker
// as the first thing in the body. A comment that only quotes the marker
// further down is not one of them, whoever wrote it.
const isOurs = comment => isBot(comment) && comment.body.startsWith(MARKER);
// Comments the earlier version of this workflow posted, without a marker.
const isLegacy = comment =>
  isBot(comment) && !comment.body.includes(MARKER) &&
  comment.body.startsWith(LEGACY_HEADING);
const reportedKey = comment => {
  const match = /<!-- conflict: (.*?) -->/.exec(comment.body);
  return match ? match[1] : null;
};

// The PR's new migration scripts, read at its head commit through the API.
async function prMigrations({ github, context, core }, pull) {
  const files = await github.paginate(github.rest.pulls.listFiles, {
    ...context.repo,
    pull_number: pull.number,
    per_page: 100,
  });
  const added = files.filter(
    f =>
      ['added', 'renamed', 'copied'].includes(f.status) &&
      f.filename.startsWith(VERSIONS_DIR) &&
      f.filename.endsWith('.py'),
  );
  const migrations = [];
  for (const file of added) {
    const { data } = await github.rest.repos.getContent({
      ...context.repo,
      path: file.filename,
      ref: pull.head.sha,
    });
    const parsed = parseMigration(
      Buffer.from(data.content, data.encoding || 'base64').toString('utf8'),
    );
    if (parsed) migrations.push(parsed);
    else core.info(`PR #${pull.number}: no revision found in ${file.filename}`);
  }
  return migrations;
}

// The open PRs against `branch` that may carry an unresolved warning: one
// search for the warning's heading, which the marked comment and the
// earlier workflow's comment both have and the resolved comment does not.
// This is what lets a PR that dropped its migrations be found without
// listing the comments of every open PR.
async function warnedPulls({ github, context, core }, branch) {
  const { owner, repo } = context.repo;
  try {
    const items = await github.paginate('GET /search/issues', {
      q: `repo:${owner}/${repo} is:pr is:open base:${branch} in:comments "${WARNING_PHRASE}"`,
      per_page: 100,
    });
    return new Set(items.map(item => item.number));
  } catch (error) {
    // Without the search, PRs that still add migrations are checked as
    // usual; a warning on a PR that dropped its migrations waits for the
    // next run.
    core.warning(`Search for warned PRs failed: ${error.message}`);
    return new Set();
  }
}

// Deletes this workflow's own comments in `ours`, except `keep`. Every one
// is tried, so a delete that fails does not stop the others; a comment that
// is already gone (404) counts as deleted. Any other failure is thrown once
// all were tried, so the PR is reported as an error, and the next run finds
// the comment again and retries.
async function deleteOthers({ github, context }, ours, keep) {
  const failed = [];
  for (const comment of ours) {
    if (keep && comment.id === keep.id) continue;
    try {
      await github.rest.issues.deleteComment({
        ...context.repo,
        comment_id: comment.id,
      });
    } catch (error) {
      if (error.status !== 404) failed.push(`${comment.id} (${error.message})`);
    }
  }
  if (failed.length) {
    throw new Error(`could not delete comment ${failed.join(', ')}`);
  }
}

// `conflicts` is empty when the PR has none, or adds no migrations at all
// (`hasMigrations` false): then the only possible writes are marking this
// workflow's own unresolved comment as resolved and deleting its older
// ones. On every path the newest of this workflow's comments is the one
// kept, and older ones a previous run failed to delete are deleted.
async function notify(
  { github, context, core },
  pull,
  branch,
  conflicts,
  hasMigrations = true,
) {
  const comments = await github.paginate(github.rest.issues.listComments, {
    ...context.repo,
    issue_number: pull.number,
    per_page: 100,
  });
  const ours = comments.filter(isOurs);
  const current = ours[ours.length - 1];

  if (!conflicts.length) {
    if (current && reportedKey(current) !== 'none') {
      core.info(`PR #${pull.number}: conflict resolved, updating the comment`);
      await github.rest.issues.updateComment({
        ...context.repo,
        comment_id: current.id,
        body: resolvedBody(branch, hasMigrations),
      });
    }
    await deleteOthers({ github, context }, ours, current);
    return 'clear';
  }

  const key = conflictKey(conflicts);
  const body = conflictBody(pull, branch, conflicts);
  if (current && reportedKey(current) === key) {
    core.info(`PR #${pull.number}: conflict already reported`);
    await deleteOthers({ github, context }, ours, current);
    return 'reported';
  }
  const legacy = comments.filter(isLegacy);
  if (!current && legacy.length) {
    // The author was already warned by the earlier version of this
    // workflow: its newest comment takes the new form, quietly, and older
    // ones are left alone rather than deleted in bulk.
    core.info(`PR #${pull.number}: conflict ${key}, adopting the earlier comment`);
    await github.rest.issues.updateComment({
      ...context.repo,
      comment_id: legacy[legacy.length - 1].id,
      body,
    });
    return 'adopted';
  }
  // A new comment rather than an edit, so the author is notified. The
  // comments it replaces are deleted, leaving one per PR.
  core.info(`PR #${pull.number}: new conflict ${key}`);
  await github.rest.issues.createComment({
    ...context.repo,
    issue_number: pull.number,
    body,
  });
  await deleteOthers({ github, context }, ours);
  return 'notified';
}

// Entry point. `root` is the checkout of the pushed commit.
async function check({ github, context, core }, root) {
  const branch = context.ref.replace(/^refs\/heads\//, '');
  const branchMigrations = readBranchMigrations(root);
  const warned = await warnedPulls({ github, context, core }, branch);
  const pulls = await github.paginate(github.rest.pulls.list, {
    ...context.repo,
    base: branch,
    state: 'open',
    per_page: 100,
  });
  core.info(`${pulls.length} open PR(s) against ${branch}`);
  const results = {};
  for (const pull of pulls) {
    try {
      const migrations = await prMigrations({ github, context, core }, pull);
      // A PR without new migrations is only looked at further when the
      // search says it may still carry a warning to mark resolved.
      if (!migrations.length && !warned.has(pull.number)) continue;
      const conflicts = findConflicts(migrations, branchMigrations);
      results[pull.number] = await notify(
        { github, context, core },
        pull,
        branch,
        conflicts,
        migrations.length > 0,
      );
    } catch (error) {
      // One PR's failure (a deleted head, a rate limit) must not stop the
      // others from being checked. Nothing gates on this job.
      core.warning(`PR #${pull.number}: ${error.message}`);
      results[pull.number] = 'error';
    }
  }
  return results;
}

module.exports = {
  MARKER,
  check,
  childrenByParent,
  conflictKey,
  findConflicts,
  parseMigration,
};
