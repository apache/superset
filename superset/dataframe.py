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
"""Superset utilities for pandas.DataFrame."""

import logging
import math
import warnings
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

from superset.utils.core import JS_MAX_INTEGER

logger = logging.getLogger(__name__)

_NUMPY_FLOAT_TYPES = frozenset(
    type(value)
    for value in (np.float16(0), np.float32(0), np.float64(0), np.longdouble(0))
)
_PANDAS_MISSING_TYPES = frozenset({type(pd.NA), type(pd.NaT)})
_NUMPY_NATIVE_TYPES = frozenset(
    {
        np.bool_,
        np.int8,
        np.int16,
        np.int32,
        np.int64,
        np.intc,
        np.intp,
        np.longlong,
        np.uint8,
        np.uint16,
        np.uint32,
        np.uint64,
        np.uintc,
        np.uintp,
        np.ulonglong,
        np.float16,
        np.float32,
        np.float64,
        np.str_,
        np.bytes_,
    }
)


def _convert_big_integers(val: Any) -> Any:
    """
    Cast integers larger than ``JS_MAX_INTEGER`` to strings.

    :param val: the value to process
    :returns: the same value but recast as a string if it was an integer over
        ``JS_MAX_INTEGER``
    """
    return str(val) if type(val) is int and abs(val) > JS_MAX_INTEGER else val


def _is_trusted_missing_or_nonfinite(value: Any) -> bool:
    """Recognize producer nulls without consulting object-column hooks."""
    value_type = type(value)
    if value_type in _PANDAS_MISSING_TYPES:
        return True
    if value_type is Decimal:
        return not Decimal.is_finite(value)
    if value_type is float:
        return not math.isfinite(value)
    if value_type in _NUMPY_FLOAT_TYPES:
        return not bool(np.isfinite(value))
    return False


def _convert_container(
    value: Any, convert_big_integers: bool, convert_decimals: bool
) -> Any:
    """Convert an exact dict/list/tuple/ndarray cell, leaf by leaf."""
    if type(value) is dict:
        return {
            key: _convert_value(item, convert_big_integers, convert_decimals)
            for key, item in dict.items(value)
        }
    if type(value) is tuple:
        return tuple(
            _convert_value(item, convert_big_integers, convert_decimals)
            for item in value
        )
    if type(value) is np.ndarray and value.dtype.names is not None:
        # Structured records become tuples of their fields, as in ``tolist()``.
        return _convert_value(value.tolist(), convert_big_integers, convert_decimals)
    if type(value) is np.ndarray and value.ndim == 0:
        return _convert_value(value[()], convert_big_integers, convert_decimals)
    # Lists and ndarrays both become lists of converted items; iterating an
    # ndarray yields sub-arrays or NumPy scalars, which recurse the same way.
    return [
        _convert_value(item, convert_big_integers, convert_decimals) for item in value
    ]


def _convert_value(
    value: Any, convert_big_integers: bool, convert_decimals: bool
) -> Any:
    """Convert a single cell to its JSON-compatible form.

    Array and JSON columns carry their values inside dicts, lists and tuples,
    so the same leaf rules apply at every depth: a big integer nested in a
    container is quoted exactly like a top-level one, since JavaScript
    numbers can't hold it exactly. Exact ``numpy.ndarray`` cells (some
    drivers return array columns that way) are walked the same way and
    become lists.
    """
    # Match exact container types only, so object-column values never get to
    # run overridden ``items``/``__iter__`` hooks during conversion.
    value_type = type(value)
    if value_type in (dict, list, tuple, np.ndarray):
        return _convert_container(value, convert_big_integers, convert_decimals)
    # Restore pandas' native scalar boxing without calling hooks on
    # arbitrary objects or scalar subclasses. Keep longdouble intact:
    # converting it to float can overflow or lose precision.
    if value_type in _NUMPY_NATIVE_TYPES:
        value = value.item()
    elif value_type is np.timedelta64:
        value = pd.Timedelta(value)
    elif value_type is np.datetime64:
        value = pd.Timestamp(value)
    if _is_trusted_missing_or_nonfinite(value):
        return None
    if convert_big_integers:
        value = _convert_big_integers(value)
    if convert_decimals and type(value) is Decimal:
        # Keep SQL Lab decimals exact across JSON, MessagePack and browser
        # parsing. Non-finite decimals already returned None above.
        value = format(value, "f")
    return value


