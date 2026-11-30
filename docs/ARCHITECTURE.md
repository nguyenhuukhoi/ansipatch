# AnsiPatch — Kiến trúc

> Dành cho người mới. Đọc xong bạn phải biết app gồm những mảnh nào, dữ liệu nằm ở đâu, một cú bấm
> nút đi qua những bước nào trước khi gói được cài lên host, và vì sao từng lựa chọn được làm như vậy.
> Áp dụng cho **bản hiện tại**; lịch sử thay đổi ở [CHANGELOG.md](../CHANGELOG.md), lý do từng đợt ở
> [history/WORKLOG.md](history/WORKLOG.md).
>
> Tài liệu đi kèm: [DATABASE.md](DATABASE.md) (mọi bảng/cột/JSON, máy trạng thái, migration),
> [API.md](API.md) (endpoint, WebSocket, marker, extra vars), [SECURITY.md](SECURITY.md),
> [DEVELOPER-GUIDE.md](DEVELOPER-GUIDE.md) (sửa code thế nào), [FEATURES.md](FEATURES.md) (người dùng
> thấy gì), [DEPLOY.md](DEPLOY.md), [OPERATIONS.md](OPERATIONS.md).

## 1. AnsiPatch là gì

AnsiPatch là tool **patch management agentless** cho server Linux: SSH vào host bằng Ansible (không cài
agent), quét host thiếu bản vá gì, cài bản vá, reboot khi cần, và **rollback** về trạng thái trước khi vá
(theo từng gói, hoặc cả filesystem root). Mọi thao tác qua một web UI.

Một câu: **một process Python duy nhất** (FastAPI dưới uvicorn) vừa phục vụ UI + API, vừa giữ hàng đợi
job và lịch, vừa gọi `ansible-runner` chạy playbook; mọi dữ liệu nằm trong **một file SQLite** và một
thư mục `data/`.

```
Trình duyệt ──HTTPS──▶ nginx (TLS, :443) ──HTTP──▶ uvicorn 127.0.0.1:8080, 1 worker
                                                     │  FastAPI: UI tĩnh + /api + /ws/jobs/{id}
                                                     ├── SQLite  data/ansipatch.db (WAL)
                                                     ├── APScheduler (cron, one-off, housekeeping 03:17)
                                                     ├── JobRunner (hàng đợi trong RAM, loại trừ theo host)
                                                     └── ansible-runner ──SSH + sudo──▶ host quản lý
                                                                                 └ /var/lib/ansipatch/jobs/<job>
```

## 2. Thành phần — file nào làm gì

```
ansipatch/
├── app/                        backend Python (stdlib + FastAPI + APScheduler + ansible-runner)
│   ├── __init__.py             __version__: nơi DUY NHẤT khai báo phiên bản
│   ├── main.py                 app factory, lifespan (DB → admin → runner → scheduler), quyền data/,
│   │                           header bảo mật, /static no-cache, CLI `python -m app.main reset-password`
│   ├── idle.py                 `python -m app.idle`: có job queued/running không (đọc DB read-only, exit 0/1/2)
│   ├── db.py                   TOÀN BỘ schema + SQL + migration + hằng nguồn: JOB_KINDS, SCHEDULE_KINDS,
│   │                           FORM_JOB_KINDS, JOB_STATUSES, SETTING_DEFAULTS
│   ├── models.py               pydantic: validate mọi body (regex host/group/gói, allow-list ssh_common_args)
│   ├── auth.py                 login, session, CSRF, LoginThrottle, mật khẩu lần đầu, require_user
│   ├── runner.py               TRÁI TIM: hàng đợi, loại trừ theo host, ansible-runner, event → DB + WebSocket,
│   │                           cleanup, rescan, chuẩn hoá marker
│   ├── scheduler.py            APScheduler: cron, one-off (claim nguyên tử), "Run now", housekeeping
│   ├── checkpoints.py          chuẩn hoá checkpoint + snapshot fs, archive /etc và checkpoint.json trên đĩa
│   ├── rollback.py             lập kế hoạch + preview rollback (apt, dnf, fs), fingerprint, cảnh báo cố định
│   ├── launchpad.py            tra Launchpad: bản cũ còn ở -updates tới lúc nào (chọn snapshot cho apt)
│   ├── etcdiff.py              so 2 archive /etc dạng stream (không giải nén), dựng archive restore
│   ├── packages.py             parse dump gói, so version kiểu dpkg, nhóm "pending versions" theo bản phát hành OS
│   ├── netinfo.py              địa chỉ của chính server → cờ `is_server` của host
│   ├── jobnames.py             tên job tự sinh ("Security patch · web-01 +2 hosts")
│   └── routes/                 API theo tài nguyên (danh sách đầy đủ: API.md §2)
│       ├── hosts.py            /api/hosts (+ import INI, bulk-groups, updates, fs-snapshot/remove)
│       ├── packages.py         /api/packages, /api/hosts/{id}/packages, lịch sử gói
│       ├── groups.py           /api/groups
│       ├── jobs.py             /api/jobs (+ events, log, cancel, rollback-preview, rollback),
│       │                       /api/checkpoints/{id}/etc|etc-diff|etc-restore, WS /ws/jobs/{id}
│       ├── schedules.py        /api/schedules (+ run, preview)
│       ├── dashboard.py        /api/dashboard
│       └── settings.py         /api/settings, /api/system
├── ansible/                    chạy trên host
│   ├── scan.yml, patch.yml, rollback.yml (apt + dnf), rollback-fs.yml, reboot.yml, etc.yml (diff|restore)
│   ├── cleanup.yml             xoá thư mục helper của job bị cắt ngang (chạy ngoài slot job)
│   ├── tasks/helper_dir.yml    tạo /var/lib/ansipatch/jobs/<job> an toàn (root, 0700, không symlink)
│   ├── tasks/common.yml        facts, helper, đợi khoá apt/dpkg, apt-get update (scan, patch, rollback)
│   ├── tasks/packages.yml      dump + fetch danh sách gói đã cài (inventory cho Packages)
│   └── files/ansipatch_helper.py   script stdlib copy lên host: parse apt/dnf, checkpoint, rollback-plan/check,
│                                   fs-snapshot, etc-restore… In kết quả bằng 1 dòng marker
├── static/                     index.html + app.js (SPA tự viết, không build) + style.css
├── deploy/                     ansipatch.service (systemd, hardening), nginx/ansipatch.conf (TLS site)
├── tests/                      pytest (fixture fake ansible-runner, dump schema cũ trong tests/fixtures/)
├── docs/                       tài liệu sống; docs/history/ = thiết kế/review/test/worklog đã qua
└── run.sh                      setup | serve | test | reset-password
```

