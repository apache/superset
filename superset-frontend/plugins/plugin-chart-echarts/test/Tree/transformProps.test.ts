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
import { ChartProps } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import transformProps from '../../src/Tree/transformProps';
import { EchartsTreeChartProps } from '../../src/Tree/types';
import { OpacityEnum } from '../../src/constants';
import { getTreeCrossFilterKey } from '../../src/Tree/crossFilter';

describe('EchartsTree transformProps', () => {
  const formData = {
    colorScheme: 'bnbColors',
    datasource: '3__table',
    granularity_sqla: 'ds',
    metric: 'count',
    id: 'id_column',
    parent: 'relation_column',
    name: 'name_column',
    rootNodeId: '1',
  };
  const chartPropsConfig = {
    formData,
    width: 800,
    height: 600,
    theme: supersetTheme,
  };
  test('should transform when parent present before child', () => {
    const queriesData = [
      {
        colnames: ['id_column', 'relation_column', 'name_column', 'count'],
        data: [
          {
            id_column: '1',
            relation_column: null,
            name_column: 'root',
            count: 10,
          },
          {
            id_column: '2',
            relation_column: '1',
            name_column: 'first_child',
            count: 10,
          },
          {
            id_column: '3',
            relation_column: '2',
            name_column: 'second_child',
            count: 10,
          },
          {
            id_column: '4',
            relation_column: '3',
            name_column: 'third_child',
            count: 10,
          },
        ],
      },
    ];

    const chartProps = new ChartProps({ ...chartPropsConfig, queriesData });
    expect(transformProps(chartProps as EchartsTreeChartProps)).toEqual(
      expect.objectContaining({
        width: 800,
        height: 600,
        echartOptions: expect.objectContaining({
          series: expect.arrayContaining([
            expect.objectContaining({
              data: [
                {
                  name: 'root',
                  nodeId: '1',
                  nodeName: 'root',
                  children: [
                    {
                      name: 'first_child',
                      nodeId: '2',
                      nodeName: 'first_child',
                      value: 10,
                      children: [
                        {
                          name: 'second_child',
                          nodeId: '3',
                          nodeName: 'second_child',
                          value: 10,
                          children: [
                            {
                              name: 'third_child',
                              nodeId: '4',
                              nodeName: 'third_child',
                              value: 10,
                              children: [],
                            },
                          ],
                        },
                      ],
                    },
                  ],
                },
              ],
            }),
          ]),
        }),
      }),
    );
  });
  test('should transform when child is present before parent', () => {
    const queriesData = [
      {
        colnames: ['id_column', 'relation_column', 'name_column', 'count'],
        data: [
          {
            id_column: '1',
            relation_column: null,
            name_column: 'root',
            count: 10,
          },
          {
            id_column: '2',
            relation_column: '4',
            name_column: 'second_child',
            count: 20,
          },
          {
            id_column: '3',
            relation_column: '4',
            name_column: 'second_child',
            count: 30,
          },
          {
            id_column: '4',
            relation_column: '1',
            name_column: 'first_child',
            count: 40,
          },
        ],
      },
    ];

    const chartProps = new ChartProps({ ...chartPropsConfig, queriesData });
    expect(transformProps(chartProps as EchartsTreeChartProps)).toEqual(
      expect.objectContaining({
        width: 800,
        height: 600,
        echartOptions: expect.objectContaining({
          series: expect.arrayContaining([
            expect.objectContaining({
              data: [
                {
                  name: 'root',
                  nodeId: '1',
                  nodeName: 'root',
                  children: [
                    {
                      name: 'first_child',
                      nodeId: '4',
                      nodeName: 'first_child',
                      value: 40,
                      children: [
                        {
                          name: 'second_child',
                          nodeId: '2',
                          nodeName: 'second_child',
                          value: 20,
                          children: [],
                        },
                        {
                          name: 'second_child',
                          nodeId: '3',
                          nodeName: 'second_child',
                          value: 30,
                          children: [],
                        },
                      ],
                    },
                  ],
                },
              ],
            }),
          ]),
        }),
      }),
    );
  });
  test('ignore node if not attached to root', () => {
    const formData = {
      colorScheme: 'bnbColors',
      datasource: '3__table',
      granularity_sqla: 'ds',
      metric: 'count',
      id: 'id_column',
      parent: 'relation_column',
      name: 'name_column',
      rootNodeId: '2',
    };
    const chartPropsConfig = {
      formData,
      width: 800,
      height: 600,
      theme: supersetTheme,
    };
    const queriesData = [
      {
        colnames: ['id_column', 'relation_column', 'name_column', 'count'],
        data: [
          {
            id_column: '1',
            relation_column: null,
            name_column: 'root',
            count: 10,
          },
          {
            id_column: '2',
            relation_column: '1',
            name_column: 'first_child',
            count: 10,
          },
          {
            id_column: '3',
            relation_column: '2',
            name_column: 'second_child',
            count: 10,
          },
          {
            id_column: '4',
            relation_column: '3',
            name_column: 'third_child',
            count: 20,
          },
        ],
      },
    ];

    const chartProps = new ChartProps({ ...chartPropsConfig, queriesData });
    expect(transformProps(chartProps as EchartsTreeChartProps)).toEqual(
      expect.objectContaining({
        width: 800,
        height: 600,
        echartOptions: expect.objectContaining({
          series: expect.arrayContaining([
            expect.objectContaining({
              data: [
                {
                  name: 'first_child',
                  nodeId: '2',
                  nodeName: 'first_child',
                  children: [
                    {
                      name: 'second_child',
                      nodeId: '3',
                      nodeName: 'second_child',
                      value: 10,
                      children: [
                        {
                          name: 'third_child',
                          nodeId: '4',
                          nodeName: 'third_child',
                          value: 20,
                          children: [],
                        },
                      ],
                    },
                  ],
                },
              ],
            }),
          ]),
        }),
      }),
    );
  });
  test('should transform props if name column is not specified', () => {
    const formData = {
      colorScheme: 'bnbColors',
      datasource: '3__table',
      granularity_sqla: 'ds',
      metric: 'count',
      id: 'id_column',
      parent: 'relation_column',
      rootNodeId: '1',
    };
    const chartPropsConfig = {
      formData,
      width: 800,
      height: 600,
      theme: supersetTheme,
    };
    const queriesData = [
      {
        colnames: ['id_column', 'relation_column', 'count'],
        data: [
          {
            id_column: '1',
            relation_column: null,
            count: 10,
          },
          {
            id_column: '2',
            relation_column: '1',
            count: 10,
          },
          {
            id_column: '3',
            relation_column: '2',
            count: 10,
          },
          {
            id_column: '4',
            relation_column: '3',
            count: 20,
          },
        ],
      },
    ];

    const chartProps = new ChartProps({ ...chartPropsConfig, queriesData });
    expect(transformProps(chartProps as EchartsTreeChartProps)).toEqual(
      expect.objectContaining({
        width: 800,
        height: 600,
        echartOptions: expect.objectContaining({
          series: expect.arrayContaining([
            expect.objectContaining({
              data: [
                {
                  name: '1',
                  nodeId: '1',
                  children: [
                    {
                      name: '2',
                      nodeId: '2',
                      value: 10,
                      children: [
                        {
                          name: '3',
                          nodeId: '3',
                          value: 10,
                          children: [
                            {
                              name: '4',
                              nodeId: '4',
                              value: 20,
                              children: [],
                            },
                          ],
                        },
                      ],
                    },
                  ],
                },
              ],
            }),
          ]),
        }),
      }),
    );
  });
  test('should find root node with null parent when root node name is not provided', () => {
    const formData = {
      colorScheme: 'bnbColors',
      datasource: '3__table',
      granularity_sqla: 'ds',
      metric: 'count',
      id: 'id_column',
      parent: 'relation_column',
      name: 'name_column',
    };
    const chartPropsConfig = {
      formData,
      width: 800,
      height: 600,
      theme: supersetTheme,
    };
    const queriesData = [
      {
        colnames: ['id_column', 'relation_column', 'name_column', 'count'],
        data: [
          {
            id_column: '2',
            relation_column: '4',
            name_column: 'second_child',
            count: 20,
          },
          {
            id_column: '3',
            relation_column: '4',
            name_column: 'second_child',
            count: 30,
          },
          {
            id_column: '4',
            relation_column: '1',
            name_column: 'first_child',
            count: 40,
          },
          {
            id_column: '1',
            relation_column: null,
            name_column: 'root',
            count: 10,
          },
        ],
      },
    ];

    const chartProps = new ChartProps({ ...chartPropsConfig, queriesData });
    expect(transformProps(chartProps as EchartsTreeChartProps)).toEqual(
      expect.objectContaining({
        width: 800,
        height: 600,
        echartOptions: expect.objectContaining({
          series: expect.arrayContaining([
            expect.objectContaining({
              data: [
                {
                  name: 'root',
                  nodeId: '1',
                  nodeName: 'root',
                  children: [
                    {
                      name: 'first_child',
                      nodeId: '4',
                      nodeName: 'first_child',
                      value: 40,
                      children: [
                        {
                          name: 'second_child',
                          nodeId: '2',
                          nodeName: 'second_child',
                          value: 20,
                          children: [],
                        },
                        {
                          name: 'second_child',
                          nodeId: '3',
                          nodeName: 'second_child',
                          value: 30,
                          children: [],
                        },
                      ],
                    },
                  ],
                },
              ],
            }),
          ]),
        }),
      }),
    );
  });

  test('dims every node except the selected name', () => {
    const queriesData = [
      {
        colnames: ['id_column', 'relation_column', 'name_column', 'count'],
        data: [
          {
            id_column: '1',
            relation_column: null,
            name_column: 'root',
            count: 10,
          },
          {
            id_column: '2',
            relation_column: '1',
            name_column: 'first_child',
            count: 10,
          },
        ],
      },
    ];
    const chartProps = new ChartProps({
      ...chartPropsConfig,
      queriesData,
      emitCrossFilters: true,
      filterState: { selectedValues: [getTreeCrossFilterKey('first_child')] },
    });
    const { echartOptions } = transformProps(
      chartProps as EchartsTreeChartProps,
    );
    const [series] = echartOptions.series as {
      cursor?: string;
      data: {
        itemStyle?: { opacity?: number };
        children: { itemStyle?: { opacity?: number } }[];
      }[];
    }[];

    expect(series.cursor).toBe('pointer');
    expect(series.data[0].itemStyle?.opacity).toBe(OpacityEnum.SemiTransparent);
    expect(series.data[0].children[0].itemStyle).toBeUndefined();
  });

  test('does not dim nodes when cross-filtering is off', () => {
    const queriesData = [
      {
        colnames: ['id_column', 'relation_column', 'name_column', 'count'],
        data: [
          {
            id_column: '1',
            relation_column: null,
            name_column: 'root',
            count: 10,
          },
          {
            id_column: '2',
            relation_column: '1',
            name_column: 'first_child',
            count: 10,
          },
        ],
      },
    ];
    const chartProps = new ChartProps({
      ...chartPropsConfig,
      queriesData,
      emitCrossFilters: false,
      filterState: { selectedValues: [getTreeCrossFilterKey('first_child')] },
    });
    const { echartOptions } = transformProps(
      chartProps as EchartsTreeChartProps,
    );
    const [series] = echartOptions.series as {
      data: { itemStyle?: { opacity?: number } }[];
    }[];

    expect(series.data[0].itemStyle).toBeUndefined();
  });

  test('uses the remaining node when the configured root was filtered out', () => {
    const queriesData = [
      {
        colnames: ['id_column', 'relation_column', 'name_column', 'count'],
        data: [
          {
            id_column: '7',
            relation_column: '2',
            name_column: 'San Francisco',
            count: 8,
          },
        ],
      },
    ];
    const chartProps = new ChartProps({
      ...chartPropsConfig,
      queriesData,
    });
    const { echartOptions } = transformProps(
      chartProps as EchartsTreeChartProps,
    );
    const [series] = echartOptions.series as {
      data: { name?: string; nodeId?: string; children?: unknown[] }[];
    }[];

    expect(series.data).toHaveLength(1);
    expect(series.data[0].name).toBe('San Francisco');
    expect(series.data[0].nodeId).toBe('7');
    expect(series.data[0].children).toEqual([]);
  });

  test('keeps every group when drill by splits one id', () => {
    const queriesData = [
      {
        colnames: ['id_column', 'relation_column', 'name_column', 'count'],
        data: [
          {
            id_column: '7',
            relation_column: '2',
            name_column: 'Sales',
            count: 3,
          },
          {
            id_column: '7',
            relation_column: '2',
            name_column: 'Support',
            count: 5,
          },
        ],
      },
    ];
    const chartProps = new ChartProps({
      ...chartPropsConfig,
      queriesData,
    });
    const { echartOptions } = transformProps(
      chartProps as EchartsTreeChartProps,
    );
    const [series] = echartOptions.series as {
      initialTreeDepth?: number;
      data: {
        name?: string;
        symbol?: string;
        children?: { name?: string }[];
      }[];
    }[];

    expect(series.data).toHaveLength(1);
    expect(series.data[0].name).toBe('');
    expect(series.data[0].symbol).toBe('none');
    expect(series.data[0].children?.map(node => node.name)).toEqual([
      'Sales',
      'Support',
    ]);
    expect(series.initialTreeDepth).toBe(3);
  });
});
