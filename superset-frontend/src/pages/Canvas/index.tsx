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
  ComponentProps,
  SyntheticEvent,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react';
import { useParams } from 'react-router-dom';
import { t } from '@apache-superset/core/translation';
import { css, styled, useTheme } from '@apache-superset/core/theme';
import type { ScopeKind } from 'src/core/canvas/types';
import {
  FeatureFlag,
  getClientErrorObject,
  isFeatureEnabled,
  SupersetClient,
} from '@superset-ui/core';
import {
  CertifiedBadge,
  DynamicEditableTitle,
  EmptyState,
  Loading,
  Tag,
} from '@superset-ui/core/components';
import type { MenuItem } from '@superset-ui/core/components/Menu';
import { chat, setActiveCanvas, setWidgets, useChat } from 'src/core';
import CrudThemeProvider from 'src/components/CrudThemeProvider';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import injectCustomCss from 'src/dashboard/util/injectCustomCss';
import { ResourceStatus } from 'src/hooks/apiResources/apiResources';
import {
  emptyScopeValues,
  EventValues,
  ScopeValues,
} from 'src/features/canvas/CanvasGrid';
import CanvasShareModal from 'src/features/canvas/CanvasShareModal';
import { useCanvasDefinition } from 'src/features/canvas/useCanvasDefinition';
import { useCanvasMetadata } from 'src/features/canvas/useCanvasMetadata';
import type { CanvasMetadata } from 'src/features/canvas/types';
import { useDraftToken } from 'src/features/canvas/useDraftToken';
import { registerBuiltinRenderers } from 'src/features/canvas/builtinRenderers';
import { useCanvasId } from 'src/features/canvas/useCanvasId';
import { useCanvasLogger } from 'src/features/canvas/useCanvasLogger';
import {
  Logger,
  LOG_ACTIONS_CANVAS_CHAT_PANEL,
  LOG_ACTIONS_CANVAS_MOUNT,
} from 'src/logger/LogUtils';
import { useCanvasRefresh } from 'src/features/canvas/useCanvasRefresh';
import { useStartDraft } from 'src/features/canvas/useStartDraft';
import { sanitizeDocumentTitle } from 'src/utils/sanitizeDocumentTitle';
import CanvasBody from 'src/features/canvas/CanvasBody';
import CanvasVersionHistory from 'src/features/canvas/versionHistory/CanvasVersionHistory';
import VersionPreviewBanner from 'src/features/canvas/versionHistory/VersionPreviewBanner';
import { useCanvasVersionHistory } from 'src/features/canvas/versionHistory/useCanvasVersionHistory';

registerBuiltinRenderers();

const Page = styled.div`
  ${({ theme }) => css`
    padding: ${theme.sizeUnit * 6}px;
    display: flex;
    flex-direction: column;
    gap: ${theme.sizeUnit * 4}px;
  `}
`;

const Header = styled.header`
  ${({ theme }) => css`
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: ${theme.sizeUnit * 2}px;
  `}
`;

const Heading = styled.div`
  ${({ theme }) => css`
    display: flex;
    flex-direction: column;
    gap: ${theme.sizeUnit}px;
    min-width: 0;
  `}
`;

const TitleRow = styled.div`
  ${({ theme }) => css`
    display: flex;
    align-items: center;
    gap: ${theme.sizeUnit * 2}px;

    .ant-tag {
      margin: 0;
    }
  `}
`;

const Title = styled.h1`
  ${({ theme }) => css`
    margin: 0;
    color: ${theme.colorTextHeading};
    font-size: ${theme.fontSizeHeading4}px;
    font-weight: ${theme.fontWeightStrong};
    line-height: ${theme.lineHeightHeading4};
  `}
`;

const Description = styled.p`
  ${({ theme }) => css`
    margin: 0;
    color: ${theme.colorTextSecondary};
  `}
`;

/**
 * Opens the registered chat as a side panel once, when a canvas is shown and a
 * chat is available. Canvas is AI-first: changes come from the chat.
 */
function useOpenChatPanel(canvasId: number) {
  const { chat: registeredChat } = useChat();
  const opened = useRef(false);
  const log = useCanvasLogger(canvasId);
  useEffect(() => {
    if (!registeredChat || opened.current) return;
    opened.current = true;
    chat.setDisplayMode('panel');
    chat.open();
    // Panel open/close is the host's, so it is the one part of the assistant
    // story this repo can observe. What is said in it belongs to the
    // extension.
    log(LOG_ACTIONS_CANVAS_CHAT_PANEL, { open: true, trigger: 'auto' });
  }, [log, registeredChat]);
}

