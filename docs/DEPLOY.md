# AnsiPatch — Cài đặt, nâng cấp, sao lưu

> Quy trình chuẩn để dựng một bản AnsiPatch chạy thật: user riêng `ansipatch`, code ở `/opt/ansipatch`,
> systemd + nginx TLS, proxy cho Launchpad. Áp dụng cho **bản hiện tại**. Vận hành hằng ngày và xử lý sự cố:
> [OPERATIONS.md](OPERATIONS.md); mô hình bảo mật: [SECURITY.md](SECURITY.md).
>
> Placeholder dùng trong tài liệu: `<ansipatch-host>` (tên/IP của server AnsiPatch), `<tag>` (tag git của
> bản cần cài, vd `v<version>`), `http://<proxy>:<port>` (proxy ra internet nếu có), `<host>` (host quản lý).

## 1. Yêu cầu

### 1.1 Server AnsiPatch

| Thứ | Yêu cầu |
|---|---|
| OS | Linux có systemd; đích đã thử: Ubuntu 22.04 / 24.04, Debian 13 |
| Python | ≥ 3.10 + `python3-venv` |
| Gói hệ thống | `openssh-client`, `nginx` (TLS), `openssl` (chứng chỉ §6), `curl` (kiểm §9), `git` nếu giải nén từ repo; `sqlite3` CLI là tuỳ chọn (mọi lệnh ở đây có bản Python) |
| Python packages | `requirements.txt` (FastAPI, uvicorn, pydantic, APScheduler 3.x, ansible-runner, ansible-core) — cài vào venv riêng bằng `./run.sh setup` |
| Bộ đã thử | Python 3.12.3, ansible-core 2.21.6, ansible-runner 2.4.3, nginx 1.24 (Ubuntu 24.04); Python 3.13.5, ansible-core 2.22.0, ansible-runner 2.4.3, nginx 1.26.3, systemd 257 (Debian 13). `requirements.txt` chỉ có cận dưới: bản ansible-core cài được quyết định Python tối thiểu trên host quản lý |
| Tài nguyên | 2 vCPU / 2 GB RAM đủ cho mặc định: mỗi job ≤ 25 fork `ansible-playbook` (~50–80 MB/fork) × *Max concurrent jobs* = 2. Đĩa: xem [OPERATIONS.md](OPERATIONS.md) §4 |
| Mạng ra | SSH (cổng của từng host) tới mọi host quản lý; HTTPS tới `api.launchpad.net` (tuỳ chọn, chọn snapshot cho rollback apt — qua proxy nếu cần) |
| Mạng vào | 443 (và 80 để redirect) cho trình duyệt; 8080 **chỉ** nghe 127.0.0.1 |

UI là HTML/JS/CSS thuần, không CDN, không webfont, không bước build: chạy được trong mạng không có internet.

Debian 13 so với Ubuntu: cùng tên gói (`python3-venv` kéo theo `python3.13-venv`); `/usr/sbin/nologin` có sẵn
(`/sbin` là symlink); `useradd --create-home` tạo home `0700` (Ubuntu `0750`) — không ảnh hưởng; ssh client
mặc định `HashKnownHosts yes` nên `known_hosts` bị băm: tìm host bằng `ssh-keygen -F <host>`, đừng `grep`.

### 1.2 Host quản lý

Mọi task chạy bằng `become` (sudo), qua SSH key, với `ANSIBLE_PIPELINING=True`.

