# Hướng dẫn sử dụng Dịch tài liệu.app (PDF & EPUB)

1. Mở thư mục dự án trong Finder và nhấp đúp **`Dịch tài liệu.app`**. Giữ ứng dụng cùng thư mục với các tệp Python và cấu hình.
2. Chọn 1 trong **2 chế độ miễn phí chính** trên thanh công cụ:
   - **SiliconFlow Free (Đám mây)**: dịch đám mây miễn phí, không cần khóa API (`pool_max_workers = 4`).
   - **Dịch trên Mac (Ollama, đang thử nghiệm)**: dịch cục bộ qua `http://127.0.0.1:11434/v1`. Tốc độ và khả năng nạp model tùy cấu hình máy. Nếu chưa rõ máy có đủ bộ nhớ, chọn `translategemma:4b` rồi bấm **Thử trước** với tệp nhỏ.
3. **Kéo thả đồng thời cả `.pdf` lẫn `.epub`** vào cùng một hàng đợi (ứng dụng tự nhận diện định dạng `PDF` / `EPUB` để gọi engine tương ứng), chọn kiểu bản xuất rồi bấm **Dịch toàn bộ** (hoặc **Thử trước**).

## Dịch sách `.epub` (mặc định Song ngữ cho Apple Books)

- **2 kiểu xuất EPUB**:
  - **Song ngữ (`*-dual.epub` — mặc định)**: chèn đoạn dịch tiếng Việt ngay dưới mỗi đoạn tiếng Anh gốc (có vạch màu tinh tế, tương thích cả chế độ Sáng/Tối của Apple Books).
  - **Đơn ngữ (`*-vi.epub`)**: thay trực tiếp văn bản sang tiếng Việt.
- EPUB giữ nội dung các thẻ kỹ thuật như `<code>`, `<pre>`, `<math>` và `<svg>`. Bộ lọc cũng nhận diện các dòng code ngắn, lệnh terminal và chuỗi phiên bản trong thẻ văn bản thường.
- **Đọc trước ngay khi đang dịch & Resume**: sau mỗi chương hoàn tất, trạng thái được lưu vào `progress.json` và file `.epub` đầu ra được cập nhật dần ngay trên ổ đĩa — bạn có thể bấm **Mở file** để mở đọc trước các chương đã xong trên **Apple Books** hoặc bấm **Tạm dừng** / **Tiếp tục** bất cứ lúc nào.

## Dịch sách `.pdf` dày (1000 trang) & đọc trước từng chương

- Tự động đọc **Mục lục cấp 1 (TOC / Bookmarks)** để cắt thành từng chương (`01_Chapter_1.pdf`, `02_Chapter_2.pdf`...); nếu không có mục lục (hoặc chương dài quá 80 trang), tự chia theo cụm **50 trang** (`Part_01_p1-50.pdf`...).
- Xong chương nào xuất ngay vào `~/pdf-translate/output/<ten_sach>/chapters/` kèm nút **Mở đọc ngay** trên từng dòng chương; khi xong toàn bộ chương sẽ tự động ghép thành `<ten_sach>-vi-full.pdf` (và `<ten_sach>-dual-full.pdf` nếu xuất song ngữ) giữ nguyên mục lục gốc.
- Bộ lọc bổ sung giữ lại đoạn PDF mà BabelDOC tách riêng và nhận diện được là dòng code hoặc công thức ngắn. Nếu code dính liền văn xuôi trong cùng một đoạn, khả năng phân tách còn tùy bố cục PDF.
- Với bản dịch mới, đọc `quality-mono.json`, `quality-dual.json` hoặc `quality-both.json` trong thư mục `.work/` của tài liệu để biết trang có cảnh báo hình học hoặc vùng được giữ nội dung nguồn. Báo cáo cũng liệt kê đoạn bị giữ nguyên vì phản hồi dịch không hợp lệ.

## Kiểm tra bản dịch PDF

