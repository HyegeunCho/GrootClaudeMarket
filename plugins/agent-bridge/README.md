# Agent Bridge

**3.5.0**에서 [영상·오디오 관찰](references/media-observation.md)과 응답 복구를 추가했습니다. 채팅에서 `media_protocol=1`을 확인한 뒤, 사용자가 허용한 구간의 화면과 소리를 읽기 전용으로 검수합니다. 미디어 변환에는 FFmpeg와 FFprobe가 필요합니다. 미디어 관찰에는 프로젝트 환경 공유를 적용하지 않습니다. 이전 발신 앱을 모두 갱신한 뒤 재개하세요.

응답 검증 실패 시 잘못된 필드와 원인을 알립니다. `get_rejected_result`가 표시되면 원래 발신자가 24시간 동안 조회할 수 있습니다. 로컬 원장에는 요약과 근거 중 각각 32,768자 이하인 문자열만 복구용으로 보관합니다. 정상 응답의 필드별 한도는 4,000자입니다.

**3.4.0**부터 [프로젝트 실행 환경](#프로젝트-실행-환경)을 수신 CLI별로 설정할 수 있습니다. 공유할 지침과 스킬, 읽기용·편집용 MCP 도구를 선택하고, CLI에 설치된 플러그인과 실제 업무에서 확인된 도구 호출을 점검할 수 있습니다. 기존 프로젝트는 공유가 꺼진 상태로 시작합니다.

**3.3.2**에서는 업무를 멈추거나 취소하면 CLI가 실행한 셸 명령까지 종료합니다. 한 업무가 실패하거나 승인을 기다려도 같은 그룹의 다른 업무는 계속 진행됩니다. 채팅에서 맡긴 업무의 20분 제한을 없앴고, [앱이 강제 종료된 뒤에도 프로젝트 잠금이 빨리 풀립니다](#앱-종료와-실행-시간). 자세한 변경 내용은 [업그레이드 안내](#3x에서-업그레이드)를 확인하세요.

**3.3.1**부터는 프로젝트별로 [수정·테스트용 샌드박스](#샌드박스)를 켜거나 끌 수 있습니다. 기존 등록 프로젝트에서도 기본값은 꺼짐입니다. 읽기 전용 작업과 지정 파일만 다루는 작업에는 이 설정이 적용되지 않습니다.

Agent Bridge는 프로젝트 업무를 자동으로 요약하고 데스크톱 앱과 대화형 CLI에서 [누적 맥락 조회·삭제와 도움말](#맥락-조회와-삭제)을 제공합니다. 현재 채팅에서 진행 상황을 확인하고, 작업을 멈춰 지시를 바꾸거나 다른 앱에서 이어받을 수 있습니다. 위임된 업무는 모두 비대화형 CLI로 실행합니다. 사용자가 “여기서” 하라고 지정한 업무는 현재 채팅이 직접 수행합니다.

## 빠른 시작

발신 앱에서 로컬 MCP와 [스킬](skills/agent-bridge/SKILL.md)을 사용할 수 있어야 합니다. Python 3.9 이상과 업무를 맡길 대상의 CLI, 해당 CLI의 로그인을 준비하세요. 대상 앱을 열거나 별도 수신 프로세스를 시작할 필요가 없습니다.

저장소 최상위에서 다음과 같이 실행합니다. 플러그인만 받은 경우 `BRIDGE`에 해당 플러그인의 `scripts/bridge.py` 절대 경로를 넣으세요.

```sh
BRIDGE="$PWD/plugins/agent-bridge/scripts/bridge.py"
PROJECT="/absolute/path/to/project"
python3 -I -B "$BRIDGE" setup --project "$PROJECT"
python3 -I -B "$BRIDGE" doctor --project "$PROJECT"
```

- `setup`은 설치 가능한 발신 플러그인을 준비하고 프로젝트를 등록합니다. 설치 결과에 표시된 앱만 다시 여세요. 발신 앱에 이미 설치했다면 `init --project "$PROJECT"`로 프로젝트만 등록해도 됩니다.
- 새 프로젝트는 기본적으로 쓰기를 허용합니다. 읽기 전용 등록에는 `--read-only`를 붙입니다. 기존 프로젝트의 쓰기 권한은 별도로 지정하지 않으면 유지됩니다.
- `doctor`는 설치와 CLI 경로를 확인합니다. 로그인과 한도는 `agent-bridge status`에서 확인하세요. 앱과 터미널의 PATH가 다르면 [실행 명령 설정](#실행-명령-설정)에 절대 경로를 넣으세요.
- MCP를 직접 등록할 때는 `python3 -I -B /절대경로/scripts/bridge.py mcp claude`를 사용합니다. 마지막 인자는 **발신 앱**에 맞춰 `claude`, `codex`, `antigravity` 중 하나로 지정합니다.

## 현재 채팅에서 업무 나누기

| 발신 채팅 | A 담당 CLI | B 담당 CLI | C 담당 |
|---|---|---|---|
| Claude Code 또는 Claude Desktop의 로컬 Code 탭 | Gemini | Codex | 현재 채팅 |
| ChatGPT 데스크톱의 Codex 모드 또는 Codex CLI | Gemini | Claude | 현재 채팅 |
| Antigravity 앱 또는 대화형 CLI | Claude | Codex | 현재 채팅 |
| 위 발신자 중 하나에서 에이전트 세 명을 모두 명시 | Gemini | Claude | 별도 Codex CLI |

> 제미나이에게 A를 분석시키고 Claude에게 B를 검토시켜 줘. 여기서는 C를 준비하고 세 결과를 합쳐 줘.

위 예시에서 Gemini는 `antigravity`로 전달합니다. “제미나이 A, 클로드 B, 코덱스 C”는 발신자와 같은 에이전트도 별도 CLI로 실행합니다. 현재 채팅은 결과를 한 번씩만 취합합니다. 위임된 작업마다 지정된 명령과 계정의 사용량 또는 요금이 발생할 수 있습니다.

MCP에서 `resolve_project`로 등록 루트를 찾고 `list_agents`에서 `chat_execution=cli`와 `groups=true`를 확인합니다. 독립적인 1~3건은 `request_group`으로 묶습니다. 같은 업무의 후속 검토와 QA는 `reviewers`와 `qa`를 사용합니다.

```json
{
  "project": "/absolute/path/to/project",
  "tasks": [
    {"label": "A", "to": "antigravity", "kind": "analysis", "request": "데이터 흐름 분석"},
    {"label": "B", "to": "claude", "kind": "review", "request": "오류 처리 검토", "effort": "high"}
  ]
}
```

`group_id`로 `wait_for_group`을 최대 20초씩 호출합니다. `attention`에 항목이 있으면 일시정지나 사용자 응답 대기를 먼저 확인합니다. 읽기는 병행할 수 있습니다. 프로젝트 전체 수정과 테스트는 Bridge가 순차 실행합니다. 한 에이전트에 맡긴 읽기 업무 여러 개도 동시에 실행하며, 채팅 연결 하나에서 최대 3개까지 진행합니다. 현재 채팅의 직접 작업은 이 잠금에 참여하지 않으므로 동시 편집을 피하세요.

네이티브 이미지가 필요하면 업무에 `"kind":"implement", "png_output":"art/result.png"`를 지정합니다. 새 프로젝트 상대 경로만 사용합니다. PNG 서명과 헤더, 청크 길이·CRC, 이미지 데이터와 종료 청크를 확인합니다. JPEG가 생성되면 로컬 변환 사실을 보고합니다. 도구가 없거나 실제 파일이 없을 때에는 실패로 표시합니다.

단일 `request_task`도 같은 경로로 실행합니다. `wait_for_result`로 대기하거나 `get_context`로 결과를 확인합니다. `mixed` 상태에서는 항목별 성공·실패를 구분하세요. 앱을 다시 열었을 때는 ID로 먼저 진행 상황을 조회합니다. 작업을 새로 보내면 중복 실행될 수 있습니다.

## 진행 확인과 업무 이어받기

세 앱과 대화형 CLI에서 같은 버전의 MCP와 스킬을 사용하세요. `list_agents`의 `work_protocol`이 1이면 다음 기능을 지원합니다.

| 현재 채팅에서 하는 요청 | Bridge 동작 |
|---|---|
| “A와 B의 진행 상황을 계속 알려 줘.” | `get_progress`, `get_events`, `wait_for_events`로 공개 이벤트를 읽고 단계 변화를 알립니다. |
| “B만 일단 멈춰 줘.” | `pause_task` 후 `paused`를 확인합니다. 다른 업무는 계속 진행합니다. |
| “B는 기존 포맷도 유지해. 반영해서 계속해 줘.” | `steer_task`에 지시를 저장하고 변경 파일을 확인한 뒤 `resume_task`로 미완료 단계를 다시 실행합니다. |
| “코드에 반영하기 전에 내 승인을 받아.” | 먼저 계획을 검토하고 구현 업무에 `require_approval=1`을 지정합니다. `approve_task`로 승인하기 전에는 해당 업무의 CLI를 시작하지 않습니다. |
| “이 업무에서 지금까지 정한 내용과 남은 일을 보여 줘.” | `get_memory`로 자동 저장된 누적 요약을 확인합니다. |
| “이 그룹의 원본도 남기고 인계 메모를 저장해 줘.” | `checkpoint`에 사용자 제약, 주요 결정, 파일, 검증 결과, 다음 단계를 기록합니다. |
| “어제 Claude에서 맡긴 보상 지급 작업을 찾아서 이어서 해 줘.” | 같은 등록 프로젝트의 `list_work`로 검색하고 `open_work`로 선택한 그룹을 엽니다. 상태에 따라 기존 업무를 재개하거나 새 요청에 `conversation_id`를 연결합니다. |

### 진행 상황 읽기

- `get_events`와 `wait_for_events`에는 `group_id`와 직전 응답의 `cursor`를 `after`로 전달합니다. 처음에는 0입니다. `more`가 참이면 다음 페이지도 읽습니다. `get_progress`는 단계별 상태와 경과 시간, 최신 이벤트, 대기 중인 질문을 반환합니다. `get_group_results`에서 이미 끝난 항목의 결과도 확인할 수 있습니다.
- Claude·Antigravity의 스트림과 Codex App Server의 공개 도구 이벤트에서 유형과 검증된 상대 경로를 추출합니다. 원본 명령, 인자, 내부 추론을 진행 로그에 저장하지 않습니다. CLI가 세부 정보를 제공하지 않으면 시작·대기·완료 등 확인된 상태만 표시합니다. `heartbeat`는 프로세스 생존 확인입니다.
- `wait_for_group`과 `wait_for_result` 호출에 MCP 진행 토큰을 제공한 클라이언트에는 `notifications/progress`도 전송합니다. 앱마다 진행 표시와 도구 실행 중 채팅 입력 지원이 다릅니다. 같은 연결에서 대기 중에도 별도 제어 요청을 처리합니다. 앱에서 입력할 수 없다면 다른 채팅에서 같은 그룹을 열어 제어할 수 있습니다.
- `get_changes`는 수정 또는 테스트 중 관찰한 파일 생성·수정·삭제를 보여 줍니다. 시작, 약 5초 간격, 종료 시 파일 메타데이터를 비교합니다. 파일 제한 업무는 지정된 파일만 봅니다. 프로젝트 범위에서는 숨김 폴더, 일부 빌드·의존성 폴더, 중첩 프로젝트를 제외하며 최대 2만 항목을 조사합니다. 한 번에 50개 경로와 최근 20회 기록을 반환합니다. 다른 프로그램의 변경이 포함되거나 일시적인 변경이 누락될 수 있습니다.

### 멈춤과 사용자 결정

- `pause_task`와 `steer_task`는 실행 중인 CLI의 중단을 요청합니다. 작업 잠금을 해제하고 `paused`가 된 뒤 최신 `control.checkpoint_id`로 재개합니다. 기존 CLI의 메모리는 복원되지 않습니다. 새 프로세스가 원래 요청, 메모, 현재 파일과 이전 단계 결과를 참고합니다. 중단 전 파일 쓰기는 남습니다. 자동 재실행 전에는 변경 내용을 확인하세요. 중단 직전에 끝난 결과는 보관하며, 그대로 재개하면 다시 실행하지 않고 반영합니다. 지시·모델·강도를 바꾸면 그 단계를 다시 실행하고 이전 결과는 메모로 전달합니다.
- 작업자가 `needs_input` 또는 `needs_approval`을 반환하면 `waiting_user` 또는 `waiting_approval`로 대기합니다. 현재 채팅에서 질문을 확인한 뒤 `respond_task` 또는 `approve_task`에 답합니다. 거부하면 취소되고, 이전 결정 ID를 재사용할 수 없습니다. 승인해도 설정된 권한 범위는 유지됩니다. CLI 자체의 로그인이나 권한 확인 창은 중계할 수 없습니다.
- `cancel_group`은 전체 또는 특정 `label`의 작업을 취소합니다. `cancel_task`에는 `stop_running=1`을 사용합니다. 취소한 업무를 계속하려면 이미 반영된 파일을 점검하고 남은 범위를 후속 업무로 요청합니다.

### 자동 체크포인트와 누적 요약

예를 들어 Claude에게 보상 중복 지급 문제를 맡기고 이후 Codex에게 “방금 결정한 방식으로 수정해 줘”라고 요청할 수 있습니다. 같은 업무에는 발신 앱이 `conversation_id`를 재사용합니다. 새 채팅에서는 “지난번 보상 중복 방지 작업을 찾아서 남은 테스트를 진행해 줘”처럼 업무를 지정하면 됩니다. 별도 저장 요청이 필요 없습니다.

- 등록한 프로젝트의 `scope=project` 위임 업무가 완료되거나 수정이 요청되면 로컬 DB에 자동 체크포인트를 기록합니다. 최초 목표와 첫 결과를 유지하고, `work.memory`에 누적 요약, 주제별 결정, 미해결 항목, 최근 성과·검증·관찰 파일을 갱신합니다. 차단·중단 시에는 미완료 상태를 표시하고 기존 결정을 보존합니다. 진행 중·일시정지·승인 대기 업무는 기존 상태와 작업 메모로 이어받습니다.
- 한 업무의 누적 본문은 최대 1,500자입니다. 결정은 최초 6개와 최근 항목을 포함해 최대 20개, 최근 성과는 6건, 관찰 경로는 12개까지 유지합니다. 같은 주제의 결정은 갱신하거나 철회할 수 있습니다. 개별 요청의 요약과 근거는 기존 최근 이력과 함께 별도로 제공합니다.
- 위임된 CLI가 작업 결과에 요약을 함께 반환합니다. 요약 전용 모델 호출은 없으며 후속 요청의 입출력 토큰은 늘어날 수 있습니다. 요약이 없는 기존 결과는 첫 결과와 최근 성과로 보완합니다. 요약에는 누락이나 오류가 있을 수 있으므로 현재 지시와 실제 파일을 확인하세요.
- `get_memory(conversation_id)`로 조회합니다. `forget_memory(conversation_id)`는 해당 업무의 자동 요약과 과거 ID 연결을 제거합니다. 남아 있는 원본 결과, 최근 이력, 수동 메모는 별도 보관됩니다. 다음 프로젝트 업무부터 자동 요약을 다시 시작합니다.
- API 키, 비밀번호, 인증 헤더 형식의 값은 `[redacted]`로 가립니다. 모든 비밀값을 찾아내지는 못하므로 결과에 인증 정보를 적지 않도록 요청하세요.
- 발신 앱에서만 나눈 대화, Bridge에 보내지 않은 작업과 원래 CLI 세션은 복원할 수 없습니다. 모델·추론 강도·권한·승인은 승계하지 않습니다. `scope=files`와 GameOps 요청은 장기 요약을 읽거나 갱신하지 않습니다.

### 맥락 조회와 삭제

현재 채팅에서 “이 프로젝트에 저장된 업무 목록을 보여 줘”, “보상 처리 업무의 요약만 지워 줘”, “기록을 지우는 방법을 알려 줘”라고 요청할 수 있습니다. 구체적인 명령도 지원합니다. 터미널에서 `agent-bridge` 명령을 설치하지 않았다면 저장소 최상위에서 `python3 -I -B plugins/agent-bridge/scripts/bridge.py` 뒤에 동일한 인자를 붙입니다.

| 명령 | 동작 |
|---|---|
| `agent-bridge help` | 전체 기능 안내 |
| `agent-bridge memory help` | 맥락 관리 명령, 삭제 범위, 확인 절차 안내 |
| `agent-bridge memory stats` | 등록 프로젝트의 자동 요약 건수, 용량, 마지막 갱신 시각 |
| `agent-bridge memory list` | 업무별 대화 ID, 목표와 갱신 시각. `--query '보상'`으로 검색하고 `--limit 30 --offset 30`으로 다음 페이지를 확인합니다. `--include-history`는 자동 요약 없이 원본만 있는 업무도 포함합니다. |
| `agent-bridge memory show ID` | 한 업무의 누적 요약과 주요 결정, 검증 결과 및 남은 일 조회 |
| `agent-bridge memory forget ID` | 한 업무의 자동 요약과 과거 ID 연결을 즉시 삭제합니다. 원본과 수동 메모를 유지합니다. |
| `agent-bridge memory reset ID` | 한 업무의 자동 요약, 원본 요청·결과, 최근 이력, 진행 기록, 수동 메모와 Bridge가 내보낸 원본 Markdown 파일의 삭제 범위를 미리 보여 줍니다. |
| `agent-bridge memory clear` | 같은 등록 프로젝트의 모든 앱에 저장된 자동 요약과 과거 ID 연결의 삭제 범위를 미리 보여 줍니다. 원본과 수동 메모는 남습니다. |
| `agent-bridge memory clear --previous` | 등록을 해제하기 전에 쌓인 자동 요약만 대상으로 합니다. 현재 등록의 요약은 유지합니다. 건수는 `memory stats`에 표시됩니다. |

ID는 `list`에 표시된 24자리 `conversation_id`입니다. 명령 끝에 `--project "$PROJECT"`를 붙여 대상 폴더를 지정할 수 있습니다. `--json`은 프로그램용 결과를 출력합니다. 등록 없이도 도움말을 볼 수 있습니다.

**삭제 확인**  `reset`과 `clear`는 첫 실행에서 아무것도 지우지 않습니다. 터미널에서는 대상과 건수를 확인한 후 같은 명령 끝에 `--confirm 확인코드`를 추가합니다. 채팅에서는 먼저 표시된 범위를 확인한 뒤 삭제를 승인합니다. 범위가 달라지거나 발신 앱이 바뀌면 다시 미리 보세요. 진행 중이거나 일시정지·응답 대기 중인 대상은 종료 후 삭제할 수 있습니다. `reset`은 같은 그룹의 다른 업무도 종료된 뒤 실행합니다.

`reset`은 해당 대화의 파일 한정 요청도 포함합니다. 같은 그룹의 다른 대화, 프로젝트 소스와 제작한 산출물, 사용자가 수정한 내보내기 파일, 앱 자체의 채팅과 백업은 유지합니다. `forget`과 `clear` 후에는 남은 이력과 수동 메모가 후속 요청에 전달될 수 있습니다. 새 프로젝트 업무는 다시 자동 요약됩니다. `cleanup`은 보관 기간이 지난 상세 기록을 정리하며 누적 요약을 유지합니다.

MCP에서는 `bridge_help`, `memory_stats`, `list_memories`, `get_memory`, `forget_memory`, `reset_memory`, `clear_memory`를 사용합니다. 다른 앱에서 특정 업무를 조회하거나 삭제할 때는 `list_memories`로 찾은 대상의 `group_id`를 `open_work`로 먼저 엽니다. 진행 중 업무를 임의로 다시 시작하지 않습니다.

### 맥락 보관과 접근 범위

`list_work`는 같은 로컬 Bridge 저장소와 동일한 등록 프로젝트에서 요청, 작업 ID, 그룹 ID, 누적 요약, 저장한 메모를 검색합니다. `open_work`는 선택한 그룹을 발신 앱에서 조회·제어하도록 연결하며 실행을 시작하지 않습니다. 연결 단위는 로컬 앱과 프로젝트입니다. 앱별 채팅 계정의 인증 경계는 제공하지 않습니다. 다른 컴퓨터로 자동 동기화하지 않습니다.

진행 중인 업무, 일시정지·질문·승인 대기 업무와 `checkpoint`로 저장한 그룹은 일반 자동 정리에서 제외됩니다. 일반 완료 업무는 7일, 그 외 종료 상태는 14일 이후 정리 대상입니다. 상세 기록 정리 후에도 자동 요약과 업무 연결 정보는 같은 등록에서 만료 기한 없이 로컬에 유지합니다. 예전 그룹을 `open_work`로 열면 `archived=true`와 함께 각 업무의 **최신 누적 요약**을 반환합니다. 해당 시점의 원문이나 파일 버전을 복원하지 않습니다. 후속 요청에 각 항목의 `conversation_id`를 지정합니다.

등록을 해제했다가 다시 등록하면 이전 그룹에 자동 연결되지 않습니다. 이전 요약은 조회되지 않지만 로컬에 남으므로 `memory clear --previous`로 삭제하세요. 채팅 종료 시 백그라운드 실행을 보장하지 않습니다([앱 종료와 실행 시간](#앱-종료와-실행-시간)). 새 채팅에서 기존 그룹을 먼저 열고 진행 상태를 확인하세요.

### 앱 종료와 실행 시간

- 채팅에서 맡긴 업무에는 실행 시간 제한이 없습니다. CLI가 응답하지 않으면 `pause_task`나 `cancel_task`로 멈추세요. 외부 큐(`watch-cli`)의 업무는 20분 후 중단됩니다.
- 앱이 Bridge에 종료 신호를 보내면 실행 중인 CLI도 함께 멈추고 업무는 `blocked`로 끝납니다. 연결만 끊으면 Bridge는 실행 중이던 CLI를 마친 뒤 종료합니다.
- 앱이 강제 종료되어 이 처리를 못 하면 남은 CLI가 끝나고 약 30초 뒤 점유가 풀립니다. 수정과 테스트는 `interrupted`로 끝나며 자동으로 다시 실행하지 않습니다. 읽기 업무는 대기 상태로 돌아가고, 발신 앱이 다시 대기 도구를 호출할 때 실행됩니다. 이어가기 전에 `get_changes`와 현재 파일을 확인하세요.
- Windows에서는 강제 종료 후 남은 CLI를 감지하지 못합니다. 작업 관리자에서 CLI가 끝났는지 확인하고 새 업무를 요청하세요.

## 프로젝트별 쓰기 권한

```sh
python3 -I -B "$BRIDGE" permissions --project "$PROJECT" --read-only
python3 -I -B "$BRIDGE" permissions --project "$PROJECT" --allow-write
```

두 명령은 각각 프로젝트 쓰기를 차단하거나 허용합니다. 한 번의 요청에서만 권한을 바꾸려면 아래 필드를 사용하세요.

### 샌드박스

세 에이전트의 수정(`edit`)과 테스트(`test`) 업무는 **기본적으로 샌드박스 없이** 등록된 프로젝트 폴더에서 실행됩니다. 패키지 설치, 네트워크 접속, 홈 폴더의 캐시를 쓰는 빌드 도구를 사용할 수 있습니다. 제한이 필요한 프로젝트에서만 샌드박스를 켜세요.

```sh
python3 -I -B "$BRIDGE" permissions --project "$PROJECT" --sandbox
python3 -I -B "$BRIDGE" permissions --project "$PROJECT" --no-sandbox
```

| 업무 | 샌드박스 꺼짐 (기본) | 샌드박스 켜짐 |
|---|---|---|
| 프로젝트 수정·테스트 | 셸에서 프로젝트 외부 쓰기와 네트워크 접근 가능 | CLI 샌드박스가 셸의 쓰기 경로와 네트워크 접근을 제한 |
| 읽기 | 읽기 전용 권한 유지 | 읽기 전용 권한 유지 |

- **꺼진 상태에서는 작업자가 승인 없이 셸 명령을 실행합니다.** 프로젝트 밖의 파일을 바꾸거나 데이터를 외부로 보낼 수 있습니다. 프로젝트 안에서만 변경하고 무단으로 전송하지 말라는 규칙은 작업 지시로 전달하며 강제하지 않습니다. 신뢰할 수 없는 코드가 있는 프로젝트에서는 샌드박스를 켜세요.
- 설정은 프로젝트별로 저장되고 이후 시작하는 업무부터 적용됩니다. 실행 중인 업무에는 영향을 주지 않습니다. 등록을 해제했다가 다시 등록해도 유지됩니다. 현재 값은 `doctor`, `projects`, `list_agents`의 `sandbox`에서 확인합니다. MCP 요청으로는 바꿀 수 없습니다.
- 실제 접근 범위는 CLI와 조직의 권한 정책에 따라 달라집니다. 내장 웹 검색과 셸 명령의 네트워크 접근 권한은 다를 수 있습니다.
- 샌드박스를 지원하지 않는 운영체제에서 켜면 셸을 쓰는 업무가 실패할 수 있습니다. [Antigravity](https://antigravity.google/docs/sandbox)는 Windows에서 Windows 11 24H2와 2026년 8월 업데이트 이상이 필요합니다. Antigravity의 읽기 업무도 이 샌드박스를 사용합니다.

### 프로젝트 실행 환경

`environment`는 정확히 등록한 프로젝트 폴더를 기준으로 설정합니다. `--agent`를 생략하면 Codex, Claude Code, Antigravity 모두에 적용됩니다. 여러 대상을 고를 때는 `--agent`를 반복합니다. 선택은 해당 로컬 등록에 저장되며, 이미 실행 중인 업무에는 영향을 주지 않습니다. 프로젝트 등록을 해제하면 공유 설정이 지워집니다.

아래는 예시입니다. 실제 존재하는 파일과 수신 CLI에서 신뢰하는 서버·도구 이름을 사용하세요.

```sh
# 모든 CLI에 두 문서와 스킬 하나 공유
python3 -I -B "$BRIDGE" environment --project "$PROJECT" \
  --instructions AGENTS.md CLAUDE.md --skills .agents/skills/review/SKILL.md

# Claude에만 읽기용과 편집용 도구 추가
python3 -I -B "$BRIDGE" environment --project "$PROJECT" --agent claude \
  --mcp-read scene/status --mcp-edit scene/update

# 현재 설정 조회
python3 -I -B "$BRIDGE" environment --project "$PROJECT"
```

- **변경 단위**는 옵션 하나입니다. 지정한 목록 전체를 교체하고 생략한 목록은 유지합니다. 예를 들어 `--agent claude --skills off`로 Claude의 공유 스킬만 지우고, `--agent claude --reset`으로 Claude의 공유 설정 전체를 해제합니다. 변경은 로컬 명령에서만 가능합니다. `list_agents`의 `environment_protocol: 1`과 `environments`로 발신 플러그인의 지원 여부와 설정을 조회할 수 있습니다.
- **지침과 스킬**은 `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `skills/<이름>/SKILL.md`의 프로젝트 상대 경로를 직접 지정합니다. 하위 폴더, `.claude/skills`, `.agents/skills`, `plugins/<이름>/skills`도 지원합니다. 지침은 해당 폴더 트리에 적용하고, 관련 스킬의 참조 파일은 그 스킬 폴더에서 찾도록 안내합니다. Bridge는 매번 선택한 문서를 읽어 작업 입력에 넣습니다. 추가 파일·스크립트의 자동 실행이나 CLI의 네이티브 스킬 등록은 수행하지 않습니다.
- **문서 보호**를 위해 UTF-8 파일당 64 KiB, 합계 128 KiB, 목록당 32개로 제한합니다. 링크, 다른 등록이나 Git 저장소로 넘어가는 경로, 일부 인증 정보 패턴은 거부합니다. 지정한 문서가 사라지거나 검증에 실패하면 실행 전에 해당 프로젝트 업무를 차단합니다. 문서 전체가 수신 모델에 전달되므로 민감한 내용이 없는지 먼저 확인하세요. 설정에는 경로와 도구 이름만 저장합니다.
- **MCP**는 각 CLI에서 이미 연결할 수 있는 서버의 정확한 `서버/도구` 이름을 지정합니다. CLI마다 서버 이름이 다르면 각각 설정합니다. 인증 정보, 서버 실행 명령, 설정 파일, 훅은 복제하지 않습니다. `--mcp-read`는 모든 프로젝트 업무, `--mcp-edit`는 편집 업무에서만 허용합니다. Claude와 Antigravity에는 해당 이름의 허용 규칙을 전달합니다. Codex는 기존 App Server 승인 정책을 유지합니다. 쓰기 금지 프로젝트에서도 읽기용 도구는 호출될 수 있습니다. **서버의 실제 동작을 확인한 도구만 읽기용으로 승인하세요.** 셸 샌드박스가 외부 MCP 서버의 쓰기를 막아 주지 않습니다.
- **적용 범위**는 일반 `scope=project` 업무입니다. `scope=files`와 GameOps에는 공유 자료와 추가 허용 규칙을 전달하지 않습니다. 각 CLI가 자체적으로 불러오는 지침, 스킬, 플러그인과 기본 권한은 유지됩니다. 공유 설정이 있을 때 작업자에게 목록에 있는 MCP만 쓰도록 지시합니다. 이 설정으로 CLI 자체의 자동 탐색이나 기존 접근 권한까지 차단할 수는 없습니다. 데스크톱 전용 기능, 별도 로그인·승인이 필요한 도구는 비대화형 세션에서 사용할 수 없을 수 있습니다.

#### CLI별 검증

```sh
# 설정과 문서, CLI 실행 파일 확인. 모델과 MCP 호출 없음
python3 -I -B "$BRIDGE" doctor --environment --project "$PROJECT"

# CLI의 플러그인 및 스킬 목록도 조회. 모델 호출 없음
python3 -I -B "$BRIDGE" doctor --environment --native --project "$PROJECT" --json

# Claude의 실제 읽기 전용 모델 세션에서 수신 여부 확인
python3 -I -B "$BRIDGE" doctor --environment --native --live --project "$PROJECT" --agent claude

# 신뢰하는 무인자 읽기 도구 한 개를 {}로 호출하도록 요청
python3 -I -B "$BRIDGE" doctor --environment --live --project "$PROJECT" \
  --agent claude --probe-mcp scene/status --json
```

`--live`는 해당 프로젝트의 기본 CLI와 모델로 대상마다 읽기 전용 턴을 실행하므로 사용량이 발생합니다. 기본적으로 공유 설정이 있는 대상만 실행합니다. `--native --live`는 공유 설정이 없는 대상도 실행하므로 필요한 CLI만 지정하세요. 진단은 업무나 대화 기록을 생성하지 않습니다. 일반 세션과 마찬가지로 CLI 자체 설정에 따라 플러그인과 서버가 시작될 수 있습니다.

| 출력 | 확인한 내용 |
|---|---|
| `checked` / `readable` | 로컬 설정·문서와 실행 파일 확인. 모델 수신은 미검증 |
| `documents.* = received` | 모델이 해당 문서에 붙인 일회용 확인값을 반환함. 지침 준수와 스킬 실행은 별도 검증 대상 |
| `native_skills` | Codex 경로가 일치하면 `enabled` 또는 `disabled`. 세션이 이름만 보고하면 `name_match`, 정보가 없으면 `unverified` |
| `native` | CLI의 활성·비활성 플러그인 목록, Codex 활성 스킬, Antigravity 플러그인 스킬. 실시간 세션에서 제공한 목록은 `session_skills`, `session_plugins`에 별도 표시. 미제공 항목은 생략 |
| `inventory = visible` | CLI가 정확한 MCP 도구를 목록에 표시함. 범용 호출 도구만 보이면 `unverified` |
| `call = succeeded` | 선택한 도구와 일치하는 CLI 호출 완료 이벤트 확인. 도구 응답의 업무상 정확성은 별도 검증 대상 |
| `verified` / `partial` | 모든 공유 문서 수신과 모든 선택 도구의 호출 성공을 확인하면 `verified`. 미호출 도구, 편집 전용 도구, 누락된 확인값이 있으면 `partial` |
| `disabled` / `responded` / `blocked` | 공유 미설정으로 생략 / 공유 항목 없이 세션 응답만 확인 / 문서·실행 파일·로그인·모델 응답 등 점검 필요 |

`--probe-mcp`는 모든 대상의 읽기 목록에 등록한 도구만 지정할 수 있습니다. 인자가 필요하거나 편집용인 도구는 실제로 필요한 업무에서 확인하세요. 일반 업무의 `get_status`와 `get_context` 결과 중 `jobs[].observed.mcp`에 선택한 도구의 호출 상태가 표시됩니다. CLI 이벤트가 불충분하면 `unverified`로 남깁니다. Bridge의 진단과 호출 상태에는 도구 인자와 응답 본문을 저장하지 않습니다.

### 요청별 접근 범위와 권한

일반 요청은 등록된 루트에서 시작합니다. `scope=project`가 기본이며 파일 목록은 생략할 수 있습니다. 에이전트는 관련 파일을 직접 찾고 호스트가 허용한 명령, Git, 스킬, MCP와 전용 도구를 활용합니다. `files`에 경로를 넣으면 탐색의 출발점으로 쓰고 그 파일들의 변경 여부를 확인합니다. 특정 파일만 다루려면 `scope=files`와 목록을 함께 보냅니다. 목록에는 루트 기준 상대 파일명 최대 64개를 넣으며 각각 32 MiB까지입니다. 폴더·숨김 경로·심볼릭 링크는 목록에 넣을 수 없습니다.

| 요청 | kind | permission | 가능한 작업 |
|---|---|---|---|
| 원인 분석, 검토, 읽기 전용 QA | analysis, review, qa | read 기본 | 탐색·조회·읽기 전용 Git |
| 소스 수정 없이 테스트 실행 | analysis, review, qa | test 명시 | 테스트 실행과 필요한 산출물·캐시 생성 |
| 수정, 생성, 검증 | implement | edit 기본 | 관련 파일의 탐색·수정·생성 및 테스트 |

- 권한은 해당 단계에서만 유효합니다. `test`는 쓰기를 허용한 프로젝트의 `project` 범위에서 사용할 수 있습니다. 읽기 전용 프로젝트에서는 수정, 테스트 산출물 생성과 자동 수정이 차단됩니다. 구현 요청만으로 커밋·푸시·배포·삭제·외부 전송까지 승인하지 않습니다.
- 읽기 작업은 병행합니다. 프로젝트 전체를 대상으로 하는 수정과 테스트는 탐색할 파일을 미리 알 수 없으므로 해당 프로젝트를 단독 점유합니다. 별도 worktree를 등록하면 병렬로 작업할 수 있습니다. `files` 범위는 파일 단위로 점유합니다.
- `snapshot_matches`는 나열된 파일의 비교 결과입니다. `snapshot_scope=listed_hints_only`는 참고 경로만 비교하며, `none`은 비교 대상이 없어 `snapshot_matches`가 null입니다. 파일이 바뀌어 stale이 된 결과를 검증 완료로 간주하지 않습니다.
- 중단은 발신자가 `cancel_task`에 작업 ID와 `stop_running=1`을 보냅니다. 점유 중에는 `stop_requested`가 표시되고 CLI가 중단하거나 실행 프로세스가 사라지면 `interrupted`로 끝납니다. 작업이 끝난 뒤 남은 변경을 확인하고 새 요청으로 이어갑니다.
- 권한과 점유는 협업 규칙입니다. 앱마다 파일·셸·MCP를 제어하는 방법이 달라 OS 차원의 쓰기 차단을 보장하지 않습니다. 예를 들어 `test`의 소스 편집 금지는 셸 명령에 대해서는 작업 지시로만 전달합니다. 실제 프로젝트에서 진행한 변경은 실패·취소 시에도 자동 롤백하지 않습니다.

## 에이전트별 CLI 설정

| 에이전트 | 기본 실행 방식 |
|---|---|
| Claude | `claude --print`로 구조화된 결과 반환 |
| Codex | `codex app-server --stdio`로 작업별 임시 스레드 실행 |
| Gemini | `agy --no-server --input-format stream-json`으로 Antigravity CLI 실행 |

### 실행 명령 설정

```sh
python3 -I -B "$BRIDGE" cli-config
```

명령은 `~/.agent-bridge/cli/`에 없는 설정 파일만 만듭니다. `AGENT_BRIDGE_HOME`을 설정했다면 그 아래의 `cli/`를 사용합니다. 로컬 파일이 없으면 플러그인 기본값이 적용됩니다. 같은 컴퓨터에서 프로젝트들이 이 명령 설정을 공유합니다.

| 설정 파일 | 기본 command |
|---|---|
| [codex.json](cli/codex.json) | `codex` |
| [claude.json](cli/claude.json) | `claude` |
| [antigravity.json](cli/antigravity.json) | `agy` |

`command`는 PATH에 있는 실행 파일 이름 또는 절대 경로 하나입니다. 공백이 있는 경로를 그대로 쓸 수 있습니다. Windows에서 npm으로 설치한 `claude`와 `codex`는 `.cmd` 대신 패키지 안의 실행 파일을 찾아 사용합니다. 다른 `.cmd`·`.bat` 파일은 지원하지 않으므로 `.exe`의 절대 경로를 지정하세요. 별칭, 셸 스크립트 본문, 인자, 환경변수, 인증 정보는 넣지 마세요. 공식 CLI에 그대로 연결하는 신뢰할 수 있는 실행 파일을 지정하세요. 각 모델에 다른 명령을 쓰려면 아래처럼 정확한 모델 ID를 키로 지정하세요.

```json
{
  "command": "claude",
  "models": {
    "opus": {"command": "claude-example-api"}
  }
}
```

위 예시는 기본 `claude`를 사용하고 Opus 요청만 `claude-example-api`으로 실행합니다. 두 명령을 조회만 하고 업무는 모두 `claude`로 보내려면 다음 설정을 사용하세요.

```json
{"command": "claude", "models": {}, "also_check": ["claude-example-api"]}
```

인증 확인과 업무 실행에는 같은 명령을 사용합니다. 요청의 `profiles`로 선택할 수 있는 모델에 별도 명령을 연결하면 해당 명령의 과금 방식도 함께 선택됩니다. 요청이나 프로젝트에서 임의의 명령·키를 지정할 수 없습니다. CLI를 실행한 로컬 사용자의 로그인, 사용자 설정과 해당 제공자용 환경변수를 사용합니다. 로그인과 API 키가 공존할 때 우선순위는 각 CLI가 정합니다.

### 계정과 사용량 조회

`agent-bridge status`에서 계정 정보와 함께 자동 요약 건수, UTF-8로 저장한 요약 데이터의 크기, 마지막 갱신 시각 및 [관리 명령](#맥락-조회와-삭제)을 확인합니다. 용량은 요약 JSON의 합계이며 DB 인덱스나 작업 파일 크기는 제외합니다. 요약 본문은 표시하지 않습니다. `--local --text`로 계정 조회 없이 맥락 현황을 확인합니다.

발신 앱 대화에서 `agent-bridge status`를 그대로 보내거나 MCP의 `account_status`를 호출합니다. 등록 전에도 사용할 수 있습니다. 터미널에서는 다음과 같이 실행합니다. macOS·Linux에서 아래 함수를 셸 프로필에 넣을 때는 `BRIDGE`를 플러그인의 절대 경로로 지정합니다.

```sh
agent-bridge() { python3 -I -B "$BRIDGE" "$@"; }
agent-bridge status --text
agent-bridge status --json --project "$PROJECT"
agent-bridge status --local --project "$PROJECT"
agent-bridge status TASK_ID --project "$PROJECT"
```

- `status`는 로그인과 사용량만 조회하며 모델에 업무를 보내지 않습니다. 등록된 프로젝트에서는 에이전트별 CLI 기본값, 실행 중이거나 최근에 관찰한 명령·모델·인증 방식, 현재 조회 결과를 나눠 보여 줍니다. CLI와 독립적으로 로그인하는 Claude Desktop이나 Antigravity App의 계정은 별도로 확인하세요. 터미널과 발신 앱의 환경이 다르면 인증 방식도 다를 수 있습니다.
- `--text`는 사람이 읽는 요약, `--json`은 프로그램용 결과입니다. `bridge.py` 직접 호출 시 기본 출력은 JSON입니다. `--local`은 로그인 조회 없이 프로젝트 설정와 작업 목록을, 작업 ID를 지정하면 해당 업무만 표시합니다.
- **보유 크레딧 초과 사용**과 **잔액이 부족할 때 새 크레딧을 결제하는 자동충전**을 따로 표시합니다. 확인되지 않은 값은 `확인 불가` 또는 JSON의 `null`입니다. 0이나 꺼짐으로 해석하지 마세요. 한도 소진·잔액 보유·정보 미제공만으로 작업을 차단하지 않습니다. Bridge가 결제나 자동충전을 켜거나 다른 명령으로 재시도하지 않습니다.

| 에이전트 | 조회 항목과 제한 |
|---|---|
| Codex | [App Server](https://learn.chatgpt.com/docs/app-server)의 계정 유형과 ChatGPT에서 제공하는 시간대별 잔여 한도, 갱신 시각과 크레딧입니다. 자동충전은 [Usage & Billing](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business)에서 확인합니다. API 인증 시 ChatGPT 잔액을 표시하지 않습니다. |
| Claude | [`auth status --json`](https://code.claude.com/docs/en/authentication)의 계정 정보와 [`/usage`](https://code.claude.com/docs/en/commands)의 5시간·주간 잔여율, 갱신 시각, 초과 사용 상태를 표시합니다. 게이트웨이가 월 지출 한도를 표시할 경우 잔여율로 계산합니다. [Settings → Usage](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans) 또는 API 제공자의 결제 화면에서 나머지 항목을 확인합니다. |
| Antigravity | Google 로그인 시 `agy usage --json`으로 모델 그룹별 잔여 한도와 갱신 시각을, [`/credits`](https://antigravity.google/docs/cli/commands/credits/)로 현재 잔액을 조회합니다. [CLI 설정](https://antigravity.google/docs/settings/?tab=cli)의 `useG1Credits`는 초과 사용 옵션이며 기본값은 꺼짐입니다. [Gemini API](https://antigravity.google/docs/gemini-api/) 사용 시 Google 구독 한도를 적용하지 않습니다. |

#### 슬래시 명령 조회 조건

- `status`나 `account_status`로 직접 요청할 때만 실행합니다. `status --local`, 작업별 상태, `check-cli`, 업무 실행과 외부 큐 대기에서는 슬래시 명령을 호출하지 않습니다.
- Claude Code는 macOS·Linux의 임시 터미널에서 [안전 모드](https://code.claude.com/docs/en/cli-reference)로 열고, 내장 `/usage` 메뉴가 확인되면 갱신된 화면을 읽습니다. CLI별로 이미 신뢰하는 작업 폴더를 사용하세요. 로그인이나 폴더 신뢰는 승인하지 않습니다. Windows, 화면 형식·언어가 다른 버전, 사용자 설정으로 조회가 제한된 경우에는 자동 판독이 어려울 수 있습니다. 화면 원문과 로컬 세션 통계는 Bridge가 저장하지 않습니다.
- Antigravity CLI 1.x 중 1.6.4 이상에서는 슬래시 명령이 활성화된 경우에만 내장 `/credits`를 실행합니다. 응답이 `credits` 명령이고 모델 턴·토큰 수가 모두 0인 경우에만 잔액을 사용합니다. 명령이 비활성화되어 있거나 조회에 실패하면 기존 한도 정보는 유지됩니다.
- `/usage`의 세션 비용, 월 지출 한도와 보유 크레딧은 서로 다른 값입니다. 초과 사용이 꺼져 있어도 잔액과 자동충전 여부를 추정하지 않습니다. 조회를 위해 구매 또는 설정 메뉴를 열지 않습니다.

사내 게이트웨이 등에서 별도 결제 조회를 제공하면 `command` 옆에 `"status_command": "/absolute/path/to/read-billing"`을 추가하세요. 모델별로 다른 명령을 사용한다면 그 모델 안에 지정합니다. 조회 전용 명령에도 `"also_check": [{"command": "claude-example-api", "status_command": "/absolute/path/to/read-billing"}]`처럼 지정할 수 있습니다. 신뢰할 수 있는 읽기 전용 프로그램을 등록하세요. 조회 시 임시 폴더에서 인자 없이 실행하며 제공자 API 키를 전달하지 않습니다. 프로그램은 해당 계정의 자체 인증을 사용해 8초 안에 표준 출력에 다음과 같은 JSON을 반환합니다. 조회 가능한 값만 포함하세요.

```json
{"remaining_percent": 35, "balance": 50, "unit": "credits", "credit_overage": true, "auto_recharge": false}
```

`unit`은 `credits`, `USD`, `KRW`를 지원합니다. [Claude 상태 표시줄](https://code.claude.com/docs/en/statusline)의 `rate_limits.five_hour`, `rate_limits.seven_day`도 `used_percentage`와 `resets_at` 형식으로 읽습니다. 명령 출력 원문이나 이메일, 키, 계정 ID를 결과에 복사하지 않습니다.

### 인증 확인

```sh
python3 -I -B "$BRIDGE" check-cli claude --model sonnet
python3 -I -B "$BRIDGE" check-cli codex
python3 -I -B "$BRIDGE" check-cli antigravity
```

`check-cli`는 모델에 업무를 보내지 않고 CLI의 인증 상태를 확인합니다. 구독 로그인과 API 인증을 모두 지원합니다. 이 확인으로 실제 업무나 이미지 생성의 성공을 보장할 수 없습니다.

### CLI 작업 환경

- 일반 프로젝트 작업에서 Claude와 Antigravity는 실제 루트를 작업 디렉터리로 사용합니다. 프로젝트 모드에서는 도구 목록을 파일 읽기·편집으로 고정하거나 스킬과 MCP를 일괄 차단하지 않습니다. Claude CLI는 사용자 설정을 로드합니다. 프로젝트 설정에만 있는 도구는 없을 수 있습니다. 대화형 승인이 필요한 작업은 차단될 수 있습니다.
- 수정과 테스트 업무의 셸 실행 범위는 [샌드박스 설정](#샌드박스)을 따릅니다. 켜면 Claude의 [샌드박스](https://code.claude.com/docs/en/sandboxing), Antigravity의 [터미널 샌드박스](https://antigravity.google/docs/sandbox), Codex의 `workspace-write`를 사용합니다. 끄면 Claude와 Antigravity에는 셸과 웹 조회 도구만 미리 허용하고 Codex에는 `danger-full-access`를 지정합니다.
- Antigravity CLI는 승인이 필요한 도구를 만나면 결과 없이 종료합니다. 사용자 설정에서 허용하지 않은 MCP 도구나 샌드박스 밖 실행이 여기에 해당합니다. 이때 업무는 원인과 함께 `blocked`로 끝납니다.
- Claude가 일부 도구를 거부당해도 정상적으로 끝낸 결과는 유지합니다. 거부된 도구 이름은 작업 상태의 `observed.denied_tools`에 표시합니다. 결과의 근거와 함께 확인하세요.
- `scope=files`를 명시하면 Claude와 Antigravity CLI는 지정 파일만 복사한 임시 폴더를 사용합니다. 구현 성공 시 점유·권한·원본을 확인한 뒤 지정 파일만 반영합니다. GameOps 교환 폴더도 이 방식으로 처리하며 내장 원화 생성은 이 경로에서 지원하지 않습니다. GameOps의 `discover`는 지정한 범위에서 실제 프로젝트를 읽기 전용으로 조회합니다.
- Codex는 실제 프로젝트에서 App Server의 작업별 권한과 접근 지시를 사용합니다. `scope=files`와 GameOps 업무에는 샌드박스 설정과 관계없이 기존 제한을 적용합니다.

## 모델과 추론 강도 지정

`defaults`는 해당 프로젝트와 에이전트의 기본 설정 전체를 교체합니다. 생략한 필드는 CLI 기본 동작으로 돌아갑니다. 모델과 강도를 모두 생략하면 저장된 두 값을 초기화합니다. Claude의 모델이 비어 있을 때 Bridge는 `sonnet`을 사용합니다.

```sh
python3 -I -B "$BRIDGE" defaults claude --model sonnet --effort medium --project "$PROJECT"
```

| 같은 사용자 채팅의 순서 | 모델 | 추론 강도 | 권한 |
|---|---|---|---|
| Claude에게 원인을 찾아 달라고 요청 | sonnet | medium | read |
| 이번에는 Opus로 확인해 줘 | opus | medium | read |
| high로 앞서 찾은 문제를 고쳐 줘 | sonnet | high | edit |
| Opus high로 소스 변경 없이 테스트해 줘 | opus | high | test |
| 수정한 부분만 재검토해 줘 | sonnet | medium | read |

발신 앱의 Agent Bridge 스킬이 사용자의 명시적 지시를 `request_task`의 각 필드로 변환합니다. 직접 MCP나 CLI를 호출할 때에는 아래처럼 필드를 채워야 합니다. 본문이나 파일 속 모델명은 실행 설정에 영향을 주지 않습니다.

```json
{
  "project": "/absolute/path/to/project",
  "to": "claude",
  "kind": "implement",
  "request": "보상 중복 지급 원인을 찾고 수정한 다음 검토와 회귀 테스트를 진행한다.",
  "reviewers": ["codex"],
  "qa": ["codex"],
  "model": "opus",
  "common": {"effort": "medium"},
  "stages": {
    "review": {"codex": {"effort": "high"}},
    "qa": {"codex": {"permission": "test"}}
  }
}
```

- `model`과 `effort`를 독립적으로 정합니다. 높은 우선순위부터 `stages.단계.에이전트`, `profiles.에이전트`, 최초 담당자에게 지정한 최상위 값, 전체에 지정한 `common`, 등록한 기본값, CLI 기본값 순입니다. 한 번 접수한 뒤에는 허용한 수정·재검증에도 같은 단계별 값을 사용합니다.
- 같은 업무의 후속 요청에 `conversation_id`를 전달합니다. 같은 발신 앱이 맡겼거나 명시적으로 열어 둔 최근 5개 요청에서 완료 단계의 요약과 근거를 최대 8건 전달합니다. 이와 별도로 자동 누적 요약과 저장한 체크포인트도 참고합니다. 이전 승인이나 실행 옵션은 승계하지 않습니다. `scope=files`에는 다른 작업의 이력을 전달하지 않습니다.
- `get_status`와 `get_context`에서 각 배정의 요청값을 확인합니다. `observed`에는 실제로 호스트가 보고한 항목만 기록합니다. 실제 추론 강도를 확인할 수 없는 실행도 있습니다. 지원하지 않는 조합이나 확인된 불일치는 중단하고 다른 모델·앱·API로 자동 전환하지 않습니다.
- **Codex**는 [App Server](https://learn.chatgpt.com/docs/app-server)의 모델 목록과 강도 지원 여부를 확인합니다. 지정한 요청은 임시 스레드에서 실행해 이후 턴에 설정이 남지 않게 합니다.
- **Claude**는 선택한 명령의 모델과 강도 옵션을 사용합니다. [별칭](https://code.claude.com/docs/en/model-config)(`opus`, `sonnet`, `haiku`, `fable`, `best`, `opusplan`, `default`)과 `claude-`로 시작하는 전체 ID를 지정할 수 있고 `[1m]`을 붙일 수 있습니다. 계정에서 쓸 수 있는 모델인지는 CLI가 판단합니다. **Antigravity**는 지원하는 Gemini 모델과 강도 조합을 확인합니다. 제공자가 반환한 정보만 실제 사용 근거로 표시합니다.

## 3.x에서 업그레이드

3.3.1에서는 Claude 업무를 일시정지하거나 취소해도 실행 중이던 셸 명령이 계속 파일을 바꿀 수 있습니다. 최신 버전으로 갱신하고 발신 앱을 모두 다시 여세요. 기존 등록, 설정, 업무 기록은 그대로 사용합니다. 3.3.2에서 달라진 점은 다음과 같습니다.

- **실행:** 한 에이전트에 맡긴 읽기 업무 여러 개를 동시에 실행합니다. 일시정지 직전에 끝난 결과를 보관했다가 재개할 때 반영합니다.
- **모델:** Claude에 `fable`, `opus[1m]`, `claude-`로 시작하는 전체 모델 ID를 지정할 수 있습니다.
- **진행 확인:** Antigravity가 사용한 도구와 파일 경로를 표시합니다.
- **맥락:** 게임 용어가 비밀값으로 가려지거나 해결된 일이 남은 일로 표시되는 문제를 고쳤습니다. 등록 해제 전의 요약은 `memory clear --previous`로 삭제합니다.
- **복구:** `.agent-bridge/` 폴더가 지워져도 다음 업무에서 다시 만듭니다. Windows에서 npm으로 설치한 `claude`와 `codex`도 찾습니다.

3.3.0에서 3.3.1로 갱신하면 기존 프로젝트의 쓰기 허용 여부는 유지되며, 프로젝트 범위의 수정·테스트에는 샌드박스가 기본으로 꺼집니다. 이전처럼 제한하려면 첫 작업 전에 각 프로젝트에서 [`permissions --sandbox`](#샌드박스)를 실행하세요. `doctor` 또는 `list_agents`의 `sandbox` 값으로 설정을 확인할 수 있습니다.

3.3.0의 맥락 관리 기능은 각 앱에서 `list_agents`의 `memory_management=1`로 확인합니다. 3.2.0에서 생성된 누적 요약은 그대로 사용할 수 있습니다.

발신 앱의 플러그인을 모두 갱신한 후 다시 여세요. `list_agents`의 `memory_protocol=1`로 지원 여부를 확인할 수 있습니다. 첫 연결 시 일반 정리 전에 해당 등록에 남은 프로젝트 위임 결과에서 요약을 구성합니다. 이미 삭제된 기록은 복구할 수 없습니다.

## 2.x에서 업그레이드

발신 플러그인을 같은 버전으로 갱신하고 앱을 다시 여세요. Desktop 수신 모드와 전용 대화, Hook, Sidecar, 수신함용 MCP 도구 및 `--legacy` 옵션은 제거되었습니다. `mode` 명령은 `defaults`로 대체되었습니다. 새 패키지에는 수신용 자동화가 없습니다. Antigravity 설치 단계는 이전 버전이 해당 프로젝트 전용으로 만든 수신 설정을 확인해 `sidecar.json.disabled`로 보관합니다. 명령이나 경로가 다른 사용자 자동화와 앱 설정은 그대로 둡니다.

기존 등록과 쓰기 권한, CLI 명령 설정, 작업 이력은 유지합니다. 이전에 CLI 기본값이 있으면 우선하고, 없으면 기존 Desktop 모델·강도 기본값을 옮깁니다. 이전 Desktop 대기 업무는 CLI로 자동 전환하지 않습니다. `status --local`과 `status TASK_ID`로 상태를 확인하고 필요한 업무만 다시 요청하세요.

## 외부 발신 프로그램 연동

일반 채팅 요청에는 다음 설정이 필요 없습니다. 외부 프로그램이 `call gameops`로 큐에 등록하는 업무에 한해 `init --auto --project "$PROJECT"`로 폴링을 켜고 `watch-cli --project "$PROJECT"`를 실행합니다. `init --manual`은 이 폴링만 끕니다. 외부 큐도 같은 비대화형 CLI를 사용합니다.

### 프로젝트 직접 참조

등록된 실제 프로젝트의 분석·변경 제안·검토·QA는 읽기 전용입니다. 발신 프로그램과 CLI 작업자 모두 `project_protocol=1`을 지원해야 합니다.

발신 전용 request_task의 `project_ref`가 files이면 원본 또는 검증 사본의 정확한 상대 경로만 지정합니다. discover이면 허용된 프로젝트 범위를 현지에서 검색할 수 있습니다. 소스·검색 결과·diff 전문은 요청에 첨부하지 않습니다. 구현 제안도 analysis로 요청하고 JSON answer로 회신합니다. 기존 일반 위임의 implement는 허용된 원본을 직접 편집하므로 구분하세요. 프로젝트 접근은 각 앱의 로컬 권한에 따릅니다.

### GameOps 발신 전용 연동

GameOps가 별도 등록한 작업 폴더에서만 사용합니다. 이 폴더에는 승인한 입력 자료와 결과만 둡니다. 각 앱의 접근 허용 범위를 검토하고, 계정의 과금 방식과 구현 쓰기 범위를 먼저 확인합니다. GameOps는 수신기나 전용 채팅을 만들지 않습니다.

Codex는 GameOps 업무마다 일회용 App Server 스레드를 엽니다.

```sh
echo '{}' | python3 -I -B "$BRIDGE" call gameops list_agents - --project "$PROJECT"
```

- 입력과 출력은 UTF-8 JSON입니다. `--project`에는 등록한 절대 루트를 전달합니다. `resolve_project`는 하위 폴더의 등록 루트도 찾습니다. `list_agents`로 `gameops_protocol`이 1인지, 쓰기 허용과 각 CLI 작업자의 활동 상태가 맞는지 확인합니다.
- `request_task`에 `client_id`로 임의의 소문자 16진수 32자리, `to`로 에이전트 하나, `kind`, `request`, `files`를 보냅니다. 각 에이전트에 `model`과 `effort`를 선택적으로 지정할 수 있습니다. 검토자나 QA 추가 배정, 별도 통지와 자동 수정은 사용할 수 없습니다. 기존 기록이 보관된 동안 동일한 ID와 입력으로 재시도하면 기존 작업의 상태를 돌려줍니다. 접수 응답을 놓쳤을 때는 `find_request`에 `client_id`를 보내 기존 `task_id`를 조회합니다. 같은 ID에 요청 내용이나 자료를 바꿔 보내면 거절합니다. 정리된 작업 ID를 재사용하지 마세요.
- 텍스트 `analysis`, `review`, `qa`는 `<client_id>/input.md` 하나만 지정합니다. 완료 시 `get_context`의 `jobs[0].result.answer`에서 JSON 객체를 문자열로 받습니다. 최대 262144자이며 요약과 근거의 길이 제한은 그대로입니다.
- 화면 `qa`는 `input.md` 다음에 같은 폴더의 `screen-000.png`부터 빠짐없이 순서대로 1~24장을 지정합니다. 한 장당 12 MiB 이하입니다. 읽기 전용으로 화면을 직접 판독하고 JSON으로 답하며 검증 근거는 `evidence`에 남깁니다. 모델이 화면을 읽을 수 없으면 `blocked`로 보고합니다.
- `implement`는 쓰기 권한이 필요합니다. `input.md` 다음에 아직 존재하지 않는 결과 파일 하나를 같은 폴더에 지정합니다. 코드 구현은 `result.json`에 UTF-8 JSON 객체를 씁니다. 원화 생성은 `result.png`에 최대 18,000,000바이트인 PNG를 요청합니다. Claude와 Antigravity의 격리된 교환 폴더 작업은 내장 이미지 생성을 지원하지 않습니다.
- 미디어 교환 폴더에는 지정한 파일만 둡니다. 링크와 입력 변경은 허용되지 않습니다. 브리지는 PNG 서명과 바이트 크기, 파일 목록과 스냅샷을 확인합니다. 범위 밖 쓰기를 OS 수준에서 차단하지는 않으므로 원본에 반영하기 전 호출 앱이 입력과 결과를 다시 검증하고 이미지를 디코딩해 확인해야 합니다.
- GameOps는 자신의 작업만 `get_status`, `wait_for_result`, `get_context`, `cancel_task`로 처리합니다. 결과는 `done`과 `snapshot_matches`가 모두 확인될 때만 사용합니다. 보고 수신 작업은 만들지 않습니다. 진행 중인 쓰기 작업은 강제 취소할 수 없습니다. GameOps에서 만든 입력과 결과의 보관 및 정리는 호출 앱이 담당합니다.

## 운영과 복구

- `projects`로 등록 목록을, `status --local --project "$PROJECT"`로 모델 호출 없이 현재 프로젝트의 업무 목록을 확인합니다. 결과는 해당 프로젝트의 `.agent-bridge/`와 로컬 데이터베이스에 보관합니다.
- `unregister --project "$PROJECT"`는 진행 중인 업무가 점유를 해제한 뒤 사용합니다. 이력을 유지하며 재등록 시에도 쓰기가 꺼져 있습니다. `git clean -fdx` 등으로 `.agent-bridge/`가 지워지면 다음 업무에서 자동으로 다시 만듭니다. 지워진 요청·결과 파일은 복원하지 않습니다. `cleanup`은 보관 기간이 지난 결과를 정리합니다.
- `local-market /새/폴더`는 별도 설치용 로컬 마켓을 생성합니다. `prune`은 비활성화된 이전 중복 설치를 정리합니다.

## 개발 검증

플러그인 폴더에서 `python3 -I -B -m unittest discover -s tests -v`를 실행합니다. [업무 배정 테스트](tests/test_allocation_cases.py)는 배포용 플러그인 설정 세 종류로 MCP 서버를 실행합니다. 외부 모델은 로컬 테스트용 CLI가 대신하고 현재 채팅 역할은 테스트 코드가 수행합니다. [작업 제어 테스트](tests/test_work.py)는 서로 다른 MCP 프로세스 간의 재개, 승인, 변경 기록과 대기 중 취소를 검사합니다. [맥락 관리 테스트](tests/test_memory_management.py)는 터미널과 세 앱의 MCP에서 삭제 범위, 확인 코드와 상태 표시를 확인합니다. 실제 계정의 모델 응답과 앱 UI는 별도 검증 대상입니다.
