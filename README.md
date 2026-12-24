# GrootClaudeMarket

개인용 Claude Code 플러그인 마켓플레이스입니다. Multi-Agent와 Agent Bridge는 Codex와 Antigravity도 지원합니다.

## 포함된 플러그인

| 플러그인 | 설명 | 구성 요소 |
|---------|------|----------|
| [`multi-agent`](plugins/multi-agent/README.md) | Claude Code, Codex, Antigravity에서 독립 검증, 병렬 분담, 후보 비교, 익명 심사, 분야별 검토를 실행하거나 자동 선택 | skills, scripts |
| [`agent-bridge`](plugins/agent-bridge/README.md) | 문구 한 줄로 세 앱의 설치·등록·연결을 진행하고 여러 프로젝트에서 Codex·Claude Code·Antigravity가 업무를 자동 수신해 구현·검토·QA·재검증 진행, 에이전트별 데스크톱·CLI와 모델·추론 강도 선택 및 GameOps 프로젝트 직접 조회·원화 생성·화면 QA 연동 | skill, MCP, hooks, monitor, sidecar |
| `clean-architecture-ddd` | 클린 아키텍처와 DDD 기반 Feature 구현 지침 | skills, commands |
| `workflow-documenter` | 작업 워크플로우를 마크다운으로 문서화 | skills, agents |
| `atomic-decomposition` | 기획·구현 의도를 Layer(L0~L4)와 Atom(1문서 1결정) 단위로 분해하여 문서화하고 책으로 엮음 | skills, commands |
| `game-studio` | 게임 기획·영상과 이미지 기반 제작·구현·조작감 개선·밸런스 시뮬레이션·QA·AI 플레이 테스트를 진행하며 문서와 결정 기록을 동기화하는 스킬 10종 | skills |
| `creative-thinking` | 새 아이디어 발상과 다양한 관점에서의 가설 검토 | skills |

### multi-agent

할 일과 방식을 입력하면 역할과 검증 기준을 먼저 정한 뒤 실행합니다. `auto`, `verify`, `parallel`, `best-of`, `council`, `review` 중 하나를 선택합니다. 기본은 로컬 서브 에이전트이며 다른 앱을 요청할 때만 Agent Bridge를 사용합니다. `--plan`을 붙이면 실행 전에 구성을 확인할 수 있습니다.

```text
/multi-agent:parallel 클라이언트와 서버의 작업 영역을 나눠 구현하고 통합 검증해 줘.
$multi-agent:auto --plan 변경한 보상 로직을 여러 관점에서 검토해 줘.
```

[세 앱의 설치 방법과 사용 예시](plugins/multi-agent/README.md)를 참고하세요.

### agent-bridge

