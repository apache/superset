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
  type KeyboardEvent,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { getExtensionsRegistry } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { ErrorBoundary } from 'src/components';
import {
  Button,
  EmptyState,
  Icons,
  Input,
  Select,
  Skeleton,
} from '@superset-ui/core/components';
import type {
  ActivityInclude,
  ActivityRecord,
  SaveGroup,
  SessionLogEntry,
  VersionedEntityType,
} from './types';
import type { UseVersionActivityResult } from './useVersionActivity';
import { relatedEntryKey } from './grouping';
import {
  formatVersionDateTime,
  selectHighlightedTransactionId,
} from './display';
import SaveGroupItem from './SaveGroupItem';
import RelatedUpdateRow from './RelatedUpdateRow';
import CurrentVersionSection, {
  hasCurrentVersionContent,
} from './CurrentVersionSection';
import {
  VERSION_HISTORY_PANEL_WIDTH,
  VERSION_HISTORY_TRIGGER_IDS,
} from './constants';

const Panel = styled.aside`
  ${({ theme }) => `
    width: ${VERSION_HISTORY_PANEL_WIDTH}px;
    min-width: ${VERSION_HISTORY_PANEL_WIDTH}px;
    height: 100%;
    display: flex;
    flex-direction: column;
    border-left: 1px solid ${theme.colorSplit};
    background-color: ${theme.colorBgContainer};
  `}
`;

const PanelHeader = styled.div`
  ${({ theme }) => `
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: ${theme.sizeUnit * 4}px ${theme.sizeUnit * 6}px;
    border-bottom: 1px solid ${theme.colorSplit};
  `}
`;

const PanelTitle = styled.span`
  ${({ theme }) => `
    font-size: ${theme.fontSize}px;
    line-height: ${theme.lineHeight};
    color: ${theme.colorText};
  `}
`;

// Search and scope filter are stacked, each the panel's full content width.
// Half of the 320px panel is too narrow for the scope labels ("This
// dashboard only", "Related items only") in the control and in its option
// list, which takes the control's width.
const Controls = styled.div`
  ${({ theme }) => `
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: ${theme.sizeUnit * 2}px;
    padding: ${theme.sizeUnit * 4}px ${theme.sizeUnit * 6}px;
  `}
`;

const Body = styled.div`
  ${({ theme }) => `
    flex: 1;
    overflow-y: auto;
    padding: 0 ${theme.sizeUnit * 4}px;
  `}
`;

// Icon-only trigger: neutral icon color instead of the link-button blue.
const CloseButton = styled(Button)`
  ${({ theme }) => `
    && {
      color: ${theme.colorText};
    }
    &&:hover,
    &&:focus {
      color: ${theme.colorTextSecondary};
    }
  `}
`;

const Footer = styled.div`
  ${({ theme }) => `
    padding: ${theme.sizeUnit * 2}px;
    text-align: center;
  `}
`;

const TruncationNotice = styled.div`
  ${({ theme }) => `
    padding: ${theme.sizeUnit * 2}px;
    text-align: center;
    color: ${theme.colorTextTertiary};
    font-size: ${theme.fontSizeSM}px;
  `}
`;

const PaddedContent = styled.div`
  ${({ theme }) => `
    padding: ${theme.sizeUnit * 4}px;
  `}
`;

export interface VersionHistoryPanelProps {
  entityType: VersionedEntityType;
  activity: UseVersionActivityResult;
  include: ActivityInclude;
  /**
   * Whether to offer Restore. Defaults to false: this is a permission term,
   * and a call site that forgets to pass it should lose the affordance rather
   * than gain an unguarded one.
   */
  canRestore?: boolean;
  focusCloseOnOpen?: boolean;
  onIncludeChange: (include: ActivityInclude) => void;
  /**
   * Free-text search is controlled by the container, which debounces it
   * and feeds it to the activity hook so the server filters the full
   * history (not just the loaded pages). The panel renders the matches
   * verbatim.
   */
  searchTerm: string;
  onSearchChange: (value: string) => void;
  previewedTransactionId: number | null;
  onClose: () => void;
  onPreview: (group: SaveGroup) => void;
  /** Leave an active historical preview (back to the live version). */
  onExitPreview?: () => void;
  onRestore: (group: SaveGroup) => void;
  onOpenAsNew: (group: SaveGroup) => void;
  onOpenRelated?: (record: ActivityRecord) => void;
  sessionEntries?: SessionLogEntry[];
}

