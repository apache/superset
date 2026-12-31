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
"""Portable references inside canvas definitions and widget props.

Widget props name the chart, dataset or semantic view they query by numeric
id (``chartId``, ``datasetId``, ``semanticViewId``), and those ids are local
to one environment. Export rewrites each such reference to the referenced
asset's UUID (``chartUuid`` and friends, mirroring how dashboard export
rewrites native-filter ``datasetId`` to ``datasetUuid``); import resolves the
UUID back to the target environment's id. A reference it cannot resolve --
the asset was deleted, or is not in the bundle and not on the target --
becomes a placeholder and is reported as a warning, matching how a canvas
keeps a placement whose chart was deleted: the placement stays and renders
as a placeholder instead of refusing the whole bundle.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

# Prop key naming an asset by local numeric id -> the key export rewrites it
# to, naming the same asset by UUID, and the asset kind it references.
REFERENCE_KEYS: dict[str, tuple[str, str]] = {
    "chartId": ("chartUuid", "chart"),
    "datasetId": ("datasetUuid", "dataset"),
    "semanticViewId": ("semanticViewUuid", "semantic_view"),
}
UUID_KEYS: dict[str, tuple[str, str]] = {
    uuid_key: (id_key, kind) for id_key, (uuid_key, kind) in REFERENCE_KEYS.items()
}


def _canonical(uuid: Any) -> str:
    """``uuid`` in canonical form, or as written when it does not parse."""
    try:
        return str(UUID(str(uuid)))
    except ValueError:
        return str(uuid)


def walk_mappings(value: Any) -> Iterator[dict[str, Any]]:
    """Every mapping inside ``value``, itself included."""
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from walk_mappings(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk_mappings(item)


def referenced_ids(value: Any) -> dict[str, set[int]]:
    """The chart/dataset/semantic-view ids ``value`` references, by kind."""
    refs: dict[str, set[int]] = {kind: set() for _, kind in REFERENCE_KEYS.values()}
    for mapping in walk_mappings(value):
        for id_key, (_, kind) in REFERENCE_KEYS.items():
            ref_id = mapping.get(id_key)
            if isinstance(ref_id, int) and not isinstance(ref_id, bool):
                refs[kind].add(ref_id)
    return refs


def rewrite_ids_to_uuids(value: Any, uuids_by_kind: dict[str, dict[int, str]]) -> None:
    """Rewrite numeric references in ``value`` to UUID references, in place.

    A reference whose asset was not found (deleted, or not readable by the
    exporter) keeps its numeric id and is logged; the importer turns it
    into a placeholder (dropping the id, which would name some other
    asset there) and warns, so a broken canvas cannot silently become a
    different canvas elsewhere.
    """
    for mapping in walk_mappings(value):
        for id_key, (uuid_key, kind) in REFERENCE_KEYS.items():
            ref_id = mapping.get(id_key)
            if not isinstance(ref_id, int) or isinstance(ref_id, bool):
                continue
            if uuid := uuids_by_kind.get(kind, {}).get(ref_id):
                del mapping[id_key]
                mapping[uuid_key] = uuid
            else:
                logger.warning(
                    "Canvas export: %s %s referenced by props was not found; "
                    "exporting the local id, which import will keep as a "
                    "placeholder",
                    kind,
                    ref_id,
                )


def rewrite_uuids_to_ids(
    value: Any, ids_by_kind: dict[str, dict[str, int]]
) -> list[str]:
    """Rewrite UUID references in ``value`` back to numeric ids, in place.

    Returns a warning for every reference that cannot be resolved on this
    environment. Such a reference becomes a placeholder, as a canvas
    keeps a placement whose chart was deleted: a UUID reference stays in
    place (so re-exporting carries it, and a later import resolves it
    once the asset exists), while a numeric id that export could not
    rewrite is replaced by a null UUID reference -- the id is local to
    the exporting environment and would silently name whatever asset
    carries it here, and the null marker is what lets a re-export of
    the placeholder be imported again as one. A null or malformed UUID
    reference is a placeholder too, never a failed import. Either way
    the placement renders as a placeholder until it is pointed at an
    asset that exists.
    """
    warnings: list[str] = []
    for mapping in walk_mappings(value):
        dropped: set[str] = set()
        for id_key, (uuid_key, kind) in REFERENCE_KEYS.items():
            ref_id = mapping.get(id_key)
            if isinstance(ref_id, int) and not isinstance(ref_id, bool):
                del mapping[id_key]
                if uuid_key not in mapping:
                    mapping[uuid_key] = None
                    dropped.add(uuid_key)
                warnings.append(
                    f"{kind} reference {id_key}={ref_id} could not be "
                    "resolved (the asset was deleted, or was not readable "
                    "by the exporter); kept as a placeholder"
                )
        for uuid_key, (id_key, kind) in UUID_KEYS.items():
            if uuid_key not in mapping:
                continue
            uuid = mapping[uuid_key]
            if uuid is None and uuid_key in dropped:
                continue  # already warned about above
            if uuid is None:
                warnings.append(
                    f"{kind} reference could not be resolved (the asset "
                    "was deleted, or was not readable by the exporter); "
                    "kept as a placeholder"
                )
            elif ref_id := ids_by_kind.get(kind, {}).get(_canonical(uuid)):
                del mapping[uuid_key]
                mapping[id_key] = ref_id
            else:
                warnings.append(
                    f"{kind} {uuid} referenced by the canvas does not exist "
                    "in this environment and is not in the bundle; kept "
                    "as a placeholder"
                )
    return warnings
