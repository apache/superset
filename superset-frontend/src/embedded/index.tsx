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
import 'src/public-path';

import { Suspense, useEffect } from 'react';
import { lazyWithRetry } from 'src/utils/lazyWithRetry';
import { createRoot, type Root } from 'react-dom/client';
import { BrowserRouter as Router, Route } from 'react-router-dom';
import { Global } from '@emotion/react';
import { t } from '@apache-superset/core/translation';
import { makeApi } from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import {
  type SupersetThemeConfig,
  ThemeMode,
  css,
} from '@apache-superset/core/theme';
import Switchboard from '@superset-ui/switchboard';
import getBootstrapData, { applicationRoot } from 'src/utils/getBootstrapData';
import initPreamble from 'src/preamble';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import setupClient from 'src/setup/setupClient';
import { connectRealtime } from 'src/middleware/realtime';
import { useUiConfig } from 'src/components/UiConfigContext';
import { store, USER_LOADED } from 'src/views/store';
import { useDataMaskStore } from 'src/dataMask/useDataMaskStore';
import {
  useDashboardInfoStore,
  useDashboardLayoutStore,
  useDashboardStateStore,
  useNativeFiltersStore,
} from 'src/dashboard/stores';
import { Loading } from '@superset-ui/core/components';
import { ErrorBoundary } from 'src/components';
import { addDangerToast } from 'src/components/MessageToasts/actions';
import ToastContainer from 'src/components/MessageToasts/ToastContainer';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import { URL_PARAMS } from 'src/constants';
import { getUrlParam } from 'src/utils/urlUtils';
import {
  EmbeddedContextProviders,
  getThemeController,
} from './EmbeddedContextProviders';
import {
  clearDashboardLoadFailed,
  embeddedApi,
  getLoadTrackerInput,
  markDashboardLoadFailed,
  subscribeDashboardLoadFailed,
} from './api';
import { getDataMaskChangeTrigger } from './utils';
import {
  advanceTracker,
  type LoadTrackerInput,
  type TrackerState,
} from './loadTracker';
import { validateMessageEvent } from './originValidation';
import { subscribeNativeFilterLoadErrors } from 'src/dashboard/util/nativeFilterLoadErrors';
import {
  measureGuestToken,
  guestAuthenticationMessage,
  GuestTokenSize,
} from './guestTokenDiagnostics';

// Defer plugin setup until after the language pack loads to prevent t() calls in
// plugin control panel configs from being cached in English before translations are ready.
// Dynamic imports (webpackMode: "eager") keep modules in the same bundle chunk but defer
// their evaluation until after initPreamble() resolves, so module-level t() calls in plugin
// control panels and setup code run only after translations are available.
function loadPlugins() {
  return initPreamble()
    .catch(err => {
      logging.warn(
        'Preamble initialization failed, loading plugins without translations.',
        err,
      );
    })
    .then(async () => {
      const [{ default: setupPlugins }, { default: setupCodeOverrides }] =
        await Promise.all([
          import(/* webpackMode: "eager" */ 'src/setup/setupPlugins'),
          import(/* webpackMode: "eager" */ 'src/setup/setupCodeOverrides'),
        ]);
      setupPlugins();
      setupCodeOverrides({ embedded: true });
      setupAGGridModules();
    });
}

// Kick off plugin setup and attach a no-op rejection handler. If the promise
// settles before start() attaches its own handler, this keeps it from surfacing
// as an unhandled-rejection warning; start() still handles the rejection itself.
function schedulePlugins() {
  const promise = loadPlugins();
  promise.catch(() => {});
  return promise;
}

// Kick off plugin setup eagerly at module load so it overlaps the handshake.
// If it rejects, start() recreates the promise so a retry can re-run setup
// instead of chaining off a permanently rejected promise.
let pluginsReady = schedulePlugins();

const debugMode = process.env.WEBPACK_MODE === 'development';
const bootstrapData = getBootstrapData();

function log(...info: unknown[]) {
  if (debugMode) logging.debug(`[superset]`, ...info);
}

const LazyDashboardPage = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "DashboardPage" */ 'src/dashboard/containers/DashboardPage'
    ),
);

