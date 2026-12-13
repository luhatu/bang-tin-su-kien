# PROMPT XÂY DỰNG WEBSITE “BẢNG TIN SỰ KIỆN” (PHIÊN BẢN 2)
## Tổng hợp tin quan trọng đa lĩnh vực – cập nhật nhiều lần mỗi ngày – lọc trùng theo ý nghĩa – dùng API miễn phí

Bạn là kỹ sư phần mềm full-stack senior, có kinh nghiệm về thu thập dữ liệu RSS/API, xử lý ngôn ngữ tự nhiên (embedding, phân cụm), tự động hóa bằng GitHub Actions, tích hợp LLM API và thiết kế website tĩnh.

Hãy xây dựng hoàn chỉnh một website **dùng cá nhân, phi thương mại**, tên tạm thời **“Bảng Tin Sự Kiện”**. Hệ thống tự động thu thập tin từ các nguồn đáng tin cậy, **gom các bài cùng nói về một sự kiện thành một thẻ duy nhất**, chọn ra vài sự kiện quan trọng nhất trên nhiều lĩnh vực, biên tập thành bản tin tiếng Việt ngắn gọn, và **cập nhật khi sự kiện có diễn biến mới** thay vì lặp lại tin cũ.

Hãy triển khai sản phẩm thực tế, không chỉ đưa ra bản thiết kế hoặc mã minh họa.

---

# 0. NGUYÊN TẮC ƯU TIÊN

- Miễn phí hoặc gần như miễn phí; không server riêng, không database, không backend thường trực.
- **Đơn vị dữ liệu là SỰ KIỆN, không phải bài báo.** Nhiều bài về cùng một chuyện = một sự kiện với nhiều nguồn.
- **Chất lượng và độ mới quan trọng hơn số lượng.** Ngày/lượt chạy nào không có sự kiện đạt chuẩn thì không ép tạo tin.
- **Không bịa, không suy diễn.** Phân biệt dữ kiện trong nguồn, nhận định của tác giả và phần giải thích của AI.
- Dùng AI tiết kiệm: tối đa **3 lần gọi LLM mỗi lượt chạy**, và không gọi khi không có gì mới.
- Đơn giản, dễ bảo trì, không over-engineer. Không tự ý thêm tính năng ngoài phạm vi (xem mục 15).
- Giao diện sáng, tối giản, dễ đọc trên điện thoại.

---

# 1. KIẾN TRÚC VÀ CÔNG NGHỆ

1. **GitHub Repository:** mã nguồn + dữ liệu JSON.
2. **GitHub Actions:** chạy theo lịch 3 lần/ngày và chạy thủ công.
3. **Python 3.11+** cho pipeline xử lý.
4. **Nguồn đầu vào:**
   - RSS trực tiếp từ báo/tổ chức (nguồn chính, gần thời gian thực).
   - **Guardian Open Platform API** (tùy chọn, có toàn văn; cần `GUARDIAN_API_KEY`).
   - **Hacker News API** (không cần khóa; chỉ là tín hiệu cho mảng công nghệ).
   - **GDELT DOC 2.0** (không cần khóa; tùy chọn, mặc định TẮT; chỉ là tín hiệu phụ để ước lượng số hãng tin đưa cùng sự kiện).
5. **Gemini API:** mô hình chính cho (a) embedding, (b) đánh giá/phân xử, (c) biên tập.
6. **OpenRouter:** dự phòng cho bước LLM sinh văn bản (không dùng cho embedding) khi Gemini lỗi, hết hạn mức hoặc trả kết quả không hợp lệ.
7. **GitHub Pages:** lưu trữ website tĩnh.
8. **JSON** trong repo làm kho dữ liệu; **localStorage** chỉ lưu trạng thái “đã đọc” trên trình duyệt hiện tại.

Không dùng framework nặng. Frontend dùng HTML/CSS/JavaScript thuần.

## 1.1. Cấu trúc repository đề xuất

