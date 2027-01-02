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
import {
  ensureIsArray,
  getColumnLabel,
  getNumberFormatter,
  isEqualArray,
  NumberFormats,
} from '@superset-ui/core';
import { styled, useTheme, css } from '@apache-superset/core/theme';
import { useCallback, useEffect, useMemo, useState, useRef } from 'react';
import { FilterBarOrientation } from 'src/dashboard/types';
// import Metadata from '@superset-ui/core/components/Metadata';
import { isNumber } from 'lodash-es';
import { InputNumber } from '@superset-ui/core/components/Input';
import Slider from '@superset-ui/core/components/Slider';
import {
  FormItem,
  Tooltip,
  Icons,
  useNonTextContrastColor,
} from '@superset-ui/core/components';
import { PluginFilterRangeProps, RangeDisplayMode } from './types';
import { StatusMessage, FilterPluginStyle } from '../common';
import { getRangeExtraFormData } from '../../utils';
import { SingleValueType } from './SingleValueType';
import isSemanticRange from './isSemanticRange';

type InputValue = number | null;
type RangeValue = [InputValue, InputValue];

const StyledDivider = styled.span<{ lineColor: string }>`
  margin: 0 ${({ theme }) => theme.sizeUnit * 3}px;
  color: ${({ lineColor }) => lineColor};
  font-weight: ${({ theme }) => theme.fontWeightStrong};
  font-size: ${({ theme }) => theme.fontSize}px;
  align-content: center;
`;

const Wrapper = styled.div`
  display: flex;
  justify-content: space-between;
  width: 100%;

  .ant-input-number {
    min-width: 80px;
    position: relative;
  }
`;

const SliderWrapper = styled.div`
  ${({ theme }) => `
    margin: ${theme.sizeUnit * 4}px 0;
    padding: 0 ${theme.sizeUnit}px;
  `}
`;

const TooltipContainer = styled.div`
  ${({ theme }) => `
    position: absolute;
    top: -${theme.sizeUnit * 6}px;
    right: 0px;
    z-index: 100;
    display: flex;
    align-items: center;

    .tooltip-icon {
      margin-left: ${theme.sizeUnit * 2}px;
    }
  `}
`;

const HorizontalLayout = styled.div`
  ${({ theme }) => `
    display: flex;
    gap: ${theme.sizeUnit * 4}px;
    width: 100%;
    align-items: center;

    .slider-wrapper {
      display: flex;
      align-items: center;
      flex: 2;
    }

    .slider-container {
      flex: 1;
      min-width: 180px;
    }

    .inputs-container {
      min-width: 160px;
      max-width: 200px;
    }
  `}
`;

const FocusContainer = styled.div`
  ${({ theme }) => `
  border-radius: ${theme.borderRadius}px;
  transition: box-shadow ${theme.motionDurationMid} ease-in-out;
  &:focus {
    box-shadow: 0 0 0 2px ${theme.colorPrimary};
  }
  &:focus-visible {
    outline: none;
  }`}
`;

const numberFormatter = getNumberFormatter(NumberFormats.SMART_NUMBER);

const getLabel = (
  lower: number | null,
  upper: number | null,
  enableSingleExactValue = false,
): string => {
  if (
    (enableSingleExactValue && lower !== null) ||
    (lower !== null && lower === upper)
  ) {
    return `x = ${numberFormatter(lower)}`;
  }
  if (lower !== null && upper !== null) {
    return `${numberFormatter(lower)} ≤ x ≤ ${numberFormatter(upper)}`;
  }
  if (lower !== null) {
    return `x ≥ ${numberFormatter(lower)}`;
  }
  if (upper !== null) {
    return `x ≤ ${numberFormatter(upper)}`;
  }
  return '';
};

// Calculate appropriate step size for decimal values.
// Uses a consistent approach for all ranges to avoid floating-point string parsing issues.
export const calculateStep = (minValue: number, maxValue: number): number => {
  const range = maxValue - minValue;
  if (range <= 0) return 0.01;

  // Calculate step to give approximately 100 steps across the range
  const idealSteps = 100;
  let step = range / idealSteps;

  // Round step to a nice value (0.0001, 0.001, 0.01, 0.1, 1, 10, etc.)
  const magnitude = Math.pow(10, Math.floor(Math.log10(step)));
  step = Math.round(step / magnitude) * magnitude;

  // Ensure we don't return 0 for very small ranges
  return step || 0.0001;
};

