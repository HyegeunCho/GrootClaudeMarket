# Multi-Agent

Claude Code, Codex, Antigravity에서 같은 여섯 가지 스킬을 사용하는 플러그인입니다. **방식과 할 일만 입력하면** 현재 대화의 에이전트가 역할, 작업 범위, 성공 조건을 정해 보여 준 뒤 실행합니다. `--plan`을 붙이면 구성만 확인할 수 있습니다.

```text
/multi-agent:verify 보상 수령을 연타해도 한 번만 지급되도록 고치고 실패 후 재시도도 확인해 줘.
$multi-agent:auto --plan 서버와 클라이언트의 저장 규격을 맞추고 마지막에 분야별 리뷰를 해 줘.
```

## 설치

이 저장소의 최상위 폴더에서 사용하는 앱에 해당하는 명령을 실행합니다. 같은 이름의 마켓이 이미 등록되어 있다면 추가 단계를 생략합니다. 기존 Git 마켓을 쓰는 경우 해당 마켓에 새 버전이 반영된 뒤 업데이트하세요.

**Claude Code**

```sh
claude plugin marketplace add "$PWD"
claude plugin install multi-agent@groot-claude-market
claude plugin details multi-agent@groot-claude-market
```

열려 있는 세션에서는 `/reload-plugins`를 실행합니다. 설치 전 시험하려면 `claude --plugin-dir "$PWD/plugins/multi-agent"`로 시작할 수도 있습니다.

**Codex**

```sh
codex plugin marketplace add "$PWD"
codex plugin add multi-agent@groot-claude-market
codex plugin list --marketplace groot-claude-market
```

앱을 다시 열거나 새 세션을 시작하고 `$`로 Multi-Agent의 스킬을 선택합니다. 설치한 CLI가 `plugin` 명령을 제공하지 않으면 앱의 플러그인 관리 화면에서 이 로컬 마켓을 추가합니다.

**Antigravity**

