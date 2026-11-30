# Changelog

Mọi thay đổi đáng chú ý của AnsiPatch. Định dạng theo [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
đánh số theo [Semantic Versioning](https://semver.org/). Phiên bản chỉ khai báo ở `app/__init__.py`.
Chi tiết từng bản (lý do, sai khác so với thiết kế, kết quả test): [docs/history/WORKLOG.md](docs/history/WORKLOG.md);
lịch sử deploy lên lab: [docs/history/LAB-DEPLOY-LOG.md](docs/history/LAB-DEPLOY-LOG.md).
Ngày theo giờ Việt Nam (+07). Schema = `PRAGMA user_version` / đời schema của DB SQLite.

## [2.8.0] - 2026-11-30

Reboot chỉ khi host cần (nhánh `reboot-required` từ `main`; thiết kế:
[docs/DESIGN-REBOOT-REQUIRED.md](docs/DESIGN-REBOOT-REQUIRED.md), chi tiết:
[docs/history/WORKLOG.md](docs/history/WORKLOG.md) §49). Schema giữ **v7**. Đổi hành vi mặc định của job
reboot + thêm tham số API → bản minor.

Đợt 2 (sau kiểm UI 30/11, cùng nhánh; báo cáo `docs/UI-VERIFY-20261130-v2.8.0.md`, kiểm lab
`docs/TEST-20261130-v2.8.0.md`): sửa UM-1, UM-2, Um-1/2/3/5/6 và thêm nút **Reboot with Force…** — các mục
"Đợt 2" bên dưới, chi tiết [docs/history/WORKLOG.md](docs/history/WORKLOG.md) §49 (phần "Đợt 2"). Um-4 (Recap
của host skipped đếm "changed" vì thư mục/upload helper) cố ý để nguyên.

### Changed
- **Job reboot chỉ reboot host đang cần reboot** — mọi đường vào: tile *Reboot required*, dòng "Hosts needing
  attention", trang Hosts (dòng + hàng loạt), trang host, dialog New job, schedule (cron/một lần, *Run
  now*). `reboot.yml` chép helper **trước** khi reboot và hỏi `helper reboot-required` **trên host, lúc job
  chạy** (cờ trong DB chỉ để xem trước — scan có thể cũ theo cả hai chiều); host không cần → **bỏ qua**:
  trạng thái `ok`, `result.skipped`/`reason`, dòng log "no reboot required - skipped (force reboot to reboot
  anyway)", cờ reboot-required của host được làm mới từ host. Host skipped không làm job `partial`.
  Kiểm lỗi → host `failed` (không reboot "cho chắc").
- **Đổi hành vi có chủ đích cho schedule reboot đã có**: schedule lưu trước bản này không có `force` →
  `false` → từ nay chỉ reboot host cần reboot lúc lịch chạy. Muốn như cũ: sửa schedule, tick *Force reboot*.
- Một dialog reboot chung (`rebootConfirm`) cho mọi nút: host chia nhóm theo scan gần nhất (*Will reboot
  (reboot required)*, *Skipped unless forced*, *Unknown (never scanned)*), ô *Force reboot*, Serial; nút
  "Reboot N hosts" / "Reboot if required" (vẫn bấm được khi scan nói không host nào cần). Ghi chú schedule
  reboot: "…reboots the hosts in the targets that need a reboot at that time (Force reboot: every host)…".
- Nút reboot của host không cần reboot có tooltip "Reboot… (not required – skipped unless forced)".
- Đợt 2, UM-2: dashboard *Hosts needing attention* xếp theo nhóm — unreachable → có update bảo mật (nhiều
  bản trước) → cần reboot → stale (cùng nhóm: tổng update giảm dần, tên); vẫn tối đa 10 dòng. API thêm
  `attention_total`; danh sách bị cắt → tiêu đề "Hosts needing attention (10 of 13)" + link **show all**
  (trang Hosts). Trước đây host chỉ cần reboot bị host có update bảo mật đẩy khỏi danh sách, không báo gì.
- Đợt 2, lời dialog reboot: nhãn Force và cảnh báo theo số host (Um-1: "reboot the host" / "reboot each of
  these hosts" / form New job, schedule: "reboot every host of the job"; "Services on this host…"); bỏ chữ
  "selected" (Um-2: "2 of these 3 hosts", "these 2 hosts all need a reboot"); "none rebooted, 3 skipped",
  Details *Rebooted* "none" (Um-3); câu "Rebooting the server that runs AnsiPatch itself…" bỏ đi khi đã có
  callout "this server" (Um-5, dialog + Run now); *Run now* của schedule reboot: "no - only hosts that need
  a reboot" và các nhóm *Will reboot* / *Skipped unless forced* / *Unknown* như dialog (Um-6, chung hàm
  `rebootGroups()`).

### Added
- `JobParams.force` (bool, mặc định `false`, chỉ job/schedule reboot; kind khác bỏ qua và không lưu) → extra
  var `force_reboot`: reboot mọi host của target như trước bản này.
- Marker reboot (`helper status --skipped yes|no`) có `skipped`, `reason`; `normalize_result` thêm hai trường.
- `summary.rebooted` / `summary.skipped` (tên host, sắp xếp) và `summary.force` của job reboot.
- UI: ô *Force reboot* trong form New job / schedule; trang job: *Force reboot*, *Rebooted*, *Skipped* trong
  Details, badge xám `skipped` + "no reboot required" ở cột Reboot, callout "N hosts skipped - no reboot
  required. Use Force reboot to reboot them anyway."; danh sách job: "2 rebooted, 1 skipped"; bảng
  schedule: chip `force`; *Run now*: dòng *Force reboot*.
- Đợt 2: callout host bị bỏ qua có nút **Reboot with Force…** — mở dialog reboot cho các host đó (còn tồn
  tại; tra theo tên qua `/api/hosts`), Force tick sẵn, bỏ tick được; xác nhận → job reboot như các nút khác.
- Đợt 2: `summary.unknown` (job reboot) = host bị bỏ qua vì không kiểm được (cũng nằm trong `skipped`).