const validateRange = (
  values: RangeValue,
  min: number | undefined,
  max: number | undefined,
  enableEmptyFilter: boolean,
  enableSingleValue?: SingleValueType,
): { isValid: boolean; errorMessage: string | null } => {
  const [inputMin, inputMax] = values;
  const requiredError = t('Please provide a valid min or max value');
  const minMaxError = t('Min value cannot be greater than max value');
  const rangeError = t('Numbers must be within %(min)s and %(max)s', {
    min,
    max,
  });

  if (values.some(value => value !== null && !Number.isFinite(value))) {
    return { isValid: false, errorMessage: requiredError };
  }

  // Allow empty ranges if enableEmptyFilter is false
  if (!enableEmptyFilter && inputMin === null && inputMax === null) {
    return { isValid: true, errorMessage: null };
  }

  // If enableEmptyFilter is true, at least one value is required
  if (enableEmptyFilter && inputMin === null && inputMax === null) {
    return {
      isValid: false,
      errorMessage: requiredError,
    };
  }

  // Single value validation
  if (enableSingleValue !== undefined) {
    const isSingleMin =
      enableSingleValue === SingleValueType.Minimum ||
      enableSingleValue === SingleValueType.Exact;
    const value = isSingleMin ? inputMin : inputMax;

    if (!isNumber(value)) {
      return { isValid: false, errorMessage: requiredError };
    }

    if (
      (min !== undefined && value < min) ||
      (max !== undefined && value > max)
    ) {
      return { isValid: false, errorMessage: rangeError };
    }

    return { isValid: true, errorMessage: null };
  }

  // Range validation
  // Check relationship between min and max when both are provided
  if (inputMin !== null && inputMax !== null && inputMin > inputMax) {
    return {
      isValid: false,
      errorMessage: minMaxError,
    };
  }

  //   Check individual value bounds if provided
  if (
    (inputMin !== null && min !== undefined && inputMin < min) ||
    (inputMax !== null && max !== undefined && inputMax > max)
  ) {
    return {
      isValid: false,
      errorMessage: rangeError,
    };
  }

  return { isValid: true, errorMessage: null };
};