## 3. Dữ liệu nằm ở đâu

### 3.1 Trên server AnsiPatch (`data/`, hoặc `ANSIPATCH_DATA_DIR`)

| Đường dẫn | Nội dung | Quyền / vòng đời |
|---|---|---|
| `data/` | thư mục dữ liệu | **0700**, đặt lại mỗi lần khởi động (`main.secure_data_dir`) |
| `data/ansipatch.db` (+ `-wal`, `-shm`, bản `ansipatch.db.*`) | SQLite: host, job, log, checkpoint, schedule, setting, user, session, diff `/etc` | **0600**, đặt lại mỗi lần khởi động; 13 bảng — [DATABASE.md](DATABASE.md) |
| `data/initial-password.txt` | mật khẩu admin lần đầu / sau `reset-password` | 0600; xoá khi admin đổi mật khẩu bắt buộc |
| `data/jobs/<id>/` | `private_data_dir` của ansible-runner: `inventory/hosts.json`, `artifacts/run/stdout` (log thô đầy đủ), `packages/<host>.tsv` (xoá sau khi nạp), `<host>/etc-live.tar.gz` (etc-diff, xoá sau khi so), `restore.tar.gz` (etc-restore), `cleanup/` (lượt dọn) | 0700; xoá cùng job khi retention |
| `data/checkpoints/<job>/<host>/etc.tar.gz` | archive `/etc` trước khi vá (chứa bí mật: shadow, khoá riêng) | 0700; xoá theo `checkpoint_retention_days` |
| `data/checkpoints/<job>/<host>/checkpoint.json` | bản sao marker checkpoint do `patch.yml` fetch về trước khi đổi gói | xoá ngay khi checkpoint đã vào DB; còn lại = checkpoint chưa lưu được (§5.4) |

Unit mẫu đặt `UMask=0077` nên mọi file service tạo ra đều chỉ owner đọc được.

### 3.2 Trên host quản lý

| Đường dẫn | Ai tạo | Nội dung / vòng đời |
|---|---|---|
| `/var/lib/ansipatch`, `/var/lib/ansipatch/jobs` | `tasks/helper_dir.yml` | root:root **0711**: chỉ root ghi/liệt kê; 0711 (không 0700) để user sandbox `_apt` đi xuyên tới universe của rollback |
| `/var/lib/ansipatch/jobs/<job>/` | mọi playbook | root:root **0700**: helper, `state.json`, `etc.tar.gz` của patch, `checkpoint.json`; xoá trong khối `always` của playbook, hoặc bởi `cleanup.yml` khi job bị cắt ngang |
| `/var/lib/ansipatch/jobs/<job>-apt/` | `rollback.yml` (apt) | 0755: universe apt chỉ gồm snapshot.ubuntu.com (sources, lists, cache .deb riêng) |
| `/var/backups/ansipatch/etc-restore-<job>.tar.gz` | `etc.yml` restore | bản hiện tại của các file sắp ghi đè (0600, thư mục 0700); **không** tự xoá |
| LV `<vg>/ansipatch-<job>` hoặc subvolume `<top>/.ansipatch/snap-<job>` | `patch.yml` | snapshot root; mỗi host giữ **một**; xoá khi patch sau thay thế, khi scan thấy server không còn cần, hoặc *Remove snapshot* |
| `/run/ansipatch-top-<job>` | helper (btrfs) | điểm mount tạm của top level btrfs, chỉ trong lúc cần |
| `/var/tmp/ansipatch-<job>[-apt]` | bản 2.6 trở về trước | không còn được tạo; `cleanup.yml` và rollback fs vẫn xoá nếu gặp (job/snapshot cũ) |

Vì sao không còn `/var/tmp`: thư mục ai cũng ghi được + id job đoán được → user thường tạo trước
`/var/tmp/ansipatch-<id>` và thay helper mà root sắp chạy. `helper_dir.yml` `stat`/`assert` từng cấp
(`follow: false`, không symlink, owner uid 0, thư mục job đúng 0700) **trước** khi upload helper.

## 4. Mô hình luồng — đọc kỹ trước khi sửa `runner.py`

### 4.1 Ba vùng chạy song song

| Vùng | Chạy gì | Quy tắc |
|---|---|---|
| **asyncio loop** (uvicorn) | route `async`, WebSocket, dispatcher (`JobRunner._dispatch`), coroutine của từng job (`_run`/`_execute`), cleanup, APScheduler (`AsyncIOScheduler`) | **Không bao giờ chờ DB trên loop**: mọi gọi DB của dispatcher/job/cleanup đi qua `asyncio.to_thread`; phần chuẩn bị job (`_prepare`: đọc job, settings, inventory, archive restore, plan) chạy trọn trong thread pool |
| **Thread pool** (FastAPI + `to_thread`) | route `def` thường (đa số), mọi gọi DB của coroutine, `thread.join` của ansible-runner | gọi DB thẳng được |
| **Thread của ansible-runner** | mỗi lần chạy playbook một thread (`run_async`); `JobContext.on_event` chạy **trong thread này** | ghi DB thẳng (qua lock); muốn đẩy WebSocket thì `runner.publish()` → `loop.call_soon_threadsafe(hub.publish, …)`; `on_event` không được ném exception (sẽ giết thread của ansible-runner) |

