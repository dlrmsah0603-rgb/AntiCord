import asyncio
import os
import re
import sys
import time
import uuid
from typing import Dict, List, Optional, Set, Tuple

import discord
from discord.ext import commands
try:
    from mcp.server.mcpserver import Context, MCPServer
except ImportError:
    from mcp.server.fastmcp import Context, FastMCP as MCPServer


# 1. Environment & configuration
def _parse_positive_int(env_name: str, default: Optional[int] = None) -> int:
    raw = os.environ.get(env_name, "").strip()
    if not raw and default is not None:
        return default
    try:
        val = int(raw)
    except ValueError:
        val = 0
    if val <= 0:
        print(
            f"[Discord Bridge] Error: {env_name} must be a positive integer.",
            file=sys.stderr,
        )
        sys.exit(1)
    return val


def _clamp_approval_timeout(raw_timeout: int) -> int:
    return max(10, min(raw_timeout, 540))


DISCORD_BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
if not DISCORD_BOT_TOKEN:
    print(
        "[Discord Bridge] Error: DISCORD_BOT_TOKEN is not set.",
        file=sys.stderr,
    )
    sys.exit(1)

DISCORD_CHANNEL_ID = _parse_positive_int("DISCORD_CHANNEL_ID")
ALLOWED_USER_ID = _parse_positive_int("ALLOWED_USER_ID")
_raw_timeout = _parse_positive_int("APPROVAL_TIMEOUT_SEC", default=120)
APPROVAL_TIMEOUT_SEC = _clamp_approval_timeout(_raw_timeout)
ANTIGRAVITY_WEB_URL = "https://antigravity.google.com"


# 2. Secret filtering and Discord sanitization
BLOCKED_FILE_PATTERN = re.compile(
    r"(?i)(\.env\b|cookies\.txt|credentials\.json|id_rsa|\.pem\b|\.key\b|token\.json)"
)

SENSITIVE_RULES: List[Tuple[re.Pattern, str]] = [
    (
        re.compile(
            r"(?i)(\b(?:Authorization\s*[:=]\s*)?(?:Bearer|Basic)\s+)([A-Za-z0-9\-\._~\+\/]+=*)"
        ),
        r"\1***REDACTED***",
    ),
    (
        re.compile(
            r'''(?im)(["']?[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)[A-Z0-9_]*["']?\s*[:=]\s*)(["'])(?:\\.|(?!\2).)*\2'''
        ),
        r"\1\2***REDACTED***\2",
    ),
    (
        re.compile(
            r'''(?im)\b([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)[A-Z0-9_]*\s*[:=]\s*)(?!(?:Bearer|Basic)\s+\*{3}REDACTED\*{3})([^\s'"`,}]+)'''
        ),
        r"\1***REDACTED***",
    ),
    (
        re.compile(
            r"\b(sk-[A-Za-z0-9\-_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{35}|xox[baprs]-[0-9A-Za-z\-]{10,}|[MN][A-Za-z\d]{23}\.[\w-]{6}\.[\w-]{27})\b"
        ),
        "***REDACTED***",
    ),
]


def mask_sensitive_text(text: str) -> str:
    if not text:
        return ""
    if BLOCKED_FILE_PATTERN.search(text):
        return "[보안 정책에 의해 민감 파일 관련 세부 내용이 차단되었습니다]"
    masked = text
    for pattern, replacement in SENSITIVE_RULES:
        masked = pattern.sub(replacement, masked)
    return masked


def sanitize_for_discord(
    text: str,
    max_len: int = 600,
    inline_code: bool = False,
) -> str:
    masked = mask_sensitive_text(text)
    if not masked:
        return ""
    masked = discord.utils.escape_mentions(masked)
    masked = re.sub(r"<@([!&]?\d+)>", "<@\u200b\\1>", masked)
    masked = masked.replace("```", "'''")
    if inline_code:
        masked = masked.replace("`", "'").replace("\r", " ").replace("\n", " ").strip()
    else:
        masked = discord.utils.escape_markdown(masked)
    if len(masked) > max_len:
        if inline_code:
            return (
                masked[: max(0, max_len - 3)] + "..."
                if max_len >= 3
                else masked[:max_len]
            )
        return masked[:max_len] + "\n... (길이 제한으로 생략됨)"
    return masked