### Fixed
- **dnf thiếu plugin `needs-restarting` bị đọc thành "cần reboot"**: `dnf -q needs-restarting -r` thoát mã 1
  ("No such command: needs-restarting…") giống hệt "reboot required" (đo trên lab). Helper giờ coi rc 1 kèm
  "No such command" là **không biết** → `reboot_required = false` + warning "cannot tell if a reboot is needed
  (install dnf-plugins-core: dnf-command(needs-restarting))"; job reboot bỏ qua host đó kèm warning. Ảnh
  hưởng cả scan, patch/rollback `if-required` (trước đây reboot thừa) và cờ trên dashboard.
  Gói đúng trên EL8/9/10 là `dnf-plugins-core` (`dnf-utils`/`yum-utils` chỉ là tên cũ).
- Đợt 2, UM-1: host bị bỏ qua vì **không kiểm được** (dnf thiếu `needs-restarting`) bị ghi "no reboot
  required" ở cột Reboot, callout, Details và dòng log — sai sự thật. Helper `reboot_state()` trả
  `(required, known)`; `status --skipped yes` báo `reason` "cannot tell if a reboot is needed" khi không kiểm
  được (`reboot_required` vẫn `false`). Log: "[host] reboot: cannot tell if a reboot is needed - skipped
  (force reboot to reboot anyway); …"; badge `skipped` hổ phách + lý do; callout "1 host skipped - AnsiPatch
  could not tell whether it needs a reboot (c) - see its warning."; Details "Skipped: 3 hosts - 2 no reboot
  required, 1 could not be checked".

## [2.7.0] - 2026-11-29

Đợt sửa review 29/11 — đợt 1 (nhánh `review-1129` từ `ffc0353`; quyết định:
[docs/REVIEW-20261129.md](docs/REVIEW-20261129.md) §1, chi tiết: [docs/history/WORKLOG.md](docs/history/WORKLOG.md) §44).
Schema giữ **v7**. Thư mục helper trên host đổi chỗ → bản minor.
Đợt 2a (backend P2/P3, nhánh `review-1129-2a` từ `review-1129`): các mục "Đợt 2a" bên dưới,
chi tiết [docs/history/WORKLOG.md](docs/history/WORKLOG.md) §45.
Đợt 2b (UI/UX, nhánh `review-1129-2b` từ `review-1129`; báo cáo bấm nút `docs/UI-TEST-20261129.md`): các mục
"Đợt 2b" bên dưới, chi tiết [docs/history/WORKLOG.md](docs/history/WORKLOG.md) §46; gộp hai đợt: §47.
Đợt 3 (sau kiểm UI trên lab, nhánh `review-1129-3` từ `review-1129`; báo cáo `docs/UI-VERIFY-20261129-v2.7.0.md`):
các mục "Đợt 3" bên dưới, chi tiết [docs/history/WORKLOG.md](docs/history/WORKLOG.md) §48.

### Security
- **Thư mục helper trên host không còn ở `/var/tmp`** (F-01): `/var/lib/ansipatch/jobs/<job>` (root:root
  0700) trong `/var/lib/ansipatch` và `/var/lib/ansipatch/jobs` (root:root 0711, `follow: false`); task
  dùng chung `ansible/tasks/helper_dir.yml` từ chối đường dẫn là symlink / không phải thư mục của root
  trước khi chép helper. Universe apt của rollback: `/var/lib/ansipatch/jobs/<job>-apt` (0755 cho `_apt`).
  `cleanup.yml` và rollback fs vẫn xoá đường `/var/tmp/ansipatch-<job>` cũ của job/snapshot 2.6.
- **Quyền file dữ liệu trên server** (F-02): mỗi lần khởi động `data/` = 0700, mọi `data/ansipatch.db*`
  (kể cả `-wal`, `-shm`, bản backup) = 0600; cài cũ tự sửa và ghi log.
- **Unit systemd mẫu** (F-28): user riêng `ansipatch` (cách tạo ở đầu file), `UMask=0077`,
  `TimeoutStopSec=60`, `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`, `ProtectKernelTunables`,
  `ProtectControlGroups`, `RestrictSUIDSGID`, `LockPersonality` (không `ProtectClock`, không `ProtectHome`).
- Restore `/etc` trên host SELinux: file vừa ghi được `restorecon -F` để có đúng nhãn (vd. `shadow_t`
  cho `/etc/shadow`); thiếu `restorecon` / lỗi → warning (F-11).

#### Đợt 2a (review 29/11)
- **Đăng nhập song song bị chặn trước khi băm mật khẩu** (F-16): tối đa 2 lượt đang xử lý mỗi IP và 20
  trên toàn server (còn lại 429 + `Retry-After: 5`); khoá IP được kiểm lại sau thời gian chờ theo tên.
  Trước đây 25 request song song từ một IP = 25 lần băm, không lần nào 429.
- **Đổi mật khẩu nguyên tử** (F-17): hash mới + xoá phiên khác trong một transaction, chỉ khi hash vẫn là
  hash vừa kiểm; login đang dở khi mật khẩu đổi không tạo được phiên (401).
- **Console WebSocket kiểm lại phiên mỗi 60 s** (F-18): logout / đổi mật khẩu / hết hạn → đóng 4401; mã
  4401/4404 gửi sau `accept()` nên trình duyệt thấy (F-34), UI hiện form đăng nhập.
- **Archive `/etc` từ host** (F-19): đọc như stream qua bộ đếm byte đã giải nén — header, PAX, thư mục,
  member bị từ chối đều tính vào trần 512 MB; mọi header tính vào trần 20 000; tên > 4096 ký tự bị từ chối.
- **Dữ liệu host gửi về có trần** (F-20): dump gói ≤ 32 MB, marker ≤ 4 MB, mỗi dòng log ≤ 64 KB, ≤ 50 000
  dòng output/job (rồi một dòng "log truncated", kết quả vẫn xử lý); `updates`/`changed` ≤ 20 000 (F-35).
- **Import INI có ngân sách mở rộng** (F-21): ≤ 2 dải số/dòng, ≤ 5 000 host/dòng và /lần import, tính
  trước khi mở rộng → 400, không import gì.
- **`ssh_common_args` chỉ nhận `-o Key=Value` trong allow-list** (F-30): `-o ProxyCommand=…`, `-F …` → 422
  (trước đây chạy được lệnh trên server bằng quyền service). SECURITY.md §4.3.
- **Mật khẩu lần đầu / reset ghi vào `data/initial-password.txt` (0600)**, không còn in ra console/journald
  (F-31); file bị xoá sau lần đổi mật khẩu bắt buộc.
- `POST /api/password` sai mật khẩu hiện tại tính là một lần sai của IP (cùng khoá với login, F-35).