export const EmbeddedLazyDashboardPage = () => {
  const uiConfig = useUiConfig();
  const emitDataMasks = uiConfig?.emitDataMasks;
  const emitLoadEvents = uiConfig?.emitLoadEvents;

  // Emit data mask changes to the parent window. Subscribing inside an effect
  // (rather than during render) ensures the unsubscribe runs on unmount,
  // including StrictMode's dev-mode double-mount cycle.
  useEffect(() => {
    if (!emitDataMasks) return undefined;
    log('setting up Switchboard event emitter');

    // Zustand's subscribe(selector, listener) passes (current, previous) and
    // returns an unsubscribe fn, so returning it cleans up on unmount
    // (including StrictMode's dev-mode double-mount cycle).
    return useDataMaskStore.subscribe(
      state => state.dataMask,
      (currentDataMask, previousDataMask) => {
        Switchboard.emit('observeDataMask', {
          ...currentDataMask,
          ...getDataMaskChangeTrigger(currentDataMask, previousDataMask),
        });
      },
    );
  }, [emitDataMasks]);

  // Emit dashboard load status changes and chart failures to the parent window.
  useEffect(() => {
    if (!emitLoadEvents) return undefined;
    log('setting up Switchboard load event emitter');

    let tracker: TrackerState | undefined;
    let previousState: LoadTrackerInput | undefined;

    const emitLoadChanges = () => {
      const state = getLoadTrackerInput();
      // Skip store changes that cannot affect the load state.
      if (
        previousState &&
        previousState.charts === state.charts &&
        previousState.layout === state.layout &&
        previousState.activeTabs === state.activeTabs &&
        previousState.dashboardId === state.dashboardId &&
        previousState.filters === state.filters &&
        previousState.dataMask === state.dataMask &&
        previousState.dashboardLoadFailed === state.dashboardLoadFailed &&
        previousState.failedNativeFilterIds === state.failedNativeFilterIds
      ) {
        return;
      }
      previousState = state;

      const { next, loadEvent, failures } = advanceTracker(tracker, state);
      tracker = next;
      if (loadEvent) {
        Switchboard.emit('observeDashboardLoad', loadEvent);
      }
      failures.forEach(failure => {
        Switchboard.emit('observeChartFailure', failure);
      });
    };

    // Send the starting status right away, then follow the stores, the
    // dashboard load failure and native filter query failures, which are
    // kept outside the store.
    emitLoadChanges();
    const unsubscribers = [
      store.subscribe(emitLoadChanges),
      useDashboardLayoutStore.subscribe(emitLoadChanges),
      useDashboardStateStore.subscribe(emitLoadChanges),
      useDashboardInfoStore.subscribe(emitLoadChanges),
      useNativeFiltersStore.subscribe(emitLoadChanges),
      useDataMaskStore.subscribe(emitLoadChanges),
      subscribeDashboardLoadFailed(emitLoadChanges),
      subscribeNativeFilterLoadErrors(emitLoadChanges),
    ];
    return () => unsubscribers.forEach(unsubscribe => unsubscribe());
  }, [emitLoadEvents]);

  // A dashboard that fails to load reports 'failed' instead of 'loading'
  // forever. This boundary sits inside this component so the load event
  // subscription above outlives a dashboard that throws; EmbeddedRoute keeps
  // an outer one for errors in this component itself.
  return (
    <ErrorBoundary onError={markDashboardLoadFailed}>
      <LazyDashboardPage
        idOrSlug={bootstrapData.embedded!.dashboard_id}
        onLoadError={markDashboardLoadFailed}
      />
    </ErrorBoundary>
  );
};

const EmbeddedRoute = () => (
  <EmbeddedContextProviders>
    <Global
      styles={css`
        /* Apply box-sizing reset for embedded dashboards to fix layout issues */
        *,
        *::before,
        *::after {
          box-sizing: border-box;
        }
      `}
    />
    <Suspense fallback={<Loading />}>
      {/* Catches errors in EmbeddedLazyDashboardPage itself; the inner
          boundary keeps the load events running when the dashboard throws. */}
      <ErrorBoundary onError={markDashboardLoadFailed}>
        <EmbeddedLazyDashboardPage />
      </ErrorBoundary>
      <ToastContainer position="top" />
    </Suspense>
  </EmbeddedContextProviders>
);

