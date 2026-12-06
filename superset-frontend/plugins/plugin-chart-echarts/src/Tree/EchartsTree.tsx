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
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ContextMenuFilters } from '@superset-ui/core';
import { TreeTransformedProps } from './types';
import Echart from '../components/Echart';
import { EchartsHandler, EventHandlers } from '../types';
import { getSelectedCrossFilterKeys } from '../utils/crossFilter';
import {
  CollapsedChart,
  readCollapsedFlags,
  withCollapsedFlags,
} from './collapsed';
import {
  getTreeCrossFilterDataMask,
  getTreeDrillFilters,
  isTreeNodeDatum,
  TreeNodeDatum,
} from './crossFilter';

const noop = () => {};

type TreeEvent = {
  data?: unknown;
  event?: { stop: () => void; event: PointerEvent };
};

export default function EchartsTree(props: TreeTransformedProps) {
  const {
    echartOptions,
    height,
    refs,
    width,
    formData,
    emitCrossFilters,
    filterState,
    setDataMask = noop,
    onContextMenu,
    coltypeMapping,
  } = props;
  const { id: idColumn, name: nameColumn, initialTreeDepth } = formData;
  // Updated in the click handler so a second click does not wait for render.
  const selectedKeysRef = useRef<string[]>([]);
  useEffect(() => {
    selectedKeysRef.current = getSelectedCrossFilterKeys(
      filterState?.selectedValues,
    );
  }, [filterState?.selectedValues]);
  const [collapsedFlags, setCollapsedFlags] = useState(
    () => new Map<string, boolean>(),
  );
  // A new initial depth must win over flags captured from an earlier click.
  // Filter updates do not change this value, so those flags stay.
  useEffect(() => {
    setCollapsedFlags(new Map());
  }, [initialTreeDepth]);
  const echartRef = useRef<EchartsHandler | null>(null);

  const rememberCollapsed = useCallback(() => {
    const chart = echartRef.current?.getEchartInstance();
    if (chart) {
      setCollapsedFlags(readCollapsedFlags(chart as unknown as CollapsedChart));
    }
  }, []);

  const options = useMemo(
    () => withCollapsedFlags(echartOptions, collapsedFlags),
    [collapsedFlags, echartOptions],
  );

  const eventHandlers: EventHandlers = useMemo(() => {
    const crossFilterFor = (datum: TreeNodeDatum) =>
      getTreeCrossFilterDataMask({
        idColumn,
        idValue: datum.nodeId,
        nameColumn: nameColumn || undefined,
        nameValue: datum.nodeName,
        selectedKeys: selectedKeysRef.current,
        coltypeMapping,
      });

    return {
      click: (event: TreeEvent) => {
        if (!isTreeNodeDatum(event.data)) {
          return;
        }
        // The tree view toggles expand before this handler runs.
        rememberCollapsed();
        if (!emitCrossFilters) {
          return;
        }
        const { dataMask } = crossFilterFor(event.data);
        selectedKeysRef.current = getSelectedCrossFilterKeys(
          dataMask.filterState?.selectedValues,
        );
        setDataMask(dataMask);
      },
      contextmenu: (event: TreeEvent) => {
        if (!onContextMenu || !isTreeNodeDatum(event.data)) {
          return;
        }
        rememberCollapsed();
        event.event?.stop();
        const pointerEvent = event.event?.event;
        if (!pointerEvent) {
          return;
        }
        // IS NULL is unary. The menu types only binary operators, and both
        // drill paths forward `op` unchanged.
        const drillFilters = getTreeDrillFilters({
          idColumn,
          idValue: event.data.nodeId,
          nameColumn: nameColumn || undefined,
          nameValue: event.data.nodeName,
          coltypeMapping,
        }) as NonNullable<ContextMenuFilters['drillToDetail']>;
        onContextMenu(pointerEvent.clientX, pointerEvent.clientY, {
          drillToDetail: drillFilters,
          crossFilter: crossFilterFor(event.data),
          drillBy: {
            filters: drillFilters,
            groupbyFieldName: nameColumn ? 'name' : 'id',
          },
        });
      },
    };
  }, [
    coltypeMapping,
    emitCrossFilters,
    idColumn,
    nameColumn,
    onContextMenu,
    rememberCollapsed,
    setDataMask,
  ]);

  return (
    <Echart
      ref={echartRef}
      refs={refs}
      height={height}
      width={width}
      echartOptions={options}
      eventHandlers={eventHandlers}
      vizType={formData.vizType}
    />
  );
}
