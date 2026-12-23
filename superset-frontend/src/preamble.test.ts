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

import type { LanguagePack } from '@apache-superset/core/translation';

const mockConfigure = jest.fn();
const mockInitFeatureFlags = jest.fn();
const mockMakeApi = jest.fn(() => jest.fn());
const mockSetupClient = jest.fn();
const mockSetupColors = jest.fn();
const mockSetupDashboardComponents = jest.fn();
const mockSetupFormatters = jest.fn();
const mockGetBootstrapData = jest.fn();
const mockApplicationRoot = jest.fn(() => '/');
const mockMakeUrl = jest.fn((url: string) => url);
const mockDayjsLocale = jest.fn();

jest.mock('@apache-superset/core/translation', () => ({
  configure: mockConfigure,
}));
jest.mock('@apache-superset/core/utils', () => ({
  logging: {
    warn: jest.fn(),
  },
}));
jest.mock('@superset-ui/core', () => ({
  initFeatureFlags: mockInitFeatureFlags,
  makeApi: mockMakeApi,
}));
jest.mock('@superset-ui/core/utils/dates', () => ({
  extendedDayjs: {
    locale: mockDayjsLocale,
  },
}));
jest.mock('./setup/setupClient', () => ({
  __esModule: true,
  default: mockSetupClient,
}));
jest.mock('./setup/setupColors', () => ({
  __esModule: true,
  default: mockSetupColors,
}));
jest.mock('./setup/setupDashboardComponents', () => ({
  __esModule: true,
  default: mockSetupDashboardComponents,
}));
jest.mock('./setup/setupFormatters', () => ({
  __esModule: true,
  default: mockSetupFormatters,
}));
jest.mock('./utils/getBootstrapData', () => ({
  __esModule: true,
  applicationRoot: mockApplicationRoot,
  default: mockGetBootstrapData,
}));
jest.mock('./utils/pathUtils', () => ({
  makeUrl: mockMakeUrl,
}));
jest.mock('./hooks/useLocale', () => ({
  toDayjsLocale: (localeCode: string) =>
    ({ zh_TW: 'zh-tw' })[localeCode] ??
    localeCode.toLowerCase().replace(/_/g, '-'),
}));

const bootstrapData = (
  locale?: string,
  featureFlags: Record<string, boolean> = {},
) => ({
  common: {
    d3_format: {},
    d3_time_format: {},
    extra_categorical_color_schemes: [],
    extra_sequential_color_schemes: [],
    feature_flags: featureFlags,
    locale,
  },
  user: {
    isActive: false,
  },
});

async function runPreamble() {
  const { default: initPreamble } = await import('./preamble');
  await initPreamble();
}

beforeEach(() => {
  jest.clearAllMocks();
  jest.resetModules();
});

test('passes bootstrap locale to setupFormatters', async () => {
  mockGetBootstrapData.mockReturnValue(bootstrapData('pt_BR'));

  await runPreamble();

  expect(mockSetupFormatters).toHaveBeenCalledWith({}, {}, 'pt_BR');
});

test('falls back to en when passing locale to setupFormatters', async () => {
  mockGetBootstrapData.mockReturnValue(bootstrapData());

  await runPreamble();

  expect(mockSetupFormatters).toHaveBeenCalledWith({}, {}, 'en');
});

// --- language pack loading semantics (issues #35330, PR #41780) -----------
// English: nothing is loaded at all. Non-English: the pack is expected to
// already be on window (set by the versioned classic <script> tag spa.html
// emits before the entry bundle), so configuration is synchronous and no
// English flash can occur. The async fetch is a fallback only, and it only
// ever requests the selected locale.

const FAKE_PACK: LanguagePack = {
  domain: 'superset',
  locale_data: {
    superset: {
      '': {
        domain: 'superset',
        lang: 'fr',
        plural_forms: 'nplurals=2; plural=(n > 1);',
      },
    },
  },
};

