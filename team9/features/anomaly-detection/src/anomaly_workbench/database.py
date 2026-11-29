
import psycopg2
import pandas as pd


def save_results(df, config):
    """
    원본 데이터와 이상치 탐지 결과를 PostgreSQL에 저장한다.
    """

    db_config = config["database"]
    series_config = config["series"]
    detect_config = config["detect"]

    # PostgreSQL 연결
    conn = psycopg2.connect(
        host=db_config["host"],
        port=db_config["port"],
        dbname=db_config["name"],
        user=db_config["user"],
        password=db_config["password"]
    )

    try:
        with conn.cursor() as cur:

            series_id = series_config["id"]

            # 시리즈 정보 저장
            cur.execute(
                """
                INSERT INTO series (
                    series_id, series_name, metric_name
                )
                VALUES (%s, %s, %s)
                ON CONFLICT (series_id)
                DO UPDATE SET
                    series_name = EXCLUDED.series_name,
                    metric_name = EXCLUDED.metric_name
                """,
                (
                    series_id,
                    series_config["name"],
                    series_config["metric"]
                )
            )

            # 탐지 실행 기록 저장
            cur.execute(
                """
                INSERT INTO detect_runs (
                    series_id, method, window_size,
                    threshold, direction
                )
                VALUES (%s, %s, %s, %s, %s)
                RETURNING run_id
                """,
                (
                    series_id,
                    detect_config["method"],
                    detect_config["window"],
                    detect_config["threshold"],
                    detect_config["direction"]
                )
            )

            run_id = cur.fetchone()[0]

            # 원본 데이터 저장
            point_rows = [
                (series_id, row.ts.to_pydatetime(), float(row.value))
                for row in df.itertuples()
            ]

            cur.executemany(
                """
                INSERT INTO points (series_id, ts, value)
                VALUES (%s, %s, %s)
                ON CONFLICT (series_id, ts)
                DO UPDATE SET value = EXCLUDED.value
                """,
                point_rows
            )

            # 이상치 탐지 결과 저장
            result_rows = []

            for row in df.itertuples():
                baseline = (
                    None if pd.isna(row.baseline)
                    else float(row.baseline)
                )

                score = (
                    None if pd.isna(row.score)
                    else float(row.score)
                )

                direction = row.anomaly_direction

                reason = None
                if row.is_anomaly:
                    reason = (
                        f"현재 값: {row.value:.2f}, "
                        f"기준선: {baseline:.2f}, "
                        f"점수: {score:.2f}, "
                        f"탐지 방향: {direction}"
                    )

                result_rows.append((
                    run_id,
                    row.ts.to_pydatetime(),
                    float(row.value),
                    baseline,
                    score,
                    bool(row.is_anomaly),
                    direction,
                    reason
                ))

            cur.executemany(
                """
                INSERT INTO results (
                    run_id, ts, value, baseline,
                    score, is_anomaly, direction, reason
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                result_rows
            )

        conn.commit()

        print("\nPostgreSQL 데이터 저장 완료")
        print(f"저장한 데이터: {len(df)}개")
        print(f"탐지 실행 번호: {run_id}")

        return run_id

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()
