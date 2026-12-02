# Báo cáo cá nhân — Day18 Track3: Memory Systems for AI Agent

## Thông tin và cách tái hiện

- Họ và tên: Nguyễn Bảo Duy
- MSSV: 2A202603890
- Link repo và commit code đã chạy: https://github.com/baoduy2048/K5-L3B-Track3-Day18-NguyenBaoDuy-2A202603890-MemorySystems4Agent — commit: `[điền hash sau khi commit]`
- Môi trường: Windows 11, Python 3.13.2 trong `.venv`, chỉ cài `lab/config/requirements.txt` (pytest 8.4.2, python-dotenv 1.0.1, tabulate 0.9.0). Không dùng API key, mạng hay GPU.

```powershell
python -m venv .venv; .venv\Scripts\Activate.ps1
python -m pip install -r lab/config/requirements.txt
python lab/tools/check_frozen.py                 # FROZEN OK: 39/39
python lab/tools/test_lab.py lab/tests/autograder -q   # 27 passed
python lab/tools/test_lab.py lab/tests/student -q      # 4 passed
python lab/src/benchmark.py
python lab/tools/test_lab.py -q                         # 51 passed
```

## Thiết kế CP1–CP3

**Ba lớp memory, mỗi lớp một việc:**

| Lớp | Nơi lưu | Phạm vi | Dùng ở |
|---|---|---|---|
| Short-term (recent messages) | RAM, theo thread | một thread | Baseline + Advanced |
| Compact summary | RAM, theo thread | một thread, thay phần lịch sử cũ | Advanced |
| Persistent profile `User.md` | đĩa: `state/profiles/<user>/User.md` | mọi thread, mọi instance của một user | Advanced |

**Estimator** (`memory_store.estimate_tokens`): `ceil(len(text.strip()) / 4)`, rỗng → 0. Hai agent và benchmark gọi đúng một hàm này nên cách đếm không đổi giữa các bên. Đây là ước lượng tương đối, không phải tokenizer hay hóa đơn API.

**Hồ sơ `User.md`** (`UserProfileStore`):
- Mỗi fact là một dòng `- <Nhãn> (<key>): <giá trị>`, ví dụ `- Nơi ở hiện tại (location): Huế`. Dạng này người đọc được, mà vẫn parse lại được bằng `facts()`.
- `upsert_facts()` thay dòng cũ khi có correction, và chỉ ghi khi có thay đổi.
- `interests` và `response_style` là field danh sách: được gộp (union, bỏ trùng, tối đa 8 mục) chứ không ghi đè. Lý do: "thích so sánh trade-off" là thêm một sở thích, không thu hồi "ngắn gọn".
- `edit_text` thay đúng lần xuất hiện đầu và trả `False` khi không thấy chuỗi.
- Đọc/ghi theo bytes UTF-8 nên `file_size` khớp chính xác.

**Bảo vệ đường dẫn** (`path_for`): user ID phải khớp `^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$` và không chứa `..`. Ngoài ra còn kiểm tra `resolve().is_relative_to(root)`. ID không an toàn (`../x`, `..\x`, `C:/x`, rỗng) → `ValueError`.

**Trích fact và correction** (`extract_profile_updates`):
1. Tách câu bằng `vi_text.split_sentences`, bỏ câu hỏi (có `?` hoặc "là gì / ở đâu / tên gì / nghề gì…").
2. **Nơi ở**: với từng địa danh do `find_known_locations` tìm ra, xét mệnh đề ngay trước nó (từ ranh giới gần nhất `, ; :` hoặc "chứ / nhưng / dù / và / mà / rồi").
   - Chỉ nhận khi tín hiệu khẳng định đứng **ngay trước**: "ở / sống / sang / tại", hoặc "nơi ở … là".
   - Bỏ khi mệnh đề có phủ định, nhiễu hoặc giả định: "không / chưa / từng / trước đó / lúc đầu / nhắc / nếu / họp / công tác / bay / chỉ là", hoặc ngay trước là "từ" (mẫu "từ Huế sang Đà Nẵng").
   - Đồng thời xét phần ngay sau: "chỉ là nơi…", "không phải…".
