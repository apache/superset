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
import io
from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from werkzeug.datastructures import FileStorage

from superset.commands.database.exceptions import DatabaseUploadFailed
from superset.commands.database.uploaders.csv_reader import CSVReader, CSVReaderOptions
from tests.unit_tests.fixtures.common import create_csv_file

CSV_DATA = [
    ["Name", "Age", "City", "Birth"],
    ["name1", "30", "city1", "1990-02-01"],
    ["name2", "25", "city2", "1995-02-01"],
    ["name3", "20", "city3", "2000-02-01"],
]

CSV_DATA_CHANGED_HEADER = [
    ["name1", "30", "city1", "1990-02-01"],
    ["Name", "Age", "City", "Birth"],
    ["name2", "25", "city2", "1995-02-01"],
    ["name3", "20", "city3", "2000-02-01"],
]

CSV_DATA_WITH_NULLS = [
    ["Name", "Age", "City", "Birth"],
    ["name1", "N/A", "city1", "1990-02-01"],
    ["name2", "25", "None", "1995-02-01"],
    ["name3", "20", "city3", "2000-02-01"],
]

CSV_DATA_DAY_FIRST = [
    ["Name", "Age", "City", "Birth"],
    ["name1", "30", "city1", "01-02-1990"],
]

CSV_DATA_DECIMAL_CHAR = [
    ["Name", "Age", "City", "Birth"],
    ["name1", "30,1", "city1", "1990-02-01"],
]

CSV_DATA_SKIP_INITIAL_SPACE = [
    ["         Name", "Age", "City", "Birth"],
    ["      name1", "30", "city1", "1990-02-01"],
]


@pytest.mark.parametrize(
    "file, options, expected_cols, expected_values",
    [
        (
            create_csv_file(CSV_DATA),
            CSVReaderOptions(),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30, "city1", "1990-02-01"],
                ["name2", 25, "city2", "1995-02-01"],
                ["name3", 20, "city3", "2000-02-01"],
            ],
        ),
        (
            create_csv_file(CSV_DATA, delimiter="|"),
            CSVReaderOptions(delimiter="|"),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30, "city1", "1990-02-01"],
                ["name2", 25, "city2", "1995-02-01"],
                ["name3", 20, "city3", "2000-02-01"],
            ],
        ),
        (
            create_csv_file(CSV_DATA),
            CSVReaderOptions(
                columns_read=["Name", "Age"],
            ),
            ["Name", "Age"],
            [
                ["name1", 30],
                ["name2", 25],
                ["name3", 20],
            ],
        ),
        (
            create_csv_file(CSV_DATA),
            CSVReaderOptions(
                columns_read=["Name", "Age"],
                column_data_types={"Age": "float"},
            ),
            ["Name", "Age"],
            [
                ["name1", 30.0],
                ["name2", 25.0],
                ["name3", 20.0],
            ],
        ),
        (
            create_csv_file(CSV_DATA),
            CSVReaderOptions(
                columns_read=[],
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30, "city1", "1990-02-01"],
                ["name2", 25, "city2", "1995-02-01"],
                ["name3", 20, "city3", "2000-02-01"],
            ],
        ),
        (
            create_csv_file(CSV_DATA),
            CSVReaderOptions(
                columns_read=[],
                column_data_types={"Age": "float"},
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30.0, "city1", "1990-02-01"],
                ["name2", 25.0, "city2", "1995-02-01"],
                ["name3", 20.0, "city3", "2000-02-01"],
            ],
        ),
        (
            create_csv_file(CSV_DATA),
            CSVReaderOptions(
                rows_to_read=1,
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30.0, "city1", "1990-02-01"],
            ],
        ),
        (
            create_csv_file(CSV_DATA),
            CSVReaderOptions(
                rows_to_read=1,
                columns_read=["Name", "Age"],
            ),
            ["Name", "Age"],
            [
                ["name1", 30.0],
            ],
        ),
        (
            create_csv_file(CSV_DATA),
            CSVReaderOptions(
                skip_rows=1,
            ),
            ["name1", "30", "city1", "1990-02-01"],
            [
                ["name2", 25.0, "city2", "1995-02-01"],
                ["name3", 20.0, "city3", "2000-02-01"],
            ],
        ),
        (
            create_csv_file(CSV_DATA),
            CSVReaderOptions(
                column_dates=["Birth"],
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30, "city1", datetime(1990, 2, 1, 0, 0)],
                ["name2", 25, "city2", datetime(1995, 2, 1, 0, 0)],
                ["name3", 20, "city3", datetime(2000, 2, 1, 0, 0)],
            ],
        ),
        (
            create_csv_file(CSV_DATA_CHANGED_HEADER),
            CSVReaderOptions(
                header_row=1,
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name2", 25, "city2", "1995-02-01"],
                ["name3", 20, "city3", "2000-02-01"],
            ],
        ),
        (
            create_csv_file(CSV_DATA_WITH_NULLS),
            CSVReaderOptions(
                null_values=["N/A", "None"],
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", np.nan, "city1", "1990-02-01"],
                ["name2", 25.0, np.nan, "1995-02-01"],
                ["name3", 20.0, "city3", "2000-02-01"],
            ],
        ),
        (
            create_csv_file(CSV_DATA_DAY_FIRST),
            CSVReaderOptions(
                day_first=False,
                column_dates=["Birth"],
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30, "city1", datetime(1990, 1, 2, 0, 0)],
            ],
        ),
        (
            create_csv_file(CSV_DATA_DAY_FIRST),
            CSVReaderOptions(
                day_first=True,
                column_dates=["Birth"],
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30, "city1", datetime(1990, 2, 1, 0, 0)],
            ],
        ),
        (
            create_csv_file(CSV_DATA_DECIMAL_CHAR),
            CSVReaderOptions(
                decimal_character=",",
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30.1, "city1", "1990-02-01"],
            ],
        ),
        (
            create_csv_file(CSV_DATA_SKIP_INITIAL_SPACE),
            CSVReaderOptions(
                skip_initial_space=True,
            ),
            ["Name", "Age", "City", "Birth"],
            [
                ["name1", 30, "city1", "1990-02-01"],
            ],
        ),
    ],
)
def test_csv_reader_file_to_dataframe(file, options, expected_cols, expected_values):
    csv_reader = CSVReader(
        options=options,
    )
    df = csv_reader.file_to_dataframe(file)
    assert df.columns.tolist() == expected_cols
    actual_values = df.values.tolist()
    for i in range(len(expected_values)):
        for j in range(len(expected_values[i])):
            expected_val = expected_values[i][j]
            actual_val = actual_values[i][j]

            # Check if both values are NaN
            if isinstance(expected_val, float) and isinstance(actual_val, float):
                assert np.isnan(expected_val) == np.isnan(actual_val)
            else:
                assert expected_val == actual_val
    file.close()


def test_csv_reader_index_column():
    csv_reader = CSVReader(
        options=CSVReaderOptions(index_column="Name"),
    )
    df = csv_reader.file_to_dataframe(create_csv_file(CSV_DATA))
    assert df.index.name == "Name"


def test_csv_reader_wrong_index_column():
    csv_reader = CSVReader(
        options=CSVReaderOptions(index_column="wrong"),
    )
    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(CSV_DATA))
    assert str(ex.value) == "Parsing error: Index wrong invalid"


def test_csv_reader_broken_file_no_columns():
    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file([""]))
    assert str(ex.value) == "Parsing error: No columns to parse from file"


def test_csv_reader_wrong_columns_to_read():
    csv_reader = CSVReader(
        options=CSVReaderOptions(columns_read=["xpto"]),
    )
    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(CSV_DATA))
    assert str(ex.value) == (
        "Parsing error: Usecols do not match columns, "
        "columns expected but not found: ['xpto']"
    )


