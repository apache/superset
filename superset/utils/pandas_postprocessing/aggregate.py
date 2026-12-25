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
from typing import Any

import numpy as np
from pandas import DataFrame

from superset.utils.pandas_postprocessing.utils import (
    _get_aggregate_funcs,
    validate_column_args,
)

# Operators whose pandas form collapses an all-NaN group to the identity
# element (0.0 for sum, 1.0 for prod) instead of null. SQL SUM/PRODUCT over
# only NULLs is NULL, so aggregate() blanks those groups back out below.
_IDENTITY_OPERATORS: tuple[Any, ...] = ("sum", "prod", "product", np.sum, np.prod)


@validate_column_args("groupby")
def aggregate(
    df: DataFrame, groupby: list[str], aggregates: dict[str, dict[str, Any]]
) -> DataFrame:
    """
    Apply aggregations to a DataFrame.

    :param df: Object to aggregate.
    :param groupby: columns to aggregate
    :param aggregates: A mapping from metric column to the function used to
           aggregate values.
    :raises InvalidPostProcessingError: If the request in incorrect
    """
    aggregates = aggregates or {}
    aggregate_funcs = _get_aggregate_funcs(df, aggregates)
    if groupby:
        df_groupby = df.groupby(by=groupby, dropna=False)
    else:
        df_groupby = df.groupby(lambda _: True)
    result = df_groupby.agg(**aggregate_funcs)

    # Blank identity-operator results for groups with no non-null values:
    # pandas reports 0.0/1.0 there, but the group measured nothing, so the
    # result should stay null. Doing this after the aggregation keeps the
    # vectorised pandas path (and covers the options= form, which goes
    # through a numpy partial) instead of wrapping each group in Python.
    identity_columns = {
        name: aggregates[name].get("column", name)
        for name in aggregates
        if aggregates[name].get("operator") in _IDENTITY_OPERATORS
    }
    if identity_columns:
        counts = df_groupby[list(dict.fromkeys(identity_columns.values()))].count()
        for name, column in identity_columns.items():
            result[name] = result[name].where(counts[column] > 0)

    return result.reset_index(drop=not groupby)
