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
import { SyntheticEvent } from 'react';
import domToImage from 'dom-to-image-more';
// Type-only import: erased at build time, so html2canvas still reaches the core
// bundle only through the dynamic import inside the Safari branch below.
import type { Options as Html2CanvasOptions } from 'html2canvas';
import { kebabCase } from 'lodash-es';
import { t } from '@apache-superset/core/translation';
import { SupersetTheme } from '@apache-superset/core/theme';
import type { AgGridContainerElement } from '@superset-ui/core/components';
import { isSafari } from 'src/utils/common';
import { forceLoadAllCharts, restoreVirtualization } from './downloadUtils';

const IMAGE_DOWNLOAD_QUALITY = 0.95;
const PNG_SCALE = 2; // Higher quality for PNG

/**
 * Filter out CSS variables (--*) during style inlining to prevent memory explosion
 * on large DOMs (e.g. Pivot Tables with Ant Design v6 theme variables).
 * dom-to-image-more invokes filterStyles with (sourceElement, propertyName) or (propertyName).
 */
export const filterCssVariables = (
  targetOrProp: Element | string,
  maybeProp?: string,
) => {
  const propName =
    typeof targetOrProp === 'string'
      ? targetOrProp
      : typeof maybeProp === 'string'
        ? maybeProp
        : '';
  return !propName.startsWith('--');
};
// ECharts canvas charts (e.g. sunburst) bake their pixel detail into the on-screen backing
// store (CSS size × devicePixelRatio). Copying that 1:1 and then letting the PNG path upscale
// it via transform: scale(PNG_SCALE) only stretches the bitmap, producing a blurry export. To
// keep the export crisp, these charts are re-rendered at this pixel ratio at capture time; it is
// tied to PNG_SCALE so the re-render matches the scaled output box.
const EXPORT_CANVAS_PIXEL_RATIO = PNG_SCALE;
// The div passed to ECharts `init()` carries this class (source of truth:
// plugins/plugin-chart-echarts/src/components/Echart.tsx `ECHARTS_HOST_CLASS`). It lets the
// exporter recover the live ECharts instance for a canvas via `getInstanceByDom`.
const ECHARTS_HOST_CLASS = 'echarts-host';
const IMAGE_DOWNLOAD_FAILED_MESSAGE = t(
  'Image download failed, please refresh and try again.',
);
export type BackgroundType = 'transparent' | 'solid';
const TRANSPARENT_RGBA = 'transparent';
const POLL_INTERVAL_MS = 100;

// Resolved lazily via a dynamic import so echarts stays out of the core bundle.
type EChartsGetInstanceByDom = typeof import('echarts/core').getInstanceByDom;

// Tracks original cell styles to restore after capture
type CellFixup = { el: HTMLElement; minHeight: string; overflow: string };

/**
 * generate a consistent file stem from a description and date
 *
 * @param description title or description of content of file
 * @param date date when file was generated
 */
const generateFileStem = (description: string, date = new Date()) =>
  `${kebabCase(description)}-${date.toISOString().replace(/[: ]/g, '-')}`;

const triggerDownload = (
  dataUrl: string,
  description: string,
  isPng: boolean,
  filename?: string,
) => {
  const link = document.createElement('a');
  link.download = `${filename || generateFileStem(description)}.${isPng ? 'png' : 'jpg'}`;
  link.href = dataUrl;
  link.click();
};

const CRITICAL_STYLE_PROPERTIES = new Set([
  'display',
  'position',
  'width',
  'height',
  'max-width',
  'max-height',
  'margin',
  'padding',
  'top',
  'right',
  'bottom',
  'left',
  'font',
  'font-family',
  'font-size',
  'font-weight',
  'font-style',
  'line-height',
  'letter-spacing',
  'word-spacing',
  'text-align',
  'text-decoration',
  'color',
  'background-color',
  'border',
  'border-width',
  'border-style',
  'border-color',
  'opacity',
  'visibility',
  'overflow',
  'z-index',
  'transform',
  'flex',
  'flex-direction',
  'justify-content',
  'align-items',
  'grid',
  'grid-template',
  'grid-area',
  'table-layout',
  'vertical-align',
  'text-align',
  'box-sizing',
  'min-height',
  'min-width',
]);

