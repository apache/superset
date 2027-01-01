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
import { useEffect, useState } from 'react';
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import FilterBarRenderer from './FilterBarRenderer';
import { useFilterPublisher } from './filterBar';

/**
 * A filter as the bar sees one: a value, published through the hook from an
 * effect on mount and on every change, as the real filter renderers do.
 */
function FakeFilter({
  nodeId,
  setFilterValue,
}: {
  nodeId: string;
  setFilterValue: (value: unknown) => void;
}) {
  const [value, setValue] = useState('default');
  const publish = useFilterPublisher(nodeId, setFilterValue, () =>
    setValue(''),
  );
  useEffect(() => {
    publish(value || null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
  return (
    <input
      aria-label={nodeId}
      value={value}
      onChange={event => setValue(event.target.value)}
    />
  );
}

const bar = (
  props: Record<string, unknown>,
  filters: Record<string, (value: unknown) => void>,
) =>
  ({
    canvasId: 1,
    nodeId: 'filters',
    widgetType: 'filter.bar',
    props,
    filters: [],
    crossFilters: [],
    refreshKey: 0,
    childNodes: [],
    renderGrid: () => (
      <>
        {Object.entries(filters).map(([nodeId, setFilterValue]) => (
          <FakeFilter
            key={nodeId}
            nodeId={nodeId}
            setFilterValue={setFilterValue}
          />
        ))}
      </>
    ),
  }) as unknown as CanvasRendererProps;

test('an immediate bar publishes every change and shows no buttons', async () => {
  const region = jest.fn();
  render(
    <FilterBarRenderer {...bar({ applyMode: 'immediate' }, { region })} />,
  );

  expect(screen.queryByText('Apply')).not.toBeInTheDocument();
  await userEvent.type(screen.getByLabelText('region'), '!');
  expect(region).toHaveBeenLastCalledWith('default!');
});

test('a manual bar publishes defaults, then waits for Apply', async () => {
  const region = jest.fn();
  const when = jest.fn();
  render(
    <FilterBarRenderer {...bar({ applyMode: 'manual' }, { region, when })} />,
  );

  // Defaults apply when the bar opens, as a dashboard's do.
  expect(region).toHaveBeenCalledWith('default');
  expect(when).toHaveBeenCalledWith('default');
  const apply = screen.getByRole('button', { name: 'Apply' });
  expect(apply).toBeDisabled();

  await userEvent.type(screen.getByLabelText('region'), '!');
  expect(region).toHaveBeenCalledTimes(1);
  expect(apply).toBeEnabled();

  await userEvent.click(apply);
  expect(region).toHaveBeenLastCalledWith('default!');
  // An unchanged filter is re-sent as it is; nothing is lost or invented.
  expect(when).toHaveBeenLastCalledWith('default');
  expect(apply).toBeDisabled();
});

test('typing a value back to what is published leaves nothing to apply', async () => {
  const region = jest.fn();
  render(<FilterBarRenderer {...bar({ applyMode: 'manual' }, { region })} />);
  const apply = screen.getByRole('button', { name: 'Apply' });

  await userEvent.type(screen.getByLabelText('region'), '!');
  expect(apply).toBeEnabled();
  await userEvent.type(screen.getByLabelText('region'), '{backspace}');
  expect(apply).toBeDisabled();
});

test('Clear all empties every filter and publishes that at once', async () => {
  const region = jest.fn();
  render(<FilterBarRenderer {...bar({ applyMode: 'manual' }, { region })} />);

  await userEvent.click(screen.getByRole('button', { name: 'Clear all' }));
  expect(screen.getByLabelText('region')).toHaveValue('');
  expect(region).toHaveBeenLastCalledWith(null);
  expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled();
});