export default function VersionHistoryPanel({
  entityType,
  activity,
  include,
  canRestore = false,
  focusCloseOnOpen = false,
  onIncludeChange,
  searchTerm,
  onSearchChange,
  previewedTransactionId,
  onClose,
  onPreview,
  onExitPreview,
  onRestore,
  onOpenAsNew,
  onOpenRelated,
  sessionEntries = [],
}: VersionHistoryPanelProps) {
  const closeButtonRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    if (focusCloseOnOpen) {
      closeButtonRef.current?.focus({ preventScroll: true });
    }
  }, [focusCloseOnOpen]);

  const closePanel = () => {
    onClose();
    document
      .getElementById(VERSION_HISTORY_TRIGGER_IDS[entityType])
      ?.focus({ preventScroll: true });
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    // Portalled controls and open popups handle their own Escape first.
    const { currentTarget, target } = event;
    if (
      event.key === 'Escape' &&
      !event.defaultPrevented &&
      target instanceof Element &&
      currentTarget.contains(target) &&
      !target.closest('[aria-haspopup][aria-expanded="true"]')
    ) {
      event.preventDefault();
      event.stopPropagation();
      closePanel();
    }
  };

  const FooterExtension = getExtensionsRegistry().get(
    'versionHistory.panel.footer',
  );
  const {
    timeline,
    newestGroup,
    currentVersionStatus,
    isListCurrent,
    isLoading,
    error,
    hasMore,
    truncated,
    loadMore,
    refresh,
  } = activity;

  const includeOptions = useMemo(
    () => [
      { value: 'all', label: t('All changes') },
      {
        value: 'self',
        label:
          entityType === 'chart'
            ? t('This chart only')
            : t('This dashboard only'),
      },
      { value: 'related', label: t('Related items only') },
    ],
    [entityType],
  );

  const hasSearch = searchTerm.trim().length > 0;

  // The newest self save IS the live state: no preview affordances and no
  // restore action, only Open as new. The newest save being a restore
  // additionally means the live entity matches an older version; surface
  // that in the "Current version" section.
  // newestGroup comes from the hook's last unfiltered fetch — the visible
  // timeline is search-filtered, so its first group may be an older save.
  const currentTransactionId = newestGroup?.transactionId ?? null;
  const canRestoreKnownVersion =
    canRestore && currentVersionStatus === 'known' && isListCurrent;
  const restoreNotice =
    newestGroup?.actionKind === 'restore'
      ? t('Restored version · %s', formatVersionDateTime(newestGroup.issuedAt))
      : null;
  const currentShownInSection = hasCurrentVersionContent({
    entries: sessionEntries,
    restoreNotice,
  });
  const highlightedTransactionId = selectHighlightedTransactionId({
    previewedTransactionId,
    currentTransactionId,
    currentShownInSection,
  });

  const isInitialLoading = isLoading && timeline.length === 0;

  // Retry stays mounted (busy) until the reload it started settles, so a
  // keyboard user's focus doesn't fall to <body> when the reload begins.
  const bodyRef = useRef<HTMLDivElement>(null);
  const [isRetrying, setIsRetrying] = useState(false);
  const retrySawBusyRef = useRef(false);
  const isReloadBusy = isLoading || currentVersionStatus === 'loading';
  useEffect(() => {
    if (!isRetrying) {
      return;
    }
    if (isReloadBusy) {
      retrySawBusyRef.current = true;
      return;
    }
    if (!retrySawBusyRef.current) {
      return;
    }
    retrySawBusyRef.current = false;
    setIsRetrying(false);
  }, [isReloadBusy, isRetrying]);
  const showListReloadWarning =
    timeline.length > 0 &&
    (isRetrying ||
      (currentVersionStatus === 'known' && !isListCurrent && !isLoading));
  // When the warning goes away (the retry worked), its Retry button takes
  // focus with it: hand focus to the list, unless the user moved it.
  const warningShownRef = useRef(showListReloadWarning);
  const retryHadFocusRef = useRef(false);
  useLayoutEffect(() => {
    const wasShown = warningShownRef.current;
    warningShownRef.current = showListReloadWarning;
    if (wasShown && !showListReloadWarning && retryHadFocusRef.current) {
      retryHadFocusRef.current = false;
      const active = document.activeElement;
      if (!active || active === document.body) {
        bodyRef.current?.focus({ preventScroll: true });
      }
    }
  }, [showListReloadWarning]);

  const retryListReload = () => {
    retryHadFocusRef.current = true;
    retrySawBusyRef.current = false;
    setIsRetrying(true);
    refresh();
  };

  return (
    <Panel aria-label={t('Version history')} onKeyDown={handleKeyDown}>
      <PanelHeader>
        <PanelTitle>{t('Version history')}</PanelTitle>
        <CloseButton
          ref={closeButtonRef}
          buttonSize="xsmall"
          buttonStyle="link"
          aria-label={t('Close version history')}
          onClick={closePanel}
        >
          <Icons.CloseOutlined iconSize="xl" />
        </CloseButton>
      </PanelHeader>
      <Controls data-test="version-history-controls">
        <Input
          allowClear
          placeholder={t('Search actions')}
          suffix={<Icons.SearchOutlined iconSize="l" />}
          value={searchTerm}
          onChange={event => onSearchChange(event.target.value)}
          aria-label={t('Search actions')}
        />
        <Select
          ariaLabel={t('Filter version history')}
          value={include}
          onChange={value => onIncludeChange(value as ActivityInclude)}
          options={includeOptions}
        />
      </Controls>
      <Body ref={bodyRef} tabIndex={-1} data-test="version-history-list">
        <CurrentVersionSection
          entries={sessionEntries}
          restoreNotice={restoreNotice}
        />
        {error && (
          <PaddedContent>
            <Alert type="error" message={error} closable={false} />
          </PaddedContent>
        )}
        {currentVersionStatus === 'unavailable' && timeline.length > 0 && (
          <PaddedContent>
            <Alert
              type="warning"
              message={t(
                'The current version could not be identified. Restore is temporarily unavailable.',
              )}
              closable={false}
            />
          </PaddedContent>
        )}
        {showListReloadWarning && (
          <PaddedContent>
            <Alert
              type="warning"
              message={t(
                'The version list could not be reloaded, so Restore is unavailable.',
              )}
              closable={false}
              action={
                // A loading button ignores clicks but, unlike a disabled
                // one, keeps focus.
                <Button
                  buttonSize="small"
                  loading={isRetrying}
                  aria-busy={isRetrying}
                  onClick={retryListReload}
                >
                  {t('Retry')}
                </Button>
              }
            />
          </PaddedContent>
        )}
        {isInitialLoading && (
          <PaddedContent>
            <Skeleton active />
          </PaddedContent>
        )}
        {!isInitialLoading && !error && timeline.length === 0 && (
          <EmptyState
            image="empty.svg"
            size="small"
            title={hasSearch ? t('No actions found') : t('No history yet')}
            description={
              hasSearch
                ? t('Try a different search term')
                : t('Saved changes will appear here')
            }
          />
        )}
        {timeline.map(entry =>
          entry.type === 'group' ? (
            <SaveGroupItem
              key={`group-${entry.transactionId}`}
              entityType={entityType}
              group={entry}
              isCurrent={entry.transactionId === currentTransactionId}
              currentKnown={currentVersionStatus === 'known'}
              canRestore={canRestoreKnownVersion}
              isHighlighted={entry.transactionId === highlightedTransactionId}
              marksCurrentState={
                entry.transactionId === currentTransactionId &&
                !currentShownInSection
              }
              onPreview={onPreview}
              onExitPreview={onExitPreview}
              onRestore={onRestore}
              onOpenAsNew={onOpenAsNew}
            />
          ) : (
            <RelatedUpdateRow
              key={
                entry.rollupEntityNames
                  ? `related-rollup-${entry.record.transaction_id}-${entry.record.entity_kind}`
                  : `related-${relatedEntryKey(entry.record)}`
              }
              record={entry.record}
              records={entry.records}
              rollupEntityNames={entry.rollupEntityNames}
              onOpen={onOpenRelated}
            />
          ),
        )}
        {hasMore && (
          <Footer>
            <Button
              buttonStyle="link"
              onClick={loadMore}
              loading={isLoading && timeline.length > 0}
            >
              {t('Load more')}
            </Button>
          </Footer>
        )}
        {!hasMore && truncated && timeline.length > 0 && (
          // The server clips very long histories at a fetch ceiling; without
          // saying so, the last loaded page reads as the beginning of time.
          <TruncationNotice role="note">
            {t('Older history exists but is beyond what can be shown here.')}
          </TruncationNotice>
        )}
        {FooterExtension && (
          <ErrorBoundary showMessage={false}>
            <Footer>
              <FooterExtension entityType={entityType} />
            </Footer>
          </ErrorBoundary>
        )}
      </Body>
    </Panel>
  );
}
