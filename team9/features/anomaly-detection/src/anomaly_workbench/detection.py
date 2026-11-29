
import numpy as np
import pandas as pd


def detect(df, config):
    """
    Robust Z-score를 이용해 이상치를 탐지한다.
    """

    detect_config = config["detect"]

    window = detect_config["window"]
    threshold = detect_config["threshold"]
    direction = detect_config["direction"]
    min_points = detect_config["min_points"]

    result = df.copy()

    # 기준선과 MAD 계산
    result["baseline"] = (
        result["value"]
        .shift(1)
        .rolling(window=window, min_periods=min_points)
        .median()
    )

    result["mad"] = (
        result["value"]
        .shift(1)
        .rolling(window=window, min_periods=min_points)
        .apply(
            lambda x: np.median(
                np.abs(x - np.median(x))
            ),
            raw=True
        )
    )

    # Robust Z-score 계산
    result["score"] = (
        0.6745 * (result["value"] - result["baseline"])
        / result["mad"].replace(0, np.nan)
    )

    # 이상치 방향 판정
    if direction == "both":
        result["is_anomaly"] = result["score"].abs() >= threshold

    elif direction == "high":
        result["is_anomaly"] = result["score"] >= threshold

    elif direction == "low":
        result["is_anomaly"] = result["score"] <= -threshold

    else:
        raise ValueError("잘못된 탐지 방향입니다.")

    result["is_anomaly"] = (
        result["is_anomaly"].fillna(False)
    )

    # 급등 / 급락 구분
    result["anomaly_direction"] = np.where(
        result["score"] >= threshold,
        "high",
        np.where(
            result["score"] <= -threshold,
            "low",
            None
        )
    )

    return result
