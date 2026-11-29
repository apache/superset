# 트리맵 색 기준 지표 (구현 정리)

- 담당: 황동호
- 브랜치: `feature/treemap-color`(기본 1~4, PR #1로 병합), `feature/treemap-extensions`(확장 1~3) (`team9/main` 기준, Superset 6.1.0)
- 범위: 중간보고서 4장 1)에 적은 **기본 1~4**와 **확장 1~3**(기간별 비교, 그룹 평균 머리글, 조건 강조 테두리)을 모두 구현했다. 확장 1~3은 모두 기본값이 꺼짐이고, 꺼져 있으면 화면과 쿼리가 확장 전과 같다.

이 문서는 중간보고서 4장 각 항목에 그대로 옮겨 쓸 수 있게 항목 순서대로 정리했다.

## 1) 기능 상세설명

### 바뀌기 전
6.1.0 트리맵은 지표(metric) 하나로 칸 크기를 정하고, 색은 색 구성표(color_scheme)에서 칸 이름마다 고른다(`colorFn(name, sliceId)`). 그래서 색이 값과 상관없고, 시가총액(크기)과 등락률(색)처럼 두 번째 지표를 색으로 보여 줄 수 없다.

### 구현한 것
| 번호 | 기능 | 설정 이름 | 동작 |
|---|---|---|---|
| 기본 1 | 색 기준 지표 | `secondary_metric` (화면: Color metric) | 색을 정할 지표를 따로 고른다. 고르지 않으면 예전과 똑같이 동작한다. |
| 기본 2 | 색 범위 | `color_range` (기본 5) | ±값 이상이면 가장 진한 색. 지표와 같은 단위로 적는다(등락률이 % 단위면 5 = ±5%). |
| 기본 2 | 색 방식 | `color_convention` (기본 `kr`) | `kr`: 증가 빨강·감소 파랑, `us`: 증가 초록·감소 빨강 |
| 기본 2 | 색 범례 | (자동) | 색 기준 지표를 쓰면 차트 오른쪽 아래에 감소색→회색→증가색 막대와 ±범위 값을 그린다. |
| 기본 3 | 칸 안 내용 형식 | `label_type = template`, `label_template` | `{name}`, `{size}`, `{color}`, `\n` 자리표시자로 칸 글자를 정한다. 파이 차트의 label_template 방식을 따랐다. `{color}`는 오르면 `+2.1`처럼 부호를 붙인다. |
| 기본 4 | 툴팁·테스트 | (자동) | 툴팁에 색 기준 지표 값 줄을 추가하고, 단위 테스트를 추가했다. |
| 확장 1 | 기간별 비교 | `time_compare` (기본 없음) | 색 기준 지표(예: 종가)의 1일·1주·1달 전 대비 증감률로 색을 칠한다. 미리 계산된 등락률 열이 없어도 된다. |
| 확장 2 | 그룹 평균 머리글 | `show_group_average` (기본 꺼짐) | 그룹(업종) 머리글을 "반도체"에서 "반도체  +2.45"처럼 바꾼다. 값은 그 그룹 아래 칸들의 크기 가중 평균이다. 그룹 툴팁에도 같은 값이 나온다. |
| 확장 3 | 조건 강조 테두리 | `highlight_condition`, `highlight_operator`, `highlight_threshold` | "색 기준 지표 ≥ 3"처럼 조건을 만족하는 칸에 굵은 노란 테두리(`#FCC700`, 굵기 3)를 그린다. |

확장 1~3은 색 기준 지표를 골랐을 때만 설정 칸이 보이고 동작한다. 색 기준 지표가 없을 때의 범주색 동작은 바꾸지 않았다.

### 색 계산 기준
- 0을 가운데 둔 발산형 색이다. 값이 0이면 중립색(진한 회청색 `#4c545e`).
- `|값| ÷ color_range` 비율만큼 중립색에서 증가색(또는 감소색)으로 RGB를 섞는다.
  - 한국식: 증가 `#d63c3c`, 감소 `#2b62c4` / 미국식: 증가 `#30aa5a`, 감소 `#de3c40` (목업과 같은 색)
