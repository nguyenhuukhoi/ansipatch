# AnsiPatch

Quản lý vá lỗi (patch management) cho máy chủ Linux, không cần agent, có giao diện web thật sự. AnsiPatch quét
host tìm cập nhật đang chờ (bảo mật / thường / cần reboot), vá qua SSH bằng Ansible và có thể hoàn tác một
lần vá — theo từng gói hoặc bằng snapshot filesystem gốc. Không agent trên host, không AWX, không Kubernetes:
một tiến trình Python, một file SQLite.

![Dashboard](docs/screenshots/ui-2.7/01-dashboard-dark-1440.png)

- **Host và group** — thêm, sửa, import inventory INI của Ansible; cập nhật đang chờ của từng host; kiểm SSH.
- **Package** — "gói X có trên host nào, bản nào, host nào đang chờ cập nhật" trên toàn bộ host.
- **Job** — scan, patch (chỉ bảo mật / tất cả / gói chỉ định, chính sách reboot, serial, dry run), reboot,
  rollback, so sánh và khôi phục `/etc`; console trực tiếp; hai job không bao giờ chạy cùng lúc trên một host.
- **Checkpoint và rollback** — mỗi lần vá ghi checkpoint trước (danh sách gói, archive `/etc`, snapshot gốc
  LVM/btrfs). Rollback sau bước xem trước bắt buộc: apt (Ubuntu, bản cũ lấy từ snapshot.ubuntu.com), dnf
  (repo đang bật) hoặc snapshot filesystem (trả lại root rồi reboot).
- **Schedule** — scan, patch, reboot và rollback theo cron hoặc một lần.
- **An toàn mặc định** — TLS sau nginx, CSP không có code inline, header chống CSRF, hãm đăng nhập, thư mục
  helper chỉ root đọc được trên host, file dữ liệu chỉ owner đọc được, user dịch vụ riêng.

## Yêu cầu

| Ở đâu | Cần gì |
|---|---|
| Server AnsiPatch | Linux có systemd (đã thử: Ubuntu 22.04/24.04), Python 3.10+ có `venv`, OpenSSH client, nginx cho TLS |
| Host quản lý | Ubuntu/Debian (apt) hoặc RHEL/Rocky/Alma 8+ (dnf); Python 3.8+ (EL 8: cài `python3.12`); đăng nhập SSH bằng key, là root hoặc user có sudo không mật khẩu, `requiretty` tắt |

Bảng yêu cầu đầy đủ (gói cho rollback filesystem, đường mạng tới snapshot.ubuntu.com, đĩa) ở
[docs/DEPLOY.md](docs/DEPLOY.md). UI không dùng CDN, webfont hay bước build: chạy được offline.

## Chạy thử (5 phút)

Có hai máy: **máy dev** giữ clone của repo này, và **server** Linux sẽ chạy AnsiPatch (có thể là cùng một
máy). Repo chưa có remote công khai nên server không `git clone` được: bạn đóng gói một tag trên máy dev rồi
chép sang.

1. **Máy dev** — đóng gói bản muốn thử (chỉ file đã commit; không kèm `.git/`, `.venv/` hay `data/` thử
   nghiệm của thư mục làm việc):

   ```bash
   git -C <đường-dẫn-clone> archive --format=tar.gz -o ansipatch.tar.gz <tag>
   scp ansipatch.tar.gz <server>:/tmp/
   ```

2. **Server** — giải nén vào thư mục của bạn:

   ```bash
   mkdir -p ~/ansipatch
   tar -xzf /tmp/ansipatch.tar.gz -C ~/ansipatch
   cd ~/ansipatch
   chmod +x run.sh        # bit +x mất khi archive được tạo trên Windows
   ```

3. **Server** — tạo `.venv` và cài thư viện Python (cần internet; sau proxy thì export trước):

   ```bash
   export HTTPS_PROXY=http://<proxy>:<port> HTTP_PROXY=http://<proxy>:<port>   # chỉ khi sau proxy
   ./run.sh setup
   ```

4. **Server** — chạy web UI ở foreground (HTTP thường trên mọi địa chỉ, cổng 8080 — chỉ để thử):

   ```bash
   ./run.sh
   ```

5. **Server, terminal thứ hai** — đọc mật khẩu admin được tạo sẵn:

   ```bash
   cat ~/ansipatch/data/initial-password.txt
   ```

