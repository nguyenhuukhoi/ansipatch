# AnsiPatch — Vận hành

> Dành cho người trực: log ở đâu, theo dõi gì, đĩa lớn dần ra sao, khi có sự cố thì hệ thống tự làm gì và bạn
> phải làm gì. Áp dụng cho **bản hiện tại**, với bản cài theo [DEPLOY.md](DEPLOY.md) (`/opt/ansipatch`, user
> `ansipatch`, unit `ansipatch`). Ý nghĩa từng setting: [FEATURES.md](FEATURES.md) §10. Truy vấn SQL hay
> dùng: [DATABASE.md](DATABASE.md) §9.

Mọi lệnh Python dưới đây chạy trong `/opt/ansipatch` bằng venv của service; DB mở ở chế độ chỉ đọc:

```bash
cd /opt/ansipatch
q() { sudo -u ansipatch .venv/bin/python -c "import sqlite3,sys; c=sqlite3.connect('file:data/ansipatch.db?mode=ro', uri=True); [print(*r, sep=' | ') for r in c.execute(sys.argv[1])]" "$1"; }
q "PRAGMA user_version"
```

## 1. Log ở đâu

| Nguồn | Nội dung | Cách xem |
|---|---|---|
| journald, unit `ansipatch` | log của app theo logger: `ansipatch.main` (khởi động, quyền `data/`), `ansipatch.auth` (mọi lần đăng nhập, khoá IP, đổi mật khẩu), `ansipatch.runner` (job queued/finished, cleanup, crash), `ansipatch.scheduler` (bắn schedule, housekeeping, one-off bị lỡ), `ansipatch.db`; uvicorn (request) | `journalctl -u ansipatch -f`, `… \| grep ansipatch.auth` |
| Bảng `job_events` | log console của từng job (mỗi dòng ≤ 64 KB, ≤ 50 000 dòng/job rồi một dòng "log truncated") | trang job; `GET /api/jobs/{id}/log` (toàn bộ, text); `GET /api/jobs/{id}/events?after_id=` (≤ 20 000 dòng mỗi lần) |
| `data/jobs/<id>/artifacts/run/stdout` | output thô đầy đủ của `ansible-playbook` (không bị cắt) | `sudo less` |
| `data/jobs/<id>/cleanup/` | lần chạy `cleanup.yml` của job đó | `artifacts/run/stdout` bên trong |
| nginx | `/var/log/nginx/access.log`, `error.log` (502 = app không chạy, lỗi TLS) | |
| Trên host | `/var/log/apt/history.log`, `/var/log/dpkg.log`, `dnf history`; bản `/etc` trước khi restore ở `/var/backups/ansipatch/` | SSH |

Chuỗi đáng grep trong journal:

| Chuỗi | Nghĩa |
|---|---|
| `Traceback`, `dispatcher failed`, `job N crashed` | bug — gửi kèm job id |
| `restricted permissions` | app vừa siết quyền `data/` (bình thường ở lần khởi động đầu sau khi cài/chuyển) |
| `failed login`, `locked for`, `slowed login`, `too many` | dò mật khẩu |
| `giving up after 3 attempt(s)` | có host phải dọn tay (§6) |
| `missed its time` | schedule một lần bị lỡ vì AnsiPatch tắt |
| `housekeeping: removed` | retention chạy (03:17) |
| `stop: N job/cleanup run(s) still busy`, `database is closed` | service dừng khi còn việc dở (job sẽ được dọn + quét lại lần sau) |
| `could not start ansible-runner`, `ansible-runner is not installed` | venv hỏng / thiếu gói |

## 2. Theo dõi gì

