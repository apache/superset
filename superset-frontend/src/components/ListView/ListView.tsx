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
import { t } from '@apache-superset/core/translation';
import { Alert } from '@apache-superset/core/components';
import { css, styled } from '@apache-superset/core/theme';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  ReactNode,
} from 'react';
import cx from 'classnames';
import { Row } from 'react-table';
import TableCollection, {
  type ListViewColumn,
} from '@superset-ui/core/components/TableCollection';
import BulkTagModal from 'src/features/tags/BulkTagModal';
import {
  Button,
  Tooltip,
  Drawer,
  Icons,
  EmptyState,
  Loading,
  Pagination,
  type EmptyStateProps,
} from '@superset-ui/core/components';
import CardCollection from './CardCollection';
import FilterControls from './Filters';
import { CardSortSelect } from './CardSortSelect';
import {
  ListViewFetchDataConfig as FetchDataConfig,
  ListViewFilters as Filters,
  SortColumn,
  CardSortSelectOption,
  ViewModeType,
} from './types';
import { ListViewError, useListViewState } from './utils';
import useListViewStatePersistence from './useListViewStatePersistence';

const ListViewStyles = styled.div`
  ${({ theme }) => `
    text-align: center;
    background-color: ${theme.colorBgLayout};
    padding-top: ${theme.paddingXS}px;

    .superset-list-view {
      text-align: left;
      border-radius: 4px 0;
      margin: 0 ${theme.sizeUnit * 4}px;

      .header {
        display: flex;
        align-items: center;
        padding-bottom: ${theme.sizeUnit * 4}px;

        & .controls {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          column-gap: ${theme.sizeUnit * 2}px;
          row-gap: ${theme.sizeUnit * 2}px;

          /* Search input — fixed width/height matching pill height, label hidden */
          [data-test='search-filter-container'] {
            width: ${theme.sizeUnit * 44}px;
            flex-shrink: 0;
            height: ${theme.controlHeight}px;
            align-self: center;
            /* Hide the FormLabel Flex wrapper entirely so it doesn't affect
               the column's justify-content centering calculation. */
            > .ant-flex {
              display: none;
            }
            label {
              display: none;
            }
            .ant-input-affix-wrapper {
              width: 100%;
              height: 100%;
            }
          }

          /* Select filter pill wrappers — make them proper flex items so the
             inline-flex button inside doesn't introduce line-box quirks. */
          [data-test='select-filter-container'] {
            display: flex;
            align-items: center;
            align-self: center;
          }
        }
      }

      .body.empty table {
        margin-bottom: 0;
      }

      .body {
        overflow-x: auto;
        overflow-y: hidden;
      }

      .ant-empty {
        .ant-empty-image {
          height: auto;
        }
      }
    }

    .pagination-container {
      display: flex;
      flex-direction: column;
      justify-content: center;
      margin-bottom: ${theme.sizeUnit * 4}px;
    }

    .row-count-container {
      margin-top: ${theme.sizeUnit * 2}px;
      color: ${theme.colorText};
      text-align: center;
    }
  `}
`;

const FullPageLoadingWrapper = styled.div`
  ${({ theme }) => `
    display: flex;
    align-items: center;
    justify-content: center;
    min-height: 50vh;
    padding: ${theme.sizeUnit * 16}px;
  `}
`;

const BulkSelectWrapper = styled(Alert)`
  ${({ theme }) => `
    border-radius: 0;
    margin-bottom: 0;
    color: ${theme.colorText};
    background-color: ${theme.colorPrimaryBg};

    .selectedCopy {
      display: inline-block;
      padding: ${theme.sizeUnit * 2}px 0;
    }

    .deselect-all, .tag-btn {
      color: ${theme.colorPrimary};
      margin-left: ${theme.sizeUnit * 4}px;
    }

    .divider {
      margin: ${`${-theme.sizeUnit * 2}px 0 ${-theme.sizeUnit * 2}px ${theme.sizeUnit * 4}px`};
      width: 1px;
      height: ${theme.sizeUnit * 8}px;
      display: inline-flex;
      vertical-align: middle;
      position: relative;
    }

    .ant-alert-close-icon {
      margin-top: ${theme.sizeUnit * 1.5}px;
    }
  `}
`;

