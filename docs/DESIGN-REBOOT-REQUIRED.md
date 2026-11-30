# Thiết kế: Reboot chỉ khi host cần (2.8.0)

Ngày: 2026-11-30. Trạng thái: user đã chốt hướng (30/11), chờ code trên nhánh `reboot-required` từ `main`.
Bản áp dụng: sau 2.7.0 → **2.8.0** (đổi hành vi mặc định của một job kind + thêm tham số API → minor).

## 1. Vấn đề

Nút **Reboot…** (dashboard "Hosts needing attention", trang Hosts hàng/bulk, trang host, dialog New job,
schedule kind `reboot`) reboot **mọi** host được chọn. Chỉ tile *Reboot required* → **Reboot…** lọc sẵn
host có cờ `reboot_required`. `ansible/reboot.yml` không kiểm gì: `ansible.builtin.reboot` rồi helper
`status` báo kernel.

Yêu cầu (user 30/11): reboot chỉ thực thi trên host **đang cần reboot**; khi chọn lẫn host cần và không cần
thì phải xử lý rõ ràng.

## 2. Quyết định (user chốt 30/11)

| # | Câu hỏi | Quyết định |
|---|---|---|
| 1 | Có cách ép reboot host không cần? | **Có**: ô *Force reboot* (mặc định tắt) trong mọi dialog/form reboot. |
| 2 | Kiểm "cần reboot" ở đâu? | **Trên host, lúc job chạy** (helper `reboot-required`). Cờ trong DB chỉ dùng để **xem trước** trong UI. |
| 3 | Áp cho đâu? | **Mọi đường vào**: nút bấm tay, dialog New job, schedule (cron/once, Run now). |

Hành vi một câu: **Reboot = chỉ reboot host đang cần; host không cần → bỏ qua, ghi rõ; muốn ép → Force.**

## 3. Hành vi

### 3.1 Job reboot (params)

- `params.force: bool`, mặc định `false`. `JobParams.for_kind("reboot")` trả `targets + serial + force`.
  Kind khác bỏ qua `force` (không validate), giống các option patch-only hiện nay.
- Job reboot **không lọc target ở server**: mọi host của target đều vào `job_hosts`, mọi host đều được
  playbook kiểm. (Lý do: cờ DB có thể cũ theo cả hai chiều — scan sáng nói "cần", trưa ai đó reboot tay;
  hoặc scan cũ 3 ngày nói "không" nhưng kernel mới đã cài tay.)
- Validation/400 giữ nguyên ("no hosts match the selected targets").

### 3.2 Playbook `ansible/reboot.yml` (thứ tự mới)

1. Gather min facts.
2. Helper dir (`tasks/helper_dir.yml`) + upload helper **trước** reboot (như `patch.yml`). Thư mục
   `/var/lib/ansipatch/jobs/<job>` nằm trên đĩa, sống qua reboot.
3. Khi `not force_reboot`: `helper reboot-required --pkg-mgr X` → `ansipatch_reboot_check`.
4. Reboot khi `force_reboot or (ansipatch_reboot_check.stdout | from_json).reboot_required`
   (cùng kiểu điều kiện với `patch.yml` policy `if-required`).
5. `helper status --pkg-mgr X --rebooted yes|no --skipped yes|no`:
   `skipped = yes` khi bước 4 bị bỏ qua vì không cần. Marker:
   `{"kind":"reboot","rebooted":false,"skipped":true,"reason":"no reboot required","reboot_required":false,"kernel":...}`
6. `always`: xoá helper dir (giữ).

Extra var mới: `force_reboot` (bool, từ `params.force`). Khi bước 3 lỗi (helper không chạy được) → host
**failed** như mọi task lỗi khác (không reboot "cho chắc"). Riêng host dnf thiếu plugin `needs-restarting`
(gói `dnf-plugins-core` trên EL8/9/10; `dnf-utils`/`yum-utils` chỉ là tên cũ): helper trả
`reboot_required=false` + warning "cannot tell if a reboot is needed (install dnf-plugins-core:
dnf-command(needs-restarting))" → host bị **bỏ qua kèm warning**; UI hiện warning như hiện nay. Ghi rõ ở
FEATURES/OPERATIONS.