| Kiểm | Lệnh / nơi xem | Bình thường |
|---|---|---|
| Service sống | `systemctl is-active ansipatch nginx` | `active` ×2 |
| App trả lời | `curl -skI https://<ansipatch-host>/` | 200; `/api/*` không đăng nhập → 401 |
| Phiên bản, ansible | *Settings → System* hoặc `GET /api/system` | ansible-core/runner có giá trị, `ansible-playbook` có đường dẫn |
| Hàng đợi | `sudo -u ansipatch .venv/bin/python -m app.idle` (exit 0 rảnh / 1 bận / 2 DB không đọc được) | job không kẹt `running` hàng giờ quá *Job timeout* |
| Job lỗi | Dashboard *Last problem job*; `q "SELECT id, kind, status, name FROM jobs WHERE status IN ('failed','partial') ORDER BY id DESC LIMIT 10"` | không có job lỗi mới chưa xem |
| Dọn dẹp tồn | `q "SELECT id, kind, summary_json FROM jobs WHERE cleanup_pending = 1 AND status NOT IN ('queued','running')"` | rỗng (khác rỗng = host chưa dọn được, tự thử lại lần khởi động sau) |
| Schedule lỗi | trang Schedules (chữ đỏ dưới tên); `q "SELECT name, last_error FROM schedules WHERE last_error IS NOT NULL"` | rỗng |
| Host stale / unreachable | Dashboard tile *Stale*, *Unreachable* | 0, hoặc đã biết lý do |
| Đĩa server | `sudo sh -c 'du -sh /opt/ansipatch/data /opt/ansipatch/data/*'` (glob phải mở bởi root: `data/` là 0700), `df -h /opt` | xem §4 |
| Chứng chỉ | `sudo openssl x509 -enddate -noout -in /etc/ansipatch/tls/ansipatch.crt` | còn > 30 ngày |
| Launchpad | preview rollback không có cảnh báo `Launchpad not reachable`; từ server: `curl -sI -x http://<proxy>:<port> https://api.launchpad.net/1.0/ \| head -1` (bỏ `-x` khi không có proxy) | `HTTP/… 200` |
| Chỗ trống snapshot trên host LVM | `sudo vgs`, `sudo lvs -o lv_name,data_percent,metadata_percent` trên host | VG còn ≥ *Thick LVM snapshot size*; thin pool không gần đầy (AnsiPatch **không** kiểm pool trước khi chụp) |
| Snapshot AnsiPatch còn hợp lệ | trang host → *Filesystem snapshot*; `lvs` (`Snap%` của thick < 100) | |

## 3. Múi giờ

| Thứ | Theo giờ nào |
|---|---|
| Cron của schedule, housekeeping 03:17, ngày của biểu đồ *Job history* | giờ địa phương của **server** |
| `once_at` (schedule một lần, *Run at* của rollback) | nhập và hiển thị theo giờ **trình duyệt**, lưu UTC |
| Mọi thời điểm trong API/DB | UTC ISO `YYYY-MM-DDTHH:MM:SSZ`; UI đổi sang giờ trình duyệt |
| Snapshot ID của checkpoint (`YYYYMMDDTHHMMSSZ`) | đồng hồ **host**, UTC |

Đổi múi giờ server làm cron chạy theo giờ mới sau khi restart. Đồng hồ host sai (không NTP) làm snapshot ID
sai → rollback apt chọn nhầm snapshot; giữ NTP trên cả server và host.

## 4. Đĩa lớn dần

| Thứ | Tăng theo | Ước lượng | Dọn |
|---|---|---|---|
| `job_events` (trong DB) + `data/jobs/<id>/artifacts/run/stdout` | mỗi job (log nằm **hai** chỗ) | vài trăm tới vài nghìn dòng/job; job patch nhiều host lớn hơn nhiều | retention job (*Keep job history*, mặc định 90 ngày) |
| Archive `/etc` (`data/checkpoints/<job>/<host>/etc.tar.gz`) | mỗi patch **thật** × host (dry run không có) | ~0,5 MB/host trên lab | *Keep checkpoints* (90 ngày) |
| Checkpoint trong DB (manifest + install times) | mỗi patch × host (cả dry run) | ~20 KB+/host | như trên |
| `installed_packages` | số host (thay trọn mỗi scan) | ~2 000 dòng/host | không lớn dần theo thời gian |
| `snapshot_hints` | số version gói từng gặp | nhỏ | **không bao giờ** xoá |
| Host: `/var/backups/ansipatch/etc-restore-<job>.tar.gz` | mỗi lần restore `/etc` | bằng các file đã restore | xoá tay |
| Host: snapshot LVM/btrfs | 1/host | thin: lớn dần theo thay đổi; thick: cố định | patch sau / scan / *Remove snapshot* |

