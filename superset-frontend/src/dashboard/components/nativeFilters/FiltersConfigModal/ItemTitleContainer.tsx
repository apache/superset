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
import { forwardRef, useContext, useEffect, useRef, useState } from 'react';

import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import { Icons } from '@superset-ui/core/components/Icons';
import { Tooltip } from '@superset-ui/core/components';
import { useDndMonitor } from '@dnd-kit/core';
import {
  verticalListSortingStrategy,
  SortableContext,
} from '@dnd-kit/sortable';
import { FilterRemoval } from './types';
import { DraggableFilter } from './DraggableFilter';
import { HiddenFilterIdsContext } from './HiddenFilterIdsContext';
import { isHiddenNativeFiltersEnabled } from '../hiddenFilterUtils';

export const ItemTitle = styled.div`
  ${({ theme }) => `
      display: flex;
      align-items: center;
      padding: ${theme.sizeUnit * 2}px;
      border-radius: ${theme.borderRadius}px;
      cursor: pointer;
      &.active {
        color: ${theme.colorPrimaryActive};
        border-radius: ${theme.borderRadius}px;
        background-color: ${theme.colorPrimaryBg};
        span, .anticon {
          color: ${theme.colorIcon};
        }
      }
      &:hover {
        color: ${theme.colorPrimaryHover};
        span, .anticon {
          color: ${theme.colorPrimaryHover};
        }
      }
      &.errored div, &.errored .warning {
        color: ${theme.colorError};
      }
  `}
`;

const StyledWarning = styled(Icons.ExclamationCircleOutlined)`
  color: ${({ theme }) => theme.colorErrorText};
  &.anticon {
    margin-left: auto;
  }
`;

/**
 * A filter name on one line. The full name shows in a tooltip only when the
 * text is actually cut off, and the tooltip never takes pointer events, so it
 * cannot swallow a click meant for a neighbouring item.
 */
const TruncatedTitle = ({ title }: { title: string }) => {
  const ref = useRef<HTMLDivElement>(null);
  const [truncated, setTruncated] = useState(false);

  useEffect(() => {
    const element = ref.current;
    if (!element) {
      return undefined;
    }
    const measure = () =>
      setTruncated(element.scrollWidth > element.clientWidth);
    measure();
    if (typeof ResizeObserver === 'undefined') {
      return undefined;
    }
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [title]);

  return (
    <Tooltip
      title={truncated ? title : undefined}
      placement="right"
      styles={{ root: { pointerEvents: 'none' } }}
    >
      <div
        ref={ref}
        css={{
          minWidth: 0,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
      >
        {title}
      </div>
    </Tooltip>
  );
};

const Container = styled.div<{ isDragging: boolean }>`
  height: 100%;
  overflow-y: auto;
  ${({ isDragging }) =>
    isDragging &&
    `
    overflow: hidden;
  `}
`;

interface Props {
  getItemTitle: (itemId: string) => string;
  onChange: (itemId: string) => void;
  currentItemId: string;
  removedItems: Record<string, FilterRemoval>;
  onRemove: (id: string) => void;
  restoreItem: (id: string) => void;
  onRearrange: (dragIndex: number, targetIndex: number, itemId: string) => void;
  items: string[];
  erroredItems: string[];
  dataTestId?: string;
  deleteAltText?: string;
  dragType?: string;
  onCrossListDrop?: (
    sourceId: string,
    targetIndex: number,
    sourceType: 'filter' | 'customization',
  ) => void;
}

const ItemTitleContainer = forwardRef<HTMLDivElement, Props>(
  (
    {
      getItemTitle,
      onChange,
      onRemove,
      restoreItem,
      currentItemId,
      removedItems,
      items,
      erroredItems = [],
      dataTestId = 'item-title-container',
      deleteAltText = 'RemoveItem',
      dragType,
    },
    ref,
  ) => {
    const [isDragging, setIsDragging] = useState(false);
    const hiddenFilterIds = useContext(HiddenFilterIdsContext);
    const hiddenFiltersEnabled = isHiddenNativeFiltersEnabled();

    useDndMonitor({
      onDragStart: () => {
        setIsDragging(true);
      },
      onDragEnd: () => {
        setIsDragging(false);
      },
      onDragCancel: () => {
        setIsDragging(false);
      },
    });

    const renderComponent = (id: string) => {
      const isRemoved = !!removedItems[id];
      const isErrored = erroredItems.includes(id);
      const isActive = currentItemId === id;
      const classNames = [];
      if (isErrored) {
        classNames.push('errored');
      }
      if (isActive) {
        classNames.push('active');
      }
      return (
        <ItemTitle
          role="tab"
          key={`item-title-tab-${id}`}
          tabIndex={0}
          onClick={() => onChange(id)}
          className={classNames.join(' ')}
          aria-selected={isActive}
        >
          <div
            css={
              hiddenFiltersEnabled
                ? {
                    display: 'flex',
                    flex: 1,
                    minWidth: 0,
                    alignItems: 'center',
                  }
                : { display: 'flex', width: '100%', alignItems: 'center' }
            }
          >
            {hiddenFiltersEnabled ? (
              isRemoved ? (
                <div>{t('(Removed)')}</div>
              ) : (
                <TruncatedTitle title={getItemTitle(id)} />
              )
            ) : (
              <div
                css={{
                  alignItems: 'center',
                  display: 'flex',
                  wordBreak: 'break-all',
                }}
              >
                {isRemoved ? t('(Removed)') : getItemTitle(id)}
              </div>
            )}
            {hiddenFiltersEnabled && !isRemoved && hiddenFilterIds.has(id) && (
              <Tooltip
                title={t('Hidden from viewers')}
                styles={{ root: { pointerEvents: 'none' } }}
              >
                <Icons.EyeInvisibleOutlined
                  className="hidden-filter-marker"
                  iconSize="s"
                  css={css`
                    flex-shrink: 0;
                    margin-left: 8px;
                    opacity: 0.6;
                  `}
                  aria-label={t('Hidden from viewers')}
                />
              </Tooltip>
            )}
            {!removedItems[id] && isErrored && (
              <StyledWarning className="warning" iconSize="s" />
            )}
            {isRemoved && (
              <button
                type="button"
                css={css`
                  appearance: none;
                  border: none;
                  background: none;
                  padding: 0;
                  font: inherit;
                  align-self: flex-end;
                  margin-left: auto;
                `}
                data-test="undo-button"
                onClick={e => {
                  e.preventDefault();
                  restoreItem(id);
                }}
              >
                {t('Undo?')}
              </button>
            )}
          </div>
          <div
            css={{
              alignSelf: 'flex-start',
              marginLeft: 'auto',
              ...(hiddenFiltersEnabled ? { flexShrink: 0 } : {}),
            }}
          >
            {isRemoved ? null : (
              <Icons.DeleteOutlined
                iconSize="l"
                onClick={(event: React.MouseEvent<HTMLElement>) => {
                  event.stopPropagation();
                  onRemove(id);
                }}
                aria-label={deleteAltText}
              />
            )}
          </div>
        </ItemTitle>
      );
    };

    return (
      <Container data-test={dataTestId} ref={ref} isDragging={isDragging}>
        <SortableContext items={items} strategy={verticalListSortingStrategy}>
          {items.map((item, index) => (
            <DraggableFilter
              key={item}
              id={item}
              index={index}
              filterIds={[item]}
              dragType={dragType}
            >
              {renderComponent(item)}
            </DraggableFilter>
          ))}
        </SortableContext>
      </Container>
    );
  },
);

ItemTitleContainer.displayName = 'ItemTitleContainer';

export default ItemTitleContainer;
