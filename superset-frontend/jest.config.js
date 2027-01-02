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
// timezone for unit tests
process.env.TZ = 'America/New_York';

const reporters = ['default'];

// HTML reporter is not used on CI so skipping its generation for saving time
if (!process.env.CI) {
  reporters.push([
    './node_modules/jest-html-reporter',
    {
      pageTitle: 'Test Report',
    },
  ]);
}

export default {
  // [/\\] matches both path separators so the suite also collects on
  // native Windows, where jest hands the regex backslash-separated paths.
  // Playwright helper unit tests use .test; browser suites use .spec.
  testRegex:
    '[/\\\\]superset-frontend[/\\\\](spec|src|plugins|packages|tools|playwright)[/\\\\].*(_spec|\\.test)\\.[jt]sx?$',
  moduleNameMapper: {
    '\\.(css|less|geojson)$': '<rootDir>/spec/__mocks__/mockExportObject.js',
    '\\.(gif|ttf|eot|png|jpg)$': '<rootDir>/spec/__mocks__/mockExportString.js',
    '\\.svg$': '<rootDir>/spec/__mocks__/svgrMock.tsx',
    // lodash-es is ESM (type: module) which jest.mock cannot intercept; alias to
    // the CJS lodash build (identical API) so module mocks work in tests.
    '^lodash-es$': '<rootDir>/node_modules/lodash',
    // react-base16-styling (via react-json-tree >= 0.20.1) nests ESM-only
    // color 5 and its color-convert/color-string/color-name deps.
    //
    // @deck.gl/maplibre@9.4.0 ships ESM-only (no dist/*.cjs, no "require"
    // export condition), unlike every other @deck.gl/* package - force
    // resolution to its ESM entry point directly; transformIgnorePatterns
    // below still needs to let it (and its relative imports) through babel.
    '^@deck.gl/maplibre$':
      '<rootDir>/node_modules/@deck.gl/maplibre/dist/index.js',
    // d3-cloud >= 2 is ESM-only with only an "import" export condition, so it
    // is resolved the same way.
    '^d3-cloud$': '<rootDir>/node_modules/d3-cloud/src/index.js',
    '^src/(.*)$': '<rootDir>/src/$1',
    '^spec/(.*)$': '<rootDir>/spec/$1',
    // mapping plugins of superset-ui to source code
    '^@superset-ui/([^/]+)/(.*)$':
      '<rootDir>/node_modules/@superset-ui/$1/src/$2',
    '^@superset-ui/([^/]+)$': '<rootDir>/node_modules/@superset-ui/$1/src',
    // mapping built-in extension packages and @apache-superset/core to source
    '^@apache-superset/chat-assistant$':
      '<rootDir>/packages/superset-chat-assistant/src',
    '^@apache-superset/core$': '<rootDir>/packages/superset-core/src',
    '^@apache-superset/core/(.*)$': '<rootDir>/packages/superset-core/src/$1',
  },
  testEnvironment: '<rootDir>/spec/helpers/jsDomWithFetchAPI.ts',
  modulePathIgnorePatterns: [
    '<rootDir>/packages/generator-superset',
    '<rootDir>/packages/.*/esm',
    '<rootDir>/packages/.*/lib',
    '<rootDir>/plugins/.*/esm',
    '<rootDir>/plugins/.*/lib',
    // Ignore build artifacts that contain duplicate package.json or mock files
    '<rootDir>/storybook-static',
    // Ignore duplicate __mocks__ at package root level (e.g., packages/superset-ui-core/__mocks__)
    // but not test __mocks__ directories (e.g., packages/superset-ui-core/test/__mocks/)
    '<rootDir>/packages/[^/]+/__mocks__',
  ],
  setupFilesAfterEnv: ['<rootDir>/spec/helpers/setup.ts'],
  snapshotSerializers: ['@emotion/jest/serializer'],
  testEnvironmentOptions: {
    globalsCleanup: true,
    url: 'http://localhost',
  },
  collectCoverageFrom: [
    'src/**/*.{js,jsx,ts,tsx}',
    '{packages,plugins}/**/src/**/*.{js,jsx,ts,tsx}',
    '!**/*.stories.*',
  ],
  coverageDirectory: '<rootDir>/coverage/',
  coveragePathIgnorePatterns: [
    'coverage/',
    'node_modules/',
    'public/',
    'tmp/',
    'dist/',
  ],
  coverageReporters: ['lcov', 'json-summary', 'html', 'text'],
  transformIgnorePatterns: [
    // @ant-design/colors and @ant-design/fast-color are allowed through because
    // @ant-design/icons >= 6.3 deep-imports the ESM build of @ant-design/colors
    // from its CJS output, so babel-jest must transform those files.
    //
    // react-markdown and the remark/rehype/vfile packages it pulls in are
    // ESM-only, so they are allowed through for the suites that opt out of the
    // react-markdown stub in spec/helpers/shim.tsx to render real Markdown.
    //
    // gettext-parser is ESM-only too, and scripts/po2json.js (which
    // spec/scripts/po2json.test.ts exercises directly against the real
    // package, not a mock, to catch a parsing regression) imports it.
    //
    // geostyler-openlayers-parser >= 5.8 is ESM-only and bundles @turf/* under
    // its own dist/node_modules, so those nested files must be transformed too.
    //
    // @deck.gl/maplibre@9.4.0 ships ESM-only (no dist/*.cjs), unlike every
    // other @deck.gl/* package - allowed through so babel-jest can convert
    // its import/export syntax (see the moduleNameMapper entry above).
    //
    // meshoptimizer ships ESM-only (.mjs) and is pulled in transitively by
    // @deck.gl/geo-layers (via @loaders.gl/gltf), so it must be transformed too.
    //
    // memoize-one >= 7 ships ESM-only (no CJS build).
    //
    // d3-cloud >= 2 ships ESM-only (see the moduleNameMapper entry above).
    'node_modules/(?!@ant-design/(colors|fast-color)|@formatjs/.*|d3-(array|interpolate|color|time|scale|time-format|format|selection|hierarchy|cloud)|internmap|@mapbox/tiny-sdf|@deck.gl/maplibre|meshoptimizer|remark-gfm|(?!@ngrx|(?!deck.gl)|d3-scale)|markdown-table|micromark-*.|decode-named-character-reference|character-entities|mdast-util-*.|unist-util-*.|ccount|escape-string-regexp|nanoid|uuid|@rjsf/*.|@x0k/.*|echarts|zrender|fetch-mock|pretty-ms|parse-ms|ol|@babel/runtime|@emotion|cheerio|cheerio/lib|parse5|dom-serializer|entities|htmlparser2|rehype-sanitize|hast-util-sanitize|unified|react-markdown|vfile|web-namespaces|html-void-elements|html-url-attributes|estree-util-is-identifier-name|trim-lines|is-plain-obj|trough|unist-.*|hast-.*|hastscript|refractor|rehype-.*|remark-.*|mdast-.*|micromark-.*|parse-entities|character-reference-invalid|is-alphanumerical|is-alphabetical|is-decimal|is-hexadecimal|property-information|space-separated-tokens|comma-separated-tokens|bail|devlop|zwitch|longest-streak|geostyler|geostyler-.*|@turf/.*|(?!geostyler)lodash|react-error-boundary|react-json-tree|react-base16-styling|color|color-(convert|string|name)|lodash-es|rbush|quickselect|react-diff-viewer-continued|storybook/*.|json-stringify-pretty-compact|@x0k/json-schema-merge|content-disposition|gettext-parser|react-resize-detector|http-proxy-middleware|httpxy|react-arborist|memoize-one)',
  ],
  transform: {
    '^.+\\.(mjs|js|jsx|ts|tsx)$': 'babel-jest',
  },
  moduleFileExtensions: ['ts', 'tsx', 'js', 'jsx', 'json', 'node'],
  globals: {
    __DEV__: true,
    caches: true,
  },
  reporters: reporters,
  testTimeout: 20000,
  // CI and the default use 80% of the cores. Set JEST_MAX_WORKERS (a number or
  // a percentage string such as "50%") to cap the worker pool on a shared or
  // busy machine without changing the npm scripts.
  maxWorkers: process.env.JEST_MAX_WORKERS || '80%',
  // Replace a worker once its heap passes 1 GB after a test file. Workers
  // otherwise keep what each file leaves behind: the heavy modal integration
  // suites leave 0.6-1.5 GB live heap, and a worker that ran a few of them
  // grew until the 16 GB CI runner killed the container near the end of a
  // shard. Jest uses workers rather than running in band while this is set,
  // unless --runInBand is passed.
  workerIdleMemoryLimit: '1GB',
};
