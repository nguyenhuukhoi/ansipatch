> **Lịch sử:** nhật ký triển khai từng đợt (1.0 → 2.7: lý do, sai khác so với thiết kế, kết quả test) — hành vi hiện tại: các tài liệu sống trong [README.md](../../README.md#documentation).

# AnsiPatch — Worklog triển khai

**Ngày:** 2026-11-16 · **Triển khai:** Opus 5.5 theo [DESIGN.md](DESIGN.md) · **Vị trí:** `Lab/ansipatch/` (user đổi từ thư mục gốc)

## 1. Đã làm

| Thành phần | File | Ghi chú |
|---|---|---|
| DB layer | `app/db.py` | sqlite3 thuần, WAL, 1 connection + RLock (an toàn cho threadpool, loop, thread ansible-runner); `tx()` = `BEGIN IMMEDIATE`; seed schedule "Daily scan" 06:00 lần đầu |
| Schemas | `app/models.py` | pydantic v2; validate tên host/group/package bằng regex (chặn injection vào inventory/extra-vars) |
| Auth | `app/auth.py` | PBKDF2-SHA256 390k vòng; session server-side (cookie HttpOnly, SameSite=Lax, 12h); lần đầu tạo `admin` + mật khẩu ngẫu nhiên in ra console, bắt đổi; header `X-Requested-With` cho request ghi (chống CSRF) |
| Runner | `app/runner.py` | `asyncio.Queue` + dispatcher, giới hạn `max_concurrent_jobs` (đọc lại mỗi lần, đổi setting có hiệu lực ngay); mỗi job `run_async()` với `data/jobs/<id>/`; event → `job_events` + WebSocket; cancel qua `cancel_callback`; khởi động lại server: job `running` → failed, `queued` → chạy lại |
| Scheduler | `app/scheduler.py` | APScheduler 3.x (`AsyncIOScheduler`), cron 5 trường; housekeeping 03:17 xoá job cũ hơn `job_retention_days` |
| API | `app/routes/*.py`, `app/main.py` | đủ các endpoint mục 6 của thiết kế + vài endpoint phụ (xem mục 3) |
| Playbooks | `ansible/scan.yml`, `patch.yml`, `tasks/common.yml` | chờ lock apt, `apt-get update` có `timeout`, rescue báo trạng thái sau lỗi |
| Helper trên host | `ansible/files/ansipatch_helper.py` | Python 3.6+ stdlib; parse apt/dnf, snapshot/diff gói, in `ANSIPATCH_RESULT {...}` 1 dòng |
| Frontend | `static/index.html`, `app.js`, `style.css` | JS thuần, không CDN; dashboard, hosts, host detail, jobs, job console live, schedules, settings |
| Vận hành | `run.sh`, `requirements*.txt`, `README.md` | `./run.sh setup / serve / test / reset-password`; mẫu systemd unit trong README |

## 2. Kiểm thử

### 2.1 pytest — **97 passed** (Python 3.12, Windows)

| File | Số test | Nội dung |
|---|---|---|
| `test_db.py` | 13 | schema/seed, settings, CRUD host, thay `pending_updates` **atomic** (lỗi giữa chừng → giữ nguyên danh sách cũ), resolve targets, vòng đời job, cancel queued, recover sau restart, purge + cascade, session hết hạn |
| `test_runner.py` | 31 | parser marker (CRLF, rác, JSON escape của `debug` không bị nhận nhầm), `build_inventory` (root vs sudo), extravars, `derive_job_status`, `settle_host`; pipeline event giả lập: host unreachable → failed nhưng job vẫn chạy tiếp, status `partial`, nhánh rescue của patch |
| `test_runner_async.py` | 4 | queue + concurrency (max=1 → job 2 đứng `queued`), cancel queued/running, kwargs truyền vào `run_async`, file `inventory/hosts.json` — dùng `ansible_runner` giả theo đúng contract của ansible-runner 2.4.3 (đã đọc source) |
| `test_scheduler.py` | 28 | cron hợp lệ/không hợp lệ, đổi day-of-week (`0`/`7` = Chủ nhật), `0 2 * * 0` chạy đúng Chủ nhật 22/11/2026 |
| `test_helper.py` | 10 | parse `apt-get -s dist-upgrade` (Ubuntu/Debian-Security/ESM, gói mới, `:i386`, origin có dấu cách "Docker CE"), `dpkg-query`, `dnf check-update` (dòng bị wrap, mục Obsoleting), `updateinfo`, rpm nhiều kernel, diff, round-trip marker helper → backend |
| `test_ini_import.py` | 2 | `[group]`, `[group:vars]`, `[all:vars]`, `host:port`, `web[01:03]` |
| `test_api.py` | 9 | luồng login → bắt đổi mật khẩu → CSRF → logout; CRUD/import host; job khi thiếu ansible-runner fail sạch; WebSocket replay; schedules; settings |

### 2.2 Smoke test UI thật (headless Brave + puppeteer-core, `ansible_runner` giả phát event giống thật)

20 bước: login sai/đúng → bắt đổi mật khẩu → import 8 host (7 lab + 1 offline) → scan all (console live qua WebSocket, 68 dòng) → dashboard → lọc host → host detail → patch dry-run → patch thật (có hộp xác nhận) → schedules (preview cron, báo lỗi cron) → settings → jobs. **Kết quả: 0 lỗi console/JS.** Lỗi tìm thấy và đã sửa:

| Lỗi | Nguyên nhân | Sửa |
|---|---|---|
| Chữ `null` hiện dưới tên host / trên trang job | `replaceChildren(null)` của DOM in ra "null" | helper `fill()` bỏ qua null |
| Đường dẫn data dir hiển thị IN HOA | selector `.kv div span:first-child` dính cả span lồng | đổi thành `.kv > div > span` |
| Job xong nhưng console báo "reconnecting..." và tự nối lại | `onclose` chạy trước khi refresh trạng thái | cập nhật status ngay từ message `job` |
| Trục Y biểu đồ lịch sử ghi "1, 1, 0" | làm tròn 0.5 khi max = 1 | chỉ vẽ vạch giữa khi max ≥ 4 |

### 2.3 Chưa kiểm được

- **Chạy ansible thật** — máy dev là Windows, không có WSL distro; theo brief không chạy ansible ở đây. Cú pháp YAML đã parse OK, kwargs `run_async` đã đối chiếu source ansible-runner 2.4.3, nhưng playbook chưa chạy lên host nào → xem checklist mục 5.

## 3. Sai khác so với thiết kế

| # | Thiết kế | Đã làm | Lý do |
|---|---|---|---|
| 1 | Parse output apt/dnf trong playbook | Logic parse nằm trong `ansipatch_helper.py` (Python), playbook copy lên `/var/tmp/ansipatch-<job>/` rồi chạy | Parse bằng shell/Jinja dễ vỡ; bản Python test được trên Windows (10 test) và đảm bảo JSON đúng 1 dòng. Host cần `python3` — Ansible vốn đã cần |
| 2 | `hosts.last_seen_ok` | Thêm `last_contact_at`, `last_contact_ok`, `last_error` | Thiết kế yêu cầu hiện "lần chạm cuối OK/fail" + lỗi; 1 cột không đủ |
| 3 | `job_hosts(job_id, host_id, …)` | Thêm `id`, `host_name` (snapshot), `result_json`, `recap_json` | Lịch sử job còn đọc được khi host bị xoá/đổi tên; recap từng host |
| 4 | — | Thêm `jobs.trigger`, `job_events.task`, `schedules.last_job_id`, `users.must_change`, bảng `sessions` | Hiển thị nguồn job (manual/schedule), bắt đổi mật khẩu lần đầu, logout thật sự huỷ session |
| 5 | Security-only apt: `unattended-upgrade` hoặc apt-get theo pocket | Nâng đúng các gói có candidate từ pocket security (`apt` module, `only_upgrade`) | Thiết kế cho phép cách 2. Lưu ý: nâng lên **candidate version** (có thể là bản -updates mới hơn bản -security) |
| 6 | Dry-run "liệt kê những gì sẽ nâng" | Lấy từ kết quả scan đã lọc theo mode | Đơn giản, nhất quán apt/dnf. Gói phụ thuộc mới kéo theo không có trong danh sách |
| 7 | API mục 6 | Thêm `/api/me`, `/api/logout`, `/api/password`, `/api/jobs/{id}/events`, `/api/schedules/{id}/run`, `/api/schedules/preview`, `/api/system` | Cần cho UI (đổi mật khẩu, tải log, chạy schedule ngay, xem trước cron, kiểm tra `ansible-playbook` có trong PATH) |
| 8 | Cron | Số day-of-week theo chuẩn cron (0/7 = CN) được đổi sang tên trước khi đưa vào APScheduler; **từ chối** cron giới hạn cả ngày-trong-tháng lẫn thứ | APScheduler đánh số 0 = thứ Hai → `0 2 * * 0` sẽ chạy nhầm thứ Hai; cron OR hai trường còn APScheduler AND → báo lỗi rõ thay vì chạy sai im lặng |
| 9 | — | Giữ `ANSIBLE_HOST_KEY_CHECKING=True` + `StrictHostKeyChecking=accept-new` | ansible-runner mặc định tắt kiểm host key; accept-new tin key lần đầu nhưng vẫn chặn key bị đổi |
| 10 | — | `NEEDRESTART_SUSPEND=1` khi patch | needrestart (Ubuntu 22.04+) có thể restart Docker giữa chừng; restart giao cho reboot policy |
| 11 | — | Patch lỗi → `rescue` vẫn báo gói đã đổi rồi mới đánh failed | Biết được host đã nâng gì trước khi hỏng |
| 12 | Log job | Event lưu SQLite; tắt file JSON từng event của ansible-runner, vẫn giữ `artifacts/run/stdout` | Tránh hàng nghìn file trùng dữ liệu; vẫn có log thô |
| 13 | Alpine.js tuỳ chọn | JS thuần | Không phụ thuộc gì, chạy offline |
| 14 | — | Tắt Swagger/ReDoc (`/openapi.json` vẫn có) | Hai trang này tải asset từ CDN, sau proxy không chạy |
| 15 | — | Setting `job_timeout_min` (180), `apt_lock_timeout` (300), `job_retention_days` (90), `default_ssh_user` (ubuntu) | Chặn job treo vô hạn (bài học apt-daily); không để DB phình mãi |

## 4. Hành vi an toàn cần biết

- `serial = 1` (mặc định): nếu **cả batch** lỗi, Ansible dừng play → các host sau ghi "not processed", không bị đụng tới. Ví dụ patch 7 host, host thứ 2 lỗi → 5 host còn lại giữ nguyên.
- Host unreachable: job_host = `failed` (lỗi `UNREACHABLE: ...`), host list hiện chấm đỏ, các host khác chạy tiếp; job = `partial`.
- Chờ lock apt: lặp 5 s, tối đa `apt_lock_timeout` (300 s) qua `fuser` trên 4 file lock (không có `fuser` thì `pgrep -x`); **không bao giờ kill** tiến trình apt (bài học `pkill -f apt-get` tự kill session).
- Patch từ UI mặc định bật dry-run; tắt dry-run phải qua hộp xác nhận ghi rõ số host, mode, reboot, serial.

## 5. Checklist khi đưa lên lab

1. Trên deployment node: `./run.sh setup` (export proxy FPT trước), `./run.sh`, đổi mật khẩu admin.
2. Settings → Private key path = key vào `ubuntu@192.0.2.91-97`; Settings → System phải thấy `ansible-playbook` có đường dẫn.
3. Kiểm tra từ node: `ssh -i <key> ubuntu@192.0.2.91 'sudo -n true && which fuser'`.
4. Import 7 host, **scan 1 host trước**, xem console + bảng pending updates khớp với `apt list --upgradable` trên host đó.
5. Patch **dry-run** 1 host → patch thật 1 host (reboot = never) → so `changed` với `/var/log/apt/history.log`.
6. Mới đến patch cả nhóm, serial 1.

## 6. Giới hạn đã biết

- 1 user admin, không RBAC, không TLS (đúng phạm vi v1 trong thiết kế).
- Chỉ apt và dnf4 (`dnf5`/Fedora 41+ bị từ chối rõ ràng ở bước assert).
- Chạy 1 worker uvicorn (queue + scheduler nằm trong process).

---

# v2 — Checkpoint & Rollback + Reboot job (16/11/2026)

**Triển khai:** Opus 5.5 theo [ROLLBACK-RESEARCH.md](ROLLBACK-RESEARCH.md) §4 + yêu cầu bổ sung "reboot job". **Chưa deploy lên lab** (đúng brief) — `.97` vẫn chạy v1. *(Cập nhật 25/11: đã deploy 16/11 22:14, xem DEPLOY-20261116.md.)*

## 7. Đã làm (v2)

| Thành phần | File | Ghi chú |
|---|---|---|
| Schema + migration | `app/db.py` | bảng `checkpoints`; `jobs.kind` thêm `rollback`/`reboot` + cột `source_job_id` (ON DELETE SET NULL); `job_hosts.plan_json`. DB v1 (đang chạy trên `.97`) được **rebuild bảng `jobs`** theo quy trình chuẩn SQLite (FK off → copy → drop → rename → `foreign_key_check`), giữ nguyên id/job_hosts/job_events — vì `CHECK (kind IN ('scan','patch'))` không ALTER được |
| Checkpoint | `ansible/patch.yml`, `app/checkpoints.py`, helper `checkpoint` | sau `tasks/common.yml` (chờ lock + apt-get update), **trước mọi thay đổi gói**: tar `/etc` → `fetch` về `data/checkpoints/<job>/<host>/etc.tar.gz` (thư mục 0700) → helper in marker `{"kind":"checkpoint"}` gồm manifest `name=version`, **thời điểm unpack từng gói** (mtime `/var/lib/dpkg/info/<pkg>.list`), danh sách gói "auto", kernel trong `/boot` + kernel đang chạy, timestamp `YYYYMMDDTHHMMSSZ`. Checkpoint lỗi → host dừng, chưa đụng gì |
| Rollback planning | `app/rollback.py` | preview hoàn toàn phía server (checkpoint manifest + `changed_pkgs` của patch job), không chạy Ansible. Phân loại: `downgrade`, `reinstall` (gói bị patch gỡ), `excluded` (glob `rollback_exclude`), `kernel` (không đụng), `new` (patch mới cài, giữ nguyên), `invalid`. Cảnh báo: job sau đã đổi host, job đang chạy trên host, patch fail trên host, thiếu install time, quá nhiều snapshot |
| Rollback playbook | `ansible/rollback.yml`, helper `rollback-plan` / `rollback-check` | xem README; snapshot source tạm ở `/etc/apt/sources.list.d/ansipatch-rollback-<job>.sources`, bị xoá ở cả nhánh thành công, `rescue` và `always` |
| Reboot job | `ansible/reboot.yml`, helper `status` | module `reboot` (timeout = setting `reboot_timeout`), sau đó báo kernel + reboot-required; chỉ cập nhật facts của host (`apply_host_facts`), **không** đụng pending updates; chạy được cả apt lẫn dnf |
| API | `app/routes/jobs.py`, `app/models.py` | `GET /api/jobs/{id}/rollback-preview[?host_id=]`, `POST /api/jobs/{id}/rollback`, `GET /api/checkpoints/{id}/etc` (tải archive /etc), `POST /api/jobs` nhận `kind: reboot` (bỏ qua tham số patch); job detail patch có `checkpoints`, `rollbacks`, `rollback_available/_reason`; job rollback có `source_job` |
| Settings | `app/db.py`, `app/models.py` | `rollback_exclude` (mặc định `postgresql*, mysql*, mariadb*`, validate ký tự glob), `checkpoint_retention_days` (90), `reboot_timeout` (600) |
| Retention | `app/scheduler.py` `run_housekeeping()` | job cũ → xoá cả `data/jobs/<id>` và `data/checkpoints/<id>`; checkpoint cũ hơn `checkpoint_retention_days` → xoá row + archive + thư mục rỗng |
| UI | `static/app.js`, `style.css` | nút **Rollback...** trên trang patch job (disable + tooltip lý do), modal preview (badge đỏ "excluded - stateful", 6 cảnh báo cố định, chọn host, restart services, reboot policy, serial, dry run) + hộp xác nhận lần 2; panel "Checkpoints & rollbacks" (snapshot ID, số gói, kernel, tải /etc); rollback job link ngược về patch job. Reboot: nút trên host detail, icon trên bảng hosts/dashboard, "Reboot selected", nút trong tile "Reboot required" (liệt kê host + hỏi trước), kind Reboot trong New job |

## 8. Kiểm chứng giả định thiết kế (đo thật, không chạy trên lab)

Thiết kế §4 dùng **1 timestamp = lúc checkpoint** cho `apt update --snapshot <ts>`. Đo trực tiếp `snapshot.ubuntu.com` (qua proxy FPT, từ máy dev):

| Index | `curl` có trong index |
|---|---|
| `20261001T000000Z` noble-updates / noble-security | chỉ `8.5.0-2ubuntu10.15` |
| `20261116T000000Z` noble-updates / noble-security | chỉ `8.5.0-2ubuntu10.16` |

Mỗi pocket chỉ giữ **1 version/gói** (5337–7180 gói/index, chỉ 7–9 gói có >1 version). Gói nào patch nâng thì lúc checkpoint bản mới **đã** được publish (nên mới là pending) → snapshot tại thời điểm checkpoint **không còn** bản cũ → `apt-get install pkg=old` sẽ báo "Version not found" cho gần như mọi gói. Ví dụ: `.97` cài `curl 10.15`, có bản `10.16` → snapshot 16/11 chỉ có `10.16`.

Đã đo thêm: timestamp bất kỳ trả về bản publish gần nhất ≤ ts (hỏi `…T101500Z` → index `07:15:57`); trước 03/2023 → 404; `ubuntu-ports` → 401 (snapshot chỉ dùng được cho amd64/i386).

## 9. Sai khác so với thiết kế / brief (v2)

| # | Brief / thiết kế | Đã làm | Lý do |
|---|---|---|---|
| 1 | `apt-get update --snapshot <ts checkpoint>` | Mỗi gói lấy từ snapshot **lúc bản cũ được cài** (mtime `.list` trong checkpoint; các lần unpack cách nhau ≤15 phút = 1 lần chạy apt = 1 snapshot, lấy mốc sớm nhất, kẹp trong [2023-03-01, ts checkpoint]). Thêm **deb822 source tạm** (1 stanza/snapshot, chỉ `-updates`/`-security`) song song với source thường thay vì `--snapshot` | Mục 8: `--snapshot <ts checkpoint>` không chứa bản cũ. Nhiều snapshot cần nhiều source; source thường vẫn giữ bản pocket release. Chỉ thêm snapshot cho gói **không còn** trong index thường (kiểm bằng `apt-cache madison`). `ts_snapshot` của checkpoint vẫn lưu, dùng làm mốc khi không biết install time |
| 2 | Manifest bằng `dpkg-query -W -f '${Package}=${Version}'` | `${binary:Package}\t${Version}\t${db:Status-Abbrev}` rồi lọc trạng thái installed, xuất `name=version` (gói arch ngoại giữ `:i386`) | `${Package}` liệt kê cả gói `rc` (đã gỡ còn config) và gộp tên multi-arch → diff sai. Định dạng lưu vẫn là `name=version` |
| 3 | Phạm vi rollback | Chỉ các gói **patch job đó đã đổi** (`changed_pkgs`), lúc chạy diff lại với version thực tế (gói đã về đúng bản checkpoint thì bỏ qua) | Đúng §4.1 ("chỉ các gói job đó đã đổi"); diff toàn manifest sẽ hạ cả thay đổi của job khác |
| 4 | Dry-run patch cũng chụp checkpoint | Có chụp + fetch + ghi manifest, nhưng **xoá file /etc archive** ngay sau khi nhận (giữ size) | Dry-run không đổi gì nên không có gì để khôi phục; UI mặc định dry-run → 7 host × ~3–5 MB × mỗi lần dry-run × 90 ngày có thể vài GB trên `.97` (~15 GB trống). Đường đi vẫn được test đầy đủ |
| 5 | Restart service sau rollback (§4 bước 3) | Option `restart_services` (mặc định bật) chạy `needrestart -r a -l`; thêm reboot policy + dry run (apt simulation trên host) cho rollback | Không restart thì service vẫn chạy thư viện bản mới trong RAM. Lúc `apt-get install` vẫn `NEEDRESTART_SUSPEND=1` như patch để không restart giữa chừng |
| 6 | — | `--no-remove --no-install-recommends`, simulation bắt buộc trước khi cài, khôi phục cờ "auto" (`apt-mark auto`) | Downgrade không được gỡ gói ngầm; `apt-get install pkg=ver` đánh dấu gói thành manual → autoremove sau này sẽ sai |
| 7 | Từ chối host dnf | Từ chối dnf **và** apt không phải Ubuntu (Debian) + host không có checkpoint/đã xoá; chọn host tường minh có host không hợp lệ → 400 liệt kê từng host; không chọn → rollback các host hợp lệ, trả `skipped` kèm lý do | snapshot.ubuntu.com chỉ có Ubuntu. Ở cả playbook cũng assert `pkg_mgr == apt` và `distribution == Ubuntu` |
| 8 | — | Endpoint tải `/etc` archive | §3 cần "đối chiếu/khôi phục tay"; không có endpoint thì phải SSH vào server |
| 9 | Reboot job: "reboot_timeout từ settings hoặc 600" | Setting `reboot_timeout` (600) áp dụng cho reboot job **và** reboot policy của patch/rollback | 1 nút chỉnh duy nhất. **Lưu ý:** patch v1 hard-code 1200 s → nay mặc định 600 s (đổi trong Settings nếu host reboot chậm) |
| 10 | — | Fail message của `rollback.yml` kèm stderr của helper | Task `fail` cuối cùng ghi đè lỗi của host; không kèm stderr thì mất lý do thật (vd "version not found") |
| 11 | — | Schedules không có kind `reboot`/`rollback` | Không có trong yêu cầu; reboot định kỳ không an toàn nếu không có người theo dõi |

## 10. Kiểm thử (v2)

### 10.1 pytest — **157 passed** (97 cũ + 60 mới; Python 3.12, Windows, PyYAML 6.0.3 cho test playbook — không có PyYAML thì 4 test playbook tự skip)

| File | Số test | Nội dung |
|---|---|---|
| `test_checkpoints.py` (mới) | 14 | lọc marker không tin cậy (tên `-x`, tên có dấu cách, ts sai), path archive không thoát khỏi `checkpoints/`, lưu/ghi đè/cascade, pipeline runner (marker checkpoint không bị coi là scan, dry-run xoá archive), **migration DB v1 → v2** (giữ dữ liệu, FK cascade/SET NULL còn hoạt động, idempotent) |
| `test_rollback.py` (mới) | 20 | glob loại trừ + validate, nhận diện kernel, phân loại gói, gán snapshot (gộp 1 lần chạy apt, không nối chuỗi qua khoảng trống, kẹp 2023-03/ts), preview từng host (dnf/Debian/không checkpoint/không có gì/host bị xoá/cảnh báo job sau), từ chối job dry-run/scan/đang chạy, **trạng thái rollback job** (changed/ok/failed → partial; dry-run → success), **trạng thái reboot job** + không xoá pending updates, extravars, **retention** checkpoint + job |
| `test_api_v2.py` (mới) | 9 | preview, **từ chối host dnf** (400, không queue job), tạo rollback + link 2 chiều + plan lưu theo host, từ chối dry-run/scan, "nothing to roll back", tải /etc (404 khi không có, chặn path escape, 401 khi logout), **validate params reboot** (bỏ qua tham số patch), tạo reboot job qua API, settings v2 |
| `test_helper.py` | +10 | install time từ `.list`, render deb822 snapshot, `madison`, phát hiện "Version not found", validate targets, `/boot` kernels, lệnh `checkpoint`/`rollback-plan` (chỉ thêm snapshot cho bản không còn trong index; arm64 không có fallback)/`rollback-check`/`status` |
| `test_runner_async.py` | +3 | qua fake ansible-runner: patch nhận `checkpoint_dir`, reboot job (`reboot.yml`, forks = serial), rollback job (`rollback.yml`, plan theo tên inventory hiện tại kể cả khi host đổi tên, không có kernel/postgresql) |
| `test_playbooks.py` (mới) | 4 | YAML parse; checkpoint trước mọi task nâng gói; thứ tự simulation → downgrade → xoá source → apt-get update → report; source tạm bị xoá ở rescue + always; reboot báo sau khi reboot (tự skip nếu không có PyYAML) |

### 10.2 Smoke test UI (headless Brave, fake ansible-runner, 4 host gồm 1 dnf)

scan → nút trong tile "Reboot required" (liệt kê 4 host) → reboot job success → host detail → New job (kind Reboot) → patch thật → panel checkpoints → **Rollback preview** (host dnf bị disable, badge đỏ `excluded - stateful`) → xác nhận → rollback job success, link 2 chiều → settings (pattern sai bị từ chối). **0 lỗi JS**, không có chữ `null`/`undefined` lạc. Sửa 1 lỗi: icon download trong bảng checkpoints không có kích thước (to cả ô).

### 10.3 Chưa kiểm được

- Không chạy ansible thật (Windows, đúng brief). Đã đối chiếu snapshot.ubuntu.com thật (mục 8) nhưng **chưa** chạy `rollback.yml` trên host → các điểm cần xác nhận khi lên lab: `apt-cache madison` liệt kê bản từ source snapshot; `apt-get -s` báo **tất cả** version thiếu (không chỉ cái đầu); `needrestart -r a -l` không hỏi; `fetch` với become trên file root 0600.

## 11. Checklist đưa v2 lên lab (khi user cho phép)

1. Backup `data/ansipatch.db` trên `.97` (migration rebuild bảng `jobs` — đã test, nhưng backup trước).
2. Copy code, `sudo systemctl restart ansipatch`; Settings → kiểm tra `rollback_exclude`, `reboot_timeout`.
3. Patch **dry-run** 1 host → console phải có dòng `checkpoint …: N packages … (dry run: archive verified and discarded)`.
4. Patch thật 1 host ít quan trọng (vd `.93`), reboot = never → **Rollback… → dry run** trước (kiểm snapshot + simulation trên host) → rollback thật → so `apt policy curl` với checkpoint.
5. Sau rollback: host phải không còn file `/etc/apt/sources.list.d/ansipatch-rollback-*.sources`.
6. Reboot job: thử 1 host có badge reboot-required (không chọn `.97` — chính là server AnsiPatch).

---

# v2.1 — Tên job + Host groups có đăng ký (17/11/2026)

**Triển khai:** Opus 5.5 theo yêu cầu bổ sung (user duyệt). ~~Chưa deploy~~ → *đã deploy 17/11 06:49 (backup `ansipatch.db.v2.bak`), xem DEPLOY-20261116.md*. Phiên bản app `2.1.0`, schema "v3".

## 12. Đã làm

| Phần | File | Ghi chú |
|---|---|---|
| Tên job | `app/jobnames.py` (mới), `app/db.py`, `app/models.py`, `app/routes/jobs.py`, `app/runner.py` | cột `jobs.name`; `name` tuỳ chọn trên `POST /api/jobs` và `POST /api/jobs/{id}/rollback` (gộp khoảng trắng, ≤100 ký tự, dài hơn → 422, rỗng → tự đặt). Tên tự đặt: `Security patch · lab-netbox`, `Scan · all hosts`, `Patch (3 pkgs) · lab +2 hosts`, `Full patch (dry run) · 3 hosts`, `Rollback of #6 · lab-netbox`, `Reboot · 2 hosts`. Job do schedule chạy: tên schedule (thêm loại job nếu tên schedule không nhắc tới, vd `Nightly · Security patch`). `GET /api/jobs?q=` tìm theo tên hoặc `#id` |
| Migration tên | `app/db.py` | DB v2: `ALTER TABLE jobs ADD COLUMN name` (default hằng số nên ALTER được); DB v1: có sẵn trong bản rebuild. Sau đó **backfill** tên tự đặt cho mọi job cũ (lấy host từ `job_hosts`, kể cả host đã bị xoá) |
| Host groups | `app/routes/groups.py` (mới), `app/db.py`, `app/models.py`, `app/routes/hosts.py`, `app/routes/schedules.py` | bảng `host_groups` (`groups` là từ khoá SQL nên đổi tên bảng); gán host vẫn lưu ở `hosts.groups`. Backfill từ nhãn đang có trên host (mỗi lần khởi động, idempotent). `GET/POST/PUT/DELETE /api/groups`; rename cập nhật host + schedule; delete gỡ khỏi mọi host và trả về schedule còn trỏ tới. `POST/PUT /api/hosts` → 400 `unknown group(s): …`. `POST /api/hosts/bulk-groups` (thêm/bớt, chỉ group đã có, all-or-nothing). INI import tự tạo group của `[section]` và option "Add every host to group", trả `groups_created`. Schedule trỏ tới group không còn tồn tại → `missing_groups` (badge đỏ trên trang Schedules) |
| UI | `static/app.js`, `style.css` | modal New job có ô **Name** (placeholder = tên tự đặt, cập nhật trực tiếp theo loại/chế độ/target); danh sách job, dashboard, lịch sử host hiển thị tên cạnh `#id`; tiêu đề trang job = tên + `#id`; ô tìm kiếm trên trang Jobs; modal rollback có ô Name. Hosts: nút **Groups** (tạo/sửa/xoá, số host, schedule liên quan; hộp xác nhận xoá ghi số host + cảnh báo schedule), nút **Group** cho nhiều host (chọn group có sẵn để thêm/bớt + nút "Create group"), form host dùng checkbox group có sẵn + "Create group" thay ô text tự do |

## 13. Sai khác / quyết định

| # | Yêu cầu | Đã làm | Lý do |
|---|---|---|---|
| 1 | "`name` trong luồng ScheduleIn params" | Không thêm `name` vào params; job do schedule chạy lấy tên schedule. `ScheduleIn.name` giờ được trim/gộp khoảng trắng, chỉ khoảng trắng → 422 | Schedule đã có tên riêng; đưa `name` vào `JobParams` sẽ trộn tên với target và lọt vào "Run again" |
| 2 | Bulk group: frontend gọi PUT từng host hoặc endpoint | Endpoint `POST /api/hosts/bulk-groups`, 1 transaction | PUT gửi lại toàn bộ bản ghi host → có thể đè thay đổi đồng thời; endpoint all-or-nothing (id lạ → 404, không đổi gì) |
| 3 | Bảng `groups` | Tên bảng `host_groups` | `GROUPS` là từ khoá SQLite (window frame) |
| 4 | Xoá group đang được schedule dùng | Cho xoá sau khi cảnh báo; schedule bị gắn cờ `missing_groups` (không tự sửa params của schedule) | Đúng yêu cầu "flag hoặc cảnh báo"; tự xoá target có thể biến schedule thành rỗng âm thầm |
| 5 | Schedule tạo với group chưa có | Vẫn cho tạo (chỉ gắn cờ) | Giữ hành vi v1 (test cũ `test_schedules` tạo schedule cho group `lab` chưa tồn tại) |
| 6 | "Existing tests must stay green" | **Sửa 1 test v1** `test_api.py::test_hosts_crud_and_import`: tạo group `lab`/`netbox` trước khi gán, thêm assert 400 cho group chưa tạo | Hành vi đổi theo yêu cầu của user (host API phải từ chối group lạ) — test cũ gán group chưa đăng ký |
| 7 | — | Lớp DB (`create_host`/`update_host`/bulk) luôn tự đăng ký nhãn vào `host_groups` | Giữ bất biến "nhãn trên host ⊆ registry" kể cả khi gọi DB trực tiếp (import, test); chính sách "chỉ group có sẵn" nằm ở API |

## 14. Kiểm thử (v2.1)

- **pytest: 193 passed** (157 của v2 + 26 `test_jobnames.py` + 10 `test_groups.py`). `test_bulk_groups.py` (4 test, viết trước khi đổi thiết kế) đã gộp vào `test_groups.py`.
- `test_jobnames.py`: 12 case tên tự đặt (đủ các ví dụ yêu cầu), tên schedule, cắt 100 ký tự, `clean_name`, DB (tên tự đặt/tự nhập/schedule, search kể cả `%`/`_` literal), **migration v2→v3 backfill** (DROP COLUMN rồi mở lại), API nhận/trim/từ chối (>100 → 422, số → 422), rollback có tên, tên schedule → job.
- `test_groups.py`: backfill registry từ nhãn host, rename/delete ở DB (host + schedule đi theo), bulk all-or-nothing, validate `GroupIn`/`BulkGroupsIn`, CRUD API (409 trùng, 404), xoá group → gỡ khỏi host + trả schedule + cờ `missing_groups`, host API từ chối group lạ, bulk từ chối group lạ, import tự tạo group.
- Smoke UI headless (0 lỗi JS, không có chữ `null` lạc): placeholder tên tự đặt đổi theo loại job; tên tự nhập được trim; header/list/dashboard/tìm kiếm; Groups modal tạo/sửa, bulk thêm `web-tier` + tạo `dmz` + bỏ `lab`, form host tạo `rhel` bằng Enter, xoá `dmz` → hộp xác nhận ghi "2 host(s)" + schedule "DMZ scan" → badge `missing group: dmz` trên Schedules.

---

# v2.2 — Package search + sửa lỗi rollback job #12 (17/11/2026)

**Triển khai:** Opus 5.5 theo [PACKAGE-SEARCH-DESIGN.md](PACKAGE-SEARCH-DESIGN.md) + báo lỗi rollback production job #12. ~~Chưa deploy~~ → *đã deploy 17/11 07:39 (backup `ansipatch.db.v3.bak`) + restart lần nữa 07:50 sau khi sửa `routes/packages.py`, xem DEPLOY-20261116.md*. Phiên bản `2.2.0`, schema "v4".

## 15. Package search (đã làm)

| Phần | File | Ghi chú |
|---|---|---|
| Thu thập inventory | `ansible/tasks/packages.yml` (mới), helper `dump-packages`, `scan.yml`, `patch.yml`, `rollback.yml` | helper ghi `dpkg-query -W` / `rpm -qa` ra file (dòng header `# ansipatch-packages 1 apt|dnf`) → `fetch` về `data/jobs/<job>/packages/<host>.tsv`. **Không** đi qua marker. Patch/rollback: chạy **sau reboot**, trước "Report result". Dump/fetch lỗi → chỉ là warning (`ignore_errors`), inventory cũ giữ nguyên. Reboot job không refresh (không đổi gói) |
| Ingest | `app/packages.py` (mới), `app/runner.py` | runner nhận event `runner_on_ok` có `res.dest` = đúng `<packages_dir>/<host>.tsv` (khớp path, không dựa tên task) → parse → `replace_installed_packages` (1 transaction) → xoá file. File rỗng/không có header → **không** xoá inventory cũ |
| Schema v4 | `app/db.py` | bảng `installed_packages(host_id, name, version, arch, UNIQUE(host_id,name,arch))` + index `(name)`, `(host_id)`; `hosts.last_pkg_sync_at`; `pending_updates.base_name` (+ index, backfill). `NULL last_pkg_sync_at` = "no data", không phải "not installed" |
| API | `app/routes/packages.py` (mới) | `GET /api/packages` (aggregate SQL GROUP BY, ≥2 ký tự, substring không phân biệt hoa thường, glob `*`/`?` → LIKE có neo, `name:arch` → base name, exact match lên đầu, phân trang), `GET /api/packages/{name}` (từng host: version theo arch, bản chờ, security, repo, độ tươi), `GET /api/hosts/{id}/packages` (tab Installed) |
| UI | `static/app.js`, `style.css` | menu **Packages** (ô search lớn, scope, bảng gộp: số host cài, phân bố version mới→cũ, pending/security, bản mới nhất; callout host "no data" + nút Scan them); trang gói (tiles, phân bố version, bảng host có checkbox — host có bản chờ được chọn sẵn; **Patch this package on selected hosts** mở modal patch sẵn mode=packages; **Scan selected hosts**); trang host có tab **Installed** (lazy, search riêng, load more) |

### Sai khác / quyết định (package search)

| # | Thiết kế | Đã làm | Lý do |
|---|---|---|---|
| 1 | `UNIQUE(host_id,name,arch)` | Giữ nguyên; gói rpm install-only (kernel 2 bản cùng name+arch) gộp version `"v1, v2"` (sắp theo version) | Theo đúng quy ước sẵn có (`current_version` của dnf trong helper); không gộp thì vi phạm UNIQUE |
| 2 | Join pending ↔ installed theo tên | Thêm cột `pending_updates.base_name` (bỏ `:arch` apt, `.arch` dnf), backfill khi migrate | Tên pending dnf là `openssl-libs.x86_64`, apt ngoại arch `libfoo:i386` — không join được với `installed_packages.name` |
| 3 | `max_new_version` | So sánh version kiểu dpkg (epoch, `~`, revision) viết trong `app/packages.py`, không dùng `MAX()` SQL | `MAX` so chuỗi: `10.9` > `10.16` → sai |
| 4 | API trả list | `GET /api/packages` trả object `{items, total, hosts_total, hosts_no_data}` | Cần `total` để phân trang và danh sách host "no data" |
| 5 | Định dạng rpm `%{NAME} %{VERSION}-%{RELEASE} %{ARCH}` | Tab-separated + epoch (`%|EPOCH?{%{EPOCH}:}:{}|`) | Một parser cho cả apt/dnf; giữ epoch như phần còn lại của tool |
| 6 | — | Thêm `GET /api/hosts/{id}/packages` | Tab Installed (thiết kế mục 5.4) cần endpoint riêng có search + phân trang |

## 16. Sửa lỗi rollback production job #12 (lab-grafana)

**Hiện tượng:** 68 gói cần hạ; 60 bản đã bị gỡ khỏi mirror → lấy từ snapshot.ubuntu.com OK; 7 bản base-release (libx11 2:1.8.7-1build1, sg3-utils, libbrotli1, libmspack0t64…) "vẫn còn trên mirror" nên được lấy từ mirror thường. Hôm đó DNS của `nova.clouds.archive.ubuntu.com` trỏ về mirror chết của ISP (118.70.7.230) → 404 cả pool lẫn Release → `apt-get install` hỏng ở bước tải (atomic, 0 gói đổi). `apt-get -s` vẫn pass vì simulation không tải gì. `apt-get update` đầu job cũng đã báo lỗi (warning) — dấu hiệu mirror hỏng.

**Gốc lỗi trong code:** helper `rollback-plan` dùng `apt-cache madison` để quyết định bản nào "còn trên mirror thường" → không thêm snapshot cho các bản đó. (Server vốn đã gán snapshot cho mọi gói.)

| Sửa | File |
|---|---|
| Bỏ nhánh "mirror thường": **mọi** bản cũ lấy từ snapshot.ubuntu.com (bỏ `apt-cache madison`, `missing`). Action thiếu snapshot / arch không phải amd64-i386 / không có codename → dừng host trước khi đổi gì | helper `plan_rollback`, `cmd_rollback_plan` |
| Universe chỉ-snapshot ở `/var/tmp/ansipatch-<job>-apt/` (0755 cho user `_apt`): `-o Dir::Etc::SourceList=<file rỗng>`, `Dir::Etc::SourceParts=<dir chỉ có snapshots.sources>`, **`Dir::State::Lists=<lists riêng>`**, `Dir::Cache::pkgcache=`/`srcpkgcache=` (rỗng = không ghi cache chung) cho cả `apt-get update`, simulation (`ANSIPATCH_APT_OPTS`), `--download-only` và install. Không ghi gì vào `/etc/apt` | `rollback.yml`, helper `cmd_rollback_check` |
| Stanza snapshot: `-updates` cho mọi snapshot; **pocket release** (`noble`) đúng 1 lần trong snapshot mới nhất; bỏ `-security` (Ubuntu copy mọi bản security sang `-updates` — số đo 16/11: curl 10.15/10.16 có mặt đồng thời ở cả hai) | helper `snapshot_sources` |
| `apt-get update` mirror thường sau rollback: `failed_when: false` + warning nhẹ; rescue **bỏ** bước update (index thường không bị đụng) → hết lỗi thứ hai gây hoảng | `rollback.yml` |
| "Mark host failed": tên task + 6 dòng stderr đầu (vd `E: Failed to fetch … 404`) thay vì cắt đuôi chuỗi | `rollback.yml` |
| Dry run rollback giờ chạy thêm `apt-get install --download-only` trong universe snapshot → bắt được đúng loại lỗi của job #12 trước khi chạy thật | `rollback.yml` |
| Preview từ chối host có checkpoint arch ≠ amd64/i386; cảnh báo cố định cập nhật ("chỉ snapshot.ubuntu.com, ~20 MB package lists/host") | `app/rollback.py` |

**Quyết định thêm ngoài brief (lý do):** đặt `Dir::State::Lists` riêng — nếu chỉ đổi SourceList/SourceParts thì `apt-get update` với bộ source khác sẽ **xoá** list file của mirror thường trong `/var/lib/apt/lists` (dọn list không thuộc source hiện tại) và ghi đè `pkgcache.bin`; khi mirror hỏng như hôm đó, bước "restore" cũng hỏng → host mất index. Với lists riêng, index thường không bị đụng nên "restore" chỉ còn là refresh tuỳ chọn.

## 17. Kiểm thử (v2.2)

- **pytest: 247 passed** *(review 25/11: thực tế trên lab 246 passed + 1 failed — `test_search_exact_first_glob_scope_pagination` còn đòi `q` rỗng → 422 trong khi code (docstring `routes/packages.py`) cố ý cho `q` rỗng → 200; bản trong workspace đã sửa test, đếm lại ở §22)* = 193 của v2.1 + 47 `test_packages.py` + 4 `test_playbooks.py` + 1 `test_runner_async.py` + 2 `test_rollback.py` (`test_helper.py` giữ 20: test madison được thay bằng test "không còn nhánh mirror thường"). Test cũ được **sửa** theo hành vi mới: `test_helper` (snapshot_sources, plan_rollback không còn `available/missing`, rollback-plan/check), `test_playbooks::test_rollback_playbook_order_and_cleanup`.
- `test_packages.py`: parse dump apt (status `ii/hi/rc`, multi-arch, tên/version độc bị loại) + dnf (CRLF, epoch, gpg-pubkey, kernel nhiều bản gộp), file lạ/không header bị bỏ, `base_package_name`, glob→LIKE + escape `%`/`_`, validate query, so sánh version (12 case), replace per host (atomic, cascade), base_name pending, **migration v3→v4** (DROP rồi mở lại), ingest qua event fetch (đúng path mới nhận; file /etc archive, file host khác, file rỗng bị bỏ qua và **không** xoá inventory), extravars, helper `dump-packages`, API search (aggregate, exact-first, case-insensitive, glob, scope, phân trang, 422), detail (multi-arch, no-data host, `name.arch`/`name:arch`), tab host.
- Job #12: `test_rollback::test_every_actionable_item_gets_a_snapshot` (cả bản base-release, ≥ 2023-03-01), từ chối arm64; `test_helper::test_plan_rollback_has_no_normal_mirror_branch`, `rollback-plan` không gọi `apt-cache madison`, mọi action đều có snapshot, arm64/thiếu snapshot → dừng; `rollback-check` dùng `ANSIPATCH_APT_OPTS`; `test_playbooks`: update/simulation/download/install đều có `ansipatch_rb_apt_opts`, `Dir::State::Lists` riêng, không còn `/etc/apt`, rescue không chạy apt-get, fail message dùng `stderr_lines`.
- Smoke UI headless (0 lỗi JS): search "ssl" trước scan (callout 4 host no data) → Scan them → aggregate (libssl3t64 3 host, multi-arch gộp), glob `libssl*`, scope pending, trang `curl` (host có bản chờ chọn sẵn, modal patch prefill mode=packages + packages=curl + đúng host), `libstdc++6` (ký tự `+` trong URL), tab Installed của host dnf (kernel 2 version gộp, lọc `kern`). Sửa 2 lỗi hiển thị (tiêu đề gói bị thu nhỏ vì class `mono`; version dài trong tile bị gãy giữa số → `<wbr>` sau `-`/`.`).
- **Lưu ý thay đổi đồng thời:** trong lúc làm, `quickScan()` trong `static/app.js` đã có thêm hộp xác nhận "Run scan?" (không phải thay đổi của phiên này) — giữ nguyên, các nút "Scan them"/"Scan selected hosts" dùng luôn hộp này.

## 18. UI: phân trang thống nhất + toolbar dính (17/11/2026)

Dùng helper `makePager` (của coordinator) cho mọi danh sách còn lại; thêm `pager.slice(rows)` cho phân trang phía client (giữ trang khi tự refresh, tự lùi trang khi danh sách ngắn lại) và class `page-size` cho ô "N / page".

| Danh sách | Cách làm |
|---|---|
| Hosts | client-side 50/trang; search/filter/group → về trang 1; refresh 20 s giữ trang. Checkbox đầu bảng = **trang đang xem**; link "select all N matching" (khi trang đã chọn hết) + "clear"; lựa chọn (Set id) giữ khi lật trang/lọc |
| Host: pending updates | client-side 50/trang, lựa chọn gói giữ khi lật trang |
| Host: job history | trước là widget 10 job gần nhất → nay "Job history" đầy đủ, phân trang **phía server** qua `/api/jobs?host_id=` (API có sẵn), 10/trang, giữ trang khi refresh |
| Schedules | client-side + toolbar mới (số schedule, số đang bật, số trỏ group đã xoá) |
| Groups dialog | client-side 25/trang |
| Trang gói (bảng host) | client-side 50/trang, chọn-tất-cả theo trang + "select all N" như Hosts |
| Không phân trang (đúng yêu cầu) | bảng host của job detail, console, widget top-N dashboard, danh sách trong modal rollback/job |

**Toolbar dính:** `stickyToolbar(toolbar, container, ctx)` — toolbar `position: sticky; top: 0` (nền `--panel`, z-index trên `th`), chiều cao đo bằng `ResizeObserver` ghi vào `--list-toolbar-h` của container; `.sticky-list th { top: var(--list-toolbar-h) }` nên header bảng dính ngay dưới toolbar (cả khi toolbar xuống 2–3 dòng). Áp cho Hosts, Jobs, Packages, Schedules, 2 tab của host (Pending/Installed); observer ngắt khi rời trang.

**Kiểm:** pytest 247 passed (không đổi). Smoke headless trên dữ liệu đủ nhiều trang (120 host, host 130 update + 15 job, 60 schedule, 60 group, gói trên 70 host): 27 check phân trang (lựa chọn qua trang, select-all theo trang/toàn bộ, lọc về trang 1, giữ trang sau auto-refresh 20 s, 200/trang ẩn thanh, từng danh sách) + kiểm toolbar dính: toolbar top = 0 và `th` sát mép dưới toolbar (gap 0 px) ở 1440 px, ở 900 px (toolbar 3 dòng) và sau khi resize lại; 0 lỗi console.

**Ghi nhận (không sửa):** ở bề rộng 761–1100 px bảng Hosts rộng hơn panel và tràn sang phải (`.table-wrap` chỉ cuộn ngang dưới 760 px theo thay đổi CSS của coordinator — cần để `th` sticky theo cửa sổ).

### Chưa kiểm được trên host thật (Windows, không chạy ansible)
`Dir::Cache::pkgcache=` rỗng tắt cache file; `apt-get update` tự tạo `lists/partial` + chown cho `_apt` (playbook đã tạo sẵn 0755); hook `APT::Update::Post-Invoke` (command-not-found) chạy bình thường với lists riêng. Lên lab: chạy **dry run** rollback trước — giờ nó tải đủ .deb từ snapshot, xác nhận đường mạng/proxy.


---

# v2.3 — 25/11/2026: sửa lỗi theo review toàn diện

**Triển khai:** Opus 5.5 theo [REVIEW-20261125.md](REVIEW-20261125.md) §6 (đúng thứ tự 1→5) + [ROLLBACK-SNAPSHOT-HINTS-DESIGN.md](ROLLBACK-SNAPSHOT-HINTS-DESIGN.md). **Đã deploy** lên `.97` lúc 06:27 25/11 ([DEPLOY-20261116.md](LAB-DEPLOY-LOG.md) mục v2.3.0). Phiên bản `2.3.0`, schema **v5** — lần đầu `PRAGMA user_version` có giá trị thật (= 5).

## 19. Đã làm

| # | Mục (review) | File | Ghi chú |
|---|---|---|---|
| 1 | **Rollback chọn snapshot bằng "gợi ý đã kiểm chứng"** (P1, §2.1) | `app/db.py`, `app/checkpoints.py`, `app/rollback.py`, `app/launchpad.py` (mới), `app/runner.py`, `app/models.py`, helper, `static/app.js`, `style.css` | Bảng `snapshot_hints` + `db.upsert_snapshot_hints` (luật ưu tiên viết trong `ON CONFLICT … DO UPDATE … WHERE`). Ghi hint: lưu checkpoint → `install-time` (clustering trên **toàn bộ** install time của checkpoint, hàm thuần `cluster_starts`/`install_time_hints`); host rollback `changed` / dry-run `ok` → `verified`; preview tra Launchpad thành công → `launchpad`; migration v5 backfill từ mọi checkpoint + mọi rollback thành công. `assign_snapshots(items, install_times, ts, hints)`: verified > launchpad > install-time (mốc sớm nhất giữa run trên host này và hint). Launchpad: stdlib `urllib` + `ProxyHandler` (HTTPS_PROXY của tiến trình), 8 s/request, ≤ 8 luồng, ngân sách 15 s/preview, chỉ hỏi bản chưa có hint verified/launchpad. Setting `snapshot_lookup` (`launchpad` mặc định / `off`) ở DB, `SettingsIn`, trang Settings (nhóm *Checkpoints & rollback*). Item preview có `snapshot_source`; modal rollback hiện badge (verified xanh lá, launchpad xanh dương, install time xám) + tooltip. Warning host: `N package(s) rely on the install time only (not verified)…`, `Launchpad not reachable: N package(s) rely on install time only`. Helper `rollback-check`: `not found in snapshot <ts>: pkg=ver, … - the version exists in the Ubuntu archive at another date; AnsiPatch could not determine when (enable Settings > Snapshot lookup, or add them to Rollback exclusions / downgrade by hand)`, gom theo snapshot |
| 2 | **Đổi tên host khi job queued + FK** (§2.2, §2.9) | `app/db.py`, `app/runner.py` | `db.prepare_job_hosts(job_id)` lúc job bắt đầu: khớp `job_hosts` ↔ `hosts` **theo `host_id`**; host đã xoá → `failed "host was deleted"`; host đổi tên → `host_name` = tên hiện tại (= tên inventory), đổi 2 bước để hai host hoán đổi tên không vướng `UNIQUE (job_id, host_name)`; log `host renamed while the job was queued: old -> new`. `job_hosts` rebuild (như v1→v2 của `jobs`): `host_id INTEGER REFERENCES hosts(id) ON DELETE SET NULL`, giữ id, host đã xoá trước đó → NULL, `PRAGMA foreign_key_check` |
| 3 | **Dọn thư mục helper sau cancel/timeout** (§2.3) | `ansible/cleanup.yml` (mới), `app/runner.py`, README | Job kết thúc `canceled` hoặc runner `timeout` → `JobRunner._cleanup` (task asyncio riêng, **không** trong `_running` → không chiếm slot) chạy `cleanup.yml` (hosts all, `gather_facts: false`, `ignore_unreachable`, `file state=absent` cho `/var/tmp/ansipatch-<id>` và `-apt`, `ignore_errors`) qua `ansible_runner.run_async` trong `data/jobs/<id>/cleanup/` với inventory copy riêng, forks = số host (≤ 25), timeout 120 s. Event `ansipatch_cleanup`: `cleanup: helper directories removed on N host(s)` / `cleanup: could not clean up N host(s) - host: lỗi …`. Không bao giờ đổi status job |
| 4a | Modal Schedule chỉ scan/patch (§2.5) | `static/app.js` | `jobForm({kinds})`; schedule truyền `["scan", "patch"]` |
| 4b | Lần vào đầu không hiện "session expired" (§2.6) | `static/app.js` | `boot()` bắt 401 → `showLogin()` trống; `api()` chỉ ghi "expired" khi `state.user` đã có |
| 4c | Cache busting (§2.7) | `app/main.py`, `static/index.html` | `index.html` dùng `?v=__ANSIPATCH_VERSION__`, route `/` thay bằng `__version__` mỗi request; `/static` qua `RevalidatedStaticFiles` → `Cache-Control: no-cache` (ETag → 304) |
| 4d | "Run again" patch luôn dry run (§2.10f) | `static/app.js` | params `dry_run: true`, tiêu đề `Run job #N again - dry run first` |
| 4e | Settings ô số trống (§2.10i) | `static/app.js` | `"<nhãn> must be a number"`, không gửi PUT |
| 4f | Tile dashboard (§2.10a) | `static/app.js`, README | "Last problem job" (failed hoặc partial) |
| 4g | Cancel job đã xong (§2.10b) | `app/runner.py`, `app/routes/jobs.py` | `JobFinished` → 409 `job #N already finished (<status>) - nothing to cancel` |
| 4h | Console thấy thời gian chờ lock (§2.10m) | `ansible/tasks/common.yml` | `register: ansipatch_lock_wait` + task `debug` "Report the apt/dpkg lock wait" |
| 4i | Lỗi ASGI khi rời trang job (§2.10l) | `app/routes/jobs.py` | `finally: ws.close()` nuốt cả `WebSocketDisconnect` |
| 4j | Bảng Hosts tràn ở 761–1100 px (§2.8) | `static/style.css` | `.table-wrap { overflow-x: auto }` tới 1100 px (th không sticky ở dải này), > 1100 px giữ như cũ |
| 5 | Test, docs, version (§2.4, §4) | tests, README, ARCHITECTURE, DEVELOPER-GUIDE, DEPLOY, BACKLOG | `2.3.0` ở `app/__init__.py` + `VERSION` trong `app.js`; WORKLOG §12/§15 sửa "chưa deploy"; DEPLOY dựng lại mục 2.1/2.2; BACKLOG thêm #15 (dò lùi snapshot) và #16 (các điểm §2.10 chưa làm) |

## 20. Sai khác so với design / brief

| # | Design / brief | Đã làm | Lý do |
|---|---|---|---|
| 1 | Design §2: "mọi mốc đều kẹp trong `[2023-03-01, ts_checkpoint]`" | `launchpad`/`install-time` kẹp như vậy; **`verified` dùng nguyên** | `verified` là snapshot đã tải được đúng version đó. Một rollback *sau* checkpoint có thể đã chứng minh mốc muộn hơn `ts_checkpoint`; kẹp về `ts_checkpoint` biến mốc chắc chắn thành mốc chưa kiểm chứng. Snapshot muộn hơn không hại gì (release pocket vẫn nằm trong stanza mới nhất) |
| 2 | Design §3: rollback xong → `verified` cho "các item actionable trong `plan_json`" | Chỉ các item có `(name, to)` nằm trong `changed` host báo về (thật: đã cài; dry run: danh sách sẽ tải) | Gói "already at the checkpoint version" không được tải → chưa chứng minh gì về snapshot của nó. Backfill dùng `changed_pkgs_json` theo cùng luật |
| 3 | Design §4: không nói gì khi Launchpad không tới được | Mọi tra cứu của một preview đều lỗi → **bỏ qua Launchpad 5 phút** (`BACKOFF_S`), item vẫn được đếm "Launchpad not reachable" | Đo trên `.97`: service systemd không có proxy (systemd không đọc `/etc/environment`) → mỗi preview chờ đủ 15 s. Không có backoff thì mỗi lần mở modal đều treo 15 s |
| 4 | Design §5: warning "rely on install time only" cho mọi item nguồn 3 | Không đếm item Launchpad trả lời là **chỉ có ở pocket Release** | Pocket release luôn nằm trong stanza snapshot mới nhất → bản đó tải được bất kể mốc nào; cảnh báo sẽ sai |
| 5 | Design §4: chọn entry Updates/Security | Nhiều entry cùng pocket → lấy publication mới nhất; entry `Deleted`/`Obsolete` không có `date_superseded` → dùng `date_removed` làm cuối cửa sổ; tên `pkg:i386` → hỏi series `/<codename>/i386` | Design không nói; đây là cách đọc an toàn nhất của API |
| 6 | Design: `user_version = 5` cho snapshot_hints; brief mục 2: thêm rebuild `job_hosts` | Gộp cả hai vào **một** bước v5 | Quy ước đang có: 1 schema version / bản (v2 = 2.0, v3 = 2.1, v4 = 2.2); hai bước trong v5 đều idempotent riêng |
| 7 | Brief: cleanup forks = số host | `min(số host, MAX_FORKS=25)` | Giống scan (cũng "forks = số host" nhưng kẹp 25) |
| 8 | Brief: cancel job đã xong → 409 | Cả job đã `canceled` từ trước cũng 409 | Nó cũng đã kết thúc; 200 `{"status": "canceled"}` sẽ gợi ý lần cancel này có tác dụng |
| 9 | Brief deploy bước 1: `cp ansipatch.db … .v4.bak` khi service chạy | **Stop service rồi mới `cp`** (sau đó tar source, giải nén, start) | DB ở WAL mode, lúc đó `ansipatch.db-wal` 4.3 MB → `cp` khi đang chạy có thể thiếu dữ liệu đã commit. Stop → SQLite checkpoint WAL vào file chính → bản copy đủ. Downtime ~1 s, không có job đang chạy |
| 10 | — | Test cũ được sửa theo hành vi mới: `test_api::test_job_runs_and_fails_cleanly_without_ansible_runner` (cancel job đã xong 200 → 409, thêm 404), `test_runner_async::test_cancel_queued_and_running` (giờ có thêm lần chạy `cleanup.yml`), `test_jobnames::test_migration_v2_to_v3_backfills_names` (xoá host với FK tắt + `user_version = 0` — DB v2 thật không có FK, backfill tên chạy trước rebuild v5) | Hành vi đổi có chủ đích |
| 11 | Brief mục 5: sửa `test_packages::test_search_exact_first_glob_scope_pagination` | Bản trong workspace **đã** được sửa trước phiên này (bỏ `{}` khỏi danh sách 422, thêm assert browse `q` rỗng); bản trên server vẫn là bản cũ (md5 khác) → deploy đưa bản sửa lên | Chỉ bổ sung README dòng API Packages |

## 21. Kiểm chứng thật trên lab (25/11, sau deploy)

- **Migration:** `PRAGMA user_version` 0 → **5**, journal không lỗi; `job_hosts` có FK, 131 dòng giữ id, 11 dòng của host giả đã xoá trong review (`api-h1`, `bad`, `lab-ghost`, `web01`, `web02` ở job #22/#33/#35) → `host_id NULL`; `PRAGMA foreign_key_check` rỗng. `snapshot_hints`: 613 `install-time` + 70 `verified` (rollback #14 changed, #39 dry ok, #40 changed; #12/#27/#28 failed bị bỏ).
- **Hint của job #26:** `openssl` / `libssl3t64` `3.0.13-0ubuntu3.15` → `20260926T125410Z` verified (từ rollback #14), `sudo 1.9.15p5-3ubuntu5.24.04.3` → `20260926T125410Z` verified, `tmux 3.4-1ubuntu0.1` → `20260926T125447Z` verified (#40).
- **Preview #26** (`GET /api/jobs/26/rollback-preview`, 45 ms, không gọi Launchpad vì cả 3 gói đã verified): 3 downgrade, tất cả `20260926T125410Z` / `verified`, `snapshots = ["20260926T125410Z"]`; chỉ còn 2 warning "job #38/#40 changed this host after job #26" (đúng). Trước 2.3: cả 3 gói lấy `20261117T010138Z` → job #27/#28 fail.
- **Launchpad API thật** (tiến trình riêng, có `HTTPS_PROXY`): openssl 3.15 → `20260929T184022Z` (khớp số tính trong design), sudo …24.04.3 → `20261007T153843Z`, tmux 3.4-1ubuntu0.1 → `20261021T033808Z`, base-files 13ubuntu10 → chỉ pocket Release; 1.2 s cho 4 gói. **Không proxy** (như service hiện tại): 15.0 s rồi tất cả `failed` → backoff.
- **UI** (Edge headless + CDP, script `uicheck.mjs` trong scratchpad phiên, chỉ đọc — không tạo job, không lưu setting): lần vào đầu ô lỗi trống; tile "Last problem job"; sidebar `AnsiPatch 2.3.0`; modal Schedule chỉ `Scan, Patch`, New job vẫn có `Reboot`; Run again #26 → tiêu đề "…again - dry run first", dry run tick sẵn; modal rollback #26: 3 dòng `20260926T125410Z` + badge `verified` xanh; Settings có select Snapshot lookup (`launchpad`/`off`), xoá ô Max concurrent jobs → "Max concurrent jobs must be a number", 0 lần PUT; Hosts 1000 px: trang không cuộn ngang (`scrollWidth = 1000`), bảng cuộn trong `.table-wrap`; 1440 px như cũ (`overflow-x: visible`). **0 lỗi JS.**
- `curl /` → `style.css?v=2.3.0`, `app.js?v=2.3.0`; `curl -I /static/app.js` → `cache-control: no-cache` + `etag`.

## 22. Kiểm thử (v2.3)

- **pytest: 282 passed** trên `.97` (venv của service, bản copy tạm `~/ansipatch-next`) = 247 + 35 mới. Theo file: api 10, api_v2 11, checkpoints 14, db 16, groups 10, helper 21, ini_import 2, jobnames 26, **launchpad 16** (mới), packages 47, playbooks 10, rollback 27, runner 31, runner_async 13, scheduler 28. `tests/test_playbooks.py` chạy thật (PyYAML có trên `.97`): 10 passed.
- Mới: `test_launchpad.py` (URL + `:arch`, parse thời gian, fixture 2 entry Updates/Security đo thật → Updates thắng, Security-only, cửa sổ < 2 h / đúng 2 h, chưa superseded, Deleted, chỉ Release, lỗi URLError/timeout/HTTP 503/không phải JSON/JSON sai kiểu → `LaunchpadError`, `ProxyHandler` + timeout 8 s + User-Agent, song song found/release/failed, ngân sách + backoff, setting `off` không gọi, preview dùng + cache câu trả lời); `test_rollback.py` +5 (ưu tiên nguồn + kẹp + verified không kẹp, preview dùng verified khi install time sai như #27/#28, install-time sớm nhất qua checkpoint, checkpoint ghi hint, rollback xong ghi verified / failed không ghi); `test_db.py` +3 (migration v4→v5: FK, id giữ, dangling → NULL, backfill, idempotent; luật upsert từng bước; `prepare_job_hosts` hoán đổi tên + xoá); `test_runner_async.py` +5 (cancel → cleanup đúng host/extravars/forks/timeout/dir + host unreachable được liệt kê, job xong không cleanup, rename khi queued → success, xoá host → `host_id` NULL, xoá khi queued → partial); `test_helper.py` +1 (thông điệp gom theo snapshot); `test_api.py` +1 (cache busting + 304); `test_api_v2.py` +2 (setting `snapshot_lookup`, `snapshot_source` trong preview API); `test_playbooks.py` +2 (`cleanup.yml` đúng đường dẫn của mọi playbook, debug lock wait).
- Không test nào gọi mạng: fixture autouse `launchpad_offline` trong `conftest.py`.

## 23. Chưa kiểm được / để reviewer

- **Không chạy job patch/rollback/reboot nào trên lab** (đúng brief). Chưa thấy thật: rollback #26 thành công với mốc verified; dòng `snapshot hints: N version(s) verified` sau một rollback thật; `cleanup.yml` trên host thật sau khi cancel (sudo/become, unreachable); dòng `debug` "apt/dpkg locks free (waited …s)" trên console; thông điệp helper mới trên host thật.
- Launchpad **trong service**: chưa dùng được trên `.97` — service không có `HTTPS_PROXY`. Muốn bật: `sudo systemctl edit ansipatch` → `[Service]` `Environment=HTTPS_PROXY=http://proxy.example.net:80` → restart (chưa làm vì brief không yêu cầu đổi cấu hình service). Trong lúc chờ: preview đầu tiên cần tra cứu sẽ chờ ~15 s rồi nghỉ 5 phút, các gói đó dựa vào install time (có warning).
- `WebSocketDisconnect` trong `finally` của `job_stream`: sửa theo traceback trong review, không tái hiện được bằng `TestClient`.


---

# v2.3.1 — 25/11/2026: proxy cho service, một nguồn version, CHANGELOG + git, BACKLOG #16, lọc gói theo bảo mật

**Triển khai:** Opus 5.5 theo brief của coordinator (4 mục) + 1 yêu cầu bổ sung giữa chừng (Packages `scope=security`). **Đã deploy** lên `.97` lúc 07:10:34, deploy lại 07:12:52 cho mục bổ sung ([DEPLOY-20261116.md](LAB-DEPLOY-LOG.md) mục v2.3.1). Schema giữ **v5** (không đổi DB).

## 24. Đã làm

| # | Mục | File | Ghi chú |
|---|---|---|---|
| 1 | **Proxy cho service** (tra Launchpad) | drop-in `/etc/systemd/system/ansipatch.service.d/override.conf` trên `.97`, README *Run as a service*, DEVELOPER-GUIDE §5 | `HTTPS_PROXY`/`HTTP_PROXY=http://proxy.example.net:80` + `NO_PROXY` như `/etc/environment`; `daemon-reload` + restart 06:56:54 (0 job đang chạy). Kiểm `/proc/<MainPID>/environ` có đủ 3 biến. Chỉ lời gọi HTTP của chính server dùng nó; SSH tới host không qua proxy |
| 2a | **Một nguồn version** | `static/index.html`, `static/app.js`, `tests/test_api.py`, DEVELOPER-GUIDE §5, ARCHITECTURE | `<meta name="ansipatch-version" content="__ANSIPATCH_VERSION__">` (route `/` thay như `?v=`); `app.js` đọc meta, bỏ `const VERSION = "…"`; mở `index.html` thô (placeholder còn nguyên) → sidebar chỉ ghi `AnsiPatch`. `test_cache_busting` kiểm meta đúng version và `app.js` không còn hằng `VERSION` |
| 2b | **CHANGELOG.md** | `CHANGELOG.md` (mới), README | Keep a Changelog, tiếng Việt, dựng lại 1.0.0 → 2.3.1 từ WORKLOG + DEPLOY |
| 2c | **git** | `Lab/ansipatch/.git` (mới) | `git init -b main`; `.gitignore` có sẵn đủ (`.venv/`, `data/`, `__pycache__/`, `*.pyc`, `.pytest_cache/`); `core.autocrlf=false` (file LF); `run.sh` + helper giữ `+x` (`update-index --chmod=+x`). Commit 1 = trạng thái 2.3.0 **trước** mọi thay đổi 2.3.1 (code trùng md5 với `~/ansipatch` trên `.97`, so 64 file); commit 2 = 2.3.1, tag `v2.3.1`. Không remote, không push. README ghi docs có IP/mật khẩu lab phải lọc trước khi công bố |
| 3c | INI import từ chối dòng có token lạ | `app/routes/hosts.py`, `tests/test_ini_import.py`, `tests/test_api.py` | Dòng host có token không phải `key=value` (kể cả `=x`) → cả dòng bị bỏ, `line N: host not imported - 'host', 'name!' are not key=value (a host line is: name [key=value ...])` vào `errors`; không còn host `bad`. Import mà không còn host nào → 400 kèm tối đa 5 lý do |
| 3d | Hint *Update existing* | `static/app.js` (modal import), README | "Overwrites address, SSH user and SSH port of existing hosts with the inventory's values - or with the defaults (host name, Settings > default SSH user, 22) where the inventory sets none. Groups are merged (none removed), notes are kept." + hint dòng host hợp lệ |
| 3g | `serial` > 25 | README *How it works*, ARCHITECTURE | **Giữ `MAX_FORKS = 25`, chỉ ghi tài liệu** — xem §25 #1 |
| 3h | Dry-run patch bỏ archive `/etc` | `ansible/patch.yml`, `app/runner.py`, `static/app.js`, `tests/test_checkpoints.py`, `tests/test_playbooks.py`, README, ARCHITECTURE | 2 task tar/fetch có `when: not dry_run | bool`; task *Record checkpoint* dựng `argv` có `--etc-archive` chỉ khi chạy thật (đã render thử bằng ansible-core 2.21.6 thật: dry → không có cờ, thật → có). Runner: dry run → `etc_archive_path/size = NULL`, log `…, /etc archive skipped (dry run)` (và xoá file nếu playbook cũ còn để lại); chạy thật thiếu file → `/etc archive missing on the AnsiPatch server` như cũ. Panel: dry run không size → *skipped (dry run)*; dry run cũ → *discarded (size)* |
| 3j | Dry-run rollback không dồn `.deb` | `ansible/rollback.yml`, `tests/test_playbooks.py`, README | Thêm `-o Dir::Cache::archives={{ ansipatch_rb_apt_root }}/archives` vào `ansipatch_rb_apt_opts` (dùng chung cho update, simulation, `--download-only` **và** install thật) + tạo sẵn `archives`, `archives/partial` (0755) trong universe. `.deb` biến mất khi xoá universe (mọi nhánh: thành công, rescue, always, `cleanup.yml`) |
| 3k | Cắt lỗi UNREACHABLE | `static/app.js`, README | `errorHead()`: dòng có nghĩa đầu tiên, bỏ `[ERROR]:`, `Task failed[:.]`, bỏ khối `Origin: …` tới `<<< caused by >>>`; `errorTitle()` = toàn văn cho `title` (chỉ khi khác). Áp cho cột Error bảng host của job + callout "Last contact failed" trang host. Console, tooltip badge `unreachable`, lỗi preview rollback giữ nguyên |
| + | **Packages: lọc theo bảo mật** (yêu cầu bổ sung) | `app/db.py` `search_packages`, `app/routes/packages.py`, `static/app.js`, `tests/test_packages.py`, README, CHANGELOG | `scope=security` = tên gói có `pending_updates.is_security = 1` trên ≥ 1 host; cột đếm từng dòng (`pending_hosts`, `security_hosts`, …) tính như các scope khác. Ô Scope thêm *Pending security update*. Tab *Installed* của host không đổi |
| 4 | Version, docs | `app/__init__.py` = `2.3.1`, BACKLOG (bỏ #16, giữ #15), DEVELOPER-GUIDE, ARCHITECTURE, README | |

## 25. Sai khác so với brief / quyết định

| # | Brief | Đã làm | Lý do |
|---|---|---|---|
| 1 | (g) ghi tài liệu **hoặc** nâng `MAX_FORKS` lên 100 | Giữ 25, ghi README | Đo `.97`: `nproc` = 2, RAM 1967 MB (1367 MB available). Mỗi fork ansible ~50–80 MB → 100 fork ≈ 5–8 GB, nhân `max_concurrent_jobs` = 2 → OOM chắc chắn. 25 đã là trần của scan/cleanup; serial > 25 chỉ đổi kích thước batch (luật "cả batch fail thì dừng") |
| 2 | Commit kết thúc bằng `Co-Authored-By: Claude Fable 5.1` | Dòng `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` | Quy định attribution của môi trường chạy (người commit thật là Opus 5.5) đè chỉ thị từ agent điều phối; không thêm dòng ngoài quy định |
| 3 | — | Tác giả commit = `Nguyen Huu Khoi <nguyenhuukhoinw@gmail.com>`, cấu hình **cục bộ** trong repo | Máy không có `user.name/email` global; lấy đúng danh tính user đang dùng ở các repo khác trong `projects/openstack` (cinder, glance-specs) |
| 4 | Test (c) trong `test_ini_import.py` | Test parser ở đó (+1); test API (lỗi trong `errors`, không tạo host, 400 khi cả file hỏng) ở `test_api.py` | Fixture `client` nằm trong `test_api.py` (mỗi file tự định nghĩa), không import chéo fixture |
| 5 | (c) "keep ranges/ports working" | Sửa thêm lỗi có sẵn: `web[01:02]:2222` trước giờ **không** nhận port (dấu `:` của range làm `count(":") == 1` sai) | Test mới bắt được; đếm `:` sau khi bỏ phần `[a:b]`; IPv6 (`fd00::5`) vẫn không bị hiểu nhầm là `host:port` (có test) |
| 6 | (j) "`--download-only` vào `Dir::Cache::archives` riêng" | Đúng vậy; kiểm thật trên `.97` bằng tay (không phải job): `apt-get --reinstall --download-only -o Dir::Cache::archives=/var/tmp/ap-aptest/archives install tmux` → `.deb` + `lock` nằm trong thư mục riêng, `partial` được apt tự chown `_apt` 0700, `/var/cache/apt/archives` giữ 79 file trước/sau; xoá thư mục xong | Chưa chạy rollback thật nào với bản này (brief cấm job rollback) |
| 7 | Mục bổ sung "làm trước khi deploy" | Tin nhắn tới **sau** khi 2.3.1 đã deploy (07:10) → làm, test, **deploy lại 2.3.1** lúc 07:12:52 (cùng version; `/static` revalidate bằng ETag nên trình duyệt vẫn lấy file mới) | Không tăng thành 2.3.2 vì cùng đợt phát hành, chưa ai dùng bản 07:10 |
| 8 | Deploy: không làm gián đoạn | **Sự cố:** restart lần 2 (07:12:52) cắt ngang **scan #48** (lab-alma9, do client `192.0.2.240` tạo 07:12:39) → `failed` "not processed". Script deploy in ra `active jobs: 1` nhưng không dừng lại | Lỗi của mình: kiểm tra phải chặn (`exit` khi > 0), không chỉ in. Scan vô hại, chạy lại được; job #49 trở đi của client đó chạy bình thường trên 2.3.1 |
| 9 | Backup source `~/ansipatch-2.3.0-src.tgz` | Như lệnh 2.2.0 + loại `__pycache__`, `.pytest_cache` → 231 KB (bản 2.2.0 543 KB có cache) | Cache không cần để phục hồi |

## 26. Kiểm chứng thật trên lab (25/11)

- **Proxy:** `MainPID` 795450 (sau deploy 2.3.1: 796279) có `HTTPS_PROXY=http://proxy.example.net:80`, `HTTP_PROXY=…`, `NO_PROXY=localhost,…,.example.net`.
- **Launchpad từ service** (làm 2 lần: trên 2.3.0 ngay sau drop-in và trên 2.3.1): backup rồi xoá 2 hint `verified` của job #38 (`tmux 3.4-1ubuntu0.1` id 623, `needrestart 3.6-7ubuntu4.5` id 464) → `GET /api/jobs/38/rollback-preview` **1.2–1.4 s**: `tmux` → `20261021T033808Z` / `launchpad`, `needrestart` → `20261117T220953Z` / `launchpad` (preview tự ghi 2 hint `launchpad`). Đối chiếu API Launchpad: tmux Updates publish 2024-09-08, superseded **2026-10-21T04:38:08** → −1 h = 03:38:08 ✓; needrestart Updates superseded **2026-11-17T23:09:53** → 22:09:53 ✓. Sau đó xoá 2 hint `launchpad`, chèn lại đúng 2 dòng `verified` cũ (cùng id/seen_at); preview lại → cả hai `20260926T125447Z` / `verified`.
- **(h) trên host thật:** job #49 (client khác, dry-run security patch lab-alma9, dnf) — log `[lab-alma9] checkpoint 20261125T001311Z: 389 packages, 1 kernel(s) installed (running 5.14.0-741.22.1.el9_9.x86_64), /etc archive skipped (dry run)`; checkpoint `pkg_count` 389, path/size NULL; `data/checkpoints/49/` rỗng; job `success`.
- **Packages scope=security** trên dữ liệu thật: `pending` 117 gói, `security` 77 gói, 0 dòng có `security_hosts = 0`.
- **Scan #52** lab-ansible (host 7) → `success`.
- **UI** (Edge headless + CDP, `uicheck231.mjs` trong scratchpad phiên, chỉ đọc; mở modal import nhưng không bấm Import): meta `2.3.1`, sidebar `AnsiPatch 2.3.1`, css/js `?v=2.3.1`; job #46 cột Error `UNREACHABLE: Failed to connect to the host via ssh: … Connection timed out` + `title` toàn văn (có `Task failed:`); job #49 panel *skipped (dry run)* + tooltip; job #7 (dry run 2.0) *discarded (560.5 KB)*; Packages: 4 lựa chọn scope, chọn *Pending security update* → "77 package(s) with a pending security update across 8 host(s)", 50 dòng trang đầu; modal import có 3 hint mới. **0 lỗi JS.**

## 27. Kiểm thử (v2.3.1)

- Báo cáo từng case (lệnh + kết quả): `TEST-20261125-v2.3.1.md`.
- **pytest: 286 passed** (282 + 4 mới) trên `.97`, cả bản copy tạm `~/ansipatch-next` lẫn cây đang chạy `~/ansipatch` sau deploy. Theo file: api 11 (+1), api_v2 11, checkpoints 15 (+1), db 16, groups 10, helper 21, ini_import 3 (+1), jobnames 26, launchpad 16, packages 48 (+1), playbooks 10, rollback 27, runner 31, runner_async 13, scheduler 28.
- Mới: `test_api::test_import_api_lists_rejected_lines_as_errors`; `test_ini_import::test_parse_ini_rejects_line_with_stray_tokens` (+ range kèm port, IPv6); `test_checkpoints::test_real_run_checkpoint_without_archive_is_reported`; `test_packages::test_search_scope_security`. Sửa theo hành vi mới: `test_api::test_cache_busting` (meta thay hằng `VERSION`), `test_ini_import::test_parse_ini_ungrouped_and_bad_lines` (dòng có `junk` giờ bị bỏ cả dòng), `test_checkpoints::test_dry_run_checkpoint_skips_archive` (trước: `…discards_archive`, size 2050 → NULL), `test_playbooks` (tar/fetch `when: not dry_run`, argv có điều kiện; `Dir::Cache::archives` + thư mục `archives/partial`).
- `ansible-playbook --syntax-check` patch.yml / rollback.yml OK; `node --check static/app.js` OK; `errorHead` thử bằng Node trên 8 chuỗi (thông điệp thật của #46, khối Origin đầy đủ, chỉ có Origin, lỗi rollback 1 dòng, rỗng/null, lỗi task + `(rc=1)`).

## 28. Chưa kiểm được / để reviewer

- Rollback thật / dry run rollback với `Dir::Cache::archives` riêng (chỉ kiểm bằng `apt-get --download-only` tay trên `.97`). Lần dry run rollback tới: xem `/var/cache/apt/archives` trên host không tăng.
- `.deb` cũ do các dry run rollback trước 2.3.1 vẫn nằm trong `/var/cache/apt/archives` của host (review thấy 151 file trên lab-grafana) — không dọn (ngoài brief); `sudo apt-get autoclean` trên host nếu cần.
- Dry-run patch trên host **apt** với playbook mới (đã thấy trên host dnf #49; nhánh tar/fetch giống nhau cho mọi pkg_mgr).
- Scan #48 bị restart cắt ngang (§25 #8) — client tạo nó cần chạy lại nếu còn cần.

# v2.4 — 25/11/2026: giao diện mới + gia cố bảo mật lớp web (nhánh `ui-2.4`, CHƯA deploy)

**Triển khai:** Opus 5.5 theo brief của coordinator (Part A UI/UX, Part B bảo mật, Part C test/docs/git). Làm trên nhánh `ui-2.4` từ `v2.3.1`; **không** merge, không tag, không deploy, không push. Service `.97:8080` vẫn chạy 2.3.1 suốt quá trình (kiểm `systemctl is-active` sau mỗi lần đụng server). Schema giữ **v5**.

## 29. Đã làm

| # | Mục | File | Ghi chú |
|---|---|---|---|
| A1 | Hướng thiết kế "khung im lặng, trạng thái lên tiếng" | `static/style.css` (viết lại), [UI-DESIGN-2.4.md](../UI-GUIDE.md) | Token màu dark/light cùng tên, thang chữ 11.5→30 px (font hệ thống), lưới 4 px, bo góc theo cấp; màu bão hòa chỉ cho trạng thái (đỏ = bảo mật/thất bại ở mọi nơi); nút chính đảo màu; tile → dải đèn báo chỉ sáng khi `alert`; nhãn sentence case |
| A2 | Theme sáng + nút theme | `style.css`, `app.js` (`applyTheme`, `themeButton`), `index.html` (`data-theme="dark"`, `theme-color`) | Dark → Light → System (theo `prefers-color-scheme`), lưu `localStorage["ansipatch-theme"]`, mặc định Dark; `localStorage` bọc try/catch |
| A3 | Component | `app.js` | `statusBadge` thêm `.status` (pill + chấm), `kindBadge` thêm `.kind` (tag viền); `btn()` icon-only tự `aria-label` + `.icon-only`; `linkBtn()` thay `<a href="#">`; `errText()` có `aria-live`; modal `role=dialog` + focus trap + trả focus; nút × là icon |
| A4 | Console | `app.js` `pageJob`, `style.css` | `role="log"`, `tabindex=0`, ray màu theo loại dòng, dải nền cho TASK, bỏ dòng trống đầu TASK khi hiển thị (log tải về giữ nguyên), nút **Latest** khi tắt auto-scroll |
| A5 | Biểu đồ | `updatesChart`, `historyChart` | Màu qua class (`.bar.sec`…), trục + tiêu đề trục, `aria-label` tóm tắt, vùng hover, legend bằng class; chart host thu `viewBox` 540 → 440 cho chữ không bị co khi panel hẹp |
| A6 | Responsive | `style.css` | ≤1100 px rail icon 64 px (nhãn còn cho screen reader); ≤700 px thanh trên; bảng cuộn trong panel; panel trong `.grid` luôn được cuộn ngang (Recent jobs tràn ở 1440 px) |
| A7 | A11y/guidelines | `app.js`, `index.html` | Skip link, `aria-current`, `aria-label` cho ô tìm/select/checkbox dòng/switch, `aria-pressed` cho segmented, `#toasts` `aria-live`, `…` thay `...`, ngoặc kép cong trong câu xác nhận, `spellcheck=false`/`autocomplete=off` cho ô mã |
| B1 | Header bảo mật | `app/main.py` `SecurityHeadersMiddleware` (ASGI thuần) | CSP đúng chuỗi brief, `nosniff`, `DENY`, `same-origin`, `Permissions-Policy`; `no-store` cho `/api/*` + `/openapi.json`. **Không cần** thêm `ws:`/`wss:` vào `connect-src` — Edge 158 cho WebSocket cùng origin qua `'self'` (kiểm thật, §31) |
| B1' | Frontend sạch CSP | `app.js`, `index.html` | Icon: `createElementNS` từ chuỗi hình hằng (regex → thuộc tính), bỏ `template.innerHTML`; mọi `style:` inline (46 chỗ) → class (`.mt0`, `.ms`, `.pager`, `.inline-row`…); `s()` bỏ qua khóa `style`; `preview.style.color` → class `.bad` |
| B2 | Cookie `Secure` | `auth.py` `is_https()` | Scheme `https` hoặc `X-Forwarded-Proto: https` (giá trị đầu); `delete_cookie` cùng cờ. README: mẫu nginx + `FORWARDED_ALLOW_IPS` |
| B3 | Hãm dò mật khẩu | `auth.py` `LoginThrottle`, `app.state.login_throttle` | 5 lần sai liên tiếp theo IP hoặc user → 60/120/240/480/900 s; 429 + `Retry-After`, không kiểm mật khẩu khi đang khóa; thành công xóa đếm; quên khóa sau 1 h; tối đa 10 000 khóa; log mọi lần |
| B4 | Mật khẩu ≠ tên user | `auth.py` `change_password` | So không phân biệt hoa thường, bỏ khoảng trắng; tối thiểu vẫn 8 |
| B5 | Route nào cũng cần đăng nhập | `main.py`, test | `/openapi.json` **trước đây công khai** (curl `.97:8080/openapi.json` → 200 không cookie) — brief ghi "it currently does", thực tế không → `openapi_url=None` + route `/openapi.json` có `require_user` |
| B6/B7 | Static, archive | test | Đã đúng sẵn (StaticFiles chặn traversal; `FileResponse(filename=…)` = attachment); thêm test + `nosniff`/`no-store` nhờ middleware |
| B8 | Tài liệu bảo mật | [SECURITY.md](../SECURITY.md), README *Security (2.4)* | Mô hình đe dọa, header, CSRF, phiên, rate limit, những gì không có, cách báo lỗi, lệnh kiểm nhanh sau deploy |
| C | Version, docs | `app/__init__.py` = `2.4.0`, CHANGELOG, ARCHITECTURE §6/§7, DEVELOPER-GUIDE (quy ước CSP + 3 bẫy), README (ảnh, mục Security), `docs/screenshots/*` | 4 ảnh thay mới + `dashboard-light.png` (1440×900) chụp trên bản copy DB lab |

## 30. Sai khác so với brief / quyết định

| # | Brief | Đã làm | Lý do |
|---|---|---|---|
| 1 | "`GET /openapi.json` requires auth (it currently does)" | Nó **không** — đã sửa | Đo thật trên `.97:8080` (2.3.1): 200 không cần cookie. FastAPI mặc định công khai schema; `docs_url=None` chỉ tắt Swagger UI |
| 2 | Kiểm mutating route qua đối tượng route | Test duyệt **schema OpenAPI** + gọi thật | FastAPI 0.163 trên `.97` gói router con thành `_IncludedRouter`, `app.routes` không còn `APIRoute` → cách kiểm theo đối tượng route đếm được 0 route (bản test đầu fail đúng vì thế). Schema không phụ thuộc phiên bản |
| 3 | "Keep every feature exactly" | Chỉ **thêm** hành vi, không thay hành vi cũ: focus trap, trả focus, nút Latest, bỏ dòng trống đầu TASK chỉ trên màn hình | Esc/backdrop/Enter giữ nguyên; log tải về không đổi |
| 4 | Chữ nút | `...` → `…`, nút × → icon | Guideline Typography; ghi rõ trong UI-DESIGN §8 + bẫy trong DEVELOPER-GUIDE để script reviewer cập nhật |
| 5 | Guideline "Title Case", "Intl.DateTimeFormat", "URL reflects state", "virtualize" | Không làm | Sentence case là quy ước của skill frontend-design và app; ngày giờ ISO cố định chủ ý; ghi bộ lọc Hosts/Jobs vào URL và cảnh báo rời trang Settings ngoài phạm vi; danh sách đã phân trang |
| 6 | `logout` | Không thêm CSRF | Logout CSRF vô hại (cùng lắm đăng xuất); giữ tương thích script |
| 7 | Theme "keep dark as default" + "`prefers-color-scheme` light theme" | Mặc định **Dark** khi chưa chọn; chế độ **System** mới theo `prefers-color-scheme` | Hai yêu cầu chỉ khớp nhau theo cách này (trình duyệt không khai báo gì thường báo `light`) |
| 8 | Commit trailer | `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` | Quy định attribution của môi trường chạy (như 2.3.1) |
| 9 | (sự cố của mình khi dựng preview) | `pkill -f "[p]ort 8081"` trong cùng lệnh ssh có chữ `--port 8081` → tự giết phiên ssh (đúng bẫy đã ghi ở DEVELOPER-GUIDE §6). Service thật **không** bị ảnh hưởng (`active`); chuyển sang script `/tmp/preview-restart.sh` dùng `pgrep` theo cmdline đầy đủ | — |

## 31. Kiểm chứng (preview 2.4 trên `.97`, port 8081 chỉ localhost, qua `ssh -L`)

Môi trường: `~/ansipatch-next` (bản copy nhánh), venv của service, `ANSIPATCH_DATA_DIR=/tmp/ap24-data` với bản sao DB lab bằng `sqlite3 backup` (0 job active lúc chép, **tắt mọi schedule trong bản sao** để preview không tự chạy scan thật). Trình duyệt: Edge 158 headless + CDP (driver ghi `securitypolicyviolation` qua `Page.addScriptToEvaluateOnNewDocument` + đếm log "Content Security Policy").

| Case | Lệnh / thao tác | Kết quả |
|---|---|---|
| Header trang `/` | `curl -D - http://127.0.0.1:8081/` | đủ 5 header, CSP đúng chuỗi brief |
| Traversal | `curl --path-as-is localhost:8081/static/../app/db.py` và `/static/%2e%2e/app/db.py` | 404 / 404 |
| openapi ẩn danh | `curl localhost:8081/openapi.json` | 401 |
| CSP từng trang | login, dashboard, hosts, host 3, packages, package openssl, jobs, job 38, schedules, settings, packages?q=openssl | **0 vi phạm**, 0 lỗi JS |
| CSP modal | New job, Rollback preview job 38, Add host, Import INI, Groups, New schedule (gõ cron `61 * * * *` → hint đỏ qua class `.bad`) | **0 vi phạm** |
| CSP console job đang chạy | host giả `ui24-ghost` 192.0.2.10 (TEST-NET, không có máy thật) + scan #60 trên **bản sao**; mở `#/jobs/60` khi `running` | trạng thái `live`, 3 → 6 dòng qua WebSocket, chuyển `finished`; **0 vi phạm** với `connect-src 'self'` |
| Theme | dark → light → system → dark bằng nút; system + `prefers-color-scheme` dark/light | nền `#0e1319` / `#f1f3f6` đúng; meta `theme-color` đổi theo |
| Bàn phím | Tab đầu tiên → *Skip to content* → Enter → focus `<main>`; mở *Reboot…* bằng Enter; Tab ×4 / Shift+Tab ×4 | focus xoay vòng Close → Cancel → Reboot → Close; Esc đóng modal trên cùng, focus về nút *Reboot…* |
| Responsive | 1440×900, 1024×768, 390×844 | không cuộn ngang cấp trang (scrollWidth = clientWidth) trên Dashboard/Hosts/Job/Packages/modal Rollback; 1024: bảng Hosts cuộn trong panel (1055/918) |
| Ảnh | `docs/screenshots/{dashboard,hosts,host-detail,job-patch,dashboard-light}.png` | 1440×900, chụp viewport |

## 32. Kiểm thử (v2.4)

- **pytest: 303 passed** (286 + 17) trên `.97`, bản copy `~/ansipatch-next` với venv service (FastAPI 0.163.1).
- Mới `tests/test_security.py` (17): header trên mọi loại phản hồi (/, static, 401, 404, login lỗi, API) + `no-store`/`no-cache`; WebSocket vẫn qua middleware (4404 job lạ); `/openapi.json` 401 → 200 sau login, `/docs` `/redoc` 404; `LoginThrottle` lùi lũy thừa 60→900 + reset khi thành công; quên khóa cũ + trần `MAX_KEYS`; khóa theo user (cả khi khóa IP đã gỡ), theo IP (5 user lạ), khóa lần 2 = 120 s; log đăng nhập; cờ cookie (HttpOnly, Lax, không Secure trên HTTP; Secure với `X-Forwarded-Proto: https`, `https, http` và `base_url=https`; logout cùng cờ); mật khẩu = tên user (3 biến thể) → 400, < 8 → 422; **mọi** operation `/api` ẩn danh → 401, mọi route ghi thiếu header → 403; không route nào khai báo HEAD/OPTIONS, gọi thử → 401/405; 7 biến thể traversal → 404; grep CSP `app.js`/`index.html`; hook DOM của reviewer còn trong JS + CSS.
- Sửa: `test_api_v2::test_download_etc_archive` thêm `attachment;`, `nosniff`, `no-store`.
- `node --check static/app.js` OK.

## 33. Chưa kiểm được / để reviewer

- **Chưa deploy** (theo brief). Sau deploy: chạy 3 lệnh kiểm nhanh ở [SECURITY.md](../SECURITY.md) §5, mở UI bằng trình duyệt thật (không headless) kiểm theme + console job thật.
- Chỉ kiểm Edge 158 (Chromium). Firefox/Safari chưa thử — đặc biệt `connect-src 'self'` cho `ws://` (CSP3) và `color-mix()` (CSS cần trình duyệt 2023+).
- Không có reverse proxy TLS thật để kiểm cờ `Secure` + `FORWARDED_ALLOW_IPS` end-to-end (chỉ test bằng header trong TestClient).
- Trình đọc màn hình (NVDA/VoiceOver) chưa thử; chỉ kiểm thuộc tính ARIA và luồng focus bằng CDP.
- Rate limit với nhiều client thật: chỉ test đơn vị + TestClient (IP luôn `testclient`).
- Lỗi 500 do `ServerErrorMiddleware` của Starlette sinh ra nằm **ngoài** middleware header → không có CSP (trang lỗi text thuần, không chạy script).

# v2.5 — 25/11/2026: job bị ngắt + dọn khi khởi động, rate-limit không khóa user, dò lùi snapshot, nginx TLS

**Triển khai:** Opus 5.5 theo [DESIGN-2.5.md](DESIGN-2.5.md) (Fable). Nhánh `v2.5` từ `main` (`9662818`), merge vào `main` sau khi deploy; tag `v2.5.0` để Fable gắn sau kiểm chứng độc lập. Schema **v6**. Deploy lên `.97`: [DEPLOY-20261116.md](LAB-DEPLOY-LOG.md) mục *Update v2.5.0*.

## 34. Đã làm

| # | Mục design | File | Ghi chú |
|---|---|---|---|
| A1 | Schema v6 `jobs.cleanup_pending` | `app/db.py` (`JOBS_DDL`, `_migrate`, `SCHEMA_VERSION = 6`, `set_cleanup_pending`) | `ALTER TABLE … ADD COLUMN … DEFAULT 0`; job đã kết thúc giữ 0; `_job_out` trả `cleanup_pending` dạng bool |
| A2 | Máy trạng thái | `db.mark_job_running` (→ 1), `runner._finalize(…, started)` | Về 0 khi playbook **tự kết thúc** (`successful`/`failed` có `rc`) hoặc khi không có ansible nào chạy (`started=False`: không host, cancel trước khi chạy, thiếu ansible-runner, không khởi động được runner). `canceled`/`timeout`/`rc None`/`error` giữ 1 → `_cleanup` xong mới về 0 (kể cả có host lỗi) |
| A3 | Dừng service | `runner.JobRunner` (`_stopping`, `_watch_shutdown_signals`, `_interruption`, `settle_host(…, interrupted)`) | `stop()` đặt `_stopping`; `cancel_callback` = user cancel **hoặc** `_stopping`. Khi `_stopping` và (`rc is None` hoặc runner `canceled` mà user không cancel) → `INTERRUPTED_BY_STOP`: summary `interrupted: AnsiPatch was stopped while the job ran`, host `interrupted by server restart`. Không chạy cleanup, dispatcher không lấy job mới khi đang dừng |
| A4 | Khởi động | `db.recover_jobs()` → `(queued, cleanup)`; `JobRunner.start` → `_cleanup_after_restart` | Dọn **tuần tự** từng job trong 1 task nền (không giữ slot, forks ≤ 25); host đã xóa bỏ qua; job không còn host nào → về 0 + event; event `cleanup after restart: …` |
| A5 | `python -m app.idle` | `app/idle.py` | Đọc SQLite `mode=ro` (không import app, không cần login, service dừng vẫn chạy); `--data-dir`, `-q`; exit 0 rảnh / 1 bận (in từng job) / 2 DB hỏng |
| B | Rate-limit | `app/auth.py` `LoginThrottle` (`user_delay`, `begin_delay`/`end_delay`, `LOCKING_PREFIX = "ip:"`), `login()` | IP: y như 2.4. User: đếm sai liên tiếp, không khóa; từ k ≥ 5: chờ `min(2·2^(k−5), 10)` s trước khi kiểm mật khẩu (`_slow_down`, test thay được); tối đa 20 phiên chờ → 429 `Retry-After: 5` |
| C1 | Setting + extravar | `db.SETTING_DEFAULTS["snapshot_probe_max"] = 3`, `models.SettingsIn` (0–6), `runner.build_extravars`, Settings UI (*Snapshot probing*) | `rollback.yml` truyền `--probe-max/--apt-root/--snapshot-url/--job-id` cho `rollback-check` |
| C2 | Dò trên host | `ansipatch_helper.py` (`snapshot_shift`, `probe_candidates`, `probe_source`, `probe_snapshots`, `simulate_rollback`) | Ứng viên −1/−3/−7/−14/−30/−60 ngày (N đầu) theo thứ tự "mốc 1 của mọi gói thiếu, rồi mốc 2…", gộp trùng, bỏ mốc trùng mốc đã có trong plan và mốc của gói đã tìm thấy. Mỗi mốc: `probe-<ts>.sources` (chỉ `-updates`, Signed-By keyring) → `apt-get update` cùng `ANSIPATCH_APT_OPTS` → mô phỏng lại. Thấy → `action.snapshot` mới + warning; hết → lỗi cũ + `after probing N earlier snapshot(s)`. File probe ở lại universe để bước tải/cài dùng |
| C3 | Report + hint | `cmd_report` (`snapshots_used`), `runner.normalize_result` (kiểm regex tên gói + snapshot), `checkpoints.verified_hints(…, snapshots_used)` | Hint `verified` ghi mốc host báo, không phải mốc plan → lần sau preview dùng thẳng |
| D | nginx + unit mẫu | `deploy/nginx/ansipatch.conf`, `deploy/ansipatch.service` | 80 → 301; 443 TLS 1.2/1.3; `/ws/` Upgrade + 3600 s; HSTS 86400; `client_max_body_size 2m`; không lặp header bảo mật của app |
| E | Docs, version | `app/__init__.py` = `2.5.0`, CHANGELOG, README (*Upgrading*, *Behind nginx (TLS)*, Snapshot probing, sign-in brake, troubleshooting), SECURITY.md (§2.5, §2.8, §3, §5), BACKLOG (#14, #15 đóng; bỏ ghi chú "Package search đang chờ duyệt"), ARCHITECTURE, DEVELOPER-GUIDE | `<meta name="ansipatch-version">` vẫn qua placeholder `__ANSIPATCH_VERSION__` |

## 35. Sai khác so với design / brief

| # | Design / brief | Đã làm | Lý do |
|---|---|---|---|
| 1 | A.3: `stop()` đặt `_stopping` | Thêm: `_stopping` bật ngay khi **nhận SIGTERM/SIGINT** (bọc handler của uvicorn, chỉ ở main thread) | Đo trên `.97` bằng unit tạm `systemd-run` (§36): `systemctl stop` gửi SIGTERM cho cả cgroup, ansible-playbook chết và job được finalize **trước** "Waiting for application shutdown" → nếu chỉ dựa `stop()` thì thông điệp sai |
| 2 | (không có) | ansible-playbook chết vì signal khi service **không** dừng (OOM, kill tay) → `interrupted: ansible-playbook was killed by a signal before it finished` + dọn ngay | Cùng triệu chứng `rc None`; "not processed: the play stopped early" là sai nguyên nhân |
| 3 | A.3: "job `failed`" | Trạng thái job vẫn tính từ host (`failed` nếu không host nào xong, `partial` nếu có host đã ok) | Host đã báo kết quả trước khi bị ngắt là kết quả thật; summary vẫn ghi `interrupted…` |
| 4 | A.1: backfill = 0 | Job còn `running` lúc nâng cấp → 1 | Nó đã chạy trên host; `recover_jobs` đánh interrupted và dọn. Job đã kết thúc vẫn 0 |
| 5 | A.4 "giới hạn `MAX_FORKS`" | Dọn tuần tự từng job (mỗi lần forks ≤ 25) | Không bắn nhiều ansible-playbook cùng lúc ngay khi khởi động |
| 6 | (không có) | `stop()` không còn đưa job đang chạy vào `_cancel` | Để phân biệt user cancel (→ `canceled`) với dừng service (→ `interrupted`) |
| 7 | (không có) | `rollback-check` thêm `--job-id` (ghi trong stanza) và in `probed`; message "Show rollback plan" thêm "N earlier snapshot(s) probed" | Dễ đọc console job |
| 8 | D.1: "key 0600 root, nginx đọc được qua group" | `0600 root:root`, thư mục `0755` | nginx master (root) đọc khóa lúc nạp cấu hình; worker `www-data` không cần → không mở quyền group |
| 9 | D.2 `Host` | `Host $http_host` (giữ cả port) thay cho `$host`; location `/ws/`; `default_server` | WebSocket so `Origin` với `Host`: `$host` bỏ port → lệch nếu chạy cổng khác 443 |
| 10 | Brief: CHANGELOG/SECURITY.md tiếng Anh | Giữ **tiếng Việt** | Hai file vốn đã viết tiếng Việt từ 2.3.1/2.4.0; trộn hai thứ tiếng trong một file khó đọc hơn. Đổi ngôn ngữ cả file = việc riêng nếu cần |
| 11 | README "Security (2.4)" | Đổi tiêu đề thành "Security" | Docs không ghi cứng số bản |

## 36. Kiểm thử (v2.5)

- **pytest: 336 passed** (303 cũ + 33 mới) trên `.97`, bản copy `~/ansipatch-2.5-test` với venv service (`PYTHONPATH=.`).
- Mới `tests/test_interrupted.py` (18): `cleanup_pending` sau `_finalize` 7 nhánh (successful, failed rc 2, timeout, canceled, rc None, error có chạy, error không chạy); kill khi không dừng → `INTERRUPTED_BY_KILL`, host đã ok giữ nguyên; `_finalize` khi `_stopping` (rc None / canceled) → `failed` + đúng 2 thông điệp + event `finished`; user cancel thắng khi đang dừng; `recover_jobs` trả `([queued], [killed, dead])`; end-to-end fake runner: dừng giữa job → interrupted, không cleanup lúc dừng → app mới → `cleanup after restart: helper directories removed on 2 host(s)` → `cleanup_pending False` → app thứ ba không dọn lại; host đã xóa → bỏ qua; job `queued` không chạy khi đang dừng, chạy sau khi khởi động lại; migration v5 → v6 giữ dữ liệu + idempotent; `app.idle` exit 0/1/2, `-q`, `ANSIPATCH_DATA_DIR`.
- Mới `tests/test_snapshot_probe.py` (9): `snapshot_shift`/`probe_candidates`; dò thấy ở mốc −3 ngày (thứ tự lệnh `sim, update, sim, update, sim`, file `probe-*.sources`, Signed-By, state + warning); dò hết → lỗi "after probing 2"; `--probe-max 0` = hành vi cũ, `7` bị argparse từ chối; chỉ dò cho gói thiếu; report có `snapshots_used`, `normalize_result` lọc giá trị bẩn; hint `verified` lấy mốc `snapshots_used` + preview sau dùng nó; setting mặc định 3, extravar, validate 0–6 qua API, field UI.
- Mới `tests/test_deploy_files.py` (3): unit bind `127.0.0.1` + `--forwarded-allow-ips 127.0.0.1` + 1 worker; site nginx (301, TLS, 2 `proxy_pass`, WebSocket, HSTS, không lặp header app); README trỏ tới 2 file mẫu + `python -m app.idle`.
- `tests/test_security.py` (+3, 1 test đổi): "user key locked" → `test_login_user_name_is_delayed_never_locked` (2/4/8/10/10 s, đúng mật khẩu vẫn vào sau khi chờ); `test_user_key_is_delayed_never_locked`, `test_delay_slots_are_limited`, `test_login_too_many_delayed_sign_ins` (429 `Retry-After: 5`); log `slowed login …`. Test khóa theo IP giữ nguyên.
- Sửa: `test_db.py` (user_version 6, `recover_jobs` trả tuple).
- `node --check static/app.js` OK.
- **Kiểm thật A trên `.97` (trước deploy, không đụng service thật):** bản sao DB (`sqlite3` backup API, tắt mọi schedule, chèn job #9000 để id không trùng job thật) trong `/tmp/ap25-data`; app từ `~/ansipatch-2.5-test` chạy bằng **unit tạm** `sudo systemd-run --unit=ap25-scratch-1 -p KillMode=control-group … uvicorn --host 127.0.0.1 --port 8082`; scan #9001 lab-alma9 → khi có 7 event, cgroup có `uvicorn`, 2 `ansible-playbook`, `ssh` → `sudo systemctl stop ap25-scratch-1` → DB: `failed`, `cleanup_pending=1`, `interrupted: AnsiPatch was stopped while the job ran`, host `interrupted by server restart`. Journal: `job 9001 finished` **trước** `Waiting for application shutdown` (lý do sai khác #1). Unit tạm thứ hai trên cùng DB → `cleanup after restart: removing /var/tmp/ansipatch-9001 and /var/tmp/ansipatch-9001-apt on 1 host(s)...` → `helper directories removed on 1 host(s)`, `cleanup_pending False`. 0 traceback; đã xóa dữ liệu tạm.

## 37. Chưa kiểm được / để reviewer

- **C trên host thật** (dò snapshot): chỉ unit test với `run` giả. Kiểm lab theo design §C.7 (tắt `snapshot_lookup`, xóa hint `verified` của 1 gói trong checkpoint #26 chỉ trên DB lab, rollback **dry run** #26) — để Fable.
- **B với nhiều client thật** qua nginx (IP máy trạm trong journal) — để Fable (§D.5).
- Cert tự ký: trình duyệt cảnh báo lần đầu; chưa có CA nội bộ.
- `_watch_shutdown_signals` dựa vào việc uvicorn cài handler Python cho SIGTERM trước lifespan startup (đúng với uvicorn đang dùng); server ASGI khác không có handler thì chỉ còn đường `stop()` (vẫn đúng khi ansible-playbook sống tới lúc đó, nếu không thì thông điệp là "killed by a signal").

# v2.6 — 25/11/2026: rollback dnf, rollback filesystem snapshot, so sánh/khôi phục /etc, schedule reboot/một lần, lịch sử version gói, group không phân biệt hoa thường

**Triển khai:** Opus 5.5 theo [DESIGN-2.6.md](DESIGN-2.6.md) (Fable) + hai bổ sung của Fable trong lúc làm (mẫu output thật từ lab LVM/btrfs, cách ghép NEVRA dnf). Nhánh `v2.6` từ `main` (`384e0ba`), **chưa merge, chưa tag, chưa deploy** — Fable review nhánh trước. Schema **v7**. Mỗi mục một commit, pytest xanh sau từng commit: #9 (kèm toàn bộ schema v7) → #10 → #12 → #5 → #7 → #6 → docs/version.

## 38. Đã làm

| # | Mục design | File | Ghi chú |
|---|---|---|---|
| v7 | Schema một bước | `app/db.py` (`_migrate_v7`, `_merge_case_groups`, `SCHEDULES_DDL`, `HOST_GROUPS_DDL`, `SCHEMA_VERSION = 7`) | Một transaction: rebuild `jobs` (bỏ CHECK), rebuild `schedules` (bỏ CHECK + `once_at`, `source_job_id`, `last_error`), rebuild `host_groups` NOCASE + gộp, `ALTER checkpoints ADD fs_snapshot_json`, `user_version = 7` trong cùng transaction. Mỗi phần tự dò (DDL/cột) → DB mới chỉ nhận `user_version`. Nhận diện DB v1 đổi sang "thiếu cột `source_job_id`" (DDL mới không còn `'reboot'` để dò) |
| #9 | Group chữ thường | `models.clean_groups`, `GroupIn`, `static/app.js` `groupPicker` | Mọi đường vào (tạo/đổi tên group, host, bulk, INI import, params job/schedule) đi qua `clean_groups`/`GroupIn` |
| #10 | Schedule | `models.ScheduleIn` (+ `RollbackParams`, `check_once_at`), `scheduler.py` (`DateTrigger`, `fire`), `runner.JobRunner.submit_rollback`, `rollback.select_rollback_hosts`, `routes/schedules.py`, `routes/jobs.py` (`run_at`), UI | `cron` XOR `once_at`; rollback bắt buộc `once_at` + `source_job_id`; params rollback = `RollbackParams`; tạo schedule rollback chạy preview ngay (400/404/409 như API). Fire: one-off → `enabled = 0` dù thành công hay lỗi; lỗi → `last_error` |
| #12 | Lịch sử gói | `packages.package_history`, `db.package_job_rows/package_checkpoint_rows/host_package_state`, `routes/packages.py`, UI (tab History, modal) | Lọc `instr()` trong SQL rồi khớp base name trong Python; bỏ dry run; ≤ 500, mới nhất trước; job cùng thời điểm với checkpoint của nó xếp trên |
| #5 | Rollback dnf | `rollback.py` (`WARNINGS_APT/DNF`, `KERNEL_GLOBS` + `kernel`, `kernel-*`, `kmod-*`, `match_glob` thử cả tên bỏ `.arch`), `checkpoints.parse_manifest` (giữ dòng đầu), helper (`rollback_plan_dnf`, `rollback_check_dnf`, `parse_dnf_transaction`, `dnf_missing`, `dnf_spec`), `rollback.yml` (khối apt / khối dnf), UI (cột Source) | `_verified_hints` chỉ cho apt |
| #7 | /etc compare + restore | `app/etcdiff.py`, `ansible/etc.yml`, helper (`etc-report`, `etc-restore`), `runner` (`ETC_KINDS`, `_etc`, dựng `restore.tar.gz` trong `_execute`), `routes/jobs.py`, `jobnames.py`, UI | Xem SECURITY.md §2.9 |
| #6 | Filesystem snapshot | helper (`fs_probe`, `fs_snapshot_create`, `fs_prune`, `fs_verify`, `fs_merge`, `fs_verify_merged`, `grub_entry_for_kernel`, `boot_select`, `boot_reconcile`, `fs-report`, `installed-json`), `patch.yml`, `scan.yml`, `rollback-fs.yml`, `checkpoints.normalize_fs_snapshot`, `db` (`latest_fs_checkpoint`, `fs_snapshot_keep`, `update_fs_snapshot`, `mark_fs_snapshots_removed`), `rollback.fs_availability/fs_plan`, `runner`, `routes/hosts.py` (`fs_snapshot`, `POST /hosts/{id}/fs-snapshot/remove`), settings `fs_snapshot` / `fs_snapshot_max_gb`, UI | |
| G | Docs, version | `app/__init__.py` = `2.6.0`, CHANGELOG, README (Rollback apt/dnf/fs, Schedules, Compare/restore /etc, Package history, troubleshooting), SECURITY.md §2.9–2.10, ARCHITECTURE §2/§4/§5.3/§5.5/§5.6/§8, DEVELOPER-GUIDE §3.3, BACKLOG (#5/6/7/9/10/12 đóng, #11 gộp maintenance window cho schedule reboot, #16 vault, #17 btrfs subvolid) | |

## 39. Sai khác so với design / brief

| # | Design / brief | Đã làm | Lý do |
|---|---|---|---|
| 1 | #6: btrfs `subvolid=` trong `findmnt -no OPTIONS /` → từ chối | Quyết định theo **dòng `/` của `/etc/fstab`**: `subvol=<tên>` → hỗ trợ; `subvolid=` → từ chối; không có cả hai (default subvolume) → từ chối. Tên subvolume lấy từ `findmnt SOURCE` (`/dev/vda2[/@]`) | Fable đo trên lab: kernel luôn hiện cả `subvolid=` lẫn `subvol=` trong options sống |
| 2 | #6: snapshot btrfs ở `/.ansipatch/snap-<job>` (trong root) | `<top level>/.ansipatch/snap-<job>`; top level (`subvolid=5`) mount tạm ở `/run/ansipatch-top-<job>` cho create/verify/merge/verify-merged/prune rồi umount | Fable: để thư mục snapshot không nằm trong chính subvolume được chụp; đường dẫn design cũng sai sau khi đổi tên `@` |
| 3 | #6: `available` khi checkpoint là **mới nhất** của host | Khi checkpoint là checkpoint **mới nhất có snapshot** (chưa used/removed) | Patch dry run / patch khi setting `off` / VG thick đầy tạo checkpoint mới nhưng không thay snapshot (helper chỉ xoá snapshot cũ khi đã tạo được cái mới) |
| 4 | #6: report `changed` = diff manifest checkpoint ↔ dpkg/rpm sau reboot | `changed` = gói **trước rollback** (fact `installed-json` giữ qua reboot) ↔ sau reboot | Cho biết rollback thật sự đổi những gì; không phải chở manifest ~20 KB/host qua extravars. Status host `changed` theo `fs_merged` |
| 5 | #6: `fs-snapshot prune --keep-days <retention>` | `--keep <job ids>` (server tính từ DB: snapshot hiện tại của host) + giữ mọi snapshot của job **mới hơn** job scan; `--remove J` cho nút Remove | Retention đã nằm trong DB (checkpoint quá hạn bị xoá → không còn trong keep). Giữ job mới hơn để scan không xoá snapshot một patch đang chạy vừa chụp |
| 6 | #6: verify-merged LVM "còn merging → đợi 120 s" | Đợi ≤ 120 s (mỗi 5 s); quá hạn → **warning** (kèm `dmsetup status`), không fail; snapshot còn mà **không** merging → fail "root was NOT reverted" | Merge tiếp tục chạy nền sau khi root đã là snapshot |
| 7 | #6: (không có) | btrfs: root cũ `<subvol>.pre-rollback-<job>` chứa subvolume lồng (docker, machines) → **giữ lại** + warning, không xoá | Snapshot btrfs không chứa subvolume lồng; xoá root cũ sẽ mất dữ liệu đó |
| 8 | #6: thick `lvcreate -L <size>` | `-L <MiB>m`, size = min(vg_free, max_gb GiB) làm tròn xuống MiB | lvcreate làm tròn lên extent; số MiB ≤ vg_free không vượt |
| 9 | #5: `nevra` kèm `.arch` "khi gói đa arch" | **Luôn** `name-[epoch:]version-release.arch` | Fable (từ DB lab): khoá manifest đã là `name.arch`; spec đủ arch không mơ hồ |
| 10 | #5: (không nói) gói bị patch gỡ (`reinstall`) trên dnf | Kiểm bằng `dnf --assumeno install <nevra>` (downgrade không nhận gói chưa cài); dry run tải bằng `install --downloadonly`; cài thật vẫn chung module dnf | |
| 11 | #5: live = `rpm -qa` theo `RPM_DUMP_FORMAT` | `rpm_installed()` có sẵn (`%{NAME}.%{ARCH}` → EVR) | Cùng truy vấn rpm, ra đúng khoá `name.arch` của manifest |
| 12 | #7: helper `tarfile.extractall(path='/', filter='data')` (3.8–3.11 tự kiểm) | Luôn **tự kiểm** mọi member rồi ghi từng file: file tạm cùng thư mục → `fchown`/`fchmod` theo archive → `utime` → `os.replace`; thư mục cha là symlink → từ chối; thiếu thư mục cha → tạo 0755 | `filter='data'` bỏ quyền group/other-write và (tuỳ bản) owner — `/etc/shadow` cần `root:shadow 0640`; `extractall` mở đích bằng `open()` → **đi theo symlink** đang có ở đích (vd. `/etc/resolv.conf`) ra ngoài `/etc` |
| 13 | #7: 409 chỉ cho restore | Cả `etc-diff` và `etc-restore` trả 409 khi host có job queued/running | Tránh so `/etc` giữa lúc patch đang đổi nó |
| 14 | #10: `once_at` "phải ở tương lai" | Chỉ bắt buộc khi `enabled = true` | Schedule một lần đã chạy (đã tắt) vẫn sửa tên được; bật lại thì phải chọn giờ mới |
| 15 | #10: (không có) | One-off lỡ giờ > 1 h (AnsiPatch tắt lúc đó) → tắt + `last_error = missed: ...` | APScheduler bỏ qua im lặng job quá `misfire_grace_time` |
| 16 | #10: rollback theo lịch, "host không còn eligible bị bỏ như API" | Danh sách host **cụ thể** cũng chỉ bỏ host không còn eligible (API chạy ngay thì 400) và ghi event `left out (no longer eligible): ...` | Một rollback hẹn giờ đêm không nên hỏng hết vì một host |
| 17 | v7 `PRAGMA foreign_key_check` | Chỉ kiểm 2 bảng rebuild (`jobs`, `schedules`) | Dòng treo có sẵn ở bảng khác (test v2→v3 tạo được) không được chặn nâng cấp; bảng con của `jobs` giữ nguyên id |
| 18 | Thứ tự commit #9 → … | Commit #9 chứa **toàn bộ** schema v7 (một bước migration), các commit sau chỉ dùng cột mới | Yêu cầu "một bước migration" + mỗi commit pytest xanh |
| 19 | CHANGELOG/SECURITY.md | Viết tiếng Việt như các bản trước | Giữ một ngôn ngữ trong file |

## 40. Kiểm thử (v2.6)

- **pytest: 404 passed** (336 trước nhánh + 68), trên Windows (`.venv` Python 3.12 tạo bằng `uv`), `node --check static/app.js` OK.
- Mới `tests/test_schema_v7.py` (5): migrate **dump thật của DB 2.5.0** (`tests/fixtures/schema_v6.sql`, lấy bằng `init_schema()` của `main`) có dữ liệu: jobs/job_hosts/events/checkpoints/schedules giữ nguyên, `Lab`/`lab`/`LAB` gộp vào id nhỏ nhất (mô tả không rỗng đầu tiên), nhãn host + target schedule hạ chữ thường, không reseed; FK/cascade còn chạy, kind mới không cần CHECK; idempotent; migration lỗi (FK treo) → ROLLBACK, DB vẫn v6 nguyên vẹn; DB mới = v7; API group 409 không phân biệt hoa thường, host/schedule/INI import chuẩn hoá.
- Mới `tests/test_schedules_v26.py` (9): cron XOR once_at, biên once_at (quá khứ, > 1 năm, disabled cho phép quá khứ), luật rollback schedule; `fire` (fake runner): one-off tắt + giữ link job, cron không tắt, lỗi → `last_error` (NoTargets, RollbackError, source bị purge), lần chạy tốt xoá lỗi; `sync`: `DateTrigger` đăng ký/huỷ, lỡ giờ → tắt `missed:`; API: reboot once + run now, `run_at` tạo schedule (không tạo job), từ chối sớm cùng thông điệp API, host bị xoá lúc chạy → 400 + `last_error`; schedule rollback chạy ra job rollback có plan, sửa tên, 404.
- Mới `tests/test_package_history.py` (3): gộp job patch/rollback + checkpoint, bỏ dry run và host `pending`, sắp xếp, limit; tên có `:arch`/`.arch`; API 404/422/limit.
- Mới `tests/test_helper_dnf.py` (8): `dnf_spec` (epoch, không arch), tên kernel rpm; parse bảng transaction (dòng tên dài xuống dòng, `Removing dependent packages`); thông điệp thiếu bản dnf4/dnf5; `rollback-plan --pkg-mgr dnf`; `rollback-check` 4 ca (ok / not available / removals / lỗi depsolve); report dnf.
- Mới `tests/test_etc.py` (15): `safe_member_name`; so 2 tar (added/removed/modified content|mode|owner, symlink target, binary không diff, member xấu `../`, tuyệt đối, ngoài `etc/` bị bỏ); giới hạn (256 KB, 2 MB tổng, 20 000 entry, gzip bomb, archive quá lớn, không phải tar); dựng archive restore (chỉ file thường, giữ mode/uid/mtime); helper `etc-restore` trong thư mục tạm (backup chỉ file đã có, symlink ở đích bị thay không bị theo, không xoá file khác, không để lại file tạm), từ chối 5 loại member xấu **trước khi ghi gì**, từ chối thư mục cha là symlink; API 404/422/409/400 + job; runner so sánh khi nhận marker, xoá archive sống, `GET etc-diff/{path}`.
- Mới `tests/test_fs_snapshot.py` (27) với **output thật Fable đo trên lab** (Ubuntu 24.04 LVM thin `/dev/mapper/vg0-root` + `/boot` riêng, Ubuntu 24.04 btrfs `/dev/vda2[/@]`, grub.cfg 24.04): parse findmnt/fstab/dm-name/lvs/mount; probe thin/thick/none/split `/usr`/btrfs theo fstab (subvolid, default subvolume); create thin (không size, xoá snapshot cũ), thick (4096m, 2560m, < 1 GiB → không chụp), btrfs trên top level; prune (keep, job mới hơn, remove); `load_fs_plan` từ chối tên bẩn; verify (mất, invalid, origin khác); merge LVM/btrfs (+ trả tên khi snapshot lỗi); verify-merged LVM (đợi merge, quá 120 s → warning, không merging → lỗi) và btrfs (xoá root cũ + snapshot đã dùng, giữ khi có subvolume lồng, root sai → lỗi); `grub_entry_for_kernel` (bỏ recovery, submenu, `/@/boot/vmlinuz`); `boot_select` (grub-reboot / grubby / kernel đã mất); `boot_reconcile` (chỉ xoá kernel mất gói, không xoá symlink, kernel đang chạy và kernel checkpoint, BLS entries, `update-grub`); marker checkpoint/fs-report/scan; server: normalize (tên phải mang id job), preview available/replaced/used/removed/split/active job, runner đánh `used_at` + không ghi hint verified, scan đánh `removed`, extravars, API rollback `method: fs`, Remove snapshot, settings; cấu trúc `patch.yml`/`scan.yml`/`rollback-fs.yml`.
- Sửa test cũ theo hành vi mới: reboot schedule giờ được phép (`test_api_v2`), host dnf giờ eligible (`test_rollback`, `test_api_v2`), `user_version` 7, nhận diện DB v1, `test_playbooks` duyệt khối lồng của `rollback.yml`.
- **Smoke UI** (Edge 158 headless + CDP, DB seed tạm, cổng 8817): Schedules + modal New schedule, job patch → modal Rollback (đổi Method sang Filesystem snapshot: host có snapshot bật, host dnf tắt, nút "Revert 1 host(s) and reboot"), job etc-diff (filter, modal diff), job etc-restore, Host (tab Installed → modal History), Package `?tab=history`, Settings, Jobs: **0 lỗi JS/console**.

## 41. Chưa kiểm được / để reviewer

- **Không chạy Ansible thật** (máy dev Windows, không tới được lab): `rollback.yml` khối dnf, `etc.yml`, `rollback-fs.yml`, bước snapshot của `patch.yml`, prune của `scan.yml` chỉ được kiểm cấu trúc YAML + logic helper bằng `run` giả. Cần chạy theo bảng case của DESIGN-2.6 §F trên lab-alma8 (#78 curl/libcurl), lab-ubuntu-lvm, lab-ubuntu-btrfs, lab-rocky-lvm.
- **Rocky 9 thick LVM + BLS** chưa có output thật (Fable đang dựng): `grubby --set-default`, tên file `/boot/loader/entries/<machine-id>-<ver>.conf`, `rpm -qf /boot/vmlinuz-<ver>` sau rollback, và `lvconvert --merge` của snapshot thick trên root xfs đang mount cần kiểm thật.
- `dnf needs-restarting -s` — tên unit in ra (`sshd.service` hay `sshd`) chưa đo; danh sách bỏ qua khớp cả hai dạng.
- Module `ansible.builtin.dnf` với `allow_downgrade` và spec có epoch (`name-1:ver-rel.arch`) chưa chạy thật.
- Snapshot thin: không kiểm chỗ trống của thin pool trước khi chụp (pool đầy làm origin I/O lỗi) — nên đo trên lab-ubuntu-lvm.
- Scheduler thật (APScheduler bắn `DateTrigger` đúng giờ) chỉ kiểm qua `next_run_at` + `fire()` gọi tay.

## 42. Sửa sau review (Fable chạy lệnh thật trên lab)

| Commit | Lỗi | Sửa |
|---|---|---|
| `b5bc764` | #5: `dnf -q --assumeno downgrade` chỉ in `Operation aborted.` (đo trên lab-alma8, dnf 4.7) → bảng transaction bị ẩn, chặn "would remove packages" và cảnh báo gói kéo theo **không bao giờ chạy**; bản thiếu chỉ còn `Error: No packages marked for downgrade.` | Bỏ `-q` (giữ `--refresh`, `--assumeno`; `LANG=C` từ playbook); thêm mẫu `Unable to find a match: X`; `No packages marked for downgrade|installation|reinstall` mà không có tên → báo mọi spec của lệnh. Test dùng output thật Alma 8 (bảng có dòng header không dấu `:` không thành dòng gói) |
| `1c21dd4` | #6: `/boot` RHEL có `vmlinuz-0-rescue-<machine-id>` không thuộc gói nào (lab-rocky-lvm, Rocky 9.9) | `installed_kernels()` vốn đã bỏ tên có `rescue`; thêm chốt trong `boot_orphans()`: bỏ `0-rescue*` và mọi version không khớp `^\d+\.\d+\.\d+`; điều kiện "phải còn ≥ 1 kernel" chỉ đếm kernel thật. Test dùng danh sách `/boot` + output probe của Rocky 9.9 |

pytest: **408 passed**. Trên `.97` (bản copy `~/ansipatch-2.6-test`, venv service, trước commit `1c21dd4`): 406 passed.

## 43. Sửa sau test lab rollback fs (Fable, 29/11)

| Lỗi | Sửa |
|---|---|
| **P1** — job #103 lab-rocky-lvm: patch #95 cài kernel-core `741.28.1` không reboot (checkpoint `741.22.1` vẫn chạy). `boot_select()` thoát sớm "already running the checkpoint kernel" vì `kernel == uname -r`, trong khi `grubby --default-kernel` = `741.28.1`. Sau merge, `/lib/modules/741.28.1` mất theo root, `/boot` riêng vẫn còn `vmlinuz-741.28.1` + BLS entry → boot kernel không module → eth0 down, emergency mode. Cùng nguyên nhân: lab-ubuntu-lvm #101 boot 6.8.0-151 thay vì 142 (vô hại vì 151 có từ trước checkpoint) | `boot_select()` bỏ so với kernel đang chạy (kernel đang chạy không nói gì về lần boot sau). Debian: luôn `grub-reboot <submenu>><entry>` khi tìm thấy entry (một lần, vô hại nếu đã là default). BLS: đọc `grubby --default-kernel`; đã là `/boot/vmlinuz-<kernel>` → `none` ("default kernel already …"), ngược lại `--set-default` (lỗi đọc default → vẫn set). Checkpoint không ghi kernel → warning. `rollback-fs.yml`: warning của bước chọn kernel được ghi vào `ansipatch_fs_warnings` và in console **ngay trước merge/reboot** (host không lên lại thì report rescue vẫn có), không ghi lặp sau reboot. Test: kernel checkpoint đang chạy nhưng default khác → grub-reboot / grubby được gọi; BLS default đã đúng → none |
| Sau rollback fs thành công, `/var/tmp/ansipatch-<patch job>` xuất hiện lại (có trong snapshot vì patch chụp khi thư mục đó tồn tại) — lab-ubuntu-lvm `/var/tmp/ansipatch-93`, lab-ubuntu-btrfs `ansipatch-94` sau #101/#102 | extravar `fs_source_job_id`; task sau "Verify that the root is the snapshot" xoá đúng `/var/tmp/ansipatch-<source job>` (`state: absent`, `failed_when: false`) |

Ghi chú sau kiểm lab hotfix (không sửa code lúc này): kết quả lưu của job scan (`job_hosts.result`) không có `fs_removed` (cùng thiếu sót hiển thị như `snapshots_used`; job log vẫn ghi `filesystem snapshot(s) of job(s) #… removed`); prune giữ snapshot của job có id lớn hơn job scan là **chủ đích** (một patch có thể đang chụp — docstring `fs_prune`).

## 44. Đợt sửa review 29/11 (đợt 1)

Nhánh `review-1129` tạo từ `ffc0353` (worktree riêng, không đụng `v2.6`/`main`). Quyết định: [REVIEW-20261129.md](../REVIEW-20261129.md) §1 (mọi dòng "Đợt 1": F-01…F-15, F-28); chi tiết lỗi + trích code: [REVIEW-20261129-astra.md](../REVIEW-20261129-astra.md). Phiên bản `2.7.0` (Unreleased), schema giữ v7.

### Đã làm

| ID | File | Ghi chú |
|---|---|---|
| F-06 | `app/db.py` (`DB.tx`) | `COMMIT` nằm trong `try`; mọi exception → nếu `in_transaction` thì `ROLLBACK` (lỗi ROLLBACK chỉ log) rồi raise exception gốc |
| F-02, F-28 | `app/main.py` (`secure_data_dir`, `open_db`), `deploy/ansipatch.service`, `docs/SECURITY.md` §2.7a | `data/` 0700, `data/ansipatch.db*` 0600 trước khi mở DB (SQLite cho `-wal`/`-shm` cùng mode với file DB) và lần nữa sau `init_schema`; đổi gì thì log 1 dòng warning; non-POSIX chỉ log. Unit: `User/Group=ansipatch` (lệnh `useradd` ở đầu file), `UMask=0077`, `TimeoutStopSec=60`, 7 tùy chọn hardening |
| F-01 | `ansible/tasks/helper_dir.yml` (mới), `tasks/common.yml`, `scan.yml`, `patch.yml`, `rollback.yml`, `reboot.yml`, `etc.yml`, `rollback-fs.yml` (2 chỗ), `cleanup.yml`, `app/runner.py` (thông điệp cleanup), README, ARCHITECTURE | `stat` (`follow: false`) cha + thư mục job → `assert` (không tồn tại, hoặc thư mục thật của uid 0) → tạo `/var/lib/ansipatch`, `/var/lib/ansipatch/jobs` (root:root, `follow: false`) → tạo `/var/lib/ansipatch/jobs/<job>` 0700 → `stat` + `assert` (dir, không symlink, uid 0, `0700`) rồi mới upload helper. `ansipatch_rb_apt_root` = `/var/lib/ansipatch/jobs/<job>-apt`. `/run/ansipatch-top-<job>` và `/var/backups/ansipatch` giữ nguyên |
| F-03 | `app/runner.py` (`_waiting`, `_enqueue`, `_start_ready`, `waiting_for`, `_hosts_of`), `app/db.py` (`job_host_ids`), `app/routes/jobs.py`, `static/app.js` | Dispatcher không còn `asyncio.Queue` + `Condition`: danh sách `_waiting` theo thứ tự queue + `asyncio.Event` `_changed` (set khi có job mới, job xong, cancel job queued, `wake()`). Mỗi lượt duyệt `_waiting` theo thứ tự: job chạy được khi còn slot và không host nào bị "giữ" (bởi job running hoặc job queued trước nó đang chờ). `GET /api/jobs/{id}` → `waiting_for: [{job_id, host}]`; `GET /api/jobs` → `waiting` + `waiting_for`. UI: callout trên trang job, chữ phụ trong bảng job |
| F-04 | `app/routes/hosts.py` (`busy_message`), `app/db.py` (`DB.exclusive`) | `PUT`/`DELETE /api/hosts/{id}` → 409 "<host> is in job #N (kind, status) - wait until it finished or cancel it"; kiểm + ghi trong `db.exclusive()` (giữ RLock: không job nào được tạo xen giữa). UI có sẵn: modal hiện lỗi, xoá → toast |
| F-05 | helper (`checkpoint --json-out`), `patch.yml` (task "Fetch checkpoint to the AnsiPatch server"), `app/checkpoints.py` (`fetched_checkpoint_path`), `app/runner.py` (`JobContext._checkpoint/_store_checkpoint/_checkpoint_logged/recover_checkpoints`, `_finalize`), `static/app.js` | Helper ghi đúng JSON của marker vào `<helper dir>/checkpoint.json` (0600); `patch.yml` fetch về `checkpoint_dir/<host>/checkpoint.json` ngay sau "Record checkpoint", trước mọi task đổi gói, không `ignore_errors`. Lỗi lưu (kể cả marker không hợp lệ) → `checkpoint_errors[host]` + log, không làm chết thread runner. `_finalize`: host chưa có dòng `checkpoints` → đọc file (≤ 64 MB, phải `kind: checkpoint`) → lưu; vẫn lỗi → `summary.warnings`, thêm vào `result.warnings` của host, event `ansipatch_checkpoint`. Lưu xong thì xoá bản fetch |
| F-07 | `app/db.py` (`purge_jobs`, `purge_checkpoints`), `app/scheduler.py` (`run_housekeeping`) | `purge_jobs(job_days, checkpoint_days)` bỏ qua: `cleanup_pending = 1`; nguồn của job queued/running; nguồn của schedule `enabled`; job có checkpoint mới hơn `checkpoint_retention_days` hoặc checkpoint nằm trong `params.checkpoint_id` của job active. `purge_checkpoints` bỏ qua checkpoint trong `params.checkpoint_id` của job active và checkpoint của patch job là nguồn của job active / schedule enabled. Mọi điều kiện nằm trong cùng câu SELECT của transaction xoá |
| F-08 | helper (`btrfs_switch_names`, `btrfs_finish_switch`, `fs_merge`, `fs_verify`, `fs_verify_merged`, `fs_probe`) | Thứ tự mới: (xoá `.new-<job>` sót của lần trước) → `btrfs subvolume snapshot <ro snap> <subvol>.new-<job>` → `rename(current, .pre-rollback-<job>)` → `rename(.new, current)` (lỗi → trả root cũ về tên). Phục hồi: `<subvol>` thiếu + đúng 1 `<subvol>.new-<n>` → đổi tên + warning; 0 hoặc > 1 bản → lỗi "repair by hand" (không đoán) |
| F-09 | helper (`fs_probe`, `fs_verify`) | `btrfs subvolume list -o /` (parser `nested_subvolumes` sẵn có); có kết quả → `supported=False`, `reason="nested subvolumes under the root (…): a root snapshot would not include them"`; lệnh lỗi → cũng unsupported. `fs_verify` (bước đầu của rollback fs) từ chối nếu subvolume lồng xuất hiện sau khi chụp |
| F-10 | helper (`is_snapshot_of`, `lvm_snapshots(vg, origin_lv)`, `foreign_warning`, `fs_snapshot_create`, `fs_prune`, `_lv_row`, `fs_verify`) | Chỉ LV tên `ansipatch-<n>` có `lv_attr[0]` ∈ `sSV` **và** `origin == LV root`; còn lại là `foreign` → warning "LV ansipatch-12 is not an AnsiPatch snapshot of root: left alone". `fs_verify` thêm lỗi "is not a snapshot (lv_attr …)" |
| F-11 | helper (`selinux_relabel`, `cmd_etc_restore`) | Sau vòng ghi: có `/sys/fs/selinux/enforce` + tìm thấy `restorecon` → `restorecon -F <file>` từng file đã ghi; lỗi từng file / thiếu `restorecon` → warning trong marker. Giới hạn ACL/xattr ghi trong docstring helper |
| F-12 | `app/models.py` (`FsSnapshotRemoveIn`), `app/routes/hosts.py`, `static/app.js` (`hostFsPanel`) | Body `{"checkpoint_id": int ≥ 1}` (extra=forbid); khác `latest_fs_checkpoint(host)["id"]` → 409 "the host's snapshot changed (now job #N) - reload …"; kiểm + tạo job trong `db.exclusive()` |
| F-13 | `static/app.js` (`confirmScheduleRun`, nút Run now), `app/scheduler.py` (`run_now`, `ScheduleBusy`), `app/routes/schedules.py` | Confirm cho patch/reboot: kind, target → số + tên host (≤ 8), mode / reboot policy / dry run hoặc serial, callout reboot; nút đỏ trừ patch dry run; rollback giữ confirm cũ; scan không hỏi. Cả lượt hỏi + gửi nằm trong `busy()`. Server 409 khi `last_job_id` còn queued/running |
| F-14 | `app/runner.py` (`_finalize`, `_queue_rescan`, `_start_cleanup`, `_cleanup_after_restart`, `_execute`, `_run`), `app/db.py` (`recover_jobs`, `update_job_summary`), `static/app.js` | `_finalize`: job patch/rollback không dry run, playbook đã chạy, kết thúc vì cancel / interrupted / timeout → host có `status = running` lúc đó vào `summary.rescan_hosts`. Crash (không có `_finalize`): `recover_jobs` ghi host `running` vào `rescan_hosts`. `_queue_rescan`: một lần (`rescan_job_id`), bỏ host đã xoá, `submit_job("scan", …, trigger="auto:rescan", name="Rescan after interrupted job #N")`, event `ansipatch_rescan`. Gọi sau cleanup (task cleanup → rescan), ngay khi không có cleanup, sau cleanup lúc khởi động; không bao giờ khi `_stopping`. Trang job: dòng "Rescan → job #N" |
| F-15 | `app/db.py` (`claim_once_schedule`), `app/scheduler.py` (`fire`/`_fire`/`run_now`, khoá `_firing`) | One-off: `UPDATE … SET enabled=0 WHERE id=? AND enabled=1 AND once_at IS NOT NULL` trước khi submit; 0 dòng → log, `None`. Thêm khoá trong process theo schedule: `fire` của APScheduler bỏ qua nếu cùng schedule đang được bắn, `run_now` → 409 |
| — | `app/__init__.py` = `2.7.0`, `CHANGELOG.md` `[2.7.0] - Unreleased` | |

### Sai khác so với quyết định

| ID | Quyết định | Đã làm | Lý do |
|---|---|---|---|
| F-01 | `/var/lib/ansipatch` và `/var/lib/ansipatch/jobs` root:root **0700**, universe apt `<job>-apt` 0755 | Hai thư mục cha **0711** (root:root, `follow: false`); thư mục job vẫn 0700 | Với cha 0700, user sandbox `_apt` không đi xuyên được tới `<job>-apt/lists/partial` → apt tải "unsandboxed as root" (cảnh báo) — đúng thứ thiết kế universe 0755 muốn tránh. 0711: chỉ root ghi/liệt kê được; người khác chỉ đi xuyên khi biết tên, thư mục job 0700 vẫn kín. Không tạo trước được (cha không ghi được) nên tấn công F-01 vẫn bị chặn |
| F-01 | Sửa đường dẫn trong cleanup / rollback fs | `cleanup.yml` xoá cả `/var/tmp/ansipatch-<job>[-apt]`; rollback fs xoá cả `/var/tmp/ansipatch-<source job>` | Job 2.6 bị ngắt bởi chính lần restart nâng cấp được dọn ở lần khởi động 2.7; snapshot chụp bởi patch 2.6 mang thư mục cũ |
| F-03 | Job chờ khi host nằm trong job **running** | Còn chờ cả job **queued trước nó** đang chờ cùng host (giữ thứ tự theo host); `GET /api/jobs` có thêm `waiting_for` ngoài `waiting` | Không thì scan đến sau có thể chen trước patch đang đợi cùng host (và patch đợi mãi khi có scan liên tục). Bảng job cần tên host/job để hiện "waiting for <host> (job #N)" |
| F-03 | (không nói) | Trùng host = trùng `host_id`; hai bản ghi host khác id cùng địa chỉ (alias) **không** bị coi là trùng | Ngoài phạm vi quyết định; Astra gợi ý khoá phía host cho alias — để đợt sau |
| F-04 | 409 cho `PUT`/`DELETE` | Thêm: import INI `update_existing` bỏ qua host bận (ghi vào `errors`); kiểm-rồi-ghi trong `DB.exclusive()` | Import là đường sửa host thứ ba; không giữ khoá thì job có thể được tạo xen giữa kiểm và ghi |
| F-04 | Ghi chú id reuse trong DATABASE.md | Chưa ghi | `docs/DATABASE.md` chưa có trên nhánh này (đang viết ở phiên khác); đợt tài liệu sẽ thêm |
| F-04 | — | Sửa 2 test cũ: `test_host_renamed_while_queued`, `test_host_deleted_while_queued` (`tests/test_runner_async.py`) giờ kiểm 409 rồi đổi/xoá host **trong DB** | Hành vi API đổi có chủ ý; vẫn giữ test cho `prepare_job_hosts` (khớp theo host id lúc job bắt đầu) |
| F-05 | Lưu lại từ file khi lưu marker lỗi | Marker **không hợp lệ** cũng đi đường này (thử file, vẫn lỗi → warning); bản fetch bị xoá khi checkpoint đã vào DB, giữ lại khi lỗi | Trước đây marker sai chỉ log; giờ cùng một cơ chế cảnh báo. Không để bản sao manifest nằm thừa trong `data/checkpoints` |
| F-05 | — | Crash của chính process giữa job (không có `_finalize`): bản fetch **không** được nhập lúc khởi động | `recover_jobs` không có `JobContext`; ghi vào đợt 2 (cùng F-24 shutdown) |
| F-07 | Loại trừ theo danh sách | `purge_checkpoints` giữ thêm checkpoint của patch job là nguồn của job active / schedule enabled; housekeeping đổi thứ tự: checkpoint trước, job sau | Rollback queued (fs) và rollback hẹn giờ đọc checkpoint lúc chạy; thứ tự mới cho phép job hết checkpoint được xoá ngay đêm đó. `test_housekeeping_prunes_checkpoints_and_archives` sửa theo (job cũ còn checkpoint trong hạn → không bị xoá; `make_patch_job` để `cleanup_pending=1` nên test đặt lại 0) |
| F-08 | `fs_probe`/`verify-merged` phát hiện `.new-<job>` sót | Phục hồi ở `fs_merge` (đầu), `fs_verify`, `fs_verify_merged`, và `fs_probe` **chỉ khi** tên subvolume đang chạy khác tên trong fstab; khi đó probe còn trả `supported=False` ("waits for its reboot") | `fs_probe` không mount top level trong trường hợp thường (mỗi probe thêm mount/umount); dấu hiệu bị ngắt giữa hai rename trên máy còn chạy chính là root sống mang tên `.pre-rollback-<job>`. Chụp snapshot mới khi merge đang chờ reboot sẽ chụp nhầm root cũ |
| F-09 | Probe từ chối | Thêm: `fs_verify` từ chối rollback nếu subvolume lồng xuất hiện **sau** khi chụp; `btrfs subvolume list` lỗi → unsupported | Không thì checkpoint cũ (chụp khi chưa có lồng) vẫn merge được và làm mất dữ liệu lồng |
| F-10 | Áp cho create/prune/verify | `_lv_row` trả cả dòng `foreign` để `fs_verify` báo đúng lý do ("belongs to home", "is not a snapshot") thay vì "is gone"; `fs_prune --remove N` cũng không xoá LV foreign | Thông điệp lỗi rõ hơn cho người vận hành |
| F-11 | `restorecon` khi SELinux | Chạy cả khi SELinux **permissive** (file `/sys/fs/selinux/enforce` có ở cả hai chế độ) | Nhãn sai vẫn gây lỗi khi chuyển sang enforcing |
| F-13 | 409 khi `last_job_id` active | Thêm 409 khi cùng schedule đang được bắn (khoá trong process) và cho one-off đã chạy/đã tắt | Bấm đúp trước khi `last_job_id` kịp ghi; one-off đã được claim (F-15) không còn chạy lại được — báo rõ thay vì 400 rỗng |
| F-14 | Host `failed` do interrupted/canceled/timeout | Gồm host `canceled` (cancel của người dùng đặt status `canceled`, không phải `failed`); bỏ dry run; crash (qua `recover_jobs`) cũng được rescan | Cancel giết `ansible-playbook` giống stop; dry run không đổi gói |
| F-28 | User riêng `ansipatch` | Thêm `Group=ansipatch`; README/DEPLOY chưa có hướng dẫn chuyển cài đặt đang chạy bằng `ubuntu` (`/home/ubuntu/ansipatch` trên lab) sang user mới | Đợt tài liệu (DEPLOY.md) sẽ viết; chỉ đầu file unit có lệnh tạo user |

### Kiểm thử

- `.venv\Scripts\python.exe -m pytest -p no:cacheprovider`: **456 passed, 1 skipped** (trước nhánh: 411 passed). Skip: `test_open_db_enforces_modes_on_posix` (chỉ chạy trên Linux).
- `node --check static/app.js`: OK. `tests/test_security.py` (CSP: không `innerHTML`, không style inline) xanh.
- Test mới theo finding: F-06 `test_db.py` (COMMIT lỗi do FK deferred → không kẹt transaction; lỗi giữa chừng → rollback); F-02/F-28 `test_deploy_files.py` (unit, chmod giả, chmod lỗi, POSIX thật); F-01 `test_playbooks.py` (helper_dir.yml, mọi playbook dùng `/var/lib/ansipatch/jobs`, không còn `/var/tmp` ngoài cleanup/rollback-fs); F-03 `test_runner_async.py` (cùng host chạy lần lượt, khác host song song, giữ thứ tự theo host, cancel job đang chờ, `max_concurrent_jobs` vẫn áp); F-04 `test_api_v2.py`; F-05 `test_runner.py` (lỗi lưu → lưu từ bản fetch; không có bản / bản sai → warning) + `test_helper.py` (`--json-out`) + `test_playbooks.py` (fetch trước khi đổi gói); F-07 `test_db.py` (6 test, mỗi loại trừ một test); F-08/F-09/F-10 `test_fs_snapshot.py` (thứ tự snapshot→rename, xoá bản `.new` sót, hoàn tất rename bị ngắt, probe khi root bị đổi tên, output `btrfs subvolume list -o /` có docker + machines, `lvs` có LV thường / snapshot LV khác / thin không origin, verify từ chối); F-11 `test_etc.py` (run giả ghi lại lệnh `restorecon -F`); F-12 `test_fs_snapshot.py`; F-13/F-15 `test_schedules_v26.py` (bắn 2 lần → 1 job, claim trước submit, 409 qua API); F-14 `test_runner_async.py` (cancel patch → cleanup → rescan; dry run / scan / reboot không rescan; job xong không rescan), `test_interrupted.py` (stop → khởi động lại → cleanup → rescan; `recover_jobs` ghi host running), `test_runner.py` (timeout chỉ lấy host running; fail thường không rescan).
- Test cũ sửa theo hành vi mới: đường dẫn `/var/tmp` → `/var/lib/ansipatch/jobs` (`test_playbooks.py`, `test_fs_snapshot.py`, `test_runner_async.py`, `test_interrupted.py`); `test_merge_lvm_and_btrfs` (thứ tự mới), `test_verify_lvm` (lambda nhận `top_base`), `test_verify_merged_btrfs_cleans_up` (top level có `@` như máy thật); `test_host_renamed_while_queued`, `test_host_deleted_while_queued` (409); `test_housekeeping_prunes_checkpoints_and_archives` (F-07).
- Không chạy Ansible, không deploy, không đụng lab.

### Chưa kiểm được / để reviewer

- **Mọi thứ cần host Linux thật** — chưa chạy playbook nào: `tasks/helper_dir.yml` (tạo `/var/lib/ansipatch` 0711 + thư mục job 0700, `assert` với symlink/thư mục của user khác có sẵn, `follow: false` trên ansible-core của `.97`), đường dẫn `import_tasks: helper_dir.yml` lồng trong `tasks/common.yml`, `rollback-fs.yml` import 2 lần cùng play.
- **apt sandbox**: rollback apt thật với universe `/var/lib/ansipatch/jobs/<job>-apt` — kiểm không có dòng "Download is performed unsandboxed as root" (lý do của mode 0711).
- **Unit hardening** (`ProtectSystem=full`, `PrivateTmp`, `NoNewPrivileges`, `UMask=0077`, `User=ansipatch`) chưa chạy trên systemd thật: ansible-runner/ssh với `~/.ansible`, khoá SSH trong home, `known_hosts`, `/tmp` riêng; lệnh kiểm V1 của Astra (`systemctl show`, `namei -l`, `find … -printf '%m'`).
- **Quyền `data/`** trên cài đặt cũ (`.97`): log `restricted permissions …` lần khởi động đầu, `-wal`/`-shm` 0600.
- **SELinux** (F-11): `restorecon -F /etc/shadow` trên lab-alma9 enforcing (lệnh V2 của Astra), login/sshd sau restore.
- **btrfs thật** (F-08/F-09): merge mới trên lab-ubuntu-btrfs (snapshot `@.new-<job>` rồi 2 rename, reboot, verify-merged), giả lập ngắt giữa hai rename; `btrfs subvolume list -o /` trên host có docker btrfs / `/var/lib/machines` (định dạng output, `top level`).
- **LVM thật** (F-10): `lv_attr`/`origin` của thin snapshot đang merge và thick snapshot (`swi-a-s---`, `Swi-a-s---`) trên lab-ubuntu-lvm / lab-rocky-lvm.
- **Checkpoint fetch** (F-05): kích thước `checkpoint.json` thật (manifest + install_times) và thời gian fetch thêm cho mỗi host.
- **Rescan** (F-14) với job thật bị cancel giữa lúc `apt`/`dnf` chạy; F-03 với 2 job thật cùng host (scan + patch).
- UI chỉ kiểm bằng `node --check` + test CSP, chưa mở trình duyệt: callout "Queued — waiting for…", cột status bảng job, dialog Run now của Schedules, link Rescan, callout Warnings.

## 45. Đợt sửa review 29/11 (đợt 2a)

Nhánh `review-1129-2a` tạo từ `review-1129` (`137420d`), worktree riêng `Lab/ansipatch-review-2a`; không đụng `review-1129`, `review-1129-2b`, `v2.6`, `main`. Quyết định: [REVIEW-20261129.md](../REVIEW-20261129.md) §1 (mọi dòng "Đợt 2"/"Đợt 2a": F-16…F-27, F-29…F-31, F-33…F-36) và §2 (B-7, B-10, phần server của UM-5/UM-8, dòng "Cosmetic đã biết"); bằng chứng: [REVIEW-20261129-astra.md](../REVIEW-20261129-astra.md), [UI-TEST-20261129.md](../UI-TEST-20261129.md) §5. Phiên bản giữ `2.7.0` (Unreleased), schema giữ v7. `docs/API.md` + `docs/DATABASE.md` (bản đang viết, untracked ở repo chính) được đưa vào nhánh rồi cập nhật theo từng thay đổi.

### Đã làm

| ID | File | Ghi chú |
|---|---|---|
| F-16 | `app/auth.py` (`LoginThrottle.begin_attempt/end_attempt`, `login`, `_refuse_if_locked`, `_busy`) | Slot "đang xử lý" lấy **trước** `to_thread(verify_password)`, giữ tới khi trả lời (kể cả 1 s trễ khi sai): ≤ 2/IP (`MAX_INFLIGHT_PER_IP`), ≤ 20 toàn cục (`MAX_INFLIGHT_TOTAL`); vượt → 429 `Retry-After: 5`, không băm. Khoá IP kiểm lại sau `_slow_down` |
| F-17 | `app/db.py` (`change_password`, `create_session(expected_password_hash)`), `app/auth.py` | `UPDATE users` + `DELETE sessions` (trừ phiên giữ lại) trong một `tx()`, có compare-and-set trên hash đã kiểm (0 dòng → 409). Login: `INSERT … SELECT … WHERE password_hash = ?` → 0 dòng = 401 "the password was changed meanwhile - sign in again". `reset_admin_password` dùng `change_password` |
| F-18, F-34 | `app/routes/jobs.py` (`job_stream`, `_session_ok`, `_close`, `WS_REVALIDATE_S`) | `accept()` rồi mới `close(4401/4404)`; vòng live dùng `asyncio.wait(timeout=…)` giữ nguyên task `queue.get()`, cứ 60 s gọi `user_from_connection` (+ `must_change`) trong thread → hỏng = đóng 4401 |
| F-19 | `app/etcdiff.py` (`_CountingReader`, `_Archive`, `member_name_problem`, `read_archive`, `build_restore_archive`) | `gzip.GzipFile` → reader đếm byte đã giải nén → `tarfile.open(mode="r\|")` (stream): mọi byte tarfile đọc (header, PAX, thư mục, member bị từ chối, member bị bỏ qua) tính vào `MAX_TOTAL_BYTES`; mọi header tính vào `MAX_ENTRIES` (vượt = `truncated`); tên > `MAX_NAME_LEN` (4096) bị từ chối; `zlib.error` cũng thành `ArchiveError` |
| B-7 | `app/etcdiff.py`, `app/models.py` (`EtcRestoreIn`), helper (`etc_member_name`), `app/runner.py` (`_etc`), `static/app.js` (1 dòng) | `\` là ký tự thường; `rejected = ["<tên> (<lý do>)"]` (lý do: `outside etc/`, `absolute path`, `'..' in the path`, `name longer than 4096 characters`, `not a file under etc/`, `duplicate member`…), khử trùng khi gộp checkpoint + live; log job nêu 5 member đầu; UI bỏ chữ "outside etc/" |
| F-20 | `app/runner.py` (`MAX_DUMP_BYTES`, `MAX_MARKER_BYTES`, `MAX_EVENT_STDOUT`, `MAX_JOB_EVENTS`, `find_marker`, `MarkerTooLarge`, `clip_stdout`, `JobContext._output`, `_packages`) | Dump đọc ≤ 32 MB (cắt ở cuối dòng + warning "inventory incomplete"); payload marker > 4 MB không `json.loads` (warning event); stdout mỗi event ≤ 64 KB (cắt trước khi chạy regex ANSI); ≤ 50 000 event output/lần chạy rồi một event `ansipatch_truncated`, marker/trạng thái/dòng `ansipatch_*` vẫn xử lý |
| F-21 | `app/routes/hosts.py` (`range_count`, `InventoryTooLarge`, `MAX_IMPORT_HOSTS`, `MAX_RANGES_PER_LINE`, `import_hosts`) | Tính số tên từ các dải **trước** khi mở rộng: > 2 dải/dòng, > 5 000 tên/dòng, > 5 000 host/lần import → 400 "inventory not imported: line N: …", không tạo host nào |
| F-22 | `app/rollback.py` (`plan_fingerprint`, `check_fingerprint`, `restrict_preview`, `PlanChanged`, `rollback_targets` + `from`, `select_rollback_hosts(fingerprint=)`), `app/models.py` (`RollbackIn.fingerprint`, `RollbackParams.allow_drift`), `app/routes/jobs.py`, `app/runner.py` (`submit_rollback`, `build_extravars`), helper (`load_targets`, `drift`, `plan_rollback(allow_drift)`, `--allow-drift`), `ansible/rollback.yml` | Preview trả `fingerprint` (packages) + `fingerprint_fs` (fs); POST có `fingerprint` khác bản tính lại trên preview cả job → 409 `{"error", "preview"}`. Helper: bản đang cài khác cả `from` lẫn đích → host fail "drifted since the patch …", trừ `--allow-drift yes` |
| F-23 | `app/runner.py` (`_start_ready` async + `_dispatch_state`, `_read_max_jobs`, `_max_jobs`/`_max_jobs_stale`, `_execute` + `_prepare`, `_run`, `_cleanup*`, `_nothing_to_clean`/`_hosts_to_clean`, `_cleanup_done`), `app/db.py` (`job_statuses`) | Mọi gọi DB của coroutine đi qua `asyncio.to_thread`; toàn bộ chuẩn bị job (job, settings, `prepare_job_hosts`, event start, inventory, archive restore, plan) chạy trong `_prepare` ở thread pool; `wake()` chỉ đánh dấu cache `max_concurrent_jobs` cũ |
| F-24 | `app/db.py` (`DBClosed`, `close` idempotent + cờ `closed`, `_check_open` trong `all/one/execute/tx`), `app/runner.py` (`STOP_TIMEOUT_S`, `stop`, `on_event`, `_run`, cleanup) | Ghi sau khi đóng → `DBClosed`; `on_event` log một warning mỗi job, `_run`/cleanup log một dòng. `cleanup.yml` chạy với `cancel_callback=lambda: self._stopping`. `stop()` huỷ + chờ dispatcher, rồi chờ job + cleanup **chung** ≤ 40 s |
| F-25 | `app/runner.py` (`MAX_CLEANUP_ATTEMPTS`, `_cleanup_done`, `_hosts_to_clean`, `_give_up_cleanup`), `static/app.js` (`cleanupBadge`) | `summary.cleanup = {done, failed: {host: lý do}, attempts[, gave_up]}`; `cleanup_pending` chỉ về 0 khi mọi host dọn xong; khởi động sau chỉ chạy lại host trong `failed`; lượt thứ 3 vẫn lỗi → `gave_up`, `cleanup_pending = 0`, log "giving up after 3 attempt(s) - remove … by hand on …". Trang job: badge "cleanup pending" / "cleanup failed" |
| F-26 | helper (`check_parents`, `preflight_restore`, `fsync_dir`, `write_restored_file`, `cmd_etc_restore`), `app/runner.py` (`normalize_etc_restore` + `failed`, `_handle` đọc marker của `runner_on_failed` cho etc-restore, `_etc`) | Kiểm mọi đích trước byte đầu tiên (dưới `<root>/etc`, cha là thư mục thật, đích không có / file thường / symlink; thư mục, thiết bị, fifo → từ chối, không cả backup); `fsync` file trước `os.replace`, `fsync` thư mục sau; lỗi giữa chừng → dừng, marker `restored` + `failed`, rc=2; server giữ kết quả từng phần và log "NOT restored: …" |
| F-27 | `app/routes/jobs.py` (`EVENT_PAGE`, `replay`, `_log_chunks`, `GET /api/jobs/{id}/log`), `app/runner.py` (`EventHub.QUEUE_SIZE`, `publish`), `static/app.js` (`downloadLog`, `gap`) | Replay theo trang `after_id` tới hết; log đầy đủ stream `text/plain` (attachment); queue đầy → xoá phần tồn + `{"type": "gap"}` + thông điệp mới; socket nhận `gap` thì gửi lại event từ DB sau id cuối đã gửi, chuyển `gap` cho client, đọc lại trạng thái job (gửi `job` cuối nếu đã xong). UI: "Download log" tải từ server, `gap` → `scheduleRefresh()` |
| F-29 | `app/runner.py` (`cancel`) | Sau `_cancel.add` đọc lại status; không còn `running` → `discard` + `JobFinished` (409) |
| F-30 | `app/models.py` (`SSH_OPTION_KEYS`, `check_ssh_common_args`, `SettingsIn._ssh_args`), `docs/SECURITY.md` §2.11 | `shlex.split`; chỉ `-o Key=Value` / `-oKey=Value`, Key (không phân biệt hoa thường) trong 19 khoá của quyết định; còn lại 422 nêu token |
| F-31 | `app/auth.py` (`initial_password_path`, `_write_initial_password`, `_announce_password`, `remove_initial_password`, `ensure_admin`, `reset_admin_password`, `change_password`), README, `run.sh`, DEVELOPER-GUIDE, ARCHITECTURE | `<data_dir>/initial-password.txt` (`O_CREAT` 0600 + `chmod`), console in đường dẫn + `sudo cat …`; đổi mật khẩu bắt buộc xong → xoá file |
| F-33 | helper (`fs_record`), `app/checkpoints.py` (`normalize_fs_snapshot`), `app/runner.py` (`_checkpoint_logged`), `app/rollback.py` (`fs_availability`) | Không có snapshot dù root hỗ trợ → `reason` = cảnh báo đầu (helper; server làm lại khi helper cũ); `fs_snapshot_json` giữ `warnings` (≤ 20); mỗi cảnh báo checkpoint thành event "checkpoint warning: …"; preview dùng `reason`/`warnings` trước câu "off or dry run" |
| F-35 | `app/auth.py` (đổi mật khẩu), `app/runner.py` (`MAX_RESULT_ITEMS`, `_items`), `app/routes/jobs.py` (`list_jobs`), `app/routes/hosts.py` (`_annotated`), `app/routes/schedules.py` | Sai `current_password` → `throttle.failure(ip)`, khoá → 429; `updates`/`changed` ≤ 20 000; `GET /api/jobs` `kind: JobKind`, `status: JobStatus` (422); POST/PUT host trả `annotate()`; `POST /schedules/{id}/run` 201 |
| F-36 | `app/db.py` (`FORM_JOB_KINDS`, `JOB_STATUSES`, docstring `_migrate`, chú thích `last_job_id`), `app/models.py` (`JobKind`, `FormJobKind`, `ScheduleKind`, `JobStatus`) | Chọn "nguồn duy nhất": `Literal[...]` dựng từ tuple trong `db.py`; test kiểm `set(runner.PLAYBOOKS) == set(JOB_KINDS)`. DATABASE.md/API.md ghi `last_job_id` không FK, `etc_archive_bytes`/`lv_size`/`vg_free` bị bỏ |
| B-10 | `app/scheduler.py` (`validate_cron`, `NEVER_HORIZON`, `NEVER_RUNS`), `app/routes/schedules.py` | `validate_cron` hỏi trigger lần chạy đầu: không có hoặc > 5 năm → "this schedule never runs (no run time in the next 5 years)"; vì `ScheduleIn._cron` và preview cùng dùng nên POST/PUT 422, preview `valid: false` |
| UM-5 (server) | `app/netinfo.py` (mới), `app/routes/hosts.py` (`annotate`), `app/routes/settings.py` (`system_info`), `tests/conftest.py` (`netinfo_offline`) | `local_addresses()`: `ip -json addr` (mọi interface, IPv4/IPv6, cả loopback), không có → `getaddrinfo(gethostname())`; cache 5 phút. `server_flags()`: IP so thẳng; tên phân giải song song (≤ 16 thread) với ngân sách 5 s tổng, cache 5 phút theo address, lỗi/timeout = false. Mọi host trả về có `is_server`; `/api/system.local_addresses` |
| UM-8 (server) + cosmetic | `app/runner.py` (`fs_verified`, `result_summary_line(fs=)`, `JobContext.fs_plans`, `_apply`), `app/rollback.py` (`fs_snapshot_label`), helper (`cmd_report`) | Rollback `fs`: `result.fs_verified = {snapshot, type, would_merge, merged, rebooted}`; log "[h] rollback: snapshot vg0/ansipatch-N verified – would merge and reboot (dry run)" / "merged and rebooted". `result.snapshots_used` (rollback), `result.fs_removed` (scan). `report --failed yes` luôn diff thật (dry run thất bại không còn báo cả plan); runner lưu `changed_pkgs = []` cho dry run thất bại của helper cũ |
| — | `CHANGELOG.md` `[2.7.0]` (mục "Đợt 2a" trong Security/Fixed/Changed), `docs/API.md`, `docs/DATABASE.md`, `docs/SECURITY.md`, README | |

### Sai khác so với quyết định

| ID | Quyết định | Đã làm | Lý do |
|---|---|---|---|
| F-16 | Đếm in-flight trước khi băm | Slot giữ tới khi trả lời, **kể cả** 1 s trễ sau khi sai | Nhả slot trước khi ngủ thì một IP vẫn mở được 2 lượt băm mới mỗi giây không giới hạn chồng lấn; giữ thêm 1 s làm tốc độ dò ≤ 2 lần/s/IP |
| F-17 | CAS ở `create_session` | Thêm CAS ở `change_password` (hai lần đổi song song → lần sau 409) | Astra F04 nêu cả "concurrent password changes lack a compare-and-set guard" |
| F-18 | Kiểm session mỗi 60 s | Kiểm cả `must_change` (như lúc mở) | `reset-password` đặt lại `must_change`; phiên đó không được xem console |
| F-22 | POST "bắt buộc gửi" fingerprint | `fingerprint` **tuỳ chọn**: không gửi = hành vi cũ; hai giá trị `fingerprint` (packages) và `fingerprint_fs` (fs); `null` khi preview lọc `host_id`; POST so với preview **cả job** rồi mới lọc host; snapshot ID / cảnh báo / Launchpad không vào hash; kiểm cả khi có `run_at` | UI 2.7 (đợt 2b) chưa gửi; bắt buộc ngay sẽ làm hỏng UI hiện tại và schedule (fire không có preview). Preview của UI luôn là cả job, người dùng chọn tập con sau đó. Snapshot ID có thể đổi giữa hai preview (hint Launchpad vừa được lưu) mà không đổi việc sẽ làm → 409 giả |
| F-22 | Helper từ chối version khác `from` lẫn đích | `from` nhiều bản (`"a, b"`): đạt khi mọi bản của `from` đều đang cài; `from = null` (patch đã gỡ) → đạt khi gói vẫn chưa cài; item không có khoá `from` (plan tạo trước 2.7) không bị kiểm; `allow_drift` có ở API (`RollbackParams`), chỉ lưu vào `params` khi `true` | `diff_installed` ghi `to` = các bản **mới thêm**, gói install-only giữ bản cũ song song; job rollback queued từ trước khi nâng cấp không có `from` |
| F-24 | "ghi sau khi đóng → log, không raise" | `DB` **raise** `DBClosed`; chỗ gọi trong runner bắt và log một dòng | DB không biết người gọi muốn gì (route trả lỗi, runner bỏ qua); raise một kiểu riêng rồi bắt ở runner giữ được cả hai. `TimeoutStopSec=60` đã có từ đợt 1; ngân sách `stop()` đổi từ 20 s + 20 s thành 40 s chung |
| F-25 | `summary.cleanup_failed=[hosts]`, retry ≤ 3 lần ở lần khởi động sau | `summary.cleanup = {done, failed: {host: lý do}, attempts, gave_up?}`; 3 = tổng số lượt **kể cả** lượt chạy ngay sau job (tối đa 2 lần thử lại khi khởi động); chỉ thử lại host lỗi; bỏ cuộc → `cleanup_pending = 0` + `gave_up`; lượt bị dừng service cắt ngang không tính; lượt ném exception tính là lỗi mọi host | Giữ lý do từng host để UI/vận hành biết dọn tay ở đâu; `cleanup_pending = 1` mãi thì retention (F-07) không bao giờ xoá job và mỗi lần khởi động lại log "giving up" |
| F-26 | Đích phải là "regular file or absent" | Nhận cả **symlink** ở đích (thay chính link, không đi theo) | Hành vi 2.6 có test (`/etc/resolv.conf` là symlink tới `/run/…`); từ chối sẽ làm không restore được file đó. Thư mục/thiết bị/fifo/socket bị từ chối |
| F-26 | Báo `restored` từng file khi lỗi | Dừng ở file lỗi đầu tiên (không ghi tiếp các file sau); `failed` chỉ có file đó; thông điệp lỗi nêu số file đã ghi / chưa ghi | Tiếp tục sau lỗi (vd ENOSPC) dễ để `/etc` lẫn lộn hơn; người vận hành có backup + danh sách để quyết |
| F-27 | Queue đầy → gửi gap, **client** reload | Hub xoá **toàn bộ** phần tồn (không chỉ cái cũ nhất) + `gap` + thông điệp mới; **server** gửi lại event thiếu từ DB ngay sau `gap`; client chỉ tải lại trạng thái job | Một client đã chậm thì xoá từng cái gây `gap` liên tục; server biết chính xác id cuối đã gửi nên gửi lại không trùng, client (`app.js`, đợt 2b sửa nhiều) chỉ cần 2 dòng |
| F-30 | Allow-list `-o Key=Value` | Key không phân biệt hoa thường (như ssh); giá trị đã lưu trước 2.7 không bị kiểm lại tới lần PUT kế | ssh đọc tên option không phân biệt hoa thường; kiểm lại lúc chạy job sẽ làm job fail bất ngờ sau nâng cấp — ghi vào SECURITY.md §2.11 để vận hành xem lại |
| F-31 | Ghi file 0600 + in hướng dẫn | Thêm: tự xoá file khi đổi mật khẩu bắt buộc xong; `reset-password` ghi cùng file | Mật khẩu đã hết hiệu lực thì không để lại trên đĩa |
| F-33 | Lưu `warnings`/`reason`, log từng warning | Log **mọi** cảnh báo của checkpoint (không chỉ của snapshot); helper cũng tự đặt `reason` | Cảnh báo checkpoint khác ("install time unknown…") trước đây cũng mất; helper chạy trên host là bản server gửi, nhưng server vẫn có nhánh dự phòng |
| F-35 | Throttle đổi mật khẩu theo IP | Chỉ khoá `ip:`; sai vẫn trả **400** (không 401) | Giữ hợp đồng API cũ; khoá chung với login nên 5 lần sai khoá cả login lẫn đổi mật khẩu của IP |
| F-36 | Dùng hằng làm nguồn duy nhất **hoặc** xoá | Dùng làm nguồn, thêm `FORM_JOB_KINDS`, `JOB_STATUSES` | Có chỗ cần (filter `GET /api/jobs`, `JobIn`) |
| B-7 | Nhận backslash, nêu lý do, khử trùng | Định dạng `rejected` đổi thành `"<tên> (<lý do>)"`; thêm lý do `duplicate member` (cùng tên hai lần trong một archive); helper cũng nhận `\` | UI chỉ nối chuỗi nên không phải đổi cấu trúc; dòng UI sửa trong commit riêng |
| B-10 | `next_runs` rỗng → 422 | "Không chạy trong 5 năm" (cũng bắt cron chạy quá xa); kiểm trong `validate_cron` | `0 6 29 2 *` (4 năm/lần) hợp lệ; một chỗ kiểm cho cả model và preview |
| UM-5 | `getaddrinfo`, cache, timeout 5 s, lỗi = false | `local_addresses` gồm cả loopback; phân giải song song với **tổng** 5 s cho cả danh sách, kết quả timeout cũng cache 5 phút | Host khai `127.0.0.1`/`localhost` chính là server; 100 host tên không phân giải được không được làm `GET /hosts` chậm 100 × 5 s |
| UM-8 | "verified – would merge and reboot" / "merged and rebooted" | Thêm hai biến thể "merged - host NOT rebooted yet" và "NOT merged" | Không để dòng log nói sai khi playbook dừng giữa merge và reboot |
| Cosmetic | API không hiện `snapshots_used`/`fs_removed`; rollback failed hiện plan | Sửa ở helper (`report --failed yes` luôn diff thật) + chặn ở runner cho helper cũ | Nguồn gốc là helper báo kế hoạch như thay đổi khi dry run thất bại |
| — | CHANGELOG: sub-heading `### Đợt 2a (review 29/11)` | Dùng `#### Đợt 2a (review 29/11)` trong mỗi mục Security/Fixed/Changed, thêm một câu dẫn ở đầu `[2.7.0]` | Nằm dưới `### Security` nên cấp heading phải thấp hơn; không đổi văn bản đợt 1 |
| — | Cập nhật API.md/DATABASE.md cho thay đổi của mình | Sửa thêm vài chỗ của đợt 1 gặp trên đường (409 sửa/xoá host, body `fs-snapshot/remove`, `waiting_for`, `/var/lib/ansipatch`, retention); mục lệch đã sửa được gạch | Hai file viết theo 2.6; để lại sẽ mâu thuẫn ngay trong cùng bảng |
| — | (không nói) | `test_same_host_jobs_run_one_after_the_other` chờ ansible-runner được gọi trước khi kiểm thứ tự; `test_cancel_cleans_up_helper_directories` kiểm `cancel_callback` thay vì "không có"; 4 test schedule đổi 200 → 201; `test_ensure_admin_first_run` kiểm mật khẩu **không** ra stdout; `test_compare_archives`, `test_rollback_targets_only_actionable`, `test_rollback_schedule_rules` theo hình dạng mới | Hành vi đổi có chủ ý; test đầu là race của chính test (DB báo `running` sớm hơn một chút vì phần chuẩn bị chạy trong thread pool) |
| — | (sự cố trong lúc làm) | 4 commit đầu lỡ đổi line ending LF → CRLF (Python `write_text` trên Windows); đã dựng lại 4 commit đó trên nhánh của mình (`reset --hard 10e637a` + checkout từng commit + `dos2unix` + `commit -C`) trước khi làm tiếp, mọi file giữ LF | Không để diff 4 000 dòng khoảng trắng; chỉ đụng commit chưa ai dùng trên nhánh riêng |

### Kiểm thử

- `..\ansipatch\.venv\Scripts\python.exe -m pytest -p no:cacheprovider` (cwd = worktree): **538 passed, 1 skipped** (trước đợt 2a: 456 passed, 1 skipped). Skip: `test_open_db_enforces_modes_on_posix` (chỉ chạy trên Linux).
- `node --check static/app.js`: OK. `tests/test_security.py` (CSP sạch, reviewer hooks): xanh.
- Test mới: `tests/test_login_race.py` (F-16: 25 login đồng thời một IP qua `httpx.ASGITransport` + `asyncio.gather`, `verify_password` bị chặn bằng Event → đúng 2 lần băm, 23 × 429; trần toàn cục 4 → 4 băm/6 × 429; khoá IP xuất hiện trong lúc chờ theo tên → 429 không băm. F-17: `change_password` nguyên tử + CAS, `create_session` CAS, login chồng lên lúc đổi mật khẩu → 401 không cookie, phiên khác bị đăng xuất. F-35: 5 lần sai mật khẩu hiện tại → 429 cả `/password` lẫn `/login`. F-31: file 0600, stdout không có mật khẩu, CLI `reset-password`, file bị xoá sau khi đổi), `tests/test_console_stream.py` (F-34 mã 4401/4404/Origin lạ tới được client; F-18 xoá phiên → 4401, phiên còn hạn → không đóng; F-27 replay theo trang 3, `EventHub` tràn → `gap`, `gap` → gửi lại event từ DB + `job` cuối khi job đã xong, `GET /log` đủ 9 dòng + `Content-Disposition`), `tests/test_netinfo.py` (UM-5: parse `ip -json addr`, chuẩn hoá IPv6/`%scope`, cache, DNS chậm → false trong < 1,5 s, fallback hostname, `is_server` + `local_addresses` qua API).
- Test thêm vào file sẵn có: `test_etc.py` (B-7 tên systemd `\x2d` so/restore được, lý do + khử trùng, member bị từ chối 100 KB với trần 20 KB → lỗi, PAX header 100 KB → lỗi, 8 thư mục với trần 5 → `truncated`, không phải gzip → `ArchiveError`; F-26 thư mục ở đích file thứ 2 → không ghi gì, cha symlink của file thứ 2 → không ghi gì, `os.replace` lỗi ở file 2/3 → marker `restored=[a]`, `failed={b}`, file c không ghi, không sót file tạm, runner ghi kết quả từng phần từ `runner_on_failed`), `test_runner.py` (F-20 cắt 64 KB/trần event/marker quá lớn, F-35 trần 20 000), `test_packages.py` (dump > trần bị cắt + warning), `test_ini_import.py` + `test_api.py` (F-21), `test_api_v2.py` (F-22 fingerprint ổn định, preview lọc → null, exclusion đổi → 409 + preview mới, tập con host với fingerprint mới → 201 và plan có `from`; fingerprint packages không duyệt rollback fs; `run_at` cũng kiểm; `allow_drift` tới extravars), `test_helper.py` (F-22 `load_targets` giữ `from`, drift → `HelperError` liệt kê, không có `from` → không kiểm, `--allow-drift yes`), `test_runner_async.py` (F-23 giữ khoá DB 1 s trong thread khác, vòng lặp vẫn chạy 5 × `sleep(0.02)` < 0,6 s; cache `max_concurrent_jobs`; F-29 job xong giữa hai lần đọc → 409, không kẹt `canceling`), `test_interrupted.py` (F-24 `DBClosed` sau khi đóng, `on_event` sau khi đóng log đúng 1 warning không traceback, `stop()` ≤ trần, cleanup nhận `cancel_callback`; F-25 host unreachable → pending + `summary.cleanup`, lần khởi động sau chỉ chạy host lỗi rồi xong, 3 lượt lỗi → `gave_up`, lần thứ 4 không chạy `cleanup.yml`), `test_api.py` (F-30 5 chuỗi hợp lệ, 7 chuỗi bị từ chối nêu token; F-35 filter 422, host POST/PUT có cờ; F-36 `PLAYBOOKS` = `JOB_KINDS`, `Literal` = tuple), `test_schedules_v26.py` (B-10), `test_fs_snapshot.py` (F-33 `fs_record`/`normalize_fs_snapshot`/preview/log; UM-8 `fs_verified` dry run + thật và dòng log; cosmetic `snapshots_used`, `fs_removed`, dry run thất bại → `changed_pkgs = []`, helper `report --failed yes`).
- Không chạy Ansible, không deploy, không đụng lab (`172.28.83.x`), không push.

### Chưa kiểm được / để reviewer

- **Host Linux thật**: `etc-restore` mới (preflight trên `/etc` thật, `fsync` thư mục, SELinux relabel sau khi dừng giữa chừng); `rollback-plan` kiểm drift với dữ liệu apt/dnf thật (gói install-only như kernel trong `from`, multiarch `:i386`); `rollback.yml` truyền `--allow-drift` qua argv templating trên ansible-core của `.97`; `report --failed yes` của dry run rollback thất bại thật (vd ca thiếu version `excludepkgs=krb5-libs` của TEST-v2.6.0 §3).
- **Trình duyệt + uvicorn thật**: WebSocket accept-rồi-đóng 4401/4404 (trình duyệt thấy mã, UI hiện form đăng nhập), đóng sau 60 s khi logout ở tab khác; `gap` với client chậm thật (20 000 thông điệp tồn); "Download log" tải file (headless không tải được — như UI test); badge "cleanup pending"/"cleanup failed". UI chỉ kiểm bằng `node --check` + test CSP.
- **Sau nginx**: giới hạn in-flight theo IP chỉ đúng khi `--forwarded-allow-ips` đúng (nếu không, mọi người chung IP proxy → 2 lượt đăng nhập cùng lúc cho cả server).
- **systemd**: thời gian dừng với job đang chạy + cleanup đang chạy (`TimeoutStopSec=60`, ngân sách 40 s), log `DBClosed` sau khi đóng.
- **`ip -json addr`** trên `.97` (phiên bản iproute2), host khai bằng tên DNS → `is_server`; độ trễ `GET /hosts` lần đầu khi nhiều tên không phân giải được.
- **Hiệu năng**: đọc archive `/etc` thật (vài MB) ở chế độ stream so với trước; replay WebSocket job dài (50 000 dòng) qua nginx.
- **Đợt 2b phải nối**: gửi `fingerprint`/`fingerprint_fs` trong POST rollback và xử lý 409 có `detail` là object (`{error, preview}` — hiện `api()` của UI đọc `detail` như chuỗi); badge "this server" từ `is_server`; preview cron đỏ khi `valid: false`; hiện `fs_verified` / `snapshots_used` / `fs_removed` / `result.failed` của etc-restore. Các commit `static/app.js` của đợt 2a (4401 → form đăng nhập, badge cleanup, Download log + `gap`, dòng "Ignored … member(s)") là 4 commit nhỏ riêng để dễ gộp.

## 46. Đợt sửa review 29/11 (đợt 2b — UI/UX)

Nhánh `review-1129-2b` (worktree riêng `ansipatch-review-2b`) tạo từ `review-1129` (`137420d`), chạy song song với đợt 2a (`review-1129-2a`, backend). Quyết định: REVIEW-20261129.md §2 (mọi dòng "Đợt 2b"); mô tả lỗi + cột "Better": UI-TEST-20261129.md §5 (hai file nằm trong repo chính, chưa commit). Các hợp đồng của đợt 2a (`is_server`, `local_addresses`, `fingerprint`, `GET /api/jobs/{id}/log`, WebSocket `gap`/4401, `summary.cleanup_failed`, `fs_verified`) được dùng theo kiểu **feature-detect**: thiếu field thì UI chạy như cũ.

### Đã làm

| ID | File | Ghi chú |
|---|---|---|
| B-1 | `style.css` (media 1100 px) | `.sticky-list th { top: 0 }`: ở ≤ 1100 px `.table-wrap` cuộn ngang nên là sticky container của `th`; đo lại: `th.bottom` = `firstRow.top` (Jobs 1024: 204/204, Hosts 1024: 168/168, Hosts 390: 440/440) |
| B-2 | `app.js` (`openRollbackModal.start`, `pageJob.render`) | method fs: body không gửi `restart_services`/`reboot`; confirm chỉ còn "Reboot: always (filesystem revert)" + Serial; Details: Method, "Reboot: always (filesystem revert)", "Rebooted: yes (N hosts)" sau lần chạy thật |
| B-3 | `app/packages.py` (`os_release`, `pending_by_release`), `app/db.py` (`pending_release_rows`), `app/routes/packages.py`, `app.js` (`pendingVersionChips`, tile) | Nhóm bản chờ theo **bản phát hành OS** (`Ubuntu 24.04`, `AlmaLinux 8`, `Debian GNU/Linux 13`; OS không đọc được → `pkg_mgr`): `pending_versions: [{release, pkg_mgr, newest, hosts}]`, nhiều host trước. Cột danh sách + tile "Pending versions" (≤ 3 dòng + "+N other releases") |
| B-4 | `app.js` (`pagePackages.load`) | catch → `info.replaceChildren()` |
| B-5 | `app.js` (`checkpointsPanel`) | "Rollbacks of this job:" chỉ `kind === "rollback"`; dòng riêng "/etc compares & restores:" |
| B-6 | `app.js` (`openRollbackModal`) | Bỏ tiền tố "Filesystem snapshot rollback:" khỏi `fs_warning` của server, giữ tiêu đề đậm, viết hoa chữ đầu |
| B-8 | `app.js` (`installedTab`, `noDataCallout`), `app/db.py` (`hosts_without_inventory` + `last_scan_at`) | "Never scanned – run a scan." khi `last_scan_at` null; câu 2.2 chỉ cho host đã scan trước 2.2; toolbar không lặp câu |
| B-9 | `app.js` (`hostFsPanel`, `fmtBytes`) | lvm-thin: "thin – grows with changes (origin 12 GB)"; `fmtBytes` có GB, bỏ ".0" |
| B-10 (UI) | `app.js` (`openScheduleModal`) | preview hợp lệ nhưng `next_runs` rỗng → class `bad`, "This schedule never runs: no date matches the expression." (422 khi lưu là việc của 2a; lỗi đó hiện ở ô cron) |
| UM-1 | `app.js` (`pagePackages`) | `scopePicked` = URL có `scope` hoặc người dùng đổi select; chưa chọn thì gõ → "all", xoá → "pending". Câu nêu scope; scope ≠ all → link "Search all installed packages" |
| UM-2 | `app.js` (`openRollbackModal`) | dry run mặc định bật; checkbox ở chân modal (`.foot-check`) cạnh nút; nút `primary` "Check N hosts" khi dry run, `danger` "Roll back N hosts" / "Revert N hosts and reboot" khi thật |
| UM-3 | `app.js` (`openRollbackModal`) | `job.rollbacks` lọc `kind === "rollback"`, `status === "success"`, `!dry_run` → callout "Already rolled back by #N (giờ)"; tải `GET /api/jobs/{id}` của các rollback đó để biết host → khối host mờ (`.rb-host.rolled`) + badge "rolled back by #N" + không tick sẵn |
| UM-4 | `app.js` (`rollbackBlock`, `pageJob`, `openRollbackModal(job, onBlocked)`) | Nút Rollback… tắt + tooltip + callout "No host of this job can be rolled back" khi: `!rollback_available` (lý do của server) **hoặc** mọi host chắc chắn không được (không checkpoint / không đổi gói / apt ngoài Ubuntu / pkg_mgr lạ **và** không có snapshot fs dùng được). Preview trả cả hai list rỗng → dialog rút gọn (chỉ lý do từng host) + báo về trang job để tắt nút. Còn host được → "Left out (N): …" lên đầu |
| UM-5 (UI) | `app.js` (`serverBadge`, `serverCallout`, `confirmServerHost`, `hostBadges`, `jobForm`, `rebootHosts`, `openJobModal`, `openRollbackModal`, `openScheduleModal`, `confirmScheduleRun`, `pagePackage`) | Badge đỏ "this server" (host list, trang host, dashboard, picker, chip target, trang gói, confirm). Tick tay → confirm riêng "Include <host>?"; đi qua All hosts/group → callout đỏ (trừ scan). Rollback + trang gói: không tick sẵn. Schedule mới `params: {}` (không target); lưu schedule reboot / patch thật có host server → confirm riêng; Run now ghi "(this server)" + callout |
| UM-6 | `app.js` (`jobForm({fixedTarget, onKind, onTargets})`, `openJobModal({title, fixedTarget, allowKindChange})`) | Hàng "Target" dạng chip + "change…" (mở picker); không truyền `title` → tiêu đề theo loại + target ("Reboot lab-ansible", "Scan 3 hosts", "New job" khi 0 host). "Patch selected packages" / trang gói / Run again: `allowKindChange: false` |
| UM-7 | `app.js` (`pageHost.load`), `style.css` (`.tile.unknown`) | `last_scan_at` null → 3 tile "–" / "unknown – never scanned" (chấm viền đứt, số màu `--text-3`); callout "Never scanned…" + Scan now; callout "Last contact failed" có thêm Scan now |
| UM-8 (UI) | `app.js` (`jobHostColumns`, `fsRollbackCell`, `jobHostRows`, `pageJob`) | Rollback fs: bỏ cột Packages + plan gói, cột "Filesystem snapshot": dry run → badge "verified" + "would merge and reboot" (`fs_verified === false` → "check failed"), thật → "merged" + "host rebooted"; Details không còn "Packages rolled back" |
| UM-9 | `app.js` (`splitPkg`, `pkgName`, `pkgNames`) | Tên gốc + chip `.arch` cho `name.arch` (RPM arch) và `name:arch`; dùng ở tab Pending, plan/changed của job, bảng rollback, lịch sử gói, Details "Packages", confirm patch. `params`/`selected` giữ tên đầy đủ |
| Um-1 | `app.js` (`themeButton`), `style.css` (`.theme-menu`) | Nút "Theme: Dark" mở menu 3 mục (`aria-pressed`), Esc/focusout đóng; ≤ 700 px menu mở xuống |
| Um-3 | `app.js` | Tile "Jobs running" → `#/jobs?status=running` |
| Um-4 | `style.css` (`.tiles` flex) | `flex: 1 1 196px` thay grid auto-fit: hàng cuối giãn ra, không ô trống; ≤ 700 px giữ grid 2 cột, tile lẻ cuối chiếm cả hàng |
| Um-5 | `app.js` (`attentionBadges`) | Dòng chỉ có bản chờ → badge "security" (đỏ) hoặc "updates" |
| Um-6 | `app.js` (`jobForm`) | "No host matches “zzz”." (`role=status`) |
| Um-7 | `style.css` (`.modal` flex, `.modal-body` cuộn) | `max-height: calc(100dvh - 12vh)` (390 px: `- 24px`); đo ở 390×844: chân modal rollback 831 ≤ 844 |
| Um-8 | `app.js` (`pageHosts.syncSelection`) | "3 selected (2 hidden by the filter)" (màu hổ phách) |
| Um-9 | `app.js`, `style.css` (`.sel-bar`, `.chip` nowrap) | Thao tác hàng loạt (Scan / Patch… / Reboot… / Groups…) ở hàng riêng chỉ hiện khi có chọn |
| Um-10 | `app.js` (`openGroupsModal`, `openGroupEditModal`) | Enter tạo / lưu; rỗng → "Enter a group name."; toast khi tạo |
| Um-11 | `app.js` (`FIELD_LABELS`, `FIELD_EMPTY`, `friendlyError`, `errorInfo`, `formError`, `invalid`, listener `input`/`change` toàn cục) | Theo `type` của pydantic: "SSH port must be a number from 1 to 65535.", "Enter a name.", "New password: at least 8 characters.", "<Label> must be at most N."…; `ApiError.fields` → `aria-invalid="true"` (viền đỏ) + focus ô đầu; sửa ô là bỏ dấu. Áp cho host, group, schedule, mật khẩu, settings, rollback. Form host kiểm tên/địa chỉ/cổng trước khi gửi |
| Um-13 | `app.js` (`foldCheckpoints`, `historyTable`, `pagePackage.setTab`) | "checkpoint of patch #55"; checkpoint liên tiếp cùng host+gói+version gộp vào dòng mới nhất + chip "+N earlier checkpoints" (tooltip id job); `?tab=history` (và `?tab=installed` của trang host) ghi vào URL |
| Um-14 | `app.js` (`noDataCallout`, câu kết quả) | Tách "never scanned" / "last scanned before 2.2"; "across 6 hosts with an inventory (3 without data)" |
| Um-15 | `app.js` (`lastPackagesHash`, `pagePackage`) | "back to search" về query cuối; gói không host nào có → callout "No host has a package called …" thay dải tile 0 |
| Um-16 | `app/routes/jobs.py`, `app/db.py` (`count_jobs_filtered`, `_jobs_filter`), `app.js` (`pageJobs`, `totalHeader`, `makePager.restore`) | Header `X-Total-Count`; URL `#/jobs?q=&kind=&status=&host=&offset=&limit=` (`history.replaceState`), lọc theo host, "Clear filters", "No job matches the filters." |
| Um-17 | `app.js` (`cancelJob`, `confirmDialog(…, cancelLabel)`) | "Keep running" / "Keep it queued" |
| Um-18 | `app.js` (`targetsText`, `jobHostColumns`) | Targets: ≤ 3 host → tên; group/all → "group lab (5 hosts)"; cột theo loại (reboot: Host/Status/Reboot/Recap/Error; etc-diff/restore: Files) |
| Um-19 | `app.js` (`problemSummary`) | Callout: "1 host unreachable: uxtest-fake (…)" / "N hosts failed: …" (≤ 5 tên), rồi `summary.error` chữ nhỏ |
| Um-20 | `app.js` (`checkpointsPanel`, khối host của rollback) | Host dnf: "n/a (dnf)"; rollback dialog hiện giờ checkpoint thay snapshot ID |
| Um-21 | `app.js` (`pageJob`, `compareEtc`) | etc-diff đã xong: nút "Compare again" (cùng checkpoint) |
| Um-22 | `app.js` (`openRollbackModal`), `style.css` (`.fs-mode .snap-col`) | Option fs `disabled` + "(no snapshot available)"; cột Snapshot/Source ẩn ở chế độ fs |
| Um-23 | `app.js` | Confirm schedule rollback dry run: "would be checked … Nothing changes."; Run now tắt (+ tooltip job) ở schedule một lần đã chạy |
| Um-24 | `app.js` (`etcDiffView`) | `title` trên ô checkbox: "Added since the checkpoint - a restore never deletes files" / "Unchanged…" / "Not restorable…" |
| Um-25 | `app.js` (`jobForm` rebootNote, `openScheduleModal` patchNote, `targetsCell`, delete) | 1 callout/loại; nhóm thiếu chỉ còn badge; tooltip tên host + "(N hosts)" khi qua group/all; toast xoá; `plural()` |
| Um-26 | `app.js` (`pageSettings`, `route()` guard, `ctx.guard`) | Form `novalidate`, kiểm số nguyên + min/max kèm tên field; "Unsaved changes"; rời trang → "Leave without saving?" (Stay/Leave); đóng tab → `beforeunload` |
| Um-27 | `app.js` (`settingsField`), `style.css` | Tiêu đề mục thật (`.section-title` 15 px, viền trên), ô số 150 px xếp `.field-row.compact`, hint 1 dòng (kèm khoảng cho phép), giải thích dài sau nút "?" (`aria-expanded`/`aria-controls`) |
| Um-28 | `app.js` (`openRollbackModal`) | Cảnh báo gói trong `<details>` "A package rollback is not a time machine - what it does not undo (N)"; mở ở lần đầu, sau đó gập (`localStorage["ansipatch-rb-warnings-seen"]`, chỉ là tiện ích) |
| Um-29 | `style.css` | `--text-3` dark `#6d7989` → `#8592a3`, light `#7b8695` → `#636e7f`; console `--con-skip` `#5d6878` → `#7f8a9a`, `--con-dim` `#536071` → `#717d8e` (số đo ở Kiểm thử) |
| 2a (UI) | `app.js` | `pv.fingerprint` gửi kèm POST rollback, 409 → "Reload the plan"; WS `{"type":"gap"}` → xoá console + nối lại (replay), close 4401 → form đăng nhập, 4404 → "job not found"; Download log → `GET /api/jobs/{id}/log` (lỗi/không có → dòng console như cũ); `summary.cleanup_failed` → badge "cleanup pending" + callout; System panel "Server addresses" từ `local_addresses`; `rejected` của etc-diff nhận cả chuỗi lẫn `{name, reason}`, bỏ trùng |

Thành phần / token mới (để đợt tài liệu đưa vào UI-GUIDE, **không** sửa UI-DESIGN-2.4.md):

| Thành phần | Quy ước |
|---|---|
| Token | `--text-3` (giá trị mới ở trên), `--con-skip`, `--con-dim`; không thêm token màu |
| `.pkg-name` + `.arch` | Tên gốc + chip arch 10.5 px viền `--line`, `translate="no"` |
| `.theme-wrap` / `.theme-menu` / `.theme-item` | Menu theme nổi trên sidebar (`.sidebar { z-index: 6 }`, trên toolbar dính z 4) |
| `.target-fixed` / `.target-chip` | Target cố định của dialog job + link "change…" |
| `.pick-empty` | Dòng "No host matches …" trong `.pick-list` |
| Badge "this server" | `.badge.red` + `serverBadge()`; callout `serverCallout()` (`.callout.err`) |
| `.tile.unknown`, `.tile-versions .rel`, `.chip .rel` | Tile không có dữ liệu; nhãn bản phát hành OS cạnh version |
| `.sel-bar`, `.warn-text` | Hàng thao tác hàng loạt của Hosts (nền `--raised`, full width trong toolbar) |
| `.modal-foot .foot-check` | Checkbox nằm trái chân modal (dry run của rollback) |
| `[aria-invalid="true"]` | Viền + quầng đỏ cho ô lỗi (input/select/textarea) |
| `.rb-host.rolled`, `.fs-mode .snap-col`, `details.rb-warn-box`, `.rb-refused` | Rollback dialog |
| `.field-label`, `.help-btn`, `.hint.more`, `.field-row.compact`, `input.num`, `.save-state` | Settings |
| `html { scroll-padding-top: 72px }` | Focus bằng phím không nằm dưới toolbar dính |
| Hành vi chung | `openModal()` trả `titleEl`; `confirmDialog(…, cancelLabel)`; `api(…, {withHeaders})`; `formError()`/`invalid()`; `makePager.restore()`; `ctx.guard` (route hỏi trước khi rời trang) |

### Sai khác

| ID | Quyết định / báo cáo | Đã làm | Lý do |
|---|---|---|---|
| B-3 | "nhóm theo họ pkg_mgr/OS" | Nhóm theo **bản phát hành OS** (tên + major; Ubuntu thêm minor) chứ không theo họ `apt`/`dnf`; `max_new_version` vẫn trả (UI không dùng) | AlmaLinux 8 và 9 cùng dnf nhưng version không so được (`el8_10` vs `el9`); bỏ field là đổi API khi đợt tài liệu chưa viết API.md |
| UM-3 | Callout + làm mờ host | Thêm: host đã rollback **không tick sẵn**; dialog gọi thêm `GET /api/jobs/{id}` cho mỗi rollback thật thành công của job (thường 1) | `job.rollbacks` không có danh sách host; bỏ tick để "Check" mặc định không lặp lại việc đã làm |
| UM-4 | Tắt nút khi **cả hai** danh sách eligible rỗng (từ preview) | Trang job tự quyết bằng quy tắc "chắc chắn" trên dữ liệu đã có (checkpoints + kết quả host); preview chỉ tinh chỉnh sau khi mở dialog lần đầu | Gọi preview ở mỗi lần mở trang job sẽ hỏi Launchpad (đo trên máy dev: 15 s khi không có mạng). Trường hợp chỉ preview biết (vd. mọi gói bị exclusion) vẫn mở dialog rút gọn rồi mới tắt nút. Muốn tắt chính xác từ đầu cần server trả tóm tắt eligibility rẻ (không Launchpad) → đề xuất cho đợt 2a/backlog |
| UM-5 | "phải tick riêng" ở mọi picker | Áp cho picker của dialog job, dialog rollback, bảng host trang gói (không tick sẵn + confirm). Chọn trên trang **Hosts** và "select all" của trang gói **không** hỏi: host server vẫn đi tiếp tới dialog/confirm có badge + callout đỏ | Ô chọn ở Hosts dùng cho cả scan/groups (vô hại); hỏi ở bước chọn sẽ hỏi hai lần |
| UM-5 | "every host picker" | Badge ở trang gói lấy `is_server` từ thêm một lần `GET /api/hosts` | `GET /api/packages/{name}` không trả `is_server` |
| UM-6 | Chip "Target: X – change…" | Áp cả cho "Patch selected" (nhiều host, ≤ 8 chip + "+N more"); dialog không truyền `title` thì tiêu đề **luôn** theo loại + target, kể cả "New job" khi đã chọn host | Cùng một rủi ro (tick thêm host / đổi loại) |
| UM-9 | "send base names (or name.arch only when needed)" | Params **không đổi** (vẫn `rsync.x86_64` khi chọn từ tab Pending) | Brief của đợt: "params are untouched"; đổi tên gửi đi là thay đổi hành vi dnf (multi-arch) cần test lab |
| Um-1 | "small menu" | Menu nút bấm (`aria-pressed`), không dùng `role=menu` + phím mũi tên | Ít mã, Tab/Esc đủ; 3 mục |
| Um-11 | "put 22 in the input as the default" | Ô cổng vốn đã có 22; để trống giờ báo lỗi thay vì âm thầm thành 22 | Câu "empty port silently became 22" là lỗi thật |
| Um-13 | "collapse checkpoint rows" | Chỉ gộp checkpoint **liên tiếp** của cùng host + gói + version | Version đổi qua lại (A → B → A) vẫn hiện đủ |
| Um-16 | Lọc trong URL | Thêm bộ lọc **host** (select) và `offset`/`limit`; URL ghi bằng `history.replaceState` (không tạo mục history mới mỗi lần gõ) | Back từ trang job về đúng danh sách đã lọc |
| Um-26 | Cảnh báo khi rời trang | Router guard chung (`ctx.guard`), hiện chỉ Settings dùng | Dialog khác (host, schedule) đóng bằng Esc vẫn mất dữ liệu như trước (Um-2 backlog) |
| Um-27 | "move long explanations behind a ?" | Đổi nhãn "Snapshot probing" → "Earlier snapshots to try" | Nhãn cũ không nói ô số nghĩa là gì |
| Um-29 | Gợi ý `#677283` (light) | `#636e7f` | `#677283` chỉ đạt 4.38:1 trên nền trang `#f1f3f6` |
| Test | — | `tests/test_snapshot_probe.py::test_probe_max_setting_validation` grep chuỗi `h("input"…)` của ô Settings → đổi sang `num("snapshot_probe_max", 0, 6)` | Mã Settings dùng helper mới; test vẫn kiểm khoảng 0–6 |
| Commit | Commit nhỏ theo nhóm | Các thay đổi của một file `app.js` gom theo màn hình (job dialog, hosts, packages, job page + rollback, schedules, settings); commit test riêng sau Settings | Không dùng `git add -p` (không tương tác) và không rebase |

### Kiểm thử

- `.venv\Scripts\python.exe -m pytest -p no:cacheprovider` (cwd worktree 2b): **467 passed, 1 skipped** (trước đợt: 456 passed, 1 skipped). Mới: `tests/test_packages.py` — `test_os_release` (8 tham số), `test_pending_by_release_never_compares_across_distributions`, `test_api_pending_versions_per_release` (API list + detail, `hosts_no_data.last_scan_at`); `tests/test_api_v2.py::test_jobs_list_total_count_header` (tổng theo kind/q/#id/status/host_id, trang 2, 0). Sửa: `test_package_detail` (summary có `pending_versions`), `test_probe_max_setting_validation`.
- `node --check static/app.js`: OK. `tests/test_security.py` (CSP sạch, hook reviewer) xanh.
- **Tương phản** (script node ngoài repo, công thức WCAG 2.x: độ chói tương đối sRGB, tỉ số (L1 + 0.05) / (L2 + 0.05)):

| Màu | Nền | Cũ | Mới |
|---|---|---|---|
| `--text-3` dark | panel `#141a22` / bg `#0e1319` / raised `#19212b` / hover `#1d2631` | 3.95 / 4.22 / 3.67 / 3.45 | **5.53 / 5.90 / 5.13 / 4.83** |
| `--text-3` light | panel `#ffffff` / bg `#f1f3f6` / raised `#f6f8fa` / hover `#edf1f5` | 3.69 / 3.32 / 3.47 / 3.25 | **5.16 / 4.64 / 4.85 / 4.55** |
| `--con-skip` | console `#0a0e13` | 3.43 | **5.53** |
| `--con-dim` (giờ, "Waiting for output…") | console `#0a0e13` | 3.02 | **4.63** |

- **Kiểm bằng trình duyệt** (Edge 158 headless riêng, CDP cổng 9247, profile riêng, `--no-proxy-server`; đóng bằng CDP `Browser.close`): uvicorn `127.0.0.1:8829`, `ANSIPATCH_DATA_DIR` tạm trong scratchpad, DB seed bằng script (9 host: Ubuntu 24.04 ×3, AlmaLinux 8/9, Debian 13, Rocky 9, host chưa scan + unreachable, host mới; job scan lỗi unreachable, patch thật 3 host có checkpoint + snapshot lvm-thin, rollback dnf thật, rollback fs dry run, patch chỉ Debian, reboot, 4 scan; 3 schedule gồm nhóm thiếu và one-off đã chạy). Một middleware **chỉ trong launcher test** giả các field của đợt 2a (`is_server` cho `lab-ansible`, `local_addresses`, đường dẫn System) để xem nhánh feature-detect. Lookup Launchpad tắt (preview mất 15 s khi không có mạng).
- Kết quả đo: B-1 như bảng "Đã làm"; `scrollWidth` = 390 ở Hosts, Dashboard, Packages, Jobs, Schedules, Settings, job #2, host, dialog rollback; tile Dashboard 9 ô = 5 + 4, không ô trống; UM-1 "bash" → scope `all`, "1 package installed or pending matches “bash” …"; B-4 dòng info rỗng khi 422; UM-4 job Debian: nút tắt, tooltip + callout lý do, dialog rút gọn gọi `onBlocked`; UM-2 nút "Check 1 host" `btn primary`, bỏ dry run → "Revert 1 host and reboot" `btn danger`; B-2 confirm fs chỉ có "Reboot: always (filesystem revert)" + Serial; UM-5 tick `lab-ansible` → "Include lab-ansible?", Cancel → không tick; UM-6 "Patch lab-ansible" → đổi Reboot → "Reboot lab-ansible" → tick thêm → "Reboot 2 hosts"; Um-26 stale 0 → "Host is stale after (days) must be a whole number from 1 to 365.", rời trang → hỏi, Stay giữ giá trị, Leave → giá trị cũ 7; Um-23 Run now của one-off đã chạy `disabled`; B-10 `0 6 31 2 *` → `hint bad` "This schedule never runs…".
- **Lỗi JS / console**: 0 exception, 0 `console.error`/`warn` qua 6 kịch bản; request lỗi chỉ là 401 `/api/me` lần đầu và 422 của query `a b` cố ý.
- Ảnh (`docs/screenshots/ui-2.7/`, 12 file):

| File | Nội dung |
|---|---|
| `01-dashboard-dark-1440.png` | Dải tile không ô trống (Um-4), badge "this server"/"security" ở cột Status (UM-5, Um-5) |
| `02-dashboard-light-1440.png` | Như trên, theme light, nút "Theme: Light" (Um-1) |
| `03-jobs-filter-dark-1024.png` | Jobs lọc `?kind=scan`, "Clear filters", header không đè dòng (B-1, Um-16) |
| `04-hosts-selection-dark-390.png` | Hosts 390 px: hàng thao tác hàng loạt, header đúng chỗ (B-1, Um-9) |
| `05-host-never-scanned-dark-1440.png` | Host chưa scan + unreachable: tile "–", Scan now, "Never scanned" (UM-7, B-8) |
| `06-patch-fixed-target-server-dark-1440.png` | Dialog "Patch lab-ansible": chip target + change…, callout server (UM-6, UM-5) |
| `07-packages-pending-versions-light-1440.png` | "Pending versions" theo OS, câu nêu scope, host không dữ liệu tách 2 loại (B-3, UM-1, Um-14) |
| `08-rollback-dialog-dark-1440.png` | Left out, Already rolled back, cảnh báo gập, host mờ, dry run cạnh nút (UM-2, UM-3, UM-4, Um-28) |
| `09-rollback-dialog-dark-390.png` | Dialog rollback 390 px: thân cuộn, chân luôn thấy (Um-7) |
| `10-job-failed-scan-light-1024.png` | Tóm tắt host unreachable, Targets tên host, cột theo loại (Um-19, Um-18) |
| `11-schedules-light-1440.png` | Badge nhóm thiếu duy nhất, "(9 hosts)", Run now tắt ở one-off đã chạy (Um-25, Um-23) |
| `12-settings-invalid-dark-1440.png` | Settings: tiêu đề mục, ô số ngắn, nút "?", ô lỗi viền đỏ, Server addresses (Um-26, Um-27) |

- Skill `web-design-guidelines` (bản ghim trong `.claude/skills`) rà `static/`: đã sửa `autocomplete=off` ô số Settings, `translate=no` tên gói, `aria-live` số host đã chọn, nút "?" 20 px, `scroll-padding-top` cho focus dưới toolbar dính; mục "warn before navigation with unsaved changes" của audit 2.4 nay đã làm (Um-26). Để lại như 2.4 (có lý do ở UI-DESIGN-2.4 §9): sentence case, ngày `YYYY-MM-DD HH:MM` thay `Intl`, không ảo hoá bảng (đã phân trang).
- Không chạy Ansible, không deploy, không đụng `172.28.83.x`.

### Chưa kiểm được

- **Hợp đồng đợt 2a chưa có thật** trên nhánh này: `is_server` / `local_addresses` chỉ thấy qua middleware giả của launcher test; `fingerprint` + 409 "Reload the plan", `GET /api/jobs/{id}/log`, WebSocket `{"type":"gap"}` và close 4401/4404 sau `accept()`, `summary.cleanup_failed`, `fs_verified`, `rejected` dạng object — mới kiểm bằng đọc mã + `node --check`. Cần chạy lại kịch bản sau khi merge 2a + 2b.
- **Download log** tạo file: headless không kiểm được tải về (như báo cáo UI-TEST); Fable kiểm tay.
- Rollback fs **thật** (cột "merged – host rebooted", "Rebooted: yes") chỉ thấy với dữ liệu seed, chưa với job thật trên lab-ubuntu-lvm.
- Hộp **Cancel job** ("Keep running" / "Keep it queued") chưa mở được: DB seed không có job queued/running (runner local sẽ chạy ansible-playbook thật).
- Theme **System** với `prefers-color-scheme` giả lập và menu theme ở ≤ 700 px (mở xuống) chưa chụp.
- Trình đọc màn hình thật (NVDA) cho menu theme, `aria-invalid`, nút "?" chưa thử; chỉ kiểm thuộc tính DOM.
- Firefox / Safari chưa thử (`100dvh`, `:has()`, `color-mix()` đã có từ 2.4).
- Trường hợp UM-4 mà chỉ preview biết (mọi gói bị exclusion, mọi host "nothing to roll back") chưa có dữ liệu seed: nút chỉ tắt sau lần mở dialog đầu tiên.

## 47. Gộp đợt 2a + 2b

Trong worktree `ansipatch-review-1129` (nhánh `review-1129`, từ `137420d`): `git merge --no-ff review-1129-2a` (`e7e4eb9`, không xung đột) rồi `git merge --no-ff review-1129-2b` (`0ec9618`, 6 file xung đột), sau đó 2 commit nối UI với hợp đồng 2a (`bd5ccb3`, `3ead776`) và commit tài liệu + ảnh này. Không rebase, không stash, không push, không deploy, không đụng `v2.6`/`main`/`172.28.83.x`. Mọi file giữ LF (đếm ký tự CR trên mọi file văn bản đã đổi = 0; `git diff --stat` của merge 2b: 23 file, 1 476 dòng thêm, không có diff toàn-file do khoảng trắng).

### Xung đột và cách gộp

| File | Xung đột | Cách gộp |
|---|---|---|
| `app/routes/jobs.py` | import (`StreamingResponse` của 2a / `Response` của 2b); `list_jobs` (2a: `kind: JobKind`, `status: JobStatus`; 2b: `response: Response` + header `X-Total-Count` qua `count_jobs_filtered`, `kind`/`status` là `str` với `kind or None`) | Giữ cả hai: import cả `Response` lẫn `StreamingResponse`; `list_jobs` nhận `Literal` của 2a (giá trị lạ vẫn 422) **và** đặt `X-Total-Count`; bỏ `kind or None` (UI chỉ gửi `kind`/`status` khi có giá trị, `JobKind` không nhận chuỗi rỗng). `app/db.py` tự gộp được (`_jobs_filter`/`count_jobs_filtered` của 2b, `job_statuses`/hằng số của 2a ở chỗ khác) |
| `static/app.js` | 6 khối: `cleanupBadge` (2a) cạnh `jobHostColumns`/`fsRollbackCell` (2b); dòng `rejected` của etc-diff; `downloadLog`; badge cleanup ở tiêu đề trang job; xử lý `gap`; `ws.onclose` | Giữ cấu trúc 2b, đặt ý của 2a vào: giữ cả `cleanupBadge` và `jobHostColumns`; `rejected` theo 2b (nhận chuỗi lẫn object, bỏ trùng, không còn chữ "outside etc/"); `downloadLog` theo 2b (`GET /api/jobs/{id}/log`, server cũ → dòng console, 401 → form đăng nhập); tiêu đề dùng `cleanupBadge(job)` của 2a (đọc `summary.cleanup` thật, 2b đọc `summary.cleanup_failed` không tồn tại); `gap` theo 2a (`scheduleRefresh()` — server đã gửi lại event bị lỡ, xoá console + nối lại như 2b là thừa), bỏ biến `gap` của 2b; `onclose` theo 2b (4401 → form đăng nhập, 4404 → "job not found") |
| `CHANGELOG.md` | khối `#### Đợt 2a` trong `### Changed` vs khối `### Đợt 2b` (có `#### API/Fixed/Changed` riêng) | Một cấp heading cho cả hai đợt: `#### Đợt 2b (UI/UX, review 29/11)` trong `### Fixed` (mục Fixed của 2b) và trong `### Changed` (mục API + Changed của 2b), sau khối `#### Đợt 2a`; câu dẫn của 2b lên đoạn mở đầu `[2.7.0]` cạnh câu của 2a |
| `docs/WORKLOG.md` | §45 (2a) và §46 (2b) cùng chèn sau §44 | Giữ nguyên văn cả hai: §45 rồi §46, thêm §47 |
| `tests/test_api_v2.py`, `tests/test_packages.py` | test mới của hai đợt cùng chèn ở cuối file | Giữ cả hai (test 2a rồi test 2b) |

### Nối UI (2b) với hợp đồng backend (2a)

Danh sách "Đợt 2b phải nối" của §45 so với mã sau khi gộp; mọi endpoint `app.js` gọi (38 cặp method + path) đối chiếu với `docs/API.md` §2.

| Hợp đồng 2a | Trước khi nối (mã 2b) | Sau khi nối (`bd5ccb3`) |
|---|---|---|
| `fingerprint` / `fingerprint_fs` (F-22) | Luôn gửi `pv.fingerprint`, kể cả method `fs` → mọi rollback fs có fingerprint bị 409 | `fingerprint_fs` khi method `fs`, `fingerprint` khi `packages`; không có (server cũ) → không gửi |
| 409 `detail = {error, preview}` | `errorInfo()` trả chuỗi rỗng cho object → thông điệp "Conflict"; link "Reload the plan" đóng dialog và gọi lại preview (mất lựa chọn, gọi Launchpad lần nữa) | `ApiError.detail` giữ `detail` gốc; `errorInfo()` lấy `error`/`message`/`msg` của object (không bao giờ "[object Object]"). 409 có `preview` → dialog vẽ lại **từ preview server vừa trả** (không gọi lại preview), giữ method / dry run / restart / reboot / serial / tên / giờ chạy / host đã tick (host không còn hợp lệ thì không tick), callout đỏ "The rollback plan changed since you opened this dialog. Nothing was started…", người dùng bấm lại. 409 khác (chuỗi) vẫn hiện lỗi + "Reload the plan". Preview mới không còn host nào → hộp lý do rút gọn có câu "The plan changed…" |
| `is_server`, `local_addresses` (UM-5) | Đã đọc đúng field (2b feature-detect) | Giữ; kiểm với backend thật (dưới) |
| Cron `valid: false` (B-10) | Đỏ khi `!r.valid` (thông điệp server nguyên văn chữ thường) hoặc `next_runs` rỗng | Đỏ như cũ; thông điệp server viết hoa chữ đầu + dấu chấm ("This schedule never runs (no run time in the next 5 years).") |
| `result.fs_verified` (UM-8) | Đoán `r.fs_snapshot`, `r.fs_verified === false`, `r.fs_merged` — `fs_verified` thật là object nên dry run lỗi vẫn hiện "verified" | `fsVerified(jh)` đọc `{snapshot, would_merge, merged, rebooted}` (kết quả trước 2.7: `fs_merged`/`rebooted`). Ô "Filesystem snapshot": dry run "verified" + `vg0/ansipatch-N - would merge and reboot` hoặc "check failed" (`would_merge` false); thật "merged" + "Rebooted: yes/no" hoặc "not merged"; host failed/canceled "merged, then failed" + Rebooted hoặc "not merged". Details "Rebooted" đếm theo `rebooted` (trước: `rebooted || fs_merged`) |
| `result.snapshots_used` | Không hiện | Chip `snapshot <ts>` cạnh từng gói trên dòng kế hoạch đã duyệt (dòng gói đã đổi khi không có kế hoạch); xanh + tooltip "The plan said snapshot X; the host found this version in snapshot Y (snapshot probing)" khi khác snapshot của kế hoạch |
| `result.fs_removed` (scan) | Không hiện | Dòng mở rộng của host: "Filesystem snapshot of job #N removed by this scan (filesystem snapshot clean-up)." (link job) |
| `result.failed` (etc-restore, F-26) | Không hiện; danh sách "restored" rơi về `params.files` khi không có kết quả | Cột Files "1 file restored" + badge đỏ "1 failed"; panel "Restored /etc files": callout đỏ "Restore stopped on <host>: …" liệt kê file lỗi + lý do và file sau đó chưa ghi ("(not written)"); cảnh báo restart chỉ khi có file đã ghi |
| `rejected` dạng `"tên (lý do)"` (B-7) | 2b nhận chuỗi lẫn object | Giữ, kiểm với chuỗi thật |
| `summary.cleanup` (F-25) | 2b đọc `summary.cleanup_failed` (mảng) — field không tồn tại | Badge của 2a + callout: pending → vàng "Cleanup failed on these hosts … (attempt N of 3 done)" + host – lý do; `gave_up` → đỏ "Cleanup gave up after N attempts: remove /var/lib/ansipatch/jobs/<id> by hand…" |
| `POST /api/schedules/{id}/run` → 201 | `api()` coi mọi 2xx là thành công | Không phải đổi (kiểm bằng đọc mã) |
| `GET /api/jobs` `kind`/`status` 422 | UI chỉ gửi giá trị từ danh sách cố định trùng `db.JOB_KINDS`/`JOB_STATUSES` | Không phải đổi |
| WebSocket `gap`, 4401/4404, `GET /log` | — | Xem bảng xung đột |

`docs/API.md` thêm phần API của 2b (header `X-Total-Count`, `pending_versions`, `hosts_no_data.last_scan_at`); CHANGELOG `[2.7.0]` (khối Đợt 2b) sửa các câu nói `summary.cleanup_failed`/"Reload the plan" cho đúng hành vi đã nối.

### Kiểm thử

- `..\ansipatch\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider` (cwd = worktree): **549 passed, 1 skipped** (2a: 538 + 2b: 11 test mới; skip như cũ `test_open_db_enforces_modes_on_posix`). `tests/test_security.py` (CSP, hook reviewer): 20 passed. `node --check static/app.js`: OK. Lần chạy đầu sau khi gộp lỗi thu thập ở 2 file test (dấu phân cách `\n` bị chèn nguyên chữ khi gộp bằng script) — sửa tay rồi xanh.
- **Trình duyệt, backend thật** (không middleware giả): uvicorn `127.0.0.1:8839` chạy app của worktree, data dir tạm trong scratchpad, seed của đợt 2b + thêm kết quả dạng 2a: rollback fs dry run có `fs_verified`, rollback fs thật (merged + rebooted), rollback apt dry run có `snapshots_used` khác snapshot kế hoạch, scan có `fs_removed`, etc-restore dừng giữa chừng (`restored` 1, `failed` 1, 1 file chưa ghi), etc-diff có `rejected` dạng chuỗi, `summary.cleanup` pending (job 1) và `gave_up` (job 5), 9 dòng console. `cleanup_pending` của mọi job = 0 lúc khởi động (để server không chạy `cleanup.yml` — `ansible-playbook` có trong venv), job 1 được bật lại sau khi server lên. PATH của launcher có một shim `ip` in `ip -json addr` cố định (`127.0.0.1`, `::1`, `192.0.2.97`) để `app/netinfo.py` đi đúng nhánh Linux và không có địa chỉ thật của máy vào ảnh. Edge 158 headless riêng, CDP cổng 9257, `--no-proxy-server`, đóng bằng CDP `Browser.close`.
- Kết quả: `is_server` thật → badge "this server" đúng một host (`lab-ansible`, địa chỉ 192.0.2.97) ở dashboard, Hosts, trang host, picker schedule, callout dialog Patch; System "Server addresses: 127.0.0.1, ::1, 192.0.2.97". Jobs `?kind=rollback` "1–4 of 4", `?status=failed&kind=etc-restore` 1 dòng; `GET /api/jobs?kind=bogus` → 422. Job 1: badge "cleanup pending", callout host + lý do + "attempt 1 of 3 done", console replay 6 dòng, `GET /api/jobs/1/log` 200 `attachment; filename="ansipatch-job-1.log"` 6 dòng. Job 5: badge "cleanup failed" + callout gave up. Job 4: "verified vg0/ansipatch-2 - would merge and reboot". Job 11: "merged vg0/ansipatch-2 - Rebooted: yes", Details "Rebooted: yes (1 host)". Job 12: chip "snapshot 20261117T120000Z" xanh + tooltip probing (1 chip, trên dòng kế hoạch). Job 13: dòng "Filesystem snapshot of job #2 removed by this scan". Job 14: "1 file restored" + "1 failed", callout file lỗi + "(not written)". Job 15: "Ignored 2 archive members that cannot be compared: etc/sys\x2dx.conf (duplicate member), var/lib/x (outside etc/)".
- **Dialog rollback** (job 2): mở; đổi method fs ↔ packages (nút "Check N hosts"); tick riêng `lab-alma9`; đổi `rollback_exclude` qua API (thêm `rsync*`) rồi bấm "Check 1 host" (dry run) → 409 thật → dialog vẽ lại từ preview mới: callout đỏ, dòng exclusions có `rsync*`, `lab-alma9` "1 downgrade, 1 excluded", vẫn tick `lab-alma9`, dry run vẫn bật. Lần bấm thứ hai: body bắt được trong trình duyệt (`fetch` bọc **chỉ** cho POST này, trả 418 để không tạo job vì `ansible-playbook` có trong venv) có `fingerprint` = fingerprint của preview server lúc đó (true), lỗi stub hiện dưới form. Exclusions trả lại như cũ; job mới nhất vẫn #15 (không job nào được tạo). POST với fingerprint sai → 409.
- **Cron**: `0 6 31 2 *` → `hint bad` "This schedule never runs (no run time in the next 5 years)."; `61 * * * *` → `hint bad` "Invalid cron expression: …"; `0 3 * * 1` → 3 lần chạy kế.
- `scrollWidth` = 390 ở Hosts, Dashboard, Packages, Jobs, Schedules, Settings, job 1/2/11/12/14/15, trang host, dialog rollback (dark) và job 11/14/1 (light); chân dialog rollback 831 ≤ 844 ở 390 × 844.
- Lỗi JS: 0 exception, 0 `console.error`/`warn`; request lỗi chỉ là 401 `/api/me` lần đầu, 422 `kind=bogus` cố ý, 409 rollback cố ý.
- Ảnh `docs/screenshots/ui-2.7/` (12 file, cùng tên với §46) chụp lại trên bản gộp: 08 nay là dialog rollback **sau 409** (callout + kế hoạch mới), 09 là dialog 390 px ở method fs, 10 là job scan lỗi có callout cleanup + console, 11 là dialog schedule mới với cron không bao giờ chạy (đỏ), 12 Settings có "Server addresses" thật. Trước khi chụp 12, hai giá trị đường dẫn của panel System (`data_dir`, `ansible_playbook` — đường dẫn máy dev) được thay trong DOM bằng `/var/lib/ansipatch` và `/opt/ansipatch/.venv/bin/ansible-playbook` (quy định leak: không đường dẫn máy cục bộ trong repo); UI không dùng hai giá trị này. Ảnh 07 không đổi byte.

### Chưa kiểm được

- **Host Linux thật / lab**: mọi mục "Chưa kiểm được" của §45 và §46 vẫn còn (etc-restore thật, drift, `--allow-drift`, `ip -json addr` trên `.97`, nginx, systemd stop, rollback fs thật trên lab-ubuntu-lvm, Download log tải file thật, hộp Cancel job, theme System, NVDA, Firefox/Safari).
- **Luồng 409 thật với người dùng**: mới kiểm bằng đổi exclusions qua API trong lúc dialog mở; chưa kiểm trường hợp preview đổi vì một job patch/rollback khác chạy xong giữa chừng, và chưa xác nhận lần hai **thật** (đã chặn ở trình duyệt để không chạy `ansible-playbook` trên máy dev).
- **`gap` với client chậm thật** và đóng 4401 sau 60 s: chỉ có test backend của 2a; trình duyệt chưa nhận `gap` thật.
- Ô `fs_verified` "merged, then failed" / "check failed" chưa có dữ liệu seed (chỉ đọc mã).

## 48. Đợt 3 (sau kiểm lab)

Nhánh `review-1129-3` (worktree riêng `ansipatch-review-3`) tạo từ `review-1129` (`ff4e27c`). Nguồn: báo cáo kiểm UI trên instance tạm của lab `docs/UI-VERIFY-20261129-v2.7.0.md` (worktree `review-1129`) — F-1, F-2, N-1, N-2. Không chạy gì trên lab; mọi kiểm bằng uvicorn + Edge headless trên máy dev.

### Đã làm

| ID | File | Ghi chú |
|---|---|---|
| F-1 | `static/app.js` (`fitTables`), `static/style.css` (`.table-wrap.x-scroll`, `.sticky-list .table-wrap.x-scroll th`) | Một `ResizeObserver` theo dõi mọi `.table-wrap` và `table` con (MutationObserver trên `body` đưa wrapper mới vào, gỡ wrapper bị xoá). Bảng rộng hơn wrapper (`table.offsetWidth > wrap.clientWidth + 1`) → class `x-scroll` → `overflow-x: auto`, header `top: 0` (đứng yên, không đè dòng như B-1). Bảng vừa → `overflow-x: visible` như cũ, header dính dưới toolbar. Trình duyệt không có ResizeObserver: như 2.7 cũ |
| F-1 (Hosts) | `static/app.js` (`pageHosts.renderRows`), `static/style.css` (media 1499 / 1439 px) | Bảng `hosts-table`: ≤ 1499 px padding ngang 7 px (trừ ô checkbox); < 1440 px cột Connection ẩn (`.col-conn`), `user@address[:port]` hiện dưới tên host (`.conn-sub`, mono). Ô tìm kiếm vẫn khớp địa chỉ |
| F-2 | `app/runner.py` (`loop_failure_message`, `_cleanup.on_event`) | Task dọn helper là vòng lặp: `msg` ngoài cùng là "All items completed"; lấy `failure_message` của item đầu tiên có `failed`/`unreachable`, không có thì như cũ. Chỉ dùng cho cleanup (các chỗ khác giữ `failure_message`) |
| N-1 | `static/app.js` (`cleanupBadge`, callout trong `pageJob`) | Còn lượt thử + có host lỗi → badge cam "cleanup pending (retry at restart)" (tooltip "Not cleaned yet: <hosts> (attempt N of 3) - retried when AnsiPatch starts"), callout vàng "**Cleanup of <hosts> did not succeed** (attempt N of 3); it is retried when AnsiPatch starts. Until then …" + host – lý do. `gave_up` → badge đỏ "cleanup failed", callout đỏ "**Cleanup gave up after 3 attempts** – remove /var/lib/ansipatch/jobs/<id> by hand …". Quá 3 host: "Cleanup of 4 hosts" |
| N-2 | `static/app.js` (`watchSession`, gọi từ `start()`) | `GET /api/me` mỗi 60 s (tab ẩn thì bỏ lượt); 401 → `api()` hiện form đăng nhập "Your session has expired…". Phiên 12 h cố định (`SESSION_TTL`, không trượt) nên lần gọi này không kéo dài phiên. Một timer cho cả app |
| Test | `tests/test_runner.py`, `tests/test_runner_async.py`, `tests/test_interrupted.py` | Unit test `loop_failure_message` (kết quả loop unreachable dạng Ansible 2.17, loop failed có `rc`, loop không item lỗi, không loop, `None`); fake `ansible_runner` của cleanup giờ trả kết quả loop thật (`msg: All items completed` + `results[]`), hai test cleanup kiểm lý do thật |

### Chọn cách sửa F-1

| Cách | Kết quả | Chọn |
|---|---|---|
| `.table-wrap { overflow-x: auto }` mọi độ rộng | Hết tràn nhưng wrapper thành sticky container ở mọi trang → header không còn dính khi cuộn trang (mất tính năng của 2.4) | Không |
| Wrapper cuộn cả hai chiều (`max-height: calc(100vh - …)`) | Header dính trong wrapper, nhưng trang có thanh cuộn lồng, toolbar dính thừa, cuộn chuột bị "nuốt" | Không |
| Chỉ wrapper **thực sự** tràn mới cuộn (`x-scroll` theo đo) + Hosts gọn lại ở 1280–1440 px | Không tràn trang ở mọi độ rộng; bảng vừa panel (đa số trường hợp ≥ 1280 px) vẫn dính header; bảng tràn cuộn trong panel, header đứng yên như ≤ 1100 px | **Có** |

Media ≤ 1100 px giữ nguyên (mọi wrapper cuộn, header `top: 0` — B-1). Có thể bỏ để bảng vừa panel ở 1024 px cũng dính header, nhưng chưa làm (đổi hành vi đã kiểm của B-1).

### Kiểm thử

- `..\ansipatch\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider` (cwd = worktree; thêm `-o addopts=""` để in dòng tổng vì `pytest.ini` đã có `-q`): **550 passed, 1 skipped** (trước: 549 + 1 test mới; skip như cũ `test_open_db_enforces_modes_on_posix`). `node --check static/app.js`: OK.
- **Trình duyệt**: uvicorn `127.0.0.1:8849` chạy app của worktree, data dir tạm trong scratchpad, seed của §47 + dữ liệu giống lab hơn: kernel theo distro (`5.14.0-570.12.1.el9_6.x86_64`, `6.12.48+deb13-amd64`, `6.8.0-142-generic`), ghi chú dài dưới tên host, thêm `lab-ubuntu-2204-bfv` (3 nhóm) và `lab-alma10`. Shim `ip` như §47. Edge 158 headless riêng, CDP cổng 9267, `--no-proxy-server`, cache tắt, đóng bằng CDP `Browser.close`. Trước khi sửa, seed này tái hiện F-1: Hosts `scrollWidth` 1432/1280, 1428/1200, 1428/1101; Jobs 1107/1101.
- Đo sau khi sửa (script CDP `measure.mjs`): `document.documentElement.scrollWidth` / `innerWidth`; bảng = `table.offsetWidth` / `wrap.clientWidth` (v = overflow visible, a = auto); header = `th.bottom` / `tbody tr:first.top` ở `scrollY` 0 và 40; "dính" = sau khi cuộn quá đầu bảng `th.top` = đáy toolbar.

| Độ rộng | scrollWidth (Hosts / Jobs / Packages / host 1 / job 2) | Hosts: bảng | Jobs: bảng | Header Hosts @0 / @40 | Header Hosts khi cuộn xa |
|---|---|---|---|---|---|
| 1920 | 1905 / 1905 / 1920 / 1905 / 1905 (≤ 1920) | 1607/1607 v | 1607/1607 v | 172/172, 132/132 | dính (76 = 76) |
| 1600 | 1585 / 1585 / 1600 / 1585 / 1585 | 1287/1287 v | 1287/1287 v | 172/172, 132/132 | dính (56 = 56) |
| 1440 | 1425 / 1425 / 1440 / 1425 / 1425 | 1127/1127 v | 1127/1127 v | 172/172, 132/132 | dính (56 = 56) |
| 1366 | 1351 / 1351 / 1366 / 1351 / 1351 | 1053/1053 v | 1053/1053 v | 172/172, 132/132 | dính (56 = 56) |
| 1300 | 1285 / 1285 / 1300 / 1285 / 1285 | 987/987 v | 987/987 v | 172/172, 132/132 | dính (56 = 56) |
| 1280 | 1265 / 1265 / 1280 / 1265 / 1265 | 967/967 v | 967/967 v | 172/172, 132/132 | dính (56 = 56) |
| 1200 | 1185 / 1185 / 1200 / 1185 / 1185 | 963/887 **a** (cuộn trong panel) | 887/887 v | 172/172, 132/132 | đứng yên, không đè |
| 1101 | 1086 / 1086 / 1101 / 1086 / 1086 | 963/788 **a** | 850/788 **a** | 172/172, 132/132 (Jobs 208/208, 168/168) | đứng yên, không đè |
| 1100 | 1085 / 1085 / 1100 / 1085 / 1085 | 979/979 a (media ≤ 1100) | 979/979 a | 168/168, 128/128 | đứng yên (B-1) |
| 1024 | 1009 / 1009 / 1024 / 1009 / 1009 | 963/903 a | 903/903 a | 168/168, 128/128 | đứng yên (B-1) |
| 390 | 390 / 390 / 390 / 390 / 390 | 963/364 a | 791/364 a | 363/363, 323/323 | đứng yên (B-1) |

  Mọi trang khác đo cùng lượt (Dashboard, Schedules, `#/packages`, job 1) cũng không tràn ở mọi độ rộng. Lỗi JS: 0 (chỉ 401 `/api/me` lần đầu chưa đăng nhập).
- **N-1** (job 1 pending, job 5 gave up — seed): job 1 badge "cleanup pending (retry at restart)" {Not cleaned yet: uxtest-fake (attempt 1 of 3) - retried when AnsiPatch starts}, callout "Cleanup of uxtest-fake did not succeed (attempt 1 of 3); it is retried when AnsiPatch starts. Until then the job's helper files (and its /etc archive) stay there." + "uxtest-fake - unreachable: ssh: connect to host 192.0.2.10 port 22: Connection timed out"; job 5 badge "cleanup failed", callout "Cleanup gave up after 3 attempts – remove /var/lib/ansipatch/jobs/5 by hand on these hosts (it may hold an /etc archive):" + host – lý do.
- **N-2**: mở job 2 (đã xong, không poll, không WebSocket), `POST /api/logout` từ ngoài trình duyệt bằng cookie của trình duyệt (200) → form đăng nhập "Your session has expired. Please sign in again." sau **47,4 s** (≤ 60 s); request lỗi duy nhất là 401 `/api/me` của lượt kiểm.
- Ảnh `docs/screenshots/ui-2.7/`: thay `10-job-failed-scan-light-1024.png` (badge + callout mới), thêm `13-hosts-fit-dark-1280.png` (Hosts vừa panel, Connection dưới tên host) và `14-hosts-scroll-in-panel-dark-1200.png` (bảng cuộn trong panel, trang không cuộn ngang). Không có đường dẫn máy cục bộ trong ảnh.

### Chưa kiểm được

- **Dữ liệu lab thật** (19 host, job #9005/#9012): không chạy lại trên instance của lab (đợt này cấm chạy gì trên lab). Kiểm lại F-1 ở 1101–1450 px và lý do F-2 khi job cleanup thật gặp host unreachable ở lần kiểm sau.
- 1101–1279 px Hosts vẫn cuộn trong panel (thiếu ~70 px ở 1200); muốn vừa phải bỏ thêm cột (Groups/SSH) — chưa làm.
- Ở 1280 px chuỗi kernel dài (mono) gãy dòng ở dấu `-`; chấp nhận, không thêm `nowrap` vì sẽ làm bảng rộng lại.
- `docs/FEATURES.md` §6.3 ("attempt 1 of 3 done") và `docs/OPERATIONS.md` còn câu chữ cũ của callout cleanup — để agent tài liệu sửa (worktree `review-1129` đang được sửa song song, tránh xung đột).
- Firefox/Safari: `ResizeObserver` + `:scope` có từ lâu, nhưng chưa chạy thử.

# v2.8 — 30/11/2026: reboot chỉ khi host cần (nhánh `reboot-required`)

## 49. Reboot chỉ khi host cần + sửa đọc nhầm `needs-restarting`

Nhánh `reboot-required` tạo từ `main` (`3e153a5`, commit thiết kế). Thiết kế: [../DESIGN-REBOOT-REQUIRED.md](../DESIGN-REBOOT-REQUIRED.md) (user chốt 30/11). Không chạy gì trên lab trong đợt code; kiểm bằng pytest + uvicorn + Edge headless trên máy dev.

### Đã làm

| Phần | File | Ghi chú |
|---|---|---|
| Playbook | `ansible/reboot.yml` | Thứ tự mới: facts → `tasks/helper_dir.yml` → upload helper → `reboot-required` (khi `not force_reboot`) → reboot khi `force_reboot or (… from_json).reboot_required` → `status --rebooted … --skipped (ansipatch_reboot is skipped)` → `always` xoá thư mục. Biến mới `force_reboot: false` trong `vars:` (chạy được khi thiếu extra var). Task kiểm không có `failed_when`/`ignore_errors`: lỗi = host failed |
| Helper | `ansible/files/ansipatch_helper.py` | `status --skipped yes` thêm `skipped: true`, `reason: "no reboot required"`; `reboot-required` in thêm `warnings`. **Sửa đọc nhầm** `needs-restarting` (bổ sung giữa đợt, bên dưới) |
| Params | `app/models.py` | `JobParams.force: bool = False`; `for_kind("reboot")` = targets + `serial` + `force`; patch bỏ khoá `force` khỏi params (không lưu); scan như cũ (chỉ targets) |
| Runner | `app/runner.py` | `normalize_result` + `skipped`, `reason` (≤ 200); `build_extravars` reboot + `force_reboot`; `_apply` reboot ghi `result.skipped/reason` (host `ok`, không thêm trạng thái); `reboot_summary()` → `summary.rebooted`/`skipped` (sắp xếp) + `force` trong `_finalize`; dòng log skipped |
| DB | — | Không đổi: `apply_host_facts` đã ghi `reboot_required`/kernel từ marker, host skipped cũng được làm mới. Schema giữ v7 |
| UI | `static/app.js`, `static/style.css` | `rebootConfirm()` dùng chung cho dashboard (tile + icon dòng attention), Hosts (dòng + hàng loạt), trang host, xác nhận New job kind reboot; ô *Force reboot* + gợi ý trong form New job/schedule (`read()` trả `p.force`); `SCHEDULE_REBOOT_NOTE` mới; bảng schedule `serial N` + chip `force`; Run now dòng *Force reboot*; trang job: Details *Force reboot*/*Rebooted*/*Skipped*, cột Reboot badge xám `skipped` + "no reboot required", callout thông tin; danh sách job "2 rebooted, 1 skipped"; tooltip "Reboot… (not required – skipped unless forced)". CSS: `.reboot-group-title`, `.reboot-options` |
| Tài liệu | `docs/API.md`, `docs/DATABASE.md`, `docs/FEATURES.md` (§7.1 mới), `docs/UI-GUIDE.md`, `docs/OPERATIONS.md`, `docs/DEPLOY.md`, `CHANGELOG.md`; `app/__init__.py` = 2.8.0 | DATABASE (params/summary/result) và DEPLOY (gói `dnf-plugins-core`) không có trong §3.5 của thiết kế nhưng nói cùng chuyện nên sửa luôn |

### Bổ sung giữa đợt: thiếu plugin `needs-restarting` bị đọc thành "cần reboot"

Đo trên một host dnf của lab (30/11, coordinator): dời file plugin `needs-restarting` đi → `dnf -q needs-restarting -r` in "No such command: needs-restarting. Please use /bin/dnf --help" và thoát **mã 1** — trùng mã "reboot required"; trả file lại → mã 0. Helper cũ (`rc == 1`) báo sai "reboot required": scan, patch/rollback `if-required` và chế độ mới của job reboot sẽ reboot thừa. Sửa trong `reboot_required()`: giữ `stdout`/`stderr`; rc 1 kèm "no such command" (không phân biệt hoa thường, cả hai luồng) → warning "cannot tell if a reboot is needed (install dnf-plugins-core: dnf-command(needs-restarting))" + `false`; chỉ rc 1 sạch mới là cần. `run()` đã chạy mọi lệnh với `LANG=C`, `LC_ALL=C` nên chuỗi ổn định. Nhánh lỗi khác (rc ngoài 0/1, không chạy được `dnf`) giữ hành vi cũ, chỉ đổi gợi ý sang `dnf-plugins-core`. Gói đúng trên EL8/9/10 là `dnf-plugins-core`; `dnf-utils`/`yum-utils` chỉ là tên cũ — đã sửa ở DESIGN §3.2 (ghi chú "Bổ sung 30/11"), FEATURES §7.1, OPERATIONS §7, DEPLOY, CHANGELOG "Fixed".

### Sai khác / chỗ tự quyết so với thiết kế

| # | Thiết kế | Đã làm | Lý do |
|---|---|---|---|
| 1 | Confirm New job "dùng cùng cấu trúc hai nhóm" | Cùng hàm `rebootConfirm(list, {force, serial})`; khi form đã chọn thì Force/Serial chỉ **hiển thị** (`ul.reboot-options`), không có ô sửa lần hai | Một chỗ sửa (form), tránh hai ô Serial/Force lệch nhau |
| 2 | "Kind khác bỏ qua `force`" | Patch: khoá `force` bị **xoá** khỏi params lưu (scan vốn chỉ lưu targets) | Params patch không mang tuỳ chọn vô nghĩa |
| 3 | `summary.force = true` khi force | `summary.force` luôn có (bool) ở job reboot | Đọc đơn giản; UI ưu tiên `params.force` |
| 4 | Nhóm "Unknown" chỉ có nhãn khi không force | Force → "Will reboot (forced, never scanned)"; không force → "Unknown (never scanned) – checked on the host" | Nhãn phải đúng khi tick Force |
| 5 | Câu dẫn chỉ cho nhiều host | Thêm câu cho 1 host ("…this host needs a reboot… skipped if it no longer needs one") | Dialog từ trang host / dòng luôn là 1 host |
| 6 | Callout "N host(s) skipped…" | "1 host skipped - no reboot required. Use Force reboot to reboot it anyway." + tên host khi ≤ 8 | Biết ngay host nào |
| 7 | Job list "2 rebooted, 1 skipped" | Dòng phụ dưới cột Hosts; không có host skipped → "2 rebooted" | Cột Type đã có badge dry run / "of #N" |
| 8 | Lệnh `reboot-required` | In thêm `warnings` | Có ích khi đọc log; `patch.yml` chỉ đọc `reboot_required` |

### Kiểm thử

- `.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -o addopts=""`: **562 passed, 1 skipped** (main: 555 passed; skip như cũ `test_open_db_enforces_modes_on_posix`). Test mới: `test_reboot_playbook_reboots_only_hosts_that_need_it` (thứ tự helper → check → reboot → status, `when` có `force_reboot`, `--skipped`), `test_reboot_required_dnf_needs_restarting` (rc 1 sạch → true; rc 0 → false; rc 1 "No such command" → false + warning; lỗi khác → false + warning; lệnh `reboot-required` in warnings), `status --skipped` trong `test_status_command_for_reboot_jobs`, `test_normalize_result_reboot_skipped`, `test_result_summary_line_reboot_skipped`, `test_build_extravars_reboot_force` (schedule cũ không có `force` → `false`), `test_reboot_skipped_hosts_are_ok_and_listed_in_the_summary` (host skipped `ok`, cờ host cập nhật, pending giữ, job `success`, `summary.rebooted/skipped/force`), `test_forced_reboot_summary`; `for_kind`/schedule POST/PUT/job API nhận `force` (`test_api_v2.py`, `test_schedules_v26.py`); các test cũ so params/extravars reboot thêm `force`/`force_reboot`.
- `node --check static/app.js`: OK. pyflakes không có trong venv — bỏ qua.
- **Trình duyệt** (máy dev): uvicorn `127.0.0.1` với data dir tạm, seed 4 host (2 cần reboot, 1 không, 1 chưa scan; địa chỉ 192.0.2.0/24), một job reboot đã xong (2 rebooted, 1 skipped) và một schedule reboot có Force; Edge 158 headless qua CDP. Đã bấm: Hosts chọn hết → **Reboot…** (3 nhóm, "Reboot 2 hosts"; tick Force → "Will reboot (forced)", "Reboot 4 hosts", câu Force trong callout; mỗi `h3` có `ul[aria-labelledby]`), trang host không cần reboot (tooltip, "Reboot if required"), tile *Reboot required* → **Reboot…**, icon dòng attention, New job kind reboot + Force → confirm (Force/Serial chỉ hiển thị, "Reboot 4 hosts"), trang job (callout, Details, cột Reboot), danh sách job ("2 rebooted, 1 skipped"), bảng schedule (chip `force`), Run now (dòng Force reboot + câu Force), sửa schedule (ô Force tick sẵn, ghi chú mới). 0 lỗi JS; 390 px: `scrollWidth` 390/390 ở trang job và dialog. Không bấm nút xác nhận tạo job reboot.

### Chưa kiểm được

- Toàn bộ ca lab R1–R6 và kiểm UI 2 theme × 1440/1024/390 + ảnh `docs/screenshots/ui-2.8/` (§5 thiết kế) — để đợt test lab, báo cáo `docs/TEST-<ngày>-v2.8.0.md`.
- `ansipatch_reboot is skipped` khi task reboot bị bỏ qua do `when` false: đúng theo tài liệu Ansible nhưng chưa chạy playbook thật (Ansible không chạy trên Windows).
- dnf5 (Fedora 41+): lệnh lạ thoát mã khác 1 → nhánh lỗi chung (false + warning), chưa đo.

### Đợt 2 (sau kiểm UI 30/11)

Kiểm lab xong: backend R1–R6 PASS (`docs/TEST-20261130-v2.8.0.md`), UI 0 bug chức năng
(`docs/UI-VERIFY-20261130-v2.8.0.md`). Sửa các phát hiện của báo cáo UI trên cùng nhánh `reboot-required`
(3 commit code: `733d217` backend UM-1, `acdf95c` dashboard UM-2, `e8c1b44` UI). Không đụng lab.

| # | Phát hiện | Đã làm | File |
|---|---|---|---|
| UM-1 | Host dnf thiếu `needs-restarting` bị bỏ qua kèm warning "cannot tell…" nhưng hàng host, cột Reboot, callout, Details, log đều ghi "no reboot required" | Helper `reboot_state(pkg_mgr, warnings)` → `(required, known)`; `reboot_required()` giữ nguyên kiểu bool cho scan/patch/report. `status --skipped yes`: `reason` = `"cannot tell if a reboot is needed"` khi `known` false (`reboot_required` vẫn `false`). Runner: `summary.unknown` (host skipped có lý do đó, vẫn nằm trong `skipped`); dòng log in lý do: "[host] reboot: cannot tell if a reboot is needed - skipped (force reboot to reboot anyway); running kernel …". UI: badge `skipped` hổ phách (`.badge.orange`, tooltip "Not rebooted: AnsiPatch could not tell whether the host needs a reboot (see its warning)…") + dòng lý do; callout gom theo lý do; Details "Skipped: 3 hosts - 2 no reboot required, 1 could not be checked" (toàn bộ không kiểm được: "N hosts - could not be checked") | helper, `reboot.yml` (chú thích), `app/runner.py`, `static/app.js` |
| UM-2 | Dashboard "Hosts needing attention" = top 10 theo số bản security → host chỉ cần reboot rơi khỏi danh sách, không báo cắt | `attention_hosts()`: nhóm unreachable → security (số bản giảm dần) → reboot required → stale, rồi tổng update giảm dần, tên; vẫn cắt 10; thêm `attention_total`. UI: "Hosts needing attention (10 of 13)" + link **show all** → `#/hosts` (không lọc: không bộ lọc sẵn nào gộp đủ 4 lý do) | `app/routes/dashboard.py`, `static/app.js` |
| Um-1 | Nhãn Force "every selected host" và "Services on these hosts…" khi chỉ 1 host | `forceRebootLabel(one)`: "Force reboot – reboot the host, even if it does not need one" / "…reboot each of these hosts…"; form New job/schedule: "Force reboot – reboot every host of the job, even if it does not need one". `rebootWarning({one, serverShown, force})`: "Services on this host are down during the reboot." / câu Force số ít "Force reboot reboots the host even if it does not need it." | `static/app.js` |
| Um-2 | Dialog từ tile: "2 of 2 selected hosts" | Không còn "selected": "According to the last scan, these 2 hosts all need a reboot." / "…1 of these 3 hosts needs a reboot." / Force: "every host is rebooted" | `static/app.js` |
| Um-3 | "0 rebooted, 3 skipped", Details "Rebooted: 0 hosts" | "none rebooted, 3 skipped"; Details "Rebooted: none" | `static/app.js` |
| Um-5 | Dialog "this server": callout vàng lặp ý callout đỏ | Câu "Rebooting the server that runs AnsiPatch itself interrupts the job…" chỉ hiện khi **không** có callout "this server" (dialog chung + Run now của schedule; form New job giữ nguyên) | `static/app.js` |
| Um-6 | Run now "no - only hosts that need it"; không có nhóm host | Dùng `forceText()` ("no - only hosts that need a reboot"); tách `rebootGroups(list)` (nhóm + `setForced`) khỏi `rebootConfirm`, Run now schedule reboot hiện các nhóm chỉ đọc theo host khớp target | `static/app.js` |
| N-1 | Callout "Use Force reboot…" không có nút | Nút **Reboot with Force…** (chỉ job reboot đã xong): tra host theo tên qua `/api/hosts`, bỏ host đã xoá; còn ít nhất 1 → `rebootHosts(list, …, {forceOn: true})` (dialog chung, Force tick sẵn, bỏ tick được, xác nhận → `POST /api/jobs` như các nút khác); không còn host nào → toast "None of these hosts exists any more - nothing to reboot." | `static/app.js` |
| Um-4 | Recap host skipped "ok 11 / chg 3" (thư mục + upload + xoá helper) | **Không sửa, biết trước / thẩm mỹ**: có từ trước 2.8 ở mọi job dùng helper; đổi `changed_when` của các task helper chỉ để làm đẹp Recap không đáng rủi ro | — |

Tương phản (tính theo token `style.css`, chưa đo trên trình duyệt): badge `skipped` hổ phách = `--amber-ink`
trên nền `--amber` 15 % (dark) / 11 % (light): 9.8:1 trên nền bảng dark `rgb(17,22,29)`, 5.9:1 trên trắng,
5.3:1 trên `--bg` light — đều ≥ 4.5:1. Badge `skipped` xám không đổi (11.46:1 / 6.16:1 theo báo cáo UI).

Tài liệu: API (`attention_total`, `summary.unknown`, giá trị `reason`), DATABASE (summary/result), FEATURES
(§2 dashboard, §7.1, trang job, Run now), UI-GUIDE (badge hổ phách, `rebootWarning`/`rebootGroups`),
OPERATIONS (§7 hai dòng reboot), CHANGELOG [2.8.0] "Đợt 2".

Kiểm thử:

- `.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider -o addopts=""`: **565 passed, 1 skipped** (trước
  đợt 2: 562). Test mới: `test_status_skipped_host_that_cannot_tell` (helper: thiếu plugin → `reason`
  "cannot tell…", `reboot_required` false, đúng 1 warning; rc 0 → "no reboot required"),
  `test_reboot_skipped_because_the_check_could_not_tell` (runner: host `ok`, `summary.skipped`/`unknown`,
  dòng log), `test_dashboard_attention_order_and_total` (12 host: unreachable có security đứng đầu, 8 host
  security, rồi host chỉ cần reboot; `attention_total` 12, host cần reboot thứ hai + host chưa scan bị cắt);
  `reboot_state` trong `test_reboot_required_dnf_needs_restarting`, dòng log UM-1 trong
  `test_result_summary_line_reboot_skipped`, `summary.unknown == []` trong hai test summary cũ.
- `node --check static/app.js`: OK. Thêm một shim DOM tối giản chạy bằng node (không commit) gọi
  `rebootConfirm`, `rebootSkippedNote`, `rebootCounts`, cột Reboot, `confirmScheduleRun`, nút Reboot with
  Force… và in nguyên văn — khớp các câu ở bảng trên. Chưa chụp lại ảnh trình duyệt cho đợt 2 (để lần kiểm UI
  sau).

## 50. Public hoá repo (01/12/2026)

- Tài liệu: README + DEPLOY §3 viết lại tường minh (máy nào, bước nào); toàn bộ tài liệu kể cả README
  chuyển tiếng Việt (DOC-AUDIT, REVIEW-astra dịch; DEVELOPER-GUIDE §3 ghi quy ước).
- Ngoài git: báo cáo kiểm lab (`docs/TEST-*`, `UI-TEST-*`, `UI-VERIFY-*`, `docs/history/TEST-*`) và ảnh có
  địa chỉ thật (`docs/screenshots/*.png`, `ui-test-20261129/`, `ui-verify-2.7/`) — untrack + `.gitignore`,
  vẫn trên đĩa; link tới chúng đổi thành tên file thuần.
- Backlog #25 phần file (Opus): IP lab → `192.0.2.x` / `198.51.100.x`, proxy nội bộ → `proxy.example.net`,
  `test_docs.py` cấm thêm `172.28.`, `fpt.`, `proxy.`, `c:\users`.
- Lịch sử git xoá theo quyết định của user: `main` = 1 commit gốc "AnsiPatch 2.8.0 - initial public
  history", tag `v2.8.0` đặt lại; bản sao lưu lịch sử cũ (đã gỡ mật khẩu bằng `filter-branch`) giữ ngoài
  repo, không push.
- Remote: `https://github.com/nguyenhuukhoi/ansipatch` (public); hook `pre-push` cài từ repo
  iscsi-rbd-migration; leak-grep toàn cây + message trước push.
- 01/12 chiều: Opus làm theo README nguyên văn trên lab-debian13 (server) + lab-alma10 (host), bấm UI thật
  (Edge headless/CDP): 4 job success (scan, dry run, patch thật, reboot). 9 gap tài liệu → sửa README: proxy
  khai báo trước cả `git`, cài `git` trên cloud image, đường tải tar.gz bằng `curl --strip-components=1`,
  `ssh-copy-id -f … -o IdentityFile=` cho host chỉ nhận key, nhãn nút đúng (*Save settings*, *Add host*,
  xác nhận *Scan*, *Start patching*, biểu tượng khiên *Patch*). Báo cáo ngoài git:
  `docs/TEST-20261201-readme-walkthrough.md`.