- 범위를 넘는 값은 가장 진한 색으로 고정한다.
- 칸 글자는 흰색으로 써서 색 위에서도 잘 읽히게 한다.
- 색 기준 지표를 쓰면 상위 그룹(업종) 칸은 머리글처럼 연한 배경(테마의 `colorFillSecondary`)에 진한 글씨로 그린다. 상위 칸의 값 합계는 등락률 같은 비율 지표에서 의미가 없어서 색을 칠하지 않는다.
- `color_range`가 0 이하이거나 숫자가 아니면 기본값 5를 쓴다.

### 확장 기능 계산 기준
- **기간별 비교(확장 1)**: `(현재 값 - 과거 값) ÷ 과거 값 × 100`. 예: 종가가 오늘 71,400원, 어제 70,000원이면 "1 day ago" 기준 +2.0%. 과거 값이 없거나 0이면 중립색으로 칠하고 칸 글자·툴팁에 값을 쓰지 않는다. 증감률은 색 범위(`color_range`)와 같은 % 단위로 비교한다.
  - 쿼리: Superset의 기존 기간 비교 방식(「Big Number with Time Period Comparison」 차트와 같음)을 따라 쿼리에 `time_offsets: ["1 day ago"]`를 넣는다. 백엔드(`superset/models/helpers.py`의 `processing_time_offsets`)가 같은 쿼리를 시간 범위만 옮겨 한 번 더 실행하고, groupby 열(업종, 종목)을 기준으로 결과를 붙여 `<지표>__1 day ago` 열로 돌려준다.
  - 그래서 **시작과 끝이 모두 있는 시간 범위 필터**가 필요하다(없으면 백엔드가 "An enclosed time range ... must be specified" 오류를 낸다). 하루치를 보려면 시간 범위를 하루(예: `2026-11-28 ≤ trade_date < 2026-11-29`)로 둔다.
- **그룹 평균 머리글(확장 2)**: `Σ(크기 × 색 값) ÷ Σ(크기)`. 예: 삼성전자(400, +2.0), SK하이닉스(150, +4.0), 한미반도체(10, -3.0)이면 `(800 + 600 - 30) ÷ 560 = +2.45`(단순 평균 +1.0이 아님). 그룹 노드의 `secondaryValue`는 자식 합계라서 쓰지 않고, 잎들로부터 다시 계산한다. groupby가 여러 단계면 각 그룹 수준에서 그 아래 모든 잎을 기준으로 계산한다. 크기 합이 0이면 평균을 표시하지 않는다. 머리글과 그룹 툴팁의 평균은 Number format과 상관없이 부호를 붙인 소수 둘째 자리로 고정한다(`formatGroupAverage`, d3 형식 `.2f`. 예: `+0.60`, `+2.53`, `-2.39`). 잎 칸 글자는 지금처럼 Number format을 따른다.
- **조건 강조 테두리(확장 3)**: 대상은 차트가 이미 조회하는 두 지표(크기 지표, 색 기준 지표) 중 하나, 연산자는 `>`, `≥`, `<`, `≤`, `=`(표 차트 조건부 서식의 `Comparator` 값 재사용), 기준값은 숫자. 잎(종목) 칸만 강조하고, 기준값이 비어 있으면 아무 칸도 강조하지 않는다. 교차 필터로 선택되지 않아 흐리게 그려지는 칸은 기존 스타일을 그대로 쓴다. 확장 1을 함께 쓰면 "색 기준 지표"는 증감률을 뜻한다.

## 2) 자료구조