Đo: `sudo sh -c 'du -sh data/jobs data/checkpoints data/ansipatch.db*'` (`data/checkpoints` chỉ có sau job patch đầu);
`q "SELECT count(*) FROM job_events"`; `q "SELECT kind, count(*) FROM jobs GROUP BY kind"`.

Housekeeping (03:17) xoá dòng, nhưng SQLite **không tự co file** (không `VACUUM`, `auto_vacuum = 0`): trang
trống được dùng lại, file không nhỏ đi. Muốn thu nhỏ (cần chỗ trống ≈ 2 × kích thước DB):

```bash
cd /opt/ansipatch
sudo -u ansipatch .venv/bin/python -m app.idle && sudo systemctl stop ansipatch
sudo -u ansipatch cp -a data/ansipatch.db data/ansipatch.db.before-vacuum
sudo -u ansipatch .venv/bin/python -c "import sqlite3; c=sqlite3.connect('data/ansipatch.db'); c.execute('VACUUM'); c.close()"
sudo systemctl start ansipatch          # quyền 0600 được đặt lại; xoá bản .before-vacuum khi đã ổn
```

Giảm tăng trưởng: hạ *Keep job history* / *Keep checkpoints* (nhớ: checkpoint hết hạn = job đó không rollback
được nữa); scan theo lịch ít host hơn; dùng dry run có chủ đích.

## 5. Khi có sự cố: hệ thống làm gì, bạn làm gì

| Sự cố | Bạn thấy | AnsiPatch tự làm | Bạn làm |
|---|---|---|---|
| Service dừng/restart khi job đang chạy | job `failed`: `interrupted: AnsiPatch was stopped while the job ran`; host `interrupted by server restart` | lần khởi động sau: dọn `/var/lib/ansipatch/jobs/<job>` trên host (log `cleanup after restart: …`), xếp job **Rescan after interrupted job #N** cho host đang chạy (patch/rollback thật); job `queued` vẫn giữ và chạy | Lần sau dùng `app.idle` trước khi restart. Xem kết quả rescan: host có thể **đã** được vá dù job báo lỗi |
| Process chết (crash, OOM, mất điện) | `interrupted: AnsiPatch was restarted while the job ran` | như trên (qua `recover_jobs`) | Tìm nguyên nhân: `journalctl -u ansipatch -b -1`, `journalctl -k \| grep -i oom` |
| `ansible-playbook` bị kill khi service vẫn chạy | `interrupted: ansible-playbook was killed by a signal before it finished` | dọn ngay + rescan | Thường là OOM: giảm *Max concurrent jobs* / serial, thêm RAM |
| Job quá *Job timeout* | host `failed` "job timed out (see Settings > job timeout)" | dọn + rescan (patch/rollback) | Tăng *Job timeout*, hoặc chia target: serial 1 trên nhiều host cộng dồn thời gian |
| Host mất kết nối giữa lúc patch | host `failed` `UNREACHABLE: …`; host khác chạy tiếp | **không** tự rescan (job kết thúc bình thường) | Khi host lên lại: scan. apt/dnf có thể đã chạy xong; job đó không có `changed_pkgs` cho host này → rollback gói của host đó không có kế hoạch |
| Reboot không quay lại | host `failed` sau *Reboot timeout* | — | Mở console VM; lên lại thì scan. Rollback fs: xem dòng "Host does not come back" ở §7 |
| Khoá apt bị giữ | `apt/dpkg lock still held after 300s by: <PID…>` | chờ tối đa *apt lock wait*, **không** kill apt | Xem tiến trình trên host (`apt-daily`, `unattended-upgrades` kẹt), tăng *apt lock wait* |
| Launchpad không tới được | preview chờ ~15 s, cảnh báo `Launchpad not reachable: N package(s) rely on install time only` | bỏ qua Launchpad 5 phút | Kiểm drop-in proxy ([DEPLOY.md](DEPLOY.md) §5.1); hoặc *Snapshot lookup* = `off` để preview nhanh |
| Bản cũ không có trong snapshot | rollback `failed`: `not found in snapshot <ts>: pkg=ver` (`… after probing N earlier snapshot(s)`) — **không đổi gì** (simulation) | đã dò lùi *Earlier snapshots to try* lần | §7 dòng "not found in snapshot" |
| Snapshot thick đầy | preview/rollback fs: `snapshot … is invalid (it ran out of space)` | — | Dùng method Packages; tăng *Thick LVM snapshot size* hoặc chỗ trống VG cho lần patch sau |
| AnsiPatch reboot/patch chính host của nó | job bị cắt khi server khởi động lại → `interrupted`, dọn + rescan | badge "this server", xác nhận riêng | Đừng: vá server AnsiPatch với *Reboot: Never* rồi reboot tay lúc rảnh, hoặc vá bằng tay |
| Hai job cùng host | job sau `queued` "waiting for <host> (job #N)" | chạy khi host rảnh, giữ thứ tự theo host | Bình thường. Job trước kẹt lâu → cancel nó |
| Đĩa server đầy | patch: host fail ở "Fetch /etc archive" / "Fetch checkpoint" **trước khi đổi gói**; `summary.warnings` "checkpoint of <host> not stored"; lỗi ghi DB trong journal | host dừng trước thay đổi; checkpoint lưu lại từ bản fetch nếu kịp | Giải phóng chỗ (§4: retention, VACUUM, `data/jobs` của job cũ), rồi chạy lại |
| DB hỏng | service không lên, journal `database disk image is malformed` | — | Dừng, `PRAGMA integrity_check`, khôi phục bản sao lưu ([DEPLOY.md](DEPLOY.md) §12); không có backup: `sqlite3 data/ansipatch.db ".recover"` (CLI sqlite3) ra file mới |
| Chứng chỉ hết hạn | trình duyệt chặn, `curl` báo lỗi cert | — | Gia hạn ([DEPLOY.md](DEPLOY.md) §6) |
| Lệch đồng hồ | snapshot ID lạ, phiên hết hạn sớm/muộn, cron lệch | — | NTP trên server và host (§3) |
| Dọn thư mục helper thất bại 3 lần | badge đỏ **cleanup failed**, log `giving up … remove … by hand on <host>` | dừng thử | Dọn tay (§6) |