const styleCache = new WeakMap<Element, CSSStyleDeclaration>();

const copyAllComputedStyles = (
  original: Element,
  clone: Element,
  theme?: SupersetTheme,
) => {
  const queue: Array<[Element, Element]> = [[original, clone]];
  const processed = new WeakSet<Element>();

  while (queue.length) {
    const [origNode, cloneNode] = queue.shift()!;
    if (processed.has(origNode)) continue;
    processed.add(origNode);

    let computed = styleCache.get(origNode);
    if (!computed) {
      computed = window.getComputedStyle(origNode);
      styleCache.set(origNode, computed);
    }

    // eslint-disable-next-line unicorn/prefer-spread
    for (const property of CRITICAL_STYLE_PROPERTIES) {
      const value = computed.getPropertyValue(property);
      if (value && value !== 'initial' && value !== 'inherit') {
        (cloneNode as HTMLElement).style.setProperty(
          property,
          value,
          computed.getPropertyPriority(property),
        );
      }
    }

    if (origNode.textContent?.trim()) {
      const { color } = computed;
      if (!color || color === 'transparent' || color === TRANSPARENT_RGBA) {
        (cloneNode as HTMLElement).style.color =
          theme?.colorTextBase || 'black';
      }
      (cloneNode as HTMLElement).style.visibility = 'visible';
      if (computed.display === 'none') {
        (cloneNode as HTMLElement).style.display = 'block';
      }
    }

    for (let i = 0; i < origNode.children.length; i += 1) {
      queue.push([origNode.children[i], cloneNode.children[i]]);
    }
  }
};

// True when the element clips its content on at least one axis. `copyAllComputedStyles`
// writes the computed `overflow` inline on the whole tree, so `[style*="overflow"]` below
// matches nearly every node; only the ones that actually clip should have their overflow
// rewritten. Both the shorthand and the longhands are read because engines disagree on
// which of them a computed style resolves: browsers resolve the longhands, jsdom only
// echoes back whichever form was specified.
const clipsOverflow = (element: HTMLElement) => {
  const computed = window.getComputedStyle(element);
  return /auto|scroll|hidden|clip/.test(
    `${computed.overflow} ${computed.overflowX} ${computed.overflowY}`,
  );
};