| | Ubuntu / Debian (apt) | RHEL / Rocky / Alma 8+ (dnf) |
|---|---|---|
| Python | `python3` ≥ 3.9 với ansible-core 2.22 (bản cũ hơn nhận 3.8; mức thật của bản đã cài: `_PY_MIN` trong `.venv/lib/python3*/site-packages/ansible/module_utils/basic.py`). Ubuntu 22.04+ / Debian 12+ có sẵn | EL 9/10 có sẵn. **EL 8**: `platform-python` 3.6 không đủ → `dnf install python3.12` trước; interpreter discovery (`auto_silent`) tự chọn |
| SSH | user có key của AnsiPatch trong `authorized_keys` (root, hoặc user thường) | như bên trái |
| sudo | user ≠ root: **NOPASSWD cho mọi lệnh** (`<user> ALL=(ALL) NOPASSWD: ALL`) — kiểm bằng `sudo -n true` | như bên trái |
| `requiretty` | phải **tắt** (pipelining không có tty) | EL cũ có `Defaults requiretty`: bỏ hoặc `Defaults:<user> !requiretty` |
| Gói nên có | `psmisc` (`fuser`: phát hiện khoá apt chính xác, thiếu thì dùng `pgrep`); `needrestart` (tuỳ chọn *Restart services* của rollback) | `dnf-plugins-core` (plugin `needs-restarting`, cài bằng `dnf install 'dnf-command(needs-restarting)'`; `dnf-utils`/`yum-utils` là tên cũ): reboot-required và restart service sau rollback. Thiếu → job reboot bỏ qua host kèm warning |
| Rollback gói | **chỉ Ubuntu**, amd64/i386: host phải tới được `snapshot.ubuntu.com` qua proxy apt của **host** (`Acquire::http::Proxy`); universe snapshot ~20 MB package lists + các `.deb` trong `/var/lib/ansipatch/jobs/<job>-apt` | bản cũ phải còn trong repo đang bật (một point release) |
| Rollback filesystem | root trên LVM (thin/thick) hoặc btrfs subvolume mount theo tên; `lvm2` hoặc `btrfs-progs`; `grub-reboot` + `update-grub` (gói GRUB của distro); initramfs có lvm2 (merge chạy lúc kích hoạt LV) | `lvm2`; `grubby` (BLS); initramfs có lvm2 |
| Khôi phục `/etc` trên SELinux | — | `restorecon` (`policycoreutils`) |
| Đĩa | `/var/lib/ansipatch/jobs/<job>`: helper + archive `/etc` (~0,5 MB) trong lúc job chạy; rollback apt thêm universe ~20 MB + `.deb`; `/var/backups/ansipatch/` lớn dần theo mỗi lần khôi phục `/etc` | như bên trái (không có universe) |

Đã thử trên lab: Ubuntu 24.04, Debian 13, AlmaLinux 8/9/10, Rocky 9.

## 2. User dịch vụ và thư mục

```bash
sudo apt install -y python3-venv openssh-client nginx openssl curl
sudo useradd --system --user-group --create-home --home-dir /home/ansipatch \
     --shell /usr/sbin/nologin ansipatch
sudo install -d -o ansipatch -g ansipatch -m 0755 /opt/ansipatch
sudo install -d -o ansipatch -g ansipatch -m 0700 /home/ansipatch/.ssh
```

Vì sao user riêng: service giữ khoá SSH vào **mọi** host và DB có diff `/etc`; user đăng nhập thường
(`ubuntu`) dùng chung cho nhiều việc khác. Home phải có thật: khoá SSH, `known_hosts` và `~/.ansible` (tmp
của ansible) nằm ở đó — vì thế unit **không** dùng `ProtectHome`.

## 3. Lấy code

Hai máy: **máy dev** (có clone của repo; repo chưa có remote công khai nên server không `git clone` được) và
**server** (`<ansipatch-host>`). Luôn cài từ một **tag** đã kiểm, không bao giờ chép cả thư mục làm việc
(`.git/`, `.venv/` của máy dev, `data/` thử nghiệm sẽ đi theo và đè lên bản cài).

1. **Máy dev** — đóng gói đúng tag, chỉ các thư mục cần cho server:

   ```bash
   git -C <đường-dẫn-clone> archive --format=tar.gz -o ansipatch-<tag>.tar.gz <tag>        app ansible static deploy tests run.sh requirements.txt requirements-dev.txt pytest.ini
   ```

   Kiểm nhanh gói: `tar -tzf ansipatch-<tag>.tar.gz | head` phải thấy `app/__init__.py`; `grep -h __version__`
   sau khi giải nén (bước 3) phải ra đúng bản của `<tag>`.

2. **Máy dev** — chép sang server:

   ```bash
   scp ansipatch-<tag>.tar.gz <ansipatch-host>:/tmp/
   ```

3. **Server** — giải nén vào `/opt/ansipatch` với quyền user `ansipatch` (§2), trả lại bit thực thi:

   ```bash
   sudo -u ansipatch tar -xzf /tmp/ansipatch-<tag>.tar.gz -C /opt/ansipatch
   sudo chmod 0755 /opt/ansipatch/run.sh     # git archive trên Windows làm mất bit +x
   grep __version__ /opt/ansipatch/app/__init__.py
   rm /tmp/ansipatch-<tag>.tar.gz
   ```

`tests/` + `pytest.ini` cho phép `./run.sh test` trên server; `deploy/` chứa unit và site nginx mẫu.
Khi repo có remote: `git clone --depth 1 --branch <tag> <url> /tmp/ansipatch-src` trên **server** rồi
`git -C /tmp/ansipatch-src archive …` thay bước 1–2; vẫn không clone thẳng vào `/opt/ansipatch` để `.git/`
không nằm cạnh bản cài.

## 4. Virtualenv (sau proxy)

```bash
cd /opt/ansipatch
sudo -u ansipatch env HTTPS_PROXY=http://<proxy>:<port> HTTP_PROXY=http://<proxy>:<port> ./run.sh setup
```

`setup` tạo `.venv` và cài **chỉ** `requirements.txt`. `./run.sh test` cài thêm `requirements-dev.txt` (cần
mạng mỗi lần) rồi chạy pytest. Không có internet: chuẩn bị wheel trên máy khác (`pip download -r
requirements.txt -d wheels/`) rồi `pip install --no-index --find-links wheels/ -r requirements.txt`.

## 5. systemd

```bash
sudo cp /opt/ansipatch/deploy/ansipatch.service /etc/systemd/system/ansipatch.service
sudo systemctl daemon-reload
```

Unit mẫu ([`deploy/ansipatch.service`](../deploy/ansipatch.service)) và lý do từng dòng:

| Dòng | Vì sao |
|---|---|
| `User=ansipatch`, `Group=ansipatch`, `WorkingDirectory=/opt/ansipatch` | user riêng (§2) |
| `UMask=0077` | mọi file service tạo (DB, thư mục job, archive `/etc`) chỉ owner đọc được; app còn tự đặt `data/` 0700, `data/ansipatch.db*` 0600 mỗi lần khởi động |
| `ExecStart=… uvicorn app.main:app --host 127.0.0.1 --port 8080 --workers 1 --forwarded-allow-ips 127.0.0.1` | chỉ nghe localhost (nginx làm TLS); **một** worker (hàng đợi + lịch nằm trong process); chỉ tin `X-Forwarded-*` từ nginx (IP thật cho hãm đăng nhập, cookie `Secure`). Đổi chỗ bind hoặc đưa nginx sang máy khác → đổi **cả** `--host` và `--forwarded-allow-ips` |
| `Restart=on-failure` | process chết thì lên lại; job đang chạy thành `interrupted`, được dọn + quét lại |
| `TimeoutStopSec=60` | app chờ job/cleanup tối đa 40 s khi dừng rồi mới đóng DB |
| `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`, `ProtectKernelTunables`, `ProtectControlGroups`, `RestrictSUIDSGID`, `LockPersonality` | hardening: server không bao giờ cần sudo cục bộ (mọi `become` chạy trên host quản lý); `/usr`, `/boot`, `/etc` chỉ đọc |
| **không** `ProtectHome` | khoá SSH, `known_hosts`, `~/.ansible` ở home của service |
| **không** `ProtectClock` | từng gây EPERM khi truy cập thiết bị trên systemd 249 |

`ANSIPATCH_DATA_DIR` (mặc định `/opt/ansipatch/data`, tức `data/` cạnh `app/`, không phụ thuộc thư mục
hiện tại): nếu đổi, đặt `Environment=ANSIPATCH_DATA_DIR=…` trong unit **và** export cùng giá trị khi chạy
lệnh CLI (`app.idle`, `reset-password`), nếu không chúng đọc nhầm DB.

**Hardening chặn một thứ gì đó?** Dấu hiệu: journal có `Read-only file system` / `Permission denied` trên
đường dẫn dưới `/usr`, `/boot`, `/etc`. Đừng xoá cả khối hardening; thêm drop-in
`sudo systemctl edit ansipatch` với `ReadWritePaths=<đường dẫn>` (hoặc chuyển dữ liệu ra `/var/lib` hay
`/opt`). Kiểm cấu hình thật: `systemctl show ansipatch -p ProtectSystem -p UMask -p User`,
`systemd-analyze security ansipatch`. Unit mẫu cho điểm **8.0 EXPOSED** (systemd 257, Debian 13): bình
thường cho unit này — điểm chỉ phản ánh các mục ở bảng trên; những mục còn `✗` (`PrivateNetwork`,
`SystemCallFilter`, `CapabilityBoundingSet`, `ProtectHome`, `ProtectClock`…) bị bỏ có chủ đích hoặc chưa
được thử với `ansible-playbook`/ssh. Cùng bản systemd mà điểm đổi sau một lần nâng cấp = unit đã đổi, xem `diff` ở §10.

### 5.1 Proxy cho Launchpad (drop-in)

systemd **không** đọc `/etc/environment`. Chỉ cần khi *Settings → Snapshot lookup* = `launchpad` và server
phải đi qua proxy:

```ini
# sudo systemctl edit ansipatch   (→ /etc/systemd/system/ansipatch.service.d/override.conf)
[Service]
Environment=HTTPS_PROXY=http://<proxy>:<port>
Environment=HTTP_PROXY=http://<proxy>:<port>
Environment=NO_PROXY=localhost,127.0.0.1,::1,<mạng nội bộ>,<miền nội bộ>
```

`systemctl edit` mở trình soạn thảo, cần một terminal (qua `ssh host '<lệnh>'` không tty nó báo `Cannot edit
units interactively if not on a tty`). Không tương tác: systemd ≥ 256 (Debian 13) có `sudo systemctl edit
--stdin ansipatch < override.conf`; bản cũ hơn (Ubuntu 24.04 là 255): `sudo install -d
/etc/systemd/system/ansipatch.service.d` rồi `sudo tee /etc/systemd/system/ansipatch.service.d/override.conf
< override.conf`.

```bash
sudo systemctl daemon-reload && sudo systemctl restart ansipatch
sudo cat /proc/$(systemctl show -p MainPID --value ansipatch)/environ | tr '\0' '\n' | grep -i proxy
```

Cài mới (đang theo thứ tự tài liệu): `restart` ở đây **khởi động** service lần đầu (tạo admin, §7) trước khi
có nginx — vô hại, nhưng có thể chỉ `daemon-reload` bây giờ và chạy lệnh kiểm `environ` sau §7.

Chỉ các lời gọi HTTP của chính server (Launchpad) dùng proxy này; SSH tới host không đi qua nó, và host tải
từ snapshot.ubuntu.com qua proxy apt **của host**. Không có proxy/không ra được internet: mỗi preview cần tra
cứu chờ 15 s rồi Launchpad bị bỏ qua 5 phút (gói rơi về nguồn *install time*, có cảnh báo).

## 6. nginx + TLS

```bash
# chứng chỉ tự ký (thay bằng chứng chỉ thật khi có — cùng đường dẫn)
sudo install -d -m 0755 /etc/ansipatch/tls
sudo openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 825 \
  -subj "/CN=<ansipatch-host>" -addext "subjectAltName=IP:<server ip>,DNS:<server name>" \
  -keyout /etc/ansipatch/tls/ansipatch.key -out /etc/ansipatch/tls/ansipatch.crt
sudo chmod 0600 /etc/ansipatch/tls/ansipatch.key        # nginx master (root) đọc; worker không cần

sudo cp /opt/ansipatch/deploy/nginx/ansipatch.conf /etc/nginx/sites-available/ansipatch.conf
sudo ln -s /etc/nginx/sites-available/ansipatch.conf /etc/nginx/sites-enabled/ansipatch.conf
sudo rm -f /etc/nginx/sites-enabled/default     # site mặc định của Ubuntu cũng là default_server → nginx -t lỗi
sudo nginx -t && sudo systemctl reload nginx
```

