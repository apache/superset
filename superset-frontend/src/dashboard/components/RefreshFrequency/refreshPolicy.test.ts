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
import {
  formatBound,
  getRefreshPolicyErrors,
  getRefreshSettingsBaseline,
  getStandardSeconds,
  isLooserRefreshPolicy,
  isSameRefreshPolicy,
  isStaleLooserRefreshPolicy,
  mergeStoredPolicy,
  RefreshPolicyError,
} from '.';

test('mergeStoredPolicy fills only the bounds left out, as the server', () => {
  const stored = {
    auto_refresh_allowed: false,
    minimum_refresh_interval: 60,
    maximum_refresh_interval: 3600,
  };
  expect(mergeStoredPolicy({ auto_refresh_allowed: true }, stored)).toEqual({
    ...stored,
    auto_refresh_allowed: true,
  });
  expect(mergeStoredPolicy({ minimum_refresh_interval: null }, stored)).toEqual(
    { minimum_refresh_interval: null, maximum_refresh_interval: 3600 },
  );
  expect(mergeStoredPolicy(null, stored)).toBeNull();
  expect(mergeStoredPolicy({}, undefined)).toEqual({});
  expect(mergeStoredPolicy({ other: 1 }, { other: 2 })).toEqual({ other: 1 });
});

type ParityCase = {
  name: string;
  metadata: Record<string, unknown>;
  readPolicy?: unknown;
  adminList?: unknown;
  expected: Record<string, RefreshPolicyError>;
};

// DASHBOARD_AUTO_REFRESH_INTERVALS as shipped in superset/config.py
const DEFAULT_LIST = [
  [0, "Don't refresh"],
  [10, '10 seconds'],
  [30, '30 seconds'],
  [60, '1 minute'],
  [300, '5 minutes'],
  [1800, '30 minutes'],
  [3600, '1 hour'],
  [21600, '6 hours'],
  [43200, '12 hours'],
  [86400, '24 hours'],
];