### Fixed
- **Hai job cùng host không còn chạy song song** (F-03): job queued chỉ chạy khi không host nào của nó
  nằm trong job đang chạy (hay job queued trước nó còn đang chờ); job khác host không bị chặn,
  `max_concurrent_jobs` vẫn áp dụng. API: `waiting_for` (`GET /api/jobs/{id}`), `waiting`
  (`GET /api/jobs`); UI hiện "waiting for <host> (job #N)". Trước đây scan song song với patch cùng
  host có thể xoá snapshot patch vừa chụp.
- Sửa/xoá host đang có job queued/running → **409** kèm job (F-04); import INI `update_existing` bỏ
  qua host đó (báo lỗi).
- **Checkpoint bền hơn** (F-05): helper ghi thêm `checkpoint.json`, `patch.yml` fetch về server trước
  khi đổi gói (fetch lỗi = host fail, chưa đổi gì); lưu DB từ marker lỗi (đĩa đầy…) → cuối job lưu lại
  từ bản fetch; vẫn lỗi → `summary.warnings` + cảnh báo host + dòng log.
- `DB.tx()`: COMMIT lỗi (FK deferred, đĩa đầy) không còn để connection kẹt trong transaction (F-06).
- **Retention không xoá thứ còn dùng** (F-07): bỏ qua job `cleanup_pending`, job nguồn của job
  queued/running hoặc schedule đang bật, patch job còn checkpoint trong hạn, checkpoint mà job đang
  chạy/chờ tham chiếu (`params.checkpoint_id`) hay rollback đang chờ cần. Housekeeping xoá checkpoint
  trước, job sau.
- **Rollback btrfs an toàn khi bị ngắt** (F-08): tạo bản ghi được `<subvol>.new-<job>` trước, rồi mới
  đổi tên root cũ → `.pre-rollback-<job>` và bản mới → `<subvol>`; lần chạy sau (verify / merge /
  verify-merged / probe) tự hoàn tất phép đổi tên bị ngắt giữa chừng.
- btrfs có **subvolume lồng dưới root** (docker, `/var/lib/machines`…) → không chụp snapshot, rollback
  fs bị từ chối trước khi merge (F-09).
- `lvremove` chỉ đụng **snapshot thật của LV root** tên `ansipatch-<n>` (`lv_attr` s/S/V + `origin`);
  LV khác trùng tên được để yên kèm warning (F-10).
- *Remove snapshot* gửi `checkpoint_id` đã hiển thị; server trả 409 "the host's snapshot changed (now
  job #N)" nếu snapshot đã bị patch khác thay (F-12).
- **Schedules "Run now"** (F-13): hỏi xác nhận cho patch/reboot (target ra tên host, mode, reboot
  policy, dry run; nút đỏ khi không dry run), nút khoá trong lúc chờ; server 409 khi job trước của
  schedule còn queued/running.
- **Job patch/rollback bị cắt ngang** (cancel, timeout, stop/kill, crash) khi host đang chạy → tự xếp
  job scan "Rescan after interrupted job #N" (trigger `auto:rescan`) sau bước dọn dẹp; link ở trang job
  (F-14). Không áp dụng cho dry run.
- **Schedule một lần** được "nhận" (tắt) nguyên tử trước khi tạo job: DateTrigger + Run now cùng lúc,
  hoặc crash rồi khởi động lại, không còn tạo 2 job (F-15).

#### Đợt 2a (review 29/11)
- **Rollback gắn với preview đã duyệt** (F-22): preview có `fingerprint`/`fingerprint_fs`; POST gửi kèm mà
  kế hoạch đã đổi (exclusion sửa, host bị patch tiếp, snapshot bị thay) → 409 + preview mới. Kế hoạch mang
  `from`; helper từ chối host có gói đã đổi sau patch ("drifted …") trừ khi `allow_drift` (chỉ API).
- **Vòng asyncio không còn chờ DB** (F-23): dispatcher/job/cleanup đọc-ghi DB qua thread pool,
  `max_concurrent_jobs` được cache (cập nhật qua `wake()`).
- **Tắt service gọn** (F-24): DB đóng → `DBClosed`, thread còn ghi chỉ log một dòng; lượt dọn
  `cleanup.yml` bị huỷ khi dừng; `stop()` chờ tổng ≤ 40 s (unit `TimeoutStopSec=60`).
- **Dọn thư mục helper theo từng host** (F-25): host unreachable/lỗi giữ `cleanup_pending`, lần khởi động
  sau thử lại đúng host đó, tối đa 3 lần rồi báo "giving up … by hand"; `summary.cleanup`; badge trên
  trang job.
- **etc-restore kiểm mọi đích trước khi ghi**, `fsync` file + thư mục, lỗi giữa chừng báo `restored` /
  `failed` từng file (F-26).
- **Console đủ log** (F-27): replay WebSocket theo trang tới hết (trước cắt ở 20 000 dòng); client chậm
  nhận `{"type": "gap"}` và server gửi lại phần thiếu thay vì mất im lặng; "Download log" lấy file đầy đủ
  từ server.
- Cancel job vừa kết thúc không còn kẹt "canceling" mãi (F-29).
- Snapshot filesystem không chụp được (VG thiếu chỗ, `lvcreate` lỗi): lý do được lưu, ghi log và hiện ở
  preview thay vì "off or dry run" (F-33).
