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
import { useLayoutEffect, useRef, useState } from "react";
import {
  css,
  styled,
  SupersetTheme,
  useTheme,
} from "@apache-superset/core/theme";
import { Badge, Tooltip } from "@superset-ui/core/components";
import ChangeTag from "./ChangeTag";
import { MARKS } from "./changeMarks";
import type { DraftChange } from "./types";

type Align = "left" | "center" | "right";

const ALIGNMENT = {
  left: "flex-start",
  center: "center",
  right: "flex-end",
} as const;

/** A title keeps about this many characters, in ems, before the tag gives way. */
export const MIN_TITLE_EMS = 4;

/** The least of a title worth keeping beside a dot -- a letter and "…". */
export const LEAST_TITLE_EMS = 2;

export type MarkerFit = "tag" | "dot" | "none";

/**
 * How the change marker fits beside the title, which always wins: the full
 * tag while the title keeps its readable minimum (or all of it, if shorter),
 * a dot while it keeps at least a letter and an ellipsis, else nothing.
 */
export const markerFit = ({
  rowWidth,
  titleWidth,
  tagWidth,
  dotWidth,
  gap,
  minTitleWidth,
  leastTitleWidth,
}: {
  rowWidth: number;
  titleWidth: number;
  tagWidth: number;
  dotWidth: number;
  gap: number;
  minTitleWidth: number;
  leastTitleWidth: number;
}): MarkerFit => {
  if (rowWidth >= Math.min(titleWidth, minTitleWidth) + gap + tagWidth) {
    return "tag";
  }
  if (rowWidth >= Math.min(titleWidth, leastTitleWidth) + gap + dotWidth) {
    return "dot";
  }
  return "none";
};

/**
 * The row the card's title sits in. The hover controls overlay its right end
 * on their own backdrop, so it keeps no room for them.
 */
const Row = styled.div<{ $align: Align }>`
  ${({ theme, $align }) => css`
    flex: none;
    display: flex;
    align-items: center;
    justify-content: ${ALIGNMENT[$align]};
    gap: ${theme.marginXS}px;
    min-width: 0;

    .ant-tag {
      flex: none;
      margin: 0;
    }
  `}
`;

const TitleText = styled.div`
  ${({ theme }) => css`
    flex: 0 1 auto;
    min-width: 0;
    overflow: hidden;
    color: ${theme.colorTextHeading};
    font-size: ${theme.fontSizeLG}px;
    font-weight: ${theme.fontWeightStrong};
    line-height: ${theme.lineHeightLG};
    text-overflow: ellipsis;
    white-space: nowrap;
  `}
`;

const Dot = styled.span`
  flex: none;
  display: inline-flex;
`;

/** The dot a collapsed tag leaves, in the kind's own colour. */
const DOT_COLOR: Record<DraftChange["kind"], (theme: SupersetTheme) => string> =
  {
    new: (theme) => theme.colorSuccess,
    edited: (theme) => theme.colorInfo,
    moved: (theme) => theme.colorWarning,
    // The theme has no purple token; the tag uses antd's preset of that name.
    resized: () => "purple",
    removed: (theme) => theme.colorError,
  };

/** A card's title, and the change tag beside it while a draft is open. */
export default function WidgetTitleRow({
  title,
  mark,
  align = "left",
}: {
  title: string;
  mark?: DraftChange["kind"];
  align?: Align;
}) {
  const theme = useTheme();
  const row = useRef<HTMLDivElement>(null);
  const text = useRef<HTMLDivElement>(null);
  const tag = useRef<HTMLSpanElement>(null);
  const tagWidth = useRef(0);
  const [fit, setFit] = useState<MarkerFit>("tag");
  const [cut, setCut] = useState(false);

  const measuredFor = useRef(mark);
  if (measuredFor.current !== mark) {
    measuredFor.current = mark;
    tagWidth.current = 0;
  }

  // Re-run once the marker has changed shape: a collapsed tag cannot be
  // measured, so its last full width is kept until the kind changes.
  useLayoutEffect(() => {
    const rowElement = row.current;
    if (!rowElement || !mark || mark === "removed") return undefined;
    const measure = () => {
      if (tag.current) tagWidth.current = tag.current.offsetWidth;
      const rowWidth = rowElement.clientWidth;
      // Not laid out yet: nothing to decide from.
      if (!rowWidth) return;
      setFit(
        markerFit({
          rowWidth,
          titleWidth: text.current?.scrollWidth ?? 0,
          tagWidth: tagWidth.current,
          dotWidth: theme.sizeUnit * 2,
          gap: theme.marginXS,
          minTitleWidth: theme.fontSizeLG * MIN_TITLE_EMS,
          leastTitleWidth: theme.fontSizeLG * LEAST_TITLE_EMS,
        }),
      );
    };
    measure();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(rowElement);
    return () => observer.disconnect();
  }, [mark, title, fit, theme.marginXS, theme.fontSizeLG, theme.sizeUnit]);

  return (
    <Row ref={row} $align={align} data-test="canvas-widget-title-row">
      <Tooltip title={cut ? title : undefined} placement="topLeft">
        <TitleText
          ref={text}
          data-test="canvas-widget-title"
          onMouseEnter={(event) =>
            setCut(
              event.currentTarget.scrollWidth > event.currentTarget.clientWidth,
            )
          }
        >
          {title}
        </TitleText>
      </Tooltip>
      {mark &&
        mark !== "removed" &&
        fit !== "none" &&
        (fit === "dot" ? (
          <Tooltip title={MARKS[mark].label()}>
            <Dot
              // A drawn dot, not an image file, named for what it marks.
              // eslint-disable-next-line jsx-a11y/prefer-tag-over-role
              role="img"
              aria-label={MARKS[mark].label()}
              className="canvas-widget-mark"
              data-test="canvas-widget-mark"
              data-collapsed="true"
            >
              <Badge color={DOT_COLOR[mark](theme)} />
            </Dot>
          </Tooltip>
        ) : (
          <span ref={tag} style={{ display: "inline-flex", flex: "none" }}>
            <ChangeTag
              kind={mark}
              className="canvas-widget-mark"
              data-test="canvas-widget-mark"
            />
          </span>
        ))}
    </Row>
  );
}
