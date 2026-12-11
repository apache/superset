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
  Children,
  ReactElement,
  Fragment,
  forwardRef,
  Ref,
  useContext,
} from 'react';
import { Button as AntdButton, ConfigProvider, theme as antdTheme } from 'antd';
import { colord, extend } from 'colord';
import mixPlugin from 'colord/plugins/mix';
import namesPlugin from 'colord/plugins/names';
import { useTheme } from '../../theme';
import {
  getContrastRatio,
  MIN_TEXT_CONTRAST,
} from '../../theme/utils/contrast';
import { Tooltip } from '../Tooltip';
import type { SupersetTheme } from '../../theme';
import type {
  ButtonColorType,
  ButtonProps,
  ButtonStyleConfig,
  ButtonStyle,
  ButtonType,
  ButtonVariantType,
  OnClickHandler,
} from './types';

// The label mix below interpolates channels, and theme configs can use color
// names such as `white`.
extend([mixPlugin, namesPlugin]);

/**
 * Secondary Button Theming
 *
 * Ant Design's "filled" variant (used for secondary buttons) has no component-level
 * tokens for customization. To enable full theming of secondary buttons, we use
 * Superset-specific tokens (buttonSecondary*) with fallbacks to Ant Design's
 * colorPrimary* derived tokens.
 *
 * Implementation approach (follows PR #38679 pattern for label tokens):
 * - Default state: Applied via inline `style` prop (higher specificity than CSS classes)
 * - Hover/Active states: Applied via `css` prop with !important (pseudo-selectors
 *   cannot be applied via inline styles)
 *
 * Available tokens (all optional, with sensible fallbacks):
 * - buttonSecondaryColor: Text color (fallback: the first readable candidate for
 *   the state's background, see getReadableLabelColor)
 * - buttonSecondaryBg: Background color (fallback: colorPrimaryBg)
 * - buttonSecondaryBorderColor: Border color (fallback: transparent)
 * - buttonSecondaryHoverColor: Hover text color (fallback: as buttonSecondaryColor)
 * - buttonSecondaryHoverBg: Hover background (fallback: colorPrimaryBgHover)
 * - buttonSecondaryHoverBorderColor: Hover border (fallback: transparent)
 * - buttonSecondaryActiveColor: Active/pressed text color (fallback: as buttonSecondaryColor)
 * - buttonSecondaryActiveBg: Active/pressed background (fallback: colorPrimaryBorder)
 * - buttonSecondaryActiveBorderColor: Active/pressed border (fallback: transparent)
 */

/**
 * Label color for a secondary button state that has no explicit label token,
 * chosen against that state's resolved `background`.
 *
 * Antd derives the fallback backgrounds from colorPrimary, so colorPrimary text
 * on them stays near 3:1 however dark the primary color is. Candidates, in
 * order: colorPrimary, colorPrimary mixed 45% toward colorTextBase,
 * colorTextBase. The first of the first two that reaches 4.5:1 is used;
 * otherwise the most contrasting of the three (the earlier one on ties), so the
 * result is never less readable than colorPrimary alone.
 */
const getReadableLabelColor = (theme: SupersetTheme, background: string) => {
  const candidates = [
    theme.colorPrimary,
    // `alpha(1)`: the mix carries the alpha of its inputs, and a label is
    // drawn as an opaque color.
    colord(theme.colorPrimary)
      .mix(theme.colorTextBase, 0.45, 'rgb')
      .alpha(1)
      .toHex(),
    theme.colorTextBase,
  ];
  const contrast = (color: string) =>
    getContrastRatio(color, background, theme.colorBgContainer);
  return (
    candidates
      .slice(0, 2)
      .find(color => contrast(color) >= MIN_TEXT_CONTRAST) ??
    candidates.reduce((best, color) =>
      contrast(color) > contrast(best) ? color : best,
    )
  );
};

/**
 * Generates inline styles for secondary buttons (default state).
 * Inline styles have higher specificity than CSS classes, so no !important needed.
 */
export const getSecondaryButtonStyle = (theme: SupersetTheme) => {
  const backgroundColor = theme.buttonSecondaryBg || theme.colorPrimaryBg;
  return {
    color:
      theme.buttonSecondaryColor ||
      getReadableLabelColor(theme, backgroundColor),
    backgroundColor,
    borderColor: theme.buttonSecondaryBorderColor || 'transparent',
  };
};

