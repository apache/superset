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
import { ChangeEvent, EventHandler, useState, useEffect, useRef } from 'react';
import cx from 'classnames';
import { t } from '@apache-superset/core/translation';
import {
  DatabaseConnectionExtension,
  isFeatureEnabled,
  FeatureFlag,
} from '@superset-ui/core';
import { useTheme } from '@apache-superset/core/theme';
import {
  Input,
  Checkbox,
  Collapse,
  InfoTooltip,
  CollapseLabelInModal,
  Flex,
  Icons,
  Typography,
  type CheckboxChangeEvent,
} from '@superset-ui/core/components';
import { useJsonValidation } from '@superset-ui/core/components/AsyncAceEditor';
import type { Ace } from 'ace-builds';
import {
  StyledInputContainer,
  StyledJsonEditor,
  StyledExpandableForm,
  no_margin_bottom,
} from './styles';
import { DatabaseObject, Engines, ExtraJson } from '../types';
import { useCommonConf } from '../state';
import SecureExtraHints, {
  resolveMaskedSecretFields,
} from './SecureExtraHints';
import { expiryLines, ReplacedTokens } from './expiry';

// Timing of the scroll to Secure extra after a focus request. The tab switch
// and the panel's opening animate the layout, so the scroll waits until the
// scroll container's height and the editor's position both hold still.
// Wait at least this long, so the tab and panel animations have started.
const SCROLL_MIN_WAIT_MS = 400;
// Frames in a row with no layout change that count as settled.
const SCROLL_STILL_FRAMES = 3;
// Scroll anyway once this long has passed.
const SCROLL_SETTLE_LIMIT_MS = 1200;
// When to check that the smooth scroll left the editor in view.
const SCROLL_CHECK_MS = 600;

// The nearest ancestor that scrolls, such as the modal body.
const scrollContainerOf = (element: HTMLElement): Element => {
  for (let node = element.parentElement; node; node = node.parentElement) {
    if (/^(auto|scroll)$/.test(getComputedStyle(node).overflowY)) {
      return node;
    }
  }
  return document.scrollingElement ?? document.documentElement;
};

// Whether a Secure extra value parses as JSON.
const isValidJson = (value: string | undefined) => {
  try {
    JSON.parse(value ?? '');
    return true;
  } catch {
    return false;
  }
};

