# AnsiPatch — Hướng dẫn phát triển

> Dành cho dev mới (kể cả chưa từng đụng FastAPI/Ansible). Đọc [ARCHITECTURE.md](ARCHITECTURE.md) trước để
> biết mảnh nào nằm ở đâu; file này trả lời "muốn sửa thì làm thế nào". Tham chiếu:
> [API.md](API.md), [DATABASE.md](DATABASE.md), [UI-GUIDE.md](UI-GUIDE.md), [SECURITY.md](SECURITY.md).

## 1. Chạy local

Yêu cầu: Python ≥ 3.10. **Backend, UI và toàn bộ test chạy được trên Windows lẫn Linux** (test không cần
Ansible, không gọi mạng); chỉ chạy playbook thật mới cần một server Linux tới được host.

```bash
# Linux
./run.sh setup        # tạo .venv + pip install -r requirements.txt (chỉ runtime)
./run.sh test         # pip install -r requirements-dev.txt (mỗi lần, cần mạng/proxy) rồi pytest
./run.sh              # = ./run.sh serve: uvicorn 0.0.0.0:8080 (ANSIPATCH_HOST/ANSIPATCH_PORT để đổi)
                      # lần đầu: mật khẩu admin trong data/initial-password.txt (0600)
```

```powershell
# Windows (PowerShell)
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python -m pytest -p no:cacheprovider
$env:ANSIPATCH_DATA_DIR = "$env:TEMP\ansipatch-dev"; .venv\Scripts\python -m uvicorn app.main:app --port 8080
```

- `pytest.ini` đã có `addopts = -q`: thêm `-q` nữa sẽ mất dòng tổng kết "N passed".
- Git Bash trên Windows: `python` có thể là alias Microsoft Store (không chạy) → gọi thẳng
  `.venv\Scripts\python.exe`.
- `ANSIPATCH_DATA_DIR` trỏ dữ liệu ra chỗ khác (test luôn dùng thư mục tạm qua fixture, không bao giờ đụng
  `data/` thật). Chạy thử UI với dữ liệu riêng: đặt biến này tới một thư mục tạm.
- Không có host thật: UI + API vẫn dùng đủ (thêm host giả, tạo job — job fail vì không SSH được, nhưng toàn bộ
  luồng queue/WS/DB chạy thật). Có `ansible-playbook` trong venv thì job **sẽ** thật sự SSH: dùng địa chỉ
  không tồn tại (dải tài liệu `192.0.2.0/24`).
- Thử trên một server Linux mà **không đụng** bản đang chạy ở đó: giải nén một bản `git archive` vào thư mục
  riêng và chạy pytest bằng venv có sẵn, hoặc chạy một instance riêng với `ANSIPATCH_DATA_DIR` và
  `ANSIPATCH_PORT` khác. Đừng dừng tiến trình bằng `pkill -f <mẫu>` qua SSH: mẫu khớp chính dòng lệnh của
  phiên SSH → tự giết phiên; dùng PID, hoặc mẫu kiểu `[u]vicorn`.

## 2. Bố cục test và fake ansible-runner

| File | Kiểm gì |
|---|---|
| `tests/conftest.py` | fixture `db` (DB tạm), `helper` (nạp `ansipatch_helper.py` thành module), dữ liệu mẫu rollback; autouse `launchpad_offline` (mọi tra Launchpad thất bại như mất mạng — test cần câu trả lời tự patch `app.launchpad.fetch_json`), `netinfo_offline` (server = 127.0.0.1/::1, tên không phân giải) |
| `test_runner_async.py`, `test_interrupted.py`, `test_console_stream.py` | app thật + **`FakeAnsibleRunner`**: thay module `ansible_runner` bằng một `run_async(**kw)` trả `(thread, runner)`; thread gọi `kw["event_handler"]` với event giả (`runner_on_start`, `runner_on_ok` có `ANSIPATCH_RESULT …` trong `res.stdout`, `playbook_on_stats`), hỏi `kw["cancel_callback"]()`, rồi đặt `runner.status`/`runner.rc`. Có `gate` (giữ job chạy), `slow`, `unreachable` (cho `cleanup.yml`). Đọc nó để hiểu hợp đồng event |
| `test_runner.py` | hàm thuần của runner: `parse_marker`, `normalize_result`, `settle_host`, `derive_job_status`, `build_extravars`, checkpoint, giới hạn kích thước |
| `test_helper*.py`, `test_fs_snapshot.py`, `test_etc.py`, `test_snapshot_probe.py` | helper trên host, chạy trong pytest với `run` giả và output thật đã ghi lại (apt, dnf, lvs, btrfs…) |
| `test_playbooks.py` | YAML parse được, mọi kind có playbook, helper dir root-only, fetch checkpoint trước khi đổi gói… (cần PyYAML — có qua ansible-core) |
| `test_api*.py`, `test_groups.py`, `test_ini_import.py`, `test_packages.py`, `test_package_history.py` | endpoint qua `TestClient` (nhớ header CSRF khi ghi) |
| `test_db.py`, `test_schema_v7.py` (+ `tests/fixtures/schema_v6.sql`) | SQL, migration từ dump thật của bản trước, retention, `DB.tx()` |
| `test_security.py`, `test_login_race.py` | header, CSRF trên mọi route, CSP sạch của frontend, hook DOM cho script review, hãm đăng nhập đồng thời |
| `test_deploy_files.py` | unit systemd + site nginx mẫu, quyền `data/` |
| `test_docs.py` | tài liệu: link tương đối, mọi setting có trong FEATURES.md, mọi route có trong API.md, không địa chỉ lab trong tài liệu sống |