const EmbeddedApp = () => (
  <Router basename={applicationRoot()}>
    {/* todo (embedded) remove this line after uuids are deployed */}
    <Route path="/dashboard/:idOrSlug/embedded/" component={EmbeddedRoute} />
    <Route path="/embedded/:uuid/" component={EmbeddedRoute} />
  </Router>
);

const appMountPoint = document.getElementById('app')!;

function showFailureMessage(message: string) {
  appMountPoint.innerHTML = message;
}

if (!window.parent || window.parent === window) {
  showFailureMessage(
    t(
      'This page is intended to be embedded in an iframe, but it looks like that is not the case.',
    ),
  );
}

let displayedUnauthorizedToast = false;
let root: Root | null = null;
let started = false;
let guestTokenSize: GuestTokenSize | undefined;

/**
 * If there is a problem with the guest token, we will start getting
 * 401 errors from the api and SupersetClient will call this function.
 */
function guestUnauthorizedHandler() {
  if (displayedUnauthorizedToast) return; // no need to display this message every time we get another 401
  displayedUnauthorizedToast = true;
  // If a guest user were sent to a login screen on 401, they would have no valid login to use.
  // For embedded it makes more sense to just display a message
  // and let them continue accessing the page, to whatever extent they can.
  store.dispatch(
    addDangerToast(
      t(
        'This session has encountered an interruption, and some controls may not work as intended. If you are the developer of this app, please check that the guest token is being generated correctly.',
      ),
      {
        duration: -1, // stay open until manually closed
        noDuplicate: true,
      },
    ),
  );
}

// The page could not start (guest authentication or plugin setup failed),
// so the dashboard, and the load-event emitter inside it, never mounts. Tell
// the host directly instead of leaving it at 'loading'.
function reportStartFailure() {
  markDashboardLoadFailed();
  // 64 is the emitLoadEvents bit, read outside React here.
  if (((getUrlParam(URL_PARAMS.uiConfig) ?? 0) & 64) !== 0) {
    Switchboard.emit('observeDashboardLoad', {
      status: 'failed',
      totalCharts: 0,
      loadedCharts: 0,
      failedCharts: 0,
    });
  }
}

function start() {
  if (started) return undefined;
  started = true;
  // A retry with a new guest token may succeed where the last one failed.
  clearDashboardLoadFailed();
  const getMeWithRole = makeApi<void, { result: UserWithPermissionsAndRoles }>({
    method: 'GET',
    endpoint: '/api/v1/me/roles/',
  });
  return pluginsReady.then(
    () => {
      // Snapshot at dispatch, not at handshake: plugin loading can overlap refresh.
      const requestTokenSize = guestTokenSize;
      return getMeWithRole().then(
        ({ result }) => {
          // fill in some missing bootstrap data
          // (because at pageload, we don't have any auth yet)
          // this allows the frontend's permissions checks to work.
          bootstrapData.user = result;
          store.dispatch({
            type: USER_LOADED,
            user: result,
          });
          if (!root) {
            root = createRoot(appMountPoint);
          }
          root.render(<EmbeddedApp />);
        },
        (error: unknown) => {
          // something is most likely wrong with the guest token; reset the guard
          // so a rehandshake with a valid token can retry.
          // A refresh while the request is in flight makes attribution ambiguous.
          const size =
            requestTokenSize === guestTokenSize ? requestTokenSize : undefined;
          logging.error('Embedded authentication failed', size);
          showFailureMessage(guestAuthenticationMessage(size, error));
          reportStartFailure();
          started = false;
        },
      );
    },
    err => {
      // setupPlugins() or setupCodeOverrides() threw while preparing plugins;
      // reset the guard and recreate pluginsReady so a retry actually re-runs
      // plugin setup instead of chaining off this rejected promise and leaving
      // the dashboard stuck in a failed state.
      logging.error(err);
      showFailureMessage(
        t(
          'Something went wrong loading the dashboard. Check the dev console for details.',
        ),
      );
      pluginsReady = schedulePlugins();
      reportStartFailure();
      started = false;
    },
  );
}

/**
 * Configures SupersetClient with the correct settings for the embedded dashboard page.
 */
