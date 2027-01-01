"""Global capability policy. Only the database owner mutates the active revision."""

import json
from typing import Literal
from pydantic import BaseModel, Field, SecretStr
from ..role_models import JsonRequest
from ..role_storage import conflict
from ..conversations import ConversationError
from .. import secret_protection

Capability = Literal["text", "image", "video", "asr", "tts"]
DEFAULTS = {"text": "codex-cli", "image": "vidu", "video": "vidu", "asr": "bailian", "tts": "bailian"}
BUILTIN = {
    "codex-cli": ("Codex CLI", ["text"]),
    "vidu": ("Vidu", ["image", "video"]),
    "bailian": ("阿里云百炼", ["asr", "tts"]),
}
POLICY = "agents:policy:v1"


class Selection(JsonRequest):
    enabled: bool
    capabilities: list[Capability] = Field(max_length=5)


class PolicyUpdate(JsonRequest):
    expected_revision: int = Field(ge=0)
    agents: dict[str, Selection]
    routes: dict[Capability, list[str]]
    asr_workspace: str = Field(default="", pattern=r"^[a-zA-Z0-9-]{0,80}$")
    asr_key: SecretStr | None = Field(default=None, min_length=1, max_length=4096)


class AgentList(BaseModel):
    revision: int
    agents: dict[str, Selection]
    names: dict[str, str]
    supported: dict[str, list[Capability]]
    routes: dict[Capability, list[str]]
    asr_workspace: str
    asr_configured: bool


def cli_profile():
    # Virtual profile. Never write a fake API key or an HTTP endpoint into the archive.
    return dict(
        profile_id="codex-cli",
        provider="codex_cli",
        protocol="codex_cli",
        name="Codex CLI",
        model="codex",
        base_url="",
        revision=1,
        key_readable=True,
        verification=dict(status="passed", vision="unsupported", output_mode="schema"),
    )