3. **Nghề**: cụm nghề gồm tối đa 2 từ ASCII cộng danh từ nghề (engineer / manager / analyst…), loại các từ tiếng Việt không dấu như "sang", "cho". Áp dụng cùng logic khẳng định/phủ định ("làm / là / nghề / sang" so với "đùa / không còn / nếu / nói…").
4. Tên, đồ uống, món ăn, thú cưng: regex theo mẫu khẳng định ("tên là", "đồ uống yêu thích là", "nuôi một bé…"). Style trả lời: các nét như "ngắn gọn", "3 bullet", "có ví dụ thực chiến"… lấy từ câu có "trả lời / giải thích / style".
5. Nhiều giá trị trong một message → giá trị khẳng định cuối cùng thắng, vì đính chính thường nói sau.

**Compact** (`CompactMemoryManager`):
- Sau mỗi `append`, nếu `token(summary) + token(messages) > threshold` và còn nhiều hơn `keep_messages` message, phần cũ được chuyển vào summary và `compactions += 1`.
- Summary gồm:
  - `Facts:`: trích từ message user, **kế thừa và cập nhật từ summary trước** theo cùng chính sách merge như hồ sơ.
  - `Notes:`: tối đa 6 ghi chú, mỗi ghi chú khoảng 70 ký tự, của các message mới nhất bị nén.
- Ngưỡng chỉ là điều kiện kích hoạt: một message đơn lẻ dài hơn ngưỡng vẫn được giữ nguyên trong phần recent.

**Baseline** (`agent_baseline.py`):
- Lịch sử được lưu theo `thread_id`. Câu trả lời dựa trên fact suy ra từ chính thread đó, chỉ trên RAM.
- Không đọc hay ghi `User.md`, nên thread mới không có fact nào.
- Prompt mỗi lượt bằng toàn bộ lịch sử thread, đã gồm message hiện tại.

**Advanced** (`agent_advanced.py`):
- Thứ tự mỗi lượt: extraction → `upsert_facts` vào `User.md` → append user → đo prompt (`User.md` + summary + recent, message hiện tại đã nằm trong recent nên đếm đúng một lần) → sinh response từ `User.md` **đọc lại từ đĩa** → append assistant → cộng counter.
- Compact memory lưu theo khóa `user_id::thread_id`, nên hai user trùng thread_id không bị lẫn.

**Response offline dùng chung** (`compose_offline_answer`):
- Nhận diện field được hỏi bằng từ khóa, rồi trả lời bằng giá trị hiện hành. Field chưa biết thì nói "chưa có thông tin".
- Hai agent dùng cùng hàm này, chỉ khác nguồn fact. Nhờ vậy, chênh lệch trong benchmark đến từ phạm vi memory chứ không đến từ cách trả lời.

## Hai bảng benchmark CP4

Nguồn: [`lab/results/benchmark.txt`](../../lab/results/benchmark.txt). Cấu hình mặc định `compact_threshold_tokens=600`, `compact_keep_messages=4`.

**Standard** — 10 conversation / 101 lượt / 14 câu recall

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2511 | 11021 | 0.000 | 1.00 | 0 | 0 |
| Advanced | 2859 | 24720 | 1.000 | 5.00 | 603 | 0 |

**Long-context stress** — 1 conversation / 16 lượt / 3 câu recall

| Agent | Agent tokens only | Prompt tokens processed | Cross-session recall | Response quality | Memory growth (bytes) | Compactions |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 2648 | 21454 | 0.000 | 1.00 | 0 | 0 |
| Advanced | 2704 | 8799 | 1.000 | 5.00 | 405 | 8 |

**Recall**: chuẩn hóa Unicode NFC + `casefold()` cho cả câu trả lời và chuỗi kỳ vọng, rồi so khớp chuỗi con. Đủ tất cả = 1, một phần = 0.5, không có hoặc expected rỗng = 0. Lấy trung bình trên các câu recall.

