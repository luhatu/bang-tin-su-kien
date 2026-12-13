# Bảng Tin Sự Kiện

Website cá nhân, phi thương mại giúp tổng hợp các **sự kiện** đáng chú ý từ nhiều nguồn báo chí và tổ chức uy tín trong nước và quốc tế, tự động gom các bài viết cùng nói về một chuyện thành một thẻ duy nhất, biên tập ngắn gọn bằng tiếng Việt và chỉ cập nhật khi có diễn biến mới.

---

## 1. Cách hoạt động & Lược đồ dữ liệu v2

1. **Thu thập (`pipeline/collect.py`)**: Đọc RSS chính thức (VnExpress, Tuổi Trẻ, Thanh Niên, Dân trí, VietnamPlus, BBC, Al Jazeera, CNBC, Nature, Science, WHO, Ars Technica, The Verge, TechCrunch), cộng thêm Hacker News (tín hiệu công nghệ) và The Guardian Open Platform (nếu có `GUARDIAN_API_KEY`).
2. **Loại trùng & kiểm tra URL bài viết (`normalize.py`, `verify.py`)**: Chuẩn hóa URL (bỏ `utm_*`, `fbclid`...), bắt buộc URL `https://` ở cấp bài viết cụ thể (loại URL trang chủ `/` và URL ngoài tập đã thu thập trong lượt chạy), bỏ bài đã xử lý trong `data/cache/seen.json` và lọc tin khuyến mãi. Nếu không có bài mới thì **dừng ngay và không gọi AI**.
3. **Kiểm tra mô hình khi khởi động (`embed.py`, `llm.py`)**: Thử nhanh mô hình văn bản và embedding được khai báo trong `config/settings.json` trước khi chạy bước nặng. Nếu mô hình chính lỗi/ngừng hỗ trợ, pipeline ghi cảnh báo cấu hình vào log và tự chuyển sang mô hình dự phòng; nếu mọi mô hình đều lỗi, lượt chạy dừng với `status: "failed"` và **giữ nguyên `data/events.json` cũ**.
4. **Gom nhóm ngữ nghĩa & phát hiện dẫn lại (`embed.py`, `cluster.py`)**: Dùng Gemini embedding đa ngôn ngữ (`gemini-embedding-2`, dự phòng `gemini-embedding-001`) để nhận ra bài tiếng Việt và tiếng Anh cùng nói về một sự kiện. Các cặp ở vùng lưng chừng được đưa vào tối đa **1 lần gọi LLM phân xử**. Bài viết dẫn lại từ hãng tin hoặc nguồn khác trong cụm được gắn `syndicated_from` và không đếm trùng vào `independent_source_count`.
5. **Xếp hạng & Tin đáng chú ý khác (`rank.py`)**: Đánh giá trong tối đa **1 lần gọi LLM**, kết hợp với công thức code. Các cụm đạt điểm nhưng vượt hạn mức `max_events_per_run` hoặc `max_per_topic` được đưa vào mục `also_noted` (tối đa 10 mục) **không tốn thêm lần gọi LLM**.
6. **Biên tập chi tiết & Kiểm chứng (`extract.py`, `llm.py`, `verify.py`)**: Trích xuất toàn văn cho tối đa 3 sự kiện nổi bật nhất, biên tập trong **1 lần gọi LLM** (tổng tối đa **3 lần gọi LLM mỗi lượt chạy**) theo lược đồ v2 gồm `detail`, `background`, `what_to_watch`, `key_facts` (kèm `source_url` đối chiếu đúng bài nguồn), `corroboration_note`, và `angle`/`snippet` (≤ 25 từ) cho từng nguồn.
7. **Hiển thị tĩnh (`index.html`, `styles.css`, `app.js`)**: Trạng thái khởi tạo là `not_run` (chưa có dữ liệu thật cho tới khi chạy GitHub Actions). Muốn xem giao diện thử nghiệm, mở website với tham số `?demo=1` để nạp `data/sample/events.sample.json` (hiển thị biểu ngữ cảnh báo dữ liệu mẫu). Trạng thái “Đã đọc” lưu cục bộ trong `localStorage` của trình duyệt.