- `etc-diff` nhận tên file có dấu `\` (unit systemd như `dev-virtio\x2dports-…`), nêu đúng lý do từ chối
  từng member, không liệt kê trùng (B-7).
- Cron không chạy lần nào trong 5 năm (`0 6 31 2 *`) bị từ chối: 422 khi lưu, preview `valid: false`
  "this schedule never runs" (B-10).
- Rollback **thất bại** không còn hiện cả kế hoạch là gói đã đổi (`changed_pkgs` = thay đổi thật); API job
  trả `result.snapshots_used` (rollback) và `result.fs_removed` (scan) (lỗi cosmetic từ 2.5/2.6).

#### Đợt 2b (UI/UX, review 29/11)
- Header bảng không còn đè lên dòng đầu ở ≤ 1100 px / 390 px (B-1).
- Rollback filesystem: confirm và Details không còn nói "Reboot: Never" / "Restart services: yes"; hai
  tuỳ chọn đó không gửi nữa; hiện "Reboot: always (filesystem revert)" (B-2). Cảnh báo fs không lặp tiêu đề (B-6).
- Packages: "Newest available" so chéo distro → cột/tile **"Pending versions"** theo bản phát hành OS (B-3);
  câu kết quả cũ không còn đứng cạnh lỗi query (B-4).
- "Rollbacks of this job" chỉ còn job rollback; compare/restore /etc có dòng riêng (B-5).
- Host chưa scan lần nào: "Never scanned – run a scan." thay vì "Not scanned since AnsiPatch 2.2" (B-8).
- Snapshot lvm-thin: "thin – grows with changes (origin 12 GB)" thay vì size LV gốc; `fmtBytes` có GB (B-9).
- Cron hợp lệ nhưng không bao giờ chạy (`0 6 31 2 *`) hiện đỏ "This schedule never runs" (phần UI của B-10).

#### Đợt 3 (sau kiểm UI trên lab, 29/11)
- Từ 1101 tới ~1450 px bảng rộng (Hosts, Jobs, Packages, tab trang host, bảng host của job) không còn tràn
  khỏi panel và kéo cả trang cuộn ngang: bảng rộng hơn panel cuộn ngang **trong** panel ở mọi độ rộng,
  bảng vừa panel giữ header dính dưới toolbar như cũ (F-1).
- Hosts vừa panel ở 1280–1440 px không phải cuộn: ô hẹp padding hơn (≤ 1499 px), cột Connection xuống dòng
  dưới tên host (< 1440 px) (F-1).
- Lý do dọn thư mục helper thất bại là lỗi thật của host (`unreachable: Failed to connect to the host via
  ssh: …`), không còn "unreachable: All items completed" (tóm tắt vòng lặp của Ansible) (F-2).
- Badge và callout dọn helper nói cùng một ý: "cleanup pending (retry at restart)" + "Cleanup of <host> did
  not succeed (attempt N of 3); it is retried when AnsiPatch starts" khi còn lượt thử; "cleanup failed" +
  "Cleanup gave up after 3 attempts – remove … by hand" chỉ khi đã bỏ cuộc (N-1).
- Đăng xuất ở nơi khác (hoặc hết phiên 12 h) hiện form đăng nhập trong ≤ 60 s ở mọi trang, kể cả trang job
  đã xong không còn poll: `GET /api/me` mỗi 60 s, không kéo dài phiên (N-2).

### Changed
- `POST /api/hosts/{id}/fs-snapshot/remove` bắt buộc body `{"checkpoint_id": <id>}` (422 nếu thiếu).
- `POST /api/schedules/{id}/run` trả 409 cho schedule một lần đã chạy/đã tắt (trước đây chạy lại được).
- Trang job hiện `summary.warnings` (callout vàng).

#### Đợt 2a (review 29/11)
- API mới: `GET /api/jobs/{id}/log` (log đầy đủ, text/plain, tải về); `GET /api/system` có
  `local_addresses`; mọi host có `is_server` (địa chỉ là của chính server AnsiPatch, UM-5).
- Job rollback bằng filesystem: `result.fs_verified = {snapshot, type, would_merge, merged, rebooted}` và
  dòng log "snapshot vg0/ansipatch-N verified – would merge and reboot" thay cho số gói (UM-8).
- `RollbackIn` thêm `fingerprint` và `allow_drift`; `POST /rollback` 409 có `detail` là object
  `{error, preview}`.
- `GET /api/jobs`: `kind`/`status` lạ → 422; `POST`/`PUT /api/hosts` trả host đủ cờ như `GET`;
  `POST /api/schedules/{id}/run` trả **201** (F-35).
- `JOB_KINDS`/`SCHEDULE_KINDS`/`FORM_JOB_KINDS`/`JOB_STATUSES` trong `db.py` là nguồn duy nhất của các
  `Literal` trong `models.py` (F-36).
- Marker `etc-restore` có `failed: {file: lý do}`; helper `report --failed yes` luôn báo thay đổi thật;
  helper `rollback-plan --allow-drift yes|no`.
- Tài liệu `docs/API.md`, `docs/DATABASE.md` vào repo (cập nhật theo đợt 2a).

#### Đợt 2b (UI/UX, review 29/11)
- `GET /api/packages` (mỗi item) và `GET /api/packages/{name}` (`summary`) có thêm `pending_versions`:
  `[{release, pkg_mgr, newest, hosts}]` = bản chờ mới nhất **trong từng bản phát hành OS** ("Ubuntu 24.04",
  "AlmaLinux 8"). `max_new_version` giữ để tương thích (B-3). `hosts_no_data` có thêm `last_scan_at`.
- `GET /api/jobs` trả header `X-Total-Count` (tổng job khớp bộ lọc; thân vẫn là list) (Um-16).
- **Rollback**: dry run bật sẵn, checkbox nằm cạnh nút chính ("Check N hosts", nút đỏ chỉ khi chạy thật)
  (UM-2); job đã được rollback thật → callout "Already rolled back by #N", host đó mờ + không tick sẵn (UM-3);
  không host nào rollback được → nút Rollback… tắt + tooltip/callout lý do, dialog rút gọn chỉ còn lý do
  (UM-4); "Filesystem snapshot" tắt khi không có snapshot, cột Snapshot ẩn ở chế độ fs (Um-22); danh sách
  cảnh báo gấp lại sau lần xem đầu (Um-28); gửi `fingerprint` (packages) / `fingerprint_fs` (fs) của preview;
  kế hoạch đổi trong lúc dialog mở (409) → dialog vẽ lại từ preview mới của server, giữ lựa chọn, callout
  "The plan changed…", người dùng xác nhận lại (F-22).
- **Host chạy AnsiPatch** (`is_server`, đợt 2a): badge đỏ "this server" ở danh sách host, trang host,
  dashboard, mọi bộ chọn host và confirm patch/reboot/rollback/schedule; tick nó phải qua confirm riêng;
  schedule mới **không** có target sẵn (UM-5).
- Patch/Reboot từ một host: target cố định dạng chip "Target: lab-ansible – change…", tiêu đề theo loại job (UM-6).
- Host chưa scan: tile "–" / "unknown – never scanned" màu xám + nút Scan now (UM-7).
- Rollback fs: cột "Filesystem snapshot" từ `result.fs_verified` (tên snapshot + "verified – would merge and
  reboot" / "check failed" / "merged" + "Rebooted: yes/no" / "merged, then failed"), Details "Rebooted",
  không hiện số gói (phần UI của UM-8). Rollback gói: chip "snapshot …" theo `result.snapshots_used` cạnh
  từng gói (xanh khi khác snapshot của kế hoạch). Scan: dòng "Filesystem snapshot of job #N removed by
  this scan" theo `result.fs_removed`. etc-restore dừng giữa chừng: cột "N failed" + callout file lỗi
  (lý do) và file chưa ghi theo `result.failed`.
- Tên gói dnf/apt multi-arch: tên gốc + chip arch nhỏ ở mọi bảng/danh sách; params giữ nguyên (UM-9).
- Packages: gõ là tìm "Installed or pending" (trừ khi đã chọn scope), câu kết quả nêu scope + link
  "Search all installed packages" (UM-1); host không có dữ liệu tách "never scanned" / "trước 2.2" (Um-14);
  "back to search" giữ query, gói lạ báo "No host has a package called …" (Um-15).
- Jobs: bộ lọc + trang trong URL (`#/jobs?status=running&kind=…&q=…&host=…&offset=…&limit=…`), lọc theo host,
  "x–y of N", "No job matches the filters." (Um-16); tile "Jobs running" mở `?status=running` (Um-3).
