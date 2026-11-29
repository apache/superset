# 차트 데이터 이상 탐지 및 알림

## 1. 프로젝트 소개

Apache Superset에서 시계열 차트 데이터를 분석하고 이상치를 탐지하여 시각적으로 확인할 수 있도록 구현한 기능이다.

Python 기반 이상치 탐지 모듈과 PostgreSQL을 연동하여 탐지 결과를 저장하고 Superset 대시보드에서 확인한다.

## 2. 주요 기능

- 시계열 샘플 데이터 생성
- Robust Z-score 기반 이상치 탐지
- 급등 및 급락 이상치 구분
- PostgreSQL 데이터 저장
- Superset 대시보드를 통한 결과 시각화

## 3. 프로젝트 구조

    anomaly-detection/
    ├── README.md
    ├── requirements.txt
    ├── schema.sql
    ├── config.example.yaml
    ├── .gitignore
    └── src/
        └── anomaly_workbench/
            ├── __init__.py
            ├── alert.py
            ├── data.py
            ├── database.py
            ├── detection.py
            ├── io.py
            └── pipeline.py

## 4. 이상치 탐지 방식

Robust Z-score를 이용하여 이상치를 탐지한다.

- 기준선: 이전 데이터의 이동 중앙값
- 변동성: MAD (Median Absolute Deviation)
- 임계값: 설정 파일에서 지정
- 탐지 방향: 급등(high), 급락(low), 양방향(both)

현재 값과 기준선의 차이를 MAD로 정규화하여 임계값을 초과하는 데이터를 이상치로 판단한다.

## 5. 데이터베이스 구조

PostgreSQL을 사용하며 다음 네 개의 테이블을 이용한다.

| 테이블 | 설명 |
|---|---|
| series | 시계열 정보 |
| points | 원본 데이터 |
| detect_runs | 탐지 실행 기록 |
| results | 이상치 탐지 결과 |

테이블 생성은 schema.sql을 사용한다.

## 6. 실행 환경 및 방법

### 6-1. 필요한 환경

- Python 3
- PostgreSQL
- NumPy
- Pandas
- psycopg2
- PyYAML

### 6-2. 패키지 설치

    pip install -r requirements.txt

### 6-3. 설정 파일 생성

    cp config.example.yaml config.yaml

config.yaml을 열어 본인의 PostgreSQL 접속 정보를 입력한다.

실제 config.yaml은 GitHub에 업로드하지 않는다.

### 6-4. 데이터베이스 테이블 생성

anomaly 데이터베이스를 먼저 생성한 후 실행한다.

    psql -U YOUR_DB_USER -d anomaly -f schema.sql

### 6-5. 프로그램 실행

anomaly-detection 디렉터리에서 실행한다.

    PYTHONPATH=src python -m anomaly_workbench.pipeline

실행하면 샘플 데이터 생성, 이상치 탐지, PostgreSQL 저장 과정이 순서대로 진행된다.

## 7. Superset 연동

PostgreSQL에 저장된 results 테이블을 Superset 데이터셋으로 등록하여 탐지 결과를 시각화한다.

주요 시각화 항목:

- 시간에 따른 데이터 값 변화
- 이상치 데이터 목록
- 탐지된 데이터의 기준선 및 점수

## 8. 테스트 및 한계

샘플 데이터 120개를 생성하고 의도적으로 이상치를 삽입하여 탐지 결과를 확인할 수 있도록 구성했다.

탐지 결과는 설정한 임계값과 데이터 특성에 따라 달라질 수 있다.

현재 자동 이메일 및 외부 알림 기능은 구현되어 있지 않으며, Superset 대시보드를 통한 탐지 결과 확인을 중심으로 구성했다.
