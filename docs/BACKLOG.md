# AnsiPatch — Backlog (feature để review và làm sau)

> Gom mọi ý tưởng/feature đã bị gạt "ngoài phạm vi" trong các đợt thiết kế, để không thất lạc. Mỗi mục ghi nguồn gốc và điều kiện tiên quyết. Review định kỳ: cái nào cần thì tách ra design doc riêng trước khi code. **Không bao giờ dùng lại số đã cấp** (mục đã đóng giữ số, gạch ngang). Rủi ro còn mở và việc chưa kiểm trên host thật: §2.

## 1. Feature

| # | Feature | Mô tả ngắn | Nguồn / lý do hoãn | Tiên quyết |
|---|---|---|---|---|
| 1 | **CVE/USN mapping** | Search theo CVE: "CVE-2026-xxxx ảnh hưởng host nào" — map gói↔USN/OVAL của Ubuntu, badge CVE trên pending updates | [PACKAGE-SEARCH-DESIGN](history/PACKAGE-SEARCH-DESIGN.md) §7 — cần nguồn dữ liệu OVAL/USN, feature lớn riêng | Nguồn OVAL/USN (package search đã có từ 2.2.0) |
| 2 | **Notification** | Báo Telegram/mail khi: job fail, host có security update mới sau scan, host stale | DESIGN v1 §8 | — |
| 3 | **RBAC / nhiều user** | Thêm user thường (xem + scan, không được patch/rollback), audit ai bấm gì | DESIGN v1 §8 — lab 1 admin là đủ | Chỉ làm khi có người dùng thứ 2 thật |
| 4 | **Windows hosts** | Scan/patch qua WinRM (module win_updates) | DESIGN v1 §8 — lab chưa có nhu cầu | Có host Windows cần quản thật (lab có `.121` WS2025) |
| 5 | ~~**Rollback cho dnf/RHEL**~~ — **ĐÓNG 2.6.0** | Đã làm: `dnf downgrade name-EVR.arch` theo plan từ repo đang bật (không dùng `history undo`: đòi gỡ kernel-core đang chạy) | [DESIGN-2.6.md](history/DESIGN-2.6.md) #5 | — |
| 6 | ~~**Filesystem snapshot rollback**~~ — **ĐÓNG 2.6.0** | Đã làm: snapshot root LVM thin/thick + btrfs subvolume khi patch, rollback merge + reboot | [DESIGN-2.6.md](history/DESIGN-2.6.md) #6 | — |
| 7 | ~~**Restore /etc có kiểm soát**~~ — **ĐÓNG 2.6.0** | Đã làm: job `etc-diff` / `etc-restore` | [DESIGN-2.6.md](history/DESIGN-2.6.md) #7 | — |
| 8 | **Sync group/host từ NetBox** | Kéo inventory + group từ NetBox `.91` thay vì nhập tay/INI | Trao đổi 17/11 khi bàn về group — lab đã có pattern NetBox↔Ansible sync | Quyết định NetBox là nguồn sự thật inventory |
| 9 | ~~**Group không phân biệt hoa thường**~~ — **ĐÓNG 2.6.0** | Đã làm: lưu chữ thường, `COLLATE NOCASE`, migration v7 gộp tên trùng | [DESIGN-2.6.md](history/DESIGN-2.6.md) #9 | — |
| 10 | ~~**Schedule cho reboot/rollback**~~ — **ĐÓNG 2.6.0** | Đã làm: reboot theo cron, schedule một lần (`once_at`) cho mọi kind kể cả rollback | [DESIGN-2.6.md](history/DESIGN-2.6.md) #10 | — |
| 11 | **Maintenance window** (gộp "maintenance window cho schedule reboot") | Khung giờ cho phép patch/reboot; job ngoài khung phải chờ hoặc bị chặn. Từ 2.6 có schedule reboot theo cron: UI chỉ cảnh báo, chưa chặn job ngoài khung | Ý tưởng từ Aegis (tool từng chạy trên `.97`, gỡ 25/11, có approval/maintenance window); DESIGN-2.6 #10 | — |
| 12 | ~~**Lịch sử version theo thời gian**~~ — **ĐÓNG 2.6.0** | Đã làm: API + tab History (job patch/rollback + checkpoint) | [DESIGN-2.6.md](history/DESIGN-2.6.md) #12 | — |
| 13 | **HA / multi-node** | Chạy 2 node AnsiPatch, DB chuyển Postgres | DESIGN v1 §8 — SQLite 1 node là lựa chọn chủ đích | Chỉ khi tool thành critical |
| 14 | ~~**So sánh/hợp nhất với Aegis Patch Control**~~ — **ĐÓNG 25/11/2026** | User quyết chỉ giữ AnsiPatch; stack cũ (Aegis + worker, Semaphore, patch-dashboard, tunnel Wazuh, facade nginx 8443–8450) đã gỡ khỏi `.97` (backup `~/legacy-patch-stack-backup-20261125.tgz` trên `.97`, chứa token → không chép vào repo). nginx giữ lại làm TLS cho AnsiPatch | [LAB-DEPLOY-LOG](history/LAB-DEPLOY-LOG.md) — phát hiện khi deploy; quyết định ở [DESIGN-2.5.md](history/DESIGN-2.5.md) | — |
| 15 | ~~**Rollback: dò lùi snapshot trên host**~~ — **ĐÓNG 25/11/2026** | Đã làm: setting *Snapshot probing* (`snapshot_probe_max`, mặc định 3, 0 = tắt), helper `rollback-check --probe-max` thử `-updates` của mốc −1/−3/−7/−14/−30/−60 ngày, chỉ cho gói thiếu; mốc tìm được ghi thành hint `verified` | [DESIGN-2.5.md](history/DESIGN-2.5.md) §C; mỗi lần thử chỉ tải index `-updates` của 1 mốc (~1–3 MB), không phải 5–20 MB như ước lượng cũ | — |
| 16 | **Vault repo cho dnf rollback point-release cũ** | Bản cũ của point-release trước chỉ có trên `vault.almalinux.org` / Rocky vault; rollback dnf hiện báo "not in the enabled repositories". Thêm repo vault tạm (như snapshot universe của apt) khi thiếu | DESIGN-2.6 #5 (đo 25/11: Alma 9.9/10.3 chỉ giữ bản gốc point-release + bản hiện tại) | URL vault theo distro/version, kiểm chữ ký GPG |
| 17 | **btrfs root mount bằng `subvolid`** | Rollback fs khi `/etc/fstab` mount root bằng `subvolid=`: phải đổi fstab (hoặc `btrfs subvolume set-default`) cùng lúc với đổi subvolume | DESIGN-2.6 #6 — hiện từ chối có thông điệp | Lab có host btrfs mount theo id để thử |
| 18 | **Giữ nháp form khi phiên hết hạn** (Um-2) | Dialog host/schedule đang gõ dở mà phiên hết hạn: sau khi đăng nhập lại, mở lại dialog với dữ liệu cũ thay vì mất trắng | `UI-TEST-20261129.md` §5 Um-2; [REVIEW-20261129](REVIEW-20261129.md) §2 — để sau | Router guard (`ctx.guard`) đã có từ 2.7, mới dùng ở Settings |
| 19 | **`ssh_user` để trống = theo setting** (Um-12) | Host không khai user lưu `NULL` và dùng *Default SSH user* lúc chạy, thay vì chép giá trị mặc định vào host lúc tạo (đổi setting sau đó không ảnh hưởng host cũ) | UI-TEST Um-12; REVIEW-20261129 §2 | Đổi dữ liệu + migration (schema v8) — làm cùng đợt schema sau |
| 20 | **Tóm tắt "rollback được không" rẻ** (UM-4) | Server trả cờ eligibility theo host (không tra Launchpad) trong `GET /api/jobs/{id}` để trang job tắt nút *Rollback…* chính xác ngay từ đầu; hiện trang job tự đoán từ dữ liệu sẵn có, trường hợp chỉ preview biết (mọi gói bị exclusion) chỉ tắt sau lần mở dialog đầu | [WORKLOG](history/WORKLOG.md) §46 (sai khác UM-4) | — |
| 21 | **Khoá theo host thật, không theo bản ghi** | Loại trừ theo host (2.7) so `host_id`: hai bản ghi khác tên cùng địa chỉ (alias) vẫn chạy song song. Khoá theo `address` đã chuẩn hoá, hoặc cấm trùng địa chỉ | WORKLOG §44 (sai khác F-03), gợi ý của Astra | Quyết định: cấm alias hay khoá theo địa chỉ |
| 22 | **Nhập checkpoint đã fetch sau khi process chết** | Process AnsiPatch chết giữa job patch (không có `_finalize`): `checkpoint.json` đã fetch về không được nhập lúc khởi động, checkpoint của host đó có thể thiếu | WORKLOG §44 (sai khác F-05) | — |
| 23 | **Kiểm chỗ trống thin pool trước khi chụp** | Snapshot LVM thin không cần size nhưng pool đầy làm I/O của origin lỗi; nên từ chối/cảnh báo khi `data_percent`/`metadata_percent` của pool cao | WORKLOG §41 | Đo trên host LVM thin thật |
| 24 | **Xác nhận lần hai trong dialog rollback sau 409 với job thật** | Luồng "kế hoạch đổi" mới kiểm bằng đổi exclusion qua API; chưa kiểm khi một job patch/rollback khác xong giữa chừng | WORKLOG §47 | — |
| 25 | **Trước khi public: đổi mật khẩu admin lab** | **Phần file đã xong** (commit "chore: replace lab addresses with RFC 5737 ranges (backlog #25)"): mọi file đang theo dõi, kể cả `docs/history/`, test và `static/app.js`, đã đổi IP lab sang dải RFC 5737 (`192.0.2.0/24`, `198.51.100.0/24`) và tên proxy nội bộ sang tên miền ví dụ `example.net`. **Lịch sử git đã xoá** (01/12/2026): `main` = 1 commit mồ côi, tag `v2.8.0` đặt lại, nhánh/tag cũ bỏ; bản sao lưu lịch sử cũ giữ ngoài repo, không bao giờ push. **Còn lại:** đổi mật khẩu admin lab từng nằm trong commit cũ, rồi mới public | [DOC-AUDIT-20261129](DOC-AUDIT-20261129.md) #27/#78 | Đổi mật khẩu lab; quyết định public |
| 26 | **Panel "Hosts needing attention" cắt 10 dòng** (Um-7) | Host chỉ cần reboot/stale có thể là dòng thứ 11+; tiêu đề ghi "(10 of N)" + *show all* mở trang Hosts không lọc nên không biết host nào bị ẩn. Nên có bộ lọc "needs attention" ở trang Hosts hoặc panel cuộn | `UI-VERIFY-20261130-v2.8.0.md` Đợt 2 | — |
| 27 | **Dialog *Reboot with Force…* nói "none of these hosts needs a reboot" cho host không kiểm được** (Um-8) + recap host skipped vẫn "ok 11 / chg 3" (Um-4) | Dialog xếp theo cờ DB; trang job cạnh đó nói "could not tell". Truyền lý do từ job vào dialog (nhóm "Could not be checked") | UI-VERIFY-20261130 | — |

