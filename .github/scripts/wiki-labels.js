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

// Reads the wiki pages that drive labels and review requests. The pages are
// indexed at https://github.com/apache/superset/wiki/Labeling-Automation
//
// wiki-labeler.yml calls the functions at the bottom of this file to apply
// labels and request reviews, and wiki-labels-lint.yml calls `lintPages`
// after every wiki edit, so all of them read a page the same way.
//
// The page format, kept simple on purpose:
//   ---                 everything above the first `---` line is editing notes
//   ## some-label       a label
//   - entry             one of its entries (a handle, or a path pattern)
//   Reviewers:          the list under this line names reviewers instead
//   - @handle
// Any other heading below the rule line (`# x`, `### x`) is one CI can't
// use, and is reported. Any other line is prose and is not read.

const fs = require('fs');
const path = require('path');

// Labels the Label-Rosters page may apply. The org labels are named after
// GitHub orgs, as supersetbot's `orglabel` command applied them, so existing
// labels and searches carry over.
const ROSTER_LABELS = [
  'utsc2026',
  'preset-io',
  'airbnb',
  'dropbox',
  'lyft',
  'Superset-Community-Partners',
  'CybercentreCanada',
  'TechAudit-BI',
];

// Wiki edits are not reviewed, so each page is limited in what it can
// assign. `labels` are exact names, `prefixes` are name prefixes, and
// `anyLabel` lets the page name its own labels, minus the reserved ones
// (see `isReserved`).
const PAGES = {
  rosters: {
    page: 'Label-Rosters',
    entries: 'handles',
    labels: ROSTER_LABELS,
    allows: ROSTER_LABELS.map(label => `\`${label}\``).join(', '),
  },
  holds: {
    page: 'Audit-Hold-Paths',
    entries: 'globs',
    prefixes: ['hold:audit-'],
    allows: 'labels starting with `hold:audit-`',
    // A listed reviewer clears one of these, or the PR's author when they
    // have write access (see `mayClear`).
    needsReviewers: true,
  },
};

const REVIEWER_LIST_NAMES = ['reviewers', 'reviewer', 'auditors', 'auditor'];
const HANDLE_CHARACTERS = 'abcdefghijklmnopqrstuvwxyz0123456789-';
const BOT_SUFFIX = '[bot]';

// GitHub caps how many reviewers a PR can have, and nobody wants a wiki
// edit to page the whole project.
const MAX_REVIEW_REQUESTS = 15;

/**
 * Labels a page can never assign unless it is listed for that page above:
 * - anything containing "hold", because the check-hold-label status that
 *   wiki-labeler.yml sets blocks a merge
 *   on any label containing that word;
 * - the showtime labels, which start preview environments;
 * - a label another page owns.
 * The path labeler also removes its labels from PRs that do not match, so
 * this keeps a wiki edit from stripping those labels as well.
 */
function isReserved(kind, label) {
  const ownedElsewhere = Object.entries(PAGES).some(
    ([other, { labels = [] }]) => other !== kind && labels.includes(label),
  );
  return label.toLowerCase().includes('hold') || label.startsWith('🎪') || ownedElsewhere;
}

function mayAssign(kind, label) {
  const { labels = [], prefixes = [], anyLabel = false } = PAGES[kind];
  if (labels.includes(label)) return true;
  if (prefixes.some(prefix => label.startsWith(prefix) && label.length > prefix.length)) return true;
  return anyLabel && !isReserved(kind, label);
}

// Glob syntax beyond `*`, `?` and `**`: braces, classes, extglobs, negation.
const UNREADABLE_GLOB = /[[\]{}()!+@\\]/;

