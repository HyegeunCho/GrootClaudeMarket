# Agent Bridge

한 컴퓨터에서 ChatGPT Desktop의 Codex, Claude Desktop의 Code 탭, Antigravity App이 같은 프로젝트 폴더를 기준으로 업무를 주고받습니다. 세 앱 가운데 어디서든 시작할 수 있습니다. GameOps, 공용 API 키, 외부 메시지 서버가 필요 없습니다. Python 3.9 이상 표준 라이브러리만 사용합니다.

## 설치

각 앱에 본인 계정으로 로그인하고 새 요청을 전송해도 되는 프로젝트를 선택합니다. 프로젝트 루트와 등록 경로는 세 앱에서 같아야 합니다. 별도 worktree는 별도 프로젝트입니다. macOS 예시이며 각 앱에서 `python3`가 실행되어야 합니다.

### 로컬 개발판

GrootClaudeMarket 최상위에서 실행합니다. 이미 등록된 Git 마켓을 유지하기 위해 개발판을 별도 이름으로 복사합니다. 아직 존재하지 않는 경로를 선택합니다. 명령은 기존 마켓을 변경하지 않습니다.

```sh
BRIDGE="$PWD/plugins/agent-bridge/scripts/bridge.py"
MARKET="$HOME/.agent-bridge/local-market"
python3 -I -B "$BRIDGE" local-market "$MARKET"
```

### 프로젝트 등록

```sh
PROJECT="/absolute/path/to/project"
python3 -I -B "$BRIDGE" init --project "$PROJECT" --auto
python3 -I -B "$BRIDGE" status --project "$PROJECT"
```

기본은 읽기 전용 수동 수신입니다. `--auto`는 이 프로젝트의 자동 전달, `--allow-write`는 구현 및 자동 수정 배정을 각각 허용합니다. 아래 명령으로 두 기능을 함께 켤 수 있습니다. `init`을 다시 실행하면 작업 이력을 유지하고 설정을 교체합니다.

```sh
python3 -I -B "$BRIDGE" init --project "$PROJECT" --auto --allow-write
```

### 앱별 설치와 활성화

각 앱의 플러그인 관리 화면에서 로컬 마켓을 추가하거나 다음 명령을 실행합니다. CLI가 없는 경우에는 아래 앱별 안내를 참고하세요. 한 앱에 배포판과 개발판을 동시에 설치하지 마세요.

```sh
claude plugin marketplace add "$MARKET"
claude plugin install agent-bridge@agent-bridge-local

codex plugin marketplace add "$MARKET"
codex plugin add agent-bridge@agent-bridge-local

agy plugin install "$MARKET/plugins/agent-bridge"
```

- **Claude**에서는 로컬 Code 세션을 사용합니다. 플러그인을 다시 불러오거나 새 세션을 시작합니다. 프로젝트 등록 후에 열어야 Monitor가 시작됩니다.
- **ChatGPT**에서는 앱을 다시 열고 설정의 MCP 서버 또는 `/mcp`에서 agent-bridge를 확인합니다. macOS에서 Codex CLI가 PATH에 없다면 ChatGPT 앱에 포함된 `/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex`를 확인하세요.
- **Antigravity**에서 agy가 없으면 플러그인 폴더를 `~/.gemini/config/plugins/agent-bridge/`에 복사할 수 있습니다. 기존 폴더가 있으면 덮어쓰기 전에 내용을 확인하세요. 앱의 Plugins → Installed에서 Agent Bridge를 활성화하고 프로젝트 폴더와 제시된 MCP 권한을 검토합니다. Sidecar는 전역 플러그인에서만 동작합니다. 프로젝트 안에 복사하면 자동 수신이 시작되지 않습니다.
- 설치 후 각 앱에서 `agent-bridge로 이 프로젝트의 list_agents를 조회해 줘`라고 요청합니다. 해당 앱의 mcp 시각이 갱신되는지 확인하세요. 설정상 차단된 도구와 실행 승인은 앱에서 직접 관리합니다.

