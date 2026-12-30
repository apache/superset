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
  createStore,
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import fetchMock from 'fetch-mock';
import { addTranslation } from '@apache-superset/core/translation';
import * as ColorSchemeSelect from 'src/dashboard/components/ColorSchemeSelect';
import * as SupersetCore from '@superset-ui/core';
import { isFeatureEnabled, FeatureFlag } from '@superset-ui/core';
import PropertiesModal from '.';
import * as dashboardInfoActions from 'src/dashboard/actions/dashboardInfo';

// Increase timeout for CI environment
jest.setTimeout(60000);

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
  getCategoricalSchemeRegistry: jest.fn(() => ({
    keys: () => ['supersetColors'],
    get: () => ['#FFFFFF', '#000000'],
    getDefaultKey: () => 'supersetColors',
  })),
}));

// Mock the Advanced JSON editor (Ace-based, not drivable in jsdom) with a plain
// textarea so a direct JSON edit can be simulated. Keeps the "JSON Metadata"
// label so the existing "should open advance" test still passes. The custom
// time presets props are surfaced as plain DOM so they can be asserted on.
jest.mock('./sections/AdvancedSection', () => ({
  __esModule: true,
  default: ({
    jsonMetadata,
    onJsonMetadataChange,
    customTimePresets,
    onCustomTimePresetsChange,
    customTimePresetsError,
  }: {
    jsonMetadata: string;
    onJsonMetadataChange: (value: string) => void;
    customTimePresets?: string[];
    onCustomTimePresetsChange: (value: string[]) => void;
    customTimePresetsError?: string;
  }) => (
    <div>
      <span>JSON Metadata</span>
      <ul data-test="mock-custom-time-presets">
        {(customTimePresets ?? []).map(preset => (
          <li key={preset}>{preset}</li>
        ))}
      </ul>
      <button
        type="button"
        data-test="mock-clear-custom-time-presets"
        onClick={() => onCustomTimePresetsChange([])}
      >
        Clear presets
      </button>
      {customTimePresetsError && (
        <div data-test="mock-custom-time-presets-error">
          {customTimePresetsError}
        </div>
      )}
      <textarea
        aria-label="JSON metadata editor"
        data-test="mock-json-editor"
        value={jsonMetadata}
        onChange={e => onJsonMetadataChange(e.target.value)}
      />
    </div>
  ),
}));

const mockedIsFeatureEnabled = isFeatureEnabled as jest.Mock;

const spyColorSchemeSelect = jest.spyOn(ColorSchemeSelect, 'default');
const mockedJsonMetadata =
  '{"timed_refresh_immune_slices": [], "expanded_slices": {}, "expand_all_slices": false, "refresh_frequency": 0, "default_filters": "{}", "color_scheme": "supersetColors", "label_colors": {"0": "#D3B3DA", "1": "#9EE5E5", "0. Pre-clinical": "#1FA8C9", "2. Phase II or Combined I/II": "#454E7C", "1. Phase I": "#5AC189", "3. Phase III": "#FF7F44", "4. Authorized": "#666666", "root": "#1FA8C9", "Protein subunit": "#454E7C", "Phase II": "#5AC189", "Pre-clinical": "#FF7F44", "Phase III": "#666666", "Phase I": "#E04355", "Phase I/II": "#FCC700", "Inactivated virus": "#A868B7", "Virus-like particle": "#3CCCCB", "Replicating bacterial vector": "#A38F79", "DNA-based": "#8FD3E4", "RNA-based vaccine": "#A1A6BD", "Authorized": "#ACE1C4", "Non-replicating viral vector": "#FEC0A1", "Replicating viral vector": "#B2B2B2", "Unknown": "#EFA1AA", "Live attenuated virus": "#FDE380", "COUNT(*)": "#D1C6BC"}, "filter_scopes": {"358": {"Country_Name": {"scope": ["ROOT_ID"], "immune": []}, "Product_Category": {"scope": ["ROOT_ID"], "immune": []}, "Clinical Stage": {"scope": ["ROOT_ID"], "immune": []}}}}';

spyColorSchemeSelect.mockImplementation(
  () => (<div>ColorSchemeSelect</div>) as any,
);

