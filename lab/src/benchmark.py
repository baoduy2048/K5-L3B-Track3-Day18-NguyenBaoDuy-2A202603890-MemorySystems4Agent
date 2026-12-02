from __future__ import annotations

import json
import re
import tempfile
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from tabulate import tabulate

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config


@dataclass
class BenchmarkRow:
    agent_name: str
    agent_tokens_only: int
    prompt_tokens_processed: int
    recall_score: float
    response_quality: float
    memory_growth_bytes: int
    compactions: int


def load_conversations(path: Path) -> list[dict[str, Any]]:
    """Đọc dataset (list conversation: id, user_id, turns, recall_questions)."""

    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("conversations", [])
    if not isinstance(data, list):
        raise ValueError(f"Unexpected dataset format in {path}")
    return data


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text or "").casefold()


def recall_points(answer: str, expected: list[str]) -> float:
    """Đủ mọi chuỗi kỳ vọng = 1, có một phần = 0.5, không có (hoặc expected rỗng) = 0.

    So khớp chuỗi con sau khi chuẩn hoá NFC + casefold.
    """

    if not expected:
        return 0
    normalized = _norm(answer)
    hits = sum(1 for item in expected if _norm(item) in normalized)
    if hits == len(expected):
        return 1
    return 0.5 if hits else 0


def heuristic_quality(answer: str, expected: list[str]) -> float:
    """Heuristic chất lượng 0–5 (KHÔNG phải đánh giá ngữ nghĩa của model thật):

    - 0 nếu câu trả lời rỗng.
    - Đúng nội dung:  3 × recall_points(answer, expected)       (0 / 1.5 / 3)
    - Ngắn gọn:      +1 nếu câu trả lời có 1–60 từ               (người dùng dataset muốn trả lời gọn)
    - Không né:      +1 nếu không chứa dấu hiệu "không biết / chưa có thông tin"
    """

    if not (answer or "").strip():
        return 0.0
    score = 3 * recall_points(answer, expected)
    if 1 <= len(answer.split()) <= 60:
        score += 1
    if not re.search(r"chưa có thông tin|không biết|không nhớ", _norm(answer)):
        score += 1
    return float(min(max(score, 0), 5))


def run_agent_benchmark(agent_name: str, agent, conversations: list[dict[str, Any]], config) -> BenchmarkRow:
    """TODO CP4: evaluate one agent over many conversations.

    Pseudocode:
    1. For each conversation: feed its turns, then immediately ask its recall questions.
    2. Track `agent tokens only`.
    3. Track `prompt tokens processed`.
    4. Give EVERY recall question its own fresh thread. Include those turns in token totals.
    5. Compute average recall and quality.
    6. Record memory file growth and compaction count.
    """

    users = sorted({conv["user_id"] for conv in conversations})
    size_before = {user: agent.memory_file_size(user) for user in users}
    threads: list[str] = []
    recall_scores: list[float] = []
    quality_scores: list[float] = []

    for index, conv in enumerate(conversations):
        conv_id = f"{index:02d}-{conv.get('id', 'conv')}"
        user_id = conv["user_id"]
        # 1. Training thread riêng cho conversation này.
        train_thread = f"{conv_id}::train"
        threads.append(train_thread)
        for turn in conv["turns"]:
            agent.reply(user_id, train_thread, turn)
        # 2. Recall NGAY sau conversation; mỗi câu một thread mới chưa có message.
        for q_index, item in enumerate(conv.get("recall_questions", [])):
            recall_thread = f"{conv_id}::recall-{q_index}"
            threads.append(recall_thread)
            answer = agent.reply(user_id, recall_thread, item["question"])["response"]
            expected = list(item.get("expected_contains", []))  # chỉ dùng để chấm, không đưa vào agent
            recall_scores.append(recall_points(answer, expected))
            quality_scores.append(heuristic_quality(answer, expected))

    # 3. Cộng counter của toàn bộ training + recall threads; growth cho mọi user trong suite.
    return BenchmarkRow(
        agent_name=agent_name,
        agent_tokens_only=sum(agent.token_usage(t) for t in threads),
        prompt_tokens_processed=sum(agent.prompt_token_usage(t) for t in threads),
        recall_score=round(sum(recall_scores) / len(recall_scores), 3) if recall_scores else 0.0,
        response_quality=round(sum(quality_scores) / len(quality_scores), 3) if quality_scores else 0.0,
        memory_growth_bytes=sum(agent.memory_file_size(u) - size_before[u] for u in users),
        compactions=sum(agent.compaction_count(t) for t in threads),
    )


def format_rows(rows: list[BenchmarkRow]) -> str:
    """Bảng markdown với đủ 6 chỉ số."""

    headers = [
        "Agent",
        "Agent tokens only",
        "Prompt tokens processed",
        "Cross-session recall",
        "Response quality",
        "Memory growth (bytes)",
        "Compactions",
    ]
    table = [
        [
            row.agent_name,
            row.agent_tokens_only,
            row.prompt_tokens_processed,
            f"{row.recall_score:.3f}",
            f"{row.response_quality:.2f}",
            row.memory_growth_bytes,
            row.compactions,
        ]
        for row in rows
    ]
    return tabulate(table, headers=headers, tablefmt="github", disable_numparse=True)


def run_suite(title: str, conversations: list[dict[str, Any]], config) -> list[BenchmarkRow]:
    """Mỗi agent nhận cùng conversations, cùng thứ tự, trong state tạm MỚI (tự dọn khi xong)."""

    rows: list[BenchmarkRow] = []
    for name, agent_cls in (("Baseline", BaselineAgent), ("Advanced", AdvancedAgent)):
        with tempfile.TemporaryDirectory(prefix="day18-bench-") as tmp:
            suite_config = replace(config, state_dir=Path(tmp))
            agent = agent_cls(suite_config, force_offline=True)
            rows.append(run_agent_benchmark(name, agent, conversations, suite_config))
    turns = sum(len(c["turns"]) for c in conversations)
    recalls = sum(len(c.get("recall_questions", [])) for c in conversations)
    print(f"## {title}")
    print(f"{len(conversations)} conversations / {turns} turns / {recalls} recall questions")
    print(
        f"compact_threshold_tokens={config.compact_threshold_tokens}, "
        f"compact_keep_messages={config.compact_keep_messages}"
    )
    print()
    print(format_rows(rows))
    print()
    return rows


def main() -> None:
    """TODO CP4: run both benchmark suites.

    Required benchmark sections:
    - Standard benchmark from `lab/raw-data/conversations.json`
    - Long-context stress benchmark from `lab/raw-data/advanced_long_context.json`

    Compare:
    - Baseline
    - Advanced

    Keep the same output columns as listed in README.md:
    - Agent tokens only
    - Prompt tokens processed
    - Cross-session recall
    - Response quality
    - Memory growth (bytes)
    - Compactions
    """

    config = load_config(Path(__file__).resolve().parents[2])

    data_dir = config.data_dir
    run_suite("Standard benchmark", load_conversations(data_dir / "conversations.json"), config)
    run_suite("Long-context stress benchmark", load_conversations(data_dir / "advanced_long_context.json"), config)


if __name__ == "__main__":
    main()
