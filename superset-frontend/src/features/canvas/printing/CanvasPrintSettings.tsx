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

import { useId, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import {
  Checkbox,
  Flex,
  InputNumber,
  Select,
} from '@superset-ui/core/components';
import {
  PAPER_SIZES_MM,
  MM_PER_INCH,
  resolvePrintableArea,
} from 'src/features/canvas/printing/units';
import type {
  MarginsMm,
  PaperSizeName,
  PrintSettings,
} from 'src/features/canvas/printing/types';

interface Props {
  initialSettings: PrintSettings;
  disabled: boolean;
  onChange: (settings: PrintSettings | undefined) => void;
}

/** Keep incomplete margin fields editable without treating a blank as zero. */
export default function CanvasPrintSettings({
  initialSettings,
  disabled,
  onChange,
}: Props) {
  const id = useId().replace(/:/g, '');
  const [paper, setPaper] = useState<PaperSizeName>(
    typeof initialSettings.paper === 'string' ? initialSettings.paper : 'A4',
  );
  const [orientation, setOrientation] = useState(initialSettings.orientation);
  const [unit, setUnit] = useState<'mm' | 'in'>('in');
  const [linkedVertical, setLinkedVertical] = useState(
    initialSettings.marginsMm.top === initialSettings.marginsMm.bottom,
  );
  const [linkedHorizontal, setLinkedHorizontal] = useState(
    initialSettings.marginsMm.left === initialSettings.marginsMm.right &&
      (initialSettings.marginsMm.top !== initialSettings.marginsMm.bottom ||
        initialSettings.marginsMm.left === initialSettings.marginsMm.top),
  );
  const [margins, setMargins] = useState<
    Record<keyof MarginsMm, number | null>
  >(initialSettings.marginsMm);
  const labels: Record<keyof MarginsMm, string> = {
    top: unit === 'mm' ? t('Top margin (mm)') : t('Top margin (in)'),
    right: unit === 'mm' ? t('Right margin (mm)') : t('Right margin (in)'),
    bottom: unit === 'mm' ? t('Bottom margin (mm)') : t('Bottom margin (in)'),
    left: unit === 'mm' ? t('Left margin (mm)') : t('Left margin (in)'),
  };

  function publish(
    nextPaper: PaperSizeName,
    nextOrientation: PrintSettings['orientation'],
    nextMargins: typeof margins,
  ) {
    const { top, right, bottom, left } = nextMargins;
    if (
      top === null ||
      right === null ||
      bottom === null ||
      left === null ||
      Object.values(nextMargins).some(
        value => value === null || !Number.isFinite(value) || value < 0,
      )
    ) {
      onChange(undefined);
      return;
    }
    const settings: PrintSettings = {
      ...initialSettings,
      paper: nextPaper,
      orientation: nextOrientation,
      marginsMm: { top, right, bottom, left },
    };
    try {
      resolvePrintableArea(settings);
      onChange(settings);
    } catch {
      onChange(undefined);
    }
  }

  function marginInput(
    side: keyof MarginsMm,
    label = labels[side],
    paired: (keyof MarginsMm)[] = [],
  ) {
    const stored = margins[side];
    return (
      <Flex vertical gap="small" key={side}>
        <label htmlFor={`${id}-${side}`}>{label}</label>
        <InputNumber<number>
          id={`${id}-${side}`}
          aria-label={label}
          min={0}
          step={unit === 'in' ? 0.05 : 1}
          value={
            stored === null
              ? null
              : unit === 'in'
                ? stored / MM_PER_INCH
                : stored
          }
          disabled={disabled}
          onChange={value => {
            const mm =
              value === null
                ? null
                : unit === 'in'
                  ? value * MM_PER_INCH
                  : value;
            const updated = {
              ...margins,
              [side]: mm,
              ...Object.fromEntries(paired.map(key => [key, mm])),
            };
            setMargins(updated);
            publish(paper, orientation, updated);
          }}
        />
      </Flex>
    );
  }

  return (
    <Flex vertical gap="middle">
      <Flex gap="middle" wrap>
        <Flex vertical gap="small">
          {t('Paper size')}
          <Select
            ariaLabel={t('Paper size')}
            value={paper}
            disabled={disabled}
            options={Object.keys(PAPER_SIZES_MM).map(value => ({
              label: value,
              value,
            }))}
            onChange={value => {
              if (typeof value !== 'string' || !(value in PAPER_SIZES_MM))
                return;
              const selected = value as PaperSizeName;
              setPaper(selected);
              publish(selected, orientation, margins);
            }}
          />
        </Flex>
        <Flex vertical gap="small">
          {t('Orientation')}
          <Select
            ariaLabel={t('Orientation')}
            value={orientation}
            disabled={disabled}
            options={[
              { label: t('Portrait'), value: 'portrait' },
              { label: t('Landscape'), value: 'landscape' },
            ]}
            onChange={value => {
              if (value !== 'portrait' && value !== 'landscape') return;
              setOrientation(value);
              publish(paper, value, margins);
            }}
          />
        </Flex>
        <Flex vertical gap="small">
          {t('Margin units')}
          <Select
            ariaLabel={t('Margin units')}
            value={unit}
            disabled={disabled}
            options={[
              { label: t('Millimetres (mm)'), value: 'mm' },
              { label: t('Inches (in)'), value: 'in' },
            ]}
            onChange={value => {
              if (value === 'mm' || value === 'in') setUnit(value);
            }}
          />
        </Flex>
      </Flex>
      <Flex gap="large" wrap>
        <Flex vertical gap="small" aria-label={t('Top and bottom margins')}>
          <Checkbox
            disabled={disabled}
            checked={linkedVertical}
            onChange={() => {
              if (!linkedVertical) {
                const updated = {
                  ...margins,
                  bottom: margins.top,
                  ...(linkedHorizontal
                    ? { left: margins.top, right: margins.top }
                    : {}),
                };
                setMargins(updated);
                publish(paper, orientation, updated);
              }
              setLinkedVertical(!linkedVertical);
            }}
          >
            {t('Link top and bottom')}
          </Checkbox>
          <Flex gap="small">
            {linkedVertical && linkedHorizontal ? (
              marginInput(
                'top',
                unit === 'mm' ? t('All margins (mm)') : t('All margins (in)'),
                ['bottom', 'left', 'right'],
              )
            ) : linkedVertical ? (
              marginInput(
                'top',
                unit === 'mm'
                  ? t('Top and bottom margins (mm)')
                  : t('Top and bottom margins (in)'),
                ['bottom'],
              )
            ) : (
              <>
                {marginInput('top')}
                {marginInput('bottom')}
              </>
            )}
          </Flex>
        </Flex>
        <Flex vertical gap="small" aria-label={t('Left and right margins')}>
          <Checkbox
            disabled={disabled}
            checked={linkedHorizontal}
            onChange={() => {
              if (!linkedHorizontal) {
                const updated = linkedVertical
                  ? {
                      top: margins.top,
                      bottom: margins.top,
                      left: margins.top,
                      right: margins.top,
                    }
                  : { ...margins, right: margins.left };
                setMargins(updated);
                publish(paper, orientation, updated);
              }
              setLinkedHorizontal(!linkedHorizontal);
            }}
          >
            {t('Link left and right')}
          </Checkbox>
          <Flex gap="small">
            {linkedHorizontal && linkedVertical ? null : linkedHorizontal ? (
              marginInput(
                'left',
                unit === 'mm'
                  ? t('Left and right margins (mm)')
                  : t('Left and right margins (in)'),
                ['right'],
              )
            ) : (
              <>
                {marginInput('left')}
                {marginInput('right')}
              </>
            )}
          </Flex>
        </Flex>
      </Flex>
    </Flex>
  );
}
