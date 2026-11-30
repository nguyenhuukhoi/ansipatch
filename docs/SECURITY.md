# AnsiPatch — Bảo mật

> Phạm vi: lớp web (trình duyệt ↔ nginx ↔ FastAPI), dữ liệu trên server AnsiPatch, và phía Ansible/SSH (khoá,
> sudo, thư mục helper trên host, dữ liệu do host gửi về). Áp dụng cho **bản hiện tại**. Cài đặt đúng cách:
> [DEPLOY.md](DEPLOY.md); việc bảo mật thường ngày (đổi mật khẩu, xoay khoá): [OPERATIONS.md](OPERATIONS.md) §8.

## 1. Mô hình đe doạ

| Giả định | Hệ quả |
|---|---|
| **Một** tài khoản `admin`, không phân quyền | Ai đăng nhập được là làm được mọi thứ: vá, reboot, rollback, xoá host, tải archive `/etc` (chứa bí mật). Bảo vệ chính = mật khẩu + phiên đăng nhập + TLS |
| **Admin AnsiPatch = root trên mọi host quản lý** | Service dùng một khoá SSH cho mọi host, user trên host có sudo không mật khẩu, mọi task chạy `become`. Chiếm phiên admin, đọc được khoá SSH, hoặc chiếm user service = chiếm cả đội host (§4) |
| Chạy trong **mạng quản trị nội bộ**, người dùng là kỹ sư vận hành | Kẻ tấn công thực tế: máy khác cùng mạng (dò mật khẩu, nghe lén nếu chạy HTTP trần), trang web độc mà admin mở trong cùng trình duyệt (CSRF, clickjacking), user thường trên một host quản lý (leo thang qua helper), host bị chiếm (gửi dữ liệu độc về server) |
| App **không tự làm TLS** | Chạy trần `http://<ip>:8080` thì cookie và mật khẩu đi dạng rõ. Cách cài chuẩn đặt sau nginx TLS (§2.8): app chỉ nghe `127.0.0.1:8080`, cookie tự bật `Secure`. Chạy trần chỉ chấp nhận được trong lab cô lập |
| Dữ liệu từ host quản lý là **không tin cậy** | Tên gói, version, thông báo lỗi Ansible, archive `/etc`, dump gói: server chuẩn hoá + giới hạn kích thước, UI chỉ chèn bằng `textContent` (§4.4) |

Tài sản cần giữ: phiên admin (cookie), mật khẩu admin, **khoá SSH của service**, archive và diff `/etc` (chứa
`/etc/shadow`, khoá riêng của host), khả năng ra lệnh vá/reboot hàng loạt.

## 2. Lớp web

### 2.1 Header phản hồi (`SecurityHeadersMiddleware`, `app/main.py`)

Gắn vào **mọi** phản hồi HTTP (trang `/`, `/static/*`, API, cả lỗi 401/404). WebSocket đi thẳng, không qua
middleware.

| Header | Giá trị | Chặn được gì |
|---|---|---|
| `Content-Security-Policy` | `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'` | Script chèn vào (XSS) không chạy: không inline script, không `eval`, không tải từ domain khác; không nhúng trang vào iframe |
| `X-Content-Type-Options` | `nosniff` | Trình duyệt không "đoán" kiểu file (vd coi archive tải về là HTML) |
| `X-Frame-Options` | `DENY` | Clickjacking với trình duyệt cũ không hiểu `frame-ancestors` |
| `Referrer-Policy` | `same-origin` | URL nội bộ (`#/hosts/3`, địa chỉ server) không lộ sang site khác |
| `Permissions-Policy` | `camera=(), microphone=(), geolocation=()` | Tắt API nhạy cảm không dùng tới |
| `Cache-Control` | `no-store` cho `/api/*` và `/openapi.json` | Dữ liệu host, archive `/etc` không nằm lại trong cache của trình duyệt hay proxy trung gian. UI + static `no-cache` (revalidate bằng ETag) |

**Frontend sạch CSP** (`static/`): không `<script>`/`<style>` inline, không thuộc tính `style=` (kể cả
`setAttribute("style")`), không `innerHTML`/`insertAdjacentHTML`, không `javascript:`, không `eval`/`new
Function`. Icon SVG dựng bằng `createElementNS`; màu biểu đồ qua class CSS; giá trị động qua CSSOM
(`el.style.setProperty`, `classList`). Test `test_security.py::test_frontend_is_csp_clean` grep các mẫu cấm.
WebSocket cùng origin (`ws://`/`wss://`) nằm trong `connect-src 'self'` (CSP Level 3).