```bash
.venv/bin/python -m pytest -x                         # dừng ở fail đầu tiên
.venv/bin/python -m pytest tests/test_rollback.py -k preview -vv
node --check static/app.js                            # cú pháp frontend (nếu có Node)
```

## 3. Quy ước code

- Code + comment **tiếng Anh**; mọi tài liệu (kể cả README) **tiếng Việt**, giữ định danh, lệnh và chuỗi UI tiếng Anh.
- Python: stdlib trước, không thêm dependency khi chưa cần (không ORM, không framework JS, không CDN).
- SQL chỉ nằm trong `app/db.py` (ngoại lệ duy nhất: `app/idle.py` chỉ `SELECT`, read-only). Route không viết
  SQL. Chuỗi kiểm-rồi-ghi phải nằm trong `DB.exclusive()`.
- Validate input chỉ ở `app/models.py` (pydantic). Danh sách kind/status là hằng trong `db.py`
  (`JOB_KINDS`, `FORM_JOB_KINDS`, `SCHEDULE_KINDS`, `JOB_STATUSES`) — `models.py` dựng `Literal` từ đó.
- **Không gọi DB trên asyncio loop**: trong coroutine dùng `await asyncio.to_thread(self.db.…)`. Code chạy
  trong thread ansible-runner (`JobContext.on_event`) không được ném exception.
- Dữ liệu từ host là không tin cậy: trường mới của marker phải qua bộ chuẩn hoá có giới hạn.
- Mọi API ghi (POST/PUT/DELETE) client phải gửi `X-Requested-With: ansipatch`. Endpoint tạo job trả **201**.
  Không khai báo route `HEAD`/`OPTIONS`.
- Frontend: pattern sẵn có trong `app.js`: `h()` tạo DOM (chỉ `textContent`), `api()` gọi REST (ném
  `ApiError` có `detail`, `fields`), `confirmDialog()` cho mọi hành động tạo job/xoá, `toast()`, `btn()` (nút
  chỉ có icon truyền `title` — thành `aria-label`), `linkBtn()`, `errText()`/`formError()`/`invalid()` cho lỗi
  form. CSP sạch: không `style: "..."`, không `setAttribute("style")`, không `innerHTML` — style ở
  `style.css` theo token ([UI-GUIDE.md](UI-GUIDE.md)), giá trị động qua CSSOM. Màu đỏ chỉ cho bảo mật/thất
  bại/nguy hiểm, hổ phách cho reboot/cảnh báo.
- Tính năng mới của API mà UI dùng: đọc theo kiểu **feature-detect** (thiếu field thì chạy như cũ) khi có thể.
- Test bắt buộc khi thêm logic: thuần tính toán → unit test; endpoint → `TestClient`; race → barrier/`gate`
  của fake runner, không dùng `sleep` để "chắc là xong".

## 4. Cookbook

### 4.1 Thêm một setting

1. `db.py`: khoá + mặc định trong `SETTING_DEFAULTS`.
2. `models.py`: field `Optional[...]` + ràng buộc (`Field(ge=, le=)`, `Literal`, validator) trong `SettingsIn`.
3. Nơi dùng — server: `db.get_settings()["key"]` (đọc lúc cần; job chụp settings lúc **bắt đầu**). Đi tới host:
   thêm vào `runner.build_extravars` **và** default trong `vars:` của playbook (playbook chạy được cả khi thiếu
   biến). Ảnh hưởng dispatcher: nhớ cache (`max_concurrent_jobs` đọc lại sau `runner.wake()`).