**Response quality (0–5)** là heuristic do tôi định nghĩa, không phải đánh giá ngữ nghĩa của model thật:
- Câu trả lời rỗng → 0.
- `3 × recall_points` (đúng nội dung: 0 / 1.5 / 3).
- `+1` nếu câu trả lời có 1–60 từ (người dùng trong dataset yêu cầu trả lời ngắn gọn).
- `+1` nếu không chứa dấu hiệu né tránh ("chưa có thông tin / không biết / không nhớ").

Giới hạn: heuristic không phạt câu trả lời chứa thêm fact sai. Baseline được 1 điểm chỉ nhờ ngắn, dù không trả lời được.

**Phạm vi đếm**:
- *Agent tokens only*: tổng `estimate(user) + estimate(response)` của mọi lượt, gồm cả lượt recall.
- *Prompt tokens processed*: tổng context thực sự dùng ở mọi lượt (không có system prompt). Với Baseline là toàn bộ lịch sử thread; với Advanced là `User.md` + summary + recent.
- *Compactions*: cộng trên mọi training thread và recall thread.
- *Memory growth*: tổng kích thước `User.md` sau trừ trước, tính cho mọi user của suite.
- `expected_contains` chỉ đi vào hàm chấm.

**State sạch và tính lặp lại**:
- Mỗi agent của mỗi suite chạy trong một `tempfile.TemporaryDirectory` mới, truyền qua `dataclasses.replace(config, state_dir=...)`. Thư mục tự xóa khi xong, và `state/` thật của máy không bị đụng tới.
- Chạy `benchmark.py` hai lần cho output giống từng byte (kiểm tra bằng `diff`).

## Phân tích và test CP5

**Recall qua instance mới**:
- Advanced trả lời đủ cả 17/17 câu recall. Mỗi câu ở một thread mới và chưa có message nào, nên thông tin chỉ có thể đến từ `User.md` trên đĩa.
- Baseline được 0 vì đúng thiết kế: nó chỉ có within-thread memory.
- Các correction đều đúng: nơi ở Đà Nẵng → Huế (conv-03), nghề backend → MLOps engineer (conv-06), stress Huế → Đà Nẵng. Nhiễu "Hà Nội chỉ là nơi họp" và "product manager chỉ là câu đùa" bị bỏ qua. Câu trả lời chỉ nêu giá trị hiện hành, không liệt kê cả cũ lẫn mới.

**Vì sao Advanced tốn prompt hơn ở hội thoại ngắn (Standard: 24720 so với 11021, khoảng 2,2 lần)**:
- Mỗi conversation chỉ khoảng 10 lượt ngắn, nên không thread nào vượt ngưỡng 600 token (0 compaction). Compact vì vậy không có tác dụng.
- Trong khi đó, lượt nào Advanced cũng mang theo toàn bộ `User.md` (khoảng 600 byte, xấp xỉ 150 token), kể cả với câu xã giao.
- Lượt recall của Baseline chạy trên thread rỗng nên prompt rất nhỏ, nhưng đổi lại là không nhớ gì.

Đây là chi phí cố định của persistent memory: nó trả lợi ích ở recall, không ở token.

**Compact ở thread dài (Stress: 8799 so với 21454, còn khoảng 41%)**:
- Baseline phải xử lý lại toàn bộ lịch sử mỗi lượt, nên tổng prompt tăng xấp xỉ bậc hai theo số lượt.
- Advanced compact 8 lần, nên context mỗi lượt bị chặn ở mức `User.md` + summary (vài trăm token) + 4 message gần nhất.
- *Agent tokens only* của hai agent gần như bằng nhau (2648 so với 2704), vì chỉ số này chỉ đếm input/output một lần. Khác biệt chi phí thật nằm ở *prompt tokens processed*.

