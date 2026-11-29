
from pathlib import Path
import yaml


def load_config(config_path=None):
    """
    config.yaml 파일을 읽고 설정값을 반환한다.
    """

    # 기본 설정 파일 위치
    if config_path is None:
        config_path = (
            Path(__file__).resolve().parents[2] / "config.yaml"
        )

    config_path = Path(config_path)

    # 파일 존재 여부 확인
    if not config_path.exists():
        raise FileNotFoundError(
            f"설정 파일을 찾을 수 없습니다: {config_path}"
        )

    # YAML 파일 읽기
    with open(config_path, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file)

    # 설정값 검증
    if not isinstance(config, dict):
        raise ValueError("설정 파일 형식이 올바르지 않습니다.")

    required_sections = ["series", "detect", "database"]

    for section in required_sections:
        if section not in config:
            raise ValueError(
                f"설정 파일에 {section} 항목이 없습니다."
            )

    print("설정 파일을 정상적으로 읽었습니다.")

    return config