SQLite: **một connection + một `threading.RLock`** trong `db.py` cho mọi thread. Một writer là bản chất
của SQLite; khoá trong process thay cho `busy_timeout` → không bao giờ gặp "database is locked". Cái giá:
một thread runner `executemany` lớn (vd 2 000 dòng inventory) giữ khoá vài trăm ms — vì thế loop không
được đụng DB trực tiếp (trước đây loop đứng theo).

`DB.exclusive()` giữ khoá cho một chuỗi kiểm-rồi-ghi (vd 409 khi sửa host đang có job: không job nào được
tạo xen giữa lúc kiểm và lúc ghi). `DB.tx()` đặt `COMMIT` trong `try`: COMMIT lỗi (FK deferred, đĩa đầy)
→ `ROLLBACK` rồi ném lại, connection không kẹt trong transaction.

### 4.2 Dispatcher và loại trừ theo host

Không còn `asyncio.Queue`: `JobRunner._waiting` là danh sách id job `queued` theo thứ tự, `_changed`
(`asyncio.Event`) được set khi có job mới, job xong, cancel job queued, hoặc `wake()` (Settings lưu).
Mỗi lượt `_start_ready` duyệt `_waiting` theo thứ tự:

- job **chạy được** khi còn slot (`len(_running) < max_concurrent_jobs`, giá trị được cache, `wake()` đánh
  dấu cũ) **và** không host nào của nó đang bị "giữ";
- host bị giữ = host của mọi job `running` **và** của mọi job queued đứng **trước** nó còn đang chờ. Nhờ
  vậy thứ tự theo host được giữ (patch xếp trước scan cùng host thì chạy trước) và job chờ không chặn job
  khác host;
- job chờ vẫn là `queued` trong DB (cancel như mọi job queued); `waiting_for(job_id)` trả
  `[{"job_id", "host"}]` để API/UI hiện "waiting for web-01 (job #42)".