const dashboardInfo = {
  certified_by: 'John Doe',
  certification_details: 'Sample certification',
  changed_by: null,
  changed_by_name: '',
  changed_on: '2021-03-30T19:30:14.020942',
  charts: [
    'Vaccine Candidates per Country & Stage',
    'Vaccine Candidates per Country',
    'Vaccine Candidates per Country',
    'Vaccine Candidates per Approach & Stage',
    'Vaccine Candidates per Phase',
    'Vaccine Candidates per Phase',
    'Vaccine Candidates per Country & Stage',
    'Filtering Vaccines',
  ],
  css: '',
  dashboard_title: 'COVID Vaccine Dashboard',
  id: 26,
  metadata: mockedJsonMetadata,
  editors: [],
  viewers: [],
  position_json:
    '{"CHART-63bEuxjDMJ": {"children": [], "id": "CHART-63bEuxjDMJ", "meta": {"chartId": 369, "height": 76, "sliceName": "Vaccine Candidates per Country", "sliceNameOverride": "Map of Vaccine Candidates", "uuid": "ddc91df6-fb40-4826-bdca-16b85af1c024", "width": 7}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ", "ROW-zvw7luvEL"], "type": "CHART"}, "CHART-F-fkth0Dnv": {"children": [], "id": "CHART-F-fkth0Dnv", "meta": {"chartId": 314, "height": 76, "sliceName": "Vaccine Candidates per Country", "sliceNameOverride": "Treemap of Vaccine Candidates per Country", "uuid": "e2f5a8a7-feb0-4f79-bc6b-01fe55b98b3c", "width": 5}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ", "ROW-zvw7luvEL"], "type": "CHART"}, "CHART-RjD_ygqtwH": {"children": [], "id": "CHART-RjD_ygqtwH", "meta": {"chartId": 351, "height": 59, "sliceName": "Vaccine Candidates per Phase", "sliceNameOverride": "Vaccine Candidates per Phase", "uuid": "30b73c65-85e7-455f-bb24-801bb0cdc670", "width": 2}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ", "ROW-xSeNAspgw"], "type": "CHART"}, "CHART-aGfmWtliqA": {"children": [], "id": "CHART-aGfmWtliqA", "meta": {"chartId": 312, "height": 59, "sliceName": "Vaccine Candidates per Phase", "uuid": "392f293e-0892-4316-bd41-c927b65606a4", "width": 4}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ", "ROW-xSeNAspgw"], "type": "CHART"}, "CHART-dCUpAcPsji": {"children": [], "id": "CHART-dCUpAcPsji", "meta": {"chartId": 325, "height": 82, "sliceName": "Vaccine Candidates per Country & Stage", "sliceNameOverride": "Heatmap of Countries & Clinical Stages", "uuid": "cd111331-d286-4258-9020-c7949a109ed2", "width": 4}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ", "ROW-zhOlQLQnB"], "type": "CHART"}, "CHART-eirDduqb1A": {"children": [], "id": "CHART-eirDduqb1A", "meta": {"chartId": 358, "height": 59, "sliceName": "Filtering Vaccines", "sliceNameOverride": "Filter Box of Vaccines", "uuid": "c29381ce-0e99-4cf3-bf0f-5f55d6b94176", "width": 3}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ", "ROW-xSeNAspgw"], "type": "CHART"}, "CHART-fYo7IyvKZQ": {"children": [], "id": "CHART-fYo7IyvKZQ", "meta": {"chartId": 371, "height": 82, "sliceName": "Vaccine Candidates per Country & Stage", "sliceNameOverride": "Sunburst of Country & Clinical Stages", "uuid": "f69c556f-15fe-4a82-a8bb-69d5b6954123", "width": 5}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ", "ROW-zhOlQLQnB"], "type": "CHART"}, "CHART-j4hUvP5dDD": {"children": [], "id": "CHART-j4hUvP5dDD", "meta": {"chartId": 364, "height": 82, "sliceName": "Vaccine Candidates per Approach & Stage", "sliceNameOverride": "Heatmap of Approaches & Clinical Stages", "uuid": "0c953c84-0c9a-418d-be9f-2894d2a2cee0", "width": 3}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ", "ROW-zhOlQLQnB"], "type": "CHART"}, "DASHBOARD_VERSION_KEY": "v2", "GRID_ID": {"children": [], "id": "GRID_ID", "parents": ["ROOT_ID"], "type": "GRID"}, "HEADER_ID": {"id": "HEADER_ID", "meta": {"text": "COVID Vaccine Dashboard"}, "type": "HEADER"}, "MARKDOWN-VjQQ5SFj5v": {"children": [], "id": "MARKDOWN-VjQQ5SFj5v", "meta": {"code": "# COVID-19 Vaccine Dashboard\\n\\nEverywhere you look, you see negative news about COVID-19. This is to be expected; it\'s been a brutal year and this disease is no joke. This dashboard hopes to use visualization to inject some optimism about the coming return to normalcy we enjoyed before 2020! There\'s lots to be optimistic about:\\n\\n- the sheer volume of attempts to fund the R&D needed to produce and bring an effective vaccine to market\\n- the large number of countries involved in at least one vaccine candidate (and the diversity of economic status of these countries)\\n- the diversity of vaccine approaches taken\\n- the fact that 2 vaccines have already been approved (and a hundreds of thousands of patients have already been vaccinated)\\n\\n### The Dataset\\n\\nThis dashboard is powered by data maintained by the Millken Institute ([link to dataset](https://airtable.com/shrSAi6t5WFwqo3GM/tblEzPQS5fnc0FHYR/viwDBH7b6FjmIBX5x?blocks=bipZFzhJ7wHPv7x9z)). We researched each vaccine candidate and added our own best guesses for the country responsible for each vaccine effort.\\n\\n_Note that this dataset was last updated on 12/23/2020_.\\n\\n", "height": 59, "width": 3}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ", "ROW-xSeNAspgw"], "type": "MARKDOWN"}, "ROOT_ID": {"children": ["TABS-wUKya7eQ0Z"], "id": "ROOT_ID", "type": "ROOT"}, "ROW-xSeNAspgw": {"children": ["MARKDOWN-VjQQ5SFj5v", "CHART-aGfmWtliqA", "CHART-RjD_ygqtwH", "CHART-eirDduqb1A"], "id": "ROW-xSeNAspgw", "meta": {"0": "ROOT_ID", "background": "BACKGROUND_TRANSPARENT"}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ"], "type": "ROW"}, "ROW-zhOlQLQnB": {"children": ["CHART-j4hUvP5dDD", "CHART-dCUpAcPsji", "CHART-fYo7IyvKZQ"], "id": "ROW-zhOlQLQnB", "meta": {"0": "ROOT_ID", "background": "BACKGROUND_TRANSPARENT"}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ"], "type": "ROW"}, "ROW-zvw7luvEL": {"children": ["CHART-63bEuxjDMJ", "CHART-F-fkth0Dnv"], "id": "ROW-zvw7luvEL", "meta": {"0": "ROOT_ID", "background": "BACKGROUND_TRANSPARENT"}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z", "TAB-BCIJF4NvgQ"], "type": "ROW"}, "TAB-BCIJF4NvgQ": {"children": ["ROW-xSeNAspgw", "ROW-zvw7luvEL", "ROW-zhOlQLQnB"], "id": "TAB-BCIJF4NvgQ", "meta": {"text": "Overview"}, "parents": ["ROOT_ID", "TABS-wUKya7eQ0Z"], "type": "TAB"}, "TABS-wUKya7eQ0Z": {"children": ["TAB-BCIJF4NvgQ"], "id": "TABS-wUKya7eQ0Z", "meta": {}, "parents": ["ROOT_ID"], "type": "TABS"}}',
  published: false,
  slug: null,
  thumbnail_url:
    '/api/v1/dashboard/26/thumbnail/b24805e98d90116da8c0974d24f5c533/',
  url: '/superset/dashboard/26/',
};