**Memory growth**: 603 byte cho 8 field sau 10 phiên, và 405 byte cho stress. Hồ sơ không phình theo số lượt vì correction thay dòng cũ, và field danh sách có trần 8 mục. Tuy vậy, `response_style` gộp dồn tạo ra chuỗi dài, có mục gần trùng ("có ví dụ thực tế" và "có ví dụ thực chiến"). Không có cơ chế decay, nên một sở thích đã lỗi thời sẽ ở lại mãi.

**Rủi ro và giới hạn**:
- *Fact sai trong profile*: extraction là heuristic. Nó dựa vào danh sách địa danh có sẵn trong `vi_text` (địa danh ngoài danh sách sẽ bị bỏ qua) và danh sách danh từ nghề. Câu nói vòng, mỉa mai hoặc phủ định xa vị trí từ khóa có thể bị hiểu sai, và một khi đã ghi vào `User.md` thì fact sai lan sang mọi phiên sau.
- *Summary mất thông tin*: phần `Notes` chỉ giữ 6 ghi chú, mỗi ghi chú khoảng 70 ký tự, nên chi tiết của bốn tin tức trong stress test (số liệu, pattern) gần như mất hết sau compact. Chỉ fact profile được bảo toàn. Phép đo prompt-load chứng minh có nén, không chứng minh summary giữ đủ nội dung.
- *So khớp chuỗi*: recall = 1 chỉ có nghĩa là chuỗi kỳ vọng xuất hiện. Nó không phát hiện câu trả lời nói thêm điều sai, và không đánh giá được độ tự nhiên.
- *Offline*: đây là mô phỏng xác định. Không có LLM thật, không có hóa đơn API. Token là ước lượng theo ký tự.
- Baseline lưu theo `thread_id` (đúng interface `token_usage(thread_id)`), nên hai user dùng trùng thread_id sẽ chung lịch sử ở Baseline.

**Bốn test cá nhân** (`lab/tests/student/test_agents.py`): đều dùng `tmp_path` và dữ liệu ngoài dataset (Hải Yến, Vinh, Cần Thơ, data analyst, Singapore…).
1. `test_user_markdown_read_write_edit`:
   - Tạo hồ sơ rồi đọc lại bằng instance mới.
   - `edit_text` chỉ thay lần đầu; chuỗi không có → `False` và file không đổi.
   - Hai user không lẫn nhau; `file_size` tính theo byte UTF-8.
   - `upsert_facts` khi correction không để lại dòng cũ.
   - Bốn ID không an toàn bị `ValueError`.
2. `test_compact_trigger`:
   - Dưới ngưỡng thì không compact.
   - Sau nhiều lần nén, đúng 3 message recent được giữ theo thứ tự.
   - Fact "Hải Yến / Vinh" từ message đầu vẫn còn trong summary; summary ngắn hơn lịch sử gốc.
   - Thread khác có counter riêng.
3. `test_cross_session_recall`:
   - Có correction theo hai trật tự câu, nhiễu "đi công tác Singapore", câu đùa về nghề, câu hỏi chứa địa danh cũ, và một user thứ hai học sau.
   - Sau khi tạo instance mới, ở thread mới, câu trả lời phải có "Trần Hải Yến / Cần Thơ / data analyst" và **không** có "Vinh / Singapore / product manager / Lê Khoa / Hải Phòng".
   - Baseline nhớ trong thread cũ, quên ở thread mới, không có file hồ sơ.
4. `test_compact_reduces_prompt_load_on_long_thread`:
   - 30 lượt dài; Advanced có compaction.
   - Tổng `prompt_tokens` từng lượt khớp đúng counter (không bỏ lượt, không đếm đôi).
   - Prompt của Advanced nhỏ hơn một nửa Baseline; prompt lượt cuối của Baseline lớn hơn 10 lần lượt đầu.
   - Agent tokens của hai agent bằng nhau.

Log: [`pytest-core.txt`](../../lab/results/pytest-core.txt) (27 passed), [`pytest-student.txt`](../../lab/results/pytest-student.txt) (4 passed). Toàn bộ `test_lab.py -q`: 51 passed.