2.2.0부터 Claude Code, Codex, Antigravity의 데스크톱 앱이나 대화형 CLI에서 [현재 채팅으로 업무를 나누고 결과를 취합](plugins/agent-bridge/README.md#현재-채팅에서-업무-나누기)할 수 있습니다. 위임한 업무는 등록된 프로젝트에서 각 비대화형 CLI로 실행됩니다. 별도 수신 앱이나 GameOps가 필요 없습니다.

플러그인을 설치하고 앱을 다시 연 다음, 사용할 폴더의 Claude Code 대화에 아래 한 줄을 보냅니다. 세 앱의 플러그인 설치, 폴더 등록, 자동 수신 준비와 Claude 연결을 한 번에 진행하고 직접 할 일이 남으면 알려 줍니다.

```text
agent-bridge setup
```

연결 상태는 `agent-bridge doctor`로 확인합니다. 연결한 대화를 닫았다면 새 대화에서 `agent-bridge connect`를 보내 이어받습니다. [빠른 시작과 전체 문구](plugins/agent-bridge/README.md#빠른-시작)를 참고하세요.

1.5.0부터 GameOps가 프로젝트의 상대 경로와 작업 범위를 전달하면 각 앱이 같은 폴더에서 파일과 Git 변경을 직접 확인합니다. 기존 파일 수정과 새 파일 생성은 변경안으로 검토한 뒤 승인하여 반영합니다. 원화 생성과 화면 QA는 별도의 교환 폴더를 사용합니다. 2.1.1에서는 구독 로그인과 API를 모두 지원하고 [계정과 사용량](plugins/agent-bridge/README.md#계정과-사용량-조회)을 `agent-bridge status`로 확인합니다. [에이전트별 CLI](plugins/agent-bridge/README.md#에이전트별-cli-모드)를 선택하고 실행 명령, 모델과 추론 강도를 지정할 수 있습니다. 데스크톱과 CLI는 실제 프로젝트에서 작업하고 같은 채팅에서도 요청별로 권한·모델·추론 강도를 바꿀 수 있습니다. 특정 파일만 허용하려면 `scope=files`를 지정합니다. 여러 로컬 프로젝트의 수신함과 권한을 분리하고 현재 작업 폴더에 맞는 프로젝트를 찾습니다. 세 앱 간 직접 위임에는 GameOps나 별도 API 키가 필요 없습니다.

**새 프로젝트는 기본적으로 쓰기를 허용합니다.** 읽기 전용으로 등록하려면 `agent-bridge setup --read-only`를 보내세요. 기존 프로젝트는 [쓰기 권한 변경 방법](plugins/agent-bridge/README.md#프로젝트별-쓰기-권한)을 따라 수신 설정을 유지하면서 쓰기만 끄거나 켤 수 있습니다.

### clean-architecture-ddd

클린 아키텍처와 도메인 주도 설계(DDD) 원칙에 따른 코드 구현을 지원합니다.

**Commands:**
- `/refactor-feature` - Feature 단위 리팩토링
- `/refactor-project` - 프로젝트 전체 리팩토링
- `/review-architecture` - 아키텍처 리뷰

**Skills:**
- 클린 아키텍처 원칙 적용
- Unity 프로젝트용 클린 아키텍처 가이드

### workflow-documenter

완료된 작업의 워크플로우를 마크다운 문서로 자동 기록합니다.

**사용 시점:**
- 다단계 구현이 완료되었을 때
- 복잡한 문제가 해결되었을 때
- 코드베이스에 중요한 변경이 있었을 때

### atomic-decomposition

기획서·회의 메모·기능/버그 요청에 담긴 결정사항을 Layer(L0~L4 추상 계층)와 Atom(1문서 1결정) 문서로 분해해 저장합니다.

**사용법:**
- `/atomic-decomposition:atomic-decomposition init [저장소 경로]` - Layer·Atom 문서 저장소 초기화
- `/atomic-decomposition:atomic-decomposition <요청문 또는 문서 경로>` - 결정사항 분해·문서화
- `/atomic-decomposition:book [outline | build | html | <부·장 이름>]` - 저장소와 컨텍스트 문서(기획서·지침·프롬프트)를 사람이 읽는 책으로 엮기

**책 만들기:**
- 여는 글이 책 전체를 꿰는 장면으로 시작하고, 장마다 만나는 장면을 표로 보여 줍니다.
- 본문은 읽는 사람의 여정(사용 흐름 → 운영·검증 등)을 따라 장면마다 한 장입니다. 결정을 목록으로 늘어놓지 않고 편집한 글로 풀어 쓰며, 문단 끝마다 근거 원문 링크가 붙습니다.
- 부록에는 원문을 고치지 않고 싣습니다. 결정(Atom)은 L0~L4 Layer별로 묶이고, 지난 버전은 지금의 결정 아래에 놓입니다.
- 결과물은 상대 링크로만 이어진 GitBook용 md(`md/`)입니다. `html`로 요청하면 스타일 지침(`book/guides/html.md`)에 따라 웹에서 읽는 HTML 책으로 엮습니다. 원하는 분위기를 말하면 그쪽을 따릅니다.
- Node 20 이상이 필요하고 따로 설치할 것은 없습니다.

### game-studio

**v1.3.0**에서는 아이디어, 플레이 영상, 스크린샷이나 콘셉트 이미지로 시작할 수 있습니다. 게임 프로젝트 폴더에서 Claude Code를 열고 원하는 작업을 요청하세요. 필요한 문서를 먼저 읽고, 없는 문서는 에이전트가 생성하고 채웁니다. 개별 스킬에서도 같은 절차를 적용합니다.

```text
/game-studio:game-production 도심 배송 경로를 계획하는 웹 게임을 만들어 줘. 두 경로 중 하나를 고르고 결과를 비교할 수 있게 해 줘.
/game-studio:game-visual-reference 첨부한 스크린샷에서 필요한 이미지와 UI 상태를 분석만 해 줘.
/game-studio:game-visual-reference captures/scene.mp4의 4~6초를 참고해 이미지를 만들고 화면 전환을 구현해 줘. 영상 레퍼런스 품질 개선은 3회 진행해 줘.
/game-studio:game-system-design 리듬 게임의 판정 기준을 바꾸고 기존 기획서와 검증 조건을 맞춰 줘.
/game-studio:game-level-generator 주말마다 관람객이 몰리는 박물관 경영 시나리오를 세 가지 만들어 줘.
/game-studio:game-feel 합성이 끝나는 순간을 더 분명하게 보여 줘. 끌기를 취소했을 때는 성공 효과가 나오지 않는지도 확인해 줘.
/game-studio:game-playtest-agent dist/index.html을 초심자와 숙련자로 각각 플레이하고 첫 선택과 실수 복구를 비교해 줘. 게임은 수정하지 마.
/game-studio:game-balance-simulation 같은 시드로 절약과 즉시 구매 전략의 첫 확장까지 걸린 일수를 비교해 줘. 가격은 바꾸지 마.
```

| 명령 | 작업 | 읽고 관리하는 문서 |
|---|---|---|
| [`/game-studio:game-brief`](plugins/game-studio/skills/game-brief/SKILL.md) | 핵심 행동, 재미 가설, 검증 범위 설정 | 브리프 |
| [`/game-studio:game-system-design`](plugins/game-studio/skills/game-system-design/SKILL.md) | 규칙, 예외, 기술 설계, 인수 조건 정의 | 브리프와 시스템 |
| [`/game-studio:game-worldbuilding`](plugins/game-studio/skills/game-worldbuilding/SKILL.md) | 세계관·표현 기준과 상황별 피드백 설계 | 브리프와 세계관 |
| [`/game-studio:game-visual-reference`](plugins/game-studio/skills/game-visual-reference/SKILL.md) | 장면 분석, 리소스 생성, 연출 구현과 비교 | 브리프와 영상·이미지 기반 제작 문서 |
| [`/game-studio:game-level-generator`](plugins/game-studio/skills/game-level-generator/SKILL.md) | 코스·분기·웨이브·성장 구간 등 콘텐츠 생성과 검증 | 시스템과 콘텐츠 |
| [`/game-studio:game-feel`](plugins/game-studio/skills/game-feel/SKILL.md) | 입력 반응, 타격감, 이동·보상 연출과 중단 처리 개선 | 시스템과 조작감 |
| [`/game-studio:game-balance-simulation`](plugins/game-studio/skills/game-balance-simulation/SKILL.md) | 전략·시드별 난이도와 경제·성장 비교, 변경안 검증 | 시스템과 밸런스 |
| [`/game-studio:game-playtest-agent`](plugins/game-studio/skills/game-playtest-agent/SKILL.md) | 화면을 보고 다음 입력을 선택하는 AI 플레이어의 탐색과 비교 | 요청 시 AI 플레이 테스트 기록 |
| [`/game-studio:game-automated-qa`](plugins/game-studio/skills/game-automated-qa/SKILL.md) | 규칙·진행·저장·화면 회귀 검사 | 시스템과 QA |
| [`/game-studio:game-production`](plugins/game-studio/skills/game-production/SKILL.md) | 단계 선택, 구현·빌드·검증과 이어하기 | 브리프, 진행 기록과 수행 단계의 문서 |

#### 실제 빌드를 AI 플레이어로 탐색하기

`game-playtest-agent`는 초심자, 캐주얼, 숙련자, 최적화, 탐색, 실수 복구, 방치 관점으로 플레이합니다. 에이전트가 입력마다 실제 화면을 보고 다음 행동을 선택합니다. 단일 HTML에는 Chrome과 Playwright를 쓰는 [로컬 실행기](plugins/game-studio/scripts/game-playtest.md)를 제공합니다. 포털과 별도 모델 로그인 없이 실행할 수 있습니다. 다른 플랫폼은 해당 환경의 조작 도구가 필요합니다.

기본 시행은 초심자 한 판, 최대 10회 조작과 180초입니다. 독립 실행에서는 원본을 유지하고 화면과 입력 기록을 근거로 결과를 답합니다. 문서화나 통합 제작 시에는 `docs/game/playtest.md`에 정리합니다. 사람의 선호와 실제 기기 반응 속도는 별도로 평가하세요.

#### 조작감과 밸런스를 함께 검증하기

`/game-studio:game-production 추월할 때 속도감이 느껴지는 레이싱 게임을 만들어 줘. 방치와 적극적인 추월로 첫 강화까지 걸리는 경주 수도 비교해 줘.`처럼 요청하면 두 단계를 함께 사용합니다. 각 단계는 단독 실행할 수도 있습니다.

- `game-feel`은 첫 반응과 판정, 다음 입력이 가능한 시점을 구분하고 정상·중단 상황을 실제 조작으로 비교합니다. 영상 기준이 있으면 장면과 개선 횟수를 공유합니다. 기본 문서는 `docs/game/feel.md`입니다.
- `game-balance-simulation`은 실제 규칙으로 같은 시드의 전략을 비교하고 목표에 도달하지 못한 판도 기록합니다. 프로젝트의 테스트 환경이나 [선택형 반복 실행 도구](plugins/game-studio/scripts/simulate-balance.md)를 사용합니다. 기본 문서는 `docs/game/balance.md`입니다.
- 판정이나 조작 기회가 바뀌면 관련 실험을 다시 실행합니다. 자동 QA는 대표 입력과 반례 시드를 받아 빌드에서 재현합니다. 실제 플레이어의 선호와 재미는 별도로 확인합니다.

#### 영상·이미지로 제작하기

전체 게임을 요청할 때 `game-production`에 자료를 함께 주면 필요한 단계에 `game-visual-reference`를 포함합니다. 한 장면만 다듬을 때는 직접 호출할 수 있습니다. 분석·비교만 요청하면 파일을 만들지 않습니다.

최초 제작과 첫 비교 후 [품질 개선](plugins/game-studio/skills/game-visual-reference/references/comparison.md)은 **요청 전체에서 최대 2회** 진행합니다. 목표를 충족하면 일찍 끝낼 수 있습니다. “영상 레퍼런스 개선 4회”처럼 횟수를 지정하면 해당 횟수만큼 진행합니다. 0회는 최초 결과와 비교까지만 수행합니다. 제작·QA·이어하기에서 횟수를 공유하며, 변경 구간과 가려질 수 있는 중요한 단서를 중심으로 재검사합니다.

제작 시 [장면의 관찰 근거](plugins/game-studio/skills/game-visual-reference/references/analysis.md), [리소스 규격과 생성 결과](plugins/game-studio/skills/game-visual-reference/references/assets.md), [연출 시간표와 비교 결과](plugins/game-studio/skills/game-visual-reference/references/motion.md)를 기본적으로 `docs/game/reference.md`에 기록합니다. 프로젝트 내부의 원본·채택 파일을 **참조 미디어**로 연결하면 같은 경로의 내용이 바뀌어도 재검토 대상으로 표시합니다. 영상 열람과 이미지 생성은 실행 환경이 지원하는 도구를 사용하며, 접근하지 못한 구간과 미제작 리소스는 구분해 보고합니다.

#### 작업 중 동기화

- **기존 자료를 우선합니다.** 한 문서가 여러 역할을 맡아도 됩니다. 기본 위치는 `docs/game/`이며 `sync.json`이 문서 경로와 마지막으로 검토한 내용을 식별하는 해시를 보관합니다. 현황 확인이나 읽기 전용 검토에서는 파일을 만들지 않습니다.
- **[Atomic Decomposition](#atomic-decomposition)은 필수 의존성입니다.** [Claude Code의 의존성 설정](https://code.claude.com/docs/en/plugins/dependencies)으로 설치 시 같은 마켓에서 함께 가져옵니다. 에이전트는 기존 결정 저장소를 찾아 사용하며, 저장소가 없으면 초기화합니다. 사용자 요청과 에이전트 판단으로 결정이 달라지면 관련 문서와 Atom을 함께 개정합니다. 같은 결정은 재사용합니다. 사용자가 자동 저장을 허용한 범위를 따르며 필요한 승인이 남으면 미완료로 표시합니다.
- **완료 전 검사합니다.** [공통 지침](plugins/game-studio/workflow.md)에 따라 에이전트가 내용과 실제 동작을 대조하고, 검사 도구가 작성 누락·이전 버전 참조·검토 후 변경을 찾습니다. Claude Code에서는 해당 스킬의 종료 훅이 현재 세션에 남은 동기화 작업을 한 번 더 확인합니다. 중단된 작업은 다음 실행에서 재검토합니다.
- **[EGM](https://github.com/google/elephant-goldfish-model)은 선택 사항입니다.** 사용자가 `/egm:egm-review docs/game/system.md` 등으로 시작한 검토의 결과를 반영할 수 있습니다.

#### 이전 버전에서 업데이트

등록된 마켓에 새 버전이 반영되면 터미널에서 `claude plugin update game-studio@groot-claude-market`을 실행하고 Claude Code에서 `/reload-plugins`로 다시 불러옵니다. 비필수 통신을 차단한 환경 등에서 의존성 설치가 보류되면 `/plugin install atomic-decomposition@groot-claude-market`으로 설치한 뒤 두 플러그인이 모두 활성화됐는지 확인하세요.

#### 로컬 실행과 검증

문서 검사에는 Node.js 20 이상이 필요합니다. 추가 패키지 없이 실행됩니다. 유한하고 결정적인 규칙에는 [선택형 도달 가능성 검사](plugins/game-studio/scripts/verify-level.md)도 사용할 수 있습니다.

로컬 개발 중에는 두 플러그인을 함께 불러옵니다. 아래 경로를 실제 경로로 바꾸고 게임 프로젝트에서 실행하세요.

```bash
claude --plugin-dir /path/to/GrootClaudeMarket/plugins/atomic-decomposition --plugin-dir /path/to/GrootClaudeMarket/plugins/game-studio
```

마켓플레이스 저장소에서 다음 명령으로 검증합니다.

```bash
claude plugin validate --strict .
claude plugin validate --strict plugins/game-studio
node --test plugins/game-studio/tests/*.test.mjs
```

### creative-thinking

Gemini의 발상과 관점 검토 기능을 참고해 GameStudio에서 작성한 한국어 스킬을 제품, 서비스, 업무 방식, 콘텐츠 등에도 쓸 수 있도록 확장했습니다. Gemini 연결이나 다른 플러그인 없이 두 스킬을 각각 사용할 수 있습니다.

| 스킬 | 사용 시점 | 결과 |
|---|---|---|
| [`/creative-thinking:generate-fresh-ideas`](plugins/creative-thinking/skills/generate-fresh-ideas/SKILL.md) | 익숙한 해법에서 벗어나고 싶을 때 | 서로 다른 세 분야에서 얻은 대안, 비교 근거와 추천안, 작게 시험할 방법 |
| [`/creative-thinking:get-more-perspectives`](plugins/creative-thinking/skills/get-more-perspectives/SKILL.md) | 기획안의 맹점을 찾거나 피드백을 검토할 때 | 네 가지 이상 관점의 반론, 상충하는 근거를 확인할 실험과 판단을 바꿀 기준 |

같은 대화에서 발상과 검토를 이어 가거나, 이미 정리한 안을 관점 검토 스킬에 바로 전달할 수 있습니다.

```text
/creative-thinking:generate-fresh-ideas 회의를 늘리지 않고 교대 근무자의 인수인계 누락을 줄일 방법을 제안해 줘.
/creative-thinking:get-more-perspectives 방금 추천한 방법을 야간 근무자와 신규 입사자 관점도 포함해 검토하고, 한 팀에서 시험할 방법을 알려 줘.
```

게임 기획에서는 첫 15초의 조작과 결과를 비교하고, 재미 가설을 검토할 때 실제 플레이 기록과 예상 반응을 구분합니다.

## 사용 방법

### 1. 마켓플레이스 추가

```bash
/plugin marketplace add <github-username>/GrootClaudeMarket
```

### 2. 플러그인 설치

```bash
# 개별 플러그인 설치
/plugin install multi-agent@groot-claude-market
/plugin install agent-bridge@groot-claude-market
/plugin install clean-architecture-ddd@groot-claude-market
/plugin install workflow-documenter@groot-claude-market
/plugin install atomic-decomposition@groot-claude-market
/plugin install game-studio@groot-claude-market
/plugin install creative-thinking@groot-claude-market
```

### 3. 설치된 플러그인 확인

```bash
/plugin list
```

## 디렉토리 구조

```
GrootClaudeMarket/
├── .claude-plugin/
│   └── marketplace.json          # 마켓플레이스 정의
├── plugins/
│   ├── multi-agent/             # 멀티 에이전트 실행 전략과 선택적 Bridge 연동
│   │   ├── skills/              # 작업 방식 5종과 자동 선택
│   │   ├── references/          # 공통 실행 절차와 연동 지침
│   │   ├── scripts/             # 경로 검사, 후보 격리·평가, 익명화
│   │   └── tests/
│   ├── agent-bridge/            # 앱 간 업무 전달 및 재검증
│   │   ├── scripts/
│   │   ├── sidecars/
│   │   ├── skills/
│   │   └── tests/
│   ├── clean-architecture-ddd/   # 클린 아키텍처 + DDD 플러그인
│   │   ├── skills/
│   │   └── commands/
│   ├── workflow-documenter/      # 워크플로우 문서화 플러그인
│   │   ├── skills/
│   │   └── agents/
│   ├── atomic-decomposition/     # Layer·Atom 분해 문서화 플러그인
│   │   ├── skills/
│   │   ├── commands/
│   │   └── book/                 # 책 만들기 도구 (Node 스크립트, 지침, 테스트)
│   ├── creative-thinking/        # 아이디어 발상과 관점 검토 플러그인
│   │   └── skills/
│   │       ├── generate-fresh-ideas/
│   │       └── get-more-perspectives/
│   └── game-studio/              # 게임 제작 플러그인
│       ├── skills/               # 단계별 스킬 9종과 전체 제작 스킬
│       ├── workflow.md           # 공통 판단 기준과 단계별 산출물
│       ├── scripts/              # 문서 동기화, 도달 가능성 검사, 밸런스 시뮬레이션과 AI 플레이 실행기
│       └── tests/                # 검사 도구 테스트
├── CLAUDE.md
└── README.md
```

## 새 플러그인 추가하기

1. `plugins/` 디렉토리에 새 플러그인 폴더 생성
2. `.claude-plugin/plugin.json` 파일 작성
3. 스킬/에이전트/커맨드 파일 추가
4. `.claude-plugin/marketplace.json`에 플러그인 등록

## 참고 문서

- [Claude Code 플러그인 만들기](https://code.claude.com/docs/ko/plugins)
- [서브에이전트 만들기](https://code.claude.com/docs/ko/sub-agents)
- [스킬 만들기](https://code.claude.com/docs/ko/skills)
