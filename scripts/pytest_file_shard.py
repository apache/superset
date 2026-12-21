# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""Pytest plugin that runs one contiguous, file-aligned slice of the tests.

Load it with ``-p scripts.pytest_file_shard --file-shard=K/N``. After
collection (and after every other plugin has filtered or reordered the
items), the collected files are taken in pytest's own run order, each
weighted by its number of collected items, and cut into N contiguous
slices of roughly equal weight. Shard K keeps the items of its slice and
deselects the rest, so:

* every collected test lands in exactly one shard, whatever files are
  added or removed later;
* a file is never split across shards;
* each shard runs its files in the same relative order as an unsharded
  run, and shard 1 is the unchanged start of that run.
"""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the ``--file-shard`` option."""
    parser.addoption(
        "--file-shard",
        metavar="K/N",
        default=None,
        help="Run only the K-th of N contiguous, file-aligned slices of "
        "the collected tests (1-based).",
    )


def parse_shard(value: str) -> tuple[int, int]:
    """Parse ``"K/N"`` into ``(K, N)``, rejecting anything outside 1 <= K <= N."""
    index, sep, count = value.partition("/")
    try:
        shard, shards = int(index), int(count)
    except ValueError:
        shard = shards = 0
    if not sep or not 1 <= shard <= shards:
        raise pytest.UsageError(f"--file-shard expects K/N with 1 <= K <= N: {value!r}")
    return shard, shards


def assign_shards(weights: list[int], shards: int) -> list[int]:
    """Return the 1-based shard of each ordered file, given its weight.

    A file goes to the slice that contains the midpoint of its weight on
    the cumulative scale, which keeps the slices contiguous and their
    totals as close as whole files allow.
    """
    total = sum(weights)
    result = []
    before = 0
    for weight in weights:
        midpoint_x2 = 2 * before + weight
        result.append(min(shards, midpoint_x2 * shards // (2 * total) + 1))
        before += weight
    return result


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Deselect every item outside the requested file shard."""
    value = config.getoption("file_shard")
    if not value or not items:
        return
    shard, shards = parse_shard(value)

    paths = [item.nodeid.split("::", 1)[0] for item in items]
    weights: dict[str, int] = {}
    for path in paths:
        weights[path] = weights.get(path, 0) + 1
    files = list(weights)
    shard_of = dict(
        zip(files, assign_shards(list(weights.values()), shards), strict=True)
    )

    selected: list[pytest.Item] = []
    deselected: list[pytest.Item] = []
    for item, path in zip(items, paths, strict=True):
        (selected if shard_of[path] == shard else deselected).append(item)
    mine = [path for path in files if shard_of[path] == shard]

    if (reporter := config.pluginmanager.get_plugin("terminalreporter")) is not None:
        span = f"{mine[0]} .. {mine[-1]}" if mine else "no files"
        reporter.write_line(
            f"file shard {shard}/{shards}: {len(selected)} of {len(items)} items, "
            f"{len(mine)} of {len(files)} files ({span})"
        )
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected
