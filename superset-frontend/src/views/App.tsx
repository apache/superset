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
import { lazy, Suspense, useEffect, useMemo } from 'react';
import {
  BrowserRouter as Router,
  Switch,
  Route,
  Redirect,
  useLocation,
  matchPath,
} from 'react-router-dom';
import {
  createHtmlPortalNode,
  InPortal,
  OutPortal,
  type HtmlPortalNode,
} from 'react-reverse-portal';
import { bindActionCreators } from 'redux';
import { css, useTheme } from '@apache-superset/core/theme';
import { Flex, Layout, Loading, Splitter } from '@superset-ui/core/components';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import { ErrorBoundary } from 'src/components';
import { SkipLink } from 'src/components/Accessibility';
import { useUiConfig } from 'src/components/UiConfigContext';
import MobileRouteGuard from 'src/components/MobileRouteGuard';
import MenuWrapper from 'src/features/home/Menu';
import getBootstrapData, { applicationRoot } from 'src/utils/getBootstrapData';
import ToastContainer from 'src/components/MessageToasts/ToastContainer';
import { URL_PARAMS } from 'src/constants';
import { getUrlParam } from 'src/utils/urlUtils';
import setupApp from 'src/setup/setupApp';
import setupPlugins from 'src/setup/setupPlugins';
import { routes, isFrontendRoute } from 'src/views/routes';
import { Logger, LOG_ACTIONS_SPA_NAVIGATION } from 'src/logger/LogUtils';
import setupCodeOverrides from 'src/setup/setupCodeOverrides';
import { logEvent } from 'src/logger/actions';
import { store } from 'src/views/store';
import { FeatureFlag, isFeatureEnabled } from '@superset-ui/core';
import { isUser } from 'src/types/bootstrapTypes';
import ExtensionsStartup from 'src/extensions/ExtensionsStartup';
import { ChatFloatingHost, ChatPanelHost, useChat } from 'src/core/chat';
import useStoredSidebarWidth from 'src/components/ResizableSidebar/useStoredSidebarWidth';
import { RootContextProviders } from './RootContextProviders';
import { ScrollToTop } from './ScrollToTop';
import { RoutePaths } from './routePaths';

const CanvasPrintPage = lazy(
  () => import('src/features/canvas/printing/CanvasPrintPage'),
);

setupApp();
setupPlugins();
setupCodeOverrides();
setupAGGridModules();

const bootstrapData = getBootstrapData();

// WCAG 3.1.2: Set the HTML lang attribute based on the current locale
// so screen readers announce the correct language for the page content.
// Normalize to BCP-47 format by replacing underscores with hyphens
// so region subtags like "pt_BR" become valid "pt-BR" rather than being dropped.
const locale =
  bootstrapData.common?.locale || window.navigator.language || 'en';
document.documentElement.lang = String(locale).replace(/_/g, '-');

let lastLocationPathname: string;

const boundActions = bindActionCreators({ logEvent }, store.dispatch);

const isAuthenticated = () =>
  isUser(bootstrapData.user) && !bootstrapData.user.isAnonymous;

const LocationPathnameLogger = () => {
  const location = useLocation();
  useEffect(() => {
    // This will log client side route changes for single page app user navigation
    // Anonymous users (e.g. on the login page) are skipped: /log/ rejects them,
    // and the beacon would race an OAuth login for the session cookie
    // (superset#45587).
    if (isAuthenticated()) {
      boundActions.logEvent(LOG_ACTIONS_SPA_NAVIGATION, {
        path: location.pathname,
      });
    }
    // reset performance logger timer start point to avoid soft navigation
    // cause dashboard perf measurement problem
    if (lastLocationPathname && lastLocationPathname !== location.pathname) {
      Logger.markTimeOrigin();
    }
    lastLocationPathname = location.pathname;
  }, [location.pathname]);
  return <></>;
};

const CHAT_PANEL_DEFAULT_WIDTH = 400;
const CHAT_PANEL_MIN_WIDTH = 280;

const RouteSwitch = () => {
  const theme = useTheme();
  return (
    <Switch>
      {routes.map(
        ({
          path,
          Component,
          props = {},
          Fallback = Loading,
          mobileSupported,
        }) => (
          <Route path={path} key={path}>
            <Suspense fallback={<Fallback />}>
              <MobileRouteGuard mobileSupported={mobileSupported}>
                <ErrorBoundary
                  css={css`
                    margin: ${theme.sizeUnit * 4}px;
                  `}
                >
                  <Component user={bootstrapData.user} {...props} />
                </ErrorBoundary>
              </MobileRouteGuard>
            </Suspense>
          </Route>
        ),
      )}
      <Redirect from="/canvas/" to="/canvas/list/" exact />
      <Redirect from="/" to="/welcome/" exact />
    </Switch>
  );
};

const layoutCss = css`
  flex: 1;
  min-height: 0;
  overflow: hidden;
`;

const contentCss = css`
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow-y: auto;
  position: relative;
`;

// Chat panel mode locks the shell (content scrolls inside its panel); every
// other state page-scrolls so the navbar hides on scroll.
const lockedShellCss = css`
  height: 100vh;
  overflow: hidden;
`;

// Fill the height #app grants instead of claiming a whole viewport. When a host
// page injects content above #app, a 100vh shell overflows the now-shorter #app,
// and routes that hide body overflow (Explore, SQL Lab) clip that overflow with
// no way to scroll to it (#44867). Content taller than #app still grows the
// shell, so page scrolling is unchanged. Exported for App.test.tsx: jest omits
// emotion's babel plugin, so a css prop cannot be read back off the DOM.
export const pageScrollShellCss = css`
  flex: 1 1 auto;
  min-height: 0;
`;