1. Chọn **Fast** nếu muốn giữ tọa độ của hình, chữ và công thức trên trang gốc. Fast đo bề rộng thật của chữ để dàn lại dòng bị tràn. Với các dòng Noto Serif chồng nhau, ứng dụng kiểm tra khoảng trống quanh ảnh, đường kẻ, liên kết và phương trình trước khi dịch chuyển chữ.
2. Chọn **Deep** nếu bài báo có nhiều cột, phân số, ma trận hoặc ảnh quét. [Thiết lập Chromium và nguồn đọc trang](HUONG_DAN_CAI_DAT.md#dùng-pdf-deep) trước khi chạy. Deep khóa công thức và mã đã nhận diện trong lúc dịch, kiểm tra số phương trình và đo kích thước sau khi dàn trang. Trang có thể cao hơn bản gốc. Ảnh trang có thể được gửi tới nguồn Vision đã chọn và lần đọc lại có thể phát sinh chi phí.
3. Chọn xuất song ngữ và thử một đoạn ngắn. Đối chiếu chỉ số trên, chỉ số dưới, dấu âm, số phương trình và các dòng sát hình. Nếu thấy **Kiểm tra … trang**, số trang được tính theo vị trí trong PDF gốc, bắt đầu từ 1, kể cả khi chỉ dịch một khoảng trang. Di chuột lên dòng cảnh báo để xem đủ danh sách.
4. Sau khi xuất, bấm nút hình **tờ giấy có kính lúp** trên dòng tài liệu để chọn báo cáo trong Finder. Bạn cũng có thể mở thư mục kết quả, bấm **⌘⇧.** để hiện tệp ẩn và mở `.work/quality-<chế độ>.json`. Trường `pages_to_review` liệt kê trang cần đọc lại. Trong `pages`, xem `before`, `actions`, `after` và `deep_qa.issues` nếu dùng Deep. Trên dòng lệnh, sự kiện `done` có thêm `source_retained_pages` cho biết trang còn vùng hoặc toàn bộ nội dung gốc.
5. Cảnh báo **Kiểm tra … đoạn** xuất hiện khi Fast giữ lại một số đoạn gốc nhưng chưa xác định được trang cần kiểm tra. Xem `unresolved_segments` và những mục có `status` là `unresolved` trong `segments`. Tìm mục cùng `chapter_id` và `source_sha256` để xem mã lỗi. Mã `segment_id` có thể lặp lại giữa các lượt gửi. Báo cáo không lưu nguyên văn đoạn dịch.

Fast đếm các đoạn nguồn khác nhau đã được bộ dịch xử lý, bỏ qua lượt kiểm tra kết nối. Hai dòng chỉ khác dấu phép tính, chỉ số hoặc số trang vẫn được tính riêng. Nếu cùng một đoạn xuất hiện nhiều lần mà có lần phải giữ nguyên, báo cáo tính đoạn đó vào nhóm cần kiểm tra. Deep đếm theo trang. Hãy xem thêm `rendered_source_blocks` và `pages_to_review` vì một đoạn dịch thành công vẫn có thể không vừa vùng in.

| Dấu hiệu trong báo cáo | Cách đọc |
| --- | --- |
| `rewrap_prose`, `separate_lines` | Đã ngắt lại hoặc giãn các dòng qua kiểm tra hình học. |
| `rewrap_paragraph` | Đã dàn lại đoạn để tránh tách từ, tách số khỏi đơn vị hoặc ngắt giữa biến và dấu bằng. |
| `index_notation_changed` | Cần đối chiếu chỉ số trên hoặc dưới. Fast khôi phục những dạng Unicode có cách viết duy nhất. Nếu bản gốc dùng cả x2 và x₂, hãy kiểm tra thủ công. |
| `restore_equation` | Đã đưa công thức gốc trở lại vị trí cũ, kể cả số phương trình nếu nhận diện được. Với `equation_changed`, `missing_strokes` đếm các nét thẳng bị thiếu, chẳng hạn gạch phân số hoặc ngoặc ma trận. |
| `changed_number`, `changed_measurement`, `changed_citation`, `invalid_placeholders` | Phản hồi làm thay đổi số liệu, đơn vị đo, trích dẫn hoặc ký hiệu bảo vệ. Khi hết lượt sửa mà vẫn còn lỗi, Fast giữ đoạn gốc và Deep giữ trang gốc. |
| `inline_equation_changed` | Fast phát hiện biểu thức trong câu bị thiếu hoặc thay đổi trên trang đã xuất. Đối chiếu với bản gốc ở vị trí `bbox` trong `before_source_fallback`. |
| `changed_math` | Deep phát hiện công thức thay đổi. Kiểm tra cả biểu thức viết bằng chữ thường trong câu, chẳng hạn `x = a + b` và `P = A / (B + C)`. |
| `retain_source_region`, `retain_source_page` | Còn nội dung gốc ở vùng hoặc trang này. Nên thử lại riêng trang bằng chế độ khác. |
| `missing_equation_number`, `math_render_failed`, `invalid_protected_markdown` | Cần đối chiếu vì thiếu số phương trình, công thức khó hiển thị hoặc model làm hỏng ký hiệu bảo vệ. |

Muốn thử lại trang 2 đến 4 và giữ riêng kết quả mới, chạy lệnh sau từ thư mục dự án đã cài môi trường dòng lệnh. Chọn một tên mới cho `--qa-pass` khi cần tách lần thử. Lệnh dùng nguồn dịch được cấu hình cho chế độ đám mây.

```bash
.venv/bin/python batch_translate.py --file "./tai-lieu.pdf" --pages 2-4 --qa-pass thu-cong-thuc --pdf-engine fast --output-mode dual --stop ./logs/stop.request
```

Fast bảo vệ các biểu thức ngắn trong đoạn văn có bố cục đơn giản. Đoạn có mã lập trình, liên kết, phông toán chuyên biệt hoặc nhiều cột chung một khung có thể được chuyển cho bộ đọc PDF xử lý trực tiếp. Với công thức phức tạp, kiểm tra cả dấu phép tính, thứ tự biến và chỉ số trong bản song ngữ.

Ứng dụng đối chiếu các đơn vị thường gặp, gồm cả `m/s²`, `kg/m³`, `μV` và `kN`. Việc đổi đơn vị hoặc viết tên đơn vị thành chữ có thể khiến bản dịch bị giữ lại để kiểm tra. Các bộ lọc có thể bỏ sót ký hiệu trong ảnh quét mờ, bảng dày, phông lạ hoặc công thức không đánh số. Trạng thái `PASS` chỉ cho biết những phép kiểm tra đã chạy không phát hiện lỗi.

## Thuật ngữ xử lý tín hiệu Anh – Việt

Với tài liệu về cảm biến hoặc bộ lọc, có thể dùng thêm [32 thuật ngữ xử lý tín hiệu](glossaries/signal-processing-en-vi.csv). Trong phần `[translation]` của `config.toml`, thay dòng `glossaries` hiện có bằng dòng dưới đây. Nếu đã có tệp riêng, giữ đường dẫn của tệp đó trong danh sách.

```toml
glossaries = "glossary.csv,glossaries/signal-processing-en-vi.csv"
```

Ví dụ, `spike` được dịch là “xung nhọn” và `window` là “cửa sổ”. Khi dịch tài liệu lĩnh vực khác, gỡ đường dẫn bổ sung để tránh áp nhầm nghĩa. Đổi bảng thuật ngữ có thể khiến ứng dụng phải dịch lại. Hãy dùng **Thử trước** để kiểm tra cách dùng từ và số liệu.

## Quản lý Ollama & giải phóng RAM

- Thanh trạng thái đầu cửa sổ luôn hiển thị rõ **Ollama: Đang chạy / Chưa bật** và dung lượng RAM đang nạp.
- Ollama tự dỡ model theo thời gian giữ model của dịch vụ. Khi biết model đang chọn không dùng ở ứng dụng khác, bạn có thể bấm **Giải phóng RAM** để dỡ model đó.
- Mở **Cài đặt API mở rộng** khi muốn điền khóa trả phí tốc độ cao (`DeepInfra`, `DeepSeek API`, `Gemini`, `OpenAI`).

## Tạm dừng, thử lại và đọc nhật ký

- **Tạm dừng** ngừng cấp request mới và cho request đã bắt đầu một khoảng ngắn để hoàn tất. Giao diện giữ trạng thái **Đang tạm dừng an toàn** đến khi worker thoát. **Tiếp tục** kiểm tra checkpoint rồi xử lý phần còn thiếu.
- **Hủy tác vụ** yêu cầu ngắt sớm và giữ kết quả đã lưu. Dùng **Tiếp tục từ checkpoint** trên tài liệu đã hủy nếu muốn quay lại.
- **Nhật ký dịch** cho phép lọc cảnh báo và lỗi, sao chép phần đang xem và xuất các file log còn lưu. Log xoay vòng nằm trong `logs/translation.jsonl`. Mở **Chi tiết chương** để xem nguyên nhân và bấm **Thử lại** từ chương chưa có checkpoint hợp lệ.
- Khi đổi nguồn hoặc model, các chương đã lưu giữ nguyên nhà cung cấp cũ. Chương chưa hoàn thành dùng nhà cung cấp hiện tại. Thay đổi file nguồn, chế độ dịch hoặc glossary có thể làm checkpoint thuộc cấu hình cũ không còn tương thích.
- Với nguồn OpenAI-compatible, điền URL gốc (ví dụ `https://rsupai.top/v1`) và ID model. **Tên hiển thị** có thể là tên bạn từng đặt. Chỉ bật tùy chọn chuyển sang nguồn dự phòng trả phí khi bạn muốn cho phép phát sinh chi phí ở nhà cung cấp tiếp theo.
