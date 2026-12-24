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
import { useRef, useMemo, type ReactNode, type RefObject } from 'react';
import { useSortable } from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { DragContainer } from 'src/explore/components/controls/OptionControls';
import {
  OptionProps,
  OptionItemInterface,
} from 'src/explore/components/controls/DndColumnSelectControl/types';
import { Tooltip } from '@superset-ui/core/components';
import { StyledColumnOption } from 'src/explore/components/optionRenderers';
import { isAdhocColumn, type AdhocColumn } from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { ColumnMeta } from '@superset-ui/chart-controls';
import Option from './Option';

export const OptionLabel = styled.div`
  width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
`;

// Module scope keeps the component identity across renders; defining it inside
// OptionWrapper remounts the label on every render.

interface LabelContentProps {
  label?: string;
  tooltipTitle?: string;
  tooltipOverlay?: ReactNode;
  showTooltip: ReactNode;
}

function LabelContent({
  label,
  tooltipTitle,
  tooltipOverlay,
  showTooltip,
}: LabelContentProps) {
  if (!showTooltip) {
    return <span>{label}</span>;
  }
  if (tooltipOverlay) {
    return (
      <Tooltip overlay={tooltipOverlay}>
        <span>{label}</span>
      </Tooltip>
    );
  }
  return (
    <Tooltip title={tooltipTitle || label}>
      <span>{label}</span>
    </Tooltip>
  );
}

interface ColumnOptionProps {
  column?: ColumnMeta | AdhocColumn;
  labelRef: RefObject<HTMLDivElement | null>;
}

function ColumnOption({ column, labelRef }: ColumnOptionProps) {
  const transformedCol =
    column && isAdhocColumn(column)
      ? { verbose_name: column.label, expression: column.sqlExpression }
      : column;
  return (
    <StyledColumnOption
      column={transformedCol as ColumnMeta}
      labelRef={labelRef}
      showType
    />
  );
}

interface LabelProps {
  label?: string;
  column?: ColumnMeta | AdhocColumn;
  labelRef: RefObject<HTMLDivElement | null>;
  tooltipTitle?: string;
  tooltipOverlay?: ReactNode;
  showTooltip: ReactNode;
}

function Label({
  label,
  column,
  labelRef,
  tooltipTitle,
  tooltipOverlay,
  showTooltip,
}: LabelProps) {
  if (label) {
    return (
      <OptionLabel ref={labelRef}>
        <LabelContent
          label={label}
          tooltipTitle={tooltipTitle}
          tooltipOverlay={tooltipOverlay}
          showTooltip={showTooltip}
        />
      </OptionLabel>
    );
  }
  if (column) {
    return (
      <OptionLabel>
        <ColumnOption column={column} labelRef={labelRef} />
      </OptionLabel>
    );
  }
  return null;
}

export default function OptionWrapper(
  props: OptionProps & {
    type: string;
    onShiftOptions: (dragIndex: number, hoverIndex: number) => void;
  },
) {
  const {
    index,
    label,
    tooltipTitle,
    column,
    type,
    onShiftOptions,
    clickClose,
    withCaret,
    isExtra,
    datasourceWarningMessage,
    canDelete = true,
    tooltipOverlay,
    multiValueWarningMessage,
    partitionMapping,
    ...rest
  } = props;
  const labelRef = useRef<HTMLDivElement>(null);

  // Create a unique sortable ID for this item
  const sortableId = useMemo(() => `sortable-${type}-${index}`, [type, index]);

  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({
    id: sortableId,
    // Disable @dnd-kit's default FLIP layout animation: on drop it plays a
    // springy settle that reads as a confusing "bounce" for reordered pills.
    animateLayoutChanges: () => false,
    data: {
      type,
      dragIndex: index,
      onShiftOptions,
    } as OptionItemInterface & { onShiftOptions: typeof onShiftOptions },
  });

  const style = {
    // Translate only (no scaleX/scaleY) so variable-width pills slide into
    // place without morphing into their neighbor's size during reorder.
    transform: CSS.Translate.toString(transform),
    transition,
    opacity: isDragging ? 0.5 : 1,
  };

  const shouldShowTooltip =
    (!isDragging && tooltipTitle && label && tooltipTitle !== label) ||
    (!isDragging &&
      labelRef &&
      labelRef.current &&
      labelRef.current.scrollWidth > labelRef.current.clientWidth) ||
    (!isDragging && tooltipOverlay);

  return (
    <DragContainer
      ref={setNodeRef}
      style={style}
      {...attributes}
      {...listeners}
      {...rest}
    >
      <Option
        index={index}
        clickClose={clickClose}
        withCaret={withCaret}
        isExtra={isExtra}
        datasourceWarningMessage={datasourceWarningMessage}
        canDelete={canDelete}
        multiValueWarningMessage={multiValueWarningMessage}
        partitionMapping={partitionMapping}
      >
        <Label
          label={label}
          column={column}
          labelRef={labelRef}
          tooltipTitle={tooltipTitle}
          tooltipOverlay={tooltipOverlay}
          showTooltip={shouldShowTooltip}
        />
      </Option>
    </DragContainer>
  );
}