```text
bang-tin-su-kien/
├── index.html
├── styles.css
├── app.js
├── requirements.txt
├── pipeline/
│   ├── main.py              # điều phối toàn bộ quy trình
│   ├── collect.py           # RSS, Guardian, Hacker News
│   ├── normalize.py         # chuẩn hóa URL, thời gian, văn bản
│   ├── embed.py             # embedding + cache
│   ├── cluster.py           # gom nhóm, khớp với sự kiện đang có
│   ├── rank.py              # tính điểm trong code
│   ├── llm.py               # Gemini + OpenRouter, parse/validate JSON
│   ├── extract.py           # trích xuất toàn văn (Trafilatura)
│   ├── verify.py            # kiểm tra số liệu/tên riêng so với nguồn
│   └── store.py             # đọc/ghi JSON an toàn, ghi nguyên tử
├── config/
│   ├── sources.json
│   └── settings.json
├── data/
│   ├── events.json          # các sự kiện đang hoạt động (frontend đọc file này)
│   ├── history/
│   │   └── YYYY-MM-DD.json  # ảnh chụp bảng tin cuối mỗi ngày
│   └── cache/
│       └── seen.json        # bài đã xử lý + embedding (không dành cho frontend)
├── logs/
│   └── latest-run.json
├── tests/
│   ├── labeled_pairs.json   # cặp bài cùng/khác sự kiện để hiệu chỉnh ngưỡng
│   └── test_*.py
├── tools/
│   └── calibrate.py         # in phân bố độ tương đồng của các cặp đã gắn nhãn
├── .github/workflows/
│   └── update_news.yml
├── .gitignore
└── README.md
```

Có thể điều chỉnh cấu trúc nếu có lý do kỹ thuật rõ ràng, nhưng phải giữ đơn giản và dễ hiểu.

---

# 2. RÀ SOÁT TÀI LIỆU HIỆN HÀNH (BẮT BUỘC TRƯỚC KHI VIẾT MÃ)

Không được tự bịa endpoint, model ID, hạn mức hay điều khoản. Trước khi viết mã, kiểm tra tài liệu chính thức hiện hành về:

- Gemini API: endpoint sinh văn bản, endpoint embedding, model ID đang khả dụng, hỗ trợ JSON/structured output, hạn mức gói miễn phí (xem trong Google AI Studio), tùy chọn giảm số chiều vector và task type phù hợp cho so sánh tương đồng/phân cụm.
- OpenRouter: endpoint, danh sách model miễn phí (`:free`) đang hoạt động, hạn mức hiện hành (cần xác minh; thông tin tham khảo ban đầu là 20 yêu cầu/phút và 50 yêu cầu/ngày cho model `:free`, và **các lần thử lỗi vẫn bị tính vào hạn mức ngày**), cách model free trả JSON.
- Guardian Open Platform: endpoint, hạn mức, điều kiện sử dụng và yêu cầu ghi nguồn.
- Hacker News API và GDELT DOC 2.0: endpoint, giới hạn tần suất (tham khảo: GDELT khoảng 1 yêu cầu mỗi 5 giây; cần xác minh).
- GitHub Actions: giới hạn scheduled workflow, quyền `contents: write`, hành vi khi repo không hoạt động lâu.

Tên model và các hằng số phải nằm trong `config/settings.json`, không rải rác trong mã. Nêu ngắn gọn các rủi ro phát hiện được; không giả định rằng tài liệu cũ vẫn đúng.

---

# 3. NGUỒN THÔNG TIN

## 3.1. Cấu hình nguồn (`config/sources.json`)

Mỗi nguồn có tối thiểu:
- `name`, `type` (`rss` | `guardian` | `hackernews`), `url`, `topic`, `language`
- `tier`: mức tin cậy theo **loại nguồn**, không theo cảm tính:
  - `primary`: nguồn gốc/chính thức (WHO, cơ quan nhà nước, tạp chí khoa học, thông cáo chính thức).
  - `wire`: hãng tin (Reuters, AP, AFP, TTXVN/VietnamPlus nếu phù hợp).
  - `quality`: báo uy tín.
  - `aggregator`: trang tổng hợp, đăng lại thông cáo (ví dụ ScienceDaily), chỉ dùng như tín hiệu phụ.
  - `community`: cộng đồng (Hacker News) – **không bao giờ là nguồn xác nhận**, chỉ là tín hiệu quan tâm.
- `enabled`, `max_items`.

## 3.2. Nhóm chủ đề

Công nghệ & AI; Khoa học; Kinh tế & thị trường; Sức khỏe cộng đồng; Giáo dục; Xã hội & đời sống; Việt Nam; Quốc tế.

## 3.3. Nguồn gợi ý để KIỂM TRA (không phải danh sách đã xác nhận)

VnExpress, Tuổi Trẻ, Thanh Niên, Dân trí, VietnamPlus; The Verge, Ars Technica, TechCrunch; Nature, Science, WHO; BBC World, Al Jazeera, NPR, CNBC; Guardian (API); Hacker News.