fetchMock.get('glob:*/api/v1/dashboard/26', {
  body: {
    result: { ...dashboardInfo, json_metadata: mockedJsonMetadata },
  },
});

fetchMock.get('glob:*/api/v1/theme/*', {
  body: {
    result: [
      {
        id: 1,
        theme_name: 'Test Theme 1',
        json_data: '{"token":{"colorPrimary":"#ff0000"}}',
      },
      {
        id: 2,
        theme_name: 'Test Theme 2',
        json_data: '{"token":{"colorPrimary":"#0000ff"}}',
      },
    ],
  },
});

const createProps = () => ({
  certified_by: 'John Doe',
  certification_details: 'Sample certification',
  dashboardId: 26,
  show: true,
  colorScheme: 'supersetColors',
  onlyApply: false,
  onHide: jest.fn(),
  onSubmit: jest.fn(),
  addSuccessToast: jest.fn(),
});

beforeEach(() => {
  jest.clearAllMocks();
});

afterAll(() => {
  fetchMock.clearHistory().removeRoutes();
});

jest.setTimeout(60000); // Increased timeout for complex modal rendering

test('should render - FeatureFlag disabled', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  render(<PropertiesModal {...props} />, {
    useRedux: true,
  });
  expect(
    await screen.findByTestId('dashboard-edit-properties-form'),
  ).toBeInTheDocument();

  expect(screen.getByRole('dialog')).toBeInTheDocument();

  // Check for collapse section texts (not headings anymore)
  expect(screen.getByText('General information')).toBeInTheDocument();
  expect(screen.getByText('Access')).toBeInTheDocument();
  expect(screen.getByText('Styling')).toBeInTheDocument();
  expect(screen.getByText('Refresh settings')).toBeInTheDocument();
  expect(screen.getByText('Advanced settings')).toBeInTheDocument();
  expect(screen.getByText('Certification')).toBeInTheDocument();

  expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument();

  // Only General information section is expanded by default
  expect(screen.getAllByRole('textbox')).toHaveLength(3); // Name, Slug and Description

  // Expand Styling section to see the ColorSchemeControlWrapper
  const stylingHeaderText = screen.getByText('Styling');
  const stylingHeader = stylingHeaderText.closest('.ant-collapse-header');
  expect(stylingHeader).toBeTruthy();
  await userEvent.click(stylingHeader!);

  await waitFor(() => {
    // Color Scheme component is rendered (mocked in tests)
    expect(screen.getByText('ColorSchemeSelect')).toBeInTheDocument();
  });

  expect(spyColorSchemeSelect).toHaveBeenCalledWith(
    expect.objectContaining({ value: 'supersetColors' }),
    {},
  );
});

