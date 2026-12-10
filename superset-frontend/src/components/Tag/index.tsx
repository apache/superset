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

import type { ReactNode } from 'react';
import { styled } from '@apache-superset/core/theme';
import { Link } from 'react-router-dom';
import type { TagType } from 'src/types/TagType';
import {
  Tag as AntdTag,
  type TagProps,
  type CheckableTagProps,
} from '@superset-ui/core/components/Tag';
import { Tooltip } from '@superset-ui/core/components/Tooltip';

const StyledTag = styled(AntdTag)`
  ${({ theme }) => `
  margin-top: ${theme.sizeUnit}px;
  margin-bottom: ${theme.sizeUnit}px;
  `};
`;

// A chip that shows a name lays out as flex, so only the name shrinks and the
// close icon stays visible. Chips with custom children keep the default layout.
const NameTag = styled(StyledTag)`
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  vertical-align: top;

  /* antd hides a closed chip with this class, which 'display' above ties. */
  &.ant-tag-hidden {
    display: none;
  }

  /* Draw the focus ring inside the box that clips the name. */
  a:focus-visible {
    outline-offset: -2px;
  }
`;

// Long names are shortened by CSS only when the chip runs out of room, so
// wide cells show full names; the tooltip always carries the full name.
// Not a span: antd widens the gap before the close icon after a sibling span.
const TagName = styled.bdi`
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
`;

const SupersetTag = ({
  name,
  id,
  index = undefined,
  onDelete = undefined,
  editable = false,
  onClick = undefined,
  toolTipTitle = name,
  children,
  ...rest
}: TagType) => {
  const Chip = children ? StyledTag : NameTag;
  const label = children || name || null;
  const wrapName = (node: ReactNode) =>
    children ? node : <TagName>{node}</TagName>;

  const handleClose = () => (index !== undefined ? onDelete?.(index) : null);

  const whatRole = onClick ? (!id ? 'button' : 'link') : undefined;

  const tagElem = (
    <>
      {editable ? (
        <Tooltip title={toolTipTitle} key={toolTipTitle}>
          <Chip
            key={id}
            closable={editable}
            onClose={handleClose}
            closeIcon={editable}
            {...rest}
          >
            {wrapName(label)}
          </Chip>
        </Tooltip>
      ) : (
        <Tooltip title={toolTipTitle} key={toolTipTitle}>
          <Chip
            data-test="tag"
            key={id}
            onClick={onClick}
            role={whatRole}
            {...rest}
          >
            {' '}
            {wrapName(
              id ? (
                <Link
                  to={`/all_entities/?id=${id}`}
                  target="_blank"
                  rel="noreferrer"
                >
                  {label}
                </Link>
              ) : (
                label
              ),
            )}
          </Chip>
        </Tooltip>
      )}
    </>
  );

  return tagElem;
};

export const Tag = Object.assign(SupersetTag, {
  CheckableTag: AntdTag.CheckableTag,
});
export type { TagProps, CheckableTagProps, TagType };
