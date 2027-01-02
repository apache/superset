/* eslint-disable react/sort-prop-types */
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
// @ts-nocheck -- Legacy D3 visualization using d3-hierarchy v1 APIs without proper type definitions.
// Uses the same approach as NVD3Vis.ts and other heavily D3-dependent files.
/* eslint no-param-reassign: [2, {"props": false}] */
import d3 from 'd3';
import PropTypes from 'prop-types';
import { hierarchy, HierarchyNode } from 'd3-hierarchy';
import {
  getNumberFormatter,
  getTimeFormatter,
  CategoricalColorNamespace,
  sanitizeHtml,
} from '@superset-ui/core';

// Horizontal gap, in px, between the cursor and the tooltip.
const TOOLTIP_OFFSET = 15;

// Label for SQL NULL dimension values, matching the ECharts plugins.
export const NULL_STRING = '<NULL>';

/**
 * Display name for a node's own (leaf) dimension value. SQL NULL becomes
 * NULL_STRING so it gets a visible label like every other group.
 */
export function formatNodeName(value: unknown): string {
  return value === null || value === undefined ? NULL_STRING : String(value);
}

function isNumeric(value: unknown): value is number | bigint {
  return typeof value === 'number' || typeof value === 'bigint';
}

/**
 * Ascending comparator for raw dimension values: numbers and bigints
 * (BIGINT columns arrive as native bigint) compare numerically, everything
 * else as strings, and null/undefined sort lowest.
 */
export function compareSortKeys(a: unknown, b: unknown): number {
  const aMissing = a === null || a === undefined;
  const bMissing = b === null || b === undefined;
  if (aMissing || bMissing) {
    return Number(bMissing) - Number(aMissing);
  }
  if (isNumeric(a) && isNumeric(b)) {
    // Relational operators compare number and bigint exactly, without
    // the precision loss of converting either side; subtraction would
    // throw on a mixed pair.
    if (a < b) return -1;
    return a > b ? 1 : 0;
  }
  const aText = String(a);
  const bText = String(b);
  if (aText === bText) return 0;
  return aText > bText ? 1 : -1;
}

/**
 * Escape text for the tooltip markup. The tooltip HTML goes through
 * sanitizeHtml, which would otherwise strip labels such as <NULL> as
 * unknown tags.
 */
export function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export interface PartitionDataNode {
  // The metric label for the metric row; the raw dimension value for the
  // first grouping level (a string, number or bigint, a timestamp under a
  // time series, null for SQL NULL); an array of the full ancestor path
  // (e.g. ["a", "a.1", "a.1.1"]) for any node below that, per
  // PartitionViz.nest_values / transformData. Consumers should read
  // PartitionNode.name instead, which is normalized to a plain leaf string
  // in `init`.
  name: unknown;
  // transformData leaves a value empty (null) where pandas would give NaN.
  val?: number | null;
  children?: PartitionDataNode[];
}

export interface PartitionNode extends HierarchyNode<PartitionDataNode> {
  x: number;
  dx: number;
  y: number;
  dy: number;
  weight: number;
  sum: number;
  name: string;
  // Raw (unformatted) leaf dimension value, used to break sort ties.
  sortKey: unknown;
  disp: string | number;
  color: string;
  children?: PartitionNode[];
  parent: PartitionNode | null;
}

interface IcicleProps {
  data: PartitionDataNode[];
  width: number;
  height: number;
  colorScheme: string;
  dateTimeFormat: string;
  equalDateSize: boolean;
  levels: string[];
  // Whether each of the levels holds dates, in the same order as `levels`.
  temporalLevels?: boolean[];
  numberFormat: string;
  partitionLimit: number;
  partitionThreshold: number;
  timeSeriesOption: string;
  useLogScale: boolean;
  useRichTooltip: boolean;
  sliceId: number;
}

