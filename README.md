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

Trên server Linux sẽ chạy AnsiPatch (mọi lệnh ở đây chạy bằng user thường, không cần root):

1. Sau proxy thì khai báo trước, cho cả `git` lẫn `pip` (không có proxy thì bỏ qua):

   ```bash
   export HTTPS_PROXY=http://<proxy>:<port> HTTP_PROXY=http://<proxy>:<port>
   ```

2. Lấy đúng một bản phát hành (tag) về thư mục của bạn. Cloud image Debian/Ubuntu/AlmaLinux thường chưa
   có `git`: `sudo apt install -y git` hoặc `sudo dnf install -y git` trước.

   ```bash
   git clone --depth 1 --branch <tag> https://github.com/nguyenhuukhoi/ansipatch.git ~/ansipatch
   cd ~/ansipatch
   ```

   Dòng "You are in 'detached HEAD' state" là bình thường khi clone một tag. Danh sách tag:
   `git ls-remote --tags https://github.com/nguyenhuukhoi/ansipatch.git` hoặc trang Releases trên GitHub.
   Không muốn cài `git`: tải tar.gz của tag rồi bung (dùng `curl`, vì `wget` không đọc biến proxy chữ hoa):

   ```bash
   curl -fL -o /tmp/ansipatch.tar.gz https://github.com/nguyenhuukhoi/ansipatch/archive/refs/tags/<tag>.tar.gz
   mkdir -p ~/ansipatch && tar -xzf /tmp/ansipatch.tar.gz -C ~/ansipatch --strip-components=1
   cd ~/ansipatch
   ```

3. Tạo `.venv` và cài thư viện Python (cần internet; khoảng 30 giây):

   ```bash
   ./run.sh setup
   ```

4. Chạy web UI ở foreground (HTTP thường trên mọi địa chỉ, cổng 8080 — chỉ để thử; Ctrl+C để dừng):

   ```bash
   ./run.sh
   ```

5. Ở terminal thứ hai, đọc mật khẩu admin được tạo sẵn:

   ```bash
   cat ~/ansipatch/data/initial-password.txt
   ```

Mở `http://<server>:8080`, đăng nhập `admin` với mật khẩu đó; UI bắt đổi mật khẩu ngay lần đầu.

## Host đầu tiên (10 phút)

AnsiPatch không cài agent hay gói nào lên host: nó SSH vào bằng key, chép một helper Python (stdlib) vào thư
mục chỉ root đọc được rồi chạy Ansible với `sudo`. Vì thế host chỉ cần ba thứ: nhận key SSH của server,
sudo không mật khẩu, Python 3. Ví dụ dưới đây dùng host `web1` địa chỉ `192.0.2.10`, user `ubuntu`.

1. **Trên server** — tạo key riêng cho AnsiPatch (nếu chưa có) và chép sang host:

   ```bash
   ssh-keygen -t ed25519 -N "" -f ~/.ssh/ansipatch_key -C ansipatch
   ssh-copy-id -i ~/.ssh/ansipatch_key.pub ubuntu@192.0.2.10
   ```

   `ssh-copy-id` hỏi mật khẩu của `ubuntu` trên host. Host chỉ nhận key (cloud image thường tắt đăng nhập
   mật khẩu → "Permission denied (publickey)"): xác thực bằng key đang có, nhớ `-f` vì không có nó
   `ssh-copy-id` báo "already exist" mà không thêm gì:

   ```bash
   ssh-copy-id -f -i ~/.ssh/ansipatch_key.pub -o IdentityFile=~/.ssh/<key-đang-có> ubuntu@192.0.2.10
   ```

   Hoặc dán nội dung `~/.ssh/ansipatch_key.pub` vào `~/.ssh/authorized_keys` của `ubuntu` trên host qua console.

2. **Trên host** — cho user đó sudo không mật khẩu (bỏ qua nếu đăng nhập bằng `root`):

   ```bash
   echo 'ubuntu ALL=(ALL) NOPASSWD: ALL' | sudo tee /etc/sudoers.d/ansipatch
   sudo chmod 0440 /etc/sudoers.d/ansipatch
   sudo -n true && echo OK        # phải in OK, không hỏi mật khẩu
   ```

   Python 3: Ubuntu 22.04+, Debian 12+, AlmaLinux/Rocky 9+ có sẵn; AlmaLinux/Rocky 8 cần
   `sudo dnf install -y python3.12`. Các họ EL cũ có `Defaults requiretty` trong sudoers thì bỏ dòng đó.

3. **Trên server** — kiểm bằng tay đúng cách tool sẽ dùng (phải in `root` mà không hỏi gì):

   ```bash
   ssh -i ~/.ssh/ansipatch_key ubuntu@192.0.2.10 sudo -n id -un
   ```

4. **Trong web UI**:
   - **Settings** → *Private key path* = `/home/<user-chạy-ansipatch>/.ssh/ansipatch_key` (*Default SSH
     user* mặc định đã là `ubuntu`) → **Save settings**.
   - **Hosts → Add host**: Name `web1`, Address `192.0.2.10` (user/port để trống nếu như mặc định) → nút
     **Add host** trong hộp thoại. Nhiều host: **Import INI** và dán inventory Ansible
     (`web1 ansible_host=192.0.2.10 ansible_user=ubuntu`).
   - Hàng `web1` → biểu tượng kính lúp (*Scan now*) → xác nhận **Scan**. Vài giây sau cột *Updates*/*Security*
     có số; cột SSH xanh. Đỏ thì mở job vừa chạy, console ghi rõ lỗi SSH/sudo.
5. **Patch thử**: hàng `web1` → biểu tượng khiên (*Patch*; hoặc mở host → **Patch…**) → Mode
   *Security updates only*, để nguyên ô **Dry run** → **Start job**. Trang job liệt kê gói sẽ đổi mà chưa đổi
   gì. Ưng thì **Run again**, bỏ tick Dry run → **Start job** → xác nhận **Start patching**. Mỗi patch thật ghi
   checkpoint trước, nên trang job có nút **Rollback…** nếu cần quay lại.
6. **Reboot**: host nào cần reboot sau patch có nhãn *reboot* trên Dashboard; nút **Reboot…** chỉ reboot host
   đang cần (ô *Force reboot* để ép).

Mỗi nút, mỗi lựa chọn trong UI: [docs/FEATURES.md](docs/FEATURES.md). Yêu cầu đầy đủ từng họ OS
(rollback LVM/btrfs, snapshot Ubuntu, SELinux): [docs/DEPLOY.md](docs/DEPLOY.md) mục 1.2.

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

## Dữ liệu lab

Repo không chứa địa chỉ, tên máy hay mật khẩu của lab: tài liệu dùng dải địa chỉ RFC 5737 (`192.0.2.0/24`,
`198.51.100.0/24`) và tên miền ví dụ; báo cáo kiểm lab và ảnh chụp có địa chỉ thật được giữ ngoài git
(`.gitignore`). Trước mỗi lần push, hook `pre-push` quét rò rỉ trên mọi commit
([docs/DEVELOPER-GUIDE.md](docs/DEVELOPER-GUIDE.md) mục 6).

## Giấy phép

Chưa chọn giấy phép. Cho tới khi chọn, mọi quyền thuộc về tác giả.
