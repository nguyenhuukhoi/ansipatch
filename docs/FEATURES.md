# AnsiPatch — Hướng dẫn sử dụng

> Từng trang của UI, từng nút làm gì, và các quy tắc người dùng cần biết (vì sao một nút bị tắt, vì sao một
> job đang "chờ"). Áp dụng cho **bản hiện tại**. Cơ chế bên dưới: [ARCHITECTURE.md](ARCHITECTURE.md); gọi
> bằng API: [API.md](API.md); cài đặt: [DEPLOY.md](DEPLOY.md); sự cố: [OPERATIONS.md](OPERATIONS.md).

Quy ước chung của UI:

- Mọi hành động tạo job hoặc xoá đều qua **hộp xác nhận** nêu rõ host, loại job và tuỳ chọn. Hành động
  nguy hiểm (patch thật, rollback thật, reboot, xoá) có nút đỏ.
- Tên job tuỳ chọn (≤ 100 ký tự, dài hơn bị từ chối); để trống thì tự sinh, vd `Security patch · web-01`,
  `Patch (3 pkgs) · lab +2 hosts`, `Rollback of #6 · web-01`; job do schedule tạo mang tên schedule.
- Host chạy chính AnsiPatch mang **badge đỏ "this server"** ở mọi danh sách, bộ chọn và hộp xác nhận
  (server so địa chỉ host với địa chỉ của chính nó — `is_server`). Reboot/patch host đó sẽ giết job đang chạy
  nó; tick host này trong bộ chọn phải qua một xác nhận riêng ("Include <host>?"), chọn qua *All hosts* hay
  group thì hiện callout đỏ (trừ scan).
- Theme: nút "Theme: Dark" ở sidebar mở menu Dark / Light / System (lưu trong trình duyệt).
- Phiên đăng nhập 12 h. Hết hạn (hoặc đăng xuất ở tab khác) → form đăng nhập; console đang mở tự đóng trong
  ≤ 60 s.

## 1. Đăng nhập và mật khẩu

- Lần chạy đầu, tài khoản `admin` có mật khẩu ngẫu nhiên trong file `data/initial-password.txt` trên server
  (cách đọc: [DEPLOY.md](DEPLOY.md) §7). Đăng nhập xong bắt buộc đổi; file bị xoá sau khi đổi.
- Mật khẩu mới: ≥ 8 ký tự, khác mật khẩu cũ, khác tên user. *Settings → Change admin password*.
- Sai 5 lần liên tiếp từ một IP → IP bị khoá 60 s, rồi 120/240/480, tối đa 900 s (HTTP 429). Tên user không
  bao giờ bị khoá, chỉ bị làm chậm 2–10 s. Chi tiết: [SECURITY.md](SECURITY.md) §2.5.
- Quên mật khẩu: `./run.sh reset-password` trên server (ghi mật khẩu mới vào cùng file, đăng xuất mọi phiên).

## 2. Dashboard

![Dashboard](screenshots/ui-2.7/01-dashboard-dark-1440.png)

| Phần | Nội dung | Bấm vào |
|---|---|---|
| Dải đèn (tile) | *Hosts*, *Up to date* (% host), *Security updates* (tổng gói + số host), *Pending updates*, *Reboot required*, *Stale* (không scan quá *Host is stale after* ngày), *Unreachable* (lần SSH gần nhất lỗi), *Jobs running* (+ số queued), *Last problem job* (job failed/partial mới nhất). Đèn **sáng** (chấm đặc, màu) chỉ khi cần người xử lý | Trang Hosts đã lọc (`#/hosts?filter=security`…), Jobs đang chạy (`#/jobs?status=running`), job lỗi |
| *Reboot required* → **Reboot…** | Liệt kê host cần reboot (theo scan) rồi hỏi xác nhận (dialog reboot chung, §7.1) | Job reboot cho đúng các host đó |
| Hosts needing attention | ≤ 10 host có update bảo mật / cần reboot / unreachable / stale, luôn có badge trạng thái. Xếp theo **nhóm** trước: unreachable → có update bảo mật (nhiều bản trước) → cần reboot → stale; cùng nhóm thì nhiều update trước, rồi theo tên (2.8, UM-2: host chỉ cần reboot không bị host có update bảo mật đẩy khỏi danh sách nữa). Khi có hơn 10 host, tiêu đề ghi số, ví dụ *Hosts needing attention (10 of 13)*, kèm link **show all** | Nút từng dòng: scan, Patch…, reboot (icon nguồn, chỉ khi host cần reboot; dialog §7.1); **show all** → trang Hosts (không lọc) |
| *Pending updates by host* | ≤ 20 host nhiều update nhất, phần đỏ = security | Thanh → trang host |
| *Job history* | Job 14 ngày qua theo **ngày giờ server**, chồng success/partial/failed/canceled | — |
| *Recent jobs* | 8 job mới nhất | Dòng → trang job; *All jobs* |
| Nút **Scan all hosts**, **New job** | Scan mọi host (có xác nhận); dialog tạo job (§7) | |

