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

// This file has been automatically migrated to valid ESM format by Storybook.
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
// Superset's webpack.config.js
import customConfig from '../webpack.config.js';

const require = createRequire(import.meta.url);
const __dirname = path.dirname(fileURLToPath(import.meta.url));

// Filter out plugins that shouldn't be included in Storybook's static build
// ReactRefreshWebpackPlugin adds Fast Refresh code that requires a dev server runtime,
// which isn't available when serving the static storybook build
const pluginsToExclude = [
  'ReactRefreshWebpackPlugin',
];
const filteredPlugins = customConfig.plugins.filter(
  plugin => !pluginsToExclude.includes(plugin.constructor.name),
);

// Deep clone and modify rules to disable React Fast Refresh and dev mode in SWC loader
// The Fast Refresh transform adds $RefreshSig$ calls that require a runtime
// which isn't present when serving the static build.
// Also disable development mode to use jsx instead of jsxDEV runtime.
const disableDevModeInRules = rules =>
  rules.map(rule => {
    if (!rule.use) return rule;

    const newUse = (Array.isArray(rule.use) ? rule.use : [rule.use]).map(
      loader => {
        // Check if this is the swc-loader with react transform settings
        if (
          typeof loader === 'object' &&
          loader.loader?.includes('swc-loader') &&
          loader.options?.jsc?.transform?.react
        ) {
          return {
            ...loader,
            options: {
              ...loader.options,
              jsc: {
                ...loader.options.jsc,
                transform: {
                  ...loader.options.jsc.transform,
                  react: {
                    ...loader.options.jsc.transform.react,
                    refresh: false,
                    development: false,
                  },
                },
              },
            },
          };
        }
        return loader;
      },
    );

    return {
      ...rule,
      use: Array.isArray(rule.use) ? newUse : newUse[0],
    };
  });

function getAbsolutePath(value) {
  return path.dirname(require.resolve(path.join(value, 'package.json')));
}

export default {
  stories: [
    '../src/**/*.stories.tsx',
    '../packages/superset-ui-core/src/**/*.stories.tsx',
    '../plugins/*/src/**/*.stories.tsx',
  ],

  addons: [
    getAbsolutePath('@storybook/addon-links'),
    getAbsolutePath('@storybook/addon-docs')
  ],

  staticDirs: [
    '../src/assets/images',
    // maplibre-gl 6's ESM-only build loads its worker from a real URL
    // instead of an inlined blob (see MapLibre.tsx for the matching
    // maplibregl.setWorkerUrl() call). The worker's own bundle does a
    // relative ESM import of its "shared" chunk, so both files must be
    // copied verbatim, unhashed, into the same output directory.
    '../node_modules/maplibre-gl/dist',
  ],

  webpackFinal: config => ({
    ...config,
    module: {
      ...config.module,
      rules: [
        ...(config.module?.rules ?? []).filter(
          rule => {
            const test = rule.test?.toString() ?? '';
            return test !== '/\\.css$/' && !test.includes('svg');
          },
        ),
        ...disableDevModeInRules(customConfig.module.rules),
      ],
    },
    resolve: {
      ...config.resolve,
      ...customConfig.resolve,
      alias: {
        ...config.resolve?.alias,
        ...customConfig.resolve?.alias,
        // Shared storybook utilities
        '@storybook-shared': path.join(__dirname, 'shared'),
      },
      fallback: {
        tty: false,
        vm: false,
      }
    },
    plugins: [...config.plugins, ...filteredPlugins],
  }),

  typescript: {
    // react-docgen-typescript needs the TypeScript compiler API, which the
    // native TypeScript 7 package no longer ships; react-docgen (Storybook's
    // default, Babel-based) reads the same prop types from source.
    reactDocgen: 'react-docgen',
  },

  framework: {
    name: getAbsolutePath("@storybook/react-webpack5"),
    options: {},
  },
  storySorts: [{ order: ['Superset Frontend', ['Controls', 'Display', 'Feedback', 'Input', '*'], ['Overview', 'Examples', '*'], 'Design System', ['Introduction', 'Foundations', 'Components', ['Overview', 'Examples', '*'], 'Patterns', '*'], ['Overview', 'Examples', '*'], '*'] }]
};