const notFound = (
  <EmptyState
    size="large"
    title={t('This canvas does not exist, or you do not have access to it')}
  />
);

// Interaction values have the same lifetime as the body that publishes them.
// A version preview remounts both, so its first query cannot inherit a hidden
// selection from the previously displayed version. Drafts keep this key.
function CanvasBodyWithValues(
  props: Omit<ComponentProps<typeof CanvasBody>, 'values' | 'onValueChange'>,
) {
  const [values, setValues] = useState<ScopeValues>(emptyScopeValues);
  const onValueChange = useCallback(
    (kind: ScopeKind, nodeId: string, value: unknown) => {
      setValues(previous => {
        const next = { ...previous[kind] };
        if (value === undefined) delete next[nodeId];
        else next[nodeId] = value;
        return { ...previous, [kind]: next };
      });
    },
    [],
  );
  return (
    <CanvasBody {...props} values={values} onValueChange={onValueChange} />
  );
}

function CanvasContent({ id }: { id: number }) {
  const metadata = useCanvasMetadata(id);
  const draft = useDraftToken();
  // `reload` is how a rejected layout write resyncs (see `useCanvasLayout`).
  const { state, reload } = useCanvasDefinition(id, draft.token);
  // History is of published versions, so a draft doesn't show it.
  const history = useCanvasVersionHistory(
    metadata.result?.uuid,
    !draft.token && isFeatureEnabled(FeatureFlag.VersionHistory),
    id,
  );
  const [historyOpen, setHistoryOpen] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const { addDangerToast, addSuccessToast } = useToasts();
  // The header's right-hand side, handed to the body so its toolbar lands on
  // the title row. State rather than a ref: the body renders into the node, so
  // it has to re-render once the node exists.
  const [toolbarSlot, setToolbarSlot] = useState<HTMLDivElement | null>(null);
  const [events, setEvents] = useState<EventValues>({});
  const refreshKeys = useCanvasRefresh(
    state.status === 'complete' ? state.result.definition : undefined,
  );

  const onPublish = useCallback(
    (kind: string, nodeId: string, value: unknown) => {
      setEvents(previous => {
        const next = { ...previous[kind] };
        if (value === undefined) delete next[nodeId];
        else next[nodeId] = value;
        return { ...previous, [kind]: next };
      });
    },
    [],
  );

  useOpenChatPanel(id);

  const customCss = metadata.result?.css;
  useEffect(
    () => (customCss ? injectCustomCss(customCss) : undefined),
    [customCss],
  );

  // A rename shows what was saved until the canvas is next read, which only
  // its change nudge does, so a later rename from elsewhere still shows.
  const [renamed, setRenamed] = useState<{
    id: number;
    title: string;
    over: CanvasMetadata | null;
  }>();
  // Shown while its PUT is in flight; only the latest rename may settle it.
  const [pendingTitle, setPendingTitle] = useState<{
    id: number;
    title: string;
  }>();
  const renameSeq = useRef(0);
  const confirmedSeq = useRef(0);
  const savedTitle =
    renamed?.id === id && renamed.over === metadata.result
      ? renamed.title
      : metadata.result?.title;
  const title = pendingTitle?.id === id ? pendingTitle.title : savedTitle;
  const theme = useTheme();
  useEffect(() => {
    if (title) document.title = sanitizeDocumentTitle(title);
  }, [title]);
  // The app's name, not the title at mount: a direct load already shows the
  // server-rendered one. Read from a ref so a theme change doesn't restore it
  // while the page is still open.
  const appName = useRef('Superset');
  appName.current = theme?.brandAppName || theme?.brandLogoAlt || 'Superset';
  useEffect(
    () => () => {
      document.title = appName.current;
    },
    [],
  );
  // Clicking the title of a canvas you may edit starts (or resumes) a draft,
  // as Edit does, so the title can be changed without finding Edit first.
  const titleDraft = useStartDraft(id, draft.open);
  // The title input keeps what was typed; remounting it shows the saved title
  // again when a rename is refused or fails.
  const [titleInput, setTitleInput] = useState(0);
  const rename = useCallback(
    async (next: string) => {
      const trimmed = next.trim();
      if (trimmed === title) return;
      if (!trimmed) {
        setTitleInput(key => key + 1);
        return;
      }
      renameSeq.current += 1;
      const seq = renameSeq.current;
      setPendingTitle({ id, title: trimmed });
      try {
        await SupersetClient.put({
          endpoint: `/api/v1/canvas/${id}`,
          jsonPayload: { title: trimmed },
        });
        if (seq > confirmedSeq.current) {
          confirmedSeq.current = seq;
          setRenamed({ id, title: trimmed, over: metadata.result });
        }
        if (seq === renameSeq.current) setPendingTitle(undefined);
      } catch (response) {
        if (seq !== renameSeq.current) return;
        setPendingTitle(undefined);
        const { error } = await getClientErrorObject(response);
        const reason = error || t('Unknown error');
        addDangerToast(t('The canvas could not be renamed: %s', reason));
        setTitleInput(key => key + 1);
      }
    },
    [addDangerToast, id, metadata.result, title],
  );
  const revision =
    state.status === 'complete' ? state.result.revision : undefined;
  const previewed = history.preview?._version;
  const active =
    title !== undefined &&
    revision !== undefined &&
    state.status === 'complete' &&
    state.canvasId === id &&
    (state.result.canvasId ?? id) === id &&
    metadata.result?.id === id
      ? {
          title,
          revision,
          draftLoaded:
            Boolean(draft.token) &&
            state.draftToken === draft.token &&
            state.refreshFailed !== 'gone',
          draftRefreshFailed: state.refreshFailed === 'failed',
          previewedVersion: previewed && {
            uuid: previewed.version_uuid,
            number: previewed.version_number,
          },
        }
      : undefined;
  const hasActive = active !== undefined;
  // The canvas on screen is the live one or a version previewed in its place.
  const isEmpty =
    state.status === 'complete' &&
    (history.preview?.rendered ?? state.result).definition.root.children
      .length === 0;
  useEffect(() => {
    if (!hasActive) setActiveCanvas(undefined);
  }, [hasActive]);
  // The grid reports the widgets it draws but leaves them when it unmounts,
  // as a version preview remounts it while the canvas stays open. So they go
  // here: with the canvas, and while it draws no grid.
  useEffect(() => {
    if (!hasActive || isEmpty) setWidgets([]);
  }, [hasActive, isEmpty]);
  useEffect(
    () => () => {
      setActiveCanvas(undefined);
      setWidgets([]);
    },
    [id],
  );

  // Raised once the canvas is actually on screen -- both the metadata and the
  // definition have arrived -- rather than when the component first renders,
  // so `mount_duration` measures what the user waited for.
  const log = useCanvasLogger(id, { isDraft: Boolean(draft.token) });
  const mounted = useRef(false);
  const nodeCount =
    state.status === 'complete'
      ? Object.keys(state.result.definition.nodes).length
      : undefined;
  useEffect(() => {
    if (mounted.current || nodeCount === undefined || revision === undefined) {
      return;
    }
    mounted.current = true;
    log(LOG_ACTIONS_CANVAS_MOUNT, {
      revision,
      widget_count: nodeCount,
      is_empty: nodeCount === 0,
      is_version_preview: Boolean(history.preview),
      mount_duration: Logger.getTimestamp(),
    });
  }, [log, nodeCount, revision, history.preview]);

  if (draft.token && state.status === 'error') {
    return (
      <EmptyState
        size="large"
        title={t('These changes are no longer available')}
        description={t(
          'They were saved, discarded or expired, or they belong to someone else.',
        )}
        buttonText={t('Show the saved canvas')}
        buttonAction={draft.clear}
      />
    );
  }
  if (metadata.status === ResourceStatus.Error || state.status === 'error') {
    return notFound;
  }
  if (
    metadata.status === ResourceStatus.Loading ||
    state.status === 'loading'
  ) {
    return <Loading />;
  }

  const { preview } = history;
  const shown = preview?.rendered ?? state.result;
  const restore = async (versionUuid: string) => {
    const result = await history.restore(versionUuid);
    await reload();
    return result;
  };
  const certifiedBy = metadata.result?.certified_by;
  const editing =
    Boolean(draft.token) &&
    !(state.draftToken === draft.token && state.refreshFailed === 'gone');
  const startTitleEdit = (event: SyntheticEvent) => {
    // Moving through the page by keyboard isn't editing.
    if (
      event.nativeEvent instanceof KeyboardEvent &&
      ['Tab', 'Escape', 'Shift', 'Control', 'Alt', 'Meta'].includes(
        event.nativeEvent.key,
      )
    ) {
      return;
    }
    if (!titleDraft.starting) titleDraft.start();
  };
  const menuItems: MenuItem[] = [
    ...(history.versions
      ? [
          {
            key: 'version-history',
            label: (
              <span data-test="canvas-version-history-button">
                {t('Version history')}
              </span>
            ),
            onClick: () => setHistoryOpen(open => !open),
          },
        ]
      : []),
    // Sharing is editing who the canvas belongs to, so it is offered on the
    // same terms as editing it. The toolbar only shows these while viewing,
    // so it is out of the way of a draft.
    ...(shown.canEdit
      ? [
          {
            key: 'share',
            label: <span data-test="canvas-share-button">{t('Share')}</span>,
            onClick: () => setShareOpen(true),
          },
        ]
      : []),
  ];
  return (
    <CrudThemeProvider theme={metadata.result?.theme}>
      <Page data-test="canvas-page">
        <Header>
          <Heading>
            <TitleRow>
              <Title>
                {certifiedBy && (
                  <>
                    <CertifiedBadge
                      certifiedBy={certifiedBy}
                      details={
                        metadata.result?.certification_details ?? undefined
                      }
                    />{' '}
                  </>
                )}
                {editing || (shown.canEdit && !preview) ? (
                  <span
                    onClickCapture={editing ? undefined : startTitleEdit}
                    onKeyDownCapture={editing ? undefined : startTitleEdit}
                  >
                    <DynamicEditableTitle
                      key={titleInput}
                      title={title ?? ''}
                      maxLength={500}
                      placeholder={t('Untitled canvas')}
                      label={t('Canvas title')}
                      canEdit
                      onSave={rename}
                    />
                  </span>
                ) : (
                  title
                )}
              </Title>
              {editing && (
                <Tag color="processing" data-test="canvas-editing-tag">
                  {t('Editing')}
                </Tag>
              )}
            </TitleRow>
            {metadata.result?.description && (
              <Description>{metadata.result.description}</Description>
            )}
          </Heading>
          <div ref={setToolbarSlot} />
        </Header>
        {shareOpen && (
          <CanvasShareModal
            addDangerToast={addDangerToast}
            addSuccessToast={addSuccessToast}
            canvasId={id}
            canvasTitle={title ?? ''}
            editors={metadata.result?.editors}
            viewers={metadata.result?.viewers}
            onHide={() => setShareOpen(false)}
            show
          />
        )}
        {preview && (
          <VersionPreviewBanner
            version={preview._version}
            onRestore={restore}
            onClose={history.showCurrent}
          />
        )}
        <CanvasBodyWithValues
          key={`${id}:${preview?._version.version_uuid ?? 'current'}`}
          canvasId={id}
          result={shown}
          reload={reload}
          events={events}
          onPublish={onPublish}
          refreshKeys={refreshKeys}
          draftToken={draft.token}
          draftGone={
            Boolean(draft.token) &&
            state.draftToken === draft.token &&
            state.refreshFailed === 'gone'
          }
          onDraftOpened={draft.open}
          onDraftClosed={draft.clear}
          isEmpty={isEmpty}
          toolbarSlot={toolbarSlot}
          menuItems={menuItems}
          versionUuid={preview?._version.version_uuid}
          active={active}
        />
        <CanvasVersionHistory
          open={historyOpen}
          onClose={() => setHistoryOpen(false)}
          history={history}
        />
      </Page>
    </CrudThemeProvider>
  );
}

export default function CanvasPage() {
  const { idOrSlug } = useParams<{ idOrSlug: string }>();
  const canvasId = useCanvasId(idOrSlug);
  if (canvasId.status === 'error') return notFound;
  if (canvasId.status === 'loading') return <Loading />;
  // Keyed: another canvas is another thing. Without this the SPA reuses the
  // instance, so per-canvas state and refs -- filter values, the chosen
  // version, whether the mount event has fired -- survive the move and the
  // first render of the new canvas sees the old one's definition.
  return <CanvasContent key={canvasId.id} id={canvasId.id} />;
}