Tự làm mới 15 s/lần.

## 3. Hosts

![Hosts 390 px](screenshots/ui-2.7/04-hosts-selection-dark-390.png)

| Thành phần | Hành vi |
|---|---|
| Tìm kiếm | Lọc tức thì theo tên, đầu IP, OS, kernel, ghi chú, group |
| Bộ lọc trạng thái | All / With pending updates / With security updates / Reboot required / Stale / never scanned / Unreachable / Up to date; bộ lọc group |
| Chọn nhiều | Checkbox dòng, chọn cả trang, "select all N matching". Có chọn → hàng thao tác riêng: **Scan**, **Patch…**, **Reboot…**, **Groups…** (thêm/bớt group hàng loạt, tất cả hoặc không). "3 selected (2 hidden by the filter)" khi bộ lọc che bớt host đã chọn |
| Icon từng dòng | scan, patch, reboot, sửa, xoá (có tooltip; host không cần reboot: "Reboot… (not required – skipped unless forced)"). **Reboot…** (dòng và hàng loạt) mở dialog reboot chung §7.1 |
| **Add host** | Tên (`[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}`), địa chỉ (IP hoặc tên DNS), SSH user (trống = *Default SSH user*), cổng (1–65535, không được để trống), group (chỉ group đã có; tạo nhanh ngay trong form), ghi chú |
| Sửa / xoá host | **409** nếu host đang nằm trong job queued/running: "<host> is in job #N … - wait until it finished or cancel it". Xoá host giữ tên nó trong lịch sử job (không còn link) |
| **Import INI** | Dán inventory Ansible INI (§3.1) |
| **Groups** (nút ở đầu trang) | Danh bạ group: tạo (Enter), đổi tên (host và schedule đi theo, lịch sử job giữ tên cũ), xoá (báo số host bị gỡ và schedule còn trỏ tới — schedule đó hiện badge "missing group") |
| **Scan all** | Scan mọi host |

Group không phân biệt hoa thường và được lưu chữ thường (`Lab` = `lab`).

### 3.1 Import INI

```ini
[web]
web-01 ansible_host=192.0.2.11
web-[02:03]
db-01:2222 ansible_user=admin

[web:vars]
ansible_user=ubuntu
```

- Hiểu `[group]`, `[group:vars]`, `[all:vars]`, `ansible_host`, `ansible_user`, `ansible_port` (cả dạng
  `ansible_ssh_*`), `host:port`, dải số `web[01:03]`; bỏ qua `[x:children]`. Dòng có token không phải
  `key=value` bị từ chối cả dòng và liệt kê trong lỗi. Group thiếu được tạo.
- *Update hosts that already exist*: ghi đè địa chỉ/user/cổng bằng giá trị của inventory (hoặc mặc định
  khi inventory không khai), **gộp** group, giữ ghi chú; host đang trong job queued/running bị bỏ qua (báo lỗi).
- Ngân sách: ≤ 2 dải số mỗi dòng, ≤ 5 000 tên mỗi dòng và mỗi lần import; vượt → không import gì.

## 4. Trang host

![Host chưa scan](screenshots/ui-2.7/05-host-never-scanned-dark-1440.png)

- Nút: **Scan now**, **Patch…** (dialog với target cố định dạng chip "Target: web-01 – change…"),
  **Reboot…** (dialog reboot chung §7.1; nút màu hổ phách chỉ khi host cần reboot), **Edit**, **Delete**.
- Đèn: pending / security / reboot. Host **chưa scan lần nào**: đèn "–" màu xám, "unknown – never
  scanned", callout + nút *Scan now* (không hiển thị "0 updates" gây hiểu nhầm).
- *Host details*: OS, kernel, package manager, *Last scan*, *Last seen OK*, kết nối SSH, group, ghi chú.
- Tab **Pending updates**: gói → bản mới, repo, badge `security`; lọc, *Security only*; tick vài gói →
  **Patch selected packages** (dialog patch mode *specific packages*). Tên gói dnf/multi-arch hiển thị tên
  gốc + chip arch nhỏ (`rsync` `x86_64`); giá trị gửi đi vẫn là tên đầy đủ.