**Một lỗi đã tìm và sửa**:
- *Lỗi*: ban đầu "còn" nằm trong danh sách ranh giới mệnh đề. Với câu "giờ mình đang ở Huế chứ **không còn** ở Đà Nẵng" (conv-03), phần trước "Đà Nẵng" bị cắt thành " ở " và mất chữ "không", nên hồ sơ ghi nơi ở là Đà Nẵng.
- *Cách phát hiện*: chạy extraction lần lượt trên toàn bộ dataset và in hồ sơ sau mỗi conversation.
- *Cách sửa*: bỏ "còn" khỏi ranh giới, đồng thời siết tín hiệu khẳng định thành "đứng ngay trước địa danh/nghề".
- *Kiểm lại*:
  - Hồ sơ sau conv-03 là Huế, và autograder CP3 pass.
  - Mutation test: chép repo ra thư mục tạm và đưa lại lỗi. Ban đầu test cá nhân **không** bắt được, vì câu đính chính trong test đặt địa danh mới ở sau. Tôi bổ sung câu "giờ tôi ở Cần Thơ chứ không còn ở Vinh"; sau đó bản có lỗi cho `1 failed, 3 passed`, còn code thật cho `4 passed`.

## Bonus và tự đánh giá

Không thực hiện bonus (B1 confidence threshold, B2 decay, B3 live mode).

| Mã | Tiêu chí | Tối đa | Tự chấm | Ghi chú |
|---|---|---:|---:|---|
| C1 | Estimator | 5 | 5 | dùng chung, test `cp1` |
| C2 | CRUD + đường dẫn | 10 | 10 | test CRUD/isolation/path |
| C3 | Compact | 15 | 14 | summary kế thừa fact; notes mất chi tiết nội dung dài |
| C4 | Baseline + counter | 10 | 10 | |
| C5 | Persistent recall | 15 | 15 | |
| C6 | Correction/nhiễu/tách user | 10 | 9 | heuristic phụ thuộc danh sách địa danh/nghề |
| C7 | Định nghĩa chỉ số | 10 | 9 | quality là heuristic đơn giản |
| C8 | Giao thức benchmark | 10 | 10 | test spy pass, chạy lại cho output giống hệt |
| C9 | Test cá nhân | 5 | 5 | có mutation check |
| C10 | Báo cáo + bằng chứng | 10 | 9 | |
| | **Tổng** | **100** | **96** | bonus: 0/10 |

## AI, tài liệu tham khảo và khó khăn

- **Công cụ AI**: Claude Code (Anthropic) được dùng để đọc đề, đề xuất thiết kế, viết phần lớn code CP1–CP4, bốn test cá nhân và bản nháp báo cáo này.
- **Cách tôi kiểm chứng**:
  - Chạy autograder theo từng nhóm `cp1` → `cp4`.
  - Chạy extraction trên toàn bộ dataset và các câu tự đặt ngoài dataset, đọc hồ sơ sau từng conversation.
  - Chạy benchmark hai lần và `diff`.
  - Mutation test cho test cá nhân.
  - Đối chiếu các con số trong báo cáo với log trong `lab/results/`.
- **Nguồn tham khảo**: tài liệu trong repo đề (`docs/contracts.md`, `docs/student_guide.md`, `docs/CHECKPOINTS.md`, `docs/RUBRIC.md`) và helper `lab/src/vi_text.py`.
- **Khó khăn**:
  - Phân biệt nơi ở thật với nơi đi họp, nghề thật với câu đùa, chỉ bằng regex trên tiếng Việt. Từ tiếng Việt không dấu như "sang", "nghe" dễ bị nhận nhầm là từ tiếng Anh.
  - Chọn chính sách gộp hay ghi đè cho `response_style`.
  - Hiểu vì sao Advanced lại tốn prompt hơn ở bảng Standard.
- **Quyết định tự giải thích được**: tách ba lớp memory; dùng chung responder để so sánh công bằng; khóa compact theo `user::thread`; chọn quality heuristic; dùng state tạm cho mỗi suite.
