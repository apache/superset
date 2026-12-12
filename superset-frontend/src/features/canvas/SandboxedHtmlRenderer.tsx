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

import { useContext, useLayoutEffect, useRef, useState } from 'react';
import { useTheme } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { ensureAppRoot } from 'src/utils/navigationUtils';
import { runtimeFilters } from './echarts/chartData';
import { useCanvasLogger } from './useCanvasLogger';
import {
  CanvasDraftContext,
  CanvasVersionContext,
  dataFilters,
} from './useWidgetRows';
import { protocol, serveBridge } from './widgetBridge';

export default function SandboxedHtmlRenderer(widget: CanvasRendererProps) {
  const { canvasId, nodeId, widgetId, props, refreshKey, setFilterValue } =
    widget;
  const draftToken = useContext(CanvasDraftContext);
  const versionUuid = useContext(CanvasVersionContext);
  const log = useCanvasLogger(canvasId, {
    isDraft: Boolean(draftToken),
    versionUuid,
  });
  const { colorText, colorBgContainer, colorPrimary } = useTheme();
  const frame = useRef<HTMLIFrameElement>(null);
  const channel = useRef<MessagePort>();
  const [height, resize] = useState<number>();
  const [link, offerLink] = useState<string>();
  const [failed, setFailed] = useState(false);
  const source = props?.source;
  const description =
    typeof props?.description === 'string'
      ? props.description
      : t('Sandboxed HTML');
  const emitsFilter =
    Array.isArray(props?.emits) && props.emits.includes('filter');
  const bindings = JSON.stringify(props?.bindings ?? {});
  const selection = JSON.stringify(runtimeFilters(dataFilters(widget)));
  const filters = useRef<ReturnType<typeof runtimeFilters>>([]);
  const publish = useRef(setFilterValue);

  useLayoutEffect(() => {
    publish.current = setFilterValue;
  }, [setFilterValue]);

  useLayoutEffect(() => {
    filters.current = JSON.parse(selection);
    channel.current?.postMessage({ type: 'filters', filters: filters.current });
  }, [selection]);

  useLayoutEffect(() => {
    const element = frame.current;
    if (!element || !widgetId || typeof source !== 'string') return undefined;
    setFailed(false);
    offerLink(undefined);
    resize(undefined);
    // WindowProxy survives navigation. A previous document must not be able
    // to claim the next session when a draft changes or a refresh lands.
    const sessionId = crypto.getRandomValues(new Uint32Array(4)).join('-');
    let timer: number;
    const onReady = (event: MessageEvent<unknown>) => {
      if (
        event.source !== element.contentWindow ||
        event.origin !== 'null' ||
        event.data !== `${protocol}/${sessionId}` ||
        event.ports.length !== 1
      )
        return;
      window.removeEventListener('message', onReady);
      window.clearTimeout(timer);
      const [port] = event.ports;
      channel.current = port;
      serveBridge(port, {
        canvasId,
        placementId: nodeId,
        widgetId,
        draftToken,
        versionUuid,
        log,
        bindings: new Set(Object.keys(JSON.parse(bindings))),
        emitsFilter,
        resize,
        offerLink,
        filters: () => filters.current,
        publish: value => publish.current(value),
      });
      port.postMessage({
        type: 'init',
        source,
        filters: filters.current,
        context: {
          locale: document.documentElement.lang || navigator.language,
          theme: { colorText, colorBgContainer, colorPrimary },
        },
      });
    };
    timer = window.setTimeout(() => {
      window.removeEventListener('message', onReady);
      setFailed(true);
    }, 15000);
    window.addEventListener('message', onReady);
    element.src = ensureAppRoot(
      `/api/v1/canvas/${canvasId}/sandbox?session=${sessionId}`,
    );
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('message', onReady);
      channel.current?.close();
      channel.current = undefined;
    };
  }, [
    canvasId,
    nodeId,
    widgetId,
    draftToken,
    versionUuid,
    log,
    source,
    bindings,
    emitsFilter,
    refreshKey,
    colorText,
    colorBgContainer,
    colorPrimary,
  ]);

  return (
    <div
      data-canvas-no-drag
      css={{ height: '100%', display: 'flex', flexDirection: 'column' }}
    >
      <small>{t('Sandboxed HTML')}</small>
      {link && <a href={ensureAppRoot(link)}>{t('Open %s', link)}</a>}
      {failed && (
        <span role="alert">{t('The sandboxed widget could not load.')}</span>
      )}
      <iframe
        ref={frame}
        title={description}
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
        css={{
          border: 0,
          width: '100%',
          height: height ?? '100%',
          minHeight: 0,
        }}
      />
    </div>
  );
}
