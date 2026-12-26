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
  forwardRef,
  type ReactNode,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { t } from '@apache-superset/core/translation';
import { css, type SupersetTheme, useTheme } from '@apache-superset/core/theme';
import {
  Button,
  Checkbox,
  Divider,
  Flex,
  FormItem,
  Icons,
  InfoTooltip,
  Input,
  Label,
  Select,
  Tooltip,
  Typography,
} from '@superset-ui/core/components';
import FieldLabelWithTooltip from '../FieldLabelWithTooltip';
import { parseExtra } from '../../datasetCertification';
import PartitionDataValidation from './PartitionDataValidation';
import StatusText, {
  errorTextColor,
  focusRing,
  inlineLink,
  OneLineError,
} from './StatusText';
import { useDebouncedCommit } from './useDebouncedCommit';
import { usePartitionMappingPreview } from './usePartitionMappingPreview';
import {
  defaultPreset,
  followsDefaultColumn,
  isNumericType,
  mappingIsActive,
  mappingTransformOf,
  misplacedTemporalPreset,
  notADateMessage,
  onKeyActivate,
  partitionMappingErrors,
  presetForTransform,
  presetLabel,
  previewOperatorFor,
  sampleValuesFor,
  sourceColumnOf,
  valueTransformIssues,
} from './utils';
import type {
  PartitionMappingColumn,
  PartitionMappingDatasource,
  PartitionMappingIssue,
  PartitionValueTransformPreset,
} from './types';

/** The Convert select's value while a custom expression is in use. */
const CUSTOM = '__custom__';

/**
 * The time range the example previews for a date source: a month, the shape
 * an Explore time range has, so both bounds show.
 */
const RANGE_START = '2026-01-01 00:00:00';
const RANGE_END = '2026-02-01 00:00:00';

function FieldLabel({ label, tooltip }: { label: string; tooltip: ReactNode }) {
  return (
    <FieldLabelWithTooltip>
      <span>{label}</span>
      {/* On focus too: the Convert tooltip carries the preset's SQL. */}
      <InfoTooltip tooltip={tooltip} trigger={['hover', 'focus']} />
    </FieldLabelWithTooltip>
  );
}

/** The block's own label, the same label row as Default datetime column. */
function PartitionFilterLabel() {
  return (
    <FieldLabel
      label={t('Partition filter')}
      tooltip={t(
        'Speeds up charts on partitioned tables. When a chart filters on a column, Superset also filters the partition column, so the database reads only the partitions it needs. Only use it if the partition column always matches the converted value.',
      )}
    />
  );
}

/** A change the owner can take back, as one line with its action. */
interface PartitionFilterNotice {
  message: string;
  /** The link's label, such as "Undo". */
  action: string;
  onAction: () => void;
}

/**
 * A predicate in the example. One longer than the line wraps inside its own
 * box, rather than the box splitting across lines; the line's gap spaces it,
 * without antd's inline margin on top.
 */
const predicate = css`
  min-width: 0;
  & > code {
    display: block;
    margin: 0;
    overflow-wrap: anywhere;
  }
`;

/**
 * One height for every line of the example, so items on different lines --
 * and the label column beside them -- share their centres.
 */
const exampleLine = (theme: SupersetTheme) => css`
  display: flex;
  align-items: center;
  min-height: ${theme.controlHeightSM}px;
`;

/**
 * The notice inside the card, where the change happened: a floating message
 * would cover the dataset modal it is about. A status line with a link, so it
 * reads as part of the card in either theme.
 */
function NoticeLine({ notice }: { notice: PartitionFilterNotice }) {
  const theme = useTheme();
  return (
    <Flex
      // A status, so a screen reader hears it arrive.
      component="output"
      wrap
      align="center"
      // Room for the link's focus ring.
      gap={theme.sizeUnit * 2}
      data-test="partition-filter-notice"
    >
      <StatusText>{notice.message}</StatusText>
      <Button buttonStyle="link" onClick={notice.onAction} css={inlineLink}>
        {notice.action}
      </Button>
    </Flex>
  );
}

