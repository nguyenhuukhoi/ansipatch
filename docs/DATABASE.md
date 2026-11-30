# AnsiPatch — Tài liệu tham chiếu Database

Tài liệu này mô tả **toàn bộ** cơ sở dữ liệu SQLite của AnsiPatch ở bản hiện tại (schema **v7**):
từng bảng, từng cột, ai ghi, ai đọc, hình dạng chính xác của mọi cột JSON, các máy trạng thái,
lịch sử migration và cách thêm migration mới, dọn dẹp dữ liệu, backup/restore và các câu SQL hay
dùng khi vận hành.

Nguồn sự thật là code: `app/db.py` (DDL `SCHEMA`, `JOBS_DDL`, `JOB_HOSTS_DDL`, `SCHEDULES_DDL`,
`HOST_GROUPS_DDL`, `SETTING_DEFAULTS`, `_migrate`, `_migrate_v7`, mọi method của class `DB`) cùng các
nơi ghi/đọc cột (`app/runner.py`, `app/checkpoints.py`, `app/rollback.py`, `app/scheduler.py`,
`app/auth.py`, `app/routes/*.py`). Khi code và tài liệu lệch nhau, code đúng — hãy sửa tài liệu.
Ký hiệu `file:hàm` chỉ chỗ trong code chứng minh cho câu viết.

Tài liệu liên quan: [ARCHITECTURE.md](ARCHITECTURE.md) (bức tranh chung),
[API.md](API.md) (HTTP/WebSocket + marker), [DEVELOPER-GUIDE.md](DEVELOPER-GUIDE.md) (cookbook),
[ROLLBACK-SNAPSHOT-HINTS-DESIGN.md](history/ROLLBACK-SNAPSHOT-HINTS-DESIGN.md) (vì sao có `snapshot_hints`).

---

## 1. Tổng quan

### 1.1 File và vị trí

| Thứ | Giá trị | Nguồn |
|---|---|---|
| Thư mục dữ liệu | biến môi trường `ANSIPATCH_DATA_DIR`, mặc định `<repo>/data` | `app/main.py:default_data_dir`, `app/idle.py:default_data_dir` |
| File DB | `<data_dir>/ansipatch.db` (+ `ansipatch.db-wal`, `ansipatch.db-shm` khi đang mở) | `app/main.py:open_db` |
| Tạo/nâng schema | mỗi lần process khởi động: `DB(path)` rồi `db.init_schema()` | `app/main.py:open_db` |
| Thư mục đi kèm | `<data_dir>/jobs/<job_id>/…` (thư mục chạy ansible-runner), `<data_dir>/checkpoints/<job_id>/<host>/etc.tar.gz` (archive `/etc`), `<data_dir>/checkpoints/<job_id>/<host>/checkpoint.json` (bản sao marker checkpoint do `patch.yml` fetch trước khi đổi gói; xoá khi checkpoint đã vào DB, còn lại = checkpoint chưa lưu được — ARCHITECTURE.md §5.4) | `app/runner.py:_prepare`, `app/checkpoints.py:archive_relpath`, `fetched_checkpoint_path` |
| Mật khẩu lần đầu | `<data_dir>/initial-password.txt` (0600) — lần chạy đầu / `reset-password`; xoá khi admin đổi mật khẩu bắt buộc (2.7, F-31). Không nằm trong DB | `app/auth.py:ensure_admin`, `reset_admin_password`, `remove_initial_password` |

`python -m app.idle` mở **cùng file** ở chế độ chỉ đọc (`?mode=ro`) bằng một kết nối `sqlite3` riêng
để biết có job `queued`/`running` hay không (`app/idle.py:active_jobs`) — đây là nơi duy nhất ngoài
`app/db.py` có câu SQL (chỉ `SELECT`).

### 1.2 Kết nối, PRAGMA, khoá

`DB.__init__` (`app/db.py`) mở **một** kết nối duy nhất cho cả process:

```python
sqlite3.connect(path, check_same_thread=False, isolation_level=None)  # autocommit
row_factory = sqlite3.Row
PRAGMA journal_mode=WAL      # đọc không chặn ghi; file -wal/-shm cạnh DB
PRAGMA synchronous=NORMAL    # an toàn với WAL, nhanh hơn FULL
PRAGMA foreign_keys=ON       # FK + ON DELETE được thực thi (SQLite mặc định TẮT)
PRAGMA busy_timeout=5000     # chờ tối đa 5 s nếu kết nối khác (app.idle, sqlite3 CLI) giữ khoá
```

Kết nối được dùng chung bởi threadpool của FastAPI, vòng asyncio và các thread sự kiện của
ansible-runner. Mọi truy cập đi qua `threading.RLock` (`self._lock`): SQLite chỉ có một writer,
mọi câu lệnh đều ngắn, nên tuần tự hoá là cách đơn giản và an toàn nhất (không bao giờ gặp
"database is locked" trong process). `RLock` (re-entrant) cho phép một method đang giữ khoá gọi method
khác của `DB` (ví dụ `_backfill_snapshot_hints` gọi `upsert_snapshot_hints`).

| Method lõi | Làm gì |
|---|---|
| `all(sql, params)` | `SELECT` → `list[dict]` |
| `one(sql, params)` | `SELECT` → `dict` hoặc `None` |
| `execute(sql, params)` | một câu lệnh, autocommit (vì `isolation_level=None`) → `Cursor` (`rowcount`, `lastrowid`) |
| `tx()` | context manager: giữ khoá, `BEGIN IMMEDIATE` … `COMMIT`; exception bất kỳ (kể cả `BaseException`, kể cả COMMIT lỗi) → `ROLLBACK` nếu còn trong transaction rồi ném lại |
| `close()` | đóng kết nối, **idempotent**; từ 2.7 (F-24) đặt cờ `closed`: mọi `all`/`one`/`execute`/`tx` sau đó ném `db.DBClosed` (thay vì `sqlite3.ProgrammingError`) — thread runner/dọn dẹp còn ghi lúc tắt service bắt nó và ghi một dòng log |

`BEGIN IMMEDIATE` lấy khoá ghi ngay từ đầu transaction (không đợi tới câu ghi đầu tiên) nên không có
deadlock "đọc rồi nâng lên ghi". Quy tắc: câu lệnh đơn → `execute`; nhiều câu phải nguyên tử → `with
self.tx() as c:` và dùng `c.execute(...)` bên trong.

Vòng asyncio **không** gọi DB trực tiếp (2.7, F-23): dispatcher, job, cleanup đều qua
`asyncio.to_thread` (một thread runner giữ khoá lâu — `executemany` lớn — không làm đứng vòng lặp,
WebSocket, cancel). Hằng kind/trạng thái nguồn duy nhất: `JOB_KINDS`, `SCHEDULE_KINDS`,
`FORM_JOB_KINDS`, `JOB_STATUSES` (`models.py` dựng `Literal` từ đây, F-36).

### 1.3 Vì sao không dùng ORM

- Mô hình dữ liệu nhỏ (13 bảng), truy vấn đều viết tay và ngắn; ORM thêm phụ thuộc + tầng trừu
  tượng mà không bớt được dòng nào đáng kể.
- Migration cần thao tác SQLite cấp thấp (rebuild bảng giữ id, `PRAGMA foreign_keys=OFF` trước
  transaction, `PRAGMA user_version`) — viết tay rõ ràng hơn đi qua công cụ migration của ORM.
- Nhiều cột là JSON trong `TEXT` (`*_json`) và có truy vấn `json_extract` (`_FS_LIVE`), `instr`
  (lịch sử gói) — SQL thuần dễ đọc hơn.
- Một kết nối + một khoá là mô hình đồng thời mà code dựa vào; ORM với pool/session sẽ phá giả định đó.

### 1.4 SQL nằm ở đâu

**Mọi** câu SQL của ứng dụng nằm trong `app/db.py` (ngoại lệ chỉ đọc: `app/idle.py`). Module khác
chỉ gọi method của `DB` (`request.app.state.db` trong route, `self.db` trong runner/scheduler). Thêm
truy vấn mới = thêm method vào `DB`, không rải SQL ra route.

### 1.5 Quy ước dữ liệu

| Quy ước | Chi tiết | Nguồn |
|---|---|---|
| Thời điểm | `TEXT` ISO UTC dạng `YYYY-MM-DDTHH:MM:SSZ` (giây, có `Z`) — so sánh chuỗi = so sánh thời gian | `db.utcnow`, `db.iso`, `db.parse_ts` |
| Timestamp snapshot | `YYYYMMDDTHHMMSSZ` (UTC, đồng hồ của host) — `checkpoints.ts_snapshot`, `snapshot_hints.snapshot` | `checkpoints.SNAPSHOT_TS_RE` |
| Boolean | `INTEGER` 0/1; method `_*_out` đổi sang `bool` khi trả API | `_host_out`, `_job_out`, `_schedule_out` |
| JSON | `TEXT` tên `*_json` (hoặc `settings.value`), ghi bằng `json.dumps`, đọc bằng `_loads(value, default)` — JSON hỏng/rỗng → giá trị mặc định, không exception | `db._loads` |
| Group của host | `hosts.groups` là CSV đã sắp xếp, không trùng, chữ thường (`"db,lab,web"`); không có bảng nối | `db.join_groups`, `db.split_groups`, `models.clean_groups` |
| Đổi tên khi trả API | `params_json`→`params`, `summary_json`→`summary`, `changed_pkgs_json`→`changed_pkgs`, `result_json`→`result`, `recap_json`→`recap`, `plan_json`→`plan`, `kernels_json`→`kernels`, `install_times_json`→`install_times`, `auto_pkgs_json`→`auto_pkgs`, `fs_snapshot_json`→`fs_snapshot` (+ `has_etc_archive`) | `_job_out`, `_job_host_out`, `_checkpoint_out`, `_schedule_out` |

---

## 2. Sơ đồ quan hệ (ER)

```mermaid
erDiagram
    hosts ||--o{ pending_updates : "host_id (CASCADE)"
    hosts ||--o{ installed_packages : "host_id (CASCADE)"
    hosts |o--o{ job_hosts : "host_id (SET NULL)"
    hosts |o--o{ checkpoints : "host_id (SET NULL)"
    jobs ||--o{ job_hosts : "job_id (CASCADE)"
    jobs ||--o{ job_events : "job_id (CASCADE)"
    jobs ||--o{ checkpoints : "job_id (CASCADE)"
    jobs |o--o{ jobs : "source_job_id (SET NULL)"
    jobs |o--o{ schedules : "source_job_id (SET NULL)"
    users ||--o{ sessions : "user_id (CASCADE)"
    host_groups }o..o{ hosts : "name trong hosts.groups (CSV, khong FK)"
    schedules }o..o| jobs : "last_job_id (khong FK)"

    hosts {
        INTEGER id PK
        TEXT name UK
        TEXT address
        TEXT groups "CSV"
    }
    pending_updates {
        INTEGER id PK
        INTEGER host_id FK
        TEXT name
        TEXT base_name
    }
    installed_packages {
        INTEGER id PK
        INTEGER host_id FK
        TEXT name
        TEXT arch
    }
    jobs {
        INTEGER id PK
        TEXT kind
        TEXT status
        INTEGER source_job_id FK
    }
    job_hosts {
        INTEGER id PK
        INTEGER job_id FK
        INTEGER host_id FK
        TEXT host_name
    }
    job_events {
        INTEGER id PK
        INTEGER job_id FK
    }
    checkpoints {
        INTEGER id PK
        INTEGER job_id FK
        INTEGER host_id FK
        TEXT host_name
    }
    schedules {
        INTEGER id PK
        INTEGER source_job_id FK
        INTEGER last_job_id
    }
    users {
        INTEGER id PK
        TEXT username UK
    }
    sessions {
        TEXT token_hash PK
        INTEGER user_id FK
    }
    host_groups {
        INTEGER id PK
        TEXT name UK "COLLATE NOCASE"
    }
    snapshot_hints {
        INTEGER id PK
        TEXT name
        TEXT version
        TEXT codename
        TEXT arch
    }
    settings {
        TEXT key PK
        TEXT value
    }
```