### Ý nghĩa nhãn xác nhận (`confidence`)
- **`primary_source` (“Có nguồn gốc chính thức”)**: Có ít nhất một nguồn `primary` (như WHO, Nature, Science). Nhãn này chỉ xác định nguồn gốc tài liệu, không mặc định là đã kiểm chứng độc lập toàn bộ.
- **`multi_source` (“Nhiều nguồn độc lập”)**: Có từ **2 nguồn độc lập trở lên** không phải bài dẫn lại (`syndicated_from == null`).
- **`single_source` (“Một nguồn, chưa xác nhận chéo”)**: Chỉ có 1 nguồn độc lập tính đến thời điểm cập nhật.

---

## 2. Lựa chọn mô hình AI & Lý do kỹ thuật

Mọi tên mô hình được khai báo tập trung tại `config/settings.json` (không gán cứng trong mã Python), dựa trên danh sách mô hình hiện hành của Gemini API (`ai.google.dev/gemini-api/docs/models` & `deprecations`):

- **Văn bản chính (`text_primary`): `gemini-4-hydrogen`**
  - *Lý do*: `gemini-2.5-flash` đã ngừng hỗ trợ/nghỉ hưu (từ 01/12/2026) nên không dùng trong cấu hình mới. `gemini-4-hydrogen` là mô hình tạo văn bản phổ thông thế hệ hiện hành, tốc độ nhanh, hỗ trợ JSON có cấu trúc và tương thích gói miễn phí.
- **Dự phòng cùng hệ Gemini (`text_gemini_fallback`): `gemini-3.5-flash-lite`**
  - *Lý do*: Khi `gemini-4-hydrogen` gặp sự cố tạm thời hoặc giới hạn tại thời điểm kiểm tra khởi động, pipeline tự động chuyển sang `gemini-3.5-flash-lite` (mô hình nhẹ hiện hành của dòng Gemini 3.5).
- **Dự phòng khác nhà cung cấp (`text_fallback`): `openrouter/free`**
  - *Lý do*: Dự phòng khi `GEMINI_API_KEY` hết hạn mức trong ngày hoặc dịch vụ Gemini gián đoạn.
- **Embedding đa ngôn ngữ (`embedding`): `gemini-embedding-2`** *(dự phòng: `gemini-embedding-001`)*
  - *Lý do*: `gemini-embedding-2` là mô hình embedding đa ngôn ngữ hiện hành hỗ trợ thu gọn chiều vector (`512` chiều) qua Matryoshka giúp giảm dung lượng lưu trữ `seen.json`; giữ `gemini-embedding-001` làm phương án dự phòng nếu khu vực/tài khoản chưa mở `gemini-embedding-2`.

---

## 3. Hướng dẫn triển khai từng bước (cho người không chuyên)

### Bước 1: Tạo repository trên GitHub và đưa mã nguồn lên
1. Đăng nhập GitHub và tạo một repository mới (**Public** để dùng GitHub Pages miễn phí).
2. Tải file `.zip` mã nguồn từ liên kết **Tải mã nguồn (.zip)** trên giao diện (hoặc chạy `python tools/make_zip.py` ở máy cá nhân) và giải nén, đưa toàn bộ nội dung lên nhánh `main` của repo.
   - *Lưu ý*: Không đưa dữ liệu mẫu (`data/sample/`) vào `data/events.json` thật; trạng thái mặc định ban đầu của repo sạch là `"last_run_status": "not_run"`.