4. UI `pageSettings` (`app.js`): input (`num(key, min, max)` cho số — cùng khoảng với model; `select()` cho lựa
   chọn cố định), nhãn trong `labels`, đặt vào mục phù hợp với `settingsField(…, hint, more)`.
5. Test: `test_api.py` PUT hợp lệ / ngoài khoảng (422); `build_extravars` nếu đi tới host.
6. Tài liệu: bảng Settings ở [FEATURES.md](FEATURES.md) §10 (test `test_docs.py` đòi mọi khoá có ở đó),
   [DATABASE.md](DATABASE.md) §3.11, [API.md](API.md) §7.2 nếu là extra var.

### 4.2 Thêm một API endpoint

1. Chọn file trong `app/routes/` theo tài nguyên (file mới → thêm vào vòng `include_router` trong
   `routes/__init__.py`; mọi router ở đó tự có `require_user`).
2. Body → model trong `models.py` (`extra="forbid"` khi có thể). Logic DB → method trong `db.py`.
3. Test với `TestClient`; header CSRF khi ghi. `test_every_api_route_requires_login_and_mutations_need_csrf`
   tự phủ route mới.
4. Ghi vào [API.md](API.md) §2 (test `test_docs.py` đòi mọi path có ở đó) và §3/§4 nếu có model/hình dạng mới.

### 4.3 Thêm một loại job (mẫu: `reboot`, hoặc `etc-diff`/`etc-restore` cho kind có route riêng)

1. `db.py`: thêm vào `JOB_KINDS`; tạo được từ form `POST /api/jobs` → `FORM_JOB_KINDS`; lên lịch được →
   `SCHEDULE_KINDS`. Không cần migration (không có CHECK trên `kind`).
2. `models.py`: params trong `JobParams.for_kind()` (kind form) hoặc model + route riêng (như
   `POST /api/checkpoints/{id}/etc-diff`).
3. `runner.py`:
   - `PLAYBOOKS[kind]` (test `test_api.py` kiểm `set(PLAYBOOKS) == set(JOB_KINDS)`);
   - `INVENTORY_KINDS` nếu playbook dump danh sách gói (`tasks/packages.yml`);
   - `PACKAGE_JOB_KINDS` nếu host là `changed` khi gói đổi — kind trong đó còn được **rescan** khi bị cắt ngang;
   - `ETC_KINDS` nếu kết quả đi đường `_etc`;
   - `build_extravars`: nhánh cho kind; `_prepare` nếu cần chuẩn bị file (như `restore.tar.gz`);
   - `JobContext._apply` (hoặc handler riêng) + `normalize_result` nếu marker có trường mới;
     `result_summary_line` cho dòng log mỗi host.
4. `ansible/<kind>.yml`: `ansipatch_dir: /var/lib/ansipatch/jobs/{{ ansipatch_job_id }}`, import
   `tasks/helper_dir.yml` (hoặc `tasks/common.yml` nếu cần đợi khoá apt) **trước** khi upload helper, khối
   `always` xoá `ansipatch_dir` (đường dẫn giữ đúng dạng này để `cleanup.yml` và `cleanup_pending` vẫn
   đúng); kết thúc bằng một marker `ANSIPATCH_RESULT` do helper in. Lệnh mới trên host → sub-command trong
   helper (argparse cuối file) + test ở `tests/test_helper.py`. Thêm playbook vào `HELPER_DIR_PLAYBOOKS`
   của `test_playbooks.py`.
5. `jobnames.py`: `KIND_WORDS` + nhánh trong `kind_label` (tên tự sinh).
6. `routes/jobs.get_job`: phần trang trí theo kind (vd `source_job`, `checkpoints`).
7. UI: `KIND_LABELS`, `KIND_COLORS`, form/nút tạo + confirm, cột bảng host trong `jobHostColumns`, phần Details
   của `pageJob`; bộ lọc Jobs dùng `JOB_KINDS` phía server.
8. Test: validate params, tên tự sinh (`test_jobnames.py`), playbook parse (`test_playbooks.py`), API tạo
   job, luồng qua fake runner (`test_runner_async.py`).
9. Tài liệu: [API.md](API.md) (§2, §6, §7), [DATABASE.md](DATABASE.md) §3.4.1 (params), FEATURES, CHANGELOG.