Site mẫu ([`deploy/nginx/ansipatch.conf`](../deploy/nginx/ansipatch.conf)): `:80` → `301 https://`; `:443`
TLS 1.2/1.3, session ticket tắt, `proxy_pass http://127.0.0.1:8080` với `Host $http_host` (giữ nguyên cả
cổng — WebSocket so `Origin` với `Host`), `X-Forwarded-For`, `X-Forwarded-Proto https`; location `/ws/` cho
console (`Upgrade`, read/send timeout 3600 s); `client_max_body_size 2m` (import INI); HSTS
`max-age=86400`. Header bảo mật (CSP…) do app phát — đừng thêm lần nữa ở nginx.

**Gia hạn chứng chỉ tự ký** (825 ngày): `sudo openssl x509 -enddate -noout -in
/etc/ansipatch/tls/ansipatch.crt`; trước hạn chạy lại lệnh `openssl req` ở trên rồi `sudo systemctl reload
nginx` (trình duyệt sẽ hỏi chấp nhận lại). **Chứng chỉ tin cậy**: đặt cert (kèm chain) và key vào hai đường
dẫn trên, reload, rồi nâng HSTS lên `max-age=31536000` trong site. Không nâng HSTS khi vẫn dùng cert tự ký.

## 7. Chạy lần đầu

```bash
sudo systemctl enable --now ansipatch
sudo journalctl -u ansipatch -n 30 --no-pager           # "AnsiPatch first run: admin account created"
sudo cat /opt/ansipatch/data/initial-password.txt        # 0600, chỉ root/ansipatch đọc được
```

Mật khẩu **không** được in ra log, chỉ đường dẫn. Mở `https://<ansipatch-host>/`, đăng nhập `admin`, đặt
mật khẩu mới (≥ 8 ký tự; file bị xoá sau khi đổi). Quên: `cd /opt/ansipatch && sudo -u ansipatch
./run.sh reset-password` (ghi mật khẩu mới vào cùng file, đăng xuất mọi phiên).

File có hai dòng `username: admin` / `password: <mật khẩu>`. Không có trình duyệt: `curl -c cj` `POST
/api/login` (`{"username","password"}`) rồi `curl -b cj -H "X-Requested-With: ansipatch"` `POST /api/password`
(`{"current_password","new_password"}`) — [API.md](API.md).

## 8. Khoá SSH và known_hosts

```bash
sudo -u ansipatch ssh-keygen -t ed25519 -N '' -f /home/ansipatch/.ssh/id_ed25519
sudo cat /home/ansipatch/.ssh/id_ed25519.pub     # đưa vào authorized_keys của user trên từng host
# kiểm từng host: đăng nhập được VÀ sudo không hỏi mật khẩu (accept-new: như app, ghi host key vào known_hosts)
sudo -u ansipatch ssh -o StrictHostKeyChecking=accept-new -i /home/ansipatch/.ssh/id_ed25519 \
     <user>@<host> 'sudo -n true && echo OK'
```

Thiếu `-o StrictHostKeyChecking=accept-new`, lần chạm đầu ssh hỏi `yes/no` — chạy không tty (script,
`ssh server '<lệnh>'`) thì thất bại ngay với `Host key verification failed`.

Rồi *Settings → Private key path* = `/home/ansipatch/.ssh/id_ed25519` (để trống = mặc định của ssh:
`~/.ssh/id_*` của user `ansipatch`, ssh-agent). Host key được nhận ở lần chạm đầu nhờ
`StrictHostKeyChecking=accept-new` trong *Extra SSH arguments* và ghi vào
`/home/ansipatch/.ssh/known_hosts`; key **đổi** (host cài lại) bị từ chối — `sudo -u ansipatch ssh-keygen -R
<host>`. Muốn khoá chặt hơn: điền sẵn `known_hosts` bằng `ssh-keyscan` đã kiểm vân tay, rồi đổi thành
`-o StrictHostKeyChecking=yes`.

Thêm host: *Hosts → Import INI* hoặc *Add host* ([FEATURES.md](FEATURES.md) §3).

## 9. Kiểm nhanh (smoke test)