Mở `http://<server>:8080`, đăng nhập `admin` với mật khẩu đó rồi đổi mật khẩu của bạn. Điền đường dẫn
SSH key ở **Settings -> Private key path**, thêm host bằng **Hosts -> Import INI**, rồi **Scan all**. Job
patch từ UI mặc định là **dry run** — xem kế hoạch rồi chạy lại không dry run.

Khi repo có remote, `git clone --depth 1 --branch <tag> <url> ~/ansipatch` thay cho bước 1–2. Không bao giờ
chép cả thư mục làm việc sang server: `.venv/` và `data/` trong đó sẽ được dùng thay vì bản mới.

Cài thật (user `ansipatch` riêng, `/opt/ansipatch`, unit systemd, nginx TLS, proxy, nâng cấp, sao lưu):
theo [docs/DEPLOY.md](docs/DEPLOY.md).

## Tài liệu

Tài liệu sống mô tả bản hiện tại. Toàn bộ tài liệu viết bằng tiếng Việt, giữ nguyên định danh, lệnh và chuỗi
UI bằng tiếng Anh; code và comment trong code bằng tiếng Anh.

| Tài liệu | Đọc để |
|---|---|
| [docs/FEATURES.md](docs/FEATURES.md) | dùng UI: từng trang, từng nút, các cách rollback, schedule, bảng tra settings |
| [docs/DEPLOY.md](docs/DEPLOY.md) | cài, nâng cấp, hạ cấp, sao lưu và khôi phục, chuyển bản cài có sẵn, gỡ |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | vận hành: log, giám sát, đĩa lớn dần, các kiểu hỏng, xử lý sự cố, vận hành bảo mật |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | hiểu nó: thành phần, mô hình thread, vòng đời job, luồng từng loại job, quyết định thiết kế, giới hạn |
| [docs/SECURITY.md](docs/SECURITY.md) | mô hình đe doạ: lớp web, dữ liệu server, tin cậy Ansible/SSH |
| [docs/API.md](docs/API.md) | viết script: mọi endpoint, WebSocket, hợp đồng marker của host, extra var Ansible |
| [docs/DATABASE.md](docs/DATABASE.md) | mọi bảng, cột và dạng JSON, máy trạng thái, migration, retention |
| [docs/DEVELOPER-GUIDE.md](docs/DEVELOPER-GUIDE.md) | sửa nó: vòng dev, test và fake runner, checklist, quy trình phát hành |
| [docs/UI-GUIDE.md](docs/UI-GUIDE.md) | sửa UI: token, component, accessibility, luật CSP |
| [docs/BACKLOG.md](docs/BACKLOG.md) | ý tưởng còn mở và rủi ro đã biết |
| [CHANGELOG.md](CHANGELOG.md) | lịch sử phát hành; phiên bản chỉ nằm ở `app/__init__.py` |
| [docs/history/](docs/history/WORKLOG.md) | thiết kế, review, nhật ký triển khai cũ — không phải hành vi hiện tại |

Báo cáo review của một bản nằm cạnh tài liệu sống cho tới khi chuyển vào `docs/history/`
(`docs/REVIEW-*.md`, `docs/DOC-AUDIT-*.md`). Báo cáo kiểm lab (`docs/TEST-*.md`, `docs/UI-TEST-*.md`,
`docs/UI-VERIFY-*.md`) để ngoài git vì trích tên và địa chỉ host lab.

## Bố cục

```
app/        backend FastAPI (db.py = toàn bộ SQL, runner.py = hàng đợi job + ansible-runner, routes/)
ansible/    playbook + files/ansipatch_helper.py (helper stdlib được chép sang host)
static/     index.html, app.js, style.css — không bước build
deploy/     unit systemd và site nginx
tests/      bộ pytest (không cần Ansible hay mạng: ./run.sh test)
docs/       tài liệu (bảng trên)
run.sh      setup | serve | test | reset-password
```

## Trước khi công khai

Đây là repo local chưa có remote. Lịch sử của nó (và `docs/history/`, các báo cáo review) chứa địa chỉ lab,
tên host và proxy nội bộ, tên file key và một mật khẩu admin lab cũ. Trước khi đưa lên bất cứ đâu công khai:
đổi mật khẩu đó, thay địa chỉ nội bộ bằng dải RFC 5737, viết lại lịch sử và chạy leak check trên mọi commit
([docs/DEVELOPER-GUIDE.md](docs/DEVELOPER-GUIDE.md) mục 6).

## Giấy phép

Chưa chọn giấy phép. Cho tới khi chọn, mọi quyền thuộc về tác giả.