- **Không giả định nguồn nào có RSS hoặc truy cập được.** (Ví dụ: Reuters có thể đã ngừng RSS công khai; phải kiểm tra thực tế.) Chỉ đưa nguồn hoạt động được vào cấu hình mặc định và ghi rõ nguồn nào đã loại và lý do.
- Ghi chú đặc điểm: TechCrunch/The Verge có thể lẫn tin đồn hoặc nội dung do doanh nghiệp cung cấp; ScienceDaily chủ yếu đăng lại thông cáo của trường đại học.
- Không thu thập từ trang chặn truy cập hoặc yêu cầu vượt biện pháp bảo vệ. Tôn trọng điều khoản và giới hạn truy cập từng nguồn.
- **Không dùng NewsData.io, GNews, NewsAPI làm nguồn chính** vì gói miễn phí thường trễ nhiều giờ, không phù hợp mục tiêu “mới”.

## 3.4. Quy tắc thu thập

- Khoảng thời gian mặc định 36 giờ ở lần chạy đầu tiên; các lần sau dựa trên cache `seen.json` để chỉ xử lý bài chưa thấy.
- Chuẩn hóa URL, bỏ tham số tracking.
- Bài không xác định được ngày xuất bản: đánh dấu `published_at: null`, xử lý thận trọng, không mặc định là mới.
- Lỗi một nguồn chỉ ghi nhận cho nguồn đó, không dừng toàn bộ tiến trình.
- Timeout hợp lý, retry có giới hạn, gửi User-Agent rõ ràng, không tải hàng loạt cả website.
- Với Hacker News: chỉ lấy bài có điểm cao hơn ngưỡng cấu hình và có liên kết ngoài; dùng như tín hiệu “cộng đồng quan tâm”, và nên chuyển sang bài gốc.

---

# 4. MÔ HÌNH DỮ LIỆU: SỰ KIỆN

## 4.1. `data/events.json`

Chứa các sự kiện còn hoạt động trong `retention_days` (mặc định 21–30 ngày). Frontend chỉ hiển thị sự kiện có cập nhật trong `display_window_hours` (mặc định 48).

```json
{
  "generated_at": "ISO-8601",
  "last_run_status": "published | no_change | failed",
  "events": [
    {
      "id": "evt_20261213_ab12cd",
      "topic": "Công nghệ & AI",
      "headline": "Tiêu đề tiếng Việt, trung lập",
      "summary": "1–2 câu cho thẻ rút gọn.",
      "detail": {
        "summary": "3–5 câu (chỉ có với sự kiện nổi bật nhất)",
        "key_points": ["...", "...", "..."],
        "why_it_matters": "..."
      },
      "importance": 4,
      "score": 78.5,
      "confidence": "official | multi_source | single_source",
      "independent_source_count": 3,
      "sources": [
        {
          "name": "Tên nguồn",
          "url": "https://...",
          "tier": "quality",
          "published_at": "ISO-8601",
          "role": "primary | supporting",
          "syndicated_from": null
        }
      ],
      "status": "new | updated | unchanged",
      "first_seen_at": "ISO-8601",
      "last_updated_at": "ISO-8601",
      "updates": [
        { "at": "ISO-8601", "note": "Diễn biến mới ngắn gọn", "source_url": "https://..." }
      ],
      "content_basis": "full_article | rss_description",
      "model_used": "model-id"
    }
  ]
}
```

- `detail` có thể là `null` đối với sự kiện thứ yếu.
- Không đưa API key, embedding hay dữ liệu nội bộ vào file này.

## 4.2. `data/cache/seen.json`

Lưu mỗi bài đã xử lý: hash URL chuẩn hóa, tiêu đề, `first_seen`, `event_id` (hoặc null), và **embedding đã làm tròn/giảm số chiều** để file nhỏ. Tự dọn các mục cũ hơn `retention_days`. Mục đích: không tính embedding lại, không xử lý lại bài cũ, giữ được “bộ nhớ” qua các lượt chạy.

## 4.3. `data/history/YYYY-MM-DD.json`

Ảnh chụp bảng tin cuối mỗi ngày (giờ Việt Nam). Không ghi đè lịch sử các ngày trước. Chạy lại trong cùng ngày thì cập nhật đúng file của ngày đó, không tạo bản trùng. Không commit nếu nội dung không đổi.

---

# 5. QUY TRÌNH XỬ LÝ MỖI LƯỢT CHẠY

Thực hiện đúng thứ tự sau. **Gom nhóm trước, xếp hạng theo nhóm; không xóa bài gần trùng sớm vì số nguồn độc lập là tín hiệu quan trọng.**

## Bước A – Thu thập
Đọc tất cả nguồn đang bật (mục 3.4). Ghi nhận số nguồn thành công/thất bại.

