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
import { useMemo, useRef } from 'react';
import { ContextMenuFilters } from '@superset-ui/core';
import { TreeTransformedProps } from './types';
import Echart from '../components/Echart';
import { EventHandlers } from '../types';
import { getSelectedCrossFilterKeys } from '../utils/crossFilter';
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
  const { id: idColumn, name: nameColumn } = formData;
  // The click handler is bound until the next render. A second click reads
  // this ref, which is updated when the mask is emitted.
  const selectedKeysRef = useRef<string[]>([]);
  selectedKeysRef.current = getSelectedCrossFilterKeys(
    filterState?.selectedValues,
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
        if (!emitCrossFilters || !isTreeNodeDatum(event.data)) {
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
          coltypeMapping,
        }) as NonNullable<ContextMenuFilters['drillToDetail']>;
        onContextMenu(pointerEvent.clientX, pointerEvent.clientY, {
          drillToDetail: drillFilters,
          crossFilter: crossFilterFor(event.data),
          drillBy: {
            filters: drillFilters,
            groupbyFieldName: 'id',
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
    setDataMask,
  ]);

  return (
    <Echart
      refs={refs}
      height={height}
      width={width}
      echartOptions={echartOptions}
      eventHandlers={eventHandlers}
      vizType={formData.vizType}
    />
  );
}
