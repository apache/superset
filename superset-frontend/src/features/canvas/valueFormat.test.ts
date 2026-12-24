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
  getValueFormatter,
  getNumberFormatter,
  getNumberFormatterRegistry,
  NumberFormats,
  getCurrencyLocale,
  setCurrencyLocale,
} from '@superset-ui/core';
import type { FieldMetadata } from './echarts/chartData';
import { exactFormat, valueFormatter } from './valueFormat';
import { formatMetric, columnNumberFormatter } from './dataRenderers';

const values = [10032628.85, 1200000, -1200000, 0];
test.each(['USD', 'EUR', 'AUTO', 'credits'])(
  'matches classic saved currency %s exactly',
  symbol => {
    const currency = { symbol, symbolPosition: 'suffix' };
    const field: FieldMetadata = {
      role: 'metric',
      d3format: '$,.3s',
      currency,
    };
    const classic = getValueFormatter(
      'revenue',
      { revenue: currency },
      { revenue: '$,.3s' },
      undefined,
      undefined,
    );
    // The tooltip keeps the saved currency, without the SI compaction.
    const exact = getValueFormatter(
      'revenue',
      { revenue: currency },
      { revenue: '$,' },
      undefined,
      undefined,
    );
    values.forEach(value => {
      expect(valueFormatter(field, NumberFormats.SMART_NUMBER)(value)).toBe(
        classic(value),
      );
      expect(formatMetric(value, 0, field)).toEqual({
        short: classic(value),
        full: exact(value),
      });
      expect(
        columnNumberFormatter('revenue', [], ['revenue'], field)(value),
      ).toBe(classic(value));
    });
  },
);

test('a compact saved format still leaves the exact figure for the tooltip', () => {
  const field: FieldMetadata = {
    role: 'metric',
    d3format: '$,.3s',
    currency: { symbol: 'USD', symbolPosition: 'prefix' },
  };
  const { short, full } = formatMetric(10032628.85, 0, field);
  expect(short).toBe('$ 10.0M');
  expect(full).toBe('$ 10,032,628.85');
  expect(formatMetric(1200000, 0, { role: 'metric', d3format: '.2s' })).toEqual(
    { short: '1.2M', full: '1,200,000' },
  );
  expect(
    formatMetric(1200000, 0, { role: 'metric', d3format: 'SMART_NUMBER' }),
  ).toEqual({ short: '1.2M', full: '1,200,000' });
});

test.each([
  [undefined, undefined],
  ['$,.3s', '$,.12~g'],
  ['.2s', ',.12~g'],
  ['+$~s', '+$,.12~g'],
  ['SMART_NUMBER', ','],
  ['SMART_NUMBER_SIGNED', '+,.12~g'],
  ['+.3s', '+,.12~g'],
  ['.1%', '.1%'],
  [',.2f', ',.2f'],
  ['DURATION', 'DURATION'],
])('exactFormat(%s) drops only compaction', (spec, expected) => {
  expect(exactFormat(spec)).toBe(expected);
});

test.each<[string, FieldMetadata['currency'], string]>([
  ['SMART_NUMBER_SIGNED', undefined, '+1,234.56'],
  ['+.3s', undefined, '+1,234.56'],
  // The currency formatter drops the `$` directive before formatting.
  ['+$,.3s', { symbol: 'USD' }, '$ +1,234.56'],
])(
  'the exact figure of a signed %s metric keeps its decimals',
  (d3format, currency, expected) => {
    // As the app's setupFormatters registers it.
    const registry = getNumberFormatterRegistry();
    registry.registerValue(
      '+,',
      getNumberFormatter(NumberFormats.INTEGER_SIGNED),
    );
    try {
      expect(
        formatMetric(1234.56, 0, { role: 'metric', d3format, currency }).full,
      ).toBe(expected);
    } finally {
      registry.remove('+,');
    }
  },
);

test('saved ratios keep their units in both parts of a metric tile', () => {
  expect(formatMetric(0.125, 0, { role: 'metric', d3format: '.1%' })).toEqual({
    short: '12.5%',
    full: '12.5%',
  });
});