const pageScrollContentCss = css`
  display: flex;
  flex-direction: column;
`;

// The skip link focuses the main landmark programmatically; that focus has no
// visible control behind it, so it should not paint an outline. Exported for
// App.test.tsx, like pageScrollShellCss.
export const mainContentFocusCss = css`
  &[tabindex='-1']:focus,
  &[tabindex='-1']:focus-visible {
    outline: none;
  }
`;

// Renders the app shell and picks the scroll model: in chat panel mode <Layout>
// sits in a Splitter beside the chat panel; otherwise the page scrolls normally.
const AppContent = ({
  layoutPortalNode,
}: {
  layoutPortalNode: HtmlPortalNode;
}) => {
  const chatExtensionsEnabled =
    isFeatureEnabled(FeatureFlag.EnableExtensions) && isAuthenticated();
  const { open: panelOpen, mode, chat } = useChat();
  const uiConfig = useUiConfig();
  // Same condition under which MenuWrapper renders nothing: with no navigation
  // there is nothing for the skip link to bypass. useLocation re-renders this
  // when the URL changes in place, e.g. entering fullscreen adds standalone.
  useLocation();
  const navHidden = !!getUrlParam(URL_PARAMS.standalone) || uiConfig.hideNav;
  const hasChatExtension = chatExtensionsEnabled && !!chat;
  const isPanelOpen = hasChatExtension && mode === 'panel' && panelOpen;
  // Keep the provider mounted while its DOM moves between display modes.
  const chatPortalNode = useMemo(
    () =>
      createHtmlPortalNode({
        attributes: {
          style:
            'display: flex; flex-direction: column; height: 100%; min-height: 0;',
        },
      }),
    [],
  );

  const [storedWidth, setStoredWidth] = useStoredSidebarWidth(
    'chat:panel',
    CHAT_PANEL_DEFAULT_WIDTH,
  );

  const layoutContent = (
    <Layout css={isPanelOpen ? layoutCss : undefined}>
      <Layout.Content
        id="main-content"
        css={[
          isPanelOpen ? contentCss : pageScrollContentCss,
          mainContentFocusCss,
        ]}
      >
        <OutPortal node={layoutPortalNode} />
      </Layout.Content>
    </Layout>
  );

  const content = isPanelOpen ? (
    <Splitter
      lazy
      onResizeEnd={sizes => {
        const chatWidth = sizes[sizes.length - 1];
        if (
          typeof chatWidth === 'number' &&
          chatWidth >= CHAT_PANEL_MIN_WIDTH
        ) {
          setStoredWidth(chatWidth);
        }
      }}
      css={css`
        flex: 1;
        min-height: 0;
        overflow: hidden;
        justify-content: center;

        /*
         * Splitter.Panel is not a flex container by default, so flex:1 on
         * children (Layout, ChatPanelHost) has no height effect and
         * panels collapse. Making them flex columns lets children fill them.
         */
        & > .ant-splitter-panel {
          display: flex !important;
          flex-direction: column;
        }
      `}
    >
      <Splitter.Panel>{layoutContent}</Splitter.Panel>
      <Splitter.Panel size={storedWidth} min={CHAT_PANEL_MIN_WIDTH}>
        <OutPortal node={chatPortalNode} />
      </Splitter.Panel>
    </Splitter>
  ) : (
    <>
      {layoutContent}
      {hasChatExtension && (
        <ChatFloatingHost>
          <OutPortal node={chatPortalNode} />
        </ChatFloatingHost>
      )}
    </>
  );

  return (
    <Flex vertical css={isPanelOpen ? lockedShellCss : pageScrollShellCss}>
      {!navHidden && <SkipLink />}
      <MenuWrapper
        data={bootstrapData.common.menu_data}
        isFrontendRoute={isFrontendRoute}
      />
      <ExtensionsStartup>
        {hasChatExtension && panelOpen && (
          <InPortal node={chatPortalNode}>
            <ChatPanelHost />
          </InPortal>
        )}
        {content}
      </ExtensionsStartup>
    </Flex>
  );
};

const StandardAppLayout = () => {
  // OutPortal renders this node's bare DOM element in place of <RouteSwitch />.
  // Pages (e.g. SqlLab) rely on `flex: 1 1 auto` to stretch inside
  // Layout.Content, which only works if their direct parent is a flex
  // container; without this the portal's unstyled div collapses to 0 height.
  const layoutPortalNode = useMemo(
    () =>
      createHtmlPortalNode({
        attributes: {
          style:
            'display: flex; flex-direction: column; flex: 1 1 auto; height: 100%; min-height: 0;',
        },
      }),
    [],
  );

  return (
    <>
      <InPortal node={layoutPortalNode}>
        <RouteSwitch />
      </InPortal>
      <AppContent layoutPortalNode={layoutPortalNode} />
      <ToastContainer />
    </>
  );
};

/** Render PDF documents without navigation, chat or a scrolling app shell. */
function AppLayout() {
  const { pathname } = useLocation();
  if (
    isFeatureEnabled(FeatureFlag.Canvas) &&
    isFeatureEnabled(FeatureFlag.CanvasPdfExport) &&
    matchPath(pathname, { path: RoutePaths.CANVAS_PRINT, exact: true })
  ) {
    return (
      <Suspense fallback={<Loading />}>
        <Route path={RoutePaths.CANVAS_PRINT}>
          <CanvasPrintPage />
        </Route>
      </Suspense>
    );
  }
  return <StandardAppLayout />;
}

const App = () => (
  <Router basename={applicationRoot()}>
    <ScrollToTop />
    <LocationPathnameLogger />
    <RootContextProviders>
      <AppLayout />
    </RootContextProviders>
  </Router>
);

export default App;