const processCloneForVisibility = (
  clone: HTMLElement,
  clipHorizontalOverflow = false,
) => {
  const cloneStyle = clone.style;
  cloneStyle.height = 'auto';
  cloneStyle.maxHeight = 'none';

  const scrollableSelectors = [
    '[style*="overflow"]',
    '.scrollable',
    '.table-responsive',
    '.ant-table-body',
    '.table-container',
    '.ant-table-container',
    '.table-wrapper',
    '.ant-table-tbody',
    'tbody',
    '.table-body',
    '.virtual-table',
    '.react-window',
    '.react-virtualized',
  ];

  scrollableSelectors.forEach(selector => {
    clone.querySelectorAll(selector).forEach(el => {
      const element = el as HTMLElement;
      element.style.height = 'auto';
      element.style.maxHeight = 'none';
      if (!clipsOverflow(element)) return;
      if (clipHorizontalOverflow) {
        // The vertical axis stays unclipped so the whole chart paints while the
        // grid reflows around its now auto-height slot. The horizontal axis keeps
        // its clip: the clone preserves every element's on-screen pixel width, so
        // a table that scrolls sideways would otherwise paint its off-slot columns
        // across the charts sitting next to it in the same dashboard row.
        // `clip` rather than `hidden`, because `hidden` paired with `visible` is
        // not a legal computed combination: the engine promotes the `visible` axis
        // to `auto` and clips that one too. `clip` paired with `visible` clips a
        // single axis and leaves the element a non-scroll-container, so nothing
        // but the sideways bleed changes.
        element.style.overflowX = 'clip';
        element.style.overflowY = 'visible';
      } else {
        element.style.overflow = 'visible';
      }
    });
  });

  clone
    .querySelectorAll('table, .ant-table, .table-container, .data-table')
    .forEach(table => {
      const el = table as HTMLElement;
      el.style.margin = '0 auto';
      el.style.display = 'table';
      el.style.width = '100%';
      el.style.tableLayout = 'auto';
    });

  clone
    .querySelectorAll('tr, .ant-table-row, .table-row, .data-row')
    .forEach(row => {
      const el = row as HTMLElement;
      el.style.display = 'table-row';
      el.style.visibility = 'visible';
      el.style.height = 'auto';
    });

  clone
    .querySelectorAll('td, th, .ant-table-cell, .table-cell')
    .forEach(cell => {
      const el = cell as HTMLElement;
      el.style.display = 'table-cell';
      el.style.visibility = 'visible';
    });

  clone.querySelectorAll('*').forEach(el => {
    const element = el as HTMLElement;
    if (element.textContent?.trim()) {
      const computed = window.getComputedStyle(element);
      if (computed.color === 'transparent') {
        element.style.color = 'black';
      }
      element.style.visibility = 'visible';
      if (computed.display === 'none') {
        element.style.display = 'block';
      }
    }
  });

  clone
    .querySelectorAll('[data-virtualized], .virtualized, .lazy-load')
    .forEach(el => {
      const element = el as HTMLElement;
      element.style.height = 'auto';
      element.style.maxHeight = 'none';
    });
};

const preserveCanvasContent = (
  original: Element,
  clone: Element,
  getInstanceByDom?: EChartsGetInstanceByDom,
) => {
  const originalCanvases = original.querySelectorAll('canvas');
  const clonedCanvases = clone.querySelectorAll('canvas');
  // `renderToCanvas` flattens all of an ECharts instance's zrender layers into a single canvas,
  // so once a host is re-rendered its other <canvas> layers (e.g. a hover layer) are skipped;
  // if the re-render throws, the host is marked 'failed' so each layer falls back to a 1:1 copy.
  const hostRenderState = new Map<Element, 'rendered' | 'failed'>();

  originalCanvases.forEach((originalCanvas, i) => {
    const clonedCanvas = clonedCanvases[i] as HTMLCanvasElement | undefined;
    if (!clonedCanvas) return;
    const ctx = clonedCanvas.getContext('2d');
    if (!ctx) return;

    // For ECharts (canvas renderer) charts such as sunburst, re-render the chart at a higher
    // pixel ratio instead of copying the on-screen bitmap, so the PNG path upscales a matching
    // high-resolution source rather than stretching a low-resolution one. `getInstanceByDom` is
    // only supplied on the PNG path, so JPEG (and non-ECharts canvases) keep the 1:1 copy below.
    const host = originalCanvas.closest(`.${ECHARTS_HOST_CLASS}`);
    const hostState = host ? hostRenderState.get(host) : undefined;
    // Sibling layer of a host already re-rendered: the flattened render covers it.
    if (hostState === 'rendered') return;
    const instance =
      host && hostState !== 'failed'
        ? getInstanceByDom?.(host as HTMLElement)
        : undefined;
    if (host && instance) {
      try {
        // No `backgroundColor` is passed, so renderToCanvas inherits the chart's own configured
        // background (transparent when unset) — matching the on-screen canvas. The overall export
        // background is applied separately via the dom-to-image `bgcolor` option.
        const hiResCanvas = instance.renderToCanvas({
          pixelRatio: EXPORT_CANVAS_PIXEL_RATIO,
        });
        clonedCanvas.width = hiResCanvas.width;
        clonedCanvas.height = hiResCanvas.height;
        ctx.drawImage(hiResCanvas, 0, 0);
        hostRenderState.set(host, 'rendered');
        return;
      } catch {
        // A valid but unhealthy instance (mid-dispose, errored chart) can throw. Mark the host
        // 'failed' and fall back to the on-screen 1:1 copy below so a single bad chart can never
        // abort the whole export (e.g. a 20-chart dashboard capture).
        hostRenderState.set(host, 'failed');
      }
    }

    // Non-ECharts canvases (deck.gl/WebGL and friends), and the fallback when a re-render is
    // unavailable or threw: preserve the on-screen bitmap as-is.
    clonedCanvas.width = originalCanvas.width;
    clonedCanvas.height = originalCanvas.height;
    ctx.drawImage(originalCanvas, 0, 0);
  });
};