interface PartitionFilterFieldsProps {
  datasource: PartitionMappingDatasource;
  /**
   * Physical columns: what the partition column may be. The engine cannot
   * partition on a calculated column.
   */
  columns: PartitionMappingColumn[];
  /**
   * Every column, physical and calculated: what charts may filter on, and
   * what exists when the mapping is validated.
   */
  allColumns: PartitionMappingColumn[];
  /** Outline the card briefly, after a tag or link jumped here. */
  highlighted?: boolean;
  /**
   * What the server refused in the last save, shown at the field it names
   * until the next edit.
   */
  serverIssues?: PartitionMappingIssue[];
  onSetUp: () => void;
  /** `null` goes back to following the default datetime column. */
  onSourceChange: (columnName: string | null) => void;
  onPresetChange: (preset: PartitionValueTransformPreset) => void;
  /** Switch to a custom expression, keeping the current SQL to edit. */
  onCustomExpression: () => void;
  onTransformChange: (transform: string | null) => void;
  onMonotonicChange: (isMonotonic: boolean) => void;
  /** `null` removes the partition filter, as the delete icon does. */
  onPartitionColumnChange: (columnName: string | null) => void;
  onRemove: () => void;
  /** The last change with a way back, until the next edit to the filter. */
  notice?: PartitionFilterNotice;
  /**
   * The errors only the card knows, for the editor to block Save on: the
   * example's verdict, and a filter still waiting for its partition column.
   * Not while the example is loading or paused.
   */
  onIssuesChange?: (issues: string[]) => void;
}

/**
 * The "Partition filter" card in Default Column Settings.
 *
 * The whole feature in one place: the column charts filter on, how its value
 * is converted, and the partition column that is also filtered, in one row,
 * with a live example of the predicate underneath. Hidden entirely when the
 * flag is off or the engine cannot use it -- the caller gates on
 * `partitionFilterMappingEnabled`.
 */
const PartitionFilterFields = forwardRef<
  HTMLDivElement,
  PartitionFilterFieldsProps
