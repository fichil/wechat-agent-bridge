"""Authenticated endpoints for the global workspace."""

from fastapi import APIRouter, Request
from typing import Literal
from pydantic import BaseModel, SecretStr, Field
from .conversations import ConversationError
from integrations import codex_cli
from .agents.policy import AgentList, PolicyUpdate
from .role_models import JsonRequest
from .voice_models import VoiceServiceUpdate


class AgentUpdate(PolicyUpdate):
    voice: VoiceServiceUpdate | None = None

from .workbench import ActivityPage, ActivityQuery, PauseRequest, PauseView


class PluginRequest(JsonRequest):
    operation: Literal["query", "check", "configure", "install", "remove", "rollback"]
    key: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    avatar: str = Field(default="", max_length=200)


class PluginState(BaseModel):
    installed: str | None
    available: str | None
    configured: bool
    compatible: bool
    billing_hold: bool
    legacy_running: bool
    rollback: bool


class CliState(BaseModel):
    login: str


def register_console(app, failures):
    router = APIRouter(prefix="/api/v1", responses=failures)

    @router.post("/agents/query", response_model=AgentList)
    def agents(body: JsonRequest, request: Request):
        return request.app.state.store.agent_settings()

    @router.post("/agents/update", response_model=AgentList)
    def configure_agents(body: AgentUpdate, request: Request):
        if voice := body.voice:
            return request.app.state.ai.speech.configure_service(
                voice.expected_revision, voice.workspace_id,
                voice.api_key.get_secret_value() if voice.api_key else None, policy=body
            )
        return request.app.state.store.agent_settings(body)

    @router.post("/agents/cli", response_model=CliState)
    def cli_state(body: JsonRequest):
        return dict(login=codex_cli.status())

    @router.post("/workbench/query", response_model=ActivityPage)
    def activity(body: ActivityQuery, request: Request):
        return request.app.state.store.activity(body)

    @router.post("/workbench/pause", response_model=PauseView)
    def pause(body: PauseRequest, request: Request):
        return request.app.state.store.manual_pause(body)

    @router.post("/agents/vidu", response_model=PluginState)
    def plugin(body: PluginRequest):
        from integrations.vidu_manager import manage

        try:
            return manage(body)
        except Exception:
            raise ConversationError(
                "plugin_unavailable", "请核对旧实例、凭据及网络，确认存在通过校验的兼容版本。", 409
            ) from None

    app.include_router(router)