export const createEnhancedClone = (
  originalElement: Element,
  theme?: SupersetTheme,
  getInstanceByDom?: EChartsGetInstanceByDom,
  clipHorizontalOverflow = false,
): { clone: HTMLElement; cleanup: () => void } => {
  const clone = originalElement.cloneNode(true) as HTMLElement;
  copyAllComputedStyles(originalElement, clone, theme);
  preserveCanvasContent(originalElement, clone, getInstanceByDom);

  const tempContainer = document.createElement('div');
  tempContainer.style.cssText = `
    position: absolute;
    left: -20000px;
    top: -20000px;
    visibility: hidden;
    pointer-events: none;
    z-index: -1000;
  `;
  tempContainer.appendChild(clone);
  document.body.appendChild(tempContainer);

  processCloneForVisibility(clone, clipHorizontalOverflow);

  const cleanup = () => {
    if (tempContainer.parentElement) {
      tempContainer.parentElement.removeChild(tempContainer);
    }
  };

  return { clone, cleanup };
};

export type ImageFormat = 'jpeg' | 'png';

export interface DownloadImageOptions {
  format?: ImageFormat;
  backgroundType?: BackgroundType;
  // Used as-is (extension appended) instead of the generated name-and-date stem.
  filename?: string;
}

export interface ElementImageOptions {
  format?: ImageFormat;
  /** The picture's background; left transparent when unset. */
  bgcolor?: string;
  theme?: SupersetTheme;
  /** Keeps a node, and what it holds, in the picture. */
  filter?: (node: Element) => boolean;
  /**
   * Lets clipped content grow downwards but not sideways, so a dashboard's
   * wide table doesn't paint over the charts beside it.
   */
  clipHorizontalOverflow?: boolean;
}

/**
 * Draws an element as an image data URL: canvases kept, content that is
 * clipped or scrolled on screen laid out in full. Safari draws with
 * html2canvas, as WebKit doesn't reliably paint the SVG `foreignObject` that
 * dom-to-image-more draws through.
 */