class AgentPolicy:
    def _init_agents(self):
        with self.db:
            self.db.execute(
                "UPDATE conversation_preferences SET api_profile_id=NULL,revision=revision+1 WHERE api_profile_id IS NOT NULL"
            )
            self.db.execute(
                "UPDATE ai_defaults SET api_profile_id=NULL,revision=revision+1 WHERE api_profile_id IS NOT NULL"
            )
            self.db.execute("""CREATE TABLE IF NOT EXISTS agent_media (
                message_id TEXT REFERENCES messages(message_id) ON DELETE CASCADE,
                capability TEXT, fingerprint TEXT, result TEXT, PRIMARY KEY(message_id,capability))""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS agent_pauses (
                account_id TEXT, conversation_id TEXT REFERENCES conversations(conversation_id) ON DELETE CASCADE,
                cutoff INTEGER, PRIMARY KEY(account_id,conversation_id))""")

    def _policy(self):
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (POLICY,)).fetchone()
        return (
            json.loads(row[0])
            if row
            else dict(revision=0, agents={}, routes={k: [v] for k, v in DEFAULTS.items()})
        )

    def _ordered(self, capability, policy=None):
        policy = policy or self._policy()

        def active(pid):
            choice = policy["agents"].get(pid)
            if choice is None:
                return pid in BUILTIN and capability in BUILTIN[pid][1]
            return choice["enabled"] and capability in choice["capabilities"]

        return [pid for pid in policy["routes"].get(capability, []) if active(pid)]

    def _catalog(self):
        choices = dict(BUILTIN)
        for pid, name, protocol in self.db.execute(
            "SELECT profile_id,name,protocol FROM api_profiles ORDER BY created_at"
        ):
            choices[pid] = (
                name,
                ["text", "image", "video", "tts"] + (["asr"] if protocol.startswith("openai_") else []),
            )
        policy = self._policy()
        configured = self.db.execute("SELECT 1 FROM metadata WHERE key='agents:asr'").fetchone()
        return dict(
            revision=policy["revision"],
            routes=policy["routes"],
            asr_workspace=policy.get("asr_workspace", ""),
            asr_configured=bool(configured),
            names={k: v[0] for k, v in choices.items()},
            supported={k: v[1] for k, v in choices.items()},
            agents={
                k: policy["agents"].get(
                    k, dict(enabled=k in BUILTIN, capabilities=v[1] if k in BUILTIN else ["text"])
                )
                for k, v in choices.items()
            },
        )

    def _write_policy(self, policy):
        policy["revision"] += 1
        self.db.execute("INSERT OR REPLACE INTO metadata VALUES(?,?)", (POLICY, json.dumps(policy)))
        self.db.execute("UPDATE ai_defaults SET revision=revision+1 WHERE singleton=1")

    def _apply_policy(self, body, new_id=None):
        """Validate against the post-edit catalog inside the caller's write transaction."""
        if new_id:
            if "$new" not in body.agents or new_id in body.agents:
                conflict()
            entries = dict(body.agents)
            entries[new_id] = entries.pop("$new")
            routes = {k: [new_id if pid == "$new" else pid for pid in ids]
                      for k, ids in body.routes.items()}
            body = body.model_copy(update=dict(agents=entries, routes=routes))
        catalog = self._catalog()
        if (
            body.expected_revision != catalog["revision"]
            or body.agents.keys() != catalog["agents"].keys()
        ):
            conflict()

        def invalid():
            raise ConversationError(
                "invalid_agent_route", "请核对服务能力、首选与备用顺序，避免重复或不支持的服务。", 422
            )

        if body.routes.keys() != DEFAULTS.keys():
            invalid()
        for pid, selection in body.agents.items():
            caps = selection.capabilities
            if (
                len(set(caps)) != len(caps)
                or set(caps) - set(catalog["supported"][pid])
                or (selection.enabled and not caps)
            ):
                invalid()
        for cap, ids in body.routes.items():
            if len(set(ids)) != len(ids) or any(
                pid not in body.agents or cap not in body.agents[pid].capabilities for pid in ids
            ):
                invalid()
        policy = dict(
            asr_workspace=body.asr_workspace,
            revision=body.expected_revision,
            routes=body.routes,
            agents=body.model_dump()["agents"],
        )
        if body.asr_key:
            secret = body.asr_key.get_secret_value().strip()
            if not secret:
                invalid()
            protected = secret_protection.protect(secret)
            self.db.execute("INSERT OR REPLACE INTO metadata VALUES('agents:asr',?)", (protected,))
        self._write_policy(policy)

    def agent_settings(self, body=None, voice=None):
        def owner():
            if body is None:
                return self._catalog()
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                if voice:
                    self._write_voice_service(*voice)
                self._apply_policy(body)
            self._notify_settings()
            return self._catalog()

        return self.call(owner)

    def _notify_settings(self):
        # A failed event listener cannot undo a committed configuration.
        try:
            self._ai_notify()
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Agent settings committed, refresh failed")

    def _revision_of(self, pid):
        if pid == "codex-cli":
            return 1
        row = self.db.execute("SELECT revision FROM api_profiles WHERE profile_id=?", (pid,)).fetchone()
        return row[0] if row else None

    def _credential(self, pid):
        if pid == "codex-cli":
            return b""
        row = self.db.execute("SELECT secret FROM api_profiles WHERE profile_id=?", (pid,)).fetchone()
        if not row:
            raise ConversationError("api_profile_unavailable", "服务配置已失效。", 409)
        return bytes(row[0])

    def media_sources(self, cap):
        def read():
            result = []
            for pid in self._ordered(cap):
                if pid == "vidu":
                    result.append((pid, None, None))
                elif pid == "bailian":
                    row = self.db.execute("SELECT value FROM metadata WHERE key='agents:asr'").fetchone()
                    if row:
                        result.append((pid, dict(workspace=self._policy().get("asr_workspace", "")), row[0]))
                elif self._revision_of(pid):
                    p = self._profile(pid)
                    if p["key_readable"] and (cap == "asr" or p["verification"].get("vision") == "supported"):
                        result.append((pid, p, self._credential(pid)))
            return result

        return self.call(read)