afterEach(() => {
  delete window.__SUPERSET_LANGUAGE_PACK__;
});

test('configures synchronously from the window pack without fetching', async () => {
  mockGetBootstrapData.mockReturnValue(bootstrapData('fr'));
  window.__SUPERSET_LANGUAGE_PACK__ = FAKE_PACK;
  const fetchSpy = jest.spyOn(global, 'fetch');

  await runPreamble();

  expect(mockConfigure).toHaveBeenCalledWith({ languagePack: FAKE_PACK });
  expect(fetchSpy).not.toHaveBeenCalled();
  expect(mockDayjsLocale).toHaveBeenCalledWith('fr');
  fetchSpy.mockRestore();
});

test('prefers an operator-supplied bootstrap pack over the window pack', async () => {
  const overridePack = { ...FAKE_PACK, domain: 'override' };
  const data = bootstrapData('fr');
  (data.common as Record<string, unknown>).language_pack = overridePack;
  mockGetBootstrapData.mockReturnValue(data);
  window.__SUPERSET_LANGUAGE_PACK__ = FAKE_PACK;

  await runPreamble();

  expect(mockConfigure).toHaveBeenCalledWith({ languagePack: overridePack });
});

test('maps zh_TW to the zh-tw dayjs locale when the pack is preloaded', async () => {
  mockGetBootstrapData.mockReturnValue(bootstrapData('zh_TW'));
  window.__SUPERSET_LANGUAGE_PACK__ = FAKE_PACK;

  await runPreamble();

  expect(mockDayjsLocale).toHaveBeenCalledWith('zh-tw');
});

test('maps zh_TW to the zh-tw dayjs locale after a successful fallback fetch', async () => {
  mockGetBootstrapData.mockReturnValue(bootstrapData('zh_TW'));
  const fetchSpy = jest.spyOn(global, 'fetch').mockResolvedValue({
    ok: true,
    json: () => Promise.resolve(FAKE_PACK),
  } as unknown as Response);

  await runPreamble();

  expect(mockDayjsLocale).toHaveBeenCalledWith('zh-tw');
  fetchSpy.mockRestore();
});

test('loads no language pack at all for English', async () => {
  mockGetBootstrapData.mockReturnValue(bootstrapData('en'));
  const fetchSpy = jest.spyOn(global, 'fetch');

  await runPreamble();

  expect(fetchSpy).not.toHaveBeenCalled();
  // The translator is configured bare (identity translations), never with
  // a pack: English pays zero payload.
  expect(mockConfigure).toHaveBeenCalledWith();
  fetchSpy.mockRestore();
});

test('initializes feature flags before the fallback language-pack fetch', async () => {
  // Regression test for #37310: plugins that call isFeatureEnabled() during
  // module import (e.g. embedded entry points, which don't await
  // initPreamble()) must see flags that are already initialized, even on
  // the non-English fallback-fetch path where an await yields control.
  const featureFlags = { EMBEDDED_SUPERSET: true };
  mockGetBootstrapData.mockReturnValue(bootstrapData('fr', featureFlags));
  const fetchSpy = jest.spyOn(global, 'fetch').mockResolvedValue({
    ok: true,
    json: () => Promise.resolve(FAKE_PACK),
  } as unknown as Response);

  await runPreamble();

  expect(mockInitFeatureFlags).toHaveBeenCalledWith(featureFlags);
  expect(fetchSpy).toHaveBeenCalledTimes(1);
  expect(mockInitFeatureFlags.mock.invocationCallOrder[0]).toBeLessThan(
    fetchSpy.mock.invocationCallOrder[0],
  );
  fetchSpy.mockRestore();
});