## 6. Dọn tay thư mục helper

Khi trang job báo **cleanup failed** (hoặc host được liệt kê "could not clean up"): trên từng host đó

```bash
sudo rm -rf /var/lib/ansipatch/jobs/<job> /var/lib/ansipatch/jobs/<job>-apt
sudo rm -rf /var/tmp/ansipatch-<job> /var/tmp/ansipatch-<job>-apt     # job của bản cũ (trước khi có /var/lib/ansipatch)
```

Với job patch, thư mục đó chứa archive của **toàn bộ `/etc`** (có `/etc/shadow`) — đừng để lâu. Không cần sửa
gì trong DB: job đã thôi `cleanup_pending`.

## 7. Xử lý sự cố thường gặp

| Triệu chứng | Cách sửa |
|---|---|
| *Settings → System*: `ansible-playbook: not found in PATH` | ansible-core thiếu trong venv: `cd /opt/ansipatch && sudo -u ansipatch env HTTPS_PROXY=… ./run.sh setup` (unit gọi thẳng `.venv/bin/uvicorn`, runner tự thêm thư mục của venv vào PATH) |
| `Missing sudo password` | cho user SSH sudo NOPASSWD, hoặc dùng `root` ([DEPLOY.md](DEPLOY.md) §1.2) |
| `Host key verification failed` / `REMOTE HOST IDENTIFICATION HAS CHANGED` | host được cài lại / IP tái dùng: `sudo -u ansipatch ssh-keygen -R <host>` trên server, rồi chạy lại |
| `apt/dpkg lock still held after …` | tiến trình apt kẹt trên host (PID trong thông báo); sửa host hoặc tăng *apt lock wait* |
| Host không reboot dù job/lịch reboot đã chạy (job `success`) | Job reboot chỉ reboot host **đang cần** (kiểm trên host lúc chạy — [FEATURES.md](FEATURES.md) §7.1). Trang job: cột Reboot `skipped` + "no reboot required", callout "N hosts skipped - no reboot required". Muốn reboot dù không cần: nút **Reboot with Force…** trong callout (mở dialog reboot cho các host đó, Force tick sẵn) hoặc chạy lại với *Force reboot* (schedule: tick *Force reboot*). Schedule reboot tạo trước tính năng này không có Force → giờ chỉ reboot host cần |
| Host dnf bị `skipped` kèm warning `cannot tell if a reboot is needed (install dnf-plugins-core: dnf-command(needs-restarting))` — badge `skipped` **hổ phách**, lý do "cannot tell if a reboot is needed", callout "1 host skipped - AnsiPatch could not tell whether it needs a reboot (…) - see its warning." | thiếu plugin `needs-restarting` (EL8/9/10: gói `dnf-plugins-core`; `dnf-utils`/`yum-utils` là tên cũ): `dnf install 'dnf-command(needs-restarting)'` trên host, rồi chạy lại; hoặc dùng *Force reboot*. Kiểm: `dnf -q needs-restarting -r; echo $?` — `0` = không cần, `1` + "Reboot is required" = cần, `1` + "No such command" = thiếu plugin |
| Cần output thô của Ansible | **Download log** trên trang job, hoặc `data/jobs/<id>/artifacts/run/stdout` |
| Job `queued` mãi, "waiting for <host> (job #N)" | host đang trong job #N (hoặc job xếp trước) — đợi, hoặc cancel #N. Không có "waiting for" mà vẫn queued: hết slot, xem *Max concurrent jobs* |
| Sửa/xoá host trả 409 `<host> is in job #N …` | đợi job xong hoặc cancel nó |
| Badge **cleanup pending** | AnsiPatch tự thử lại ở lần khởi động sau (tối đa 3 lượt); host đã lên lại thì restart lúc rảnh để thử ngay, hoặc dọn tay (§6) |
| Badge **cleanup failed** | dọn tay (§6) |
| Rollback: `not found in snapshot <ts>: pkg=ver, …` | Snapshot chọn cho version đó không có nó; thường vì bản cũ được cài bởi một rollback trước hay bằng tay **sau khi** đã bị thay thế, nên mốc install time quá muộn (badge `install time`). Bật *Snapshot lookup* (Launchpad, service có proxy) và mở lại preview, hoặc tăng *Earlier snapshots to try*. Bản từ PPA/repo bên thứ ba hoặc trước 03/2023 không bao giờ có trên snapshot.ubuntu.com: thêm vào *Rollback exclusions* hoặc hạ cấp tay |
| Rollback: `the rollback would remove packages: …` / `cannot apply the rollback` | apt/dnf phải gỡ hoặc phá gói khác để hạ cấp (`--no-remove`): xem thông báo, làm tay |
| Rollback hỏng ở bước tải với `Failed to fetch` | host không tới được snapshot.ubuntu.com qua proxy apt của nó; chạy rollback **dry run** trước (tải mọi bản cũ, không cài) |
| Rollback: `drifted since the patch (run a new preview, …)` | gói đã đổi sau patch (patch khác, cài tay). Mở preview mới; muốn hạ cấp đè lên thì chỉ qua API `allow_drift` |
| Rollback 409 "the rollback plan changed since the preview" | kế hoạch đổi trong lúc dialog mở (exclusion sửa, job khác chạy xong); dialog đã vẽ lại — xem lại và bấm lần nữa |
| dnf rollback: `… not in the enabled repositories (an earlier point release? …)` | bản cũ chỉ còn trên vault: hạ cấp tay hoặc exclude gói |
| Rollback fs không được đề nghị: `filesystem snapshot replaced by job #N` | một snapshot/host: patch sau đã thay. Rollback job #N bằng snapshot của nó, hoặc dùng method Packages |
| Rollback fs: `snapshot … is invalid (it ran out of space)` | snapshot thick đầy sau patch; dùng method Packages, tăng size cho lần sau |
| Host không lên sau rollback fs | console VM. LVM merge ở lần kích hoạt (initramfs cần lvm2). btrfs: root cũ là `<subvol>.pre-rollback-<job>` trên top level — đổi tên lại từ hệ thống cứu hộ nếu cần |
| Một job rollback bị kill giữa chừng | `/etc/apt` không bị đụng (universe nằm trong `/var/lib/ansipatch/jobs/<job>-apt`); dọn như §6; rescan tự chạy với rollback thật |
| Compare /etc trả 404 "no /etc archive stored" | checkpoint của dry run không có archive `/etc`, hoặc archive đã hết hạn |
| Lưu Settings: 400 `SSH key file not found on the AnsiPatch server` | đường dẫn phải tồn tại **trên server** và user `ansipatch` đọc được |
| Lưu Settings: 422 `… is not allowed: ssh option …` | *Extra SSH arguments* chỉ nhận `-o Key=Value` trong allow-list ([SECURITY.md](SECURITY.md) §4.3) |
| Schedule: "This schedule never runs" | cron không có lần chạy trong 5 năm (vd ngày 31/2) |
| Schedule một lần: `missed: AnsiPatch was not running at …` | AnsiPatch tắt quá 1 giờ sau giờ hẹn; tạo lại |
| Đăng nhập 429 `too many failed sign-ins` / `too many sign-ins in progress` | IP bị khoá sau 5 lần sai (chờ `Retry-After`, hoặc restart service lúc rảnh — bộ đếm trong RAM), hoặc quá nhiều lượt đang xử lý (thử lại sau 5 s). Mọi client hiện là `127.0.0.1` trong log: thiếu `--forwarded-allow-ips` ([DEPLOY.md](DEPLOY.md) §5) |
| Console job không chạy live qua nginx | thiếu location `/ws/` (Upgrade/Connection) trong site nginx; hoặc `Host` không được giữ nguyên (Origin ≠ Host → đóng 4401) |
| Trang báo "Your session has expired" | phiên 12 h hết, đăng xuất ở tab khác, hoặc mật khẩu vừa đổi — đăng nhập lại |

