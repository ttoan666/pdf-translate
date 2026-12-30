# Dịch tài liệu PDF và EPUB

Dịch tài liệu sang tiếng Việt hoặc ngôn ngữ được model hỗ trợ. Có thể xuất bản đơn ngữ hoặc song ngữ. Với tài liệu dài, ứng dụng lưu kết quả theo từng phần để tiếp tục sau khi dừng.

| Hệ điều hành | Cách chạy |
| --- | --- |
| macOS 13+ | Ứng dụng Finder hoặc dòng lệnh |
| Ubuntu 22.04/24.04 | Dòng lệnh |
| Windows 10/11 | Dòng lệnh trong Ubuntu trên WSL2 |

- **Bắt đầu** với [hướng dẫn cài đặt và lệnh dịch mẫu](HUONG_DAN_CAI_DAT.md).
- **Dùng giao diện macOS** theo [hướng dẫn sử dụng](HUONG_DAN_SU_DUNG.md).

PDF **Fast** là chế độ mặc định. PDF **Deep** dùng thêm OCR hoặc model hỗ trợ ảnh để đọc bố cục và công thức. Cả PDF và EPUB có thể dùng nguồn đám mây. Khi chọn API đám mây, nội dung cần dịch được gửi đến nhà cung cấp đã chọn.

### PDF nhiều công thức hoặc chia hai cột

Chạy thử vài trang có phương trình dài và hình minh họa. Fast giữ bố cục gốc, đo lại các dòng tràn lề và chỉ tách dòng chồng nhau khi còn chỗ trống. Deep dàn lại trang, có thể trải một phương trình rộng qua hai cột hoặc xuống dòng giữa các hạng tử. [Cách chọn chế độ và đối chiếu bản dịch](HUONG_DAN_SU_DUNG.md#kiểm-tra-bản-dịch-pdf).

Nếu không thể sửa an toàn, ứng dụng có thể giữ lại một phần hoặc cả trang gốc. Hãy xem cảnh báo **Kiểm tra … trang** hoặc **Kiểm tra … đoạn** sau khi xuất. Trên macOS, bấm biểu tượng tờ giấy có kính lúp để tìm báo cáo. Các phép kiểm tra tự động có thể bỏ sót lỗi nhận dạng ký hiệu.

Khi dịch tài liệu cảm biến hoặc bộ lọc sang tiếng Việt, bạn có thể [bật thêm bảng thuật ngữ xử lý tín hiệu](HUONG_DAN_SU_DUNG.md#thuật-ngữ-xử-lý-tín-hiệu-anh--việt).

**AI cục bộ qua Ollama đang thử nghiệm.** Khả năng chạy, tốc độ và dung lượng cần thiết tùy model, RAM, CPU/GPU và dung lượng trống của máy. Ollama hỗ trợ PDF và EPUB trên macOS, và EPUB trên Ubuntu hoặc WSL2. Xem [cách chọn model và dịch thử một tệp nhỏ](HUONG_DAN_CAI_DAT.md#dùng-ollama-cục-bộ).