// Characters a label name can't have here. CI writes label names into PR
// comments inside a code span, and these would end the span or start a
// mention or a link.
const UNSAFE_IN_LABEL = /[`@[\]()<>]/;

/** "`text`" -> "text"; anything else comes back trimmed. */
function unquote(text) {
  const trimmed = text.trim();
  const quoted = trimmed.length > 1 && trimmed.startsWith('`') && trimmed.endsWith('`');
  return quoted ? trimmed.slice(1, -1).trim() : trimmed;
}

/** "@Some-User" -> "some-user"; null if it is not a GitHub handle. */
function toHandle(text) {
  const login = (text.startsWith('@') ? text.slice(1) : text).toLowerCase();
  const name = login.endsWith(BOT_SUFFIX) ? login.slice(0, -BOT_SUFFIX.length) : login;
  const valid = name.length > 0 && [...name].every(char => HANDLE_CHARACTERS.includes(char));
  return valid ? login : null;
}

function hasWhitespace(text) {
  return text.includes(' ') || text.includes('\t');
}

// A run of `#` with a space after it, or alone on its line, however the
// line is indented, and `##` or more with none ("##hold:audit-x"), so a
// typo can't join the section above. "#123" starts no heading.
const HEADING = /^\s*(#{2,}|#(\s|$))/;

// A list item written with a marker other than "- " or "* ": "+ x",
// "1. x", "2) x", or "-" or "*" with a tab after it.
const OTHER_ITEM = /^(\+\s|\d+[.)]\s|[-*]\t)/;

// What a path pattern has and a GitHub handle never does.
const PATH_CHARACTERS = ['/', '.', '*', '?'];

/**
 * Whether a list item that is no handle was meant as a path pattern: its
 * leading code span when it has one, else the whole item unless it has
 * spaces, holds a character only a path has.
 */
function looksLikePath(value, quoted) {
  const text = value.startsWith('`') ? value.slice(1).split('`')[0] : value;
  if (!quoted && hasWhitespace(text)) return false;
  return PATH_CHARACTERS.some(char => text.includes(char));
}

/**
 * What one line of a page is: a label heading, another heading, a list
 * item, a list item with a marker CI does not read, a list name, or prose.
 */
function readLine(line) {
  const text = line.trim();
  if (line.startsWith('## ')) {
    return { type: 'label', value: unquote(line.slice(3)) };
  }
  if (HEADING.test(line)) {
    return { type: 'heading', value: text };
  }
  if (text.startsWith('- ') || text.startsWith('* ')) {
    const raw = text.slice(2).trim();
    // Quoted when it starts with a code span, so a pattern with a remark
    // after it is not taken for a note.
    return { type: 'item', value: unquote(raw), quoted: raw.startsWith('`') };
  }
  if (OTHER_ITEM.test(text)) {
    return { type: 'other-item', value: text };
  }
  // "Reviewers:", or "**Reviewers:**" for editors who like it bold.
  const plain = text.split('*').join('').trim();
  if (plain.endsWith(':')) {
    const name = plain.slice(0, -1).trim().toLowerCase();
    return { type: 'list', reviewers: REVIEWER_LIST_NAMES.includes(name) };
  }
  return { type: 'prose' };
}

/**
 * Parse one page.
 *
 * Returns `rules`, a Map of label -> entries holding only what CI acts on
 * (labels the page may assign, well-formed entries); `reviewers`, a Map of
 * label -> handles for the labels in `rules` that name reviewers;
 * `problems`, a list of `{ line, message }` for everything an editor most
 * likely got wrong; and `dropped`, a Set of the headings of the sections
 * that are not in `rules` as written: a heading CI ignores, a section a
 * path pattern or a list item was left out of, or one with no entries at
 * all. Applying
 * labels uses `rules` and carries on past the problems; the lint job fails
 * on them. A page whose labels gate
 * merges is refused when anything was dropped (see `refuseUnreadable`).
 */
function parse(kind, text) {
  const { page, entries, allows, needsReviewers = false } = PAGES[kind];
  const lines = text.split('\n').map(line => line.trimEnd());
  const problems = [];
  const sections = [];

  const firstRule = lines.findIndex(line => line.trim() === '---');
  let section = null;
  let listingReviewers = false;

  lines.forEach((line, index) => {
    if (index <= firstRule) return;
    const number = index + 1;
    const { type, value, quoted, reviewers } = readLine(line);

    if (type === 'label') {
      section = { label: value, line: number, values: [], reviewers: [], lost: false };
      sections.push(section);
      listingReviewers = false;
    } else if (type === 'heading') {
      // Its own section, so what is listed under it does not join the
      // section above.
      section = { label: value, line: number, values: [], reviewers: [], lost: true, unusable: true };
      sections.push(section);
      listingReviewers = false;
    } else if (type === 'list') {
      listingReviewers = reviewers;
    } else if (type === 'other-item' && section) {
      // Skipping it would leave its path unheld, or its reviewer unlisted,
      // with nothing reported.
      section.lost = true;
      problems.push({
        line: number,
        message: `"${value}" is not read as a list item. Start each list item with "- ".`,
      });
    } else if (type === 'item' && section) {
      // On a path page an `@handle` is a reviewer wherever it is listed.
      const isReviewer = listingReviewers || (entries === 'globs' && value.startsWith('@'));
      if (isReviewer || entries === 'handles') {
        const handle = toHandle(value);
        if (!handle && entries === 'globs' && looksLikePath(value, quoted)) {
          // A path listed under "Reviewers:", or one starting with "@".
          section.lost = true;
          problems.push({
            line: number,
            message: `"${value}" is read as a reviewer, not as a path pattern, and is not a GitHub handle. List path patterns above "Reviewers:"; one can't start with "@". Or, if this is a reviewer, write a single \`@handle\`.`,
          });
        } else if (!handle) {
          problems.push({
            line: number,
            message: `"${value}" is not a GitHub handle. Put one handle on each list item.`,
          });
        } else if (isReviewer) {
          section.reviewers.push(handle);
        } else {
          section.values.push(handle);
        }
      } else if (hasWhitespace(value)) {
        // A list item with spaces is a note, unless backticks say it was
        // meant as a pattern.
        if (quoted) {
          section.lost = true;
          problems.push({
            line: number,
            message: `"${value}" is not a path pattern. Use one pattern per list item, with no spaces.`,
          });
        }
      } else if (value.startsWith('/') || value.startsWith('./') || value.includes('\\')) {
        section.lost = true;
        problems.push({
          line: number,
          message: `"${value}" will never match. Patterns are relative to the repository root, with no leading "/" or "./", and use "/" between folders.`,
        });
      } else if (entries === 'globs' && UNREADABLE_GLOB.test(value)) {
        // Kept, `globMatches` would count it as matching every file while
        // the labeler reads it as written, and the two would undo each
        // other's work on every PR.
        section.lost = true;
        problems.push({
          line: number,
          message: `"${value}" uses glob syntax CI does not read: only \`*\`, \`?\` and \`**\` are wildcards here. Write one plain pattern per list item.`,
        });
      } else if (value) {
        section.values.push(value);
      }
    }
  });

  const rules = new Map();
  const reviewers = new Map();
  const firstLine = new Map();
  const dropped = new Set();
  for (const { label, line, values, reviewers: people, lost, unusable } of sections) {
    if (lost) dropped.add(label);
    if (unusable) {
      problems.push({
        line,
        message: `"${label}" is not a label heading, so CI ignores this section. A label heading starts the line with "## "; keep other headings above the "---" line.`,
      });
      continue;
    }
    if (UNSAFE_IN_LABEL.test(label)) {
      dropped.add(label);
      problems.push({
        line,
        message: `"${label}" is not a label name CI accepts, so CI ignores this section. Put only the label on the heading line, with none of \` @ [ ] ( ) < >.`,
      });
      continue;
    }
    if (!mayAssign(kind, label)) {
      dropped.add(label);
      problems.push({
        line,
        message: `The ${page} page cannot assign the label "${label}", so CI ignores this section. Allowed here: ${allows}. Changing that takes a PR to .github/scripts/wiki-labels.js.`,
      });
      continue;
    }
    if (rules.has(label)) {
      problems.push({
        line,
        message: `"${label}" has more than one section. CI merges them; keep one.`,
      });
    }
    if (!values.length) {
      dropped.add(label);
      problems.push({
        line,
        message: `"${label}" has no ${entries === 'handles' ? 'handles' : 'path patterns'} under it, so it is never applied.`,
      });
      continue;
    }
    if (!firstLine.has(label)) firstLine.set(label, line);
    rules.set(label, [...new Set([...(rules.get(label) ?? []), ...values])]);
    if (people.length) {
      reviewers.set(label, [...new Set([...(reviewers.get(label) ?? []), ...people])]);
    }
  }

  if (needsReviewers) {
    for (const label of rules.keys()) {
      if (reviewers.has(label)) continue;
      problems.push({
        line: firstLine.get(label),
        message: `"${label}" lists no reviewers, so only a PR author with write access can clear it. Add a "Reviewers:" list.`,
      });
    }
  }

  if (!sections.length) {
    problems.push({
      line: 1,
      message: `No "## label" sections found on the ${page} page.`,
    });
  }

  return { rules, reviewers, problems, dropped };
}

/** Labels whose roster lists this login. */
function rosterLabels(rules, login) {
  const handle = login.toLowerCase();
  return [...rules.keys()].filter(label => rules.get(label).includes(handle));
}

/**
 * Who to ask for a review: the reviewers of every given label, minus anyone
 * in `skip` (the author, people already asked, people who already reviewed).
 */
function reviewersFor(reviewers, labels, skip = []) {
  const skipped = new Set(skip.map(login => login.toLowerCase()));
  const wanted = new Set();
  for (const label of labels) {
    for (const login of reviewers.get(label) ?? []) {
      if (!skipped.has(login)) wanted.add(login);
    }
  }
  return [...wanted];
}

/**
 * Whether `file` matches `glob`, as actions/labeler reads globs (minimatch
 * with `dot: true`) for `*`, `?` and `**`. Any other glob syntax counts as a
 * match, since a hold is the safe answer when unsure. `parse` reports such a
 * pattern and leaves it out of the rules, so none reaches this from a page.
 */
function globMatches(glob, file) {
  if (UNREADABLE_GLOB.test(glob)) return true;
  const segments = glob.split('/');
  let pattern = '^';
  let needSeparator = false;
  segments.forEach((segment, index) => {
    if (segment === '**') {
      if (index === segments.length - 1) {
        pattern += needSeparator ? '(?:/.*)?' : '.*';
      } else {
        pattern += `${needSeparator ? '/' : ''}(?:[^/]+/)*`;
        needSeparator = false;
      }
      return;
    }
    if (needSeparator) pattern += '/';
    for (const char of segment) {
      if (char === '*') pattern += '[^/]*';
      else if (char === '?') pattern += '[^/]';
      else pattern += char.replace(/[\\^$.|?*+()[\]{}]/g, '\\$&');
    }
    needSeparator = true;
  });
  return new RegExp(`${pattern}$`).test(file);
}

// GitHub's compare API lists at most this many files.
const COMPARE_FILE_LIMIT = 300;

// How many of a PR's latest label removals REMOVALS_QUERY reads.
const REMOVALS_WINDOW = 100;

const REMOVALS_QUERY = `
  query($owner: String!, $repo: String!, $number: Int!) {
    repository(owner: $owner, name: $repo) {
      pullRequest(number: $number) {
        author { login }
        baseRefName
        headRefName
        headRepository { nameWithOwner }
        labels(first: 100) { nodes { name } }
        timelineItems(last: ${REMOVALS_WINDOW}, itemTypes: [UNLABELED_EVENT]) {
          nodes { ... on UnlabeledEvent { createdAt label { name } actor { __typename login } } }
        }
      }
    }
  }`;

/** Whether `actor` (a timeline event's actor) is the person `author`. */
function isAuthor(actor, author) {
  return actor?.__typename === 'User' && !!actor.login && actor.login.toLowerCase() === author?.toLowerCase();
}

/**
 * Whether `actor` (a timeline event's actor) may take `label` off a PR by
 * `author`. The PR's author may when `authorCanWrite` says they have write
 * access to the repository (a committer). Anyone else must be a person
 * listed under the label's reviewers on the wiki, so a label with no
 * reviewers listed can be cleared only by such an author.
 */
function mayClear(reviewers, label, actor, author, authorCanWrite = false) {
  if (actor?.__typename !== 'User' || !actor.login) return false;
  if (isAuthor(actor, author)) return authorCanWrite === true;
  return (reviewers.get(label) ?? []).includes(actor.login.toLowerCase());
}

/**
 * `mayClear` for one PR, as an async `(label, actor) => boolean`. The
 * author's write access is looked up once, and only if the author removed a
 * hold; `authorCanWrite()` on the result gives what that lookup said.
 */
function clearances({ github, context, core }, reviewers, author) {
  let authorCanWrite;
  const cleared = async (label, actor) => {
    const byAuthor = isAuthor(actor, author);
    if (byAuthor) authorCanWrite ??= hasWriteAccess({ github, context, core }, author);
    return mayClear(reviewers, label, actor, author, byAuthor ? await authorCanWrite : false);
  };
  /** What the lookup said, if it ran: null when it failed. */
  cleared.authorCanWrite = () => authorCanWrite;
  return cleared;
}

/**
 * The latest removal of each of `holds` that is not on `pr` now: label ->
 * { actor, createdAt }. Timeline order, so a later removal replaces an
 * earlier one.
 */
function latestRemovals(pr, holds) {
  const onPr = new Set(pr.labels.nodes.map(label => label.name));
  const removals = new Map();
  for (const event of pr.timelineItems.nodes) {
    const label = event?.label?.name;
    if (!label || !holds.includes(label) || onPr.has(label)) continue;
    removals.set(label, { actor: event.actor, createdAt: event.createdAt });
  }
  return removals;
}

/**
 * The hold labels in `rules` that a person removed from PR `number` and that
 * nothing since brings back, so a full pass leaves them off. A label comes
 * back only if the PR's own change to a file under its paths differs between
 * the head a reviewer saw at the removal and `sha`: merging or rebasing onto
 * the base branch does not count. Only a removal `mayClear` accepts keeps a
 * label off: by a reviewer listed for the label on the wiki, or by the PR's
 * author when they have write access to the repository (a committer). A
 * label stays eligible (the labeler re-adds it as before) when it is on the
 * PR, was never removed, was last removed by a bot, by an author without
 * write access or by anyone else not on its reviewer list, or when any lookup
 * fails: a hold is the safe default.
 *
 * The head a reviewer saw is the newest head a labeling pass had evaluated
 * before the removal (see `reviewedHead`), not just the newest one pushed:
 * a commit pushed while its pass sat in the queue was never labeled, so
 * nobody reviewed it against the hold.
 */
async function removedHolds({ github, context, core }, { number, sha, rules, reviewers = new Map() }) {
  const keepOff = [];
  try {
    const holds = [...rules.keys()].filter(label => label.toLowerCase().includes('hold'));
    if (!holds.length) return keepOff;
    const { owner, repo } = context.repo;
    const { repository } = await github.graphql(REMOVALS_QUERY, { owner, repo, number });
    const pr = repository.pullRequest;
    const author = pr.author?.login;
    const removedAt = new Map();
    const cleared = clearances({ github, context, core }, reviewers, author);
    for (const [label, { actor, createdAt }] of latestRemovals(pr, holds)) {
      removedAt.set(label, (await cleared(label, actor)) ? createdAt : null);
    }

    // Lookups shared between labels: the reviewed head at each removal time,
    // the labeling statuses of each head, and the PR's own diff at each head.
    const heads = new Map();
    const statuses = new Map();
    const diffs = new Map();
    const cached = (cache, key, load) => {
      if (!cache.has(key)) cache.set(key, load());
      return cache.get(key);
    };
    const statusesOf = ref => cached(statuses, ref, () => labelingStatuses({ github, context }, ref));
    for (const [label, when] of removedAt) {
      if (!when) continue;
      try {
        const before = await cached(heads, when, () => reviewedHead({ github, context }, { pr, number, when, statusesOf }));
        let same = before === sha;
        if (!same) {
          const diffAt = head => cached(diffs, head, () => ownDiff({ github, context }, { base: pr.baseRefName, head }));
          same = !ownChangeDiffers(await diffAt(before), await diffAt(sha), rules.get(label));
        }
        if (same) {
          core.info(`Leaving ${label} off #${number}: removed at ${when}, and the PR's change under its paths is the same since.`);
          keepOff.push(label);
        }
      } catch (error) {
        core.warning(`Could not tell what changed on #${number} since ${label} was removed (${error.message}); applying it as usual.`);
      }
    }
  } catch (error) {
    core.warning(`Could not read the label removals on #${number} (${error.message}); applying the hold labels as usual.`);
    return [];
  }
  return keepOff;
}

/**
 * Whether `login` can push to this repository (write, maintain or admin),
 * i.e. is a committer. The PR's `authorAssociation` can't tell: it says
 * MEMBER for anyone in the apache organization, committers of other ASF
 * projects included. Null when the lookup fails: the hold comes back as it
 * does for false, and the reason can say access was not confirmed.
 */
async function hasWriteAccess({ github, context, core }, login) {
  if (!login) return false;
  try {
    const { data } = await github.rest.repos.getCollaboratorPermissionLevel({ ...context.repo, username: login });
    // `permission` reports maintain as write and triage as read.
    return ['admin', 'write'].includes(data.permission);
  } catch (error) {
    core.warning(`Could not read ${login}'s permission on the repository (${error.message}); so holds they removed come back.`);
    return null;
  }
}

/**
 * The newest PR head that a labeling pass had evaluated by `when`: the head
 * of a Wiki Labeler Trigger run created by then (GitHub sets that and the
 * time, unlike a commit's dates) whose `check-hold-label` statuses include
 * a "Wiki labels applied to #<number>," one created by then. Throws when no
 * head qualifies. A missing run or status only moves it earlier, which can
 * only make the change look different.
 */
async function reviewedHead({ github, context }, { pr, number, when, statusesOf }) {
  const { data } = await github.rest.actions.listWorkflowRuns({
    ...context.repo,
    workflow_id: 'wiki-labeler-trigger.yml',
    event: 'pull_request',
    branch: pr.headRefName,
    created: `<=${when}`,
    per_page: 100,
  });
  const marker = `Wiki labels applied to #${number},`;
  const seen = new Set();
  for (const run of data.workflow_runs) {
    if (run.head_repository?.full_name !== pr.headRepository?.nameWithOwner) continue;
    if (seen.has(run.head_sha)) continue;
    seen.add(run.head_sha);
    const evaluated = (await statusesOf(run.head_sha)).some(status =>
      status.description?.startsWith(marker) && Date.parse(status.created_at) <= Date.parse(when));
    if (evaluated) return run.head_sha;
  }
  throw new Error(`no head labeled for #${number} by ${when}`);
}

/** A commit's `check-hold-label` statuses, newest first (the latest 100). */
async function labelingStatuses({ github, context }, ref) {
  const { data } = await github.rest.repos.listCommitStatusesForRef({ ...context.repo, ref, per_page: 100 });
  return data.filter(status => status.context === 'check-hold-label');
}

/**
 * The PR's own change at `head`, against its merge base with `base`:
 * file name -> { paths, change }. Throws when unsure.
 */
async function ownDiff({ github, context }, { base, head }) {
  const { data } = await github.rest.repos.compareCommitsWithBasehead({
    ...context.repo,
    basehead: `${base}...${head}`,
    per_page: 1,
  });
  const files = data.files ?? [];
  if (files.length >= COMPARE_FILE_LIMIT) throw new Error(`${files.length} files changed, more than the compare API lists`);
  return new Map(files.map(file => [file.filename, {
    paths: [file.filename, file.previous_filename].filter(Boolean),
    change: changeOf(file),
  }]));
}

/**
 * What a file's change is, apart from where it sits: the added and removed
 * lines, plus the function context git puts after each hunk header's second
 * `@@`, without line numbers or context lines, so new commits on the base
 * branch elsewhere in the file don't make it look different, but a line
 * moved to another function does. Without a patch (binary or very large
 * files), the resulting blob; null if neither is known.
 */
function changeOf({ status, previous_filename: previous = null, patch, sha }) {
  let body;
  if (patch !== undefined) {
    body = patch
      .split('\n')
      .flatMap(line => {
        if (line.startsWith('@@')) return [`@@ ${line.replace(/^@@ [^@]* @@ ?/, '')}`];
        return line.startsWith('+') || line.startsWith('-') ? [line] : [];
      })
      .join('\n');
  } else if (sha) {
    body = `blob ${sha}`;
  } else {
    return null;
  }
  return JSON.stringify([status, previous, body]);
}

/**
 * Whether the PR's own change to any file under `globs` differs between two
 * of `ownDiff`'s results, including a file entering or leaving the diff.
 */
function ownChangeDiffers(before, after, globs) {
  for (const name of new Set([...before.keys(), ...after.keys()])) {
    const paths = [before.get(name), after.get(name)].flatMap(entry => entry?.paths ?? []);
    if (!paths.some(file => globs.some(glob => globMatches(glob, file)))) continue;
    const [old, now] = [before.get(name)?.change, after.get(name)?.change];
    if (old == null || now == null || old !== now) return true;
  }
  return false;
}

// GitHub's PR files API lists at most this many files.
const PR_FILE_LIMIT = 3000;

/**
 * The paths PR `number` changes: `current` names, `previous` names of
 * renamed files, and `capped` when the list reached the API's limit, so it
 * may be incomplete.
 */
async function changedPaths({ github, context }, number) {
  const files = await github.paginate(github.rest.pulls.listFiles, {
    ...context.repo,
    pull_number: number,
    per_page: 100,
  });
  return {
    current: files.map(file => file.filename),
    previous: files.map(file => file.previous_filename).filter(Boolean),
    capped: files.length >= PR_FILE_LIMIT,
  };
}

function anyMatch(globs, files) {
  return files.some(file => globs.some(glob => globMatches(glob, file)));
}

// How the reason starts for a hold with no removal in a full window.
const AGED_OUT = "no removal among the PR's latest";

/**
 * The hold labels from the wiki that PR `number` needs and that nobody who
 * may clear them has cleared: [{ label, reason, reviewers }]. A hold counts
 * when the PR changes a file under its paths (renamed-from paths included;
 * every hold, past the files API's limit), the label is off the PR, and its
 * latest removal is not one `mayClear` accepts: by a reviewer listed for the
 * label, or by the PR's author when they have write access. A hold that was
 * never applied, or whose removal is not among the latest REMOVALS_WINDOW,
 * counts too, since nothing shows that anyone who may clear it did.
 *
 * `page` is the parsed Audit-Hold-Paths page ({ rules, reviewers, dropped })
 * when the caller has read it. Without it this fetches the page. Either way
 * it refuses a page that yields no rules or that anything was dropped from
 * (`refuseUnreadable`), so the check is the same in a full pass and in a
 * status-only pass.
 *
 * `keptOff` is `removedHolds`' answer in a full pass, for the head `sha`.
 * A hold that a reviewer cleared, but that is not in it, is looked up again
 * with `removedHolds`, since that answer is from before the labelers ran and
 * the removal can be newer. If it is still not kept off, it counts as well:
 * the PR's change under its paths differs since, and the labeler did not
 * put it back (it matches a renamed file's new name only).
 *
 * Throws if the PR or the page can't be read, or the page is refused; the
 * caller fails the check.
 */
async function unclearedHolds({ github, context, core }, { number, sha = null, page = null, keptOff = null }) {
  const { owner, repo } = context.repo;
  const { repository } = await github.graphql(REMOVALS_QUERY, { owner, repo, number });
  const pr = repository.pullRequest;
  const onPr = new Set(pr.labels.nodes.map(label => label.name));
  const events = pr.timelineItems.nodes;
  const windowFull = events.length >= REMOVALS_WINDOW;

  const hold = page ?? (await readPage('holds', { context, core }));
  // As in `writePathConfig`.
  refuseUnreadable('holds', hold, context.repo);
  const off = [...hold.rules.keys()].filter(label => label.toLowerCase().includes('hold') && !onPr.has(label));
  if (!off.length) return [];

  const { current, previous, capped } = await changedPaths({ github, context }, number);
  const needed = off.filter(label => capped || anyMatch(hold.rules.get(label), [...current, ...previous]));
  const author = pr.author?.login;
  const removals = latestRemovals(pr, needed);
  const cleared = clearances({ github, context, core }, hold.reviewers, author);
  const uncleared = [];
  for (const label of needed) {
    const removal = removals.get(label);
    let reason;
    if (!removal) {
      reason = windowFull
        ? `${AGED_OUT} ${REMOVALS_WINDOW} label removals (an earlier clearance may be too old to see)`
        : 'never applied';
    } else if (!(await cleared(label, removal.actor))) {
      const by = removal.actor?.login;
      if (!by) reason = 'removed by an unknown account';
      else if (!isAuthor(removal.actor, author)) reason = `removed by @${by}, not a listed reviewer`;
      else if ((await cleared.authorCanWrite()) === null) reason = `removed by @${by}, the PR author, whose write access could not be confirmed`;
      else reason = `removed by @${by}, the PR author, without write access`;
    } else if (keptOff && !keptOff.includes(label)) {
      // The removal can be newer than `keptOff`, so ask again for this
      // label. The rule is the same: the PR's change under its paths must
      // be what it was at the head labeled before the removal.
      const now = await removedHolds({ github, context, core }, {
        number,
        sha,
        rules: new Map([[label, hold.rules.get(label)]]),
        reviewers: hold.reviewers,
      });
      if (now.includes(label)) continue;
      // `removedHolds` also leaves a hold out when it could not look the
      // clearance up (no trigger run found, too many files, an API error).
      reason = 'its files changed since it was cleared, or the clearance could not be confirmed';
    } else {
      continue;
    }
    uncleared.push({ label, reason, reviewers: hold.reviewers.get(label) ?? [] });
  }
  return uncleared;
}

// GitHub cuts a commit status description at this length.
const STATUS_LIMIT = 140;

/**
 * `head + items + tail` within STATUS_LIMIT: items that do not fit become
 * "+N more", so the head (which carries the labeling marker) and the tail
 * (which says what to do) are never cut.
 */
function fitStatus(head, items, tail) {
  const text = shown => {
    const more = items.length - shown;
    return `${head}${[...items.slice(0, shown), ...(more ? [`+${more} more`] : [])].join(', ')}${tail}`;
  };
  let shown = items.length;
  while (shown > 1 && text(shown).length > STATUS_LIMIT) shown -= 1;
  const whole = text(shown);
  if (whole.length <= STATUS_LIMIT) return whole;
  const list = whole.slice(head.length, whole.length - tail.length);
  const room = Math.max(0, STATUS_LIMIT - head.length - tail.length - 3);
  return `${head}${list.slice(0, room)}...${tail}`;
}

/**
 * The `check-hold-label` status for PR `number`: { state, description }.
 * `labeled` says the wiki path labels were applied to the commit; `held`
 * are the hold labels on the PR(s) of the commit; `uncleared` are
 * `unclearedHolds`' entries ({ label, reason }).
 *
 * Every description but "Not evaluated" starts with "Wiki labels applied to
 * #<number>,": wiki-labeler.yml's "Find the pull request" step keys the
 * status-only pass on that prefix, and `reviewedHead` reads it.
 */
function holdStatus({ number, labeled, held = [], uncleared = [] }) {
  const marker = `Wiki labels applied to #${number}, `;
  if (!labeled) {
    return {
      state: 'failure',
      description: 'Not evaluated: the wiki hold labels were not applied; re-run the Wiki Labeler',
    };
  }
  if (uncleared.length) {
    // With the reasons when they fit, else the labels alone; the run's
    // notice and the PR comment carry the reasons either way.
    const tail = '; a listed reviewer must clear it';
    const reasoned = `${marker}${uncleared.map(({ label, reason }) => `${label} ${reason}`).join('; ')}${tail}`;
    return {
      state: 'failure',
      description: reasoned.length <= STATUS_LIMIT
        ? reasoned
        : fitStatus(`${marker}not cleared: `, uncleared.map(({ label }) => label), tail),
    };
  }
  if (held.length) {
    return {
      state: 'failure',
      description: fitStatus(`${marker}hold label present (`, held, '), merge is blocked'),
    };
  }
  return { state: 'success', description: `${marker}no hold label` };
}

/**
 * Put `uncleared` holds back on PR `number` and say why in one comment, so
 * the PR shows what blocks it and who can clear it. The workflow's token
 * adds the label, which starts no other workflow. Returns false when the
 * labels could not be added, so the caller leaves the commit unlabeled; a
 * comment that could not be posted only warns.
 */
async function putBackHolds({ github, context, core }, { number, uncleared }) {
  if (!uncleared.length) return true;
  const { owner, repo } = context.repo;
  try {
    await github.rest.issues.addLabels({
      ...context.repo,
      issue_number: number,
      labels: uncleared.map(({ label }) => label),
    });
  } catch (error) {
    core.warning(`Could not put ${uncleared.map(({ label }) => label).join(', ')} back on #${number}: ${error.message}`);
    return false;
  }
  const lines = uncleared.map(({ label, reason, reviewers }) => {
    const who = reviewers.length
      ? `Listed reviewers: ${reviewers.map(login => `\`${login}\``).join(', ')}.`
      : 'No reviewers are listed for it yet.';
    return `- \`${label}\` (${reason}). ${who}`;
  });
  const body = [
    `CI put ${uncleared.length > 1 ? 'these hold labels' : 'this hold label'} back on the PR:`,
    '',
    ...lines,
    '',
    `Only a reviewer listed for a label on the [${PAGES.holds.page}](https://github.com/${owner}/${repo}/wiki/${PAGES.holds.page}) wiki page can clear it by removing the label, and so can the PR's author when they have write access to the repository.`,
    // CI reads the latest REMOVALS_WINDOW label removals only.
    ...(uncleared.some(({ reason }) => reason.startsWith(AGED_OUT))
      ? ['', 'If it was cleared before, that removal is now too old for CI to see, and removing the label again clears it.']
      : []),
  ].join('\n');
  try {
    await github.rest.issues.createComment({ ...context.repo, issue_number: number, body });
  } catch (error) {
    core.warning(`Could not comment on #${number} about its hold labels: ${error.message}`);
  }
  return true;
}

