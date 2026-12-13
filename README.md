# Bảng Tin Sự Kiện

Website cá nhân, phi thương mại giúp tổng hợp các **sự kiện** đáng chú ý từ nhiều nguồn báo chí và tổ chức uy tín trong nước và quốc tế, tự động gom các bài viết cùng nói về một chuyện thành một thẻ duy nhất, biên tập ngắn gọn bằng tiếng Việt và chỉ cập nhật khi có diễn biến mới.

---

## 1. Cách hoạt động ngắn gọn

1. **Thu thập (`pipeline/collect.py`)**: Đọc RSS chính thức (VnExpress, Tuổi Trẻ, Thanh Niên, Dân trí, VietnamPlus, BBC, Al Jazeera, NPR, CNBC, Nature, Science, WHO, Ars Technica, The Verge, TechCrunch), cộng thêm Hacker News (tín hiệu công nghệ) và The Guardian Open Platform (nếu có khóa API).
2. **Loại trùng & sơ tuyển (`normalize.py`)**: Chuẩn hóa URL (bỏ `utm_*`, `fbclid`...), bỏ bài đã xử lý trong `data/cache/seen.json`, lọc tin khuyến mãi/quảng cáo. Nếu không có bài mới thì **dừng ngay và không gọi AI**.
3. **Gom nhóm theo ngữ nghĩa (`embed.py`, `cluster.py`)**: Dùng Gemini embedding đa ngôn ngữ (`gemini-embedding-001`) để nhận ra bài tiếng Việt và tiếng Anh cùng nói về một sự kiện. Các cặp ở vùng lưng chừng được đưa vào **1 lần gọi LLM phân xử**.
4. **Đếm nguồn độc lập & xếp hạng (`rank.py`)**: Phát hiện bài đăng lại từ hãng tin (Reuters/AP/AFP/TTXVN...), giữ sự kiện có nguồn xác nhận, chấm điểm kết hợp giữa đánh giá AI (thang 1–5) và công thức code (số nguồn độc lập, độ uy tín nguồn, độ mới).
5. **Biên tập & kiểm chứng (`extract.py`, `llm.py`, `verify.py`)**: Chỉ trích xuất toàn văn cho tối đa 3 sự kiện nổi bật nhất, biên tập trong **1 lần gọi LLM**, rồi kiểm tra bằng code xem mọi con số và tên riêng có khớp nguồn hay không trước khi lưu file.
6. **Hiển thị tĩnh (`index.html`, `styles.css`, `app.js`)**: GitHub Pages phục vụ trang web sáng, tối giản, đọc nhanh trên điện thoại. Trạng thái “Đã đọc” lưu ngay trên trình duyệt hiện tại (`localStorage`) theo `id + last_updated_at`, nên khi sự kiện có diễn biến mới sẽ tự hiện lại là chưa đọc.

---

## 2. Hướng dẫn triển khai từng bước (cho người không chuyên)

### Bước 1: Tạo repository trên GitHub và đưa mã nguồn lên
1. Đăng nhập GitHub và tạo một repository mới (có thể để **Public** để dùng GitHub Pages miễn phí; nếu để Private cần gói GitHub hỗ trợ Pages).
2. Tải toàn bộ thư mục mã nguồn của dự án này lên nhánh `main`.

