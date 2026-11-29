from anomaly_workbench.database import save_results
from anomaly_workbench.io import load_config
from anomaly_workbench.data import generate_sample
from anomaly_workbench.detection import detect


def run(config_path=None):
    """
    전체 이상치 탐지 과정을 실행한다.
    """

    # 1. 설정 파일 읽기
    config = load_config(config_path)

    # 2. 샘플 데이터 생성
    df = generate_sample(config)

    # 3. 이상치 탐지
    result = detect(df, config)

    # 4. 탐지 결과 확인
    anomalies = result[result["is_anomaly"]]

    print("\n========== 이상치 탐지 결과 ==========")
    print(f"전체 데이터 수: {len(result)}개")
    print(f"탐지된 이상치 수: {len(anomalies)}개")

    # 5. 탐지된 이상치 출력
    if len(anomalies) > 0:
        print("\n[탐지된 이상치 목록]")
        print(
            anomalies[
                [
                    "ts",
                    "value",
                    "baseline",
                    "score",
                    "anomaly_direction"
                ]
            ].to_string(index=False)
        )
    else:
        print("\n탐지된 이상치가 없습니다.")

    # 6. 테스트용 정답과 비교
    if "is_injected_anomaly" in result.columns:
        actual_count = result["is_injected_anomaly"].sum()
        detected_count = (
            result["is_anomaly"] & result["is_injected_anomaly"]
        ).sum()

        print("\n[테스트 결과]")
        print(f"의도적으로 삽입한 이상치: {actual_count}개")
        print(f"실제로 탐지한 이상치: {detected_count}개")

    save_results(result, config)

    return result


if __name__ == "__main__":
    run()