/** Path rules in the shape actions/labeler reads as its configuration. */
function labelerConfig(rules) {
  const config = {};
  for (const [label, globs] of rules) {
    config[label] = [{ 'changed-files': [{ 'any-glob-to-any-file': globs }] }];
  }
  return config;
}

function pageUrl({ owner, repo }, kind) {
  return `https://raw.githubusercontent.com/wiki/${owner}/${repo}/${PAGES[kind].page}.md`;
}

const FETCH_ATTEMPTS = 3;
const FETCH_RETRY_MS = 500;
const FETCH_RETRY_LIMIT_MS = 10000;

/**
 * The text at `url`, trying again after a network error, a 5xx answer or a
 * 429 (raw.githubusercontent.com throttling). Waits as long as the answer's
 * Retry-After header asks, up to FETCH_RETRY_LIMIT_MS.
 */
async function fetchText(url) {
  let failure;
  let wait = 0;
  for (let attempt = 1; attempt <= FETCH_ATTEMPTS; attempt += 1) {
    if (attempt > 1) await new Promise(resolve => setTimeout(resolve, wait));
    wait = FETCH_RETRY_MS * attempt;
    try {
      const response = await fetch(url);
      if (response.ok) return await response.text();
      failure = new Error(`Could not read ${url} (HTTP ${response.status})`);
      if (response.status < 500 && response.status !== 429) break;
      const asked = Number(response.headers?.get('retry-after')) * 1000;
      if (asked > 0) wait = Math.min(asked, FETCH_RETRY_LIMIT_MS);
    } catch (error) {
      failure = new Error(`Could not read ${url} (${error.message})`);
    }
  }
  throw failure;
}