### formData에 추가한 필드 (`types.ts`의 `EchartsTreemapFormData`)
| 필드(formData 키) | 타입 | 기본값 | 설명 |
|---|---|---|---|
| `secondaryMetric` (`secondary_metric`) | `QueryFormMetric \| null` | `null` | 색 기준 지표 |
| `colorRange` (`color_range`) | `number \| string` | `5` | 색 범위 |
| `colorConvention` (`color_convention`) | `'kr' \| 'us'` | `'kr'` | 색 방식 (`EchartsTreemapColorConvention`) |
| `labelTemplate` (`label_template`) | `string \| null` | `null` | 칸 글자 형식 |
| `timeCompare` (`time_compare`) | `string \| null` | `null` | 확장 1. 비교 기간 `'1 day ago'`, `'1 week ago'`, `'1 month ago'` |
| `showGroupAverage` (`show_group_average`) | `boolean` | `false` | 확장 2. 그룹 평균 머리글 |
| `highlightCondition` (`highlight_condition`) | `'size' \| 'color' \| null` | `null` | 확장 3. 조건 대상 지표(`EchartsTreemapHighlightTarget`). `null`이면 강조 없음 |
| `highlightOperator` (`highlight_operator`) | `'>' \| '≥' \| '<' \| '≤' \| '='` | `'≥'` | 확장 3. 비교 연산자(`EchartsTreemapHighlightOperator`, `Comparator` 값) |
| `highlightThreshold` (`highlight_threshold`) | `number \| string \| null` | `null` | 확장 3. 기준값 |

`EchartsTreemapLabelType`에 `Template = 'template'`을 추가했다. 확장 3을 위해 `EchartsTreemapHighlightTarget`(`Size = 'size'`, `Color = 'color'`) 열거형과 `EchartsTreemapHighlightOperator` 타입을 추가했다.

### 트리 노드
- 쿼리 결과 행에는 groupby 열 + 지표 2개(크기, 색)가 들어온다.
- 기존 `utils/treeBuilder.ts`의 `treeBuilder(data, groupBy, metric, secondaryMetric)`를 고치지 않고 그대로 써서, 각 노드의 `secondaryValue`에 색 지표 값을 받는다.
- 화면용 노드 타입 `TreemapNodeItem` = ECharts `TreemapSeriesNodeItemOption` + `secondaryValue` + `groupAverage`. 맨 아래 칸(잎)에만 `secondaryValue`를 붙이고(유한한 숫자일 때만), 확장 2를 켜면 그룹 칸에 `groupAverage`를 붙여, 라벨·툴팁 함수가 `params.data`에서 다시 읽는다.
- 확장 1을 쓰면 쿼리 결과 행에 `<색 지표>__<기간>` 열(예: `종가__1 day ago`)이 더 들어온다. `transformProps`가 행을 복사해 색 지표 값을 증감률로 바꾼 뒤 `treeBuilder`에 넘긴다. 원래 `queriesData`와 `treeBuilder`는 바꾸지 않는다.

### DB
새 테이블은 없다. 차트 설정은 메타데이터 DB의 차트 `params`(JSON)에 formData로 저장되므로, 필드를 추가하면 함께 저장된다.

## 3) 함수, 클래스

경로: `superset-frontend/plugins/plugin-chart-echarts/src/Treemap/`

