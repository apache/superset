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
  AriaAttributes,
  ChangeEvent,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useSelector } from 'react-redux';
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { Input } from '@superset-ui/core/components';
import { Radio, RadioChangeEvent } from '@superset-ui/core/components/Radio';
import { RootState } from 'src/dashboard/types';

// Minimum custom refresh interval in seconds
export const MINIMUM_REFRESH_INTERVAL = 1;

// Radio value that selects the free-form interval input rather than a preset
export const CUSTOM_REFRESH_FREQUENCY = -1;

export type RefreshFrequencyOption = { value: number; label: string };

const StyledRadioGroup = styled(Radio.Group)`
  padding-left: ${({ theme }) => theme.sizeUnit * 2}px;

  .ant-radio-wrapper {
    display: flex;
    align-items: center;
    margin-bottom: ${({ theme }) => theme.sizeUnit * 0.5}px;

    &:last-child {
      margin-bottom: ${({ theme }) => theme.sizeUnit}px;
    }
  }
`;

const CustomContent = styled.div`
  display: flex;
  align-items: center;

  .ant-input {
    width: 80px;
    margin-left: ${({ theme }) => theme.sizeUnit}px;
    margin-right: ${({ theme }) => theme.sizeUnit}px;
  }
`;

// Standard refresh frequency options used when the deployment ships no
// DASHBOARD_AUTO_REFRESH_INTERVALS value (embedded or partially bootstrapped
// payloads). The `Custom` entry is a UI affordance, not an interval, so it is
// kept out of the configured list.
export const REFRESH_FREQUENCY_OPTIONS = [
  { value: 0, label: t("Don't refresh") },
  { value: 10, label: t('10 seconds') },
  { value: 30, label: t('30 seconds') },
  { value: 60, label: t('1 minute') },
  { value: 300, label: t('5 minutes') },
  { value: 1800, label: t('30 minutes') },
  { value: 3600, label: t('1 hour') },
  { value: 21600, label: t('6 hours') },
  { value: 43200, label: t('12 hours') },
  { value: 86400, label: t('24 hours') },
  { value: CUSTOM_REFRESH_FREQUENCY, label: t('Custom') },
];

export const isPresetValue = (
  frequency: number,
  options: RefreshFrequencyOption[] = REFRESH_FREQUENCY_OPTIONS,
) =>
  options.some(
    option =>
      option.value === frequency && option.value !== CUSTOM_REFRESH_FREQUENCY,
  );

// `Number(null)`, `Number('')` and `Number([])` all yield 0, and 0 is a real
// interval, so a bare Number() would smuggle malformed entries in as valid.
const toIntervalSeconds = (value: unknown): number => {
  const isNumeric = typeof value === 'number' || typeof value === 'string';
  return isNumeric && String(value).trim() !== '' ? Number(value) : Number.NaN;
};

/**
 * Builds the interval list from DASHBOARD_AUTO_REFRESH_INTERVALS, which reaches
 * the browser as a list of `[seconds, label]` pairs. Labels run through `t()`
 * so translated UIs render the English defaults from config.py localized;
 * `t()` passes strings it has no entry for back unchanged, so operator-authored
 * non-English labels survive verbatim. Anything that is not a well-formed
 * non-empty list falls back to the built-in options rather than rendering an
 * empty selector.
 */
export const getRefreshFrequencyOptions = (
  configuredIntervals?: unknown,
): RefreshFrequencyOption[] => {
  const options: RefreshFrequencyOption[] = [];
  const seen = new Set<number>();

  (Array.isArray(configuredIntervals) ? configuredIntervals : []).forEach(
    pair => {
      if (!Array.isArray(pair)) {
        return;
      }
      const [value, label] = pair;
      const seconds = toIntervalSeconds(value);
      const isLabelled = typeof label === 'string' && label.trim() !== '';
      if (!Number.isFinite(seconds) || seconds < 0 || !isLabelled) {
        return;
      }
      // Deployment overrides are unvalidated; a repeated interval would render
      // duplicate React keys and two simultaneously-checked radios.
      if (seen.has(seconds)) {
        return;
      }
      seen.add(seconds);
      options.push({ value: seconds, label: t(label) });
    },
  );

  // Negative intervals never survive the guard above, so a configured list
  // cannot carry the Custom entry; only the built-in list already has it.
  return options.length
    ? [...options, { value: CUSTOM_REFRESH_FREQUENCY, label: t('Custom') }]
    : REFRESH_FREQUENCY_OPTIONS;
};

export const normalizeRefreshLimitSeconds = (
  refreshLimit?: number,
): number | undefined => {
  if (!refreshLimit || refreshLimit <= 0) {
    return undefined;
  }

  if (refreshLimit >= 1000 && refreshLimit % 1000 === 0) {
    return refreshLimit / 1000;
  }

  return refreshLimit;
};