/**
 * Throws unless `page` (a parsed page whose labels gate merges) can be
 * relied on: it yields rules, and nothing was dropped from it. A page with
 * no rules (blanked, or its headings changed) must not read as "this PR
 * needs no hold", and neither must a section that left `rules`, or lost a
 * path, because CI could not read its heading or one of its patterns, or
 * found no pattern under it.
 */
function refuseUnreadable(kind, page, repo) {
  const url = pageUrl(repo, kind);
  if (!page.rules.size) throw new Error(`No rules found on ${url}`);
  if (page.dropped?.size) {
    throw new Error(`${[...page.dropped].join(', ')}: a heading or a path pattern on ${url} was dropped, or a section has no pattern, so it has sections CI can't read in full. Fix the page.`);
  }
}

/** Fetch and parse a page, warning about its problems. Throws if it cannot be read. */
async function readPage(kind, { context, core }) {
  const url = pageUrl(context.repo, kind);
  const text = await fetchText(url);
  const parsed = parse(kind, text);
  for (const { line, message } of parsed.problems) {
    core.warning(`${PAGES[kind].page} line ${line}: ${message}`);
  }
  return parsed;
}

/** Like `readPage`, for pages whose labels are a courtesy: warns instead of throwing. */
async function readOptionalPage(kind, { context, core }) {
  try {
    return await readPage(kind, { context, core });
  } catch (error) {
    core.warning(`${error.message}; skipping the ${PAGES[kind].page} page.`);
    return { rules: new Map(), reviewers: new Map(), problems: [], dropped: new Set() };
  }
}

