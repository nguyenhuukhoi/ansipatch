> **Lịch sử:** thiết kế v1 (16/11/2026), đã làm ở 1.0.0 và bị thay thế nhiều lần — hành vi hiện tại: [ARCHITECTURE.md](../ARCHITECTURE.md), [FEATURES.md](../FEATURES.md).

# AnsiPatch — Patch Management Tool trên nền Ansible

> **Lưu ý:** đây là thiết kế v1 ban đầu, giữ làm lịch sử. Thiết kế hiện hành (v2.1, gồm rollback, reboot, groups, job name) xem [ARCHITECTURE.md](../ARCHITECTURE.md) và [DEVELOPER-GUIDE.md](../DEVELOPER-GUIDE.md).

**Ngày thiết kế:** 2026-11-16
**Model thiết kế:** Fable 5 (high) — theo quy tắc workspace.
**Model triển khai:** Opus 5.

## 1. Bài toán

Cần một tool patch management có giao diện web đúng nghĩa (như PatchMon/ManageEngine) nhưng phần thực thi dùng Ansible qua SSH, **không cần agent** trên host. PatchMon đang chạy trong lab chỉ làm visibility (cần agent), phần patch thật phải ghép AWX — quá nặng. Semaphore là UI Ansible chung, không có khái niệm pending updates / compliance / reboot-required.

## 2. Kiến trúc

```
Browser (SPA, no build step)
   │ REST + WebSocket
FastAPI app (uvicorn, 1 process)
   ├─ SQLite (WAL)            ← hosts, scans, updates, jobs, schedules
   ├─ APScheduler             ← scan/patch định kỳ (cron)
   └─ ansible-runner (run_async + event_handler)
         │ SSH
   Managed hosts (Ubuntu/Debian apt, RHEL/Rocky dnf)
```

- **Backend:** Python 3.10+, FastAPI, ansible-runner, APScheduler, SQLite (đủ cho quy mô lab/vài trăm host; không kéo Postgres).
- **Frontend:** 1 file `index.html` + JS thuần (hoặc Alpine.js từ CDN nội bộ — KHÔNG build step, vì môi trường sau proxy FPT). Dark theme, kiểu dashboard patch management.
- **Thực thi:** mỗi job = 1 lần `ansible_runner.run_async()` với `private_data_dir` riêng (`data/jobs/<job_id>/`), event handler bắn từng event vào DB + WebSocket.
- **Job queue:** hàng đợi trong process (asyncio queue), tối đa N job song song (mặc định 2). Job đang chạy có thể **cancel** (runner `.cancel_callback`).

## 3. Chức năng (giao diện patch management)

### 3.1 Dashboard
- Tiles: tổng host, host up-to-date, host có security updates, host cần reboot, host stale (chưa scan > X ngày), job đang chạy/fail gần nhất.
- Bảng "hosts cần chú ý" (nhiều security updates nhất).
- Biểu đồ đơn giản (SVG tự vẽ): phân bố updates theo host, lịch sử job 14 ngày.

### 3.2 Hosts (inventory)
- CRUD host: name, address, ssh_user, ssh_port, group, mô tả. Import từ file inventory INI có sẵn.
- Mỗi host hiển thị: OS, kernel, pkg manager, lần scan cuối, số update thường/security, reboot-required, trạng thái SSH (lần chạm cuối OK/fail).
- Nút per-host: Scan now, Patch now, chi tiết danh sách pending updates (tên gói, bản hiện tại → bản mới, nguồn repo, cờ security).

### 3.3 Jobs
- Hai loại: **scan** và **patch**.
- Patch job options: chọn hosts/groups; mode = `all` | `security-only` | `specific packages`; `autoremove`; reboot policy = `never` | `if-required` | `always`; serial (số host đồng thời, mặc định 1 — patch tuần tự cho an toàn); dry-run (chỉ liệt kê những gì sẽ nâng).
- Trang job detail: trạng thái từng host (pending/running/ok/changed/failed), live log stream (WebSocket, đổ event ansible ra console view), recap cuối, danh sách gói đã nâng cấp từng host (parse kết quả module).
- Lịch sử job giữ trong DB, xem lại log đầy đủ.

### 3.4 Schedules
- Cron expression + loại job (scan/patch) + tham số như trên + enable/disable. Hiển thị lần chạy kế tiếp. Mặc định tạo sẵn 1 schedule scan hằng ngày.

### 3.5 Settings / Auth
- Đăng nhập 1 user admin (username/password hash trong DB, session cookie). Đủ cho lab; không làm RBAC.
- Settings: đường dẫn SSH key, max concurrent jobs, ngày coi là stale.

