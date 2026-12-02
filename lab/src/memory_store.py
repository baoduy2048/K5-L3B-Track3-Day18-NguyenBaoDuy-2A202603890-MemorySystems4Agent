from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from vi_text import find_known_locations, normalize_text, split_sentences

# Schema gợi ý (CHO SẴN): các field mà câu hỏi recall trong `lab/raw-data/` cần tới.
# Không bắt buộc lưu đúng dạng key-value này (lưu câu khẳng định nguyên văn rồi truy xuất
# theo từ khoá cũng được); tách fact thành field có cấu trúc là hướng bonus "Entity extraction".
PROFILE_FIELDS = {
    "name": "Tên",
    "location": "Nơi ở hiện tại",
    "profession": "Nghề nghiệp hiện tại",
    "response_style": "Style trả lời mong muốn",
    "interests": "Mối quan tâm kỹ thuật",
    "favorite_drink": "Đồ uống yêu thích",
    "favorite_food": "Món ăn yêu thích",
    "pet": "Thú cưng",
}

# Field dạng danh sách: giá trị mới được gộp (union) với giá trị cũ thay vì ghi đè.
LIST_FIELDS = {"interests", "response_style"}
MAX_LIST_ITEMS = 8
LIST_SEPARATOR = ", "


# ---------------------------------------------------------------------------
# Token estimator (dùng chung cho cả hai agent và benchmark)
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Ước lượng token xác định: ~4 ký tự (sau khi bỏ khoảng trắng hai đầu) = 1 token.

    - Chuỗi rỗng / chỉ có khoảng trắng -> 0.
    - Chuỗi có nội dung -> số nguyên dương (làm tròn lên).
    Không phải tokenizer thật; chỉ dùng để so sánh tương đối giữa hai agent.
    """

    stripped = (text or "").strip()
    if not stripped:
        return 0
    return math.ceil(len(stripped) / 4)


# ---------------------------------------------------------------------------
# Persistent profile: một User.md cho mỗi user
# ---------------------------------------------------------------------------

_SAFE_USER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
_PROFILE_LINE = re.compile(r"^- [^\n]*?\((?P<key>[a-z_]+)\): (?P<value>.*)$", re.MULTILINE)


@dataclass
class UserProfileStore:
    """Persistent storage for `User.md`: `<root_dir>/<user_id>/User.md`.

    Định dạng mỗi fact là một dòng markdown: `- <Nhãn> (<key>): <giá trị>`.
    """

    root_dir: Path

    def __post_init__(self) -> None:
        self.root_dir = Path(self.root_dir)

    def path_for(self, user_id: str) -> Path:
        """Trả đường dẫn hồ sơ; từ chối ID có thể thoát khỏi `root_dir` bằng `ValueError`."""

        if not isinstance(user_id, str) or not _SAFE_USER_ID.match(user_id) or ".." in user_id:
            raise ValueError(f"Unsafe user id: {user_id!r}")
        root = self.root_dir.resolve()
        path = (root / user_id / "User.md").resolve()
        if not path.is_relative_to(root):  # phòng thủ thêm một lớp
            raise ValueError(f"Unsafe user id: {user_id!r}")
        return path

    def read_text(self, user_id: str) -> str:
        path = self.path_for(user_id)
        if not path.exists():
            return ""
        return path.read_bytes().decode("utf-8")

    def write_text(self, user_id: str, content: str) -> Path:
        path = self.path_for(user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
        return path

    def edit_text(self, user_id: str, search_text: str, replacement: str) -> bool:
        if not search_text:
            return False
        content = self.read_text(user_id)
        if search_text not in content:
            return False
        self.write_text(user_id, content.replace(search_text, replacement, 1))
        return True

    def file_size(self, user_id: str) -> int:
        path = self.path_for(user_id)
        return path.stat().st_size if path.exists() else 0

    # -- helper có cấu trúc ------------------------------------------------

    def facts(self, user_id: str) -> dict[str, str]:
        """Đọc các dòng fact `- Nhãn (key): value` trong User.md."""

        return {m.group("key"): m.group("value").strip() for m in _PROFILE_LINE.finditer(self.read_text(user_id))}

    def upsert_facts(self, user_id: str, updates: dict[str, str]) -> bool:
        """Ghi fact mới vào User.md. Fact đơn trị bị thay (correction), field danh sách được gộp.

        Trả True nếu file thay đổi.
        """

        updates = {k: v.strip() for k, v in updates.items() if v and v.strip()}
        if not updates:
            return False
        content = self.read_text(user_id)
        if not content.strip():
            content = f"# User profile: {user_id}\n\n"
        current = {m.group("key"): (m.group(0), m.group("value").strip()) for m in _PROFILE_LINE.finditer(content)}
        changed = False
        for key, value in updates.items():
            if key in LIST_FIELDS and key in current:
                value = merge_list_values(current[key][1], value)
            line = _format_fact_line(key, value)
            if key in current:
                old_line, old_value = current[key]
                if old_value == value:
                    continue
                content = content.replace(old_line, line, 1)  # correction: thay đúng dòng cũ
            else:
                if not content.endswith("\n"):
                    content += "\n"
                content += line + "\n"
            changed = True
        if changed:
            self.write_text(user_id, content)
        return changed


def _format_fact_line(key: str, value: str) -> str:
    label = PROFILE_FIELDS.get(key, key)
    return f"- {label} ({key}): {value}"


def merge_list_values(old: str, new: str, limit: int = MAX_LIST_ITEMS) -> str:
    """Gộp hai danh sách phân tách bằng dấu phẩy, bỏ trùng (casefold), giữ tối đa `limit` mục mới nhất."""

    items: list[str] = []
    for item in [*old.split(","), *new.split(",")]:
        item = item.strip()
        if not item:
            continue
        # mục nhắc lại được đưa về cuối (mới nhất) để không bị cắt khi vượt `limit`
        items = [x for x in items if x.casefold() != item.casefold()]
        items.append(item)
    return LIST_SEPARATOR.join(items[-limit:])


# ---------------------------------------------------------------------------
# Fact extraction (heuristic, offline, xác định)
# ---------------------------------------------------------------------------

_QUESTION_PATTERNS = re.compile(
    r"\?\s*$|\b(là gì|là ai|ở đâu|tên gì|nghề gì|con gì|món gì|bao nhiêu)\b",
    re.IGNORECASE,
)
# Ranh giới mệnh đề: dấu câu hoặc liên từ chuyển ý.
_CLAUSE_BOUNDARY = re.compile(r"[,;:]|\b(?:chứ|nhưng|dù|và|mà|rồi|song)\b", re.IGNORECASE)
_FILLER_TAIL = re.compile(
    r"\s+\b(?:nhé|nha|ạ|nữa|như cũ|nhưng|như|vì|để|mỗi|cho|và thấy|rồi|khi)\b.*$", re.IGNORECASE
)

# Location: tín hiệu khẳng định nơi ở và tín hiệu phủ định / nhiễu.
# Tín hiệu khẳng định phải đứng NGAY trước địa danh ("đang ở Huế", "chuyển sang Huế", "nơi ở ... là Huế").
_LOC_POSITIVE = re.compile(r"\b(?:ở|sống|sang|tại)\s+(?:tại\s+)?$|\bnơi ở\b.*\blà\s+$", re.IGNORECASE)
_LOC_NEGATIVE = re.compile(
    r"\b(?:không|chưa|đừng|trước đây|trước đó|lúc đầu|từng|cũ|nhắc|nói|nếu|họp|công tác|du lịch|ghé|bay|chỉ là)\b",
    re.IGNORECASE,
)
_LOC_TRAILING_NEGATIVE = re.compile(
    r"^\s*(?:chỉ là|không phải|để họp|công tác|du lịch|cũ\b)", re.IGNORECASE
)

# Profession: cụm nghề tiếng Anh (<=2 từ bổ nghĩa ASCII + danh từ nghề) hoặc vài nghề tiếng Việt.
_ROLE_NOUNS = (
    "engineer|developer|manager|scientist|designer|analyst|architect|researcher|consultant|"
    "intern|tester|administrator|specialist|lead"
)
_VI_ROLES = "kỹ sư[^,.;!?]{0,30}?|giáo viên|giảng viên|bác sĩ|sinh viên|lập trình viên|nhà thiết kế|kế toán"
# Từ tiếng Việt viết không dấu trùng dạng ASCII, không được coi là từ bổ nghĩa tiếng Anh.
_VI_ASCII_STOP = (
    "sang|cho|con|la|lam|va|ve|tu|em|anh|chi|ban|nghe|nay|tin|hay|khi|the|nhu|thi|ma|no|ho|ta|"
    "cung|di|an|ca|cai|may|sao|bao|to|lo|hon|nen"
)
_ASCII_WORD = rf"(?!(?:{_VI_ASCII_STOP})\b)[A-Za-z][A-Za-z0-9+#./\-]*"
_ROLE_PATTERN = re.compile(
    rf"(?<![\w-])((?:{_ASCII_WORD}\s+){{0,2}}(?:{_ROLE_NOUNS})|{_VI_ROLES})(?![\w-])",
    re.IGNORECASE,
)
# Tín hiệu khẳng định phải đứng NGAY trước cụm nghề ("làm X", "vẫn là X", "nghề X", "chuyển sang X").
_ROLE_POSITIVE = re.compile(r"\b(?:làm|là|nghề|sang)\s+(?:một\s+)?$", re.IGNORECASE)
_ROLE_NEGATIVE = re.compile(
    r"\b(?:không|chưa|đừng|đùa|nếu|nói|nhắc|từng|cũ|trước đây|trước đó|hay là|giả sử|mơ)\b",
    re.IGNORECASE,
)
_ROLE_TRAILING_NEGATIVE = re.compile(r"^\s*(?:chỉ là|là câu đùa|cũ\b|nữa\b)", re.IGNORECASE)

_NAME_PATTERN = re.compile(
    r"\b(?:(?:mình|tôi|em|tớ|tao)\s+tên\s+là|tên\s+(?:của\s+)?(?:mình|tôi|em|tớ)\s+là)\s+([^,.;!?:]+)",
    re.IGNORECASE,
)
_DRINK_PATTERNS = (
    re.compile(r"đồ uống\s+(?:yêu thích|ưa thích|ruột|quen thuộc)(?:\s+của\s+\w+)?(?:\s+vẫn)?\s+là\s+([^,.;!?]+)", re.IGNORECASE),
    re.compile(r"\b(?:thích|hay|vẫn|thường)\s+uống\s+([^,.;!?]+)", re.IGNORECASE),
)
_FOOD_PATTERNS = (
    re.compile(r"món(?:\s+ăn)?\s+(?:yêu thích|ưa thích|ruột|khoái khẩu)(?:\s+của\s+\w+)?(?:\s+vẫn)?\s+là\s+([^,.;!?]+)", re.IGNORECASE),
)
_PET_PATTERN = re.compile(
    r"\bnuôi\s+(?:một|hai|ba|1|2|3)?\s*(?:con|bé|chú|em|cô|cậu)?\s*([^,.;!?]+)", re.IGNORECASE
)
_INTEREST_PATTERN = re.compile(
    r"\b(?:thích|quan tâm(?:\s+nhiều)?(?:\s+(?:đến|tới|về))?|học(?:\s+thêm)?\s+về)\s+([^.;!?]+)",
    re.IGNORECASE,
)
_ASCII_HEAD = re.compile(rf"^{_ASCII_WORD}(?:\s|$)", re.IGNORECASE)

_STYLE_TRIGGER = re.compile(r"\b(?:trả lời|giải thích|style)\b", re.IGNORECASE)


def _is_question(sentence: str) -> bool:
    return bool(_QUESTION_PATTERNS.search(sentence))


def _clause_before(sentence: str, start: int) -> str:
    """Phần mệnh đề đứng ngay trước vị trí `start` (sau ranh giới mệnh đề gần nhất)."""

    prefix = sentence[:start]
    last = 0
    for match in _CLAUSE_BOUNDARY.finditer(prefix):
        last = match.end()
    return prefix[last:]


def _clause_after(sentence: str, end: int) -> str:
    suffix = sentence[end:]
    match = _CLAUSE_BOUNDARY.search(suffix)
    return suffix[: match.start()] if match else suffix


def _clean_value(raw: str, max_words: int = 6) -> str:
    value = _FILLER_TAIL.sub("", raw.strip())
    value = value.strip(" \t-–:\"'")
    words = value.split()
    return " ".join(words[:max_words])


def _current_location(sentence: str) -> str | None:
    found: str | None = None
    for name, start in find_known_locations(sentence):
        end = start + len(name)
        before = _clause_before(sentence, start)
        after = _clause_after(sentence, end)
        if re.search(r"\btừ\s*$", before, re.IGNORECASE):  # "từ Huế sang Đà Nẵng"
            continue
        if _LOC_NEGATIVE.search(before) or _LOC_TRAILING_NEGATIVE.search(after):
            continue
        if _LOC_POSITIVE.search(before):
            found = name  # lấy địa danh khẳng định cuối cùng trong câu
    return found


def _current_profession(sentence: str) -> str | None:
    found: str | None = None
    for match in _ROLE_PATTERN.finditer(sentence):
        before = _clause_before(sentence, match.start())
        after = _clause_after(sentence, match.end())
        if re.search(r"\btừ\s*$", before, re.IGNORECASE):
            continue
        if _ROLE_NEGATIVE.search(before) or _ROLE_TRAILING_NEGATIVE.search(after):
            continue
        if _ROLE_POSITIVE.search(before):
            found = match.group(1).strip()
    return found


def _style_traits(sentence: str) -> list[str]:
    if not _STYLE_TRIGGER.search(sentence):
        return []
    lowered = sentence.casefold()
    traits: list[str] = []
    if re.search(r"\bngắn\b|\bgọn\b", lowered):
        traits.append("ngắn gọn")
    bullet = re.search(r"(\d+)\s*bullet", lowered)
    if bullet:
        traits.append(f"{bullet.group(1)} bullet")
    elif "bullet" in lowered:
        traits.append("dạng bullet")
    example = re.search(r"ví dụ thực (tế|chiến)", lowered)
    if example:
        traits.append(f"có ví dụ thực {example.group(1)}")
    if "cấu trúc" in lowered:
        traits.append("có cấu trúc")
    if "trade-off" in lowered:
        traits.append("nhấn trade-off")
    return traits


def _interests(sentence: str) -> list[str]:
    items: list[str] = []
    for match in _INTEREST_PATTERN.finditer(sentence):
        if re.search(r"\bkhông\s*$", sentence[: match.start()], re.IGNORECASE):
            continue
        if re.match(r"(?:hơn|nhất)\b", match.group(1), re.IGNORECASE):  # "thích hơn là ..." là so sánh
            continue
        for part in re.split(r",\s*|\s+và\s+|\s+hoặc\s+", match.group(1)):
            part = re.split(r"\s+\b(?:vì|để|hơn|khi|nên|nhưng)\b", part.strip(), maxsplit=1)[0].strip()
            if part and _ASCII_HEAD.match(part) and len(part.split()) <= 4:
                items.append(part)
    return items


def extract_profile_updates(message: str) -> dict[str, str]:
    """Chuyển lời người dùng thành fact ổn định theo `PROFILE_FIELDS`.

    1. Tách câu, bỏ câu hỏi.
    2. Với từng field, chỉ nhận giá trị trong mệnh đề khẳng định; bỏ mệnh đề phủ định
       ("không còn ở", "chứ không"), nhiễu ("chỉ là nơi đi họp", "câu đùa") và giả định ("nếu").
    3. Khi một message có nhiều giá trị cho cùng field, giá trị khẳng định cuối cùng thắng
       (đính chính thường đứng sau).
    """

    facts: dict[str, str] = {}
    style: list[str] = []
    interests: list[str] = []
    for sentence in split_sentences(normalize_text(message)):
        if _is_question(sentence):
            continue

        name = _NAME_PATTERN.search(sentence)
        if name:
            value = _clean_value(re.split(r"\s+\b(?:và|hiện|đang|nhé)\b", name.group(1), maxsplit=1)[0], max_words=5)
            if value:
                facts["name"] = value

        location = _current_location(sentence)
        if location:
            facts["location"] = location

        profession = _current_profession(sentence)
        if profession:
            facts["profession"] = profession

        for pattern in _DRINK_PATTERNS:
            match = pattern.search(sentence)
            if match and not re.search(r"\bkhông\s*$", sentence[: match.start()], re.IGNORECASE):
                value = _clean_value(match.group(1))
                if value:
                    facts["favorite_drink"] = value
                break

        for pattern in _FOOD_PATTERNS:
            match = pattern.search(sentence)
            if match:
                value = _clean_value(match.group(1))
                if value:
                    facts["favorite_food"] = value

        pet = _PET_PATTERN.search(sentence)
        if pet and not re.search(r"\b(?:không|chưa)\b[^,.;]*$", sentence[: pet.start()], re.IGNORECASE):
            value = _clean_value(pet.group(1))
            if value:
                facts["pet"] = value

        for trait in _style_traits(sentence):
            if trait not in style:
                style.append(trait)
        for item in _interests(sentence):
            if item.casefold() not in {x.casefold() for x in interests}:
                interests.append(item)

    if style:
        facts["response_style"] = LIST_SEPARATOR.join(style)
    if interests:
        facts["interests"] = LIST_SEPARATOR.join(interests)
    return facts


# ---------------------------------------------------------------------------
# Compact memory
# ---------------------------------------------------------------------------

_SUMMARY_FACT_LINE = re.compile(r"^- (?P<key>[a-z_]+): (?P<value>.*)$")
_NOTE_CHARS = 70


def _snippet(message: dict[str, str]) -> str:
    text = normalize_text(message.get("content", ""))
    if len(text) > _NOTE_CHARS:
        text = text[:_NOTE_CHARS].rstrip() + "…"
    return f"{message.get('role', 'user')}: {text}"


def merge_facts(base: dict[str, str], updates: dict[str, str]) -> dict[str, str]:
    """Cùng chính sách với `UserProfileStore.upsert_facts`: field đơn bị thay, field danh sách được gộp."""

    merged = dict(base)
    for key, value in updates.items():
        if key in LIST_FIELDS and key in merged:
            merged[key] = merge_list_values(merged[key], value)
        else:
            merged[key] = value
    return merged


_merge_facts = merge_facts


# ---------------------------------------------------------------------------
# Offline responder dùng chung cho hai agent (chỉ khác nhau ở nguồn `facts`)
# ---------------------------------------------------------------------------

_RECALL_REQUEST = re.compile(r"\b(?:nhắc lại|nhớ lại|tóm tắt|cho mình biết|kể lại)\b", re.IGNORECASE)
# Thứ tự = thứ tự trình bày trong câu trả lời.
_FIELD_KEYWORDS: dict[str, re.Pattern[str]] = {
    "name": re.compile(r"\btên\b|\blà ai\b", re.IGNORECASE),
    "location": re.compile(r"\bở\b|\bsống\b|nơi ở", re.IGNORECASE),
    "profession": re.compile(r"\bnghề\b|làm gì|công việc", re.IGNORECASE),
    "interests": re.compile(r"quan tâm|sở thích|\blà ai\b", re.IGNORECASE),
    "favorite_drink": re.compile(r"\buống\b", re.IGNORECASE),
    "favorite_food": re.compile(r"món|\băn gì\b", re.IGNORECASE),
    "pet": re.compile(r"\bnuôi\b|thú cưng", re.IGNORECASE),
    "response_style": re.compile(r"\bstyle\b|kiểu trả lời|trả lời (?:như thế nào|ra sao)|cách trả lời", re.IGNORECASE),
}
_ANSWER_TEMPLATES = {
    "name": "tên bạn là {}",
    "location": "nơi ở hiện tại: {}",
    "profession": "nghề nghiệp hiện tại: {}",
    "interests": "mối quan tâm kỹ thuật: {}",
    "favorite_drink": "đồ uống yêu thích: {}",
    "favorite_food": "món ăn yêu thích: {}",
    "pet": "thú cưng: {}",
    "response_style": "style trả lời bạn thích: {}",
}


def is_question(text: str) -> bool:
    return any(_is_question(s) for s in split_sentences(normalize_text(text)))


def is_recall_request(text: str) -> bool:
    """Câu hỏi hoặc yêu cầu nhắc lại thông tin (kể cả câu mệnh lệnh không có dấu `?`)."""

    return is_question(text) or bool(_RECALL_REQUEST.search(normalize_text(text)))


def requested_fields(text: str) -> list[str]:
    text = normalize_text(text)
    return [key for key, pattern in _FIELD_KEYWORDS.items() if pattern.search(text)]


def compose_offline_answer(message: str, facts: dict[str, str]) -> str:
    """Sinh câu trả lời offline xác định từ `facts` (chỉ giá trị hiện hành, không liệt kê fact cũ).

    - Không phải câu hỏi/yêu cầu nhắc lại -> xác nhận ngắn.
    - Câu hỏi -> trả lời các field được hỏi; field chưa biết thì nói chưa biết.
    """

    if not is_recall_request(message):
        return "Mình đã ghi nhận."
    fields = requested_fields(message) or list(facts)
    known = [_ANSWER_TEMPLATES[k].format(facts[k]) for k in fields if facts.get(k)]
    unknown = [PROFILE_FIELDS[k].lower() for k in fields if not facts.get(k)]
    parts: list[str] = []
    if known:
        parts.append("Theo những gì mình nhớ: " + "; ".join(known) + ".")
    if unknown:
        parts.append("Mình chưa có thông tin về: " + ", ".join(unknown) + ".")
    return " ".join(parts) or "Mình chưa có thông tin nào về bạn."


def _render_summary(facts: dict[str, str], notes: list[str]) -> str:
    lines: list[str] = []
    if facts:
        lines.append("Facts:")
        lines.extend(f"- {key}: {value}" for key, value in facts.items())
    if notes:
        lines.append("Notes:")
        lines.extend(f"* {note}" for note in notes)
    return "\n".join(lines)


def _parse_summary(summary: str) -> tuple[dict[str, str], list[str]]:
    facts: dict[str, str] = {}
    notes: list[str] = []
    for line in (summary or "").splitlines():
        fact = _SUMMARY_FACT_LINE.match(line)
        if fact:
            facts[fact.group("key")] = fact.group("value")
        elif line.startswith("* "):
            notes.append(line[2:])
    return facts, notes


def _build_summary(previous: str, messages: list[dict[str, str]], max_items: int) -> str:
    """Kế thừa summary cũ: fact được giữ/cập nhật, ghi chú chỉ giữ `max_items` mục mới nhất."""

    facts, notes = _parse_summary(previous)
    for message in messages:
        if message.get("role") == "user":
            facts = _merge_facts(facts, extract_profile_updates(message.get("content", "")))
        notes.append(_snippet(message))
    return _render_summary(facts, notes[-max_items:] if max_items > 0 else [])


def summarize_messages(messages: list[dict[str, str]], max_items: int = 6) -> str:
    """Tóm tắt heuristic: (1) fact ổn định trích từ message của user, (2) tối đa `max_items`
    ghi chú ngắn (cắt ~70 ký tự) của các message gần nhất trong phần bị nén."""

    return _build_summary("", messages, max_items)


@dataclass
class CompactMemoryManager:
    """Compact memory theo thread: giữ nguyên `keep_messages` message gần nhất, phần cũ hơn
    được nén vào `summary` khi tổng token (summary + messages) vượt `threshold_tokens`."""

    threshold_tokens: int
    keep_messages: int
    state: dict[str, dict[str, object]] = field(default_factory=dict)
    summary_items: int = 6

    def _thread(self, thread_id: str) -> dict[str, object]:
        if thread_id not in self.state:
            self.state[thread_id] = {"messages": [], "summary": "", "compactions": 0}
        return self.state[thread_id]

    def context_tokens(self, thread_id: str) -> int:
        """Token của summary + toàn bộ message đang giữ trong thread (cùng estimator)."""

        ctx = self.state.get(thread_id)
        if not ctx:
            return 0
        total = estimate_tokens(str(ctx["summary"]))
        total += sum(estimate_tokens(m["content"]) for m in ctx["messages"])  # type: ignore[index]
        return total

    def append(self, thread_id: str, role: str, content: str) -> None:
        thread = self._thread(thread_id)
        messages: list[dict[str, str]] = thread["messages"]  # type: ignore[assignment]
        messages.append({"role": role, "content": content})
        self._maybe_compact(thread_id)

    def _maybe_compact(self, thread_id: str) -> None:
        thread = self._thread(thread_id)
        messages: list[dict[str, str]] = thread["messages"]  # type: ignore[assignment]
        keep = max(self.keep_messages, 0)
        if self.context_tokens(thread_id) <= self.threshold_tokens or len(messages) <= keep:
            return  # chưa vượt ngưỡng, hoặc không còn phần cũ nào để nén
        older = messages[: len(messages) - keep]
        thread["messages"] = messages[len(messages) - keep :]
        thread["summary"] = _build_summary(str(thread["summary"]), older, self.summary_items)
        thread["compactions"] = int(thread["compactions"]) + 1

    def context(self, thread_id: str) -> dict[str, object]:
        thread = self.state.get(thread_id)
        if not thread:
            return {"messages": [], "summary": "", "compactions": 0}
        return {
            "messages": [dict(m) for m in thread["messages"]],  # type: ignore[union-attr]
            "summary": str(thread["summary"]),
            "compactions": int(thread["compactions"]),
        }

    def compaction_count(self, thread_id: str) -> int:
        thread = self.state.get(thread_id)
        return int(thread["compactions"]) if thread else 0
