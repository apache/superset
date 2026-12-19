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
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { CSSProperties, ReactElement } from 'react';
import { t } from '@apache-superset/core/translation';
import { Typography } from '@superset-ui/core/components';
import { ErrorBoundary } from 'src/components/ErrorBoundary';
import { widgetLabel } from './widgetLabel';
import type {
  CanvasSnapshot,
  PrintItem,
  PrintLayout,
  PrintReadiness,
  PrintRow,
} from './types';
import { PRINT_CONTRACT_VERSION } from './types';
import PrintWidget from './PrintWidget';

interface CanvasPrintViewProps {
  snapshot: CanvasSnapshot;
  layout: PrintLayout;
}

function collectLeafIds(rows: PrintRow[]): string[] {
  return rows.flatMap(row =>
    row.items.flatMap(item =>
      item.sections
        ? item.sections.flatMap(section => collectLeafIds(section.rows))
        : [item.nodeId],
    ),
  );
}

function MissingNode({
  nodeId,
  onStatusChange,
}: {
  nodeId: string;
  onStatusChange: (nodeId: string, status: PrintReadiness) => void;
}) {
  useEffect(() => onStatusChange(nodeId, 'failed'), [nodeId, onStatusChange]);
  return (
    <div className="canvas-print-error" role="alert">
      Missing Canvas node: {nodeId}
    </div>
  );
}

function sectionTitle(
  item: PrintItem,
  index: number,
  label?: string,
): string | undefined {
  if (label) return label;
  if (item.type === 'tabs') return t('Tab %s', index + 1);
  return undefined;
}