// Compute dx, dy, x, y for each node and
// return an array of nodes in breadth-first order
export function init(root: PartitionNode): PartitionNode[] {
  const flat: PartitionNode[] = [];
  const dy = 1 / (root.height + 1);
  // Tracks, per parent, how much of its [x, x+dx] band has already been
  // claimed by earlier siblings -- so each child is always positioned
  // relative to its own parent, regardless of how unevenly the tree
  // branches (e.g. a sibling branch terminating before the deepest
  // configured level).
  const siblingOffsets = new Map<PartitionNode, number>();
  root.each((n: PartitionNode) => {
    n.y = dy * n.depth;
    n.dy = dy;
    if (n.parent) {
      const offset = siblingOffsets.get(n.parent) || 0;
      n.x = n.parent.x + offset;
      n.dx = (n.weight / n.parent.sum) * n.parent.dx;
      siblingOffsets.set(n.parent, offset + n.dx);
    } else {
      n.x = 0;
      n.dx = 1;
    }
    flat.push(n);
  });

  return flat;
}

// Declare PropTypes for recursive data structures
// https://github.com/facebook/react/issues/5676
// eslint-disable-next-line func-names
const lazyFunction = (f: () => Record<string, unknown>) =>
  function (...args: unknown[]) {
    return f().apply(this, args);
  };
const leafType = PropTypes.shape({
  // A plain string at the first grouping level, or an array of the
  // full ancestor path at any level below that.
  name: PropTypes.oneOfType([
    PropTypes.string,
    PropTypes.arrayOf(PropTypes.string),
  ]),
  val: PropTypes.number.isRequired,
});
const parentShape = {
  // A plain string at the first grouping level, or an array of the
  // full ancestor path at any level below that.
  name: PropTypes.oneOfType([
    PropTypes.string,
    PropTypes.arrayOf(PropTypes.string),
  ]),
  val: PropTypes.number.isRequired,
  children: PropTypes.arrayOf(
    PropTypes.oneOfType([
      PropTypes.shape(lazyFunction(() => parentShape)),
      leafType,
    ]),
  ),
};
const nodeType = PropTypes.oneOfType([PropTypes.shape(parentShape), leafType]);

const propTypes = {
  data: PropTypes.arrayOf(nodeType), // array of rootNode
  width: PropTypes.number,
  height: PropTypes.number,
  colorScheme: PropTypes.string,
  dateTimeFormat: PropTypes.string,
  equalDateSize: PropTypes.bool,
  levels: PropTypes.arrayOf(PropTypes.string),
  temporalLevels: PropTypes.arrayOf(PropTypes.bool),
  numberFormat: PropTypes.string,
  partitionLimit: PropTypes.number,
  partitionThreshold: PropTypes.number,
  timeSeriesOption: PropTypes.string,
  useLogScale: PropTypes.bool,
  useRichTooltip: PropTypes.bool,
};

function getAncestors(d: PartitionNode): PartitionNode[] {
  const ancestors: PartitionNode[] = [d];
  let node: PartitionNode = d;
  while (node.parent) {
    ancestors.push(node.parent);
    node = node.parent;
  }

  return ancestors;
}

