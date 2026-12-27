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
import { KeyboardEvent, ReactNode, useEffect, useRef, useState } from 'react';
import { uniqueId } from 'lodash-es';
import { t } from '@apache-superset/core/translation';
import { Alert } from '@apache-superset/core/components';
import {
  NO_TIME_RANGE,
  SEPARATOR,
  formatResolvedTimeRange,
  isEmptyResolvedTimeRange,
  type Level,
  type TimeRangeDatasource,
  type TimeRangeLimits,
} from '@superset-ui/core';
import type { RefSelectProps } from '@superset-ui/core/components/Select/types';
import { Button, Constants } from '@superset-ui/core/components';
import { useDebouncedEffect } from 'src/explore/exploreUtils';
import {
  LimitCheck,
  calendarDayReason,
  checkTimeRange,
  checkTimeRanges,
  describeFailure,
  describeFirstFailure,
  hasLimits,
} from 'src/utils/timeRangeLimits';
import { FrameLimits, FrameType } from './types';
import {
  CALENDAR_RANGE_OPTIONS,
  COMMON_RANGE_OPTIONS,
  COMMON_RANGE_VALUES_SET,
  CURRENT_RANGE_OPTIONS,
  DateFilterTestKey,
} from './utils';

export const PRESET_FRAMES: FrameType[] = ['Common', 'Calendar', 'Current'];

const PRESET_VALUES = [
  ...COMMON_RANGE_OPTIONS,
  ...CALENDAR_RANGE_OPTIONS,
  ...CURRENT_RANGE_OPTIONS,
].map(option => String(option.value));

const isOpenEnded = (timeRange: string) =>
  timeRange === NO_TIME_RANGE ||
  !timeRange.trim() ||
  (timeRange.includes(SEPARATOR) &&
    timeRange.split(SEPARATOR).some(part => !part.trim()));

async function presetReasons(
  values: string[],
  levels: Level[],
  onDashboard: boolean,
  withLength: (value: string) => boolean,
  datasource?: TimeRangeDatasource,
): Promise<Record<string, string | undefined> | undefined> {
  const checks = await checkTimeRanges(values, levels, {
    onDashboard,
    datasource,
  });
  if (checks.some(check => check.status !== 'checked')) {
    return undefined;
  }
  return Object.fromEntries(
    checks.map(check => [
      check.timeRange,
      check.status === 'checked'
        ? describeFirstFailure(
            check.failures,
            onDashboard,
            withLength(check.timeRange),
          )
        : undefined,
    ]),
  );
}

/**
 * Custom presets are checked in their own request, so one the server can't
 * resolve leaves the built-in options' reasons in place.
 */
async function checkPresets(
  levels: Level[],
  onDashboard: boolean,
  customPresets: string[],
  datasource?: TimeRangeDatasource,
): Promise<Record<string, string | undefined> | undefined> {
  const builtIn = new Set(PRESET_VALUES);
  const custom = Array.from(new Set(customPresets)).filter(
    value => !builtIn.has(value),
  );
  const [builtInReasons, customReasons] = await Promise.all([
    presetReasons(
      PRESET_VALUES,
      levels,
      onDashboard,
      value => !COMMON_RANGE_VALUES_SET.has(value),
      datasource,
    ),
    custom.length
      ? presetReasons(custom, levels, onDashboard, () => false, datasource)
      : undefined,
  ]);
  return builtInReasons && { ...customReasons, ...builtInReasons };
}

