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
  useMemo,
  useState,
  type KeyboardEvent,
  type SyntheticEvent,
} from 'react';
import { omit } from 'lodash-es';
import { useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import { css, useTheme } from '@apache-superset/core/theme';
import {
  NO_TIME_RANGE,
  type DataMaskStateWithId,
  type QueryFormData,
} from '@superset-ui/core';
import { Button, Icons, Modal, Tooltip } from '@superset-ui/core/components';
import type { PartitionFilterMapping } from '@superset-ui/chart-controls';
import { ExpressionTypes } from 'src/explore/components/controls/FilterControl/types';
import ViewQueryModal from 'src/explore/components/controls/ViewQueryModal';
import { getFormDataFromControls } from 'src/explore/controlUtils';
import { getChartKey } from 'src/explore/exploreUtils';
import type { ExplorePageState } from 'src/explore/types';
import { NULL_STRING } from 'src/utils/common';

interface PartitionPruningIndicatorProps {
  /** The dataset's mapping summary, straight off the datasource payload. */
  mapping?: PartitionFilterMapping | null;
}

/**
 * The parts of an ad-hoc filter that decide whether it is mirrored. Structural
 * rather than the `AdhocFilter` class so native filters and cross-filters --
 * which reach the query path in the same shape but are not that class -- can be
 * checked with the same function.
 */
export interface MirrorCandidateFilter {
  expressionType?: string;
  subject?: string | { column_name?: string } | null;
  operator?: string | null;
  comparator?: unknown;
  /**
   * The time grain a drill-to-detail filter carries. Present here because it
   * decides whether the filter mirrors at all -- see `isMirroredFilter`.
   */
  grain?: string | null;
}

/**
 * Whether this mapping mirrors anything at all.
 *
 * `active` is the save path's verdict -- a parse, which a misspelled function
 * clears happily -- so on its own it promised a speed-up for a transform the
 * database rejects: the probe fails at query time, the mirror is dropped, and
 * nothing said so. `evaluable` is the weaker claim the engine answers, and
 * `null` means nothing has probed yet, which is not a reason to go quiet.
 */
function mirrorsAnything(
  mapping: PartitionFilterMapping | null | undefined,
): mapping is PartitionFilterMapping {
  // A type predicate rather than a `boolean`: an absent mapping mirrors
  // nothing, so `true` here means there is one, and the callers that go on to
  // read its fields should not each have to re-establish that.
  return Boolean(mapping?.active) && mapping?.evaluable !== false;
}

type IndicatorState = ExplorePageState & { dataMask?: DataMaskStateWithId };

/**
 * View query for the chart being explored, opened from the glyph.
 *
 * Mounted only while open, so the glyph itself reads no store and renders
 * anywhere.
 *
 * The SQL is for the controls as they are now, not the chart's last run as
 * the ⋯ menu's View query shows. The glyph sits on a filter as it reads now,
 * so after an edit to that filter that has not been run yet, the last run's
 * SQL would show the old values -- and the old partition keys -- under a
 * claim about the new ones. The controls go over the last run the way
 * Explore's own re-render merges them, so the context only the last run
 * carries -- a dashboard's extra filters -- is kept.
 */
function PartitionViewQuery({ onHide }: { onHide: () => void }) {
  const chartId = useSelector((state: IndicatorState) =>
    getChartKey(state.explore),
  );
  const lastRun = useSelector(
    (state: IndicatorState) =>
      state.charts?.[chartId]?.latestQueryFormData ?? state.explore.form_data,
  );
  const controls = useSelector(
    (state: IndicatorState) => state.explore.controls,
  );
  const hiddenFormData = useSelector(
    (state: IndicatorState) => state.explore.hiddenFormData,
  );
  const ownState = useSelector(
    (state: IndicatorState) => state.dataMask?.[chartId]?.ownState,
  );
  const formData = useMemo(
    () =>
      ({
        ...lastRun,
        ...omit(
          getFormDataFromControls(controls ?? {}),
          Object.keys(hiddenFormData ?? {}),
        ),
      }) as QueryFormData,
    [controls, hiddenFormData, lastRun],
  );
  return (
    <Modal
      show
      onHide={onHide}
      name={t('View query')}
      title={t('View query')}
      hideFooter
      draggable
      resizable
      responsive
      destroyOnHidden
    >
      <ViewQueryModal
        chartId={chartId || undefined}
        latestQueryFormData={formData}
        ownState={ownState}
      />
    </Modal>
  );
}

/** Keeps an event inside the glyph from reaching the chip it sits in. */
const stop = (event: SyntheticEvent) => event.stopPropagation();

/**
 * `stop` for key presses, except Escape: the modal closes on it through a
 * listener outside React's tree, which a stopped event never reaches.
 */
const stopKey = (event: KeyboardEvent) => {
  if (event.key !== 'Escape') {
    event.stopPropagation();
  }
};

/**
 * The ⚡ on a filter that also narrows the partition column.
 *
 * It sits at the end of the filter chip or the Time range control. Chart
 * authors configure none of this and ideally never learn the word
 * "partition"; the glyph explains why their query is faster, and clicking it
 * opens View query, where the extra predicate is visible.
 */
export default function PartitionPruningIndicator({
  mapping,
}: PartitionPruningIndicatorProps) {
  const theme = useTheme();
  const [viewQuery, setViewQuery] = useState(false);

  if (!mirrorsAnything(mapping)) {
    return null;
  }

  const explanation = t(
    'Faster: this filter also narrows %(partition)s, so only matching partitions are read. Click to view the query.',
    { partition: mapping.partition_column },
  );

  return (
    // Clicks, key presses and pointer presses stay here, the modal's included
    // (React events bubble out of portals): the chip around the glyph opens
    // its filter editor, or starts a drag, on all of them.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <span
      onClick={stop}
      onKeyDown={stopKey}
      onMouseDown={stop}
      onPointerDown={stop}
      css={css`
        display: inline-flex;
        align-items: center;
      `}
    >
      <Tooltip placement="top" title={explanation}>
        <Button
          type="text"
          variant="text"
          data-test="partition-pruning-indicator"
          aria-label={explanation}
          onClick={() => setViewQuery(true)}
          css={css`
            box-shadow: none;
            height: auto;
            background: none;
            vertical-align: middle;
            /* Hugs the icon: antd sizes an icon-only button controlHeight
               wide, which takes room from the chip's label. */
            &&& {
              width: auto;
              min-width: 0;
              padding: 0 ${theme.sizeUnit}px;
              border: 0;
            }
            &&&:hover,
            &&&:focus,
            &&&:active {
              box-shadow: none;
              background: none;
            }
          `}
          icon={
            <Icons.ThunderboltOutlined
              iconSize="s"
              iconColor={theme.colorPrimary}
              aria-hidden
            />
          }
        />
      </Tooltip>
      {viewQuery && <PartitionViewQuery onHide={() => setViewQuery(false)} />}
    </span>
  );
}

/**
 * The filter's column name. `subject` is a bare string for simple filters and a
 * column object when the filter was built from a dropped column.
 */
function subjectName(
  subject: MirrorCandidateFilter['subject'],
): string | undefined {
  return typeof subject === 'string'
    ? subject
    : (subject?.column_name ?? undefined);
}

/**
 * Whether `columnName` is the one column the mapping mirrors.
 *
 * Necessary but not sufficient for the glyph -- see `isMirroredFilter`.
 */
export function isMirroredColumn(
  mapping: PartitionFilterMapping | null | undefined,
  columnName: string | null | undefined,
): boolean {
  return Boolean(
    mirrorsAnything(mapping) &&
    columnName &&
    mapping.mapped_column === columnName,
  );
}

/** Whether a comparator reaches the query path as a real `NULL`. */
function isNullish(value: unknown): boolean {
  // `<NULL>` is the sentinel Explore puts in a filter value for a real NULL;
  // `filter_values_handler` converts it back to `None` server-side, so it is
  // nullish here for exactly the same reason `null` is.
  return value == null || value === NULL_STRING;
}

const ISO_DATETIME =
  /^\d{4}-\d{2}-\d{2}[ T](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)$/;
const MIDNIGHT = /^00:00(?::00(?:\.0+)?)?$/;

/**
 * A value written as an ISO date *and* a non-zero time of day.
 *
 * Deliberately narrower than the backend's `datetime.fromisoformat`, and
 * deliberately only ever used to *hide* the glyph. `Date.parse` accepts strings
 * `fromisoformat` rejects and the reverse, so matching the server's acceptance
 * set here is not achievable; what is achievable is a pattern that only ever
 * fires on a value the server certainly declines. Anything else falls back to
 * showing the glyph, which is the advisory behaviour this control has always
 * had -- see `isMirroredFilter`.
 */
function carriesTimeOfDay(value: unknown): boolean {
  if (typeof value !== 'string') {
    return false;
  }
  const time = ISO_DATETIME.exec(value)?.[1];
  // Midnight is not a time of day for this purpose: the engine's comparison and
  // the mirror's value agree there, so the filter does mirror.
  return time !== undefined && !MIDNIGHT.test(time);
}

/** A zero-padded ISO calendar date, extended (`2024-01-01`) or basic (`20240101`). */
const ISO_DATE_PREFIX = /^\d{4}(-\d{2}-\d{2}|\d{4})/;

/** A trailing UTC offset or `Z`, on a value that starts as an ISO date. */
const UTC_OFFSET = /^\d{4}-\d{2}-\d{2}[ T][\d:.]+(Z|[+-]\d{2}:?\d{2})$/i;

/**
 * A value whose time frame the transform would discard.
 *
 * `_mirror_probe_input` declines any instant carrying a UTC offset, ahead of
 * the full-resolution return and so on *every* column: a transform such as
 * `CAST(:value AS TIMESTAMP)` drops the offset rather than converting through
 * it, and a mirror built from the wrong frame asks for a partition the
 * matching rows are not in. The resolution gates below do not see it, so a
 * full-resolution column kept showing the glyph for a filter that emits no
 * predicate.
 *
 * The same trade as the two helpers above: only ever used to *hide* the glyph,
 * so it fires only on a shape the server certainly declines.
 */
function carriesUtcOffset(value: unknown): boolean {
  return typeof value === 'string' && UTC_OFFSET.test(value);
}

/**
 * A value carrying a character this database writes into a query ambiguously.
 *
 * The probe evaluates the transform at a literal, and the driver that writes
 * that literal and the engine that reads it do not always agree about what a
 * quote or a backslash in it means -- so `literal_round_trips` declines such a
 * value for every operator, on the engines where they disagree. Which
 * characters those are is a property of the driver and engine pair, not of the
 * value, so the server reports them in `unmirrorable_value_chars` rather than
 * leaving the glyph to guess; absent, nothing is declined on these grounds.
 *
 * The same trade as the helpers above: only ever used to *hide* the glyph.
 */
function carriesUnspellableCharacter(
  value: unknown,
  unmirrorableChars: string[] | undefined,
): boolean {
  return (
    typeof value === 'string' &&
    (unmirrorableChars ?? []).some(character => value.includes(character))
  );
}

/**
 * Whether the server stands a chance of reading this value as an instant.
 *
 * Where the engine compares less of a value than it carries, the mirror is
 * built from an instant -- and a string `datetime.fromisoformat` declines is not
 * one, so the query path declines the filter outright rather than hand the text
 * to the probe and get a predicate narrower than the filter.
 *
 * The same trade as `carriesTimeOfDay`, in the other direction: this is used
 * only to *hide* the glyph, so it has to fire only on text the server certainly
 * cannot read. A leading zero-padded ISO date is the test, because everything
 * `fromisoformat` accepts begins with one and the formats that reached this bug
 * -- `07/06/2026 10:08:11`, `2026/07/06 10:08:11`, `July 6 2026 10:08:11` -- do
 * not. Non-strings are left to the gates above: a number is not text the server
 * reads, and the mirror is built from it the same way either way.
 */
function readableAsInstant(value: unknown): boolean {
  return typeof value !== 'string' || ISO_DATE_PREFIX.test(value);
}

/**
 * Whether the comparator is one the mirrored predicate can be built from.
 *
 * A `NULL` inside an `IN` list widens the real predicate to
 * `col IS NULL OR col IN (...)`, which the mirror cannot express, so the
 * backend skips those lists outright.
 *
 * An empty string is *not* excluded. The backend's mirror collector skips only
 * `None`, so `col = ''` -- which Explore writes as the `<empty string>`
 * sentinel -- does mirror, and hiding the glyph for it contradicted the SQL.
 *
 * On a mapped column the engine compares at day resolution, an `=` or `IN`
 * whose value carries a time of day is declined server-side: the filter keeps
 * the whole day while a mirror derived from the time keeps one instant of it,
 * and an AND-ed equality has nowhere to widen to. Only those two operators --
 * a bound does have somewhere to widen to, and widens to the day rather than
 * declining, so the glyph stays on it.
 *
 * On a column the engine compares as a date or timestamp, a value the server
 * cannot read as an instant at all is declined for *every* operator, a bound
 * included, at every resolution -- there is no instant to widen, and on a
 * `TIMESTAMP` the instant is what is probed. So that gate is the broader of the
 * two. `literal_resolution` alone cannot tell a `TIMESTAMP` from a text column
 * (both compare the whole value), so the summary says which it is; where it
 * does not, the gate falls back to the `day` and `second` resolutions, where
 * what the engine drops is a part no pattern here can see.
 *
 * A character this database spells ambiguously is declined at every resolution
 * and on every column, for each operator whose value reaches the probe as
 * typed -- see `carriesUnspellableCharacter`. A range is resolved to a pair of
 * instants instead, so it is out of this, like the two gates above. It is the
 * one gate here that can also
 * *under*-promise: the server declines per value, and a value carrying the
 * character may still round-trip, in which case the query prunes while the
 * glyph stays hidden. That is the advisory direction this control is allowed
 * to be wrong in, and the opposite of promising a mirror that never happens.
 */
function hasMirrorableValue(
  operator: string,
  comparator: unknown,
  resolution: PartitionFilterMapping['literal_resolution'],
  unmirrorableChars: string[] | undefined,
  mappedColumnIsTemporal: boolean | undefined,
): boolean {
  if (operator === 'TEMPORAL_RANGE') {
    // `No filter` resolves to neither bound, so no range is mirrored. A range
    // is resolved to a pair of bounds server-side rather than read as one
    // instant, so neither resolution gate below applies to it.
    return typeof comparator === 'string' && comparator !== NO_TIME_RANGE;
  }
  const declinesUnreadable =
    mappedColumnIsTemporal === true ||
    resolution === 'day' ||
    resolution === 'second';
  if (operator === 'IN') {
    return (
      Array.isArray(comparator) &&
      comparator.length > 0 &&
      !comparator.some(isNullish) &&
      // Declined whatever the resolution; one member is the whole list's
      // problem, as it is server-side.
      !comparator.some(carriesUtcOffset) &&
      !comparator.some(member =>
        carriesUnspellableCharacter(member, unmirrorableChars),
      ) &&
      !(
        declinesUnreadable &&
        comparator.some(member => !readableAsInstant(member))
      ) &&
      !(resolution === 'day' && comparator.some(carriesTimeOfDay))
    );
  }
  // Ahead of the resolution gates, because both of these are declined on every
  // column -- including one the engine compares in full.
  if (carriesUtcOffset(comparator)) {
    return false;
  }
  if (carriesUnspellableCharacter(comparator, unmirrorableChars)) {
    return false;
  }
  if (declinesUnreadable && !readableAsInstant(comparator)) {
    return false;
  }
  if (
    operator === '==' &&
    resolution === 'day' &&
    carriesTimeOfDay(comparator)
  ) {
    return false;
  }
  return !isNullish(comparator);
}

/**
 * Whether this filter actually produces a predicate on the partition column.
 *
 * Naming the mapped column is only the first of the query path's gates
 * (`_collect_partition_mirror_filter` in `superset/models/helpers.py`): the
 * operator has to be one the mapping can mirror, and the value has to be one
 * the mirrored predicate can carry. A `country != 'US'` chip names the mapped
 * column and mirrors nothing -- negations are never safe, because the transform
 * need not be injective -- so labelling it would promise a speed-up the query
 * does not deliver.
 *
 * The operator list is not restated here; it is computed server-side from the
 * transform's declared monotonicity and shipped on the mapping.
 *
 * Two gates are deliberately not reproduced, both for the same reason: what
 * they read does not exist until the query runs.
 *
 * A virtual dataset's SQL can consume a filter with a Jinja
 * `get_filters('col', remove_filter=True)` call, and `should_skip_filter` then
 * drops both the filter's own predicate and its mirror -- so the glyph can
 * appear on a filter that produces no SQL at all. `removed_filters` is
 * assembled while the query is generated and is not in `form_data`, so the only
 * way to know would be to render the template in the browser.
 *
 * And the mirror is declined where the *probe's answer* is a partition key this
 * database spells ambiguously (`_predicates_from_probe`), as a transform
 * appending a backslash makes every answer. `carriesUnspellableCharacter` is
 * the input side of that same question, which is answerable here because the
 * value is in `form_data`; the output side is one warehouse round trip away and
 * differs per value, so no summary could carry it.
 *
 * The glyph is advisory, and "View query" remains the authority.
 */
export function isMirroredFilter(
  mapping: PartitionFilterMapping | null | undefined,
  filter: MirrorCandidateFilter | null | undefined,
): boolean {
  if (!mirrorsAnything(mapping) || !filter) {
    return false;
  }
  // Free-form SQL filters are appended verbatim as `extras.where`; the backend
  // never sees an (operator, value) pair to mirror.
  if (
    filter.expressionType &&
    filter.expressionType !== ExpressionTypes.Simple
  ) {
    return false;
  }
  if (!isMirroredColumn(mapping, subjectName(filter.subject))) {
    return false;
  }
  if (
    !filter.operator ||
    !mapping.mirrorable_operators?.includes(filter.operator)
  ) {
    return false;
  }
  // A grain makes the real predicate compare the *truncated* column, so the raw
  // value no longer describes the rows it matches: drill-to-detail sends `==` on
  // a bucket start, which every row in the bucket satisfies once truncated.
  // `_collect_partition_mirror_filter` is skipped entirely for those, so the
  // glyph would promise pruning the query does not do. A grained range is the
  // exception -- it mirrors by widening both bounds.
  if (filter.grain && filter.operator !== 'TEMPORAL_RANGE') {
    return false;
  }
  return hasMirrorableValue(
    filter.operator,
    filter.comparator,
    mapping.literal_resolution,
    mapping.unmirrorable_value_chars,
    mapping.mapped_column_is_temporal,
  );
}