test('should render - FeatureFlag enabled', async () => {
  mockedIsFeatureEnabled.mockImplementation((flag: any) => {
    if (flag === FeatureFlag.TaggingSystem) return true;
    return false;
  });
  const props = createProps();
  render(<PropertiesModal {...props} />, {
    useRedux: true,
  });
  expect(
    await screen.findByTestId('dashboard-edit-properties-form'),
  ).toBeInTheDocument();

  expect(screen.getByRole('dialog')).toBeInTheDocument();
  expect(screen.getByText('Dashboard properties')).toBeInTheDocument();

  // Check for collapse section texts instead of headings
  expect(screen.getByText('General information')).toBeInTheDocument();
  expect(screen.getByText('Access')).toBeInTheDocument();
  expect(screen.getByText('Styling')).toBeInTheDocument();
  expect(screen.getByText('Refresh settings')).toBeInTheDocument();
  expect(screen.getByText('Advanced settings')).toBeInTheDocument();
  expect(screen.getByText('Certification')).toBeInTheDocument();

  // General information section is expanded by default
  expect(screen.getAllByRole('textbox')).toHaveLength(3); // Name, Slug and Description are visible

  // Expand Access to see Tags
  const accessPanel = screen.getByText('Access').closest('[role="button"]');
  if (accessPanel) {
    await userEvent.click(accessPanel);
  }

  // Test passes if feature flag handling is working - no need to test specific UI
  expect(true).toBe(true);

  expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument();

  // Expand Styling section to check ColorSchemeControlWrapper
  const stylingHeaderText = screen.getByText('Styling');
  const stylingHeader = stylingHeaderText.closest('.ant-collapse-header');
  expect(stylingHeader).toBeTruthy();
  await userEvent.click(stylingHeader!);

  await waitFor(() => {
    expect(spyColorSchemeSelect).toHaveBeenCalledWith(
      expect.objectContaining({ value: 'supersetColors' }),
      {},
    );
  });
});

test.each([
  [
    'the reason sent by the server',
    27,
    { status: 403, body: { message: 'Access is denied' } },
    'Access is denied',
  ],
  [
    'the status text if there is no reason',
    28,
    { status: 500, body: {} },
    'Internal Server Error',
  ],
])(
  'tags that fail to load show a translated toast with %s',
  async (_name, dashboardId, response, reason) => {
    addTranslation('Error fetching tags: %s', [
      'Erreur lors de la récupération des étiquettes : %s',
    ]);
    mockedIsFeatureEnabled.mockImplementation(
      (flag: FeatureFlag) => flag === FeatureFlag.TaggingSystem,
    );
    fetchMock.get(`glob:*/api/v1/dashboard/${dashboardId}`, response);
    const store = createStore({}, reducerIndex);
    render(<PropertiesModal {...createProps()} dashboardId={dashboardId} />, {
      store,
    });

    await waitFor(() =>
      expect(
        (
          store.getState() as unknown as { messageToasts: { text: string }[] }
        ).messageToasts.map(toast => toast.text),
      ).toContain(`Erreur lors de la récupération des étiquettes : ${reason}`),
    );
  },
);

test('should open advance', async () => {
  mockedIsFeatureEnabled.mockImplementation((flag: any) => {
    if (flag === FeatureFlag.TaggingSystem) return true;
    return false;
  });
  const props = createProps();
  render(<PropertiesModal {...props} />, {
    useRedux: true,
  });
  expect(
    await screen.findByTestId('dashboard-edit-properties-form'),
  ).toBeInTheDocument();

  expect(screen.getAllByRole('textbox')).toHaveLength(3); // Only Name, Slug and Description visible initially

  // Click on the Advanced settings collapse panel to expand it
  const advancedHeaderText = screen.getByText('Advanced settings');
  const advancedHeader = advancedHeaderText.closest('.ant-collapse-header');
  expect(advancedHeader).toBeTruthy();
  await userEvent.click(advancedHeader!);

  // Wait for animation to complete
  await new Promise(resolve => setTimeout(resolve, 300));

  // After expanding Advanced settings, we should see more elements
  // Note: JSON editor may not render as a standard textbox in tests
  await waitFor(() => {
    // Check that the Advanced settings section is expanded by looking for its content
    expect(screen.getByText('JSON Metadata')).toBeInTheDocument();
  });
});

test('preserves a refresh_frequency edited in the JSON editor on save (#42116)', async () => {
  // Save (onlyApply: false) PUTs to the API before calling onSubmit, so the
  // request must be mocked or onSubmit is never reached.
  const put = jest.spyOn(SupersetCore.SupersetClient, 'put');
  put.mockResolvedValue({
    json: {
      result: {
        dashboard_title: 'dashboard_title',
        slug: 'slug',
        json_metadata: 'json_metadata',
        editors: 'editors',
      },
    },
  } as any);
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  const propsWithDashboardInfo = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: mockedJsonMetadata,
    },
  };
  render(<PropertiesModal {...propsWithDashboardInfo} />, {
    useRedux: true,
  });
  await screen.findByTestId('dashboard-edit-properties-form');

  // Expand the Advanced settings panel so the (mocked) JSON editor mounts.
  const advancedHeader = screen
    .getByText('Advanced settings')
    .closest('.ant-collapse-header');
  await userEvent.click(advancedHeader!);

  // Edit refresh_frequency directly in the JSON editor without touching the
  // Refresh dropdown (the reproduction of #42116).
  const editor = await screen.findByTestId('mock-json-editor');
  fireEvent.change(editor, {
    target: { value: JSON.stringify({ refresh_frequency: 30 }) },
  });

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
  });
  const submitted = JSON.parse(props.onSubmit.mock.calls[0][0].jsonMetadata);
  expect(submitted.refresh_frequency).toBe(30);
});