/**
 * Generates CSS styles for secondary button hover/active states.
 * Must use CSS (not inline styles) since pseudo-selectors cannot be applied via style prop.
 * Uses !important to override Ant Design's default styles.
 */
export const getSecondaryButtonHoverStyles = (theme: SupersetTheme) => {
  const hoverBg = theme.buttonSecondaryHoverBg || theme.colorPrimaryBgHover;
  const activeBg = theme.buttonSecondaryActiveBg || theme.colorPrimaryBorder;
  return {
    '&:hover': {
      color: `${theme.buttonSecondaryHoverColor || getReadableLabelColor(theme, hoverBg)} !important`,
      backgroundColor: `${hoverBg} !important`,
      borderColor: `${theme.buttonSecondaryHoverBorderColor || 'transparent'} !important`,
    },
    '&:active': {
      color: `${theme.buttonSecondaryActiveColor || getReadableLabelColor(theme, activeBg)} !important`,
      backgroundColor: `${activeBg} !important`,
      borderColor: `${theme.buttonSecondaryActiveBorderColor || 'transparent'} !important`,
    },
  };
};

type ButtonStyleMapping = {
  type?: ButtonType;
  variant?: ButtonVariantType;
  color?: ButtonColorType;
};

const BUTTON_STYLE_MAP: Record<ButtonStyle, ButtonStyleMapping> = {
  primary: { type: 'primary', variant: 'solid', color: 'primary' },
  secondary: { variant: 'filled', color: 'primary' },
  tertiary: { variant: 'outlined', color: 'default' },
  dashed: { type: 'dashed', variant: 'dashed', color: 'primary' },
  danger: { variant: 'solid', color: 'danger' },
  link: { type: 'link' },
};