- Tab **Installed** (`?tab=installed`): inventory gói đã cài của host với ô tìm riêng; **History** trên một
  dòng → các lần version của gói đó đổi trên host (job patch/rollback, checkpoint ghi nhận).
- Panel **Filesystem snapshot** (host có snapshot AnsiPatch): tên, loại, job đã chụp, thời điểm, kích thước
  (thin: "thin – grows with changes (origin 12 GB)"). **Remove snapshot…** tạo một job scan xoá snapshot;
  nếu trong lúc đó patch khác đã thay snapshot → 409 "the host's snapshot changed (now job #N)", tải lại
  trang.
- Lịch sử job của host (phân trang).

## 5. Packages

![Packages](screenshots/ui-2.7/07-packages-pending-versions-light-1440.png)

Trả lời câu hỏi đầu tiên sau một CVE: "host nào có gói X, bản nào, host nào đang chờ bản mới".

- Ô tìm: chuỗi con (`ssl`) hoặc glob neo hai đầu (`libssl*`, `?url`); ≥ 2 ký tự; `name:arch` tìm theo tên
  gốc. Scope: *Installed or pending* / *Installed* / *Pending update* / *Pending security update*. Trang mở
  ở *Pending update*; **gõ là tự chuyển sang "Installed or pending"** trừ khi bạn đã tự chọn scope. Câu kết
  quả luôn nêu scope và có link "Search all installed packages".
- Mỗi dòng: số host đã cài, phân bố version (mới nhất trước, so kiểu dpkg), số host chờ update (bao nhiêu
  security), **Pending versions** = bản chờ mới nhất **theo từng bản phát hành OS** ("Ubuntu 24.04",
  "AlmaLinux 8") — không so version chéo distro.
- Host chưa có inventory gói được tách: "never scanned" / "last scanned before 2.2" — **không biết**, không
  phải "không cài".
- **Trang gói** (`#/packages/<tên>`): mọi host có gói (version theo arch, bản chờ, security, tuổi
  inventory). Host đang chờ update được tick sẵn (trừ host "this server") → **Patch this package on
  selected hosts** (dialog patch mode *specific packages*, dry run bật) hoặc **Scan selected hosts**. Tab
  **History** (`?tab=history`): thay đổi version do job patch/rollback (không tính dry run) và version mỗi
  checkpoint ghi nhận ("checkpoint of patch #55"; checkpoint liên tiếp cùng version được gộp). Gói không
  host nào có → "No host has a package called …". *back to search* về đúng truy vấn trước.

Inventory gói được làm mới ở mọi scan và cuối mọi patch/rollback (dump `dpkg-query`/`rpm -qa`, fetch về
server, thay trọn trong một transaction). Dump lỗi chỉ là cảnh báo, inventory cũ được giữ.

## 6. Jobs

![Jobs](screenshots/ui-2.7/03-jobs-filter-dark-1024.png)

- Danh sách: tìm theo tên hoặc `#id`, lọc loại / trạng thái / host; bộ lọc và trang nằm trong URL
  (`#/jobs?status=running&kind=patch&host=3&offset=50`) nên Back và chia sẻ link giữ đúng danh sách. "x–y of
  N"; "No job matches the filters."
- Trạng thái job: `queued`, `running`, `success` (mọi host ok), `partial`, `failed`, `canceled`. Job
  `queued` chờ host bận hiện **"waiting for web-01 (job #42)"** (§6.2).
- **Cancel** (job queued/running): hộp xác nhận có "Keep running" / "Keep it queued". Job queued bị huỷ
  ngay; job đang chạy dừng trong ~5 s (`canceling`).
- Tự làm mới 5 s/lần.

### 6.1 Trang job

![Job lỗi](screenshots/ui-2.7/10-job-failed-scan-light-1024.png)