>(function PartitionFilterFields(
  {
    datasource,
    columns,
    allColumns,
    highlighted = false,
    serverIssues,
    onSetUp,
    onSourceChange,
    onPresetChange,
    onCustomExpression,
    onTransformChange,
    onMonotonicChange,
    onPartitionColumnChange,
    onRemove,
    notice,
    onIssuesChange,
  },
  ref,
) {
  const theme = useTheme();
  const presets = useMemo(
    () => datasource.partition_value_transform_presets ?? [],
    [datasource.partition_value_transform_presets],
  );
  const partitionColumn = datasource.partition_column ?? null;
  // Set up without a partition column to suggest, the row stays open for the
  // owner to pick one. The filter only exists once they have.
  const [drafting, setDrafting] = useState(false);
  useEffect(() => {
    if (partitionColumn) {
      setDrafting(false);
    }
  }, [partitionColumn]);
  // The row renders only with a partition column or while drafting, and in
  // both cases this is the mapped column, as `resolveMappedColumn` reads it.
  const mappedColumn = sourceColumnOf(datasource);
  const following = followsDefaultColumn(datasource);
  const mappedRow = allColumns.find(
    column => column.column_name === mappedColumn,
  );
  const { transform: storedTransform, isMonotonic } = mappingTransformOf(
    datasource,
    allColumns,
  );
  const matchedPreset = presetForTransform(
    presets,
    storedTransform,
    isMonotonic,
  );
  // Picking "Custom expression…" keeps the preset's SQL to edit, which would
  // otherwise be recognised as that preset again straight away.
  const [customPicked, setCustomPicked] = useState(false);
  // Waiting for its first partition column, the filter has no conversion
  // yet -- one is guessed when the column is picked -- so Convert waits too,
  // rather than opening an empty custom expression already in error.
  const awaitingConversion =
    !partitionColumn && !storedTransform && !customPicked;
  const isCustom = customPicked || (!matchedPreset && !awaitingConversion);
  useEffect(() => {
    if (!partitionColumn) {
      setCustomPicked(false);
    }
  }, [partitionColumn]);
  // Removing closes the row from either state. The effects above only see a
  // partition column come or go, and a filter still waiting for its first
  // one has none to lose.
  const closeRow = () => {
    setDrafting(false);
    setCustomPicked(false);
  };
  const remove = () => {
    closeRow();
    onRemove();
  };

  const {
    value: expression,
    onChange: onExpressionChange,
    flush,
  } = useDebouncedCommit(storedTransform, next =>
    onTransformChange(next || null),
  );
  const transform = isCustom ? expression : (storedTransform ?? '');

  const isTemporalSource = Boolean(mappedRow?.is_dttm);
  // Blocks the save too (`partitionMappingErrors`), so it is an error here.
  const notADate = Boolean(misplacedTemporalPreset(presets, mappedRow));
  const expressionIssue = isCustom
    ? valueTransformIssues(mappedRow, expression)[0]
    : undefined;
  const columnIssues = useMemo(
    () => partitionMappingErrors(datasource, allColumns),
    [datasource, allColumns],
  );
  const serverIssueFor = (field: PartitionMappingIssue['field']) =>
    serverIssues?.find(issue => issue.field === field)?.message;
  const issueFor = (field: 'partition_column' | 'partition_mapped_column') =>
    columnIssues.find(issue => issue.field === field)?.message ??
    serverIssueFor(field);

  const rangeMode = isTemporalSource && isMonotonic;
  const { preview, loading, requestError, rateLimited, retry } =
    usePartitionMappingPreview({
      datasetId: datasource.id,
      mappedColumn: mappedColumn ?? '',
      partitionColumn: partitionColumn ?? '',
      valueTransform: transform,
      sampleValues: rangeMode ? [RANGE_START] : sampleValuesFor(mappedRow),
      operator: rangeMode ? '>=' : previewOperatorFor(mappedRow),
      rangeEnd: rangeMode ? RANGE_END : undefined,
      isMonotonic,
      enabled: Boolean(partitionColumn && mappedColumn) && !notADate,
      // The endpoint resolves names against the *saved* columns, and
      // `datasource.columns` is the set the modal opened with -- the editor
      // never writes it back -- so a column only synced from source is absent
      // there. No list at all means no information, which falls back to
      // asking.
      columnsAreSaved:
        datasource.columns === undefined ||
        [mappedColumn, partitionColumn].every(
          name =>
            !name || datasource.columns!.some(col => col.column_name === name),
        ),
    });

  const previewError =
    preview && !preview.valid && preview.reason !== 'unsaved'
      ? preview.error
      : undefined;
  const conversionError =
    expressionIssue?.message ??
    serverIssueFor('partition_value_transform') ??
    previewError;
  const example = !conversionError && !notADate && preview?.valid && preview;

  // Reported only when they change, so an editor that has not heard of any
  // is not asked to validate again for nothing.
  const cardIssues = [
    ...(drafting && !partitionColumn ? [t('Pick the partition column.')] : []),
    ...(previewError && !loading && !rateLimited ? [previewError] : []),
  ];
  const issuesKey = JSON.stringify(cardIssues);
  const reportedIssues = useRef('[]');
  useEffect(() => {
    if (issuesKey !== reportedIssues.current) {
      reportedIssues.current = issuesKey;
      onIssuesChange?.(JSON.parse(issuesKey));
    }
  }, [issuesKey, onIssuesChange]);

  if (!partitionColumn && !drafting) {
    return (
      <Flex
        vertical
        gap={theme.sizeUnit}
        ref={ref}
        // Focusable, so a tag that jumps here can move focus too.
        tabIndex={-1}
        data-test="partition-filter-fields"
      >
        <PartitionFilterLabel />
        <Flex wrap align="center" gap={theme.sizeUnit * 4}>
          {notice && <NoticeLine notice={notice} />}
          <Button
            buttonStyle="link"
            icon={<Icons.PlusOutlined />}
            onClick={() => {
              setDrafting(true);
              onSetUp();
            }}
            data-test="partition-filter-set-up"
            css={css`
              padding: 0;
            `}
          >
            {t('Set up partition filter')}
          </Button>
        </Flex>
      </Flex>
    );
  }

  const sourceOptions = allColumns
    .filter(column => column.column_name !== partitionColumn)
    .map(column => ({ value: column.column_name, label: column.column_name }));
  const partitionOptions = columns
    .filter(column => column.column_name !== mappedColumn)
    .map(column => ({ value: column.column_name, label: column.column_name }));
  // Two groups, so "Custom expression…" stays first, above a divider, rather
  // than being sorted in among the presets -- and is still an option, which
  // the arrow keys and Enter reach like any other.
  //
  // A date-only preset is left out for a source that is not a date: it would
  // block the save (`misplacedTemporalPreset`). Unless it is the one in use,
  // which stays so the select can still name it next to the error.
  const presetOptions = [
    {
      label: <span aria-hidden />,
      options: [{ value: CUSTOM, label: t('Custom expression…') }],
    },
    {
      label: (
        <Divider
          css={css`
            margin: 0;
          `}
        />
      ),
      options: presets
        .filter(
          preset =>
            isTemporalSource ||
            !preset.temporal_only ||
            preset.key === matchedPreset?.key,
        )
        .map(preset => ({ value: preset.key, label: presetLabel(preset) })),
    },
  ];
  const fallbackPreset = defaultPreset(presets, isTemporalSource);

  const timezone = parseExtra(datasource.extra ?? undefined)?.timezone;
  const datasetTimezone = typeof timezone === 'string' ? timezone : undefined;
  const partitionType = columns.find(
    column => column.column_name === partitionColumn,
  )?.type;

  const arrow = (
    <Icons.ArrowRightOutlined
      aria-hidden
      iconColor={theme.colorTextTertiary}
      css={css`
        display: inline-flex;
        align-items: center;
        height: ${theme.controlHeight}px;
      `}
    />
  );

  return (
    <Flex vertical gap={theme.sizeUnit} data-test="partition-filter-fields">
      <PartitionFilterLabel />
      <div
        ref={ref}
        tabIndex={-1}
        data-test="partition-filter"
        css={css`
          border: 1px solid ${theme.colorBorderSecondary};
          border-radius: ${theme.borderRadiusLG}px;
          padding: ${theme.sizeUnit * 4}px;
          outline: 2px solid ${highlighted ? theme.colorPrimary : 'transparent'};
          outline-offset: 2px;
          transition: outline-color ${theme.motionDurationMid};
          .ant-form-item {
            margin-bottom: 0;
          }
          /* A field's message at the card's status size, in a colour that
             reads at 4.5:1: antd's colorTextDescription and colorError are
             both under it. */
          && .ant-form-item-explain {
            font-size: ${theme.fontSizeSM}px;
            color: ${theme.colorTextSecondary};
          }
          && .ant-form-item-explain-error {
            color: ${errorTextColor(theme)};
          }
        `}
      >
        <Flex vertical gap={theme.sizeUnit * 3}>
          <div
            css={css`
              display: grid;
              grid-template-columns:
                minmax(0, 1fr) auto minmax(0, 1fr) auto minmax(0, 1fr)
                auto;
              column-gap: ${theme.sizeUnit * 2}px;
              row-gap: ${theme.sizeUnit}px;
              align-items: start;
            `}
          >
            <FieldLabel
              label={t('When charts filter on')}
              tooltip={t(
                'Follows the default datetime column unless you pick another column.',
              )}
            />
            <span />
            <FieldLabel
              label={t('Convert the value')}
              tooltip={
                <>
                  {t(
                    'How a value becomes a partition value. Presets keep date order, so date ranges are sped up too.',
                  )}
                  {!isCustom && storedTransform && (
                    <>
                      <br />
                      {t('SQL: %(sql)s', { sql: storedTransform })}
                    </>
                  )}
                </>
              }
            />
            <span />
            <FieldLabel
              label={t('Also filter partition column')}
              tooltip={t(
                'The column the table is partitioned by. One per dataset.',
              )}
            />
            <span />

            {/* A missing column blocks the save, so it is an error too. */}
            <FormItem
              validateStatus={
                issueFor('partition_mapped_column') || !mappedColumn
                  ? 'error'
                  : undefined
              }
              help={
                issueFor('partition_mapped_column') ??
                (!mappedColumn
                  ? t('Pick the column charts filter on.')
                  : undefined)
              }
            >
              <Select
                ariaLabel={t('When charts filter on')}
                options={sourceOptions}
                value={mappedColumn ?? undefined}
                onChange={value => onSourceChange((value as string) ?? null)}
                labelRender={({ value, label }) =>
                  following && value === datasource.main_dttm_col ? (
                    <>
                      {label}{' '}
                      <Typography.Text
                        css={css`
                          color: ${theme.colorTextSecondary};
                        `}
                      >
                        {t('(default)')}
                      </Typography.Text>
                    </>
                  ) : (
                    label
                  )
                }
                allowClear={!following && Boolean(datasource.main_dttm_col)}
                placeholder={t('Select column')}
                data-test="partition-filter-source"
              />
            </FormItem>
            {arrow}
            <FormItem
              validateStatus={
                notADate || (!isCustom && conversionError) ? 'error' : undefined
              }
              help={
                notADate
                  ? notADateMessage(mappedColumn)
                  : !isCustom
                    ? conversionError && (
                        <OneLineError>{conversionError}</OneLineError>
                      )
                    : undefined
              }
            >
              <Select
                ariaLabel={t('Convert the value')}
                options={presetOptions}
                value={isCustom ? CUSTOM : matchedPreset?.key}
                // Nowhere for a conversion to go until there is a source.
                disabled={!mappedColumn}
                onChange={value => {
                  const preset = presets.find(item => item.key === value);
                  if (value === CUSTOM) {
                    setCustomPicked(true);
                    onCustomExpression();
                  } else if (preset) {
                    setCustomPicked(false);
                    onPresetChange(preset);
                  } else if (value === undefined && fallbackPreset) {
                    setCustomPicked(false);
                    onPresetChange(fallbackPreset);
                  }
                }}
                // In the order the engine lists them; the two groups keep
                // "Custom expression…" first.
                sortComparator={() => 0}
                popupRender={menu => (
                  <div
                    css={css`
                      /* The custom group's empty title; the divider is the
                         presets group's. A search that hides the custom
                         group leaves the divider first, with nothing to
                         divide, so it goes too. */
                      .ant-select-item-group:first-child {
                        display: none;
                      }
                      /* A group title is an option-sized row; the divider's
                         is only the line, with the list's own gap above and
                         below it. */
                      .ant-select-item-group {
                        min-height: 0;
                        padding: ${theme.sizeUnit}px 0;
                      }
                    `}
                  >
                    {menu}
                  </div>
                )}
                allowClear={
                  Boolean(fallbackPreset) &&
                  (isCustom || matchedPreset?.key !== fallbackPreset?.key)
                }
                placeholder={t('Select conversion')}
                data-test="partition-filter-convert"
              />
            </FormItem>
            {arrow}
            <FormItem
              validateStatus={
                issueFor('partition_column') || !partitionColumn
                  ? 'error'
                  : undefined
              }
              help={
                issueFor('partition_column') ??
                (!partitionColumn ? t('Pick the partition column.') : undefined)
              }
            >
              <Select
                ariaLabel={t('Also filter partition column')}
                options={partitionOptions}
                value={partitionColumn ?? undefined}
                onChange={value => {
                  if (!value) {
                    // Clearing removes the filter, as the delete icon does.
                    closeRow();
                  }
                  onPartitionColumnChange((value as string) ?? null);
                }}
                allowClear
                placeholder={t('Select column')}
                data-test="partition-filter-partition-column"
              />
            </FormItem>
            <Tooltip
              title={t('Remove partition filter')}
              trigger={['hover', 'focus']}
            >
              <Icons.DeleteOutlined
                aria-label={t('Remove partition filter')}
                tabIndex={0}
                onClick={remove}
                onKeyDown={onKeyActivate(remove)}
                iconSize="l"
                data-test="partition-filter-remove"
                css={css`
                  display: inline-flex;
                  align-items: center;
                  justify-content: center;
                  height: ${theme.controlHeight}px;
                  padding: 0 ${theme.sizeUnit}px;
                  border-radius: ${theme.borderRadius}px;
                  color: ${theme.colorTextTertiary};
                  &:hover,
                  &:focus-visible {
                    color: ${theme.colorError};
                  }
                  ${focusRing(theme)}
                `}
              />
            </Tooltip>
          </div>

          {notice && <NoticeLine notice={notice} />}

          {/* Two blocks at the card's field gap, each a control with what
            belongs to it (its label, its help) a size unit away. */}
          {isCustom && (
            <Flex vertical gap={theme.sizeUnit}>
              <FieldLabel
                label={t('Expression')}
                tooltip={t(
                  'Any SQL your database accepts. :value is replaced with the filter value.',
                )}
              />
              <FormItem
                validateStatus={conversionError ? 'error' : undefined}
                help={
                  conversionError && (
                    <OneLineError>{conversionError}</OneLineError>
                  )
                }
              >
                <Input
                  aria-label={t('Expression')}
                  value={expression}
                  onChange={event => onExpressionChange(event.target.value)}
                  // The commit is debounced and the modal's payload reads
                  // committed state only, so a finished edit is pushed out
                  // here: clicking Save blurs this input first.
                  onBlur={flush}
                  onPressEnter={flush}
                  placeholder={t('A SQL expression using :value')}
                  data-test="partition-filter-expression"
                  css={css`
                    font-family: ${theme.fontFamilyCode};
                  `}
                />
              </FormItem>
            </Flex>
          )}
          {isCustom && (
            <Flex vertical gap={theme.sizeUnit}>
              <Flex align="center" gap={theme.sizeUnit}>
                <Checkbox
                  checked={isMonotonic}
                  onChange={event => onMonotonicChange(event.target.checked)}
                  data-test="partition-filter-keeps-order"
                  // The ⓘ a size unit after the text, as after a field label,
                  // not after the label's own end padding as well.
                  css={css`
                    & > span:not(.ant-checkbox) {
                      padding-inline-end: 0;
                    }
                  `}
                >
                  {t('Keeps date order')}
                </Checkbox>
                <InfoTooltip
                  tooltip={t(
                    'Tick if a later date always gives a bigger or equal result. Needed to speed up date ranges.',
                  )}
                />
              </Flex>
              {!isMonotonic && isTemporalSource && (
                <StatusText>
                  {t(
                    'Only exact-match filters are sped up. Tick "Keeps date order" to include date ranges.',
                  )}
                </StatusText>
              )}
            </Flex>
          )}

          {/* Always there, so a screen reader hears the verdict arrive. */}
          <output
            css={css`
              display: contents;
            `}
          >
            {/* Two columns: the label and timezone, then the filter and
              what it becomes. "→ output" follows the input on its line
              when both fit; otherwise it moves under it with the arrow
              hanging to the left, so the two predicates share a left edge. */}
            {example && (
              <Flex
                align="flex-start"
                gap={theme.sizeUnit * 2}
                data-test="partition-filter-example"
                aria-busy={loading}
                css={css`
                  /* colorBgLayout in light, but not black inside the dark
                     card. */
                  background-color: ${theme.colorFillTertiary};
                  border-radius: ${theme.borderRadius}px;
                  padding: ${theme.sizeUnit * 2}px ${theme.sizeUnit * 3}px;
                  opacity: ${loading ? 0.5 : 1};
                  transition: opacity ${theme.motionDurationMid};
                  /* The timezone tag is centred on the line like the rest:
                     the gap spaces it, not the table tags' top margin from
                     the editor nor antd 5's trailing one (both reach it). */
                  && .ant-tag {
                    margin: 0;
                  }
                `}
              >
                <Flex
                  gap={theme.sizeUnit * 2}
                  css={css`
                    ${exampleLine(theme)};
                    flex: none;
                  `}
                >
                  <Typography.Text
                    css={css`
                      color: ${theme.colorTextSecondary};
                    `}
                  >
                    {t('Example')}
                  </Typography.Text>
                  {isTemporalSource && (
                    <Tooltip
                      title={
                        datasetTimezone
                          ? t(
                              'Values are read in the dataset timezone (%(tz)s) and converted to UTC first.',
                              { tz: datasetTimezone },
                            )
                          : t(
                              'Values are read as UTC. If the data is stored in another timezone, set the dataset timezone.',
                            )
                      }
                    >
                      <Label
                        icon={<Icons.ClockCircleOutlined iconSize="s" />}
                        tabIndex={0}
                        css={focusRing(theme)}
                      >
                        {datasetTimezone ?? t('UTC')}
                      </Label>
                    </Tooltip>
                  )}
                </Flex>
                <div
                  css={css`
                    flex: 1;
                    min-width: 0;
                    display: flex;
                    flex-wrap: wrap;
                    align-items: center;
                    row-gap: ${theme.sizeUnit * 2}px;
                    /* The arrow and a gap either side of it: the arrow's
                       group pulls back by the arrow and one gap, so on one
                       line the input, arrow and output are a gap apart, and
                       on its own line the arrow hangs left of the input's
                       edge. */
                    column-gap: ${theme.sizeUnit * 4 + theme.fontSize}px;
                  `}
                >
                  <Typography.Text
                    code
                    css={css`
                      ${predicate};
                      ${exampleLine(theme)};
                    `}
                  >
                    {example.sample_input}
                  </Typography.Text>
                  <Flex
                    wrap
                    align="center"
                    gap={theme.sizeUnit * 2}
                    css={css`
                      flex: 1 1 auto;
                      min-width: 0;
                      margin-left: -${theme.sizeUnit * 2 + theme.fontSize}px;
                    `}
                  >
                    {/* The arrow wraps with what it points at, so a wrap
                      never leaves it at the end of a line. */}
                    <Flex
                      gap={theme.sizeUnit * 2}
                      css={css`
                        ${exampleLine(theme)};
                        min-width: 0;
                      `}
                    >
                      <Icons.ArrowRightOutlined
                        aria-hidden
                        iconColor={theme.colorTextTertiary}
                      />
                      <Typography.Text code css={predicate}>
                        {example.emitted_predicate}
                      </Typography.Text>
                    </Flex>
                    {/* No success token reads at 4.5:1 on this background, so
                  the text takes the secondary text colour and the check
                  carries the green, at a shade graphics can use (3:1). */}
                    <Typography.Text
                      css={css`
                        margin-left: auto;
                        color: ${theme.colorTextSecondary};
                      `}
                    >
                      <Icons.CheckOutlined
                        iconSize="s"
                        iconColor={theme.colorSuccessTextActive}
                        aria-hidden
                      />{' '}
                      {t('Works on %(engine)s', {
                        engine: datasource.engine_name || t('this database'),
                      })}
                    </Typography.Text>
                  </Flex>
                </div>
              </Flex>
            )}
          </output>
          {rateLimited && (
            <StatusText aria-live="polite">
              {t('Example paused. It updates again in a moment.')}
            </StatusText>
          )}
          {requestError && !conversionError && (
            <Flex
              wrap
              align="center"
              gap={theme.sizeUnit * 2}
              aria-live="polite"
            >
              <StatusText>{requestError}</StatusText>
              <Button buttonStyle="link" onClick={retry} css={inlineLink}>
                {t('Retry')}
              </Button>
            </Flex>
          )}
          {preview?.reason === 'unsaved' && (
            <StatusText aria-live="polite">{preview.error}</StatusText>
          )}
          {/* Not while the card has an error, nor for an unsaved dataset,
            whose card already says so: the check is a verdict on a working
            mapping. */}
          {example &&
            !!datasource.id &&
            !issueFor('partition_mapped_column') &&
            !issueFor('partition_column') &&
            mappingIsActive(datasource, allColumns) &&
            (!partitionType || isNumericType(partitionType)) && (
              <PartitionDataValidation
                datasetId={datasource.id}
                mappedColumn={mappedColumn ?? ''}
                partitionColumn={partitionColumn ?? ''}
                valueTransform={transform}
                isMonotonic={isMonotonic}
                sampleValues={sampleValuesFor(mappedRow)}
                operator={previewOperatorFor(mappedRow)}
              />
            )}
        </Flex>
      </div>
    </Flex>
  );
});

export default PartitionFilterFields;