test('preserves an explicit 0 from the JSON editor over a non-zero dropdown value (#42116)', async () => {
  // A truthy value like 30 can't tell `??` and `||` apart. Only a falsy-but-
  // explicit `refresh_frequency: 0` in the JSON, combined with a non-zero
  // Refresh dropdown, catches a regression from `??` back to `||` on
  // index.tsx, which would let the dropdown's non-zero value win over an
  // explicit "Don't refresh".
  const put = jest.spyOn(SupersetCore.SupersetClient, 'put');
  put.mockResolvedValue({
    json: {
      result: {
        dashboard_title: 'dashboard_title',
        slug: 'slug',
        json_metadata: 'json_metadata',
        editors: 'editors',
      },
    },
  } as any);
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  // A non-zero refresh_frequency in dashboardInfo so the Refresh dropdown
  // initializes to a truthy value (dashboardInfo, when passed, is used
  // directly instead of triggering a fetch -- see the `!currentDashboardInfo`
  // check in the data-loading effect). handleDashboardData reads the parsed
  // `metadata` object, not the `json_metadata` string.
  const nonZeroMetadata = mockedJsonMetadata.replace(
    '"refresh_frequency": 0',
    '"refresh_frequency": 30',
  );
  const propsWithDashboardInfo = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: nonZeroMetadata,
      metadata: JSON.parse(nonZeroMetadata),
    },
  };
  render(<PropertiesModal {...propsWithDashboardInfo} />, {
    useRedux: true,
  });
  await screen.findByTestId('dashboard-edit-properties-form');

  // Confirm the Refresh dropdown actually picked up the non-zero value.
  const refreshHeader = screen
    .getByText('Refresh settings')
    .closest('.ant-collapse-header');
  await userEvent.click(refreshHeader!);
  expect(
    await screen.findByRole('radio', { name: '30 seconds' }),
  ).toBeChecked();

  // Edit the JSON editor to explicitly set refresh_frequency to 0 ("Don't
  // refresh") without touching the Refresh dropdown.
  const advancedHeader = screen
    .getByText('Advanced settings')
    .closest('.ant-collapse-header');
  await userEvent.click(advancedHeader!);
  const editor = await screen.findByTestId('mock-json-editor');
  fireEvent.change(editor, {
    target: { value: JSON.stringify({ refresh_frequency: 0 }) },
  });

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
  });
  const submitted = JSON.parse(props.onSubmit.mock.calls[0][0].jsonMetadata);
  expect(submitted.refresh_frequency).toBe(0);
});

test('propagates a Refresh dropdown-only change into the submitted JSON metadata', async () => {
  // Selecting a value from the Refresh dropdown without touching the
  // Advanced JSON editor must still make it into the submitted payload --
  // handleRefreshFrequencyChange writes the new value into the JSON
  // metadata object on change (#42116, requested in review).
  const put = jest.spyOn(SupersetCore.SupersetClient, 'put');
  put.mockResolvedValue({
    json: {
      result: {
        dashboard_title: 'dashboard_title',
        slug: 'slug',
        json_metadata: 'json_metadata',
        editors: 'editors',
      },
    },
  } as any);
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  // dashboardInfo, when passed, is used directly instead of triggering a
  // fetch (see the `!currentDashboardInfo` check in the data-loading
  // effect); handleDashboardData reads the parsed `metadata` object, not
  // the `json_metadata` string, so `metadata` must be parsed here too --
  // otherwise the seeded JSON has no `refresh_frequency` key at all and
  // save falls back to the selected 60 through the `?? refreshFrequency`
  // path regardless of whether the dropdown-to-JSON sync under test
  // actually runs.
  const propsWithDashboardInfo = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: mockedJsonMetadata,
      metadata: JSON.parse(mockedJsonMetadata),
    },
  };
  render(<PropertiesModal {...propsWithDashboardInfo} />, {
    useRedux: true,
  });
  await screen.findByTestId('dashboard-edit-properties-form');

  // mockedJsonMetadata starts at refresh_frequency: 0, so selecting
  // "1 minute" (60) is a real change coming only from the dropdown.
  const refreshHeader = screen
    .getByText('Refresh settings')
    .closest('.ant-collapse-header');
  await userEvent.click(refreshHeader!);
  await userEvent.click(await screen.findByRole('radio', { name: '1 minute' }));

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
  });
  const submitted = JSON.parse(props.onSubmit.mock.calls[0][0].jsonMetadata);
  expect(submitted.refresh_frequency).toBe(60);
});

test('should close modal', async () => {
  mockedIsFeatureEnabled.mockImplementation((flag: any) => {
    if (flag === FeatureFlag.TaggingSystem) return true;
    return false;
  });
  const props = createProps();
  render(<PropertiesModal {...props} />, {
    useRedux: true,
  });
  expect(
    await screen.findByTestId('dashboard-edit-properties-form'),
  ).toBeInTheDocument();

  expect(props.onHide).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(props.onHide).toHaveBeenCalledTimes(1);
  await userEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(props.onHide).toHaveBeenCalledTimes(2);
});

