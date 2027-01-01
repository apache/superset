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
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import fetchMock from 'fetch-mock';
import {
  isFeatureEnabled,
  FeatureFlag,
  createDurationFormatter,
  getNumberFormatterRegistry,
} from '@superset-ui/core';
import PropertiesModal, { PropertiesModalProps } from '.';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const createProps = () =>
  ({
    slice: {
      cache_timeout: null,
      certified_by: 'John Doe',
      certification_details: 'Sample certification',
      description: null,
      slice_id: 318,
      slice_name: 'Age distribution of respondents',
      is_managed_externally: false,
    },
    show: true,
    onHide: jest.fn(),
    onSave: jest.fn(),
    addSuccessToast: jest.fn(),
    addDangerToast: jest.fn(),
  }) as PropertiesModalProps;

fetchMock.get('glob:*/api/v1/chart/318*', {
  body: {
    description_columns: {},
    id: 318,
    label_columns: {
      'tags.id': 'Tags Id',
      'tags.name': 'Tags Name',
      'tags.type': 'Tags Type',
      'editors.id': 'Editors Id',
      'editors.label': 'Editors Label',
      'editors.type': 'Editors Type',
    },
    result: {
      editors: [
        {
          id: 1,
          label: 'Superset Admin',
          type: 1,
        },
      ],
      viewers: [],
      tags: [
        {
          id: 1,
          name: 'type:chart',
          type: 2,
        },
        {
          id: 2,
          name: 'editor:1',
          type: 3,
        },
        {
          id: 3,
          name: 'my test tag',
          type: 1,
        },
      ],
      show_title: 'Show Slice',
      certification_details: 'Test certification details',
      certified_by: 'Test certified by',
      description: 'Test description',
      cache_timeout: 1000,
      slice_name: 'Test chart new name',
    },
    show_columns: [
      'tags.id',
      'tags.name',
      'tags.type',
      'editors.id',
      'editors.label',
      'editors.type',
    ],
    show_title: 'Show Slice',
  },
});

fetchMock.put('glob:*/api/v1/chart/318', {
  body: {
    id: 318,
    result: {
      cache_timeout: null,
      certified_by: 'John Doe',
      certification_details: 'Sample certification',
      description: null,
      slice_name: 'Age distribution of respondents',
    },
  },
  sendAsJson: true,
});

afterAll(() => {
  fetchMock.clearHistory().removeRoutes();
});

const renderModal = (props: PropertiesModalProps) =>
  render(<PropertiesModal {...props} />, { useRedux: true });

test('Should render null when show:false', async () => {
  const props = createProps();
  props.show = false;
  renderModal(props);

  await waitFor(() => {
    expect(
      screen.queryByRole('dialog', { name: 'Chart properties' }),
    ).not.toBeInTheDocument();
  });
});

test('Should render when show:true', async () => {
  const props = createProps();
  renderModal(props);

  await waitFor(
    () => {
      const modal = screen.getByRole('dialog');
      expect(modal).toBeInTheDocument();
      expect(modal).toHaveTextContent('Chart properties');
      expect(modal).not.toHaveClass('ant-zoom-appear');
    },
    { timeout: 3000 },
  );
});

