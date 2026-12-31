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

/**
 * Generates a comprehensive API index MDX file from the OpenAPI spec.
 * This creates the api.mdx landing page with all endpoints organized by category.
 *
 * Uses the generated sidebar to get correct endpoint slugs (the plugin's
 * slug algorithm differs from a simple slugify, e.g. handling apostrophes
 * and camelCase differently).
 */

import fs from 'fs';
import path from 'path';
import { createRequire } from 'module';
import { fileURLToPath } from 'url';
import kebabCase from 'lodash/kebabCase.js';

const require = createRequire(import.meta.url);
const __dirname = path.dirname(fileURLToPath(import.meta.url));

const SPEC_PATH = path.join(
  __dirname,
  '..',
  'static',
  'resources',
  'openapi.json',
);
const SIDEBAR_PATH = path.join(
  __dirname,
  '..',
  'developer_docs',
  'api',
  'sidebar.js',
);
const OUTPUT_PATH = path.join(__dirname, '..', 'developer_docs', 'api.mdx');

// Category groupings for better organization
const CATEGORY_GROUPS = {
  Authentication: ['Security'],
  'Core Resources': ['Dashboards', 'Charts', 'Datasets', 'Database'],
  'Data Exploration': [
    'Explore',
    'SQL Lab',
    'Queries',
    'Datasources',
    'Advanced Data Type',
  ],
  'Organization & Customization': [
    'Tags',
    'Annotation Layers',
    'CSS Templates',
  ],
  'Sharing & Embedding': [
    'Dashboard Permanent Link',
    'Explore Permanent Link',
    'SQL Lab Permanent Link',
    'Embedded Dashboard',
    'Dashboard Filter State',
    'Explore Form Data',
  ],
  'Scheduling & Alerts': ['Report Schedules'],
  'Security & Access Control': [
    'Security Roles',
    'Security Users',
    'Security Permissions',
    'Security Resources (View Menus)',
    'Security Permissions on Resources (View Menus)',
    'Row Level Security',
  ],
  'Import/Export & Administration': [
    'Import/export',
    'CacheRestApi',
    'LogRestApi',
  ],
  'User & System': [
    'Current User',
    'User',
    'Menu',
    'Available Domains',
    'OpenApi',
  ],
};

// Hand-written notes about one tag's endpoints. Keep them here rather than
// only in api.mdx, which this script overwrites. TAG_INTRO_NOTES render inside
// the tag's collapsible block, above its endpoint table; TAG_FOLLOWUP_NOTES
// render below the block, so they are visible while it is collapsed.
const TAG_INTRO_NOTES = {
  'Explore Form Data': `Legacy HTML form submissions to \`POST /explore/\` (including the typed
\`/explore/<datasource_type>/<datasource_id>/\` route) cache the submitted chart
configuration and return a \`303\` redirect to \`/explore/?form_data_key=...\`.
Clients should follow the redirect with \`GET\`. The \`saveas\` and \`overwrite\`
actions continue to use their existing save handlers.

`,
};

const TAG_FOLLOWUP_NOTES = {
  Database: `The database OAuth2 callback at \`/api/v1/database/oauth2/\` returns HTTP 400
when authorization is denied or callback state is missing or invalid. Provider
error text is not echoed in the response; authorization denials use the message
"The OAuth2 provider denied the request". Restart the OAuth2 flow to retry.

When a database rejects an OAuth2 access token, connection and metadata
inspection attempt one forced refresh and retry. Reopening a connection inside
that query retry does not trigger another exchange. If the replacement token is
also rejected, Superset asks the user to sign in again.

When the database OAuth2 callback is on a different origin than the browsing
page, its cross-tab completion signals cannot reach that page. After following
an authorization link, returning to the original tab or window retries the
failed operation once. Returning before authorization finishes can show the
authorization prompt again. For five minutes after the speculative retry, Superset
retains completion signals from the original sign-in, including while the prompt
is unmounted during loading. A replacement OAuth2 error (with a new flow ID)
allows that completion to retry the operation once. If the speculative retry
succeeds, a completion signal does not run it again, but within that window it
can still retry the next OAuth2 error for the same chart, dashboard, SQL Lab tab
or metadata request once.
Same-origin callbacks continue to wait for a
completion signal rather than retrying on focus.

`,
};

/**
 * Render one tag as a collapsible endpoint table, with its hand-written notes.
 */
function renderTag(tag, description, endpoints) {
  let out = `<details>\n`;
  out += `<summary><strong>${tag}</strong> (${endpoints.length} endpoints) — ${description}</summary>\n\n`;
  out += TAG_INTRO_NOTES[tag] || '';
  out += `| Method | Endpoint | Description |\n`;
  out += `|--------|----------|-------------|\n`;

  for (const ep of endpoints) {
    out += `| \`${ep.method}\` | [${ep.summary}](/developer-docs/api/${ep.slug}) | \`${ep.path}\` |\n`;
  }

  out += `\n</details>\n\n`;
  out += TAG_FOLLOWUP_NOTES[tag] || '';
  return out;
}