def test_csv_reader_invalid_file():
    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(
            FileStorage(
                io.StringIO("c1,c2,c3\na,b,c\n1,2,3,4,5,6,7\n1,2,3"), filename=""
            )
        )
    assert str(ex.value) == (
        "Parsing error: Error tokenizing data. C error:"
        " Expected 3 fields in line 3, saw 7\n"
    )


def test_csv_reader_invalid_encoding():
    """Test that encoding detection automatically handles problematic encoding."""
    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    binary_data = b"col1,col2,col3\nv1,v2,\xba\nv3,v4,v5\n"
    # The new encoding detection should automatically handle this
    df = csv_reader.file_to_dataframe(FileStorage(io.BytesIO(binary_data)))
    assert df.columns.tolist() == ["col1", "col2", "col3"]
    assert len(df) == 2  # Should have 2 data rows


def test_csv_reader_encoding_detection_latin1():
    """Test automatic encoding detection for Latin-1 encoded files."""
    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    # Create a Latin-1 encoded file with special characters
    binary_data = "col1,col2,col3\nCafé,Résumé,naïve\n".encode("latin-1")
    df = csv_reader.file_to_dataframe(FileStorage(io.BytesIO(binary_data)))
    assert df.columns.tolist() == ["col1", "col2", "col3"]
    assert df.values.tolist() == [["Café", "Résumé", "naïve"]]


def test_csv_reader_encoding_detection_iso88591():
    """Test automatic encoding detection for ISO-8859-1 encoded files."""
    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    # Create an ISO-8859-1 encoded file with special characters
    binary_data = "col1,col2\nCafé,naïve\n".encode("iso-8859-1")
    df = csv_reader.file_to_dataframe(FileStorage(io.BytesIO(binary_data)))
    assert df.columns.tolist() == ["col1", "col2"]
    assert df.values.tolist() == [["Café", "naïve"]]


def test_csv_reader_encoding_detection_cp1252_punctuation():
    """Windows-1252 quotes, dashes and euro signs are read as those characters."""
    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    binary_data = "name,note\nShop,“Best” – 5 €\n".encode("cp1252")
    df = csv_reader.file_to_dataframe(FileStorage(io.BytesIO(binary_data)))
    assert df.values.tolist() == [["Shop", "“Best” – 5 €"]]


def test_csv_reader_encoding_detection_past_an_ascii_start():
    """A file that starts in plain ASCII is still detected by its later bytes."""
    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    for rows in (200, 7000):  # past the first sample, and past the largest one
        content = "name,city\n" + "Anna,Berlin\n" * rows + "José,München\n"
        df = csv_reader.file_to_dataframe(
            FileStorage(io.BytesIO(content.encode("cp1252")))
        )
        assert len(df) == rows + 1
        assert df.values.tolist()[-1] == ["José", "München"]


def test_csv_reader_encoding_detection_reads_large_files_in_chunks():
    """Detection past the largest sample never reads the whole file at once."""
    content = "name,city\n" + "Anna,Berlin\n" * 7000 + "José,München\n"
    file = FileStorage(io.BytesIO(content.encode("cp1252")))
    original_read = file.read
    read_sizes = []

    def track_read(size=-1):
        read_sizes.append(size)
        return original_read(size)

    file.read = track_read

    assert CSVReader._detect_encoding(file) == "cp1252"
    assert read_sizes
    assert all(0 < size <= 65536 for size in read_sizes)


def test_csv_reader_encoding_detection_keeps_utf8_start_with_stray_byte():
    """A file whose start is real UTF-8 is not re-read as cp1252 over one bad byte."""
    content = (
        "name,city\nJosé,München\n".encode() + b"Anna,Berlin\n" * 200 + b"Bob,Caf\xe9\n"
    )
    file = FileStorage(io.BytesIO(content))

    assert CSVReader._detect_encoding(file) == "utf-8"


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1"])
def test_csv_reader_column_types_kept_for_detected_encoding(encoding: str) -> None:
    """Requested column types apply whichever encoding the file turns out to use."""
    csv_reader = CSVReader(
        options=CSVReaderOptions(
            column_data_types={"code": "string", "amount": "float64"}
        ),
    )
    binary_data = "city,code,amount\nSão Paulo,007,10\nMünchen,008,20\n".encode(
        encoding
    )

    df = csv_reader.file_to_dataframe(FileStorage(io.BytesIO(binary_data)))

    assert df["amount"].dtype == "float64"
    assert df.values.tolist() == [["São Paulo", "007", 10.0], ["München", "008", 20.0]]


@pytest.mark.parametrize("encoding", ["utf-8", "latin-1"])
def test_csv_reader_invalid_value_reported_for_detected_encoding(encoding: str) -> None:
    """A value that does not fit its column type fails in any encoding."""
    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"amount": "int64"}),
    )
    binary_data = "city,amount\nSão Paulo,10\nMünchen,oops\n".encode(encoding)

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(FileStorage(io.BytesIO(binary_data)))

    assert "Cannot convert column 'amount' to int64" in str(ex.value)
    assert "Line 3: 'oops'" in str(ex.value)


def test_csv_reader_explicit_encoding():
    """Test that explicit encoding is respected."""
    csv_reader = CSVReader(
        options=CSVReaderOptions(encoding="latin-1"),
    )
    # Create a Latin-1 encoded file
    binary_data = "col1,col2\nCafé,naïve\n".encode("latin-1")
    df = csv_reader.file_to_dataframe(FileStorage(io.BytesIO(binary_data)))
    assert df.columns.tolist() == ["col1", "col2"]
    assert df.values.tolist() == [["Café", "naïve"]]


def test_csv_reader_encoding_detection_failure():
    """Test that undecodable files raise appropriate error."""
    csv_reader = CSVReader(
        options=CSVReaderOptions(encoding="ascii"),  # Force ASCII encoding
    )
    # Create data that can't be decoded as ASCII
    binary_data = b"col1,col2\n\xff\xfe,test\n"
    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(FileStorage(io.BytesIO(binary_data)))
    assert "Parsing error" in str(ex.value)


def test_csv_reader_file_metadata():
    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    file = create_csv_file(CSV_DATA)
    metadata = csv_reader.file_metadata(file)
    assert metadata == {
        "items": [
            {"column_names": ["Name", "Age", "City", "Birth"], "sheet_name": None}
        ]
    }
    file.close()

    file = create_csv_file(CSV_DATA, delimiter="|")
    csv_reader = CSVReader(
        options=CSVReaderOptions(delimiter="|"),
    )
    metadata = csv_reader.file_metadata(file)
    assert metadata == {
        "items": [
            {"column_names": ["Name", "Age", "City", "Birth"], "sheet_name": None}
        ]
    }
    file.close()


def test_csv_reader_file_metadata_invalid_file():
    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_metadata(
            FileStorage(io.StringIO("c1,c2,c3\na,b,c\n1,2,3,4,5,6,7\n1,2,3"))
        )
    assert str(ex.value) == (
        "Parsing error: Error tokenizing data. C error:"
        " Expected 3 fields in line 3, saw 7\n"
    )


def test_csv_reader_integer_in_float_column():
    csv_data = [
        ["Name", "Score", "City"],
        ["name1", 25.5, "city1"],
        ["name2", 25, "city2"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"Score": "float"})
    )

    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))

    assert df.shape == (2, 3)
    assert df["Score"].dtype == "float64"


def test_csv_reader_object_type_auto_inferring():
    # this case below won't raise a error
    csv_data = [
        ["Name", "id", "City"],
        ["name1", 25.5, "city1"],
        ["name2", 15, "city2"],
        ["name3", 123456789086, "city3"],
        ["name4", "abc", "city4"],
        ["name5", 4.75, "city5"],
    ]

    csv_reader = CSVReader()

    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))

    assert df.shape == (5, 3)
    # pandas automatically infers the type if column_data_types is not informed
    # if there's only one string in the column it converts the whole column to string
    assert df["id"].dtype == "str"