| 파일 | 함수·객체 | 변경 |
|---|---|---|
| `colorUtils.ts` (새 파일) | `getDivergingColor(value, range, convention)` | 값→색. 0 중심 발산형, 범위 초과 고정 |
| | `getConventionColors(convention)` | 색 방식별 증가·감소색 |
| | `formatSigned(formatter, value)` | 양수에 `+` 부호를 붙여 표시 (칸 글자, 툴팁, 범례) |
| | `normalizeColorRange(range)` | 잘못된 범위를 기본 5로 |
| | `NEUTRAL_COLOR`, `DEFAULT_COLOR_RANGE` | 상수 |
| `types.ts` | `EchartsTreemapFormData`, `DEFAULT_FORM_DATA`, `EchartsTreemapLabelType`, `EchartsTreemapColorConvention` | 새 필드·기본값·열거형 |
| `transformProps.ts` | `transformProps` | `treeBuilder`에 색 지표 전달, `getNodeColor`로 칸 색 결정, 색 범례(`graphic`) 추가 |
| | `formatLabel` | `Template` 경우 추가 |
| | `formatLabelTemplate` (새 함수) | 자리표시자 치환 |
| | `formatTooltip` | 색 지표 값 줄 추가. 확장 2를 켜면 그룹 툴팁에 가중 평균 줄 추가 |
| | `getWeightedAverage(treeNode)` (새 함수) | 확장 2. 노드 아래 잎들의 크기 가중 평균. 크기 합 0이면 `undefined` |
| | `formatGroupAverage(average)` (새 함수) | 확장 2. 평균을 부호 + 소수 둘째 자리로(`+0.60`). 머리글과 그룹 툴팁에서 쓴다 |
| | `formatGroupHeader(name, average)` (새 함수) | 확장 2. "이름  +평균" 머리글 글자 |
| | `upperLabelFormatter` (`transformProps` 안) | 확장 2. 머리글 전용 formatter. 옵션이 꺼져 있으면 칸 글자와 같은 `formatter`를 그대로 쓴다 |
| | `parseHighlightThreshold(value)` (새 함수) | 확장 3. 기준값을 숫자로. 비었거나 숫자가 아니면 `undefined` |
| | `matchesHighlightCondition(value, operator, threshold)` (새 함수) | 확장 3. `값 <연산자> 기준값` 판정 |
| | `isHighlighted` (`transformProps` 안) | 확장 3. 잎 칸이 조건을 만족하는지. `traverse`에서 테두리 색·굵기를 정한다 |
| | `getPercentChange(current, previous)` (새 함수) | 확장 1. 증감률. 과거 값이 없거나 0이면 `NaN` |
| `colorUtils.ts` | `HIGHLIGHT_BORDER_COLOR`, `HIGHLIGHT_BORDER_WIDTH` | 확장 3. 강조 테두리 `#FCC700`, 굵기 3(목업과 같음) |
| `controlPanel.tsx` | `config` | Query에 `secondary_metric`, Chart Options에 `color_range`·`color_convention`·`label_template`, 라벨 종류에 Template. 색 기준 지표를 고르면 `color_scheme`을 숨기고 범위·방식을 보여 준다. 확장: Query에 `time_compare`, Chart Options에 `show_group_average`, `highlight_condition`·`highlight_operator`·`highlight_threshold`(모두 색 기준 지표가 있을 때만 보임) |
| `buildQuery.ts` | `buildQuery` | 기본 1~4에서는 수정 없음(`secondary_metric` 키는 `superset-ui-core`의 `extractQueryFields`가 자동으로 쿼리 metrics에 넣는다). 확장 1: 색 기준 지표와 `time_compare`가 모두 있으면 `@superset-ui/chart-controls`의 `isTimeComparison`으로 확인한 뒤 `time_offsets`를 추가한다. 없으면 쿼리가 확장 전과 똑같다. |
| `utils/treeBuilder.ts` | `treeBuilder` | **수정 없음.** 기존 `secondaryMetric` 인자 활용 |

## 4) 흐름도

```mermaid
flowchart TD
  A["controlPanel.tsx<br/>secondary_metric, color_range,<br/>color_convention, label_template 선택"] --> B[formData 저장]
  B --> C["buildQuery.ts → buildQueryContext<br/>extractQueryFields가 metric + secondary_metric 요청<br/>(확장 1) time_compare가 있으면 time_offsets 추가"]
  C --> D["/api/v1/chart/data<br/>superset/charts/data/api.py<br/>결과 행에 지표 2개<br/>(확장 1) 지표__기간 열을 groupby 기준으로 붙임"]
  D --> E["transformProps.ts<br/>(확장 1) getPercentChange로 색 지표를 증감률로 바꿈<br/>treeBuilder(data, groupby, metric, secondary_metric)"]
  E --> F{secondary_metric 있음?}
  F -- 아니요 --> G["기존 경로<br/>colorFn(name) 범주색"]
  F -- 예 --> H["getNodeColor<br/>잎: getDivergingColor(secondaryValue, range, convention)<br/>그룹: 연한 머리글 배경<br/>(확장 2) 그룹에 getWeightedAverage<br/>(확장 3) isHighlighted면 노란 테두리"]
  H --> I["formatLabel(label_template), formatTooltip(색 지표 줄),<br/>(확장 2) upperLabelFormatter 머리글 평균,<br/>graphic 색 범례"]
  G --> J["EchartsTreemap.tsx<br/>ECharts treemap 렌더링"]
  I --> J
```