function setupGuestClient(guestToken: string) {
  guestTokenSize = measureGuestToken(
    guestToken,
    bootstrapData.config?.GUEST_TOKEN_HEADER_NAME,
    bootstrapData.config?.GUEST_TOKEN_HEADER_MAX_BYTES,
  );
  if (guestTokenSize.headerBudgetExceeded) {
    logging.warn(
      'Guest token exceeds configured request-header budget',
      guestTokenSize,
    );
  }
  setupClient({
    appRoot: applicationRoot(),
    guestToken,
    guestTokenHeaderName: bootstrapData.config?.GUEST_TOKEN_HEADER_NAME,
    unauthorizedHandler: guestUnauthorizedHandler,
  });
  // The realtime socket first connects at module load, before a guest token
  // exists, and its ticket request is refused. Reconnect with the guest
  // credential; a no-op while a socket is already open.
  connectRealtime();
}

window.addEventListener('message', function embeddedPageInitializer(event) {
  if (!validateMessageEvent(event, bootstrapData.embedded?.allowed_domains)) {
    log('ignoring message unrelated to embedded comms');
    return;
  }

  const port = event.ports?.[0];
  if (event.data.handshake === 'port transfer' && port) {
    log('message port received');

    Switchboard.init({
      port,
      name: 'superset',
      // Switchboard debug logs message bodies, including guest-token credentials.
      debug: false,
    });

    Switchboard.defineMethod(
      'guestToken',
      ({ guestToken }: { guestToken: string }) => {
        setupGuestClient(guestToken);
        start();
      },
    );

    Switchboard.defineMethod('getScrollSize', embeddedApi.getScrollSize);
    Switchboard.defineMethod(
      'getDashboardPermalink',
      embeddedApi.getDashboardPermalink,
    );
    Switchboard.defineMethod('getActiveTabs', embeddedApi.getActiveTabs);
    Switchboard.defineMethod('getDataMask', embeddedApi.getDataMask);
    Switchboard.defineMethod('getChartStates', embeddedApi.getChartStates);
    Switchboard.defineMethod(
      'getDashboardLoadState',
      embeddedApi.getDashboardLoadState,
    );
    Switchboard.defineMethod('setDataMask', embeddedApi.setDataMask);
    Switchboard.defineMethod(
      'getChartDataPayloads',
      embeddedApi.getChartDataPayloads,
    );
    Switchboard.defineMethod(
      'setThemeConfig',
      (payload: { themeConfig: SupersetThemeConfig }) => {
        const { themeConfig } = payload;
        log('Received setThemeConfig request:', themeConfig);

        try {
          const themeController = getThemeController();
          themeController.setThemeConfig(themeConfig);
          return { success: true, message: 'Theme applied' };
        } catch (error) {
          logging.error('Failed to apply theme config:', error);
          throw new Error(`Failed to apply theme config: ${error.message}`);
        }
      },
    );

    Switchboard.defineMethod(
      'setThemeMode',
      (payload: { mode: 'default' | 'dark' | 'system' }) => {
        const { mode } = payload;
        log('Received setThemeMode request:', mode);

        try {
          const themeController = getThemeController();

          const themeModeMap: Record<string, ThemeMode> = {
            default: ThemeMode.DEFAULT,
            dark: ThemeMode.DARK,
            system: ThemeMode.SYSTEM,
          };

          const themeMode = themeModeMap[mode];
          if (!themeMode) {
            throw new Error(`Invalid theme mode: ${mode}`);
          }

          themeController.setThemeMode(themeMode);
          return { success: true, message: `Theme mode set to ${mode}` };
        } catch (error) {
          logging.debug('Theme mode not changed:', error.message);
          return {
            success: false,
            message: `Theme locked to current mode`,
            silent: true,
          };
        }
      },
    );

    Switchboard.start();
  }
});

// Clean up theme controller and unmount React root on page unload
window.addEventListener('beforeunload', () => {
  try {
    const controller = getThemeController();
    if (controller) {
      log('Destroying theme controller');
      controller.destroy();
    }
  } catch (error) {
    logging.warn('Failed to destroy theme controller:', error);
  }
  if (root) {
    root.unmount();
    root = null;
  }
});

log('embed page is ready to receive messages');