// ---------------------------------------------------------------------------
// Workflow steps. Each takes the `github`, `context` and `core` objects that
// actions/github-script provides.
// ---------------------------------------------------------------------------

// github-script's context is a class instance whose repo is a getter, so an
// object spread drops it. Swap in a payload with repo carried over explicitly.
function withPayload(context, payload) {
  return { ...context, repo: context.repo, payload };
}

/** wiki-labeler.yml: label a new PR or issue whose author is on a roster. */
async function labelRosterAuthor({ github, context, core }) {
  const target = context.payload.pull_request ?? context.payload.issue;
  const { rules } = await readOptionalPage('rosters', { context, core });
  const labels = rosterLabels(rules, target.user.login);
  if (labels.length) {
    await github.rest.issues.addLabels({ ...context.repo, issue_number: target.number, labels });
  }
}

/**
 * wiki-labeler.yml: turn the path pages into a configuration file for
 * actions/labeler. Sets the outputs `config` (the file), `reviewers`
 * (label -> handles, as JSON) and `holds` (what `setHoldCheck` needs from
 * this pass, as JSON: every rule, the reviewers, and `keptOff`).
 *
 * A page whose labels gate merges (`required`) must be readable, yield
 * rules and have nothing dropped from it (`refuseUnreadable`), or this
 * throws: the labeler removes a label whose paths no longer match, so
 * running it on an empty or partial rule set would lift holds. The
 * labeler leaves alone any label missing from its configuration, so
 * skipping an optional page removes nothing.
 *
 * With `pull` ({ number, sha }), leaves out the hold labels `removedHolds`
 * finds were cleared on that PR (`keptOff`), so the labeler does not put
 * them back. It also leaves out a hold the labeler can't decide: one
 * that matches the PR only through a renamed file's old name, which the
 * labeler does not read, and every hold when the PR's file list is capped.
 * The labeler then neither adds nor removes those, and `setHoldCheck`
 * applies them unless someone who may clear them did.
 */