> **Bổ sung 30/11 (đo trên lab):** thiếu plugin thì `dnf -q needs-restarting -r` thoát **mã 1** ("No such
> command: needs-restarting…") — trùng mã "cần reboot", nên helper cũ báo **sai** "reboot required". Sửa:
> rc 1 kèm "No such command" (helper chạy dnf với `LC_ALL=C`) → warning + `false`; chỉ rc 1 sạch mới là cần.

### 3.3 Kết quả trên server

- `normalize_result`: thêm `skipped: bool(raw.get("skipped"))`, `reason: _s(raw.get("reason"), 200)`.
- `_apply` (kind reboot): host `changed` khi `rebooted`, **`ok`** khi skipped (không thêm trạng thái host
  mới — tránh đổi filter/thống kê). `result` của host có thêm `skipped`, `reason`.
- `apply_host_facts` vẫn cập nhật `reboot_required`/kernel từ marker (host skipped cũng được làm mới cờ —
  là giá trị kiểm trực tiếp trên host, mới hơn scan).
- Job summary: `summary.skipped = [tên host]` (danh sách, đã sort) và `summary.rebooted = [tên host]`
  để trang job/list hiện "2 rebooted, 1 skipped". Job status: `success` khi không host nào fail (skipped
  không làm partial).
- Log line (`result_summary_line`, kind reboot):
  - rebooted: giữ dạng hiện nay.
  - skipped: `[host] reboot: no reboot required - skipped (force reboot to reboot anyway); running kernel X`.
- `summary.force = true` khi job chạy với force (hiện ở Details).

### 3.4 UI

Mọi chỗ gọi `rebootHosts(list, title)` (dashboard attention row, trang Hosts hàng + bulk, trang host) và
confirm của dialog New job kind reboot dùng **một** dialog chung:

```
Reboot hosts
According to the last scan, 2 of 4 selected hosts need a reboot. Each host is checked
again when the job runs; hosts that do not need a reboot are skipped.
  Will reboot (reboot required):   lab-alma9 [reboot required], lab-alma10 [reboot required]
  Skipped unless forced:           lab-netbox, lab-ansible [this server]
  Unknown (never scanned):         (chỉ hiện khi có host last_scan_at null — kiểm trên host)
[ ] Force reboot – reboot every selected host, even if it does not need one
Serial [1]
[callout this server nếu có]   [callout REBOOT_WARNING]
                                   [Cancel] [Reboot 2 hosts]
```

- Tick *Force* → nhóm "Skipped unless forced" đổi nhãn thành "Will reboot (forced)", nút thành
  "Reboot 4 hosts", callout warn thêm câu "Force reboot also reboots hosts that do not need it."
- 0 host cần (theo scan) và không Force: nút **vẫn bấm được**, nhãn "Reboot if required" + câu
  "According to the last scan none of these hosts needs a reboot. The job re-checks each host; hosts that
  still do not need one are skipped." (không chặn vì DB có thể cũ — xem §3.1). Host "unknown" tính vào
  nhóm này.
- Hàng host/trang host: nút reboot giữ nguyên; tooltip host không cần: "Reboot… (not required – skipped
  unless forced)". Nút trang host: class `warn` chỉ khi cần (giữ).
- Dialog New job kind reboot: `rebootBox` thêm checkbox *Force reboot* (giữ Serial); confirm "Reboot
  hosts?" dùng cùng cấu trúc hai nhóm như trên; `read()` trả `p.force`.
- Schedule: form kind reboot có checkbox *Force reboot*; `SCHEDULE_REBOOT_NOTE` đổi thành "A reboot
  schedule reboots the hosts in the targets that need a reboot at that time (Force reboot: every host) –
  make sure it is a maintenance window." Bảng schedule cột kind: `serial N` + chip "force" khi force.
  Run now confirm: dòng ["Force reboot", "yes - every host" | "no - only hosts that need it"].
