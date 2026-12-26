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
import { useMemo, useState } from 'react';
import { t } from '@apache-superset/core/translation';
import { getCurrencySymbol } from '@superset-ui/core';
import { D3_FORMAT_OPTIONS } from '@superset-ui/chart-controls';
import { Input, Modal, Select } from '@superset-ui/core/components';
import { ModalFormField } from 'src/components/Modal';
import getBootstrapData from 'src/utils/getBootstrapData';

/** Widget types whose props take `numberFormat` and `currencyFormat`. */
export const NUMBER_FORMAT_TYPES: ReadonlySet<string> = new Set([
  'metric-tile',
  'ag-grid-table',
]);

interface CurrencyFormat {
  symbol: string;
  symbolPosition?: 'prefix' | 'suffix';
}

/** What a save changes: only the parts the editor touched are set. */
export interface WidgetEdit {
  name?: string;
  props?: Record<string, unknown>;
}

export interface WidgetEditModalProps {
  /** The widget's name, when it has one to edit; see `titles`. */
  title?: string;
  widgetType: string;
  props: Record<string, unknown>;
  saving: boolean;
  onHide: () => void;
  onSave: (edit: WidgetEdit) => void;
}

const asCurrency = (value: unknown): CurrencyFormat | undefined =>
  value && typeof value === 'object' && 'symbol' in value
    ? (value as CurrencyFormat)
    : undefined;

const POSITIONS = [
  { value: 'prefix', label: t('Prefix') },
  { value: 'suffix', label: t('Suffix') },
];

/** A widget's title and number format, edited by hand in a draft. */
export default function WidgetEditModal({
  title,
  widgetType,
  props,
  saving,
  onHide,
  onSave,
}: WidgetEditModalProps) {
  const formats = NUMBER_FORMAT_TYPES.has(widgetType);
  const [name, setName] = useState(title ?? '');
  const [numberFormat, setNumberFormat] = useState(
    typeof props.numberFormat === 'string' ? props.numberFormat : undefined,
  );
  const initialCurrency = asCurrency(props.currencyFormat);
  const [symbol, setSymbol] = useState(initialCurrency?.symbol);
  const [position, setPosition] = useState(initialCurrency?.symbolPosition);

  const currencyOptions = useMemo(() => {
    const { currencies } = getBootstrapData().common as {
      currencies?: string[];
    };
    return (currencies ?? []).map(code => ({
      value: code,
      label: `${getCurrencySymbol({ symbol: code })} (${code})`,
    }));
  }, []);
  const numberOptions = useMemo(
    () => D3_FORMAT_OPTIONS.map(([value, label]) => ({ value, label })),
    [],
  );

  const trimmed = name.trim();
  const save = () => {
    const edit: WidgetEdit = {};
    if (title !== undefined && trimmed && trimmed !== title) {
      edit.name = trimmed;
    }
    if (formats) {
      const next: Record<string, unknown> = { ...props };
      delete next.numberFormat;
      delete next.currencyFormat;
      if (numberFormat) next.numberFormat = numberFormat;
      if (symbol) {
        next.currencyFormat = {
          symbol,
          ...(position && { symbolPosition: position }),
        };
      }
      const changed =
        (next.numberFormat ?? null) !== (props.numberFormat ?? null) ||
        JSON.stringify(next.currencyFormat ?? null) !==
          JSON.stringify(props.currencyFormat ?? null);
      if (changed) edit.props = next;
    }
    onSave(edit);
  };

  return (
    <Modal
      show
      title={t('Edit title and format')}
      name="canvas-widget-edit"
      primaryButtonName={t('Apply')}
      primaryButtonLoading={saving}
      disablePrimaryButton={title !== undefined && !trimmed}
      onHandledPrimaryAction={save}
      onHide={onHide}
      destroyOnHidden
    >
      {title !== undefined && (
        <ModalFormField label={t('Title')} testId="canvas-widget-edit-title">
          <Input
            aria-label={t('Title')}
            value={name}
            maxLength={250}
            onChange={event => setName(event.target.value)}
          />
        </ModalFormField>
      )}
      {formats && (
        <>
          <ModalFormField
            label={t('Number format')}
            testId="canvas-widget-edit-number-format"
            helperText={t(
              'D3 format syntax: https://github.com/d3/d3-format. Empty follows the metric.',
            )}
          >
            <Select
              ariaLabel={t('Number format')}
              options={numberOptions}
              value={numberFormat}
              onChange={value => setNumberFormat(value as string)}
              onClear={() => setNumberFormat(undefined)}
              allowClear
              allowNewOptions
            />
          </ModalFormField>
          <ModalFormField
            label={t('Currency')}
            testId="canvas-widget-edit-currency"
            bottomSpacing={false}
          >
            <Select
              ariaLabel={t('Currency symbol')}
              options={currencyOptions}
              placeholder={t('Currency')}
              value={symbol}
              onChange={value => setSymbol(value as string)}
              onClear={() => setSymbol(undefined)}
              allowClear
              allowNewOptions
            />
            <Select
              ariaLabel={t('Currency prefix or suffix')}
              options={POSITIONS}
              placeholder={t('Prefix or suffix')}
              value={position}
              onChange={value => setPosition(value as 'prefix' | 'suffix')}
              onClear={() => setPosition(undefined)}
              disabled={!symbol}
              allowClear
            />
          </ModalFormField>
        </>
      )}
    </Modal>
  );
}
