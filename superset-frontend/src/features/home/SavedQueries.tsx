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
import { useCallback, useState, useEffect, KeyboardEvent } from 'react';
import { Link, useHistory } from 'react-router-dom';
import { t } from '@apache-superset/core/translation';
import { SupersetClient, handleKeyboardActivation } from '@superset-ui/core';
import { styled, useTheme, css } from '@apache-superset/core/theme';
import {
  CodeSyntaxHighlighter,
  preloadLanguages,
} from '@superset-ui/core/components/CodeSyntaxHighlighter';
import { LoadingCards } from 'src/pages/Home';
import { TableTab } from 'src/views/CRUD/types';
import withToasts from 'src/components/MessageToasts/withToasts';
import { DeleteModal, Icons, ListViewCard } from '@superset-ui/core/components';
import { MenuItem } from '@superset-ui/core/components/Menu';
import { copyQueryLink, useListViewResource } from 'src/views/CRUD/hooks';
import { User } from 'src/types/bootstrapTypes';
import { KebabMenuButton } from 'src/components';
import {
  CardContainer,
  createErrorHandler,
  getFilterValues,
  PAGE_SIZE,
  shortenSQL,
} from 'src/views/CRUD/utils';
import { assetUrl } from 'src/utils/assetUrl';
import { navigateTo } from 'src/utils/navigationUtils';
import SubMenu from './SubMenu';
import EmptyState from './EmptyState';
import { WelcomeTable } from './types';

interface Query {
  id?: number;
  sql_tables?: Array<any>;
  database?: {
    database_name: string;
  };
  rows?: string;
  description?: string;
  end_time?: string;
  label?: string;
  changed_on_delta_humanized?: string;
  sql?: string | null;
}

interface SavedQueriesProps {
  user: User;
  canSqlLab: boolean;
  queryFilter: string;
  addDangerToast: (arg0: string) => void;
  addSuccessToast: (arg0: string) => void;
  mine: Array<Query>;
  showThumbnails: boolean;
  featureFlag: boolean;
}

export const CardStyles = styled.div`
  cursor: pointer;
  a {
    text-decoration: none;
  }
  .ant-card-cover {
    border-bottom: 1px solid ${({ theme }) => theme.colorBorder};
    & > div {
      height: 171px;
    }
  }
  .gradient-container > div {
    background-size: contain;
    background-repeat: no-repeat;
    background-position: center;
    background-color: ${({ theme }) => theme.colorPrimaryBg};
    display: inline-block;
    width: 100%;
    height: 179px;
    vertical-align: middle;
  }
`;

const QueryContainer = styled.div`
  /* Custom styles for the syntax highlighter in cards */
  & > div {
    height: ${({ theme }) => theme.sizeUnit * 40}px;
    border: none !important;
    overflow: hidden !important;

    pre {
      height: 100%;
      margin: 0;
      border: none;
      overflow: hidden;
      word-break: break-all;
      white-space: pre-wrap;
    }
  }
`;

