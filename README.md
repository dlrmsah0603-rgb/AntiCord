# AntiCord — Antigravity Discord MCP Bridge

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-1.x%20%7C%202.x-111827)
![discord.py](https://img.shields.io/badge/discord.py-2.x-5865F2?logo=discord&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows-0078D6)

---

**Antigravity 모바일 앱이 출시되었습니다. 해당 앱을 사용해주시기 바랍니다.**

---

**Google Antigravity** 에이전트가 작업 중 필요한 **승인 · 질문 · 진행률 알림**을 내 **Discord(모바일/PC)**로 실시간 전달하고 응답을 받아오는 로컬 Python MCP 브리지입니다.

> [!IMPORTANT]
> Discord 승인은 Antigravity IDE의 기본 터미널 승인·샌드박스·안전장치를 대체하거나 우회하지 않습니다.
> 외부 봇이 Antigravity 세션을 직접 시작하거나 외부 작업 큐를 오케스트레이션하지 않으며, 사용자가 직접 시작한 세션이 필요할 때만 Discord로 상호작용을 요청합니다.

---

## 동작 흐름 (How It Works)

별도 서버 배포 없이 **본인 PC에서 Antigravity가 켜져 있을 때만** 자식 프로세스로 함께 동작합니다.

```mermaid
sequenceDiagram
    autonumber
    participant IDE as Antigravity IDE (내 PC)
    participant Bridge as discord_mcp_bridge.py (로컬 MCP 서버)
    participant Discord as Discord API / Gateway
    participant User as 나 (모바일 / PC Discord)

    IDE->>Bridge: Antigravity 실행 시 stdio 자식 프로세스 자동 시작
    Note over Bridge: 초기 상태: 대기 중 (Lazy Connect)

    IDE->>Bridge: MCP 도구 호출 (request_approval / ask_user / notify_progress)
    Bridge->>Discord: 첫 호출 시 봇 로그인 및 Embed + 버튼 전송
    Discord-->>User: 비공개 채널 알림 수신

    User->>Discord: 허용 / 거부 / 선택지 버튼 또는 Modal 답변 입력
    Discord-->>Bridge: Interaction 이벤트 전달 (ALLOWED_USER_ID 검증)
    Bridge->>Discord: 메시지 상태 업데이트 및 버튼 비활성화 (Web 열기 유지)
    Bridge-->>IDE: JSON 결과 반환

    Note over IDE,Bridge: Antigravity 종료 시 로컬 브리지 프로세스도 자동 종료
```

### 프로세스 생명주기
1. **자동 시작:** Antigravity 실행 시 `mcp_config.json` 설정에 따라 `discord_mcp_bridge.py`를 `stdio` 자식 프로세스로 실행합니다.
2. **지연 연결 (Lazy Connect):** Antigravity를 켜둔 것만으로는 Discord에 연결하지 않으며, 에이전트가 처음으로 도구를 호출하는 시점에 Discord Gateway에 로그인합니다.
3. **자동 종료:** Antigravity를 닫으면 브리지 프로세스도 함께 종료됩니다. (상시 백그라운드 서비스 아님)

---

## 제공 MCP 도구

| 도구 | 역할 |
| --- | --- |
| `request_approval` | 작업 요약·대상 범위·위험도를 Discord Embed로 보내고 **허용/거부** 응답을 기다립니다. 타임아웃·연결 단절·오류 시 **Fail-Closed(`approved: false`)**로 처리합니다. |
| `ask_user` | 최대 4개 **객관식 버튼** 및 **직접 입력 Modal**로 사용자의 답변을 Antigravity 세션에 반환합니다. |
| `notify_progress` | 동일 `task_id`의 기존 Discord Embed를 제자리에서 수정해 진행률 바를 갱신합니다 (`in_progress`, `waiting`, `completed`, `failed`). |
| `list_pending_requests` | 대기 중인 승인/질문의 ID prefix, 유형, 요약, 경과 시간, 봇 연결 상태 및 타임아웃 설정값을 조회합니다. |

## Discord로 오는 알림 vs 오지 않는 알림

AntiCord는 **"IDE 보안 팝업 원격 클릭기"**가 아니라, **모바일에서 진행률 · 질문 · 사전 확인을 받는 보조 알림 브리지**입니다.

### 오는 알림 (에이전트가 MCP 도구 호출)
| 상황 | 도구 | 표시 형태 |
| --- | --- | --- |
| 긴 작업 · 다단계 작업 진행/완료/실패 | `notify_progress` | 진행률 바 Embed (동일 `task_id` 수정) |
| 구조 변경 · 파일 삭제 · 외부 배포 · `git push` · 병합 전 | `request_approval` | 허용 / 거부 버튼 (미응답 시 자동 거부) |
| 의사결정 분기점 · 방향 선택 | `ask_user` | 최대 4개 객관식 버튼 + 직접 입력 Modal |

### 오지 않는 알림
- **Antigravity IDE 내장 권한 팝업 (`Allow ...?`)** — 터미널 `BypassSandbox: true` 실행 승인 창, MCP 도구 최초 실행 허용 창 등 IDE 자체 보안 계층은 Discord로 전달되지 않으며 대체할 수 없습니다.
- **단순 질의응답 · 짧은 조회/수정** — Global Rules 기준에 걸리지 않고 별도로 Discord 알림을 요청하지 않은 가벼운 작업.
- **외부에서 먼저 시작한 작업** — Discord에서 메시지를 보내 Antigravity 세션을 새로 여는 구조는 지원하지 않습니다.

> [!TIP]
> `discord-bridge`의 4개 도구(`notify_progress`, `request_approval`, `ask_user`, `list_pending_requests`) 최초 호출 시 뜨는 IDE의 `Allow using this MCP tool?` 팝업에서 **`3. Yes, and always allow`**를 한 번 선택해 두면, 이후에는 해당 팝업 없이 Discord로 바로 전송됩니다.

---

## 보안 · 동시성 · 복구 설계

### 보안 및 위생 처리
- **환경변수 분리:** `DISCORD_BOT_TOKEN`, `DISCORD_CHANNEL_ID`, `ALLOWED_USER_ID`(필수), `APPROVAL_TIMEOUT_SEC`(선택, 기본 120초, 적용 범위 10~540초)를 설정 파일이 아닌 OS 사용자 환경변수로 관리합니다.
- **민감 파일명 차단:** `.env`, `cookies.txt`, `credentials.json`, `id_rsa`, `.pem`, `.key`, `token.json` 패턴이 포함된 텍스트는 전송을 차단합니다.
- **시크릿 마스킹:** `Authorization: Bearer/Basic`, `KEY`/`TOKEN`/`SECRET`/`PASSWORD`/`PASSWD`/`CREDENTIAL`/`AUTH` key-value(JSON 따옴표 보존), 주요 서비스 토큰 프리픽스(`sk-`, `ghp_`, `AIza`, `xoxb-` 등)를 정규식으로 마스킹합니다.
  - 정규식 기반 마스킹은 모든 형식·인코딩을 완벽히 탐지하지 못하므로 민감 원문을 MCP 인자로 전달하지 않는 것이 우선입니다.
- **Discord 위생 처리:** `@everyone`, `@here`, 사용자 멘션 및 Markdown을 이스케이프하며, inline-code 경로는 개행(CR/LF)을 제거하고 `max_len`을 넘지 않도록 자릅니다.
- **사용자 재검증:** 모든 승인·질문·Modal 상호작용에서 `ALLOWED_USER_ID`를 매번 검증합니다.

### 동시성 · 취소 · 장애 복구
- **Fail-Closed & 생명주기 관리:** `bot_start_lock`, 단일 `bot_task`, `bot_connected_event`로 연결 상태를 관리하며, Gateway 단절 시 대기 중인 요청 Future를 즉시 실패 처리(Fail-Closed)합니다.
- **재연결 시 UI 자동 정리:** 단절 중 실패한 메시지 수정 요청은 `pending_ui_updates` 큐(최대 50개)에 보관했다가 `on_ready`/`on_resumed` 직후 자동으로 재시도해 오래된 버튼을 비활성화합니다.
- **취소 전파:** `safe_edit_message`는 별도 백그라운드 Task와 `asyncio.shield`로 UI 업데이트를 보호하며 `allowed_mentions=discord.AllowedMentions.none()`을 적용하고, 호출자의 `CancelledError`는 그대로 전파합니다.
- **진행률 직렬화 및 캐시:** 전역 `progress_cache_lock`으로 채널 조회·메시지 수정/생성·캐시 정리(`MAX_PROGRESS_CACHE = 50`)를 직렬화합니다. 기존 메시지 수정에서 `discord.NotFound`가 발생한 경우에만 새 메시지를 생성하며, `completed`/`failed` 처리 후 캐시에서 제거합니다.
- **Antigravity Web 바로가기:** 모든 Embed에 `https://antigravity.google.com` 링크 버튼(`Web 열기`)을 제공하며, 응답·타임아웃·취소 후 다른 버튼이 비활성화되어도 링크 버튼은 활성 상태를 유지합니다.

---

## 빠른 시작 (Windows)

### 1. Discord 봇 준비
[Discord Developer Portal](https://discord.com/developers/applications)에서 전용 앱/봇을 생성하고 본인만 있는 **비공개 서버/채널**에 초대합니다.

- **OAuth2 Scopes:** `bot`
- **최소 Bot Permissions:** `View Channels`, `Send Messages`, `Embed Links` *(스레드 사용 시 `Send Messages in Threads` 추가)*
- **Privileged Gateway Intents:** 모두 비활성화(기본값) 유지
- Discord 앱 설정 → 고급 → **개발자 모드**를 켜서 **텍스트 채널 ID**(서버 ID 아님)와 **본인 유저 ID**를 복사합니다.

### 2. 가상환경 생성 및 패키지 설치

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

### 3. Windows 사용자 환경변수 등록

봇 토큰이 설정 파일에 평문으로 남지 않도록 사용자 환경변수로 등록합니다.

```powershell
[Environment]::SetEnvironmentVariable("DISCORD_BOT_TOKEN", "여기에_봇_토큰", "User")
[Environment]::SetEnvironmentVariable("DISCORD_CHANNEL_ID", "여기에_비공개_채널_ID", "User")
[Environment]::SetEnvironmentVariable("ALLOWED_USER_ID", "여기에_본인_유저_ID", "User")
# 선택: 기본 120초, 실제 적용 범위 10~540초
[Environment]::SetEnvironmentVariable("APPROVAL_TIMEOUT_SEC", "300", "User")
```

### 4. Antigravity `mcp_config.json` 등록

[mcp_config.example.json](mcp_config.example.json)을 참고해 Antigravity MCP 설정 파일에 등록한 뒤 **Antigravity를 재시작**합니다.

```json
{
  "mcpServers": {
    "discord-bridge": {
      "command": "C:\\path\\to\\AntiCord\\.venv\\Scripts\\python.exe",
      "args": [
        "C:\\path\\to\\AntiCord\\discord_mcp_bridge.py"
      ],
      "timeoutSeconds": 600
    }
  }
}
```

### 5. Global Rules 권장 문구

Antigravity Global Rules에 아래 지침을 추가해 두면 에이전트가 브리지를 일관되게 활용합니다.

- 긴 작업이나 다단계 작업에서는 `notify_progress`를 동일 `task_id`로 갱신한다.
- 구조 변경, 파일 삭제, 외부 배포 전에는 `request_approval`을 호출한다. 원본 명령어·실행 로그·인증 파일 내용은 보내지 않고 작업 요약과 대상 경로만 전달한다.
- 의사결정 분기점에서는 `ask_user`로 최대 4개의 간결한 선택지를 제시한다.
- Discord 승인을 IDE 자체 승인이나 샌드박스의 대체 수단으로 취급하지 않는다.

---

## 테스트 및 검증

### 자동화 테스트 (오프라인 Mock + MCP Stdio)

> **의존성 호환:** `mcp 2.x`(`MCPServer`)와 `mcp 1.x`(`FastMCP`)를 모두 지원합니다.
> **검증 환경:** Python 3.12 · `mcp 2.3.0` · `discord.py 2.7.1` · 26개 테스트 통과.

```powershell
.\.venv\Scripts\python.exe -m py_compile discord_mcp_bridge.py tests\test_discord_mcp_bridge.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### 실환경 수동 검증 체크리스트 (Discord · Antigravity IDE)

<details>
<summary>11 / 11 항목 검증 완료 (클릭하여 펼치기)</summary>

- [x] MCP 서버 정상 시작 및 Antigravity IDE 실제 연결
- [x] Discord 승인(허용) 및 거부 왕복
- [x] 객관식 질문 버튼 및 직접 입력 Modal 왕복
- [x] 모바일 Discord에서 Modal 답변 미리보기 멘션 차단 확인
- [x] 실제 타임아웃 시 자동 거부(Fail-Closed) 및 `Web 열기` 버튼 활성 유지 확인
- [x] 승인 대기 중 Antigravity Stop 버튼 취소 및 UI 정리 확인
- [x] 실제 Gateway 단절·재연결 시 Fail-Closed 및 UI 자동 정리·복구 확인
- [x] 진행률 메시지 수정 시 `ProgressLinkView` 링크 버튼 유지 여부 확인
- [x] `completed`/`failed` 후 동일 `task_id` 재호출 시 새 메시지 생성 확인
- [x] 동시 다중 승인 요청 병렬 처리 확인
- [x] `APPROVAL_TIMEOUT_SEC` 사용자 환경변수 적용 및 `timeoutSeconds=600` 동작 확인

</details>
