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
import { ReactNode, useEffect, useState } from 'react';
import { css, styled } from '@apache-superset/core/theme';

/** How long a collapse or expand runs; matches the `motionDurationMid` token. */
export const COLLAPSE_DURATION_MS = 200;

type WrapperProps = { open: boolean; horizontal: boolean; settled: boolean };

const Wrapper = styled.div<WrapperProps>`
  ${({ theme, open, horizontal, settled }) => css`
    display: ${horizontal ? 'inline-grid' : 'grid'};
    ${
      horizontal
        ? `grid-template-columns: ${open ? '1fr' : '0fr'};`
        : `grid-template-rows: ${open ? '1fr' : '0fr'};`
    }
    opacity: ${open ? 1 : 0};
    transition:
      ${horizontal ? 'grid-template-columns' : 'grid-template-rows'}
        ${theme.motionDurationMid} ease,
      opacity ${theme.motionDurationMid} ease;
    > div {
      min-width: 0;
      min-height: 0;
      overflow: ${open && settled ? 'visible' : 'hidden'};
    }
    @media (prefers-reduced-motion: reduce) {
      transition: none;
    }
  `}
`;

type AnimatedCollapseProps = {
  show: boolean;
  horizontal?: boolean;
  /** Animate in when first mounted instead of appearing already open. */
  animateOnMount?: boolean;
  children: ReactNode;
};

/**
 * Collapses its children to nothing (height, or width when horizontal) with a
 * fade, and unmounts them once collapsed, so hidden content is not left in the
 * page. With `animateOnMount` it also grows in when it first appears.
 */
const AnimatedCollapse = ({
  show,
  horizontal = false,
  animateOnMount = false,
  children,
}: AnimatedCollapseProps) => {
  const [rendered, setRendered] = useState(show);
  const [open, setOpen] = useState(show && !animateOnMount);
  const [settled, setSettled] = useState(show && !animateOnMount);

  useEffect(() => {
    if (show) {
      setRendered(true);
      let second = 0;
      const first = requestAnimationFrame(() => {
        second = requestAnimationFrame(() => setOpen(true));
      });
      return () => {
        cancelAnimationFrame(first);
        cancelAnimationFrame(second);
      };
    }
    setOpen(false);
    setSettled(false);
    const timer = setTimeout(() => setRendered(false), COLLAPSE_DURATION_MS);
    return () => clearTimeout(timer);
  }, [show]);

  useEffect(() => {
    if (!open) return undefined;
    const timer = setTimeout(() => setSettled(true), COLLAPSE_DURATION_MS);
    return () => clearTimeout(timer);
  }, [open]);

  if (!rendered) {
    return null;
  }
  return (
    <Wrapper
      open={open}
      horizontal={horizontal}
      settled={settled}
      aria-hidden={!open}
    >
      <div>{children}</div>
    </Wrapper>
  );
};

export default AnimatedCollapse;