### 4.4 Sửa playbook hoặc helper

- Giữ hợp đồng marker (một dòng `ANSIPATCH_RESULT`); trường mới → thêm vào bộ chuẩn hoá phía server
  (`normalize_result` / `normalize_checkpoint` / …) với giới hạn độ dài/số phần tử.
- Thao tác apt nào cũng phải đi sau `tasks/common.yml` (đợi khoá — bẫy `apt-daily`; không bao giờ kill apt).
- Không đặt gì dưới `/var/tmp`; mọi thứ của job ở `ansipatch_dir`. Lệnh trên host chạy bằng argv, không
  shell; giá trị từ server được helper kiểm lại (`load_fs_plan`, regex tên).
- Không chạy được Ansible trên Windows: kiểm YAML bằng `test_playbooks.py`, để logic khó trong helper (test
  bằng pytest với output thật ghi lại); chạy playbook thật trên server Linux với host thử nghiệm trước khi
  phát hành (ghi vào báo cáo test).
- Helper chạy bằng Python của host: chỉ stdlib, không cú pháp mới hơn Python tối thiểu của host.

### 4.5 Đổi schema DB

Thủ tục đầy đủ (rebuild bảng, fixture, test): [DATABASE.md](DATABASE.md) §6. Tóm tắt:

1. Sửa DDL cuối (`SCHEMA` / `*_DDL`) cho DB tạo mới; index trên cột mới tạo trong bước migration.
2. Tăng `SCHEMA_VERSION`; viết `_migrate_vN` theo mẫu **`_migrate_v7`**: một transaction, mỗi phần tự kiểm
   trước khi đổi, `PRAGMA foreign_keys=OFF` **trước** `BEGIN`, `foreign_key_check` trên bảng rebuild,
   `user_version` đặt trong transaction; gọi ở cuối `_migrate()` với `if user_version < N`.
3. Fixture: dump `sqlite_master` của DB do **bản đang phát hành** tạo vào `tests/fixtures/schema_v<N-1>.sql`.
4. Test `tests/test_schema_vN.py` theo mẫu `test_schema_v7.py`: giữ mọi dòng/id, DB mới là vN, migration lỗi
   để nguyên v(N-1), mở lần hai vẫn đúng.
5. Ghi CHANGELOG ("Schema **vN**") + DATABASE.md. Migration một chiều: tài liệu nâng cấp nhắc backup.

### 4.6 Sửa một màn hình UI

1. Quy ước token/thành phần: [UI-GUIDE.md](UI-GUIDE.md). Không inline style, không `innerHTML`.
2. Giữ hook DOM mà script review dùng (`test_frontend_keeps_reviewer_hooks`).
3. Kiểm: `node --check static/app.js`, `test_security.py`, mở trình duyệt ở 1440 / 1024 / 390 px, hai theme,
   0 lỗi console; ô số, focus, Esc, Tab trong modal.
4. Chỉ sửa `static/` thì không cần restart server khi deploy (`/` đọc `index.html` mỗi request, `?v=` theo
   phiên bản).

## 5. Debug

- Log server: logger `ansipatch.*` (INFO) ra stderr / journald ([OPERATIONS.md](OPERATIONS.md) §1).
- Một job: bảng `job_events` (`GET /api/jobs/{id}/log` đủ cả log), output thô của ansible-runner ở
  `data/jobs/<id>/artifacts/run/stdout`, inventory ở `data/jobs/<id>/inventory/hosts.json`.
- Gọi API bằng curl:
  ```bash
  curl -s -c /tmp/cj -H 'Content-Type: application/json' -d '{"username":"admin","password":"…"}' localhost:8080/api/login
  curl -s -b /tmp/cj localhost:8080/api/dashboard
  curl -s -b /tmp/cj -H 'X-Requested-With: ansipatch' -H 'Content-Type: application/json' \
       -d '{"kind":"scan","params":{"all_hosts":true}}' localhost:8080/api/jobs
  ```
- Schema OpenAPI: `GET /openapi.json` sau khi đăng nhập (Swagger tắt).

## 6. Quy trình phát hành

1. Nhánh riêng cho đợt làm; mỗi thay đổi có test, `pytest` xanh, `node --check static/app.js`.
2. Phiên bản: sửa **chỉ** `app/__init__.py` (`__version__`) — `/`, `index.html`, sidebar, `/api/system` đọc
   từ đó. SemVer: thay đổi đường dẫn trên host, quyền, schema hoặc hành vi API = minor trở lên.