### Bước 2: Lấy API Key miễn phí
1. **Gemini API Key (Bắt buộc)**:
   - Truy cập [Google AI Studio](https://aistudio.google.com/), đăng nhập tài khoản Google.
   - Chọn **Get API key** → **Create API key** → sao chép mã khóa.
2. **OpenRouter API Key (Tùy chọn – dự phòng)**:
   - Đăng ký tại [OpenRouter](https://openrouter.ai/), tạo API key trong mục **Keys**. Dùng dự phòng khi Gemini gặp sự cố hoặc hết hạn mức trong ngày.
3. **Guardian API Key (Tùy chọn)**:
   - Đăng ký khóa Developer phi thương mại tại [The Guardian Open Platform](https://openplatform.theguardian.com/access/). Nếu không có khóa này, hệ thống tự động bỏ qua nguồn Guardian và vẫn chạy bình thường.

### Bước 3: Thêm GitHub Secrets
Trong repository GitHub của bạn:
1. Vào **Settings** → **Secrets and variables** → **Actions**.
2. Nhấn **New repository secret** và thêm:
   - `GEMINI_API_KEY` *(bắt buộc)*
   - `OPENROUTER_API_KEY` *(tùy chọn)*
   - `GUARDIAN_API_KEY` *(tùy chọn)*

> **Bảo mật**: Tuyệt đối không dán API key vào mã nguồn, `config/settings.json` hay file `index.html`.

### Bước 4: Bật GitHub Actions và quyền ghi
1. Vào tab **Actions** của repository → bật workflow nếu được hỏi.
2. Vào **Settings** → **Actions** → **General** → kéo xuống mục **Workflow permissions**.
3. Chọn **Read and write permissions** rồi nhấn **Save** (workflow đã khai báo sẵn `permissions: contents: write` để tự lưu `data/` và `logs/`).

### Bước 5: Bật GitHub Pages
1. Vào **Settings** → **Pages**.
2. Ở mục **Build and deployment** → Source: chọn **Deploy from a branch**.
3. Branch: chọn `main` và thư mục `/ (root)`, rồi nhấn **Save**.
4. Chờ 1–2 phút, GitHub sẽ hiện đường dẫn website của bạn (dạng `https://<tên-tài-khoản>.github.io/<tên-repo>/`).

### Bước 6: Chạy thử thủ công lần đầu
1. Vào tab **Actions** → chọn workflow **Cập nhật Bảng Tin Sự Kiện**.
2. Nhấn nút **Run workflow** → chọn nhánh `main` → **Run workflow**.
3. Chờ tiến trình hoàn tất (khoảng 1–2 phút). Kiểm tra các file đã được cập nhật trong repo:
   - `data/events.json`
   - `data/history/YYYY-MM-DD.json`
   - `logs/latest-run.json` (xem thống kê nguồn chạy tốt/lỗi, số bài thu thập, model đã dùng).
4. Mở đường dẫn GitHub Pages ở Bước 5 để xem bảng tin.

---

## 3. Tùy chỉnh cấu hình

Mọi thông số quan trọng được gom vào 2 file trong thư mục `config/`:

- **`config/sources.json`**:
  - Bật/tắt một nguồn: đổi `"enabled": true` thành `false` (hoặc ngược lại).
  - Thêm nguồn RSS mới: thêm object với `id`, `name`, `type: "rss"`, `url`, `topic` (thuộc 8 chủ đề chuẩn), `language`, `tier` (`primary | wire | quality | aggregator | community`), `max_items`.
- **`config/settings.json`**:
  - Đổi model AI trong mục `"models"` (`text_primary`, `embedding`, `text_fallback`).
  - Đổi số lượng sự kiện tối đa mỗi lượt (`max_events_per_run`), số tin mỗi chủ đề (`max_per_topic`), ngưỡng điểm tối thiểu (`min_score`), số giờ hiển thị (`display_window_hours`).
- **Đổi giờ chạy tự động**:
  - Mở file `.github/workflows/update_news.yml`, sửa các dòng `cron` (lưu ý GitHub Actions dùng giờ **UTC**, trừ đi 7 tiếng so với giờ Việt Nam).

---

## 4. Hiệu chỉnh ngưỡng gom nhóm sự kiện (`tools/calibrate.py`)

Ngưỡng mặc định trong `config/settings.json` (`similarity_same_event: 0.80`, `similarity_ambiguous_low: 0.70`) chỉ là điểm khởi điểm. Khi chạy với dữ liệu thực tế:

1. Bạn có thể thêm các cặp bài báo thật (cùng sự kiện hoặc khác sự kiện) vào `tests/labeled_pairs.json`.
2. Chạy lệnh kiểm tra phân bố độ tương đồng:
   ```bash
   export GEMINI_API_KEY="khóa-của-bạn"
   python tools/calibrate.py --mode semantic
   ```
   *(Hoặc chạy `python tools/calibrate.py --mode lexical` nếu chưa đặt khóa API.)*
3. Điều chỉnh `similarity_same_event` và `similarity_ambiguous_low` trong `config/settings.json` dựa trên báo cáo phân bố in ra.

---

## 5. Danh sách nguồn đã kiểm tra

- **Nguồn hoạt động (đã kiểm tra thực tế HTTP 200 & phân tích XML/JSON)**:
  - Tiếng Việt: VnExpress (Tin mới, Số hóa, Khoa học, Kinh doanh, Sức khỏe, Giáo dục, Thế giới), Tuổi Trẻ (Tin mới, Công nghệ, Kinh doanh, Sức khỏe, Giáo dục), Thanh Niên, Dân trí, VietnamPlus (Tin mới, Kinh tế, Thế giới — lưu ý máy chủ nén gzip).
  - Quốc tế & Khoa học: WHO News, Nature (RDF/RSS 1.0), Science (RDF/RSS 1.0), ScienceDaily (`aggregator` – chỉ làm tín hiệu phụ), BBC (World, Technology, Health, Science), Al Jazeera, CNBC, The Verge, Ars Technica, TechCrunch, Hacker News API (`community` – chỉ làm tín hiệu công nghệ).
  - Tùy chọn: The Guardian Open Platform API (chỉ chạy khi có `GUARDIAN_API_KEY`).
- **Nguồn đã loại / tắt mặc định và lý do**:
  - **Reuters (`feeds.reuters.com`)**: Ngừng cung cấp RSS công khai (lỗi kết nối/502 khi kiểm tra thực tế).
  - **NPR (`feeds.npr.org/1001/rss.xml`)**: Tắt mặc định (`enabled: false`) vì trả mã `HTTP 403 Forbidden` với User-Agent thu thập tự động khi kiểm tra thực tế.
  - **NewsData.io / GNews / NewsAPI**: Không dùng làm nguồn chính vì gói miễn phí thường trễ nhiều giờ.

---

## 6. Xử lý lỗi thường gặp & lưu ý gói miễn phí

- **Lịch chạy không đúng từng phút**: GitHub Actions `schedule` có thể trễ 10–30 phút vào giờ cao điểm.
- **Workflow tự tạm dừng sau 60 ngày**: Theo chính sách GitHub, nếu repository không có commit nào trong 60 ngày, workflow chạy theo lịch sẽ bị tạm tắt. Khi gặp cảnh báo vàng ở tab **Actions**, bạn chỉ cần nhấn **Enable workflow** để bật lại.
- **Hết hạn mức miễn phí (HTTP 429)**:
  - Gemini Free Tier áp dụng giới hạn RPM/TPM/RPD theo Google Cloud Project và có thể thay đổi theo chính sách của Google.
  - OpenRouter miễn phí (`openrouter/free` hoặc model `:free`) có giới hạn mặc định 20 yêu cầu/phút và 50 yêu cầu/ngày cho tài khoản chưa nạp credit; **các lần thử lỗi vẫn bị tính vào hạn mức ngày**. Do đó pipeline đã giới hạn cứng `openrouter_max_calls_per_run = 4` và tối đa 2 lần thử lại.
  - Guardian Developer Key giới hạn 1 yêu cầu/giây, 500 yêu cầu/ngày và chỉ dùng cho mục đích phi thương mại, cần ghi rõ nguồn The Guardian kèm liên kết bài gốc.
  - Chính sách và hạn mức của GitHub, Gemini, OpenRouter, Guardian có thể thay đổi theo thời gian; dự án này chỉ dùng cho mục đích cá nhân, phi thương mại.
- **Website báo “Lượt cập nhật gần nhất gặp lỗi”**: Mở `logs/latest-run.json` trên GitHub để xem trường `errors` và `sources.failures`. Trong thời gian chờ sửa, dữ liệu ổn định cũ vẫn được giữ nguyên.

---

## 7. Kiểm thử tự động

Chạy kiểm thử đơn vị tại thư mục gốc:
```bash
pytest
# hoặc (không cần cài pytest):
python3 -m unittest discover -s tests
```

---

## 8. Đề xuất cho phiên bản sau

*(Các tính năng dưới đây cố ý chưa đưa vào phiên bản hiện tại để giữ hệ thống đơn giản, miễn phí và dễ bảo trì)*:
- Lưu trữ đồng bộ trạng thái đã đọc giữa nhiều thiết bị.
- Tìm kiếm toàn văn trong lịch sử nhiều tháng.
- Tóm tắt giọng nói (TTS) cho bản tin sáng.
- Đánh giá phản hồi người dùng để cá nhân hóa trọng số chủ đề.
