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
import { useContext, useEffect, useMemo, useState } from 'react';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { t } from '@apache-superset/core/translation';
import { css, styled } from '@apache-superset/core/theme';
import { getClientErrorObject, SupersetClient } from '@superset-ui/core';
import { Select, Typography } from '@superset-ui/core/components';
import { GenericDataType } from '@apache-superset/core/common';
import {
  datasourceOf,
  fetchPlacementData,
  filterSourceOf,
  formatTemporal,
  type DataSource,
  type SelectFilterValue,
} from './echarts/chartData';
import { LOG_ACTIONS_CANVAS_ERROR } from 'src/logger/LogUtils';
import { CanvasDraftContext, CanvasVersionContext } from './useWidgetRows';
import { useCanvasLogger } from './useCanvasLogger';
import FilterField, { filterLabel } from './FilterField';
import { useFilterPublisher } from './filterBar';

/**
 * The shared Select gives a single-value control a 32px line height inside
 * its padding, which makes it 10px taller than a multi-value one; the body
 * text's line height keeps both at the control height, so a single-select
 * filter fits the same slot.
 */
const SelectFrame = styled.div`
  ${({ theme }) => css`
    .ant-select-single {
      line-height: ${theme.lineHeight};
    }
  `}
`;

const strings = (value: unknown): string[] =>
  Array.isArray(value) ? value.map(String) : [];

/** The column values endpoint for `column` of `source`, if it has one. */
function valuesEndpoint(
  source: DataSource,
  column: string,
): string | undefined {
  const datasource = datasourceOf(source);
  if (!datasource || !column) return undefined;
  const [id, type] = datasource.split('__');
  const version = source.semanticSelectionVersion;
  const query = version
    ? `?semantic_selection_version=${encodeURIComponent(version)}`
    : '';
  return `/api/v1/datasource/${type}/${id}/column/${encodeURIComponent(column)}/values/${query}`;
}

interface FetchedOptions {
  values: string[];
  /** How to show an option where that differs from its value: a time
   * column's epoch milliseconds as dates. */
  labels?: Record<string, string>;
  // A versioned semantic view answers an outdated selection version with no
  // options rather than an error.
  unavailable?: boolean;
}

/**
 * A dataset filter's options. On a canvas they come from the placement data
 * route, which runs the filter's own query through the chart data pipeline,
 * as a dashboard select filter's options do: a viewer needs the dataset, not
 * the column values permission. A semantic view, or a filter outside a
 * canvas, reads the column values endpoint.
 */
async function fetchOptions({
  source,
  column,
  canvasId,
  nodeId,
  draftToken,
  versionUuid,
}: {
  source: DataSource;
  column: string;
  canvasId?: number;
  nodeId: string;
  draftToken?: string;
  versionUuid?: string;
}): Promise<FetchedOptions | undefined> {
  if (canvasId && source.datasetId) {
    // Raw, so a time column's options keep the milliseconds the filter has to
    // match on; only their labels read as dates.
    const { rows, coltypes } = await fetchPlacementData({
      canvasId,
      placementId: nodeId,
      draftToken,
      versionUuid,
      filters: [],
      raw: true,
    });
    const values = rows
      .map(row => row[column])
      .filter(value => value !== null && value !== undefined);
    return {
      values: values.map(String),
      ...(coltypes?.[column] === GenericDataType.Temporal
        ? {
            labels: Object.fromEntries(
              values.map(value => [
                String(value),
                String(formatTemporal(value)),
              ]),
            ),
          }
        : {}),
    };
  }
  const endpoint = valuesEndpoint(source, column);
  if (!endpoint) return undefined;
  const { json } = await SupersetClient.get({ endpoint });
  return {
    values: strings(json?.result).filter(value => value !== 'null'),
    unavailable: json?.suggestions_status === 'unavailable_versioned_view',
  };
}

