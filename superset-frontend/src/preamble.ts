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
import { configure, LanguagePack } from '@apache-superset/core/translation';
import { logging } from '@apache-superset/core/utils';
import { makeApi, initFeatureFlags } from '@superset-ui/core';
import { extendedDayjs as dayjs } from '@superset-ui/core/utils/dates';
import setupClient from './setup/setupClient';
import setupColors from './setup/setupColors';
import setupFormatters from './setup/setupFormatters';
import setupDashboardComponents from './setup/setupDashboardComponents';
import { User } from './types/bootstrapTypes';
import getBootstrapData, { applicationRoot } from './utils/getBootstrapData';
import { makeUrl } from './utils/navigationUtils';
import { toDayjsLocale } from './hooks/useLocale';
import { clearSavedDashboardFilters } from './dashboard/util/dashboardFilterPersistence';

// Import dayjs plugin types for global TypeScript support
import 'dayjs/plugin/utc';
import 'dayjs/plugin/timezone';
import 'dayjs/plugin/calendar';
import 'dayjs/plugin/relativeTime';
import 'dayjs/plugin/customParseFormat';
import 'dayjs/plugin/duration';
import 'dayjs/plugin/updateLocale';
import 'dayjs/plugin/localizedFormat';

let initPromise: Promise<void> | null = null;

const LANGUAGE_PACK_REQUEST_TIMEOUT_MS = 5000;

/**
 * Whether a rejection reason is the DOMException a fetch/XHR request rejects
 * with when its AbortController is aborted (e.g. a chart data request
 * cancelled because the viewer navigated away from a dashboard, or because a
 * newer query superseded it). This is expected, benign behavior, not an
 * application error.
 */
function isAbortError(reason: unknown): boolean {
  if (!reason || typeof reason !== 'object') {
    return false;
  }
  const { name, message } = reason as { name?: unknown; message?: unknown };
  return (
    name === 'AbortError' ||
    (typeof message === 'string' && message.includes('aborted a request'))
  );
}

/**
 * Some abort rejections slip past the explicit try/catch handling in chart
 * and dashboard data-fetching code (e.g. when a request is left unawaited
 * after being superseded, or when third-party code reads the signal without
 * handling the rejection itself). Rather than audit every callsite, suppress
 * these specific unhandled rejections globally so they don't get reported as
 * unactionable noise by error-monitoring tools (e.g. Sentry's default
 * GlobalHandlers integration, which listens on `unhandledrejection`).
 * Anything else still bubbles through untouched.
 */
function suppressAbortErrorNoise(): void {
  if (typeof window === 'undefined') {
    return;
  }
  window.addEventListener('unhandledrejection', event => {
    if (isAbortError(event.reason)) {
      event.preventDefault();
    }
  });
}

export default function initPreamble(): Promise<void> {
  if (initPromise) {
    return initPromise;
  }

  suppressAbortErrorNoise();

  initPromise = (async () => {
    configure();

    // Grab initial bootstrap data
    const bootstrapData = getBootstrapData();

    // Saved dashboard filter selections belong to the user who made them.
    // Drop any that don't belong to the signed-in user (all of them on the
    // login page), so they don't outlive a logout that skipped the menu's
    // logout handler. Embedded dashboards run as a guest on the same origin
    // and must not touch the signed-in user's selections.
    if (!bootstrapData.embedded) {
      clearSavedDashboardFilters(bootstrapData.user?.userId);
    }
    const lang = bootstrapData.common.locale || 'en';

    setupFormatters(
      bootstrapData.common.d3_format,
      bootstrapData.common.d3_time_format,
      lang,
    );

    // Setup SupersetClient early so we can fetch language pack
    setupClient({ appRoot: applicationRoot() });

    // Initialize feature flags before the first await below. Not every
    // entry point awaits initPreamble() before importing plugins (see
    // webpack.config.js's addPreamble()), and plugin modules can call
    // isFeatureEnabled() during import, which would see stale/missing
    // flags if this ran after the language-pack fetch instead. See #37310.
    initFeatureFlags(bootstrapData.common.feature_flags);

    // Load language pack before rendering.
    // Prefer the pack already on hand: either an operator-supplied
    // common.language_pack (COMMON_BOOTSTRAP_OVERRIDES_FUNC) or the
    // window global set by the versioned script tag spa.html loads
    // before this bundle. Either way, module-level `const X = t('...')`
    // calls in code-split chunks all see a configured translator. Fall
    // back to the async fetch only when neither is present (e.g. the
    // script tag failed to load, or a legacy entry that doesn't extend
    // spa.html). See issue #35330.
    if (lang !== 'en') {
      const bootstrapPack =
        (bootstrapData.common as { language_pack?: LanguagePack })
          .language_pack ??
        (typeof window !== 'undefined'
          ? window.__SUPERSET_LANGUAGE_PACK__
          : undefined);
      if (bootstrapPack) {
        configure({ languagePack: bootstrapPack });
        dayjs.locale(toDayjsLocale(lang));
      } else {
        const abortController = new AbortController();
        const timeoutId = window.setTimeout(() => {
          abortController.abort();
        }, LANGUAGE_PACK_REQUEST_TIMEOUT_MS);

        try {
          const languagePackUrl = makeUrl(`/language_pack/${lang}/`);
          const resp = await fetch(languagePackUrl, {
            signal: abortController.signal,
          });
          if (!resp.ok) {
            throw new Error(`Failed to fetch language pack: ${resp.status}`);
          }
          const json = await resp.json();
          configure({ languagePack: json as LanguagePack });
          if (typeof window !== 'undefined') {
            window.__SUPERSET_LANGUAGE_PACK__ = json as LanguagePack;
          }
          dayjs.locale(toDayjsLocale(lang));
        } catch (err) {
          logging.warn(
            'Failed to fetch language pack, falling back to default.',
            err,
          );
          configure();
          dayjs.locale('en');
        } finally {
          window.clearTimeout(timeoutId);
        }
      }
    }

    setupColors(
      bootstrapData.common.extra_categorical_color_schemes,
      bootstrapData.common.extra_sequential_color_schemes,
    );

    setupDashboardComponents();

    const getMe = makeApi<void, User>({
      method: 'GET',
      endpoint: '/api/v1/me/',
    });

    if (bootstrapData.user?.isActive) {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') {
          getMe().catch(() => {
            // SupersetClient will redirect to login on 401
          });
        }
      });
    }
  })().catch(err => {
    // Allow retry by clearing the cached promise on failure
    initPromise = null;
    throw err;
  });

  return initPromise;
}

// This module is prepended to multiple webpack entrypoints (see `webpack.config.js`).
// Kick off initialization eagerly, while still allowing entrypoints to `await` it
// before rendering when needed (e.g. the login page).
initPreamble().catch(err => {
  logging.warn('Preamble initialization failed.', err);
});
