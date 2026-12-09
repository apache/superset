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
import { createContext, type ReactNode, useContext, useMemo } from 'react';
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

/**
 * Names the class this provider adds to antd's Tooltip configuration. The
 * emotion class beside it carries the colors and so changes with the theme;
 * this stable name is what identifies the correction in the DOM.
 */
const SPOTLIGHT_LINK_CLASS = 'superset-spotlight-links';

/**
 * The classes the enclosing provider added, so that a provider inside it can
 * put its own in their place.
 *
 * Tracking them is what keeps the two apart: every other class in the
 * configuration belongs to the caller and has to stay, and the emotion class
 * cannot be recognized by name. A class that reaches a tooltip without passing
 * through this context (a hand-written copy of the class name) is treated as
 * the caller's.
 */
const SpotlightLinkClassContext = createContext<string | undefined>(undefined);

const splitClassName = (className: string | undefined) =>
  className ? className.split(/\s+/).filter(Boolean) : [];

/**
 * The Tooltip configuration to pass on: the one this provider inherited, with
 * the classes of the enclosing provider replaced by this provider's own.
 *
 * antd replaces a `tooltip` configuration rather than merging its fields (every
 * component reads the nearest provider's object whole, `useComponentConfig`),
 * so the fields a caller set around this provider -- its classes and styles,
 * the trigger, the delays, whether tooltips have an arrow -- are carried over
 * by hand. The configuration is always passed, even when it ends up empty, so
 * that a provider without a correction replaces the class of an enclosing one
 * instead of inheriting it.
 */
const mergeTooltipConfig = (
  inherited: TooltipConfig | undefined,
  enclosingClassName: string | undefined,
  ownClassName: string | undefined,
): TooltipConfig => {
  const enclosing = new Set(splitClassName(enclosingClassName));
  const className = [
    ...splitClassName(inherited?.className).filter(
      name => !enclosing.has(name),
    ),
    ...splitClassName(ownClassName),
  ].join(' ');
  return { ...inherited, className: className || undefined };
};

function TooltipLinkConfigProvider({
  className,
  children,
}: {
  className?: string;
  children: ReactNode;
}) {
  const { tooltip } = useContext(ConfigProvider.ConfigContext);
  const enclosingClassName = useContext(SpotlightLinkClassContext);
  const tooltipConfig = useMemo(
    () => mergeTooltipConfig(tooltip, enclosingClassName, className),
    [tooltip, enclosingClassName, className],
  );
  // The provider is rendered whether or not it has a class to add: a theme can
  // gain or lose its Tooltip palette while mounted, and dropping the provider
  // in that case would rebuild the subtree under the theme.
  return (
    <SpotlightLinkClassContext.Provider value={className}>
      <ConfigProvider tooltip={tooltipConfig}>{children}</ConfigProvider>
    </SpotlightLinkClassContext.Provider>
  );
}

// Rendered inside the ConfigProvider so that the theme and tokens it reads are
// the ones antd itself resolves for the tooltips below: nested themes inherit
// the ancestors' tokens and component tokens, which the theme's own
// configuration does not show.
function TooltipLinks({ children }: { children: ReactNode }) {
  const { token } = antdTheme.useToken();
  const { theme: effectiveTheme, getPrefixCls } = useContext(
    ConfigProvider.ConfigContext,
  );
  const tooltipTokens = effectiveTheme?.components?.Tooltip as
    | Record<string, unknown>
    | undefined;
  const hasOwnPalette = TOOLTIP_PALETTE_TOKENS.some(
    name => tooltipTokens?.[name] !== undefined,
  );
  // The class prefix a caller can configure, so that the rule matches the
  // tooltips antd draws rather than a hard-coded `ant-` name.
  const tooltipPrefixCls = getPrefixCls('tooltip');
  const linkStyles = useMemo(() => {
    if (hasOwnPalette) {
      return undefined;
    }
    const links = getSpotlightLinkColors(token);
    return {
      [`& .${tooltipPrefixCls}-container:not([style*="background"]) a`]: {
        color: links.color,
        textDecoration: 'underline',
        '&:hover': { color: links.hover },
        '&:active': { color: links.active },
      },
    };
  }, [hasOwnPalette, token, tooltipPrefixCls]);
  return (
    <ClassNames>
      {({ css }) => (
        <TooltipLinkConfigProvider
          className={linkStyles && `${SPOTLIGHT_LINK_CLASS} ${css(linkStyles)}`}
        >
          {children}
        </TooltipLinkConfigProvider>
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
 * a class on the root of every tooltip under this provider, added to the
 * provider's own `tooltip` configuration and chosen from the tokens antd
 * resolves for it, so it belongs to the theme that owns the tooltip however
 * providers are nested; a global rule would recolor the tooltips of every
 * theme. Everything else in that configuration is the caller's and is kept
 * (see mergeTooltipConfig).
 *
 * A tooltip a caller restyles with its own background (antd writes it as an
 * inline style) keeps the page link color, as does every tooltip whose theme,
 * including the ancestors it inherits from, gives the Tooltip component its own
 * palette (`components.Tooltip`): that may not be the surface the global tokens
 * describe.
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
