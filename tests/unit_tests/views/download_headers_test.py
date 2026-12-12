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
from freezegun import freeze_time

from superset.views.base import generate_download_headers


def test_generate_download_headers_quotes_spaces_and_punctuation() -> None:
    headers = generate_download_headers("csv", "Sales, Q4 (2024)")
    assert headers == {
        "Content-Disposition": 'attachment; filename="Sales, Q4 (2024).csv"'
    }


def test_generate_download_headers_escapes_quotes_and_strips_control_chars() -> None:
    headers = generate_download_headers("csv", 'bad\r\n"name"')
    assert headers == {
        "Content-Disposition": 'attachment; filename="bad\\"name\\".csv"'
    }


def test_generate_download_headers_non_ascii_uses_rfc5987() -> None:
    headers = generate_download_headers("xlsx", "résumé")
    assert headers == {
        "Content-Disposition": (
            'attachment; filename="resume.xlsx"; '
            "filename*=UTF-8''r%C3%A9sum%C3%A9.xlsx"
        )
    }


def test_generate_download_headers_non_ascii_only_falls_back_to_export() -> None:
    headers = generate_download_headers("csv", "売上")
    assert headers == {
        "Content-Disposition": (
            'attachment; filename="export.csv"; '
            "filename*=UTF-8''%E5%A3%B2%E4%B8%8A.csv"
        )
    }


@freeze_time("2024-01-02 03:04:05")
def test_generate_download_headers_default_timestamp() -> None:
    headers = generate_download_headers("csv")
    assert headers == {
        "Content-Disposition": 'attachment; filename="20240102_030405.csv"'
    }