/** The time range picker's limits state: the checks, ids and focus marks. */
export function useDateFilterLimitsState({
  limits,
  show,
  customPresets,
  datasource,
}: {
  limits: TimeRangeLimits | undefined;
  show: boolean;
  customPresets?: string[];
  datasource?: TimeRangeDatasource;
}) {
  const levels = limits?.levels;
  const limitsOn = !!levels && hasLimits(levels);
  const onDashboard = limits?.dashboardId !== undefined;
  const levelsKey = JSON.stringify(levels ?? null);
  const levelsRef = useRef<Level[]>([]);
  levelsRef.current = levels ?? [];
  const limitsOnRef = useRef(limitsOn);
  limitsOnRef.current = limitsOn;
  const showRef = useRef(show);
  showRef.current = show;
  const customPresetsRef = useRef<string[]>([]);
  customPresetsRef.current = customPresets ?? [];
  const datasourceRef = useRef(datasource);
  datasourceRef.current = datasource;
  const [ids] = useState(() => {
    const base = uniqueId('date-filter-');
    return {
      start: `${base}-start`,
      end: `${base}-end`,
      startError: `${base}-start-error`,
      endError: `${base}-end-error`,
      rowError: `${base}-row-error`,
      limitLine: `${base}-limit-line`,
      groupLabel: `${base}-group-label`,
      disabledPresets: `${base}-disabled-presets`,
      popover: `${base}-popover`,
    };
  });
  const [appliedCheck, setAppliedCheck] = useState<LimitCheck | null>(null);
  const [draftCheck, setDraftCheck] = useState<LimitCheck | null>(null);
  const draftRequest = useRef<{ timeRange: string } | null>(null);
  const [presets, setPresets] = useState<Record<string, string | undefined>>();
  const presetRequest = useRef(0);
  const contentRef = useRef<HTMLDivElement>(null);
  const [calendarOpen, setCalendarOpen] = useState(false);
  const focusOnCheckRef = useRef(false);
  const [, setFocusRequest] = useState(0);
  const rangeTypeRef = useRef<RefSelectProps>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  function checkDraft(timeRange: string) {
    const request = { timeRange };
    draftRequest.current = request;
    checkTimeRange(timeRange, levelsRef.current, {
      onDashboard,
      datasource: datasourceRef.current,
    }).then(check => {
      if (draftRequest.current === request) {
        setDraftCheck(check);
      }
    });
  }

  /**
   * After a keyboard submit that may also commit a typed value: once the draft
   * is checked, focus moves to its first invalid field.
   */
  function focusAfterCheck() {
    focusOnCheckRef.current = true;
    setFocusRequest(request => request + 1);
  }

  /**
   * New limits while the picker is open, such as the reload after a server
   * rejection: the draft is checked again and, if it no longer fits, focus
   * moves to its first invalid field.
   */
  function recheckDraft(timeRange: string) {
    setDraftCheck(current => current && { ...current, seeded: true });
    focusOnCheckRef.current = true;
    checkDraft(timeRange);
  }

  /** On open: the draft starts from the applied check, and presets are checked. */
  function checkOnOpen(value: string) {
    setDraftCheck(
      appliedCheck && appliedCheck.timeRange === value
        ? { ...appliedCheck, seeded: true }
        : null,
    );
    focusOnCheckRef.current = true;
    checkDraft(value);
    setPresets(undefined);
    presetRequest.current += 1;
    const request = presetRequest.current;
    checkPresets(
      levelsRef.current,
      onDashboard,
      customPresetsRef.current,
      datasourceRef.current,
    ).then(reasons => {
      if (presetRequest.current === request) {
        setPresets(reasons);
      }
    });
  }

  return {
    limits,
    limitsOn,
    onDashboard,
    levelsKey,
    levelsRef,
    limitsOnRef,
    showRef,
    ids,
    appliedCheck,
    setAppliedCheck,
    draftCheck,
    draftRequest,
    presets,
    contentRef,
    calendarOpen,
    setCalendarOpen,
    focusOnCheckRef,
    rangeTypeRef,
    triggerRef,
    checkDraft,
    checkOnOpen,
    focusAfterCheck,
    recheckDraft,
  };
}

type PickerLimits = ReturnType<typeof useDateFilterLimitsState>;

/**
 * Checks the applied value, for the label and its tooltip, and the draft
 * after each edit.
 */
