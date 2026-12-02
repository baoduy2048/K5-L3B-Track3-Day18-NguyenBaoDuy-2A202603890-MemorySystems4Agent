from __future__ import annotations

import unicodedata
from dataclasses import replace
from pathlib import Path

import pytest

from agent_advanced import AdvancedAgent
from agent_baseline import BaselineAgent
from config import load_config
from memory_store import CompactMemoryManager, UserProfileStore, estimate_tokens


def norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def make_config(tmp_path: Path):
    """Config cô lập: state nằm trong tmp_path, ngưỡng compact nhỏ để compact xảy ra nhanh."""

    config = load_config(tmp_path)
    return replace(
        config,
        state_dir=tmp_path / "state",
        compact_threshold_tokens=120,
        compact_keep_messages=2,
        live_mode=False,
    )


def test_user_markdown_read_write_edit(tmp_path: Path) -> None:
    """User.md: tạo, đọc lại từ instance mới, sửa đúng 1 lần, không lẫn user, chặn path traversal."""

    store = UserProfileStore(tmp_path / "profiles")
    assert store.read_text("minh") == "" and store.file_size("minh") == 0

    path = store.write_text("minh", "Nơi ở: Vinh. Quê: Vinh.")
    store.write_text("hoa", "Nơi ở: Quy Nhơn.")
    assert path.name == "User.md" and path.parent.name == "minh"
    assert path.read_text(encoding="utf-8") == "Nơi ở: Vinh. Quê: Vinh."

    # edit chỉ thay lần xuất hiện đầu tiên; chuỗi không có -> False và file giữ nguyên
    assert store.edit_text("minh", "Vinh", "Đà Lạt") is True
    assert UserProfileStore(tmp_path / "profiles").read_text("minh") == "Nơi ở: Đà Lạt. Quê: Vinh."
    assert store.edit_text("minh", "Sao Hỏa", "x") is False
    assert store.read_text("minh") == "Nơi ở: Đà Lạt. Quê: Vinh."
    assert store.read_text("hoa") == "Nơi ở: Quy Nhơn."
    assert store.file_size("minh") == len("Nơi ở: Đà Lạt. Quê: Vinh.".encode("utf-8"))

    # upsert có cấu trúc: correction thay dòng cũ, không để lại giá trị cũ
    store.upsert_facts("hoa", {"location": "Quy Nhơn", "profession": "data engineer"})
    store.upsert_facts("hoa", {"location": "Cần Thơ"})
    assert store.facts("hoa")["location"] == "Cần Thơ"
    assert "(location): Quy Nhơn" not in store.read_text("hoa")  # dòng fact cũ đã bị thay, không nhân đôi
    assert store.read_text("hoa").count("(location):") == 1

    for unsafe in ("../escape", "..\\escape", "C:/escape", ""):
        with pytest.raises(ValueError):
            store.path_for(unsafe)


def test_compact_trigger(tmp_path: Path) -> None:
    """Compact: giữ đúng recent theo thứ tự, summary kế thừa fact cũ qua nhiều lần nén, counter theo thread."""

    manager = CompactMemoryManager(threshold_tokens=60, keep_messages=3)
    manager.append("long", "user", "Mình tên là Hải Yến. Mình đang sống ở Vinh.")
    assert manager.compaction_count("long") == 0  # chưa vượt ngưỡng -> không compact

    filler = [f"Ghi chú về pipeline dữ liệu số {i}. " * 8 for i in range(12)]
    for text in filler:
        manager.append("long", "assistant" if len(text) % 2 else "user", text)
    manager.append("long", "user", "cuối một")
    manager.append("long", "user", "cuối hai")

    ctx = manager.context("long")
    assert manager.compaction_count("long") >= 2 and ctx["compactions"] == manager.compaction_count("long")
    assert [m["content"] for m in ctx["messages"]] == [filler[-1], "cuối một", "cuối hai"]
    summary = norm(ctx["summary"])
    assert "hải yến" in summary and "vinh" in summary  # fact từ message đầu tiên vẫn còn sau nhiều lần nén
    raw_history = sum(estimate_tokens(t) for t in filler)
    assert 0 < estimate_tokens(ctx["summary"]) < raw_history

    manager.append("other", "user", "thread khác")
    assert manager.compaction_count("other") == 0
    assert manager.context("other")["messages"] == [{"role": "user", "content": "thread khác"}]


