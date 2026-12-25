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
import { useReducer } from 'react';
import { FeatureFlag } from '@superset-ui/core';
import {
  fireEvent,
  render,
  screen,
  selectOption,
  userEvent,
} from 'spec/helpers/testing-library';
import QueryCostWarningSettings from './QueryCostWarningSettings';
import { ActionType, dbReducer } from './index';
import {
  getQueryCostWarning,
  getQueryCostWarningError,
} from '../queryCostWarning';
import { ExtraJson, QueryCostWarningMetric } from '../types';

/** Exercise the settings with the actual database modal reducer. */
function SettingsHarness({
  extra,
  metric = 'bytes_processed',
  engine = 'bigquery',
  supported = metric != null,
}: {
  extra: ExtraJson;
  metric?: QueryCostWarningMetric | null;
  engine?: string;
  supported?: boolean;
}) {
  const [db, dispatch] = useReducer(dbReducer, {
    backend: engine,
    engine_information: {
      query_cost_warning_metric: metric,
      query_warning_supported: supported,
    },
    extra: JSON.stringify(extra),
  });
  const currentExtra: ExtraJson = JSON.parse(db?.extra || '{}');
  const hasError = !!getQueryCostWarningError(
    getQueryCostWarning(currentExtra),
    metric,
    supported,
  );
  return (
    <>
      <QueryCostWarningSettings
        extra={currentExtra}
        metric={metric}
        supported={supported}
        onChange={rule =>
          dispatch({
            type: ActionType.ExtraEditorChange,
            payload: { name: 'query_cost_warning', json: JSON.stringify(rule) },
          })
        }
      />
      <button type="button" disabled={hasError}>
        Save
      </button>
      <button
        type="button"
        onClick={() =>
          dispatch({
            type: ActionType.ExtraInputChange,
            payload: {
              name: 'cost_estimate_enabled',
              type: 'checkbox',
              checked: false,
            },
          })
        }
      >
        Turn estimation off
      </button>
      <output data-test="saved-extra">{db?.extra}</output>
    </>
  );
}

/** Read only the serialized settings that the database modal would submit. */
function savedExtra(): ExtraJson {
  return JSON.parse(
    screen.getByTestId('saved-extra').textContent || '{}',
  ) as ExtraJson;
}

const originalFeatureFlags = window.featureFlags;

beforeEach(() => {
  window.featureFlags = {
    ...originalFeatureFlags,
    [FeatureFlag.EstimateQueryCost]: true,
  };
});

afterEach(() => {
  window.featureFlags = originalFeatureFlags;
});

test('unit changes preserve bytes and disabled values survive reopening', async () => {
  const initial: ExtraJson = {
    cost_estimate_enabled: true,
    allows_virtual_table_explore: true,
    query_cost_warning: {
      enabled: true,
      all_users: true,
      metric: 'bytes_processed',
      threshold: 2000000000,
    },
  };
  const view = render(<SettingsHarness extra={initial} />);
  const amount = screen.getByLabelText('Warning threshold (bytes processed)');
  expect(amount).toHaveValue(2);
  await selectOption('MB', 'Threshold size unit');
  expect(amount).toHaveValue(2000);
  expect(savedExtra()).toEqual(initial);
  await selectOption('Bytes', 'Threshold size unit');
  expect(amount).toHaveValue(2000000000);
  expect(savedExtra()).toEqual(initial);
  await selectOption('GB', 'Threshold size unit');
  fireEvent.change(amount, { target: { value: '1.25' } });
  expect(savedExtra().query_cost_warning?.threshold).toBe(1250000000);
  await userEvent.click(screen.getByLabelText('Enable pre-run warnings'));
  expect(amount).toHaveValue(1.25);
  expect(amount).toBeDisabled();
  const saved = savedExtra();
  expect(saved).toEqual({
    ...initial,
    query_cost_warning: {
      enabled: false,
      all_users: true,
      metric: 'bytes_processed',
      threshold: 1250000000,
    },
  });
  view.unmount();
  render(<SettingsHarness extra={saved} />);
  expect(screen.getByLabelText('Enable pre-run warnings')).not.toBeChecked();
  expect(
    screen.getByLabelText('Warning threshold (bytes processed)'),
  ).toHaveValue(1250);
  expect(savedExtra()).toEqual(saved);
});