> Thêm tính năng UI: **không** dùng `style: "..."` trong `h()`, không gán `innerHTML`; cần màu/khoảng cách →
> thêm class trong `style.css` ([UI-GUIDE.md](UI-GUIDE.md)). Tải tài nguyên ngoài → không được (cũng là yêu
> cầu chạy offline).

### 2.2 Phiên đăng nhập (`app/auth.py`)

- Cookie `ansipatch_session`: token ngẫu nhiên 256 bit ở client, **chỉ hash SHA-256** lưu trong DB, hết hạn
  12 h (không gia hạn trượt). Cờ `HttpOnly`, `SameSite=Lax`.
- `Secure` bật tự động khi trình duyệt nói chuyện qua TLS: uvicorn nhận HTTPS trực tiếp, hoặc reverse proxy
  gửi `X-Forwarded-Proto: https` (`is_https()`). Header giả mạo chỉ khiến cookie của chính người gửi thành
  `Secure` → tự làm hỏng phiên HTTP của mình, không hại ai.
- Đổi mật khẩu → mọi phiên khác của user bị xoá **cùng transaction** với việc ghi hash mới
  (`db.change_password`, chỉ ghi khi hash vẫn là hash vừa kiểm; hai lần đổi song song → lần sau 409). Login
  đang băm mật khẩu cũ đúng lúc mật khẩu bị đổi không tạo được phiên (`create_session(…,
  expected_password_hash)` → 401). `logout` xoá phiên phía server. Restart service **không** xoá phiên.
- Console WebSocket đang mở kiểm lại phiên mỗi 60 s: logout ở tab khác, đổi mật khẩu, hết hạn, `must_change`
  → đóng 4401 (gửi **sau** `accept()` để trình duyệt thấy mã) và UI hiện form đăng nhập.

### 2.3 CSRF và WebSocket

- Mọi request ghi (POST/PUT/PATCH/DELETE) dưới `/api` phải có header `X-Requested-With: ansipatch` (form của
  site khác không đặt được header tuỳ ý) — kiểm trong `require_user`. `SameSite=Lax` thêm một lớp.
- `HEAD`/`OPTIONS` được miễn CSRF nên **không route API nào** được khai báo hai method này — test
  `test_options_and_head_do_not_bypass_auth` kiểm từ schema OpenAPI và gọi thử (405).
- WebSocket `/ws/jobs/{id}` (thay cho header CSRF, vì trình duyệt không đặt được header tuỳ ý cho WebSocket):
  cookie hợp lệ, không `must_change`; header `Origin` **nếu có** phải cùng `netloc` với `Host` (so chuỗi
  chính xác, kể cả cổng). Không có `Origin` (client không phải trình duyệt, vd script) → cho qua: trình duyệt
  luôn gửi `Origin`, nên trang độc không lợi dụng được. Sai → đóng **4401**; job không tồn tại → **4404**.
  nginx phải giữ nguyên `Host` (`$http_host`).
- Ngoại lệ có chủ đích: `POST /api/login` không đòi header (login CSRF vô nghĩa với một tài khoản),
  `POST /api/logout` (cùng lắm đăng xuất nạn nhân).

### 2.4 Xác thực mọi route

- Router `/api` gắn dependency `require_user` (401 khi chưa đăng nhập, 403 khi thiếu header CSRF, 403 khi
  đang bị ép đổi mật khẩu). `/api/password` gọi `require_user` trong handler.
- `/openapi.json` cần đăng nhập; Swagger/ReDoc tắt (chúng tải asset từ CDN).
- Test `test_every_api_route_requires_login_and_mutations_need_csrf` duyệt **mọi** operation trong schema:
  ẩn danh → 401; đã đăng nhập nhưng thiếu header → 403 với mọi route ghi.
- File tĩnh: `StaticFiles` chặn path traversal; test thử `/static/../app/db.py`, `%2e%2e`, `..%2f`, `..%5c`
  → 404.

### 2.5 Hãm dò mật khẩu (`LoginThrottle`)

Hai khoá đếm độc lập cho mỗi lần đăng nhập: `ip:<địa chỉ client>` và `user:<tên, chữ thường>`. **Chỉ IP bị
khoá**; tên user chỉ bị **làm chậm** — nếu khoá cả tên thì ai cũng khoá được `admin` từ một IP bất kỳ.

