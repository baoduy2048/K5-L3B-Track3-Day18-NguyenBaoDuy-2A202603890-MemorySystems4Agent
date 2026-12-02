from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from config import LabConfig, load_config
from memory_store import (
    CompactMemoryManager,
    UserProfileStore,
    compose_offline_answer,
    estimate_tokens,
    extract_profile_updates,
)
from model_provider import build_chat_model


@dataclass
class AgentContext:
    user_id: str
    memory_path: str


class AdvancedAgent:
    """TODO CP3: implement Agent B / Advanced Agent.

    Required memory layers:
    1. within-session memory
    2. persistent `User.md`
    3. compact memory for long threads
    """

    def __init__(self, config: LabConfig | None = None, force_offline: bool = False) -> None:
        self.config = config or load_config()
        self.force_offline = force_offline
        self.profile_store = UserProfileStore(self.config.state_dir / "profiles")
        self.compact_memory = CompactMemoryManager(
            threshold_tokens=self.config.compact_threshold_tokens,
            keep_messages=self.config.compact_keep_messages,
        )
        self.thread_tokens: dict[str, int] = {}
        self.thread_prompt_tokens: dict[str, int] = {}
        # thread_id công khai -> các khoá nội bộ `user::thread` trong compact memory
        self._thread_keys: dict[str, set[str]] = {}

        # (Tuỳ chọn, bonus) bật live mode khi config cho phép, ví dụ:
        # if not force_offline and self.config.live_mode:
        #     self.langchain_agent = self._maybe_build_langchain_agent()
        self.langchain_agent = None

    def reply(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """TODO CP3: route between offline mode and live mode.

        Return contract (dùng chung cho benchmark và chấm tự động):
        - trả về `dict` có ít nhất key `"response"` (str): câu trả lời của agent
        - có thể thêm key khác, ví dụ `"prompt_tokens"`, `"mode"`
        """

        if self.langchain_agent is not None and not self.force_offline:
            raise NotImplementedError("Live mode is a bonus and is not implemented.")
        return self._reply_offline(user_id, thread_id, message)

    def token_usage(self, thread_id: str) -> int:
        return self.thread_tokens.get(thread_id, 0)

    def prompt_token_usage(self, thread_id: str) -> int:
        return self.thread_prompt_tokens.get(thread_id, 0)

    def memory_file_size(self, user_id: str) -> int:
        return self.profile_store.file_size(user_id)

    def compaction_count(self, thread_id: str) -> int:
        return sum(self.compact_memory.compaction_count(key) for key in self._thread_keys.get(thread_id, ()))

    def _thread_key(self, user_id: str, thread_id: str) -> str:
        """Khoá nội bộ tách lịch sử theo cả user lẫn thread, để hai user trùng thread_id không lẫn nhau."""

        key = f"{user_id}::{thread_id}"
        self._thread_keys.setdefault(thread_id, set()).add(key)
        return key

    def _reply_offline(self, user_id: str, thread_id: str, message: str) -> dict[str, Any]:
        """TODO CP3: implement the deterministic advanced path.

        Pseudocode:
        1. Extract stable profile facts from the incoming message.
        2. Persist those facts into `User.md`.
        3. Append the message into compact memory.
        4. Estimate prompt-context load from `User.md` + summary + recent messages.
        5. Generate a response that can answer long-term recall questions.
        6. Append the assistant reply and update token counters.
        """

        key = self._thread_key(user_id, thread_id)
        # 1-2. Fact ổn định -> User.md (bền vững trên đĩa, correction thay dòng cũ).
        updates = extract_profile_updates(message)
        if updates:
            self.profile_store.upsert_facts(user_id, updates)
        # 3. Message hiện tại vào compact memory (có thể kích hoạt compact).
        self.compact_memory.append(key, "user", message)
        # 4. Prompt = profile + summary + recent (đã gồm message hiện tại, đếm đúng một lần).
        prompt_tokens = self._estimate_prompt_context_tokens(user_id, thread_id)
        # 5. Sinh câu trả lời từ hồ sơ bền vững.
        response = self._offline_response(user_id, thread_id, message)
        # 6. Assistant vào lịch sử, cập nhật counter.
        self.compact_memory.append(key, "assistant", response)
        self.thread_tokens[thread_id] = self.thread_tokens.get(thread_id, 0) + estimate_tokens(message) + estimate_tokens(response)
        self.thread_prompt_tokens[thread_id] = self.thread_prompt_tokens.get(thread_id, 0) + prompt_tokens
        return {"response": response, "prompt_tokens": prompt_tokens, "mode": "offline"}

    def _estimate_prompt_context_tokens(self, user_id: str, thread_id: str) -> int:
        """TODO CP3: estimate the context carried into one turn.

        Hint:
        - Include `User.md`
        - Include compact summary text
        - Include recent kept messages
        """

        ctx = self.compact_memory.context(self._thread_key(user_id, thread_id))
        total = estimate_tokens(self.profile_store.read_text(user_id))
        total += estimate_tokens(str(ctx["summary"]))
        total += sum(estimate_tokens(m["content"]) for m in ctx["messages"])  # type: ignore[union-attr]
        return total

    def _offline_response(self, user_id: str, thread_id: str, message: str) -> str:
        """TODO CP3: return a deterministic answer using persisted memory.

        Make sure the advanced agent can answer questions like:
        - "Mình tên gì?"
        - "Hiện tại mình làm nghề gì?"
        - "Nhắc lại style trả lời mình thích"
        - questions in the long stress dataset
        """

        # Nguồn duy nhất là User.md đã lưu (đọc lại từ đĩa), nên vẫn trả lời được sau khi
        # tạo instance mới hoặc ở thread mới. Hồ sơ chỉ giữ giá trị hiện hành -> không nhắc fact cũ.
        facts = self.profile_store.facts(user_id)
        return compose_offline_answer(message, facts)

    def _maybe_build_langchain_agent(self):
        """TUỲ CHỌN (bonus live mode) — bỏ qua được nếu chỉ làm offline.

        Wire a live agent with tools and compact middleware.

        High-level design:
        - `build_chat_model(self.config.model)` for the selected provider
        - `InMemorySaver` for short-term thread state
        - tool to read `User.md`
        - tool to write/edit `User.md`
        - dynamic prompt that injects profile memory
        - summarization middleware for long threads
        """

        raise NotImplementedError