function FilterSelect({
  source,
  column,
  props,
  refreshKey,
  setFilterValue,
  canvasId,
  nodeId,
  title,
}: CanvasRendererProps & { source: DataSource; column: string }) {
  const draftToken = useContext(CanvasDraftContext);
  const versionUuid = useContext(CanvasVersionContext);
  const log = useCanvasLogger(canvasId, {
    isDraft: Boolean(draftToken),
    versionUuid,
  });
  const staticOptions = strings(props?.options);
  const optionsKey = JSON.stringify([
    staticOptions,
    draftToken ?? null,
    versionUuid ?? null,
  ]);
  const [fetched, setFetched] = useState<FetchedOptions & { key: string }>({
    key: optionsKey,
    values: [],
  });
  const [selected, setSelected] = useState(() =>
    strings(props?.defaultSelection),
  );

  useEffect(() => {
    setFetched(previous =>
      previous.key === optionsKey ? previous : { key: optionsKey, values: [] },
    );
    if (staticOptions.length || !datasourceOf(source) || !column) {
      return undefined;
    }
    let cancelled = false;
    fetchOptions({
      source,
      column,
      canvasId,
      nodeId,
      draftToken,
      versionUuid,
    })
      .then(options => {
        if (!cancelled && options) {
          setFetched({ key: optionsKey, ...options });
        }
      })
      .catch(async response => {
        if (cancelled) return;
        setFetched({ key: optionsKey, values: [] });
        // Worth reporting even though nothing is thrown: the filter renders
        // as an empty dropdown, so the failure is invisible to the user as
        // well as to us, and shows up later as "the data looks wrong".
        const error = await getClientErrorObject(response);
        log(LOG_ACTIONS_CANVAS_ERROR, {
          scope: 'filter_values',
          placement_id: nodeId,
          status: error.status,
          error_type: error.errors?.[0]?.error_type,
          has_err: true,
        });
      });
    return () => {
      cancelled = true;
    };
    // Keep options during a refresh, but cancel any older pending request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [optionsKey, refreshKey]);

  const publishValue = useFilterPublisher(nodeId, setFilterValue, () =>
    setSelected([]),
  );
  const exclude = props?.exclude === true;
  const multiple = props?.multiple !== false;
  const current = fetched.key === optionsKey ? fetched : undefined;
  const publish = (values: string[]) => {
    const value: SelectFilterValue | null = values.length
      ? { ...source, column, values, ...(exclude ? { exclude } : {}) }
      : null;
    publishValue(value);
  };

  const unavailable = Boolean(current?.unavailable);
  // A single-value filter that held several before it became one keeps only
  // the first, shown and published alike.
  const chosen = multiple ? selected : selected.slice(0, 1);

  // The keyed component owns one binding's selection. Always publish its
  // initial value, including an empty default that clears a parent's old value.
  // Draft transitions and refreshes preserve this component and its selection.
  // Values picked under an outdated selection version would fail every query
  // in scope, so none are applied until the filter is rebound.
  useEffect(() => {
    publish(unavailable ? [] : chosen);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected, unavailable, exclude, multiple]);

  const options = useMemo(
    () =>
      (staticOptions.length
        ? staticOptions
        : fetched.key === optionsKey
          ? fetched.values
          : []
      ).map(value => ({
        label: current?.labels?.[value] ?? value,
        value,
      })),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [fetched, optionsKey],
  );

  const name = filterLabel(title, column);
  const label = exclude ? t('%s (excluded)', name) : name;
  return (
    <FilterField label={label}>
      <SelectFrame>
        <Select
          ariaLabel={label}
          mode={multiple ? 'multiple' : undefined}
          // Collapsed like the horizontal filter bar, so the control's height
          // is independent of the selection and the title stays in view.
          oneLine
          allowClear
          disabled={unavailable}
          placeholder={t('All')}
          options={options}
          value={
            unavailable
              ? multiple
                ? []
                : undefined
              : multiple
                ? chosen
                : chosen[0]
          }
          onChange={value => {
            const values = Array.isArray(value)
              ? strings(value)
              : value === undefined || value === null
                ? []
                : [String(value)];
            setSelected(values);
          }}
        />
      </SelectFrame>
      {unavailable && (
        <Typography.Text type="warning">
          {t(
            "This filter's semantic view changed; an editor has to update the filter.",
          )}
        </Typography.Text>
      )}
    </FilterField>
  );
}

/**
 * A multi-select over one dataset column or semantic view dimension. Its
 * value reaches the widgets in its scope as `{datasetId, column, values}`
 * (`semanticViewId` for a semantic view), or clears when nothing is selected.
 */
export default function FilterSelectRenderer(widget: CanvasRendererProps) {
  const source = filterSourceOf(widget.props);
  const column =
    typeof widget.props?.column === 'string' ? widget.props.column : '';
  const sourceKey = JSON.stringify([
    widget.canvasId,
    widget.nodeId,
    source,
    column,
  ]);
  return (
    <FilterSelect key={sourceKey} {...widget} source={source} column={column} />
  );
}
