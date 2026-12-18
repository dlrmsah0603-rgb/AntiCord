# Anticord — Antigravity Discord MCP Bridge

사용자가 직접 시작한 Google Antigravity 세션이 자체 MCP Client를 통해 로컬 Python MCP 서버(`discord_mcp_bridge.py`)를 호출하고, Discord 봇이 모바일 Discord로 **승인 · 질문 · 진행률**을 전달하는 브리지입니다.

> **중요:** Discord 승인은 Antigravity IDE의 기본 터미널 승인·샌드박스·안전장치를 대체하거나 우회하지 않습니다. 외부 봇이 Antigravity 세션을 직접 시작하거나 외부 작업 큐를 오케스트레이션하지 않습니다.

## 제공 MCP 도구

| 도구 | 역할 |
| --- | --- |
| `request_approval` | 작업 요약·대상 범위·위험도를 Discord Embed로 보내고 허용/거부 응답을 기다립니다. 타임아웃·연결 단절·오류 시 Fail-Closed(`approved: false`)로 처리합니다. |
| `ask_user` | 최대 4개 객관식 버튼 및 직접 입력 Modal로 사용자의 답변을 Antigravity 세션에 반환합니다. |
| `notify_progress` | 동일 `task_id`의 기존 Discord Embed를 수정해 진행률을 갱신합니다 (`in_progress`, `waiting`, `completed`, `failed`). |
| `list_pending_requests` | 대기 중인 승인/질문의 ID prefix, 유형, 요약, 경과 시간, 봇 연결 상태 및 타임아웃 설정값을 조회합니다. |

## 보안 · 동시성 · 취소 설계

- **환경변수 분리:** `DISCORD_BOT_TOKEN`, `DISCORD_CHANNEL_ID`, `ALLOWED_USER_ID`(필수), `APPROVAL_TIMEOUT_SEC`(선택, 기본 120초, 적용 범위 10~540초).
- **민감 파일명 차단:** `.env`, `cookies.txt`, `credentials.json`, `id_rsa`, `.pem`, `.key`, `token.json` 패턴이 포함된 텍스트는 전달을 차단합니다.
- **시크릿 마스킹:** `Authorization: Bearer/Basic`, `KEY`/`TOKEN`/`SECRET`/`PASSWORD`/`PASSWD`/`CREDENTIAL`/`AUTH` key-value(JSON 따옴표 보존), 주요 서비스 토큰 프리픽스(`sk-`, `ghp_`, `AIza`, `xoxb-` 등)를 정규식으로 마스킹합니다.
  - 정규식 기반 마스킹은 모든 형식·인코딩을 완벽히 탐지하지 못하므로 민감 원문을 MCP 인자로 전달하지 않는 것이 우선입니다.
- **Discord 위생 처리:** 멘션(`@everyone`, `@here`, 사용자 멘션) 및 Markdown을 이스케이프하며, inline-code 경로는 개행(CR/LF)을 제거하고 `max_len`을 넘지 않도록 잘라냅니다.
- **사용자 검증:** 모든 승인/질문/Modal 상호작용에서 `ALLOWED_USER_ID`를 재검증합니다.
- **봇 생명주기 및 Fail-Closed:** `bot_start_lock`, 단일 `bot_task`, `bot_connected_event`로 연결 상태를 관리하며, 오래된 task callback은 현재 task와 일치할 때만 정리합니다. Gateway 단절 시 대기 요청 Future를 즉시 실패 처리(Fail-Closed)하고 종료 시 pending map·metadata·Future·View를 정리합니다.
- **취소 전파:** `safe_edit_message`는 별도 백그라운드 Task와 `asyncio.shield`로 메시지 상태 업데이트를 보호하며 `allowed_mentions=discord.AllowedMentions.none()`을 적용하고, 호출자의 `CancelledError`는 그대로 전파합니다.
- **진행률 직렬화 및 캐시:** 전역 `progress_cache_lock`으로 `ensure_bot_ready()`, 채널 조회, 메시지 수정/생성, 캐시 정리를 직렬화합니다. 캐시 한도는 `MAX_PROGRESS_CACHE = 50`이며, 기존 메시지 수정에서 `discord.NotFound`가 발생한 경우에만 새 메시지를 생성합니다. `completed`/`failed` 처리 후에는 해당 `task_id` 캐시를 제거합니다.
- **Antigravity Web 바로가기 버튼:** `ApprovalView`, `QuestionView`, `ProgressLinkView`에 `https://antigravity.google.com` 링크 버튼(`Web 열기`)을 제공합니다. `AuthorizedView.disable_all_items()`는 링크 버튼을 제외하므로 응답/타임아웃 후에도 버튼은 활성 상태로 남습니다.

