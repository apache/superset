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
import { render, screen } from 'spec/helpers/testing-library';
import {
  Comparator,
  ConditionJoin,
  FormattingIcon,
  FORMATTING_ICON_OPTIONS,
  RenderFormattingIcon,
  getColorFormatters,
  getIconFormatters,
} from '../../src';

const data = [
  { a: 1, name: 'alpha', flag: true },
  { a: 10, name: 'beta', flag: false },
  { a: 20, name: 'gamma', flag: null },
];

const rule = (overrides = {}) => ({
  column: 'a',
  operator: Comparator.GreaterThan,
  targetValue: 5,
  icon: FormattingIcon.CaretUp,
  iconAlign: 'suffix' as const,
  ...overrides,
});

test('returns the rule icon only for values that meet the condition', () => {
  const [formatter] = getIconFormatters([rule()], data);

  expect(formatter.column).toBe('a');
  expect(formatter.iconAlign).toBe('suffix');
  expect(formatter.getIconFromValue(10)).toBe(FormattingIcon.CaretUp);
  expect(formatter.getIconFromValue(1)).toBeUndefined();
});

test('defaults the position to prefix', () => {
  const [formatter] = getIconFormatters([rule({ iconAlign: undefined })], data);

  expect(formatter.iconAlign).toBe('prefix');
});

test.each([
  [Comparator.LessThan, { targetValue: 5 }, [1], [10, 20]],
  [Comparator.Equal, { targetValue: 10 }, [10], [1, 20]],
  [
    Comparator.Between,
    { targetValueLeft: 5, targetValueRight: 15 },
    [10],
    [1, 20],
  ],
  [Comparator.None, {}, [1, 10, 20], []],
])('supports the %s operator', (operator, bounds, matching, notMatching) => {
  const [formatter] = getIconFormatters(
    [rule({ operator, targetValue: undefined, ...bounds })],
    data,
  );

  matching.forEach(value =>
    expect(formatter.getIconFromValue(value)).toBe(FormattingIcon.CaretUp),
  );
  notMatching.forEach(value =>
    expect(formatter.getIconFromValue(value)).toBeUndefined(),
  );
});

test('supports string and boolean operators', () => {
  const [begins] = getIconFormatters(
    [
      rule({
        column: 'name',
        operator: Comparator.BeginsWith,
        targetValue: 'al',
      }),
    ],
    data,
  );
  expect(begins.getIconFromValue('alpha')).toBe(FormattingIcon.CaretUp);
  expect(begins.getIconFromValue('beta')).toBeUndefined();

  const [isTrue] = getIconFormatters(
    [rule({ column: 'flag', operator: Comparator.IsTrue })],
    data,
  );
  expect(isTrue.getIconFromValue(true)).toBe(FormattingIcon.CaretUp);
  expect(isTrue.getIconFromValue(false)).toBeUndefined();
});

test('ignores rules without an icon or with the "none" icon', () => {
  expect(
    getIconFormatters(
      [
        rule({ icon: undefined }),
        rule({ icon: FormattingIcon.None }),
        rule({ column: undefined }),
      ],
      data,
    ),
  ).toEqual([]);
});

test('ignores rules that are missing their target value', () => {
  expect(getIconFormatters([rule({ targetValue: undefined })], data)).toEqual(
    [],
  );
  expect(
    getIconFormatters(
      [
        rule({
          operator: Comparator.Between,
          targetValueLeft: 1,
          targetValueRight: undefined,
        }),
      ],
      data,
    ),
  ).toEqual([]);
});

test('returns an empty list without rules', () => {
  expect(getIconFormatters(undefined, data)).toEqual([]);
});

test('an icon-only rule (no color) produces no color formatter', () => {
  const config = [rule({ colorScheme: undefined })];

  expect(getColorFormatters(config, data)).toEqual([]);
  expect(getIconFormatters(config, data)).toHaveLength(1);
});

test('a rule with both a color and an icon feeds both formatters', () => {
  const config = [rule({ colorScheme: '#FF0000' })];

  expect(getColorFormatters(config, data)).toHaveLength(1);
  expect(getIconFormatters(config, data)).toHaveLength(1);
});

test.each(FORMATTING_ICON_OPTIONS)('renders the %s icon', icon => {
  render(<RenderFormattingIcon icon={icon} />);

  expect(screen.getByTestId(`formatting-icon-${icon}`)).toBeInTheDocument();
});

test('renders nothing for the "none" icon', () => {
  const { container } = render(
    <RenderFormattingIcon icon={FormattingIcon.None} />,
  );

  expect(container).toBeEmptyDOMElement();
});

test('evaluates a rule with a second condition per row', () => {
  const [formatter] = getIconFormatters(
    [
      rule({
        additionalCondition: {
          column: 'name',
          operator: Comparator.BeginsWith,
          targetValue: 'g',
        },
        conditionJoin: ConditionJoin.And,
      }),
    ],
    data,
  );

  expect(formatter.getIconFromRow?.(data[1])).toBeUndefined();
  expect(formatter.getIconFromRow?.(data[2])).toBe(FormattingIcon.CaretUp);
});

test('supports operators that take no target value', () => {
  const [formatter] = getIconFormatters(
    [
      rule({
        column: 'flag',
        operator: Comparator.IsTrue,
        targetValue: undefined,
      }),
    ],
    data,
  );

  expect(formatter.getIconFromValue(true)).toBe(FormattingIcon.CaretUp);
  expect(formatter.getIconFromValue(false)).toBeUndefined();
});

test('returns the same formatters for unchanged rules and data', () => {
  const rules = [rule()];

  expect(getIconFormatters(rules, data)).toBe(getIconFormatters(rules, data));
});