Quan hệ dạng chữ (FK chỉ có tác dụng vì `PRAGMA foreign_keys=ON`):

| Con | Cột | Cha | ON DELETE | Hệ quả khi xoá cha |
|---|---|---|---|---|
| `pending_updates` | `host_id` | `hosts.id` | CASCADE | xoá host → mất danh sách update |
| `installed_packages` | `host_id` | `hosts.id` | CASCADE | xoá host → mất inventory gói |
| `job_hosts` | `host_id` | `hosts.id` | SET NULL (từ v5) | lịch sử job giữ lại, `host_name` vẫn hiển thị |
| `checkpoints` | `host_id` | `hosts.id` | SET NULL | checkpoint giữ lại; job `/etc` của nó trả 404 "host was deleted" |
| `job_hosts` | `job_id` | `jobs.id` | CASCADE | |
| `job_events` | `job_id` | `jobs.id` | CASCADE | |
| `checkpoints` | `job_id` | `jobs.id` | CASCADE | purge job → checkpoint của nó đi theo (archive trên đĩa do housekeeping xoá) |
| `jobs` | `source_job_id` | `jobs.id` | SET NULL | rollback/`/etc` job mất link tới patch job gốc |
| `schedules` | `source_job_id` | `jobs.id` | SET NULL (v7) | schedule rollback còn đó nhưng khi chạy báo "the patch job to roll back no longer exists" (`scheduler.fire`) |
| `sessions` | `user_id` | `users.id` | CASCADE | |

Liên kết **không** có FK: `schedules.last_job_id` (có thể trỏ vào job đã purge), tên group trong
`hosts.groups` và trong `schedules.params_json.groups` (giữ đồng bộ bằng code: `rename_group`,
`delete_group`, `_merge_case_groups`), `checkpoints.host_name`/`job_hosts.host_name` (chỉ để hiển thị),
`jobs.params_json.checkpoint_id` (job `/etc`).

---

## 3. Từng bảng

Cột "Ghi" / "Đọc" liệt kê method của `DB` và nơi gọi chính. "API" = trả ra qua HTTP (xem API.md).

### 3.1 `hosts` — inventory máy được quản lý

Một dòng cho mỗi host. Tên host là tên inventory Ansible của mọi job.

| Cột | Kiểu | NULL / mặc định | Ý nghĩa | Ghi | Đọc |
|---|---|---|---|---|---|
| `id` | INTEGER PK | rowid | | | mọi nơi |
| `name` | TEXT | NOT NULL, **UNIQUE** (phân biệt hoa thường) | tên hiển thị + tên inventory; regex `models.HOST_NAME_RE` (1–63 ký tự `A-Za-z0-9._-`) | `create_host`, `update_host` (POST/PUT `/api/hosts`, `/api/hosts/import`) | `build_inventory`, `create_job` (copy vào `job_hosts.host_name`), `prepare_job_hosts` |
| `address` | TEXT | NOT NULL | hostname/IP để SSH (`models.ADDRESS_RE`) | như trên | `build_inventory` → `ansible_host` |
| `ssh_user` | TEXT | NOT NULL | user SSH; rỗng trong request → setting `default_ssh_user` (`routes/hosts.py:_host_payload`) | như trên | `build_inventory` → `ansible_user`, `ansible_become = (ssh_user != "root")` |
| `ssh_port` | INTEGER | NOT NULL, 22 | 1–65535 | như trên | `build_inventory` → `ansible_port` |
| `groups` | TEXT | NOT NULL, `''` | CSV group (chữ thường, sắp xếp) | `create_host`, `update_host`, `bulk_update_groups`, `rename_group`, `delete_group`, `_merge_case_groups` (v7) | `resolve_targets` (chọn host theo group), `list_groups` (đếm), `jobnames.targets_label`, API |
| `os` | TEXT | NULL | `PRETTY_NAME` của `/etc/os-release` | `apply_host_result`, `apply_host_facts` (`COALESCE`: báo cáo không có thì giữ giá trị cũ) | API, `rollback._host_entry` (fallback khi checkpoint không có) |
| `kernel` | TEXT | NULL | `platform.release()` của host | như trên | API |
| `pkg_mgr` | TEXT | NULL | `apt` / `dnf` (từ `ansible_facts.pkg_mgr`) | như trên | API, `rollback._host_entry` |
| `last_scan_at` | TEXT | NULL | lần cuối danh sách `pending_updates` được làm mới — bởi **scan, patch hoặc rollback** (không phải reboot) | `apply_host_result` | `routes/hosts.py:annotate` (`stale`, `up_to_date`) |
| `last_seen_ok` | TEXT | NULL | lần cuối kết nối thành công | `apply_host_result`, `apply_host_facts`, `touch_host_contact(ok=True)` | API (UI) |
| `last_contact_at` | TEXT | NULL | lần cuối thử kết nối (thành công hay không) | như trên + `touch_host_contact(ok=False)` | API (UI) |
| `last_contact_ok` | INTEGER | NULL | 1 = lần thử cuối OK, 0 = unreachable, NULL = chưa từng liên lạc | như trên | `annotate` (`unreachable = last_contact_ok is False`) |
| `last_error` | TEXT | NULL | `"UNREACHABLE: …"` (≤ 2000 ký tự) của lần unreachable cuối; xoá về NULL khi kết nối OK | `touch_host_contact` | API (UI) |
| `reboot_required` | INTEGER | NOT NULL, 0 | host báo cần reboot | `apply_host_result`, `apply_host_facts` | API, dashboard |
| `notes` | TEXT | NOT NULL, `''` | ghi chú tự do ≤ 2000 | `create_host`, `update_host` (import với `update_existing` giữ notes cũ) | API |
| `last_pkg_sync_at` | TEXT | NULL (v4) | lần cuối inventory `installed_packages` được thay; **NULL = chưa có inventory** (khác "không cài gì") | `replace_installed_packages` | `hosts_without_inventory` (`hosts_no_data` trong API gói), API |

"Liên lạc OK" được ghi ngay sự kiện `runner_on_ok`/`runner_on_failed` đầu tiên của host trong một job
(`runner.JobContext._contact_ok`) — một task *fail* vẫn chứng minh SSH được. `runner_on_unreachable`
gọi `touch_host_contact(ok=False)`.

Ràng buộc: `UNIQUE(name)` (autoindex). Không có index phụ.

Truy vấn tổng hợp `DB._HOSTS_SQL` thêm `updates_total` và `updates_security` (đếm từ
`pending_updates`); `annotate` thêm `stale`, `unreachable`, `up_to_date` (không lưu trong DB).

### 3.2 `pending_updates` — update đang chờ trên từng host

Thay **nguyên khối** cho một host mỗi khi có báo cáo scan/patch/rollback (`apply_host_result`:
`DELETE … WHERE host_id = ?` rồi `INSERT` lại, trong một transaction cùng với cập nhật `hosts`).

| Cột | Kiểu | NULL / mặc định | Ý nghĩa |
|---|---|---|---|
| `id` | INTEGER PK | | |
| `host_id` | INTEGER | NOT NULL, FK → `hosts` CASCADE | |
| `name` | TEXT | NOT NULL | tên như package manager báo: apt `libc6` hoặc `libfoo:i386`; dnf `openssl-libs.x86_64` (≤ 200 ký tự, `runner.normalize_result`) |
| `current_version` | TEXT | NULL | apt: bản đang cài (trong `[...]` của `apt-get -s`); dnf: các bản đang cài nối `", "` |
| `new_version` | TEXT | NULL | bản ứng viên |
| `repo` | TEXT | NULL | apt: các origin nối `", "` (vd `Ubuntu:24.04/noble-updates, Ubuntu:24.04/noble-security`); dnf: repo id |
| `is_security` | INTEGER | NOT NULL, 0 | apt: một origin chứa `security`; dnf: có trong `dnf updateinfo list --security` |
| `base_name` | TEXT | NULL (v4) | tên bỏ `:arch` / `.arch` (`packages.base_package_name`) — khoá nối với `installed_packages.name` |

Index: `ix_pending_host(host_id)`, `ix_pending_base(base_name)` (tạo trong `_migrate`, không trong
`SCHEMA`, vì DB cũ chưa có cột lúc `SCHEMA` chạy).

Đọc: `list_updates` (GET `/api/hosts/{id}/updates`), `_HOSTS_SQL`, `search_packages`,
`package_version_counts`, `package_rows`, `host_packages`, `host_package_state`.

### 3.3 `installed_packages` — inventory gói đã cài (v4)

Thay nguyên khối cho một host khi runner nhận file dump `<data>/jobs/<job>/packages/<host>.tsv`
(scan, patch, rollback — kể cả rollback `fs`) — `runner.JobContext._packages` →
`replace_installed_packages` (cũng set `hosts.last_pkg_sync_at`). File dump rỗng/không hợp lệ **không**
xoá inventory cũ.

| Cột | Kiểu | NULL / mặc định | Ý nghĩa |
|---|---|---|---|
| `id` | INTEGER PK | | |
| `host_id` | INTEGER | NOT NULL, FK → `hosts` CASCADE | |
| `name` | TEXT | NOT NULL | **tên gốc** (apt bỏ `:arch`, dnf tên rpm không `.arch`); bản multi-arch là dòng riêng |
| `version` | TEXT | NOT NULL | phiên bản; gói rpm install-only (kernel) có nhiều bản → `"v1, v2"` sắp theo thứ tự phiên bản (`packages.parse_package_dump`) |
| `arch` | TEXT | NOT NULL, `''` | `amd64`, `i386`, `x86_64`, `noarch`… |

Ràng buộc/index: `UNIQUE(host_id, name, arch)`, `ix_installed_name(name)`, `ix_installed_host(host_id)`.
Đọc: `search_packages`, `package_version_counts`, `package_rows`, `host_packages`, `host_package_state`.

### 3.4 `jobs` — một lần chạy playbook