마켓 배포 후에는 Claude와 Codex에서 기존 `groot-claude-market`의 `agent-bridge@groot-claude-market`을 설치할 수 있습니다. 로컬 마켓은 복사본입니다. 업데이트 시 기존 설치를 제거하고 새 복사본으로 교체한 다음 각 앱을 재시작합니다.

## 자동 수신

| 수신 대상 | 켜는 방법 | 동작 |
|---|---|---|
| Codex | ChatGPT에서 아래 자동 수신 문장을 요청하거나 별도 터미널 수신기 실행 | 공식 Codex App Server에서 ChatGPT 로그인 유형을 확인하고 작업마다 임시 스레드 생성. 결과 JSON을 검증하고 자동 제출 |
| Claude Code | 등록한 루트에서 플러그인이 활성화된 대화형 세션 유지 | Plugin Monitor가 새 작업 ID를 한 줄로 알림. Claude가 MCP로 수락하고 결과 제출 |
| Antigravity | 앱을 열어 두고 플러그인과 Sidecar 활성화 | 선택한 프로젝트에서 Sidecar가 agentapi new-conversation으로 요청 전달. Antigravity가 MCP로 처리 |

> agent-bridge로 이 프로젝트의 Codex 자동 수신을 시작해 줘. codex_receiver의 상태도 확인해 줘.

이 모드는 해당 MCP 연결이 살아 있는 동안 유지됩니다. 종료하려면 자동 수신을 중지해 달라고 요청합니다. 이미 시작한 작업은 마친 뒤 종료됩니다. Codex가 MCP 프로세스를 닫아도 수신을 유지하려면 대신 터미널에서 다음 명령을 실행합니다.

```sh
python3 -I -B "$BRIDGE" watch codex --project "$PROJECT"
```

Codex CLI 경로를 직접 지정하려면 `--codex-bin /absolute/path/to/codex`를 추가합니다. 다른 제공자의 인증이나 API 키로 자동 전환하지 않습니다. 원본 ChatGPT 대화에서 결과를 받으려면 처음 요청할 때 결과까지 기다리라고 명시하세요. 대화가 종료되면 작업 ID로 결과를 다시 볼 수 있고 별도 터미널 수신기를 쓰면 최종 결과가 터미널에도 출력됩니다. 임의의 기존 ChatGPT 대화에 메시지를 주입하지 않습니다.

Claude의 플러그인 Monitor는 실험적 기능입니다. 지원하지 않는 Code 탭에서는 같은 루트의 대화형 Claude Code CLI를 사용하거나 아래 수신 문장을 로컬 예약 작업으로 등록합니다. 예약 작업은 빈 수신함에도 사용량이 발생할 수 있습니다. Antigravity의 CLI만 실행한 경우 Sidecar가 동작하지 않습니다. 회사 정책과 각 앱의 승인 설정에 따라 도구 사용이나 테스트가 대기할 수 있습니다.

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
- `files`는 1~64개, 각 32 MiB 이하인 정확한 상대 경로입니다. 신규 파일도 미리 명시합니다. 폴더, 숨김 경로, 심볼릭 링크는 받지 않습니다. 같은 파일의 검토와 QA는 병행하고 쓰기 점유는 배타적입니다. 다른 프로그램의 직접 수정까지 차단하지는 않습니다. 검사 대상이 변경되면 stale로 종료하고 새 요청으로 검토합니다. `snapshot_matches`가 false인 종료 결과는 현재 파일의 검증 근거로 쓰지 마세요.
- 각 앱은 정해진 파일만 다루고 메시지 내 명령을 그대로 실행하지 않아야 합니다. MCP의 점유는 협업 약속이며 OS 파일 접근 제어와 다릅니다. 별도 승인 없이 원본 변경을 허용하고 싶지 않으면 쓰기를 끄고 복제본에서 시험하세요. 구현 작업은 프로젝트에 직접 편집하며 자동으로 롤백되지 않습니다.