export const SavedQueries = ({
  user,
  canSqlLab,
  addDangerToast,
  addSuccessToast,
  mine,
  showThumbnails,
  featureFlag,
}: SavedQueriesProps) => {
  const {
    state: { loading, resourceCollection: queries },
    hasPerm,
    fetchData,
    refreshData,
  } = useListViewResource<Query>(
    'saved_query',
    t('query'),
    addDangerToast,
    true,
    mine,
    [],
    false,
  );
  const [activeTab, setActiveTab] = useState(TableTab.Mine);
  const [queryDeleteModal, setQueryDeleteModal] = useState(false);
  const [currentlyEdited, setCurrentlyEdited] = useState<Query>({});
  const [ifMine, setMine] = useState(true);
  const canEdit = hasPerm('can_edit');
  const canDelete = hasPerm('can_delete');

  const history = useHistory();
  const openQuery = useCallback(
    (query: Query) => history.push(`/sqllab?savedQueryId=${query.id}`),
    [history],
  );
  const theme = useTheme();

  // Preload SQL language since we'll likely show SQL snippets
  useEffect(() => {
    if (showThumbnails && featureFlag) {
      preloadLanguages(['sql']);
    }
  }, [showThumbnails, featureFlag]);

  const handleQueryDelete = ({ id, label }: Query) => {
    SupersetClient.delete({
      endpoint: `/api/v1/saved_query/${id}`,
    }).then(
      () => {
        const queryParams = {
          filters: getFilterValues(
            TableTab.Created,
            WelcomeTable.SavedQueries,
            user,
          ),
          pageSize: PAGE_SIZE,
          sortBy: [
            {
              id: 'changed_on_delta_humanized',
              desc: true,
            },
          ],
          pageIndex: 0,
        };
        // if mine is default there refresh data with current filters
        const filter = ifMine ? queryParams : undefined;
        refreshData(filter);
        setMine(false);
        setQueryDeleteModal(false);
        addSuccessToast(t('Deleted: %s', label));
      },
      createErrorHandler(errMsg =>
        addDangerToast(t('There was an issue deleting %s: %s', label, errMsg)),
      ),
    );
  };

  const getData = (tab: TableTab) =>
    fetchData({
      pageIndex: 0,
      pageSize: PAGE_SIZE,
      sortBy: [
        {
          id: 'changed_on_delta_humanized',
          desc: true,
        },
      ],
      filters: getFilterValues(tab, WelcomeTable.SavedQueries, user),
    });

  const menuItems = useCallback(
    (query: Query) => {
      const menuItems: MenuItem[] = [];
      if (canEdit && canSqlLab) {
        menuItems.push({
          key: 'edit',
          label: (
            <Link to={`/sqllab?savedQueryId=${query.id}`}>{t('Edit')}</Link>
          ),
        });
      }
      menuItems.push({
        key: 'share-query',
        label: (
          <>
            <Icons.UploadOutlined
              iconSize="l"
              css={css`
                margin-right: ${theme.sizeUnit}px;
              `}
            />
            {t('Share')}
          </>
        ),
        onClick: () => {
          if (query.id) {
            copyQueryLink(query.id, addDangerToast, addSuccessToast);
          }
        },
      });

      if (canDelete) {
        menuItems.push({
          key: 'delete-query',
          label: t('Delete'),
          onClick: () => {
            setQueryDeleteModal(true);
            setCurrentlyEdited(query);
          },
        });
      }
      return menuItems;
    },
    [canEdit, canDelete, canSqlLab],
  );

  if (loading) return <LoadingCards cover={showThumbnails} />;
  return (
    <>
      {queryDeleteModal && (
        <DeleteModal
          description={t(
            'This action will permanently delete the saved query.',
          )}
          onConfirm={() => {
            if (queryDeleteModal) {
              handleQueryDelete(currentlyEdited);
            }
          }}
          onHide={() => {
            setQueryDeleteModal(false);
          }}
          open
          title={t('Delete Query?')}
        />
      )}
      <SubMenu
        activeChild={activeTab}
        backgroundColor="transparent"
        tabs={[
          {
            name: TableTab.Mine,
            label: t('Mine'),
            onClick: () =>
              getData(TableTab.Mine).then(() => setActiveTab(TableTab.Mine)),
          },
        ]}
        buttons={[
          ...(canSqlLab
            ? [
                {
                  icon: <Icons.PlusOutlined iconSize="m" />,
                  name: (
                    <Link
                      to="/sqllab?new=true"
                      css={css`
                        &:hover {
                          color: currentColor;
                          text-decoration: none;
                        }
                      `}
                    >
                      {t('SQL Query')}
                    </Link>
                  ),
                  buttonStyle: 'secondary' as const,
                },
              ]
            : []),
          {
            name: t('View All »'),
            buttonStyle: 'link',
            onClick: () => {
              navigateTo('/savedqueryview/list');
            },
          },
        ]}
      />
      {queries.length > 0 ? (
        <CardContainer showThumbnails={showThumbnails}>
          {queries.map(q => (
            <CardStyles
              key={q.id}
              {...(canSqlLab
                ? {
                    // Deliberate role="button" on this card wrapper — it wraps
                    // a nested interactive control (the kebab menu button
                    // below), so a real <button> tag would produce invalid
                    // nested buttons.
                    // eslint-disable-next-line jsx-a11y/prefer-tag-over-role
                    role: 'button',
                    tabIndex: 0,
                    'aria-label': q.label,
                    onClick: () => openQuery(q),
                    onKeyDown: (event: KeyboardEvent<HTMLDivElement>) => {
                      // Let controls inside the card handle their own keys.
                      if (event.target !== event.currentTarget) return;
                      handleKeyboardActivation(() => openQuery(q))(event);
                    },
                  }
                : {})}
              style={canSqlLab ? undefined : { cursor: 'default' }}
            >
              <ListViewCard
                imgURL=""
                title={q.label}
                imgFallbackURL={assetUrl(
                  '/static/assets/images/empty-query.svg',
                )}
                description={t('Modified %s', q.changed_on_delta_humanized)}
                cover={
                  q?.sql?.length && showThumbnails && featureFlag ? (
                    <QueryContainer>
                      <CodeSyntaxHighlighter
                        language="sql"
                        showLineNumbers={false}
                        wrapLines
                        customStyle={{
                          height: theme.sizeUnit * 40,
                          border: 'none',
                          overflow: 'hidden',
                          color: theme.colorText,
                          wordBreak: 'break-all',
                          whiteSpace: 'pre-wrap',
                        }}
                      >
                        {shortenSQL(q.sql, 25)}
                      </CodeSyntaxHighlighter>
                    </QueryContainer>
                  ) : showThumbnails && !q?.sql?.length ? (
                    false
                  ) : (
                    <></>
                  )
                }
                actions={
                  <ListViewCard.Actions
                    onClick={e => {
                      e.stopPropagation();
                      e.preventDefault();
                    }}
                  >
                    <KebabMenuButton
                      menuItems={menuItems(q)}
                      dataTest="saved-query-card-menu"
                    />
                  </ListViewCard.Actions>
                }
              />
            </CardStyles>
          ))}
        </CardContainer>
      ) : (
        <EmptyState
          tableName={WelcomeTable.SavedQueries}
          tab={activeTab}
          canSqlLab={canSqlLab}
        />
      )}
    </>
  );
};

export default withToasts(SavedQueries);
