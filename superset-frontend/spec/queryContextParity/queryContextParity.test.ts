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
 * Golden query contexts for the JS/Python parity harness.
 *
 * Runs every case in `cases.ts` through the plugin's real `buildQuery` and
 * checks the result against the checked-in golden JSON in `goldens/`, which
 * the backend replays through `superset/common/form_data_query_context.py`
 * (`tests/unit_tests/common/test_form_data_query_context_parity.py`). The
 * goldens live here because frontend CI runs jest in an image that only
 * holds `superset-frontend/`.
 *
 * If this fails because a `buildQuery` changed on purpose, regenerate the
 * goldens from `superset-frontend/` and commit them:
 *
 *   UPDATE_QUERY_CONTEXT_GOLDENS=1 npx jest spec/queryContextParity
 *
 * then run the backend parity test; it fails until the Python builder
 * follows the change (or the case is listed there as a known divergence).
 */
import fs from 'fs';
import path from 'path';
import { buildCaseFormData, PARITY_CASES } from './cases';

// Generated like snapshots, so oxfmt ignores this directory.
const GOLDEN_DIR = path.join(__dirname, 'goldens');
const UPDATE = Boolean(process.env.UPDATE_QUERY_CONTEXT_GOLDENS);

// JSON round-trip drops `undefined` exactly as the chart-data request does.
const toJson = (value: unknown) => JSON.parse(JSON.stringify(value));

const renderGolden = (vizType: string) => {
  const { buildQuery, cases } = PARITY_CASES[vizType];
  const golden = {
    viz_type: vizType,
    cases: cases.map(parityCase => {
      const formData = buildCaseFormData(vizType, parityCase);
      return {
        name: parityCase.name,
        form_data: toJson(formData),
        queries: toJson(buildQuery(formData).queries),
      };
    }),
  };
  return `${JSON.stringify(golden, null, 2)}\n`;
};

const goldenPath = (vizType: string) =>
  path.join(GOLDEN_DIR, `${vizType}.json`);

beforeAll(() => {
  if (UPDATE) {
    fs.mkdirSync(GOLDEN_DIR, { recursive: true });
  }
});

test.each(Object.keys(PARITY_CASES))(
  'golden query context for %s matches buildQuery',
  vizType => {
    const rendered = renderGolden(vizType);
    if (UPDATE) {
      fs.writeFileSync(goldenPath(vizType), rendered);
      return;
    }
    expect(fs.existsSync(goldenPath(vizType))).toBe(true);
    // Compare parsed JSON so a failure shows a readable diff.
    expect(JSON.parse(fs.readFileSync(goldenPath(vizType), 'utf8'))).toEqual(
      JSON.parse(rendered),
    );
  },
);

test('every golden file has a case entry', () => {
  const goldens = fs
    .readdirSync(GOLDEN_DIR)
    .filter(file => file.endsWith('.json'))
    .map(file => file.replace(/\.json$/, ''));
  if (UPDATE) {
    goldens
      .filter(vizType => !(vizType in PARITY_CASES))
      .forEach(vizType => fs.unlinkSync(goldenPath(vizType)));
    return;
  }
  expect(goldens.sort()).toEqual(Object.keys(PARITY_CASES).sort());
});