export default function RangeFilterPlugin(props: PluginFilterRangeProps) {
  const theme = useTheme();
  const dividerColor = useNonTextContrastColor('colorSplit');
  const {
    data,
    formData,
    height,
    width,
    setDataMask,
    setFocusedFilter,
    unsetFocusedFilter,
    setHoveredFilter,
    unsetHoveredFilter,
    setFilterActive,
    filterState,
    inputRef,
    filterBarOrientation = FilterBarOrientation.Vertical,
    isOverflowingFilterBar,
  } = props;

  const manualBounds = isSemanticRange(formData);
  const [row] = data;
  const min =
    !manualBounds && typeof row?.min === 'number' ? row.min : undefined;
  const max =
    !manualBounds && typeof row?.max === 'number' ? row.max : undefined;
  // Null aggregates (empty or all-null column) leave the range unbounded;
  // only a present, non-numeric aggregate marks the column unusable.
  const isNonNumericBound = (value: unknown) =>
    value !== null && value !== undefined && typeof value !== 'number';
  const nonNumericColumn =
    !manualBounds &&
    (isNonNumericBound(row?.min) || isNonNumericBound(row?.max));

  const sliderStep = useMemo(
    () =>
      min !== undefined && max !== undefined ? calculateStep(min, max) : 0.01,
    [min, max],
  );
  const { groupby, enableSingleValue, enableEmptyFilter, defaultValue } =
    formData;
  const { cascadeReinitTrigger, onCascadeReinitComplete } = props;

  // Get the display mode from formData
  const rangeDisplayMode =
    manualBounds || min === undefined || max === undefined
      ? RangeDisplayMode.Input
      : formData?.rangeDisplayMode || RangeDisplayMode.SliderAndInput;

  const minIndex = 0;
  const maxIndex = 1;

  const enableSingleExactValue = enableSingleValue === SingleValueType.Exact;

  const [col = ''] = ensureIsArray(groupby).map(getColumnLabel);

  const [inputValue, setInputValue] = useState<RangeValue>(
    filterState.value || defaultValue || [null, null],
  );
  const [error, setError] = useState<string | null>(null);

  // Prepare slider value from input value, converting nulls to min/max
  const sliderValue = useMemo(() => {
    if (min === undefined || max === undefined) return [];
    const [inputMin, inputMax] = inputValue;

    // For single value filters
    if (
      enableSingleValue === SingleValueType.Minimum ||
      enableSingleValue === SingleValueType.Exact
    ) {
      return inputMin !== null ? inputMin : min;
    }
    if (enableSingleValue === SingleValueType.Maximum) {
      return inputMax !== null ? inputMax : max;
    }

    // For range filters - use placeholders when values are null
    // If only min is provided, set max to the dataset max
    // If only max is provided, set min to the dataset min
    const sliderMin = inputMin !== null ? inputMin : min;
    const sliderMax = inputMax !== null ? inputMax : max;

    return [sliderMin, sliderMax];
  }, [inputValue, min, max, enableSingleValue]);

  const updateDataMaskError = useCallback(
    (errorMessage: string | null) => {
      setDataMask({
        extraFormData: {},
        filterState: {
          value: null,
          label: '',
          validateStatus: 'error',
          validateMessage: errorMessage || '',
        },
      });
    },
    [setDataMask],
  );

  const updateDataMaskValue = useCallback(
    (value: RangeValue) => {
      const [inputMin, inputMax] = value;
      setDataMask({
        extraFormData: getRangeExtraFormData(
          col,
          inputMin,
          enableSingleExactValue ? inputMin : inputMax,
        ),
        filterState: {
          value: enableSingleExactValue
            ? [inputMin, inputMin]
            : [inputMin, inputMax],
          label: getLabel(inputMin, inputMax, enableSingleExactValue),
          validateStatus: undefined,
          validateMessage: '',
        },
      });
    },
    [setDataMask, col, enableSingleExactValue],
  );

  useEffect(() => {
    // Report back before anything else. The two branches below return early --
    // a semantic range and a non-numeric column -- and a latch nobody drops is
    // one that never fires again, so the next parent change would leave this
    // filter untouched.
    if (cascadeReinitTrigger) {
      onCascadeReinitComplete?.(formData.nativeFilterId ?? '');
    }

    if (nonNumericColumn) {
      return;
    }

    if (manualBounds) {
      // Invalid edits keep their draft in the inputs; external saved values
      // and Clear All are validated without requiring a discovered domain.
      const value: RangeValue =
        filterState.validateStatus === 'error'
          ? inputValue
          : (filterState.value ?? [null, null]);
      setInputValue(value);
      const { isValid, errorMessage } = validateRange(
        value,
        undefined,
        undefined,
        enableEmptyFilter,
        enableSingleValue,
      );
      setError(errorMessage);
      if (isValid) updateDataMaskValue(value);
      else updateDataMaskError(errorMessage);
      return;
    }

    // A parent change re-initializes this filter: its configured default comes
    // back when the re-scoped domain still admits it, and otherwise it falls
    // through to the clear sentinel below and settles empty. The latch is only
    // handed over once min/max belong to the parent's new value, so they can
    // be taken at face value here.
    if (cascadeReinitTrigger) {
      // The control stays usable while its domain reloads, so a range picked
      // in that window is the answer and the branches below handle it. An
      // empty range is not one: that is this cascade's own staging.
      const settledMeanwhile =
        filterState.value != null &&
        !isEqualArray(filterState.value, [null, null]);
      // A default can only be judged against a domain that is known. Null
      // min/max aggregates mean the parent's new value scopes no rows at all,
      // and `validateRange` skips every bound check when they are undefined --
      // so without this the default would come back as "still valid" into an
      // empty domain, where a dependent Select settles empty.
      const hasKnownDomain = min !== undefined && max !== undefined;
      const defaultIsStillValid =
        !!defaultValue &&
        hasKnownDomain &&
        validateRange(
          defaultValue,
          min,
          max,
          enableEmptyFilter,
          enableSingleValue,
        ).isValid;
      if (defaultIsStillValid && !settledMeanwhile) {
        setInputValue(defaultValue);
        setError(null);
        updateDataMaskValue(defaultValue);
        return;
      }
    }

    // Clear sentinel takes priority over the error revalidation below. The
    // filter bar stages [null, null] (plus a validateStatus of 'error' for
    // required filters) when a parent filter changes or Clear All is
    // triggered. Re-validating the stale local inputValue in that case would
    // re-emit the previously selected range, defeating the clear.
    if (
      filterState.value === undefined ||
      isEqualArray(filterState.value, [null, null])
    ) {
      setInputValue([null, null]);
      if (enableEmptyFilter) {
        // A required range must not be applied empty: keep the validation
        // error active and emit no clauses instead of the stale value.
        const { errorMessage } = validateRange(
          [null, null],
          min,
          max,
          enableEmptyFilter,
          enableSingleValue,
        );
        setError(errorMessage);
        updateDataMaskError(errorMessage);
      } else {
        updateDataMaskValue([null, null]);
      }
      return;
    }

    if (filterState.validateStatus === 'error') {
      setError(filterState.validateMessage);

      // Only re-validate if message changed to prevents redundant validation
      if (error !== filterState.validateMessage) {
        const { isValid, errorMessage } = validateRange(
          inputValue,
          min,
          max,
          enableEmptyFilter,
          enableSingleValue,
        );

        if (!isValid) {
          setError(errorMessage);
          updateDataMaskError(errorMessage);
        } else {
          setError(null);
          updateDataMaskValue(inputValue);
        }
      }
      return;
    }

    if (isEqualArray(defaultValue, inputValue)) {
      updateDataMaskValue(defaultValue);
      return;
    }

    // Filter state is pre-set case
    if (filterState.value && !filterState.validateStatus) {
      setInputValue(filterState.value);
      updateDataMaskValue(filterState.value);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    JSON.stringify(filterState.value),
    manualBounds,
    enableEmptyFilter,
    enableSingleValue,
    col,
    cascadeReinitTrigger,
    min,
    max,
  ]);

  // Get just the filter behavior text without the range information (which is shown in the tooltip)
  const metadataText = useMemo(() => {
    switch (enableSingleValue) {
      case SingleValueType.Minimum:
        return t('Filters for values greater than or equal.');
      case SingleValueType.Maximum:
        return t('Filters for values less than or equal.');
      case SingleValueType.Exact:
        return t('Filters for values equal to this exact value.');
      default:
        return null;
    }
  }, [enableSingleValue]);

  const keyPressed = useRef(false);

  const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    keyPressed.current = !!/^[0-9]$/.test(event.key);
  };

  const handleChange = useCallback(
    (newValue: number | null, index: 0 | 1) => {
      if (nonNumericColumn) {
        return;
      }

      // When using increment/decrement buttons on an empty input,
      // use the dataset min/max as the base value
      let adjustedValue = newValue;
      if (
        min !== undefined &&
        max !== undefined &&
        newValue !== null &&
        inputValue[index] === null
      ) {
        if (keyPressed.current) {
          adjustedValue = newValue;
          keyPressed.current = false;
        } else if (index === minIndex && newValue === 1) {
          adjustedValue = min + 1;
        } else if (index === minIndex && newValue === -1) {
          adjustedValue = min - 1;
        } else if (index === maxIndex && newValue === 1) {
          adjustedValue = max + 1;
        } else if (index === maxIndex && newValue === -1) {
          adjustedValue = max - 1;
        }
      }

      const newInputValue: [number | null, number | null] =
        index === minIndex
          ? [adjustedValue, inputValue[maxIndex]]
          : [inputValue[minIndex], adjustedValue];

      setInputValue(newInputValue);

      const { isValid, errorMessage } = validateRange(
        newInputValue,
        min,
        max,
        enableEmptyFilter,
        enableSingleValue,
      );

      if (!isValid) {
        setError(errorMessage);
        updateDataMaskError(errorMessage);
        return;
      }

      setError(null);
      updateDataMaskValue(newInputValue);
    },
    [
      min,
      max,
      manualBounds,
      nonNumericColumn,
      enableEmptyFilter,
      enableSingleValue,
      updateDataMaskError,
      updateDataMaskValue,
      inputValue,
    ],
  );

  // Handler for slider change
  const handleSliderChange = useCallback(
    (value: number | number[]) => {
      if (min === undefined || max === undefined) return;
      let newInputValue: RangeValue;

      if (enableSingleValue !== undefined) {
        const singleValue =
          typeof value === 'number'
            ? value
            : Array.isArray(value) && value.length > 0
              ? value[0]
              : (min + max) / 2;

        if (enableSingleValue === SingleValueType.Minimum) {
          newInputValue = [singleValue, null];
        } else if (enableSingleValue === SingleValueType.Maximum) {
          newInputValue = [null, singleValue];
        } else {
          newInputValue = [singleValue, singleValue];
        }
      } else {
        const arrayValue = Array.isArray(value) ? value : [min, max];
        const [sliderMin, sliderMax] =
          arrayValue.length >= 2 ? [arrayValue[0], arrayValue[1]] : [min, max];
        newInputValue = [sliderMin, sliderMax];
      }

      setInputValue(newInputValue);
      setError(null);
      updateDataMaskValue(newInputValue);
    },
    [min, max, enableSingleValue, updateDataMaskValue],
  );

  const getMessageAndStatus = useCallback(() => {
    const defaultMessage =
      manualBounds || min === undefined || max === undefined
        ? t('Leave a bound empty for an unbounded range.')
        : t('Choose numbers between %(min)s and %(max)s', {
            min,
            max,
          });

    if (error) {
      return { message: error, status: 'error' as const };
    }

    if (enableSingleValue !== undefined && metadataText) {
      return { message: metadataText, status: 'help' as const };
    }

    return { message: defaultMessage, status: 'help' as const };
  }, [error, min, max, manualBounds, enableSingleValue, metadataText]);

  const MessageDisplay = useCallback(() => {
    const { message, status } = getMessageAndStatus();

    if (filterBarOrientation === FilterBarOrientation.Vertical) {
      return <StatusMessage status={status}>{message}</StatusMessage>;
    }

    return null;
  }, [getMessageAndStatus, filterBarOrientation]);

  const InfoTooltip = useCallback(() => {
    const { message, status } = getMessageAndStatus();

    return (
      <Tooltip title={message} placement="top">
        <Icons.InfoCircleOutlined
          iconSize="m"
          iconColor={status === 'error' ? theme.colorError : theme.colorIcon}
          className="tooltip-icon"
        />
      </Tooltip>
    );
  }, [getMessageAndStatus, theme.colorError, theme.colorIcon]);

  const previousSingleValue = useRef(enableSingleValue);
  useEffect(() => {
    const modeChanged = previousSingleValue.current !== enableSingleValue;
    previousSingleValue.current = enableSingleValue;
    if (manualBounds && !modeChanged) return;
    // Also on mount: a restored range can carry a bound this mode does not use.
    if (enableSingleValue !== undefined) {
      switch (enableSingleValue) {
        case SingleValueType.Minimum:
        case SingleValueType.Exact:
          if (inputValue[maxIndex] !== null) {
            handleChange(null, maxIndex);
          }
          break;
        case SingleValueType.Maximum:
          if (inputValue[minIndex] !== null) {
            handleChange(null, minIndex);
          }
          break;
        default:
          break;
      }
    }

    // Reset data mask when single value mode changes
    if (!modeChanged) return;
    setDataMask({
      extraFormData: {},
      filterState: {
        value: null,
        label: '',
      },
    });
  }, [enableSingleValue]);

  const renderSlider = () => {
    if (min === undefined || max === undefined) return null;
    if (enableSingleValue !== undefined) {
      return (
        <SliderWrapper>
          <Slider
            min={min}
            max={max}
            step={sliderStep}
            value={Array.isArray(sliderValue) ? sliderValue[0] : sliderValue}
            onChange={handleSliderChange}
            tooltip={{
              formatter: val => (val !== null ? numberFormatter(val) : ''),
            }}
          />
        </SliderWrapper>
      );
    }
    return (
      <SliderWrapper data-test="range-filter-slider">
        <Slider
          min={min}
          max={max}
          step={sliderStep}
          range
          value={Array.isArray(sliderValue) ? sliderValue : [min, sliderValue]}
          onChange={handleSliderChange}
          tooltip={{
            formatter: val => (val !== null ? numberFormatter(val) : ''),
          }}
        />
      </SliderWrapper>
    );
  };

  const renderInput = (
    index: 0 | 1,
    label: string,
    bound: number | undefined,
  ) => {
    const input = (
      <InputNumber
        value={inputValue[index]}
        onChange={val => handleChange(val, index)}
        onKeyDown={handleKeyDown}
        aria-label={manualBounds ? label : undefined}
        placeholder={manualBounds || bound === undefined ? '' : `${bound}`}
        style={{ width: '100%' }}
        status={filterState.validateStatus}
        data-test={
          index === minIndex
            ? 'range-filter-from-input'
            : 'range-filter-to-input'
        }
      />
    );
    return manualBounds ? (
      <label>
        {label}
        {input}
      </label>
    ) : (
      input
    );
  };

  const renderInputs = () => (
    <Wrapper
      tabIndex={-1}
      onFocus={setFocusedFilter}
      onBlur={unsetFocusedFilter}
      onMouseEnter={setHoveredFilter}
      onMouseLeave={unsetHoveredFilter}
      onMouseDown={() => setFilterActive(true)}
      onMouseUp={() => setFilterActive(false)}
    >
      {/* Conditionally render based on enableSingleValue */}
      {(enableSingleValue === undefined ||
        enableSingleValue === SingleValueType.Minimum ||
        enableSingleValue === SingleValueType.Exact) &&
        renderInput(
          minIndex,
          enableSingleExactValue ? t('Value') : t('Minimum value'),
          min,
        )}

      {enableSingleValue === undefined && (
        <StyledDivider lineColor={dividerColor}>-</StyledDivider>
      )}

      {(enableSingleValue === undefined ||
        enableSingleValue === SingleValueType.Maximum) &&
        renderInput(maxIndex, t('Maximum value'), max)}
    </Wrapper>
  );

  return (
    <FilterPluginStyle height={height} width={width}>
      {nonNumericColumn ? (
        <h4>{t('Chosen non-numeric column')}</h4>
      ) : (
        <FormItem aria-labelledby={`filter-name-${formData.nativeFilterId}`}>
          {filterBarOrientation === FilterBarOrientation.Horizontal &&
          !isOverflowingFilterBar ? (
            <FocusContainer ref={inputRef} tabIndex={-1}>
              <HorizontalLayout>
                <InfoTooltip />
                {(rangeDisplayMode === RangeDisplayMode.Slider ||
                  rangeDisplayMode === RangeDisplayMode.SliderAndInput) && (
                  <div className="slider-wrapper">
                    <div className="slider-container">{renderSlider()}</div>
                  </div>
                )}
                {(rangeDisplayMode === RangeDisplayMode.Input ||
                  rangeDisplayMode === RangeDisplayMode.SliderAndInput) && (
                  <div className="inputs-container">{renderInputs()}</div>
                )}
              </HorizontalLayout>
            </FocusContainer>
          ) : (
            <>
              <div style={{ position: 'relative' }}>
                {isOverflowingFilterBar && (
                  <TooltipContainer>
                    <InfoTooltip />
                  </TooltipContainer>
                )}
                <FocusContainer
                  ref={inputRef}
                  tabIndex={-1}
                  css={css`
                    padding-top: 1px;
                    margin-top: -1px;
                  `}
                >
                  {(rangeDisplayMode === RangeDisplayMode.Slider ||
                    rangeDisplayMode === RangeDisplayMode.SliderAndInput) &&
                    renderSlider()}
                  {(rangeDisplayMode === RangeDisplayMode.Input ||
                    rangeDisplayMode === RangeDisplayMode.SliderAndInput) &&
                    renderInputs()}
                </FocusContainer>

                <MessageDisplay />
              </div>
            </>
          )}
        </FormItem>
      )}
    </FilterPluginStyle>
  );
}