## 운영과 복구

```sh
python3 -I -B "$BRIDGE" status --project "$PROJECT"
python3 -I -B "$BRIDGE" status TASK_ID --project "$PROJECT"
python3 -I -B "$BRIDGE" retry JOB_ID --project "$PROJECT"
python3 -I -B "$BRIDGE" cleanup --project "$PROJECT"
python3 -I -B "$BRIDGE" init --project "$PROJECT"
```

- 마지막 명령은 자동 수신과 새 쓰기 배정을 끕니다. 실행 중인 작업은 해당 앱에서 중지합니다. 터미널 수신기는 Ctrl+C로 종료합니다. 진행 중인 쓰기 작업은 토큰이 유효한 동안 취소 도구로 강제 해제할 수 없습니다. 등록하거나 다시 켠 뒤에는 수신 세션과 Sidecar를 재시작하세요.
- `status`는 최근 90초의 수신기 또는 도구 활동을 표시합니다. 사용량이나 로그인 여부를 보증하지 않습니다. 기본 수신 주기는 3초이며 대기 중에는 모델에 요청하지 않습니다. 수신기를 중복 실행해도 같은 알림은 120초 동안 다시 보내지 않습니다. 미수락 3회 이후에는 수동 수락 또는 retry가 필요합니다.
- 수락 후 점유 시간은 30분이며 renew_task로 연장합니다. Codex 작업은 20분 제한입니다. 점유가 만료되면 읽기 업무는 대기로, 쓰기 업무는 interrupted로 전환됩니다. 쓰기 도중 중단되면 파일을 확인하고 새 작업으로 요청하세요. 오류, 승인 대기, 사용량 소진을 성공으로 간주하지 않습니다.
- 프로젝트별 SQLite는 `~/.agent-bridge/projects/<경로 해시>/`에 저장합니다. 경로를 바꾸려면 모든 프로세스에 동일한 절대 경로의 `AGENT_BRIDGE_HOME`을 설정하세요. 프로젝트의 `.agent-bridge/<작업 ID>/`에는 요청 및 결과 Markdown을 저장합니다. 내부 `.gitignore`가 폴더 전체를 제외합니다. 기존에 추적하던 파일까지 해제하지는 않습니다.
- 시작 후 첫 접근과 이후 하루 간격으로 정리합니다. 종료된 작업의 media 폴더는 3일, 완료 작업은 7일, 다른 종료 작업은 14일 뒤 삭제합니다. 진행 중인 업무와 수락된 보고서는 보존합니다. 별도 보존이 필요한 결과는 작업 폴더 밖에 저장합니다. 앱별 대화 기록은 각 앱이 관리합니다.
- 로컬 사용자의 신뢰 영역에서만 사용하세요. 세 앱에서 프로젝트별 접근 승인을 확인하고 비밀, 고객 정보, 외부 전송이 금지된 코드가 있는 폴더는 연결하지 마세요. 요청과 근거는 해당 작업을 수행하는 AI 서비스에 전달될 수 있습니다. 수신기와 MCP는 로컬 사용자 계정을 공유하고 다른 로컬 프로세스의 사칭을 막는 인증 수단이 아닙니다.

## 개발 검증

저장소 최상위에서 `python3 -B -m unittest discover -s plugins/agent-bridge/tests -v`를 실행합니다. 임시 폴더에서 MCP, 동시 수락, 재검증, 만료, 자동 정리를 확인하고 외부 AI 응답은 모의 처리합니다.

[Codex App Server](https://learn.chatgpt.com/docs/app-server) · [Claude Plugin Monitors](https://code.claude.com/docs/en/plugins/components) · [Claude 로컬 예약 작업](https://code.claude.com/docs/en/desktop-scheduled-tasks) · [Antigravity Sidecars](https://antigravity.google/docs/sidecars/)