## 5) 사용자 인터페이스

Explore(차트 편집 화면)의 트리맵 설정 패널.

- Query 섹션: Metric 아래에 **Color metric**(색 기준 지표).
- Chart Options 섹션: 색 기준 지표를 고르면 Color scheme 대신 **Color range**, **Color convention**이 나타난다.
- Labels: Label Type에 **Template**이 추가되고, 고르면 **Label Template** 입력 칸이 나타난다.
- 차트: 색 기준 지표를 쓰면 차트 아래 24px를 비우고 오른쪽 아래에 색 범례를 그린다. 툴팁에는 색 지표 값이 한 줄 더 나온다.
- 확장 1: Query 섹션의 Color metric 아래에 **Color: compare with**(비교 기간: 1 day ago, 1 week ago, 1 month ago. 비우면 비교하지 않음). 쓰면 범례·툴팁의 지표 이름이 `종가 (% change vs 1 day ago)`처럼 바뀐다.
- 확장 2: Chart Options의 Color convention 아래에 **Show group average** 체크박스.
- 확장 3: 그 아래 **Highlight condition**(No highlight / Size metric / Color metric). 대상을 고르면 **Operator**(>, ≥, <, ≤, =)와 **Threshold**(기준값) 칸이 나타난다.

아래 그림은 로컬에서 띄운 Superset(백엔드 `apache/superset:6.1.0-dev` + 이 브랜치의 프론트엔드 개발 서버)의 Explore 화면이다. 데이터는 목업과 같은 주식 예시(업종 > 종목, 크기 = 시가총액, 색 = 1일 등락률)를 Postgres에 넣어 썼다.

**그림 1. 바꾸기 전 (색 기준 지표 없음)**: 칸 이름마다 범주색이라 색이 정보를 담지 않는다.

![지금 Superset 트리맵](images/superset-treemap-before.png)

**그림 2. 색 기준 지표 적용 (Data 탭)**: Metric 아래에 Color metric(`SUM(change_pct)`)이 생겼다. 오른 종목은 빨강, 내린 종목은 파랑이고 변동이 클수록 진하다. 칸 글자는 `{name}\n{color}%`.

![색 기준 지표 적용](images/superset-treemap-color-metric.png)

**그림 3. 색 범위·색 방식·칸 내용 형식 (Customize 탭)**: 색 기준 지표를 고르면 Color scheme 대신 Color range(5), Color convention(증가 빨강·감소 파랑)이 나타나고, Label Type = Template일 때 Label Template 칸이 나타난다. 차트 오른쪽 아래에 색 범례(등락률 -5 ~ +5)가 있다.

![색 범위와 칸 내용 형식 설정](images/superset-treemap-color-options.png)

**그림 4. 그룹 평균 머리글 (확장 2)**: Show group average를 켜면 업종 머리글에 크기 가중 평균 등락률이 붙는다(반도체 +2.53, 2차전지 -2.39 등).

![그룹 평균 머리글](images/superset-treemap-group-average.png)

**그림 5. 조건 강조 테두리 (확장 3)**: Highlight condition = Color metric, Operator = ≥, Threshold = 3. 등락률이 3 이상인 SK하이닉스(+3.4), 한미반도체(+6.8), 유한양행에 노란 테두리가 생긴다.

![조건 강조 테두리](images/superset-treemap-highlight.png)