## Bước B – Chuẩn hóa và loại trùng chính xác
Chuẩn hóa URL; loại bài đã có trong `seen.json`. Nếu không còn bài mới → kết thúc với trạng thái `no_change`, **không gọi AI**.

## Bước C – Sơ tuyển không dùng AI
- Loại bài quá cũ hoặc thiếu tiêu đề/mô tả tối thiểu.
- Loại bài có dấu hiệu quảng cáo, khuyến mãi, thông cáo tiếp thị rõ ràng.
- Từ khóa chỉ dùng để sơ tuyển nhẹ, không làm tiêu chí quyết định.

## Bước D – Embedding
Tạo embedding cho tiêu đề + mô tả của bài mới, gom theo lô, lưu cache. Dùng embedding đa ngôn ngữ để nhận ra cùng sự kiện giữa tiếng Việt và tiếng Anh. Nếu embedding lỗi: chuyển sang phương án dự phòng so khớp từ vựng (tiêu đề, thực thể, số liệu bằng fuzzy matching), ghi `clustering_quality: "degraded"` vào log và thận trọng hơn khi tạo sự kiện mới. (Có thể thêm tùy chọn mô hình `sentence-transformers` chạy cục bộ qua cấu hình, nhưng không bắt buộc.)

## Bước E – Gom nhóm và khớp với sự kiện đang có
1. Gom các bài mới thành cụm theo độ tương đồng cosine **kèm ràng buộc cửa sổ thời gian** (các bài cách nhau quá xa không gom).
2. So từng cụm với các sự kiện trong `events.json` (so với vector đại diện của sự kiện).
3. Ba vùng quyết định, theo ngưỡng trong `settings.json`:
   - Tương đồng **cao** → cùng sự kiện.
   - Tương đồng **thấp** → sự kiện khác.
   - **Vùng lưng chừng** → đưa vào **một lần gọi LLM gộp** (“phân xử”) trả JSON: cặp nào cùng sự kiện, và nếu cùng thì có **diễn biến mới đáng kể** hay chỉ là bài đưa lại.
4. Cùng sự kiện + chỉ là bài đưa lại: gắn thêm nguồn vào sự kiện, không tạo thẻ mới, không tính là cập nhật. Cùng sự kiện + diễn biến mới đáng kể: đánh dấu sự kiện cần biên tập lại (`updated`). Khác sự kiện: sự kiện mới (`new`).
5. Ngưỡng ghi trong `settings.json` chỉ là giá trị khởi điểm. **Phải hiệu chỉnh** bằng `tools/calibrate.py` với `tests/labeled_pairs.json` (tối thiểu 30 cặp ví dụ gồm cả cặp Việt–Anh, cặp cùng chủ đề nhưng khác sự kiện, cặp cùng sự kiện nhưng diễn đạt khác). Hướng dẫn người dùng thêm cặp gắn nhãn từ dữ liệu thật trong README.

## Bước F – Phát hiện bài đăng lại và đếm nguồn độc lập
- Hai bài có nội dung gần như giống nhau (so khớp shingle/Jaccard trên mô tả hoặc đoạn đầu), hoặc ghi rõ lấy từ cùng một hãng tin (Reuters/AP/AFP…) → tính là **một nguồn độc lập**, ghi vào `syndicated_from`.
- `independent_source_count` chỉ đếm nguồn độc lập. Nguồn `community` và `aggregator` không được tính là xác nhận.
- Số nguồn nhiều **không** đồng nghĩa thông tin đúng; đây chỉ là một tín hiệu hỗ trợ.

## Bước G – Xếp hạng theo sự kiện
1. Một lần gọi LLM (gộp): với tối đa `max_clusters_for_ranking` (mặc định 25) cụm/sự kiện ứng viên, LLM chấm **thang rời rạc 1–5** cho:
   - Tầm quan trọng và giá trị thông tin.
   - Tính mới và mức đáng chú ý.
   - Mức ảnh hưởng đến con người/xã hội.
   kèm một câu lý do cho mỗi mục. Không chấm điểm 0–100, không tự cộng trọng số.
2. **Điểm tổng được tính bằng code** theo trọng số trong `settings.json`, kết hợp: điểm LLM, `independent_source_count`, tầng nguồn tốt nhất trong cụm (`primary` > `wire` > `quality` > `aggregator`), độ mới, và (nếu bật) tín hiệu GDELT. Hacker News chỉ cộng nhẹ cho mảng công nghệ.
3. Áp dụng:
   - Ngưỡng điểm tối thiểu (cấu hình được). Dưới ngưỡng thì không đăng.
   - **Hạn ngạch mềm theo chủ đề**: mỗi chủ đề tối đa `max_per_topic` (mặc định 2); chủ đề không có sự kiện đạt ngưỡng thì để trống.
   - Tổng tối đa `max_events_per_run` sự kiện mới/cập nhật (mặc định 8).
   - Phạt nội dung quảng cáo, thiếu dữ kiện, tiêu đề câu khách.

