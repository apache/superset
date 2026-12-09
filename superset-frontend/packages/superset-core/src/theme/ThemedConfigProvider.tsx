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
import { type ReactNode, useContext, useMemo } from 'react';
import {
  ConfigProvider,
  type ConfigProviderProps,
  theme as antdTheme,
} from 'antd';
import { ClassNames } from '@emotion/react';
import type { AntdThemeConfig } from './types';
import { getSpotlightLinkColors } from './utils/spotlightLinks';

type TooltipConfig = NonNullable<ConfigProviderProps['tooltip']>;

// The tokens that give a Tooltip its own palette. antd resolves them for the
// component over the global tokens, which the link colors below are chosen from.
const TOOLTIP_PALETTE_TOKENS = ['colorBgSpotlight', 'colorTextLightSolid'];

// Provided explicitly (never left undefined) so that a provider without the
// link class replaces the class of an ancestor provider instead of inheriting it.
const NO_TOOLTIP_CONFIG: TooltipConfig = {};

function TooltipConfigProvider({
  tooltipClassName,
  children,
}: {
  tooltipClassName?: string;
  children: ReactNode;
}) {
  const tooltip = useMemo<TooltipConfig>(
    () =>
      tooltipClassName ? { className: tooltipClassName } : NO_TOOLTIP_CONFIG,
    [tooltipClassName],
  );
  return <ConfigProvider tooltip={tooltip}>{children}</ConfigProvider>;
}

// Rendered inside the ConfigProvider so that the theme and tokens it reads are
// the ones antd itself resolves for the tooltips below: nested themes inherit
// the ancestors' tokens and component tokens, which the theme's own
// configuration does not show.
function TooltipLinks({ children }: { children: ReactNode }) {
  const { token } = antdTheme.useToken();
  const { theme: effectiveTheme } = useContext(ConfigProvider.ConfigContext);
  const tooltipConfig = effectiveTheme?.components?.Tooltip as
    | Record<string, unknown>
    | undefined;
  const hasOwnPalette = TOOLTIP_PALETTE_TOKENS.some(
    name => tooltipConfig?.[name] !== undefined,
  );
  const links = getSpotlightLinkColors(token);
  return (
    <ClassNames>
      {({ css }) => (
        <TooltipConfigProvider
          tooltipClassName={
            hasOwnPalette
              ? undefined
              : css({
                  '& .ant-tooltip-container:not([style*="background"]) a': {
                    color: links.color,
                    textDecoration: 'underline',
                    '&:hover': { color: links.hover },
                    '&:active': { color: links.active },
                  },
                })
          }
        >
          {children}
        </TooltipConfigProvider>
      )}
    </ClassNames>
  );
}

/**
 * antd's ConfigProvider for a Superset theme, plus the link colors of the
 * tooltips rendered under it.
 *
 * Tooltips are drawn on the dark `colorBgSpotlight` surface, where the page's
 * link color can be unreadable (see getSpotlightLinkColors). The correction is
 * a class on the root of every tooltip under this provider, set through the
 * provider's own `tooltip` configuration and chosen from the tokens antd
 * resolves for it, so it belongs to the theme that owns the tooltip however
 * providers are nested; a global rule would recolor the tooltips of every
 * theme. A tooltip a caller restyles with its own background (antd writes it
 * as an inline style) keeps the page link color, as does every tooltip whose
 * theme, including the ancestors it inherits from, gives the Tooltip component
 * its own palette (`components.Tooltip`): that may not be the surface the
 * global tokens describe.
 */
export function ThemedConfigProvider({
  antdConfig,
  children,
}: {
  antdConfig: AntdThemeConfig;
  children: ReactNode;
}) {
  return (
    <ConfigProvider theme={antdConfig}>
      <TooltipLinks>{children}</TooltipLinks>
    </ConfigProvider>
  );
}
