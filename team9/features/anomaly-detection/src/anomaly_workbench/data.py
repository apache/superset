import numpy as np
import pandas as pd


def generate_sample(config):
    """
    120일치 일별 매출 데이터를 생성한다.
    일부 날짜에는 의도적으로 이상치를 삽입한다.
    """

    # 설정값 가져오기
    series_config = config["series"]

    series_id = series_config["id"]
    days = series_config["days"]
    seed = series_config["seed"]

    # 동일한 결과를 만들기 위한 랜덤 시드
    rng = np.random.default_rng(seed)

    # 날짜 생성
    dates = pd.date_range(
        end=pd.Timestamp.today().normalize(),
        periods=days,
        freq="D"
    )

    # 기본 매출 데이터 생성
    trend = np.linspace(900, 1100, days)
    noise = rng.normal(0, 35, days)

    values = trend + noise

    # 의도적으로 이상치 삽입
    anomaly_indices = [20, 35, 50, 65, 85, 105]

    for i, index in enumerate(anomaly_indices):
        if index >= days:
            continue

        if i % 2 == 0:
            values[index] += 600  # 매출 급등
        else:
            values[index] -= 500  # 매출 급락

    # 데이터프레임 생성
    df = pd.DataFrame({
        "series_id": series_id,
        "ts": dates,
        "value": values,
        "is_injected_anomaly": [
            i in anomaly_indices for i in range(days)
        ]
    })

    print(f"샘플 데이터 {len(df)}개 생성 완료")
    print(f"의도적으로 삽입한 이상치: {df['is_injected_anomaly'].sum()}개")

    return df