Vì sao: hai job cùng host chạy song song làm hỏng dữ liệu thật — scan tính danh sách snapshot cần giữ lúc
bắt đầu, patch cùng host chụp snapshot sau đó, bước prune của scan xoá luôn snapshot vừa chụp.
Giới hạn: "trùng host" = trùng `host_id`; hai bản ghi khác tên cùng địa chỉ không bị coi là trùng
([BACKLOG.md](BACKLOG.md) #21).

### 4.3 Cancel, timeout, dừng service

- **Cancel**: không kill thread. `JobRunner._cancel` giữ id; `cancel_callback` của ansible-runner (hỏi ~5 s
  một lần) trả `True` → ansible-runner dừng `ansible-playbook`. Job queued bị huỷ ngay trong DB. Job vừa
  kết thúc giữa hai lần đọc → 409, không kẹt "canceling".
- **Timeout**: `job_timeout_min` áp cho **cả job** (mọi host, mọi batch serial), không phải từng host.
- **Dừng service** (`systemctl stop` gửi SIGTERM cho cả cgroup, `ansible-playbook` thường chết **trước**
  khi uvicorn chạy lifespan shutdown): handler SIGTERM/SIGINT được móc thêm vào handler của uvicorn để bật
  `_stopping` ngay. Từ lúc đó dispatcher không lấy job mới, `cancel_callback` của mọi playbook và mọi lượt
  `cleanup.yml` trả `True`. `stop()` chờ job + cleanup **tổng cộng ≤ 40 s** (`STOP_TIMEOUT_S`), rồi
  lifespan đóng DB. Unit đặt `TimeoutStopSec=60` để còn chỗ cho uvicorn. Thread nào còn ghi sau khi DB
  đóng nhận `DBClosed` → một dòng log warning, không traceback.

Ba thông điệp "bị cắt ngang" khác nhau (để biết chuyện gì đã xảy ra):

| `summary.error` | Khi nào |
|---|---|
| `interrupted: AnsiPatch was stopped while the job ran` (host: `interrupted by server restart`) | service dừng/restart có trật tự khi job đang chạy |
| `interrupted: AnsiPatch was restarted while the job ran` | process chết không qua shutdown (crash, OOM, mất điện): lần khởi động sau `db.recover_jobs` đổi job còn `running` thành `failed` |
| `interrupted: ansible-playbook was killed by a signal before it finished` | `ansible-playbook` bị kill (OOM, `kill`) trong khi service vẫn chạy |

## 5. Vòng đời job

### 5.1 Từ nút bấm tới host

```
UI → POST /api/jobs {kind, params, name?}            (patch/rollback/etc có route riêng — API.md §2.5)
  → models validate (Literal dựng từ db.JOB_KINDS / FORM_JOB_KINDS, target ≥ 1, tên gói, serial 1–100…)
  → runner.submit(): resolve target (hosts + groups + all_hosts) → db.create_job (jobs + job_hosts pending)
  → loop: _enqueue(id) → 201 {"id"}
dispatcher (_start_ready): còn slot + không host bị giữ → mark_job_running → task _run(id)
_prepare (thread pool): khớp host theo host_id (host đã xoá → failed "host was deleted", host đổi tên → tên mới),
  ghi data/jobs/<id>/inventory/hosts.json, chọn playbook theo runner.PLAYBOOKS (rollback method fs →
  rollback-fs.yml), build_extravars, forks = số host (scan) hoặc serial (≤ MAX_FORKS = 25), timeout
ansible_runner.run_async → thread; JobContext.on_event cho từng event:
  mọi stdout (≤ 64 KB/dòng, ≤ 50 000 dòng/job) → job_events + WebSocket
  runner_on_start → host running;  runner_on_failed → failed + message;  runner_on_unreachable → failed + last_contact lỗi
  runner_on_ok:  res.dest là dump gói → _packages (thay installed_packages)
                 marker kind=checkpoint → _checkpoint;  job etc-diff/etc-restore → _etc;  marker khác → _apply
_finalize: settle host còn pending/running, tính status job, summary, cleanup_pending, phát WS lần cuối
  → nếu playbook không tự kết thúc: cleanup.yml nền (§5.3) → rồi rescan (§5.5)
```

Danh sách mọi kind, playbook và extra vars: [API.md](API.md) §7. Trạng thái job và host chi tiết:
[DATABASE.md](DATABASE.md) §4.

### 5.2 Trạng thái

- Job: `queued` (có thể đang **chờ host** — chỉ là trạng thái trong RAM, DB vẫn `queued`) → `running` →
  `success` (mọi host `ok`/`changed`) | `partial` (một phần) | `failed` (không host nào) | `canceled` (user
  huỷ và không phải mọi host đã xong). Job bị huỷ mà mọi host kịp xong vẫn là `success`. API thêm cờ tạm
  `canceling`.
- Host trong job: `pending` → `running` → `ok` | `changed` | `failed` | `canceled`. `changed` chỉ khi thật
  sự đổi: patch/rollback có gói đổi (không dry run), reboot đã reboot, rollback fs đã merge, etc-restore đã
  ghi file.
- `trigger`: `manual`, `schedule:<tên schedule>`, hoặc `auto:rescan` (§5.5).

### 5.3 Dọn thư mục helper theo từng host

Playbook tự xoá `/var/lib/ansipatch/jobs/<job>` trong khối `always`. Bị cắt ngang (cancel, timeout, kill,
dừng service) thì khối đó không chạy — với patch, thư mục còn **archive `/etc` (có shadow)**.

- `jobs.cleanup_pending = 1` từ lúc job chạy; về 0 khi playbook tự kết thúc (successful/failed có exit code).
- Còn 1 → `_start_cleanup` chạy `cleanup.yml` nền, **không chiếm slot** job: inventory copy ở
  `data/jobs/<id>/cleanup/`, forks = số host (≤ 25), timeout 120 s, unreachable/lỗi không fail gì.
- Kết quả ghi theo host: `summary.cleanup = {done, failed: {host: lý do}, attempts}`. Chỉ khi **mọi** host
  dọn xong mới về `cleanup_pending = 0`. Host lỗi → lần khởi động sau thử lại **đúng các host đó**; tối đa
  3 lượt tính cả lượt ngay sau job (`MAX_CLEANUP_ATTEMPTS`), rồi `gave_up` + log "giving up … remove … by
  hand on <host>", `cleanup_pending = 0` (để retention xoá được job). Lượt bị chính việc dừng service cắt
  ngang không tính.
- Job đang `cleanup_pending` không bao giờ bị retention xoá. UI: badge "cleanup pending" / "cleanup failed"
  trên trang job.

### 5.4 Checkpoint bền (`checkpoint.json`)

"Có checkpoint trước khi đổi gói" là lời hứa nền tảng của rollback, nên được giữ ở biên server chứ không
chỉ ở marker:

1. Helper `checkpoint --json-out` ghi đúng JSON của marker vào `<helper dir>/checkpoint.json` (0600).
2. `patch.yml` fetch nó về `data/checkpoints/<job>/<host>/checkpoint.json` **ngay sau** "Record checkpoint",
   trước mọi task đổi gói, không `ignore_errors`: fetch lỗi (vd đĩa server đầy) = host fail khi **chưa đổi
   gì**.
3. Server lưu DB từ marker như bình thường; lỗi lưu (đĩa đầy, marker không hợp lệ) chỉ ghi
   `checkpoint_errors[host]` + log, không làm chết thread runner.
4. `_finalize` → `recover_checkpoints`: host chưa có dòng `checkpoints` → đọc bản fetch (≤ 64 MB, phải
   `kind: checkpoint`) và lưu; vẫn lỗi → `summary.warnings` "checkpoint of <host> not stored", cảnh báo trong
   kết quả host, dòng log "this host cannot be rolled back with this job". Lưu xong thì xoá bản fetch.

Giới hạn: process chết giữa job (không có `_finalize`) thì bản fetch không được nhập lúc khởi động
([BACKLOG.md](BACKLOG.md) #22).

### 5.5 Quét lại sau job bị cắt ngang

Đo trên lab: giết `ssh`/`ansible-playbook` giữa lúc apt hoặc dnf đang cài **không** làm host dở dang —
apt/dnf chạy hết transaction. Cái mất là **kết quả**: job báo `interrupted`, không có `changed_pkgs`,
inventory cũ. Vì vậy:

- job `patch`/`rollback` **không dry run**, playbook đã chạy, kết thúc vì cancel / timeout / stop / kill
  (hoặc crash, ghi bởi `recover_jobs`) → host đang `running` lúc đó vào `summary.rescan_hosts`;
- sau lượt cleanup (hoặc ngay nếu không cần cleanup; sau khi khởi động lại thì sau cleanup lúc khởi động)
  `_queue_rescan` xếp **một** job scan "Rescan after interrupted job #N", `trigger = auto:rescan`,
  `summary.rescan_job_id`; host đã bị xoá thì bỏ. Không bao giờ chạy khi service đang dừng.
- Hệ quả cần biết: job đó vẫn **không** rollback được bằng phương thức packages cho host bị cắt (không có
  `changed_pkgs`); rescan chỉ làm inventory và pending update đúng lại.

## 6. Luồng từng loại job

Hợp đồng chung: playbook không "trả về" gì theo kiểu thông thường. Helper (copy lên host mỗi job) in đúng
**một dòng** `ANSIPATCH_RESULT {json}`; server tìm dòng này trong `runner_on_ok` (`find_marker`), payload
> 4 MB bị bỏ, rồi chuẩn hoá lại **từng trường** (`normalize_result`, `normalize_checkpoint`,
`normalize_fs_snapshot`, `normalize_etc_restore`) — dữ liệu từ host không bao giờ được tin. Lệnh helper
phát marker: `scan`, `report`, `checkpoint`, `status`, `fs-report`, `etc-report`, `etc-restore`. Bảng đầy
đủ: [API.md](API.md) §6.

### 6.1 Scan (`scan.yml`)

facts tối thiểu → `helper_dir.yml` + upload helper → **đợi khoá apt/dpkg** (`tasks/common.yml`: `fuser`,
không có thì `pgrep`, trên 4 file lock, 5 s/lần, tối đa `apt_lock_timeout`; **không bao giờ kill** apt —
bài học `apt-daily`) → `apt-get update` (bọc `timeout 600`) → dump + fetch danh sách gói đã cài
(`tasks/packages.yml`) → **prune snapshot fs**: helper xoá snapshot `ansipatch-<n>`/`snap-<n>` mà server
không còn giữ (`fs_snapshot_keep`, chỉ snapshot của job cũ hơn scan) → helper `scan` (apt:
`apt-get -s dist-upgrade` + pocket `-security`; dnf: `check-update` + `updateinfo list --security`) →
marker `updates[]`, `reboot_required`, os/kernel, `fs_removed`. Server thay **trọn** `pending_updates` của
host trong một transaction. Forks = số host (read-only, chạy song song hết, tối đa 25).

Job "Remove snapshot" của trang host cũng là scan, với `fs_snapshot_remove = <job>`.

### 6.2 Patch (`patch.yml`)

Input: `mode` (`all` | `security` | `packages`), `packages`, `dry_run`, `reboot` (`never` | `if-required`
| `always`), `autoremove`, `serial` (mặc định 1). **API mặc định `dry_run = false`**; chỉ form UI bật dry
run sẵn.

1. Prepare (`tasks/common.yml`: facts, helper dir, đợi khoá, `apt-get update`).
2. **Checkpoint** trước mọi thay đổi: helper ghi manifest `name=version`, thời điểm unpack từng gói, cờ
   auto, kernel đã cài + kernel đang chạy, mốc snapshot UTC; tar `/etc` + fetch về
   `data/checkpoints/<job>/<host>/etc.tar.gz` (dry run: **không** tar/fetch `/etc`); snapshot filesystem
   root (§6.4, không chụp khi dry run, lỗi chỉ là cảnh báo); marker `checkpoint` + fetch `checkpoint.json`
   (§5.4). Checkpoint lỗi → host dừng, chưa đổi gì.
3. Lập kế hoạch + nâng gói theo mode (security trên apt = chỉ gói có bản candidate từ pocket security;
   `needrestart` bị tạm tắt để không restart Docker giữa chừng); autoremove.
4. Reboot theo policy (module `reboot`, chờ tối đa `reboot_timeout`).
5. Dump inventory gói, helper `report` → marker `patch`: `changed[]` (from → to), update còn lại,
   `reboot_required`. Task vá fail giữa chừng → **rescue** vẫn chạy `report --failed yes` để ghi đúng
   những gói đã kịp đổi (host vẫn `failed`).

`serial`: 1 = từng host một; cả batch fail thì Ansible dừng play, host còn lại "not processed". Job chạy
tối đa 25 host cùng lúc (`MAX_FORKS`), kể cả khi serial lớn hơn.

### 6.3 Rollback theo gói (`rollback.yml`)

Hai pha — **lập kế hoạch trên server, thực thi trên host**.

**Preview** (`GET /api/jobs/{id}/rollback-preview`, không chạy Ansible; có ghi hint Launchpad vào DB):
`rollback.build_preview` lấy checkpoint + `changed_pkgs` của patch job, phân loại từng gói: `downgrade`
(về version trong manifest), `reinstall` (patch đã gỡ), `excluded` (khớp `rollback_exclude`, mặc định
`postgresql*, mysql*, mariadb*` — migration DB không đảo được), `kernel` (không bao giờ đụng), `new` (patch
cài mới, không có gì để quay về). Host bị từ chối kèm lý do: host đã xoá, không checkpoint, package manager
lạ, apt nhưng không phải Ubuntu, arch không phải amd64/i386. Kèm cảnh báo cố định `WARNINGS_APT` /
`WARNINGS_DNF` (gộp theo các package manager có trong job) và cảnh báo từng host.

**Chọn snapshot cho apt.** Index một pocket Ubuntu chỉ liệt kê bản **mới nhất** của mỗi gói, nên snapshot
chụp lúc checkpoint đã chứa bản *mới*, không chứa bản đang cài. Mỗi gói cũ được lấy từ một snapshot
`snapshot.ubuntu.com` tại thời điểm `-updates` còn liệt kê nó, theo thứ tự nguồn:
`verified` (bảng `snapshot_hints`, một rollback trước đã lấy được đúng bản đó) → `launchpad` (lịch sử
publish, chỉ hỏi cho bản chưa có hint; 8 s/request, ≤ 8 song song, 15 s/preview, lỗi toàn bộ → nghỉ 5 phút;
`snapshot_lookup = off` thì bỏ) → `install-time` (thời điểm unpack sớm nhất mọi checkpoint từng ghi, gom các
lần cách nhau ≤ 15 phút). Mốc `launchpad`/`install-time` kẹp trong `[2023-03-01, thời điểm checkpoint]`.
Quy tắc ghi đè giữa các nguồn: [DATABASE.md](DATABASE.md) §5. dnf không dùng snapshot (`repo`).

**Ràng buộc với preview đã duyệt.** Preview trả `fingerprint` (packages) và `fingerprint_fs` (fs) = hash
của việc sẽ làm (method, exclusions, theo host: eligible/refused, từng item name/action/from/to). POST gửi
kèm; server dựng lại preview cả job, lệch → **409** với `detail = {error, preview}` và **không tạo gì**; UI
vẽ lại dialog từ preview mới và bắt xác nhận lại. Snapshot ID, cảnh báo, Launchpad không vào hash.

**Thực thi** (`POST /api/jobs/{id}/rollback`; có `run_at` → tạo schedule một lần thay vì job;
`JobRunner.submit_rollback` dùng chung cho API và schedule): kế hoạch từng host đóng băng vào
`job_hosts.plan_json`, mỗi item mang `from` (bản patch đã cài). Trên host:

1. Prepare; host không phải Ubuntu+apt / dnf bị từ chối.
2. Helper `rollback-plan`: so bản đang cài với `from` và đích. Bản đã ở đích → bỏ qua; khác **cả hai** →
   cả host fail "drifted since the patch…" (trừ `allow_drift`, chỉ có ở API) — không hạ cấp đè lên một thay
   đổi người dùng chưa duyệt.
3. **apt**: dựng **universe chỉ-snapshot** trong `/var/lib/ansipatch/jobs/<job>-apt` (sources deb822 cho
   snapshot.ubuntu.com — một stanza mỗi snapshot ID, pocket release một lần; lists và cache `.deb` riêng;
   **không** đụng `/etc/apt`, `/var/lib/apt/lists`, `/var/cache/apt/archives`), mọi lệnh apt chạy với
   `-o Dir::Etc::SourceList/SourceParts/Dir::State::Lists/Dir::Cache::archives` trỏ vào đó →
   `apt-get update` → `rollback-check`: simulation `apt-get -s` (mọi version phải có, không gói nào bị gỡ);
   version thiếu → **dò lùi** `-updates` của snapshot sớm hơn 1/3/7/14/30/60 ngày (tối đa
   `snapshot_probe_max`, chỉ cho gói thiếu) → dry run: `--download-only`; thật:
   `apt-get install --allow-downgrades --no-remove pkg=ver…` → trả cờ auto → xoá universe, `apt-get update`
   thường (lỗi chỉ là cảnh báo) → `needrestart -r a` nếu *restart services*.
   **Mọi** bản cũ đều lấy từ snapshot, kể cả bản mirror thường còn giữ (một job từng hỏng vì mirror thường
   trả 404 sau khi simulation — vốn không tải gì — đã qua).
4. **dnf**: `dnf --assumeno downgrade name-[epoch:]ver-rel.arch` (gói patch đã gỡ: `--assumeno install`)
   từ **repo đang bật** — mọi version phải có, không gói nào bị gỡ → dry run `--downloadonly` vào thư mục
   helper; thật: module `dnf` với `allow_downgrade` → `dnf needs-restarting -s` (bỏ sshd, dbus, systemd).
   **Không** `dnf history undo` (với transaction có kernel nó đòi gỡ `kernel-core` đang chạy).
5. Reboot theo policy, dump inventory, `report` → `changed[]` + `snapshots_used` (snapshot thật sự phục vụ
   từng gói, có thể khác kế hoạch khi dò lùi). Host rollback apt thành công (thật, hoặc dry run đã tải
   `.deb`) → hint `verified` cho đúng các bản đó.

### 6.4 Snapshot filesystem và rollback fs (`patch.yml` + `rollback-fs.yml`)

**Chụp** (bước 2 của patch, khi `fs_snapshot = auto` và không dry run): helper `fs-snapshot probe|create`.

| Root | Snapshot | Ghi chú |
|---|---|---|
| LVM thin | `lvcreate -s -n ansipatch-<job> <vg>/<lv>` | không cần size (chỗ trống của thin pool chưa được kiểm — BACKLOG #23) |
| LVM thick | `lvcreate -s -L <size> …` | size = min(VG free, `fs_snapshot_max_gb`); VG còn < 1 GiB → không chụp, cảnh báo; snapshot đầy thành invalid |
| btrfs subvolume mount **theo tên** | snapshot read-only `<top>/.ansipatch/snap-<job>` | top level mount tạm ở `/run/ansipatch-top-<job>`; root mount theo `subvolid=` không hỗ trợ |

Không hỗ trợ (probe trả lý do, lưu vào `fs_snapshot_json.reason`): root không phải LVM/btrfs, `/usr` hoặc
`/var` ở volume khác, ZFS, btrfs có **subvolume lồng** dưới root (snapshot không đệ quy — dữ liệu lồng sẽ
biến mất sau rollback). `/boot` riêng được hỗ trợ. Mỗi host **một** snapshot AnsiPatch: snapshot mới tạo
xong thì cái cũ bị xoá. LVM chỉ nhận LV `ansipatch-<n>` là **snapshot thật** (`lv_attr` s/S/V) **của LV
root**; LV khác trùng tên được để yên kèm cảnh báo.

**Rollback** (`params.method = "fs"`, playbook `rollback-fs.yml`, `fs_rollback = {host: fs_plan}`): chỉ
được khi snapshot của checkpoint vẫn là snapshot hiện tại của host, chưa dùng, chưa bị xoá, và không job nào
đang chạy trên host.

1. `fs-snapshot verify`: snapshot tồn tại, hợp lệ, thuộc root, không có subvolume lồng mới. Dry run dừng ở
   đây (`result.fs_verified.would_merge`).
2. Ghi danh sách gói trước rollback; `boot-select`: **luôn** chọn tường minh kernel của checkpoint cho lần
   boot sau khi `/boot` riêng (`grub-reboot` trên Debian/Ubuntu; BLS `grubby --set-default` nếu chưa là
   default) — kernel đang chạy không nói gì về lần boot sau.
3. Merge: LVM `lvconvert --merge` (root đang dùng → merge ở lần kích hoạt sau, tức reboot). btrfs: tạo bản
   ghi được `<subvol>.new-<job>` **trước**, rồi đổi tên root cũ → `<subvol>.pre-rollback-<job>`, bản mới →
   `<subvol>`; bị ngắt giữa hai lần đổi tên thì lần chạy sau (verify/merge/verify-merged/probe) tự hoàn tất.
4. Reboot → tạo lại thư mục helper (root vừa quay về) → `verify-merged` (LVM chờ merge tối đa 120 s; btrfs
   xoá root cũ và snapshot đã dùng) → xoá thư mục helper của patch job đi theo snapshot → `boot-reconcile`
   (`/boot` riêng: gỡ kernel mà gói đã mất theo root, BLS entry, `update-grub`).
5. Dump inventory, `fs-report` → `changed` (trước vs sau), `fs_merged`; checkpoint được đánh `used_at`.

Mọi thứ ghi trên root sau checkpoint **mất**; mount riêng không bị đảo; host reboot.

### 6.5 Reboot (`reboot.yml`)

Job riêng (không chỉ là policy của patch): module `reboot` (chờ `reboot_timeout`) → helper dir → helper
`status` → marker `reboot`: kernel, `reboot_required`, `rebooted`. Không đụng `pending_updates`.
Reboot chính máy chạy AnsiPatch giết job đang reboot nó (job thành `interrupted` sau khi server lên lại) —
UI đánh dấu host đó là "this server" (`is_server`, so địa chỉ host với địa chỉ của chính server).

### 6.6 So sánh `/etc` (`etc.yml`, `etc_mode = diff`)

`POST /api/checkpoints/{id}/etc-diff` → job `etc-diff`: tar `/etc` trên host → fetch về
`data/jobs/<id>/<host>/etc-live.tar.gz` → marker `etc-diff` (chỉ là tín hiệu) → `JobContext._etc` so với
archive checkpoint bằng `etcdiff.compare_archives`: đọc **dạng stream**, không giải nén; mọi byte đã giải
nén (kể cả header, PAX, member bị từ chối) tính vào trần 512 MB, mọi header vào trần 20 000; diff unified
cho file text ≤ 256 KB, ≤ 2 MB/host. Kết quả (`entries`, `diffs`, `summary`, `rejected`) vào
`job_hosts.result_json`; archive sống bị xoá ngay. Checkpoint của dry run không có archive → không so
được (404).

### 6.7 Khôi phục `/etc` (`etc.yml`, `etc_mode = restore`)

`POST /api/checkpoints/{id}/etc-restore {files}` → `_prepare` dựng `data/jobs/<id>/restore.tar.gz` từ
**đúng** các file chọn (phải là file thường trong archive checkpoint) → upload → helper `etc-restore`:
kiểm từng member (dưới `etc/`, file thường, không trùng, ≤ 64 MB) → **preflight mọi đích** trước byte đầu
tiên (thư mục cha thật, đích không có / file thường / symlink — symlink bị thay, không đi theo) → backup
bản hiện tại vào `/var/backups/ansipatch/etc-restore-<job>.tar.gz` → ghi qua file tạm + `fsync` +
`os.replace` + `fsync` thư mục → `restorecon -F` nếu có SELinux → marker `restored` / `failed`. Lỗi giữa
chừng: dừng ở file lỗi, các file sau không ghi, rc=2, server vẫn ghi kết quả từng phần. Không bao giờ xoá
file, không restart service. ACL/xattr không được khôi phục.

### 6.8 Schedule và housekeeping (`scheduler.py`)

APScheduler giữ một trigger mỗi schedule bật: `CronTrigger` (cron 5 trường, giờ server; 0 và 7 = Chủ nhật —
APScheduler đếm 0 = Thứ hai nên trường thứ được đổi sang tên trước) hoặc `DateTrigger` (`once_at`, UTC).
`coalesce`, `max_instances = 1`, `misfire_grace_time` 1 h: lần chạy cron bị lỡ khi service tắt thì bỏ qua;
one-off lỡ quá 1 h → tắt với `last_error = "missed: …"`.

Bắn: one-off được **claim** nguyên tử trước (`UPDATE … SET enabled = 0 WHERE id = ? AND enabled = 1`, 0 dòng
→ bỏ), nên DateTrigger + "Run now" cùng lúc, hoặc crash rồi khởi động lại, không tạo hai job. Rồi
`runner.submit(kind, params, trigger="schedule:<tên>")`; rollback: `submit_rollback(…, strict=False)` — kế
hoạch tính **lúc bắn**, host không còn đủ điều kiện bị bỏ. Không tạo được job → `last_error`. "Run now" →
409 khi job trước của schedule còn queued/running, khi schedule đang được bắn, hoặc one-off đã dùng.

Housekeeping 03:17 giờ server: xoá checkpoint quá `checkpoint_retention_days` (+ archive), **rồi** job quá
`job_retention_days` (+ `data/jobs/<id>/`). Không bao giờ xoá thứ còn dùng: job `cleanup_pending`, job
nguồn của job queued/running hay của schedule đang bật, job còn checkpoint trong hạn, checkpoint mà job
đang chờ/chạy tham chiếu. Chi tiết: [DATABASE.md](DATABASE.md) §7.

## 7. Ranh giới bảo mật

Chi tiết từng lớp: [SECURITY.md](SECURITY.md). Tóm tắt những gì kiến trúc dựa vào:

| Ranh giới | Điều phải đúng |
|---|---|
| Trình duyệt ↔ server | TLS ở nginx; cookie phiên HttpOnly/SameSite/Secure; mọi ghi cần `X-Requested-With: ansipatch`; CSP `'self'`, không inline; WebSocket kiểm cookie + Origin, kiểm lại phiên mỗi 60 s |
| Admin ↔ host | **Admin AnsiPatch = root trên mọi host** (một khoá SSH, sudo không mật khẩu, mọi task `become`). Bảo vệ chính là đăng nhập + TLS |
| Admin ↔ chính server | Admin không được chạy lệnh tuỳ ý trên server giữ khoá: `ssh_common_args` chỉ nhận `-o Key=Value` trong allow-list (không `ProxyCommand`, `-F`…) |
| Host ↔ server | Mọi thứ từ host là **không tin cậy**: marker chuẩn hoá + giới hạn kích thước, archive `/etc` không bao giờ giải nén, dump gói ≤ 32 MB, log ≤ 64 KB/dòng và 50 000 dòng/job, tên snapshot/VG/LV qua regex trước khi vào argv |
| User thường trên host ↔ root | Thư mục helper root-only ở `/var/lib/ansipatch`, kiểm symlink/owner trước khi upload |
| User khác trên server ↔ dữ liệu | `data/` 0700, DB 0600, `UMask=0077`, user service riêng `ansipatch` |

## 8. Frontend (`static/`)

SPA tự viết (~3 400 dòng `app.js`), không framework, không build, không CDN: router hash (`#/hosts`,
`#/jobs/5`, bộ lọc trong query `#/jobs?status=running`), `h()` tạo DOM (chỉ `textContent`, không
`innerHTML`), `api()` fetch kèm CSRF header, mỗi trang là một hàm `page*()` (`pageDashboard`, `pageHosts`,
`pageHost`, `pagePackages`, `pagePackage`, `pageJobs`, `pageJob`, `pageSchedules`, `pageSettings`). Trang
job mở WebSocket `/ws/jobs/{id}`: replay toàn bộ log theo trang rồi live; thông điệp `event` / `host` /
`job` / `gap` (giao thức: [API.md](API.md) §5). UI dùng tính năng mới theo kiểu feature-detect (thiếu field
thì chạy như cũ). Phiên bản: route `/` thay `__ANSIPATCH_VERSION__` trong `index.html` (`app.js?v=…`, meta
`ansipatch-version`), `/static` trả `Cache-Control: no-cache` → deploy xong không cần Ctrl+F5. Quy ước giao
diện, token, thành phần: [UI-GUIDE.md](UI-GUIDE.md).

## 9. Lựa chọn thiết kế và lý do (đọc để khỏi "sửa nhầm")

| Lựa chọn | Lý do |
|---|---|
| 1 process, 1 worker uvicorn, không Celery/Redis | Quy mô vài trăm host; hàng đợi, lịch, loại trừ theo host và hãm đăng nhập đều ở trong RAM của một process. Thêm worker = hai hàng đợi, hai lịch |
| SQLite + SQL viết tay, không ORM | Một writer là đủ; SQL trong `db.py` đọc được, migration kiểm soát được. **Đừng** thêm SQLAlchemy |
| `ansible-runner`, không subprocess `ansible-playbook` | Event có cấu trúc theo task/host, cancel giữa chừng, timeout sẵn (thư viện AWX dùng) |
| Marker JSON một dòng | Không phụ thuộc format output của từng module Ansible; một chỗ chuẩn hoá phía server |
| Helper stdlib copy lên host mỗi job | Không cài agent; logic khó (parse apt/dnf, fs) test được bằng pytest |
| Rollback theo từng gói từ snapshot.ubuntu.com, chọn snapshot riêng cho từng gói | Một pocket chỉ giữ bản mới nhất; `apt update --snapshot <checkpoint>` sẽ không có bản cũ |
| Rollback dnf từ repo đang bật, không `history undo` | `history undo` đòi gỡ kernel đang chạy; repo bật giữ bản cũ trong một point release |
| Snapshot fs: một snapshot/host, chụp cùng checkpoint | Chi phí đĩa chặn được; snapshot cũ hơn ít giá trị khi đã có patch mới |
| Frontend JS thuần, không CDN, không build; Swagger tắt | Chạy offline/sau proxy; Swagger kéo asset từ CDN |
| Loại trừ theo host ở dispatcher (không khoá trên host) | Một chỗ quyết định, thấy được trong UI ("waiting for…"), không có khoá mồ côi trên host |
| Kiểm-rồi-ghi trong `DB.exclusive()` | Không job nào được tạo xen giữa kiểm và ghi (sửa/xoá host, xoá snapshot) |

## 10. Giới hạn đã biết (đừng "phát hiện" lại)

- Rollback gói apt: chỉ Ubuntu, amd64/i386, bản từ 03/2023 trở đi, qua proxy apt của host; gói PPA/repo
  bên thứ ba không rollback được (thêm vào exclusions). dnf: chỉ bản còn trong repo đang bật — bản của point
  release trước chỉ có trên vault → báo lỗi sạch ([BACKLOG.md](BACKLOG.md) #16).
- Rollback không đảo: maintainer script / scriptlet rpm, migration DB, `/etc` (dùng etc-restore), kernel
  (kernel mới vẫn cài và mặc định; boot kernel cũ từ GRUB), service còn giữ thư viện cũ tới khi restart.
- Nếu cả ba nguồn mốc snapshot sai và dò lùi cũng không thấy, job fail sạch ở bước simulation
  (`not found in snapshot <ts>: …`), không đổi gì.
- Rollback fs: root LVM/btrfs (btrfs mount theo tên), không `/usr`/`/var` tách volume, không ZFS, không
  subvolume lồng, không btrfs mount theo `subvolid` (BACKLOG #17); một snapshot/host.
- Scan security trên apt dựa vào pocket `-security`: bản vá bảo mật chỉ có ở `-updates` không được đếm là
  security.
- Một tài khoản admin, không RBAC, không audit "ai bấm"; schedule reboot không có maintenance window
  (BACKLOG #11); SQLite = một node, không HA.
- Job đang chạy khi server restart không được resume giữa playbook: kết thúc `interrupted`, được dọn và
  quét lại (§5.3, §5.5).
- Loại trừ theo host so `host_id`, không so địa chỉ (BACKLOG #21).