```bash
systemctl is-active ansipatch nginx
curl -skI https://<ansipatch-host>/ | grep -iE 'strict-transport|content-security|x-frame'
curl -sk https://<ansipatch-host>/ | grep -o 'ansipatch-version" content="[^"]*'    # bản đang chạy
curl -s -o /dev/null -w '%{http_code}\n' http://<ansipatch-host>/                  # 301
curl -sk -o /dev/null -w '%{http_code}\n' https://<ansipatch-host>/openapi.json   # 401
curl -s -m 5 http://<ansipatch-host>:8080/ ; echo "rc=$?"                          # từ máy khác: rc=7 (refused)
cd /opt/ansipatch && sudo -u ansipatch .venv/bin/python -c \
  "import sqlite3; print(sqlite3.connect('file:data/ansipatch.db?mode=ro', uri=True).execute('PRAGMA user_version').fetchone()[0])"
sudo stat -c '%a %n' /opt/ansipatch/data /opt/ansipatch/data/ansipatch.db       # 700, 600 (sudo: data/ là 0700)
```

Trong UI: *Settings → System* (ansible-core, ansible-runner, `ansible-playbook` tìm thấy, *Server
addresses*); scan **một** host và xem job xanh; đăng nhập sai một lần từ máy trạm rồi
`journalctl -u ansipatch | grep ansipatch.auth` phải ghi IP máy trạm, **không** phải `127.0.0.1` (nếu là
127.0.0.1: thiếu `--forwarded-allow-ips`). Bộ kiểm header đầy đủ: [SECURITY.md](SECURITY.md) §7.

## 10. Nâng cấp

Restart giết `ansible-playbook` của mọi job đang chạy (systemd dừng cả cgroup), nên chỉ nâng cấp khi rảnh.
Migration schema chạy tự động lúc khởi động và **một chiều**.

Chạy các lệnh dưới trong **cùng một** shell (biến `$OLD` dùng ở bước 2):

```bash
cd /opt/ansipatch
OLD=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' app/__init__.py)

# 1. rảnh? (đọc DB trực tiếp, không cần đăng nhập; exit 0 = rảnh, 1 = bận, 2 = không đọc được DB)
sudo -u ansipatch .venv/bin/python -m app.idle      # không in "idle: ..." → DỪNG ở đây, chờ job xong
# (muốn chặn job mới trong lúc nâng cấp: tắt các schedule sắp tới trong UI)

# 2. dừng + backup toàn bộ data/ (DB, archive /etc, thư mục job) và code cũ
sudo systemctl stop ansipatch
sudo tar -C /opt/ansipatch -czf /root/ansipatch-backup-$OLD-$(date +%Y%m%d%H%M).tgz \
     data app ansible static deploy tests run.sh requirements.txt requirements-dev.txt pytest.ini

# 3. thay code: xoá thư mục code cũ (kể cả __pycache__ và file đã bị bỏ ở bản mới), giữ data/ và .venv/
cp requirements.txt /tmp/ansipatch-requirements.old
sudo rm -rf app ansible static deploy tests
sudo -u ansipatch tar -xzf /tmp/ansipatch-<tag>.tar.gz -C /opt/ansipatch
sudo chmod 0755 run.sh

# 4. dependency đổi?
cmp -s requirements.txt /tmp/ansipatch-requirements.old || \
  sudo -u ansipatch env HTTPS_PROXY=http://<proxy>:<port> .venv/bin/pip install -r requirements.txt

# 5. file deploy đổi? (unit, site nginx: áp tay, giữ tuỳ biến của bạn)
diff -u /etc/systemd/system/ansipatch.service deploy/ansipatch.service
diff -u /etc/nginx/sites-available/ansipatch.conf deploy/nginx/ansipatch.conf

# 6. chạy + kiểm (start trả về trước khi uvicorn nghe cổng: chờ vài giây, nếu không curl nhận 502 của nginx)
sudo systemctl daemon-reload && sudo systemctl start ansipatch && sleep 5
sudo journalctl -u ansipatch -n 50 --no-pager      # "Application startup complete", không traceback; "restricted permissions" chỉ lần đầu là bình thường
curl -sk https://<ansipatch-host>/ | grep -o 'ansipatch-version" content="[^"]*'
```