export async function elementToDataUrl(
  element: Element,
  {
    format = 'jpeg',
    bgcolor,
    theme,
    filter = () => true,
    clipHorizontalOverflow = false,
  }: ElementImageOptions = {},
): Promise<string> {
  const isPng = format === 'png';
  const scale = isPng ? PNG_SCALE : 1;

  // Only the PNG path upscales the layout (transform: scale(PNG_SCALE)), so only there does a
  // higher-resolution canvas help; JPEG keeps the throw-free 1:1 copy. Re-render ECharts
  // (canvas renderer) charts, e.g. sunburst, at a higher pixel ratio so the upscale samples a
  // matching source instead of stretching the on-screen bitmap. echarts is pulled in lazily —
  // only when a chart is actually present — so it stays out of the core bundle; if the import
  // fails the canvases fall back to a 1:1 copy.
  let getInstanceByDom: EChartsGetInstanceByDom | undefined;
  if (isPng && element.querySelector(`.${ECHARTS_HOST_CLASS}`)) {
    try {
      ({ getInstanceByDom } = await import('echarts/core'));
    } catch {
      // echarts not available in this context; canvases keep their on-screen resolution.
    }
  }

  if (isSafari()) {
    const { default: html2canvas } = await import('html2canvas');
    const captureOptions: Partial<Html2CanvasOptions> = {
      backgroundColor: bgcolor === TRANSPARENT_RGBA ? null : (bgcolor ?? null),
      height: (element as HTMLElement).scrollHeight,
      width: (element as HTMLElement).scrollWidth,
      scale,
      // A cross-origin image on a server that sends no CORS headers cannot be drawn
      // into an exportable canvas at all: html2canvas skips it when tainting is
      // disallowed, and `allowTaint: true` would let it through but taint the canvas,
      // making `toDataURL()` throw so the entire download fails instead of one image
      // being left out. Keeping tainting off trades a missing image for an otherwise
      // complete export, which is also what the dom-to-image path did.
      useCORS: true,
      logging: false,
      ignoreElements: node => !filter(node),
      onclone: (_document, clone) => {
        processCloneForVisibility(clone, clipHorizontalOverflow);
        preserveCanvasContent(element, clone, getInstanceByDom);
        // `processCloneForVisibility` sets height/overflow to `auto` on the clone, so
        // content clipped on screen (long tables, virtualized lists) extends past the
        // source element's measurements. html2canvas reads width/height only after this
        // callback returns, so widening them here captures the expanded content instead
        // of cropping it to what was visible. `Math.max` keeps the on-screen size as a
        // floor, so a clone that cannot be measured is never captured smaller than before.
        captureOptions.width = Math.max(
          captureOptions.width ?? 0,
          clone.scrollWidth,
        );
        captureOptions.height = Math.max(
          captureOptions.height ?? 0,
          clone.scrollHeight,
        );
      },
    };
    const canvas = await html2canvas(element as HTMLElement, captureOptions);
    return canvas.toDataURL(
      isPng ? 'image/png' : 'image/jpeg',
      IMAGE_DOWNLOAD_QUALITY,
    );
  }

  const { clone, cleanup } = createEnhancedClone(
    element,
    theme,
    getInstanceByDom,
    clipHorizontalOverflow,
  );
  try {
    const imageOptions = {
      bgcolor,
      filter,
      filterStyles: filterCssVariables,
      quality: IMAGE_DOWNLOAD_QUALITY,
      height: clone.scrollHeight * scale,
      width: clone.scrollWidth * scale,
      cacheBust: true,
      ...(isPng && {
        style: {
          transform: `scale(${PNG_SCALE})`,
          transformOrigin: 'top left',
          width: `${clone.scrollWidth}px`,
          height: `${clone.scrollHeight}px`,
        },
      }),
    };
    return isPng
      ? await domToImage.toPng(clone, imageOptions)
      : await domToImage.toJpeg(clone, imageOptions);
  } finally {
    cleanup();
  }
}

// Polls until scrollHeight is stable for minStablePolls consecutive intervals or maxMs elapses.
// ag-grid has no "layout settled" event, so polling is the recommended workaround.
export const waitForStableScrollHeight = (
  el: HTMLElement,
  maxMs = 5000,
  minStablePolls = 2,
): Promise<void> =>
  new Promise<void>(resolve => {
    const deadline = Date.now() + maxMs;
    let lastHeight = el.scrollHeight;
    let stableCount = 0;

    const poll = () => {
      if (Date.now() >= deadline) {
        resolve();
        return;
      }
      try {
        const h = el.scrollHeight;
        if (h === lastHeight) {
          stableCount += 1;
          if (stableCount >= minStablePolls) {
            resolve();
            return;
          }
        } else {
          stableCount = 0;
          lastHeight = h;
        }
      } catch {
        resolve(); // element removed from DOM
        return;
      }
      setTimeout(poll, POLL_INTERVAL_MS);
    };

    setTimeout(poll, POLL_INTERVAL_MS);
  });