### Bước 2: Lấy API Key miễn phí
1. **Gemini API Key (Bắt buộc)**:
   - Truy cập [Google AI Studio](https://aistudio.google.com/), đăng nhập tài khoản Google → **Get API key** → **Create API key**.
2. **OpenRouter API Key (Tùy chọn – dự phòng)**:
   - Tạo tài khoản tại [OpenRouter](https://openrouter.ai/) → mục **Keys** → tạo key mới.
3. **Guardian API Key (Tùy chọn)**:
   - Đăng ký khóa Developer phi thương mại tại [The Guardian Open Platform](https://openplatform.theguardian.com/access/).

### Bước 3: Thêm GitHub Secrets
Trong repository GitHub:
1. Vào **Settings** → **Secrets and variables** → **Actions**.
2. Chọn **New repository secret** và thêm:
   - `GEMINI_API_KEY` *(bắt buộc)*
   - `OPENROUTER_API_KEY` *(tùy chọn)*
   - `GUARDIAN_API_KEY` *(tùy chọn)*

> **Bảo mật**: Tuyệt đối không dán API key vào mã nguồn, `config/settings.json`, `index.html` hoặc file `.env` đẩy lên Git.

### Bước 4: Bật GitHub Actions và quyền ghi
1. Vào tab **Actions** → bật workflow nếu được yêu cầu.
2. Vào **Settings** → **Actions** → **General** → **Workflow permissions**.
3. Chọn **Read and write permissions** rồi nhấn **Save**.

### Bước 5: Bật GitHub Pages
1. Vào **Settings** → **Pages**.
2. Mục **Build and deployment** → Source: chọn **Deploy from a branch**.
3. Branch: chọn `main` và thư mục `/ (root)` → nhấn **Save**.

### Bước 6: Chạy thủ công lần đầu & Kiểm tra log
1. Khi mới tải lên, trang web sẽ hiển thị thông báo trống: *“Chưa có lượt cập nhật nào. Chạy GitHub Actions để lấy tin.”* (bạn có thể mở thêm `?demo=1` ở cuối URL để xem thử giao diện mẫu).
2. Để lấy tin thật lần đầu: vào tab **Actions** → chọn workflow **Cập nhật Bảng Tin Sự Kiện** → nhấn **Run workflow** → chọn nhánh `main` → **Run workflow**.
3. Sau 1–2 phút workflow chạy xong, mở các file sau trên GitHub để kiểm tra:
   - **`logs/latest-run.json`**: kiểm tra `status` (`published | no_change | failed`), `sources.succeeded`, `sources.failures` (nếu có nguồn lỗi), `collected_count`, `llm_calls`, `models_used`, và mảng `recent_runs` (lưu lịch sử tối đa 20 lượt gần nhất).
   - **`data/events.json`**: kiểm tra `last_run_status`, `events` và `also_noted`.
   - **`data/history/YYYY-MM-DD.json`**: ảnh chụp bảng tin theo ngày (giờ Việt Nam).
4. Tải lại đường dẫn GitHub Pages (không kèm `?demo=1`) để xem bảng tin thật.

---

## 4. Đóng gói mã nguồn an toàn (`tools/make_zip.py`)

Khi muốn tạo bản `.zip` sạch để chia sẻ hoặc tải lên GitHub:
```bash
python3 tools/make_zip.py
```
Script tự động tạo `downloads/bang-tin-su-kien.zip` với các bảo vệ:
- Loại trừ `.env`, `.env.*` (trừ `.env.example`), `.git`, `node_modules`, `dist`, `__pycache__`, `*.pyc`, `data/cache/seen.json` và thư mục `downloads/`.
- Quét toàn bộ file đầu vào để phát hiện chuỗi API key / Private key; nếu phát hiện dấu hiệu khóa bí mật, script **dừng với mã lỗi khác 0 và không tạo file zip**.

---

## 5. Tùy chỉnh cấu hình & Hiệu chỉnh ngưỡng

- **`config/sources.json`**: Bật/tắt nguồn bằng `"enabled": true | false` hoặc thêm nguồn RSS mới (8 chủ đề chuẩn).
- **`config/settings.json`**: Tùy chỉnh tên model (`models`), ngưỡng gộp cụm (`similarity_same_event`, `similarity_ambiguous_low`), hạn mức sự kiện (`max_events_per_run`, `max_per_topic`, `max_also_noted`), cảnh báo dữ liệu cũ (`stale_warning_hours: 24`).
- **`.github/workflows/update_news.yml`**: Sửa lịch `cron` (giờ UTC, trừ 7 tiếng so với giờ Việt Nam).
- **`tools/calibrate.py`**: Hiệu chỉnh ngưỡng gom nhóm dựa trên `tests/labeled_pairs.json`.

---

## 6. Danh sách nguồn đã kiểm tra

- **Hoạt động thực tế (HTTP 200 & đọc XML/JSON)**: VnExpress, Tuổi Trẻ, Thanh Niên, Dân trí, VietnamPlus (lưu ý máy chủ trả XML nén gzip), WHO News, Nature (RDF/RSS 1.0), Science (RDF/RSS 1.0), ScienceDaily (`aggregator`), BBC, Al Jazeera, CNBC, The Verge, Ars Technica, TechCrunch, Hacker News API (`community`), The Guardian Open Platform API (khi có `GUARDIAN_API_KEY`).
- **Tắt / Loại mặc định**: Reuters (`feeds.reuters.com` – lỗi 502), NPR (`feeds.npr.org/1001/rss.xml` – HTTP 403 Forbidden với trình thu thập tự động).

---

## 7. Kiểm thử tự động

Chạy toàn bộ kiểm thử bằng `pytest` hoặc Python chuẩn:
```bash
pytest
# hoặc:
python3 -m unittest discover -s tests -v
```