Rồi kiểm `PRAGMA user_version` (§9), *Settings → System*, scan một host. Đọc mục của bản mới trong
[CHANGELOG.md](../CHANGELOG.md) trước khi nâng cấp: thay đổi unit (vd đổi user chạy — §13), setting cần xem
lại (*Extra SSH arguments* lưu từ trước khi có allow-list không bị kiểm lại tới lần lưu kế tiếp), thư mục
helper trên host đổi chỗ… Trình duyệt tự lấy UI mới (`?v=<version>` + `no-cache`), không cần Ctrl+F5.

Chỉ sửa file trong `static/`: chép file đó là đủ, **không** cần restart (`/` đọc `index.html` mỗi request).

Lỡ restart khi đang có job: job kết thúc `failed` với `interrupted: AnsiPatch was stopped while the job ran`,
lần khởi động sau tự dọn thư mục helper trên host và xếp job quét lại; job `queued` vẫn giữ và chạy sau
restart ([OPERATIONS.md](OPERATIONS.md) §5).

## 11. Hạ cấp

Schema chỉ đi lên: code cũ **không** mở được DB đã migrate lên schema mới hơn một cách an toàn. Hạ cấp = code
cũ **và** backup `data/` chụp trước khi nâng cấp (dữ liệu phát sinh sau đó — job, checkpoint — mất).

```bash
sudo systemctl stop ansipatch
cd /opt/ansipatch
sudo rm -rf app ansible static deploy tests data
sudo tar -xzf /root/ansipatch-backup-<bản cũ>-<thời điểm>.tgz -C /opt/ansipatch     # code + data cũ
sudo rm -f data/ansipatch.db-wal data/ansipatch.db-shm    # WAL của DB mới không được áp lên DB cũ
sudo chown -R ansipatch:ansipatch /opt/ansipatch
# requirements của bản cũ khác? .venv/bin/pip install -r requirements.txt
sudo systemctl start ansipatch
```

Unit và site nginx: trả bản cũ nếu bạn đã đổi chúng. Host quản lý: thư mục helper của bản cũ có thể ở chỗ
khác (bản cũ dùng `/var/tmp/ansipatch-<job>`); job do bản mới bỏ dở được dọn tay theo
[OPERATIONS.md](OPERATIONS.md) §6.

## 12. Sao lưu và khôi phục

**Sao lưu gì** (đều chứa bí mật — cất ở chỗ chỉ admin đọc được, nên mã hoá):

| Thứ | Ở đâu | Vì sao |
|---|---|---|
| Toàn bộ `data/` | `/opt/ansipatch/data` | DB (host, lịch sử, checkpoint, hash mật khẩu, diff `/etc`), archive `/etc` của checkpoint (cần cho Compare/Restore và tải về), thư mục job |
| Khoá SSH + `known_hosts` | `/home/ansipatch/.ssh/` | vào mọi host |
| Unit + drop-in | `/etc/systemd/system/ansipatch.service`, `ansipatch.service.d/` | proxy, tuỳ biến |
| Site nginx + TLS | `/etc/nginx/sites-available/ansipatch.conf`, `/etc/ansipatch/tls/` | |

**Nóng** (service vẫn chạy) — DB bằng backup API của SQLite (nhất quán; `cp` thẳng file đang mở ở chế độ WAL
có thể thiếu dữ liệu), phần còn lại bằng tar:

```bash
cd /opt/ansipatch
sudo -u ansipatch .venv/bin/python -c "import sqlite3; sqlite3.connect('data/ansipatch.db').backup(sqlite3.connect('data/ansipatch.db.bak'))"
sudo tar -C /opt/ansipatch --ignore-failed-read -czf /root/ansipatch-data-$(date +%Y%m%d).tgz data/ansipatch.db.bak data/checkpoints
sudo rm data/ansipatch.db.bak
```