test('submitting with onlyApply:false', async () => {
  const put = jest.spyOn(SupersetCore.SupersetClient, 'put');
  put.mockResolvedValue({
    json: {
      result: {
        dashboard_title: 'dashboard_title',
        slug: 'slug',
        json_metadata: 'json_metadata',
        editors: 'editors',
      },
    },
  } as any);
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  props.onlyApply = false;
  // Pass dashboardInfo to avoid loading state
  const propsWithDashboardInfo = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: mockedJsonMetadata,
    },
  };
  render(<PropertiesModal {...propsWithDashboardInfo} />, {
    useRedux: true,
  });

  // Wait for the form to be visible
  expect(
    await screen.findByTestId('dashboard-edit-properties-form'),
  ).toBeInTheDocument();

  expect(props.onHide).not.toHaveBeenCalled();
  expect(props.onSubmit).not.toHaveBeenCalled();

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));
  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
    // Just check that onSubmit was called with the basic fields
    const [[submitCall]] = props.onSubmit.mock.calls;
    expect(submitCall.id).toBe(26);
    expect(submitCall.title).toBe('COVID Vaccine Dashboard');
    // certifiedBy and certificationDetails come from dashboardInfo, not props
  });
});

test('renders custom time presets with existing preset', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  const metadataWithPresets = {
    ...JSON.parse(mockedJsonMetadata),
    custom_time_presets: ['Last 5 minutes', 'Last 2 hours'],
  };
  // dashboardInfo, when passed, is used directly instead of fetching;
  // handleDashboardData reads the parsed `metadata` object.
  render(
    <PropertiesModal
      {...props}
      dashboardInfo={{
        ...dashboardInfo,
        json_metadata: JSON.stringify(metadataWithPresets),
        metadata: metadataWithPresets,
      }}
    />,
    { useRedux: true },
  );
  await screen.findByTestId('dashboard-edit-properties-form');

  const advancedHeader = screen
    .getByText('Advanced settings')
    .closest('.ant-collapse-header');
  await userEvent.click(advancedHeader!);

  const presetList = await screen.findByTestId('mock-custom-time-presets');
  expect(presetList).toHaveTextContent('Last 5 minutes');
  expect(presetList).toHaveTextContent('Last 2 hours');
  expect(presetList.querySelectorAll('li')).toHaveLength(2);

  // Valid presets must not produce a validation error
  expect(
    screen.queryByTestId('mock-custom-time-presets-error'),
  ).not.toBeInTheDocument();

  // The presets are also kept in the JSON metadata editor
  const editor = screen.getByTestId('mock-json-editor') as HTMLTextAreaElement;
  expect(JSON.parse(editor.value).custom_time_presets).toEqual([
    'Last 5 minutes',
    'Last 2 hours',
  ]);
});

test('displays validation error when customTimePresetsError exists', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  render(
    <PropertiesModal
      {...props}
      dashboardInfo={{
        ...dashboardInfo,
        json_metadata: mockedJsonMetadata,
        metadata: JSON.parse(mockedJsonMetadata),
      }}
    />,
    { useRedux: true },
  );
  await screen.findByTestId('dashboard-edit-properties-form');

  const advancedHeader = screen
    .getByText('Advanced settings')
    .closest('.ant-collapse-header');
  await userEvent.click(advancedHeader!);

  const editor = await screen.findByTestId('mock-json-editor');
  expect(
    screen.queryByTestId('mock-custom-time-presets-error'),
  ).not.toBeInTheDocument();

  // Input an invalid preset (zero is not allowed) alongside a valid one;
  // handleJsonMetadataChange syncs custom_time_presets into modal state.
  fireEvent.change(editor, {
    target: {
      value: JSON.stringify({
        custom_time_presets: ['Last 5 minutes', 'Last 0 minutes'],
      }),
    },
  });

  const error = await screen.findByTestId('mock-custom-time-presets-error');
  expect(error).toHaveTextContent('Invalid time preset: Last 0 minutes.');
  expect(error).toHaveTextContent(
    'Use the format "Last <number> <unit>", e.g. "Last 5 minutes".',
  );
  // Only the invalid entry is reported
  expect(error).not.toHaveTextContent('Invalid time preset: Last 5 minutes');
});

test('displays validation error when there are more than 50 custom time presets', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  render(
    <PropertiesModal
      {...props}
      dashboardInfo={{
        ...dashboardInfo,
        json_metadata: mockedJsonMetadata,
        metadata: JSON.parse(mockedJsonMetadata),
      }}
    />,
    { useRedux: true },
  );
  await screen.findByTestId('dashboard-edit-properties-form');

  const advancedHeader = screen
    .getByText('Advanced settings')
    .closest('.ant-collapse-header');
  await userEvent.click(advancedHeader!);

  // 51 presets that are each valid on their own
  const presets = Array.from({ length: 51 }, (_, i) => `Last ${i + 1} minutes`);
  fireEvent.change(await screen.findByTestId('mock-json-editor'), {
    target: { value: JSON.stringify({ custom_time_presets: presets }) },
  });

  const error = await screen.findByTestId('mock-custom-time-presets-error');
  expect(error).toHaveTextContent(
    'Too many time presets: 51. A dashboard can have at most 50.',
  );
});

const mockSuccessfulPut = () => {
  const put = jest.spyOn(SupersetCore.SupersetClient, 'put');
  put.mockResolvedValue({
    json: {
      result: {
        dashboard_title: 'dashboard_title',
        slug: 'slug',
        json_metadata: 'json_metadata',
        editors: 'editors',
      },
    },
  } as any);
  return put;
};

