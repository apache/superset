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

import { JsonObject, QueryFormData } from '@superset-ui/core';
import { Constants } from '@superset-ui/core/components';
import { render } from '@testing-library/react';
import {
  createTooltipContent,
  createHandlebarsTooltipData,
  CommonTooltipRows,
} from './tooltipUtils';
import { NULL_CATEGORY_KEY } from '../utils';

test('category row shows the null category as N/A, matching the legend', () => {
  const { container } = render(
    <>
      {CommonTooltipRows.category({ object: { cat_color: NULL_CATEGORY_KEY } })}
    </>,
  );

  expect(container.textContent).toContain(Constants.NULL_DISPLAY);
  expect(container.textContent).not.toContain(NULL_CATEGORY_KEY);
});

test('buildFieldBasedTooltipItems does not append configured metric when tooltip_contents already has string metric', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_polygon',
    tooltip_contents: ['sum__value'],
    metric: 'sum__value',
  } as QueryFormData;

  const hoverData = {
    object: {
      sum__value: 10,
      metric: 10,
    },
  } as JsonObject;

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(content(hoverData));

  const metricRows =
    container.textContent?.match(/sum__value:\s*10/g)?.length || 0;

  expect(metricRows).toBe(1);
});

test('buildFieldBasedTooltipItems appends configured metric when tooltip_contents does not include it', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_polygon',
    tooltip_contents: ['name'],
    metric: 'sum__value',
  } as QueryFormData;

  const hoverData = {
    object: {
      name: 'North',
      metric: 10,
    },
  } as JsonObject;

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(content(hoverData));

  expect(container.textContent).toContain('name: North');
  expect(container.textContent).toContain('sum__value: 10');
});

test('buildFieldBasedTooltipItems preserves zero configured metric fallback value', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_polygon',
    tooltip_contents: ['name'],
    metric: 'sum__value',
  } as QueryFormData;

  const hoverData = {
    object: {
      name: 'North',
      metric: 0,
    },
  } as JsonObject;

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(content(hoverData));

  expect(container.textContent).toContain('name: North');
  expect(container.textContent).toContain('sum__value: 0');
});

test.each([[undefined], [['cat_color']]])(
  'handlebars data shows the null category as N/A (tooltip_contents=%j)',
  tooltipContents => {
    const formData = {
      datasource: '1__table',
      viz_type: 'deck_scatter',
      tooltip_contents: tooltipContents,
    } as QueryFormData;

    const data = createHandlebarsTooltipData(
      { object: { cat_color: NULL_CATEGORY_KEY } },
      formData,
    );

    expect(data.cat_color).toBe(Constants.NULL_DISPLAY);
  },
);

test('field-based tooltip shows the null category as N/A', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_scatter',
    tooltip_contents: ['cat_color'],
  } as QueryFormData;

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(
    content({ object: { cat_color: NULL_CATEGORY_KEY } }),
  );

  expect(container.textContent).toContain(Constants.NULL_DISPLAY);
  expect(container.textContent).not.toContain(NULL_CATEGORY_KEY);
});

test('handlebars data leaves a non-sentinel cat_color value untouched', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_scatter',
  } as QueryFormData;

  const data = createHandlebarsTooltipData(
    { object: { cat_color: ['A', 'B'] } },
    formData,
  );

  expect(data.cat_color).toEqual(['A', 'B']);
});

test('field-based tooltip shows 0 and false values', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_vector_tile',
    tooltip_contents: ['visitors', 'open'],
  } as QueryFormData;

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(
    content({ object: { visitors: 0, open: false } }),
  );

  expect(container.textContent).toContain('visitors: 0');
  expect(container.textContent).toContain('open: false');
});

test('screengrid tooltip lists the values of every point in the cell', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_screengrid',
    tooltip_contents: ['name'],
  } as QueryFormData;

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(
    content({
      object: {
        points: [{ name: 'Cafe' }, { name: 'Deli' }, { name: 'Bakery' }],
      },
    }),
  );

  expect(container.textContent).toContain('name: Cafe, Deli, Bakery');
});

test('screengrid tooltip lists every point value when the first is 0', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_screengrid',
    tooltip_contents: ['visitors'],
  } as QueryFormData;

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(
    content({ object: { points: [{ visitors: 0 }, { visitors: 5 }] } }),
  );

  expect(container.textContent).toContain('visitors: 0, 5');
});

test('tooltips show the value of a selected metric, including 0', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_scatter',
    tooltip_contents: [{ item_type: 'metric', metric_name: 'sum__sales' }],
  } as QueryFormData;
  const hoverData = { object: { metric: 0, extraProps: { sum__sales: 0 } } };

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(content(hoverData));

  expect(container.textContent).toBe('sum__sales: 0');
  expect(createHandlebarsTooltipData(hoverData, formData)).toHaveProperty(
    'sum__sales',
    0,
  );
});

test('tooltips do not show the size metric under the name of another metric', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_scatter',
    tooltip_contents: [{ item_type: 'metric', metric_name: 'avg__price' }],
  } as QueryFormData;
  const hoverData = {
    object: { metric: 300, extraProps: { sum__sales: 300 } },
  };

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(content(hoverData));

  expect(container.textContent).toBe('');
  expect(createHandlebarsTooltipData(hoverData, formData)).not.toHaveProperty(
    'avg__price',
  );
});

test('the configured metric row shows the metric, not a layer prop of the same name', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_path',
    tooltip_contents: ['name'],
    metric: 'width',
  } as QueryFormData;
  const hoverData = {
    object: { name: 'North', width: 20, extraProps: { width: 200 } },
  };

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(content(hoverData));

  expect(container.textContent).toBe('name: Northwidth: 200');
});

test('tooltips show the value of a column, not a layer prop of the same name', () => {
  const formData = {
    datasource: '1__table',
    viz_type: 'deck_path',
    tooltip_contents: [
      'width',
      { item_type: 'column', column_name: 'timestamp' },
    ],
  } as QueryFormData;
  const hoverData = {
    object: {
      width: 20,
      timestamp: 1,
      extraProps: { width: 9, timestamp: null },
    },
  };

  const content = createTooltipContent(formData, () => <div>default</div>);
  const { container } = render(content(hoverData));

  expect(container.textContent).toBe('width: 9');
  expect(createHandlebarsTooltipData(hoverData, formData)).toMatchObject({
    width: 9,
    timestamp: '',
  });
});