def test_csv_reader_float_type_auto_inferring():
    csv_data = [
        ["Name", "id", "City"],
        ["name1", "25", "city1"],
        ["name2", "15", "city2"],
        ["name3", "123456789086", "city3"],
        ["name5", "4.75", "city5"],
    ]

    csv_reader = CSVReader()

    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))

    assert df.shape == (4, 3)
    # The type here is automatically inferred to float due to 4.75 value
    assert df["id"].dtype == "float64"


def test_csv_reader_int_type_auto_inferring():
    csv_data = [
        ["Name", "id", "City"],
        ["name1", "0", "city1"],
        ["name2", "15", "city2"],
        ["name3", "123456789086", "city3"],
        ["name5", "45", "city5"],
    ]

    csv_reader = CSVReader()

    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))

    assert df.shape == (4, 3)
    assert df["id"].dtype == "int64"


def test_csv_reader_bigint_type_auto_inferring():
    csv_data = [
        ["Name", "id", "City"],
        ["name1", "9223372036854775807", "city1"],
        ["name2", "9223372036854775806", "city2"],
        ["name3", "1234567890123456789", "city3"],
        ["name4", "0", "city4"],
        ["name5", "-9223372036854775808", "city5"],
    ]

    csv_reader = CSVReader()

    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))

    assert df.shape == (5, 3)
    assert df["id"].dtype == "int64"
    assert df.iloc[0]["id"] == 9223372036854775807
    assert df.iloc[4]["id"] == -9223372036854775808


def test_csv_reader_int_typing():
    csv_data = [
        ["Name", "id", "City"],
        ["name1", "0", "city1"],
        ["name2", "15", "city2"],
        ["name3", "123456789086", "city3"],
        ["name5", "45", "city5"],
    ]

    csv_reader = CSVReader(options=CSVReaderOptions(column_data_types={"id": "int"}))

    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))

    assert df.shape == (4, 3)
    assert df["id"].dtype == "int64"


def test_csv_reader_float_typing():
    csv_data = [
        ["Name", "score", "City"],
        ["name1", "0", "city1"],
        ["name2", "15.3", "city2"],
        ["name3", "45", "city3"],
        ["name5", "23.1342", "city5"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"score": "float"})
    )

    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))

    assert df.shape == (4, 3)
    assert df["score"].dtype == "float64"


def test_csv_reader_multiple_errors_display():
    """Test that multiple errors are displayed with proper formatting."""
    csv_data = [
        ["Name", "Age", "Score"],
        ["Alice", "25", "95.5"],
        ["Bob", "invalid1", "87.2"],
        ["Charlie", "invalid2", "92.1"],
        ["Diana", "invalid3", "88.5"],
        ["Eve", "invalid4", "90.0"],
        ["Frank", "30", "85.5"],
    ]

    csv_reader = CSVReader(options=CSVReaderOptions(column_data_types={"Age": "int64"}))

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Age' to int64" in error_msg
    assert "Found 4 error(s):" in error_msg
    assert "Line 3: 'invalid1' cannot be converted to int64" in error_msg
    assert "Line 4: 'invalid2' cannot be converted to int64" in error_msg
    assert "Line 5: 'invalid3' cannot be converted to int64" in error_msg
    assert "Line 6: 'invalid4' cannot be converted to int64" in error_msg
    # With MAX_DISPLAYED_ERRORS = 5, all 4 errors should be shown without truncation
    assert "and" not in error_msg or "more error(s)" not in error_msg


def test_csv_reader_non_numeric_in_integer_column():
    csv_data = [
        ["Name", "Age", "City"],
        ["name1", "abc", "city1"],
        ["name2", "25", "city2"],
    ]

    csv_reader = CSVReader(options=CSVReaderOptions(column_data_types={"Age": "int64"}))

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Age' to int64" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 2: 'abc' cannot be converted to int64" in error_msg


def test_csv_reader_non_numeric_in_float_column():
    csv_data = [
        ["Name", "Score", "City"],
        ["name1", "5.3", "city1"],
        ["name2", "25.5", "city2"],
        ["name3", "24.5", "city3"],
        ["name4", "1.0", "city4"],
        ["name5", "one point five", "city5"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"Score": "float64"})
    )

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Score' to float64" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 6: 'one point five' cannot be converted to float64" in error_msg


def test_csv_reader_improved_error_detection_int32():
    """Test improved error detection for int32 type casting."""
    csv_data = [
        ["Name", "ID", "City"],
        ["name1", "123", "city1"],
        ["name2", "456", "city2"],
        ["name3", "not_a_number", "city3"],
        ["name4", "789", "city4"],
    ]

    csv_reader = CSVReader(options=CSVReaderOptions(column_data_types={"ID": "int32"}))

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'ID' to int32" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 4: 'not_a_number' cannot be converted to int32" in error_msg


def test_csv_reader_improved_error_detection_float32():
    """Test improved error detection for float32 type casting."""
    csv_data = [
        ["Name", "Score", "City"],
        ["name1", "1.5", "city1"],
        ["name2", "2.7", "city2"],
        ["name3", "invalid_float", "city3"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"Score": "float32"})
    )

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Score' to float32" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 4: 'invalid_float' cannot be converted to float32" in error_msg


def test_csv_reader_error_detection_with_header_row():
    """Test that line numbers are correctly calculated with custom header row."""
    csv_data = [
        ["skip_this_row", "skip", "skip"],
        ["Name", "Age", "City"],
        ["name1", "25", "city1"],
        ["name2", "invalid_age", "city2"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(header_row=1, column_data_types={"Age": "int"})
    )

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Age' to int" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 4: 'invalid_age' cannot be converted to int" in error_msg


def test_csv_reader_error_detection_first_row_error():
    """Test error detection when the first data row has the error."""

    csv_data = [
        ["Name", "Age", "City"],
        ["name1", "not_a_number", "city1"],
        ["name2", "25", "city2"],
    ]

    csv_reader = CSVReader(options=CSVReaderOptions(column_data_types={"Age": "int64"}))

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Age' to int64" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 2: 'not_a_number' cannot be converted to int64" in error_msg


def test_csv_reader_error_detection_missing_column():
    """Test that missing columns are handled gracefully."""
    csv_data = [
        ["Name", "City"],
        ["name1", "city1"],
        ["name2", "city2"],
    ]

    # Try to cast a column that doesn't exist
    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"NonExistent": "int64"})
    )

    # Should not raise an error for missing columns
    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))
    assert df.shape == (2, 2)
    assert df.columns.tolist() == ["Name", "City"]


def test_csv_reader_error_detection_mixed_valid_invalid():
    csv_data = [
        ["Name", "Score", "City"],
        ["name1", "95.5", "city1"],
        ["name2", "87.2", "city2"],
        ["name3", "92.1", "city3"],
        ["name4", "eighty-five", "city4"],
        ["name5", "78.9", "city5"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"Score": "float64"})
    )

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Score' to float64" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 5: 'eighty-five' cannot be converted to float64" in error_msg


def test_csv_reader_error_detection_multiple_invalid_values():
    """Test error detection with multiple invalid values showing first 5 + count."""
    csv_data = [
        ["Name", "Score", "City"],
        ["name1", "95.5", "city1"],
        ["name2", "87.2", "city2"],
        ["name3", "92.1", "city3"],
        ["name4", "eighty-five", "city4"],
        ["name4", "eighty-one", "city4"],
        ["name4", "eighty", "city4"],
        ["name4", "one", "city4"],
        ["name4", "two", "city4"],
        ["name4", "three", "city4"],
        ["name5", "78.9", "city5"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"Score": "float64"})
    )

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Score' to float64" in error_msg
    assert "Found 6 error(s):" in error_msg
    assert "Line 5: 'eighty-five' cannot be converted to float64" in error_msg
    assert "Line 6: 'eighty-one' cannot be converted to float64" in error_msg
    assert "Line 7: 'eighty' cannot be converted to float64" in error_msg
    assert "Line 8: 'one' cannot be converted to float64" in error_msg
    assert "Line 9: 'two' cannot be converted to float64" in error_msg
    assert "and 1 more error(s)" in error_msg