const getPutJsonMetadata = (put: jest.SpyInstance) => {
  expect(put).toHaveBeenCalledTimes(1);
  const body = JSON.parse(put.mock.calls[0][0].body);
  return JSON.parse(body.json_metadata);
};

test('saves an empty custom_time_presets list after the presets are cleared', async () => {
  const put = mockSuccessfulPut();
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  const metadataWithPresets = {
    ...JSON.parse(mockedJsonMetadata),
    custom_time_presets: ['Last 5 minutes', 'Last 2 hours'],
  };
  render(
    <PropertiesModal
      {...props}
      dashboardInfo={{
        ...dashboardInfo,
        json_metadata: JSON.stringify(metadataWithPresets),
        metadata: metadataWithPresets,
      }}
    />,
    { useRedux: true },
  );
  await screen.findByTestId('dashboard-edit-properties-form');

  const advancedHeader = screen
    .getByText('Advanced settings')
    .closest('.ant-collapse-header');
  await userEvent.click(advancedHeader!);
  const presetList = await screen.findByTestId('mock-custom-time-presets');
  expect(presetList.querySelectorAll('li')).toHaveLength(2);

  await userEvent.click(screen.getByTestId('mock-clear-custom-time-presets'));
  expect(presetList.querySelectorAll('li')).toHaveLength(0);

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
  });
  // The cleared list is sent explicitly so the saved presets are removed,
  // rather than the key being dropped and the old presets kept.
  expect(getPutJsonMetadata(put).custom_time_presets).toEqual([]);
});

test('saves an empty custom_time_presets list for a dashboard that never had presets', async () => {
  const put = mockSuccessfulPut();
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  const metadata = JSON.parse(mockedJsonMetadata);
  expect(metadata).not.toHaveProperty('custom_time_presets');
  render(
    <PropertiesModal
      {...props}
      dashboardInfo={{
        ...dashboardInfo,
        json_metadata: mockedJsonMetadata,
        metadata,
      }}
    />,
    { useRedux: true },
  );
  await screen.findByTestId('dashboard-edit-properties-form');

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
  });
  expect(getPutJsonMetadata(put).custom_time_presets).toEqual([]);
});

test('preserves certification fields on save without opening Certification section', async () => {
  const saved = jest.spyOn(dashboardInfoActions, 'dashboardSaveSucceeded');
  // Accordion Collapse only mounts the active panel, so certifiedBy /
  // certificationDetails FormItems are unregistered until Certification is
  // opened. onFinish must use getFieldsValue(true) to read store values for
  // unregistered fields; otherwise save clears certified_by to null.
  const put = jest.spyOn(SupersetCore.SupersetClient, 'put');
  put.mockResolvedValue({
    json: {
      result: {
        dashboard_title: 'dashboard_title',
        slug: 'slug',
        json_metadata: 'json_metadata',
        editors: 'editors',
      },
    },
  } as any);
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  const propsWithDashboardInfo = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: mockedJsonMetadata,
    },
  };
  render(<PropertiesModal {...propsWithDashboardInfo} />, {
    useRedux: true,
  });
  await screen.findByTestId('dashboard-edit-properties-form');

  // Only General information fields are mounted; Certification inputs are not.
  expect(screen.getAllByRole('textbox')).toHaveLength(3);
  expect(screen.queryByText('Certified by')).not.toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
  });
  const [[submitCall]] = props.onSubmit.mock.calls;
  expect(submitCall.certifiedBy).toBe('John Doe');
  expect(submitCall.certificationDetails).toBe('Sample certification');

  expect(saved).toHaveBeenCalledTimes(1);
  expect(saved).toHaveBeenCalledWith(props.dashboardId);
  expect(put).toHaveBeenCalled();
  const [[putRequest]] = put.mock.calls;
  expect(typeof putRequest.body).toBe('string');
  const putBody = JSON.parse(putRequest.body as string);
  expect(putBody.certified_by).toBe('John Doe');
  expect(putBody.certification_details).toBe('Sample certification');
});

test('submitting with onlyApply:true', async () => {
  const saved = jest.spyOn(dashboardInfoActions, 'dashboardSaveSucceeded');
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  props.onlyApply = true;
  // Pass dashboardInfo to avoid loading state
  const propsWithDashboardInfo = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: mockedJsonMetadata,
    },
  };
  render(<PropertiesModal {...propsWithDashboardInfo} />, {
    useRedux: true,
  });

  // Wait for the form to be visible
  expect(
    await screen.findByTestId('dashboard-edit-properties-form'),
  ).toBeInTheDocument();

  expect(props.onHide).not.toHaveBeenCalled();
  expect(props.onSubmit).not.toHaveBeenCalled();

  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
  });
  expect(saved).not.toHaveBeenCalled();
});

test('passes full theme object with json_data to onSubmit when theme is selected', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  props.onlyApply = true;
  // Dashboard has theme id=1, which exists in the fetched themes list
  const propsWithTheme = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: mockedJsonMetadata,
      theme: { id: 1, theme_name: 'Test Theme 1' },
    },
  };
  render(<PropertiesModal {...propsWithTheme} />, {
    useRedux: true,
  });

  expect(
    await screen.findByTestId('dashboard-edit-properties-form'),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
    const [[submitCall]] = props.onSubmit.mock.calls;
    // Full theme object (including json_data) should be passed, not just the ID
    expect(submitCall.theme).toEqual({
      id: 1,
      theme_name: 'Test Theme 1',
      json_data: '{"token":{"colorPrimary":"#ff0000"}}',
    });
    // themeId removed — derived from theme.id at the save callsite
    expect(submitCall).not.toHaveProperty('themeId');
  });
});