// Results of check_refresh_policy (superset/dashboards/refresh_policy.py)
// for the same inputs, recorded from the server.
const SERVER_CASES: ParityCase[] = [
  {
    name: 'no policy, custom 45',
    metadata: {
      refresh_frequency: 45,
    },
    expected: {},
  },
  {
    name: 'null policy',
    metadata: {
      refresh_frequency: 45,
      auto_refresh_policy: null,
    },
    expected: {},
  },
  {
    name: 'policy shape: not an object (string)',
    metadata: {
      refresh_frequency: 45,
      auto_refresh_policy: 'x',
    },
    expected: {
      auto_refresh_policy: {
        code: 'invalid_policy',
        message:
          'Auto-refresh policy must be an object with auto_refresh_allowed, minimum_refresh_interval and maximum_refresh_interval.',
      },
    },
  },
  {
    name: 'policy shape: not an object (array)',
    metadata: {
      refresh_frequency: 45,
      auto_refresh_policy: [],
    },
    expected: {
      auto_refresh_policy: {
        code: 'invalid_policy',
        message:
          'Auto-refresh policy must be an object with auto_refresh_allowed, minimum_refresh_interval and maximum_refresh_interval.',
      },
    },
  },
  {
    name: 'policy shape: not an object (number)',
    metadata: {
      refresh_frequency: 45,
      auto_refresh_policy: 5,
    },
    expected: {
      auto_refresh_policy: {
        code: 'invalid_policy',
        message:
          'Auto-refresh policy must be an object with auto_refresh_allowed, minimum_refresh_interval and maximum_refresh_interval.',
      },
    },
  },
  {
    name: 'policy shape: unknown key',
    metadata: {
      refresh_frequency: 300,
      auto_refresh_policy: {
        extra: 1,
      },
    },
    expected: {
      'auto_refresh_policy.extra': {
        code: 'invalid_policy',
        message: 'Unknown field.',
      },
    },
  },
  {
    name: "policy shape: 'true' switch, bad freq skipped",
    metadata: {
      refresh_frequency: 45,
      auto_refresh_policy: {
        auto_refresh_allowed: 'true',
      },
    },
    expected: {
      'auto_refresh_policy.auto_refresh_allowed': {
        code: 'invalid_policy',
        message: 'Must be true or false.',
      },
    },
  },
  {
    name: 'policy shape: 1 switch',
    metadata: {
      refresh_frequency: 0,
      auto_refresh_policy: {
        auto_refresh_allowed: 1,
      },
    },
    expected: {
      'auto_refresh_policy.auto_refresh_allowed': {
        code: 'invalid_policy',
        message: 'Must be true or false.',
      },
    },
  },
  {
    name: 'policy shape: unknown + invalid boundary bound',
    metadata: {
      refresh_frequency: 0,
      auto_refresh_policy: {
        extra: 1,
        minimum_refresh_interval: 0,
      },
    },
    expected: {
      'auto_refresh_policy.extra': {
        code: 'invalid_policy',
        message: 'Unknown field.',
      },
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: 'invalid boundary value 0',
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: 0,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: 'invalid boundary value -1',
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: -1,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: 'invalid boundary value 1.5',
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: 1.5,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: "invalid boundary value '30'",
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: '30',
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: 'invalid boundary value true',
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: true,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: 'invalid boundary unit days',
    metadata: {
      auto_refresh_policy: {
        maximum_refresh_interval: {
          value: 1,
          unit: 'days',
        },
      },
    },
    expected: {
      'auto_refresh_policy.maximum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: 'invalid boundary old value and unit object',
    metadata: {
      auto_refresh_policy: {
        maximum_refresh_interval: {
          value: 1,
          unit: 'seconds',
        },
      },
    },
    expected: {
      'auto_refresh_policy.maximum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: 'invalid boundary extra key',
    metadata: {
      auto_refresh_policy: {
        maximum_refresh_interval: {
          value: 1,
          unit: 'hours',
          x: 1,
        },
      },
    },
    expected: {
      'auto_refresh_policy.maximum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: 'invalid boundary bound is a string',
    metadata: {
      auto_refresh_policy: {
        maximum_refresh_interval: '1h',
      },
    },
    expected: {
      'auto_refresh_policy.maximum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
  },
  {
    name: 'null bound = no bound',
    metadata: {
      refresh_frequency: 45,
      auto_refresh_policy: {
        minimum_refresh_interval: null,
      },
    },
    expected: {
      refresh_frequency: {
        code: 'custom_not_allowed',
        message: 'Refresh frequency must be one of the standard intervals.',
      },
    },
  },
  {
    name: 'standard boundary 45 s changed',
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: 45,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message:
          "45 seconds isn't a standard interval. Select one from the list.",
      },
    },
    readPolicy: null,
  },
  {
    name: 'standard boundary 45 s unchanged',
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: 45,
      },
    },
    expected: {},
    readPolicy: {
      minimum_refresh_interval: 45,
    },
  },
  {
    name: 'standard boundary 2 h changed',
    metadata: {
      auto_refresh_policy: {
        maximum_refresh_interval: 7200,
      },
    },
    expected: {
      'auto_refresh_policy.maximum_refresh_interval': {
        code: 'invalid_boundary',
        message: "2 hours isn't a standard interval. Select one from the list.",
      },
    },
    readPolicy: null,
  },
  {
    name: 'standard boundary 2 h unchanged',
    metadata: {
      auto_refresh_policy: {
        maximum_refresh_interval: 7200,
      },
    },
    expected: {},
    readPolicy: {
      maximum_refresh_interval: 7200,
    },
  },
  {
    name: 'standard boundary 45 s while prohibited',
    metadata: {
      auto_refresh_policy: {
        auto_refresh_allowed: false,
        minimum_refresh_interval: 45,
      },
    },
    expected: {},
    readPolicy: null,
  },
  {
    name: "standard boundary 'yes' switch counts as allowed",
    metadata: {
      auto_refresh_policy: {
        auto_refresh_allowed: 'yes',
        minimum_refresh_interval: 45,
      },
    },
    expected: {
      'auto_refresh_policy.auto_refresh_allowed': {
        code: 'invalid_policy',
        message: 'Must be true or false.',
      },
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message:
          "45 seconds isn't a standard interval. Select one from the list.",
      },
    },
    readPolicy: null,
  },
  {
    name: 'replacing an old-shape bound rechecks the standard list',
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: 60,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message:
          "1 minute isn't a standard interval. Select one from the list.",
      },
    },
    readPolicy: {
      minimum_refresh_interval: { value: 1, unit: 'minutes' },
    },
    adminList: [
      [0, "Don't refresh"],
      [10, '10 seconds'],
      [30, '30 seconds'],
      [300, '5 minutes'],
      [3600, '1 hour'],
    ],
  },
  {
    name: 'changed? key order only (list w/o 60)',
    metadata: {
      auto_refresh_policy: {
        auto_refresh_allowed: true,
        minimum_refresh_interval: 60,
      },
    },
    expected: {},
    readPolicy: {
      minimum_refresh_interval: 60,
      auto_refresh_allowed: true,
    },
    adminList: [
      [0, "Don't refresh"],
      [10, '10 seconds'],
      [30, '30 seconds'],
      [300, '5 minutes'],
      [3600, '1 hour'],
    ],
  },
  {
    name: 'equal bounds are valid',
    metadata: {
      refresh_frequency: 60,
      auto_refresh_policy: {
        minimum_refresh_interval: 60,
        maximum_refresh_interval: 60,
      },
    },
    expected: {},
    readPolicy: null,
  },
  {
    name: 'bound ordering: both fields',
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: 3600,
        maximum_refresh_interval: 300,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'minimum_greater_than_maximum',
        message:
          'Shortest interval must be shorter than or equal to the longest interval.',
      },
      'auto_refresh_policy.maximum_refresh_interval': {
        code: 'minimum_greater_than_maximum',
        message:
          'Shortest interval must be shorter than or equal to the longest interval.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'bound ordering: while prohibited',
    metadata: {
      auto_refresh_policy: {
        auto_refresh_allowed: false,
        minimum_refresh_interval: 3600,
        maximum_refresh_interval: 300,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'minimum_greater_than_maximum',
        message:
          'Shortest interval must be shorter than or equal to the longest interval.',
      },
      'auto_refresh_policy.maximum_refresh_interval': {
        code: 'minimum_greater_than_maximum',
        message:
          'Shortest interval must be shorter than or equal to the longest interval.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'available standard intervals: list w/o 86400, unchanged 24 h min',
    metadata: {
      refresh_frequency: 0,
      auto_refresh_policy: {
        minimum_refresh_interval: 86400,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'no_standard_interval',
        message:
          'No standard interval fits between the shortest and longest interval. Widen the range.',
      },
    },
    readPolicy: {
      minimum_refresh_interval: 86400,
    },
    adminList: [
      [0, "Don't refresh"],
      [10, '10 seconds'],
      [30, '30 seconds'],
      [60, '1 minute'],
      [300, '5 minutes'],
      [1800, '30 minutes'],
      [3600, '1 hour'],
      [21600, '6 hours'],
      [43200, '12 hours'],
    ],
  },
  {
    name: 'available standard intervals: same but prohibited',
    metadata: {
      refresh_frequency: 0,
      auto_refresh_policy: {
        auto_refresh_allowed: false,
        minimum_refresh_interval: 86400,
      },
    },
    expected: {},
    readPolicy: {
      auto_refresh_allowed: false,
      minimum_refresh_interval: 86400,
    },
    adminList: [
      [0, "Don't refresh"],
      [10, '10 seconds'],
      [30, '30 seconds'],
      [60, '1 minute'],
      [300, '5 minutes'],
      [1800, '30 minutes'],
      [3600, '1 hour'],
      [21600, '6 hours'],
      [43200, '12 hours'],
    ],
  },
  {
    name: 'available standard intervals: min=max=60 s, list w/o 60, unchanged',
    metadata: {
      auto_refresh_policy: {
        minimum_refresh_interval: 60,
        maximum_refresh_interval: 60,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'no_standard_interval',
        message:
          'No standard interval fits between the shortest and longest interval. Widen the range.',
      },
      'auto_refresh_policy.maximum_refresh_interval': {
        code: 'no_standard_interval',
        message:
          'No standard interval fits between the shortest and longest interval. Widen the range.',
      },
    },
    readPolicy: {
      minimum_refresh_interval: 60,
      maximum_refresh_interval: 60,
    },
    adminList: [
      [0, "Don't refresh"],
      [10, '10 seconds'],
      [30, '30 seconds'],
      [300, '5 minutes'],
      [3600, '1 hour'],
    ],
  },
  {
    name: 'prohibited default: prohibited 60',
    metadata: {
      refresh_frequency: 60,
      auto_refresh_policy: {
        auto_refresh_allowed: false,
      },
    },
    expected: {
      refresh_frequency: {
        code: 'auto_refresh_prohibited',
        message:
          'Auto-refresh isn\'t allowed on this dashboard. Set refresh frequency to "Don\'t refresh".',
      },
    },
    readPolicy: null,
  },
  {
    name: 'prohibited default: prohibited 0',
    metadata: {
      refresh_frequency: 0,
      auto_refresh_policy: {
        auto_refresh_allowed: false,
      },
    },
    expected: {},
    readPolicy: null,
  },
  {
    name: "default frequency type: '60'",
    metadata: {
      refresh_frequency: '60',
      auto_refresh_policy: {},
    },
    expected: {
      refresh_frequency: {
        code: 'invalid_refresh_frequency',
        message: 'Refresh frequency must be 0 or a whole number of seconds.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default frequency type: 60.5',
    metadata: {
      refresh_frequency: 60.5,
      auto_refresh_policy: {},
    },
    expected: {
      refresh_frequency: {
        code: 'invalid_refresh_frequency',
        message: 'Refresh frequency must be 0 or a whole number of seconds.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default frequency type: -5',
    metadata: {
      refresh_frequency: -5,
      auto_refresh_policy: {},
    },
    expected: {
      refresh_frequency: {
        code: 'invalid_refresh_frequency',
        message: 'Refresh frequency must be 0 or a whole number of seconds.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default frequency type: true',
    metadata: {
      refresh_frequency: true,
      auto_refresh_policy: {},
    },
    expected: {
      refresh_frequency: {
        code: 'invalid_refresh_frequency',
        message: 'Refresh frequency must be 0 or a whole number of seconds.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default frequency type: null',
    metadata: {
      refresh_frequency: null,
      auto_refresh_policy: {},
    },
    expected: {
      refresh_frequency: {
        code: 'invalid_refresh_frequency',
        message: 'Refresh frequency must be 0 or a whole number of seconds.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default frequency type: missing = 0',
    metadata: {
      auto_refresh_policy: {},
    },
    expected: {},
    readPolicy: null,
  },
  {
    name: 'standard default: 45 no bounds',
    metadata: {
      refresh_frequency: 45,
      auto_refresh_policy: {},
    },
    expected: {
      refresh_frequency: {
        code: 'custom_not_allowed',
        message: 'Refresh frequency must be one of the standard intervals.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'defaults 60 ok',
    metadata: {
      refresh_frequency: 60,
      auto_refresh_policy: {},
    },
    expected: {},
    readPolicy: null,
  },
  {
    name: 'default within bounds: below',
    metadata: {
      refresh_frequency: 30,
      auto_refresh_policy: {
        minimum_refresh_interval: 60,
      },
    },
    expected: {
      refresh_frequency: {
        code: 'below_minimum',
        message: 'Refresh frequency must be 1 minute or greater.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default within bounds: above',
    metadata: {
      refresh_frequency: 86400,
      auto_refresh_policy: {
        maximum_refresh_interval: 3600,
      },
    },
    expected: {
      refresh_frequency: {
        code: 'above_maximum',
        message: 'Refresh frequency must be 1 hour or less.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default within bounds: below plural 30 seconds',
    metadata: {
      refresh_frequency: 10,
      auto_refresh_policy: {
        minimum_refresh_interval: 30,
      },
    },
    expected: {
      refresh_frequency: {
        code: 'below_minimum',
        message: 'Refresh frequency must be 30 seconds or greater.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default within bounds: stale min still bounds',
    metadata: {
      refresh_frequency: 30,
      auto_refresh_policy: {
        minimum_refresh_interval: 45,
      },
    },
    expected: {
      refresh_frequency: {
        code: 'below_minimum',
        message: 'Refresh frequency must be 45 seconds or greater.',
      },
    },
    readPolicy: {
      minimum_refresh_interval: 45,
    },
  },
  {
    name: 'default within bounds: below 1 hour singular',
    metadata: {
      refresh_frequency: 1800,
      auto_refresh_policy: {
        minimum_refresh_interval: 3600,
      },
    },
    expected: {
      refresh_frequency: {
        code: 'below_minimum',
        message: 'Refresh frequency must be 1 hour or greater.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default within bounds: not checked against invalid bound',
    metadata: {
      refresh_frequency: 10,
      auto_refresh_policy: {
        minimum_refresh_interval: 0,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message: 'Use a whole number of seconds.',
      },
    },
    readPolicy: null,
  },
  {
    name: 'default within bounds: standard boundary changed + skipped on that bound',
    metadata: {
      refresh_frequency: 30,
      auto_refresh_policy: {
        minimum_refresh_interval: 45,
      },
    },
    expected: {
      'auto_refresh_policy.minimum_refresh_interval': {
        code: 'invalid_boundary',
        message:
          "45 seconds isn't a standard interval. Select one from the list.",
      },
    },
    readPolicy: null,
  },
  {
    name: 'standard default: empty positive list: on any >0',
    metadata: {
      refresh_frequency: 300,
      auto_refresh_policy: {},
    },
    expected: {
      auto_refresh_policy: {
        code: 'no_standard_interval',
        message:
          'No standard interval fits between the shortest and longest interval. Widen the range.',
      },
      refresh_frequency: {
        code: 'custom_not_allowed',
        message: 'Refresh frequency must be one of the standard intervals.',
      },
    },
    readPolicy: null,
    adminList: [[0, "Don't refresh"]],
  },
];

test.each(SERVER_CASES.map(c => [c.name, c] as const))(
  'getRefreshPolicyErrors matches check_refresh_policy: %s',
  (_, { metadata, readPolicy, adminList, expected }) => {
    expect(
      getRefreshPolicyErrors(metadata, readPolicy, adminList ?? DEFAULT_LIST),
    ).toEqual(expected);
  },
);

test('getRefreshPolicyErrors: true vs 1 counts as changed on the client (stricter than the server)', () => {
  const listWithout60 = [
    [0, "Don't refresh"],
    [10, '10 seconds'],
    [30, '30 seconds'],
    [300, '5 minutes'],
    [3600, '1 hour'],
  ];
  expect(
    getRefreshPolicyErrors(
      {
        auto_refresh_policy: {
          auto_refresh_allowed: 1,
          minimum_refresh_interval: 60,
        },
      },
      {
        auto_refresh_allowed: true,
        minimum_refresh_interval: 60,
      },
      listWithout60,
    ),
  ).toEqual({
    'auto_refresh_policy.auto_refresh_allowed': {
      code: 'invalid_policy',
      message: 'Must be true or false.',
    },
    'auto_refresh_policy.minimum_refresh_interval': {
      code: 'invalid_boundary',
      message: "1 minute isn't a standard interval. Select one from the list.",
    },
  });
});

test('getRefreshPolicyErrors: a non-whole admin value is not a standard interval on the client (stricter than the server)', () => {
  const bounds = {
    minimum_refresh_interval: 1,
    maximum_refresh_interval: 2,
  };
  const message =
    'No standard interval fits between the shortest and longest interval. Widen the range.';
  expect(
    getRefreshPolicyErrors(
      { refresh_frequency: 0, auto_refresh_policy: bounds },
      bounds,
      [
        [0, "Don't refresh"],
        [1.5, 'odd'],
        [300, '5 minutes'],
      ],
    ),
  ).toEqual({
    'auto_refresh_policy.minimum_refresh_interval': {
      code: 'no_standard_interval',
      message,
    },
    'auto_refresh_policy.maximum_refresh_interval': {
      code: 'no_standard_interval',
      message,
    },
  });
});

test('getRefreshPolicyErrors: no policy or a null policy checks nothing', () => {
  expect(getRefreshPolicyErrors({ refresh_frequency: 45 }, undefined)).toEqual(
    {},
  );
  expect(
    getRefreshPolicyErrors(
      { refresh_frequency: 45, auto_refresh_policy: null },
      undefined,
    ),
  ).toEqual({});
});

test('formatBound uses the server words, singular and plural', () => {
  const cases: [number, string][] = [
    [1, '1 second'],
    [90, '90 seconds'],
    [60, '1 minute'],
    [300, '5 minutes'],
    [7200, '2 hours'],
    [3600, '1 hour'],
    [86400, '24 hours'],
  ];
  cases.forEach(([bound, label]) => expect(formatBound(bound)).toBe(label));
});

test('getStandardSeconds keeps the positive whole admin values, as get_standard_refresh_intervals', () => {
  expect(getStandardSeconds(DEFAULT_LIST)).toEqual([
    10, 30, 60, 300, 1800, 3600, 21600, 43200, 86400,
  ]);
  expect(
    getStandardSeconds([
      [30, '30 s'],
      ['60', '1 min'],
      [30, 'dup'],
      [-5, 'bad'],
      ['', 'bad'],
      [10, ''],
    ]),
  ).toEqual([30, 60]);
  expect(getStandardSeconds([[0, "Don't refresh"]])).toEqual([]);
  expect(getStandardSeconds([])).toEqual([
    10, 30, 60, 300, 1800, 3600, 21600, 43200, 86400,
  ]);
  expect(getStandardSeconds('x')).toEqual([
    10, 30, 60, 300, 1800, 3600, 21600, 43200, 86400,
  ]);
});

test('getStandardSeconds drops non-whole admin values, matching the server', () => {
  expect(
    getStandardSeconds([
      [0, "Don't refresh"],
      [30, '30 s'],
      [1.5, 'odd'],
      [60, '1 min'],
      [60, 'again'],
    ]),
  ).toEqual([30, 60]);
});

test.each([{}, { auto_refresh_allowed: true }])(
  'an enabled unbounded policy needs a whole-second standard choice: %j',
  policy => {
    const intervals = [
      [0, "Don't refresh"],
      [0.5, 'Half second'],
    ];
    expect(getStandardSeconds(intervals)).toEqual([]);
    [undefined, policy].forEach(readPolicy => {
      expect(
        getRefreshPolicyErrors(
          { refresh_frequency: 0, auto_refresh_policy: policy },
          readPolicy,
          intervals,
        ),
      ).toEqual({
        auto_refresh_policy: {
          code: 'no_standard_interval',
          message:
            'No standard interval fits between the shortest and longest interval. Widen the range.',
        },
      });
    });
  },
);

test.each([undefined, null, { auto_refresh_allowed: false }])(
  'no whole-second choices do not invalidate an inactive policy: %j',
  policy => {
    expect(
      getRefreshPolicyErrors(
        { refresh_frequency: 0, auto_refresh_policy: policy },
        policy,
        [
          [0, "Don't refresh"],
          [0.5, 'Half second'],
        ],
      ),
    ).toEqual({});
  },
);

test('getRefreshPolicyErrors: unchanged settings report only a prohibited positive frequency', () => {
  const prohibited = { auto_refresh_allowed: false };
  expect(
    getRefreshPolicyErrors(
      { refresh_frequency: 300, auto_refresh_policy: prohibited },
      prohibited,
      DEFAULT_LIST,
      300,
    ),
  ).toEqual({
    refresh_frequency: {
      code: 'auto_refresh_prohibited',
      message:
        'Auto-refresh isn\'t allowed on this dashboard. Set refresh frequency to "Don\'t refresh".',
    },
  });
  expect(
    getRefreshPolicyErrors(
      { refresh_frequency: 0, auto_refresh_policy: prohibited },
      prohibited,
      DEFAULT_LIST,
      0,
    ),
  ).toEqual({});
  const bounded = { minimum_refresh_interval: 600 };
  expect(
    getRefreshPolicyErrors(
      { refresh_frequency: 300, auto_refresh_policy: bounded },
      bounded,
      DEFAULT_LIST,
      300,
    ),
  ).toEqual({});
});

test.each([
  ['a switch stored as text', { auto_refresh_allowed: 'false' }, 60],
  [
    'a shortest interval stored as text',
    { minimum_refresh_interval: '300', maximum_refresh_interval: 3600 },
    1800,
  ],
  [
    'prohibited with an unknown field',
    { auto_refresh_allowed: false, other: 1 },
    30,
  ],
  [
    'prohibited with a non-whole default',
    { auto_refresh_allowed: false },
    30.5,
  ],
])(
  'getRefreshPolicyErrors: unchanged settings with %s refuse like the server',
  (_, policy, frequency) => {
    expect(
      getRefreshPolicyErrors(
        { refresh_frequency: frequency, auto_refresh_policy: policy },
        policy,
        DEFAULT_LIST,
        frequency,
      ),
    ).toEqual({
      refresh_frequency: {
        code: 'auto_refresh_prohibited',
        message:
          'Auto-refresh isn\'t allowed on this dashboard. Set refresh frequency to "Don\'t refresh".',
      },
    });
    expect(
      getRefreshPolicyErrors(
        { refresh_frequency: 0, auto_refresh_policy: policy },
        policy,
        DEFAULT_LIST,
        frequency,
      ),
    ).toEqual({});
  },
);

test.each([
  ['an allowing policy', { auto_refresh_allowed: true }],
  ['an empty policy', {}],
])(
  'getRefreshPolicyErrors: unchanged settings under %s refuse a default below the administrator minimum like the server',
  (_, policy) => {
    const unchanged = (frequency: number, limit?: number) =>
      getRefreshPolicyErrors(
        { refresh_frequency: frequency, auto_refresh_policy: policy },
        policy,
        DEFAULT_LIST,
        frequency,
        limit,
      );
    expect(unchanged(60, 300)).toEqual({
      refresh_frequency: {
        code: 'below_minimum',
        message:
          "The interval must be at least the administrator's minimum of 5 minutes.",
      },
    });
    expect(unchanged(60, 300000)).toEqual(unchanged(60, 300));
    expect(unchanged(300, 300)).toEqual({});
    expect(unchanged(0, 300)).toEqual({});
    expect(unchanged(60)).toEqual({});
    expect(
      getRefreshPolicyErrors(
        { refresh_frequency: 60 },
        undefined,
        DEFAULT_LIST,
        60,
        300,
      ),
    ).toEqual({});
  },
);

test.each([
  ['a switch stored as text', { auto_refresh_allowed: 'false' }, 60],
  [
    'a shortest interval stored as text',
    { minimum_refresh_interval: '300', maximum_refresh_interval: 3600 },
    1800,
  ],
])(
  'getRefreshPolicyErrors: unchanged malformed settings with %s refuse as prohibited whatever the administrator minimum',
  (_, policy, frequency) => {
    expect(
      getRefreshPolicyErrors(
        { refresh_frequency: frequency, auto_refresh_policy: policy },
        policy,
        DEFAULT_LIST,
        frequency,
        3600,
      ),
    ).toEqual({
      refresh_frequency: {
        code: 'auto_refresh_prohibited',
        message:
          'Auto-refresh isn\'t allowed on this dashboard. Set refresh frequency to "Don\'t refresh".',
      },
    });
  },
);

const MINIMUM_ERROR = {
  code: 'invalid_boundary',
  message:
    "The interval must be at least the administrator's minimum of 1 minute.",
};

test.each([0, 300])(
  'getRefreshPolicyErrors: unchanged bounds below the administrator minimum fail with a default of %s',
  frequency => {
    const policy = {
      auto_refresh_allowed: true,
      minimum_refresh_interval: 30,
      maximum_refresh_interval: 30,
    };
    const errors = getRefreshPolicyErrors(
      { refresh_frequency: frequency, auto_refresh_policy: policy },
      policy,
      DEFAULT_LIST,
      frequency,
      60,
    );
    expect(errors['auto_refresh_policy.minimum_refresh_interval']).toEqual(
      MINIMUM_ERROR,
    );
    expect(errors['auto_refresh_policy.maximum_refresh_interval']).toEqual(
      MINIMUM_ERROR,
    );
  },
);

test('getRefreshPolicyErrors: unchanged bounds and default below the administrator minimum fail on each field', () => {
  const policy = { minimum_refresh_interval: 30 };
  expect(
    getRefreshPolicyErrors(
      { refresh_frequency: 10, auto_refresh_policy: policy },
      policy,
      DEFAULT_LIST,
      10,
      60,
    ),
  ).toEqual({
    'auto_refresh_policy.minimum_refresh_interval': MINIMUM_ERROR,
    refresh_frequency: {
      code: 'below_minimum',
      message:
        "The interval must be at least the administrator's minimum of 1 minute.",
    },
  });
});

test('getRefreshPolicyErrors: a kept bound below the administrator minimum fails when the policy or default changes', () => {
  const stored = { minimum_refresh_interval: 30 };
  expect(
    getRefreshPolicyErrors(
      { refresh_frequency: 300, auto_refresh_policy: stored },
      stored,
      DEFAULT_LIST,
      0,
      60,
    ),
  ).toEqual({ 'auto_refresh_policy.minimum_refresh_interval': MINIMUM_ERROR });
  const changed = { ...stored, maximum_refresh_interval: 3600 };
  expect(
    getRefreshPolicyErrors(
      { refresh_frequency: 0, auto_refresh_policy: changed },
      stored,
      DEFAULT_LIST,
      0,
      60,
    ),
  ).toEqual({ 'auto_refresh_policy.minimum_refresh_interval': MINIMUM_ERROR });
});

test.each([
  ['no administrator minimum', { minimum_refresh_interval: 30 }, undefined],
  [
    'a prohibiting policy',
    { auto_refresh_allowed: false, minimum_refresh_interval: 30 },
    60,
  ],
  ['a bound at the minimum', { minimum_refresh_interval: 60 }, 60],
])(
  'getRefreshPolicyErrors: unchanged bounds pass with %s',
  (_, policy, limit) => {
    expect(
      getRefreshPolicyErrors(
        { refresh_frequency: 0, auto_refresh_policy: policy },
        policy,
        DEFAULT_LIST,
        0,
        limit,
      ),
    ).toEqual({});
  },
);

test('getRefreshPolicyErrors: "Don\'t refresh" under the saved policy always passes, even with inverted saved bounds', () => {
  const inverted = {
    auto_refresh_allowed: false,
    minimum_refresh_interval: 3600,
    maximum_refresh_interval: 60,
  };
  expect(
    getRefreshPolicyErrors(
      { refresh_frequency: 0, auto_refresh_policy: inverted },
      inverted,
      DEFAULT_LIST,
      30,
    ),
  ).toEqual({});
  expect(
    Object.keys(
      getRefreshPolicyErrors(
        {
          refresh_frequency: 0,
          auto_refresh_policy: { ...inverted, auto_refresh_allowed: true },
        },
        inverted,
        DEFAULT_LIST,
        30,
      ),
    ),
  ).toEqual([
    'auto_refresh_policy.minimum_refresh_interval',
    'auto_refresh_policy.maximum_refresh_interval',
  ]);
});

const allowed = (bounds: Record<string, number | null> = {}) => ({
  auto_refresh_allowed: true,
  ...bounds,
});
const prohibited = { auto_refresh_allowed: false };

test('isLooserRefreshPolicy: allowing refresh over a prohibited policy is looser', () => {
  expect(isLooserRefreshPolicy(allowed(), prohibited)).toBe(true);
  expect(
    isLooserRefreshPolicy(allowed({ minimum_refresh_interval: 3600 }), {
      ...prohibited,
      minimum_refresh_interval: 60,
    }),
  ).toBe(true);
});

test('isLooserRefreshPolicy: a prohibiting policy is never looser', () => {
  expect(isLooserRefreshPolicy(prohibited, prohibited)).toBe(false);
  expect(isLooserRefreshPolicy(prohibited, allowed())).toBe(false);
  expect(isLooserRefreshPolicy(prohibited, null)).toBe(false);
});

test('isLooserRefreshPolicy: a malformed stored policy counts as prohibited', () => {
  expect(
    isLooserRefreshPolicy(allowed(), { auto_refresh_allowed: 'yes' }),
  ).toBe(true);
  expect(
    isLooserRefreshPolicy(
      { auto_refresh_allowed: 'yes' },
      allowed({ minimum_refresh_interval: 60 }),
    ),
  ).toBe(false);
});

test('isLooserRefreshPolicy: removing the policy allows custom intervals, so it is looser', () => {
  expect(isLooserRefreshPolicy(null, allowed())).toBe(true);
  expect(isLooserRefreshPolicy(undefined, prohibited)).toBe(true);
});

test('isLooserRefreshPolicy: nothing is looser than no policy', () => {
  expect(isLooserRefreshPolicy(null, null)).toBe(false);
  expect(isLooserRefreshPolicy(allowed(), undefined)).toBe(false);
  expect(
    isLooserRefreshPolicy(allowed({ minimum_refresh_interval: 10 }), null),
  ).toBe(false);
});

test('isLooserRefreshPolicy: a standard interval the stored policy excludes is looser', () => {
  const stored = allowed({
    minimum_refresh_interval: 300,
    maximum_refresh_interval: 3600,
  });
  expect(
    isLooserRefreshPolicy(
      allowed({ minimum_refresh_interval: 60, maximum_refresh_interval: 3600 }),
      stored,
    ),
  ).toBe(true);
  expect(
    isLooserRefreshPolicy(
      allowed({
        minimum_refresh_interval: 300,
        maximum_refresh_interval: 21600,
      }),
      stored,
    ),
  ).toBe(true);
  expect(
    isLooserRefreshPolicy(allowed({ maximum_refresh_interval: 3600 }), stored),
  ).toBe(true);
});

test('isLooserRefreshPolicy: a wider bound is looser even with the same standard intervals', () => {
  const adminList = [
    [60, '1 minute'],
    [300, '5 minutes'],
  ];
  const stored = allowed({
    minimum_refresh_interval: 60,
    maximum_refresh_interval: 300,
  });
  expect(
    isLooserRefreshPolicy(
      allowed({ minimum_refresh_interval: 30, maximum_refresh_interval: 300 }),
      stored,
      adminList,
    ),
  ).toBe(true);
  expect(
    isLooserRefreshPolicy(
      allowed({ minimum_refresh_interval: 60, maximum_refresh_interval: 600 }),
      stored,
      adminList,
    ),
  ).toBe(true);
  expect(
    isLooserRefreshPolicy(
      allowed({ minimum_refresh_interval: 60, maximum_refresh_interval: null }),
      stored,
      adminList,
    ),
  ).toBe(true);
});

test('isLooserRefreshPolicy: the same or a stricter policy is not looser', () => {
  const stored = allowed({
    minimum_refresh_interval: 300,
    maximum_refresh_interval: 3600,
  });
  expect(isLooserRefreshPolicy({ ...stored }, stored)).toBe(false);
  expect(
    isLooserRefreshPolicy(
      allowed({
        minimum_refresh_interval: 1800,
        maximum_refresh_interval: 3600,
      }),
      stored,
    ),
  ).toBe(false);
  expect(
    isLooserRefreshPolicy(
      allowed({ minimum_refresh_interval: 300, maximum_refresh_interval: 300 }),
      stored,
    ),
  ).toBe(false);
});

test('isSameRefreshPolicy ignores key order and treats a missing policy as none', () => {
  expect(
    isSameRefreshPolicy(
      { auto_refresh_allowed: true, minimum_refresh_interval: 60 },
      { minimum_refresh_interval: 60, auto_refresh_allowed: true },
    ),
  ).toBe(true);
  expect(isSameRefreshPolicy(null, undefined)).toBe(true);
  expect(isSameRefreshPolicy(allowed(), undefined)).toBe(false);
});

test('isStaleLooserRefreshPolicy refuses only a looser policy over a changed one', () => {
  const baseline = allowed({ minimum_refresh_interval: 60 });
  const tightened = allowed({ minimum_refresh_interval: 300 });
  expect(isStaleLooserRefreshPolicy(baseline, tightened, baseline)).toBe(true);
  expect(isStaleLooserRefreshPolicy(baseline, prohibited, baseline)).toBe(true);
  expect(isStaleLooserRefreshPolicy(tightened, tightened, baseline)).toBe(
    false,
  );
  expect(
    isStaleLooserRefreshPolicy(
      allowed({ minimum_refresh_interval: 10 }),
      baseline,
      baseline,
    ),
  ).toBe(false);
});

test('isStaleLooserRefreshPolicy fills omitted bounds from the stored policy first', () => {
  const baseline = allowed({ minimum_refresh_interval: 60 });
  const tightened = allowed({ minimum_refresh_interval: 300 });
  expect(
    isStaleLooserRefreshPolicy(
      { auto_refresh_allowed: true },
      tightened,
      baseline,
    ),
  ).toBe(false);
});

test('getRefreshSettingsBaseline reads the stored policy and default frequency', () => {
  expect(
    getRefreshSettingsBaseline({
      auto_refresh_policy: prohibited,
      refresh_frequency: 0,
    }),
  ).toEqual({ auto_refresh_policy: prohibited, refresh_frequency: 0 });
  expect(getRefreshSettingsBaseline({})).toEqual({
    auto_refresh_policy: undefined,
    refresh_frequency: 0,
  });
});