test('warning audience defaults to permitted users and changes without changing the threshold', async () => {
  const rule = { enabled: true, metric: 'total_cost' as const, threshold: 10 };
  render(
    <SettingsHarness
      metric="total_cost"
      engine="postgresql"
      extra={{ cost_estimate_enabled: true, query_cost_warning: rule }}
    />,
  );
  const audience = screen.getByLabelText(
    'Apply warnings to all SQL Lab users on this connection',
  );
  expect(audience).not.toBeChecked();
  expect(savedExtra().query_cost_warning).toEqual(rule);
  await userEvent.click(audience);
  expect(savedExtra().query_cost_warning).toEqual({ ...rule, all_users: true });
  await userEvent.click(audience);
  expect(savedExtra().query_cost_warning).toEqual({
    ...rule,
    all_users: false,
  });
});

test('fractional bytes show validation and cannot be saved or silently rounded', async () => {
  render(
    <SettingsHarness
      extra={{
        cost_estimate_enabled: true,
        query_cost_warning: {
          enabled: true,
          metric: 'bytes_processed',
          threshold: 1000000,
        },
      }}
    />,
  );
  const amount = screen.getByLabelText('Warning threshold (bytes processed)');
  fireEvent.change(amount, { target: { value: '0.0000001' } });
  expect(amount).toHaveValue(0.0000001);
  expect(
    screen.getByText(/amount that equals positive whole bytes/),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  expect(savedExtra().query_cost_warning).not.toHaveProperty('threshold');
  fireEvent.change(amount, { target: { value: '1.000001' } });
  expect(savedExtra().query_cost_warning?.threshold).toBe(1000001);
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
});

test('large byte amounts display exactly in every unit', async () => {
  render(
    <SettingsHarness
      extra={{
        cost_estimate_enabled: true,
        query_cost_warning: {
          enabled: true,
          metric: 'bytes_processed',
          threshold: Number.MAX_SAFE_INTEGER,
        },
      }}
    />,
  );
  const amount = screen.getByLabelText('Warning threshold (bytes processed)');
  await selectOption('GB', 'Threshold size unit');
  expect(amount).toHaveAttribute('value', '9007199.254740991');
  expect(savedExtra().query_cost_warning?.threshold).toBe(
    Number.MAX_SAFE_INTEGER,
  );
  fireEvent.change(amount, { target: { value: '9007199.254740992' } });
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  fireEvent.change(amount, { target: { value: '9007199.254740991' } });
  expect(savedExtra().query_cost_warning?.threshold).toBe(
    Number.MAX_SAFE_INTEGER,
  );
});

test('turning connection estimation off retains the complete warning rule', async () => {
  const rule = {
    enabled: true,
    metric: 'bytes_processed' as const,
    threshold: 1500000,
  };
  render(
    <SettingsHarness
      extra={{ cost_estimate_enabled: true, query_cost_warning: rule }}
    />,
  );
  await userEvent.click(
    screen.getByRole('button', { name: 'Turn estimation off' }),
  );
  expect(screen.getByText(/Saved settings are retained/)).toBeInTheDocument();
  expect(savedExtra().query_cost_warning).toEqual(rule);
  expect(screen.getByLabelText('Enable pre-run warnings')).toBeChecked();
  expect(
    screen.getByLabelText('Warning threshold (bytes processed)'),
  ).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
});

test('PostgreSQL accepts decimals and explains its relative planner cost', () => {
  render(
    <SettingsHarness
      engine="postgresql"
      metric="total_cost"
      extra={{
        cost_estimate_enabled: true,
        query_cost_warning: { enabled: true, metric: 'total_cost' },
      }}
    />,
  );
  const amount = screen.getByLabelText('Warning threshold (planner cost)');
  expect(amount).toHaveValue(null);
  expect(
    screen.getByText(/relative, not dollars or memory/),
  ).toBeInTheDocument();
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  fireEvent.change(amount, { target: { value: '12.125' } });
  expect(savedExtra().query_cost_warning?.threshold).toBe(12.125);
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
});

test.each(['0', '-1'])(
  'PostgreSQL rejects a non-positive planner cost threshold (%s)',
  input => {
    render(
      <SettingsHarness
        engine="postgresql"
        metric="total_cost"
        extra={{
          cost_estimate_enabled: true,
          query_cost_warning: {
            enabled: true,
            metric: 'total_cost',
            threshold: 12.5,
          },
        }}
      />,
    );
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
    const amount = screen.getByLabelText('Warning threshold (planner cost)');
    fireEvent.change(amount, { target: { value: input } });
    expect(
      screen.getByText('Enter a positive, finite warning threshold.'),
    ).toBeInTheDocument();
    expect(savedExtra().query_cost_warning).not.toHaveProperty('threshold');
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  },
);

test.each([
  null,
  { enabled: true, metric: 'bytes_processed', threshold: 10, unexpected: true },
  {
    enabled: false,
    metric: 'bytes_processed',
    threshold: 10,
    unexpected: true,
  },
  { enabled: 'invalid', metric: 'bytes_processed', threshold: 10 },
  { enabled: false, metric: 'bytes_processed', threshold: -1 },
  { enabled: true, metric: 'bytes_processed', threshold: 'invalid' },
  {
    enabled: true,
    all_users: 'true',
    metric: 'bytes_processed',
    threshold: 10,
  },
])('broken saved rules remain disableable (%j)', rule => {
  window.featureFlags[FeatureFlag.EstimateQueryCost] = false;
  render(<SettingsHarness extra={{ query_cost_warning: rule } as ExtraJson} />);
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  fireEvent.click(
    rule?.enabled === true
      ? screen.getByLabelText('Enable pre-run warnings')
      : screen.getByRole('button', { name: 'Disable saved rule' }),
  );
  expect(savedExtra().query_cost_warning?.enabled).toBe(false);
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
});

test.each([
  { metric: 'bytes_processed', threshold: 100 },
  { threshold: 'inactive', options: { mode: 'notice' } },
])(
  'disabling an unsupported rule preserves its engine settings (%j)',
  settings => {
    render(
      <SettingsHarness
        engine="sqlite"
        metric={null}
        extra={
          { query_cost_warning: { enabled: true, ...settings } } as ExtraJson
        }
      />,
    );
    expect(
      screen.getByText(/This engine does not support/),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    fireEvent.click(screen.getByLabelText('Enable pre-run warnings'));
    expect(savedExtra().query_cost_warning).toEqual({
      enabled: false,
      ...settings,
    });
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
  },
);

test.each([
  undefined,
  { enabled: false, metric: 'bytes_processed' as const, threshold: 100 },
])(
  'enabling warnings sets the metric without reusing an incompatible threshold (%j)',
  rule => {
    render(
      <SettingsHarness
        engine="postgresql"
        metric="total_cost"
        extra={{
          cost_estimate_enabled: true,
          ...(rule && { query_cost_warning: rule }),
        }}
      />,
    );
    fireEvent.click(screen.getByLabelText('Enable pre-run warnings'));
    expect(savedExtra().query_cost_warning).toEqual({
      enabled: true,
      metric: 'total_cost',
    });
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  },
);

test('message-only opt-in preserves check fields and needs no estimation or threshold', async () => {
  window.featureFlags[FeatureFlag.EstimateQueryCost] = false;
  const rule = {
    enabled: false,
    all_users: true,
    notice: 'Review this query',
    options: { mode: 'notice' },
  };
  render(
    <SettingsHarness
      metric={null}
      supported
      extra={{
        cost_estimate_enabled: false,
        query_cost_warning: rule,
        metadata_params: {},
      }}
    />,
  );
  const checkbox = screen.getByLabelText('Enable pre-run warnings');
  expect(checkbox).toBeEnabled();
  expect(checkbox).not.toBeChecked();
  expect(screen.queryByRole('spinbutton')).not.toBeInTheDocument();
  await userEvent.click(checkbox);
  expect(checkbox).toBeChecked();
  expect(savedExtra()).toEqual({
    cost_estimate_enabled: false,
    metadata_params: {},
    query_cost_warning: { ...rule, enabled: true },
  });
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
  await userEvent.click(checkbox);
  expect(checkbox).not.toBeChecked();
  expect(savedExtra()).toEqual({
    cost_estimate_enabled: false,
    metadata_params: {},
    query_cost_warning: rule,
  });
  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
});
