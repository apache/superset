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
import type { KeyboardEvent } from 'react';
import { t } from '@apache-superset/core/translation';
import { FeatureFlag, isFeatureEnabled } from '@superset-ui/core';
import type {
  PartitionFilterSnapshot,
  PartitionMappingColumn,
  PartitionMappingDatasource,
  PartitionMappingIssue,
  PartitionRowState,
  PartitionValueTransformPreset,
} from './types';

/**
 * Jinja delimiters.
 *
 * A transform is evaluated in a different context and at a different time from
 * the chart query, so a template would not render the same way -- the backend
 * rejects one outright. Shared so the check that declines to preview a Jinja
 * transform and the check that blocks saving it cannot drift apart.
 */
const JINJA_PATTERN = /\{\{|\{%|\{#/;

/**
 * Whether the dataset editor should offer partition filter mapping at all.
 *
 * The single source of truth for the gate, so every place that shows partition
 * mapping UI stays in lockstep: it needs the feature flag on, a datasource to
 * read, and an engine that advertises support (`supports_partition_filter_mapping`,
 * true only for partition-directory engines like Hive/Impala/Spark). This lived
 * inline at one call site and was missed at another, which showed the section on
 * engines that do not support it -- hence one predicate both sites share.
 */
export function partitionFilterMappingEnabled(
  datasource: PartitionMappingDatasource | undefined,
): boolean {
  return (
    isFeatureEnabled(FeatureFlag.PartitionFilterMapping) &&
    Boolean(datasource) &&
    Boolean(datasource?.supports_partition_filter_mapping)
  );
}

/**
 * The column charts filter on, whether or not a partition column is chosen
 * yet: the override, or else the default datetime column.
 *
 * `resolveMappedColumn` is this once there is a partition column. The card
 * needs it before then too, while a filter being set up waits for its
 * partition column, so the source and conversion it shows are the ones the
 * filter will have.
 */
export function sourceColumnOf(
  datasource: PartitionMappingDatasource,
): string | null {
  return datasource.partition_mapped_column || datasource.main_dttm_col || null;
}

/** Whether the source is the default datetime column rather than an override. */
export function followsDefaultColumn(
  datasource: PartitionMappingDatasource,
): boolean {
  return Boolean(
    !datasource.partition_mapped_column && datasource.main_dttm_col,
  );
}

/**
 * The column whose filters are mirrored.
 *
 * `partition_mapped_column` is an explicit override; `null` means "follow the
 * default datetime column", so re-pointing that column moves the mapping with
 * it. Mirrors `SqlaTable.partition_filter_mapping_summary` on the backend.
 */
export function resolveMappedColumn(
  datasource: PartitionMappingDatasource,
): string | null {
  if (!datasource.partition_column) {
    return null;
  }
  return sourceColumnOf(datasource);
}

/** Whether the mapped column came from `main_dttm_col` rather than an override. */
export function mappedColumnIsImplicit(
  datasource: PartitionMappingDatasource,
): boolean {
  return (
    Boolean(datasource.partition_column) && followsDefaultColumn(datasource)
  );
}

/**
 * Whether a transform is worth spending a preview request on.
 *
 * A necessary condition, never a sufficient one: the server stays the authority
 * on whether a transform is usable, and anything this cannot see -- an
 * unparseable expression, a non-deterministic function -- still comes back from
 * it. What this catches is the cases that are knowably hopeless while the owner
 * is still typing, which would otherwise spend the per-user preview budget and
 * leave none for the transform they eventually finish writing.
 */
export function transformCanPreview(
  transform: string | null | undefined,
  mappedColumn?: string | null,
  partitionColumn?: string | null,
): boolean {
  const trimmed = transform?.trim();
  if (!trimmed) {
    return false;
  }
  // Without the placeholder there is no value to substitute, so the transform
  // is inert however well-formed it is.
  if (!/:value\b/.test(trimmed)) {
    return false;
  }
  // Jinja is rejected on save, so previewing it is pointless.
  if (JINJA_PATTERN.test(trimmed)) {
    return false;
  }
  // A column cannot stand in for itself; the backend rejects this outright.
  if (mappedColumn && partitionColumn && mappedColumn === partitionColumn) {
    return false;
  }
  return true;
}

/**
 * A declared type naming an array, as the server's `declares_array_type` reads
 * it: PostgreSQL's `TEXT[]`, and the `ARRAY<...>` / `ARRAY(...)` / `Array(...)`
 * spellings.
 */
const ARRAY_TYPE_RE = /(?:\[\s*(?:\d+\s*)?\])+\s*$|^\s*ARRAY\b/i;

/**
 * Whether the mapping will actually mirror anything.
 *
 * Decides whether the stored mapping is worth checking against data, so
 * "non-blank text in the box" is not a good enough test: a transform with no
 * `:value` to substitute, or one carrying Jinja, is as inert as an empty one
 * and the backend's own summary reports it inactive.
 *
 * Shares `transformCanPreview`'s conditions rather than restating them, and is
 * necessary rather than sufficient for the same reason: an unparseable
 * expression or a non-deterministic function needs a SQL parser to spot, so the
 * server stays the authority -- `valueTransformIssues` surfaces what it says at
 * the transform field itself.
 */
export function mappingIsActive(
  datasource: PartitionMappingDatasource,
  columns: PartitionMappingColumn[],
): boolean {
  const mappedColumnName = resolveMappedColumn(datasource);
  if (!mappedColumnName || mappedColumnName === datasource.partition_column) {
    return false;
  }
  // An array partition column can never take a mirror: there is no scalar a
  // transform could return that compares. The server refuses the mapping the
  // same way (`declares_array_type`), so the banner must not promise one.
  const partitionColumn = columns.find(
    column => column.column_name === datasource.partition_column,
  );
  if (partitionColumn?.type && ARRAY_TYPE_RE.test(partitionColumn.type)) {
    return false;
  }
  const mappedColumn = columns.find(
    column => column.column_name === mappedColumnName,
  );
  return transformCanPreview(
    mappedColumn?.partition_value_transform,
    mappedColumnName,
    datasource.partition_column,
  );
}

/**
 * What is wrong with one column's value transform, if anything.
 *
 * Split out of `partitionMappingErrors` because the two callers disagree about
 * which text to judge. The save gate reads the committed column record; the
 * field's own message has to describe the text on screen, which lags the commit
 * by a debounce. Passing the transform separately lets both ask the same
 * question about different values instead of reimplementing the checks.
 */
export function valueTransformIssues(
  column: PartitionMappingColumn | undefined,
  transform: string | null | undefined,
): PartitionMappingIssue[] {
  if (!column) {
    return [];
  }

  if (JINJA_PATTERN.test(transform ?? '')) {
    return [
      {
        field: 'partition_value_transform',
        message: t(
          "Jinja isn't supported here. Use :value for the filter value.",
        ),
      },
    ];
  }

  // An empty expression leaves the filter doing nothing. That saves -- the
  // backend files it as inactive -- except on a non-temporal column, where it
  // blocks, as it always has: there is no reading of an empty conversion of a
  // category that an owner would mean.
  if (!transform?.trim()) {
    return [
      {
        field: 'partition_value_transform',
        message: t(
          'Add an expression. Use :value where the filter value goes.',
        ),
        blocking: !column.is_dttm,
      },
    ];
  }

  if (!/:value\b/.test(transform)) {
    return [
      {
        field: 'partition_value_transform',
        message: t('Add :value where the filter value goes.'),
        blocking: false,
      },
    ];
  }

  return [];
}

/**
 * Quoted text: a string literal or a quoted identifier, in any of the quote
 * styles the supported engines use. Captured, so `split` keeps it.
 */
const QUOTED_RE = /('(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`)/;

/**
 * A transform with only the differences folded away that cannot change what
 * it means: runs of whitespace, and the case of keywords and function names.
 *
 * Nothing else. Quoted text keeps its case -- `'YYYY-MM-DD'` and `'yyyy-MM-dd'`
 * are different date patterns -- and so do bind parameters: the backend only
 * ever substitutes `:value`, so `:VALUE` is a different expression, and an
 * inert one, however much it looks like a preset.
 */
function normalizeTransform(transform: string): string {
  return transform
    .split(QUOTED_RE)
    .map((part, index) =>
      // `split` puts the captured quoted parts at the odd indices.
      index % 2
        ? part
        : part
            .replace(/\s+/g, ' ')
            .replace(/::|:\w+|\w+/g, token =>
              token.startsWith(':') ? token : token.toLowerCase(),
            ),
    )
    .join('')
    .trim();
}

/**
 * The preset a stored transform is, if it is one.
 *
 * An exact match after `normalizeTransform`, so a saved or imported "Epoch
 * seconds · day" reopens under its name rather than as SQL, while anything
 * that only resembles one stays a custom expression. The ordering flag has to
 * match too: a preset declares it, so the preset's SQL with the flag off is a
 * custom expression, and showing the preset's name would claim date ranges are
 * sped up when they are not.
 */
export function presetForTransform(
  presets: PartitionValueTransformPreset[] | undefined,
  transform: string | null | undefined,
  isMonotonic: boolean,
): PartitionValueTransformPreset | undefined {
  if (!transform) {
    return undefined;
  }
  const normalized = normalizeTransform(transform);
  return presets?.find(
    preset =>
      normalizeTransform(preset.expression) === normalized &&
      preset.monotonic === isMonotonic,
  );
}

/** Why a date preset cannot convert `columnName`, and what can. */
export function notADateMessage(columnName: string | null): string {
  return t(
    '%(column)s isn\'t a date. Use "Same value" or a custom expression.',
    { column: columnName },
  );
}

/**
 * The date-only preset a column that is not a date carries, if it carries one.
 *
 * A date preset reads the value as a timestamp and declares the result keeps
 * date order, so range filters are mirrored through it. A filter on a text
 * column compares text, though, which does not sort like the dates it spells:
 * `stamp >= '01/15/2026'` keeps every ISO-formatted row, while its mirror keeps
 * only the partitions from January 15 on, and the rows in between silently
 * drop out. So this blocks the save rather than warning; "Same value" and a
 * custom expression whose ordering the owner vouches for are the ways out.
 *
 * Judged on the column's stored state through `presetForTransform`, the way
 * the card names the conversion, so the block and the label cannot disagree.
 */
export function misplacedTemporalPreset(
  presets: PartitionValueTransformPreset[] | undefined,
  column: PartitionMappingColumn | undefined,
): PartitionValueTransformPreset | undefined {
  if (!column || column.is_dttm) {
    return undefined;
  }
  const preset = presetForTransform(
    presets,
    column.partition_value_transform,
    Boolean(column.partition_transform_is_monotonic),
  );
  return preset?.temporal_only ? preset : undefined;
}

/**
 * Everything wrong with the mapping that should stop the save.
 *
 * The client half of `validate_partition_mapping` in
 * `superset/connectors/sqla/partition_mapping.py`, restricted to its blocking
 * (Tier 1) issues. Those are the ones the PUT would reject anyway, so catching
 * them here turns a 400 toast arriving after the modal closed into a disabled
 * Save button that says why. Tier 2 is deliberately absent: an unparseable
 * transform, or one missing `:value`, is "saved but stays inactive until it
 * parses" per the PRD, and must not cost the owner the rest of their edits.
 *
 * One check is stricter than the backend's: an empty transform on a
 * non-temporal mapped column blocks. The backend files that as Tier 2 for every
 * column, but a non-temporal column has no default transform to fall back on --
 * the field carries a required marker saying exactly this -- so the marker
 * should mean something.
 *
 * Callers gate on the feature flag themselves, the way the two mount sites in
 * `DatasourceEditor` already do; a dataset carrying a stale `partition_column`
 * on an engine that cannot use one must not block a save the backend accepts.
 */
export function partitionMappingErrors(
  datasource: PartitionMappingDatasource,
  columns: PartitionMappingColumn[],
): PartitionMappingIssue[] {
  const partitionColumn = datasource.partition_column;
  if (!partitionColumn) {
    return [];
  }

  const issues: PartitionMappingIssue[] = [];
  const columnNames = new Set(columns.map(column => column.column_name));

  if (!columnNames.has(partitionColumn)) {
    issues.push({
      field: 'partition_column',
      message: t('Partition column %(name)s is not a column on this dataset.', {
        name: partitionColumn,
      }),
    });
  }

  const override = datasource.partition_mapped_column;
  if (override && !columnNames.has(override)) {
    issues.push({
      field: 'partition_mapped_column',
      message: t('Mapped column %(name)s is not a column on this dataset.', {
        name: override,
      }),
    });
  }

  const mappedColumnName = resolveMappedColumn(datasource);
  if (mappedColumnName === partitionColumn) {
    // Only the *explicit* self-mapping blocks the save, matching
    // `validate_partition_mapping`: an override naming the partition column is
    // something the owner asked for and can take back, so it is Tier 1 there.
    //
    // The implicit one -- no override, and `main_dttm_col` happens to equal the
    // partition column -- is Tier 2 on purpose. Blocking it here disabled Save
    // on a dataset already in that state (metadata sync used to be able to
    // produce one) even for a description-only edit, which is exactly the
    // unsaveable dataset the backend comment says it avoids. The owner gets the
    // same message, as a warning they can save through.
    //
    // No transform check can follow either way: the transform is a property of
    // the mapped column, and there is no coherent mapped column to read it from.
    issues.push({
      field: 'partition_column',
      blocking: Boolean(datasource.partition_mapped_column),
      message: t(
        'The partition column cannot be mapped onto itself. %(name)s is both the partition column and the mapped column.',
        { name: partitionColumn },
      ),
    });
    return issues;
  }

  const mappedColumn = columns.find(
    column => column.column_name === mappedColumnName,
  );
  issues.push(
    ...valueTransformIssues(
      mappedColumn,
      mappedColumn?.partition_value_transform,
    ),
  );

  if (
    misplacedTemporalPreset(
      datasource.partition_value_transform_presets,
      mappedColumn,
    )
  ) {
    issues.push({
      field: 'partition_value_transform',
      message: notADateMessage(mappedColumnName),
    });
  }

  return issues;
}

/** The dataset fields a partition filter rejection can name. */
const PARTITION_FIELDS: PartitionMappingIssue['field'][] = [
  'partition_column',
  'partition_mapped_column',
  'partition_value_transform',
];

/**
 * The partition filter fields a refused save named, from the body of the 422.
 *
 * The dataset API reports a refused field as `{"message": {field: [reason]}}`,
 * so the editor can show the reason at the field it is about rather than in a
 * dialog over the Save confirmation. Anything else -- another field, a
 * message that is not per field -- is not this, and stays with the caller.
 */
export function partitionIssuesFromResponse(
  message: unknown,
): PartitionMappingIssue[] {
  if (!message || typeof message !== 'object') {
    return [];
  }
  return PARTITION_FIELDS.flatMap(field => {
    const reasons = (message as Record<string, unknown>)[field];
    const reason = Array.isArray(reasons) ? reasons[0] : reasons;
    return typeof reason === 'string' ? [{ field, message: reason }] : [];
  });
}

/** The part a column plays in the partition filter. */
export function partitionRowState(
  datasource: PartitionMappingDatasource,
  columnName: string,
): PartitionRowState {
  if (!datasource.partition_column) {
    return 'none';
  }
  if (columnName === datasource.partition_column) {
    return 'partition';
  }
  return resolveMappedColumn(datasource) === columnName ? 'mapped' : 'unmapped';
}

/**
 * Declared types the engine renders a datetime for on its own.
 *
 * `python_date_format` only reaches the comparison when the engine's
 * `convert_dttm` answers nothing (`dttm_sql_literal`), which is the case for a
 * column flagged temporal whose *declared* type is not. A real `TIMESTAMP`
 * column carrying a format still compares the engine's own literal, so it
 * keeps the ISO sample.
 */
const TEMPORAL_TYPE_RE = /DATE|TIME|TIMESTAMP|DATETIME/i;

/** Declared types whose values are numbers rather than strings. */
const NUMERIC_TYPE_RE =
  /INT|NUMERIC|DECIMAL|DOUBLE|FLOAT|REAL|NUMBER|BIGNUMERIC/i;

/** Whether a declared column type holds numbers rather than strings. */
export function isNumericType(type: string | null | undefined): boolean {
  return Boolean(type && NUMERIC_TYPE_RE.test(type));
}

/**
 * The sample instant, 2026-01-15 10:47:23 UTC, in each epoch representation.
 *
 * Deliberately off every boundary. Bucketing is the usual transform -- an epoch
 * floored to the hour or the day -- and at a boundary a transform that does not
 * round at all answers exactly what one that rounds correctly does, so the
 * preview showed a broken key as valid.
 */
const EPOCH_SAMPLES: Record<string, string> = {
  epoch_s: '1768474043',
  epoch_ms: '1768474043000',
};

/** The sample instant as ISO text, for a column whose type keeps a time of day. */
const TIMESTAMP_SAMPLE = '2026-01-15 10:47:23';

/**
 * The same day at midnight, for a column that may be compared by the day.
 *
 * A `DATE` column -- or one whose declared type is unknown -- can compare at
 * day resolution, where an equality carrying a time of day is declined
 * (`_engine_literal_resolution`), and a preview of `=` with the off-boundary
 * sample would report a working mapping as broken.
 */
const DATE_SAMPLE = '2026-01-15 00:00:00';

/** Declared types that keep a time of day: TIMESTAMP, DATETIME, TIME. */
const TIME_OF_DAY_TYPE_RE = /TIME/i;

/**
 * Each `strftime` directive's value for the sample instant.
 *
 * A table rather than a date library because the instant is a constant: there
 * is nothing to compute, and a partial `strftime` implementation that silently
 * got a field wrong would be worse than not rendering at all.
 */
const STRFTIME_FIELDS: Record<string, string> = {
  Y: '2026',
  y: '26',
  m: '01',
  d: '15',
  H: '10',
  I: '10',
  M: '47',
  S: '23',
  f: '000000',
  j: '015',
  p: 'AM',
  '%': '%',
};

/**
 * The sample instant rendered through a column's `python_date_format`.
 *
 * Returns `undefined` for a format carrying a directive the table above does
 * not know, so the caller can fall back rather than send a string with a
 * literal `%c` in it.
 */
function renderSampleWithFormat(format: string): string | undefined {
  let rendered = '';
  for (let i = 0; i < format.length; i += 1) {
    if (format[i] !== '%') {
      rendered += format[i];
      continue;
    }
    const directive = format[i + 1];
    const value =
      directive === undefined ? undefined : STRFTIME_FIELDS[directive];
    if (value === undefined) {
      return undefined;
    }
    rendered += value;
    i += 1;
  }
  return rendered;
}

/**
 * Samples the preview evaluates the transform at.
 *
 * Temporal columns get one timestamp, because a time-range bound is what they
 * are mapped for. Everything else gets two values, so the preview demonstrates
 * the element-wise `IN` an ordinary categorical filter actually produces.
 *
 * The samples follow the column's declared type, not just whether it is
 * temporal. A mapped integer column with `CAST(:value AS INTEGER)` is a real
 * configuration, and evaluating it at `'US'` makes the engine reject a transform
 * that an actual `IN (2025, 2026)` filter would mirror perfectly well -- the
 * preview was reporting a fault in its own sample data.
 *
 * That includes a temporal column stored as a number. A `BIGINT` epoch column
 * marked temporal compares epoch integers, and a chart's time range reaches it
 * as one; a timestamp string coerces to nothing on that column, so the preview
 * would report a broken mapping that the chart path mirrors correctly. Such a
 * column gets the sample instant in its epoch representation, or the plain
 * numeric samples when its format is not an epoch.
 */
export function sampleValuesFor(
  column: PartitionMappingColumn | undefined,
): string[] {
  const isNumeric = Boolean(column?.type && NUMERIC_TYPE_RE.test(column.type));
  if (column?.is_dttm) {
    const format = column.python_date_format ?? '';
    if (!isNumeric) {
      // A column flagged temporal whose declared type is not reaches the probe
      // rendered through its own format: `dttm_sql_literal` falls back to
      // `python_date_format` when the engine's `convert_dttm` answers nothing,
      // so a `STRING` column stored as `%Y%m%d` compares `'20260115'`.
      // Previewing the ISO timestamp evaluated the transform on a sample no
      // chart bound produces and reported a working mapping as broken.
      //
      // Only a real `strftime` pattern: `epoch_s`/`epoch_ms` are Superset's
      // own sentinels rather than formats, and are handled below for the
      // numeric columns that can hold them.
      const formatted =
        format.includes('%') && !TEMPORAL_TYPE_RE.test(column.type ?? '')
          ? renderSampleWithFormat(format)
          : undefined;
      if (formatted) {
        return [formatted];
      }
      return [
        TIME_OF_DAY_TYPE_RE.test(column.type ?? '')
          ? TIMESTAMP_SAMPLE
          : DATE_SAMPLE,
      ];
    }
    const epochSample = EPOCH_SAMPLES[format];
    if (epochSample) {
      return [epochSample];
    }
  }
  if (isNumeric) {
    return ['2025', '2026'];
  }
  return ['US', 'CA'];
}

/**
 * The operator the preview should demonstrate.
 *
 * Temporal columns are mapped for the sake of time ranges, so `>=` is what the
 * owner cares about -- but a range only mirrors when the transform is declared
 * order-preserving, so without that declaration fall back to `=`. Previewing an
 * operator that cannot mirror would report an error for a mapping that is in
 * fact working. Non-temporal columns preview as `IN`, the shape a categorical
 * filter actually produces.
 */
export function previewOperatorFor(
  column: PartitionMappingColumn | undefined,
): string {
  if (!column?.is_dttm) {
    return 'IN';
  }
  return column.partition_transform_is_monotonic ? '>=' : '==';
}

/** Whether a column carries any part of the mapping. */
function holdsMapping(column: PartitionMappingColumn): boolean {
  return Boolean(
    column.partition_value_transform || column.partition_transform_is_monotonic,
  );
}

/**
 * Every column with the mapping's transform cleared.
 *
 * Both cardinalities are one, so "no mapping" has to mean no transform on any
 * column rather than none on whichever column happened to resolve as mapped. A
 * value left anywhere else is invisible -- only the mapped column's row renders
 * a transform at all -- and it becomes live again the moment the mapped column
 * resolves back to it, which re-pointing the default datetime column alone is
 * enough to do.
 *
 * Hands back the array it was given when no column held a transform, so a
 * caller that clears unconditionally does not invalidate column state whose
 * identity is what triggers the editor's validation pass.
 */
export function clearMappingTransforms<T extends PartitionMappingColumn>(
  columns: T[],
): T[] {
  if (!columns.some(holdsMapping)) {
    return columns;
  }
  return columns.map(column =>
    holdsMapping(column)
      ? {
          ...column,
          partition_value_transform: null,
          partition_transform_is_monotonic: false,
        }
      : column,
  );
}

/**
 * Columns with the mapping held by `columnName` and nothing else.
 *
 * The one place the "exactly one column holds the transform" invariant is
 * enforced, so the several ways a mapping can move cannot come to disagree
 * about it. A column name no column answers to -- or nothing to install --
 * leaves the mapping cleared rather than half-written. An expression emptied
 * while it is being retyped still installs its ordering flag: editing the
 * expression must never untick "Keeps date order".
 */
function withMappingOn<T extends PartitionMappingColumn>(
  columns: T[],
  columnName: string | null | undefined,
  transform: string | null,
  isMonotonic: boolean,
): T[] {
  const cleared = clearMappingTransforms(columns);
  if (!columnName || (!transform && !isMonotonic)) {
    return cleared;
  }
  return cleared.map(column =>
    column.column_name === columnName
      ? {
          ...column,
          partition_value_transform: transform,
          partition_transform_is_monotonic: isMonotonic,
        }
      : column,
  );
}

/**
 * Every column with the mapping held by the column it is actually mapped to.
 *
 * The client half of `DatasetDAO.clear_unmapped_partition_transforms`. The
 * editor is not the only writer -- a PUT, an `override_columns=true` metadata
 * sync and an import all reach the columns directly -- so a dataset can arrive
 * holding a transform on a column the mapping does not mirror, and the editor
 * must not be the thing that arms it. See `clearMappingTransforms` for why one
 * parked anywhere else is not dormant.
 *
 * Takes the datasource rather than a column name so the resolution is
 * `resolveMappedColumn`'s and cannot drift from the one the rest of the panel
 * reads. Hands back the array it was given when nothing had to change, like
 * `clearMappingTransforms`.
 */
export function clearUnmappedTransforms<T extends PartitionMappingColumn>(
  datasource: PartitionMappingDatasource,
  columns: T[],
): T[] {
  const mappedColumn = resolveMappedColumn(datasource);
  const stray = (column: T) =>
    column.column_name !== mappedColumn && holdsMapping(column);
  if (!columns.some(stray)) {
    return columns;
  }
  return columns.map(column =>
    stray(column)
      ? {
          ...column,
          partition_value_transform: null,
          partition_transform_is_monotonic: false,
        }
      : column,
  );
}

/**
 * `clearUnmappedTransforms` for a change that *moves* which column is mapped.
 *
 * One pass can only ever answer for one resolution, and the bug lives between
 * them. Run only against the mapping the change leaves behind, the pass finds
 * the newly-mapped column effective and skips it -- so a transform parked
 * there, which nobody in this edit asked to activate, goes live. A column sync
 * that drops the mapped column is exactly that shape: the override is repaired
 * to null, the mapping falls back to the default datetime column, and whatever
 * was stranded on it starts mirroring. The row counts go quietly short while
 * the pruning indicator still reports a healthy mapping.
 *
 * So a transform survives only where its column is the mapped one on *both*
 * sides. `DatasetDAO.update` does the same thing for the same reason, running
 * `clear_unmapped_partition_transforms` before and after it applies a request;
 * the difference there is that a transform the request itself supplies lands
 * between the two passes and survives, because the owner typed it. A sync
 * supplies nothing -- `updateColumns` passes an unchanged column through
 * verbatim -- so there is nothing here for the gap between the passes to keep.
 */
export function clearUnmappedTransformsAcrossMove<
  T extends PartitionMappingColumn,
>(
  before: PartitionMappingDatasource,
  after: PartitionMappingDatasource,
  columns: T[],
): T[] {
  return clearUnmappedTransforms(
    after,
    clearUnmappedTransforms(before, columns),
  );
}

/**
 * The filter's conversion, read off the column that holds it.
 *
 * The source column does -- and only it, while there is one: a conversion
 * parked anywhere else is cleared on save, so showing it would describe a
 * filter that is not going to exist. With no source -- no default datetime
 * column to follow -- the conversion stays parked on the column it was on, so
 * picking a source column again carries it there rather than losing it.
 */
export function mappingTransformOf(
  datasource: PartitionMappingDatasource,
  columns: PartitionMappingColumn[],
): { transform: string | null; isMonotonic: boolean } {
  const source = sourceColumnOf(datasource);
  const holder = source
    ? columns.find(
        column => column.column_name === source && holdsMapping(column),
      )
    : columns.find(holdsMapping);
  return {
    transform: holder?.partition_value_transform ?? null,
    isMonotonic: Boolean(holder?.partition_transform_is_monotonic),
  };
}

/**
 * Columns with the filter's conversion moved onto `nextColumnName`.
 *
 * The conversion belongs to the filter, not to a column: switching the column
 * charts filter on keeps "Epoch seconds · day" as it was, ordering flag
 * included, so A -> B -> A ends exactly where it started. Every other column is
 * cleared, for the reason `clearMappingTransforms` gives. Applied to the
 * physical and calculated lists separately, the list that does not hold
 * `nextColumnName` simply ends up holding nothing.
 */
export function applyMappingMove<T extends PartitionMappingColumn>(
  columns: T[],
  nextColumnName: string | null | undefined,
  transform: string | null,
  isMonotonic: boolean,
): T[] {
  if (
    columns.every(column =>
      column.column_name === nextColumnName
        ? column.partition_value_transform === transform &&
          Boolean(column.partition_transform_is_monotonic) === isMonotonic
        : !holdsMapping(column),
    )
  ) {
    // Already there. Handing back the same array keeps column state whose
    // identity triggers the editor's validation pass from churning.
    return columns;
  }
  return withMappingOn(columns, nextColumnName, transform, isMonotonic);
}

/**
 * Columns with the partition filter removed.
 *
 * Remove means removed: no column keeps a conversion, and nothing falls back
 * to the default datetime column. The dataset half -- `partition_column` and
 * `partition_mapped_column` both `null` -- is the caller's, which owns that
 * state.
 */
export function removePartitionFilter<T extends PartitionMappingColumn>(
  columns: T[],
): T[] {
  return clearMappingTransforms(columns);
}

/** Everything Undo needs to put a removed partition filter back. */
export function snapshotPartitionFilter(
  datasource: PartitionMappingDatasource,
  columns: PartitionMappingColumn[],
): PartitionFilterSnapshot {
  return {
    partition_column: datasource.partition_column ?? null,
    partition_mapped_column: datasource.partition_mapped_column ?? null,
    mapped_column: resolveMappedColumn(datasource),
    conversion: mappingTransformOf(datasource, columns),
  };
}

/**
 * The dataset fields Undo writes back, read against the editor as it is now.
 *
 * Other edits can land between Remove and Undo, the default datetime column
 * among them, so the snapshot's columns are not necessarily the ones it
 * resolves to anymore. A filter that followed the default column follows it
 * still -- onto whichever column is the default now, as it would have had it
 * never been removed. With no default left to follow it is pinned to the
 * column it was on, rather than coming back with nowhere to put its
 * conversion. Only the filter's own fields are touched, so an unrelated edit
 * made after the removal survives the Undo.
 *
 * The conversion then goes onto `resolveMappedColumn` of the result -- the
 * column actually mapped -- since one parked anywhere else is cleared on save.
 */
export function restoredPartitionFilter(
  snapshot: PartitionFilterSnapshot,
  datasource: PartitionMappingDatasource,
): Pick<
  PartitionMappingDatasource,
  'partition_column' | 'partition_mapped_column'
> {
  return {
    partition_column: snapshot.partition_column,
    partition_mapped_column:
      snapshot.partition_mapped_column ??
      (datasource.main_dttm_col ? null : snapshot.mapped_column),
  };
}

/**
 * The mapped-column override that survives choosing a new partition column.
 *
 * The override only means anything relative to a partition column, so clearing
 * the partition column clears it too -- leaving it behind would silently re-arm
 * the next mapping. It also has to go when it names the column just chosen: a
 * column cannot stand in for itself, and the backend rejects that outright.
 *
 * `null` falls back to the implicit `main_dttm_col`, which is what an owner who
 * has not chosen an override gets anyway.
 */
export function nextMappedColumnOverride(
  previousOverride: string | null | undefined,
  partitionColumn: string | null,
): string | null {
  if (!partitionColumn || previousOverride === partitionColumn) {
    return null;
  }
  return previousOverride ?? null;
}

/** Declared types holding whole numbers. */
const INTEGER_TYPE_RE = /INT/i;

/**
 * The column most likely to be the partition column, to pre-fill on setup.
 *
 * Partition keys are easy to spot by name -- `partitionkey`, `dt`, `region_key`
 * -- and the names are ranked in that order, so a `*_key` dimension does not
 * win over a column that says it is the partition. Failing a name, the first
 * integer column that is not temporal, which is what an epoch key looks like.
 * The column charts filter on is never offered: a column cannot stand in for
 * itself. Only a pre-fill; the select still lists every column.
 */
export function suggestPartitionColumn(
  columns: PartitionMappingColumn[],
  sourceColumnName: string | null | undefined,
): string | null {
  const candidates = columns.filter(
    column => column.column_name !== sourceColumnName,
  );
  const named = [
    (name: string) => name.includes('partition'),
    (name: string) => name === 'dt',
    (name: string) => name.endsWith('_key'),
  ]
    .map(matches =>
      candidates.find(column => matches(column.column_name.toLowerCase())),
    )
    .find(Boolean);
  const integer = candidates.find(
    column => !column.is_dttm && INTEGER_TYPE_RE.test(column.type ?? ''),
  );
  return (named ?? integer)?.column_name ?? null;
}

/**
 * The preset Clear goes back to: the engine's first date preset, or for a
 * source that is not a date, the first preset that is not date-only.
 */
export function defaultPreset(
  presets: PartitionValueTransformPreset[] | undefined,
  temporalSource = true,
): PartitionValueTransformPreset | undefined {
  if (!temporalSource) {
    return presets?.find(preset => !preset.temporal_only);
  }
  return presets?.find(preset => preset.temporal_only) ?? presets?.[0];
}

/**
 * A preset's label in the reader's language.
 *
 * The engine spec names its presets in English and the backend cannot
 * translate them, so the ones the bundled engines ship are translated here by
 * their stable key. A preset this does not know -- a third-party engine's --
 * keeps the label its engine gave it.
 */
export function presetLabel(preset: PartitionValueTransformPreset): string {
  switch (preset.key) {
    case 'epoch_seconds_day':
      return t('Epoch seconds · day');
    case 'epoch_seconds_hour':
      return t('Epoch seconds · hour');
    case 'epoch_milliseconds_day':
      return t('Epoch milliseconds · day');
    case 'date_string':
      return t('Date string (yyyy-MM-dd)');
    case 'date_number':
      return t('Date number (yyyyMMdd)');
    case 'same_value':
      return t('Same value');
    default:
      return preset.label;
  }
}

/**
 * The preset to pre-fill on setup, from what the partition column holds.
 *
 * An integer key is usually an epoch, a text key a formatted date, and a date
 * or timestamp key takes the value as it is. The example line previews the
 * guess straight away, so a wrong one shows inline.
 */
export function presetForPartitionColumn(
  presets: PartitionValueTransformPreset[] | undefined,
  partitionColumn: PartitionMappingColumn | undefined,
): PartitionValueTransformPreset | undefined {
  const type = partitionColumn?.type ?? '';
  const byKey = (key: string) => presets?.find(preset => preset.key === key);
  if (TEMPORAL_TYPE_RE.test(type)) {
    return byKey('same_value') ?? defaultPreset(presets);
  }
  if (type && !isNumericType(type)) {
    return byKey('date_string') ?? defaultPreset(presets);
  }
  return defaultPreset(presets);
}

/**
 * A key handler that runs `action` on Enter or Space, for the tags, links and
 * icons that act as buttons without being `<button>`s.
 */
export function onKeyActivate(action: () => void) {
  return (event: KeyboardEvent) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      action();
    }
  };
}