def test_csv_reader_error_detection_non_numeric_types():
    """Test error detection for non-numeric type casting."""
    csv_data = [
        ["Name", "Status", "City"],
        ["name1", "active", "city1"],
        ["name2", "inactive", "city2"],
        ["name3", 123, "city3"],  # This should cause an error when casting to string
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"Status": "string"})
    )

    # For non-numeric types, the error detection should still work
    # but might have different behavior depending on pandas version
    try:
        df = csv_reader.file_to_dataframe(create_csv_file(csv_data))
        # If no error is raised, the conversion succeeded
        assert df["Status"].dtype == "string"
    except DatabaseUploadFailed as ex:
        # If an error is raised, it should have proper formatting
        error_msg = str(ex.value)
        assert "Cannot convert" in error_msg
        assert "Status" in error_msg


def test_csv_reader_error_detection_with_null_values():
    csv_data = [
        ["Name", "Age", "City"],
        ["name1", "25", "city1"],
        ["name2", "", "city2"],
        ["name3", "invalid_age", "city3"],
    ]

    csv_reader = CSVReader(options=CSVReaderOptions(column_data_types={"Age": "int64"}))

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Age' to int64" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 4: 'invalid_age' cannot be converted to int64" in error_msg


def test_csv_reader_successful_numeric_conversion():
    csv_data = [
        ["Name", "Age", "Score", "ID"],
        ["name1", "25", "95.5", "1001"],
        ["name2", "30", "87.2", "1002"],
        ["name3", "35", "92.1", "1003"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(
            column_data_types={
                "Age": "int64",
                "Score": "float64",
                "ID": "int32",
            }
        )
    )

    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))

    assert df.shape == (3, 4)
    assert df["Age"].dtype == "int64"
    assert df["Score"].dtype == "float64"
    assert df["ID"].dtype == "int32"
    assert df.iloc[0]["Age"] == 25
    assert df.iloc[0]["Score"] == 95.5
    assert df.iloc[0]["ID"] == 1001


def test_csv_reader_successful_string_conversion_with_floats():
    csv_data = [
        ["id"],
        [1439403621518935563],
        [42286989],
        [1413660691875593351],
        [8.26839e17],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(
            column_data_types={
                "id": "str",
            }
        )
    )

    df = csv_reader.file_to_dataframe(create_csv_file(csv_data))

    assert df.shape == (4, 1)
    assert df["id"].dtype == "str"
    assert df.iloc[0]["id"] == "1439403621518935563"
    assert df.iloc[1]["id"] == "42286989"
    assert df.iloc[2]["id"] == "1413660691875593351"
    assert df.iloc[3]["id"] == "8.26839e+17"


def test_csv_reader_error_detection_improvements_summary():
    csv_data_with_custom_header = [
        ["metadata_row", "skip", "this"],
        ["Name", "Age", "Score"],
        ["Alice", "25", "95.5"],
        ["Bob", "invalid_age", "87.2"],
        ["Charlie", "30", "92.1"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(
            header_row=1, column_data_types={"Age": "int64", "Score": "float64"}
        )
    )

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data_with_custom_header))

    error_msg = str(ex.value)
    assert "Cannot convert column 'Age' to int64" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 4: 'invalid_age' cannot be converted to int64" in error_msg

    # Test case 2: Multiple type errors - Age comes first alphabetically
    csv_data_multiple_errors = [
        ["Name", "Age", "Score"],
        ["Alice", "25", "95.5"],
        ["Bob", "invalid_age", "invalid_score"],  # Error in both columns (line 3)
        ["Charlie", "30", "92.1"],
    ]

    csv_reader = CSVReader(
        options=CSVReaderOptions(column_data_types={"Age": "int64", "Score": "float64"})
    )

    with pytest.raises(DatabaseUploadFailed) as ex:
        csv_reader.file_to_dataframe(create_csv_file(csv_data_multiple_errors))

    error_msg = str(ex.value)
    # Should catch the Age error first (Age comes before Score alphabetically)
    assert "Cannot convert column 'Age' to int64" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 3: 'invalid_age' cannot be converted to int64" in error_msg


def test_csv_reader_cast_column_types_function():
    """Test the _cast_column_types function directly for better isolation."""
    # Create test DataFrame
    test_data = {
        "name": ["Alice", "Bob", "Charlie"],
        "age": ["25", "30", "invalid_age"],
        "score": ["95.5", "87.2", "92.1"],
    }
    df = pd.DataFrame(test_data)

    # Test successful casting
    types_success = {"age": "int64", "score": "float64"}
    kwargs = {"header": 0}

    # This should work for first two rows, but we'll only test the first two
    df_subset = df.iloc[:2].copy()
    result_df = CSVReader._cast_column_types(df_subset, types_success, kwargs)

    assert result_df["age"].dtype == "int64"
    assert result_df["score"].dtype == "float64"
    assert result_df.iloc[0]["age"] == 25
    assert result_df.iloc[0]["score"] == 95.5

    # Test error case
    with pytest.raises(DatabaseUploadFailed) as ex:
        CSVReader._cast_column_types(df, types_success, kwargs)

    error_msg = str(ex.value)
    assert "Cannot convert column 'age' to int64" in error_msg
    assert "Found 1 error(s):" in error_msg
    assert "Line 4: 'invalid_age' cannot be converted to int64" in error_msg


def test_csv_reader_cast_column_types_missing_column():
    """Test _cast_column_types with missing columns."""
    test_data = {
        "name": ["Alice", "Bob"],
        "age": ["25", "30"],
    }
    df = pd.DataFrame(test_data)

    # Try to cast a column that doesn't exist
    types = {"age": "int64", "nonexistent": "float64"}
    kwargs = {"header": 0}

    # Should not raise an error for missing columns
    result_df = CSVReader._cast_column_types(df, types, kwargs)
    assert result_df["age"].dtype == "int64"
    assert "nonexistent" not in result_df.columns


def test_csv_reader_cast_column_types_different_numeric_types():
    """Test _cast_column_types with various numeric types."""
    test_data = {
        "int32_col": ["1", "2", "3"],
        "int64_col": ["100", "200", "300"],
        "float32_col": ["1.5", "2.5", "3.5"],
        "float64_col": ["10.1", "20.2", "30.3"],
    }
    df = pd.DataFrame(test_data)

    types = {
        "int32_col": "int32",
        "int64_col": "int64",
        "float32_col": "float32",
        "float64_col": "float64",
    }
    kwargs = {"header": 0}

    result_df = CSVReader._cast_column_types(df, types, kwargs)

    assert result_df["int32_col"].dtype == "int32"
    assert result_df["int64_col"].dtype == "int64"
    assert result_df["float32_col"].dtype == "float32"
    assert result_df["float64_col"].dtype == "float64"


def test_csv_reader_chunking_large_file():
    """Test that chunking is used for large files."""
    # Create a large CSV with more than 100k rows
    large_data = [["col1", "col2", "col3"]]
    for i in range(100001):
        large_data.append([f"val{i}", str(i), f"data{i}"])

    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )
    df = csv_reader.file_to_dataframe(create_csv_file(large_data))
    assert len(df) == 100001
    assert df.columns.tolist() == ["col1", "col2", "col3"]
    assert df.iloc[0].tolist() == ["val0", 0, "data0"]
    assert df.iloc[-1].tolist() == ["val100000", 100000, "data100000"]


