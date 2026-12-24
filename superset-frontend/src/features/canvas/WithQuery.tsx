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
import { ReactNode, useContext, useEffect } from 'react';
import { css, styled } from '@apache-superset/core/theme';
import { WidgetMenu, WidgetQueryContext } from './WidgetMenu';

const Frame = styled.div`
  ${({ theme }) => css`
    /*
     * Deliberately not positioned, so the controls below anchor to the
     * widget's box rather than to this frame.
     *
     * The frame sits inside the canvas's scrolling content box, while the
     * drag and resize handles are siblings of that box. Anchoring the
     * controls here lines them up with the handles only as long as nothing
     * overflows: give a widget a scrollbar -- a wide chart, a long table --
     * and the frame's corner is no longer the widget's corner, so the two
     * drift apart. Worse, the controls scroll away with the content. An
     * absolutely positioned element whose containing block lies outside a
     * scroll container is neither clipped by it nor scrolled with it, so
     * leaving this static pins them where the handles are.
     */
    height: 100%;

    .canvas-widget-controls {
      position: absolute;
      top: 0;
      /*
       * Clear of the widget's right edge, always.
       *
       * Two things live there. While a plan is open it is the layout's
       * resize handle, which would otherwise sit under these controls or be
       * pushed out of the corner where it stops matching the other three.
       * And because these controls anchor to the widget's box rather than to
       * its content, the edge is also where a scrollbar appears -- so flush
       * against it puts the menu on top of the scrollbar on any widget whose
       * content scrolls, in a plan or not.
       *
       * One inset covers both: wider than the part of a resize handle inside
       * the box, and about a scrollbar's width on the platforms that give one
       * width. It also matches the grip's inset on the left.
       */
      right: ${theme.sizeUnit * 4}px;
      z-index: 1;
      opacity: 0;
    }

    &:hover .canvas-widget-controls,
    &:focus-within .canvas-widget-controls,
    .canvas-widget-controls.ant-dropdown-open {
      opacity: 1;
    }
  `}
`;

export interface WithQueryProps {
  /** The query that produced the widget's data, when the user may see it. */
  query?: string;
  language?: string;
  /**
   * The widget's source, `<id>__table` or `<id>__semantic_view`; a dataset's
   * query opens in SQL Lab.
   */
  datasource?: string;
  children: ReactNode;
}

/**
 * A data widget with "View query": the query its data came from, as the
 * server ran it for this user, current filters and row level security
 * included. On a canvas it goes in the menu the canvas draws for the widget,
 * beside what extensions add; on its own, in a menu of its own.
 */
export default function WithQuery({
  query,
  language,
  datasource,
  children,
}: WithQueryProps) {
  const report = useContext(WidgetQueryContext);
  useEffect(() => {
    if (!report) return undefined;
    report(query ? { query, language, datasource } : undefined);
    return () => report(undefined);
  }, [report, query, language, datasource]);
  if (report) return <Frame>{children}</Frame>;
  if (!query) return <>{children}</>;
  return (
    <Frame>
      {children}
      <WidgetMenu query={{ query, language, datasource }} />
    </Frame>
  );
}