## Bước H – Trích xuất toàn văn có chọn lọc
Chỉ trích xuất toàn văn (Trafilatura) cho `fulltext_top_n` sự kiện cao điểm nhất (mặc định 3), từ bài gốc/nguồn có tầng cao nhất trong cụm. Các sự kiện khác dùng tiêu đề + mô tả RSS và ghi `content_basis: "rss_description"`.
- Timeout, giới hạn độ dài nội dung, không vượt paywall/đăng nhập.
- Không sao chép nguyên văn bài báo; chỉ tóm tắt bằng lời của AI.

## Bước I – Biên tập (một lần gọi LLM cho tất cả sự kiện)
Gửi danh sách sự kiện cần biên tập (mới hoặc có diễn biến mới) trong **một** yêu cầu, yêu cầu trả JSON hợp lệ. Với sự kiện cập nhật, cung cấp thêm bản tóm tắt cũ để AI chỉ viết **phần diễn biến mới** (`update_note`) và cập nhật `summary` nếu cần. Với mỗi sự kiện, AI trả về:
- `headline` (trung lập, không giật gân), `summary` (1–2 câu), `topic`.
- `detail` (3–5 câu, 3 ý chính, `why_it_matters`) **chỉ** cho `detail_top_n` sự kiện nổi bật nhất (mặc định 2).
- `update_note` nếu là cập nhật.
- `caveats`: hạn chế hoặc điều chưa xác minh.

Yêu cầu bắt buộc cho AI:
- Chỉ dùng thông tin có trong tài liệu đầu vào; không bổ sung dữ kiện từ bên ngoài.
- Giữ chính xác số liệu, ngày tháng, tên người, tổ chức, trích dẫn. Nếu nguồn mâu thuẫn hoặc thiếu ngữ cảnh, nêu hạn chế thay vì đoán.
- Phân biệt dữ kiện, nhận định của tác giả và giải thích của AI. Nếu chưa được xác minh thì dùng cách diễn đạt thận trọng.
- Văn phong tiếng Việt tự nhiên, ngắn gọn, không quảng cáo.

## Bước J – Kiểm soát chất lượng bằng code (không dùng AI)
1. Parse JSON an toàn; kiểm tra schema, kiểu dữ liệu, trường bắt buộc, giới hạn độ dài.
2. **Kiểm tra số liệu và thực thể**: mọi con số, phần trăm, ngày tháng và tên riêng trong `summary`/`detail` phải xuất hiện trong văn bản nguồn đã cung cấp (có chuẩn hóa định dạng số). Nếu không khớp: thử lại tối đa một lần kèm ghi chú lỗi; nếu vẫn sai thì hạ sự kiện xuống dạng chỉ hiển thị tiêu đề gốc + liên kết (đánh dấu rõ), hoặc loại bỏ. Không đăng nội dung chưa qua kiểm tra.
3. Sự kiện chỉ dựa trên mô tả RSS không được làm sự kiện có `detail`.
4. Gán `confidence`:
   - `official`: có nguồn `primary` xác nhận.
   - `multi_source`: từ 2 nguồn độc lập trở lên.
   - `single_source`: một nguồn độc lập; hiển thị nhãn “một nguồn, chưa xác nhận chéo”.

## Bước K – Ghi dữ liệu
Cập nhật `events.json`, snapshot ngày trong `history/`, `seen.json`, `logs/latest-run.json`. Ghi file theo kiểu nguyên tử (ghi file tạm rồi đổi tên). Dữ liệu không hợp lệ không được ghi đè dữ liệu đang tốt. Dọn các sự kiện/cache quá `retention_days`.

---

# 6. TÍCH HỢP AI VÀ QUẢN LÝ HẠN MỨC