| Quy tắc | Theo IP client | Theo tên user (mọi IP cộng dồn) |
|---|---|---|
| Ngưỡng | 5 lần sai liên tiếp | 5 lần sai liên tiếp |
| Hậu quả | **Khoá** 60 s → 120 → 240 → 480 → tối đa 900 s cho các lần khoá sau của cùng IP | **Không khoá**. Từ lần sai liên tiếp thứ k ≥ 5, **mỗi** lần đăng nhập tên đó (đúng hay sai) chờ `min(2 × 2^(k−5), 10)` giây trước khi kiểm mật khẩu |
| Trả về | Đang khoá: `429` + `Retry-After`, **không** kiểm mật khẩu | Chờ xong rồi kiểm như thường |
| Chống làm cạn kết nối | — | Tối đa **20** lượt đang chờ cùng lúc (`MAX_DELAYED_LOGINS`); vượt → `429`, `Retry-After: 5` |
| Xoá đếm | Đăng nhập thành công từ IP đó, hoặc không hoạt động 1 h | Đăng nhập thành công tên đó, hoặc không hoạt động 1 h |

- **Giới hạn đang xử lý**: mỗi lượt đăng nhập lấy slot **trước** khi băm mật khẩu và giữ tới khi trả lời (kể
  cả 1 s trễ sau mỗi lần sai, `FAILED_LOGIN_DELAY_S`): ≤ 2 lượt/IP (`MAX_INFLIGHT_PER_IP`), ≤ 20 toàn server
  (`MAX_INFLIGHT_TOTAL`); vượt → `429` + `Retry-After: 5` ngay, không băm. Khoá IP được kiểm lại sau thời
  gian chờ theo tên. Nhờ vậy N request song song từ một IP không thành N lần băm.
- `POST /api/password` sai `current_password` tính là một lần sai của IP (cùng khoá với login; vẫn trả 400).
- Log `ansipatch.auth`: `failed login for 'x' from <ip> [- locked for N s]`, `login refused for 'x' from
  <ip>: locked for another N s`, `slowed login for 'x' from <ip>: waited N s`, `login refused … too many
  slowed sign-ins in progress`, `login 'admin' from <ip>`, `password changed …`.

Đánh đổi đã biết:
- Kẻ dò từ nhiều IP vẫn làm admin **chậm** tối đa 10 s mỗi lần đăng nhập (không chặn). Gỡ ngay: một lần đăng
  nhập đúng xoá đếm của tên đó; hoặc restart service lúc rảnh (bộ đếm nằm trong RAM).
- Kẻ dò giữ đủ 20 lượt đang chờ thì đăng nhập **của tên đang bị dò** nhận 429 trong lúc đó. Mỗi IP chỉ được 5
  lần/khoá nên cần rất nhiều IP.
- Sau reverse proxy, IP client lấy từ `X-Forwarded-For` **chỉ khi** proxy nằm trong `--forwarded-allow-ips`
  (§2.8). Cấu hình sai → mọi người chung IP của proxy → một người dò sai khoá tất cả, và giới hạn 2 lượt/IP
  thành 2 lượt cho cả server.
- Bộ đếm theo process (một worker — đúng kiến trúc). Bảng giới hạn 10 000 khoá (khoá idle lâu nhất bị bỏ
  trước).

### 2.6 Mật khẩu

- PBKDF2-SHA256 390 000 vòng, salt 16 byte.
- Mật khẩu mới: ≥ 8 ký tự, khác mật khẩu hiện tại, **khác tên user** (không phân biệt hoa thường, bỏ khoảng
  trắng đầu/cuối).
- Lần chạy đầu / `reset-password`: mật khẩu ngẫu nhiên ghi vào `<data_dir>/initial-password.txt` (0600, thư
  mục data 0700); console/journald chỉ in **đường dẫn** (ai đọc được log không đọc được mật khẩu). Bắt buộc
  đổi khi đăng nhập; đổi xong file bị xoá. `reset-password` còn xoá **mọi** phiên.

### 2.7 Tải archive `/etc`

`GET /api/checkpoints/{id}/etc`: cần đăng nhập; `Content-Disposition: attachment` (luôn tải về, không hiển
thị), `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`; đường dẫn trong DB được kiểm không thoát
khỏi data dir.