def test_csv_reader_chunking_with_rows_limit():
    """Test that chunking respects rows_to_read limit."""
    # Create a CSV with more than the chunk size
    large_data = [["col1", "col2"]]
    for i in range(60000):  # More than chunk size of 50000
        large_data.append([f"val{i}", str(i)])

    csv_reader = CSVReader(
        options=CSVReaderOptions(rows_to_read=55000),
    )
    df = csv_reader.file_to_dataframe(create_csv_file(large_data))
    assert len(df) == 55000
    assert df.columns.tolist() == ["col1", "col2"]


def test_csv_reader_no_chunking_small_file():
    """Test that chunking is not used for small files."""
    # Create a small CSV (less than 2 * chunk size)
    small_data = [["col1", "col2"]]
    for i in range(1000):  # Much less than chunk size
        small_data.append([f"val{i}", str(i)])

    csv_reader = CSVReader(
        options=CSVReaderOptions(rows_to_read=1000),
    )
    df = csv_reader.file_to_dataframe(create_csv_file(small_data))
    assert len(df) == 1000
    assert df.columns.tolist() == ["col1", "col2"]


def test_csv_reader_engine_selection():
    """Test engine selection based on feature flag."""
    from unittest.mock import MagicMock, patch

    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )

    # Wrap pd.read_csv rather than mocking pandas, so the file is still read
    # for real and only the arguments are checked
    read_csv = "superset.commands.database.uploaders.csv_reader.pd.read_csv"

    # Test 1: Feature flag disabled (default) - should use c engine
    with patch(read_csv, wraps=pd.read_csv) as mock_read_csv:
        with patch(
            "superset.commands.database.uploaders.csv_reader.is_feature_enabled"
        ) as mock_flag:
            mock_flag.return_value = False

            file = create_csv_file([["col1"], ["1"], ["2"], ["3"]])
            csv_reader.file_to_dataframe(file)

            # Check that c engine is selected when feature flag is disabled
            call_kwargs = mock_read_csv.call_args[1]
            assert call_kwargs.get("engine") == "c"

    # Test 2: Feature flag enabled - pyarrow would be used but chunking prevents it
    with patch(read_csv, wraps=pd.read_csv) as mock_read_csv:
        with patch(
            "superset.commands.database.uploaders.csv_reader.is_feature_enabled"
        ) as mock_flag:
            with patch("importlib.util") as mock_util:
                mock_flag.return_value = True
                mock_util.find_spec = MagicMock(return_value=True)

                file = create_csv_file([["col1"], ["1"], ["2"], ["3"]])
                csv_reader.file_to_dataframe(file)

                # Check that c engine is selected due to chunking (default behavior)
                # Even with feature flag enabled, chunking prevents pyarrow usage
                call_kwargs = mock_read_csv.call_args[1]
                assert call_kwargs.get("engine") == "c"

    # Test 3: Feature flag enabled but unsupported options - should use c engine
    with patch(read_csv, wraps=pd.read_csv) as mock_read_csv:
        with patch(
            "superset.commands.database.uploaders.csv_reader.is_feature_enabled"
        ) as mock_flag:
            mock_flag.return_value = True

            # Create reader with date parsing (unsupported by pyarrow)
            csv_reader_with_dates = CSVReader(
                options=CSVReaderOptions(column_dates=["date_col"]),
            )
            file = create_csv_file([["date_col"], ["2023-01-01"]])
            csv_reader_with_dates.file_to_dataframe(file)

            # Check that c engine is selected due to unsupported options
            call_kwargs = mock_read_csv.call_args[1]
            assert call_kwargs.get("engine") == "c"


def test_csv_reader_low_memory_setting():
    """Test that low_memory is set to False."""
    from unittest.mock import patch

    csv_reader = CSVReader(
        options=CSVReaderOptions(),
    )

    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.read_csv",
        wraps=pd.read_csv,
    ) as mock_read_csv:
        file = create_csv_file([["col1"], ["1"], ["2"], ["3"]])
        csv_reader.file_to_dataframe(file)

        # Check that low_memory=False was set
        call_kwargs = mock_read_csv.call_args[1]
        assert call_kwargs.get("low_memory") is False


def test_csv_reader_cache_dates_setting():
    """Test that cache_dates is set to True for performance."""
    from unittest.mock import patch

    csv_reader = CSVReader(
        options=CSVReaderOptions(column_dates=["date_col"]),
    )

    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.read_csv",
        wraps=pd.read_csv,
    ) as mock_read_csv:
        file = create_csv_file([["date_col"], ["2023-01-01"]])
        csv_reader.file_to_dataframe(file)

        # Check that cache_dates=True was set
        call_kwargs = mock_read_csv.call_args[1]
        assert call_kwargs.get("cache_dates") is True


def test_csv_reader_pyarrow_feature_flag():
    """
    Test that the CSV_UPLOAD_PYARROW_ENGINE feature flag controls engine selection.
    """
    import io
    from unittest.mock import MagicMock, patch

    from werkzeug.datastructures import FileStorage

    # Test _read_csv directly to avoid the file_to_dataframe chunking logic
    with patch(
        "superset.commands.database.uploaders.csv_reader.is_feature_enabled"
    ) as mock_flag:
        with patch("superset.commands.database.uploaders.csv_reader.pd") as mock_pd:
            with patch.object(
                CSVReader, "_select_optimal_engine"
            ) as mock_engine_select:
                # Test 1: FF enabled, pyarrow available, no unsupported options
                mock_flag.return_value = True
                mock_pd.__version__ = "2.0.0"
                mock_pd.read_csv = MagicMock(return_value=pd.DataFrame({"col1": [1]}))
                mock_engine_select.return_value = "pyarrow"

                # Create clean kwargs without any problematic options
                clean_kwargs = {
                    "encoding": "utf-8",
                    "low_memory": False,
                    # No chunksize, iterator, nrows, parse_dates, or na_values
                }

                file = FileStorage(io.StringIO("col1\nval1"))
                CSVReader._read_csv(file, clean_kwargs)

                mock_flag.assert_called_with("CSV_UPLOAD_PYARROW_ENGINE")

                mock_engine_select.assert_called_once()

                # Verify pyarrow engine was selected
                call_kwargs = mock_pd.read_csv.call_args[1]
                assert call_kwargs.get("engine") == "pyarrow"

    # Test 2: Feature flag disabled
    with patch(
        "superset.commands.database.uploaders.csv_reader.is_feature_enabled"
    ) as mock_flag:
        with patch("superset.commands.database.uploaders.csv_reader.pd") as mock_pd:
            mock_flag.return_value = False
            mock_pd.__version__ = "2.0.0"
            mock_pd.read_csv = MagicMock(return_value=pd.DataFrame({"col1": [1]}))

            clean_kwargs = {
                "encoding": "utf-8",
                "low_memory": False,
            }

            file = FileStorage(io.StringIO("col1\nval1"))
            CSVReader._read_csv(file, clean_kwargs)

            mock_flag.assert_called_with("CSV_UPLOAD_PYARROW_ENGINE")

            # Verify c engine was selected when flag is disabled
            call_kwargs = mock_pd.read_csv.call_args[1]
            assert call_kwargs.get("engine") == "c"

    # Test 3: Feature flag enabled but unsupported options present
    with patch(
        "superset.commands.database.uploaders.csv_reader.is_feature_enabled"
    ) as mock_flag:
        with patch("superset.commands.database.uploaders.csv_reader.pd") as mock_pd:
            mock_flag.return_value = True
            mock_pd.__version__ = "2.0.0"
            mock_pd.read_csv = MagicMock(return_value=pd.DataFrame({"col1": [1]}))

            # Include unsupported options
            unsupported_kwargs = {
                "encoding": "utf-8",
                "low_memory": False,
                "nrows": 100,  # Unsupported by pyarrow
            }

            file = FileStorage(io.StringIO("col1\nval1"))
            CSVReader._read_csv(file, unsupported_kwargs)

            # Verify c engine was selected due to unsupported options
            call_kwargs = mock_pd.read_csv.call_args[1]
            assert call_kwargs.get("engine") == "c"


