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
import type { Currency } from '@superset-ui/core';
import { D3_FORMAT_OPTIONS } from '@superset-ui/chart-controls';
import { Alert } from '@apache-superset/core/components';
import { Input, Modal, Select } from '@superset-ui/core/components';
import { ModalFormField } from 'src/components/Modal';
import CurrencyControl from 'src/explore/components/controls/CurrencyControl';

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

/** The fields the editor changes, as a comparable string. */
const edited = (title: string | undefined, props: Record<string, unknown>) =>
  JSON.stringify([
    title ?? null,
    props.numberFormat ?? null,
    props.currencyFormat ?? null,
  ]);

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
  // What the editor opened on. A refresh can bring a newer title or format
  // while it stays open; saving over that would silently undo it.
  const [opened] = useState(() => ({
    title,
    props,
    key: edited(title, props),
  }));
  const changedElsewhere = edited(title, props) !== opened.key;
  const [name, setName] = useState(title ?? '');
  const [numberFormat, setNumberFormat] = useState(
    typeof opened.props.numberFormat === 'string'
      ? opened.props.numberFormat
      : undefined,
  );
  const initialCurrency = asCurrency(opened.props.currencyFormat);
  const [currency, setCurrency] = useState<Partial<Currency>>(
    initialCurrency ?? {},
  );
  const numberOptions = useMemo(
    () => D3_FORMAT_OPTIONS.map(([value, label]) => ({ value, label })),
    [],
  );

  const trimmed = name.trim();
  const save = () => {
    const edit: WidgetEdit = {};
    if (opened.title !== undefined && trimmed && trimmed !== opened.title) {
      edit.name = trimmed;
    }
    if (formats) {
      const next: Record<string, unknown> = { ...props };
      delete next.numberFormat;
      delete next.currencyFormat;
      if (numberFormat) next.numberFormat = numberFormat;
      if (currency.symbol) {
        next.currencyFormat = {
          symbol: currency.symbol,
          ...(currency.symbolPosition && {
            symbolPosition: currency.symbolPosition,
          }),
        };
      }
      const changed =
        (next.numberFormat ?? null) !== (opened.props.numberFormat ?? null) ||
        JSON.stringify(next.currencyFormat ?? null) !==
          JSON.stringify(opened.props.currencyFormat ?? null);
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
      disablePrimaryButton={
        changedElsewhere || (title !== undefined && !trimmed)
      }
      onHandledPrimaryAction={save}
      onHide={onHide}
      destroyOnHidden
    >
      {changedElsewhere && (
        <Alert
          type="warning"
          showIcon
          message={t(
            'This widget was changed while the editor was open. Close it and open it again to edit the latest version.',
          )}
        />
      )}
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
            <CurrencyControl value={currency} onChange={setCurrency} />
          </ModalFormField>
        </>
      )}
    </Modal>
  );
}