def sanitize_option_label(raw_option: object) -> str:
    if not isinstance(raw_option, str):
        return ""
    return sanitize_for_discord(raw_option, max_len=80, inline_code=True)


def _render_progress_bar(percent: int, width: int = 10) -> str:
    clamped = max(0, min(100, percent))
    filled = round((clamped / 100) * width)
    return f"{'█' * filled}{'░' * (width - filled)} {clamped}%"


# 3. Global state and bot lifecycle
pending_requests: Dict[str, asyncio.Future] = {}
pending_meta: Dict[str, dict] = {}
background_tasks: Set[asyncio.Task] = set()

MAX_PROGRESS_CACHE = 50
progress_messages: Dict[str, discord.Message] = {}
progress_cache_lock = asyncio.Lock()

MAX_PENDING_UI_UPDATES = 50
pending_ui_updates: Dict[int, tuple[discord.Message, str, discord.ui.View]] = {}

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)
bot_start_lock = asyncio.Lock()
bot_task: Optional[asyncio.Task] = None
bot_connected_event = asyncio.Event()


def _fail_all_pending(reason: str) -> None:
    for _, future in list(pending_requests.items()):
        if not future.done():
            future.set_exception(RuntimeError(reason))
    pending_requests.clear()
    pending_meta.clear()


def _schedule_ui_update_flush() -> None:
    if not pending_ui_updates:
        return
    flush_task = asyncio.create_task(_flush_pending_ui_updates())
    background_tasks.add(flush_task)
    flush_task.add_done_callback(background_tasks.discard)


@bot.event
async def on_ready():
    print(f"[Discord Bridge] Connected as {bot.user}", file=sys.stderr)
    bot_connected_event.set()
    _schedule_ui_update_flush()


@bot.event
async def on_resumed():
    print("[Discord Bridge] Gateway session resumed.", file=sys.stderr)
    bot_connected_event.set()
    _schedule_ui_update_flush()


@bot.event
async def on_disconnect():
    print(
        "[Discord Bridge] Disconnected from Discord Gateway. Failing all pending requests.",
        file=sys.stderr,
    )
    bot_connected_event.clear()
    _fail_all_pending("Discord Gateway disconnected (Fail-Closed)")


def _on_bot_task_done(task: asyncio.Task) -> None:
    global bot_task
    exc = None
    if not task.cancelled():
        exc = task.exception()
    if bot_task is not task:
        print(
            f"[Discord Bridge] Ignored late callback from stale bot task (exc={exc}).",
            file=sys.stderr,
        )
        return
    bot_connected_event.clear()
    bot_task = None
    msg = (
        f"Discord 봇 백그라운드 작업이 종료되었습니다: {exc}"
        if exc
        else "Discord 봇 백그라운드 작업이 종료되었습니다."
    )
    print(f"[Discord Bridge] {msg}", file=sys.stderr)
    _fail_all_pending(msg)