### 2.8 TLS qua nginx + `--forwarded-allow-ips`

File mẫu: `deploy/nginx/ansipatch.conf` (site) và `deploy/ansipatch.service` (unit); cách cài:
[DEPLOY.md](DEPLOY.md) §5–§6.

| Lớp | Cấu hình | Tác dụng |
|---|---|---|
| uvicorn | `--host 127.0.0.1 --port 8080 --forwarded-allow-ips 127.0.0.1` | 8080 không mở ra mạng. uvicorn chỉ tin `X-Forwarded-For`/`X-Forwarded-Proto` do nginx gửi → `request.client` = IP thật (hãm đăng nhập §2.5, log), `scheme` = `https` → cookie `Secure` |
| nginx `:80` | `return 301 https://$host$request_uri` | Không còn đường HTTP rõ |
| nginx `:443` | TLS 1.2/1.3, session ticket tắt; `proxy_pass http://127.0.0.1:8080`; `Host $http_host`, `X-Forwarded-For $proxy_add_x_forwarded_for`, `X-Forwarded-Proto https` | `Host` giữ nguyên (cả cổng) vì WebSocket so `Origin` với `Host` (§2.3) |
| nginx `/ws/` | `proxy_http_version 1.1`, `Upgrade`/`Connection "upgrade"`, `proxy_read_timeout 3600s` | Console live qua `wss://`, không bị cắt sau 60 s im lặng |
| nginx | `Strict-Transport-Security: max-age=86400` | Trình duyệt nhớ dùng HTTPS 1 ngày; cert tin cậy thì nâng lên 1 năm |
| nginx | `client_max_body_size 2m` | Body lớn nhất hợp lệ là file INI import |

- nginx **không** thêm CSP/X-Frame-Options/… — app đã phát (§2.1), thêm nữa thành header trùng.
- Client giả `X-Forwarded-For: 1.2.3.4`: nginx nối IP thật vào cuối, uvicorn lấy địa chỉ **phải nhất không
  thuộc** `--forwarded-allow-ips` → vẫn là IP thật; không lách được khoá IP.
- Đổi địa chỉ bind hoặc đưa nginx sang máy khác: sửa **cùng lúc** `--host` và `--forwarded-allow-ips`.
- Khoá riêng của cert: `0600 root:root` — nginx master (root) đọc lúc nạp cấu hình.

### 2.9 Archive `/etc` từ host: so sánh và khôi phục

Archive `/etc` của checkpoint và archive hiện tại mà job `etc-diff` kéo về đều do **host** tạo → không tin
cậy (host bị chiếm có thể gửi tar độc).

