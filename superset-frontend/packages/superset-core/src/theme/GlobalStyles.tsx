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

// @fontsource/* v5.1+ doesn't play nice with eslint-import plugin v2.31+
/* eslint-disable import/extensions */
import '@fontsource/inter/200.css';
import '@fontsource/inter/400.css';
import '@fontsource/inter/500.css';
import '@fontsource/inter/600.css';
import '@fontsource/ibm-plex-mono/400.css';
import '@fontsource/ibm-plex-mono/500.css';
import '@fontsource/ibm-plex-mono/600.css';
/* eslint-enable import/extensions */

import { css, useTheme, Global } from '@emotion/react';
import { useThemeMode } from './utils/themeUtils';
import { getContrastRatio, MIN_TEXT_CONTRAST } from './utils/contrast';

export const GlobalStyles = () => {
  const theme = useTheme();
  const isDark = useThemeMode();

  // Tooltips and toasts are drawn on the dark colorBgSpotlight surface, where
  // a link color chosen for the page background can fall below 4.5:1. A link
  // keeps its theme color there when that reads on the surface. Otherwise it
  // takes the surface's own text color, unless that scores no better than the
  // theme color, so a theme with a light spotlight surface keeps its links.
  // Translucent colors are scored as drawn, over the page.
  const onSpotlight = (color: string) => {
    const contrast = (candidate: string) =>
      getContrastRatio(
        candidate,
        theme.colorBgSpotlight,
        theme.colorBgContainer,
      );
    const own = contrast(color);
    return own >= MIN_TEXT_CONTRAST ||
      contrast(theme.colorTextLightSolid) <= own
      ? color
      : theme.colorTextLightSolid;
  };
  return (
    <Global
      key={`global-${theme.colorLink}`}
      styles={css`
        /* SPA */
        html {
          color-scheme: ${isDark ? 'dark' : 'light'};
        }

        html {
          height: 100%;
        }

        /* Growable shell so content a host page injects above #app shrinks #app instead of #app clipping past the viewport (#44867). */
        body {
          min-height: 100vh;
          display: flex;
          flex-direction: column;
          background-color: ${theme.colorBgBase};
          color: ${theme.colorText};
          -webkit-font-smoothing: antialiased;
          margin: 0;
          font-family: ${theme.fontFamily};
        }

        a {
          color: ${theme.colorLink};
        }

        /* Links on the dark tooltip and toast surfaces. The extra class keeps
           this above per-site link colors. A tooltip a caller restyles with its
           own background (antd writes it as an inline style) is a different
           surface and keeps the page link color. The link is underlined since
           its color may equal the surrounding text. */
        .ant-tooltip .ant-tooltip-container:not([style*='background']) a,
        .toast a {
          color: ${onSpotlight(theme.colorLink)};
          text-decoration: underline;

          &:hover {
            color: ${onSpotlight(theme.colorLinkHover)};
          }

          &:active {
            color: ${onSpotlight(theme.colorLinkActive)};
          }
        }

        h1,
        h2,
        h3,
        h4,
        h5,
        h6,
        strong,
        th {
          font-weight: ${theme.fontWeightStrong};
        }

        .echarts-tooltip[style*='visibility: hidden'] {
          display: none !important;
        }

        .no-wrap {
          white-space: nowrap;
        }

        .column-config-popover {
          & .ant-input-number {
            width: 100%;
          }
          && .btn-group svg {
            line-height: 0;
            top: 0;
          }
          & .btn-group > .btn {
            padding: 5px 10px 6px;
          }
        }

        /* Overriding bootstrap styles */
        #app {
          flex: 1 1 auto;
          position: relative;
          display: flex;
          flex-direction: column;
        }
        [role='button'] {
          cursor: pointer;
        }

        /* antd 6 removed the Tag's default trailing margin (v5 shipped */
        /* margin-inline-end: 8px on every tag) in favor of parents spacing */
        /* tags via flex/Space gaps. The app's layouts predate that and rely */
        /* on the v5 default (e.g. the dashboard header's Published tag), */
        /* so restore it for visual parity. Remove once Tag-adjacent layouts */
        /* declare their own gaps. */
        .ant-tag {
          margin-inline-end: ${theme.marginXS}px;
        }

        /* Override geostyler CSS that hides AntD ColorPicker alpha input */
        /* See: https://github.com/apache/superset/issues/34721 */
        .ant-color-picker .ant-color-picker-alpha-input {
          display: block;
        }

        .ant-color-picker .ant-color-picker-slider-alpha {
          display: flex;
          margin-top: ${theme.marginXS}px;
        }

        .superset-explore-popover.ant-popover
          .ant-popover-container:has(.ant-popover-title) {
          padding-top: 0;
        }
        .superset-explore-popover.ant-popover .ant-popover-title {
          padding-top: ${theme.paddingXS}px;
          margin-bottom: ${theme.paddingSM}px;
          line-height: 1;
        }
        .superset-explore-popover.ant-popover
          .ant-popover-container:has(.ant-popover-title)
          .ant-tabs-tab {
          padding-top: 0;
        }
      `}
    />
  );
};
