# Cài đặt Dịch tài liệu

## macOS — ứng dụng Finder

1. Mở Terminal và chạy `xcode-select --install`. Nếu hiện hộp thoại, hoàn tất cài **Command Line Tools** trước khi tiếp tục.
2. Tải và cài ứng dụng.

   ```bash
   git clone https://github.com/ttoan666/pdf-translate.git
   cd pdf-translate
   bash cai_dat_macos.sh
   open "$HOME/pdf-translate/Dịch tài liệu.app"
   ```

   Trình cài đặt dùng `~/pdf-translate` làm thư mục ứng dụng. App đọc mã và cấu hình cùng thư mục, nên có thể kéo app vào Dock và mở lại từ đó.

3. Kéo một PDF hoặc EPUB vào cửa sổ. Với **Đám mây**, mở phần cài đặt API và kiểm tra nguồn trước khi chạy. Với **Dịch trên Mac**, bật Ollama, tải một model TranslateGemma trong app rồi chọn **Thử trước**. Nếu máy chưa có Ollama, tải ở [trang tải Ollama](https://ollama.com/download).

Xem [cách chọn chế độ dịch, tạm dừng và tiếp tục](HUONG_DAN_SU_DUNG.md).

## Windows — bật WSL2 trước

Mở PowerShell với quyền quản trị và chạy:

```powershell
wsl --install -d Ubuntu
```

Khởi động lại nếu được yêu cầu, mở **Ubuntu** từ Start và tạo tài khoản Linux khi Ubuntu hỏi. Tiếp tục các bước bên dưới trong cửa sổ Ubuntu. Nên clone vào thư mục home của Ubuntu để dùng quyền tệp Linux. [Hướng dẫn WSL của Microsoft](https://learn.microsoft.com/windows/wsl/install)

## Ubuntu, WSL2 hoặc macOS — cài dòng lệnh

Trên Ubuntu hoặc WSL2, cài Git và curl trước. Trên macOS, dùng Command Line Tools ở trên.

```bash
sudo apt update
sudo apt install -y git curl ca-certificates libatomic1 libgomp1
```

Nếu chưa có `uv`, cài rồi cập nhật PATH cho phiên Terminal hiện tại. [Tài liệu uv](https://docs.astral.sh/uv/getting-started/installation/)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
```

Chạy các lệnh tiếp theo trong thư mục home. Nếu đã clone repo, vào thẳng thư mục repo.

```bash
git clone https://github.com/ttoan666/pdf-translate.git
cd pdf-translate
test -f config.toml || (umask 077; cp config.example.toml config.toml)
uv venv --python 3.12
uv pip install -r requirements-cli.txt
.venv/bin/python batch_translate.py --help
```

### Dịch thử bằng nguồn đám mây

Đặt tệp của bạn vào thư mục dự án và thay `tai-lieu.pdf` bằng tên thật. Nguồn có sẵn SiliconFlow Free cần vượt qua bước kiểm tra Anh → Việt và phụ thuộc vào dịch vụ bên ngoài.

```bash
.venv/bin/python batch_translate.py --action check-preset --value siliconflow-free
.venv/bin/python batch_translate.py --file "./tai-lieu.pdf" --output-mode mono --stop ./logs/stop.request --preview
```

Bỏ `--preview` để dịch toàn bộ. Với EPUB, dùng đường dẫn `./sach.epub` và có thể chọn `--output-mode dual` để xem song ngữ. Kết quả nằm trong `output/`. Mặc định dịch từ Anh sang Việt. Dùng `--lang-in en --lang-out vi` để chỉ định rõ.

### Dùng API OpenAI-compatible riêng

Nếu dùng giao diện macOS, nhập URL, model và khóa trong phần cài đặt API. Với dòng lệnh, tạo thư mục cấu hình và thư mục khóa:

```bash
mkdir -p .app-state keys
```

Tạo `.app-state/settings.json` với nội dung sau. Nếu tệp đã tồn tại, thêm nguồn vào danh sách `providers` hiện có. Thay URL và model bằng giá trị của nhà cung cấp. Ví dụ bật nguồn tính phí với giới hạn hai yêu cầu mỗi giây.

```json
{
  "freeOnly": false,
  "providers": [
    {
      "id": "api-rieng",
      "name": "API riêng",
      "enabled": true,
      "cost": "paid",
      "url": "https://api.example.com/v1",
      "model": "ten-model",
      "qps": 2
    }
  ]
}
```

Dùng trình soạn thảo để tạo tệp `keys/api-rieng` chứa JSON dưới đây. URL phải trùng với giá trị trong settings. Thay chuỗi mẫu bằng khóa thật rồi lưu và chạy `chmod 600 keys/api-rieng`.

```json
{"url": "https://api.example.com/v1", "key": "DIEN_KHOA_TAI_DAY"}
```

Chạy lệnh dịch đám mây ở trên với cấu hình mới. Bước `check-preset` chỉ cần cho nguồn SiliconFlow Free có sẵn.

### Dùng Ollama cục bộ

**Đang thử nghiệm.** Cùng một model có thể chạy với tốc độ khác nhau hoặc không đủ bộ nhớ trên một số máy. Khả năng chạy phụ thuộc vào RAM, CPU/GPU và dung lượng trống. Nếu chưa rõ cấu hình, thử `translategemma:4b` với một đoạn hoặc một tài liệu nhỏ trước. Có thể chọn API đám mây nếu Ollama không nạp được model hoặc dịch quá chậm.

Trên macOS, Ollama dùng được với PDF và EPUB. Trên Ubuntu và WSL2, dùng Ollama cho EPUB và chọn nguồn đám mây khi dịch PDF. Chế độ PDF cục bộ dùng sandbox của macOS.

Cài [Ollama](https://ollama.com/download) trên cùng môi trường chạy ứng dụng. Với WSL2, có thể cài Ollama bản Linux ngay trong Ubuntu. Mở ứng dụng Ollama hoặc chạy `ollama serve` trong Terminal riêng nếu dịch vụ chưa chạy. Ví dụ sau dùng model mặc định 12B. Nếu muốn thử 4B trước, làm theo cách chọn model ngay bên dưới.

```bash
ollama pull translategemma:12b
.venv/bin/python batch_translate.py --file "./tai-lieu.pdf" --output-mode mono --stop ./logs/stop.request --route ollama --preview
```

Lệnh trên dùng PDF trên macOS. Trên Ubuntu hoặc WSL2, đổi `./tai-lieu.pdf` thành đường dẫn EPUB. Model và tài nguyên dịch PDF có thể cần tải ở lần đầu. Bạn có thể chọn bản nhẹ hơn bằng cách tải `translategemma:4b` và đặt `"ollamaModel": "translategemma:4b"` trong `.app-state/settings.json` (thêm trường vào JSON hiện có, hoặc tạo tệp chứa `{"ollamaModel": "translategemma:4b"}`).

### Dùng PDF Deep

Cài Chromium cho môi trường Python đang dùng. Trên Ubuntu hoặc WSL2, dùng dòng có `--with-deps` để cài thư viện hệ thống cần thiết. [Tài liệu Playwright](https://playwright.dev/python/docs/browsers)

```bash
# macOS
.venv/bin/python -m playwright install chromium
# Ubuntu hoặc WSL2
.venv/bin/python -m playwright install --with-deps chromium
```

Dùng `--pdf-engine deep` khi dịch PDF. Mặc định `parser = "vision"` cần nguồn OpenAI-compatible hỗ trợ ảnh. Nếu model dịch chưa hỗ trợ ảnh, hãy thêm nguồn hỗ trợ ảnh rồi đặt `parse_provider` thành ID của nguồn đó. Để phân tích bố cục cục bộ, cài `uv tool install --python 3.12 marker-pdf`, đưa `$(uv tool dir --bin)` vào PATH nếu cần, rồi đổi `parser = "marker"` trong `config.toml`. Marker có thể cần tải model OCR ở lần đầu. Các trang Marker phát hiện có lỗi có thể cần một nguồn Vision để xử lý lại.

### Dừng và tiếp tục

Để dừng có kiểm soát, chạy `touch ./logs/stop.request` từ Terminal khác trong cùng thư mục dự án. Chờ tiến trình kết thúc, xóa cờ bằng `rm -f ./logs/stop.request`, rồi chạy lại lệnh dịch với cùng tệp và tùy chọn để dùng checkpoint.

### Kiểm tra bản cài

Bộ kiểm thử đầy đủ dùng Chromium và tài nguyên PDF. Cài Chromium theo mục PDF Deep, rồi chạy:

```bash
.venv/bin/python batch_translate.py --action prepare-assets
.venv/bin/python -m unittest discover -s tests
```

`config.toml`, `keys/`, `.app-state/`, `input/`, `output/` và `logs/` là dữ liệu cục bộ được Git bỏ qua.