- Trang job (kind reboot):
  - Details: ["Force reboot", "yes - every host" | "no - only hosts that need a reboot"], ["Serial", …];
    sau khi xong thêm ["Rebooted", "2 hosts"], ["Skipped", "1 host - no reboot required"].
  - Cột Reboot: skipped → badge xám `skipped` + cell-sub "no reboot required"; rebooted → badge blue
    `rebooted` (giữ); kernel dòng dưới (giữ).
  - Callout đầu trang khi `summary.skipped` không rỗng và job xong: "N host(s) skipped - no reboot
    required. Use Force reboot to reboot them anyway." (info, không warn).
- Job list dòng reboot: cell-sub "2 rebooted, 1 skipped" (chỉ khi job có summary).
- Dashboard tile *Reboot required* → **Reboot…** giữ nguyên (đã lọc host cần; dialog mới hiện tất cả trong
  nhóm "Will reboot").

### 3.5 API / docs

- `docs/API.md`: `JobParams.force` (bool, chỉ reboot), marker reboot thêm `skipped`, `reason`;
  `normalize_result` thêm hai trường; `summary.skipped/rebooted/force`; extra var `force_reboot`.
- `docs/FEATURES.md` §dashboard/hosts/job/schedule: mô tả hành vi mới + lưu ý plugin `needs-restarting`.
- `docs/UI-GUIDE.md`: badge `skipped` xám; dialog reboot hai nhóm.
- `docs/OPERATIONS.md`: "host không reboot dù lịch chạy" → xem cột Reboot "skipped", kiểm plugin `needs-restarting`.
- `CHANGELOG.md` `[2.8.0]`; `app/__init__.py` = `2.8.0`; `docs/history/WORKLOG.md` §49.
- `docs/BACKLOG.md`: không mục mới.

## 4. Tương thích

- Schedule reboot cũ không có `force` → `false` → từ nay chỉ reboot host cần. Đây là **đổi hành vi có chủ
  đích** (ghi CHANGELOG "Changed").
- Job reboot cũ trong DB không có `summary.skipped` → UI coi như rỗng.
- Helper cũ trên host không tồn tại (helper upload mỗi job) → không có vấn đề version.
- Không đổi schema (vẫn `user_version = 7`).

## 5. Test

Unit (pytest):
- `for_kind("reboot")` có `force` (mặc định false; junk patch option vẫn bị bỏ); schedule POST/PUT kind
  reboot nhận `force`.
- `normalize_result` với marker skipped; `_apply` reboot: skipped → host `ok`, `result.skipped`, cờ host
  `reboot_required` cập nhật; rebooted → `changed`; summary `skipped`/`rebooted`/`force`.
- `result_summary_line` kind reboot skipped.
- `test_playbooks.py`: reboot.yml — helper upload **trước** task reboot; task reboot có `when` chứa
  `force_reboot`; `status` nhận `--skipped`.
- `test_docs.py` vẫn pass (link, settings, routes).

Lab (instance tạm `ap28-scratch` như đợt 2.7, không đụng service thật; chỉ các VM test dùng một lần):
- R1: 2 host cần + 1 không cần (tạo "cần" trên Ubuntu bằng `touch /run/reboot-required`; Alma bằng cài
  kernel mới hoặc bỏ qua) → chỉ 2 reboot, host kia `ok` skipped, job `success`, cờ host cập nhật.
- R2: cùng bộ, Force → cả 3 reboot.
- R3: 0 host cần, không force → job success, tất cả skipped, callout.
- R4: schedule once kind reboot không force → như R1; Run now confirm hiện dòng Force.
- R5: host dnf thiếu plugin `needs-restarting` (tạm dời file plugin trên alma, trả lại sau) → skipped + warning.
- R6: cờ DB cũ: host có `/run/reboot-required` nhưng DB nói không (không scan lại) → dialog xếp vào
  "Skipped unless forced", job **vẫn reboot** host đó (kiểm trên host thắng).
- UI (Opus bấm từng nút, 2 theme, 1440/1024/390): dashboard tile Reboot…, attention row icon, Hosts hàng
  + bulk, trang host, New job kind reboot, schedule form + Run now, trang job Details/cột/callout, job list
  sub text; 0 lỗi JS; screenshot vào `docs/screenshots/ui-2.8/`.

Báo cáo: `docs/TEST-<ngày>-v2.8.0.md` (lệnh nguyên văn + kết quả từng ca).
