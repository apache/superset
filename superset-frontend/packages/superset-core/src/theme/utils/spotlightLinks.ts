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
import type { SupersetTheme } from '../types';
import { getContrastRatio, MIN_TEXT_CONTRAST } from './contrast';

export type SpotlightLinkColors = {
  /** Link color at rest. */
  color: string;
  /** Link color while hovered. */
  hover: string;
  /** Link color while pressed. */
  active: string;
};

/**
 * Link colors for the dark `colorBgSpotlight` surface that tooltips and toasts
 * are drawn on, where a link color chosen for the page background can fall
 * below 4.5:1.
 *
 * A link color is kept when it reads on the surface. Otherwise the surface's
 * own text color (`colorTextLightSolid`) is used, unless that scores no better
 * than the link color, so a theme with a light spotlight surface keeps its
 * links. Translucent colors are scored as drawn, over the page.
 */
export function getSpotlightLinkColors(
  theme: Pick<
    SupersetTheme,
    | 'colorLink'
    | 'colorLinkHover'
    | 'colorLinkActive'
    | 'colorBgSpotlight'
    | 'colorTextLightSolid'
    | 'colorBgContainer'
  >,
): SpotlightLinkColors {
  const contrast = (candidate: string) =>
    getContrastRatio(candidate, theme.colorBgSpotlight, theme.colorBgContainer);
  const onSpotlight = (color: string) => {
    const own = contrast(color);
    return own >= MIN_TEXT_CONTRAST ||
      contrast(theme.colorTextLightSolid) <= own
      ? color
      : theme.colorTextLightSolid;
  };
  return {
    color: onSpotlight(theme.colorLink),
    hover: onSpotlight(theme.colorLinkHover),
    active: onSpotlight(theme.colorLinkActive),
  };
}