// This vis is based on
// http://mbostock.github.io/d3/talk/20111018/partition.html
function Icicle(element: HTMLElement, props: IcicleProps): void {
  const {
    width,
    height,
    data,
    colorScheme,
    dateTimeFormat,
    equalDateSize,
    levels,
    temporalLevels = [],
    useLogScale = false,
    numberFormat,
    partitionLimit,
    partitionThreshold,
    useRichTooltip,
    timeSeriesOption = 'not_time',
    sliceId,
  } = props;

  const div = d3.select(element);
  div.classed('superset-legacy-chart-partition', true);

  // Chart options
  const chartType = timeSeriesOption;
  const hasTime = ['adv_anal', 'time_series'].includes(chartType);
  const format = getNumberFormatter(numberFormat);
  const timeFormat = getTimeFormatter(dateTimeFormat);
  const colorFn = CategoricalColorNamespace.getScale(colorScheme);

  div.selectAll('*').remove();
  const tooltip = div.append('div').classed('partition-tooltip', true);

  // The root of each chart is a metric, and its children are the dates
  function hasDateNode(n: PartitionNode): boolean {
    return hasTime && n.depth === 0;
  }

  function getLevelIndex(depth: number): number {
    return depth - (hasTime ? 2 : 1);
  }

  function getCategory(depth: number): string {
    if (!depth) {
      return 'Metric';
    }
    if (hasTime && depth === 1) {
      return 'Date';
    }

    return levels[getLevelIndex(depth)];
  }

  function drawVis(i: number, dat: PartitionDataNode[]): void {
    const datum = dat[i];
    const w = width;
    const h = height / data.length;
    const x = d3.scale.linear().range([0, w]);
    const y = d3.scale.linear().range([0, h]);

    const viz = div
      .append('div')
      .attr('class', 'chart')
      .style('width', `${w}px`)
      .style('height', `${h}px`)
      .append('svg:svg')
      .attr('width', w)
      .attr('height', h);

    // Add padding between multiple visualizations
    if (i !== data.length - 1 && data.length > 1) {
      viz.style('padding-bottom', '3px');
    }
    if (i !== 0 && data.length > 1) {
      viz.style('padding-top', '3px');
    }

    const root = hierarchy(datum);

    // node.name is the metric/group name
    // node.disp is the display value
    // node.value determines sorting order
    // node.weight determines partition height
    // node.sum is the sum of children weights
    root.eachAfter(n => {
      n.disp = n.data.val;
      n.value = n.disp < 0 ? -n.disp : n.disp;
      n.weight = n.value;
      // n.data.name is an array of the full ancestor path for any node
      // below the first grouping level; normalize to this node's own
      // leaf value so sorting, tooltips, on-chart labels, and the
      // categorical color key all key off a plain string.
      const leafName = Array.isArray(n.data.name)
        ? n.data.name[n.data.name.length - 1]
        : n.data.name;
      n.name = formatNodeName(leafName);
      n.sortKey = leafName;
      // If the parent is a metric and we still have
      // the time column, perform a date-time format
      if (n.parent && hasDateNode(n.parent)) {
        // Format timestamp values
        n.weight = equalDateSize ? 1 : n.value;
        n.value = leafName;
        n.name = leafName == null ? NULL_STRING : timeFormat(leafName);
      } else if (leafName != null && temporalLevels[getLevelIndex(n.depth)]) {
        n.name = timeFormat(leafName);
      }
      if (useLogScale) n.weight = Math.log(n.weight + 1);
      n.disp =
        n.disp && !Number.isNaN(n.disp) && Number.isFinite(n.disp)
          ? format(n.disp)
          : '';
    });
    // Perform sort by weight
    root.sort((a, b) => {
      const v = b.value - a.value;
      if (v === 0) {
        return compareSortKeys(b.sortKey, a.sortKey);
      }

      return v;
    });

    // Prune data based on partition limit and threshold
    // both are applied at the same time
    if (partitionThreshold && partitionThreshold >= 0) {
      // Compute weight sums as we go
      root.each(n => {
        n.sum = n.children
          ? n.children.reduce((a, v) => a + v.weight, 0) || 1
          : 1;
        if (n.children) {
          // Dates are not ordered by weight
          if (hasDateNode(n)) {
            if (equalDateSize) {
              return;
            }
            const removeIndices = [];
            // Keep at least one child
            for (let j = 1; j < n.children.length; j += 1) {
              if (n.children[j].weight / n.sum < partitionThreshold) {
                removeIndices.push(j);
              }
            }
            for (let j = removeIndices.length - 1; j >= 0; j -= 1) {
              n.children.splice(removeIndices[j], 1);
            }
          } else {
            // Find first child that falls below the threshold
            let j;
            for (j = 1; j < n.children.length; j += 1) {
              if (n.children[j].weight / n.sum < partitionThreshold) {
                break;
              }
            }
            n.children = n.children.slice(0, j);
          }
        }
      });
    }
    if (partitionLimit && partitionLimit >= 0) {
      root.each(n => {
        if (n.children && n.children.length > partitionLimit) {
          if (!hasDateNode(n)) {
            n.children = n.children.slice(0, partitionLimit);
          }
        }
      });
    }
    // Compute final weight sums
    root.eachAfter(n => {
      n.sum = n.children
        ? n.children.reduce((a, v) => a + v.weight, 0) || 1
        : 1;
    });

    function positionAndPopulate(
      tip: ReturnType<typeof div.append>,
      d: PartitionNode,
    ): void {
      let t = '<table>';
      if (useRichTooltip) {
        const nodes = getAncestors(d);
        nodes.reverse().forEach(n => {
          t += '<tbody>';
          t +=
            '<tr>' +
            '<td>' +
            '<div ' +
            `style='border: 2px solid transparent;` +
            `background-color: ${n.color};'` +
            '></div>' +
            '</td>' +
            `<td>${getCategory(n.depth)}</td>` +
            `<td>${escapeHtml(n.name)}</td>` +
            `<td>${n.disp}</td>` +
            '</tr>';
        });
      } else {
        t +=
          '<thead><tr><td colspan="3">' +
          `<strong>${getCategory(d.depth)}</strong>` +
          '</td></tr></thead><tbody>';
        t +=
          '<tr>' +
          '<td>' +
          `<div style='border: thin solid grey; background-color: ${d.color};'` +
          '></div>' +
          '</td>' +
          `<td>${escapeHtml(d.name)}</td>` +
          `<td>${d.disp}</td>` +
          '</tr>';
      }
      t += '</tbody></table>';
      const [tipX, tipY] = d3.mouse(element);
      // Reset left before measuring: an absolutely positioned box shrinks to
      // the space remaining right of `left`, which would under-report its width.
      tip.html(sanitizeHtml(t)).style('left', '0px');
      // Flip to the left of the cursor when the tooltip would overflow the
      // chart's right edge, where the chart container clips it.
      const tipWidth = tip.node().offsetWidth;
      const left =
        tipX + TOOLTIP_OFFSET + tipWidth > width
          ? Math.max(0, tipX - TOOLTIP_OFFSET - tipWidth)
          : tipX + TOOLTIP_OFFSET;
      tip.style('left', `${left}px`).style('top', `${tipY}px`);
    }

    const nodes = init(root);

    let zoomX = w / root.dx;
    let zoomY = h / 1;

    // Keep text centered in its division
    function transform(d: PartitionNode): string {
      return `translate(8,${(d.dx * zoomY) / 2})`;
    }

    const g = viz
      .selectAll('g')
      .data(nodes)
      .enter()
      .append('svg:g')
      .attr('transform', d => `translate(${x(d.y)},${y(d.x)})`)
      .on('mouseover', d => {
        tooltip.interrupt().transition().duration(100).style('opacity', 0.9);
        positionAndPopulate(tooltip, d);
      })
      .on('mousemove', d => {
        positionAndPopulate(tooltip, d);
      })
      .on('mouseout', () => {
        tooltip.interrupt().transition().duration(250).style('opacity', 0);
      });

    // When clicking a subdivision, the vis will zoom into it
    function click(d: PartitionNode): boolean {
      if (!d.children) {
        if (d.parent) {
          // Clicking on the rightmost level should zoom in
          return click(d.parent);
        }

        return false;
      }
      zoomX = (d.y ? w - 40 : w) / (1 - d.y);
      zoomY = h / d.dx;
      x.domain([d.y, 1]).range([d.y ? 40 : 0, w]);
      y.domain([d.x, d.x + d.dx]);

      const t = g
        .transition()
        .duration(d3.event.altKey ? 7500 : 750)
        .attr('transform', nd => `translate(${x(nd.y)},${y(nd.x)})`);

      t.select('rect')
        .attr('width', d.dy * zoomX)
        .attr('height', nd => nd.dx * zoomY);

      t.select('text')
        .attr('transform', transform)
        .style('opacity', nd => (nd.dx * zoomY > 12 ? 1 : 0));

      d3.event.stopPropagation();

      return true;
    }

    g.on('click', click);

    g.append('svg:rect')
      .attr('width', root.dy * zoomX)
      .attr('height', d => d.dx * zoomY);

    g.append('svg:text')
      .attr('transform', transform)
      .attr('dy', '0.35em')
      .style('opacity', d => (d.dx * zoomY > 12 ? 1 : 0))
      .text(d => {
        if (!d.disp) {
          return d.name;
        }

        return `${d.name}: ${d.disp}`;
      });

    // Apply color scheme
    g.selectAll('rect').style('fill', d => {
      d.color = colorFn(d.name, sliceId);

      return d.color;
    });
  }

  for (let i = 0; i < data.length; i += 1) {
    drawVis(i, data);
  }
}

Icicle.displayName = 'Icicle';
Icicle.propTypes = propTypes;

export default Icicle;