def test_csv_reader_select_optimal_engine():
    """Test the _select_optimal_engine method with different scenarios."""
    from unittest.mock import MagicMock, patch

    # Test 1: PyArrow available, no built-in support
    with patch("superset.commands.database.uploaders.csv_reader.util") as mock_util:
        with patch("superset.commands.database.uploaders.csv_reader.pd") as mock_pd:
            with patch("superset.commands.database.uploaders.csv_reader.logger"):
                mock_util.find_spec = MagicMock(
                    return_value=MagicMock()
                )  # PyArrow found
                mock_pd.__version__ = "2.0.0"  # No pyarrow in version

                # Mock successful pyarrow import
                with patch.dict("sys.modules", {"pyarrow": MagicMock()}):
                    result = CSVReader._select_optimal_engine()
                    assert result == "pyarrow"

    # Test 2: PyArrow not available
    with patch("superset.commands.database.uploaders.csv_reader.util") as mock_util:
        with patch("superset.commands.database.uploaders.csv_reader.logger"):
            mock_util.find_spec = MagicMock(return_value=None)  # PyArrow not found

            result = CSVReader._select_optimal_engine()
            assert result == "c"

    # Test 3: Pandas with built-in pyarrow
    with patch("superset.commands.database.uploaders.csv_reader.util") as mock_util:
        with patch("superset.commands.database.uploaders.csv_reader.pd") as mock_pd:
            with patch("superset.commands.database.uploaders.csv_reader.logger"):
                mock_util.find_spec = MagicMock(
                    return_value=MagicMock()
                )  # PyArrow found
                mock_pd.__version__ = "2.0.0+pyarrow"  # Has pyarrow in version

                # Mock successful pyarrow import
                with patch.dict("sys.modules", {"pyarrow": MagicMock()}):
                    result = CSVReader._select_optimal_engine()
                    assert result == "c"

    # Test 4: PyArrow import fails
    with patch("superset.commands.database.uploaders.csv_reader.util") as mock_util:
        with patch("superset.commands.database.uploaders.csv_reader.logger"):
            mock_util.find_spec = MagicMock(return_value=MagicMock())  # PyArrow found

            # Mock import error
            with patch(
                "builtins.__import__", side_effect=ImportError("PyArrow import failed")
            ):
                result = CSVReader._select_optimal_engine()
                assert result == "c"


def test_csv_reader_progressive_encoding_detection():
    """Test that progressive encoding detection uses multiple sample sizes."""
    import io

    from werkzeug.datastructures import FileStorage

    # Create a file with latin-1 encoding that will require detection
    content = "col1,col2,col3\n" + "café,résumé,naïve\n"
    binary_data = content.encode("latin-1")

    file = FileStorage(io.BytesIO(binary_data))

    # Track read calls to verify progressive sampling
    original_read = file.read
    read_calls = []
    read_sizes = []

    def track_read(size):
        read_calls.append(size)
        read_sizes.append(size)
        file.seek(0)  # Reset position for consistent reading
        result = original_read(size)
        file.seek(0)  # Reset again
        return result

    file.read = track_read

    # Call encoding detection
    detected_encoding = CSVReader._detect_encoding(file)

    # Should detect the correct encoding
    assert detected_encoding in [
        "cp1252",
        "latin-1",
    ], f"Should detect valid encoding, got {detected_encoding}"

    # Should have made multiple read attempts with different sizes
    # (The method tries multiple sample sizes until it finds a working encoding)
    assert len(read_calls) >= 1, f"Should have made read calls, got {read_calls}"

    # Test that the method handles the sample sizes properly
    assert all(size > 0 for size in read_sizes), "All sample sizes should be positive"


def test_csv_reader_chunk_concatenation_error_logging():
    """Test that pd.concat errors during chunking are logged and re-raised."""
    from unittest.mock import patch

    # Create a large CSV that will trigger chunking (>100k rows)
    large_data = [["col1", "col2"]]
    for i in range(100001):
        large_data.append([f"val{i}", str(i)])

    csv_reader = CSVReader(options=CSVReaderOptions())

    # Mock pd.concat to raise an exception
    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.concat"
    ) as mock_concat:
        mock_concat.side_effect = ValueError(
            "Cannot concatenate chunks with different dtypes"
        )

        with pytest.raises(DatabaseUploadFailed) as exc_info:
            csv_reader.file_to_dataframe(create_csv_file(large_data))

        # Verify the exception is still raised (wrapped as DatabaseUploadFailed)
        assert "Cannot concatenate chunks with different dtypes" in str(exc_info.value)

        # Verify concat was called (meaning chunking happened)
        assert mock_concat.called


def test_csv_reader_chunk_concatenation_error_warning(caplog):
    """Test that pd.concat errors during chunking log a warning message."""
    from unittest.mock import patch

    # Create a large CSV that will trigger chunking (>100k rows)
    large_data = [["col1", "col2"]]
    for i in range(100001):
        large_data.append([f"val{i}", str(i)])

    csv_reader = CSVReader(options=CSVReaderOptions())

    # Mock pd.concat to raise an exception
    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.concat"
    ) as mock_concat:
        mock_concat.side_effect = ValueError(
            "Cannot concatenate chunks with different dtypes"
        )

        import logging

        with caplog.at_level(logging.WARNING):
            with pytest.raises(DatabaseUploadFailed):
                csv_reader.file_to_dataframe(create_csv_file(large_data))

        # Verify warning was logged
        assert any(
            "Error concatenating CSV chunks" in record.message
            for record in caplog.records
        )
        assert any(
            "inconsistent date parsing across chunks" in record.message
            for record in caplog.records
        )


@pytest.mark.parametrize("stray", [0x81, 0x8D, 0x8F, 0x90, 0x9D])
def test_csv_reader_encoding_detection_checks_cp1252_pick_against_whole_file(
    stray: int,
) -> None:
    """A cp1252 pick from a partial sample is dropped if a later byte is undefined."""
    content = (
        "name,city\nJosé,München\n".encode("latin-1")
        + b"Anna,Berlin\n" * 200
        + b"Bob,Caf"
        + bytes([stray])
        + b"\n"
    )
    file = FileStorage(io.BytesIO(content))

    assert CSVReader._detect_encoding(file) == "latin-1"


@pytest.fixture
def small_chunks(app):
    """Read uploads 10 rows at a time, so a short file spans several chunks."""
    from unittest.mock import patch

    with patch.dict(app.config, {"READ_CSV_CHUNK_SIZE": 10}):
        yield


def test_csv_reader_keeps_leading_zeros_across_chunks(small_chunks):
    """
    A column that looks numeric in the first chunk but has text further down
    must be read as text in every row, not as numbers in the first chunk only.
    """
    data = [["id", "code", "phone"]]
    for i in range(30):
        data.append([str(i), "A07" if i == 25 else "007", "0612345678"])
    data[-1][2] = "+91 98765"  # The last row makes "phone" a text column too

    df = CSVReader(options=CSVReaderOptions()).file_to_dataframe(create_csv_file(data))

    assert df["code"].tolist() == ["007"] * 25 + ["A07"] + ["007"] * 4
    assert df["phone"].tolist() == ["0612345678"] * 29 + ["+91 98765"]
    assert df["id"].tolist() == list(range(30))


def test_csv_reader_keeps_scientific_looking_codes_across_chunks(small_chunks):
    """Product codes like 1E5 must not become 100000.0 in the first chunk."""
    data = [["sku"]] + [["1E5"]] * 15 + [["XK9"]]

    df = CSVReader(options=CSVReaderOptions()).file_to_dataframe(create_csv_file(data))

    assert df["sku"].tolist() == ["1E5"] * 15 + ["XK9"]