## 8. Bảo mật khi vận hành

Mô hình đầy đủ: [SECURITY.md](SECURITY.md). Điều quan trọng nhất: **ai đăng nhập được AnsiPatch là root trên
mọi host quản lý** (khoá SSH của service + sudo không mật khẩu).

| Việc | Cách làm |
|---|---|
| Đổi mật khẩu admin | *Settings → Change admin password*: mọi phiên **khác** bị xoá cùng lúc, console đang mở của chúng đóng trong ≤ 60 s |
| Đăng xuất mọi phiên (nghi lộ phiên) | `cd /opt/ansipatch && sudo -u ansipatch ./run.sh reset-password`: mật khẩu mới vào `data/initial-password.txt`, xoá **mọi** phiên, bắt đổi mật khẩu khi đăng nhập. Restart service **không** xoá phiên (phiên lưu trong DB, hạn 12 h) |
| Xoay khoá SSH | tạo khoá mới cho user `ansipatch` → thêm khoá công khai mới vào `authorized_keys` mọi host (song song khoá cũ) → *Private key path* trỏ khoá mới → *Scan all* phải xanh → gỡ khoá cũ khỏi host → xoá file khoá cũ |
| *Extra SSH arguments* | chỉ `-o Key=Value` với Key trong allow-list (StrictHostKeyChecking, UserKnownHostsFile, ConnectTimeout, ProxyJump, Port, IdentitiesOnly, …); không `ProxyCommand`/`LocalCommand`/`-F` (sẽ chạy lệnh trên server). Giá trị lưu từ trước khi có allow-list không bị kiểm lại tới lần lưu kế tiếp — xem lại sau khi nâng cấp |
| Ai được vào UI | Chặn 443 ở firewall cho mạng quản trị; đừng mở 8080 (đã chỉ nghe 127.0.0.1) |
| Archive `/etc` tải về, diff `/etc` | chứa bí mật của host (shadow, khoá riêng): đối xử như khoá SSH |
| Sao lưu | chứa DB, archive `/etc`, có thể cả khoá: lưu ở nơi chỉ admin đọc ([DEPLOY.md](DEPLOY.md) §12) |
| Báo lỗi bảo mật | [SECURITY.md](SECURITY.md) §6 |