## 2. Rủi ro còn mở / chưa kiểm trên host thật

Không phải feature: những điểm đã code + có unit test nhưng chưa chạy với output thật, hoặc giới hạn đã biết.
Khi kiểm xong thì ghi kết quả vào báo cáo test của bản và xoá dòng ở đây.

| Điểm | Vì sao còn mở | Nguồn |
|---|---|---|
| `dnf needs-restarting -s` in tên unit dạng nào (`sshd` hay `sshd.service`) | Danh sách bỏ qua khớp cả hai dạng, chưa đo | WORKLOG §41 |
| Module `ansible.builtin.dnf` `allow_downgrade` với spec có epoch (`name-1:ver-rel.arch`) | Chưa chạy thật | WORKLOG §41 |
| Rollback fs LVM thick + BLS trên RHEL-family | Đã chạy một phần trên host Rocky 9 (lỗi P1 sửa ở WORKLOG §43); chưa có lần chạy đầy đủ sau đợt 2.7 | WORKLOG §41, §43 |
| APScheduler bắn `DateTrigger` đúng giờ | Chỉ kiểm qua `next_run_at` + gọi `fire()` | WORKLOG §41 |
| Thư mục helper `/var/lib/ansipatch` (0711/0700) + sandbox `_apt`, `assert` với symlink có sẵn | Chưa chạy playbook thật sau 2.7 | WORKLOG §44 |
| Unit hardening (`ProtectSystem=full`, `PrivateTmp`, `UMask=0077`, user `ansipatch`) với ansible-runner/ssh thật | Chưa chạy trên systemd thật | WORKLOG §44 |
| btrfs: đổi tên `.new-<job>` khi bị ngắt, `btrfs subvolume list -o /` với docker/machines thật; LVM `lv_attr`/`origin` thật | Chỉ có output giả trong test | WORKLOG §44 |
| `restorecon -F` sau etc-restore trên host SELinux enforcing; preflight + `fsync` trên `/etc` thật | Chỉ có test helper với `run` giả | WORKLOG §44, §45 |
| Kiểm "drift" của `rollback-plan` với dữ liệu apt/dnf thật (gói install-only, multiarch `:i386`) | Chỉ có test unit | WORKLOG §45 |
| WebSocket `gap` với client chậm thật, đóng 4401 sau 60 s qua nginx; *Download log* tải file thật | Chỉ có test backend / đọc mã | WORKLOG §45, §47 |
| Thời gian dừng service khi đang có job + cleanup (`TimeoutStopSec=60`, ngân sách 40 s) | Chưa đo trên systemd | WORKLOG §45 |
| `ip -json addr` (iproute2) của server thật cho `is_server`; độ trễ `GET /api/hosts` khi nhiều host khai bằng tên không phân giải được | Chỉ kiểm bằng shim | WORKLOG §45 |
| Giới hạn đăng nhập in-flight theo IP chỉ đúng khi `--forwarded-allow-ips` đúng | Cấu hình sai → mọi người chung IP proxy | WORKLOG §45, [SECURITY.md](SECURITY.md) §2.8 |
| Firefox/Safari, trình đọc màn hình thật, theme *System* ở ≤ 700 px, hộp *Cancel job* | Chỉ kiểm Edge headless + thuộc tính DOM | WORKLOG §46 |