/** Parse a policy bound as positive whole seconds. */
export const getBoundSeconds = (bound: unknown): number | null =>
  typeof bound === 'number' && Number.isInteger(bound) && bound > 0
    ? bound
    : null;

const POLICY_SWITCH_KEYS = ['auto_refresh_allowed'];
const POLICY_BOUND_KEYS = [
  'minimum_refresh_interval',
  'maximum_refresh_interval',
];

/**
 * Whether a stored policy has a shape the server refuses with 422: not an
 * object, an unknown field, a switch that isn't a boolean or a bound that
 * isn't null or positive whole seconds. Values are never coerced.
 */
export const isMalformedRefreshPolicy = (policy: unknown): boolean => {
  if (policy === null || policy === undefined) {
    return false;
  }
  if (typeof policy !== 'object' || Array.isArray(policy)) {
    return true;
  }
  return Object.entries(policy as Record<string, unknown>).some(
    ([key, value]) => {
      if (POLICY_SWITCH_KEYS.includes(key)) {
        return typeof value !== 'boolean';
      }
      if (POLICY_BOUND_KEYS.includes(key)) {
        return value !== null && getBoundSeconds(value) === null;
      }
      return true;
    },
  );
};

/**
 * Filter standard runtime choices by the saved dashboard policy and, under a
 * policy, the administrator's minimum. A malformed policy turns auto-refresh
 * off.
 */
export const getAllowedRefreshOptions = (
  policy: unknown,
  configuredIntervals?: unknown,
  refreshLimit?: number,
): RefreshFrequencyOption[] => {
  const options = getRefreshFrequencyOptions(configuredIntervals);
  if (policy === null || policy === undefined) {
    return options;
  }
  if (isMalformedRefreshPolicy(policy)) {
    return [];
  }
  const {
    auto_refresh_allowed: autoRefreshAllowed,
    minimum_refresh_interval: minimumBound,
    maximum_refresh_interval: maximumBound,
  } = policy as Record<string, unknown>;
  if (autoRefreshAllowed === false) {
    return [];
  }
  const minimum = getBoundSeconds(minimumBound);
  const maximum = getBoundSeconds(maximumBound);
  const adminMinimum = normalizeRefreshLimitSeconds(refreshLimit) ?? 0;
  const dontRefresh = options.find(option => option.value === 0) ?? {
    value: 0,
    label: t("Don't refresh"),
  };
  if (minimum !== null && maximum !== null && minimum > maximum) {
    return [dontRefresh];
  }
  return [
    dontRefresh,
    ...options.filter(
      ({ value }) =>
        value > 0 &&
        Number.isInteger(value) &&
        value >= adminMinimum &&
        (minimum === null || value >= minimum) &&
        (maximum === null || value <= maximum),
    ),
  ];
};

/** Fall back to no refresh when the policy excludes the selected interval. */
export const getEffectiveRefreshFrequency = (
  frequency: number,
  allowedOptions: RefreshFrequencyOption[],
): number => {
  if (allowedOptions.some(({ value }) => value === CUSTOM_REFRESH_FREQUENCY)) {
    return frequency;
  }
  return frequency === 0 ||
    allowedOptions.some(({ value }) => value === frequency)
    ? frequency
    : 0;
};

export const getCustomValue = (
  frequency: number,
  options: RefreshFrequencyOption[] = REFRESH_FREQUENCY_OPTIONS,
) =>
  !isPresetValue(frequency, options) && frequency > 0
    ? frequency.toString()
    : '';

export interface RefreshFrequencySelectProps extends Pick<
  AriaAttributes,
  'aria-label' | 'aria-describedby' | 'aria-invalid'
> {
  value: number;
  onChange: (value: number) => void;
  options?: [number, string][];
  showCustom?: boolean;
}

/**
 * Shared refresh frequency select component
 * Used in both PropertiesModal and RefreshIntervalModal
 */