- Trang job: cột bảng host theo loại job, Targets ra tên host (Um-18); job lỗi tóm tắt "1 host unreachable:
  …" trước mã thoát ansible (Um-19); Snapshot ID của host dnf = "n/a (dnf)" (Um-20); etc-diff có
  "Compare again" (Um-21); WebSocket `gap` → tải lại trạng thái job (server đã gửi lại event bị lỡ), 4401 →
  form đăng nhập, 4404 → "job not found"; Download log lấy `GET /api/jobs/{id}/log` (server cũ: dòng của
  console); `summary.cleanup` → badge "cleanup pending" / "cleanup failed" + callout host và lý do (F-25).
- Dialog dài cuộn trong thân, tiêu đề + nút luôn thấy (Um-7); dải tile không còn ô trống (Um-4); trạng thái
  dòng "Hosts needing attention" luôn có badge (Um-5); lọc host không khớp báo "No host matches …" (Um-6).
- Hosts: thao tác hàng loạt nằm ở hàng riêng khi có chọn, "3 selected (2 hidden by the filter)" (Um-8, Um-9);
  chip không gãy chữ (Um-9); Groups: Enter để tạo, tên rỗng báo "Enter a group name." (Um-10).
- Lỗi validate dễ đọc theo field + viền đỏ ô lỗi (`aria-invalid`); cổng SSH rỗng không còn âm thầm thành 22 (Um-11).
- Lịch sử gói: "checkpoint of patch #55", gộp checkpoint cùng version liên tiếp, `?tab=history` trong URL (Um-13).
- Hộp huỷ job: "Keep running" / "Keep it queued" cạnh "Cancel job" (Um-17).
- Schedule rollback dry run: "would be checked"; Run now tắt ở schedule một lần đã chạy (Um-23).
- etc-diff: checkbox tắt có tooltip lý do (Um-24).
- Schedules: một callout mỗi loại, nhóm thiếu chỉ còn badge, tooltip tên host, toast khi xoá, "1 host"/"2 hosts" (Um-25).
- Settings: kiểm min/max bằng JS kèm tên field, cảnh báo khi rời trang/đóng tab lúc còn thay đổi (Um-26);
  tiêu đề mục thật, ô số ngắn xếp hàng, giải thích dài sau nút "?" (Um-27); hiện địa chỉ server (đợt 2a).
- Nút theme: "Theme: Dark" mở menu Dark / Light / System (Um-1).
- Tương phản: `--text-3` #8592a3 (dark) / #636e7f (light), console skipped #7f8a9a / dim #717d8e — mọi cặp ≥ 4.5:1 (Um-29).

#### Tài liệu (đợt 3, review 29/11)
- Bộ tài liệu viết lại cho người mới: `README.md` (tiếng Anh, ngắn, bản đồ tài liệu), `docs/ARCHITECTURE.md`
  (viết lại), `docs/FEATURES.md` (mới: từng trang + bảng 15 setting), `docs/DEPLOY.md` (mới: cài với user
  `ansipatch`, nâng cấp, hạ cấp, sao lưu, chuyển bản cài cũ), `docs/OPERATIONS.md` (mới: log, giám sát, tăng
  trưởng đĩa, bảng sự cố), `docs/SECURITY.md` (thêm dữ liệu server + mô hình tin cậy Ansible/SSH),
  `docs/DEVELOPER-GUIDE.md` (checklist theo code thật, quy trình phát hành), `docs/UI-GUIDE.md` (thay
  `UI-DESIGN-2.4.md`). Sửa các lỗi của `docs/DOC-AUDIT-20261129.md`.
- Thiết kế, review, báo cáo test, worklog và nhật ký deploy lab chuyển vào `docs/history/` (mỗi file có dòng
  "Lịch sử: …"); `DEPLOY-20261116.md` → `docs/history/LAB-DEPLOY-LOG.md`, đã gỡ mật khẩu admin lab.
- `tests/test_docs.py`: link tương đối phải tồn tại, mọi setting có trong FEATURES.md, mọi route có trong
  API.md, tài liệu sống không chứa địa chỉ lab / tên proxy / đường dẫn máy cục bộ.

## [2.6.0] - 2026-11-29