test('Should have modal header', async () => {
  const props = createProps();
  renderModal(props);

  await waitFor(() => {
    expect(screen.getByText('Chart properties')).toBeVisible();
    expect(screen.getByTestId('close-modal-btn')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Close' })).toBeVisible();
  });
});

test('"Close" button should call "onHide"', async () => {
  const props = createProps();
  renderModal(props);

  await waitFor(() => {
    expect(props.onHide).toHaveBeenCalledTimes(0);
  });

  await userEvent.click(screen.getByRole('button', { name: 'Close' }));

  await waitFor(() => {
    expect(props.onHide).toHaveBeenCalledTimes(1);
    expect(props.onSave).toHaveBeenCalledTimes(0);
  });
});

test('Should render all elements inside modal', async () => {
  const props = createProps();
  renderModal(props);

  await waitFor(
    () => {
      // Check we have the modal
      expect(screen.getByRole('dialog')).toBeInTheDocument();

      // Check for collapse sections instead of expecting all textboxes to be visible
      expect(screen.getByText('General settings')).toBeInTheDocument();
      expect(screen.getByText('Configuration')).toBeInTheDocument();
      expect(screen.getByText('Advanced')).toBeInTheDocument();

      // Only General settings is expanded by default
      // Check for visible labels and fields in the expanded section
      expect(screen.getByText('Name')).toBeInTheDocument();
      expect(screen.getByText('Description')).toBeInTheDocument();
      expect(screen.getByText('Editors')).toBeInTheDocument();

      // Check that we have the expected number of textboxes visible
      const textboxes = screen.getAllByRole('textbox');
      expect(textboxes.length).toBeGreaterThanOrEqual(2); // At least Name and Description

      // Editors combobox should be visible
      expect(screen.getAllByRole('combobox').length).toBeGreaterThanOrEqual(1);
    },
    { timeout: 10000 },
  );
});

test('Should have modal footer', async () => {
  const props = createProps();
  renderModal(props);

  await waitFor(() => {
    expect(screen.getByText('Cancel')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeVisible();

    expect(screen.getByText('Save')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Save' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
  });
});

test('"Cancel" button should call "onHide"', async () => {
  const props = createProps();
  renderModal(props);

  await waitFor(() => {
    expect(props.onHide).toHaveBeenCalledTimes(0);
  });

  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));

  await waitFor(() => {
    expect(props.onHide).toHaveBeenCalledTimes(1);
    expect(props.onSave).toHaveBeenCalledTimes(0);
  });
});

test('"Save" button should call "onSave" and "onHide"', async () => {
  const props = createProps();
  renderModal(props);
  await waitFor(() => {
    expect(props.onSave).toHaveBeenCalledTimes(0);
    expect(props.onHide).toHaveBeenCalledTimes(0);

    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
  });
  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSave).toHaveBeenCalledTimes(1);
    expect(props.onHide).toHaveBeenCalledTimes(1);
  });
});

test('Empty "Certified by" should clear "Certification details"', async () => {
  const props = createProps();
  const noCertifiedByProps = {
    ...props,
    slice: {
      ...props.slice,
      certified_by: '',
    },
  };
  renderModal(noCertifiedByProps);

  // Expand the Advanced section first to access certification details
  const advancedPanel = screen.getByText('Advanced').closest('[role="tab"]');
  if (advancedPanel) {
    await userEvent.click(advancedPanel);
  }

  await waitFor(() => {
    expect(
      screen.getByRole('textbox', { name: 'Certification details' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('textbox', { name: 'Certification details' }),
    ).toHaveValue('');
  });
});

test('"Name" should not be empty', async () => {
  const props = createProps();
  renderModal(props);

  const name = screen.getByRole('textbox', { name: 'Name' });

  await userEvent.clear(name);

  expect(name).toHaveValue('');

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSave).toHaveBeenCalledTimes(0);
  });
});

test('"Name" should not be empty when saved', async () => {
  const props = createProps();
  renderModal(props);

  const name = screen.getByRole('textbox', { name: 'Name' });

  await userEvent.clear(name);
  await userEvent.type(name, 'Test chart new name');

  expect(name).toHaveValue('Test chart new name');

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSave).toHaveBeenCalledTimes(1);
    expect(props.onSave).toHaveBeenCalledWith(
      expect.objectContaining({ slice_name: 'Test chart new name' }),
    );
  });
});

test('"Cache timeout" should not be empty when saved', async () => {
  const props = createProps();
  renderModal(props);

  // Expand the Configuration section first to access cache timeout
  const configPanel = screen.getByText('Configuration').closest('[role="tab"]');
  if (configPanel) {
    await userEvent.click(configPanel);
  }

  const cacheTimeout = await screen.findByRole('textbox', {
    name: 'Cache timeout',
  });
  await userEvent.clear(cacheTimeout);
  await userEvent.type(cacheTimeout, '1000');
  expect(cacheTimeout).toHaveValue('1000');

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSave).toHaveBeenCalledTimes(1);
    expect(props.onSave).toHaveBeenCalledWith(
      expect.objectContaining({ cache_timeout: 1000 }),
    );
  });
});

test('"Description" should not be empty when saved', async () => {
  const props = createProps();
  renderModal(props);

  // Wait for modal to be ready
  await waitFor(() => {
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  // Find the description textarea (it's the second textbox, as Name is the first)
  const textboxes = screen.getAllByRole('textbox');
  const [, description] = textboxes; // Description is the textarea

  await userEvent.clear(description);
  await userEvent.type(description, 'Test description');

  expect(description).toHaveValue('Test description');

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSave).toHaveBeenCalledTimes(1);
    expect(props.onSave).toHaveBeenCalledWith(
      expect.objectContaining({ description: 'Test description' }),
    );
  });
});

