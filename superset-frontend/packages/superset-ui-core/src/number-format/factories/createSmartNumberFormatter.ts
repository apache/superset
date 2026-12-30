/*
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

import { formatLocale, FormatLocaleDefinition } from 'd3-format';
import NumberFormatter from '../NumberFormatter';
import NumberFormats from '../NumberFormats';
import { DEFAULT_D3_FORMAT } from '../D3FormatConfig';

function createValueFormatter(locale: Partial<FormatLocaleDefinition> = {}) {
  const d3Locale = formatLocale({ ...DEFAULT_D3_FORMAT, ...locale });
  const siFormatter = d3Locale.format('.3~s');
  const float2PointFormatter = d3Locale.format('.2~f');
  const float4PointFormatter = d3Locale.format('.4~f');

  return (value: number) => {
    if (value === 0) {
      return '0';
    }

    const absoluteValue = Math.abs(value);

    if (absoluteValue >= 999.995) {
      // Normal human beings are more familiar
      // with billion (B) than giga (G).
      return siFormatter(value).replace('G', 'B');
    }

    if (absoluteValue >= 1) {
      return float2PointFormatter(value);
    }

    if (absoluteValue >= 0.001) {
      return float4PointFormatter(value);
    }

    if (absoluteValue > 0.000001) {
      // A value just under 0.001 rounds up to 1000 micro at three significant
      // digits, which would read "1kµ", so show it as 0.001 instead. This
      // checks the rounded value rather than the text, which a locale's
      // `numerals` can change.
      if (Number((absoluteValue * 1000000).toPrecision(3)) >= 1000) {
        return float4PointFormatter(value);
      }

      return `${siFormatter(value * 1000000)}µ`;
    }

    return siFormatter(value);
  };
}

export default function createSmartNumberFormatter(
  config: {
    description?: string;
    signed?: boolean;
    id?: string;
    label?: string;
    locale?: Partial<FormatLocaleDefinition>;
  } = {},
) {
  const { description, signed = false, id, label, locale } = config;
  const getSign = signed ? (value: number) => (value > 0 ? '+' : '') : () => '';
  const formatValue = createValueFormatter(locale);

  return new NumberFormatter({
    description,
    formatFunc: value => `${getSign(value)}${formatValue(value)}`,
    id:
      id ??
      (signed ? NumberFormats.SMART_NUMBER_SIGNED : NumberFormats.SMART_NUMBER),
    label: label ?? 'Adaptive formatter',
  });
}