const ExtraOptions = ({
  db,
  onInputChange,
  onTextChange,
  onEditorChange,
  onExtraInputChange,
  onExtraEditorChange,
  extraExtension,
  secretsGeneration = 0,
  replacedSecrets,
  focusSecureExtra,
  onSecureExtraFocused,
}: {
  db: DatabaseObject | null;
  onInputChange: (
    e: CheckboxChangeEvent | React.ChangeEvent<HTMLInputElement>,
  ) => void;
  onTextChange: EventHandler<ChangeEvent<HTMLTextAreaElement>>;
  onEditorChange: Function;
  onExtraInputChange: (
    e: CheckboxChangeEvent | ChangeEvent<HTMLInputElement>,
  ) => void;
  onExtraEditorChange: Function;
  extraExtension: DatabaseConnectionExtension | undefined;
  // Bumped after each save, so revealed endings never outlive the stored values.
  secretsGeneration?: number;
  // Stored tokens replaced in the editor, with the new token's expiry.
  replacedSecrets?: ReplacedTokens;
  // Each new value opens the Security panel and scrolls to Secure extra.
  focusSecureExtra?: number;
  // Called once a focus request has been scrolled to and checked.
  onSecureExtraFocused?: () => void;
}) => {
  const onExtraInputChangeNonNegative = (e: ChangeEvent<HTMLInputElement>) => {
    const { name, value } = e.target;
    if (
      (name === 'schema_cache_timeout' || name === 'table_cache_timeout') &&
      Number(value) < 0
    ) {
      return;
    }
    onExtraInputChange(e);
  };

  const onInputChangeValidateTimeout = (
    e: CheckboxChangeEvent | ChangeEvent<HTMLInputElement>,
  ) => {
    const target = e.target as HTMLInputElement;
    if (target.name === 'cache_timeout' && Number(target.value) < -1) {
      return;
    }
    onInputChange(e);
  };

  const expandableModalIsOpen = !!db?.expose_in_sqllab;
  const createAsOpen = !!(db?.allow_ctas || db?.allow_cvas);
  const isBigQuery = (db?.backend || db?.engine) === Engines.BigQuery;
  const isFileUploadSupportedByEngine =
    db?.engine_information?.supports_file_upload;
  const supportsDynamicCatalog =
    db?.engine_information?.supports_dynamic_catalog;

  // JSON.parse will deep parse engine_params
  // if it's an object, and we want to keep it a string
  const extraJson: ExtraJson = JSON.parse(db?.extra || '{}', (key, value) => {
    if (key === 'engine_params' && typeof value === 'object') {
      // keep this as a string
      return JSON.stringify(value);
    }
    return value;
  });

  // JSON validation hooks for the three editors
  const secureExtraAnnotations = useJsonValidation(db?.masked_encrypted_extra, {
    errorPrefix: 'Invalid secure extra JSON',
  });

  const metadataParamsValue = !Object.keys(extraJson?.metadata_params || {})
    .length
    ? ''
    : typeof extraJson?.metadata_params === 'string'
      ? extraJson?.metadata_params
      : JSON.stringify(extraJson?.metadata_params);
  const metadataParamsAnnotations = useJsonValidation(metadataParamsValue, {
    errorPrefix: 'Invalid metadata parameters JSON',
  });

  const engineParamsValue = !Object.keys(extraJson?.engine_params || {}).length
    ? ''
    : typeof extraJson?.engine_params === 'string'
      ? extraJson?.engine_params
      : JSON.stringify(extraJson?.engine_params);
  const engineParamsAnnotations = useJsonValidation(engineParamsValue, {
    errorPrefix: 'Invalid engine parameters JSON',
  });

  // One field per masked secret of a saved database. Mid-edit invalid JSON
  // keeps the fields of that database's last valid JSON.
  const conf = useCommonConf();
  // Read as the server reads it, so "5" means 5.
  const hintChars = Number(conf?.ENCRYPTED_EXTRA_HINT_CHARS ?? 0);
  const secureExtra = db?.masked_encrypted_extra;
  const [lastValid, setLastValid] = useState({ id: db?.id, json: secureExtra });
  const secureExtraIsValid = isValidJson(secureExtra);
  if (
    secureExtraIsValid &&
    (secureExtra !== lastValid.json || db?.id !== lastValid.id)
  ) {
    setLastValid({ id: db?.id, json: secureExtra });
  }
  const lastValidOfThisDatabase =
    lastValid.id === db?.id ? lastValid.json : undefined;
  const resolvedSecureExtra = secureExtraIsValid
    ? secureExtra
    : lastValidOfThisDatabase;
  const secretFields =
    typeof db?.id === 'number' &&
    hintChars > 0 &&
    resolvedSecureExtra?.includes('XXXXXXXXXX')
      ? resolveMaskedSecretFields(
          resolvedSecureExtra,
          db.engine_information?.encrypted_extra_sensitive_fields ?? {},
        )
      : [];

  // The stored tokens that expired or expire soon, listed under the editor,
  // and the new tokens pasted over them. While the JSON does not parse, Finish
  // cannot save a new token, so its line says so instead.
  const expiryNotes = expiryLines(
    db?.engine_information?.encrypted_extra_sensitive_fields ?? {},
    db?.engine_information?.encrypted_extra_expirations ?? {},
    replacedSecrets,
  ).map(line =>
    line.replaced && !secureExtraIsValid
      ? {
          ...line,
          text: t(
            "Secure extra isn't valid JSON, so the new %s can't be saved yet.",
            line.label,
          ),
          severity: 'error' as const,
        }
      : line,
  );
  const secureExtraRef = useRef<HTMLDivElement>(null);
  // Ace measures itself when it mounts. Mounted inside a panel or tab that is
  // still opening, it can keep a stale size and paint an empty editor, so it
  // re-measures on the frame after Security opens and after a focus scroll.
  const secureExtraEditorRef = useRef<Ace.Editor>();
  const [secureExtraEditorLoaded, setSecureExtraEditorLoaded] = useState(false);

  const theme = useTheme();
  const ExtraExtensionComponent = extraExtension?.component;
  const ExtraExtensionLogo = extraExtension?.logo;
  const ExtensionDescription = extraExtension?.description;
  const allowRunAsync = isFeatureEnabled(FeatureFlag.ForceSqlLabRunAsync)
    ? true
    : !!db?.allow_run_async;
  const isAllowRunAsyncDisabled = isFeatureEnabled(
    FeatureFlag.ForceSqlLabRunAsync,
  );
  const [activeKey, setActiveKey] = useState<string[] | undefined>();

  const [schemasText, setSchemasText] = useState<string>('');
  useEffect(() => {
    if (!db) return;
    const initialSchemas = (
      (extraJson?.schemas_allowed_for_file_upload as string[] | undefined) || []
    ).join(',');
    setSchemasText(initialSchemas);
  }, [db?.extra]);

  // Collapses the panels when SQL Lab exposure is switched off. Not on mount,
  // where nothing is open yet unless a focus request just opened Security.
  const wasExpandable = useRef(expandableModalIsOpen);
  useEffect(() => {
    if (
      wasExpandable.current &&
      !expandableModalIsOpen &&
      activeKey !== undefined
    ) {
      setActiveKey(undefined);
    }
    wasExpandable.current = expandableModalIsOpen;
    // See issue #34630 for why we omit `activeKey` from the dependency array
  }, [expandableModalIsOpen]);

  // A new focus request opens Security in the same render, so the editor is
  // mounted when the effect below scrolls to it.
  const [focusRequestShown, setFocusRequestShown] = useState<number>();
  if (focusSecureExtra && focusSecureExtra !== focusRequestShown) {
    setFocusRequestShown(focusSecureExtra);
    setActiveKey(['security']);
  }

  const securityOpen = !!activeKey?.includes('security');
  useEffect(() => {
    if (!securityOpen || !secureExtraEditorLoaded) return undefined;
    if (typeof requestAnimationFrame !== 'function') return undefined;
    const frame = requestAnimationFrame(() =>
      secureExtraEditorRef.current?.resize(true),
    );
    return () => cancelAnimationFrame(frame);
  }, [securityOpen, secureExtraEditorLoaded]);

  // Scrolls to Secure extra once the layout settles, then corrects once if the
  // smooth scroll left the editor outside the container. Centring keeps it
  // clear of the modal's sticky header.
  useEffect(() => {
    if (!focusSecureExtra) return undefined;
    if (typeof requestAnimationFrame !== 'function') return undefined;
    const startedAt = Date.now();
    let container: Element | undefined;
    let last: { height: number; top: number } | undefined;
    let stillFrames = 0;
    let frame = 0;
    let check: ReturnType<typeof setTimeout> | undefined;
    const correct = () => {
      const editor = secureExtraRef.current;
      if (!editor || !container) return;
      const box = editor.getBoundingClientRect();
      const view = container.getBoundingClientRect();
      if (box.top < view.top || box.bottom > view.bottom) {
        editor.scrollIntoView?.({ block: 'center', behavior: 'auto' });
      }
    };
    const settle = () => {
      const editor = secureExtraRef.current;
      if (editor && !container) container = scrollContainerOf(editor);
      const current =
        editor && container
          ? {
              height: container.scrollHeight,
              top: editor.getBoundingClientRect().top,
            }
          : undefined;
      stillFrames =
        current &&
        last &&
        current.height === last.height &&
        current.top === last.top
          ? stillFrames + 1
          : 0;
      last = current;
      const elapsed = Date.now() - startedAt;
      if (
        (stillFrames >= SCROLL_STILL_FRAMES && elapsed >= SCROLL_MIN_WAIT_MS) ||
        elapsed >= SCROLL_SETTLE_LIMIT_MS
      ) {
        editor?.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
        secureExtraEditorRef.current?.resize(true);
        check = setTimeout(() => {
          correct();
          onSecureExtraFocused?.();
        }, SCROLL_CHECK_MS);
        return;
      }
      frame = requestAnimationFrame(settle);
    };
    frame = requestAnimationFrame(settle);
    return () => {
      cancelAnimationFrame(frame);
      clearTimeout(check);
    };
  }, [focusSecureExtra, onSecureExtraFocused]);

  return (
    <Collapse
      expandIconPosition="end"
      accordion
      modalMode
      activeKey={activeKey}
      onChange={key => setActiveKey(key)}
      items={[
        {
          key: 'sql-lab',
          label: (
            <CollapseLabelInModal
              title={t('SQL Lab')}
              subtitle={t(
                'Adjust how this database will interact with SQL Lab.',
              )}
              testId="sql-lab-label-test"
            />
          ),
          children: (
            <>
              <StyledInputContainer css={no_margin_bottom}>
                <div className="input-container">
                  <Checkbox
                    id="expose_in_sqllab"
                    name="expose_in_sqllab"
                    indeterminate={false}
                    checked={!!db?.expose_in_sqllab}
                    onChange={onInputChange}
                  >
                    {t('Expose database in SQL Lab')}
                  </Checkbox>
                  <InfoTooltip
                    tooltip={t('Allow this database to be queried in SQL Lab')}
                  />
                </div>
                <StyledExpandableForm
                  className={cx('expandable', {
                    open: expandableModalIsOpen,
                    'ctas-open': createAsOpen,
                  })}
                >
                  <StyledInputContainer css={no_margin_bottom}>
                    <div className="input-container">
                      <Checkbox
                        id="allow_ctas"
                        name="allow_ctas"
                        indeterminate={false}
                        checked={!!db?.allow_ctas}
                        onChange={onInputChange}
                      >
                        {t('Allow CREATE TABLE AS')}
                      </Checkbox>
                      <InfoTooltip
                        tooltip={t(
                          'Allow creation of new tables based on queries',
                        )}
                      />
                    </div>
                  </StyledInputContainer>
                  <StyledInputContainer css={no_margin_bottom}>
                    <div className="input-container">
                      <Checkbox
                        id="allow_cvas"
                        name="allow_cvas"
                        indeterminate={false}
                        checked={!!db?.allow_cvas}
                        onChange={onInputChange}
                      >
                        {t('Allow CREATE VIEW AS')}
                      </Checkbox>
                      <InfoTooltip
                        tooltip={t(
                          'Allow creation of new views based on queries',
                        )}
                      />
                    </div>
                    <StyledInputContainer
                      className={cx('expandable', { open: createAsOpen })}
                    >
                      <div className="control-label">
                        {t('CTAS & CVAS SCHEMA')}
                      </div>
                      <div className="input-container">
                        <Input
                          type="text"
                          name="force_ctas_schema"
                          placeholder={t('Create or select schema...')}
                          onChange={onInputChange}
                          value={db?.force_ctas_schema || ''}
                        />
                      </div>
                      <div className="helper">
                        {t(
                          'Force all tables and views to be created in this schema when clicking CTAS or CVAS in SQL Lab.',
                        )}
                      </div>
                    </StyledInputContainer>
                  </StyledInputContainer>
                  <StyledInputContainer css={no_margin_bottom}>
                    <div className="input-container">
                      <Checkbox
                        id="allow_dml"
                        name="allow_dml"
                        indeterminate={false}
                        checked={!!db?.allow_dml}
                        onChange={onInputChange}
                      >
                        {t('Allow DDL and DML')}
                      </Checkbox>
                      <InfoTooltip
                        tooltip={t(
                          'Allow the execution of DDL (Data Definition Language: CREATE, DROP, TRUNCATE, etc.) and DML (Data Modification Language: INSERT, UPDATE, DELETE, etc)',
                        )}
                      />
                    </div>
                  </StyledInputContainer>
                  <StyledInputContainer css={no_margin_bottom}>
                    <div className="input-container">
                      <Checkbox
                        id="cost_estimate_enabled"
                        name="cost_estimate_enabled"
                        indeterminate={false}
                        checked={!!extraJson?.cost_estimate_enabled}
                        onChange={onExtraInputChange}
                      >
                        {t('Enable query cost estimation')}
                      </Checkbox>
                      <InfoTooltip
                        tooltip={t(
                          'For BigQuery, Presto, Trino, Postgres, Oracle, Snowflake, Redshift and ClickHouse, shows a button to compute cost before running a query.',
                        )}
                      />
                    </div>
                  </StyledInputContainer>
                  <StyledInputContainer css={no_margin_bottom}>
                    <div className="input-container">
                      <Checkbox
                        id="allows_virtual_table_explore"
                        name="allows_virtual_table_explore"
                        indeterminate={false}
                        // when `allows_virtual_table_explore` is not present in `extra` it defaults to true
                        checked={
                          extraJson?.allows_virtual_table_explore !== false
                        }
                        onChange={onExtraInputChange}
                      >
                        {t('Allow this database to be explored')}
                      </Checkbox>
                      <InfoTooltip
                        tooltip={t(
                          'When enabled, users are able to visualize SQL Lab results in Explore.',
                        )}
                      />
                    </div>
                  </StyledInputContainer>
                  <StyledInputContainer css={no_margin_bottom}>
                    <div className="input-container">
                      <Checkbox
                        id="disable_data_preview"
                        name="disable_data_preview"
                        indeterminate={false}
                        checked={!!extraJson?.disable_data_preview}
                        onChange={onExtraInputChange}
                      >
                        {t('Disable SQL Lab data preview queries')}
                      </Checkbox>
                      <InfoTooltip
                        tooltip={t(
                          'Disable data preview when fetching table metadata in SQL Lab. ' +
                            ' Useful to avoid browser performance issues when using ' +
                            ' databases with very wide tables.',
                        )}
                      />
                    </div>
                  </StyledInputContainer>
                  <StyledInputContainer>
                    <div className="input-container">
                      <Checkbox
                        id="expand_rows"
                        name="expand_rows"
                        indeterminate={false}
                        checked={!!extraJson?.schema_options?.expand_rows}
                        onChange={onExtraInputChange}
                      >
                        {t('Enable row expansion in schemas')}
                      </Checkbox>
                      <InfoTooltip
                        tooltip={t(
                          'For Trino, describe full schemas of nested ROW types, expanding them with dotted paths',
                        )}
                      />
                    </div>
                  </StyledInputContainer>
                </StyledExpandableForm>
              </StyledInputContainer>
            </>
          ),
        },
        {
          key: 'performance',
          label: (
            <CollapseLabelInModal
              title={t('Performance')}
              subtitle={t('Adjust performance settings of this database.')}
              testId="performance-label-test"
            />
          ),
          children: (
            <>
              <StyledInputContainer className="mb-8">
                <div className="control-label">{t('Chart cache timeout')}</div>
                <div className="input-container">
                  <Input
                    type="number"
                    name="cache_timeout"
                    min={-1}
                    value={db?.cache_timeout ?? ''}
                    placeholder={t('Enter duration in seconds')}
                    onChange={onInputChangeValidateTimeout}
                    data-test="cache-timeout-test"
                  />
                </div>
                <div className="helper">
                  {t(
                    'Duration (in seconds) of the caching timeout for charts of this database.' +
                      ' A timeout of 0 indicates that the cache never expires, and -1 bypasses the cache.' +
                      ' Note this defaults to the global timeout if undefined.',
                  )}
                </div>
              </StyledInputContainer>
              <StyledInputContainer>
                <div className="control-label">{t('Schema cache timeout')}</div>
                <div className="input-container">
                  <Input
                    type="number"
                    name="schema_cache_timeout"
                    min={0}
                    value={
                      extraJson?.metadata_cache_timeout?.schema_cache_timeout ??
                      ''
                    }
                    placeholder={t('Enter duration in seconds')}
                    onChange={onExtraInputChangeNonNegative}
                    data-test="schema-cache-timeout-test"
                  />
                </div>
                <div className="helper">
                  {t(
                    'Duration (in seconds) of the metadata caching timeout for schemas of ' +
                      'this database. If left unset, the cache never expires.',
                  )}
                </div>
              </StyledInputContainer>
              <StyledInputContainer>
                <div className="control-label">{t('Table cache timeout')}</div>
                <div className="input-container">
                  <Input
                    type="number"
                    name="table_cache_timeout"
                    min={0}
                    value={
                      extraJson?.metadata_cache_timeout?.table_cache_timeout ??
                      ''
                    }
                    placeholder={t('Enter duration in seconds')}
                    onChange={onExtraInputChangeNonNegative}
                    data-test="table-cache-timeout-test"
                  />
                </div>
                <div className="helper">
                  {t(
                    'Duration (in seconds) of the metadata caching timeout for tables of ' +
                      'this database. If left unset, the cache never expires. ',
                  )}
                </div>
              </StyledInputContainer>
              <StyledInputContainer css={{ no_margin_bottom }}>
                <div className="input-container">
                  <Checkbox
                    id="allow_run_async"
                    name="allow_run_async"
                    indeterminate={false}
                    checked={allowRunAsync}
                    onChange={onInputChange}
                  >
                    {t('Asynchronous query execution')}
                  </Checkbox>
                  <InfoTooltip
                    tooltip={t(
                      'Operate the database in asynchronous mode, meaning that the queries ' +
                        'are executed on remote workers as opposed to on the web server itself. ' +
                        'This assumes that you have a Celery worker setup as well as a results ' +
                        'backend. Refer to the installation docs for more information.',
                    )}
                  />
                  {isAllowRunAsyncDisabled && (
                    <InfoTooltip
                      iconStyle={{ color: theme.colorError }}
                      tooltip={t(
                        'This option has been disabled by the administrator.',
                      )}
                    />
                  )}
                </div>
              </StyledInputContainer>
              <StyledInputContainer css={{ no_margin_bottom }}>
                <div className="input-container">
                  <Checkbox
                    id="cancel_query_on_windows_unload"
                    name="cancel_query_on_windows_unload"
                    indeterminate={false}
                    checked={!!extraJson?.cancel_query_on_windows_unload}
                    onChange={onExtraInputChange}
                  >
                    {t('Cancel query on window unload event')}
                  </Checkbox>
                  <InfoTooltip
                    tooltip={t(
                      'Terminate running queries when browser window closed or navigated ' +
                        'to another page. Available for Presto, Hive, MySQL, Postgres and ' +
                        'Snowflake databases.',
                    )}
                  />
                </div>
              </StyledInputContainer>
            </>
          ),
        },
        {
          key: 'security',
          label: (
            <CollapseLabelInModal
              title={t('Security')}
              testId="security-label-test"
              subtitle={t('Add extra connection information.')}
            />
          ),
          children: (
            <>
              <StyledInputContainer>
                <div className="input-container">
                  <Checkbox
                    id="per_user_caching"
                    name="per_user_caching"
                    indeterminate={false}
                    checked={!!extraJson?.per_user_caching}
                    onChange={onExtraInputChange}
                  >
                    {t('Per user caching')}
                  </Checkbox>
                  <InfoTooltip
                    tooltip={t(
                      'Cache data separately for each user based on their data access roles and permissions. ' +
                        'When disabled, a single cache will be used for all users.',
                    )}
                  />
                </div>
              </StyledInputContainer>
              <StyledInputContainer>
                <div className="input-container">
                  <Checkbox
                    id="impersonate_user"
                    name="impersonate_user"
                    indeterminate={false}
                    checked={!!db?.impersonate_user}
                    onChange={onInputChange}
                  >
                    {isBigQuery
                      ? t('Impersonate logged in user')
                      : t(
                          'Impersonate logged in user (Presto, Trino, Drill, Hive, Databricks, Snowflake and Google Sheets)',
                        )}
                  </Checkbox>
                  <InfoTooltip
                    tooltip={
                      isBigQuery
                        ? t(
                            'Also select Use BigQuery OAuth2 to run queries with each user’s own Google account.',
                          )
                        : t(
                            'If Presto or Trino, all the queries in SQL Lab are going to be executed as the ' +
                              'currently logged on user who must have permission to run them. If Hive ' +
                              'and hive.server2.enable.doAs is enabled, will run the queries as ' +
                              'service account, but impersonate the currently logged on user via ' +
                              'hive.server2.proxy.user property. If Databricks, uses OAuth2 to ' +
                              'authenticate as the currently logged on user. If Snowflake or Google ' +
                              'Sheets, and OAuth authentication is configured for the database, will ' +
                              'run the queries as the currently logged on user via their own OAuth2 ' +
                              'credentials. Snowflake OAuth2 connections also require it for ' +
                              'embedded guest credentials.',
                          )
                    }
                  />
                </div>
              </StyledInputContainer>
              {isBigQuery && (
                <StyledInputContainer>
                  <div className="input-container">
                    <Checkbox
                      id="use_bigquery_oauth2"
                      name="use_bigquery_oauth2"
                      checked={extraJson?.use_bigquery_oauth2 === true}
                      disabled={!db?.impersonate_user}
                      onChange={onExtraInputChange}
                    >
                      {t('Use BigQuery OAuth2')}
                    </Checkbox>
                    <InfoTooltip
                      tooltip={t(
                        'Requires impersonation and a configured OAuth2 client. Each user authorizes Superset separately.',
                      )}
                    />
                  </div>
                </StyledInputContainer>
              )}
              {isFileUploadSupportedByEngine && (
                <StyledInputContainer>
                  <div className="input-container">
                    <Checkbox
                      id="allow_file_upload"
                      name="allow_file_upload"
                      indeterminate={false}
                      checked={!!db?.allow_file_upload}
                      onChange={onInputChange}
                    >
                      {t('Allow file uploads to database')}
                    </Checkbox>
                  </div>
                </StyledInputContainer>
              )}
              {isFileUploadSupportedByEngine && !!db?.allow_file_upload && (
                <StyledInputContainer className="extra-container">
                  <div className="control-label">
                    {t('Schemas allowed for File upload')}
                  </div>
                  <div className="input-container">
                    <Input
                      type="text"
                      name="schemas_allowed_for_file_upload"
                      value={schemasText}
                      placeholder={t('e.g. schema1,schema2')}
                      onChange={e => setSchemasText(e.target.value)}
                      onBlur={() =>
                        onExtraInputChange({
                          target: {
                            type: 'text',
                            name: 'schemas_allowed_for_file_upload',
                            value: schemasText,
                          },
                        } as ChangeEvent<HTMLInputElement>)
                      }
                    />
                  </div>
                  <div className="helper">
                    {t(
                      'A comma-separated list of schemas that files are allowed to upload to.',
                    )}
                  </div>
                </StyledInputContainer>
              )}
              <StyledInputContainer ref={secureExtraRef}>
                <div className="control-label">{t('Secure extra')}</div>
                <div className="input-container">
                  <StyledJsonEditor
                    name="masked_encrypted_extra"
                    onLoad={(editor: Ace.Editor) => {
                      secureExtraEditorRef.current = editor;
                      setSecureExtraEditorLoaded(true);
                    }}
                    value={db?.masked_encrypted_extra || ''}
                    placeholder={t('Secure extra')}
                    onChange={(json: string) =>
                      onEditorChange({ json, name: 'masked_encrypted_extra' })
                    }
                    width="100%"
                    height="160px"
                    annotations={secureExtraAnnotations}
                  />
                </div>
                <div className="helper">
                  <div>
                    {t(
                      'JSON string containing additional connection configuration. ' +
                        'This is used to provide connection information for systems ' +
                        'like Hive, Presto and BigQuery which do not conform to the ' +
                        'username:password syntax normally used by SQLAlchemy.',
                    )}
                  </div>
                  {/* Announces the lines that change as a token is pasted. */}
                  <div aria-live="polite">
                    {expiryNotes.map(({ path, text, severity }) => (
                      // The icon carries the severity; the text stays readable.
                      <Flex
                        key={path}
                        data-test="secure-extra-expiry-note"
                        align="center"
                        gap={theme.sizeUnit}
                      >
                        {severity === 'success' ? (
                          <Icons.CheckCircleFilled
                            iconSize="s"
                            iconColor={theme.colorSuccess}
                            aria-hidden
                          />
                        ) : (
                          <Icons.ExclamationCircleFilled
                            iconSize="s"
                            iconColor={
                              severity === 'error'
                                ? theme.colorError
                                : theme.colorWarning
                            }
                            aria-hidden
                          />
                        )}
                        <Typography.Text
                          type={severity === 'error' ? 'danger' : undefined}
                          // Typography sets body size; the helper is small.
                          style={{ fontSize: theme.fontSizeSM }}
                        >
                          {text}
                        </Typography.Text>
                      </Flex>
                    ))}
                  </div>
                </div>
              </StyledInputContainer>
              {typeof db?.id === 'number' && secretFields.length > 0 && (
                <SecureExtraHints
                  // A different database or a save remounts, so no revealed hint
                  // survives.
                  key={`${db.id}:${secretsGeneration}`}
                  databaseId={db.id}
                  fields={secretFields}
                  // The server reveals an ending only for values 4x as long.
                  minLength={4 * hintChars}
                />
              )}
              <StyledInputContainer>
                <div className="control-label">{t('Root certificate')}</div>
                <div className="input-container">
                  <Input.TextArea
                    name="server_cert"
                    value={db?.server_cert || ''}
                    placeholder={t('Enter CA_BUNDLE')}
                    onChange={onTextChange}
                  />
                </div>
                <div className="helper">
                  {t(
                    'Optional CA_BUNDLE contents to validate HTTPS requests. Only ' +
                      'available on certain database engines.',
                  )}
                </div>
              </StyledInputContainer>
            </>
          ),
        },
        ...(extraExtension && ExtraExtensionComponent && ExtensionDescription
          ? [
              {
                key: extraExtension?.title,
                ...(extraExtension.enabled?.()
                  ? {}
                  : { collapsible: 'disabled' as const }),
                label: (
                  <CollapseLabelInModal
                    key={extraExtension?.title}
                    title={
                      <>
                        {ExtraExtensionLogo && <ExtraExtensionLogo />}
                        {extraExtension?.title}
                      </>
                    }
                    subtitle={<ExtensionDescription />}
                  />
                ),
                children: (
                  <StyledInputContainer css={no_margin_bottom}>
                    <ExtraExtensionComponent
                      db={db}
                      onEdit={extraExtension.onEdit}
                    />
                  </StyledInputContainer>
                ),
              },
            ]
          : []),
        {
          key: 'other',
          label: (
            <CollapseLabelInModal
              title={t('Other')}
              subtitle={t('Additional settings.')}
              testId="other-label-test"
            />
          ),
          children: (
            <>
              <StyledInputContainer>
                <div className="control-label">{t('Metadata Parameters')}</div>
                <div className="input-container">
                  <StyledJsonEditor
                    name="metadata_params"
                    placeholder={t('Metadata Parameters')}
                    onChange={(json: string) =>
                      onExtraEditorChange({ json, name: 'metadata_params' })
                    }
                    width="100%"
                    height="160px"
                    value={
                      !Object.keys(extraJson?.metadata_params || {}).length
                        ? ''
                        : typeof extraJson?.metadata_params === 'string'
                          ? extraJson?.metadata_params
                          : JSON.stringify(extraJson?.metadata_params)
                    }
                    annotations={metadataParamsAnnotations}
                  />
                </div>
                <div className="helper">
                  <div>
                    {t(
                      'The metadata_params object gets unpacked into the sqlalchemy.MetaData call.',
                    )}
                  </div>
                </div>
              </StyledInputContainer>
              <StyledInputContainer>
                <div className="control-label">{t('Engine Parameters')}</div>
                <div className="input-container">
                  <StyledJsonEditor
                    name="engine_params"
                    placeholder={t('Engine Parameters')}
                    onChange={(json: string) =>
                      onExtraEditorChange({ json, name: 'engine_params' })
                    }
                    width="100%"
                    height="160px"
                    value={
                      !Object.keys(extraJson?.engine_params || {}).length
                        ? ''
                        : extraJson?.engine_params
                    }
                    annotations={engineParamsAnnotations}
                  />
                </div>
                <div className="helper">
                  <div>
                    {t(
                      'The engine_params object gets unpacked into the sqlalchemy.create_engine call.',
                    )}
                  </div>
                </div>
              </StyledInputContainer>
              <StyledInputContainer>
                <div className="control-label" data-test="version-label-test">
                  {t('Version')}
                </div>
                <div
                  className="input-container"
                  data-test="version-spinbutton-test"
                >
                  <Input
                    type="text"
                    name="version"
                    placeholder={t('Version number')}
                    onChange={onExtraInputChange}
                    value={extraJson?.version || ''}
                  />
                </div>
                <div className="helper">
                  {t(
                    'Specify the database version. This is used with Presto for query cost ' +
                      'estimation, and Dremio for syntax changes, among others.',
                  )}
                </div>
              </StyledInputContainer>
              <StyledInputContainer css={no_margin_bottom}>
                <div className="input-container">
                  <Checkbox
                    id="disable_drill_to_detail"
                    name="disable_drill_to_detail"
                    indeterminate={false}
                    checked={!!extraJson?.disable_drill_to_detail}
                    onChange={onExtraInputChange}
                  >
                    {t('Disable drill to detail')}
                  </Checkbox>
                  <InfoTooltip
                    tooltip={t(
                      'Disables the drill to detail feature for this database.',
                    )}
                  />
                </div>
              </StyledInputContainer>
              {supportsDynamicCatalog && (
                <StyledInputContainer css={no_margin_bottom}>
                  <div className="input-container">
                    <Checkbox
                      id="allow_multi_catalog"
                      name="allow_multi_catalog"
                      indeterminate={false}
                      checked={!!extraJson?.allow_multi_catalog}
                      onChange={onExtraInputChange}
                    >
                      {t('Allow changing catalogs')}
                    </Checkbox>
                    <InfoTooltip
                      tooltip={t(
                        'Give access to multiple catalogs in a single database connection.',
                      )}
                    />
                  </div>
                </StyledInputContainer>
              )}
            </>
          ),
        },
      ]}
    />
  );
};

export default ExtraOptions;