async def ensure_bot_ready() -> None:
    global bot_task
    if bot.is_closed():
        raise RuntimeError(
            "Discord 봇 클라이언트가 영구 종료(closed) 상태입니다. MCP 서버 재시작이 필요합니다."
        )
    async with bot_start_lock:
        if bot_task is None or bot_task.done():
            bot_connected_event.clear()
            new_task = asyncio.create_task(bot.start(DISCORD_BOT_TOKEN))
            new_task.add_done_callback(_on_bot_task_done)
            bot_task = new_task
        current_task = bot_task
    if bot_connected_event.is_set() and not current_task.done():
        return
    wait_ready = asyncio.create_task(bot_connected_event.wait())
    try:
        done, _ = await asyncio.wait(
            [wait_ready, current_task],
            timeout=15.0,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        if not wait_ready.done():
            wait_ready.cancel()
    if current_task in done:
        exc = (
            current_task.exception()
            if not current_task.cancelled()
            else RuntimeError("Bot task cancelled")
        )
        raise RuntimeError(f"Discord 봇 시작 실패: {exc}")
    if not bot_connected_event.is_set():
        raise RuntimeError("Discord 게이트웨이 연결 시간 초과 (15초)")


def _enqueue_ui_update(
    msg: discord.Message,
    content: str,
    view: discord.ui.View,
) -> None:
    key = getattr(msg, "id", None) or id(msg)
    pending_ui_updates[key] = (msg, content, view)
    while len(pending_ui_updates) > MAX_PENDING_UI_UPDATES:
        oldest_key = next(iter(pending_ui_updates))
        pending_ui_updates.pop(oldest_key, None)


async def _flush_pending_ui_updates() -> None:
    for key, (msg, content, view) in list(pending_ui_updates.items()):
        try:
            await asyncio.wait_for(
                msg.edit(
                    content=content,
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                ),
                timeout=5.0,
            )
            pending_ui_updates.pop(key, None)
        except (discord.NotFound, discord.Forbidden) as e:
            pending_ui_updates.pop(key, None)
            print(
                f"[Discord Bridge] Info: 대기 중 UI 업데이트 폐기 ({e})",
                file=sys.stderr,
            )
        except Exception as e:
            print(
                f"[Discord Bridge] Warning: 대기 중 UI 업데이트 재시도 실패 ({e})",
                file=sys.stderr,
            )


async def safe_edit_message(
    msg: Optional[discord.Message],
    content: str,
    view: discord.ui.View,
) -> None:
    if msg is None:
        return
    view.disable_all_items()

    async def _do_edit() -> None:
        try:
            await asyncio.wait_for(
                msg.edit(
                    content=content,
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                ),
                timeout=5.0,
            )
        except (discord.NotFound, discord.Forbidden) as e:
            print(
                f"[Discord Bridge] Warning: 메시지 상태 업데이트 실패 ({e})",
                file=sys.stderr,
            )
        except Exception as e:
            _enqueue_ui_update(msg, content, view)
            print(
                f"[Discord Bridge] Warning: 메시지 상태 업데이트 실패, 재연결 시 재시도 ({e})",
                file=sys.stderr,
            )

    edit_task = asyncio.create_task(_do_edit())
    background_tasks.add(edit_task)
    edit_task.add_done_callback(background_tasks.discard)
    await asyncio.shield(edit_task)


def _cleanup_request(
    req_id: str,
    future: asyncio.Future,
    view: discord.ui.View,
) -> None:
    pending_requests.pop(req_id, None)
    pending_meta.pop(req_id, None)
    if not future.done():
        future.cancel()
    elif not future.cancelled():
        future.exception()
    view.stop()


# 4. Discord UI and Antigravity Web shortcut
def _create_web_link_button(row: Optional[int] = None) -> discord.ui.Button:
    return discord.ui.Button(
        label="Web 열기",
        style=discord.ButtonStyle.link,
        url=ANTIGRAVITY_WEB_URL,
        row=row,
    )


class AuthorizedView(discord.ui.View):
    def __init__(self, req_id: str, timeout: Optional[float] = None):
        super().__init__(
            timeout=APPROVAL_TIMEOUT_SEC if timeout is None else timeout
        )
        self.req_id = req_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != ALLOWED_USER_ID:
            await interaction.response.send_message(
                "⛔ 권한이 없는 사용자입니다.",
                ephemeral=True,
            )
            return False
        return True

    def disable_all_items(self) -> None:
        for item in self.children:
            if getattr(item, "style", None) != discord.ButtonStyle.link:
                item.disabled = True


class ApprovalView(AuthorizedView):
    def __init__(self, req_id: str, timeout: Optional[float] = None):
        super().__init__(req_id=req_id, timeout=timeout)
        self.add_item(_create_web_link_button(row=1))

    @discord.ui.button(
        label="허용 (Approve)",
        style=discord.ButtonStyle.success,
        row=0,
    )
    async def approve_btn(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await interaction.response.defer()
        self.disable_all_items()
        future = pending_requests.pop(self.req_id, None)
        pending_meta.pop(self.req_id, None)
        if future and not future.done() and bot_connected_event.is_set():
            future.set_result({"approved": True, "reason": "User approved via Discord"})
            await safe_edit_message(interaction.message, "✅ **승인 완료됨**", self)
        else:
            await safe_edit_message(
                interaction.message,
                "⚠️ 이미 만료되었거나 연결이 끊긴 요청입니다.",
                self,
            )

    @discord.ui.button(
        label="거부 (Reject)",
        style=discord.ButtonStyle.danger,
        row=0,
    )
    async def reject_btn(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        await interaction.response.defer()
        self.disable_all_items()
        future = pending_requests.pop(self.req_id, None)
        pending_meta.pop(self.req_id, None)
        if future and not future.done() and bot_connected_event.is_set():
            future.set_result({"approved": False, "reason": "User rejected via Discord"})
            await safe_edit_message(interaction.message, "❌ **거부 완료됨**", self)
        else:
            await safe_edit_message(
                interaction.message,
                "⚠️ 이미 만료되었거나 연결이 끊긴 요청입니다.",
                self,
            )


class CustomAnswerModal(discord.ui.Modal, title="직접 답변 입력"):
    answer_input = discord.ui.TextInput(
        label="에이전트에게 전달할 답변",
        style=discord.TextStyle.paragraph,
        placeholder="지시사항이나 답변을 입력하세요...",
        required=True,
        max_length=800,
    )

    def __init__(
        self,
        req_id: str,
        parent_view: "QuestionView",
        original_msg: Optional[discord.Message],
    ):
        super().__init__()
        self.req_id = req_id
        self.parent_view = parent_view
        self.original_msg = original_msg

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.user.id != ALLOWED_USER_ID:
            await interaction.response.send_message(
                "⛔ 권한이 없는 사용자입니다.",
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        self.parent_view.disable_all_items()
        future = pending_requests.pop(self.req_id, None)
        pending_meta.pop(self.req_id, None)
        agent_answer = mask_sensitive_text(self.answer_input.value)[:800].strip()
        preview_answer = sanitize_for_discord(
            self.answer_input.value,
            max_len=80,
            inline_code=True,
        )
        if future and not future.done() and bot_connected_event.is_set():
            future.set_result({"answered": True, "answer": agent_answer})
            await safe_edit_message(
                self.original_msg,
                f"💬 **직접 답변 완료:** `{preview_answer}`",
                self.parent_view,
            )
        else:
            await safe_edit_message(
                self.original_msg,
                "⚠️ 이미 만료되었거나 연결이 끊긴 질문입니다.",
                self.parent_view,
            )


class OptionButton(discord.ui.Button):
    def __init__(self, req_id: str, sanitized_label: str):
        super().__init__(
            label=sanitized_label,
            style=discord.ButtonStyle.primary,
            row=0,
        )
        self.req_id = req_id
        self.option_value = sanitized_label

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        view: QuestionView = self.view
        view.disable_all_items()
        future = pending_requests.pop(self.req_id, None)
        pending_meta.pop(self.req_id, None)
        if future and not future.done() and bot_connected_event.is_set():
            future.set_result({"answered": True, "answer": self.option_value})
            await safe_edit_message(
                interaction.message,
                f"☑️ **선택 완료:** `{self.option_value}`",
                view,
            )
        else:
            await safe_edit_message(
                interaction.message,
                "⚠️ 이미 만료되었거나 연결이 끊긴 질문입니다.",
                view,
            )


class QuestionView(AuthorizedView):
    def __init__(
        self,
        req_id: str,
        sanitized_options: List[str],
        timeout: Optional[float] = None,
    ):
        super().__init__(req_id=req_id, timeout=timeout)
        self.original_msg: Optional[discord.Message] = None
        for opt in sanitized_options[:4]:
            self.add_item(OptionButton(req_id, opt))
        self.add_item(_create_web_link_button(row=1))

    @discord.ui.button(
        label="직접 입력...",
        style=discord.ButtonStyle.secondary,
        row=1,
    )
    async def custom_input_btn(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        if self.req_id not in pending_requests or not bot_connected_event.is_set():
            await interaction.response.send_message(
                "⚠️ 이미 만료되었거나 연결이 끊긴 질문입니다.",
                ephemeral=True,
            )
            return
        if not self.original_msg:
            self.original_msg = interaction.message
        modal = CustomAnswerModal(self.req_id, self, self.original_msg)
        await interaction.response.send_modal(modal)


class ProgressLinkView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(_create_web_link_button(row=0))


# 5. MCP tools
mcp = MCPServer("antigravity-discord-bridge")


@mcp.tool()
async def request_approval(
    task_summary: str,
    target_scope: str,
    risk_level: str = "MEDIUM",
    project_name: str = "",
    ctx: Optional[Context] = None,
) -> dict:
    await ensure_bot_ready()
    channel = bot.get_channel(DISCORD_CHANNEL_ID) or await bot.fetch_channel(
        DISCORD_CHANNEL_ID
    )
    req_id = str(uuid.uuid4())
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    view = ApprovalView(req_id=req_id)
    msg: Optional[discord.Message] = None
    safe_summary = sanitize_for_discord(task_summary, max_len=400, inline_code=False)
    safe_project = sanitize_for_discord(project_name, max_len=60, inline_code=True)
    embed_title = (
        f"🛡️ [{safe_project}] 작업 승인 요청"
        if safe_project
        else "🛡️ Antigravity 작업 승인 요청"
    )
    embed = discord.Embed(
        title=embed_title,
        description=safe_summary,
        color=(
            discord.Color.orange()
            if risk_level.upper() == "HIGH"
            else discord.Color.blue()
        ),
    )
    embed.add_field(
        name="대상 범위",
        value=f"`{sanitize_for_discord(target_scope, max_len=150, inline_code=True)}`",
        inline=False,
    )
    embed.add_field(
        name="위험도",
        value=sanitize_for_discord(risk_level.upper(), max_len=20, inline_code=True),
        inline=True,
    )
    embed.set_footer(
        text=f"ID: {req_id[:8]} • {APPROVAL_TIMEOUT_SEC}초 내 미응답 시 자동 거부"
    )
    pending_requests[req_id] = future
    pending_meta[req_id] = {
        "type": "approval",
        "project": safe_project,
        "summary": safe_summary[:80],
        "created_at": time.monotonic(),
    }
    try:
        msg = await channel.send(
            content=f"<@{ALLOWED_USER_ID}>",
            embed=embed,
            view=view,
            allowed_mentions=discord.AllowedMentions(
                users=True, everyone=False, roles=False
            ),
        )
        return await asyncio.wait_for(future, timeout=APPROVAL_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        await safe_edit_message(
            msg,
            "⏰ **시간 초과로 자동 거부됨 (Fail-Closed)**",
            view,
        )
        return {"approved": False, "reason": "Timeout (Fail-Closed)"}
    except asyncio.CancelledError:
        await safe_edit_message(
            msg,
            "🛑 **Antigravity 세션에 의해 요청이 취소됨**",
            view,
        )
        raise
    except Exception as e:
        await safe_edit_message(
            msg,
            "⚠️ **통신 오류로 자동 거부됨 (Fail-Closed)**",
            view,
        )
        return {"approved": False, "reason": f"Bridge error (Fail-Closed): {e}"}
    finally:
        _cleanup_request(req_id, future, view)


@mcp.tool()
async def ask_user(
    question: str,
    options: list[str],
    context_summary: str = "",
    project_name: str = "",
) -> dict:
    await ensure_bot_ready()
    channel = bot.get_channel(DISCORD_CHANNEL_ID) or await bot.fetch_channel(
        DISCORD_CHANNEL_ID
    )
    raw_options = options[:20] if isinstance(options, list) else []
    sanitized_options = [
        cleaned for opt in raw_options if (cleaned := sanitize_option_label(opt))
    ]
    req_id = str(uuid.uuid4())
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    view = QuestionView(req_id=req_id, sanitized_options=sanitized_options)
    msg: Optional[discord.Message] = None
    safe_question = sanitize_for_discord(question, max_len=400, inline_code=False)
    safe_project = sanitize_for_discord(project_name, max_len=60, inline_code=True)
    embed_title = (
        f"❓ [{safe_project}] 에이전트 질문"
        if safe_project
        else "❓ Antigravity 에이전트 질문"
    )
    embed = discord.Embed(
        title=embed_title,
        description=safe_question,
        color=discord.Color.purple(),
    )
    if context_summary:
        embed.add_field(
            name="배경 요약",
            value=sanitize_for_discord(
                context_summary, max_len=250, inline_code=False
            ),
            inline=False,
        )
    embed.set_footer(text=f"ID: {req_id[:8]} • {APPROVAL_TIMEOUT_SEC}초 내 미응답 시 취소")
    pending_requests[req_id] = future
    pending_meta[req_id] = {
        "type": "question",
        "project": safe_project,
        "summary": safe_question[:80],
        "created_at": time.monotonic(),
    }
    try:
        msg = await channel.send(
            content=f"<@{ALLOWED_USER_ID}>",
            embed=embed,
            view=view,
            allowed_mentions=discord.AllowedMentions(
                users=True, everyone=False, roles=False
            ),
        )
        view.original_msg = msg
        return await asyncio.wait_for(future, timeout=APPROVAL_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        await safe_edit_message(msg, "⏰ **응답 시간 초과로 취소됨**", view)
        return {"answered": False, "reason": "Timeout"}
    except asyncio.CancelledError:
        await safe_edit_message(
            msg,
            "🛑 **Antigravity 세션에 의해 질문이 취소됨**",
            view,
        )
        raise
    except Exception as e:
        await safe_edit_message(msg, "⚠️ **통신 오류로 질문이 취소됨**", view)
        return {"answered": False, "reason": f"Bridge error: {e}"}
    finally:
        _cleanup_request(req_id, future, view)


@mcp.tool()
async def notify_progress(
    task_id: str,
    title: str,
    status: str = "in_progress",
    progress_percent: int = 0,
    detail: str = "",
    mention_user: bool = False,
    project_name: str = "",
) -> dict:
    safe_task_id = (
        sanitize_for_discord(task_id, max_len=40, inline_code=True) or "default-task"
    )
    safe_project = sanitize_for_discord(project_name, max_len=60, inline_code=True)
    safe_title = sanitize_for_discord(title, max_len=120, inline_code=True)
    norm_status = status.strip().lower()
    status_styles = {
        "in_progress": ("🔄 작업 중", discord.Color.blue()),
        "waiting": ("⏳ 대기 중", discord.Color.orange()),
        "completed": ("✅ 완료", discord.Color.green()),
        "failed": ("❌ 실패", discord.Color.red()),
    }
    status_label, color = status_styles.get(
        norm_status, ("📌 상태", discord.Color.light_grey())
    )
    embed_title = (
        f"{status_label} • [{safe_project}] {safe_title}"
        if safe_project
        else f"{status_label} • {safe_title}"
    )
    embed = discord.Embed(
        title=embed_title,
        description=(
            sanitize_for_discord(detail, max_len=400, inline_code=False)
            if detail
            else None
        ),
        color=color,
    )
    embed.add_field(
        name="진행률",
        value=f"`{_render_progress_bar(progress_percent)}`",
        inline=False,
    )
    embed.set_footer(text=f"Task ID: {safe_task_id}")

    async with progress_cache_lock:
        await ensure_bot_ready()
        channel = bot.get_channel(DISCORD_CHANNEL_ID) or await bot.fetch_channel(
            DISCORD_CHANNEL_ID
        )
        existing_msg = progress_messages.get(safe_task_id)
        updated = False
        if existing_msg is not None:
            try:
                await asyncio.wait_for(existing_msg.edit(embed=embed), timeout=5.0)
                updated = True
            except discord.NotFound:
                progress_messages.pop(safe_task_id, None)
            except Exception as e:
                print(
                    f"[Discord Bridge] Warning: 진행률 메시지 수정 실패 ({e})",
                    file=sys.stderr,
                )
                return {
                    "notified": False,
                    "task_id": safe_task_id,
                    "updated_existing": False,
                    "reason": f"Failed to edit progress message: {e}",
                }
        if not updated:
            content = (
                f"<@{ALLOWED_USER_ID}>"
                if (mention_user or norm_status in ("completed", "failed"))
                else None
            )
            new_msg = await channel.send(
                content=content,
                embed=embed,
                view=ProgressLinkView(),
                allowed_mentions=discord.AllowedMentions(
                    users=True, everyone=False, roles=False
                ),
            )
            progress_messages[safe_task_id] = new_msg
            while len(progress_messages) > MAX_PROGRESS_CACHE:
                oldest_key = next(iter(progress_messages))
                progress_messages.pop(oldest_key, None)
        if norm_status in ("completed", "failed"):
            progress_messages.pop(safe_task_id, None)
        return {
            "notified": True,
            "task_id": safe_task_id,
            "updated_existing": updated,
        }


@mcp.tool()
async def list_pending_requests() -> dict:
    now = time.monotonic()
    items = []
    for req_id, meta in list(pending_meta.items()):
        items.append(
            {
                "req_id_prefix": req_id[:8],
                "type": meta["type"],
                "project": meta.get("project", ""),
                "summary": meta["summary"],
                "elapsed_sec": round(now - meta["created_at"], 1),
            }
        )
    return {
        "bot_connected": bot_connected_event.is_set(),
        "timeout_sec": APPROVAL_TIMEOUT_SEC,
        "pending_count": len(items),
        "pending": items,
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")