test('"Certified by" should not be empty when saved', async () => {
  const props = createProps();
  renderModal(props);

  // Expand the Advanced section first to access certified by
  const advancedPanel = screen.getByText('Advanced').closest('[role="tab"]');
  if (advancedPanel) {
    await userEvent.click(advancedPanel);
  }

  const certifiedBy = await screen.findByRole('textbox', {
    name: 'Certified by',
  });
  await userEvent.clear(certifiedBy);
  await userEvent.type(certifiedBy, 'Test certified by');
  expect(certifiedBy).toHaveValue('Test certified by');

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSave).toHaveBeenCalledTimes(1);
    expect(props.onSave).toHaveBeenCalledWith(
      expect.objectContaining({ certified_by: 'Test certified by' }),
    );
  });
});

test('"Certification details" should not be empty when saved', async () => {
  const props = createProps();
  renderModal(props);

  // Expand the Advanced section first to access certification details
  const advancedPanel = screen.getByText('Advanced').closest('[role="tab"]');
  if (advancedPanel) {
    await userEvent.click(advancedPanel);
  }

  const certificationDetails = await screen.findByRole('textbox', {
    name: 'Certification details',
  });
  await userEvent.clear(certificationDetails);
  await userEvent.type(certificationDetails, 'Test certification details');
  expect(certificationDetails).toHaveValue('Test certification details');

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSave).toHaveBeenCalledTimes(1);
    expect(props.onSave).toHaveBeenCalledWith(
      expect.objectContaining({
        certification_details: 'Test certification details',
      }),
    );
  });
});

test('Should display only custom tags when tagging system is enabled', async () => {
  const mockIsFeatureEnabled = isFeatureEnabled as jest.MockedFunction<
    typeof isFeatureEnabled
  >;
  mockIsFeatureEnabled.mockImplementation(
    flag => flag === FeatureFlag.TaggingSystem,
  );

  const props = createProps();
  renderModal(props);

  expect(await screen.findByText('Tags')).toBeInTheDocument();
  expect(
    await screen.findByRole('combobox', { name: 'Tags' }),
  ).toBeInTheDocument();

  expect(await screen.findByText('my test tag')).toBeInTheDocument();
  expect(screen.queryByText('type:chart')).not.toBeInTheDocument();
  expect(screen.queryByText('editor:1')).not.toBeInTheDocument();

  mockIsFeatureEnabled.mockRestore();
});

test('Should show Viewers picker when ENABLE_VIEWERS is on', async () => {
  const mockIsFeatureEnabled = isFeatureEnabled as jest.MockedFunction<
    typeof isFeatureEnabled
  >;
  mockIsFeatureEnabled.mockImplementation(
    flag => flag === FeatureFlag.EnableViewers,
  );

  const props = createProps();
  renderModal(props);

  await waitFor(() => {
    expect(screen.getByText('Viewers')).toBeInTheDocument();
    expect(
      screen.getByRole('combobox', { name: 'Viewers' }),
    ).toBeInTheDocument();
  });

  mockIsFeatureEnabled.mockRestore();
});

// setupFormatters registers this for the app
getNumberFormatterRegistry().registerValue(
  'DURATION_SUB',
  createDurationFormatter({ locale: 'en', formatSubMilliseconds: true }),
);

const openConfiguration = async () => {
  await userEvent.click(
    await screen.findByRole('tab', { name: /^Configuration/ }),
  );
};

const cacheUsageUrl = (sliceId: number) =>
  `glob:*/api/v1/chart/${sliceId}/cache_usage/`;

const renderCacheUsageModal = async (
  sliceId: number,
  usage: object | number,
) => {
  fetchMock.get(cacheUsageUrl(sliceId), usage, {
    name: `cache-usage-${sliceId}`,
  });
  fetchMock.get(`glob:*/api/v1/chart/${sliceId}?*`, {
    result: { editors: [] },
  });
  const props = createProps();
  props.slice = { ...props.slice, slice_id: sliceId };
  renderModal(props);
  await openConfiguration();
  await screen.findByRole('textbox', { name: 'Cache timeout' });
};

const showUsage = () =>
  userEvent.click(
    screen.getByRole('button', { name: 'Show last 7 days usage' }),
  );