| Cột | Kiểu | NULL / mặc định | Ý nghĩa | Ghi | Đọc |
|---|---|---|---|---|---|
| `id` | INTEGER PK | | số job, cũng là `ansipatch_job_id` trên host (thư mục helper `/var/lib/ansipatch/jobs/<id>`) | `create_job` | mọi nơi |
| `kind` | TEXT | NOT NULL | `scan`, `patch`, `rollback`, `reboot`, `etc-diff`, `etc-restore`. **Không có CHECK** từ v7: kind hợp lệ do code quyết (`models.JobIn.kind`, các endpoint riêng, `runner.PLAYBOOKS`) | `create_job` | runner, API |
| `params_json` | TEXT | NOT NULL, `'{}'` | tham số job — §3.4.1 | `create_job` | runner (`build_extravars`, `JobContext`), `jobnames`, API (`params`) |
| `status` | TEXT | NOT NULL, `'queued'` | §4.1 | `create_job`, `mark_job_running`, `finish_job`, `cancel_queued_job`, `recover_jobs` | dispatcher, API, dashboard |
| `trigger` | TEXT | NOT NULL, `'manual'` | `manual`, `schedule:<tên schedule>` (`scheduler.fire`) hoặc `auto:rescan` (job quét lại do `runner._queue_rescan` xếp sau job patch/rollback bị cắt ngang) | `create_job` | `jobnames.auto_job_name`, API |
| `created_at` | TEXT | NOT NULL | lúc xếp hàng | `create_job` | `ix_jobs_created`, `jobs_since` (dashboard) |
| `started_at` | TEXT | NULL | lúc `queued → running` | `mark_job_running` | API |
| `finished_at` | TEXT | NULL | lúc kết thúc (kể cả cancel khi còn queued, interrupted) | `finish_job`, `cancel_queued_job`, `recover_jobs` | `purge_jobs` (chỉ purge job có `finished_at`) |
| `summary_json` | TEXT | NOT NULL, `'{}'` | tóm tắt kết quả — §3.4.2 | `finish_job`, `cancel_queued_job`, `recover_jobs` | API (`summary`), WebSocket |
| `source_job_id` | INTEGER | NULL, FK → `jobs` SET NULL (v2) | rollback: patch job được hoàn tác; `etc-diff`/`etc-restore`: patch job đã tạo checkpoint | `create_job` | `list_rollbacks`, `build_extravars` (`fs_source_job_id`), `JobContext` (hints, `_fs_used`), API (`source_job`) |
| `name` | TEXT | NOT NULL, `''` (v3) | tên hiển thị ≤ 100 ký tự; rỗng → tự sinh (`jobnames.auto_job_name`) | `create_job`, `_backfill_job_names` (v3) | `list_jobs` (tìm `q`), API |
| `cleanup_pending` | INTEGER | NOT NULL, 0 (v6) | 1 = thư mục helper `/var/lib/ansipatch/jobs/<id>[-apt]` (trước 2.7: `/var/tmp/ansipatch-<id>[-apt]`) có thể còn trên host — §4.3 | `mark_job_running`, `set_cleanup_pending` (`runner._finalize`, `_cleanup_done`, `_hosts_to_clean`, `_give_up_cleanup`) | `recover_jobs` (dọn sau restart), `purge_jobs` (không xoá), API |

Index: `ix_jobs_created(created_at)`, `ix_jobs_source(source_job_id)`.

Cột tính thêm khi đọc (`DB._JOBS_SQL`): `host_count` (số dòng `job_hosts`), `failed_count` (số dòng
`job_hosts.status = 'failed'`).

#### 3.4.1 `jobs.params_json` theo kind

| kind | Người tạo | Hình dạng |
|---|---|---|
| `scan` | POST `/api/jobs` → `models.JobParams.for_kind("scan")` | `{"hosts": [int], "groups": [str], "all_hosts": bool}` |
| `scan` (xoá snapshot fs) | POST `/api/hosts/{id}/fs-snapshot/remove` (`routes/hosts.py:remove_fs_snapshot`) | `{"hosts": [host_id], "groups": [], "all_hosts": false, "fs_snapshot_remove": <job_id của snapshot>}` |
| `patch` | POST `/api/jobs` → `for_kind("patch")` (toàn bộ `JobParams`; `packages` bị làm rỗng nếu `mode != "packages"`) | `{"hosts", "groups", "all_hosts", "mode": "all"\|"security"\|"packages", "packages": [str], "autoremove": bool, "reboot": "never"\|"if-required"\|"always", "serial": 1..100, "dry_run": bool}` |
| `reboot` | POST `/api/jobs` → `for_kind("reboot")` | `{"hosts", "groups", "all_hosts", "serial": int, "force": bool}` (job/schedule cũ không có `force` = `false`: chỉ reboot host cần) |
| `rollback` | `runner.submit_rollback` (API hoặc schedule) | `{"source_job_id": int, "hosts": [int], "dry_run": bool, "restart_services": bool, "reboot": str, "serial": int}` + `"method": "fs"` chỉ khi rollback bằng snapshot filesystem (không có khoá = `packages`) + `"allow_drift": true` chỉ khi API yêu cầu (2.7, F-22; không có khoá = từ chối host "drifted") |
| `etc-diff` | POST `/api/checkpoints/{id}/etc-diff` | `{"checkpoint_id": int, "hosts": [host_id]}` |
| `etc-restore` | POST `/api/checkpoints/{id}/etc-restore` | `{"checkpoint_id": int, "hosts": [host_id], "files": ["etc/…"]}` |

Job do schedule tạo (scan/patch/reboot) lấy nguyên `schedules.params_json` (§3.9.1); vì vậy schedule
mặc định tạo job với `{"all_hosts": true}` (thiếu `hosts`/`groups` — code luôn đọc bằng `.get`).

Ví dụ patch:

```json
{"hosts": [3], "groups": ["web"], "all_hosts": false, "mode": "packages", "packages": ["openssl", "curl"],
 "autoremove": false, "reboot": "if-required", "serial": 2, "dry_run": true}
```

#### 3.4.2 `jobs.summary_json`

Ghi bởi `runner._finalize` cho mọi job đã được dispatcher bốc lên chạy:

| Khoá | Kiểu | Khi nào | Ý nghĩa |
|---|---|---|---|
| `runner_status` | str | luôn | `successful`, `failed`, `timeout`, `canceled` (từ ansible-runner) hoặc `error` (không chạy được / lỗi nội bộ) |
| `rc` | int \| null | khi ansible-playbook đã chạy | exit code; `null` = bị signal giết |
| `error` | str | khi có | lý do: lỗi trước khi chạy (`"none of the job's hosts exist"`, `"cannot build the restore archive: …"`, `"could not start ansible-runner: …"`, `"internal error: …"`), bị dừng (`"interrupted: AnsiPatch was stopped while the job ran"`, `"interrupted: ansible-playbook was killed by a signal before it finished"`), hoặc `"ansible-playbook exited with rc=N (status)"` khi job không `success`/`canceled` |
| `hosts` | object | luôn | `{status: số host}` đếm trên `job_hosts.status`, vd `{"ok": 3, "failed": 1}` |
| `changed_packages` | int | luôn | tổng số phần tử `changed_pkgs` của các host `changed` |
| `warnings` | [str] | khi có (2.7, F-05) | vd `"checkpoint of <host> not stored: …"` |
| `rescan_hosts`, `rescan_job_id` | [int], int | 2.7 (F-14) | host đang chạy khi job patch/rollback bị cắt ngang; job scan tự xếp sau đó |
| `rebooted`, `skipped`, `unknown`, `force` | [str], [str], [str], bool | job `reboot` | tên host đã reboot / mọi host bị bỏ qua / host bị bỏ qua vì không kiểm được (`reason` "cannot tell if a reboot is needed", cũng có trong `skipped`; từ đợt 2 của 2.8) (sắp xếp), job có Force reboot không |
| `cleanup` | object | 2.7 (F-25): sau mỗi lượt `cleanup.yml` | `{"done": [host], "failed": {host: lý do ≤ 1000}, "attempts": n, "gave_up"?: true}` — `done` cộng dồn qua các lượt; `failed` khác rỗng ⇒ `cleanup_pending` vẫn 1; `gave_up` sau lượt thứ 3 (`runner.MAX_CLEANUP_ATTEMPTS`) |

Ngoài `_finalize`, hai nơi ghi summary tối giản: `cancel_queued_job` → `{"error": "canceled before
start"}`; `recover_jobs` (khởi động lại khi job đang `running`) → `{"error": "interrupted: AnsiPatch was
restarted while the job ran"}`.

```json
{"runner_status": "failed", "rc": 2, "hosts": {"changed": 2, "failed": 1}, "changed_packages": 37,
 "error": "ansible-playbook exited with rc=2 (failed)"}
```

### 3.5 `job_hosts` — kết quả từng host trong một job

Tạo cùng lúc với job (`create_job`: một dòng cho mỗi host đích, `status = 'pending'`, `plan_json` =
kế hoạch rollback của host hoặc `[]`).

| Cột | Kiểu | NULL / mặc định | Ý nghĩa | Ghi | Đọc |
|---|---|---|---|---|---|
| `id` | INTEGER PK | | | | |
| `job_id` | INTEGER | NOT NULL, FK → `jobs` CASCADE | | `create_job` | |
| `host_id` | INTEGER | NULL, FK → `hosts` SET NULL (v5) | host lúc tạo job; NULL = host đã bị xoá | `create_job` | `prepare_job_hosts`, `job_inventory_hosts`, `host_active_jobs`, `host_jobs_after`, `list_jobs(host_id=)` |
| `host_name` | TEXT | NOT NULL | tên inventory; **cập nhật thành tên hiện tại** khi job bắt đầu nếu host bị đổi tên lúc job còn queued | `create_job`, `prepare_job_hosts` | runner (khoá cập nhật `update_job_host(job_id, host_name, …)`), API |
| `status` | TEXT | NOT NULL, `'pending'` | §4.2 | `update_job_host` (runner), `prepare_job_hosts`, `cancel_queued_job`, `recover_jobs` | `derive_job_status`, API |
| `changed_pkgs_json` | TEXT | NOT NULL, `'[]'` | §3.5.1 | `update_job_host(changed_pkgs=…)` (`JobContext._apply`) | rollback preview (`classify`), lịch sử gói, `_backfill_snapshot_hints` |
| `result_json` | TEXT | NOT NULL, `'{}'` | §3.5.2 | `update_job_host(result=…)` (`_apply`, `_etc`) | API, `GET /jobs/{id}/etc-diff/{path}` |
| `recap_json` | TEXT | NOT NULL, `'{}'` | §3.5.3 | `update_job_host(recap=…)` (`_finalize`) | API |
| `error` | TEXT | NULL | lỗi của host: `"<task>: <thông điệp>"` (≤ ~3000), `"UNREACHABLE: …"`, `"host was deleted"`, `"job canceled"`, `"job timed out (see Settings > job timeout)"`, `"interrupted by server restart"`… — `NULL` khi host kết thúc OK | như `status` | API |
| `plan_json` | TEXT | NOT NULL, `'[]'` (v2) | chỉ rollback: kế hoạch đã duyệt — §3.5.4 | `create_job(plans=…)` | `_execute` (→ `rollback_plan`), `JobContext._verified_hints`, `_backfill_snapshot_hints`, API (`plan`) |

Ràng buộc/index: `UNIQUE(job_id, host_name)`, `ix_job_hosts_host(host_id)`. `prepare_job_hosts` đổi
tên theo hai bước (tên tạm `"\x00renaming-<id>"`) để hai host đổi tên chéo không vi phạm UNIQUE.

#### 3.5.1 `changed_pkgs_json`

Danh sách `[{"name": str, "from": str|null, "to": str|null}]` từ marker (`runner.normalize_result`,
mỗi chuỗi ≤ 300, `name` ≤ 200):

- patch/rollback thật: so sánh trước/sau (`helper.diff_installed`): `from = null` → gói mới cài,
  `to = null` → gói bị gỡ; nhiều bản nối `", "`.
- dry run patch: các gói sẽ nâng (`from` = bản hiện tại, `to` = bản mới); dry run rollback: các gói sẽ
  cài lại (`to` = bản cũ).
- rollback `fs`: so sánh danh sách gói trước khi merge với sau khi reboot (rỗng khi dry run).
- scan/reboot/etc: `[]`.

Host `failed` vẫn có thể có `changed_pkgs` (báo cáo từ nhánh rescue của playbook) — từ 2.7 luôn là thay
đổi **thật** (`report --failed yes` so trước/sau, kể cả dry run; runner lưu `[]` cho dry run thất bại
của helper cũ). Trước 2.7, rollback dry run thất bại lưu cả kế hoạch ở đây.

```json
[{"name": "openssl", "from": "3.0.13-0ubuntu3.4", "to": "3.0.13-0ubuntu3.5"},
 {"name": "linux-image-6.8.0-90-generic", "from": null, "to": "6.8.0-90.91"}]
```

#### 3.5.2 `result_json` theo kind

**scan / patch / rollback (packages và fs) / reboot** — `JobContext._apply` ghi object `info`:

| Khoá | Kiểu | Có ở | Ý nghĩa |
|---|---|---|---|
| `os`, `kernel`, `pkg_mgr` | str\|null | mọi kind | từ marker |
| `reboot_required` | bool | mọi kind | |
| `rebooted` | bool | mọi kind | host đã reboot trong job |
| `dry_run` | bool | mọi kind | |
| `warnings` | [str] | mọi kind | ≤ 50 cảnh báo, mỗi cái ≤ 1000 |
| `removals` | [str] | mọi kind | apt: gói một full-upgrade sẽ gỡ (≤ 500) |
| `updates_total`, `updates_security` | int | không có ở reboot | số update còn chờ sau job |
| `method`, `fs_merged` | `"fs"`, bool | chỉ rollback `fs` thành công | |
| `snapshots_used` | {gói: snapshot ID} | rollback (2.7) | apt: snapshot thật sự phục vụ từng bản (sau khi dò), `{}` với dnf |
| `fs_removed` | [job id] | scan (2.7) | snapshot filesystem (theo job tạo) mà bước prune vừa xoá |
| `fs_verified` | object | rollback `fs` (2.7, UM-8) | `{"snapshot": "vg0/ansipatch-42" \| ".ansipatch/snap-42 of @", "type", "would_merge": bool (dry run kiểm xong), "merged": bool, "rebooted": bool}` |
| `skipped`, `reason` | bool, str\|null | reboot | host bị bỏ qua: `"no reboot required"` (kiểm xong, không cần) hoặc `"cannot tell if a reboot is needed"` (không kiểm được, kèm warning); trạng thái host `ok` |

```json
{"os": "Ubuntu 24.04.3 LTS", "kernel": "6.8.0-88-generic", "pkg_mgr": "apt", "reboot_required": true,
 "rebooted": false, "dry_run": false, "warnings": [], "removals": [], "updates_total": 0, "updates_security": 0}
```

**etc-diff** — `JobContext._etc`: kết quả `etcdiff.compare_archives(old, live)` + `kind`, `checkpoint_id`:

| Khoá | Kiểu | Ý nghĩa |
|---|---|---|
| `kind` | `"etc-diff"` | |
| `checkpoint_id` | int | |
| `entries` | [object] | ≤ 20 000 mục (`MAX_ENTRIES`), xem dưới |
| `diffs` | {path: str} | unified diff cho file text ≤ 256 KB, tổng ≤ 2 MB/host. **Bị bỏ khỏi** `GET /api/jobs/{id}`; lấy từng file qua `GET /api/jobs/{id}/etc-diff/{path}` |
| `summary` | `{"added", "removed", "modified", "same"}` int | |
| `truncated` | bool | chạm giới hạn số entry |
| `diff_truncated` | bool | chạm giới hạn tổng diff |
| `rejected` | [str] | ≤ 50 member bị từ chối, dạng `"<tên> (<lý do>)"`, không trùng (2.7, B-7: trước đó chỉ tên, archive checkpoint và archive sống liệt kê hai lần; tên có `\` giờ được nhận) |

Mỗi entry: `{"path": "etc/…", "status": "added"|"removed"|"modified"|"same", "type": "file"|"symlink"|"hardlink"|"other",
"changes": [⊂ "type","content","target","mode","owner"], "diff": bool, "restorable": bool,
"size_old", "mode_old" ("0644"), "owner_old" ("root:root"), "target_old"?, "size_new", "mode_new", "owner_new", "target_new"?}`
(khoá `*_old` chỉ có nếu file có trong checkpoint, `*_new` nếu có trên host; `target_*` chỉ với link).

**etc-restore** — `runner.normalize_etc_restore`:
`{"kind": "etc-restore", "restored": ["etc/…"], "failed": {"etc/…": "lý do"}, "backup": "/var/backups/ansipatch/etc-restore-<job>.tar.gz", "warnings": [str]}`
(`failed` từ 2.7, F-26: restore dừng ở file đó, các file sau không ghi; host `failed`).

Job hỏng trước khi có marker (unreachable, task fail) giữ `{}`.

#### 3.5.3 `recap_json`

Từ sự kiện `playbook_on_stats` (`runner._finalize`): `{"ok", "changed", "failures", "dark", "skipped",
"rescued", "ignored"}` — số task của host theo từng loại (`STATS_KEYS` trừ `processed`). `{}` nếu
playbook không tới được stats (không chạy, bị giết).

#### 3.5.4 `plan_json` (rollback)

Danh sách item của preview (`rollback.classify` + `assign_snapshots`), lưu nguyên lúc tạo job
(`runner.submit_rollback` → `plans = {host_id: entry["items"]}`):

| Khoá | Kiểu | Ý nghĩa |
|---|---|---|
| `name` | str | tên gói như trong manifest (apt có thể kèm `:arch`, dnf `name.arch`) |
| `from` | str\|null | bản patch đã cài (`changed.to`) |
| `to` | str\|null | bản trong checkpoint (đích rollback) |
| `action` | str | `downgrade`, `reinstall` (patch đã gỡ), `excluded` (khớp `rollback_exclude`), `kernel` (không đụng), `new` (patch mới cài, không có bản cũ), `invalid` |
| `reason` | str\|null | lý do khi không hành động |
| `snapshot` | str\|null | apt: snapshot ID `YYYYMMDDTHHMMSSZ` để tải bản cũ; dnf: null |
| `snapshot_source` | str\|null | `verified`, `launchpad`, `install-time` (apt) hoặc `repo` (dnf) |
| `installed_at` | str\|null | thời điểm bản cũ được unpack (ISO UTC), nếu biết |
| `auto` | bool | gói được đánh dấu "automatically installed" trong checkpoint |

Chỉ item `downgrade`/`reinstall` được gửi xuống playbook (`rollback.rollback_targets` →
extra var `rollback_plan`, từ 2.7 kèm `from` để helper từ chối host đã "drift" — API.md §7.2). Rollback `method = fs` vẫn lưu items (dùng để hiển thị), playbook dùng
`fs_rollback` thay vì plan.

### 3.6 `job_events` — log console của job

| Cột | Kiểu | NULL / mặc định | Ý nghĩa |
|---|---|---|---|
| `id` | INTEGER PK | | tăng dần; client dùng làm con trỏ (`after_id`) |
| `job_id` | INTEGER | NOT NULL, FK → `jobs` CASCADE | |
| `ts` | TEXT | NOT NULL | lúc server ghi (không phải giờ host) |
| `host` | TEXT | NULL | tên inventory; NULL = dòng cấp job |
| `event_type` | TEXT | NOT NULL | tên sự kiện ansible-runner (`playbook_on_start`, `playbook_on_task_start`, `runner_on_ok`, `runner_on_failed`, `runner_on_unreachable`, `runner_on_skipped`, `playbook_on_stats`, `verbose`…) hoặc dòng tổng hợp của AnsiPatch: `ansipatch_start`, `ansipatch_result`, `ansipatch_checkpoint`, `ansipatch_packages`, `ansipatch_hints`, `ansipatch_fs`, `ansipatch_cancel`, `ansipatch_cleanup`, `ansipatch_rescan`, `ansipatch_truncated` (2.7), `ansipatch_finished` |
| `task` | TEXT | NULL | tên task Ansible |
| `stdout` | TEXT | NOT NULL, `''` | text đã bỏ mã màu ANSI (`runner.ANSI_RE`); ≤ 64 KB ký tự (2.7, `runner.MAX_EVENT_STDOUT`; phần thừa thay bằng `"... [N more characters not stored]"`) |

Ghi: `add_event` qua `runner.JobRunner.log_event` và `JobContext._handle`/`_output` (chỉ sự kiện có
`stdout` khác rỗng). Trần (2.7, F-20): mỗi lần chạy lưu ≤ 50 000 event output của Ansible
(`MAX_JOB_EVENTS`), sau đó một event `ansipatch_truncated`; dòng `ansipatch_*` (kết quả, kết thúc) vẫn
lưu. Đọc: `list_events` (≤ 20 000 dòng mỗi lần, `GET /api/jobs/{id}/events?after_id=`), replay WebSocket
và `GET /api/jobs/{id}/log` đọc theo trang tới hết (2.7, F-27). Index: `ix_job_events_job(job_id, id)`. Đây thường là bảng lớn nhất; không có retention
riêng — đi theo job (CASCADE).

### 3.7 `checkpoints` — trạng thái host trước khi patch (v2)

Mỗi patch job (kể cả dry run) chụp, cho từng host, trước khi đổi gói. Ghi bởi
`JobContext._checkpoint` → `normalize_checkpoint` → `save_checkpoint` (xoá dòng cũ cùng
`(job_id, host_name)` rồi chèn, trong một transaction).

| Cột | Kiểu | NULL / mặc định | Ý nghĩa |
|---|---|---|---|
| `id` | INTEGER PK | | |
| `job_id` | INTEGER | NOT NULL, FK → `jobs` CASCADE | patch job |
| `host_id` | INTEGER | NULL, FK → `hosts` SET NULL | |
| `host_name` | TEXT | NOT NULL | |
| `created_at` | TEXT | NOT NULL | giờ server lúc lưu; cột của retention (`ix_checkpoints_created`) |
| `ts_snapshot` | TEXT | NOT NULL | `YYYYMMDDTHHMMSSZ` theo đồng hồ host; marker không có/không hợp lệ → **không lưu checkpoint** |
| `pkg_mgr` | TEXT | NULL | `apt`/`dnf` (≤ 20) |
| `os` | TEXT | NULL | ≤ 200 |
| `codename` | TEXT | NULL | `VERSION_CODENAME`/`UBUNTU_CODENAME` (≤ 50) — khoá của `snapshot_hints` |
| `arch` | TEXT | NULL | apt: `dpkg --print-architecture` (`amd64`); dnf: `platform.machine()` (`x86_64`) (≤ 30) |
| `pkg_count` | INTEGER | NOT NULL, 0 | số tên gói khác nhau trong manifest |
| `manifest` | TEXT | NOT NULL, `''` | các dòng `name=version` đã sắp xếp (≤ 50 000 dòng hợp lệ). apt: tên kiến trúc gốc không kèm `:arch`, kiến trúc khác kèm `:i386`; dnf: `name.arch`, mỗi bản một dòng |
| `install_times_json` | TEXT | NOT NULL, `'{}'` | §3.7.1 |
| `auto_pkgs_json` | TEXT | NOT NULL, `'[]'` | `["pkg", …]` sắp xếp, không trùng: `apt-mark showauto` (dnf: `[]`) |
| `kernels_json` | TEXT | NOT NULL, `'[]'` | `["6.8.0-88-generic", …]` — kernel có `vmlinuz-*` trong `/boot` (≤ 64) |
| `running_kernel` | TEXT | NULL | `uname -r` lúc chụp |
| `etc_archive_path` | TEXT | NULL | đường dẫn **tương đối với data dir**: `checkpoints/<job>/<host>/etc.tar.gz`; NULL = dry run (không archive) hoặc file không tới server |
| `etc_archive_size` | INTEGER | NULL | byte, đo trên server |
| `fs_snapshot_json` | TEXT | NULL (v7) | §3.7.2; NULL = không có dữ liệu snapshot filesystem |

Ràng buộc/index: `UNIQUE(job_id, host_name)`, `ix_checkpoints_created(created_at)`. **Không** có index
trên `host_id` — `latest_fs_checkpoint` quét bảng (nhỏ, chấp nhận được).

Đọc: `list_checkpoints`/`get_checkpoint` (bản "nhẹ" `_CHECKPOINT_LIGHT`, không có `manifest`,
`install_times`, `auto_pkgs`), `job_checkpoints` (đầy đủ, cho rollback), `latest_fs_checkpoint`,
`source_checkpoint_platform`, `package_checkpoint_rows` (lịch sử gói), `purge_checkpoints`.

Khi lưu checkpoint, runner cũng ghi hint `install-time` (§5). Trường `warnings` mà
`normalize_checkpoint` trả về **không được lưu** ở đâu cả (xem §10).

#### 3.7.1 `install_times_json`

`{"<tên gói như trong manifest>": <epoch giây>}` — mtime của `/var/lib/dpkg/info/<pkg>[:<arch>].list`
(thời điểm bản đang cài được unpack). Chỉ giữ tên có trong manifest, giá trị int > 0
(`normalize_checkpoint`). dnf: `{}`.

```json
{"curl": 1763190112, "libcurl4t64": 1763190110, "openssl": 1762300045}
```

#### 3.7.2 `fs_snapshot_json` (v7)

Do helper `fs-snapshot create|probe` (patch.yml) tạo, đi qua marker checkpoint, được
`checkpoints.normalize_fs_snapshot` kiểm lại rồi lưu. Sau đó **chỉ** `update_fs_snapshot` được sửa
(merge thêm khoá).

| Khoá | Kiểu | Ý nghĩa / kiểm tra |
|---|---|---|
| `type` | str | `lvm-thin`, `lvm-thick`, `btrfs`, `none` — khác các giá trị này → cả object bị bỏ (NULL) |
| `supported` | bool | root có snapshot được không |
| `reason` | str\|null | vì sao không có snapshot (≤ 1000): root không hỗ trợ, hoặc (2.7, F-33) hỗ trợ nhưng không chụp được — VG thiếu chỗ, `lvcreate`/`btrfs` lỗi (helper `fs_record` lấy cảnh báo đầu; server cũng vậy khi helper cũ không gửi `reason`) |
| `name` | str\|null | tên snapshot `ansipatch-<job>` (LVM) / `snap-<job>` (btrfs); phải khớp `^(ansipatch\|snap)-(\d{1,12})$` **và** số = id job này, nếu không → null. Cũng null khi `type = none`, btrfs thiếu `subvol`/`device`, LVM thiếu `vg`/`lv`. **null = không có snapshot dùng được** |
| `vg`, `lv`, `pool` | str\|null | tên LVM (`LVM_NAME_RE`) |
| `subvol` | str\|null | subvolume btrfs của root (`SUBVOL_RE`, không có `.`/`..`) |
| `device` | str\|null | `/dev/...` (`DEVICE_RE`) |
| `size_bytes` | int\|null | thin: kích thước LV gốc; thick: kích thước snapshot đã cấp |
| `boot_separate` | bool | `/boot` là volume riêng (rollback phải chọn kernel trong GRUB) |
| `running_kernel` | str\|null | kernel lúc chụp |
| `boot_kernels` | [str] | ≤ 64 |
| `split_mounts` | [str] | `/usr`, `/var` ở volume khác → không cho rollback fs |
| `other_mounts` | [str] | mount thật khác (không được hoàn tác) ≤ 50 |
| `replaced` | [str] | tên snapshot AnsiPatch cũ mà helper đã xoá khi tạo cái mới (≤ 20) |
| `warnings` | [str] | 2.7 (F-33): cảnh báo của bước snapshot (≤ 20 × 1000), vd `"LVM: only 0.5 GiB free in VG vg0 - …"`, `"LV ansipatch-12 is not an AnsiPatch snapshot of root: left alone"`; preview hiện chúng khi không có `reason` |
| `used_at`, `used_by_job` | str, int | **thêm sau** bởi `JobContext._fs_used` khi một rollback `fs` merge snapshot thành công |
| `removed_at`, `removed_by_job` | str, int | **thêm sau** bởi `mark_fs_snapshots_removed` khi scan (prune) hoặc "Remove snapshot" báo đã xoá |

Khoá helper gửi nhưng server bỏ: `lv_size`, `vg_free` (của probe; không qua `normalize_fs_snapshot`).
`GET /api/jobs/{id}` (patch) còn **tính thêm, không lưu**: `current` (bool) và `replaced_by` (job id).

```json
{"type": "lvm-thin", "supported": true, "reason": null, "name": "ansipatch-42", "vg": "ubuntu-vg",
 "lv": "ubuntu-lv", "pool": "thinpool", "subvol": null, "device": "/dev/mapper/ubuntu--vg-ubuntu--lv",
 "size_bytes": 32212254720, "boot_separate": true, "running_kernel": "6.8.0-88-generic",
 "boot_kernels": ["6.8.0-85-generic", "6.8.0-88-generic"], "split_mounts": [], "other_mounts": ["/home"],
 "replaced": ["ansipatch-37"], "used_at": "2026-11-26T09:12:40Z", "used_by_job": 45}
```

### 3.8 `snapshot_hints` — snapshot nào phục vụ được bản gói cũ nào (v5)

Một dòng cho mỗi `(name, version, codename, arch)`: snapshot.ubuntu.com timestamp có chứa bản đó.

| Cột | Kiểu | NULL / mặc định | Ý nghĩa |
|---|---|---|---|
| `id` | INTEGER PK | | |
| `name` | TEXT | NOT NULL | tên gói như trong manifest (kể cả `:arch`) |
| `version` | TEXT | NOT NULL | |
| `codename` | TEXT | NOT NULL | `noble`, `jammy`… |
| `arch` | TEXT | NOT NULL | `amd64`, `i386` |
| `snapshot` | TEXT | NOT NULL | `YYYYMMDDTHHMMSSZ` |
| `source` | TEXT | NOT NULL, `CHECK (source IN ('verified','launchpad','install-time'))` | nguồn — §5 |
| `seen_at` | TEXT | NOT NULL | lúc ghi (hoặc thời điểm dữ liệu gốc khi backfill) |

Ràng buộc: `UNIQUE(name, version, codename, arch)`. Ghi: `upsert_snapshot_hints` (gọi từ
`JobContext._checkpoint`, `rollback._launchpad_lookups`, `JobContext._verified_hints`,
`_backfill_snapshot_hints`). Đọc: `snapshot_hints` (theo lô 500 tên). Không bao giờ bị xoá.

### 3.9 `schedules` — lịch chạy

| Cột | Kiểu | NULL / mặc định | Ý nghĩa | Ghi | Đọc |
|---|---|---|---|---|---|
| `id` | INTEGER PK | | khoá APScheduler `schedule-<id>` | | |
| `name` | TEXT | NOT NULL | ≤ 100 (sau `clean_name`); cũng là tên job nó tạo (`trigger = "schedule:<name>"`) | `create_schedule`, `update_schedule` | `scheduler.fire`, `jobnames` |
| `cron` | TEXT | NOT NULL | 5 trường cron chuẩn (0/7 = Chủ nhật), giờ địa phương của server; `''` với lịch một lần. Từ 2.7 (B-10) API từ chối cron không chạy lần nào trong 5 năm (`0 6 31 2 *`) | như trên | `scheduler.sync` (`to_trigger`) |
| `kind` | TEXT | NOT NULL | `scan`, `patch`, `reboot`, `rollback` (kiểm bởi `models.ScheduleIn`; không CHECK từ v7) | như trên | `fire` |
| `params_json` | TEXT | NOT NULL, `'{}'` | §3.9.1 | như trên, `rename_group`, `_merge_case_groups` | `fire`, `schedules_by_group`, `routes/schedules.schedule_out` (`missing_groups`) |
| `enabled` | INTEGER | NOT NULL, 1 | | như trên, `mark_schedule_run(disable=True)`, `disable_schedule` | `sync` |
| `last_run_at` | TEXT | NULL | lần bắn cuối (dù có tạo job hay không) | `mark_schedule_run` | API |
| `last_job_id` | INTEGER | NULL, **không FK** (có từ trước v7, không rebuild chỉ để thêm FK) | job lần bắn cuối tạo ra; NULL nếu không tạo được. Job bị retention xoá → id trỏ vào khoảng trống: người đọc coi "không có job" (`scheduler.run_now` dùng `get_job` → None, UI link 404) | `mark_schedule_run` | API, `scheduler.run_now` (409 khi job đó còn queued/running) |
| `once_at` | TEXT | NULL (v7) | lịch **một lần**: ISO UTC; khi có thì `cron = ''` | `create_schedule`, `update_schedule` | `sync` (`DateTrigger`) |
| `source_job_id` | INTEGER | NULL, FK → `jobs` SET NULL (v7) | chỉ rollback: patch job cần hoàn tác | như trên | `fire` → `submit_rollback` |
| `last_error` | TEXT | NULL (v7) | vì sao lần bắn cuối không tạo job (≤ 2000) hoặc `"missed: AnsiPatch was not running at …"`; `update_schedule` xoá về NULL | `mark_schedule_run`, `disable_schedule` | API, `POST /schedules/{id}/run` (400) |

Không có index phụ. `init_schema` tạo một schedule mặc định **một lần duy nhất** (đánh dấu bằng
`settings._meta.seeded`): `"Daily scan (all hosts)"`, `cron "0 6 * * *"`, `kind scan`,
`params {"all_hosts": true}`.

#### 3.9.1 `schedules.params_json`

| kind | Hình dạng (đã làm sạch bởi `models.ScheduleIn._check`) |
|---|---|
| `scan` | `JobParams.for_kind("scan")`: `{"hosts", "groups", "all_hosts"}` |
| `patch` | `JobParams.for_kind("patch")`: như §3.4.1 |
| `reboot` | `{"hosts", "groups", "all_hosts", "serial", "force"}` (schedule cũ không có `force` → `false`) |
| `rollback` | `RollbackParams`: `{"hosts": [int], "dry_run": bool, "restart_services": bool, "reboot": str, "serial": int, "method": "packages"\|"fs"}` (`hosts` rỗng = mọi host đủ điều kiện lúc bắn) |

Rollback hẹn giờ cũng tạo được qua `POST /api/jobs/{id}/rollback` với `run_at` (tên mặc định
`"rollback of job #<id>"`). Group trong `params.groups` luôn chữ thường; group bị xoá được báo qua
`missing_groups` (không sửa params).

### 3.10 `host_groups` — registry group (v3)

| Cột | Kiểu | NULL / mặc định | Ý nghĩa |
|---|---|---|---|
| `id` | INTEGER PK | | |
| `name` | TEXT | NOT NULL, `UNIQUE COLLATE NOCASE` (v7) | chữ thường (`models.GroupIn`/`clean_groups`), `GROUP_RE` |
| `description` | TEXT | NOT NULL, `''` | ≤ 500, khoảng trắng gộp |
| `created_at` | TEXT | NOT NULL | |

Ghi: `create_group`, `rename_group` (đồng thời đổi tên trong `hosts.groups` và
`schedules.params_json.groups`; lịch sử job giữ tên cũ trong `jobs.params_json`), `delete_group` (gỡ khỏi
mọi host; schedule giữ nguyên và bị gắn `missing_groups`), `_register_groups` (`INSERT OR IGNORE`: khi
tạo/sửa host, bulk add, import INI, và **mỗi lần khởi động** trong `_migrate` cho mọi nhãn đang có
trên host). API host chỉ nhận group đã đăng ký (`routes/groups.py:check_groups_exist`, 400).

### 3.11 `settings` — cấu hình người dùng sửa được

| Cột | Kiểu | Ý nghĩa |
|---|---|---|
| `key` | TEXT PK | tên setting |
| `value` | TEXT NOT NULL | giá trị **JSON-encoded** (`json.dumps`), vd `3`, `"auto"`, `"-o StrictHostKeyChecking=accept-new"` |

Chỉ dòng nào đã được sửa mới tồn tại; `get_settings` trộn `SETTING_DEFAULTS` với các dòng có khoá
trong `SETTING_DEFAULTS` (khoá lạ bị bỏ qua, JSON hỏng → mặc định). `update_settings` upsert
(`ON CONFLICT(key) DO UPDATE`), khoá lạ → `KeyError`. Dòng đặc biệt `_meta.seeded = '1'` đánh dấu đã tạo
schedule mặc định (không phải setting).

| Khoá | Mặc định | Cho phép (`models.SettingsIn`) | Ai đọc |
|---|---|---|---|
| `ssh_key_path` | `""` | ≤ 500 ký tự; khác rỗng thì file phải tồn tại trên server (`routes/settings.update_settings`, 400) | `build_inventory` → `ansible_ssh_private_key_file` (expanduser) |
| `ssh_common_args` | `"-o StrictHostKeyChecking=accept-new"` | ≤ 1000; từ 2.7 (F-30) chỉ `-o Key=Value` với `Key` trong `models.SSH_OPTION_KEYS` (API.md §3). Giá trị đã lưu trước 2.7 không bị kiểm lại tới lần PUT kế tiếp | `build_inventory` → `ansible_ssh_common_args` |
| `default_ssh_user` | `"ubuntu"` | `SSH_USER_RE` (không được rỗng) | `routes/hosts._host_payload` |
| `max_concurrent_jobs` | `2` | 1–16 | `JobRunner._read_max_jobs`, cache `_max_jobs` (đổi có hiệu lực ngay: `runner.wake()` đánh dấu cache cũ) |
| `stale_days` | `7` | 1–365 | `routes/hosts.annotate` |
| `job_timeout_min` | `180` | 5–1440 | `_execute` → `timeout` của ansible-runner (phút × 60) |
| `apt_lock_timeout` | `300` | 30–3600 (giây) | extra var `apt_lock_timeout` |
| `job_retention_days` | `90` | 7–3650 | `run_housekeeping` → `purge_jobs` |
| `reboot_timeout` | `600` | 60–7200 (giây) | extra var `reboot_timeout` |
| `rollback_exclude` | `"postgresql*, mysql*, mariadb*"` | ≤ 2000, mỗi pattern `EXCLUDE_TOKEN_RE`; lưu dạng chuẩn hoá `"a, b, c"` (`rollback.validate_exclude`) | `build_preview` → `classify` |
| `checkpoint_retention_days` | `90` | 1–3650 | `run_housekeeping` → `purge_checkpoints` |
| `snapshot_lookup` | `"launchpad"` | `launchpad` \| `off` | `build_preview` → `_launchpad_lookups` |
| `snapshot_probe_max` | `3` | 0–6 | extra var `snapshot_probe_max` (rollback apt) |
| `fs_snapshot` | `"auto"` | `auto` \| `off` | extra var `fs_snapshot` (patch) |
| `fs_snapshot_max_gb` | `4` | 1–64 | extra var `fs_snapshot_max_gb` (patch, LVM thick) |

### 3.12 `users` và `sessions` — đăng nhập

`users`: một admin duy nhất (`auth.ADMIN_USERNAME = "admin"`), tạo lần đầu chạy (`auth.ensure_admin`,
mật khẩu ngẫu nhiên ghi vào `<data_dir>/initial-password.txt` 0600 — từ 2.7 không in ra log, F-31) hoặc
bằng `python -m app.main reset-password` (cùng file).

| Cột | Kiểu | Ý nghĩa |
|---|---|---|
| `id` | INTEGER PK | |
| `username` | TEXT NOT NULL UNIQUE | |
| `password_hash` | TEXT NOT NULL | `pbkdf2_sha256$390000$<salt hex>$<digest hex>` (`auth.hash_password`) |
| `must_change` | INTEGER NOT NULL DEFAULT 0 | 1 = phải đổi mật khẩu trước khi dùng API (`auth.require_user`) |

`sessions`: phiên server-side.

| Cột | Kiểu | Ý nghĩa |
|---|---|---|
| `token_hash` | TEXT PK | SHA-256 hex của token trong cookie `ansipatch_session` (token gốc không lưu) |
| `user_id` | INTEGER NOT NULL, FK → `users` CASCADE | |
| `created_at` | TEXT NOT NULL | |
| `expires_at` | TEXT NOT NULL | `created_at + 12 h` (`auth.SESSION_TTL`), không gia hạn trượt |

Ghi: `create_session` (đồng thời xoá mọi session hết hạn), `delete_session` (logout),
`change_password` (2.7, F-17: `UPDATE users` + `DELETE FROM sessions` của user trừ phiên giữ lại, **một
transaction**, chỉ khi `password_hash` vẫn bằng hash đã kiểm — 0 dòng → `False`, API 409; đổi mật khẩu
giữ phiên hiện tại, reset-password xoá hết), `delete_user_sessions` (giữ cho tương thích/test). Login
gọi `create_session(…, expected_password_hash)`: `INSERT … SELECT … FROM users WHERE id = ? AND
password_hash = ?` — mật khẩu đổi trong lúc login đang băm → không có dòng nào, login trả 401. Đọc:
`session_user` (chỉ session `expires_at > now`; WebSocket gọi lại mỗi 60 s, F-18).

---

## 4. Máy trạng thái

### 4.1 `jobs.status`

```mermaid
stateDiagram-v2
    [*] --> queued: create_job
    queued --> running: mark_job_running (dispatcher, còn slot)
    queued --> canceled: cancel_queued_job (POST /cancel)
    queued --> queued: restart (recover_jobs xếp hàng lại)
    running --> success: _finalize, mọi host ok/changed
    running --> partial: _finalize, một số host ok/changed
    running --> failed: _finalize, không host nào ok/changed
    running --> canceled: _finalize, user cancel và không phải mọi host ok
    running --> failed: recover_jobs (process chết khi đang chạy)
    success --> [*]
    partial --> [*]
    failed --> [*]
    canceled --> [*]
```

- Trạng thái cuối do `runner.derive_job_status`: `success` nếu **mọi** host `ok`/`changed` (kể cả khi
  user đã cancel nhưng mọi host kịp xong); ngược lại `canceled` nếu user cancel; còn lại `partial`
  (≥ 1 host tốt) hoặc `failed` (0 host tốt hoặc không có host).
- `mark_job_running` chỉ đổi khi `status = 'queued'` (chặn đua với cancel).
- Dispatcher bỏ qua job không còn `queued`; khi service đang dừng, job giữ `queued` trong DB và được
  `recover_jobs` xếp hàng lại lần khởi động sau.
- Cancel job `running` không đổi DB ngay: runner đánh dấu, ansible-runner dừng playbook (~5 s), rồi
  `_finalize` ghi trạng thái cuối. API trả `canceling` trong lúc đó (`runner.is_canceling`).

### 4.2 `job_hosts.status`

```mermaid
stateDiagram-v2
    [*] --> pending: create_job
    pending --> running: runner_on_start
    pending --> failed: prepare_job_hosts (host was deleted)
    pending --> canceled: cancel_queued_job
    running --> ok: marker, không đổi gì (scan, dry run, reboot không reboot, etc-diff)
    running --> changed: marker, đã đổi (gói đổi, host reboot, fs merged, file /etc ghi)
    running --> failed: runner_on_failed / runner_on_unreachable / /etc compare lỗi
    pending --> failed: settle_host khi playbook kết thúc
    running --> failed: settle_host / recover_jobs
    running --> canceled: settle_host (user cancel)
    pending --> canceled: settle_host (user cancel)
```

- `changed` chỉ dùng cho: patch/rollback có `changed_pkgs` và không dry run; reboot với
  `rebooted = true`; rollback `fs` với `fs_merged` và không dry run; etc-restore có file được ghi
  (`JobContext._apply`, `_etc`).
- Host đã `failed` không lên lại `ok`/`changed`: marker từ nhánh rescue chỉ cập nhật `changed_pkgs` +
  `result` (ngoại lệ: etc-diff không kiểm điều này, nhưng play dừng cho host đó sau task fail).
- `settle_host` (cuối `_finalize`) chốt các host còn `pending`/`running`: `canceled` ("job canceled"),
  interrupted, timeout, unreachable (`dark`), task failed, "playbook finished without a result",
  hoặc "not processed: the play stopped early".

### 4.3 `jobs.cleanup_pending`

```mermaid
stateDiagram-v2
    state "cleanup_pending = 0" as Clean
    state "cleanup_pending = 1" as Pending
    [*] --> Clean: create_job (mặc định)
    Clean --> Pending: mark_job_running (playbook sắp tạo thư mục helper trên host)
    Pending --> Clean: _finalize, playbook tự kết thúc (successful/failed có rc) hoặc job không chạy playbook
    Pending --> Pending: _finalize, bị cancel/timeout/giết/dừng service
    Pending --> Clean: _cleanup_done, cleanup.yml dọn được MỌI host (2.7)
    Pending --> Pending: _cleanup_done, còn host lỗi/unreachable (summary.cleanup.failed), lượt < 3
    Pending --> Clean: lượt thứ 3 vẫn lỗi -> gave_up (dọn tay)
    Pending --> Clean: _hosts_to_clean, không còn host nào
```

- `_finalize` trả `pending = started and not ended_alone`; nếu `True` và service không đang dừng,
  `_start_cleanup` chạy `ansible/cleanup.yml` nền (không chiếm slot job, timeout 120 s).
- Service dừng giữa chừng: cờ giữ 1; lần khởi động sau `recover_jobs` trả danh sách job cần dọn
  (`cleanup_pending = 1` và không còn queued/running) → `_cleanup_after_restart` dọn lần lượt — chỉ các
  host trong `summary.cleanup.failed` nếu đã có lượt trước (2.7, F-25). Lượt bị chính việc dừng service
  cắt ngang không tính vào số lần thử.
- Migration v6: job đang `running` lúc nâng cấp được đặt 1.

### 4.4 `schedules`: `enabled`, `once_at`, `last_error`

```mermaid
stateDiagram-v2
    state "cron, enabled" as CronOn
    state "cron, disabled" as CronOff
    state "once_at, enabled (chờ)" as OnceOn
    state "once_at, disabled (đã bắn/lỡ)" as OnceOff
    [*] --> CronOn: POST /schedules (cron)
    [*] --> OnceOn: POST /schedules (once_at) hoặc POST /jobs/{id}/rollback run_at
    CronOn --> CronOff: PUT enabled=false
    CronOff --> CronOn: PUT enabled=true
    CronOn --> CronOn: fire (last_run_at, last_job_id, last_error)
    OnceOn --> OnceOff: fire / run now (mark_schedule_run disable=True)
    OnceOn --> OnceOff: sync thấy once_at quá hạn hơn 1 h (disable_schedule, missed)
    OnceOff --> OnceOn: PUT với once_at mới ở tương lai + enabled=true
```

- `fire` luôn ghi `last_run_at`; `last_job_id` = job tạo được hoặc NULL; `last_error` = lý do không tạo
  được (`"no host matches the schedule's targets"`, thông điệp `RollbackError`, `"internal error: …"`)
  hoặc NULL nếu thành công.
- Lịch một lần bị tắt sau khi bắn **bất kể kết quả**, và cũng bị tắt khi "Run now" bằng tay.
- `PUT /schedules/{id}` thay toàn bộ định nghĩa và xoá `last_error` (giữ `last_run_at`/`last_job_id`).
- APScheduler: `coalesce=True`, `max_instances=1`, `misfire_grace_time=3600 s`. Lịch một lần lỡ quá
  1 h (service không chạy) bị tắt kèm `last_error = "missed: AnsiPatch was not running at <once_at>"`.

### 4.5 Snapshot filesystem của checkpoint (`fs_snapshot_json`)

Mỗi host chỉ giữ **một** snapshot AnsiPatch: helper xoá snapshot cũ khi tạo cái mới. Server coi
snapshot "hiện tại" của host là của checkpoint mới nhất có `name` (`latest_fs_checkpoint`), miễn
là chưa `used`/`removed`.

```mermaid
stateDiagram-v2
    state "NULL (không dữ liệu)" as None
    state "name = null (không có snapshot)" as NoSnap
    state "live: name, chưa used/removed" as Live
    state "replaced (suy ra, không lưu)" as Replaced
    state "used: used_at, used_by_job" as Used
    state "removed: removed_at, removed_by_job" as Removed
    [*] --> None: checkpoint trước schema v7 hoặc helper không gửi
    [*] --> NoSnap: fs_snapshot=off, dry run (probe), không hỗ trợ, tạo lỗi
    [*] --> Live: fs-snapshot create OK
    Live --> Replaced: patch job sau tạo snapshot mới cho cùng host
    Live --> Used: rollback method=fs merge thành công (_fs_used)
    Live --> Removed: scan prune / Remove snapshot (mark_fs_snapshots_removed)
    Replaced --> Removed: scan prune báo đã xoá (nếu còn trên host)
```

- `replaced` **không lưu**: suy ra khi `latest_fs_checkpoint(host)` trả checkpoint khác
  (`rollback.fs_availability` → `replaced_by`; `GET /api/jobs/{id}` → `fs.current`, `fs.replaced_by`).
- `mark_fs_snapshots_removed` chỉ đánh dấu checkpoint còn live (`_FS_LIVE`: có `name`, chưa `used_at`,
  chưa `removed_at`).
- Scan job luôn gửi `fs_snapshot_keep = {host: [job id snapshot server còn tính tới]}`; helper xoá
  snapshot AnsiPatch của job **cũ hơn** scan job mà server không giữ (`fs_prune`).

---

## 5. Quy tắc ưu tiên snapshot hints (`_HINT_UPSERT`)

```sql
INSERT INTO snapshot_hints (name, version, codename, arch, snapshot, source, seen_at)
VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (name, version, codename, arch) DO UPDATE SET
    snapshot = excluded.snapshot, source = excluded.source, seen_at = excluded.seen_at
WHERE (excluded.source = 'verified' AND (snapshot_hints.source <> 'verified'
                                         OR excluded.seen_at >= snapshot_hints.seen_at))
   OR (excluded.source = 'launchpad' AND snapshot_hints.source <> 'verified')
   OR (excluded.source = 'install-time' AND snapshot_hints.source = 'install-time'
       AND excluded.snapshot < snapshot_hints.snapshot)
```

Chưa có dòng → luôn chèn. Đã có dòng → chỉ cập nhật khi `WHERE` đúng, ngược lại giữ nguyên (no-op):

| Hint mới \ đang có | `verified` | `launchpad` | `install-time` |
|---|---|---|---|
| `verified` | thay nếu `seen_at` mới ≥ cũ (lần xác minh mới nhất thắng) | thay | thay |
| `launchpad` | giữ | thay (câu trả lời Launchpad mới nhất thắng) | thay |
| `install-time` | giữ | giữ | thay chỉ khi `snapshot` mới **sớm hơn** (giữ thời điểm sớm nhất) |

Nguồn ghi: `install-time` — `JobContext._checkpoint` (`checkpoints.install_time_hints`: thời điểm bắt
đầu của lượt apt đã unpack bản đó, gộp các mtime cách nhau ≤ 15 phút); `launchpad` —
`rollback._launchpad_lookups` **trong lúc dựng preview** (kể cả `GET /api/jobs/{id}/rollback-preview`:
một GET có ghi DB); `verified` — `JobContext._verified_hints` khi host rollback apt thành công (real:
đã cài, dry run: đã tải `.deb`), ưu tiên `snapshots_used` helper báo (snapshot probing). Mọi upsert
của một lô nằm trong một transaction (`upsert_snapshot_hints`). Do quy tắc nằm trong SQL, gọi lại
nhiều lần (backfill, retry) là idempotent.

---

## 6. Migration

### 6.1 Cơ chế

`init_schema()` chạy mỗi lần khởi động: `executescript(SCHEMA)` (mọi `CREATE … IF NOT EXISTS` — DB mới
có ngay layout cuối), rồi `_migrate()` đưa DB cũ lên, rồi seed schedule mặc định nếu chưa có
`_meta.seeded`. `PRAGMA user_version` = số schema; v1–v4 **không** tăng `user_version` (còn 0), được
phát hiện bằng cột/DDL; từ v5 mỗi bước tăng số. `SCHEMA_VERSION = 7`.

Mọi bước đều "kiểm trước khi đổi" nên DB mới (đã đúng layout) đi qua `_migrate` chỉ để đặt
`user_version`, và mở lại DB nhiều lần là idempotent.

| Schema | Bản phát hành | Thay đổi | Cách phát hiện | Idempotent / nguyên tử |
|---|---|---|---|---|
| v1 | 1.0.0 | bảng gốc: `hosts`, `pending_updates`, `jobs` (`CHECK kind IN ('scan','patch')`), `job_hosts`, `job_events`, `schedules`, `settings`, `users`, `sessions` | — | — |
| v2 | 2.0.0 | rebuild `jobs` giữ id (thêm `source_job_id`; ngày nay rebuild thẳng sang `JOBS_DDL` hiện tại), `job_hosts.plan_json`, bảng `checkpoints`, index `ix_jobs_source` | `source_job_id` không có trong `PRAGMA table_info(jobs)`; `plan_json` không có trong `job_hosts` | rebuild trong một transaction + `foreign_key_check`; `ADD COLUMN` đơn lẻ |
| v3 | 2.1.0 | `jobs.name` + backfill tên tự sinh (`_backfill_job_names`); bảng `host_groups` + đăng ký mọi nhãn đang có trên host | cột `name` thiếu; job có `name = ''` | backfill một transaction; đăng ký group `INSERT OR IGNORE` (chạy mỗi lần khởi động) |
| v4 | 2.2.0 | bảng `installed_packages`; `hosts.last_pkg_sync_at`; `pending_updates.base_name` + backfill + `ix_pending_base` | cột thiếu; dòng `base_name IS NULL` | backfill một transaction |
| v5 | 2.3.0 | rebuild `job_hosts` để `host_id` có FK `ON DELETE SET NULL` (dòng của host đã xoá → NULL); bảng `snapshot_hints` + backfill (install-time từ mọi checkpoint, verified từ rollback thành công) | `user_version < 5`; `_rebuild_job_hosts` bỏ qua nếu DDL đã có `REFERENCES hosts` | rebuild một transaction; backfill nhờ quy tắc upsert; `user_version = 5` đặt sau cùng (không chung transaction) |
| v6 | 2.5.0 | `jobs.cleanup_pending` (job đang `running` → 1) | `user_version < 6` + cột thiếu | `ADD COLUMN`/`UPDATE`/`user_version` là ba câu autocommit; chạy lại thấy cột đã có → chỉ đặt `user_version` |
| v7 | 2.6.0 | `_migrate_v7`, **một transaction**: rebuild `jobs` bỏ `CHECK` kind; rebuild `schedules` bỏ `CHECK` + `once_at`, `source_job_id` (FK), `last_error`; `host_groups` → `UNIQUE COLLATE NOCASE`, hạ chữ thường + gộp tên trùng (giữ id nhỏ nhất, mô tả đầu tiên khác rỗng; đổi theo trong `hosts.groups` và `schedules.params_json.groups`); `checkpoints.fs_snapshot_json` | `user_version < 7`; từng phần: `"CHECK" in sql(jobs)`, `"once_at" not in sql(schedules)`, `"NOCASE" not in sql(host_groups)`, cột `fs_snapshot_json` thiếu | toàn bộ hoặc không gì cả: lỗi (vd `foreign_key_check` hỏng) → `ROLLBACK`, DB vẫn v6 (test `test_failed_v7_migration_leaves_v6_untouched`) |

Lưu ý khi đọc `_migrate`: docstring "Bring a v1 database up to v2" đã cũ — hàm chạy mọi bước.

### 6.2 Thủ tục rebuild bảng (khi phải đổi CHECK/FK/COLLATE)

SQLite không `ALTER` được ràng buộc → làm theo https://www.sqlite.org/lang_altertable.html#otheralter,
giữ nguyên id để bảng con không gãy:

1. `PRAGMA foreign_keys=OFF` **trước** `BEGIN` (PRAGMA này không có tác dụng trong transaction).
2. `BEGIN IMMEDIATE`.
3. `CREATE TABLE x_vN` từ DDL hằng mới (`JOBS_DDL.replace("CREATE TABLE IF NOT EXISTS jobs", "CREATE TABLE jobs_v7", 1)`).
4. `INSERT INTO x_vN (<cột cũ>) SELECT <cột cũ> FROM x` với danh sách cột **tường minh** (hằng
   `JOB_COLUMNS_V6`, `SCHEDULE_COLUMNS_V6`…).
5. `DROP TABLE x`, `ALTER TABLE x_vN RENAME TO x`, tạo lại index của bảng.
6. `PRAGMA foreign_key_check(<bảng vừa rebuild>)` → có dòng hỏng thì raise.
7. `PRAGMA user_version = N` **trong** transaction (giá trị header này cũng được rollback), `COMMIT`.
8. `except BaseException: ROLLBACK; raise` — `finally: PRAGMA foreign_keys=ON`.

### 6.3 Thêm migration mới (ví dụ v8)

1. **DDL cuối**: sửa `SCHEMA` / hằng `*_DDL` trong `app/db.py` thành layout mới (DB tạo mới dùng nó).
   Index trên **cột mới** không đặt trong `SCHEMA` (trên DB cũ `SCHEMA` chạy trước khi cột tồn tại →
   lỗi); tạo nó trong bước migration.
2. Tăng `SCHEMA_VERSION = 8`; nếu rebuild bảng, thêm hằng danh sách cột của layout cũ (vd
   `JOB_COLUMNS_V7`).
3. Viết `_migrate_v8(self)` theo mẫu `_migrate_v7`: foreign keys off → `BEGIN IMMEDIATE` → mỗi phần
   tự kiểm (`PRAGMA table_info`, `self._table_sql(c, name)`) rồi mới đổi → `foreign_key_check` trên
   bảng đã rebuild → `PRAGMA user_version = 8` → `COMMIT`; `ROLLBACK` khi lỗi; bật lại FK.
4. Gọi ở cuối `_migrate()`:
   ```python
   if c.execute("PRAGMA user_version").fetchone()[0] < 8:
       self._migrate_v8()
   ```
5. **Fixture**: tạo DB bằng bản đang phát hành (schema v7) và dump `sqlite_master` vào
   `tests/fixtures/schema_v7.sql` (giữ `schema_v6.sql` cho test v7). Ví dụ:
   ```python
   import sqlite3
   c = sqlite3.connect("data/ansipatch.db")
   print(";\n".join(r[0] for r in c.execute(
       "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid")) + ";")
   ```
   Đặt dòng chú thích đầu file như `schema_v6.sql`.
6. **Test** `tests/test_schema_v8.py` theo mẫu `tests/test_schema_v7.py`:
   nạp fixture + dữ liệu mẫu + `PRAGMA user_version = 7`; kiểm (a) migration giữ mọi dòng/id/liên kết,
   `user_version == 8`, `foreign_key_check` rỗng, ràng buộc mới có hiệu lực; (b) DB tạo mới là v8;
   (c) migration lỗi để nguyên v7 (gây lỗi bằng dữ liệu hỏng như test v7 dùng `source_job_id` treo);
   (d) mở lần hai vẫn đúng (idempotent).
7. Cập nhật tài liệu này (bảng §6.1 và mục bảng liên quan), CHANGELOG ("Schema **v8**"),
   DEVELOPER-GUIDE §3.5.
8. Khi deploy: backup DB **trước** (§8) — migration là một chiều.

---

## 7. Retention và dọn dẹp

| Gì | Khi nào | Dòng bị xoá | File trên đĩa đi kèm | Nguồn |
|---|---|---|---|---|
| Job cũ | housekeeping hằng ngày **03:17 giờ địa phương** của server, **sau** bước checkpoint | `jobs` có `finished_at < now − job_retention_days` (job chưa kết thúc không bao giờ bị xoá), **trừ**: `cleanup_pending = 1`; job là nguồn (`source_job_id`) của job queued/running hoặc của schedule đang bật; job còn checkpoint mới hơn `checkpoint_retention_days`; job có checkpoint mà job queued/running tham chiếu (`params.checkpoint_id`). Xoá → CASCADE `job_hosts`, `job_events`, `checkpoints` còn lại; `jobs.source_job_id`/`schedules.source_job_id` trỏ tới → NULL | `<data>/jobs/<id>/` và `<data>/checkpoints/<id>/` (`runner.remove_job_dirs`) | `scheduler.run_housekeeping`, `db.purge_jobs` |
| Checkpoint cũ | cùng lượt housekeeping, **trước** bước job | `checkpoints.created_at < now − checkpoint_retention_days`, **trừ**: checkpoint trong `params.checkpoint_id` của job queued/running (`/etc` compare/restore); checkpoint của patch job là nguồn của job queued/running hay của schedule đang bật (rollback đang chờ đọc nó lúc chạy). Job vẫn còn nhưng không rollback được nữa ("no checkpoint") | archive `/etc` của từng dòng + thư mục rỗng (`checkpoints.remove_checkpoint_files`) | `db.purge_checkpoints` |
| Session hết hạn | mỗi lần đăng nhập thành công | `sessions.expires_at < now` | — | `db.create_session` |
| Host bị xoá | `DELETE /api/hosts/{id}` | `hosts` → CASCADE `pending_updates`, `installed_packages`; `job_hosts.host_id`, `checkpoints.host_id` → NULL | — | `db.delete_host` |
| Group bị xoá | `DELETE /api/groups/{id}` | `host_groups` + nhãn trong `hosts.groups` | — | `db.delete_group` |
| Schedule | `DELETE /api/schedules/{id}` | `schedules` (job đã tạo giữ nguyên) | — | `db.delete_schedule` |
| Pending/inventory | mỗi báo cáo | thay toàn bộ dòng của host | `<data>/jobs/<id>/packages/<host>.tsv` xoá ngay sau khi nạp | `apply_host_result`, `replace_installed_packages`, `JobContext._packages` |
| Archive `/etc` sống (etc-diff) | ngay sau khi so sánh | — | `<data>/jobs/<id>/<host>/etc-live.tar.gz` | `JobContext._etc` |

Không bao giờ bị xoá tự động: `snapshot_hints`, `host_groups`, `settings`, `users`.

Hệ quả cần biết:

- `checkpoint_retention_days > job_retention_days`: job được **giữ** tới khi checkpoint của nó hết hạn (purge
  bỏ qua job còn checkpoint trong hạn), rồi cả hai đi cùng một lượt (checkpoint trước, job sau).
- Mọi điều kiện "còn dùng" nằm trong cùng câu `SELECT` của transaction xoá (`_ACTIVE_SOURCES`,
  `_SCHEDULED_SOURCES`, `_ACTIVE_CHECKPOINTS`): job tạo xen giữa không làm xoá nhầm.
- Xoá checkpoint đang giữ snapshot filesystem "live" làm `fs_snapshot_keep` không còn liệt kê job đó →
  lần scan kế tiếp helper xoá snapshot trên host (nếu job cũ hơn scan job).
- Job cancel/timeout mà host không dọn được: thư mục `/var/lib/ansipatch/jobs/<job>[-apt]` còn trên host;
  từ 2.7 job giữ `cleanup_pending = 1` (không bị retention xoá), thử lại ở 2 lần khởi động sau, rồi
  `summary.cleanup.gave_up` + log "giving up … remove … by hand on <host>".

**SQLite không bao giờ được `VACUUM`** (không có `VACUUM`/`auto_vacuum` trong code; `auto_vacuum = 0`):
trang trống sau khi purge được tái sử dụng nhưng file không co lại. Muốn thu nhỏ: dừng service, backup,
chạy `sqlite3 data/ansipatch.db "VACUUM"`, khởi động lại.

---

## 8. Backup và restore (riêng phần DB)

- **WAL**: khi service chạy, dữ liệu mới có thể còn trong `ansipatch.db-wal`. `cp ansipatch.db` lúc
  service đang chạy có thể **thiếu** dữ liệu hoặc ra file không nhất quán.
- **Backup nóng** (service vẫn chạy) bằng backup API của SQLite — nhất quán, không cần dừng:
  ```bash
  .venv/bin/python -c "import sqlite3; sqlite3.connect('data/ansipatch.db').backup(sqlite3.connect('data/ansipatch.db.bak'))"
  # hoặc: sqlite3 data/ansipatch.db ".backup data/ansipatch.db.bak"
  ```
- **Backup nguội**: `python -m app.idle` (exit 0 = không có job) → `systemctl stop ansipatch` →
  `cp data/ansipatch.db …` (khi đóng sạch, SQLite checkpoint WAL vào file chính).
- **Restore**: dừng service → chép file backup thành `data/ansipatch.db` → **xoá**
  `data/ansipatch.db-wal` và `data/ansipatch.db-shm` còn sót (WAL của DB cũ không được áp lên file
  restore) → khởi động. Archive `/etc` (`data/checkpoints/`) và thư mục `data/jobs/` là file ngoài DB:
  backup/restore cùng lúc nếu muốn đường dẫn `etc_archive_path` còn dùng được.
- **Schema một chiều**: migration chỉ đi lên; code bản cũ không hạ schema. Quay về bản cũ = restore
  backup DB chụp **trước** khi nâng cấp (dữ liệu phát sinh sau đó mất).
- Kiểm tra nhanh file backup: `sqlite3 ansipatch.db.bak "PRAGMA integrity_check; PRAGMA user_version;"`.

---

## 9. Truy vấn hay dùng cho vận hành

Đọc an toàn khi service đang chạy (WAL cho phép đọc song song); nên mở chỉ đọc:
`sqlite3 -readonly data/ansipatch.db`. Đừng ghi tay khi service chạy (dữ liệu cache trong process
như APScheduler sẽ lệch) — dùng API.

```sql
-- Schema hiện tại
PRAGMA user_version;

-- Job đang chạy / chờ (giống python -m app.idle)
SELECT id, kind, status, name, created_at, started_at, cleanup_pending
FROM jobs WHERE status IN ('queued', 'running') ORDER BY id;

-- Job còn cần dọn thư mục helper trên host
SELECT id, kind, status, finished_at FROM jobs
WHERE cleanup_pending = 1 AND status NOT IN ('queued', 'running');

-- Lần scan (làm mới pending updates) gần nhất của từng host + trạng thái liên lạc
SELECT name, last_scan_at, last_contact_at, last_contact_ok, last_error
FROM hosts ORDER BY last_scan_at IS NOT NULL, last_scan_at;

-- Lần scan job gần nhất thành công theo host (theo lịch sử job)
SELECT jh.host_name, MAX(j.finished_at) AS last_scan_job
FROM job_hosts jh JOIN jobs j ON j.id = jh.job_id
WHERE j.kind = 'scan' AND jh.status IN ('ok', 'changed')
GROUP BY jh.host_name ORDER BY last_scan_job;

-- Host có update bảo mật
SELECT h.name, COUNT(*) AS security_updates
FROM pending_updates p JOIN hosts h ON h.id = p.host_id
WHERE p.is_security = 1
GROUP BY h.id ORDER BY security_updates DESC, h.name;

-- Gói bảo mật chờ trên nhiều host nhất
SELECT base_name, COUNT(DISTINCT host_id) AS hosts, MAX(new_version) AS some_new_version
FROM pending_updates WHERE is_security = 1
GROUP BY base_name ORDER BY hosts DESC LIMIT 20;

-- Kích thước log (job_events) theo job — tìm job "nặng"
SELECT job_id, COUNT(*) AS events, SUM(length(stdout)) AS bytes
FROM job_events GROUP BY job_id ORDER BY bytes DESC LIMIT 20;

-- Host đang có snapshot filesystem AnsiPatch (live)
SELECT c.host_name, c.job_id, json_extract(c.fs_snapshot_json, '$.name') AS snapshot,
       json_extract(c.fs_snapshot_json, '$.type') AS type, c.created_at
FROM checkpoints c
WHERE json_extract(c.fs_snapshot_json, '$.name') IS NOT NULL
  AND json_extract(c.fs_snapshot_json, '$.used_at') IS NULL
  AND json_extract(c.fs_snapshot_json, '$.removed_at') IS NULL
ORDER BY c.host_name, c.id DESC;

-- Schedule lỗi lần bắn cuối
SELECT id, name, kind, cron, once_at, enabled, last_run_at, last_job_id, last_error
FROM schedules WHERE last_error IS NOT NULL;

-- Kích thước file và trang trống (cân nhắc VACUUM)
PRAGMA page_count; PRAGMA page_size; PRAGMA freelist_count;
```

---

## 10. Điểm lệch / bất thường phát hiện khi viết tài liệu

Ghi lại để người phát triển không ngạc nhiên (và để sửa nếu cần):

Các mục ~~gạch~~ đã sửa ở 2.7 (đợt review 29/11, đợt 2a — WORKLOG §45).

1. ~~`checkpoints`: cảnh báo của bước snapshot filesystem không lưu/không log, snapshot lỗi hiện "off or
   dry run"~~ — 2.7 (F-33): `fs_snapshot_json.reason`/`warnings`, mỗi cảnh báo checkpoint một dòng log.
   Cảnh báo cấp checkpoint (vd "install time unknown") vẫn không có cột riêng — chỉ ở log.
2. ~~Hằng `JOB_KINDS`/`SCHEDULE_KINDS` không dùng~~ — 2.7 (F-36): là nguồn duy nhất của `Literal` trong
   `models.py`; test kiểm `runner.PLAYBOOKS` có đúng các kind đó.
3. ~~Docstring `_migrate` cũ~~ — 2.7: liệt kê đủ v1→v7.
4. DB v1 được rebuild thẳng sang `JOBS_DDL` hiện tại (đã có `cleanup_pending`), nên bước v6 thấy cột đã có
   và bỏ qua `UPDATE … cleanup_pending = 1 WHERE status = 'running'` — chỉ ảnh hưởng DB 1.0.0 nâng cấp
   lúc đang có job chạy (thực tế không xảy ra).
5. `schedules.last_job_id` không có FK → có thể trỏ vào job đã purge (giữ nguyên có chủ ý, §3.9).
6. Trường marker `etc_archive_bytes` (checkpoint) và `lv_size`/`vg_free` (`fs_snapshot`) bị bỏ qua — server
   tự `stat` file đã fetch; kích thước LV không cần cho rollback (giữ nguyên có chủ ý).
7. `GET /api/jobs/{id}/rollback-preview` ghi `snapshot_hints` (nguồn `launchpad`) — một GET có tác dụng phụ.
8. Id host được SQLite tái dùng (không `AUTOINCREMENT`): xoá host có id lớn nhất rồi tạo host mới → cùng
   id. Từ 2.7 (F-04) không sửa/xoá được host đang có job queued/running, nên job không ghi nhầm kết quả
   sang host mới; lịch sử job cũ (`job_hosts.host_id` đã NULL khi xoá) không bị ảnh hưởng.