`data/checkpoints/` chỉ có sau job patch đầu tiên: trên bản cài mới tar chỉ cảnh báo `data/checkpoints:
Warning: Cannot stat` (exit 0 nhờ `--ignore-failed-read`; thiếu cờ này tar exit 2 và cảnh báo "Exiting with
failure status").

**Nguội** (chắc chắn nhất): `app.idle` → `systemctl stop ansipatch` → `tar` cả `data/` → start. Khi đóng sạch
SQLite gộp WAL vào file chính.

**Khôi phục**: cài **đúng bản code** của bản sao lưu (hoặc mới hơn — migration sẽ chạy), dừng service, giải
nén `data/` (nếu từ bản sao nóng: đổi tên `ansipatch.db.bak` → `ansipatch.db`), xoá
`data/ansipatch.db-wal` / `-shm` còn sót, `chown -R ansipatch:ansipatch data`, start (quyền 0700/0600 được
đặt lại tự động), rồi kiểm như §9. Kiểm file sao lưu:
`python3 -c "import sqlite3; c=sqlite3.connect('ansipatch.db.bak'); print(c.execute('PRAGMA integrity_check').fetchone(), c.execute('PRAGMA user_version').fetchone())"`.

## 13. Chuyển một bản cài đang chạy bằng user đăng nhập sang user `ansipatch`

Bản cài cũ thường ở `/home/<user>/ansipatch`, chạy `User=<user>`. Chuyển sang `/opt/ansipatch` + user riêng:

```bash
OLD=/home/<user>/ansipatch
cd $OLD && .venv/bin/python -m app.idle && sudo systemctl stop ansipatch
# 1. user + thư mục (§2), code đúng bản đang chạy (§3), venv MỚI (§4) — không chép .venv: đường dẫn tuyệt đối bên trong
# 2. dữ liệu
sudo cp -a $OLD/data /opt/ansipatch/
sudo chown -R ansipatch:ansipatch /opt/ansipatch
# 3. khoá + known_hosts (không có known_hosts cũ: host được nhận lại theo accept-new)
sudo install -o ansipatch -g ansipatch -m 0600 /home/<user>/.ssh/<khoá của AnsiPatch> /home/ansipatch/.ssh/id_ed25519
sudo install -o ansipatch -g ansipatch -m 0644 /home/<user>/.ssh/known_hosts /home/ansipatch/.ssh/known_hosts
# 4. unit mới (giữ drop-in proxy đang có), chạy
sudo cp /opt/ansipatch/deploy/ansipatch.service /etc/systemd/system/ansipatch.service
sudo systemctl daemon-reload && sudo systemctl start ansipatch
```

Sau đó: *Settings → Private key path* = `/home/ansipatch/.ssh/id_ed25519` (giá trị cũ trỏ vào home user cũ —
job sẽ lỗi khoá cho tới khi sửa), scan một host, kiểm §9. Giữ `$OLD` vài ngày làm đường lui rồi xoá (nó chứa
DB, archive `/etc` và có thể khoá SSH). Lần khởi động đầu app tự siết quyền `data/` cũ (log
`restricted permissions …`).

## 14. Gỡ cài đặt

```bash
cd /opt/ansipatch && sudo -u ansipatch .venv/bin/python -m app.idle
# sao lưu trước nếu cần giữ lịch sử (§12)
sudo systemctl disable --now ansipatch
sudo rm -rf /etc/systemd/system/ansipatch.service /etc/systemd/system/ansipatch.service.d
sudo systemctl daemon-reload
sudo rm -f /etc/nginx/sites-enabled/ansipatch.conf /etc/nginx/sites-available/ansipatch.conf
# trả site mặc định đã xoá ở §6 (không có site nào: nginx chạy nhưng không nghe cổng nào)
sudo ln -sf /etc/nginx/sites-available/default /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
sudo rm -rf /etc/ansipatch /opt/ansipatch
sudo userdel -r ansipatch        # "mail spool (/var/mail/ansipatch) not found" là bình thường (exit 0)
# còn lại: bản sao lưu §10/§12 (DB: hash mật khẩu, diff /etc) và gói cài — cất chỗ an toàn hoặc xoá
sudo sh -c 'ls -l /root/ansipatch-*.tgz /tmp/ansipatch-*.tar.gz'     # sh -c: /root là 0700, glob phải mở bởi root
```

Trên từng host quản lý (tuỳ chọn): xoá `/var/lib/ansipatch`, `/var/backups/ansipatch`; snapshot AnsiPatch
(`lvs | grep ansipatch-` → `lvremove <vg>/ansipatch-<n>`; btrfs: `btrfs subvolume delete
<top>/.ansipatch/snap-<n>`); khoá của AnsiPatch trong `authorized_keys` và quy tắc sudoers đã thêm cho nó.
