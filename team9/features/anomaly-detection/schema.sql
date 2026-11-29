
-- 시리즈 정보
CREATE TABLE IF NOT EXISTS series (
    series_id VARCHAR(100) PRIMARY KEY,
    series_name VARCHAR(200),
    metric_name VARCHAR(100)
);

-- 원본 데이터
CREATE TABLE IF NOT EXISTS points (
    series_id VARCHAR(100) REFERENCES series(series_id),
    ts TIMESTAMP NOT NULL,
    value DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (series_id, ts)
);

-- 이상치 탐지 실행 기록
CREATE TABLE IF NOT EXISTS detect_runs (
    run_id BIGSERIAL PRIMARY KEY,
    series_id VARCHAR(100) REFERENCES series(series_id),
    method VARCHAR(50),
    window_size INTEGER,
    threshold DOUBLE PRECISION,
    direction VARCHAR(20),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 이상치 탐지 결과
CREATE TABLE IF NOT EXISTS results (
    result_id BIGSERIAL PRIMARY KEY,
    run_id BIGINT REFERENCES detect_runs(run_id),
    ts TIMESTAMP NOT NULL,
    value DOUBLE PRECISION,
    baseline DOUBLE PRECISION,
    score DOUBLE PRECISION,
    is_anomaly BOOLEAN,
    direction VARCHAR(20),
    reason TEXT
);