export function useDateFilterChecks({
  picker,
  value,
  timeRangeValue,
  displayFormat,
  guessedFrame,
  labelIsTruncated,
  setActualTimeRange,
  setTooltipTitle,
  tooltipTitle,
  datasource,
}: {
  picker: PickerLimits;
  value: string;
  timeRangeValue: string;
  displayFormat?: string;
  guessedFrame: FrameType;
  labelIsTruncated: boolean;
  setActualTimeRange: (range: string) => void;
  setTooltipTitle: (title: ReactNode | null) => void;
  tooltipTitle: (
    isLabelTruncated: boolean,
    label: string | undefined,
    range: string | undefined,
  ) => ReactNode;
  datasource?: TimeRangeDatasource;
}) {
  const {
    limitsOn,
    onDashboard,
    levelsKey,
    levelsRef,
    limitsOnRef,
    showRef,
    draftRequest,
    setAppliedCheck,
    checkDraft,
  } = picker;

  useEffect(() => {
    if (!limitsOn) {
      return undefined;
    }
    let cancelled = false;
    checkTimeRange(value, levelsRef.current, {
      onDashboard,
      datasource,
    }).then(check => {
      if (cancelled) {
        return;
      }
      setAppliedCheck(check);
      if (check.status !== 'checked') {
        setActualTimeRange(value);
        setTooltipTitle(value || null);
        return;
      }
      const actualRange = formatResolvedTimeRange(check.range, displayFormat);
      if (PRESET_FRAMES.includes(guessedFrame)) {
        setActualTimeRange(value);
        setTooltipTitle(tooltipTitle(labelIsTruncated, value, actualRange));
      } else {
        setActualTimeRange(actualRange);
        setTooltipTitle(tooltipTitle(labelIsTruncated, actualRange, value));
      }
    });
    return () => {
      cancelled = true;
    };
  }, [
    datasource,
    displayFormat,
    guessedFrame,
    labelIsTruncated,
    levelsKey,
    limitsOn,
    onDashboard,
    value,
    levelsRef,
    setAppliedCheck,
    setActualTimeRange,
    setTooltipTitle,
    tooltipTitle,
  ]);

  useDebouncedEffect(
    () => {
      if (
        limitsOnRef.current &&
        showRef.current &&
        draftRequest.current?.timeRange !== timeRangeValue
      ) {
        checkDraft(timeRangeValue);
      }
    },
    Constants.SLOW_DEBOUNCE,
    [timeRangeValue],
  );
}

/**
 * What the open picker shows and does with limits on: field and row
 * errors, disabled days and presets, the limit line, and focus and keyboard
 * handling.
 */