| Phần | Nội dung |
|---|---|
| Đầu trang | Trạng thái, badge **cleanup pending** / **cleanup failed** (§6.3), nút **Cancel** (khi đang chạy), **Run again** (patch: mở dialog với dry run bật sẵn — "Run job #N again - dry run first"), **Source job #N** (rollback, etc), **Compare again** (etc-diff), **Rollback…** (patch) |
| Callout | Job lỗi: tóm tắt trước ("1 host unreachable: web-03 (…)", "N hosts failed: …") rồi lỗi ansible; `summary.warnings` (vd "checkpoint of web-01 not stored"); "Queued — waiting for …"; cleanup; dòng **Rescan → job #N** khi job bị cắt ngang được tự quét lại; job reboot có host bị bỏ qua: gom theo lý do — "N hosts skipped - no reboot required (…)." / "1 host skipped - AnsiPatch could not tell whether it needs a reboot (…) - see its warning." — rồi "Use Force reboot to reboot them anyway." + nút **Reboot with Force…** (thông tin, không phải cảnh báo; §7.1) |
| *Details* | Loại, targets (≤ 3 host ra tên; group/all: "group lab (5 hosts)"), tuỳ chọn (mode, reboot policy, serial, dry run, autoremove / restart services / method; reboot: *Force reboot* yes/no), thời gian, trigger, số gói đổi; job reboot đã xong: *Rebooted* "2 hosts" / "none", *Skipped* "1 host - no reboot required" (có host không kiểm được: "3 hosts - 2 no reboot required, 1 could not be checked") |
| *Hosts* | Cột theo loại job: patch/rollback — trạng thái, gói đổi (from → to), pending còn lại, reboot, recap; reboot — Reboot (`rebooted` xanh dương / `skipped` xám + "no reboot required" / `skipped` hổ phách + "cannot tell if a reboot is needed", kernel đang chạy)/Recap/Error; etc-diff/restore — Files; rollback fs — cột "Filesystem snapshot" (dry run: "verified … would merge and reboot" hoặc "check failed"; thật: "merged" + "Rebooted: yes/no"). Lỗi chỉ hiện dòng đầu, hover xem đủ |
| *Checkpoints & rollbacks* (patch) | Mỗi host: thời điểm, Snapshot ID (dnf: "n/a (dnf)"), số gói, kernel, archive `/etc` (tải về — chứa bí mật), snapshot fs. Nút **Compare /etc…**. "Rollbacks of this job:" (chỉ job rollback) và "/etc compares & restores:" |
| *Job console* | Log trực tiếp qua WebSocket (replay toàn bộ log khi mở, rồi live); lọc theo host, *Auto-scroll*, nút **Latest** khi đã cuộn lên; **Download log** tải toàn bộ log dạng text (`ansipatch-job-<id>.log`) |

### 6.2 Job chờ host ("waiting for host")

Hai job **không bao giờ** chạy song song trên cùng một host. Job mới có host đang nằm trong job running (hoặc
trong job queued xếp trước nó) sẽ ở `queued` và hiện "waiting for <host> (job #N)"; nó chạy ngay khi host
rảnh, theo đúng thứ tự xếp hàng **trên từng host**. Job khác host không bị chặn; *Max concurrent jobs* vẫn áp
dụng. Huỷ được như mọi job queued.

### 6.3 Dọn dẹp và quét lại sau job bị cắt ngang

- Job bị huỷ, quá giờ, hoặc AnsiPatch bị dừng giữa chừng để lại thư mục `/var/lib/ansipatch/jobs/<job>`
  trên host (với patch: có archive `/etc`). AnsiPatch tự chạy một lượt dọn ngay sau đó (hoặc lần khởi động
  sau). Host chưa dọn được → badge **cleanup pending (retry at restart)** + callout "Cleanup of <host> did
  not succeed (attempt N of 3); it is retried when AnsiPatch starts" kèm lý do ssh thật của từng host; tự
  thử lại ở lần khởi động sau. Sau 3 lượt → badge đỏ **cleanup failed** + "Cleanup gave up after 3
  attempts – remove … by hand": dọn tay theo [OPERATIONS.md](OPERATIONS.md) §6.
- Job patch/rollback thật bị cắt ngang khi host đang chạy → AnsiPatch tự xếp job **"Rescan after
  interrupted job #N"** cho các host đó (apt/dnf thường vẫn chạy hết transaction; rescan làm inventory đúng
  lại). Link ở trang job. Không áp dụng cho dry run.

## 7. Tạo job (dialog New job / Patch… / Reboot…)

![Patch dialog](screenshots/ui-2.7/06-patch-fixed-target-server-dark-1440.png)

- Loại: **Scan**, **Patch**, **Reboot**. Mở từ một host / lựa chọn → target cố định dạng chip + "change…";
  tiêu đề theo loại + target ("Reboot web-01", "Scan 3 hosts").
