/* eslint-env node */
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

// @ts-check

/** @type {import('@docusaurus/plugin-content-docs').SidebarsConfig} */
const sidebars = {
  DeveloperPortalSidebar: [
    {
      type: 'doc',
      label: 'Overview',
      id: 'index',
    },
    {
      type: 'category',
      label: 'Contributing',
      collapsed: true,
      items: [
        'contributing/overview',
        'contributing/development-setup',
        'contributing/ai-pr-guideline',
        'contributing/submitting-pr',
        'contributing/guidelines',
        'contributing/code-review',
        'contributing/issue-reporting',
        'contributing/howtos',
        'contributing/translation-guide',
        'contributing/release-process',
        'contributing/resources',
        'contributing/pkg-resources-migration',
        'guidelines/design-guidelines',
        {
          type: 'category',
          label: 'Frontend Style Guidelines',
          collapsed: true,
          items: [
            'guidelines/frontend-style-guidelines',
            'guidelines/frontend/component-style-guidelines',
            'guidelines/frontend/emotion-styling-guidelines',
            'guidelines/frontend/list-view-search-and-filters',
          ],
        },
        {
          type: 'category',
          label: 'Backend Style Guidelines',
          collapsed: true,
          items: [
            'guidelines/backend-style-guidelines',
            'guidelines/backend/dao-style-guidelines',
          ],
        },
      ],
    },
    {
      type: 'category',
      label: 'Extensions',
      collapsed: true,
      items: [
        'extensions/overview',
        'extensions/quick-start',
        'extensions/architecture',
        'extensions/dependencies',
        'extensions/contribution-types',
        {
          type: 'category',
          label: 'Extension Points',
          collapsed: true,
          items: [
            'extensions/extension-points/sqllab',
            'extensions/extension-points/editors',
            'extensions/extension-points/chat',
            'extensions/extension-points/semantic-layers',
            'extensions/extension-points/version-history',
          ],
        },
        'extensions/semantic-provider-transport',
        'extensions/development',
        'extensions/deployment',
        'extensions/mcp',
        'extensions/security',
        'extensions/storage',
        'extensions/tasks',
        'extensions/registry',
      ],
    },
    {
      type: 'category',
      label: 'Testing',
      collapsed: true,
      items: [
        'testing/overview',
        'testing/testing-guidelines',
        'testing/frontend-testing',
        'testing/backend-testing',
        'testing/e2e-testing',
        'testing/storybook',
        'testing/ci-cd',
      ],
    },
    {
      type: 'category',
      label: 'Architectural Knowledge',
      collapsed: true,
      link: { type: 'doc', id: 'knowledge/index' },
      items: [
        'knowledge/glossary',
        {
          type: 'category',
          label: 'Principles',
          collapsed: true,
          link: { type: 'doc', id: 'knowledge/principles/index' },
          items: [
            {
              type: 'doc',
              id: 'knowledge/principles/partial-updates',
              label: 'Partial updates',
            },
            {
              type: 'doc',
              id: 'knowledge/principles/stored-layout-is-untrusted',
              label: 'Stored layout is untrusted',
            },
            {
              type: 'doc',
              id: 'knowledge/principles/derived-data-is-a-cache',
              label: 'Derived data is a cache',
            },
            {
              type: 'doc',
              id: 'knowledge/principles/references-do-not-grant-access',
              label: 'References do not grant access',
            },
            {
              type: 'doc',
              id: 'knowledge/principles/soft-deleted-rows-keep-their-links',
              label: 'Soft-deleted rows keep their links',
            },
          ],
        },
        {
          type: 'category',
          label: 'Domains',
          collapsed: true,
          link: { type: 'doc', id: 'knowledge/domains/index' },
          items: [
            {
              type: 'category',
              label: 'Dashboards',
              collapsed: true,
              link: { type: 'doc', id: 'knowledge/domains/dashboards/index' },
              items: [
                {
                  type: 'doc',
                  id: 'knowledge/domains/dashboards/metadata-updates',
                  label: 'Metadata updates',
                },
                {
                  type: 'doc',
                  id: 'knowledge/domains/dashboards/chart-membership',
                  label: 'Chart membership',
                },
                {
                  type: 'doc',
                  id: 'knowledge/domains/dashboards/layout-precedence',
                  label: 'Layout precedence',
                },
                {
                  type: 'doc',
                  id: 'knowledge/domains/dashboards/layout-repair',
                  label: 'Layout repair',
                },
                {
                  type: 'doc',
                  id: 'knowledge/domains/dashboards/hydration',
                  label: 'Hydration',
                },
                {
                  type: 'doc',
                  id: 'knowledge/domains/dashboards/native-filter-scope',
                  label: 'Native filter scope',
                },
                {
                  type: 'doc',
                  id: 'knowledge/domains/dashboards/import-identity',
                  label: 'Import identity',
                },
              ],
            },
          ],
        },
      ],
    },
    {
      type: 'category',
      label: 'UI Components',
      collapsed: true,
      items: [
        {
          type: 'autogenerated',
          dirName: 'components',
        },
      ],
    },
    {
      type: 'category',
      label: 'API Reference',
      link: {
        type: 'doc',
        id: 'api',
      },
      items: (() => {
        try {
          // eslint-disable-next-line @typescript-eslint/no-require-imports
          return require('./developer_docs/api/sidebar.js');
        } catch {
          // Generated by `yarn generate:api-docs`; empty until then
          return [];
        }
      })(),
    },
  ],
};

module.exports = sidebars;