const ViewModeContainer = styled.div`
  ${({ theme }) => `
    padding-right: ${theme.sizeUnit * 4}px;
    white-space: nowrap;
    display: inline-block;

    .toggle-button {
      appearance: none;
      border: none;
      background: none;
      font: inherit;
      display: inline-block;
      border-radius: ${theme.borderRadius}px;
      padding: ${theme.sizeUnit}px;
      padding-bottom: ${theme.sizeUnit * 0.5}px;
      cursor: pointer;

      &:first-of-type {
        margin-right: ${theme.sizeUnit * 2}px;
      }
    }

    .active {
      background-color: ${theme.colorText};

      svg {
        color: ${theme.colorBgLayout};
      }
    }
  `}
`;

const inlineTextButtonCss = css`
  appearance: none;
  border: none;
  background: none;
  padding: 0;
  font: inherit;
  cursor: pointer;
`;

const ClearAllButton = styled.button`
  ${({ theme }) => `
    background: none;
    border: none;
    padding: 0 ${theme.sizeUnit}px;
    color: ${theme.colorPrimary};
    font-size: ${theme.fontSizeSM}px;
    cursor: pointer;
    white-space: nowrap;
    line-height: ${theme.controlHeight}px;

    &:hover:not(:disabled) {
      color: ${theme.colorPrimaryHover};
      text-decoration: underline;
    }

    &:disabled {
      color: ${theme.colorTextDisabled};
      cursor: not-allowed;
    }
  `}
`;

const EmptyWrapper = styled.div`
  ${({ theme }) => `
    padding: ${theme.sizeUnit * 40}px 0;
    width: 100%;

    &.table {
      background: ${theme.colorBgContainer};
    }
  `}
`;

const MobileFilterDrawerContent = styled.div`
  ${({ theme }) => `
    display: flex;
    flex-direction: column;
    gap: ${theme.sizeUnit * 4}px;
    padding: ${theme.sizeUnit * 2}px;

    /* Make filter inputs stack vertically and full-width */
    > * {
      width: 100%;
    }

    /* Override inline filter styling for vertical layout */
    .filter-container {
      width: 100%;
    }

    input[type="text"],
    .ant-select {
      width: 100% !important;
    }
  `}
`;

const ViewModeToggle = ({
  mode,
  setMode,
}: {
  mode: 'table' | 'card';
  setMode: (mode: 'table' | 'card') => void;
}) => (
  <ViewModeContainer>
    <Tooltip title={t('Grid view')}>
      <button
        type="button"
        aria-pressed={mode === 'card'}
        aria-label={t('Grid view')}
        onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
          e.currentTarget.blur();
          setMode('card');
        }}
        className={cx('toggle-button', { active: mode === 'card' })}
      >
        <Icons.AppstoreOutlined iconSize="xl" />
      </button>
    </Tooltip>
    <Tooltip title={t('List view')}>
      <button
        type="button"
        aria-pressed={mode === 'table'}
        aria-label={t('List view')}
        onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
          e.currentTarget.blur();
          setMode('table');
        }}
        className={cx('toggle-button', { active: mode === 'table' })}
      >
        <Icons.UnorderedListOutlined iconSize="xl" />
      </button>
    </Tooltip>
  </ViewModeContainer>
);
export type { ListViewColumn };