**그림 6. 기간별 비교 (확장 1, 1일 전 대비)**: 색 기준 지표 = `SUM(close)`(종가), Color: compare with = 1 day ago, 시간 범위 = 2026-11-28 하루. 등락률 열 없이 종가만으로 칠했는데 그림 4의 등락률과 같은 색·값이 나온다. 그룹 평균 머리글도 함께 켰다.

![기간별 비교 1일](images/superset-treemap-time-compare.png)

**그림 7. 기간별 비교 (1달 전 대비)**: 같은 차트를 1 month ago로 바꾼 것. 11/10에 상장한 것으로 만든 종목(삼성SDI)은 1달 전 값이 없어 중립색이고 값이 비어 있다.

![기간별 비교 1달](images/superset-treemap-time-compare-month.png)

그림 6, 7의 데이터는 확장 1을 확인하려고 로컬 Postgres에 따로 만든 날짜별 종가 테이블(`stock_daily`, 2026-10-20~11-28, 21종목)이다. 11/28의 1일 등락률을 기존 예시 데이터(`stock_market.change_pct`)와 같게 맞췄고, 나머지 날짜의 가격은 임의로 만든 값이다.

## 6) 문제점 또는 개선점 분석

- **색이 정보를 담지 않던 문제**: 색 기준 지표로 크기와 색을 서로 다른 지표에 쓰게 했다.
- **선버스트와의 차이**: 선버스트는 `secondary_metric`을 "보조 ÷ 주 지표" 비율의 순차형 색(`linear_color_scheme`)으로 칠한다. 등락률처럼 0을 기준으로 오르내리는 값에는 맞지 않아 트리맵은 0 중심 발산형으로 했다. 설정 이름(`secondary_metric`)은 선버스트와 같게 해서 쿼리 코드를 고치지 않았다.
- **진행 중인 upstream PR과의 충돌**: apache/superset#45140(트리맵 하위 칸이 상위 색을 이어받게 수정)이 같은 `transformProps.ts`의 색 처리를 고친다. 충돌 범위를 줄이려고 색 기준 지표가 없을 때는 기존 `colorFn(name, sliceId)` 경로를 그대로 두었다.
- **남은 한계**
  - 색 범위가 고정값이다. 데이터 범위에 맞춰 자동으로 정하는 방식은 확장 단계에서 선택지로 추가할 수 있다.
  - 상위 그룹은 회색으로만 칠한다. 크기 가중 평균은 확장 2(그룹 평균 머리글)에서 글자로 보여 준다.
  - 그룹 평균은 소수 둘째 자리로 고정이라, 값이 아주 작거나(예: 0.004 → `0.00`) 아주 큰 지표에는 맞지 않을 수 있다. 처음에는 잎 칸과 같은 Number format(`SMART_NUMBER`)을 따랐는데 1보다 작은 값이 `+0.6018`처럼 길게 나와서 고정했다.
  - 확장 1은 시작과 끝이 있는 시간 범위 필터가 필요하고, 범위 전체를 합한 값(예: `SUM(close)`)끼리 비교한다. 하루치 등락률을 보려면 시간 범위를 하루로 둬야 한다.
  - 팀 예시 데이터(`stock_market`)에는 날짜 열이 없어, 확장 1을 시연하려면 날짜별 데이터(위 `stock_daily` 같은)가 필요하다.