- Target: *All hosts*, group (chip), host (lọc theo tên; "No host matches …").
- **Patch**: mode *Security updates only* / *All updates* / *Specific packages* (tên gói, cách nhau bởi dấu phẩy hoặc
  khoảng trắng), *Autoremove*, *Reboot* (Never / If required / Always), *Serial* (1–100, mặc định 1: từng
  host một), **Dry run** (bật sẵn trong UI). Bỏ dry run → hộp "Patch for real?" liệt kê mode, gói, reboot,
  serial. API **không** bật dry run mặc định.
- **Reboot**: target + serial + *Force reboot* (tắt sẵn); cảnh báo một lần. Bấm *Start job* → dialog reboot
  chung (§7.1) với Force/Serial đã chọn (chỉ hiển thị, sửa ở form).
- Job chạy tối đa 25 host cùng lúc kể cả khi serial lớn hơn; nếu **mọi** host của một batch serial fail,
  các host còn lại "not processed". *Job timeout* áp cho cả job — serial 1 trên nhiều host có thể vượt.

### 7.1 Reboot chỉ khi host cần

Job reboot (mọi đường vào: tile *Reboot required*, dòng dashboard, trang Hosts dòng + hàng loạt, trang host,
New job, schedule, Run now) **chỉ reboot host đang cần reboot**. Việc kiểm diễn ra **trên host, lúc job
chạy** (`/run/reboot-required` trên apt; `dnf needs-restarting -r` trên dnf) — cờ *reboot required* trong DB
chỉ để xem trước, vì scan có thể cũ theo cả hai chiều (vd scan sáng nói "cần", trưa ai đó reboot tay; hoặc
scan 3 ngày trước nói "không" nhưng kernel mới đã cài tay — job vẫn reboot host đó).

- Host không cần → **bỏ qua**: trạng thái `ok`, cột Reboot `skipped`, dòng log "no reboot required -
  skipped (force reboot to reboot anyway)", cờ reboot-required của host được làm mới từ host. Host skipped
  không làm job `partial`.
- Trang job reboot đã xong: callout gom host bỏ qua **theo lý do** — "2 hosts skipped - no reboot required
  (a, b)." / "1 host skipped - AnsiPatch could not tell whether it needs a reboot (c) - see its warning." —
  rồi "Use Force reboot to reboot them anyway." kèm nút **Reboot with Force…** (dialog reboot cho các host
  bị bỏ qua còn tồn tại, Force tick sẵn, bỏ tick được; không host nào còn → thông báo). Danh sách job:
  "none rebooted, 3 skipped"; Details *Rebooted* "none".
- **Force reboot** (ô tắt sẵn trong mọi dialog/form reboot): reboot mọi host của target, cần hay không.
- Dialog reboot chung: "According to the last scan, 2 of these 4 hosts need a reboot…" (mọi host đều cần:
  "these 2 hosts all need a reboot"; 1 host: "this host needs a reboot"), các nhóm *Will
  reboot (reboot required)*, *Skipped unless forced* (tick Force → *Will reboot (forced)*), *Unknown (never
  scanned)* (chỉ khi có host chưa scan — kiểm trên host); ô Force ("reboot the host" / "reboot each of
  these hosts"; form New job/schedule: "reboot every host of the job"), Serial, callout "this server", cảnh
  báo reboot (số ít/nhiều theo số host; câu "Rebooting the server that runs AnsiPatch itself…" bỏ đi khi đã
  có callout "this server"). Nút "Reboot 2 hosts" (Force: "Reboot 4 hosts"); không host nào cần theo scan → nút vẫn bấm được,
  nhãn "Reboot if required" (DB có thể cũ).
- Không kiểm được (helper lỗi, `dnf` hỏng) → host **failed**, không reboot "cho chắc". Riêng host dnf
  **thiếu plugin `needs-restarting`** (gói `dnf-plugins-core` trên EL8/9/10; `dnf-utils`/`yum-utils` là tên
  cũ): host bị **bỏ qua kèm warning** "cannot tell if a reboot is needed (install dnf-plugins-core:
  dnf-command(needs-restarting))" — lý do (`reason`) là "cannot tell if a reboot is needed", **không** phải
  "no reboot required": badge `skipped` hổ phách, dòng log "cannot tell if a reboot is needed - skipped
  (force reboot to reboot anyway)", `summary.unknown`, Details "Skipped: 3 hosts - 2 no reboot required, 1
  could not be checked" — muốn reboot thì cài plugin hoặc dùng Force. Trước bản này, thiếu
  plugin bị đọc nhầm thành "cần reboot" (dnf thoát mã 1 giống hệt).
