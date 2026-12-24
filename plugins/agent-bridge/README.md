# Agent Bridge

**2.2.0**에서는 Claude Desktop의 로컬 Code 탭, ChatGPT 데스크톱의 Codex 모드, Antigravity 앱과 각 대화형 CLI에서 같은 플러그인으로 업무를 분배합니다. 요청한 채팅이 조율과 종합을 맡고, 위임한 업무만 비대화형 CLI에서 실행합니다. GameOps, 대상 앱의 전용 대화, Sidecar, 별도 `watch-cli`가 필요 없습니다.

## 현재 채팅에서 업무 나누기

> 제미나이에게 A를 분석시키고 Claude에게 B를 검토시켜 줘. 여기서는 C를 준비하고 세 결과를 합쳐 줘.

A와 B는 각각 Antigravity와 Claude의 CLI로 실행합니다. C는 현재 채팅에서 수행합니다. “Gemini에 A, Claude에 B, Codex에 C”라고 지시하면 현재 채팅이 Codex여도 C를 별도 Codex CLI에서 실행합니다. 다른 앱의 전체 대화 기록을 가져오지 않습니다.

- 사용할 앱에 이 플러그인을 설치하고 Python 3.9 이상, 각 수신 CLI와 로그인을 준비합니다. 등록하지 않은 폴더는 플러그인 경로의 `python3 -I -B scripts/bridge.py init --project "$PROJECT"`로 한 번 등록합니다. 쓰기를 막으려면 `--read-only`를 추가합니다. 사용자별 실행 명령은 `cli-config`와 [CLI 설정](#에이전트별-cli-모드)을 참고하세요.
- 터미널 클라이언트에 MCP를 직접 연결하는 경우 실행 인자는 `python3 -I -B /절대경로/scripts/bridge.py mcp claude`입니다. 발신 앱에 맞춰 마지막 값을 `codex`, `claude`, `antigravity` 중 하나로 설정하고 같은 버전의 [스킬](skills/agent-bridge/SKILL.md)을 사용합니다.
- 명시적인 위임은 자동 수신이 꺼져 있는 등록 프로젝트에서도 해당 명령과 계정으로 실행되며 요금이나 크레딧이 발생할 수 있습니다. 설정된 기본 모델과 추론 강도를 재사용하고 이번 요청에 지정한 항목만 덮어씁니다. 계정 정보는 `agent-bridge status`로 확인합니다.
- MCP의 `request_group`은 다음과 같이 호출할 수 있습니다.

```json
{
  "project": "/absolute/path/to/project",
  "tasks": [
    {"label": "A", "to": "antigravity", "kind": "analysis", "request": "데이터 흐름 분석"},
    {"label": "B", "to": "claude", "kind": "review", "request": "오류 처리 검토", "effort": "high"}
  ]
}
```

`group_id`로 `wait_for_group`을 최대 20초씩 반복합니다. 진행 조회는 `get_group_status`, 부분 결과와 근거는 `get_group_results`, 중단은 `cancel_group`을 씁니다. 중단은 선택적으로 `label`을 받습니다. 읽기 작업은 병렬 실행할 수 있습니다. 프로젝트 전체 수정과 테스트는 Bridge가 잠금을 잡아 순차 실행합니다. 현재 채팅에서 직접 작업할 때는 이 잠금에 참여하지 않으므로 동시 편집을 피하세요. 결과는 발신 앱과 등록 프로젝트, 그룹 ID로 조회합니다. 채팅을 닫으면 자동으로 메시지를 보내지 않습니다. 새 채팅에서 같은 ID로 결과를 확인할 수 있습니다.

네이티브 이미지가 필요하면 업무에 `"kind":"implement", "png_output":"art/result.png"`를 지정합니다. 새 프로젝트 상대 경로만 사용합니다. PNG 서명과 헤더, 청크 길이·CRC, 이미지 데이터와 종료 청크를 확인합니다. JPEG가 생성되면 로컬 변환 사실을 보고합니다. 도구가 없거나 실제 파일이 없을 때에는 실패로 표시합니다.

### 기존 수신 방식과의 호환

일반 MCP의 `request_task` 한 건도 같은 CLI 경로로 처리합니다. 이전 데스크톱 수신함 전용 클라이언트는 `mcp <agent> --legacy`를 사용합니다. 아래의 전용 채팅, 자동 수신, 수신 모드 선택과 `watch-cli` 설명은 기존 수신함과 별도 GameOps 연동에 적용됩니다. 이 설정은 채팅 그룹의 실행 방식을 바꾸지 않습니다. 기존 프로젝트와 계정 설정은 유지합니다.

**2.0 이상으로 업데이트하면 새 일반 요청은 프로젝트 전체를 탐색합니다.** 기존 프로그램이 `files`로 열람·편집 범위를 제한했다면 새 업무를 보내기 전에 `scope: "files"`를 함께 전달하도록 변경하세요. 이미 접수한 업무와 GameOps의 입력 계약은 유지합니다. 모든 발신기와 수신기, Sidecar를 함께 업데이트하고 다시 시작하세요.

**새 프로젝트는 기본적으로 쓰기를 허용합니다.** 분석·검토·QA만 맡기려면 `agent-bridge setup --read-only`를 사용하세요. 이미 등록한 프로젝트는 [프로젝트별 쓰기 권한](#프로젝트별-쓰기-권한)에서 변경 방법을 확인하세요.

## 빠른 시작

사용할 앱에 본인 계정으로 로그인하고 `python3` 명령이 동작하는지 확인합니다. 기존 버전을 업데이트한다면 진행 중인 업무를 먼저 마칩니다.

1. Claude Code에 플러그인을 설치하고 앱을 다시 엽니다.

   ```text
   /plugin marketplace add HyegeunCho/GrootClaudeMarket
   /plugin install agent-bridge@groot-claude-market
   ```

2. Claude Desktop의 로컬 Code 탭에서 사용할 프로젝트를 열고 아래 한 줄을 그대로 보냅니다.

   ```text
   agent-bridge setup
   ```

3. 답변의 **다음에 할 일**을 진행합니다. 보통 새로 설치한 앱을 다시 열고, Antigravity의 Automations에서 표시된 자동화의 권한을 확인해 켜면 끝납니다.

**1.5.0 이하에서 업데이트할 때**는 설치된 버전이 아직 이 문구를 처리하지 못합니다. 처음 한 번만 [터미널에서 `setup`을 실행](#터미널에서-실행하기)하거나 GameStudio·GameDevChat의 **데스크톱 앱 연결 → 한 번에 설정**을 누르세요. 앱을 다시 연 뒤부터 문구를 사용할 수 있습니다.

프로젝트를 추가할 때는 그 폴더의 Code 대화에서 2번과 3번만 반복합니다. 연결한 대화는 열어 둡니다.

| 문구 | 하는 일 |
|---|---|
| `agent-bridge setup` | 설치·업데이트, 폴더 등록, 자동화 추가, 현재 대화 연결. 이미 끝난 항목은 그대로 유지합니다. |
| `agent-bridge setup --read-only` | 위와 같고 이 프로젝트를 읽기 전용으로 설정합니다. |
| `agent-bridge status` | 계정별 사용량과 결제 관련 정보를 조회합니다. 모델을 호출하지 않습니다. |
| `agent-bridge doctor` | 앱별 수신 상태와 다음에 할 일을 표시합니다. 모델을 호출하지 않습니다. |
| `agent-bridge connect` | 현재 대화를 Claude 수신 대화로 연결합니다. 끊긴 이전 대화가 있으면 이어받습니다. |
| `agent-bridge disconnect` | 현재 대화의 수신을 중지합니다. |
| `agent-bridge prune` | 꺼져 있는 이전 agent-bridge 설치만 제거합니다. 대상은 `doctor`에 표시됩니다. |

Code 탭에서는 정확한 문구를 보낼 때 플러그인 훅이 직접 처리합니다. 등록되지 않은 폴더에서는 Git 루트를, Git 저장소가 아니면 현재 폴더를 등록합니다.

### 자동으로 하지 않는 일

- **앱 로그인과 재시작**은 직접 합니다. 실행 중인 앱은 다시 열어야 새 버전을 사용합니다.
- **Antigravity 자동화 켜기**는 프로젝트마다 한 번 직접 합니다. 접근 폴더와 네 도구(`claim_task`, `submit_result`, `renew_task`, `request_revision`)를 확인하는 단계이므로 설정 파일로 우회하지 않습니다.
- 앱의 CLI를 찾지 못하면 준비된 로컬 마켓 경로를 알려 줍니다. 해당 앱의 플러그인 관리 화면에서 마켓을 추가하고 agent-bridge를 설치합니다.

### 터미널에서 실행하기

Claude를 사용하지 않거나 화면 없이 설정할 때 사용합니다. Windows에서는 `python3` 대신 `py -3`로 실행할 수 있지만, 설치한 뒤 각 앱은 `python3`를 호출하므로 해당 명령도 필요합니다. Microsoft Store의 Python은 `python3`를 제공합니다.

```sh
BRIDGE="/absolute/path/to/plugins/agent-bridge/scripts/bridge.py"
PROJECT="/absolute/path/to/project"
python3 -I -B "$BRIDGE" setup --project "$PROJECT"
python3 -I -B "$BRIDGE" doctor
python3 -I -B "$BRIDGE" prune
```

`--only`로 단계를 고를 수 있습니다(`codex`, `claude`, `antigravity`, `project`, `sidecar`). `--json`을 붙이면 다른 프로그램에서 읽을 수 있는 결과를 반환합니다.

### 설치 위치와 업데이트

- 로컬 마켓은 `~/.agent-bridge/market` 한 곳이고 이름은 항상 `agent-bridge-desktop`입니다. 업데이트할 때 이름과 경로를 바꾸지 않으므로 이전 설치가 쌓이지 않습니다.
- 앱에 같은 버전이나 상위 버전이 켜져 있으면 바꾸지 않습니다. 이전 버전이 켜져 있으면 Codex는 기존 마켓 이름을 유지한 채 갱신하고, Claude는 이전 항목을 끄고 `agent-bridge-desktop`으로 전환합니다. 실패하면 이전 항목을 다시 켭니다.
- Antigravity는 `~/.gemini/config/plugins/agent-bridge`에 설치합니다. 바뀌기 전 파일은 `~/.agent-bridge/backup`에 내용별로 한 번 보관합니다. 다른 플러그인이 있는 폴더와 연결된 폴더(심볼릭 링크, junction)는 교체하지 않습니다.
- 한 앱의 설치가 실패해도 나머지는 계속 진행합니다. 원인을 해결하고 같은 문구를 다시 보내면 남은 항목만 처리합니다.

세 앱에서 동일한 로컬 폴더를 사용합니다. 하위 폴더에서 시작하면 가장 가까운 등록 루트를 찾습니다. 별도 worktree는 별도 프로젝트입니다. GameOps의 원화 생성과 화면 QA에는 1.4.0 이상, 프로젝트 직접 참조에는 1.5.0 이상이 필요합니다. 전용 채팅의 중복 실행을 막는 파일 잠금은 macOS와 Linux에서 `flock`, Windows에서 `msvcrt.locking`을 사용합니다. Windows 앱과의 실제 연결은 별도 실기 확인이 필요합니다.

## 직접 설정하기

`setup`이 하는 일을 나눠서 실행하거나 다른 수신 방식을 선택할 때 사용합니다.

### 로컬 개발판

GrootClaudeMarket 최상위에서 실행합니다. 아직 존재하지 않는 경로를 선택합니다. 기존 마켓은 변경하지 않습니다.

```sh
BRIDGE="$PWD/plugins/agent-bridge/scripts/bridge.py"
MARKET="$HOME/.agent-bridge/dev-market"
python3 -I -B "$BRIDGE" local-market "$MARKET"
```

### 프로젝트 등록

```sh
PROJECT="/absolute/path/to/project"
python3 -I -B "$BRIDGE" init --project "$PROJECT" --desktop --claude-native
python3 -I -B "$BRIDGE" projects
python3 -I -B "$BRIDGE" status --project "$PROJECT"
```

- 처음 등록할 때의 기본 수신 방식은 수동입니다. `--desktop`은 자동 수신과 전용 채팅을 켭니다. `--auto`는 1.0 방식의 자동 수신입니다. `--manual`은 자동 수신을 끕니다.
- 이미 등록한 폴더에서 수신 방식 없이 `init`을 다시 실행하면 기존 방식과 연결된 대화를 유지합니다.
- `--claude-native`는 `--desktop`과 함께 사용합니다. Claude CLI 확인과 실행을 생략하고 사용자가 선택한 Desktop 세션만 연결합니다. Codex 및 Antigravity의 전용 채팅 생성은 유지됩니다.
- `projects`는 등록 경로, 폴더 존재 여부, 자동 수신과 쓰기 설정, 최근 실행된 수신기를 표시합니다. 앱에서 목록을 직접 요청하면 MCP의 `list_projects`로도 조회할 수 있습니다. 고정 루트로 실행한 MCP는 그 루트만 표시합니다.
- `python3 -I -B "$BRIDGE" resolve --project "$PROJECT/Unity"` 또는 MCP의 `resolve_project`로 하위 폴더의 소속을 확인합니다. 파일명은 항상 반환된 루트 기준입니다. 별도 Git 저장소, worktree, 등록 해제된 하위 프로젝트를 넘어 상위 프로젝트로 배정하지 않습니다.

### 프로젝트별 쓰기 권한

세 앱은 같은 프로젝트의 쓰기 설정을 공유합니다. 아래 예시에서 `BRIDGE`는 이 버전의 `scripts/bridge.py` 경로이고 `PROJECT`는 등록할 프로젝트의 루트입니다. 새 프로젝트를 읽기 전용으로 등록하려면 등록 명령에 `--read-only`를 추가합니다.

```sh
python3 -I -B "$BRIDGE" init --project "$PROJECT" --desktop --claude-native --read-only
```

이미 등록한 프로젝트에서는 아래 명령 중 필요한 것만 실행하세요. `permissions`는 지정한 루트의 쓰기 권한만 바꾸며 자동 수신 방식과 연결된 대화를 유지합니다.

| 작업 | 명령 |
|---|---|
| 쓰기 끄기 | `python3 -I -B "$BRIDGE" permissions --project "$PROJECT" --read-only` |
| 쓰기 켜기 | `python3 -I -B "$BRIDGE" permissions --project "$PROJECT" --allow-write` |
| 현재 설정 확인 | `python3 -I -B "$BRIDGE" status --project "$PROJECT"` 결과의 `allow_write` 확인 |

- 기존 프로젝트는 업데이트하거나 쓰기 옵션 없이 `init`이나 `setup`을 다시 실행해도 저장된 쓰기 설정을 유지합니다.
- 읽기 전용에서는 분석·검토·QA가 가능하고 구현 요청과 자동 수정 배정이 차단됩니다. 쓰기 권한을 끄면 실행 중인 수신기는 점유 확인 시 중단합니다. 데스크톱에서 실행 중인 도구는 앱에서도 중지하세요. 대기 중인 구현 작업은 쓰기를 다시 켜면 수락할 수 있습니다.
- 쓰기를 켜도 검토·QA·분석은 파일을 수정하지 않습니다. 자동 수정 횟수(`max_revisions`)의 기본값은 0이며 각 앱의 파일 접근 및 실행 승인 설정도 유지됩니다.

### 앱별 설치와 활성화

각 앱의 플러그인 관리 화면에서 로컬 마켓을 추가하거나 다음 명령을 실행합니다. 한 앱에 배포판과 개발판을 동시에 켜지 마세요.

```sh
claude plugin marketplace add "$MARKET"
claude plugin install agent-bridge@agent-bridge-local

codex plugin marketplace add "$MARKET"
codex plugin add agent-bridge@agent-bridge-local

agy plugin install "$MARKET/plugins/agent-bridge"
```

- **Claude Desktop**에서 로컬 Code 탭을 사용합니다. 해당 폴더의 신뢰 여부와 플러그인 훅을 확인한 다음 [Claude 수신 연결](#claude-수신-연결)을 진행합니다.
- **ChatGPT**에서는 앱을 다시 열고 설정의 MCP 서버 또는 `/mcp`에서 agent-bridge를 확인합니다. macOS에서 Codex CLI가 PATH에 없다면 ChatGPT 앱에 포함된 `/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex`를 확인하세요.
- **Antigravity**에서 agy가 없으면 플러그인 폴더를 `~/.gemini/config/plugins/agent-bridge/`에 복사할 수 있습니다. 앱의 Plugins → Installed에서 Agent Bridge를 활성화하고 프로젝트 폴더와 제시된 MCP 권한을 검토합니다. Sidecar는 전역 플러그인에서만 동작합니다. 프로젝트 안에 복사하면 자동 수신이 시작되지 않습니다.
- 설정상 차단된 도구와 실행 승인은 앱에서 직접 관리합니다.

## Claude 수신 연결

`agent-bridge setup`을 보낸 대화는 이미 연결돼 있습니다. 다른 대화로 바꾸거나 끊긴 수신을 복구할 때 사용합니다.

1. 로컬 Code 탭에서 등록한 프로젝트를 선택하고 전용 세션을 엽니다. 별도 worktree로 시작하지 않습니다. 다른 프로젝트는 각자 다른 세션에서 연결합니다.
2. `agent-bridge connect`를 그대로 보내고 세션을 열어 둡니다. 연결과 업무 처리에 사용량이나 요금이 발생할 수 있습니다. 빈 수신함은 로컬에서 확인합니다.
3. `agent-bridge doctor`에서 Claude가 **수신 중**인지 확인합니다.
4. 해제할 때는 같은 대화에서 `agent-bridge disconnect`를 보냅니다.

연결했던 대화를 닫았거나 90초 이상 응답이 없으면 새 대화에서 `agent-bridge connect`를 보내 바로 이어받습니다. 이어받은 뒤에는 이전 대화를 다시 열어도 업무를 받지 않습니다. 이전 대화가 업무를 처리하고 있거나 알림을 받은 지 10분이 지나지 않았다면 거절합니다. 끊긴 프로젝트에서 새 대화를 시작하면 이어받는 방법을 안내합니다.

[Claude Code 훅](https://code.claude.com/docs/en/hooks#run-hooks-in-the-background)을 사용합니다. `UserPromptSubmit`에서 정확한 연결 문구와 현재 세션 ID를 확인하고, `Stop`과 `SessionStart`의 `asyncRewake`가 새 작업이 생기면 해당 세션을 깨웁니다. 요청 원문과 점유 토큰은 알림에 넣지 않습니다. 한 작업이 끝나면 다음 수신을 기다립니다. 연결한 세션과 다른 세션이나 서브 에이전트에는 알림을 전달하지 않습니다. 기존 Monitor와 같은 작업을 중복 발송하지 않습니다.

`connected`는 연결 직후, `notified`는 업무 알림 전송 직후, `closed`는 대화 종료, `paused`는 수동 중지입니다. `offline`은 대기 훅의 최근 활동이 90초 이상 없다는 뜻입니다. 앱 종료, 훅 중지, 한 번의 대기 제한인 7일 경과 시 같은 대화를 다시 열거나 연결 문구를 다시 보냅니다. 훅과 MCP 도구가 허용된 로컬 Code 세션이 필요합니다. 플러그인은 Claude 로그인이나 접근 허용 설정을 바꾸지 않습니다.

## 프로젝트별 전용 채팅

`--desktop`에서 Antigravity App의 Sidecar는 Codex와 Antigravity의 전용 대화를 준비합니다. 앱을 종료하면 Sidecar가 종료됩니다. Codex는 App Server를 사용하므로 ChatGPT 창만 닫아도 처리가 계속될 수 있습니다. 직접 연결한 Claude는 해당 Code 세션의 훅이 요청을 기다립니다.

| 앱 | 최초 연결 | 이후 수신 |
|---|---|---|
| ChatGPT의 Codex | Codex 로그인 또는 API 인증 확인 후 프로젝트 이름과 경로 식별자가 포함된 스레드 생성 | 같은 ID를 열고 매번 작업 권한 확인 |
| Claude Desktop | `agent-bridge connect`로 프로젝트의 로컬 Code 대화 연결 | 같은 대화에서 훅으로 수신하고 다음 작업 대기 |
| Antigravity App | Sidecar가 프로젝트별로 대화를 만들고 응답 또는 최초 메시지와 일치하는 훅으로 ID 확인 | `agentapi send-message`로 프로젝트별 대화에 작업 ID 전달 |

1.1의 자동 채팅 준비를 사용하려면 `--claude-native`를 생략합니다. Claude Code CLI가 로그인 또는 API 인증을 확인하면 전용 준비 세션을 만들어 Desktop으로 인계합니다. CLI가 없거나 인증이 실패하면 자동 생성을 중지합니다. `awaiting_connection`에서는 로컬 Code 세션에서 직접 연결합니다. 준비 세션에도 사용량이나 요금이 발생할 수 있습니다.

`status`에서 `desktop`, `chats`의 각 `session`과 `phase`, `agents`의 최근 활동을 확인합니다. `ready`는 대화 ID 연결 상태입니다. 원래 요청한 창에 최종 결과가 필요하면 “최종 결과가 올 때까지 기다려서 여기에 요약해 줘”라고 덧붙입니다. 전용 채팅의 이전 문맥은 모델에 남을 수 있으므로 용도가 다른 업무나 다른 저장소의 대화로 재사용하지 마세요.

### 여러 프로젝트를 동시에 사용하기

각 프로젝트의 Code 대화에서 `agent-bridge setup`을 보내면 폴더별 Sidecar까지 만듭니다. 직접 만들 때는 아래처럼 Sidecar를 생성하고 Antigravity App의 Automations에서 폴더와 도구 권한을 검토한 뒤 활성화합니다. `BRIDGE`는 유지할 설치 경로를 사용합니다.

```sh
SECOND="/absolute/path/to/second-project"
python3 -I -B "$BRIDGE" init --project "$SECOND" --desktop --claude-native
python3 -I -B "$BRIDGE" sidecar --project "$SECOND" "$HOME/.gemini/config/sidecars/agent-bridge-second"
```

같은 권한 범위에 있는 여러 폴더를 **하나의 추가 Sidecar**로 운영할 수도 있습니다. 이 경우 위의 단일 추가 Sidecar 대신 아래와 같이 `--also`를 필요한 만큼 지정합니다. 모든 폴더는 먼저 `--desktop`으로 등록해야 합니다.

```sh
THIRD="/absolute/path/to/third-project"
python3 -I -B "$BRIDGE" init --project "$THIRD" --desktop --claude-native
python3 -I -B "$BRIDGE" sidecar --project "$SECOND" --also "$THIRD" "$HOME/.gemini/config/sidecars/agent-bridge-group"
```

각 폴더의 수신기, DB와 대화 ID는 분리됩니다. 다만 [Antigravity Sidecar의 접근 권한](https://antigravity.google/docs/sidecars/)은 해당 Sidecar가 만드는 모든 대화에 적용되므로 서로 접근하면 안 되는 프로젝트는 개별 Sidecar를 사용합니다. 생성 시 지정한 폴더만 포함되며 나중에 등록한 폴더에 자동으로 권한을 부여하지 않습니다. 폴더를 추가할 때는 새 Sidecar를 만들고 앱에서 검토합니다. 중복되는 기존 Sidecar는 먼저 끕니다. 생성 명령은 기존 설정과 승인 상태를 덮어쓰지 않습니다.

### 기존 자동 수신 모드

`init --auto`는 전용 채팅을 사용하지 않습니다. 다음은 이 모드의 동작입니다.

| 수신 대상 | 켜는 방법 | 동작 |
|---|---|---|
| Codex | ChatGPT에서 아래 자동 수신 문장을 요청하거나 별도 터미널 수신기 실행 | 공식 Codex App Server에서 계정 인증을 확인하고 작업마다 임시 스레드 생성. 결과 JSON을 검증하고 자동 제출 |
| Claude Code | 등록한 프로젝트에서 로컬 Code 세션을 연결 | 연결된 세션의 훅으로 수신. 직접 연결하지 않은 대화형 CLI는 기존 Monitor 사용 |
| Antigravity | 앱을 열어 두고 플러그인과 Sidecar 활성화 | 선택한 프로젝트에서 Sidecar가 agentapi new-conversation으로 요청 전달. Antigravity가 MCP로 처리 |

> agent-bridge로 이 프로젝트의 Codex 자동 수신을 시작해 줘. codex_receiver의 상태도 확인해 줘.

한 MCP 연결에서 프로젝트별로 수신기를 각각 시작·조회·중지할 수 있습니다. 이 모드는 해당 MCP 연결이 살아 있는 동안 유지됩니다. 종료하려면 자동 수신을 중지해 달라고 요청합니다. 이미 시작한 작업은 마친 뒤 종료됩니다. Codex가 MCP 프로세스를 닫아도 수신을 유지하려면 대신 터미널에서 다음 명령을 실행합니다.

```sh
python3 -I -B "$BRIDGE" watch codex --project "$PROJECT"
```

Codex CLI 경로를 직접 지정하려면 `--codex-bin /absolute/path/to/codex`를 추가합니다. 다른 제공자의 인증이나 API 키로 자동 전환하지 않습니다. 원본 ChatGPT 대화에서 결과를 받으려면 처음 요청할 때 결과까지 기다리라고 명시하세요. 대화가 종료되면 작업 ID로 결과를 다시 볼 수 있고 별도 터미널 수신기를 쓰면 최종 결과가 터미널에도 출력됩니다. 임의의 기존 ChatGPT 대화에 메시지를 주입하지 않습니다.

Claude의 플러그인 Monitor는 실험적 기능입니다. Desktop에서는 위의 수신 연결을 우선 사용합니다. 훅이 차단된 환경에서는 아래 수신 문장을 직접 요청하거나 로컬 예약 작업으로 등록할 수 있습니다. 예약 작업은 빈 수신함에도 사용량이 발생할 수 있습니다. Antigravity의 CLI만 실행한 경우 Sidecar가 동작하지 않습니다. 회사 정책과 각 앱의 승인 설정에 따라 도구 사용이나 테스트가 대기할 수 있습니다.

> agent-bridge로 이 프로젝트의 수신함을 확인하고 대기 중인 내 업무를 수락해 처리해 줘. 결과나 실행 불가 사유와 근거를 제출해 줘.

## 요청 예시

> agent-bridge를 사용해 Claude에게 Game/Reward.cs 보상 중복 지급 방지 수정을 맡겨 줘. Codex는 코드 검토, Antigravity는 QA를 맡고 문제가 있으면 Claude가 최대 두 번 수정한 뒤 같은 검증을 반복해 줘. 최종 결과를 나와 Claude에게 알려 줘. 커밋하지 마.

위 요청을 Codex에서 시작할 때의 `request_task` 입력 예시입니다. 승인된 실제 파일명으로 바꿉니다.

```json
{
  "project": "/absolute/path/to/project",
  "to": "claude",
  "kind": "implement",
  "files": ["Game/Reward.cs"],
  "request": "보상 중복 지급을 막고 연타, 응답 지연과 실패 후 재시도를 검증한다.",
  "reviewers": ["codex"],
  "qa": ["antigravity"],
  "notify": ["claude"],
  "max_revisions": 2
}
```

- `kind`는 implement, review, qa, analysis입니다. 최초 구현이 끝나면 reviewers와 qa에 동시에 배정합니다. 모든 검사자가 제출해야 통과 또는 수정으로 진행합니다. 검증 불가인 blocked는 즉시 종료합니다. 자동 수정 예산은 0부터 3까지이며 기본은 0입니다. 구현으로 시작한 업무는 최초 구현자가, 검토로 시작한 업무는 발신자가 수정합니다.
- `request_revision` 또는 `submit_result(status=changes_requested)`로 근거를 보내면 예산 내에서 수정하고 같은 검사를 다시 배정합니다. 횟수를 모두 쓰면 changes_requested로 종료합니다. 결과를 발신자와 notify에 한 번씩 전달합니다. report의 done은 수신 확인이며 새 작업을 만들지 않습니다.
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
- 중단은 발신자가 `cancel_task`에 작업 ID와 `stop_running=1`을 보냅니다. 점유 중에는 `stop_requested`가 표시되고 수신기가 중단하거나 점유가 만료되면 `interrupted`로 끝납니다. 수신 앱은 쓰기 전 `renew_task`로 중단 여부를 확인합니다. 작업이 끝난 뒤 남은 변경을 확인하고 새 요청으로 이어갑니다.
- 권한과 점유는 협업 규칙입니다. 앱마다 파일·셸·MCP를 제어하는 방법이 달라 OS 차원의 쓰기 차단을 보장하지 않습니다. 예를 들어 Codex는 `test`와 `edit`에 같은 쓰기 샌드박스를 사용하며 테스트의 소스 편집 금지는 작업 지시로 전달합니다. 실제 프로젝트에서 진행한 변경은 실패·취소 시에도 자동 롤백하지 않습니다.

## 에이전트별 CLI 모드

기존 등록의 수신 방식은 유지됩니다. 한 프로젝트에서 Claude만 CLI로 돌리고 Codex와 Antigravity는 기존 앱으로 받을 수 있습니다. 모드 설정은 해당 등록 폴더에만 적용됩니다. **업데이트한 세 앱과 Sidecar를 다시 시작한 뒤** 진행 중인 업무가 끝나면 전환하세요. 원래 연결한 대화에서 요청과 결과를 볼 수 있으며 CLI 수신기는 데스크톱 앱 없이도 동작합니다.

### 실행 명령 설정

`BRIDGE`에는 2.1.1 이상 플러그인의 `scripts/bridge.py` 절대 경로를, `PROJECT`에는 등록한 루트를 지정합니다. 아래 예시는 저장소 최상위에서 시작합니다. 데스크톱을 사용하지 않는 새 폴더는 먼저 `init --auto --project "$PROJECT"`로 등록합니다. 쓰기를 원하지 않으면 `--read-only`를 추가하세요.

```sh
BRIDGE="$PWD/plugins/agent-bridge/scripts/bridge.py"
PROJECT="/absolute/path/to/project"
python3 -I -B "$BRIDGE" cli-config
```

명령은 `~/.agent-bridge/cli/`에 없는 설정 파일만 만듭니다. `AGENT_BRIDGE_HOME`을 설정했다면 그 아래의 `cli/`를 사용합니다. 로컬 파일이 없으면 플러그인 기본값이 적용됩니다. 같은 컴퓨터에서 프로젝트들이 이 명령 설정을 공유합니다.

| 설정 파일 | 기본 command |
|---|---|
| [codex.json](cli/codex.json) | `codex` |
| [claude.json](cli/claude.json) | `claude` |
| [antigravity.json](cli/antigravity.json) | `agy` |

`command`는 PATH에 있는 실행 파일 이름 또는 절대 경로 하나입니다. 공백이 있는 경로를 그대로 쓸 수 있습니다. 별칭, 셸 스크립트 본문, 인자, 환경변수, 인증 정보는 넣지 마세요. 공식 CLI에 그대로 연결하는 신뢰할 수 있는 실행 파일을 지정하세요. 각 모델에 다른 명령을 쓰려면 아래처럼 정확한 모델 ID를 키로 지정하세요.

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

인증 확인과 업무 실행에는 같은 명령을 사용합니다. 요청의 `profiles`로 선택할 수 있는 모델에 별도 명령을 연결하면 해당 명령의 과금 방식도 함께 선택됩니다. 요청이나 프로젝트에서 임의의 명령·키를 지정할 수 없습니다. 수신기를 시작한 로컬 사용자의 로그인, 사용자 설정과 해당 제공자용 환경변수를 사용합니다. 로그인과 API 키가 공존할 때 우선순위는 각 CLI가 정합니다.

### 계정과 사용량 조회

Claude Code 대화에서 `agent-bridge status`를 그대로 보내거나 MCP의 `account_status`를 호출합니다. 등록 전에도 사용할 수 있습니다. 터미널에서는 다음과 같이 실행합니다. macOS·Linux에서 아래 함수를 셸 프로필에 넣을 때는 `BRIDGE`를 플러그인의 절대 경로로 지정합니다.

```sh
agent-bridge() { python3 -I -B "$BRIDGE" "$@"; }
agent-bridge status --text
agent-bridge status --json --project "$PROJECT"
agent-bridge status --local --project "$PROJECT"
agent-bridge status TASK_ID --project "$PROJECT"
```

- `status`는 로그인과 사용량만 조회하며 모델에 업무를 보내지 않습니다. 등록된 프로젝트에서는 에이전트별 수신 방식과 기본값, 실행 중이거나 최근에 관찰한 명령·모델·인증 방식, 현재 조회 결과를 나눠 보여 줍니다. CLI와 독립적으로 로그인하는 Claude Desktop이나 Antigravity App의 계정은 별도로 확인하세요. 터미널과 수신기의 환경이 다르면 인증 방식도 다를 수 있습니다.
- `--text`는 사람이 읽는 요약, `--json`은 프로그램용 결과입니다. `bridge.py` 직접 호출 시 기본 출력은 JSON입니다. `--local`은 로그인 조회 없이 프로젝트 수신 상태와 작업 목록을, 작업 ID를 지정하면 해당 업무만 표시합니다.
- **보유 크레딧 초과 사용**과 **잔액이 부족할 때 새 크레딧을 결제하는 자동충전**을 따로 표시합니다. 확인되지 않은 값은 `확인 불가` 또는 JSON의 `null`입니다. 0이나 꺼짐으로 해석하지 마세요. 한도 소진·잔액 보유·정보 미제공만으로 작업을 차단하지 않습니다. Bridge가 결제나 자동충전을 켜거나 다른 명령으로 재시도하지 않습니다.

| 에이전트 | 조회 항목과 제한 |
|---|---|
| Codex | [App Server](https://learn.chatgpt.com/docs/app-server)의 계정 유형과 ChatGPT에서 제공하는 시간대별 잔여 한도, 갱신 시각과 크레딧입니다. 자동충전은 [Usage & Billing](https://help.openai.com/en/articles/12642688-chatgpt-rate-card-for-plus-pro-and-business)에서 확인합니다. API 인증 시 ChatGPT 잔액을 표시하지 않습니다. |
| Claude | [`auth status --json`](https://code.claude.com/docs/en/authentication)의 계정 정보와 [`/usage`](https://code.claude.com/docs/en/commands)의 5시간·주간 잔여율, 갱신 시각, 초과 사용 상태를 표시합니다. 게이트웨이가 월 지출 한도를 표시할 경우 잔여율로 계산합니다. [Settings → Usage](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans) 또는 API 제공자의 결제 화면에서 나머지 항목을 확인합니다. |
| Antigravity | Google 로그인 시 `agy usage --json`으로 모델 그룹별 잔여 한도와 갱신 시각을, [`/credits`](https://antigravity.google/docs/cli/commands/credits/)로 현재 잔액을 조회합니다. [CLI 설정](https://antigravity.google/docs/settings/?tab=cli)의 `useG1Credits`는 초과 사용 옵션이며 기본값은 꺼짐입니다. [Gemini API](https://antigravity.google/docs/gemini-api/) 사용 시 Google 구독 한도를 적용하지 않습니다. |

#### 슬래시 명령 조회 조건

- `status`나 `account_status`로 직접 요청할 때만 실행합니다. `status --local`, 작업별 상태, `check-cli`, 업무 실행과 수신 대기에서는 슬래시 명령을 호출하지 않습니다.
- Claude Code는 macOS·Linux의 임시 터미널에서 [안전 모드](https://code.claude.com/docs/en/cli-reference)로 열고, 내장 `/usage` 메뉴가 확인되면 갱신된 화면을 읽습니다. CLI별로 이미 신뢰하는 작업 폴더를 사용하세요. 로그인이나 폴더 신뢰는 승인하지 않습니다. Windows, 화면 형식·언어가 다른 버전, 사용자 설정으로 조회가 제한된 경우에는 자동 판독이 어려울 수 있습니다. 화면 원문과 로컬 세션 통계는 Bridge가 저장하지 않습니다.
- Antigravity CLI 1.x 중 1.6.4 이상에서는 슬래시 명령이 활성화된 경우에만 내장 `/credits`를 실행합니다. 응답이 `credits` 명령이고 모델 턴·토큰 수가 모두 0인 경우에만 잔액을 사용합니다. 명령이 비활성화되어 있거나 조회에 실패하면 기존 한도 정보는 유지됩니다.
- `/usage`의 세션 비용, 월 지출 한도와 보유 크레딧은 서로 다른 값입니다. 초과 사용이 꺼져 있어도 잔액과 자동충전 여부를 추정하지 않습니다. 조회를 위해 구매 또는 설정 메뉴를 열지 않습니다.

사내 게이트웨이 등에서 별도 결제 조회를 제공하면 `command` 옆에 `"status_command": "/absolute/path/to/read-billing"`을 추가하세요. 모델별로 다른 명령을 사용한다면 그 모델 안에 지정합니다. 조회 전용 명령에도 `"also_check": [{"command": "claude-example-api", "status_command": "/absolute/path/to/read-billing"}]`처럼 지정할 수 있습니다. 신뢰할 수 있는 읽기 전용 프로그램을 등록하세요. 조회 시 임시 폴더에서 인자 없이 실행하며 제공자 API 키를 전달하지 않습니다. 프로그램은 해당 계정의 자체 인증을 사용해 8초 안에 표준 출력에 다음과 같은 JSON을 반환합니다. 조회 가능한 값만 포함하세요.

```json
{"remaining_percent": 35, "balance": 50, "unit": "credits", "credit_overage": true, "auto_recharge": false}
```

`unit`은 `credits`, `USD`, `KRW`를 지원합니다. [Claude 상태 표시줄](https://code.claude.com/docs/en/statusline)의 `rate_limits.five_hour`, `rate_limits.seven_day`도 `used_percentage`와 `resets_at` 형식으로 읽습니다. 명령 출력 원문이나 이메일, 키, 계정 ID를 결과에 복사하지 않습니다.

### 인증 확인과 실행

```sh
python3 -I -B "$BRIDGE" check-cli claude --model sonnet --effort high
python3 -I -B "$BRIDGE" check-cli antigravity
python3 -I -B "$BRIDGE" check-cli codex
```

`check-cli`는 선택한 명령으로 모델 호출 없이 인증 상태를 조회합니다. Antigravity는 모델을 생략하면 CLI에서 조회한 Gemini 모델과 강도 조합도 표시합니다. 업무 실행 시 인증에 실패하거나 서비스가 요청을 거부하면 해당 업무는 `blocked`로 종료됩니다.

```sh
python3 -I -B "$BRIDGE" mode claude cli --model sonnet --effort high --project "$PROJECT"
python3 -I -B "$BRIDGE" mode antigravity cli --model gemini-4-neon --effort medium --project "$PROJECT"
python3 -I -B "$BRIDGE" mode codex cli --effort high --project "$PROJECT"
python3 -I -B "$BRIDGE" doctor --project "$PROJECT"
```

사용할 에이전트의 줄만 실행하세요. 모델과 강도는 예시입니다. Claude 기본 모델은 `sonnet`입니다. Antigravity는 설정이나 요청에서 모델을 지정합니다. 강도가 모델 ID에 포함된 경우 그 강도를 사용하며 생략하면 지원 목록의 medium 또는 첫 강도를 선택합니다. 같은 모드로 다시 설정하면 이전 기본값을 교체합니다. 모드를 바꾸려면 해당 에이전트가 배정된 업무를 마치거나 취소해야 합니다.

```sh
python3 -I -B "$BRIDGE" watch-cli --project "$PROJECT"

# Antigravity만 실행할 때는 다음 명령을 사용합니다.
python3 -I -B "$BRIDGE" watch-cli antigravity --project "$PROJECT"
```

수신기는 터미널에서 실행하는 동안 동작합니다. 에이전트를 생략하면 시작 시점에 CLI로 선택한 에이전트를 모두 실행합니다. `--once`는 에이전트마다 한 건까지 처리합니다. CLI로 배정한 업무는 데스크톱 Hook, Sidecar와 수동 MCP에서 수락할 수 없습니다. 결과 보고는 추가 모델 호출 없이 터미널에 작업 ID와 상태를 남깁니다. 상세 결과는 `status --project "$PROJECT" 작업ID`로 봅니다.

CLI를 해제하려면 `mode claude desktop --project "$PROJECT"`처럼 실행합니다. Claude는 원래 사용하던 로컬 Code 대화에서 `agent-bridge connect`로 다시 연결하세요. 기본 데스크톱 설치에서는 다른 에이전트의 설정과 수신이 유지됩니다.

### CLI 작업 환경

- 일반 프로젝트 작업에서 Claude와 Antigravity는 실제 루트를 작업 디렉터리로 사용합니다. 프로젝트 모드에서는 도구 목록을 파일 읽기·편집으로 고정하거나 스킬과 MCP를 일괄 차단하지 않습니다. Claude CLI는 사용자 설정을 로드합니다. 프로젝트 설정에만 있는 도구는 없을 수 있습니다. 대화형 승인이 필요한 작업은 차단될 수 있습니다.
- Claude의 테스트와 구현은 [샌드박스에서 실행되는 셸 명령](https://code.claude.com/docs/en/sandboxing)을 자동 허용하도록 요청합니다. Antigravity 프로젝트 실행에는 [터미널 샌드박스](https://antigravity.google/docs/permissions/?tab=cli)를 요청합니다. 앱이 지원하는 범위에서만 적용되며 포괄적인 권한 우회 옵션은 쓰지 않습니다.
- `scope=files`를 명시하면 Claude와 Antigravity CLI는 지정 파일만 복사한 임시 폴더를 사용합니다. 구현 성공 시 점유·권한·원본을 확인한 뒤 지정 파일만 반영합니다. GameOps 교환 폴더도 이 방식으로 처리하며 내장 원화 생성은 이 경로에서 지원하지 않습니다. GameOps의 `discover`는 지정한 범위에서 실제 프로젝트를 읽기 전용으로 조회합니다.
- Codex는 실제 프로젝트에서 App Server의 작업별 샌드박스와 접근 지시를 사용합니다. 도구 승인이나 네트워크 권한을 자동으로 확대하지 않습니다.

## 모델과 추론 강도 지정

사용하는 모드에서 기본값을 저장합니다. 예를 들어 아래 설정은 Claude Desktop을 기본 Sonnet과 medium으로 사용합니다. `mode` 명령에서 모델과 강도를 모두 빼면 앱 기본값을 사용합니다. `status`의 `receivers`로 설정을 확인합니다.

```sh
python3 -I -B "$BRIDGE" mode claude desktop --model sonnet --effort medium --project "$PROJECT"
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

- `model`과 `effort`를 독립적으로 정합니다. 높은 우선순위부터 `stages.단계.에이전트`, `profiles.에이전트`, 최초 담당자에게 지정한 최상위 값, 전체에 지정한 `common`, 등록한 기본값, 앱 기본값 순입니다. 한 번 접수한 뒤에는 허용한 수정·재검증에도 같은 단계별 값을 사용합니다. 보고 확인에는 임시 옵션을 적용하지 않습니다.
- 첫 요청의 응답으로 받은 `conversation_id`를 같은 채팅의 후속 요청에 전달합니다. 동일한 프로젝트와 발신자에 한해 최근 5개 요청 중 완료된 단계 요약 최대 8건을 참고합니다. 이전 승인과 옵션은 승계하지 않습니다. `scope=files`에는 이력을 전달하지 않습니다. 새 주제나 독립 검토에는 ID를 생략합니다. 같은 발신 채팅에서도 수신기가 새로운 실행이나 별도 대화를 사용할 수 있습니다.
- `get_status`와 `get_context`에서 각 배정의 요청값을 확인합니다. `observed`에는 실제로 호스트가 보고한 항목만 기록합니다. 실제 추론 강도를 확인할 수 없는 실행도 있습니다. 지원하지 않는 조합이나 확인된 불일치는 중단하고 다른 모델·앱·API로 자동 전환하지 않습니다.
- **Codex**는 [App Server](https://learn.chatgpt.com/docs/app-server)의 모델 목록과 강도 지원 여부를 확인합니다. 지정한 요청은 임시 스레드에서 실행해 이후 턴에 설정이 남지 않게 합니다.
- **Claude Desktop**은 [일반 작업 에이전트의 호출별 설정](https://code.claude.com/docs/en/sub-agents)을 이용합니다. 원래 대화는 알림을 받아 `opus`, `sonnet`, `haiku`와 강도를 새 작업 에이전트에 전달합니다. 해당 에이전트가 직접 수락할 때 [PreToolUse 훅](https://code.claude.com/docs/en/hooks)에서 모델과 강도를 대조합니다. Claude Code 2.1.345 이상과 Agent 도구, 훅, MCP가 필요합니다. 전체 모델 ID는 CLI에서 지원합니다.
- **Antigravity Desktop**은 Gemini 모델과 강도를 합친 모델 ID를 Sidecar에서 지정합니다. [앱 훅](https://antigravity.google/docs/hooks/)의 `modelName`과 대조합니다. 기존 대화의 초기 모델을 모르면 임시 선택은 별도 대화로 보냅니다. 강도만 지정하려면 기본 모델이나 전용 대화의 초기 모델이 필요합니다.
- **CLI**는 각 실행마다 [Claude 옵션](https://code.claude.com/docs/en/cli-reference)과 [Antigravity 옵션](https://antigravity.google/docs/cli/commands/effort/)을 전달합니다. 실행할 때 선택된 명령의 인증을 확인합니다. GameOps 발신 프로토콜의 기존 데스크톱 모델 지정 규칙은 유지합니다.

## 프로젝트 직접 참조

1.5.0부터 GameOps는 등록된 실제 프로젝트에서 읽기 전용으로 분석·변경 제안·검토·QA를 요청할 수 있습니다. 동일 루트를 세 앱에 연결하고 해당 프로젝트에서 수신기를 다시 시작하세요. Claude는 로컬 Code 대화에 사용자가 직접 `agent-bridge connect`를 입력합니다. 발신자와 수신기의 `project_protocol`이 모두 1이어야 합니다.

발신 전용 request_task의 `project_ref`가 files이면 원본 또는 검증 사본의 정확한 상대 경로만 지정합니다. discover이면 허용된 프로젝트 범위를 현지에서 검색할 수 있습니다. 소스·검색 결과·diff 전문은 요청에 첨부하지 않습니다. 구현 제안도 analysis로 요청하고 JSON answer로 회신합니다. 기존 일반 위임의 implement는 허용된 원본을 직접 편집하므로 구분하세요. 프로젝트 접근은 각 앱의 로컬 권한에 따릅니다.

## GameOps 발신 전용 연동

GameOps가 별도 등록한 작업 폴더에서만 사용합니다. 이 폴더에는 승인한 입력 자료와 결과만 둡니다. 각 앱의 접근 허용 범위를 검토하고, 계정의 과금 방식과 구현 쓰기 범위를 먼저 확인합니다. GameOps는 수신기나 전용 채팅을 만들지 않습니다.

Codex 수신기는 GameOps 업무마다 일회용 App Server 스레드를 엽니다. 모델과 추론 강도가 기본값일 때도 준비 대화의 도구 제한이나 다른 업무의 문맥을 이어받지 않습니다.

```sh
echo '{}' | python3 -I -B "$BRIDGE" call gameops list_agents - --project "$PROJECT"
```

- 입력과 출력은 UTF-8 JSON입니다. `--project`에는 등록한 절대 루트를 전달합니다. `resolve_project`는 하위 폴더의 등록 루트도 찾습니다. `list_agents`로 `gameops_protocol`이 1인지, 쓰기 허용과 각 수신기의 연결 상태가 맞는지 확인합니다.
- `request_task`에 `client_id`로 임의의 소문자 16진수 32자리, `to`로 수신 앱 하나, `kind`, `request`, `files`를 보냅니다. Codex와 CLI 모드 수신기에 `model`과 `effort`를 선택적으로 지정할 수 있습니다. 검토자나 QA 추가 배정, 별도 통지와 자동 수정은 사용할 수 없습니다. 기존 기록이 보관된 동안 동일한 ID와 입력으로 재시도하면 기존 작업의 상태를 돌려줍니다. 접수 응답을 놓쳤을 때는 `find_request`에 `client_id`를 보내 기존 `task_id`를 조회합니다. 같은 ID에 요청 내용이나 자료를 바꿔 보내면 거절합니다. 정리된 작업 ID를 재사용하지 마세요.
- 텍스트 `analysis`, `review`, `qa`는 `<client_id>/input.md` 하나만 지정합니다. 완료 시 `get_context`의 `jobs[0].result.answer`에서 JSON 객체를 문자열로 받습니다. 최대 262144자이며 요약과 근거의 길이 제한은 그대로입니다.
- 화면 `qa`는 `input.md` 다음에 같은 폴더의 `screen-000.png`부터 빠짐없이 순서대로 1~24장을 지정합니다. 한 장당 12 MiB 이하입니다. 읽기 전용으로 화면을 직접 판독하고 JSON으로 답하며 검증 근거는 `evidence`에 남깁니다. 모델이 화면을 읽을 수 없으면 `blocked`로 보고합니다.
- `implement`는 쓰기 권한이 필요합니다. `input.md` 다음에 아직 존재하지 않는 결과 파일 하나를 같은 폴더에 지정합니다. 코드 구현은 `result.json`에 UTF-8 JSON 객체를 씁니다. 원화 생성은 `result.png`에만 앱 내장 이미지 도구로 만든 원본 PNG 한 장을 저장합니다. 최대 18,000,000바이트입니다. Antigravity에서는 내장 Nano Banana 3를 요청합니다. 지정한 모델로 자동 전환하거나 실제 생성 모델을 보장하지 않습니다. 외부 서비스나 API를 호출하지 않으며 내장 도구를 사용할 수 없으면 `blocked`로 보고합니다.
- 미디어 교환 폴더에는 지정한 파일만 둡니다. 링크와 입력 변경은 허용되지 않습니다. 브리지는 PNG 서명과 바이트 크기, 파일 목록과 스냅샷을 확인합니다. 범위 밖 쓰기를 OS 수준에서 차단하지는 않으므로 원본에 반영하기 전 호출 앱이 입력과 결과를 다시 검증하고 이미지를 디코딩해 확인해야 합니다.
- GameOps는 자신의 작업만 `get_status`, `wait_for_result`, `get_context`, `cancel_task`로 처리합니다. 결과는 `done`과 `snapshot_matches`가 모두 확인될 때만 사용합니다. 보고 수신 작업은 만들지 않습니다. 진행 중인 쓰기 작업은 강제 취소할 수 없습니다. GameOps에서 만든 입력과 결과의 보관 및 정리는 호출 앱이 담당합니다.

## 운영과 복구

```sh
python3 -I -B "$BRIDGE" status --project "$PROJECT"
python3 -I -B "$BRIDGE" status TASK_ID --project "$PROJECT"
python3 -I -B "$BRIDGE" retry --project "$PROJECT"
python3 -I -B "$BRIDGE" cleanup --project "$PROJECT"
python3 -I -B "$BRIDGE" init --project "$PROJECT" --manual --read-only
```

- 먼저 `agent-bridge doctor`로 원인과 다음에 할 일을 확인합니다. 앱의 대화에서 연결 상태를 물으면 MCP의 `check_connection`이 같은 내용을 조회합니다. `status --local`로 세부 연결 상태를 조회합니다.
- `doctor`의 **전달 실패**는 알림을 3번 보냈지만 앱이 받지 못해 멈춘 업무입니다. 받는 앱에서 연결한 대화가 열리는지 확인한 뒤 `retry`를 실행하면 해당 프로젝트의 실패한 업무를 모두 다시 보냅니다. 하나만 보내려면 `retry JOB_ID`를 사용합니다. 다시 보낼 때 받는 앱의 사용량이 발생합니다. 같은 오류로 또 실패하면 아래 `reset-chat`으로 전용 대화를 새로 준비한 뒤 다시 보내세요.
- 등록을 해제할 때는 `python3 -I -B "$BRIDGE" unregister --project "$PROJECT"`를 사용합니다. 수락된 업무가 있으면 먼저 완료해야 합니다. 등록을 해제하면 새 수신과 MCP 접근을 중단하고 이전 수신기를 무효화합니다. 이력과 대기 작업은 남습니다. 해제 시 쓰기가 꺼지므로 재등록할 때 구현 작업을 재개하려면 `--allow-write`를 명시하세요. Antigravity 앱에 부여된 폴더 권한은 별도로 해제합니다.
- 위 코드 블록의 마지막 명령은 자동 수신과 새 쓰기 배정을 끕니다. 실행 중인 작업은 해당 앱에서 중지합니다. 터미널 수신기는 Ctrl+C로 종료합니다. 진행 중인 쓰기 작업은 토큰이 유효한 동안 취소 도구로 강제 해제할 수 없습니다. 등록하거나 다시 켠 뒤에는 수신 세션과 Sidecar를 재시작하세요.
- 채팅 생성 여부를 확인할 수 없으면 새 대화를 반복 생성하지 않습니다. 먼저 `chats`의 `phase`와 `error`, 앱의 로그인·권한과 플러그인 상태를 확인하세요. Claude가 `creating`에서 멈추면 `claude agents`에서 준비 세션을 확인하고, `opening`에서 멈추면 해당 Code 탭의 Monitor와 훅을 확인하세요. Antigravity는 훅 또는 응답에서 ID를 확인해야 합니다.
- 전용 채팅이 삭제됐거나 복구가 불가능할 때만 `python3 -I -B "$BRIDGE" reset-chat claude --project "$PROJECT"`를 실행합니다. `claude` 대신 `codex`, `antigravity`도 지정할 수 있습니다. 해당 앱과 프로젝트의 연결만 초기화합니다. 직접 연결한 Claude는 연결 문구를 다시 보내고, 나머지는 실행 중인 Sidecar가 준비합니다. 기존 앱 대화와 업무 이력은 삭제하지 않습니다. 전달에 실패했던 업무는 `retry`로 다시 보냅니다.
- `status --local`은 최근 90초의 수신기 또는 도구 활동을 표시합니다. 사용량이나 로그인 여부를 보증하지 않습니다. 기본 수신 주기는 3초이며 대기 중에는 모델에 요청하지 않습니다. 수신기를 중복 실행해도 같은 알림은 120초 동안 다시 보내지 않습니다. 미수락 3회 이후에는 수동 수락 또는 retry가 필요합니다.
- Antigravity가 자동 대화를 열었지만 `claim_task` 권한이 거부되면 수신 프로젝트의 Project Settings → MCP tools를 확인하세요. 앱은 플러그인 이름을 붙인 `agent-bridge_agent-bridge` 서버를 사용합니다. 이 서버의 `claim_task`, `submit_result`, `renew_task`, `request_revision` 네 도구만 허용합니다. 기존에 별도 생성한 Sidecar는 해당 `sidecar.json`의 `agent_permissions.access_grants`에서도 같은 서버 이름을 확인하세요.
- 수락 후 점유 시간은 30분이며 renew_task로 연장합니다. Codex 작업은 20분 제한입니다. 점유가 만료되면 읽기 업무는 대기로, 쓰기 업무는 interrupted로 전환됩니다. 쓰기 도중 중단되면 파일을 확인하고 새 작업으로 요청하세요. 오류, 승인 대기, 사용량 소진을 성공으로 간주하지 않습니다.
- 프로젝트별 SQLite는 `~/.agent-bridge/projects/<경로 해시>/`에 저장합니다. 경로를 바꾸려면 모든 프로세스에 동일한 절대 경로의 `AGENT_BRIDGE_HOME`을 설정하세요. 프로젝트의 `.agent-bridge/<작업 ID>/`에는 요청 및 결과 Markdown을 저장합니다. 내부 `.gitignore`가 폴더 전체를 제외합니다. 기존에 추적하던 파일까지 해제하지는 않습니다.
- 시작 후 첫 접근과 이후 하루 간격으로 정리합니다. 종료된 작업의 media 폴더는 3일, 완료 작업은 7일, 다른 종료 작업은 14일 뒤 삭제합니다. 진행 중인 업무와 수락된 보고서는 보존합니다. 별도 보존이 필요한 결과는 작업 폴더 밖에 저장합니다. 앱별 대화 기록은 각 앱이 관리합니다.
- 로컬 사용자의 신뢰 영역에서만 사용하세요. 세 앱에서 프로젝트별 접근 승인을 확인하고 비밀, 고객 정보, 외부 전송이 금지된 코드가 있는 폴더는 연결하지 마세요. 요청과 근거는 해당 작업을 수행하는 AI 서비스에 전달될 수 있습니다. 수신기와 MCP는 로컬 사용자 계정을 공유하고 다른 로컬 프로세스의 사칭을 막는 인증 수단이 아닙니다.

## 개발 검증

저장소 최상위에서 `python3 -B -m unittest discover -s plugins/agent-bridge/tests -v`를 실행합니다. 임시 폴더에서 MCP, 동시 수락, 재검증, 만료, 자동 정리, 전용 채팅 생성과 재사용, 다중 프로젝트 경로 판별과 해제, 구독·API 실행과 한도·잔액·자동충전 정보 구분, Claude 훅의 자동 수신·재대기, 다른 프로젝트·세션의 수신 차단을 확인합니다. 데스크톱 실행과 AI 응답은 모의 처리합니다.

[Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Claude Code 에이전트 관리](https://code.claude.com/docs/en/agent-view) · [Claude Desktop 세션 열기](https://code.claude.com/docs/en/desktop) · [Claude Plugin Monitors](https://code.claude.com/docs/en/plugins/components) · [Antigravity Sidecars](https://antigravity.google/docs/sidecars/) · [Antigravity Hooks](https://antigravity.google/docs/hooks/)