export interface ListViewProps<T extends object = any> {
  columns: ListViewColumn<T>[];
  data: T[];
  count: number;
  pageSize: number;
  fetchData: (conf: FetchDataConfig) => void;
  refreshData: () => void;
  addSuccessToast: (msg: string) => void;
  addDangerToast: (msg: string) => void;
  loading: boolean;
  className?: string;
  initialSort?: SortColumn[];
  filters?: Filters;
  bulkActions?: Array<{
    key: string;
    name: ReactNode;
    onSelect: (rows: T[]) => void;
    type?: 'primary' | 'secondary' | 'danger';
    hidden?: (rows: T[]) => boolean;
  }>;
  bulkSelectEnabled?: boolean;
  disableBulkSelect?: () => void;
  renderBulkSelectCopy?: (selects: Row<T>[]) => ReactNode;
  renderCard?: (row: T & { loading: boolean }) => ReactNode;
  cardSortSelectOptions?: Array<CardSortSelectOption>;
  defaultViewMode?: ViewModeType;
  forceViewMode?: ViewModeType;
  highlightRowId?: number;
  /** Highlight arbitrary rows by predicate on the mapped record (e.g. by uuid). */
  isRowHighlighted?: (record: Record<string, unknown>) => boolean;
  showThumbnails?: boolean;
  emptyState?: EmptyStateProps;
  columnsForWrapText?: string[];
  enableBulkTag?: boolean;
  bulkTagResourceName?: string;
  /** Optional ref exposed to callers for programmatic filter control. */
  filtersRef?: React.RefObject<{
    clearFilters: () => void;
    clearFilterById: (id: string) => void;
  } | null>;
  /** Optional expandable row configuration, passed through to antd Table. */
  expandable?: Record<string, unknown>;
  /** Content rendered between the filter bar and the table/card body. */
  headerContent?: ReactNode;
  /** Whether mobile filters drawer is open (controlled externally) */
  mobileFiltersOpen?: boolean;
  /** Callback to set mobile filters drawer open state */
  setMobileFiltersOpen?: (open: boolean) => void;
  /** Title for the mobile filters drawer */
  mobileFiltersDrawerTitle?: string;
  /**
   * Remember this list's filters, sort, page and view mode for the browser
   * tab's session under this key, and restore them when the page is opened
   * without list state in its URL. See useListViewStatePersistence.
   */
  stateStorageKey?: string;
}