Rollback cho dnf, rollback bằng filesystem snapshot, so sánh/khôi phục `/etc`, schedule reboot/một
lần, lịch sử version gói, group không phân biệt hoa thường (nhánh `v2.6`, thiết kế
[docs/history/DESIGN-2.6.md](docs/history/DESIGN-2.6.md); BACKLOG #5, #6, #7, #9, #10, #12). Schema **v7**.

### Added
- **Rollback cho host dnf** (RHEL-family, #5): cùng planner như apt (manifest checkpoint +
  `changed_pkgs`, khoá `name.arch`), host hạ bản bằng `dnf downgrade name-[epoch:]version-release.arch`
  từ **repo đang bật** (không snapshot, không vault, không bao giờ `dnf history undo`); kiểm trước
  bằng `dnf --assumeno` (thiếu bản → "not in the enabled repositories (earlier point release?)",
  phải gỡ gói → từ chối); dry run `--downloadonly`; restart service theo `needs-restarting -s`
  (bỏ sshd/dbus/systemd-*). Kernel (`kernel`, `kernel-*`, `kmod-*`) không đụng. Preview: badge `repo`,
  cảnh báo riêng cho dnf.
- **Rollback bằng filesystem snapshot** (#6): setting *Filesystem snapshot* (`fs_snapshot` auto|off)
  và *Thick LVM snapshot size* (`fs_snapshot_max_gb`, 1–64, mặc định 4). Patch thật chụp root
  (LVM thin: `lvcreate -s`; LVM thick: `-L min(free, max)`, < 1 GiB trống → không chụp; btrfs
  subvolume mount theo tên: snapshot read-only ở top level `.ansipatch/snap-<job>`) sau archive
  `/etc`, trước khi đổi gói; mỗi host giữ một snapshot. Rollback phương thức *Filesystem snapshot*
  (`rollback-fs.yml`): verify → chọn kernel boot (grub-reboot / grubby khi `/boot` riêng) → merge
  (`lvconvert --merge` / đổi subvolume) → reboot → verify-merged → dọn kernel thừa trong `/boot`.
  Scan tự xoá snapshot server không còn biết; Host page có *Remove snapshot*.
  Kernel boot sau rollback fs luôn được chọn tường minh (grub-reboot; BLS: `grubby --set-default`
  trừ khi `grubby --default-kernel` đã đúng) — kể cả khi kernel checkpoint đang chạy: patch cài kernel
  mới mà không reboot thì kernel mới là default nhưng module của nó mất theo root (lab test job #103,
  Rocky 9 vào emergency mode). Thư mục helper `/var/tmp/ansipatch-<patch job>` có trong snapshot được
  xoá sau reboot.
- **So sánh / khôi phục `/etc`** (#7): job `etc-diff` (so archive checkpoint với `/etc` hiện tại
  trên server, không giải nén; diff từng file text) và `etc-restore` (ghi lại file đã chọn, backup
  bản hiện tại vào `/var/backups/ansipatch/etc-restore-<job>.tar.gz`, không xoá file, không restart
  service). API `POST /api/checkpoints/{id}/etc-diff`, `POST /api/checkpoints/{id}/etc-restore`,
  `GET /api/jobs/{id}/etc-diff/{path}`.
- **Schedule** (#10): kind `reboot` (cron), schedule **một lần** (`once_at`) cho mọi kind kể cả
  rollback; `POST /api/jobs/{id}/rollback` nhận `run_at` → tạo schedule một lần; lỗi khi chạy ghi
  `last_error`; schedule một lần tự tắt sau khi chạy (hoặc khi lỡ giờ lúc AnsiPatch tắt).
- **Lịch sử version gói** (#12): `GET /api/hosts/{id}/packages/{name}/history`,
  `GET /api/packages/{name}/history`; tab *History* ở trang Package, link *History* ở tab Installed.

### Changed
- Tên group **không phân biệt hoa thường** (#9): lưu chữ thường, `UNIQUE ... COLLATE NOCASE`.
- Schema **v7** (một bước migration, một transaction): `jobs`/`schedules` rebuild bỏ `CHECK` trên
  `kind` (kind hợp lệ kiểm trong code), `schedules.once_at/source_job_id/last_error`,
  `checkpoints.fs_snapshot_json`, `host_groups` NOCASE (gộp tên trùng khi hạ chữ thường: giữ id nhỏ
  nhất, host và schedule theo tên gộp).
- Preview rollback trả thêm `fs` per host, `eligible_hosts_fs`, `fs_warning`; cảnh báo cố định theo
  loại host (apt / dnf).

### Security
- Archive `/etc` từ host là dữ liệu không tin cậy: đọc bằng `tarfile` từng member, kiểm tên
  (`etc/...`, không tuyệt đối, không `..`), giới hạn kích thước/số entry, không bao giờ giải nén trên
  server; restore chỉ ghi file người dùng chọn, helper tự kiểm từng member (không dựa vào filter
  của `tarfile`), không đi theo symlink, không xoá file (SECURITY.md §2.9).
- Tên snapshot / VG / LV / subvolume từ host được kiểm regex trước khi vào dòng lệnh `lvconvert` /
  `btrfs`; tên snapshot phải mang id job.

### Fixed
Sửa sau review trên lab, trước khi gắn tag `v2.6.0` (chi tiết: [docs/history/WORKLOG.md](docs/history/WORKLOG.md) §42–§43).
- Rollback dnf: kiểm `dnf --assumeno downgrade` không còn dùng `-q` (dnf 4.7 chỉ in `Operation aborted.`, che
  bảng transaction nên "would remove packages" không bao giờ được phát hiện); nhận thêm `Unable to find a match`.
- Rollback fs trên RHEL: kernel `0-rescue-<machine-id>` trong `/boot` riêng không còn bị coi là kernel mồ côi.
- Rollback fs: kernel của checkpoint **luôn** được chọn tường minh cho lần boot sau (trước đây bỏ qua khi kernel
  đó đang chạy, trong khi default đã là kernel mới → boot kernel không có module, host vào emergency mode);
  thư mục helper của patch job đi theo snapshot được xoá sau reboot.

## [2.5.0] - 2026-11-25

Đóng các mục còn mở sau 2.4.0 (nhánh `v2.5`, thiết kế [docs/history/DESIGN-2.5.md](docs/history/DESIGN-2.5.md)).
Schema **v6**. Trên lab `.97` AnsiPatch giờ đứng sau **nginx TLS** (`https://<ip>/`).

### Added
- `python -m app.idle`: liệt kê job `queued`/`running` thẳng từ SQLite (không cần đăng nhập),
  exit 1 khi bận — kiểm trước mỗi lần restart (README *Upgrading*).
- Job bị giết khi service dừng: kết thúc `failed` với `interrupted: AnsiPatch was stopped while
  the job ran` (host: `interrupted by server restart`) thay vì "not processed: the play stopped
  early"; lần khởi động sau tự chạy `cleanup.yml` cho nó (`cleanup after restart: ...`).
  ansible-playbook chết vì signal khi service vẫn chạy cũng thành `interrupted` + dọn ngay.
- Schema v6: `jobs.cleanup_pending` (1 từ lúc job chạy tới khi helper dir trên host chắc chắn đã
  xóa). Job cũ không bị dọn lại; job còn `running` lúc nâng cấp thì có.
- Rollback: **dò lùi snapshot** trên host (BACKLOG #15). Setting *Snapshot probing*
  (`snapshot_probe_max`, mặc định 3, 0 = tắt, tối đa 6): bản thiếu trong snapshot của nó được tìm
  ở `-updates` của mốc −1/−3/−7/−14/−30/−60 ngày, từng mốc một, chỉ cho gói thiếu; tìm thấy → cảnh
  báo `snapshot probing: x=v found at <ts> (hint <ts> was wrong)` và mốc đó thành hint `verified`
  (report rollback có thêm `snapshots_used`); vẫn thiếu → lỗi cũ kèm `after probing N earlier
  snapshot(s)`. Dry run cũng dò.
- `deploy/nginx/ansipatch.conf` (site TLS: 80 → 301, 443 TLS 1.2/1.3, WebSocket `/ws/`, HSTS 1 ngày)
  và `deploy/ansipatch.service` (uvicorn `--host 127.0.0.1 --forwarded-allow-ips 127.0.0.1`);
  README mục *Behind nginx (TLS)* và *Upgrading*.

### Changed
- Hãm dò mật khẩu: **chỉ khóa theo IP** (giữ nguyên 5 lần sai → 60 s … 900 s, 429 +
  `Retry-After`). Tên user không bao giờ bị khóa nữa mà bị **làm chậm**: sau 5 lần sai liên tiếp
  của một tên (mọi IP), mỗi lần đăng nhập tên đó chờ 2/4/8/10 s trước khi kiểm mật khẩu; tối đa 20
  lần chờ cùng lúc (vượt → 429, `Retry-After: 5`). Log `slowed login for 'x' from <ip>: waited N s`.
- Service không nhận job mới khỏi hàng đợi khi đang dừng (job vẫn `queued`, chạy sau restart).
- README *Security* (bỏ số bản trong tiêu đề), SECURITY.md §2.5 viết lại, §2.8 mới (nginx +
  `--forwarded-allow-ips`), §5 lệnh kiểm qua https.

### Security
- 2.4.0 cho phép ai cũng khóa được `admin` 1–15 phút bằng 5 lần sai từ IP bất kỳ — đã bỏ (xem trên).
- Lab `.97`: port 8080 chỉ nghe `127.0.0.1`; trình duyệt và script đi qua TLS; cookie phiên `Secure`.

## [2.4.0] - 2026-11-25

Giao diện mới + gia cố bảo mật lớp web (nhánh `ui-2.4`, deploy lab 25/11 08:14). Schema giữ **v5**.
Thiết kế UI: [docs/UI-GUIDE.md](docs/UI-GUIDE.md); bảo mật: [docs/SECURITY.md](docs/SECURITY.md).

### Added
- Theme sáng (cùng bộ token với theme tối) + nút **Dark / Light / System** ở sidebar, lưu
  `localStorage["ansipatch-theme"]`; mặc định vẫn Dark. `<meta name="theme-color">` theo theme.
- Header bảo mật trên mọi phản hồi: `Content-Security-Policy` (`default-src 'self'`, không inline,
  `frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: same-origin`, `Permissions-Policy`; `Cache-Control: no-store` cho `/api/*`.
- Hãm dò mật khẩu: 5 lần sai liên tiếp theo IP **hoặc** theo tên user → khóa 60 s, gấp đôi mỗi
  lần khóa sau, tối đa 15 phút; `429` + `Retry-After`; log mọi lần đăng nhập / đổi mật khẩu.
- Console job: nút **Latest** khi tắt auto-scroll mà có dòng mới bên dưới; console focus được
  bằng bàn phím (`role="log"`).
- Link *Skip to content*, focus trap trong modal (Tab xoay vòng, Esc trả focus về nút đã mở),
  `aria-label` cho mọi control không có nhãn, `aria-live` cho toast và lỗi form.
- `docs/SECURITY.md`, `docs/UI-DESIGN-2.4.md`, README mục *Security (2.4)* (nginx TLS,
  `X-Forwarded-Proto`, `FORWARDED_ALLOW_IPS`), ảnh chụp mới + ảnh theme sáng.
- 17 test mới (`tests/test_security.py`) + kiểm header khi tải archive `/etc`.

### Changed
- `static/style.css` viết lại theo hướng "khung im lặng, trạng thái lên tiếng": màu bão hòa chỉ
  cho trạng thái/rủi ro (bảo mật = đỏ ở mọi nơi), nút chính đảo màu thay vì xanh dương, tile
  thành dải đèn báo (annunciator) chỉ sáng khi cần xử lý, nhãn sentence case thay vì IN HOA,
  badge trạng thái (pill + chấm) tách khỏi tag loại job (viền), console tối cố định.
- Responsive: ≤ 1100 px sidebar thu thành rail icon 64 px; ≤ 700 px thành thanh trên; dùng được
  ở 390 px (không cuộn ngang cấp trang).
- Frontend sạch CSP: icon SVG dựng bằng `createElementNS` (bỏ `innerHTML`), bỏ mọi `style:`
  inline (class CSS), màu biểu đồ qua class; nút/link hành động `href="#"` thành `<button>`.
- Biểu đồ: trục + tiêu đề trục, `aria-label` tóm tắt, "other updates" màu trung tính.
- Chữ nút: `Reboot...`/`Patch...`/`Rollback...` → `Reboot…`/`Patch…`/`Rollback…`; nút đóng
  modal là icon × (`aria-label="Close"`).
- Cookie phiên tự thêm `Secure` khi request đi qua TLS hoặc có `X-Forwarded-Proto: https`.
- Mật khẩu mới không được trùng tên user (tối thiểu vẫn 8 ký tự).

### Security
- `GET /openapi.json` trước đây **công khai** (mặc định FastAPI, lộ danh sách endpoint) — giờ
  phải đăng nhập.

## [2.3.1] - 2026-11-25

Các điểm nhỏ còn lại của review 25/11 (§2.10 c, d, g, h, j, k; số BACKLOG #16 lúc đó nay đã cấp cho mục khác) + vận hành.

### Added
- `CHANGELOG.md` (file này); thư mục nguồn thành git repo cục bộ (tag `v2.3.1`, không remote).
- README: drop-in systemd `/etc/systemd/system/ansipatch.service.d/override.conf` cho proxy
  (`HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY`) — service giờ tra được Launchpad cho rollback preview.
- README: ghi rõ `serial` > 25 vẫn chỉ chạy tối đa 25 host cùng lúc (`MAX_FORKS`).
- Trang **Packages**: lọc theo bảo mật — `GET /api/packages?scope=security` (gói có bản cập nhật
  chờ gắn cờ security trên ít nhất một host; số đếm `pending_hosts`/`security_hosts` của từng dòng
  giữ nguyên), ô Scope thêm lựa chọn *Pending security update*. Tab *Installed* của host không đổi.
- Modal import INI: chú thích *Update existing* ghi đè address / SSH user / SSH port (hoặc về
  mặc định nếu inventory không đặt), group được gộp, notes giữ nguyên.

### Changed
- Phiên bản chỉ còn **một nguồn**: `app/__init__.py`. Route `/` ghi nó vào
  `<meta name="ansipatch-version">`, UI đọc từ đó (bỏ `const VERSION` trùng trong `static/app.js`).
- Import INI: dòng host có token không phải `key=value` (`bad host name! ansible_host=…`) bị
  **từ chối** cả dòng (nằm trong `errors`, không tạo host `bad`); range và `host:port` vẫn chạy.
  Import mà mọi dòng đều hỏng → 400 kèm lý do từng dòng.
- Patch dry run: **không** tar + fetch `/etc` nữa (trước ~560 KB/host/lần rồi xoá); manifest
  checkpoint vẫn ghi như cũ nên dữ liệu preview/rollback không đổi. Log:
  `/etc archive skipped (dry run)`; panel *Checkpoints & rollbacks* hiện *skipped (dry run)*.
- Rollback (dry run lẫn chạy thật): `.deb` tải vào `<universe>/archives`
  (`-o Dir::Cache::archives=/var/tmp/ansipatch-<job>-apt/archives`) thay vì
  `/var/cache/apt/archives` → biến mất cùng universe, dry run không còn dồn `.deb` trên host.
- Bảng host của job và callout lỗi trên trang host chỉ hiện dòng đầu của thông điệp
  UNREACHABLE/failed (bỏ `[ERROR]:`, `Task failed`, khối `Origin: … <<< caused by >>>`); toàn văn
  nằm trong tooltip, console giữ nguyên.

## [2.3.0] - 2026-11-25

Sửa lỗi theo review toàn diện [docs/history/REVIEW-20261125.md](docs/history/REVIEW-20261125.md). Schema **v5**.

### Added
- Bảng `snapshot_hints`: mỗi bản gói cũ có nguồn snapshot theo thứ tự ưu tiên
  `verified` (rollback trước đã tải được) > `launchpad` (lịch sử publish trên `api.launchpad.net`)
  > `install-time`; badge nguồn trong modal rollback; setting `snapshot_lookup` (`launchpad`|`off`).
- `ansible/cleanup.yml`: job bị cancel/timeout tự dọn `/var/tmp/ansipatch-<job>` và `-apt` trên host.
- Console hiện thời gian chờ khoá apt/dpkg.

### Changed
- Job khớp host theo `host_id` khi bắt đầu chạy (đổi tên host lúc job đang queued không còn làm
  job failed giả); `job_hosts.host_id` có FK `ON DELETE SET NULL`.
- Cache busting: `index.html` dùng `?v=<version>`, `/static` trả `Cache-Control: no-cache` + ETag.
- "Run again" của patch luôn bật dry run; modal Schedule chỉ còn Scan/Patch; tile dashboard
  "Last problem job"; Settings báo lỗi khi ô số để trống; bảng Hosts cuộn ngang ở 761–1100 px.

### Fixed
- Rollback chọn sai snapshot khi bản cũ được cài lại bởi rollback trước (job #27/#28).
- Cancel job đã kết thúc trả 409 thay vì 200.
- Lỗi ASGI `WebSocketDisconnect` khi rời trang job đang stream.
- Test `test_search_exact_first_glob_scope_pagination` theo hành vi `q` rỗng → 200.

## [2.2.0] - 2026-11-17

Schema **v4**.

### Added
- **Packages**: tìm gói trên mọi host (inventory đã cài + pending), trang gói theo host, tab
  *Installed* trên trang host; inventory làm mới sau mỗi scan/patch/rollback
  (bảng `installed_packages`, `pending_updates.base_name`).
- Phân trang thống nhất và toolbar dính cho mọi danh sách.

### Fixed
- Rollback production job #12: **mọi** bản cũ lấy từ snapshot.ubuntu.com trong một apt universe
  riêng ở `/var/tmp` (sources + lists riêng, không đụng `/etc/apt` và `/var/lib/apt/lists`);
  dry run rollback tải thật `.deb` (`--download-only`) để lộ lỗi nguồn trước khi chạy thật;
  thông điệp lỗi lấy các dòng stderr đầu.

## [2.1.0] - 2026-11-17

Schema **v3**.

### Added
- Tên job (tự sinh hoặc tự đặt, ≤ 100 ký tự), tìm job theo tên hoặc `#id`.
- Registry host group (`host_groups`): tạo/sửa/xoá group, gán group hàng loạt
  (`POST /api/hosts/bulk-groups`), INI import tự tạo group của `[section]`; schedule trỏ group đã
  xoá được gắn cờ.

### Changed
- API host từ chối group chưa đăng ký (400 `unknown group(s): …`).

## [2.0.0] - 2026-11-16

Schema **v2** (rebuild bảng `jobs`).

### Added
- **Checkpoint** trước mỗi patch: manifest gói, thời điểm cài từng bản, kernel, archive `/etc`.
- **Rollback** (apt/Ubuntu) với preview bắt buộc, loại trừ gói stateful, snapshot.ubuntu.com theo
  thời điểm cài từng gói.
- Job **reboot** (một host, nhiều host, các host *reboot required*).
- Settings `rollback_exclude`, `checkpoint_retention_days`, `reboot_timeout`; housekeeping dọn
  checkpoint cũ.

## [1.0.0] - 2026-11-16

Bản đầu tiên (thiết kế [docs/history/DESIGN.md](docs/history/DESIGN.md)).

### Added
- FastAPI + SQLite (WAL) + ansible-runner, một tiến trình; UI JS thuần không CDN.
- Hosts (CRUD, import INI), scan pending updates (security/regular/reboot-required) cho apt và dnf.
- Job scan/patch (security / all / gói chỉ định, autoremove, reboot policy, serial, dry run),
  console live qua WebSocket, cancel, hàng đợi giới hạn số job đồng thời.
- Schedules cron (mặc định "Daily scan" 06:00), housekeeping theo `job_retention_days`.
- Auth: PBKDF2, session cookie, đổi mật khẩu lần đầu, header CSRF `X-Requested-With: ansipatch`.