- Schedule reboot lưu trước khi có tính năng này (không có `force`) → từ nay chỉ reboot host cần.

## 8. Checkpoint và rollback

Mỗi patch job ghi **checkpoint** từng host trước khi đổi gói: manifest gói, thời điểm cài, kernel, mốc
snapshot, archive `/etc` (không có khi dry run) và snapshot filesystem root (host LVM/btrfs, *Filesystem
snapshot* = Auto, không dry run). Checkpoint lỗi → host dừng, chưa đổi gì. Giữ *Keep checkpoints (days)*.

### 8.1 Dialog Rollback

![Rollback dialog](screenshots/ui-2.7/08-rollback-dialog-dark-1440.png)

Trang patch job (thật, không dry run, đã kết thúc) → **Rollback…**. Nút bị **tắt** kèm tooltip + callout khi
chắc chắn không host nào rollback được (không checkpoint, không gói đổi, apt ngoài Ubuntu, package manager
lạ, và không có snapshot fs dùng được). Trường hợp chỉ preview mới biết (vd mọi gói bị exclusion) thì dialog
mở ở dạng rút gọn chỉ còn lý do từng host, rồi nút tự tắt.

- **Method**:
  - *Packages (apt / dnf)* — hạ đúng những gói patch đã đổi về version của checkpoint. Ubuntu lấy bản cũ từ
    snapshot.ubuntu.com, RHEL-family từ repo đang bật của host.
  - *Filesystem snapshot* — đưa **cả root** về snapshot chụp cùng checkpoint, **host reboot**, mọi thứ ghi
    trên root sau checkpoint mất. Tắt ("no snapshot available") khi không host nào có snapshot dùng được.