function ListViewContent<T extends object = any>({
  columns,
  data,
  count,
  pageSize: initialPageSize,
  fetchData,
  refreshData,
  loading,
  initialSort = [],
  className = '',
  filters = [],
  bulkActions = [],
  bulkSelectEnabled = false,
  disableBulkSelect = () => {},
  renderBulkSelectCopy = selected => t('%s Selected', selected.length),
  renderCard,
  showThumbnails,
  cardSortSelectOptions,
  defaultViewMode = 'card',
  forceViewMode,
  highlightRowId,
  isRowHighlighted,
  emptyState,
  columnsForWrapText,
  enableBulkTag = false,
  bulkTagResourceName,
  filtersRef,
  expandable,
  headerContent,
  addSuccessToast,
  addDangerToast,
  mobileFiltersOpen = false,
  setMobileFiltersOpen,
  mobileFiltersDrawerTitle,
}: ListViewProps<T>) {
  const {
    getTableProps,
    getTableBodyProps,
    headerGroups,
    rows,
    prepareRow,
    pageCount = 1,
    gotoPage,
    applyFilterValue,
    setSortBy,
    selectedFlatRows,
    toggleAllRowsSelected,
    setViewMode,
    state: { pageIndex, pageSize, internalFilters, sortBy, viewMode },
    query,
  } = useListViewState({
    columns,
    count,
    data,
    fetchData,
    initialPageSize,
    initialSort,
    initialFilters: filters,
    renderCard: Boolean(renderCard),
    defaultViewMode,
    forceViewMode,
  });
  const allowBulkTagActions = bulkTagResourceName && enableBulkTag;
  const filterable = Boolean(filters.length);
  if (filterable) {
    const columnAccessors = columns.reduce<Record<string, boolean>>(
      (acc, col) => ({ ...acc, [String(col.id || col.accessor)]: true }),
      {},
    );
    filters.forEach(f => {
      if (!columnAccessors[f.id]) {
        throw new ListViewError(
          `Invalid filter config, ${f.id} is not present in columns`,
        );
      }
    });
  }

  const filterControlsRef = useRef<{
    clearFilters: () => void;
    clearFilterById: (id: string) => void;
  }>(null);

  const hasActiveFilters = internalFilters.some(f => {
    if (f.value === null || f.value === undefined || f.value === '')
      return false;
    if (Array.isArray(f.value))
      return f.value.some(v => v !== null && v !== undefined && v !== '');
    return true;
  });

  // Wire the optional external filtersRef to our internal filterControlsRef.
  // useLayoutEffect fires synchronously after DOM mutations, guaranteeing the
  // ref is populated before the first paint and after every update.
  useLayoutEffect(() => {
    if (filtersRef) {
      (
        filtersRef as React.MutableRefObject<typeof filterControlsRef.current>
      ).current = filterControlsRef.current;
    }
  });

  const handleClearFilterControls = useCallback(() => {
    if (query.filters) {
      filterControlsRef.current?.clearFilters();
    }
  }, [query.filters]);

  const cardViewEnabled = Boolean(renderCard);
  const [showBulkTagModal, setShowBulkTagModal] = useState<boolean>(false);

  useEffect(() => {
    // discard selections if bulk select is disabled
    if (!bulkSelectEnabled) toggleAllRowsSelected(false);
  }, [bulkSelectEnabled, toggleAllRowsSelected]);

  useEffect(() => {
    if (!loading && pageIndex > pageCount - 1 && pageCount > 0) {
      gotoPage(0);
    }
  }, [gotoPage, loading, pageCount, pageIndex]);

  return (
    <ListViewStyles>
      {allowBulkTagActions && (
        <BulkTagModal
          show={showBulkTagModal}
          selected={selectedFlatRows}
          refreshData={refreshData}
          resourceName={bulkTagResourceName}
          addSuccessToast={addSuccessToast}
          addDangerToast={addDangerToast}
          onHide={() => setShowBulkTagModal(false)}
        />
      )}
      <div data-test={className} className={`superset-list-view ${className} `}>
        <div className="header">
          {cardViewEnabled && !forceViewMode && (
            <ViewModeToggle mode={viewMode} setMode={setViewMode} />
          )}
          <div className="controls" data-test="filters-select">
            {/* When a mobile drawer callback is provided, filters and sort
                render inside the drawer instead of inline. Only one
                FilterControls instance is ever mounted, so filtersRef and
                filterControlsRef always point at the visible instance. */}
            {filterable && !setMobileFiltersOpen && (
              <FilterControls
                ref={filterControlsRef}
                filters={filters}
                internalFilters={internalFilters}
                updateFilterValue={applyFilterValue}
              />
            )}
            {viewMode === 'card' &&
              cardSortSelectOptions &&
              !setMobileFiltersOpen && (
                <CardSortSelect
                  key={JSON.stringify(sortBy)}
                  initialSort={sortBy}
                  onChange={(value: SortColumn[]) => setSortBy(value)}
                  options={cardSortSelectOptions}
                />
              )}
            {filterable && !setMobileFiltersOpen && (
              <Tooltip
                title={!hasActiveFilters ? t('No filters applied') : undefined}
              >
                <span>
                  <ClearAllButton
                    type="button"
                    disabled={!hasActiveFilters}
                    onClick={() => filterControlsRef.current?.clearFilters()}
                  >
                    {t('Clear all')}
                  </ClearAllButton>
                </span>
              </Tooltip>
            )}
          </div>
        </div>
        {headerContent}
        <div className={`body ${rows.length === 0 ? 'empty' : ''} `}>
          {bulkSelectEnabled && (
            <BulkSelectWrapper
              data-test="bulk-select-controls"
              type="info"
              closable
              showIcon={false}
              onClose={disableBulkSelect}
              message={
                <>
                  <div className="selectedCopy" data-test="bulk-select-copy">
                    {renderBulkSelectCopy(selectedFlatRows)}
                  </div>
                  {Boolean(selectedFlatRows.length) && (
                    <>
                      <button
                        type="button"
                        data-test="bulk-select-deselect-all"
                        css={inlineTextButtonCss}
                        className="deselect-all"
                        onClick={() => toggleAllRowsSelected(false)}
                      >
                        {t('Deselect all')}
                      </button>
                      <div className="divider" />
                      {bulkActions
                        .filter(
                          action =>
                            !action.hidden?.(
                              selectedFlatRows.map(r => r.original),
                            ),
                        )
                        .map(action => (
                          <Button
                            data-test="bulk-select-action"
                            data-test-action-key={action.key}
                            key={action.key}
                            buttonStyle={action.type}
                            cta
                            onClick={() =>
                              action.onSelect(
                                selectedFlatRows.map(r => r.original),
                              )
                            }
                          >
                            {action.name}
                          </Button>
                        ))}
                      {enableBulkTag && (
                        <button
                          type="button"
                          data-test="bulk-select-tag-btn"
                          css={inlineTextButtonCss}
                          className="tag-btn"
                          onClick={() => setShowBulkTagModal(true)}
                        >
                          {t('Add Tag')}
                        </button>
                      )}
                    </>
                  )}
                </>
              }
            />
          )}
          {viewMode === 'card' && (
            <>
              <CardCollection<T>
                bulkSelectEnabled={bulkSelectEnabled}
                prepareRow={prepareRow}
                renderCard={renderCard}
                rows={rows}
                loading={loading}
                showThumbnails={showThumbnails}
              />
              {count > 0 && (
                <div className="pagination-container">
                  <Pagination
                    current={pageIndex + 1}
                    pageSize={pageSize}
                    total={count}
                    onChange={(page: number) => {
                      gotoPage(page - 1);
                    }}
                    showSizeChanger={false}
                    showQuickJumper={false}
                    hideOnSinglePage
                    align="center"
                  />
                  <div className="row-count-container">
                    {`${pageIndex * pageSize + 1}-${Math.min(
                      (pageIndex + 1) * pageSize,
                      count,
                    )} of ${count}`}
                  </div>
                </div>
              )}
            </>
          )}
          {viewMode === 'table' && (
            <>
              {loading && rows.length === 0 ? (
                <FullPageLoadingWrapper>
                  <Loading />
                </FullPageLoadingWrapper>
              ) : (
                <TableCollection<T>
                  getTableProps={getTableProps}
                  getTableBodyProps={getTableBodyProps}
                  prepareRow={prepareRow}
                  headerGroups={headerGroups}
                  setSortBy={setSortBy}
                  sortBy={sortBy}
                  rows={rows}
                  columns={columns}
                  loading={loading && rows.length > 0}
                  highlightRowId={highlightRowId}
                  isRowHighlighted={isRowHighlighted}
                  columnsForWrapText={columnsForWrapText}
                  expandable={expandable}
                  managedColumnWidths
                  bulkSelectEnabled={bulkSelectEnabled}
                  selectedFlatRows={selectedFlatRows}
                  toggleRowSelected={(rowId, value) => {
                    const row = rows.find(r => r.id === rowId);
                    if (row) {
                      prepareRow(row);
                      row.toggleRowSelected(value);
                    }
                  }}
                  toggleAllRowsSelected={toggleAllRowsSelected}
                  pageIndex={pageIndex}
                  pageSize={pageSize}
                  totalCount={count}
                  onPageChange={newPageIndex => {
                    gotoPage(newPageIndex);
                  }}
                />
              )}
            </>
          )}
          {!loading && rows.length === 0 && (
            <EmptyWrapper className={viewMode} data-test="empty-state">
              {query.filters ? (
                <EmptyState
                  title={t('No results match your filter criteria')}
                  description={t('Try different criteria to display results.')}
                  size="large"
                  image="filter-results.svg"
                  buttonAction={() => handleClearFilterControls()}
                  buttonText={t('Clear all filters')}
                />
              ) : (
                <EmptyState
                  {...emptyState}
                  title={emptyState?.title || t('No Data')}
                  size="large"
                  image={emptyState?.image || 'filter-results.svg'}
                />
              )}
            </EmptyWrapper>
          )}
        </div>
      </div>

      {/* Mobile filter drawer */}
      {filterable && setMobileFiltersOpen && (
        <Drawer
          title={mobileFiltersDrawerTitle || t('Search')}
          placement="left"
          onClose={() => setMobileFiltersOpen(false)}
          open={mobileFiltersOpen}
          width={300}
        >
          <MobileFilterDrawerContent>
            <FilterControls
              ref={filterControlsRef}
              filters={filters}
              internalFilters={internalFilters}
              updateFilterValue={applyFilterValue}
            />
            {viewMode === 'card' && cardSortSelectOptions && (
              <CardSortSelect
                key={JSON.stringify(sortBy)}
                initialSort={sortBy}
                onChange={(value: SortColumn[]) => setSortBy(value)}
                options={cardSortSelectOptions}
              />
            )}
            <Tooltip
              title={!hasActiveFilters ? t('No filters applied') : undefined}
            >
              <span>
                <ClearAllButton
                  type="button"
                  disabled={!hasActiveFilters}
                  onClick={() => filterControlsRef.current?.clearFilters()}
                >
                  {t('Clear all')}
                </ClearAllButton>
              </span>
            </Tooltip>
          </MobileFilterDrawerContent>
        </Drawer>
      )}
    </ListViewStyles>
  );
}

export function ListView<T extends object = any>(props: ListViewProps<T>) {
  const restoring = useListViewStatePersistence(
    props.stateStorageKey,
    props.filters,
  );
  // Mount the list only once saved state is back in the URL, so its first
  // fetch already uses it. The restore runs in a layout effect, so nothing
  // blank is painted in between.
  return restoring ? null : <ListViewContent {...props} />;
}
