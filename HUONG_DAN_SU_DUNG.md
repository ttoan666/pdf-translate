# Hướng dẫn sử dụng Dịch tài liệu.app (PDF & EPUB)

1. Mở Finder tại `~/pdf-translate/` và nhấp đúp **`Dịch tài liệu.app`**.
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