- Tối đa **3 lần gọi LLM mỗi lượt chạy**: (1) phân xử cặp lưng chừng, (2) xếp hạng, (3) biên tập. Bỏ qua bước (1) nếu không có cặp lưng chừng. Không gọi bất kỳ LLM nào nếu không có bài mới phù hợp.
- Gemini là nhà cung cấp chính. Chỉ gọi OpenRouter khi Gemini lỗi, hết hạn mức hoặc trả kết quả không hợp lệ; không gọi cả hai khi Gemini đã trả kết quả hợp lệ.
- Timeout, retry với backoff, **tối đa 2–3 lần thử mỗi nhà cung cấp**, giới hạn `openrouter_max_calls_per_run` (mặc định 4). Tuyệt đối không lặp vô hạn: lỗi thử lại vẫn bị tính vào hạn mức miễn phí.
- Không giả định model miễn phí luôn ổn định hoặc luôn trả JSON đúng. Tên model đọc từ `config/settings.json`.
- Ghi lại tên model thực tế đã dùng. Giới hạn token đầu vào/đầu ra, cắt nội dung bài ở độ dài hợp lý.
- API key đọc từ biến môi trường: `GEMINI_API_KEY`, `OPENROUTER_API_KEY` (tùy chọn), `GUARDIAN_API_KEY` (tùy chọn). **Không hardcode key** trong mã, HTML, JSON, log hay repository. Thiếu key bắt buộc thì báo lỗi cấu hình rõ ràng và giữ nguyên dữ liệu cũ. Thiếu key tùy chọn thì tắt nguồn/tính năng tương ứng và ghi vào log.
- Cả hai nhà cung cấp lỗi: giữ nguyên `events.json` cũ, ghi `failed`.
- Không tuyên bố “miễn phí mãi mãi”; ghi rõ chính sách và hạn mức của GitHub, Gemini, OpenRouter, Guardian có thể thay đổi.

---

# 7. LỊCH CHẠY VÀ TỰ ĐỘNG HÓA

- 3 lần/ngày theo giờ Việt Nam (UTC+7), mặc định: **06:30, 12:30, 18:30**. GitHub Actions dùng cron UTC nên tương ứng `30 23 * * *`, `30 5 * * *`, `30 11 * * *`. Lịch có thể trễ; không cam kết chính xác từng phút.
- `workflow_dispatch` để chạy thủ công.
- `concurrency` chống hai tiến trình chạy đồng thời; `timeout-minutes` cho job.
- Quyền tối thiểu (`contents: write`). Chỉ commit khi dữ liệu thực sự thay đổi.
- **Không tạo vòng lặp commit**: workflow không được kích hoạt bởi chính commit dữ liệu của nó (chỉ `schedule` và `workflow_dispatch`, thêm cơ chế như `[skip ci]` nếu cần).
- Các bước: checkout → cài Python/dependencies (có cache pip) → chạy pipeline → kiểm tra JSON → commit/push nếu thay đổi → nếu lỗi, lưu log đủ để chẩn đoán nhưng không in bí mật.
- Hướng dẫn người dùng về việc GitHub có thể tạm dừng scheduled workflow khi repo không hoạt động lâu và cách kích hoạt lại.

---

# 8. WEBSITE

Website tĩnh, sáng, tối giản, dễ đọc, **đọc nhanh trên điện thoại**. Không làm giống trang báo điện tử nhiều cột.

## 8.1. Trang chính “Hôm nay”
1. Tên website, thời điểm cập nhật cuối, và cảnh báo nếu dữ liệu cũ hơn ngưỡng (ví dụ lượt chạy gần nhất thất bại).
2. Bộ lọc theo chủ đề (dạng chip) và công tắc **“Chỉ hiện tin chưa đọc”** (mặc định bật).
3. Danh sách thẻ sự kiện, sắp theo điểm; chia nhóm “Nổi bật” (có `detail`) và “Đáng chú ý khác” (thẻ rút gọn).
4. Mỗi thẻ có: nhãn chủ đề, nhãn trạng thái **“Mới”/“Cập nhật”**, nhãn mức xác nhận, tiêu đề, tóm tắt, thời gian cập nhật. Thẻ nổi bật hiển thị thêm 3 ý chính và “Vì sao đáng quan tâm”.
5. Mục thu gọn **“Diễn biến”** (các `updates`) và **“Các nguồn đưa tin”** (liên kết tới từng nguồn, nút “Đọc bài gốc” cho nguồn chính).
6. Nút “Đánh dấu đã đọc”. Trạng thái lưu bằng `localStorage` theo khóa `id sự kiện + last_updated_at`, vì vậy sự kiện có cập nhật mới sẽ **tự hiện lại là chưa đọc**. Ghi rõ trạng thái chỉ lưu trên trình duyệt hiện tại.
7. Có trạng thái đang tải, lỗi tải, không có tin mới.

## 8.2. Lịch sử
Chọn ngày để xem bảng tin trong `data/history/YYYY-MM-DD.json`. Danh sách ngày phân trang hoặc giới hạn số mục, không tải toàn bộ lịch sử cùng lúc. Chưa cần tìm kiếm nâng cao.