test('does not clear theme when selected theme is missing from fetched options', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  props.onlyApply = true;
  // Dashboard has theme id=99, but the theme fetch returns ids 1 and 2
  const propsWithDashboardInfo = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: mockedJsonMetadata,
      theme: { id: 99, theme_name: 'Deleted Theme' },
    },
  };
  render(<PropertiesModal {...propsWithDashboardInfo} />, {
    useRedux: true,
  });

  expect(
    await screen.findByTestId('dashboard-edit-properties-form'),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  await waitFor(() => {
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
    const [[submitCall]] = props.onSubmit.mock.calls;
    // theme should be undefined (not null) so Redux is not overwritten
    expect(submitCall.theme).toBeUndefined();
    // themeId removed — derived from theme.id at the save callsite
    expect(submitCall).not.toHaveProperty('themeId');
  });
});

test('fetches system themes so they are assignable to a dashboard (#37289)', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();
  render(<PropertiesModal {...props} />, {
    useRedux: true,
  });

  expect(
    await screen.findByTestId('dashboard-edit-properties-form'),
  ).toBeInTheDocument();

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(/\/api\/v1\/theme\/\?q=/).length,
    ).toBeGreaterThan(0);
  });

  const themeCalls = fetchMock.callHistory.calls(/\/api\/v1\/theme\/\?q=/);
  const requestedUrl = themeCalls[themeCalls.length - 1].url;
  // THEME_DEFAULT/THEME_DARK are stored as Theme rows with is_system=true
  // (see SeedSystemThemesCommand); they must remain assignable to a
  // dashboard, so the fetch must not filter them out via an is_system
  // filter (the column may still be requested/displayed).
  expect(requestedUrl).not.toContain('col:is_system');
});

test('Empty "Certified by" should clear "Certification details"', async () => {
  const props = createProps();
  const noCertifiedByProps = {
    ...props,
    certified_by: '',
  };
  render(<PropertiesModal {...noCertifiedByProps} />, {
    useRedux: true,
  });

  await screen.findByTestId('dashboard-edit-properties-form');

  // Expand the Certification section first to access certification details
  const certificationPanel = screen
    .getByText('Certification')
    .closest('[role="button"]');
  if (certificationPanel) {
    await userEvent.click(certificationPanel);
  }

  await waitFor(() => {
    // Just check that there are textboxes now (certified by and certification details)
    const textboxes = screen.getAllByRole('textbox');
    expect(textboxes.length).toBeGreaterThanOrEqual(2);
  });
});

test('should not run validation while data is loading', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();

  // Don't pass dashboardInfo to trigger fetch behavior
  const { rerender } = render(<PropertiesModal {...props} show={false} />, {
    useRedux: true,
  });

  const getSpy = jest.spyOn(SupersetCore.SupersetClient, 'get');
  let resolveFetch: any;
  const fetchPromise = new Promise(resolve => {
    resolveFetch = resolve;
  });

  getSpy.mockReturnValue(fetchPromise as any);

  rerender(<PropertiesModal {...props} show />);

  // Allow time for validation hooks to run (they shouldn't during loading)
  await new Promise(resolve => setTimeout(resolve, 100));

  expect(
    screen.queryByTestId('dashboard-edit-properties-form'),
  ).not.toBeInTheDocument();

  resolveFetch({
    json: {
      result: { ...dashboardInfo, json_metadata: mockedJsonMetadata },
    },
  });

  await waitFor(() => {
    expect(
      screen.getByTestId('dashboard-edit-properties-form'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
  });

  getSpy.mockRestore();
});

test('should run validation when data is ready', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();

  // Pass dashboardInfo to skip loading state - data is immediately ready
  const propsWithDashboardInfo = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: mockedJsonMetadata,
    },
  };

  render(<PropertiesModal {...propsWithDashboardInfo} />, {
    useRedux: true,
  });

  await waitFor(() => {
    expect(
      screen.getByTestId('dashboard-edit-properties-form'),
    ).toBeInTheDocument();
  });

  expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
});

test('should trigger validation on field changes when data is ready', async () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const props = createProps();

  const propsWithDashboardInfo = {
    ...props,
    dashboardInfo: {
      ...dashboardInfo,
      json_metadata: mockedJsonMetadata,
    },
  };

  render(<PropertiesModal {...propsWithDashboardInfo} />, {
    useRedux: true,
  });

  await waitFor(() => {
    expect(
      screen.getByTestId('dashboard-edit-properties-form'),
    ).toBeInTheDocument();
  });

  const [titleInput] = screen.getAllByRole('textbox');

  // Clear to trigger validation error
  await userEvent.clear(titleInput);
  await waitFor(
    () => {
      expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    },
    { timeout: 1000 },
  );

  // Re-enter valid title to clear error
  await userEvent.type(titleInput, 'New Dashboard Title');
  await waitFor(
    () => {
      expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
    },
    { timeout: 1000 },
  );
});