3. `CHANGELOG.md`: mục `[x.y.z] - <ngày>` (Security / Added / Fixed / Changed), ghi "Schema vN" nếu đổi.
   Tài liệu sống cập nhật cùng commit với code; không ghi số bản trong tài liệu sống.
4. Kiểm trên lab thật (server Linux + host thử nghiệm các họ OS liên quan): ghi báo cáo
   `docs/TEST-<ngày>-v<version>.md` liệt kê từng case: lệnh nguyên văn + kết quả.
5. Merge vào `main` (`--no-ff`), tag `v<version>`, nâng cấp bản đang chạy theo [DEPLOY.md](DEPLOY.md) §10
   (`app.idle` trước khi restart).
6. **Trước mọi lần push** ra ngoài: quét rò rỉ trên mọi commit sẽ push (toàn cây + message) — mật khẩu, khoá
   (`-----BEGIN … PRIVATE KEY`), token, địa chỉ/tên máy nội bộ, đường dẫn máy cục bộ; repo public thì thay IP
   nội bộ bằng dải tài liệu RFC 5737 và viết lại lịch sử nếu cần ([BACKLOG.md](BACKLOG.md) #25). Không bỏ qua
   hook pre-push.

## 7. Bẫy đã gặp

| Bẫy | Tránh thế nào |
|---|---|
| Gọi API ghi bị 403 `missing X-Requested-With header` | Thêm header `X-Requested-With: ansipatch` |
| Job fail `REMOTE HOST IDENTIFICATION HAS CHANGED` | Host cài lại / IP tái dùng: `ssh-keygen -R <host>` bằng user của service rồi chạy lại |
| `pkill -f uvicorn` qua SSH tự giết phiên của mình | Mẫu khớp chính dòng lệnh của bash — dùng `pkill -f "[u]vicorn"` hoặc PID |
| apt treo vô hạn trên host mới | `apt-daily` giữ khoá — playbook đã đợi khoá, đừng bỏ include `tasks/common.yml` |
| Snapshot lúc checkpoint không có version cũ | Mỗi pocket chỉ giữ 1 version/gói — vì thế rollback chọn snapshot riêng cho từng gói (verified > launchpad > install time); đừng "tối ưu" về một timestamp |
| Rollback `not found in snapshot <ts>` dù version có thật | Bản cũ được cài lại bởi rollback trước / bằng tay → install time sai mốc. Bật Snapshot lookup (service có proxy), mở lại preview |
| Đổi/xoá host khi job đang queued | API trả 409; job khớp host theo `host_id` (`db.prepare_job_hosts`) — đừng quay lại so theo tên |
| Hai job cùng host | Dispatcher cho chờ (loại trừ theo host); đừng thêm khoá riêng ở route |
| Gọi `self.db.…` trong coroutine | Loop đứng khi thread runner đang giữ khoá DB — dùng `asyncio.to_thread` |
| Cron `0 2 * * 0` chạy nhầm thứ Hai | APScheduler đếm 0 = Thứ hai — `scheduler.convert_dow` đổi sang tên; giữ nguyên khi nâng cấp APScheduler |
| Swagger không mở | Tắt chủ động (CDN) — xem `/openapi.json` sau khi đăng nhập hoặc [API.md](API.md) |
| Login `429` khi test | Hãm dò mật khẩu: 5 lần sai theo IP → khoá IP 60 s…15 phút; tên user chỉ bị làm chậm 2–10 s. Restart service (bộ đếm trong RAM) hoặc chờ `Retry-After` |
| Script UI không tìm thấy nút `Reboot...` / nút `x` của modal | Chữ nút dùng ký tự `…` (`Reboot…`, `Patch…`, `Rollback…`); nút đóng modal là icon có `aria-label="Close"` |
| `test_frontend_is_csp_clean` fail | Đã thêm `style: "..."`, `setAttribute("style")` hoặc `innerHTML` — chuyển sang class trong `style.css` |
| File văn bản đổi sang CRLF khi sửa bằng script trên Windows | Ghi với `newline="\n"`; repo giữ LF (diff toàn file do khoảng trắng là dấu hiệu) |
| `git archive` trên Windows mất bit +x của `run.sh` | `chmod 0755 run.sh` sau khi giải nén ([DEPLOY.md](DEPLOY.md) §3) |
| Heredoc rất dài trong Git Bash bị cắt | Ghi file bằng editor/tool rồi chạy, đừng nhét khối code lớn vào `<<'EOF'` |