def _integer_values(array: np.ndarray, convert_big_integers: bool) -> list[Any]:
    """Convert an integer array, as strings if outside JavaScript's safe range."""
    values = array.tolist()
    if (
        convert_big_integers
        and len(array)
        and (int(array.max()) > JS_MAX_INTEGER or int(array.min()) < -JS_MAX_INTEGER)
    ):
        return [_convert_big_integers(value) for value in values]
    return values


def _float_values(array: np.ndarray) -> list[Any]:
    """Convert a float array, with NaN and infinities as None."""
    values = array.tolist()
    finite = np.isfinite(array)
    if not finite.all():
        for index in np.flatnonzero(~finite).tolist():
            values[index] = None
    return values


def _column_to_values(
    column: pd.Series, convert_big_integers: bool, convert_decimals: bool
) -> list[Any]:
    """
    Convert one column to a list of JSON-compatible values.

    Plain numeric, boolean, datetime and string columns are converted with
    whole-array operations, which give the same values as converting each cell
    but much faster. Every other column, including object columns, goes
    through ``_convert_value`` one cell at a time.
    """
    dtype = column.dtype
    if isinstance(dtype, np.dtype):
        if dtype.kind == "b":
            return column.to_numpy().tolist()
        if dtype.kind in "iu":
            return _integer_values(column.to_numpy(), convert_big_integers)
        # Leave longdouble to the per-cell path, which keeps its precision
        if dtype.kind == "f" and dtype.itemsize <= 8:
            return _float_values(column.to_numpy())
    elif isinstance(dtype, pd.StringDtype):
        return column.to_numpy(dtype=object, na_value=None).tolist()
    if dtype.kind == "M":
        # Datetime columns hold only timestamps and NaT, so isna() runs no
        # hooks on user objects
        values = list(column)
        for index in np.flatnonzero(column.isna().to_numpy()).tolist():
            values[index] = None
        return values
    return [
        _convert_value(value, convert_big_integers, convert_decimals)
        for value in column
    ]


def df_to_records(
    dframe: pd.DataFrame,
    *,
    convert_big_integers: bool = True,
    convert_decimals: bool = False,
) -> list[dict[str, Any]]:
    """
    Convert a DataFrame to a set of records.

    Missing and non-finite values are converted to None for JSON compatibility.
    This includes infinities produced by trusted pandas post-processing.

    :param dframe: the DataFrame to convert
    :param convert_big_integers: whether integers outside JavaScript's safe range
        should be represented as strings
    :param convert_decimals: whether ``Decimal`` values should be represented as
        exact strings rather than JSON numbers
    :returns: a list of dictionaries reflecting each single row of the DataFrame
    """
    if not dframe.columns.is_unique:
        message = "DataFrame columns are not unique, some columns will be omitted."
        logger.warning(message)
        warnings.warn(message, UserWarning, stacklevel=2)
    # Inspect only exact trusted scalar types. DataFrame replacement and generic
    # missing-value checks compare object-column values; an injected value could
    # run ``__eq__`` before the MCP envelope validator.
    # Read the labels once: iterating the column Index again for every row
    # converts each label again.
    columns = list(dframe.columns)
    if not columns:
        return [{} for _ in range(len(dframe))]
    # Convert column by column, so that columns with a plain dtype can be
    # converted as whole arrays instead of one cell at a time
    values = [
        _column_to_values(
            dframe.iloc[:, position], convert_big_integers, convert_decimals
        )
        for position in range(len(columns))
    ]
    return [dict(zip(columns, row, strict=True)) for row in zip(*values, strict=True)]