test('fallback fetch requests only the selected locale and blocks until configured', async () => {
  mockGetBootstrapData.mockReturnValue(bootstrapData('fr'));
  const fetchSpy = jest.spyOn(global, 'fetch').mockResolvedValue({
    ok: true,
    json: () => Promise.resolve(FAKE_PACK),
  } as unknown as Response);

  await runPreamble();

  expect(fetchSpy).toHaveBeenCalledTimes(1);
  expect(mockMakeUrl).toHaveBeenCalledWith('/language_pack/fr/');
  // configure() resolves before initPreamble() does, so nothing renders
  // untranslated even on the fallback path.
  expect(mockConfigure).toHaveBeenCalledWith({ languagePack: FAKE_PACK });
  expect(window.__SUPERSET_LANGUAGE_PACK__).toEqual(FAKE_PACK);
  fetchSpy.mockRestore();
});

const SAVED_FILTERS_OF_USER_1 = 'dashboard__native_filters__1__10';
const SAVED_FILTERS_OF_USER_2 = 'dashboard__native_filters__2__10';

const seedSavedDashboardFilters = () => {
  localStorage.clear();
  localStorage.setItem(SAVED_FILTERS_OF_USER_1, '{}');
  localStorage.setItem(SAVED_FILTERS_OF_USER_2, '{}');
  localStorage.setItem('unrelated', 'kept');
};

// --- AbortError unhandledrejection suppression -----------------------------
// Dashboard navigation cancels in-flight chart data requests via
// AbortController, which some callsites leave as an unhandled rejection.
// That gets reported by global error monitors (e.g. Sentry) as noise, so
// initPreamble installs a window-level filter for it.

test('suppresses an unhandledrejection whose reason is an AbortError', async () => {
  mockGetBootstrapData.mockReturnValue(bootstrapData());

  await runPreamble();

  const abortError = Object.assign(new Error('The user aborted a request.'), {
    name: 'AbortError',
  });
  const event = new Event('unhandledrejection', {
    cancelable: true,
  }) as PromiseRejectionEvent & { reason: unknown };
  Object.defineProperty(event, 'reason', { value: abortError });

  const wasNotCancelled = window.dispatchEvent(event);

  expect(wasNotCancelled).toBe(false);
});

test('does not suppress an unhandledrejection for a non-abort error', async () => {
  mockGetBootstrapData.mockReturnValue(bootstrapData());

  await runPreamble();

  const otherError = new Error('Something else went wrong');
  const event = new Event('unhandledrejection', {
    cancelable: true,
  }) as PromiseRejectionEvent & { reason: unknown };
  Object.defineProperty(event, 'reason', { value: otherError });

  const wasNotCancelled = window.dispatchEvent(event);

  expect(wasNotCancelled).toBe(true);
});

test("keeps only the signed-in user's saved dashboard filters", async () => {
  seedSavedDashboardFilters();
  mockGetBootstrapData.mockReturnValue({
    ...bootstrapData(),
    user: { isActive: true, userId: 1 },
  });

  await runPreamble();

  expect(localStorage.getItem(SAVED_FILTERS_OF_USER_1)).toBe('{}');
  expect(localStorage.getItem(SAVED_FILTERS_OF_USER_2)).toBeNull();
  expect(localStorage.getItem('unrelated')).toBe('kept');
});

test('clears all saved dashboard filters when nobody is signed in', async () => {
  seedSavedDashboardFilters();
  mockGetBootstrapData.mockReturnValue(bootstrapData());

  await runPreamble();

  expect(localStorage.getItem(SAVED_FILTERS_OF_USER_1)).toBeNull();
  expect(localStorage.getItem(SAVED_FILTERS_OF_USER_2)).toBeNull();
  expect(localStorage.getItem('unrelated')).toBe('kept');
});

test('leaves saved dashboard filters alone in an embedded dashboard', async () => {
  seedSavedDashboardFilters();
  mockGetBootstrapData.mockReturnValue({
    ...bootstrapData(),
    embedded: { dashboard_id: 'abc' },
  });

  await runPreamble();

  expect(localStorage.getItem(SAVED_FILTERS_OF_USER_1)).toBe('{}');
  expect(localStorage.getItem(SAVED_FILTERS_OF_USER_2)).toBe('{}');
});