## Windows 설치 및 설정

### 1. 가상환경 생성 및 패키지 설치

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

### 2. 사용자 환경변수 등록

봇 토큰이 설정 파일에 평문으로 남지 않도록 Windows 사용자 환경변수로 등록하고 Antigravity IDE를 재시작합니다.

```powershell
[Environment]::SetEnvironmentVariable("DISCORD_BOT_TOKEN", "여기에_봇_토큰", "User")
[Environment]::SetEnvironmentVariable("DISCORD_CHANNEL_ID", "여기에_비공개_채널_ID", "User")
[Environment]::SetEnvironmentVariable("ALLOWED_USER_ID", "여기에_본인_유저_ID", "User")
# 선택: 기본 120초, 실제 적용 범위 10~540초
[Environment]::SetEnvironmentVariable("APPROVAL_TIMEOUT_SEC", "300", "User")
```

### 3. Antigravity `mcp_config.json`

[mcp_config.example.json](mcp_config.example.json)을 참고해 등록합니다.

```json
{
  "mcpServers": {
    "discord-bridge": {
      "command": "C:\\Users\\dlrms\\PROJECTS\\AntiCord\\.venv\\Scripts\\python.exe",
      "args": [
        "C:\\Users\\dlrms\\PROJECTS\\AntiCord\\discord_mcp_bridge.py"
      ],
      "timeoutSeconds": 600
    }
  }
}
```

### 4. Global Rules 권장 문구

- 긴 작업이나 다단계 작업에서는 `notify_progress`를 동일 `task_id`로 갱신한다.
- 구조 변경, 파일 삭제, 외부 배포 전에는 `request_approval`을 호출한다. 원본 명령어·실행 로그·인증 파일 내용은 보내지 않고 작업 요약과 대상 경로만 전달한다.
- 의사결정 분기점에서는 `ask_user`로 최대 4개의 간결한 선택지를 제시한다.
- Discord 승인을 IDE 자체 승인이나 샌드박스의 대체 수단으로 취급하지 않는다.

## 자동화 테스트 실행 (오프라인 Mock + MCP Stdio)

> **의존성 호환:** `mcp 2.x`(`MCPServer`)와 `mcp 1.x`(`FastMCP`)를 모두 지원합니다. 오프라인 검증 환경: Python 3.12, `mcp 2.3.0`, `discord.py 2.7.1`.

```powershell
.\.venv\Scripts\python.exe -m py_compile discord_mcp_bridge.py tests\test_discord_mcp_bridge.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## 수동 실행 검증 체크리스트 (실제 Discord · Antigravity IDE)

아래 항목은 실제 테스트용 Discord 봇·비공개 테스트 채널 및 Antigravity IDE 세션에서 직접 확인해야 합니다.

- [ ] MCP 서버 정상 시작 및 Antigravity IDE 실제 연결
- [ ] Discord 승인(허용) 및 거부 왕복
- [ ] 객관식 질문 버튼 및 직접 입력 Modal 왕복
- [ ] 모바일 Discord에서 Modal 답변 미리보기 멘션 차단 확인
- [ ] 실제 타임아웃 시 자동 거부(Fail-Closed) 및 `Web 열기` 버튼 활성 유지 확인
- [ ] 승인 대기 중 Antigravity Stop 버튼 취소 및 UI 정리 확인
- [ ] 실제 Gateway 단절·재연결 시 Fail-Closed 및 복구 확인
- [ ] 진행률 메시지 수정 시 `ProgressLinkView` 링크 버튼 유지 여부 확인
- [ ] `completed`/`failed` 후 동일 `task_id` 재호출 시 새 메시지 생성 확인
- [ ] 동시 다중 승인 요청 병렬 처리 확인
- [ ] `APPROVAL_TIMEOUT_SEC` 사용자 환경변수 적용 및 `timeoutSeconds=600` 동작 확인