## 8.3. Bảo mật frontend
Dữ liệu RSS/AI là dữ liệu không đáng tin:
- Không chèn nội dung ngoài vào `innerHTML` nếu chưa escape; ưu tiên tạo DOM node và gán `textContent`.
- Chỉ cho phép liên kết `https:` (và `http:` nếu thật sự cần); dùng `target="_blank"` kèm `rel="noopener noreferrer"`.
- Không đặt API key ở frontend.
- Xác thực schema khi tải JSON, xử lý lỗi bằng thông báo rõ ràng thay vì trang trắng.
- Responsive; cache-busting hợp lý để thấy dữ liệu mới.
- Chế độ tối là tùy chọn nếu triển khai đơn giản.

---

# 9. LOG VÀ GIÁM SÁT

`logs/latest-run.json` ghi: thời điểm chạy; số nguồn thành công/thất bại (kèm tên và lý do ngắn); số bài thu thập; số bài mới sau loại trùng; số cụm; số cặp phải phân xử; số sự kiện mới/cập nhật/giữ nguyên; `clustering_quality`; nhà cung cấp/model dùng; số lần gọi LLM mỗi nhà cung cấp; kết quả `published | no_change | failed`; thông báo lỗi đã loại bỏ bí mật. Có thể giữ thêm một vài dòng lịch sử chạy gần nhất nhưng không để log phình to.

---

# 10. KIỂM THỬ

Viết kiểm thử tự động (pytest) cho: chuẩn hóa URL; loại trùng URL; gom nhóm (cặp Việt–Anh cùng sự kiện, cặp cùng chủ đề khác sự kiện); khớp với sự kiện đang có và phân biệt “bài đưa lại” với “diễn biến mới”; phát hiện bài đăng lại hãng tin; đếm nguồn độc lập; tính điểm và hạn ngạch chủ đề; xác thực JSON AI (thiếu trường, sai kiểu, quá dài); kiểm tra số liệu/thực thể; không ghi đè dữ liệu tốt khi lỗi; không gọi AI khi không có bài mới.

Tự kiểm tra các tình huống:
1. Mọi nguồn hoạt động; vài nguồn lỗi; không có bài mới.
2. Nhiều nguồn đưa cùng một sự kiện với cách diễn đạt khác nhau, kể cả khác ngôn ngữ.
3. Sự kiện cũ xuất hiện lại ngày hôm sau (không tạo thẻ mới); sự kiện cũ có diễn biến mới (cập nhật thẻ cũ).
4. Bài không trích xuất được toàn văn.
5. Gemini thành công; Gemini lỗi và OpenRouter thành công; cả hai lỗi; embedding lỗi.
6. AI trả JSON sai, quá dài, hoặc bịa số liệu (phải bị kiểm tra bằng code chặn lại).
7. Workflow chạy nhiều lần trong ngày không tạo bản trùng.
8. Frontend đọc `events.json` và lịch sử; trạng thái “đã đọc” còn sau khi tải lại và tự hiện lại khi sự kiện được cập nhật.
9. Nội dung độc hại trong dữ liệu không thể thực thi thành HTML/JavaScript.
10. Hiển thị đúng trên điện thoại.
11. Không có API key trong mã, log hay dữ liệu công khai.

Nếu không thể gọi API thật do thiếu key hoặc môi trường, hãy mô phỏng bằng dữ liệu giả và **ghi rõ phần nào chưa được kiểm thử thực tế**. Không tuyên bố đã triển khai thành công trên GitHub nếu chưa thực sự làm được.

---

# 11. HƯỚNG DẪN CÀI ĐẶT (README.md, TIẾNG VIỆT)

Viết cho người không chuyên lập trình:
1. Tạo GitHub repository và đưa mã lên.
2. Tạo Gemini API key; (tùy chọn) OpenRouter key và Guardian key; thêm vào GitHub Secrets.
3. Bật GitHub Actions và cấp quyền ghi cho workflow.
4. Bật GitHub Pages (chọn đúng nhánh/thư mục).
5. Chạy workflow thủ công lần đầu; kiểm tra log và dữ liệu.
6. Mở website.
7. Đổi giờ chạy, thêm/bớt nguồn, đổi model, đổi ngưỡng và số sự kiện.
8. Cách hiệu chỉnh ngưỡng gom nhóm bằng `tools/calibrate.py`.
9. Xử lý lỗi thường gặp.
10. Giới hạn của bản miễn phí, lịch có thể trễ, hạn mức có thể thay đổi, và nhắc kiểm tra điều khoản sử dụng của từng API (dự án này chỉ dùng cá nhân, phi thương mại).