const usage = {
  result: {
    loads: 120,
    cache_hits: 102,
    cache_misses: 18,
    hit_rate: 0.85,
    median_query_ms: 1200,
    p90_query_ms: 5100,
    sampled: false,
  },
};

test('Should not request cache usage when the modal opens', async () => {
  await renderCacheUsageModal(319, usage);

  expect(
    screen.getByRole('button', { name: 'Show last 7 days usage' }),
  ).toBeInTheDocument();
  expect(screen.getByRole('status')).toHaveTextContent(/^$/);
  expect(fetchMock.callHistory.called(cacheUsageUrl(319))).toBe(false);
});

test('Should show recent cache usage when the link is clicked', async () => {
  await renderCacheUsageModal(320, usage);
  await showUsage();

  // each sentence is its own translated string, on its own line
  expect(
    await screen.findByText('Last 7 days: 120 loads, 85% from cache.'),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      'Queries that missed the cache took 1s 200ms median, 5s 100ms p90.',
    ),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(cacheUsageUrl(320))).toHaveLength(1);
  // the link stays, so focus is kept and the numbers can be refreshed
  expect(
    screen.getByRole('button', { name: 'Show last 7 days usage' }),
  ).toBeInTheDocument();
});

test('Should omit query times and say when the logs were sampled', async () => {
  await renderCacheUsageModal(323, {
    result: {
      ...usage.result,
      loads: 1,
      cache_hits: 0,
      cache_misses: 1,
      hit_rate: 0,
      median_query_ms: null,
      p90_query_ms: null,
      sampled: true,
    },
  });
  await showUsage();

  expect(
    await screen.findByText('Last 7 days: 1 load, 0% from cache.'),
  ).toBeInTheDocument();
  expect(
    screen.getByText('Based on the latest 10,000 requests only.'),
  ).toBeInTheDocument();
  expect(screen.queryByText(/^Queries that missed/)).not.toBeInTheDocument();
});

test('Should show a fallback when there were no loads', async () => {
  await renderCacheUsageModal(321, {
    result: {
      loads: 0,
      cache_hits: 0,
      cache_misses: 0,
      hit_rate: null,
      median_query_ms: null,
      p90_query_ms: null,
      sampled: false,
    },
  });
  await showUsage();

  expect(
    await screen.findByText('No chart loads in the last 7 days'),
  ).toBeInTheDocument();
});

test('Should show the reason the server gives when there is no usage data', async () => {
  await renderCacheUsageModal(324, {
    result: null,
    message: 'Event logging to the database is disabled',
  });
  await showUsage();

  expect(
    await screen.findByText('Event logging to the database is disabled'),
  ).toBeInTheDocument();
});

test('Should fall back to a generic text when the server gives no reason', async () => {
  await renderCacheUsageModal(325, { result: null });
  await showUsage();

  expect(
    await screen.findByText('Usage data is not available'),
  ).toBeInTheDocument();
});

test('Should not send a second request while one is in flight', async () => {
  await renderCacheUsageModal(326, usage);
  // hold the response back, or it can land between the two clicks
  fetchMock.removeRoute('cache-usage-326');
  fetchMock.get(cacheUsageUrl(326), usage, { delay: 500 });
  const link = screen.getByRole('button', { name: 'Show last 7 days usage' });
  // two clicks before the first response can arrive
  await userEvent.dblClick(link);

  expect(
    await screen.findByText('Last 7 days: 120 loads, 85% from cache.'),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(cacheUsageUrl(326))).toHaveLength(1);
});

test('Should show the error and allow a retry when the request fails', async () => {
  await renderCacheUsageModal(322, {
    status: 403,
    body: { message: 'Forbidden' },
  });
  await showUsage();

  expect(
    await screen.findByText('Could not load usage data: Forbidden'),
  ).toBeInTheDocument();

  fetchMock.removeRoute('cache-usage-322');
  fetchMock.get(cacheUsageUrl(322), usage);
  await showUsage();

  expect(
    await screen.findByText(/^Last 7 days: 120 loads/),
  ).toBeInTheDocument();
});

test('Should not offer cache usage for an unsaved chart', async () => {
  await renderCacheUsageModal(0, usage);

  expect(
    screen.queryByRole('button', { name: 'Show last 7 days usage' }),
  ).not.toBeInTheDocument();
});
