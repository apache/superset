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
from typing import Any, Optional

import pygeohash as geohash_lib
from flask_babel import gettext as _
from geopy.point import Point
from pandas import DataFrame, isna

from superset.exceptions import InvalidPostProcessingError
from superset.utils.pandas_postprocessing.utils import _append_columns


def _is_missing(value: Any) -> bool:
    """Whether a cell holds a missing value (None, NaN, NaT or pd.NA)."""
    result = isna(value)
    return bool(result) if isinstance(result, bool) else False


def geohash_decode(
    df: DataFrame, geohash: str, longitude: str, latitude: str
) -> DataFrame:
    """
    Decode a geohash column into longitude and latitude

    :param df: DataFrame containing geohash data
    :param geohash: Name of source column containing geohash location.
    :param longitude: Name of new column to be created containing longitude.
    :param latitude: Name of new column to be created containing latitude.
    :return: DataFrame with decoded longitudes and latitudes
    """
    try:
        # Carry `df`'s own index: `_append_columns` aligns on it, so a parsed
        # frame left on a fresh `RangeIndex` matches nothing when the caller's
        # frame is indexed by anything else, as it is after a `pivot`.
        # A missing geohash is a row without a location, not a malformed
        # one: it decodes to missing coordinates so the rest of the chart
        # still renders. Building the pairs row by row also keeps an empty
        # frame empty instead of failing to unpack zero pairs.
        decoded = [
            (float("nan"), float("nan"))
            if _is_missing(value)
            else geohash_lib.decode(value)
            for value in df[geohash]
        ]
        lonlat_df = DataFrame(
            decoded, index=df.index, columns=["latitude", "longitude"]
        )
        return _append_columns(
            df, lonlat_df, {"latitude": latitude, "longitude": longitude}
        )
    except (TypeError, ValueError) as ex:
        raise InvalidPostProcessingError(_("Invalid geohash string")) from ex


def geohash_encode(
    df: DataFrame,
    geohash: str,
    longitude: str,
    latitude: str,
) -> DataFrame:
    """
    Encode longitude and latitude into geohash

    :param df: DataFrame containing longitude and latitude data
    :param geohash: Name of new column to be created containing geohash location.
    :param longitude: Name of source column containing longitude.
    :param latitude: Name of source column containing latitude.
    :return: DataFrame with decoded longitudes and latitudes
    """
    try:
        encode_df = df[[latitude, longitude]]
        encode_df.columns = ["latitude", "longitude"]
        encode_df["geohash"] = encode_df.apply(
            lambda row: (
                None
                if _is_missing(row["latitude"]) or _is_missing(row["longitude"])
                else geohash_lib.encode(
                    latitude=row["latitude"], longitude=row["longitude"]
                )
            ),
            axis=1,
        )
        return _append_columns(df, encode_df, {"geohash": geohash})
    except (TypeError, ValueError) as ex:
        raise InvalidPostProcessingError(_("Invalid longitude/latitude")) from ex


def geodetic_parse(
    df: DataFrame,
    geodetic: str,
    longitude: str,
    latitude: str,
    altitude: Optional[str] = None,
) -> DataFrame:
    """
    Parse a column containing a geodetic point string
    [Geopy](https://geopy.readthedocs.io/en/stable/#geopy.point.Point).

    :param df: DataFrame containing geodetic point data
    :param geodetic: Name of source column containing geodetic point string.
    :param longitude: Name of new column to be created containing longitude.
    :param latitude: Name of new column to be created containing latitude.
    :param altitude: Name of new column to be created containing altitude.
    :return: DataFrame with decoded longitudes and latitudes
    """

    def _parse_location(location: str) -> tuple[float, float, float]:
        """
        Parse a string containing a geodetic point and return latitude, longitude
        and altitude
        """
        point = Point(location)
        return point[0], point[1], point[2]

    try:
        # Carry `df`'s own index, for the reason given in `geohash_decode`.
        # Missing points stay missing: ``Point(None)`` is latitude and
        # longitude 0, which would silently plot the row in the Gulf of
        # Guinea. Row-by-row construction also keeps empty frames empty.
        parsed = [
            (float("nan"), float("nan"), float("nan"))
            if _is_missing(value)
            else _parse_location(value)
            for value in df[geodetic]
        ]
        geodetic_df = DataFrame(
            parsed,
            index=df.index,
            columns=["latitude", "longitude", "altitude"],
        )
        columns = {"latitude": latitude, "longitude": longitude}
        if altitude:
            columns["altitude"] = altitude
        return _append_columns(df, geodetic_df, columns)
    except (TypeError, ValueError) as ex:
        raise InvalidPostProcessingError(_("Invalid geodetic string")) from ex
