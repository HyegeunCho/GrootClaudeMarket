# GrootClaudeMarket

개인용 Claude Code 플러그인 마켓플레이스입니다.

## 포함된 플러그인

| 플러그인 | 설명 | 구성 요소 |
|---------|------|----------|
| `clean-architecture-ddd` | 클린 아키텍처와 DDD 기반 Feature 구현 지침 | skills, commands |
| `workflow-documenter` | 작업 워크플로우를 마크다운으로 문서화 | skills, agents |
| `atomic-decomposition` | 기획·구현 의도를 Layer(L0~L4)와 Atom(1문서 1결정) 단위로 분해하여 문서화하고 책으로 엮음 | skills, commands |
| `game-studio` | 게임 브리프부터 플레이 가능한 빌드와 자동 QA까지 이어 주는 스킬 6종 | skills |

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

게임 프로젝트에서 `/game-studio:game-production`에 아이디어와 목표를 주면 필요한 단계를 골라 진행합니다. 이미 진행 중인 작업은 실제 파일과 검증 기록을 비교해 이어 갑니다. 개별 스킬만 호출할 수도 있습니다.

| 명령 | 맡길 작업 |
|---|---|
| [`/game-studio:game-brief`](plugins/game-studio/skills/game-brief/SKILL.md) | 핵심 행동과 재미 가설, 첫 빌드의 범위와 관찰 방법 정리 |
| [`/game-studio:game-system-design`](plugins/game-studio/skills/game-system-design/SKILL.md) | 입력별 상태 변화, 예외, 기술 설계와 인수 조건 정의 |
| [`/game-studio:game-worldbuilding`](plugins/game-studio/skills/game-worldbuilding/SKILL.md) | 캐릭터·아트 기준과 사건에서 기능 해금으로 이어지는 흐름 설계 |
| [`/game-studio:game-level-generator`](plugins/game-studio/skills/game-level-generator/SKILL.md) | 실제 게임 규칙으로 레벨 생성, 해법 재생과 우회 경로 검사 |
| [`/game-studio:game-automated-qa`](plugins/game-studio/skills/game-automated-qa/SKILL.md) | 규칙·진행·저장·화면 회귀 검사와 재현 근거 정리 |
| [`/game-studio:game-production`](plugins/game-studio/skills/game-production/SKILL.md) | 단계 선택, 구현·빌드·검증, 피드백 반영과 이어하기 |

게임 프로젝트에서 Claude Code에 다음과 같이 요청할 수 있습니다.

```text
/game-studio:game-production 꽃잎 두 개를 합치면 한 칸이 비는 웹 퍼즐을 만들어줘. 세 판을 플레이할 수 있게 구현하고 자동 QA까지 진행해줘.
/game-studio:game-level-generator 3판에서 배합을 쓰지 않아도 깰 수 있는지 확인해줘. 레벨은 수정하지 마.
/game-studio:game-production 이전 작업에서 이어서 첫 판의 안내 문구를 줄이고, 스킵과 재시작을 다시 검증해줘.
```

#### 함께 쓰면 좋은 플러그인

[공통 지침](plugins/game-studio/workflow.md)과 여섯 스킬에서 단계별 활용법을 안내합니다. 두 플러그인은 선택 사항이며 Game Studio만 설치해도 사용할 수 있습니다.

- **[Atomic Decomposition](#atomic-decomposition)** (`atomic-decomposition@groot-claude-market`) — 세계관·규칙·데이터·검증 조건을 결정 단위로 기록하고 변경 영향을 추적합니다. 예를 들어 `/atomic-decomposition:atomic-decomposition docs/game/system.md`로 시스템 설계서를 분해합니다.
- **[EGM](https://github.com/google/elephant-goldfish-model) (Elephant-Goldfish Model)** (`egm@egm`) — 아이디어 탐색, 설계 초안 작성과 독립 검토, 문서와 구현 대조에 활용합니다. 설계 검토가 필요할 때 사용자가 `/egm:egm-review docs/game/system.md`처럼 직접 실행합니다.

#### 로컬 실행과 검증

입력에 따른 결과가 일정하고 상태 수가 유한한 퍼즐에서는 [해법 검사 도구](plugins/game-studio/scripts/verify-level.md)를 선택적으로 사용할 수 있습니다. 이 도구는 Node.js 20 이상에서 추가 패키지 없이 실행됩니다.

로컬 변경을 설치 전에 확인하려면 대상 게임 폴더에서 아래 경로를 실제 플러그인 경로로 바꿔 실행합니다.

```bash
claude --plugin-dir /path/to/GrootClaudeMarket/plugins/game-studio
```

저장소 루트에서 `claude plugin validate --strict ./plugins/game-studio`로 플러그인을 확인하고 `node --test plugins/game-studio/tests/*.test.mjs`로 해법 검사 도구를 테스트할 수 있습니다.

## 사용 방법

### 1. 마켓플레이스 추가

```bash
/plugin marketplace add <github-username>/GrootClaudeMarket
```

### 2. 플러그인 설치

```bash
# 개별 플러그인 설치
/plugin install clean-architecture-ddd@groot-claude-market
/plugin install workflow-documenter@groot-claude-market
/plugin install atomic-decomposition@groot-claude-market
/plugin install game-studio@groot-claude-market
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
│   └── game-studio/              # 게임 제작 플러그인
│       ├── skills/               # 단계별 스킬 5종과 전체 제작 스킬
│       ├── workflow.md           # 공통 판단 기준과 단계별 산출물
│       ├── scripts/              # 유한 퍼즐 해법·우회 검사 도구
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