function ButtonInner(props: ButtonProps, ref: Ref<HTMLElement>) {
  const {
    tooltip,
    placement,
    disabled = false,
    buttonSize,
    buttonStyle,
    className,
    cta,
    children,
    href,
    showMarginRight = true,
    icon,
    styleConfig,
    ...restProps
  } = props;

  const theme = useTheme();
  const { fontWeightStrong } = theme;
  // antd draws the keyboard-focus outline in colorPrimaryBorder, a pale tint
  // that antd also uses as the pressed fill of filled and text buttons, so
  // overriding that token would change their pressed state too. The outline is
  // recolored in the focus-visible state alone instead. A theme that sets
  // colorPrimaryBorder, globally or for Button, keeps its own ring.
  const { theme: configuredTheme } = useContext(ConfigProvider.ConfigContext);
  const { token: antdToken } = antdTheme.useToken();
  const themeSetsRing =
    configuredTheme?.token?.colorPrimaryBorder !== undefined ||
    configuredTheme?.components?.Button?.colorPrimaryBorder !== undefined;
  const btnFontSize = theme.buttonFontSize ?? theme.fontSizeSM;

  const resolvedStyleMap: Record<ButtonStyle, ButtonStyleMapping> =
    theme.buttonStyleMap
      ? (Object.fromEntries(
          Object.entries(BUTTON_STYLE_MAP).map(([key, value]) => [
            key,
            { ...value, ...theme.buttonStyleMap?.[key as ButtonStyle] },
          ]),
        ) as Record<ButtonStyle, ButtonStyleMapping>)
      : BUTTON_STYLE_MAP;

  let defaultHeight = theme.buttonControlHeight ?? 32;
  let defaultPaddingInline = theme.buttonPaddingInline ?? 18;
  let defaultBorderRadius = theme.buttonBorderRadius ?? theme.borderRadius;
  if (buttonSize === 'xsmall') {
    defaultHeight = theme.buttonControlHeightXS ?? 22;
    defaultPaddingInline = 5;
    defaultBorderRadius = theme.buttonBorderRadius ?? theme.borderRadiusSM;
  } else if (buttonSize === 'small') {
    defaultHeight = theme.buttonControlHeightSM ?? 30;
    defaultPaddingInline = theme.buttonPaddingInlineSM ?? 10;
    defaultBorderRadius = theme.buttonBorderRadius ?? theme.borderRadiusSM;
  }
  if (buttonStyle === 'link') {
    defaultPaddingInline = 4;
  }

  const resolvedStyleConfig: Required<ButtonStyleConfig> = {
    controlHeight: styleConfig?.controlHeight ?? defaultHeight,
    paddingInline: styleConfig?.paddingInline ?? defaultPaddingInline,
    fontSize: styleConfig?.fontSize ?? btnFontSize,
    fontWeight: styleConfig?.fontWeight ?? fontWeightStrong,
    ctaMinWidth: styleConfig?.ctaMinWidth ?? theme.sizeUnit * 36,
    ctaMinHeight: styleConfig?.ctaMinHeight ?? theme.sizeUnit * 8,
    iconGap: styleConfig?.iconGap ?? theme.sizeUnit * 2,
    borderRadius: styleConfig?.borderRadius ?? defaultBorderRadius,
  };

  const {
    type: antdType = 'default',
    variant,
    color,
  } = resolvedStyleMap[buttonStyle ?? 'primary'] ?? BUTTON_STYLE_MAP.primary;

  const element = children as ReactElement;

  let renderedChildren = [];

  if (element && element.type === Fragment) {
    renderedChildren = Children.toArray(element.props.children);
  } else {
    renderedChildren = Children.toArray(children);
  }
  const firstChildMargin =
    showMarginRight && renderedChildren.length > 1
      ? resolvedStyleConfig.iconGap
      : 0;

  const effectiveButtonStyle: ButtonStyle = buttonStyle ?? 'primary';

  // Secondary button inline styles (default state) - inline styles override CSS classes
  const secondaryStyle =
    effectiveButtonStyle === 'secondary' && !disabled
      ? getSecondaryButtonStyle(theme)
      : undefined;

  const button = (
    <AntdButton
      ref={ref as Ref<HTMLButtonElement & HTMLAnchorElement>}
      href={disabled ? undefined : href}
      disabled={disabled}
      type={antdType}
      variant={variant}
      danger={effectiveButtonStyle === 'danger'}
      color={color}
      // Static class names for embedded-dashboard CSS targeting
      className={[
        className,
        'superset-button',
        `superset-button-${buttonStyle}`,
        cta && 'cta',
      ]
        .filter(Boolean)
        .join(' ')}
      css={{
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        lineHeight: 1,
        fontSize: resolvedStyleConfig.fontSize,
        fontWeight: resolvedStyleConfig.fontWeight,
        height: resolvedStyleConfig.controlHeight,
        padding: `0px ${resolvedStyleConfig.paddingInline}px`,
        borderRadius: resolvedStyleConfig.borderRadius,
        minWidth: cta ? resolvedStyleConfig.ctaMinWidth : undefined,
        minHeight: cta ? resolvedStyleConfig.ctaMinHeight : undefined,
        marginLeft: 0,
        '& + .superset-button:not(.ant-btn-compact-item)': {
          marginLeft: theme.sizeUnit * 2,
        },
        '& > span > :first-of-type': {
          marginRight: firstChildMargin,
        },
        // Keyboard-focus ring. The extra class and :not(:disabled) match antd's
        // own selector and give this rule the higher specificity, so no
        // !important is needed.
        ...(!themeSetsRing && {
          '&.superset-button:not(:disabled):focus-visible': {
            outlineColor: antdToken.colorPrimary,
          },
        }),
        // Secondary button hover/active states via CSS
        ...(effectiveButtonStyle === 'secondary' &&
          !disabled &&
          getSecondaryButtonHoverStyles(theme)),
      }}
      icon={icon}
      {...restProps}
      style={
        secondaryStyle
          ? { ...secondaryStyle, ...restProps.style }
          : restProps.style
      }
    >
      {children}
    </AntdButton>
  );

  if (tooltip) {
    return (
      <Tooltip placement={placement} title={tooltip}>
        {/* wrap the button in a span so that the tooltip shows up
        when the button is disabled. */}
        {disabled ? (
          <span
            css={{
              cursor: 'not-allowed',
              '& > .superset-button': {
                marginLeft: theme.sizeUnit * 2,
              },
            }}
          >
            {button}
          </span>
        ) : (
          button
        )}
      </Tooltip>
    );
  }

  return button;
}

export const Button = forwardRef<HTMLElement, ButtonProps>(ButtonInner);

// The whole type surface, not just the two this module names: the published
// `components` namespace re-exports `./Button`, and `superset-ui-core`'s
// shim re-exports those names from the namespace, so anything missing here
// is missing from both.
export type * from './types';
export type { ButtonProps, OnClickHandler };