def test_csv_reader_keeps_index_column_consistent_across_chunks(small_chunks):
    """The index column gets the same treatment as the other columns."""
    data = [["code", "value"]]
    for i in range(20):
        data.append(["A07" if i == 15 else f"{i:03d}", str(i)])

    df = CSVReader(
        options=CSVReaderOptions(index_column="code"),
    ).file_to_dataframe(create_csv_file(data))

    assert df.index.name == "code"
    assert df.index[0] == "000"
    assert df.index[15] == "A07"


def test_csv_reader_matches_single_read_across_chunks(small_chunks):
    """Reading in chunks gives the same values as one pd.read_csv call."""
    data = [["code", "amount", "flag"]]
    for i in range(25):
        data.append(["X1" if i == 20 else "010", str(i), "True"])
    file = create_csv_file(data)
    expected = pd.read_csv(io.BytesIO(file.stream.getvalue()))

    df = CSVReader(options=CSVReaderOptions()).file_to_dataframe(file)

    assert df["code"].tolist() == expected["code"].tolist()
    assert df["amount"].tolist() == expected["amount"].tolist()
    assert df["flag"].tolist() == expected["flag"].tolist()


def test_csv_reader_reads_consistent_file_once(small_chunks):
    """
    A second read only happens when chunks disagree. Whole numbers in one chunk
    and decimals or blanks in another are not a disagreement.
    """
    from unittest.mock import patch

    data = [["id", "score"]]
    for i in range(25):
        data.append([str(i), "" if i >= 20 else str(i)])

    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.read_csv",
        wraps=pd.read_csv,
    ) as mock_read_csv:
        df = CSVReader(options=CSVReaderOptions()).file_to_dataframe(
            create_csv_file(data)
        )

    assert mock_read_csv.call_count == 1
    assert df["score"].iloc[0] == 0
    assert df["score"].isna().sum() == 5


def test_csv_reader_rereads_mixed_file_once(small_chunks):
    """A file with a mixed column is read twice, and no more."""
    from unittest.mock import patch

    data = [["code"]] + [["007"]] * 15 + [["A07"]]

    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.read_csv",
        wraps=pd.read_csv,
    ) as mock_read_csv:
        CSVReader(options=CSVReaderOptions()).file_to_dataframe(create_csv_file(data))

    assert mock_read_csv.call_count == 2
    assert mock_read_csv.call_args[1]["dtype"]["code"] == "str"


def test_csv_reader_uses_one_date_format_across_chunks(small_chunks):
    """
    Each chunk must not guess its own date format. Here the first chunk holds
    only days up to 12, so on its own it would be read month first, while
    the second chunk would be read day first.
    """
    days = [f"{day:02d}/02/2024" for day in range(1, 11)]  # 01/02 .. 10/02
    days += [f"{day:02d}/02/2024" for day in range(13, 23)]  # 13/02 .. 22/02
    data = [["day"]] + [[day] for day in days]

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"]),
    ).file_to_dataframe(create_csv_file(data))
    # Without "day first", the dates don't all fit one format, so they stay
    # as text, as with a single read; none of them is silently swapped
    assert df["day"].tolist() == days

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"], day_first=True),
    ).file_to_dataframe(create_csv_file(data))
    assert pd.api.types.is_datetime64_any_dtype(df["day"])
    assert [d.strftime("%d/%m/%Y") for d in df["day"]] == days


def test_csv_reader_parses_date_index_across_chunks(small_chunks):
    """A date column that is also the index column is parsed too."""
    data = [["day", "value"]]
    for i in range(15):
        data.append([f"2024-01-{i + 1:02d}", str(i)])

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"], index_column="day"),
    ).file_to_dataframe(create_csv_file(data))

    assert df.index.name == "day"
    assert df.index[14] == pd.Timestamp("2024-01-15")


def test_csv_reader_dates_survive_encoding_retry(small_chunks):
    """
    Detecting the encoding reads the file again with the same options, so the
    date columns must still be parsed on that second try.
    """
    rows = ["name,day"] + [f"caf\xe9{i},2024-01-{i + 1:02d}" for i in range(15)]
    file = FileStorage(
        stream=io.BytesIO("\n".join(rows).encode("latin-1")), filename="t.csv"
    )

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"]),
    ).file_to_dataframe(file)

    assert df["name"].iloc[0] == "caf\xe90"
    assert df["day"].iloc[14] == pd.Timestamp("2024-01-15")


def test_csv_reader_cp1252_file_with_mixed_column_across_chunks(small_chunks):
    """
    A cp1252 file is read again as cp1252 once UTF-8 fails, and a column that
    only turns into text in a later chunk is then re-read as text, still as
    cp1252.
    """
    rows = ["name,code"] + [f"Shop {i},007" for i in range(25)]
    rows.append("“Best” – 5 €,A07")
    file = FileStorage(
        stream=io.BytesIO("\n".join(rows).encode("cp1252")), filename="t.csv"
    )

    df = CSVReader(options=CSVReaderOptions()).file_to_dataframe(file)

    assert df["code"].tolist() == ["007"] * 25 + ["A07"]
    assert df["name"].iloc[25] == "“Best” – 5 €"


def test_csv_reader_guesses_date_format_after_empty_first_chunk(small_chunks):
    """
    A date column that is empty in the whole first chunk still gets one format
    for the file, guessed from its first value further down. Otherwise each
    later chunk guesses its own format and some dates get day and month swapped.
    """
    days = [f"{day:02d}/02/2024" for day in range(1, 11)]  # 01/02 .. 10/02
    days += [f"{day:02d}/02/2024" for day in range(13, 23)]  # 13/02 .. 22/02
    data = [["value", "day"]] + [[str(i), ""] for i in range(10)]
    data += [[str(i), day] for i, day in enumerate(days, start=10)]

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"]),
    ).file_to_dataframe(create_csv_file(data))
    # Without "day first", the dates don't all fit one format, so they stay
    # as text; none of them is silently swapped
    assert df["day"].iloc[:10].isna().all()
    assert df["day"].iloc[10:].tolist() == days

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"], day_first=True),
    ).file_to_dataframe(create_csv_file(data))
    assert pd.api.types.is_datetime64_any_dtype(df["day"])
    assert df["day"].iloc[:10].isna().all()
    assert [d.strftime("%d/%m/%Y") for d in df["day"].iloc[10:]] == days


@pytest.mark.parametrize(
    "values, expected",
    [
        (pd.Series([True, False]), "bool"),
        (pd.Series([1, 2]), "number"),
        (pd.Series([1.5, None]), "number"),
        (pd.Series([None, None], dtype="float64"), None),
        (pd.Series(pd.to_datetime(["2024-01-01", "2024-01-02"])), "date"),
        (pd.Series(pd.to_datetime(["2024-01-01 10:00+01:00"])), "date UTC+01:00"),
        (pd.Series(pd.to_datetime([None, None])), None),
        (pd.Series([True, None, False], dtype="object"), "bool"),
        (pd.Series([None, None], dtype="object"), None),
        (pd.Series(["a", "b"]), "text"),
        (pd.Series(["a", None], dtype="object"), "text"),
    ],
)
def test_csv_reader_column_kind(values, expected):
    """
    Each column of each chunk gets one kind. A column with no values in a
    chunk gets none, and True/False with blanks still counts as bool.
    """
    assert CSVReader._column_kind(values) == expected