| Quy tắc | Ở đâu |
|---|---|
| **Không bao giờ giải nén archive của host trên server.** Đọc bằng `tarfile` dạng stream từng member, nội dung giữ trong RAM | `app/etcdiff.py` (`read_archive`, `compare_archives`) |
| Tên member phải là `etc` hoặc `etc/...`: không tuyệt đối, không `..`, không NUL, ≤ 4096 ký tự (`\` là ký tự thường — unit systemd escape); member sai bị bỏ qua và liệt kê kèm lý do (≤ 50, không trùng) | `member_name_problem` |
| Giới hạn: archive nén ≤ 64 MB; **mọi** byte đã giải nén tarfile đọc (header, PAX, thư mục, member bị từ chối) tính vào trần 512 MB (chống gzip bomb); mọi header vào trần 20 000; diff chỉ cho file text ≤ 256 KB, tổng diff ≤ 2 MB/host | hằng số đầu `etcdiff.py`, `_CountingReader` |
| Archive hiện tại bị xoá ngay sau khi so (chỉ giữ danh sách + diff trong `job_hosts.result_json`) | `runner.JobContext._etc` |
| Restore chỉ ghi **các file người dùng chọn**, phải là file thường trong archive checkpoint; server tự dựng `restore.tar.gz` mới từ đúng các file đó | `build_restore_archive`. API: 422 khi đường dẫn sai dạng (ngoài `etc/`), danh sách rỗng hay > 2 000 file; **400** `cannot restore: <file>: …` khi đường dẫn đúng dạng nhưng không phải file thường trong archive; 404 khi checkpoint không có archive (checkpoint của dry run) |
| Trên host, helper **tự kiểm từng member** trước khi ghi (dưới `etc/`, file thường, không trùng, ≤ 64 MB/file) — không dựa vào `filter=` của `tarfile` (Python cũ không có) | `check_restore_members` |
| **Kiểm mọi đích trước khi ghi**: dưới `<root>/etc`, thư mục cha là thư mục thật, đích không có / file thường / symlink; một đích sai → không ghi gì (kể cả backup) | `preflight_restore` |
| Ghi qua file tạm cùng thư mục + `fsync` + `os.replace` + `fsync` thư mục: symlink ở đích bị **thay**, không bị đi theo; lỗi giữa chừng → dừng, báo `restored`/`failed` từng file | `cmd_etc_restore`, `write_restored_file` |
| SELinux: file vừa ghi được `restorecon -F` (đúng nhãn, vd `shadow_t`); thiếu `restorecon` / lỗi → cảnh báo. ACL/xattr **không** được khôi phục | `selinux_relabel` |
| Bản hiện tại được backup trước vào `/var/backups/ansipatch/etc-restore-<job>.tar.gz` (file 0600, thư mục 0700) | helper |
| **Không bao giờ xoá file** trên host, không tự restart service | `etc.yml` |

Diff (`GET /api/jobs/{id}/etc-diff/{path}`) trả `text/plain` + `nosniff`, UI chèn bằng `textContent` trong
`<pre>`. Diff của `/etc/shadow` hiện cho admin như chính archive tải về (§2.7).

### 2.10 Rollback gắn với kế hoạch đã duyệt

Preview rollback trả `fingerprint` (packages) / `fingerprint_fs` (fs); UI gửi lại khi bấm. Kế hoạch đổi giữa
preview và POST (exclusions sửa, host được patch tiếp, snapshot bị thay) → **409**, không tạo job — người dùng
chỉ chạy đúng thứ họ đã xem. Trên host, helper từ chối hạ cấp gói đã đổi sau patch ("drifted"), trừ khi API
gửi `allow_drift`.

### 2.11 Rollback bằng filesystem snapshot

- **Mất dữ liệu có chủ đích:** mọi thứ ghi trên root sau checkpoint bị mất; mount riêng không bị đảo; host
  reboot. UI bắt chọn phương thức riêng + cảnh báo đỏ + confirm nêu tên host.
- Tên VG/LV/snapshot/subvolume/device do host báo về được kiểm regex (server `normalize_fs_snapshot`, helper
  `load_fs_plan`) trước khi vào dòng lệnh `lvconvert`/`btrfs`; tên snapshot phải mang đúng id job đã tạo nó.
  Lệnh chạy bằng argv (không shell).
- `lvremove` chỉ đụng LV `ansipatch-<n>` là **snapshot thật của LV root** (`lv_attr` + `origin`); LV khác
  trùng tên được để yên. Scan chỉ xoá snapshot mà server không còn biết và cũ hơn chính scan đó.

## 3. Dữ liệu trên server

| Thứ | Bảo vệ |
|---|---|
| `data/` (0700), `data/ansipatch.db*` kể cả `-wal`, `-shm`, bản `ansipatch.db.*` (0600) | DB chứa hash mật khẩu, hash phiên và **diff `/etc`** của job etc-diff (có thể gồm dòng `/etc/shadow`, khoá riêng). Mỗi lần khởi động `open_db()` đặt lại quyền (cài cũ tự sửa, log `restricted permissions …`); trên Windows (dev) chỉ log cảnh báo |
| `data/checkpoints/<job>/` (0700), `data/jobs/<id>/` (0700) | archive `/etc`, `checkpoint.json`, inventory, log thô |
| `data/initial-password.txt` (0600) | chỉ tồn tại tới lần đổi mật khẩu bắt buộc |
| Unit: `User=ansipatch`, `UMask=0077`, `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`, `ProtectKernelTunables`, `ProtectControlGroups`, `RestrictSUIDSGID`, `LockPersonality` | mọi file service tạo chỉ owner đọc; service không leo quyền cục bộ; `/usr`, `/boot`, `/etc` chỉ đọc. Không `ProtectHome` (khoá SSH, `known_hosts`, `~/.ansible` ở home) |
| Khoá SSH (`/home/ansipatch/.ssh/`, 0600) | đọc được khoá = root trên mọi host. Không để khoá trong `data/` hay thư mục dùng chung |

Không mã hoá at-rest: bảo vệ bằng quyền file và user riêng. Bản sao lưu chứa cùng bí mật
([DEPLOY.md](DEPLOY.md) §12).

## 4. Phía Ansible/SSH — mô hình tin cậy

### 4.1 Admin, service và host

- Mọi playbook chạy `become` (sudo) trên host, qua **một** khoá SSH của user service, với
  `ANSIBLE_PIPELINING=True`, `ANSIBLE_TIMEOUT=20`. User SSH ≠ root cần sudo **không mật khẩu cho mọi lệnh**.
  Hệ quả: admin AnsiPatch, user `ansipatch` trên server và bất kỳ ai đọc được khoá đều là root trên mọi host.
  Bảo vệ chính: đăng nhập (§2.2–§2.6), TLS, user service riêng (§3), giới hạn ai vào được 443.
- Không có `ansible.cfg` trong dự án: `/etc/ansible/ansible.cfg` của server hoặc `~/.ansible.cfg` của user
  service (nếu có) **vẫn được áp dụng** — đừng đặt ở đó thứ bạn không muốn mọi job dùng. Biến runner luôn ghi
  đè: [API.md](API.md) §7.4.

### 4.2 Host key

- `ANSIBLE_HOST_KEY_CHECKING=True` (ansible-runner mặc định tắt — AnsiPatch bật lại). Lần chạm đầu nhận key
  nhờ `StrictHostKeyChecking=accept-new` trong *Extra SSH arguments*; key **đổi** → job fail có chủ đích.
  `known_hosts` là `~/.ssh/known_hosts` của user service. Sửa *Extra SSH arguments* là **thay** cả chuỗi —
  bỏ `accept-new` thì host mới không vào được cho tới khi có key trong `known_hosts`.
- Muốn chặt hơn: nạp `known_hosts` trước (vân tay đã kiểm), dùng `-o StrictHostKeyChecking=yes`.

### 4.3 `ssh_common_args` (*Extra SSH arguments*): allow-list

Admin vốn là root trên mọi host, nhưng **không** nên chạy được lệnh tuỳ ý trên chính **server** AnsiPatch (máy
giữ khoá của mọi host): `-o ProxyCommand=<lệnh>` sẽ chạy lệnh đó bằng quyền service. Vì vậy
`SettingsIn.ssh_common_args` chỉ nhận `-o Key=Value` / `-oKey=Value` với `Key` (không phân biệt hoa thường)
thuộc `models.SSH_OPTION_KEYS`: StrictHostKeyChecking, UserKnownHostsFile, ConnectTimeout,
ConnectionAttempts, ServerAliveInterval, ServerAliveCountMax, ProxyJump, Port, IdentitiesOnly,
PreferredAuthentications, PubkeyAcceptedAlgorithms, HostKeyAlgorithms, KexAlgorithms, Ciphers, MACs,
LogLevel, ControlMaster, ControlPath, ControlPersist. `ProxyCommand`, `LocalCommand`, `PermitLocalCommand`,
`KnownHostsCommand`, `-F <file>`… → 422 nêu token. `ProxyJump` chỉ mở SSH tới bastion, không chạy lệnh cục bộ.
Giá trị đã lưu từ trước khi có allow-list không bị kiểm lại tới lần lưu Settings kế tiếp — xem lại sau khi
nâng cấp.

### 4.4 Host → server: dữ liệu không tin cậy

| Đầu vào | Giới hạn |
|---|---|
| Marker `ANSIPATCH_RESULT` | > 4 MB bị bỏ (không `json.loads`); mọi trường chuẩn hoá lại (độ dài, kiểu, regex tên gói/version/snapshot); `updates`/`changed` ≤ 20 000 phần tử |
| Log console | ≤ 64 KB mỗi dòng, ≤ 50 000 dòng mỗi job (rồi "log truncated") |
| Dump gói đã cài | đọc ≤ 32 MB (cắt ở cuối dòng, cảnh báo); file rỗng/lạ không bao giờ xoá inventory cũ |
| `checkpoint.json` fetch về | ≤ 64 MB, phải `kind: checkpoint` |
| Archive `/etc` | §2.9 |
| Tên VG/LV/subvolume/device | §2.11 |
| Import INI (từ admin, không phải host) | ≤ 2 dải số/dòng, ≤ 5 000 host/dòng và /lần import — tính trước khi mở rộng |

UI chỉ chèn dữ liệu host bằng `textContent` (hàm `h()`), không bao giờ qua HTML.

### 4.5 User thường trên host → root: thư mục helper

Helper là script Python mà root chạy, nên thư mục chứa nó phải chỉ root ghi được. Thư mục cũ
`/var/tmp/ansipatch-<job>` (ai cũng ghi được, id job đoán được) cho phép user thường tạo trước thư mục và thay
helper. Hiện tại (`ansible/tasks/helper_dir.yml`):

- `/var/lib/ansipatch` và `/var/lib/ansipatch/jobs`: root:root **0711** (chỉ root ghi/liệt kê; 0711 để
  `_apt` đi xuyên tới universe của rollback); thư mục job `/var/lib/ansipatch/jobs/<job>`: root:root **0700**.
- Trước khi upload helper: `stat` (`follow: false`) từng cấp → `assert` mỗi cấp hoặc chưa có, hoặc là thư mục
  thật (không symlink) của uid 0; sau khi tạo, thư mục job phải đúng 0700 của root. Sai → task fail, không
  chạy gì từ đó.
- Universe apt `/var/lib/ansipatch/jobs/<job>-apt` 0755 (sandbox `_apt` cần đọc), không chứa gì bí mật.

### 4.6 Host chạy chính AnsiPatch

Host có `address` trùng một địa chỉ của server (`ip -json addr`, hoặc phân giải hostname; tên host được phân
giải với ngân sách 5 s, cache 5 phút; lỗi = không) được đánh dấu `is_server`. UI hiện badge đỏ "this server"
và bắt xác nhận riêng trước khi reboot/patch/rollback nó — reboot server giết job đang chạy nó.

## 5. Những gì KHÔNG có (biết rõ để không hiểu nhầm)

- **RBAC / nhiều user**: chỉ một `admin`; không có quyền "chỉ xem".
- **Audit log** đầy đủ: chỉ log đăng nhập (journald) và lịch sử job (không ghi "ai bấm" — chỉ có `trigger`).
- **2FA / SSO / LDAP**: không.
- **TLS** tự thân: không — dùng nginx (§2.8). Cert tự ký: trình duyệt cảnh báo lần đầu; script dùng
  `--cacert` (hoặc `-k` khi thử).
- **Khoá tài khoản**, CAPTCHA: không (IP khoá tạm có trần 15 phút; tên user chỉ bị làm chậm).
- **HSTS** từ app: không (app không biết mình có sau TLS hay không) — nginx gửi.
- **Mã hoá** archive `/etc`, DB, bản sao lưu khi lưu: không — bảo vệ bằng quyền file (§3).
- Rate limit cho API ngoài đăng nhập / đổi mật khẩu: không.
- Kiểm chữ ký helper trên host: không — helper được copy mới mỗi job từ server qua SSH.

## 6. Báo lỗi bảo mật

Dự án nội bộ. Phát hiện lỗ hổng: báo trực tiếp người phụ trách qua kênh nội bộ, **không** ghi chi tiết khai
thác vào issue/chat chung. Kèm: phiên bản (*Settings → System* hoặc `<meta name="ansipatch-version">`), các
bước tái hiện, ảnh hưởng. Sửa xong: thêm test hồi quy vào `tests/test_security.py` và ghi vào
`CHANGELOG.md` mục *Security*.

## 7. Kiểm nhanh sau mỗi lần deploy

```bash
curl -skI https://<ansipatch-host>/ | grep -iE 'strict-transport|content-security|x-frame|nosniff|referrer|permissions'
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' http://<ansipatch-host>/                 # 301 https://…/
curl -sk -o /dev/null -w '%{http_code}\n' https://<ansipatch-host>/openapi.json                   # 401
curl -sk -o /dev/null -w '%{http_code}\n' --path-as-is https://<ansipatch-host>/static/../app/db.py   # 404
curl -s -m 5 http://<ansipatch-host>:8080/ ; echo "rc=$?"                                         # rc=7: refused
sudo stat -c '%a %U %n' /opt/ansipatch/data /opt/ansipatch/data/ansipatch.db                      # 700 / 600, ansipatch
systemctl show ansipatch -p User -p UMask -p ProtectSystem -p NoNewPrivileges
```

Sau một lần đăng nhập sai từ máy trạm, `journalctl -u ansipatch | grep ansipatch.auth` phải ghi IP của máy
trạm, **không** phải `127.0.0.1`.
