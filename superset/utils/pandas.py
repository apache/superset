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
"""Pandas utilities for data processing."""

import pandas as pd


def detect_datetime_format(
    series: pd.Series,
    sample_size: int = 100,
    allow_ambiguous: bool = True,
) -> str | None:
    """
    Detect the datetime format from a sample of the series.

    A sample whose days are all 12 or lower fits both the month-first and the
    day-first formats. The format that parses the most values of the whole
    series is used then, month-first when they tie.

    :param series: The pandas Series to analyze
    :param sample_size: Number of rows to sample for format detection
    :param allow_ambiguous: Whether to return the month-first format when the
        whole series fits both. Pass False to get None instead, for example
        before storing the format for values that are not known yet.
    :return: Detected format string or None if no consistent format found
    """
    # Most common formats first for performance
    common_formats = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%m/%d/%Y",
        "%d/%m/%Y",
        "%Y/%m/%d",
        "%m/%d/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M:%S",
        "%m-%d-%Y",
        "%d-%m-%Y",
        "%Y%m%d",
    ]

    # Get non-null sample
    values = series.dropna()
    sample = values.head(sample_size)
    if sample.empty:
        return None

    # Convert to string if not already
    if not pd.api.types.is_string_dtype(sample):
        sample = sample.astype(str)

    # Try each format
    matches = []
    for fmt in common_formats:
        try:
            # Test on small sample first
            test_sample = sample.head(10)
            pd.to_datetime(test_sample, format=fmt, errors="raise")
            # If successful, verify on larger sample
            pd.to_datetime(sample, format=fmt, errors="raise")
            matches.append(fmt)
        except (ValueError, TypeError):
            continue

    if len(matches) < 2:
        return matches[0] if matches else None

    # Only the order of day and month is undecided: let the other rows settle it
    if len(values) > len(sample):
        values = values.astype(str)
        parsed = {
            fmt: pd.to_datetime(values, format=fmt, errors="coerce").notna().sum()
            for fmt in matches
        }
        most_parsed = max(parsed.values())
        matches = [fmt for fmt in matches if parsed[fmt] == most_parsed]

    return matches[0] if len(matches) == 1 or allow_ambiguous else None