- **목업(`team9/plan/stock-treemap.html`)과 다른 점**
  - 확장 3: 목업은 세 번째 값(거래량이 평소의 몇 배인지)으로 조건을 건다. 이 방식은 쿼리와, 선버스트와 공유하는 `utils/treeBuilder.ts`까지 바꿔야 해서 이번 범위에서 뺐다. 대신 차트가 이미 조회하는 두 지표(크기, 색) 중 하나로 조건을 건다. 설정 키도 하나(`highlight_condition`)가 아니라 대상·연산자·기준값 세 개다.
  - 확장 3: 표 차트의 조건부 서식 컨트롤(`ConditionalFormattingControl`)은 조건 목록, 색 그라데이션, 데이터셋 열 매핑까지 묶여 있어 트리맵에 맞지 않아, 연산자 값(`Comparator`)만 재사용하고 설정 칸은 단순하게 만들었다.
  - 확장 2: 목업은 머리글에 `+2.45%`처럼 `%`를 붙이지만, 구현은 지표 단위를 알 수 없어 `+2.45`로 쓴다(칸 글자는 Label Template에서 `{color}%`로 붙인다). 머리글은 Label Type과 상관없이 "그룹 이름 + 평균"이다.
  - 확장 1: 목업처럼 1일·1주·1달 전을 고를 수 있다. 목업은 기간마다 미리 계산된 값을 쓰지만, 구현은 쿼리를 한 번 더 실행해 계산한다.
  - 새 화면 문구는 영어(`t()`)로만 넣었다. 한국어 번역(`superset/translations/ko`)은 추가하지 않았다.
  - 색은 고정 팔레트라 다크 테마에서 대비를 따로 확인해야 한다.

## 7) 기타 (개발 환경·테스트)

### 개발 환경 (Windows, 2026-11-08)
- 저장소: `team9/main`에서 `feature/treemap-color` 브랜치. 프론트엔드 의존성은 `npm install`로 설치했다(6.1.0의 `package-lock.json`이 `package.json`과 맞지 않아 `npm ci`가 실패함).
- 백엔드: 소스로 이미지를 빌드하는 대신 공식 이미지 `apache/superset:6.1.0-dev`를 Docker로 띄웠다(포트 8088). 예시 데이터는 별도 Postgres 컨테이너.
- 프론트엔드: 호스트에서 `npm run dev-server`(포트 9000)를 띄워 백엔드에 프록시했다.
- 겪은 문제와 해결 (모두 로컬 실행용, 커밋하지 않음)
  - 개발 서버 프록시가 `zstd` 실행 파일을 요구함 → Node 내장 zstd를 호출하는 작은 대체 실행 파일을 PATH에 넣음
  - 백엔드 CSP가 개발 서버 스크립트를 막음 → 로컬 컨테이너 설정에서 `TALISMAN_ENABLED = False`
  - `webpack.config.js`의 geostyler 규칙 정규식이 `/` 경로만 잡아 Windows에서 지도 플러그인 빌드가 실패함 → 정규식을 `[\\/]`로 바꿔 실행
- 확장 1~3 작업 때 추가로 겪은 문제 (2026-11-29, 모두 로컬 확인용, 커밋하지 않음)
  - 예시 데이터 `stock_market`에 날짜 열이 없어 확장 1을 확인할 수 없음 → 같은 Postgres에 날짜별 종가 테이블 `stock_daily`를 만들고 데이터셋으로 등록
  - `npx tsc -b plugins/plugin-chart-echarts`는 `test/` 폴더를 검사하지 않아 새 테스트 파일의 타입 오류를 놓침 → 개발 서버의 타입 검사에서 발견해 고침

### 테스트

추가한 테스트 (`superset-frontend/plugins/plugin-chart-echarts/test/Treemap/`):