- **Preview (bắt buộc)**: theo host, mỗi gói: bản hiện tại → bản checkpoint, hành động (`downgrade`,
  `reinstall`; `excluded` đỏ = khớp *Rollback exclusions*; `kernel`, `new` = hiển thị nhưng không đụng),
  nguồn snapshot (`verified` xanh lá, `launchpad` xanh dương, `install time` xám — chưa kiểm chứng; dnf:
  `repo`). "Left out (N): …" ở đầu = host bị từ chối và lý do. Cảnh báo cố định ("A package rollback is not a
  time machine…") gấp lại sau lần xem đầu.
- Job đã được rollback thật trước đó → callout "Already rolled back by #N", host đó mờ và không tick sẵn.
- Tuỳ chọn: *Restart services* (packages; dùng needrestart / needs-restarting — với Docker nghĩa là restart
  container), *Reboot* policy, *Serial*, tên job. Method fs: "Reboot: always (filesystem revert)".
- **Dry run bật sẵn**, nằm cạnh nút chính: nút "Check N hosts" (dry run: chạy kế hoạch + simulation/tải bản
  cũ trên host, không đổi gì; fs: chỉ kiểm snapshot) → bỏ dry run thành nút đỏ "Roll back N hosts" /
  "Revert N hosts and reboot".
- *Run at* + **Schedule…**: tạo schedule một lần; kế hoạch được tính lại lúc chạy, host không còn đủ điều kiện
  bị bỏ.
- **Kế hoạch đổi trong lúc dialog mở** (exclusions sửa, host được patch tiếp, snapshot bị thay): server trả
  409 và **không tạo gì**; dialog vẽ lại từ kế hoạch mới, giữ lựa chọn của bạn, callout đỏ "The rollback plan
  changed since you opened this dialog. Nothing was started…" — xem lại rồi bấm lần nữa.
- Trên host, gói đã bị đổi **sau** patch (khác cả bản patch cài lẫn bản checkpoint) làm cả host fail
  "drifted since the patch…" — mở preview mới. (Bỏ kiểm này chỉ có qua API `allow_drift`.)

Không được hoàn tác bởi rollback gói: hiệu ứng maintainer script/scriptlet (user tạo ra, service bật, migration
dữ liệu), migration DB, file cấu hình (`/etc` — dùng §8.2), kernel (kernel mới vẫn là mặc định; boot kernel
cũ từ GRUB). Rollback apt chỉ cho Ubuntu amd64/i386, bản từ 03/2023; gói PPA/repo bên thứ ba → thêm vào
exclusions. dnf: bản của point release trước chỉ có trên vault → "not in the enabled repositories".

### 8.2 So sánh và khôi phục `/etc`

- Trang patch job → *Checkpoints & rollbacks* → **Compare /etc…** → job `etc-diff`: `/etc` hiện tại được tar
  trên host, kéo về, so với archive checkpoint trên server. Mỗi file: added / removed / modified (nội dung,
  mode, owner, đích symlink) / unchanged; **Diff** cho file text ≤ 256 KB (≤ 2 MB diff mỗi host, ≤ 20 000
  file). Bộ lọc Changed / All / Modified / Added / Removed. Checkpoint của dry run không có archive → không so
  được. Host đang có job khác → 409.
- Tick file (chỉ file thường có trong checkpoint; ô tắt có tooltip lý do — file thêm mới sau checkpoint
  không bao giờ bị xoá) → **Restore selected…** → job `etc-restore`: host lưu bản hiện tại vào
  `/var/backups/ansipatch/etc-restore-<job>.tar.gz`, rồi ghi từng file với nội dung/mode/owner/mtime của
  checkpoint (SELinux: tự `restorecon`). Kiểm mọi đích trước khi ghi; lỗi giữa chừng thì dừng, trang job hiện
  "1 file restored" + "1 failed" và các file chưa ghi. Không restart service — tự restart hoặc reboot.

### 8.3 Snapshot filesystem

Xem panel trên trang host (§4). Một snapshot AnsiPatch mỗi host: patch sau thay cái trước ("filesystem
snapshot replaced by job #N" trong preview). Scan tự xoá snapshot server không còn cần. Thick LVM: kích
thước = min(VG còn trống, *Thick LVM snapshot size*); snapshot thick đầy thành invalid, không merge được.

## 9. Schedules

![Schedules](screenshots/ui-2.7/11-schedules-light-1440.png)

- Một schedule chạy job **lặp lại** (cron 5 trường, **giờ của server**, 0 hoặc 7 = Chủ nhật; *Presets…*) hoặc
  **một lần** (*Once at*, nhập và hiển thị theo **giờ trình duyệt**, lưu UTC; phải ở tương lai, ≤ 1 năm).
- Loại: Scan, Patch, Reboot (reboot các host của target **đang cần reboot** đúng giờ đó — §7.1; ô *Force
  reboot*: mọi host; cột Job của bảng hiện "serial N" + chip `force`), Rollback (chỉ một lần, tạo từ dialog
  Rollback của patch job).
- Schedule mới **không có target sẵn**. Lưu schedule reboot / patch thật có host "this server" → xác nhận
  riêng.
- Cron: không được giới hạn **cả** ngày-trong-tháng lẫn thứ; cron không chạy lần nào trong 5 năm (`0 6 31 2
  *`) bị từ chối ("This schedule never runs…"); preview 3 lần chạy kế.
- Cột *Next run*, *Last run* (+ job), lỗi lần chạy gần nhất hiện đỏ dưới tên (không host nào khớp, rollback
  không còn làm được…). Group đã bị xoá → badge "missing group".
- **Run now**: patch/reboot/rollback phải xác nhận (target ra tên host, mode, reboot policy, dry run, reboot:
  *Force reboot* "yes - every host" / "no - only hosts that need a reboot" kèm các nhóm *Will reboot* /
  *Skipped unless forced* / *Unknown* theo scan gần nhất (chỉ xem, như dialog reboot §7.1); nút đỏ
  khi chạy thật); scan không hỏi. Bị từ chối (409) khi job trước của schedule còn queued/running hoặc
  schedule một lần đã chạy (nút tắt).
- Schedule một lần tự tắt sau khi bắn (dòng mờ, giữ lần chạy và job). Lỡ giờ vì AnsiPatch tắt hơn 1 giờ →
  tắt với "missed: …". Lần chạy cron bị lỡ khi AnsiPatch tắt thì bỏ qua (không chạy bù).
- Bật/tắt bằng switch; xoá có toast. Cài mới có sẵn "Daily scan (all hosts)" lúc 06:00 (chỉ tạo một lần, xoá
  rồi không tạo lại).

## 10. Settings

![Settings](screenshots/ui-2.7/12-settings-invalid-dark-1440.png)

Form kiểm min/max kèm tên field trước khi gửi ("Host is stale after (days) must be a whole number from 1 to
365."), báo "Unsaved changes" và hỏi khi rời trang chưa lưu. Giá trị được chụp lúc job **bắt đầu**: đổi
setting không ảnh hưởng job đang chạy. Lưu trong bảng `settings` ([DATABASE.md](DATABASE.md) §3.11).

| Nhãn trên UI | Khoá | Mặc định | Cho phép | Tác dụng | Dùng ở đâu |
|---|---|---|---|---|---|
| Private key path | `ssh_key_path` | (trống) | ≤ 500 ký tự; file phải tồn tại trên server | Khoá SSH cho mọi host. Trống = mặc định của ssh (`~/.ssh/id_*`, ssh-agent) của user service | inventory `ansible_ssh_private_key_file` |
| Extra SSH arguments | `ssh_common_args` | `-o StrictHostKeyChecking=accept-new` | ≤ 1000; chỉ `-o Key=Value` với Key trong allow-list ([SECURITY.md](SECURITY.md) §4.3) | Thêm vào mọi lệnh ssh. **Thay** toàn bộ giá trị mặc định: giữ `StrictHostKeyChecking=accept-new` nếu muốn host mới được nhận tự động | inventory `ansible_ssh_common_args` |
| Default SSH user | `default_ssh_user` | `ubuntu` | tên user hợp lệ, không rỗng | User cho host không khai user (được chép vào host lúc tạo/import). User ≠ root cần sudo không mật khẩu | API hosts, import INI |
| Max concurrent jobs | `max_concurrent_jobs` | `2` | 1–16 | Số job chạy cùng lúc (mỗi job ≤ 25 fork ansible, ~50–80 MB/fork). Có hiệu lực ngay | dispatcher |
| Job timeout (minutes) | `job_timeout_min` | `180` | 5–1440 | Giết **cả job** khi quá giờ (host đang chạy → failed "job timed out") | ansible-runner `timeout` |
| apt lock wait (seconds) | `apt_lock_timeout` | `300` | 30–3600 | Chờ `apt-daily`/`unattended-upgrades` nhả khoá dpkg; không bao giờ kill chúng | extra var, `tasks/common.yml` |
| Reboot timeout (seconds) | `reboot_timeout` | `600` | 60–7200 | Chờ host reboot lên lại (job reboot, reboot policy của patch/rollback, rollback fs) | extra var, module `reboot` |
| Host is stale after (days) | `stale_days` | `7` | 1–365 | Host không scan quá số ngày này → *Stale* | `annotate` (Hosts, Dashboard) |
| Keep job history (days) | `job_retention_days` | `90` | 7–3650 | Housekeeping 03:17 xoá job cũ hơn (trừ job còn được dùng) | `purge_jobs` |
| Rollback exclusions | `rollback_exclude` | `postgresql*, mysql*, mariadb*` | ≤ 2000, glob cách nhau dấu phẩy/khoảng trắng | Gói không bao giờ bị hạ cấp (hiện đỏ `excluded` trong preview) | preview rollback |
| Keep checkpoints (days) | `checkpoint_retention_days` | `90` | 1–3650 | Xoá checkpoint + archive `/etc` cũ hơn → job không rollback được nữa. Lớn hơn *Keep job history* thì job được giữ tới khi checkpoint hết hạn | `purge_checkpoints`, `purge_jobs` |
| Snapshot lookup | `snapshot_lookup` | `launchpad` | `launchpad` \| `off` | Hỏi api.launchpad.net bản cũ còn ở `-updates` tới lúc nào (cần HTTPS ra ngoài từ server, qua proxy của service) | preview rollback apt |
| Earlier snapshots to try | `snapshot_probe_max` | `3` | 0–6 (0 = tắt) | Bản cũ không có trong snapshot đã chọn → host thử `-updates` của snapshot sớm hơn 1/3/7/14/30/60 ngày (mỗi lần tải 1–3 MB index) | extra var, helper `rollback-check` |
| Filesystem snapshot | `fs_snapshot` | `auto` | `auto` \| `off` | Chụp snapshot root (LVM thin/thick, btrfs theo tên) cùng mỗi checkpoint patch thật | extra var, `patch.yml` |
| Thick LVM snapshot size (GiB) | `fs_snapshot_max_gb` | `4` | 1–64 | Kích thước tối đa snapshot thick (lấy từ VG còn trống; < 1 GiB trống → không chụp) | extra var, `patch.yml` |

Panel **System**: phiên bản AnsiPatch, Python, ansible-core, ansible-runner, đường dẫn `ansible-playbook`
(đỏ "not found in PATH" khi thiếu), thư mục dữ liệu, *Server addresses* (địa chỉ dùng để nhận ra "this
server"). Panel **Change admin password**.