## 4. Playbooks (đặt trong `ansible/`)

### `scan.yml`
- Gather facts tối thiểu (os_family, distribution, kernel).
- **apt:** `apt-get update` (có xử lý lock — chờ `apt-daily`, bài học lab), rồi `apt-get -s dist-upgrade` parse danh sách; security = so với `-security` pocket (Ubuntu) / debian-security. Reboot-required = tồn tại `/var/run/reboot-required`.
- **dnf:** `dnf check-update` + `dnf updateinfo list security` ; reboot = `dnf needs-restarting -r`.
- Kết quả trả về stdout dạng JSON 1 dòng có marker (vd `ANSIPATCH_RESULT {...}`) để backend parse từ runner events — tránh phụ thuộc format task.

### `patch.yml`
- Input qua extra-vars: `patch_mode`, `packages`, `reboot_policy`, `autoremove`, `dry_run`.
- apt: `apt` module (upgrade dist / chỉ security qua `unattended-upgrade --dry-run`-style hoặc apt-get với pocket security) ; dnf: `dnf` module (`security: true` khi security-only).
- Reboot bằng module `reboot` theo policy; sau reboot verify SSH lại.
- Cuối play chạy lại bước detect reboot-required + danh sách gói đã thay đổi, in marker JSON như scan để backend cập nhật DB ngay (không cần scan lại).

## 5. Data model (SQLite)

- `hosts(id, name UNIQUE, address, ssh_user, ssh_port, groups, os, kernel, pkg_mgr, last_scan_at, last_seen_ok, reboot_required, notes)`
- `pending_updates(id, host_id FK, name, current_version, new_version, repo, is_security)` — thay toàn bộ sau mỗi scan.
- `jobs(id, kind scan|patch, params_json, status queued|running|success|partial|failed|canceled, created_at, started_at, finished_at, summary_json)`
- `job_hosts(job_id, host_id, status, changed_pkgs_json, error)`
- `job_events(id, job_id, ts, host, event_type, stdout)` — phục vụ xem lại log.
- `schedules(id, name, cron, kind, params_json, enabled, last_run_at)`
- `settings(key, value)` ; `users(id, username, password_hash)`

## 6. API chính

```
POST /api/login                         GET  /api/dashboard
GET/POST/PUT/DELETE /api/hosts[/id]     POST /api/hosts/import  (INI)
GET  /api/hosts/{id}/updates
POST /api/jobs            (kind, params) → chạy scan/patch
GET  /api/jobs[/id]       POST /api/jobs/{id}/cancel
WS   /ws/jobs/{id}        (live events)
GET/POST/PUT/DELETE /api/schedules[/id]
GET/PUT /api/settings
```

## 7. Quyết định & lý do

| Quyết định | Lý do |
|---|---|
| Tự build thay vì AWX/Semaphore | AWX cần K8s; Semaphore không có UI patch-centric; nhu cầu lab cần nhẹ, chạy 1 node |
| ansible-runner thay vì subprocess ansible-playbook | Event stream có cấu trúc (per-task, per-host), cancel được, chính là lớp AWX dùng |
| SQLite + 1 process | Quy mô lab; tránh vận hành thêm DB; WAL đủ cho writer đơn |
| No build-step frontend | Môi trường sau proxy FPT, tránh npm; 1 file HTML dễ sửa |
| Marker JSON trong playbook output | Parse ổn định, không phụ thuộc cấu trúc event của từng module |
| Patch mặc định serial=1, dry-run có sẵn | An toàn vận hành — đúng thói quen đã thống nhất (verify trước khi làm thật) |

## 8. Ngoài phạm vi v1
RBAC nhiều user, Windows hosts, CVE mapping, notification (Telegram/mail), HA. Để v2 nếu cần.

## 9. Cấu trúc thư mục

```
ansipatch/
├── docs/DESIGN.md, WORKLOG.md
├── ansible/scan.yml, patch.yml
├── app/
│   ├── main.py            # FastAPI app + static
│   ├── db.py              # schema + helpers (sqlite3, không ORM)
│   ├── models.py          # pydantic schemas
│   ├── runner.py          # wrap ansible-runner, queue, cancel, event→DB/WS
│   ├── scheduler.py       # APScheduler
│   ├── auth.py            # login/session
│   └── routes/ (hosts, jobs, schedules, dashboard, settings)
├── static/index.html (+ app.js, style.css)
├── requirements.txt
├── run.sh                 # uvicorn
└── README.md              # cài đặt + hướng dẫn dùng
```