async function writePathConfig({ github, context, core }, { required = ['holds'], optional = [], pull = null } = {}) {
  const rules = new Map();
  const reviewers = new Map();
  for (const kind of [...optional, ...required]) {
    const isRequired = required.includes(kind);
    const page = await (isRequired ? readPage : readOptionalPage)(kind, { context, core });
    if (isRequired) refuseUnreadable(kind, page, context.repo);
    page.rules.forEach((globs, label) => rules.set(label, globs));
    page.reviewers.forEach((people, label) => reviewers.set(label, people));
  }
  const forLabeler = new Map(rules);
  let keptOff = [];
  if (pull) {
    keptOff = await removedHolds({ github, context, core }, { ...pull, rules, reviewers });
    for (const label of keptOff) forLabeler.delete(label);
    const { current, previous, capped } = await changedPaths({ github, context }, pull.number);
    for (const [label, globs] of rules) {
      if (!label.toLowerCase().includes('hold')) continue;
      if (capped || (!anyMatch(globs, current) && anyMatch(globs, previous))) forLabeler.delete(label);
    }
  }

  // JSON is valid YAML, so the labeler reads this file as-is.
  const file = path.join(process.env.RUNNER_TEMP, 'wiki-path-labels.yml');
  fs.writeFileSync(file, JSON.stringify(labelerConfig(forLabeler), null, 2));
  core.setOutput('config', file);
  core.setOutput('reviewers', JSON.stringify(Object.fromEntries(reviewers)));
  core.setOutput('holds', JSON.stringify({
    rules: Object.fromEntries(rules),
    reviewers: Object.fromEntries(reviewers),
    keptOff,
  }));
}

