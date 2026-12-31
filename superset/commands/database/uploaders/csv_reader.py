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
import codecs
import logging
from importlib import util
from typing import Any, Optional

import pandas as pd
from flask import current_app
from flask_babel import lazy_gettext as _
from pandas.tseries.api import guess_datetime_format
from werkzeug.datastructures import FileStorage

from superset import is_feature_enabled
from superset.commands.database.exceptions import DatabaseUploadFailed
from superset.commands.database.uploaders.base import (
    BaseDataReader,
    FileMetadata,
    ReaderOptions,
)

logger = logging.getLogger(__name__)

# Fixed error limit to avoid huge payloads and poor UX given that a file
# might contain thousands of errors.
MAX_DISPLAYED_ERRORS = 5

ROWS_TO_READ_METADATA = 100
DEFAULT_ENCODING = "utf-8"
# cp1252 before latin-1: latin-1 decodes every byte, so it would read the quotes, dashes
# and euro sign of a Windows file (0x80-0x9F) as control characters. It stays last for
# the five bytes cp1252 leaves undefined.
ENCODING_FALLBACKS = ["utf-8", "cp1252", "latin-1"]


def _check_whole_file(file: FileStorage, encoding: str, chunk_size: int) -> None:
    """Raise UnicodeDecodeError if any chunk fails to decode."""
    decoder = codecs.getincrementaldecoder(encoding)()
    file.seek(0)
    while chunk := file.read(chunk_size):
        decoder.decode(chunk)
    decoder.decode(b"", final=True)


class CSVReaderOptions(ReaderOptions, total=False):
    delimiter: str
    column_data_types: dict[str, str]
    column_dates: list[str]
    columns_read: list[str]
    index_column: str
    day_first: bool
    decimal_character: str
    header_row: int
    null_values: list[str]
    rows_to_read: int
    skip_blank_lines: bool
    skip_initial_space: bool
    skip_rows: int