export default function downloadAsImageOptimized(
  selector: string,
  description: string,
  isExactSelector = false,
  theme?: SupersetTheme,
  options: DownloadImageOptions = {},
  // Both bound via `useToasts()`/`bindActionCreators`, not the raw action
  // creators from `actions.ts`: this module has no dispatch of its own, so an
  // unbound creator would only build a Redux action object and never render
  // a toast.
  addWarningToast?: (message: string) => void,
  addInfoToast?: (message: string) => void,
) {
  const { format = 'jpeg', backgroundType = 'solid', filename } = options;

  return async (event: SyntheticEvent) => {
    const elementToPrint = isExactSelector
      ? document.querySelector(selector)
      : event.currentTarget.closest(selector);

    if (!elementToPrint) {
      addWarningToast?.(IMAGE_DOWNLOAD_FAILED_MESSAGE);
      return;
    }

    // Force any virtualized (unmounted) charts to render before capturing, so
    // off-screen rows are not exported as loading spinners. Must be restored on
    // every exit path below.
    const didForceLoad = await forceLoadAllCharts(
      elementToPrint,
      undefined,
      addWarningToast,
      addInfoToast,
    );

    const filter = (node: Element) =>
      typeof node.className === 'string'
        ? !node.className.includes('mapboxgl-control-container') &&
          !node.className.includes('header-controls')
        : true;

    const isPng = format === 'png';
    const scale = isPng ? PNG_SCALE : 1;
    const bgcolor =
      isPng && backgroundType === 'transparent'
        ? 'transparent'
        : theme?.colorBgContainer;

    // Only apply ag-grid path for single-chart captures.
    // Skip entirely for dashboard-level exports (selector targets the .dashboard root).
    const isDashboardCapture = (
      elementToPrint as HTMLElement
    ).classList.contains('dashboard');
    const agContainers = isDashboardCapture
      ? []
      : elementToPrint.querySelectorAll('[data-themed-ag-grid]');
    const agContainer =
      agContainers.length === 1
        ? (agContainers[0] as AgGridContainerElement)
        : null;
    const agRootWrapper = agContainer
      ? (agContainer.querySelector('.ag-root-wrapper') as HTMLElement | null)
      : null;

    if (agContainer && agRootWrapper) {
      const api = agContainer._agGridApi;
      const isFirstDataRendered = agContainer._agGridFirstDataRendered === true;

      if (!isFirstDataRendered) {
        addWarningToast?.(
          t('The chart is still loading. Please wait a moment and try again.'),
        );
        // This early return skips the capture, so restore virtualization here;
        // otherwise it would stay forced-on for the rest of the session.
        if (didForceLoad) {
          restoreVirtualization();
        }
        return;
      }

      // Capture resolved pixel widths before print layout can re-trigger sizeColumnsToFit.
      // sizeColumnsToFit() sets flex (not pixel widths), so after print layout expands the
      // container it recalculates column widths wider. We restore with flex: null to force
      // pixel widths when calling applyColumnState after the layout switch.
      const savedColumnState = api?.getColumnState?.();
      const visibleColumnState =
        savedColumnState?.filter(col => !col.hide) ?? [];
      const originalWidth =
        visibleColumnState.reduce((sum, col) => sum + (col.width ?? 0), 0) ||
        agRootWrapper.offsetWidth;

      // Chrome SVG foreignObject bug: % min-height resolves against canvas height,
      // causing cells to expand to full image height and overlap adjacent rows.
      const cellFixups: CellFixup[] = [];

      try {
        await document.fonts.ready;

        if (api) {
          api.setGridOption('domLayout', 'print');

          // Wait for ResizeObserver + any triggered sizeColumnsToFit() to settle,
          // then restore column widths before measurement.
          await new Promise<void>(resolve =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          );

          if (visibleColumnState.length > 0) {
            api.applyColumnState?.({
              state: visibleColumnState.map(col => ({
                colId: col.colId,
                width: col.width,
                flex: null,
              })),
              applyOrder: false,
            });
          }

          // Rows never scrolled into view have stale cached heights; remeasure all.
          api.resetRowHeights?.();

          // 5 polls × POLL_INTERVAL_MS = 500 ms; autoHeight rows batch-measure slowly.
          await waitForStableScrollHeight(agRootWrapper, 5000, 5);
        }

        agRootWrapper.querySelectorAll('.ag-cell').forEach(cell => {
          const el = cell as HTMLElement;
          const rowHeight =
            (el.parentElement as HTMLElement)?.offsetHeight ?? 0;
          // scrollHeight catches any cells where resetRowHeights lagged behind.
          const minH = Math.max(rowHeight, el.scrollHeight);
          cellFixups.push({
            el,
            minHeight: el.style.minHeight,
            overflow: el.style.overflow,
          });
          el.style.minHeight = minH > 0 ? `${minH}px` : '0px';
          el.style.overflow = 'hidden';
        });

        const imageHeight = agRootWrapper.scrollHeight;

        const agImageOptions = {
          bgcolor,
          filter,
          filterStyles: filterCssVariables,
          quality: IMAGE_DOWNLOAD_QUALITY,
          height: imageHeight * scale,
          width: originalWidth * scale,
          cacheBust: true,
          ...(isPng && {
            style: {
              transform: `scale(${PNG_SCALE})`,
              transformOrigin: 'top left',
              width: `${originalWidth}px`,
              height: `${imageHeight}px`,
            },
          }),
        };

        let dataUrl: string;
        if (isSafari()) {
          // `dom-to-image-more` relies on SVG <foreignObject>, which WebKit does
          // not reliably paint. Keep the ag-grid preparation above, then use a
          // DOM painter for the actual Safari capture.
          const { default: html2canvas } = await import('html2canvas');
          const canvas = await html2canvas(agRootWrapper, {
            backgroundColor:
              bgcolor === TRANSPARENT_RGBA ? null : (bgcolor ?? null),
            height: imageHeight,
            width: originalWidth,
            scale,
            useCORS: true,
            logging: false,
            ignoreElements: element => !filter(element),
            onclone: (_document, clone) => {
              preserveCanvasContent(agRootWrapper, clone);
            },
          });
          dataUrl = canvas.toDataURL(
            isPng ? 'image/png' : 'image/jpeg',
            IMAGE_DOWNLOAD_QUALITY,
          );
        } else {
          dataUrl = isPng
            ? await domToImage.toPng(agRootWrapper, agImageOptions)
            : await domToImage.toJpeg(agRootWrapper, agImageOptions);
        }

        triggerDownload(dataUrl, description, isPng, filename);
      } catch (error) {
        console.error('Creating image failed', error);
        addWarningToast?.(IMAGE_DOWNLOAD_FAILED_MESSAGE);
      } finally {
        cellFixups.forEach(({ el, minHeight, overflow }) => {
          el.style.minHeight = minHeight;
          el.style.overflow = overflow;
        });
        if (api) {
          api.setGridOption('domLayout', 'normal');
          if (savedColumnState) {
            api.applyColumnState?.({
              state: savedColumnState,
              applyOrder: false,
            });
          }
        }
        if (didForceLoad) {
          restoreVirtualization();
        }
      }
      return;
    }

    // All other chart types: preserve canvas contents and expand clipped content.
    try {
      const dataUrl = await elementToDataUrl(elementToPrint, {
        format,
        bgcolor,
        theme,
        filter,
        clipHorizontalOverflow: isDashboardCapture,
      });
      triggerDownload(dataUrl, description, isPng, filename);
    } catch (error) {
      console.error('Creating image failed', error);
      addWarningToast?.(IMAGE_DOWNLOAD_FAILED_MESSAGE);
    } finally {
      if (didForceLoad) {
        restoreVirtualization();
      }
    }
  };
}