def test_cross_session_recall(tmp_path: Path) -> None:
    """Advanced nhớ qua instance + thread mới, theo correction và bỏ nhiễu; Baseline quên ở thread mới."""

    config = make_config(tmp_path)
    advanced = AdvancedAgent(config, force_offline=True)
    baseline = BaselineAgent(config, force_offline=True)
    teach = [
        "Chào bạn, tôi tên là Trần Hải Yến. Tôi đang sống ở Vinh và làm data analyst.",
        "Tôi không còn ở Vinh nữa, giờ tôi chuyển sang sống ở Cần Thơ.",
        # địa danh cũ đứng SAU địa danh mới: bắt lỗi coi "còn" là ranh giới mệnh đề
        "Đính chính: giờ tôi ở Cần Thơ chứ không còn ở Vinh.",
        "Singapore chỉ là nơi tôi đi công tác tuần trước.",
        "Tôi đùa là sẽ làm product manager thôi, nghề của tôi vẫn là data analyst.",
        "Tôi có còn ở Vinh không?",
    ]
    for text in teach:
        advanced.reply("yen", "learn", text)
        baseline.reply("yen", "learn", text)
    # user khác học sau, không được ghi đè hồ sơ của "yen"
    advanced.reply("khoa", "learn", "Mình tên là Lê Khoa. Mình ở Hải Phòng.")

    question = "Tên tôi là gì, hiện tôi ở đâu và làm nghề gì?"
    restarted = AdvancedAgent(config, force_offline=True)
    answer = norm(restarted.reply("yen", "fresh", question)["response"])
    assert "trần hải yến" in answer and "cần thơ" in answer and "data analyst" in answer
    for stale in ("vinh", "singapore", "product manager", "lê khoa", "hải phòng"):
        assert stale not in answer

    # Baseline: còn nhớ trong thread cũ, quên ở thread mới, không tạo User.md cho mình
    assert "cần thơ" in norm(baseline.reply("yen", "learn", question)["response"])
    assert "trần hải yến" not in norm(baseline.reply("yen", "fresh", question)["response"])
    assert baseline.memory_file_size("yen") == 0
    assert restarted.memory_file_size("yen") > 0


def test_compact_reduces_prompt_load_on_long_thread(tmp_path: Path) -> None:
    """Luồng dài: Advanced compact nên tổng prompt thấp hơn Baseline; agent tokens bằng nhau vì cùng input/output."""

    config = make_config(tmp_path)
    baseline = BaselineAgent(config, force_offline=True)
    advanced = AdvancedAgent(config, force_offline=True)
    per_turn_adv: list[int] = []
    per_turn_base: list[int] = []
    for idx in range(30):
        text = f"Lượt {idx}: nhật ký vận hành mô hình, độ trễ, chi phí và lỗi dữ liệu cần theo dõi. " * 4
        per_turn_base.append(baseline.reply("ops", "long", text)["prompt_tokens"])
        per_turn_adv.append(advanced.reply("ops", "long", text)["prompt_tokens"])

    assert advanced.compaction_count("long") > 0
    assert sum(per_turn_adv) == advanced.prompt_token_usage("long")  # counter khớp từng lượt, không bỏ/đếm đôi
    assert sum(per_turn_base) == baseline.prompt_token_usage("long")
    assert 0 < advanced.prompt_token_usage("long") < baseline.prompt_token_usage("long") / 2
    # Baseline tăng tuyến tính theo lịch sử; Advanced bị chặn lại sau khi compact
    assert per_turn_base[-1] > per_turn_base[0] * 10
    assert per_turn_adv[-1] < per_turn_base[-1] / 3
    assert advanced.token_usage("long") == baseline.token_usage("long")