export const RefreshFrequencySelect = ({
  value,
  onChange,
  options: optionsProp,
  showCustom = true,
  ...ariaProps
}: RefreshFrequencySelectProps) => {
  const configuredIntervals = useSelector(
    (state: RootState) =>
      // The select also mounts from the Dashboard List / Home pages, where no
      // dashboard has been hydrated yet; the bootstrapped store carries the
      // same config there.
      state.dashboardInfo?.common?.conf?.DASHBOARD_AUTO_REFRESH_INTERVALS ??
      state.common?.conf?.DASHBOARD_AUTO_REFRESH_INTERVALS,
  );
  const options = useMemo(
    () => getRefreshFrequencyOptions(optionsProp ?? configuredIntervals),
    [optionsProp, configuredIntervals],
  );
  const presets = options.filter(
    option => option.value !== CUSTOM_REFRESH_FREQUENCY,
  );

  // Separate radio selection state from value state
  const [radioSelection, setRadioSelection] = useState(() =>
    isPresetValue(value, options) ? value : CUSTOM_REFRESH_FREQUENCY,
  );

  const [customValue, setCustomValue] = useState(() =>
    getCustomValue(value, options),
  );

  // Last value emitted by the Custom controls themselves. When the parent
  // echoes such a value back, the change originated from Custom even if the
  // value coincides with a configured preset (e.g. an interval list that
  // includes 1), so Custom must stay selected instead of snapping to the
  // colliding preset.
  const lastCustomEmittedValue = useRef<number | null>(null);

  useEffect(() => {
    const cameFromCustomControls =
      lastCustomEmittedValue.current !== null &&
      lastCustomEmittedValue.current === value;
    const selection =
      !cameFromCustomControls && isPresetValue(value, options)
        ? value
        : CUSTOM_REFRESH_FREQUENCY;
    setRadioSelection(selection);
    if (selection === CUSTOM_REFRESH_FREQUENCY) {
      setCustomValue(
        // getCustomValue would blank a value that collides with a preset;
        // a custom-originated value is the input's own text.
        cameFromCustomControls
          ? value.toString()
          : getCustomValue(value, options),
      );
    }
    if (!cameFromCustomControls) {
      lastCustomEmittedValue.current = null;
    }
  }, [value, options]);

  const handleRadioChange = (event: RadioChangeEvent) => {
    const selectedValue = Number(event.target.value);
    setRadioSelection(selectedValue);

    if (selectedValue === CUSTOM_REFRESH_FREQUENCY) {
      // Custom selected - use current custom value if >= minimum, otherwise fallback to minimum
      const parsed = parseInt(customValue, 10);
      const numValue =
        !Number.isNaN(parsed) && parsed >= MINIMUM_REFRESH_INTERVAL
          ? parsed
          : MINIMUM_REFRESH_INTERVAL;
      lastCustomEmittedValue.current = numValue;
      onChange(numValue);
      if (Number.isNaN(parsed) || parsed < MINIMUM_REFRESH_INTERVAL) {
        setCustomValue(MINIMUM_REFRESH_INTERVAL.toString());
      }
    } else {
      lastCustomEmittedValue.current = null;
      onChange(selectedValue);
    }
  };

  const handleCustomInputChange = (event: ChangeEvent<HTMLInputElement>) => {
    const inputValue = event.target.value;
    setCustomValue(inputValue);

    const numValue = parseInt(inputValue, 10);
    if (numValue >= MINIMUM_REFRESH_INTERVAL) {
      lastCustomEmittedValue.current = numValue;
      onChange(numValue);
    }
  };

  const isCustomSelected = radioSelection === CUSTOM_REFRESH_FREQUENCY;

  return (
    <StyledRadioGroup
      {...ariaProps}
      value={radioSelection}
      onChange={handleRadioChange}
    >
      {presets.map(option => (
        <Radio key={option.value} value={option.value}>
          {option.label}
        </Radio>
      ))}

      {showCustom && (
        <Radio value={CUSTOM_REFRESH_FREQUENCY}>
          <CustomContent>
            {t('Custom')}
            <Input
              type="number"
              min={MINIMUM_REFRESH_INTERVAL}
              value={customValue}
              onChange={handleCustomInputChange}
              placeholder={`${MINIMUM_REFRESH_INTERVAL}+`}
              disabled={!isCustomSelected}
              onClick={e => e.stopPropagation()}
            />
            <span>{t('seconds')}</span>
          </CustomContent>
        </Radio>
      )}
    </StyledRadioGroup>
  );
};

/**
 * Validates refresh frequency against minimum limit
 */
export const validateRefreshFrequency = (
  frequency: number,
  refreshLimit?: number,
): string[] => {
  const errors = [];
  const normalizedLimit = normalizeRefreshLimitSeconds(refreshLimit);
  if (normalizedLimit && frequency > 0 && frequency < normalizedLimit) {
    errors.push(
      t('Refresh frequency must be at least %s seconds', normalizedLimit),
    );
  }
  return errors;
};

/**
 * Generates warning message for low refresh frequencies
 */
export const getRefreshWarningMessage = (
  frequency: number,
  refreshLimit?: number,
  refreshWarning?: string,
): string | null => {
  const normalizedLimit = normalizeRefreshLimitSeconds(refreshLimit);
  if (
    frequency > 0 &&
    normalizedLimit &&
    frequency < normalizedLimit &&
    refreshWarning
  ) {
    return refreshWarning;
  }
  return null;
};