export function useDateFilterLimitsView({
  picker,
  value,
  timeRangeValue,
  frame,
  show,
  onHide,
  name,
}: {
  picker: PickerLimits;
  value: string;
  timeRangeValue: string;
  frame: FrameType;
  show: boolean;
  onHide: () => void;
  name: string;
}) {
  const {
    limits,
    limitsOn,
    onDashboard,
    ids,
    appliedCheck,
    draftCheck,
    presets,
    contentRef,
    calendarOpen,
    setCalendarOpen,
    focusOnCheckRef,
    rangeTypeRef,
    triggerRef,
    levelsKey,
    recheckDraft,
  } = picker;
  const draftPending =
    !draftCheck ||
    !!draftCheck.seeded ||
    draftCheck.timeRange !== timeRangeValue;
  const checked = draftCheck?.status === 'checked' ? draftCheck : null;
  const failures = checked?.failures ?? [];
  const draftValid = !draftPending && !!checked && !failures.length;
  const emptyRange =
    !draftPending && !!checked && isEmptyResolvedTimeRange(checked.range);
  const fieldFrame = frame === 'Custom' || frame === 'Advanced';
  const fieldMessage = (field: 'start' | 'end') => {
    const messages = fieldFrame
      ? failures.filter(failure => failure.field === field)
      : [];
    return messages.length
      ? messages.map(failure => describeFailure(failure, onDashboard)).join(' ')
      : undefined;
  };
  const startMessage = fieldMessage('start');
  const endMessage = fieldMessage('end');
  const rowFailures = failures.filter(
    failure => !fieldFrame || failure.field === 'range',
  );
  const rowMessages: string[] = [];
  if (draftCheck?.status === 'error') {
    rowMessages.push(draftCheck.message);
  } else if (draftCheck?.status === 'unavailable') {
    rowMessages.push(t('Time range could not be checked.'));
  } else {
    rowFailures.forEach(failure =>
      rowMessages.push(describeFailure(failure, onDashboard)),
    );
  }
  const rowInvalid =
    draftCheck?.status === 'error' ||
    rowFailures.some(failure => failure.reason !== 'NO_VALID_RANGE');
  const spanErrorShown = failures.some(
    failure => failure.reason === 'MAX_SPAN_EXCEEDED',
  );
  const shownLimits =
    checked ?? (appliedCheck?.status === 'checked' ? appliedCheck : null);
  let limitLine: { line: string; timezone: string } | null = null;
  if (limitsOn && shownLimits) {
    const line =
      !draftPending && checked ? checked.line : shownLimits.limits.line;
    limitLine = {
      line,
      timezone:
        line && limits?.timezone
          ? t('Times in %(timezone)s.', { timezone: limits.timezone })
          : '',
    };
  }
  const dayLimits = shownLimits?.limits;
  const frameLimits: FrameLimits | undefined = limitsOn
    ? {
        startId: ids.start,
        endId: ids.end,
        start: startMessage
          ? { id: ids.startError, message: startMessage }
          : undefined,
        end: endMessage ? { id: ids.endError, message: endMessage } : undefined,
        rowErrorId: rowMessages.length ? ids.rowError : undefined,
        rowInvalid,
        presetInvalid: !draftPending && rowInvalid ? true : undefined,
        presetDescribedBy:
          !draftPending && rowMessages.length ? ids.rowError : undefined,
        pending: draftPending,
        disabledStartDate: dayLimits
          ? current => calendarDayReason(current, dayLimits, 'start') !== null
          : undefined,
        disabledEndDate: dayLimits
          ? current => calendarDayReason(current, dayLimits, 'end') !== null
          : undefined,
        startDayReason: dayLimits
          ? current => calendarDayReason(current, dayLimits, 'start')
          : undefined,
        endDayReason: dayLimits
          ? current => calendarDayReason(current, dayLimits, 'end')
          : undefined,
        presets,
        groupLabelId: ids.groupLabel,
        disabledPresetsId: ids.disabledPresets,
        limitLineId: limitLine?.line ? ids.limitLine : undefined,
        onCalendarOpenChange: setCalendarOpen,
      }
    : undefined;
  const appliedFails =
    !!appliedCheck &&
    appliedCheck.timeRange === value &&
    (appliedCheck.status !== 'checked' || appliedCheck.failures.length > 0);
  const appliedOpenEnded =
    limitsOn &&
    (isOpenEnded(value) ||
      (appliedCheck?.status === 'checked' &&
        appliedCheck.timeRange === value &&
        (!appliedCheck.range.since || !appliedCheck.range.until)));

  function focusFirstInvalid() {
    const target = fieldFrame
      ? document.getElementById(
          endMessage && !startMessage ? ids.end : ids.start,
        )
      : contentRef.current?.querySelector<HTMLElement>(
          'input[type="radio"]:checked',
        );
    target?.focus();
    return !!target;
  }

  // An open Select list stops its own Escape, an open calendar doesn't: that
  // Escape only closes the calendar. Any other Escape, and Tab out of either
  // end of the content, close the picker instead of reaching the page or
  // modal behind it.
  function onContentKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    focusOnCheckRef.current = false;
    if (limitsOn && event.key === 'Escape') {
      event.stopPropagation();
      if (!calendarOpen) {
        event.preventDefault();
        onHide();
      }
      return;
    }
    if (limitsOn && event.key === 'Tab') {
      const content = contentRef.current;
      const first = content?.querySelector('input[role="combobox"]');
      const last = content?.querySelector(
        `[data-test="${
          draftValid
            ? DateFilterTestKey.ApplyButton
            : DateFilterTestKey.CancelButton
        }"]`,
      );
      if (event.target === (event.shiftKey ? first : last)) {
        event.preventDefault();
        onHide();
      }
      return;
    }
    if (!limitsOn || event.key !== 'Enter') {
      return;
    }
    const target = event.target as HTMLInputElement;
    // Enter in a Custom date or quantity commits what was typed; the focus
    // move waits for that value's check.
    if (
      frame === 'Custom' &&
      target.tagName === 'INPUT' &&
      target.getAttribute('role') !== 'combobox'
    ) {
      picker.focusAfterCheck();
      return;
    }
    if (event.defaultPrevented) {
      return;
    }
    const fromPreset = PRESET_FRAMES.includes(frame) && target.type === 'radio';
    const fromAdvanced =
      frame === 'Advanced' &&
      (target.id === ids.start || target.id === ids.end);
    if ((fromPreset || fromAdvanced) && !draftPending && !draftValid) {
      focusFirstInvalid();
    }
  }

  function afterOpenChange(open: boolean) {
    if (!limitsOn) {
      return;
    }
    if (open) {
      if (!contentRef.current?.contains(document.activeElement)) {
        rangeTypeRef.current?.focus();
      }
    } else {
      // Restore after the closing pointer event has assigned its focus.
      requestAnimationFrame(() => {
        if (
          !picker.showRef.current &&
          (!document.activeElement ||
            document.activeElement === document.body ||
            contentRef.current?.contains(document.activeElement))
        ) {
          triggerRef.current?.focus();
        }
      });
    }
  }

  useEffect(() => {
    if (limitsOn && focusOnCheckRef.current && show && !draftPending) {
      if (draftValid || focusFirstInvalid()) {
        focusOnCheckRef.current = false;
      }
    }
  });

  // After the focus effect above, so the draft it judges is already pending.
  const checkedLevels = useRef(levelsKey);
  useEffect(() => {
    if (!limitsOn || checkedLevels.current === levelsKey) {
      return;
    }
    checkedLevels.current = levelsKey;
    if (show) {
      recheckDraft(timeRangeValue);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [levelsKey, limitsOn]);

  let openEndedLabel: string | undefined;
  if (appliedOpenEnded) {
    openEndedLabel =
      limits?.dashboardId !== undefined
        ? t("Select a time range within this dashboard's limits.")
        : t('Choose a start and an end date. Time range limits are on.');
  }

  return {
    frameLimits,
    afterOpenChange,
    draftValid,
    busy: limitsOn && draftPending,
    summaryShown: !draftPending && failures.length > 1,
    appliedOpenEnded,
    onContentKeyDown,
    openEndedLabel,
    labelProps: limitsOn
      ? {
          accessible: true,
          'aria-labelledby': [limits?.labelledBy, `date-label-${name}`]
            .filter(Boolean)
            .join(' '),
          'aria-describedby': [`date-label-${name}`, limits?.describedBy]
            .filter(Boolean)
            .join(' '),
          'aria-expanded': show,
          'aria-controls': ids.popover,
          'aria-invalid':
            limits?.describedBy || appliedFails ? true : undefined,
        }
      : undefined,
    row: {
      checked,
      emptyRange,
      spanErrorShown,
      rowMessages,
      limitLine,
      onDashboard,
      rowErrorId: ids.rowError,
      limitLineId: ids.limitLine,
      retrying: draftPending,
      onRetry:
        draftCheck?.status === 'unavailable'
          ? () => recheckDraft(timeRangeValue)
          : undefined,
    },
  };
}

/** The "Actual time range" row with limits on. */
export function LimitsTimeRangeRow({
  row,
  displayFormat,
  renderError,
}: {
  row: ReturnType<typeof useDateFilterLimitsView>['row'];
  displayFormat?: string;
  renderError: (message: string) => ReactNode;
}) {
  const {
    checked,
    emptyRange,
    spanErrorShown,
    rowMessages,
    limitLine,
    onDashboard,
    rowErrorId,
    limitLineId,
    retrying,
    onRetry,
  } = row;
  return (
    <div>
      <div className="section-title">{t('Actual time range')}</div>
      {checked && !spanErrorShown && (
        <div>{formatResolvedTimeRange(checked.range, displayFormat)}</div>
      )}
      {rowMessages.length > 0 && (
        <div id={rowErrorId} role="alert">
          {rowMessages.map(message => (
            <div key={message}>{renderError(message)}</div>
          ))}
        </div>
      )}
      {onRetry && (
        <Button buttonSize="small" loading={retrying} onClick={onRetry}>
          {t('Retry')}
        </Button>
      )}
      {limitLine?.line &&
        (onDashboard ? (
          <div id={limitLineId}>
            <div>{limitLine.line}</div>
            {limitLine.timezone && <div>{limitLine.timezone}</div>}
          </div>
        ) : (
          <div id={limitLineId}>
            {[limitLine.line, limitLine.timezone].filter(Boolean).join(' ')}
          </div>
        ))}
      {emptyRange && (
        <Alert type="warning" closable={false}>
          {t(
            'This time range is empty. Choose an end time later than the start time.',
          )}
        </Alert>
      )}
    </div>
  );
}