def test_csv_reader_reads_bool_column_with_blanks_once(small_chunks):
    """
    True/False is read as bool in a full chunk and as object in a chunk with
    blanks. Both are bool, so the file must not be read a second time.
    """
    from unittest.mock import patch

    data = [["id", "flag"]]
    for i in range(25):
        data.append([str(i), "" if i == 15 else ("True" if i % 2 else "False")])

    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.read_csv",
        wraps=pd.read_csv,
    ) as mock_read_csv:
        df = CSVReader(options=CSVReaderOptions()).file_to_dataframe(
            create_csv_file(data)
        )

    assert mock_read_csv.call_count == 1
    assert df["flag"].tolist()[:2] == [False, True]
    assert pd.isna(df["flag"].iloc[15])


def test_csv_reader_read_chunks_stops_at_row_limit():
    """
    If a chunk would go past ``nrows``, only the rows needed from it are kept
    and reading stops there.
    """
    from unittest.mock import patch

    chunks = [pd.DataFrame({"a": range(10)}), pd.DataFrame({"a": range(10, 20)})]
    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.read_csv",
        return_value=iter(chunks + [pd.DataFrame({"a": [99]})]),
    ):
        result = CSVReader._read_chunks(
            create_csv_file([["a"]]), {"chunksize": 10, "nrows": 15}
        )

    assert [len(chunk) for chunk in result] == [10, 5]
    assert pd.concat(result)["a"].tolist() == list(range(15))


def test_csv_reader_respects_rows_limit_across_chunks(small_chunks):
    """Chunked reading stops at rows_to_read, also after a second read."""
    data = [["code"]] + [["007"]] * 30 + [["A07"]] + [["007"]] * 9

    df = CSVReader(
        options=CSVReaderOptions(rows_to_read=35),
    ).file_to_dataframe(create_csv_file(data))

    assert len(df) == 35
    assert df["code"].tolist() == ["007"] * 30 + ["A07"] + ["007"] * 4


def test_csv_reader_date_column_empty_in_whole_file(small_chunks):
    """A date column with no value anywhere in the file is read as empty."""
    data = [["value", "day"]] + [[str(i), ""] for i in range(25)]

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"]),
    ).file_to_dataframe(create_csv_file(data))

    assert len(df) == 25
    assert df["day"].isna().all()
    assert df["value"].tolist() == list(range(25))


def test_csv_reader_date_column_without_date_format(small_chunks):
    """
    If no date format can be guessed from a date column's first value, no
    format is forced on the chunks, and the values are kept as they are.
    """
    data = [["day"]] + [["unknown"]] * 25

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"]),
    ).file_to_dataframe(create_csv_file(data))

    assert df["day"].tolist() == ["unknown"] * 25


def test_csv_reader_missing_date_column_across_chunks(small_chunks):
    """
    A date column that isn't in the file gives the usual parsing error,
    not an error while guessing date formats.
    """
    data = [["value"]] + [[str(i)] for i in range(25)]

    with pytest.raises(DatabaseUploadFailed) as ex:
        CSVReader(
            options=CSVReaderOptions(column_dates=["day"]),
        ).file_to_dataframe(create_csv_file(data))

    assert "day" in str(ex.value)


def test_csv_reader_keeps_dates_with_different_offsets_as_text(small_chunks):
    """
    A file that spans a daylight saving change has dates with one UTC offset
    in some chunks and another offset in later chunks. pandas reads each chunk
    with its own time zone, so the chunks disagree and the column is read as
    text, as a single read gives, instead of a mix of two time zones.
    """
    from unittest.mock import patch

    days = [f"2024-03-{day:02d} 10:00:00+01:00" for day in range(20, 30)]
    days += [f"2024-04-{day:02d} 10:00:00+02:00" for day in range(1, 11)]
    data = [["day", "value"]] + [[day, str(i)] for i, day in enumerate(days)]
    file = create_csv_file(data)
    expected = pd.read_csv(io.BytesIO(file.stream.getvalue()), parse_dates=["day"])

    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.read_csv",
        wraps=pd.read_csv,
    ) as mock_read_csv:
        df = CSVReader(
            options=CSVReaderOptions(column_dates=["day"]),
        ).file_to_dataframe(file)

    assert mock_read_csv.call_args[1]["dtype"]["day"] == "str"
    assert df["day"].tolist() == days == expected["day"].tolist()
    assert df["value"].tolist() == list(range(20))


def test_csv_reader_keeps_time_zone_with_blank_chunk(small_chunks):
    """
    A chunk where a date column is blank has no time zone, so it must not make
    a column with one steady UTC offset look mixed. The column keeps its dates
    with that offset instead of being read again as text.
    """
    from unittest.mock import patch

    data = [["day", "value"]]
    for i in range(30):
        day = "" if 10 <= i < 20 else f"2024-01-{i + 1:02d} 10:00:00+01:00"
        data.append([day, str(i)])
    file = create_csv_file(data)

    with patch(
        "superset.commands.database.uploaders.csv_reader.pd.read_csv",
        wraps=pd.read_csv,
    ) as mock_read_csv:
        df = CSVReader(
            options=CSVReaderOptions(column_dates=["day"]),
        ).file_to_dataframe(file)

    assert mock_read_csv.call_count == 2  # guessing the date format, then one read
    assert df["day"].iloc[10:20].isna().all()
    dates = pd.concat([df["day"].iloc[:10], df["day"].iloc[20:]])
    assert all(isinstance(day, pd.Timestamp) for day in dates)
    assert {str(day.tz) for day in dates} == {"UTC+01:00"}
    assert df["day"].iloc[29] == pd.Timestamp("2024-01-30 10:00:00+01:00")


@pytest.mark.parametrize("time", ["", " 10:00:00+01:00", "T10:00:00Z"])
@pytest.mark.parametrize("blank_chunk", [0, 1, 2])
def test_csv_reader_keeps_date_type_with_blank_chunk(small_chunks, blank_chunk, time):
    """
    A chunk where a date column is blank has no time zone. Joined with chunks
    that have one, the column must still be a datetime column, with the blanks
    as NaT, as a single read gives.
    """
    data = [["day", "value"]]
    for i in range(30):
        day = "" if i // 10 == blank_chunk else f"2024-01-{i + 1:02d}{time}"
        data.append([day, str(i)])
    file = create_csv_file(data)
    expected = pd.read_csv(io.BytesIO(file.stream.getvalue()), parse_dates=["day"])

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"]),
    ).file_to_dataframe(file)

    assert pd.api.types.is_datetime64_any_dtype(df["day"])
    pd.testing.assert_frame_equal(df, expected)


def test_csv_reader_keeps_unparsed_dates_with_blank_chunk(small_chunks):
    """
    Text that can't be read as a date is kept, not turned into a blank, when
    another chunk of that date column is blank.
    """
    data = [["day", "value"]]
    for i in range(30):
        data.append(["" if 10 <= i < 20 else "unknown", str(i)])

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"]),
    ).file_to_dataframe(create_csv_file(data))

    assert df["day"].iloc[10:20].isna().all()
    assert df["day"].dropna().tolist() == ["unknown"] * 20


@pytest.mark.parametrize("time", ["", " 10:00:00+01:00", "T10:00:00Z"])
@pytest.mark.parametrize("blank_chunk", [0, 1, 2])
def test_csv_reader_keeps_date_index_type_with_blank_chunk(
    small_chunks, blank_chunk, time
):
    """
    A date column that is also the index column stays a datetime index when it
    is blank in a whole chunk, as a single read gives.
    """
    data = [["day", "value"]]
    for i in range(30):
        day = "" if i // 10 == blank_chunk else f"2024-01-{i + 1:02d}{time}"
        data.append([day, str(i)])
    file = create_csv_file(data)
    expected = pd.read_csv(
        io.BytesIO(file.stream.getvalue()), parse_dates=["day"], index_col="day"
    )

    df = CSVReader(
        options=CSVReaderOptions(column_dates=["day"], index_column="day"),
    ).file_to_dataframe(file)

    assert pd.api.types.is_datetime64_any_dtype(df.index)
    pd.testing.assert_frame_equal(df, expected)