마켓에서 받은 저장소의 플러그인 폴더를 [Antigravity CLI](https://antigravity.google/docs/plugins/)로 설치합니다. 설치 후 앱의 Plugins → Installed에서 Multi-Agent를 확인하고 채팅에서 `/auto`, `/verify`, `/parallel`, `/best-of`, `/council`, `/review`를 선택합니다.

```sh
agy plugin install "$PWD/plugins/multi-agent"
agy plugin list --json
```

실제 위임에는 호스트의 서브 에이전트 생성 기능과 사용 권한이 필요합니다. 별도의 API 키나 상주 서버를 구성할 필요가 없습니다. 로컬 보조 도구는 Python 3.9 이상 표준 라이브러리를 사용합니다. Git worktree 방식의 후보 격리에는 Git도 필요합니다.

### 기존 Git 마켓을 유지하고 로컬 변경을 먼저 쓰려면

기존 `groot-claude-market`을 그대로 두고 별도 이름의 로컬 복사본을 만들 수 있습니다. 아래 예시에서 `MARKET`은 아직 없는 경로로 지정하세요. 이미 같은 플러그인의 배포판을 사용하는 앱에서는 두 버전을 동시에 활성화하지 마세요.

```sh
MARKET="$HOME/multi-agent-local-1.1.0"
python3 -I -B plugins/multi-agent/scripts/multi.py local-market "$MARKET"

claude plugin marketplace add "$MARKET"
claude plugin install multi-agent@multi-agent-local

codex plugin marketplace add "$MARKET"
codex plugin add multi-agent@multi-agent-local
```

로컬 복사본에는 이후 소스 변경이 자동으로 적용되지 않습니다.

## 어떤 방식을 고를까

| Claude Code | Codex | 입력 예시 |
|---|---|---|
| [`/multi-agent:auto`](skills/auto/SKILL.md) | `$multi-agent:auto` | 이벤트 저장이 간헐적으로 실패하는 원인을 조사하고 수정해 줘. |
| [`/multi-agent:verify`](skills/verify/SKILL.md) | `$multi-agent:verify` | 이번 변경이 원래 요구사항을 충족하는지 새 검증자에게 확인시켜 줘. 수정하지 마. |
| [`/multi-agent:parallel`](skills/parallel/SKILL.md) | `$multi-agent:parallel` | 공통 API 규격을 먼저 정하고 클라이언트와 서버를 나눠 구현해 줘. |
| [`/multi-agent:best-of`](skills/best-of/SKILL.md) | `$multi-agent:best-of` | 탐색 알고리즘 3개를 비교해 줘. 같은 테스트를 모두 통과한 후보 중 중앙 실행 시간이 가장 짧은 개선안을 적용해 줘. |
| [`/multi-agent:council`](skills/council/SKILL.md) | `$multi-agent:council` | 저장 구조를 세 가지로 제안하고 구현 비용, 복구 가능성, 확장성으로 익명 심사해 줘. |
| [`/multi-agent:review`](skills/review/SKILL.md) | `$multi-agent:review` | 변경분을 데이터 정합성, 성능, 테스트 누락 관점에서 검토해 줘. |

Auto는 작은 작업을 직접 처리할 수 있습니다. 지정한 방식을 조합하려면 “병렬 구현 후 독립 검증”처럼 순서를 덧붙이세요. 메인이 통합한 변경분을 다음 단계의 입력으로 사용합니다.

## 역할과 실행 제한

- **계획만 확인**하려면 요청 앞에 `--plan`을 붙이거나 “계획만”이라고 적습니다. 읽기 전용으로 범위를 조사하고, 위임·테스트·수정은 시작하지 않습니다.
- **모델**을 생략하면 별도 역할은 현재 앱의 기본 서브 에이전트가 맡습니다. 지정하려면 “검증자는 `<모델 ID>`로 실행해 줘”처럼 현재 앱에서 지원하는 모델 ID와 역할을 함께 적습니다. 지원하지 않는 역할은 이유와 함께 보류합니다.
- **기본 규모**는 메인 외 동시 작업자 최대 3명입니다. 후보 비교는 3개로 시작하고, 익명 심사는 제안자 3명과 별도 심사자 2명이 1회 평가합니다. 호스트 한도에 따라 순차 진행할 수 있습니다. 같은 모델을 쓰는 별도 에이전트는 동일 모델이라고 표시합니다.
- **자동 수정**은 기본 0회입니다. 최초 구현은 그대로 수행합니다. 검토 후 수정을 요청하면 최대 2회, “최대 1회 수정”처럼 횟수를 명시하면 최대 3회까지 지정할 수 있습니다. 후속 단계와 Bridge가 같은 한도를 공유합니다.
- **작업 범위**는 메인이 먼저 정합니다. 경로 검사는 파일 충돌을 미리 찾는 데 사용합니다. 운영체제의 접근 차단 기능은 제공하지 않습니다. 검토자와 심사자는 읽기 전용으로 작업합니다.
- **후보 평가**에서는 필수 조건을 먼저 검증합니다. 기존 결과보다 나은 후보가 없으면 원본을 유지합니다. 미커밋 파일이 있는 저장소에서는 자동 worktree 생성을 중단하고 현재 입력을 포함하는 별도 복사본을 검토합니다.

## 영상·오디오 검수

**1.1.0**부터 [미디어 검수](references/media-qa.md)를 Auto와 Verify에 연결했습니다. 관찰자는 화면과 소리를 따로 설명하고 메인이 [로컬 시차 계산](references/tools.md#영상과-소리의-시차)과 수정 전후 비교를 수행합니다. 외부 관찰을 요청할 때는 Agent Bridge 3.5.0 이상에서 미디어 지원을 확인합니다.

```text
/multi-agent:verify A.mp4의 8~10초만 Gemini에 보내 화면 전환과 효과음을 확인해 줘. 허용 시차는 0~30ms야.
```

## Agent Bridge 선택 연동

기본 실행에는 Agent Bridge가 필요 없습니다. 다른 앱에 역할을 지정하려면 해당 프로젝트에 Agent Bridge를 연결하고 대상 CLI의 준비 상태를 확인하세요.

```text
$multi-agent:review 보상 로직의 데이터 정합성은 Claude Desktop, 회귀 테스트 누락은 로컬 검토자에게 맡겨 줘.
/multi-agent:parallel --plan 서버 코드는 Codex, 클라이언트 코드는 로컬 에이전트에게 맡겨 줘.
```

[Bridge 채팅 연동 절차](references/bridge.md)는 실제 프로젝트의 접근 범위와 권한을 확인합니다. 전송에는 사용자 요청에 필요한 자료만 사용합니다. 데스크톱과 CLI에서 요청별 모델·추론 강도와 호스트가 확인한 실행값을 구분합니다. 새 문맥이 필요한 검증이나 익명 심사에 기존 대화 기록이 남는 앱을 사용하면 독립성을 보장할 수 없습니다. 이 경우 독립 검증 여부와 보조 의견을 구분합니다.

## 개발 및 검사

[공통 실행 절차](references/orchestration.md)에서 역할 배정과 예산을 관리하고, 각 스킬에는 해당 방식의 판단 기준을 둡니다. [도구 사용법과 JSON 예시](references/tools.md)에는 병렬 경로 검사, 후보 격리와 선정, 익명 ID 배정 방법이 있습니다.

저장소 루트에서 다음 검사를 실행할 수 있습니다.

```sh
claude plugin validate --strict .
claude plugin validate --strict plugins/multi-agent
claude plugin validate --strict plugins/multi-agent/skills
python3 -B -m unittest discover -s plugins/multi-agent/tests -v
```

테스트는 임시 저장소와 로컬 입력만 사용합니다. 실제 수신 앱이나 모델을 호출하지 않습니다. 설치 후에는 각 앱에서 `auto --plan`으로 계획을 확인한 뒤 작은 변경을 대상으로 `review`를 실행해 실제 참여 역할과 근거를 확인하세요.