| 파일 | 확인하는 것 |
|---|---|
| `colorUtils.test.ts` (새 파일) | 0·NaN은 회색, kr/us 증가·감소색, 범위 초과 고정, 중간 값 보간, 잘못된 범위 처리 |
| `transformProps.test.ts` | 색 기준 지표 없으면 기존 범주색·범례 없음, 있으면 잎 색·그룹 회색·범례, color_range·us 적용, 툴팁에 색 지표, label_template 치환 |
| `buildQuery.test.ts` | `secondary_metric`이 쿼리 metrics에 들어가는지 |
| `groupAverage.test.ts` (새 파일, 10개) | 확장 2. 가중 평균 계산(목업 예시 수치 → +2.45), 평균 형식(소수 둘째 자리 `+0.60`, `-2.39`, `0.00`), 잎 칸 글자 형식은 그대로인지, 머리글 글자, 옵션이 꺼지면 머리글이 기존과 같음(Template 포함), 색 기준 지표가 없으면 동작 안 함, 크기 합 0, 다단계 groupby, 그룹 툴팁 |
| `highlight.test.ts` (새 파일, 8개) | 확장 3. 연산자별 판정과 경계값(같을 때), 기준값 해석, 조건을 만족하는 칸만 테두리, 크기 지표 조건, 조건 없음·기준값 비었음·색 기준 지표 없음이면 기존과 같음, 교차 필터 스타일 유지 |
| `timeCompare.test.ts` (새 파일, 9개) | 확장 1. `time_compare`나 색 기준 지표가 없으면 쿼리가 확장 전 `buildQuery`와 완전히 같음, 있으면 `time_offsets`만 추가됨, 증감률 계산(71,400/70,000 → +2.0 등), 과거 값 없음·0이면 중립색·값 없음, 그룹 평균에서 제외 |

실행 방법:

```bash
cd superset-frontend
npx jest plugins/plugin-chart-echarts/test/Treemap
```

> Windows에서는 jest 설정의 `testRegex`가 `/` 경로 기준이라 위 명령으로 테스트가 안 잡힌다. 그때는 `npx jest --testRegex "plugin-chart-echarts[\\/]test[\\/]Treemap[\\/].*\.test\.ts$"`로 실행한다.

결과(기본 1~4, 2026-11-07, Windows 로컬):
- jest: 테스트 묶음 3개, 테스트 18개 모두 통과
- 타입 검사 `npx tsc -b plugins/plugin-chart-echarts`: 오류 없음
- eslint: 오류 없음(단, Windows 경로 문제로 `transformProps.ts`, `types.ts`는 타입 기반 규칙이 실행되지 않았다. CI(리눅스)에서 다시 확인한다.)

결과(확장 1~3 추가 후, 2026-11-29, Windows 로컬):
- jest: 테스트 묶음 6개, 테스트 45개 모두 통과(기존 18개는 수정 없이 통과, 새로 27개)
- 타입 검사 `npx tsc -b plugins/plugin-chart-echarts`: 오류 없음. 이 명령은 `test/` 폴더를 검사하지 않아, 새 테스트 파일은 개발 서버(`npm run dev-server`)의 타입 검사로 확인했다. 처음에 형 변환 오류가 나와 고쳤다.
- eslint: 트리맵 `src/`, `test/` 폴더에서 새로 생긴 오류 없음. `team9/main`에 원래 있던 `transformProps.ts`의 오류 2건(`GROUP_BG_COLOR` 정의 순서, `'#fff'` 색)은 고쳤다(정의를 사용 위치 앞으로 옮김, 테마 토큰 `theme.colorWhite`로 바꿈. 값이 같은 `#fff`라 화면은 같다). 남은 오류는 원래 있던 `buildQuery.ts`의 `sort_by_metric`·`row_limit` camelcase 3건, 수정하지 않은 `stories/Treemap.stories.tsx`의 의존성 규칙 1건, 그리고 Windows 작업 폴더의 줄바꿈(CRLF) prettier 오류다(저장소에는 LF로 저장된다). `transformProps.ts`, `types.ts`는 Windows 경로 문제로 타입 기반 규칙을 끄고(`--parser-options project:null`) 실행했다. 타입 기반 규칙은 CI(리눅스)에서 확인해야 한다.
- 화면 확인: 로컬 Superset에서 새 옵션을 쓰지 않는 차트 두 개(색 기준 지표 없음/있음)를 `team9/main`과 이 브랜치에서 각각 캡처해 비교했고, 픽셀까지 같았다. 평균 형식 고정과 eslint 수정 뒤에도 다시 비교해 같았고, 그룹 평균을 쓰지 않는 조건 강조 차트도 수정 전 캡처와 픽셀까지 같았다.