class CSVReader(BaseDataReader):
    def __init__(
        self,
        options: Optional[CSVReaderOptions] = None,
    ) -> None:
        options = options or {}
        super().__init__(
            options=dict(options),
        )

    @staticmethod
    def _detect_encoding(file: FileStorage) -> str:
        """Detect file encoding with progressive sampling"""
        # Try progressively larger samples to improve detection reliability
        sample_sizes = [1024, 8192, 32768, 65536]

        for sample_size in sample_sizes:
            file.seek(0)
            sample = file.read(sample_size)
            if not sample:  # Empty file or reached end
                break
            whole_file = len(sample) < sample_size

            for encoding in ENCODING_FALLBACKS:
                try:
                    sample.decode(encoding)
                    if not whole_file and encoding != "utf-8":
                        _check_whole_file(file, encoding, sample_sizes[-1])
                except UnicodeDecodeError:
                    continue
                # A plain ASCII start says nothing about the rest of the file, so it
                # only counts once the sample is the file; real multi-byte UTF-8 does
                if whole_file or encoding != "utf-8" or not sample.isascii():
                    file.seek(0)
                    return encoding
                break

        # Larger than every sample, and each one read as UTF-8: decide on the whole
        # file, decoded chunk by chunk so that no more than one chunk is in memory
        for encoding in ENCODING_FALLBACKS:
            try:
                _check_whole_file(file, encoding, sample_sizes[-1])
            except UnicodeDecodeError:
                continue
            file.seek(0)
            return encoding
        file.seek(0)
        return DEFAULT_ENCODING

    @staticmethod
    def _select_optimal_engine() -> str:
        """Select the best available CSV parsing engine"""
        try:
            # Check if pyarrow is available as a separate package
            pyarrow_spec = util.find_spec("pyarrow")
            if not pyarrow_spec:
                return "c"

            # Import pyarrow to verify it works properly
            import pyarrow as pa  # noqa: F401

            # Check if pandas has built-in pyarrow support
            pandas_version = str(pd.__version__)
            has_builtin_pyarrow = "pyarrow" in pandas_version

            if has_builtin_pyarrow:
                # Pandas has built-in pyarrow, safer to use c engine
                logger.info("Pandas has built-in pyarrow support, using 'c' engine")
                return "c"
            else:
                # External pyarrow available, can safely use it
                logger.info("Using 'pyarrow' engine for CSV parsing")
                return "pyarrow"

        except ImportError:
            # PyArrow import failed, fall back to c engine
            logger.info("PyArrow not properly installed, falling back to 'c' engine")
            return "c"
        except Exception as ex:
            # Any other error, fall back to c engine
            logger.warning(
                "Error selecting CSV engine: %s, falling back to 'c' engine", ex
            )
            return "c"

    @staticmethod
    def _find_invalid_values_numeric(df: pd.DataFrame, column: str) -> pd.Series:
        """
        Find invalid values for numeric type conversion.

        Identifies rows where values cannot be converted to numeric types using
        pandas to_numeric with error coercing. Returns a boolean mask indicating
        which values are invalid (non-null but unconvertible).

        :param df: DataFrame containing the data
        :param column: Name of the column to check for invalid values

        :return: Boolean Series indicating which rows have invalid
        values for numeric conversion
        """
        converted = pd.to_numeric(df[column], errors="coerce")
        return converted.isna() & df[column].notna()

    @staticmethod
    def _find_invalid_values_non_numeric(
        df: pd.DataFrame, column: str, dtype: str
    ) -> pd.Series:
        """
        Find invalid values for non-numeric type conversion.

        Identifies rows where values cannot be converted to the specified non-numeric
        data type by attempting conversion and catching exceptions. This is used for
        string, categorical, or other non-numeric type conversions.

        :param df: DataFrame containing the data
        :param column: Name of the column to check for invalid values
        :param dtype: Target data type for conversion (e.g., 'string', 'category')

        :return: Boolean Series indicating which rows have
        invalid values for the target type
        """
        invalid_mask = pd.Series([False] * len(df), index=df.index)
        for idx, value in df[column].items():
            if pd.notna(value):
                try:
                    pd.Series([value]).astype(dtype)
                except (ValueError, TypeError):
                    invalid_mask[idx] = True
        return invalid_mask

    @staticmethod
    def _get_error_details(
        df: pd.DataFrame,
        column: str,
        dtype: str,
        invalid_mask: pd.Series,
        kwargs: dict[str, Any],
    ) -> tuple[list[str], int]:
        """
        Get detailed error information for invalid values in type conversion.

        Extracts detailed information about conversion errors, including specific
        invalid values and their line numbers. Limits the number of detailed errors
        shown to avoid overwhelming output while providing total error count.

        :param df: DataFrame containing the data
        :param column: Name of the column with conversion errors
        :param dtype: Target data type that failed conversion
        :param invalid_mask: Boolean mask indicating which rows have invalid values
        :param kwargs: Additional parameters including header row information

        :return: Tuple containing:
            - List of formatted error detail strings (limited by MAX_DISPLAYED_ERRORS)
            - Total count of errors found
        """
        if not invalid_mask.any():
            return [], 0

        invalid_indices = invalid_mask[invalid_mask].index.tolist()
        total_errors = len(invalid_indices)

        error_details = []
        for idx in invalid_indices[:MAX_DISPLAYED_ERRORS]:
            invalid_value = df.loc[idx, column]
            line_number = idx + kwargs.get("header", 0) + 2
            error_details.append(
                "  • Line %s: '%s' cannot be converted to %s"
                % (line_number, invalid_value, dtype)
            )

        return error_details, total_errors

    @staticmethod
    def _create_error_message(
        df: pd.DataFrame,
        column: str,
        dtype: str,
        invalid_mask: pd.Series,
        kwargs: dict[str, Any],
        original_error: Exception,
    ) -> str:
        """
        Create detailed error message for type conversion failure.

        Constructs a comprehensive error message that includes:
        - Column name and target type
        - Total count of errors found
        - Detailed list of first few errors with line numbers and values
        - Summary of remaining errors if exceeding display limit

        :param df: DataFrame containing the data
        :param column: Name of the column that failed conversion
        :param dtype: Target data type that failed
        :param invalid_mask: Boolean mask indicating which rows have invalid values
        :param kwargs: Additional parameters including header information
        :param original_error: Original exception that triggered the error handling

        :return: Formatted error message string ready for display to user
        """
        error_details, total_errors = CSVReader._get_error_details(
            df, column, dtype, invalid_mask, kwargs
        )

        if error_details:
            base_msg = (
                f"Cannot convert column '{column}' to {dtype}. "
                f"Found {total_errors} error(s):"
            )
            detailed_errors = "\n".join(error_details)

            if total_errors > MAX_DISPLAYED_ERRORS:
                remaining = total_errors - MAX_DISPLAYED_ERRORS
                additional_msg = f"\n  ... and {remaining} more error(s)"
                return f"{base_msg}\n{detailed_errors}{additional_msg}"
            else:
                return f"{base_msg}\n{detailed_errors}"
        else:
            return f"Cannot convert column '{column}' to {dtype}. {str(original_error)}"

    @staticmethod
    def _cast_single_column(
        df: pd.DataFrame, column: str, dtype: str, kwargs: dict[str, Any]
    ) -> None:
        """
        Cast a single DataFrame column to the specified data type.

        Attempts to convert a column to the target data type with enhanced error
        handling. For numeric types, uses pandas to_numeric for better performance
        and error detection. If conversion fails, provides detailed
        error messages including specific invalid values and their line numbers.

        :param df: DataFrame to modify (modified in-place)
        :param column: Name of the column to cast
        :param dtype: Target data type (e.g., 'int64', 'float64', 'string')
        :param kwargs: Additional parameters including header row information

        :raises DatabaseUploadFailed: If type conversion fails,
        with detailed error message
        """
        numeric_types = {"int64", "int32", "float64", "float32"}

        try:
            if dtype in numeric_types:
                df[column] = pd.to_numeric(df[column], errors="raise")
                df[column] = df[column].astype(dtype)
            else:
                df[column] = df[column].astype(dtype)
        except (ValueError, TypeError) as ex:
            try:
                if dtype in numeric_types:
                    invalid_mask = CSVReader._find_invalid_values_numeric(df, column)
                else:
                    invalid_mask = CSVReader._find_invalid_values_non_numeric(
                        df, column, dtype
                    )

                error_msg = CSVReader._create_error_message(
                    df, column, dtype, invalid_mask, kwargs, ex
                )
            except Exception:
                error_msg = f"Cannot convert column '{column}' to {dtype}. {str(ex)}"

            raise DatabaseUploadFailed(message=error_msg) from ex

    @staticmethod
    def _cast_column_types(
        df: pd.DataFrame, types: dict[str, str], kwargs: dict[str, Any]
    ) -> pd.DataFrame:
        """
        Cast DataFrame columns to specified types with detailed
        error reporting.

        :param df: DataFrame to cast
        :param types: Dictionary mapping column names to target types
        :param kwargs: Original read_csv kwargs for line number calculation
        :return: DataFrame with casted columns
        :raises DatabaseUploadFailed: If type conversion fails with detailed error info
        """
        for column, dtype in types.items():
            if column not in df.columns:
                continue
            CSVReader._cast_single_column(df, column, dtype, kwargs)
        return df

    @staticmethod
    def _split_types(types: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
        """
        Split column data types into custom and pandas-native types.

        :param types: Dictionary mapping column names to data types
        :return: Tuple of (custom_types, pandas_types) dictionaries
        """
        pandas_types = {
            col: dtype
            for col, dtype in types.items()
            if dtype in ("str", "object", "string")
        }
        custom_types = {
            col: dtype
            for col, dtype in types.items()
            if dtype not in ("str", "object", "string")
        }
        return custom_types, pandas_types

    @staticmethod
    def _read_chunks(file: FileStorage, kwargs: dict[str, Any]) -> list[pd.DataFrame]:
        """
        Read the file chunk by chunk, stopping once ``nrows`` rows are read.

        :param file: The uploaded file
        :param kwargs: pd.read_csv arguments, including ``chunksize``
        :return: The chunks, in file order
        """
        chunks = []
        total_rows = 0
        max_rows = kwargs.get("nrows")
        chunk_iterator = pd.read_csv(
            filepath_or_buffer=file.stream,
            **kwargs,
        )

        for chunk in chunk_iterator:
            # Check if adding this chunk would exceed the row limit
            if max_rows is not None and total_rows + len(chunk) > max_rows:
                # Only take the needed rows from this chunk
                remaining_rows = max_rows - total_rows
                chunks.append(chunk.iloc[:remaining_rows])
                break

            chunks.append(chunk)
            total_rows += len(chunk)

            # Break if we've reached the desired number of rows
            if max_rows is not None and total_rows >= max_rows:
                break

        return chunks

    @staticmethod
    def _column_kind(values: pd.Series) -> Optional[str]:
        """
        Name the kind of data pandas guessed for one column of one chunk.

        Whole and decimal numbers count as one kind, because pd.concat turns
        them into decimals just as a single read would. A column with no values
        in a chunk says nothing about its type, so it returns None.
        """
        dtype = values.dtype
        if pd.api.types.is_bool_dtype(dtype):
            return "bool"
        if pd.api.types.is_numeric_dtype(dtype):
            # pandas reads a column with no values at all as decimals (NaN)
            if dtype.kind == "f" and values.isna().all():
                return None
            return "number"
        if pd.api.types.is_datetime64_any_dtype(dtype):
            # A blank chunk has no time zone, so it can't disagree with one
            if values.isna().all():
                return None
            tz = getattr(dtype, "tz", None)
            return f"date {tz}" if tz else "date"
        if pd.api.types.is_object_dtype(dtype):
            # True/False with blanks is read as an object column
            inferred = pd.api.types.infer_dtype(values, skipna=True)
            if inferred == "empty":
                return None
            if inferred == "boolean":
                return "bool"
        return "text"

    @staticmethod
    def _find_mixed_columns(chunks: list[pd.DataFrame]) -> set[Any]:
        """
        Find the columns whose type pandas guessed differently in different
        chunks, for example numbers in the first 1,000 rows and text later on.

        :param chunks: The chunks read from the file
        :return: The names of those columns (the index column included)
        """
        kinds: dict[Any, set[str]] = {}
        for chunk in chunks:
            columns = list(chunk.items())
            if chunk.index.name is not None and not isinstance(
                chunk.index, pd.MultiIndex
            ):
                columns.append((chunk.index.name, chunk.index.to_series()))
            for name, values in columns:
                if (kind := CSVReader._column_kind(values)) is not None:
                    kinds.setdefault(name, set()).add(kind)
        return {name for name, found in kinds.items() if len(found) > 1}

    @staticmethod
    def _guess_date_formats(
        file: FileStorage, kwargs: dict[str, Any]
    ) -> dict[str, str]:
        """
        Guess the format of each date column from its first value, as a single
        pd.read_csv call does, so that every chunk uses that one format.

        Without this, each chunk guesses from its own first value: a chunk
        whose days are all 12 or less is read month first, and the next chunk
        day first, which swaps day and month without any error.

        Only the date columns are read, as text and chunk by chunk, until each
        one has a value, so a date column that is empty at the top of the file
        still gets a format.

        :param file: The uploaded file; it is put back where it was
        :param kwargs: pd.read_csv arguments, including ``chunksize``
        :return: A format for each date column that has one
        """
        date_columns = kwargs.get("parse_dates") or []
        if not date_columns:
            return {}

        sample_kwargs = {
            key: value
            for key, value in kwargs.items()
            if key not in ("iterator", "parse_dates", "index_col", "usecols")
        }
        sample_kwargs["dtype"] = "str"
        sample_kwargs["usecols"] = lambda column: column in date_columns
        start = file.stream.tell()

        formats = {}
        missing = list(date_columns)
        with pd.read_csv(filepath_or_buffer=file.stream, **sample_kwargs) as reader:
            for chunk in reader:
                for column in list(missing):
                    if column not in chunk.columns:
                        missing.remove(column)
                        continue
                    values = chunk[column].dropna()
                    if values.empty:
                        continue
                    missing.remove(column)
                    if date_format := guess_datetime_format(
                        values.iloc[0], dayfirst=kwargs.get("dayfirst", False)
                    ):
                        formats[column] = date_format
                if not missing:
                    break
        file.seek(start)
        return formats

    @staticmethod
    def _read_csv_in_chunks(file: FileStorage, kwargs: dict[str, Any]) -> pd.DataFrame:
        """
        Read a large file in chunks to keep memory low, while giving every
        column the same type a single pd.read_csv call would give it.

        pandas guesses column types and date formats separately for each chunk.
        So every date column gets the one format guessed from its first value,
        and if a column still comes out as text in some chunks and as numbers
        or dates in others (``007`` read as ``7``), the file is read again
        with that column as text, which is what a single read gives.

        :param file: The uploaded file
        :param kwargs: pd.read_csv arguments, including ``chunksize``
        :return: The whole file as one DataFrame
        """
        # Work on a copy, so a retry with another encoding gets the original
        # arguments back
        chunk_kwargs = dict(kwargs)
        start = file.stream.tell()
        if date_formats := CSVReader._guess_date_formats(file, kwargs):
            chunk_kwargs["date_format"] = date_formats

        chunks = CSVReader._read_chunks(file, chunk_kwargs)
        if mixed_columns := CSVReader._find_mixed_columns(chunks):
            logger.info(
                "Columns %s have different types in different chunks; "
                "reading the file again with them as text",
                sorted(map(str, mixed_columns)),
            )
            chunks = []  # Let the first read be freed before the second one
            file.seek(start)
            text_types = dict.fromkeys(mixed_columns, "str")
            chunk_kwargs["dtype"] = {**text_types, **(chunk_kwargs.get("dtype") or {})}
            if chunk_kwargs.get("parse_dates"):
                chunk_kwargs["parse_dates"] = [
                    column
                    for column in chunk_kwargs["parse_dates"]
                    if column not in mixed_columns
                ]
            chunks = CSVReader._read_chunks(file, chunk_kwargs)

        try:
            df = pd.concat(chunks, ignore_index=False)
        except Exception as ex:
            logger.warning(
                "Error concatenating CSV chunks: %s. "
                "This may be due to inconsistent date parsing "
                "across chunks.",
                str(ex),
            )
            raise

        # A blank chunk of a date column has no time zone, so joining it with
        # chunks that have one gives an object column. Unlike pd.to_datetime
        # with errors="coerce", this keeps any text that isn't a date.
        for column in kwargs.get("parse_dates") or []:
            if column in df.columns and pd.api.types.is_object_dtype(df[column]):
                df[column] = df[column].infer_objects()

        # When using chunking, we need to reset and rebuild the index
        index_col = kwargs.get("index_col")
        if isinstance(index_col, str):
            # The index was already set by pandas during read_csv
            # Just need to ensure it's properly named after concatenation
            df.index.name = index_col
        return df

    @staticmethod
    def _read_csv(  # noqa: C901
        file: FileStorage,
        kwargs: dict[str, Any],
    ) -> pd.DataFrame:
        encoding = kwargs.get("encoding", DEFAULT_ENCODING)
        requested_types = kwargs.get("dtype")

        # PyArrow engine doesn't support iterator/chunksize/nrows
        # It also has known issues with date parsing and missing values
        # Default to "c" engine for stability
        has_unsupported_options = (
            "chunksize" in kwargs
            or "iterator" in kwargs
            or kwargs.get("nrows") is not None
            or kwargs.get("parse_dates")  # Has bugs with multiple date columns
            or kwargs.get("na_values")  # Has bugs with missing value handling
        )

        # Use PyArrow engine if feature flag is enabled and options are compatible
        if (
            is_feature_enabled("CSV_UPLOAD_PYARROW_ENGINE")
            and not has_unsupported_options
        ):
            kwargs["engine"] = CSVReader._select_optimal_engine()
        else:
            # Default to c engine for reliability
            kwargs["engine"] = "c"

        kwargs["low_memory"] = False

        try:
            types = None
            if "dtype" in kwargs and kwargs["dtype"]:
                custom_types, pandas_types = CSVReader._split_types(kwargs["dtype"])
                if pandas_types:
                    kwargs["dtype"] = pandas_types
                else:
                    kwargs.pop("dtype", None)

                # Custom types for our manual casting
                types = custom_types if custom_types else None

            if "chunksize" in kwargs:
                df = CSVReader._read_csv_in_chunks(file, kwargs)
            else:
                df = pd.read_csv(
                    filepath_or_buffer=file.stream,
                    **kwargs,
                )

            if types:
                df = CSVReader._cast_column_types(df, types, kwargs)

            return df
        except DatabaseUploadFailed:
            raise
        except UnicodeDecodeError as ex:
            if encoding != DEFAULT_ENCODING:
                raise DatabaseUploadFailed(
                    message=_("Parsing error: %(error)s", error=str(ex))
                ) from ex

            file.seek(0)
            detected_encoding = CSVReader._detect_encoding(file)
            if detected_encoding != encoding:
                kwargs["encoding"] = detected_encoding
                # The numeric types were split out of ``dtype`` above, so put the
                # requested types back or the retry would silently skip the cast.
                kwargs["dtype"] = requested_types
                return CSVReader._read_csv(file, kwargs)
            raise DatabaseUploadFailed(
                message=_("Parsing error: %(error)s", error=str(ex))
            ) from ex
        except (
            pd.errors.ParserError,
            pd.errors.EmptyDataError,
            ValueError,
        ) as ex:
            raise DatabaseUploadFailed(
                message=_("Parsing error: %(error)s", error=str(ex))
            ) from ex
        except Exception as ex:
            raise DatabaseUploadFailed(_("Error reading CSV file")) from ex

    def file_to_dataframe(self, file: FileStorage) -> pd.DataFrame:
        """
        Read CSV file into a DataFrame

        :return: pandas DataFrame
        :throws DatabaseUploadFailed: if there is an error reading the file
        """
        rows_to_read = self._options.get("rows_to_read")
        chunk_size = current_app.config.get("READ_CSV_CHUNK_SIZE", 1000)

        use_chunking = rows_to_read is None or rows_to_read > chunk_size * 2

        kwargs = {
            "encoding": self._options.get("encoding", DEFAULT_ENCODING),
            "header": self._options.get("header_row", 0),
            "decimal": self._options.get("decimal_character", "."),
            "index_col": self._options.get("index_column"),
            "dayfirst": self._options.get("day_first", False),
            "keep_default_na": not self._options.get("null_values"),
            "usecols": (
                self._options.get("columns_read")
                if self._options.get("columns_read")  # None if an empty list
                else None
            ),
            "na_values": (
                self._options.get("null_values")
                if self._options.get("null_values")  # None if an empty list
                else None
            ),
            "nrows": rows_to_read,
            "parse_dates": self._options.get("column_dates"),
            "sep": self._options.get("delimiter", ","),
            "skip_blank_lines": self._options.get("skip_blank_lines", False),
            "skipinitialspace": self._options.get("skip_initial_space", False),
            "skiprows": self._options.get("skip_rows", 0),
            "dtype": (
                self._options.get("column_data_types")
                if self._options.get("column_data_types")
                else None
            ),
            "cache_dates": True,
        }

        if use_chunking:
            kwargs["chunksize"] = chunk_size
            kwargs["iterator"] = True

        return self._read_csv(file, kwargs)

    def file_metadata(self, file: FileStorage) -> FileMetadata:
        """
        Get metadata from a CSV file

        :return: FileMetadata
        :throws DatabaseUploadFailed: if there is an error reading the file
        """
        kwargs = {
            "nrows": ROWS_TO_READ_METADATA,
            "header": self._options.get("header_row", 0),
            "sep": self._options.get("delimiter", ","),
            "encoding": self._options.get("encoding", DEFAULT_ENCODING),
            "low_memory": False,
        }
        df = self._read_csv(file, kwargs)
        return {
            "items": [
                {
                    "column_names": df.columns.tolist(),
                    "sheet_name": None,
                }
            ]
        }