/**
 * wiki-labeler.yml: set the `check-hold-label` status on commit `sha`, the
 * head of PR `number`. Fails while a PR of that commit carries any label
 * containing "hold", while a hold it needs was not cleared by someone who
 * may clear it (`unclearedHolds`; those labels are put back on the PR), and when
 * `labeled` is false, since then the hold labels were not evaluated. Labels
 * are read live, after the labelers ran.
 *
 * `holds` is `writePathConfig`'s output of that name in a full pass, and
 * empty in a status-only pass, which reads the page here, once for all the
 * open PRs of the commit. Returns { state, description }, or null when
 * the PR's head moved on. A failed read fails the status, without the
 * labeling marker, so the next event gets a full pass.
 */
async function setHoldCheck({ github, context, core }, { number, sha, labeled, holds = '' }) {
  const { owner, repo } = context.repo;
  const setStatus = (state, description) => github.rest.repos.createCommitStatus({
    ...context.repo,
    sha,
    state,
    context: 'check-hold-label',
    description: description.slice(0, STATUS_LIMIT),
    target_url: `${context.serverUrl}/${owner}/${repo}/actions/runs/${context.runId}`,
  });
  try {
    // The labeler read the PR's files at whatever head it had then.
    // If the head moved, the run for the new commit sets its status.
    const { data: pr } = await github.rest.pulls.get({ ...context.repo, pull_number: number });
    if (pr.head.sha !== sha) {
      core.notice(`PR #${number} moved past ${sha} while labeling; leaving its status to the newer run.`);
      return null;
    }
    // Statuses belong to a commit, not a PR, so a commit that heads
    // more than one open PR is held if any of them is. Listed from
    // the open PRs, since the commit-to-PR lookup misses fork heads.
    const open = await github.paginate(github.rest.pulls.list, {
      ...context.repo,
      state: 'open',
      per_page: 100,
    });
    const others = open.filter(other => other.number !== number && other.head.sha === sha);
    const passed = holds ? JSON.parse(holds) : null;
    // One copy of the page for every PR of the commit: `writePathConfig`'s
    // in a full pass, else read once here, and only if it will be used.
    let page = passed && {
      rules: new Map(Object.entries(passed.rules)),
      reviewers: new Map(Object.entries(passed.reviewers)),
    };
    if (!page && labeled) page = await readPage('holds', { context, core });
    const held = [];
    const uncleared = [];
    const notPutBack = [];
    for (const each of [pr, ...others]) {
      const where = each.number === number ? '' : ` on #${each.number}`;
      // Not evaluated without the labels: nothing is put back then.
      if (labeled) {
        const found = await unclearedHolds({ github, context, core }, {
          number: each.number,
          sha,
          page,
          // `keptOff` is about this PR at this pass only.
          keptOff: each.number === number ? passed?.keptOff ?? null : null,
        });
        const putBack = await putBackHolds({ github, context, core }, { number: each.number, uncleared: found });
        if (!putBack) notPutBack.push(...found.map(({ label }) => `${label}${where}`));
        uncleared.push(...found.map(({ label, reason }) => ({ label: `${label}${where}`, reason })));
      }
      const labels = await github.paginate(github.rest.issues.listLabelsOnIssue, {
        ...context.repo,
        issue_number: each.number,
        per_page: 100,
      });
      for (const { name } of labels) {
        if (name.toLowerCase().includes('hold')) held.push(`${name}${where}`);
      }
    }
    if (notPutBack.length) {
      // Without the marker, like a failed read: with it, the next label
      // event would get a status-only pass on a commit whose hold is off.
      const status = {
        state: 'failure',
        description: fitStatus('Not evaluated: could not put ', notPutBack, ' back on the PR; re-run the Wiki Labeler'),
      };
      await setStatus(status.state, status.description);
      core.setFailed(status.description);
      return status;
    }
    const status = holdStatus({ number, labeled, held, uncleared });
    await setStatus(status.state, status.description);
    if (uncleared.length) {
      core.notice(`${uncleared.map(({ label, reason }) => `${label} ${reason}`).join('; ')}. A reviewer listed for the label on https://github.com/${owner}/${repo}/wiki/${PAGES.holds.page} can clear a hold, and so can the PR's author when they have write access.`);
    }
    // An ordinary hold is carried by check-hold-label; failing this
    // job for it would add a failed check to the default branch's
    // head commit, which workflow_run runs report on.
    if (!labeled) core.setFailed(status.description);
    else if (status.state !== 'success') core.notice(status.description);
    return status;
  } catch (error) {
    // Fail closed, without the marker, so the next event labels again.
    const description = 'Not evaluated: could not read the hold labels; re-run the Wiki Labeler';
    await setStatus('failure', description);
    core.setFailed(`Could not set the hold check: ${error.message}`);
    return { state: 'failure', description };
  }
}