/**
 * Build a map from sidebar label → doc slug by reading the generated sidebar.
 * This ensures we use the exact same slugs that docusaurus-openapi-docs generated.
 */
function buildSlugMap() {
  const labelToSlug = {};

  try {
    const sidebar = require(SIDEBAR_PATH);

    const extractDocs = items => {
      for (const item of items) {
        if (item.type === 'doc' && item.label && item.id) {
          // id is like "api/create-security-login" → slug "create-security-login"
          const slug = item.id.replace(/^api\//, '');
          labelToSlug[item.label] = slug;
        }
        if (item.items) extractDocs(item.items);
      }
    };

    extractDocs(sidebar);
    console.log(
      `Loaded ${Object.keys(labelToSlug).length} slug mappings from sidebar`,
    );
  } catch {
    console.warn('Could not read sidebar, will use computed slugs');
  }

  return labelToSlug;
}

// Same algorithm docusaurus-openapi-docs uses to name the endpoint pages, so a
// fallback slug matches the generated page (e.g. "OAuth2" -> "o-auth-2").
const slugify = text => kebabCase(text);

function main() {
  console.log(`Reading OpenAPI spec from ${SPEC_PATH}`);
  const spec = JSON.parse(fs.readFileSync(SPEC_PATH, 'utf-8'));

  // Build slug map from the generated sidebar
  const labelToSlug = buildSlugMap();

  // Build a map of tag -> endpoints
  const tagEndpoints = {};
  const tagDescriptions = {};

  // Get tag descriptions
  for (const tag of spec.tags || []) {
    tagDescriptions[tag.name] = tag.description || '';
  }

  // Collect endpoints by tag
  for (const [pathUrl, methods] of Object.entries(spec.paths || {})) {
    for (const [method, details] of Object.entries(methods)) {
      if (!['get', 'post', 'put', 'delete', 'patch'].includes(method)) continue;

      const tags = details.tags || ['Untagged'];
      const summary = details.summary || `${method.toUpperCase()} ${pathUrl}`;

      // Use sidebar slug if available, fall back to computed slug
      const slug = labelToSlug[summary] || slugify(summary);

      for (const tag of tags) {
        if (!tagEndpoints[tag]) {
          tagEndpoints[tag] = [];
        }
        tagEndpoints[tag].push({
          method: method.toUpperCase(),
          path: pathUrl,
          summary,
          slug,
        });
      }
    }
  }

  // Sort endpoints within each tag by path
  for (const tag of Object.keys(tagEndpoints)) {
    tagEndpoints[tag].sort((a, b) => a.path.localeCompare(b.path));
  }

  // Generate MDX content
  let mdx = `---
title: API Reference
hide_title: true
sidebar_position: 10
---

import { Alert } from 'antd';

## REST API Reference

Superset exposes a comprehensive **REST API** that follows the [OpenAPI specification](https://swagger.io/specification/).
You can use this API to programmatically interact with Superset for automation, integrations, and custom applications.

<Alert
  type="info"
  showIcon
  message="Code Samples & Schema Documentation"
  description={
    <span>
      Each endpoint includes ready-to-use code samples in <strong>cURL</strong>, <strong>Python</strong>, and <strong>JavaScript</strong>.
      The sidebar includes <strong>Schema definitions</strong> for detailed data model documentation.
    </span>
  }
  style={{ marginBottom: '24px' }}
/>

---

`;

  // Track which tags we've rendered
  const renderedTags = new Set();

  // Render Authentication first (it's critical for using the API)
  mdx += `### Authentication

Most API endpoints require authentication via JWT tokens.

#### Quick Start

\`\`\`bash
# 1. Get a JWT token
curl -X POST http://localhost:8088/api/v1/security/login \\
  -H "Content-Type: application/json" \\
  -d '{"username": "admin", "password": "admin", "provider": "db"}'

# 2. Use the access_token from the response
curl -H "Authorization: Bearer YOUR_ACCESS_TOKEN" \\
  http://localhost:8088/api/v1/dashboard/
\`\`\`

#### Security Endpoints

`;

  // Render Security tag endpoints
  if (tagEndpoints['Security']) {
    mdx += `| Method | Endpoint | Description |\n`;
    mdx += `|--------|----------|-------------|\n`;
    for (const ep of tagEndpoints['Security']) {
      mdx += `| \`${ep.method}\` | [${ep.summary}](/developer-docs/api/${ep.slug}) | \`${ep.path}\` |\n`;
    }
    mdx += '\n';
    renderedTags.add('Security');
  }

  // Hand-written notes that apply to many endpoints. Keep them here rather
  // than only in api.mdx, which this script overwrites.
  mdx += `---

### Database connection secrets

The create (\`POST /api/v1/database/\`) and update (\`PUT /api/v1/database/{pk}\`)
responses mask sensitive fields in \`result.masked_encrypted_extra\` with \`XXXXXXXXXX\`,
using the same engine-specific masking as \`GET /api/v1/database/{pk}/connection\`.
The submitted secrets are still stored. Sending the masked values back in a later
update preserves the stored secrets; send new values to replace them.

### Editor and viewer identifiers

For chart, dashboard, dataset, and report create/update requests, prefer explicit
principal references in \`editors\`. Charts and dashboards also accept these
references in \`viewers\`:

\`\`\`json
{
  "editors": [
    {"type": "user", "id": 50},
    {"type": "group", "id": 7}
  ]
}
\`\`\`

\`type\` selects the ID namespace: \`user\`, \`role\`, or \`group\` means the underlying
user, role, or group ID. \`subject\` means the internal Subject ID. Types are
lowercase and explicit IDs must be positive integers. Superset resolves these
references inside the authorized write command; callers do not need permission
to list the Subject directory. Normal asset permissions and protection against
non-admin callers removing their own edit access still apply. An unknown
principal fails validation; it never falls back to the Subject with the same
number.

Legacy bare integers remain **Subject IDs**, not user IDs. For example,
\`{"editors": [50]}\` identifies Subject 50, which may belong to a different user
than User 50. Superset cannot infer which namespace a caller intended from the
number alone. Do not migrate a user-ID-based script by renaming its field to
\`editors\` while retaining the integers. Use explicit \`user\` references instead.
This backwards-compatible addition does not reject ambiguous legacy requests.

A PUT replaces the supplied editor/viewer list (subject to self-retention rules),
including existing role/group grants. Include every principal that should retain
access. Omitting the field preserves the current list; an empty list retains its
existing clearing/defaulting behavior. Explicit references and bare Subject IDs
can be combined, but using explicit references throughout makes intent clearer.
GET responses continue to identify editors/viewers by Subject ID; they are not
write-ready principal references. Other Subject-based APIs retain their existing
input contracts.

### Box plot density options

The \`boxplot\` post-processing operation can include density curves alongside the
existing box plot statistics. Add these options to a chart-data query's
\`post_processing\` entry:

\`\`\`json
{
  "operation": "boxplot",
  "options": {
    "groupby": ["region"],
    "metrics": ["income"],
    "whisker_type": "tukey",
    "density_points": 100,
    "density_bandwidth": 1.0
  }
}
\`\`\`

\`density_points\` enables density estimation and must be an integer from 20 to 500.
Omitting it or setting it to \`null\` preserves the existing box plot output.
\`density_bandwidth\` is a finite multiplier from 0.1 to 5 on the automatically
chosen bandwidth; it defaults to 1.0. Box Plot's Violin and
Ridgeline styles send 100 points and
the selected **Curve smoothness** value. Box style omits both density options.

Each group and metric gains one \`\${metric}__density\` column containing
\`[[value, density], ...]\`. The curve spans the finite observed minimum and maximum,
including outliers, and its trapezoidal area is 1. Nulls and nonfinite observations
are excluded from the curve. Empty observations produce \`[]\`; constant observations
produce \`[[value, 1.0]]\`. No density count or status columns are added, and the
existing summary statistics retain their original values. Density metrics must
be numeric; datetime and timedelta metrics are rejected.

### Filtering list endpoints

List endpoints such as \`GET /api/v1/dashboard/\` take a [Rison](https://github.com/Nanonid/rison)-encoded
\`q\` parameter. The \`in\` operator takes a Rison list, \`!(...)\`, not a comma-separated string:

\`\`\`
/api/v1/dashboard/?q=(filters:!((col:id,opr:in,value:!(4,5,6))))
\`\`\`

All filters in \`filters\` must match: there is no way to combine filters on different columns
with OR. URL-encode the \`q\` value when building it in code.

### API Endpoints

`;

  // Render each category group
  for (const [groupName, groupTags] of Object.entries(CATEGORY_GROUPS)) {
    if (groupName === 'Authentication') continue; // Already rendered

    const tagsInGroup = groupTags.filter(
      tag => tagEndpoints[tag] && !renderedTags.has(tag),
    );
    if (tagsInGroup.length === 0) continue;

    mdx += `#### ${groupName}\n\n`;

    for (const tag of tagsInGroup) {
      const description = tagDescriptions[tag] || '';
      mdx += renderTag(tag, description, tagEndpoints[tag]);
      renderedTags.add(tag);
    }
  }

  // Render any remaining tags not in a group
  const remainingTags = Object.keys(tagEndpoints).filter(
    tag => !renderedTags.has(tag),
  );
  if (remainingTags.length > 0) {
    mdx += `#### Other\n\n`;

    for (const tag of remainingTags.sort()) {
      const description = tagDescriptions[tag] || '';
      mdx += renderTag(tag, description, tagEndpoints[tag]);
    }
  }

  mdx += `---

### Additional Resources

- [Superset REST API Blog Post](https://preset.io/blog/2020-10-01-superset-api/)
- [Accessing APIs with Superset](https://preset.io/blog/accessing-apis-with-superset/)
`;

  // Write output
  fs.writeFileSync(OUTPUT_PATH, mdx);
  console.log(`Generated API index at ${OUTPUT_PATH}`);
  console.log(`Total tags: ${Object.keys(tagEndpoints).length}`);
  console.log(`Total endpoints: ${Object.values(tagEndpoints).flat().length}`);
}

main();