function PrintLeaf({
  item,
  snapshot,
  onStatusChange,
}: {
  item: PrintItem;
  snapshot: CanvasSnapshot;
  onStatusChange: (id: string, status: PrintReadiness) => void;
}) {
  const node = snapshot.nodes[item.nodeId];
  const title = widgetLabel(node.type, node.props);
  const heading = useRef<HTMLHeadingElement>(null);
  const [titleHeight, setTitleHeight] = useState<number>();
  const fixed = item.height.policy === 'fixed';
  useLayoutEffect(() => {
    const element = heading.current;
    if (!fixed || !element) return undefined;
    const measure = () =>
      setTitleHeight(Math.ceil(element.getBoundingClientRect().height));
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [fixed, title, item.widthPx]);

  const height =
    item.height.policy === 'fixed' && title
      ? { policy: 'fixed' as const, px: item.height.px - (titleHeight ?? 0) }
      : item.height;
  const tooSmall = height.policy === 'fixed' && height.px <= 0;
  useLayoutEffect(() => {
    if (tooSmall) onStatusChange(node.id, 'failed');
  }, [tooSmall, node.id, onStatusChange]);

  return (
    <>
      {title && (
        <h2 className="canvas-print-title" ref={heading}>
          {title}
        </h2>
      )}
      {tooSmall ? (
        <div role="alert">
          {t('The chart title exceeds the available height.')}
        </div>
      ) : (
        (!fixed || !title || titleHeight !== undefined) && (
          <PrintWidget
            node={node}
            snapshot={snapshot}
            widthPx={item.widthPx}
            height={height}
            onStatusChange={onStatusChange}
          />
        )
      )}
    </>
  );
}

function PrintRows({
  rows,
  snapshot,
  layout,
  onStatusChange,
}: {
  rows: PrintRow[];
  snapshot: CanvasSnapshot;
  layout: PrintLayout;
  onStatusChange: (nodeId: string, status: PrintReadiness) => void;
}): ReactElement {
  return (
    <>
      {rows.map((row, rowIndex) => (
        <div
          className={`canvas-print-row ${
            row.items.some(item => item.type === 'ag-grid-table')
              ? 'canvas-print-row-with-table'
              : ''
          }`}
          data-print-row={rowIndex}
          key={`${rowIndex}-${row.items.map(item => item.nodeId).join('-')}`}
          style={{
            gridTemplateColumns: row.items
              .map(item => `${item.widthPx}px`)
              .join(' '),
            gap: layout.gapPx,
          }}
        >
          {row.items.map(item => {
            const node = snapshot.nodes[item.nodeId];
            const itemStyle = {
              width: item.widthPx,
              minWidth: 0,
              boxSizing: 'border-box' as const,
              ...(item.height.policy === 'fixed'
                ? { height: item.height.px }
                : {}),
            };

            if (!node) {
              return (
                <section
                  className="canvas-print-block"
                  data-print-node-id={item.nodeId}
                  key={item.nodeId}
                  style={itemStyle}
                >
                  <MissingNode
                    nodeId={item.nodeId}
                    onStatusChange={onStatusChange}
                  />
                </section>
              );
            }

            if (!item.sections) {
              return (
                <section
                  className={`canvas-print-block ${
                    item.type === 'ag-grid-table'
                      ? 'canvas-print-table-block'
                      : ''
                  }`}
                  data-print-node-id={item.nodeId}
                  key={item.nodeId}
                  style={itemStyle}
                >
                  <ErrorBoundary
                    showMessage={false}
                    onError={() => onStatusChange(node.id, 'failed')}
                  >
                    <PrintLeaf
                      item={item}
                      snapshot={snapshot}
                      onStatusChange={onStatusChange}
                    />
                  </ErrorBoundary>
                </section>
              );
            }

            const title = widgetLabel(node.type, node.props);
            return (
              <section
                className="canvas-print-block canvas-print-container"
                data-print-node-id={item.nodeId}
                key={item.nodeId}
                style={{
                  ...(node.style as CSSProperties | undefined),
                  ...itemStyle,
                  overflow: 'visible',
                }}
              >
                {title && <h2 className="canvas-print-title">{title}</h2>}
                {item.sections.map(section => {
                  const heading = sectionTitle(
                    item,
                    section.index,
                    section.label,
                  );
                  return (
                    <div className="canvas-print-section" key={section.nodeId}>
                      {heading && (
                        <h3 className="canvas-print-section-title">
                          {heading}
                        </h3>
                      )}
                      <PrintRows
                        rows={section.rows}
                        snapshot={snapshot}
                        layout={layout}
                        onStatusChange={onStatusChange}
                      />
                    </div>
                  );
                })}
              </section>
            );
          })}
        </div>
      ))}
    </>
  );
}

function printStyles(layout: PrintLayout): string {
  const { area } = layout;
  const { top, right, bottom, left } = area.marginsPx;
  return `
    @page {
      size: ${area.pageWidthPx}px ${area.pageHeightPx}px;
      margin: ${top}px ${right}px ${bottom}px ${left}px;
    }

    html, body {
      margin: 0;
      padding: 0;
    }

    .canvas-print-document {
      box-sizing: border-box;
      width: ${area.contentWidthPx}px;
      margin: 0 auto;
      padding: 0;
      overflow: visible;
      color: #1f1f1f;
      background: #fff;
    }

    .canvas-print-row {
      display: grid;
      align-items: start;
      margin-bottom: ${layout.gapPx}px;
      break-inside: avoid-page;
      page-break-inside: avoid;
    }

    .canvas-print-row:has(> .canvas-print-block:only-child) { display: block; }

    .canvas-print-row:last-child {
      margin-bottom: 0;
    }

    .canvas-print-row-with-table {
      break-inside: auto;
      page-break-inside: auto;
    }

    .canvas-print-row:has(.canvas-print-container),
    .canvas-print-row:has(.canvas-print-markdown),
    .canvas-print-container { break-inside: auto; page-break-inside: auto; }

    .canvas-print-block {
      min-width: 0;
      overflow: visible;
      break-inside: avoid-page;
      page-break-inside: avoid;
    }

    .canvas-print-block:has(.canvas-print-markdown),
    .canvas-print-block.canvas-print-container,
    .canvas-print-table-block {
      break-inside: auto;
      page-break-inside: auto;
    }

    .canvas-print-widget,
    .canvas-print-markdown,
    .canvas-print-table-wrap {
      width: 100%;
      min-width: 0;
      overflow: visible;
    }

    .canvas-print-title {
      margin: 0;
      padding-bottom: 8px;
      overflow-wrap: anywhere;
      font-size: 1.15em;
      break-after: avoid-page;
    }

    .canvas-print-section-title {
      margin: 8px 0;
      break-after: avoid-page;
    }

    .canvas-print-table {
      width: 100%;
      table-layout: fixed;
      border-collapse: collapse;
    }

    .canvas-print-table th,
    .canvas-print-table td {
      padding: 6px 8px;
      border: 1px solid #d9d9d9;
      text-align: left;
      vertical-align: top;
      overflow-wrap: anywhere;
    }

    .canvas-print-table th {
      overflow-wrap: break-word;
    }

    .canvas-print-table thead {
      display: table-header-group;
    }

    .canvas-print-table tr {
      break-inside: avoid-page;
      page-break-inside: avoid;
    }

    .canvas-print-error {
      color: #a8071a;
      border: 1px solid #ffccc7;
      padding: 8px;
    }

    .canvas-print-metric {
      font-size: 2em;
      font-weight: 600;
      line-height: 1.15;
      overflow-wrap: anywhere;
    }

  `;
}

export default function CanvasPrintView({
  snapshot,
  layout,
}: CanvasPrintViewProps): ReactElement {
  const leafIds = useMemo(() => collectLeafIds(layout.rows), [layout]);
  const [statuses, setStatuses] = useState<Record<string, PrintReadiness>>({});
  const [fontsReady, setFontsReady] = useState(false);
  const allReady = leafIds.every(id => statuses[id] === 'ready');
  const reportStatus = useCallback(
    (nodeId: string, status: PrintReadiness) => {
      setStatuses(previous =>
        previous[nodeId] === status
          ? previous
          : { ...previous, [nodeId]: status },
      );
    },
    [snapshot, layout],
  );

  useLayoutEffect(() => {
    setStatuses({});
    setFontsReady(false);
  }, [snapshot, layout]);

  useEffect(() => {
    if (!allReady) return undefined;
    let active = true;
    let firstFrame = 0;
    let secondFrame = 0;
    const settle = () => {
      if (!active) return;
      firstFrame = window.requestAnimationFrame(() => {
        secondFrame = window.requestAnimationFrame(() => {
          if (active) setFontsReady(true);
        });
      });
    };
    const fontPromise = document.fonts?.ready;
    if (fontPromise) {
      fontPromise.then(settle);
    } else {
      settle();
    }
    return () => {
      active = false;
      window.cancelAnimationFrame(firstFrame);
      window.cancelAnimationFrame(secondFrame);
    };
  }, [snapshot, layout, allReady]);

  const invalidContract =
    snapshot.version !== layout.version ||
    snapshot.version !== PRINT_CONTRACT_VERSION ||
    layout.version !== PRINT_CONTRACT_VERSION;
  const failed =
    invalidContract || leafIds.some(id => statuses[id] === 'failed');
  const status: PrintReadiness = failed
    ? 'failed'
    : fontsReady && allReady
      ? 'ready'
      : 'loading';

  return (
    <main
      className="canvas-print-document"
      data-print-status={status}
      data-print-contract-version={layout.version}
    >
      <style>{printStyles(layout)}</style>
      <div hidden data-print-diagnostics>
        {leafIds.map(id => (
          <span
            key={id}
            data-print-block-id={id}
            data-print-block-status={statuses[id] ?? 'loading'}
          />
        ))}
      </div>
      {invalidContract ? (
        <Typography.Text type="danger" role="alert">
          The Canvas print snapshot and layout use incompatible versions.
        </Typography.Text>
      ) : (
        <PrintRows
          rows={layout.rows}
          snapshot={snapshot}
          layout={layout}
          onStatusChange={reportStatus}
        />
      )}
    </main>
  );
}