/**
 * wiki-labeler.yml: request reviews from the reviewers the pages name for
 * the PR's path labels and for the rosters its author is on. Never throws:
 * the labels are what gate a merge, and a failed step would hold the PR
 * back for no reason.
 */
async function requestReviews({ github, context, core }, pathReviewers) {
  const pull_number = context.payload.pull_request.number;
  try {
    const { data: pr } = await github.rest.pulls.get({ ...context.repo, pull_number });
    if (pr.draft || pr.state !== 'open') return;

    const reviewers = new Map(Object.entries(JSON.parse(pathReviewers || '{}')));
    const labels = pr.labels.map(label => label.name);
    const rosters = await readOptionalPage('rosters', { context, core });
    for (const label of rosterLabels(rosters.rules, pr.user.login)) {
      labels.push(label);
      reviewers.set(label, rosters.reviewers.get(label) ?? []);
    }

    const reviews = await github.paginate(github.rest.pulls.listReviews, {
      ...context.repo,
      pull_number,
      per_page: 100,
    });
    const asked = pr.requested_reviewers.map(user => user.login);
    const wanted = reviewersFor(reviewers, labels, [
      pr.user.login,
      ...asked,
      ...reviews.map(review => review.user?.login).filter(Boolean),
    ]);
    const room = Math.max(0, MAX_REVIEW_REQUESTS - asked.length);
    if (wanted.length > room) {
      core.warning(`Asking ${room} of the ${wanted.length} reviewers named on the wiki (limit ${MAX_REVIEW_REQUESTS} per PR).`);
    }

    // One request for everyone keeps the PR timeline short. GitHub rejects
    // the whole request if one login cannot be asked (not a collaborator,
    // say), so on a failure ask one person at a time.
    const ask = people =>
      github.rest.pulls.requestReviewers({ ...context.repo, pull_number, reviewers: people });
    const people = wanted.slice(0, room);
    if (!people.length) return;
    try {
      await ask(people);
    } catch {
      for (const login of people) {
        try {
          await ask([login]);
        } catch (error) {
          core.warning(`Could not request a review from @${login}: ${error.message}`);
        }
      }
    }
  } catch (error) {
    core.warning(`Could not request reviews: ${error.message}`);
  }
}

/** wiki-labels-lint.yml: check every page in a checkout of the wiki at `dir`. */
async function lintPages({ github, context, core }, dir) {
  const { owner, repo } = context.repo;
  let existing = null;
  try {
    const labels = await github.paginate(github.rest.issues.listLabelsForRepo, {
      owner,
      repo,
      per_page: 100,
    });
    existing = new Set(labels.map(label => label.name));
  } catch (error) {
    core.warning(`Could not list the repository's labels (${error.message}).`);
  }

  const summary = [];
  let failures = 0;
  for (const [kind, { page }] of Object.entries(PAGES)) {
    const link = `https://github.com/${owner}/${repo}/wiki/${page}`;
    const file = path.join(dir, `${page}.md`);
    if (!fs.existsSync(file)) {
      failures += 1;
      core.error(`${page}: the page is missing from the wiki.`);
      summary.push(`### ${page}`, '', `The page is missing: ${link}`, '');
      continue;
    }

    const { rules, problems } = parse(kind, fs.readFileSync(file, 'utf8'));
    failures += problems.length;
    for (const { line, message } of problems) {
      core.error(`${page} line ${line}: ${message}`);
    }
    const fresh = existing ? [...rules.keys()].filter(label => !existing.has(label)) : [];
    for (const label of fresh) {
      core.notice(`${page}: the label "${label}" does not exist yet. GitHub creates it, plain grey, the first time it is applied.`);
    }

    summary.push(
      `### [${page}](${link})`,
      '',
      `${rules.size} label(s) read.`,
      '',
      ...problems.map(({ line, message }) => `- Line ${line}: ${message}`),
      ...fresh.map(label => `- Note: \`${label}\` does not exist yet and is created on first use.`),
      '',
    );
  }

  await core.summary.addRaw(summary.join('\n')).write();
  if (failures) {
    core.setFailed(`${failures} problem(s) on the wiki pages that drive labels. Fix the page; its edit history shows what changed.`);
  }
}

module.exports = {
  PAGES,
  globMatches,
  isReserved,
  labelRosterAuthor,
  labelerConfig,
  lintPages,
  mayAssign,
  mayClear,
  parse,
  requestReviews,
  reviewersFor,
  withPayload,
  removedHolds,
  readPage,
  rosterLabels,
  setHoldCheck,
  holdStatus,
  unclearedHolds,
  writePathConfig,
};