Các cấu hình hay đổi phải tập trung ở `config/sources.json` và `config/settings.json`.

---

# 12. CÁC THAM SỐ MẶC ĐỊNH TRONG `settings.json`

Chỉ là giá trị khởi điểm, phải hiệu chỉnh theo dữ liệu thật:

```json
{
  "collect_window_hours": 36,
  "display_window_hours": 48,
  "retention_days": 21,
  "cluster_time_window_hours": 72,
  "similarity_same_event": 0.80,
  "similarity_ambiguous_low": 0.70,
  "max_clusters_for_ranking": 25,
  "max_events_per_run": 8,
  "max_per_topic": 2,
  "fulltext_top_n": 3,
  "detail_top_n": 2,
  "min_score": 60,
  "weights": { "llm_importance": 0.45, "independent_sources": 0.25, "source_tier": 0.15, "freshness": 0.15 },
  "openrouter_max_calls_per_run": 4,
  "enable_gdelt_signal": false,
  "models": { "text_primary": "(kiểm tra tài liệu hiện hành)", "embedding": "(kiểm tra tài liệu hiện hành)", "text_fallback": "(kiểm tra tài liệu hiện hành)" }
}
```

---

# 13. XỬ LÝ NGÀY/GIỜ

Mọi “ngày” hiển thị và tên file lịch sử tính theo múi giờ **Asia/Ho_Chi_Minh**. Lưu timestamp ISO-8601 kèm múi giờ. Xử lý đúng trường hợp nguồn dùng múi giờ khác nhau.

---

# 14. YÊU CẦU CHẤT LƯỢNG CHUNG

- Mã chạy được, không phải pseudocode; không để TODO ở chức năng bắt buộc.
- Có xử lý lỗi và kiểm tra dữ liệu ở mọi ranh giới (mạng, JSON, file).
- Mã sạch, có chú thích ở các thuật toán chính (gom nhóm, tính điểm, kiểm tra số liệu).
- Không in bí mật ra log.
- Ưu tiên đơn giản, ổn định, dễ bảo trì và tiết kiệm.

---

# 15. PHẠM VI – KHÔNG TỰ Ý MỞ RỘNG

Bắt buộc có: thu thập RSS/Guardian/Hacker News; loại trùng theo URL và theo ý nghĩa (embedding + phân xử LLM); mô hình sự kiện có cập nhật theo thời gian; xếp hạng bằng điểm tính trong code; kiểm tra số liệu bằng code; biên tập tiếng Việt; website tĩnh responsive với trạng thái đã đọc; GitHub Actions 3 lần/ngày + thủ công; log, kiểm thử, README.

Chưa triển khai: đăng nhập, database, backend riêng, Google Sheets, chatbot, nhiều AI agent, bình luận, tự đăng mạng xã hội, thu thập 24/7, dashboard quản trị, thông báo đẩy/email, tìm kiếm nâng cao, đánh giá 👍/👎.

Đề xuất thêm tính năng hãy để ở mục “Đề xuất cho phiên bản sau” trong README, không đưa vào sản phẩm hiện tại.

---

# 16. CÁCH THỰC HIỆN VÀ ĐẦU RA BẮT BUỘC

**Bước 1 – Rà soát kỹ thuật** (mục 2): kiểm tra tài liệu hiện hành, kiểm tra từng RSS thật, nêu ngắn gọn rủi ro.

**Bước 2 – Xây dựng:** tạo đầy đủ tất cả file; không hardcode key; không để URL API sai định dạng Markdown.

**Bước 3 – Kiểm thử** (mục 10): chạy được những gì có thể, ghi rõ phần chưa thể kiểm thử thực tế.

**Bước 4 – Bàn giao:**
1. Toàn bộ mã nguồn và cấu trúc thư mục (ZIP hoặc file hoàn chỉnh nếu môi trường hỗ trợ).
2. README hướng dẫn triển khai.
3. Danh sách GitHub Secrets cần tạo.
4. Checklist triển khai lần đầu.
5. Danh sách nguồn đã kiểm tra: nguồn hoạt động, nguồn bị loại và lý do.
6. Kết quả kiểm thử và các giới hạn còn lại.

**Nguyên tắc cuối cùng:** Không hy sinh độ tin cậy của thông tin để có nhiều tin. Nếu phải chọn giữa số lượng sự kiện và chất lượng, hãy chọn chất lượng. Nếu một lượt chạy không có gì đáng đăng, hãy để bảng tin như cũ và ghi rõ trong log.