test('legacy decimals override saved precision, while affixes suppress all inherited currency', () => {
  const field: FieldMetadata = {
    role: 'metric',
    d3format: '$,.3s',
    currency: { symbol: 'USD' },
  };
  expect(formatMetric(1200000, 2, field, true)).toEqual({
    short: '1,200,000.00',
    full: '1,200,000.00',
  });
  expect(formatMetric(1200000, 0, field, true)).toEqual({
    short: '1.2M',
    full: '1,200,000',
  });
  expect(formatMetric(null, 0, field)).toEqual({ short: '--', full: '--' });
  expect(
    formatMetric(1200000, 0, { ...field, currency: { symbol: 'AUTO' } }).short,
  ).toBe('1.20M');
});

test('missing metadata and dimension hints preserve neutral defaults', () => {
  const dimension: FieldMetadata = {
    role: 'dimension',
    d3format: '$.2s',
    currency: { symbol: 'USD' },
  };
  expect(formatMetric(1200000, 0, dimension)).toEqual(formatMetric(1200000));
  expect(
    columnNumberFormatter('year', [{ year: 2024 }], [], dimension)(2024),
  ).toBe('2,024');
});

test.each(['en-US', 'fr-FR', 'de-DE'])(
  'missing currency positions follow the classic locale %s',
  locale => {
    const previous = getCurrencyLocale();
    try {
      setCurrencyLocale(locale);
      const field: FieldMetadata = {
        role: 'metric',
        currency: { symbol: 'EUR' },
        d3format: ',.2f',
      };
      const classic = getValueFormatter(
        'revenue',
        { revenue: { symbol: 'EUR', symbolPosition: '' } },
        { revenue: ',.2f' },
        undefined,
        undefined,
      );
      expect(
        valueFormatter(field, NumberFormats.SMART_NUMBER)(10032628.85),
      ).toBe(classic(10032628.85));
    } finally {
      setCurrencyLocale(previous);
    }
  },
);

test.each([
  ['$,.f', '$,.4f'],
  ['$f', '$,d'],
])(
  'affixes suppress the whole registered alias %s without parsing it',
  (alias, canonical) => {
    const registry = getNumberFormatterRegistry();
    const previous = registry.has(alias) ? registry.get(alias) : undefined;
    registry.registerValue(alias, getNumberFormatter(canonical));
    try {
      expect(getNumberFormatter(alias)(1200000)).toContain('$');
      expect(
        formatMetric(1200000, 0, { role: 'metric', d3format: alias }, true),
      ).toEqual(formatMetric(1200000));
    } finally {
      registry.remove(alias);
      if (previous) registry.registerValue(alias, previous);
    }
  },
);

test.each([10032628.85, 1200000, -1200000, 0])(
  'explicit formats keep classic precedence for %s',
  value => {
    const field: FieldMetadata = {
      role: 'metric',
      d3format: ',.2f',
      currency: { symbol: 'EUR', symbolPosition: 'suffix' },
    };
    const currency = { symbol: 'USD', symbolPosition: 'prefix' };
    const classic = getValueFormatter(
      'revenue',
      { revenue: { symbol: 'EUR', symbolPosition: 'suffix' } },
      { revenue: ',.2f' },
      '.2s',
      currency,
    );
    expect(
      formatMetric(value, 3, field, false, {
        numberFormat: '.2s',
        currencyFormat: currency,
      }).short,
    ).toBe(classic(value));
  },
);

test('a compact widget number format also leaves the exact figure for the tooltip', () => {
  expect(
    formatMetric(1200000, 0, undefined, false, { numberFormat: '$.2s' }),
  ).toEqual({ short: '$1.2M', full: '$1,200,000' });
  expect(
    formatMetric(1200000, 0, undefined, false, { numberFormat: ',.2f' }),
  ).toEqual({ short: '1,200,000.00', full: '1,200,000.00' });
});

test('explicit AUTO and null stay neutral and legacy affixes suppress inherited formats', () => {
  const field: FieldMetadata = { role: 'metric', currency: { symbol: 'EUR' } };
  expect(
    formatMetric(1200000, 0, field, false, {
      numberFormat: '$.2s',
      currencyFormat: { symbol: 'AUTO' },
    }).short,
  ).toBe('1.2M');
  expect(
    formatMetric(null, 0, field, false, { numberFormat: '$.2s' }).short,
  ).toBe('--');
  expect(formatMetric(1200000, 2, field, true, {}).short).toBe('1,200,000.00');
});

test('explicit column null disables saved currency objects without changing number format', () => {
  expect(
    columnNumberFormatter(
      'count',
      [],
      ['count'],
      {
        role: 'metric',
        d3format: ',.0f',
        currency: { symbol: 'EUR' },
      },
      { currencyFormat: null },
    )(1200000),
  ).toBe('1,200,000');
});
